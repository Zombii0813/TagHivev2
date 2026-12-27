"""数据安全与接口健壮性修复的回归测试。

对应 2026-12-02 审查报告（reports/taghive-audit-2026-12-02.md）第一批修复：
- C1：同一工作区内移动不再因路径写法不同而剥掉工作区标签
- C3：工作区根不可达（拔盘、断网）时监听不清空索引
- C5：只改大小写的改名失败时，补偿不再删除文件
- 回收站：没有回收站的位置拒绝删除，不静默永久删除
- 标签包：中文目录名导出、全局普通标签往返、导入提交互斥
- 接口：media-info 不在事件循环里读写数据库、未捕获异常带 CORS 头、版本号单一来源
"""

from __future__ import annotations

import asyncio
import ctypes
import os
import platform
import re
import shutil
import threading
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException

from app.core.indexer import build_file_meta
from app.core.tag_manager import TagSpec
from app.db import Repo
from app.db.models import File, Tag
from tests.conftest import make_meta

WINDOWS = platform.system() == "Windows"


def _make_file(root: Path, rel: str, content: bytes = b"x") -> Path:
    """在磁盘上创建真实文件（含父目录），返回其路径。"""
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def _index(repo: Repo, path: Path) -> File:
    """把磁盘文件登记入库，返回文件行。"""
    return repo.upsert_file(build_file_meta(path))


def _tag(repo: Repo, name: str, workspace: Path | None, parent: Tag | None = None) -> Tag:
    """新建标签并落盘；workspace 为 None 时是全局标签。"""
    scope = workspace.as_posix() if workspace is not None else None
    tag = repo.create_tag(TagSpec(name=name), workspace=scope, parent_id=parent.id if parent else None)
    repo.session.flush()
    return tag


def _windows_spelling(path: Path) -> str:
    """前端从系统对话框拿到的工作区路径写法：反斜杠、结尾带分隔符。"""
    return str(path).replace("/", "\\") + "\\"


# ---------------------------------------------------------------- C1 移动保留标签


@pytest.mark.skipif(not WINDOWS, reason="反斜杠路径写法只在 Windows 上出现")
@pytest.mark.asyncio
async def test_move_files_within_workspace_keeps_workspace_tags(repo: Repo, tmp_path: Path):
    """同一工作区内移动文件，前端传反斜杠写法的工作区根时标签仍然保留。"""
    from app.api.models import FileMoveRequestDTO
    from app.api.routes import move_files

    ws = tmp_path / "ws"
    source = _make_file(ws, "a/x.jpg")
    (ws / "b").mkdir()
    row = _index(repo, source)
    row.tags = [_tag(repo, "收藏", ws), _tag(repo, "全局", None)]
    repo.session.commit()

    await move_files(
        FileMoveRequestDTO(file_ids=[row.id], target_dir=str(ws / "b"), target_workspace=_windows_spelling(ws)),
        repo=repo,
    )
    repo.session.expire_all()
    moved = repo.get_file_by_id(row.id)
    assert moved.path.endswith("/b/x.jpg")
    assert sorted(t.name for t in moved.tags) == ["全局", "收藏"]


@pytest.mark.skipif(not WINDOWS, reason="反斜杠路径写法只在 Windows 上出现")
@pytest.mark.asyncio
async def test_move_folder_within_workspace_keeps_workspace_tags(repo: Repo, tmp_path: Path):
    """同一工作区内移动目录，子文件的工作区标签保留。"""
    from app.api.models import FolderMoveRequestDTO
    from app.api.routes import move_folder

    ws = tmp_path / "ws"
    child = _make_file(ws, "album/sub/a.jpg")
    (ws / "archive").mkdir()
    row = _index(repo, child)
    row.tags = [_tag(repo, "旅行", ws)]
    repo.session.commit()

    await move_folder(
        FolderMoveRequestDTO(source_path=str(ws / "album"), target_dir=str(ws / "archive"),
                             target_workspace=_windows_spelling(ws)),
        repo=repo,
    )
    repo.session.expire_all()
    moved = repo.get_file_by_id(row.id)
    assert moved.path.endswith("/archive/album/sub/a.jpg")
    assert [t.name for t in moved.tags] == ["旅行"]


