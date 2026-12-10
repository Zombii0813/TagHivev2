//! 用系统默认程序打开本地文件或目录。
//!
//! Windows 上直接调用 ShellExecuteW，不经过 `cmd /c start`：cmd 会解释文件名里的
//! `&`、`^`、`%`，既可能执行注入的命令，也让含这些字符的文件打不开。

use std::path::{Path, PathBuf};

/// 校验要打开的目标：必须是已存在的绝对路径。
///
/// 只接受本地路径，避免把 URL、`shell:` 之类的协议串交给系统外壳去执行。
pub fn validate_target(path: &str) -> Result<PathBuf, String> {
    #[cfg(target_os = "windows")]
    let candidate = PathBuf::from(path.replace('/', "\\"));
    #[cfg(not(target_os = "windows"))]
    let candidate = PathBuf::from(path);

    if !candidate.is_absolute() {
        return Err(format!("不是绝对路径：{}", path));
    }
    if !candidate.exists() {
        return Err(format!("文件不存在：{}", path));
    }
    Ok(candidate)
}

/// 用关联程序打开路径；没有关联程序时弹出「选择打开方式」。
#[cfg(target_os = "windows")]
pub fn open_path(path: &Path) -> Result<(), String> {
    use std::ffi::OsStr;
    use std::os::windows::ffi::OsStrExt;

    #[link(name = "shell32")]
    extern "system" {
        fn ShellExecuteW(
            hwnd: isize,
            operation: *const u16,
            file: *const u16,
            parameters: *const u16,
            directory: *const u16,
            show_cmd: i32,
        ) -> isize;
    }
    #[link(name = "ole32")]
    extern "system" {
        fn CoInitializeEx(reserved: *mut core::ffi::c_void, coinit: u32) -> i32;
        fn CoUninitialize();
    }

    const SW_SHOWNORMAL: i32 = 1;
    const COINIT_APARTMENTTHREADED: u32 = 0x2;
    const COINIT_DISABLE_OLE1DDE: u32 = 0x4;
    const SE_ERR_NOASSOC: isize = 31;

    fn wide(value: &OsStr) -> Vec<u16> {
        value.encode_wide().chain(std::iter::once(0)).collect()
    }

    let file = wide(path.as_os_str());
    let open_verb = wide(OsStr::new("open"));
    let open_as_verb = wide(OsStr::new("openas"));

    // ShellExecute 可能经 COM 调用外壳扩展，按文档要求在单线程套间里调用；
    // 用独立线程，避免影响调用方线程的 COM 状态
    let code = std::thread::spawn(move || unsafe {
        let hr = CoInitializeEx(
            std::ptr::null_mut(),
            COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE,
        );
        let mut code = ShellExecuteW(
            0,
            open_verb.as_ptr(),
            file.as_ptr(),
            std::ptr::null(),
            std::ptr::null(),
            SW_SHOWNORMAL,
        );
        if code == SE_ERR_NOASSOC {
            // 没有关联程序时，与资源管理器双击一致：让用户选择打开方式
            code = ShellExecuteW(
                0,
                open_as_verb.as_ptr(),
                file.as_ptr(),
                std::ptr::null(),
                std::ptr::null(),
                SW_SHOWNORMAL,
            );
        }
        // S_OK 与 S_FALSE 都需要配对调用 CoUninitialize；失败（如套间模式冲突）时不调用
        if hr >= 0 {
            CoUninitialize();
        }
        code
    })
    .join()
    .map_err(|_| "打开文件的线程异常退出".to_string())?;

    if code <= 32 {
        return Err(format!("系统无法打开该文件（ShellExecute 错误码 {}）", code));
    }
    Ok(())
}

/// 用关联程序打开路径（macOS 用 open，其余平台用 xdg-open；参数直接传递，不经过 shell）。
#[cfg(not(target_os = "windows"))]
pub fn open_path(path: &Path) -> Result<(), String> {
    #[cfg(target_os = "macos")]
    let program = "open";
    #[cfg(not(target_os = "macos"))]
    let program = "xdg-open";

    std::process::Command::new(program)
        .arg(path)
        .spawn()
        .map(|_| ())
        .map_err(|e| format!("Failed to open file: {}", e))
}

#[cfg(test)]
mod tests {
    use super::validate_target;

    #[test]
    fn rejects_relative_and_missing_paths() {
        assert!(validate_target("relative/file.txt").is_err());
        assert!(validate_target("https://example.com").is_err());
        let missing = std::env::temp_dir().join("taghive-definitely-missing-file.bin");
        assert!(validate_target(&missing.to_string_lossy()).is_err());
    }

    #[test]
    fn accepts_existing_paths_with_shell_metacharacters() {
        let dir = std::env::temp_dir().join("taghive-open-test");
        std::fs::create_dir_all(&dir).unwrap();
        let file = dir.join("a&b^c%PATH%.txt");
        std::fs::write(&file, b"x").unwrap();
        let validated = validate_target(&file.to_string_lossy()).unwrap();
        assert!(validated.exists());
        std::fs::remove_file(&file).unwrap();
    }
}
