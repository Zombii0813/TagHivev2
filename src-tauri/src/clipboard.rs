//! 读取系统剪贴板里的文件列表，供应用内 Ctrl+V 粘贴外部文件。
//!
//! 资源管理器复制/剪切文件时，剪贴板里放的是 CF_HDROP（文件路径列表），
//! 另带一个 "Preferred DropEffect" 格式区分复制与剪切。WebView 读不到这些格式，
//! 所以由 Rust 端直接调用 Win32 剪贴板 API 读出路径，再交给后端按路径复制或移动。

use serde::Serialize;

/// 剪贴板里的文件列表。
#[derive(Debug, Default, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ClipboardFiles {
    /// 文件或目录的绝对路径；剪贴板里没有文件时为空
    pub paths: Vec<String>,
    /// 是否为剪切（粘贴后应移动源文件，并清空剪贴板）
    pub cut: bool,
    /// 读取时的剪贴板序列号；清空剪贴板时据此确认内容没有被别的程序换掉
    pub sequence: u32,
}

#[cfg(target_os = "windows")]
mod win {
    use super::ClipboardFiles;
    use std::ffi::{c_void, OsString};
    use std::os::windows::ffi::OsStringExt;
    use std::time::Duration;

    #[link(name = "user32")]
    extern "system" {
        fn OpenClipboard(hwnd: isize) -> i32;
        fn CloseClipboard() -> i32;
        fn EmptyClipboard() -> i32;
        fn IsClipboardFormatAvailable(format: u32) -> i32;
        fn GetClipboardData(format: u32) -> isize;
        fn RegisterClipboardFormatW(name: *const u16) -> u32;
        fn GetClipboardSequenceNumber() -> u32;
    }
    #[link(name = "kernel32")]
    extern "system" {
        fn GlobalLock(handle: isize) -> *mut c_void;
        fn GlobalUnlock(handle: isize) -> i32;
        fn GlobalSize(handle: isize) -> usize;
    }
    #[link(name = "shell32")]
    extern "system" {
        fn DragQueryFileW(hdrop: isize, index: u32, buffer: *mut u16, length: u32) -> u32;
    }

    const CF_HDROP: u32 = 15;
    const DROPEFFECT_MOVE: u32 = 2;
    // 剪贴板被别的程序短暂占用时的重试次数与间隔
    const OPEN_RETRIES: u32 = 10;
    const OPEN_RETRY_DELAY: Duration = Duration::from_millis(30);

    /// 打开着的剪贴板；离开作用域时一定关闭，避免把剪贴板锁死给其他程序。
    struct OpenedClipboard;

    impl OpenedClipboard {
        /// 打开剪贴板，被占用时短暂重试。
        fn open() -> Result<Self, String> {
            for attempt in 0..OPEN_RETRIES {
                if unsafe { OpenClipboard(0) } != 0 {
                    return Ok(OpenedClipboard);
                }
                if attempt + 1 < OPEN_RETRIES {
                    std::thread::sleep(OPEN_RETRY_DELAY);
                }
            }
            Err("剪贴板被占用".to_string())
        }
    }

    impl Drop for OpenedClipboard {
        fn drop(&mut self) {
            unsafe {
                CloseClipboard();
            }
        }
    }

    /// 读出 CF_HDROP 里的全部路径。
    fn read_paths() -> Vec<String> {
        let hdrop = unsafe { GetClipboardData(CF_HDROP) };
        if hdrop == 0 {
            return Vec::new();
        }
        // 下标传 0xFFFFFFFF 时返回文件个数
        let count = unsafe { DragQueryFileW(hdrop, u32::MAX, std::ptr::null_mut(), 0) };
        let mut paths = Vec::with_capacity(count as usize);
        for index in 0..count {
            // 先取长度（不含结尾 0），再按长度分配缓冲区
            let length = unsafe { DragQueryFileW(hdrop, index, std::ptr::null_mut(), 0) };
            if length == 0 {
                continue;
            }
            let mut buffer = vec![0u16; length as usize + 1];
            let copied = unsafe { DragQueryFileW(hdrop, index, buffer.as_mut_ptr(), buffer.len() as u32) };
            if copied == 0 {
                continue;
            }
            buffer.truncate(copied as usize);
            paths.push(OsString::from_wide(&buffer).to_string_lossy().into_owned());
        }
        paths
    }