@pytest.mark.asyncio
async def test_move_to_other_workspace_still_strips_foreign_tags(repo: Repo, tmp_path: Path):
    """跨工作区移动仍按原约定剥掉源工作区的标签，只留全局标签。"""
    from app.api.models import FileMoveRequestDTO
    from app.api.routes import move_files

    ws_a, ws_b = tmp_path / "wsA", tmp_path / "wsB"
    source = _make_file(ws_a, "x.jpg")
    ws_b.mkdir()
    row = _index(repo, source)
    row.tags = [_tag(repo, "A 的标签", ws_a), _tag(repo, "全局", None)]
    repo.session.commit()

    target_workspace = _windows_spelling(ws_b) if WINDOWS else str(ws_b)
    await move_files(
        FileMoveRequestDTO(file_ids=[row.id], target_dir=str(ws_b), target_workspace=target_workspace),
        repo=repo,
    )
    repo.session.expire_all()
    assert [t.name for t in repo.get_file_by_id(row.id).tags] == ["全局"]


@pytest.mark.asyncio
async def test_nested_workspaces_are_not_treated_as_one(repo: Repo, tmp_path: Path):
    """嵌套注册的工作区 ws 与 ws/sub 按全等判断：移进 sub 时 ws 的标签照常剥掉。"""
    from app.api.models import FileMoveRequestDTO
    from app.api.routes import move_files

    ws = tmp_path / "ws"
    sub = ws / "sub"
    sub.mkdir(parents=True)
    source = _make_file(ws, "x.jpg")
    row = _index(repo, source)
    row.tags = [_tag(repo, "外层", ws), _tag(repo, "内层", sub)]
    repo.session.commit()

    await move_files(
        FileMoveRequestDTO(file_ids=[row.id], target_dir=str(sub), target_workspace=str(sub).upper() + os.sep),
        repo=repo,
    )
    repo.session.expire_all()
    assert [t.name for t in repo.get_file_by_id(row.id).tags] == ["内层"]


# ---------------------------------------------------------------- C3 拔盘不清空索引


@pytest.mark.asyncio
async def test_each_subscription_passes_its_own_root(tmp_path: Path, monkeypatch):
    """同时订阅多个工作区时，四种监听回调都带上各自的工作区根，参数顺序正确。"""
    from app.api import websocket as ws

    root_a, root_b = tmp_path / "A", tmp_path / "B"
    root_a.mkdir()
    root_b.mkdir()
    seen = []
    done = asyncio.Event()

    async def handle(*args):
        """记录派发到主循环的参数。"""
        seen.append(args)
        if len(seen) == 8:
            done.set()

    class Watch:
        """立即触发全部四种回调的替身监听。"""

        def start(self, root, **callbacks):
            """模拟 watchdog 线程回调。"""
            callbacks["on_change"](root / "c")
            callbacks["on_delete"](root / "d")
            callbacks["on_move"](root / "s", root / "t")
            callbacks["on_directory"](root / "dir")

        def stop(self):
            """结束模拟监听。"""

    monkeypatch.setattr(ws, "WatchService", Watch)
    monkeypatch.setattr(ws, "_handle_file_change", handle)
    monkeypatch.setattr(ws, "connected_clients", {"sid"})
    await ws.subscribe_workspace("sid", {"paths": [str(root_a), str(root_b)]})
    await asyncio.wait_for(done.wait(), 3)
    await ws.unsubscribe_workspace("sid", {})

    by_root: dict[Path, list] = {}
    for sid, path, kind, destination, root in seen:
        assert sid == "sid"
        assert Path(path).parent == root
        by_root.setdefault(root, []).append((Path(path).name, kind, Path(destination).name if destination else None))
    expected = sorted([("c", "changed", None), ("d", "deleted", None), ("s", "moved", "t"), ("dir", "directory", None)])
    assert {root: sorted(events) for root, events in by_root.items()} == {root_a: expected, root_b: expected}


