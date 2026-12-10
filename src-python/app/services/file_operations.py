"""文件系统操作的失败补偿及回收站语义。"""

from contextlib import contextmanager
from pathlib import Path
import ctypes
import os
import platform
import shutil
import subprocess
import threading
from functools import wraps

filesystem_lock = threading.RLock()


def serialized_filesystem(function):
    """串行化磁盘变更与监控索引同步，防止自身操作产生重复索引。"""
    @wraps(function)
    def wrapped(*args, **kwargs):
        """在同一可重入锁内执行操作。"""
        with filesystem_lock:
            return function(*args, **kwargs)
    return wrapped



# GetDriveTypeW 的返回值：只有本地固定磁盘有回收站
DRIVE_REMOTE = 4
DRIVE_FIXED = 3
_DRIVE_TYPE_NAMES = {0: "未知类型的", 1: "无效的", 2: "可移动磁盘上的", 4: "网络", 5: "光盘上的", 6: "内存盘上的"}

# SHFileOperationW 的操作码与标志位
FO_DELETE = 3
FOF_SILENT = 0x0004
FOF_NOCONFIRMATION = 0x0010
FOF_ALLOWUNDO = 0x0040
FOF_NOERRORUI = 0x0400
# 项目将被永久删除而不是进回收站时（例如超出回收站容量）由系统先询问用户，
# 这个标志部分抵消 FOF_NOCONFIRMATION
FOF_WANTNUKEWARNING = 0x4000


def _windows_drive_type(path: str) -> int:
    """返回路径所在卷的 GetDriveTypeW 类型。

    Args:
        path: 绝对路径；UNC 路径（双反斜杠开头）一律按网络卷处理。

    Returns:
        GetDriveTypeW 的返回值，例如 DRIVE_FIXED、DRIVE_REMOTE。
    """
    anchor = Path(path).anchor
    if not anchor or anchor.startswith(("\\\\", "//")):
        return DRIVE_REMOTE
    call = ctypes.windll.kernel32.GetDriveTypeW
    call.argtypes = [ctypes.c_wchar_p]
    call.restype = ctypes.c_uint
    return int(call(anchor))


def ensure_recyclable(path: str) -> None:
    """确认路径所在的卷有回收站，否则拒绝删除。

    网络盘、U 盘等可移动盘没有回收站，SHFileOperationW 会把项目直接永久删除，
    而且不报错。应用承诺删除一律进回收站，所以这类位置直接拒绝，由用户在
    资源管理器里自行处理。

    Args:
        path: 待删除项目的绝对路径。

    Raises:
        OSError: 路径所在的卷不是本地固定磁盘。
    """
    if platform.system() != "Windows":
        return
    drive_type = _windows_drive_type(path)
    if drive_type != DRIVE_FIXED:
        kind = _DRIVE_TYPE_NAMES.get(drive_type, "不支持回收站的")
        raise OSError(f"{kind}位置没有回收站，为避免永久删除已取消，请在资源管理器中手动删除")


def trash_path(path: Path) -> None:
    """把文件或目录移至回收站；失败时保留原物，不降级为永久删除。

    不对路径做 resolve()：删除目录联接（junction）或符号链接时，应当删除链接本身，
    而不是链接指向的真实目录。
    """
    if platform.system() == "Windows":
        from ctypes import wintypes

        class FileOperation(ctypes.Structure):
            """Windows 文件操作结构。"""
            _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT),
                        ("pFrom", wintypes.LPCWSTR), ("pTo", wintypes.LPCWSTR),
                        ("fFlags", wintypes.WORD), ("aborted", wintypes.BOOL),
                        ("mapping", wintypes.LPVOID), ("title", wintypes.LPCWSTR)]

        full_path = os.path.abspath(path)
        ensure_recyclable(full_path)
        operation = FileOperation()
        operation.wFunc = FO_DELETE
        operation.pFrom = full_path + "\0"
        operation.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI | FOF_WANTNUKEWARNING
        call = ctypes.windll.shell32.SHFileOperationW
        call.argtypes = [ctypes.POINTER(FileOperation)]
        call.restype = ctypes.c_int
        result = call(ctypes.byref(operation))
        if result or operation.aborted:
            raise OSError(f"回收站操作失败或被取消 ({result})")
    elif platform.system() == "Darwin":
        subprocess.run(["osascript", "-e", 'on run argv\n tell application "Finder" to delete POSIX file (item 1 of argv)\nend run', str(path)], check=True, capture_output=True)
    else:
        try:
            subprocess.run(["gio", "trash", str(path)], check=True, capture_output=True)
        except FileNotFoundError:
            subprocess.run(["trash-put", str(path)], check=True, capture_output=True)
    if os.path.lexists(path):
        raise OSError("回收站操作后源路径仍存在")


def _same_entry(source: Path, target: Path) -> bool:
    """判断两个路径是否指向同一个磁盘项目（例如只差大小写的两种写法）。"""
    try:
        return os.path.samefile(source, target)
    except OSError:
        return False


@contextmanager
def filesystem_transaction(repo):
    """提交数据库；发生异常时逆序补偿本次磁盘操作。

    Args:
        repo: 独占当前操作的数据库仓储。

    Yields:
        记录 (源路径或 None, 唯一目标路径) 的补偿列表。
    """
    changes = []
    filesystem_lock.acquire()
    try:
        yield changes
        repo.session.commit()
    except Exception as error:
        repo.session.rollback()
        failures = []
        for source, target in reversed(changes):
            try:
                if source is not None:
                    if target.exists() and source.exists() and _same_entry(source, target):
                        # 只改大小写的改名：源与目标是同一个文件，改回原来的写法即可，
                        # 绝不能当成「两份都在」去删除目标
                        if str(source) != str(target):
                            os.rename(target, source)
                    elif target.exists() and not source.exists():
                        shutil.move(str(target), str(source))
                    elif target.exists() and source.exists():
                        # 跨盘移动可能在删除源目录时失败，先恢复完整源树。
                        if target.is_dir():
                            shutil.copytree(target, source, dirs_exist_ok=True)
                            shutil.rmtree(target)
                        else:
                            target.unlink()
                elif target.is_dir():
                    shutil.rmtree(target)
                elif target.exists():
                    target.unlink()
            except OSError as recovery_error:
                failures.append(f"{target} → {source}: {recovery_error}")
        if failures:
            raise RuntimeError(f"{error}; 补偿失败，请保留现场并重新扫描: {'; '.join(failures)}") from error
        raise

    finally:
        filesystem_lock.release()