    /// 读 "Preferred DropEffect"，判断是否为剪切。
    fn read_is_cut() -> bool {
        let name: Vec<u16> = "Preferred DropEffect".encode_utf16().chain(std::iter::once(0)).collect();
        let format = unsafe { RegisterClipboardFormatW(name.as_ptr()) };
        if format == 0 || unsafe { IsClipboardFormatAvailable(format) } == 0 {
            return false;
        }
        let handle = unsafe { GetClipboardData(format) };
        if handle == 0 || unsafe { GlobalSize(handle) } < std::mem::size_of::<u32>() {
            return false;
        }
        let pointer = unsafe { GlobalLock(handle) } as *const u32;
        if pointer.is_null() {
            return false;
        }
        let effect = unsafe { pointer.read_unaligned() };
        unsafe {
            GlobalUnlock(handle);
        }
        effect & DROPEFFECT_MOVE != 0
    }

    /// 读剪贴板里的文件列表与复制/剪切标记。
    pub fn read() -> Result<ClipboardFiles, String> {
        let _clipboard = OpenedClipboard::open()?;
        // 打开剪贴板后再取序列号：持有剪贴板期间别的程序改不了内容，序列号与读到的内容对应
        let sequence = unsafe { GetClipboardSequenceNumber() };
        if unsafe { IsClipboardFormatAvailable(CF_HDROP) } == 0 {
            return Ok(ClipboardFiles { sequence, ..ClipboardFiles::default() });
        }
        let paths = read_paths();
        let cut = !paths.is_empty() && read_is_cut();
        Ok(ClipboardFiles { paths, cut, sequence })
    }

    /// 清空剪贴板；仅当序列号仍等于读取时的值才清空，内容已被换掉时什么也不做。
    pub fn clear(sequence: u32) -> Result<(), String> {
        let _clipboard = OpenedClipboard::open()?;
        if unsafe { GetClipboardSequenceNumber() } != sequence {
            // 粘贴期间剪贴板已换成别的内容，不能把它清掉
            return Ok(());
        }
        if unsafe { EmptyClipboard() } == 0 {
            return Err("清空剪贴板失败".to_string());
        }
        Ok(())
    }
}

/// 读取剪贴板里的文件路径；`cut` 为真表示是从资源管理器剪切的。
///
/// 剪贴板里没有文件时返回空列表；非 Windows 平台总是返回空列表。
#[tauri::command]
pub async fn read_clipboard_files() -> Result<ClipboardFiles, String> {
    #[cfg(target_os = "windows")]
    {
        tauri::async_runtime::spawn_blocking(win::read)
            .await
            .map_err(|e| format!("读取剪贴板失败：{}", e))?
    }
    #[cfg(not(target_os = "windows"))]
    {
        Ok(ClipboardFiles::default())
    }
}

/// 清空剪贴板：剪切的项目粘贴完成后调用，与资源管理器的行为一致。
///
/// `sequence` 是 `read_clipboard_files` 返回的序列号；剪贴板在此之后被改过时不清空。
#[tauri::command]
pub async fn clear_clipboard(sequence: u32) -> Result<(), String> {
    #[cfg(target_os = "windows")]
    {
        tauri::async_runtime::spawn_blocking(move || win::clear(sequence))
            .await
            .map_err(|e| format!("清空剪贴板失败：{}", e))?
    }
    #[cfg(not(target_os = "windows"))]
    {
        let _ = sequence;
        Ok(())
    }
}