@pytest.mark.asyncio
async def test_skipped_removal_is_not_broadcast(tmp_db, tmp_path: Path, monkeypatch):
    """根不可达而跳过的删除事件不向前端广播（索引没有变化）。"""
    from app.api import websocket as ws

    emitted = []

    async def emit(*args, **kwargs):
        """记录广播。"""
        emitted.append(args)

    async def tree_changed(*args, **kwargs):
        """记录目录树广播。"""
        emitted.append(("folder_tree_changed",))

    monkeypatch.setattr(ws.sio, "emit", emit)
    monkeypatch.setattr(ws, "broadcast_folder_tree_changed", tree_changed)
    root = tmp_path / "offline"
    await ws._handle_file_change("sid", root / "x.jpg", "deleted", None, root)
    assert emitted == []


def test_watch_handler_ignores_deletion_of_its_own_root(tmp_path: Path):
    """watchdog 在卷不可用时合成的「根目录被删」事件不再转给删除回调。"""
    from watchdog.events import DirDeletedEvent

    from app.services.watch_service import _WatchHandler

    calls = []
    handler = _WatchHandler(
        root=tmp_path,
        on_delete=lambda p: calls.append(("delete", p)),
        on_directory=lambda p: calls.append(("directory", p)),
    )
    handler.on_deleted(DirDeletedEvent(str(tmp_path)))
    handler.on_deleted(DirDeletedEvent(str(tmp_path) + os.sep))
    assert calls == []

    sub = tmp_path / "sub"
    handler.on_deleted(DirDeletedEvent(str(sub)))
    assert calls == [("directory", sub)]


def test_unreachable_root_keeps_index_and_tags(tmp_db, tmp_path: Path):
    """工作区根不可达时，删除类监听事件不动索引；根可达时照常删除。"""
    from app.api.websocket import _apply_file_change
    from app.db.session import get_session

    root = tmp_path / "offline"  # 不创建：模拟拔出的移动硬盘
    session = get_session()
    try:
        repo = Repo(session)
        row = repo.upsert_file(make_meta(f"{root.as_posix()}/movie.mkv", type_="video"))
        row.tags = [_tag(repo, "导演剪辑", None)]
        session.commit()
        file_id = row.id
    finally:
        session.close()

    assert _apply_file_change(root, "directory", None, root) is False
    assert _apply_file_change(root / "movie.mkv", "deleted", None, root) is False

    session = get_session()
    try:
        kept = Repo(session).get_file_by_id(file_id)
        assert kept is not None
        assert [t.name for t in kept.tags] == ["导演剪辑"]
    finally:
        session.close()

    # 盘插回来以后，真正被删的文件照常清理
    root.mkdir()
    assert _apply_file_change(root / "movie.mkv", "deleted", None, root) is True
    session = get_session()
    try:
        assert Repo(session).get_file_by_id(file_id) is None
    finally:
        session.close()


@pytest.mark.parametrize("ext", ["mp4", "mp3", "webp"])
async def test_library_rename_with_images(repo: Repo, tmp_path: Path, ext: str):
    """媒体库改名同步多张同名图片，保留索引、标签与手动封面引用。"""
    from app.api import routes
    from app.api.models import FileRenameRequestDTO

    source = _index(repo, _make_file(tmp_path, f"movie.1.{ext}"))
    image = _index(repo, _make_file(tmp_path, "Movie.1.JPG"))
    tag = _tag(repo, "收藏", None)
    repo.attach_tags(image, [tag])
    tag.cover_path = image.path
    repo.set_folder_cover(tmp_path.as_posix(), image.path)
    repo.set_media_meta(source.id, {"cover_path": image.path})
    source_id, image_id, tag_id = source.id, image.id, tag.id
    unindexed = _make_file(tmp_path, "movie.1.png")
    keep = [_make_file(tmp_path, name) for name in ("movie.1.srt", "movie.1.a.jpg", "sub/movie.1.jpg", "poster.png")]
    repo.session.commit()

    payload = FileRenameRequestDTO(new_name=f"新片.2.{ext}", with_cover=True)
    result = await routes.rename_file(source_id, payload, repo=repo)
    expected = (tmp_path / "新片.2.JPG").as_posix()
    assert result.name == payload.new_name and result.id == source_id
    assert result.cover_custom and result.cover_path == expected
    assert Path(expected).exists() and not (tmp_path / "Movie.1.JPG").exists()
    assert not unindexed.exists() and (tmp_path / "新片.2.png").exists()
    assert all(path.exists() for path in keep)
    repo.session.expire_all()
    updated = repo.get_file_by_id(image_id)
    assert updated.path == expected and [t.id for t in updated.tags] == [tag_id]
    assert tag.cover_path == expected
    assert repo.get_folder_covers([tmp_path.as_posix()])[tmp_path.as_posix()] == expected


@pytest.mark.parametrize("failure", ["collision", "locked", "workspace"])
async def test_rename_preserves_images(repo: Repo, tmp_path: Path, monkeypatch, failure: str):
    """目标冲突或中途占用时不留下部分改名，工作区只改主文件。"""
    from app.api import routes
    from app.api.models import FileRenameRequestDTO

    video = _index(repo, _make_file(tmp_path, "a.mp4"))
    image = _index(repo, _make_file(tmp_path, "a.jpg"))
    second = _make_file(tmp_path, "a.png")
    repo.session.commit()
    payload = FileRenameRequestDTO(new_name="b.mp4")
    if failure == "workspace":
        await routes.rename_file(video.id, payload, repo=repo)
        assert (tmp_path / "b.mp4").exists()
    else:
        payload.with_cover = True
        if failure == "collision":
            occupied = _make_file(tmp_path, "b.png", b"other")
        else:
            rename = routes._rename_with_retry

            def fail_last(source: Path, target: Path) -> None:
                """模拟前两个文件已经改名，最后一张图片被占用。"""
                if source == second:
                    assert (tmp_path / "b.jpg").exists()
                    error = OSError("busy")
                    error.winerror = 32
                    raise error
                rename(source, target)

            monkeypatch.setattr(routes, "_rename_with_retry", fail_last)
        with pytest.raises(HTTPException) as error:
            await routes.rename_file(video.id, payload, repo=repo)
        assert error.value.status_code == (400 if failure == "collision" else 409)
        if failure == "collision":
            assert occupied.read_bytes() == b"other"
        assert (tmp_path / "a.mp4").exists() and not (tmp_path / "b.mp4").exists()
        assert video.name == "a.mp4"
    assert second.exists() and (tmp_path / "a.jpg").exists() and not (tmp_path / "b.jpg").exists()
    assert image.name == "a.jpg"


@pytest.mark.skipif(not WINDOWS, reason="需要 Windows 文件共享锁")
@pytest.mark.parametrize("release", [True, False])
async def test_rename_while_preview_is_closing(repo: Repo, tmp_path: Path, monkeypatch, release: bool):
    """预览延迟关闭时自动重试，持续占用时保留原文件与索引。"""
    from app.api import routes
    from app.api.models import FileRenameRequestDTO

    source = _make_file(tmp_path, "a.mp4")
    target = tmp_path / "b.mp4"
    file_id = _index(repo, source).id
    repo.session.commit()
    payload = FileRenameRequestDTO(new_name=target.name)
    waits = []
    with source.open("rb") as preview:
        def wait(delay: float) -> None:
            """用首次退避模拟浏览器断开流，避免测试依赖线程调度。"""
            waits.append(delay)
            if release:
                preview.close()

        monkeypatch.setattr(routes, "time", SimpleNamespace(sleep=wait))
        if release:
            result = await routes.rename_file(file_id, payload, repo=repo)
            assert len(waits) == 1 and result.id == file_id
            assert target.read_bytes() == b"x" and not source.exists()
        else:
            with pytest.raises(HTTPException) as error:
                await routes.rename_file(file_id, payload, repo=repo)
            assert error.value.status_code == 409 and 0 < sum(waits) < 1
            assert source.read_bytes() == b"x" and not target.exists()
    repo.session.expire_all()
    assert Path(repo.get_file_by_id(file_id).path) == (target if release else source)


@pytest.mark.skipif(not WINDOWS, reason="Windows 改名不覆盖已有目标")
async def test_rename_preserves_concurrent_target(repo: Repo, tmp_path: Path, monkeypatch):
    """检查后才出现的同名文件不能被重试或失败补偿删除。"""
    from app.api import routes
    from app.api.models import FileRenameRequestDTO

    source = _make_file(tmp_path, "a.mp4")
    target = tmp_path / "b.mp4"
    file_id = _index(repo, source).id
    repo.session.commit()
    original = Path.rename

    def create_before_rename(path: Path, dest: Path) -> Path:
        """模拟另一个进程抢先创建目标文件。"""
        dest.write_bytes(b"other")
        return original(path, dest)

    monkeypatch.setattr(Path, "rename", create_before_rename)
    monkeypatch.setattr(routes, "time", SimpleNamespace(sleep=lambda _: pytest.fail("非共享冲突不应重试")))
    with pytest.raises(HTTPException) as error:
        await routes.rename_file(file_id, FileRenameRequestDTO(new_name=target.name), repo=repo)
    assert isinstance(error.value.__cause__, FileExistsError)
    assert source.read_bytes() == b"x" and target.read_bytes() == b"other"


# ---------------------------------------------------------------- C5 大小写改名补偿


@pytest.mark.skipif(not WINDOWS, reason="需要大小写不敏感的文件系统")
def test_case_only_rename_compensation_keeps_the_file(repo: Repo, tmp_path: Path):
    """只改大小写的改名之后某一步失败，补偿改回原名，绝不删除文件。"""
    from app.services.file_operations import filesystem_transaction

    folder = tmp_path / "photos"
    folder.mkdir()
    source = folder / "photo.jpg"
    source.write_bytes(b"precious")
    target = folder / "PHOTO.jpg"

    with pytest.raises(ValueError, match="写库失败"):
        with filesystem_transaction(repo) as changes:
            changes.append((source, target))
            os.rename(source, target)
            raise ValueError("写库失败")

    assert [p.name for p in folder.iterdir()] == ["photo.jpg"]
    assert source.read_bytes() == b"precious"


# ---------------------------------------------------------------- 回收站


class _FakeShell32:
    """替身 shell32：只记录 SHFileOperationW 收到的参数，不删除任何东西。"""

    def __init__(self):
        self.calls = []

        def operate(ref):
            """记录 SHFILEOPSTRUCTW 的内容并返回成功。"""
            operation = ref._obj
            self.calls.append({"pFrom": operation.pFrom, "fFlags": operation.fFlags, "wFunc": operation.wFunc})
            return 0

        self.SHFileOperationW = operate


class _FakeWindll:
    """只替换 shell32；kernel32 仍用真实的。"""

    def __init__(self, shell32):
        self.shell32 = shell32
        self.kernel32 = ctypes.windll.kernel32


def test_network_paths_are_refused(monkeypatch):
    """UNC 路径没有回收站，删除前就拒绝。"""
    from app.services import file_operations as fo

    monkeypatch.setattr(fo.platform, "system", lambda: "Windows")
    with pytest.raises(OSError, match="没有回收站"):
        fo.ensure_recyclable(r"\\server\share\movie.mkv")


@pytest.mark.skipif(not WINDOWS, reason="GetDriveTypeW 只在 Windows 上可用")
def test_removable_drive_is_refused_and_file_kept(monkeypatch, tmp_path: Path):
    """可移动盘（U 盘、SD 卡）上的项目拒绝删除，文件原样保留。"""
    from app.services import file_operations as fo

    item = tmp_path / "clip.mp4"
    item.write_bytes(b"x")
    shell = _FakeShell32()
    monkeypatch.setattr(fo.ctypes, "windll", _FakeWindll(shell))  # 万一回归也不会真的进回收站
    monkeypatch.setattr(fo, "_windows_drive_type", lambda path: 2)  # DRIVE_REMOVABLE
    with pytest.raises(OSError, match="没有回收站"):
        fo.trash_path(item)
    assert item.exists()
    assert shell.calls == []


def test_local_fixed_drive_is_recyclable(monkeypatch):
    """本地固定磁盘允许进回收站（卷类型用替身，不依赖跑测试的机器）。"""
    from app.services import file_operations as fo

    monkeypatch.setattr(fo.platform, "system", lambda: "Windows")
    monkeypatch.setattr(fo, "_windows_drive_type", lambda path: fo.DRIVE_FIXED)
    fo.ensure_recyclable(r"D:\library\movie.mkv")


@pytest.mark.skipif(not WINDOWS, reason="SHFileOperationW 与目录联接只在 Windows 上可用")
def test_trash_path_sends_the_link_itself_with_backslashes(tmp_path: Path, monkeypatch):
    """送进回收站的是联接本身（不解析到目标目录），正斜杠转成反斜杠，带永久删除前询问的标志。"""
    import _winapi

    from app.services import file_operations as fo

    shell = _FakeShell32()
    monkeypatch.setattr(fo.ctypes, "windll", _FakeWindll(shell))
    monkeypatch.setattr(fo, "_windows_drive_type", lambda path: fo.DRIVE_FIXED)

    real = tmp_path / "real"
    real.mkdir()
    (real / "keep.txt").write_bytes(b"k")
    link = tmp_path / "link"
    _winapi.CreateJunction(str(real), str(link))
    try:
        posix_file = Path((real / "keep.txt").as_posix())
        for item in (link, posix_file):
            # 替身不真的删除，后置检查会报「仍存在」；这里只看传出去的参数
            with pytest.raises(OSError, match="仍存在"):
                fo.trash_path(item)
        junction_call, file_call = shell.calls
        assert junction_call["pFrom"] == str(link)
        assert file_call["pFrom"] == str(real / "keep.txt")
        assert junction_call["wFunc"] == fo.FO_DELETE
        assert junction_call["fFlags"] & fo.FOF_ALLOWUNDO
        assert junction_call["fFlags"] & fo.FOF_WANTNUKEWARNING
    finally:
        os.rmdir(link)


# ---------------------------------------------------------------- 标签包


@pytest.mark.asyncio
async def test_export_with_non_latin_workspace_name(repo: Repo, tmp_path: Path):
    """工作区与保存路径含中文时照常导出，留下的只有标签包本身。"""
    from app.api.models import TagExportRequestDTO
    from app.api.routes import export_tags

    ws = tmp_path / "影视 收藏"
    ws.mkdir()
    out = tmp_path / "导出"
    out.mkdir()
    target = out / "影视 收藏.thpack"
    result = await export_tags(TagExportRequestDTO(workspace=str(ws), target=str(target)), repo=repo)
    assert result.path == str(target)
    assert [item.name for item in out.iterdir()] == [target.name]


def test_global_plain_tags_survive_export_and_import(repo: Repo, tmp_path: Path):
    """全局普通标签随标签包导出，导入后仍是全局标签，文件关联还在。"""
    from app.services.tag_transfer import ImportPlan, commit_import, export_workspace, match_files, parse_thpack

    ws = tmp_path / "ws"
    source = _make_file(ws, "电影/花样年华.mkv", b"movie")
    row = _index(repo, source)
    rating = _tag(repo, "评级", None)
    four_star = _tag(repo, "四星", None, parent=rating)
    to_watch = _tag(repo, "待看", ws)
    row.tags = [four_star, to_watch]
    repo.session.commit()

    target = tmp_path / "out.thpack"
    export_workspace(repo, str(ws), target)
    with open(target, "rb") as stream:
        payload = parse_thpack(stream)
    by_name = {t.name: t for t in payload.tags}
    assert by_name["评级"].global_scope and by_name["四星"].global_scope
    assert not by_name["待看"].global_scope

    # 模拟换机：同一个文件出现在另一个工作区，本地没有任何标签
    ws2 = tmp_path / "ws2"
    copy = ws2 / "电影" / "花样年华.mkv"
    copy.parent.mkdir(parents=True)
    shutil.copy2(source, copy)
    for tag in list(repo.session.query(Tag)):
        repo.session.delete(tag)
    copy_row = _index(repo, copy)
    repo.session.commit()

    match = match_files(repo, payload, str(ws2))
    plan = ImportPlan(workspace=str(ws2))
    for entry in match.unique:
        plan.file_decisions[entry.exported.rel_path] = list(entry.candidates)
    commit_import(repo, payload, plan)
    repo.session.commit()
    repo.session.expire_all()

    scopes = {t.name: t.workspace for t in repo.session.query(Tag)}
    assert scopes == {"评级": None, "四星": None, "待看": ws2.as_posix()}
    linked = sorted(t.name for t in repo.get_file_by_id(copy_row.id).tags)
    assert linked == ["四星", "待看"]


def test_old_packs_without_scope_import_into_the_workspace():
    """没有 scope 字段的旧包：普通标签按工作区标签处理（兼容）。"""
    from app.services.tag_transfer import _parse_tag

    tag = _parse_tag({"export_id": "t_1", "name": "旧标签"})
    assert tag.global_scope is False


def test_import_session_claim_is_exclusive():
    """同一导入会话同时只能有一个提交在执行。"""
    from app.services.import_session import ImportSessionStore

    store = ImportSessionStore()
    token = store.create(payload=SimpleNamespace(), match=SimpleNamespace(), pack=None, target_workspace="D:/ws")
    entry, state = store.claim(token)
    assert state == "ok" and entry is not None
    assert store.claim(token) == (None, "busy")
    store.release(token)
    assert store.claim(token)[1] == "ok"
    store.discard(token)
    assert store.claim(token) == (None, "missing")


@pytest.mark.asyncio
async def test_concurrent_import_commit_is_rejected_and_failure_releases(repo: Repo, monkeypatch):
    """提交进行中再提交返回 409；提交失败后会话放回，可以重试。"""
    from app.api import routes
    from app.api.models import ImportCommitRequestDTO
    from app.services.import_session import get_import_store
    from app.services.tag_transfer import MatchResult

    store = get_import_store()
    payload = SimpleNamespace(tags=(), files=(), folder_covers=())
    token = store.create(payload=payload, match=MatchResult(), pack=None, target_workspace="D:/ws")
    try:
        store.claim(token)
        with pytest.raises(HTTPException) as busy:
            await routes.import_commit(ImportCommitRequestDTO(token=token), repo=repo)
        assert busy.value.status_code == 409
        store.release(token)

        def fail(*args, **kwargs):
            """模拟裁决不合法。"""
            raise ValueError("裁决不合法")

        monkeypatch.setattr(routes, "commit_import", fail)
        with pytest.raises(HTTPException) as bad:
            await routes.import_commit(ImportCommitRequestDTO(token=token), repo=repo)
        assert bad.value.status_code == 400
        assert store.claim(token)[1] == "ok"
    finally:
        store.discard(token)


# ---------------------------------------------------------------- 接口


@pytest.mark.asyncio
async def test_media_info_database_work_runs_off_the_event_loop(repo: Repo, tmp_path: Path, monkeypatch):
    """media-info 的数据库读写不在事件循环线程里执行。"""
    import app.utils.media_info as media_info
    from app.api.routes import get_file_media_info

    video = _make_file(tmp_path, "clip.mp4")
    row = _index(repo, video)
    repo.session.commit()

    loop_thread = threading.get_ident()
    seen: list[int] = []
    original_get, original_update = repo.get_file_by_id, repo.update_media_info

    def tracked_get(file_id):
        """记录读取所在的线程。"""
        seen.append(threading.get_ident())
        return original_get(file_id)

    def tracked_update(*args, **kwargs):
        """记录写回所在的线程。"""
        seen.append(threading.get_ident())
        return original_update(*args, **kwargs)

    monkeypatch.setattr(repo, "get_file_by_id", tracked_get)
    monkeypatch.setattr(repo, "update_media_info", tracked_update)
    monkeypatch.setattr(media_info, "extract_media_info",
                        lambda path: media_info.MediaInfoResult(duration=12.5, width=640, height=360, bitrate=1000))

    result = await get_file_media_info(row.id, repo=repo)
    assert result.duration == 12.5
    assert len(seen) == 2
    assert loop_thread not in seen


@pytest.mark.asyncio
async def test_unhandled_error_returns_json_500_with_cors_header():
    """未捕获异常经兜底中间件变成 JSON 500，并带上 CORS 头（前端不再误判为网络错误）。"""
    from app.main import app
    from app.security import SESSION_TOKEN

    async def boom():
        """必然出错的临时路由。"""
        raise RuntimeError("boom")

    app.add_api_route("/api/__test_boom", boom)
    try:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            response = await client.get(
                "/api/__test_boom",
                headers={"Authorization": f"Bearer {SESSION_TOKEN}", "Origin": "http://localhost:5173"},
            )
    finally:
        app.router.routes.pop()
    assert response.status_code == 500
    assert response.json() == {"detail": "Internal Server Error"}
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"


@pytest.mark.asyncio
async def test_auth_rejections_carry_cors_headers():
    """跨源的 401 也带 CORS 头：前端能看到 401 并换凭据重发，而不是当成网络错误。"""
    from app.main import app

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
        stale = await client.post(
            "/api/tags/batch-assign",
            json={"file_ids": [], "tag_ids": []},
            headers={"Authorization": "Bearer stale-token", "Origin": "http://tauri.localhost"},
        )
        preflight = await client.options(
            "/api/tags/batch-assign",
            headers={"Origin": "http://tauri.localhost", "Access-Control-Request-Method": "POST",
                     "Access-Control-Request-Headers": "authorization,content-type"},
        )
        untrusted = await client.get("/api/health", headers={"Origin": "https://evil.example"})
    assert stale.status_code == 401
    assert stale.headers["access-control-allow-origin"] == "http://tauri.localhost"
    assert preflight.status_code == 200
    assert untrusted.status_code == 403
    assert "access-control-allow-origin" not in untrusted.headers


def test_app_version_has_a_single_source(monkeypatch):
    """版本号优先取 Rust 端传入的环境变量，独立运行时取 pyproject.toml。"""
    from app.version import get_app_version

    monkeypatch.setenv("TAGHIVE_APP_VERSION", "9.9.9")
    assert get_app_version() == "9.9.9"
    monkeypatch.delenv("TAGHIVE_APP_VERSION")
    pyproject = (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text(encoding="utf-8")
    expected = re.search(r'^version\s*=\s*"([^"]+)"', pyproject, re.MULTILINE).group(1)
    assert get_app_version() == expected
