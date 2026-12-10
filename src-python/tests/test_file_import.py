"""外部粘贴按路径复制/移动的测试：展开清单、复制改名与保留修改时间、移动入库与保留标签、
跨盘写满、链接与整个磁盘的拒绝、复制取消。"""

from __future__ import annotations

import asyncio
import errno
import os
import shutil
import threading
from pathlib import Path

import pytest

from app.api import file_import
from app.core.indexer import build_file_meta
from app.db import Repo
from app.db.models import Tag
from app.utils.ignore import UPLOAD_PART_SUFFIX

# 未被替换的原函数：测试前端带来的工作区清单时用
_REAL_REGISTERED_WORKSPACES = file_import._registered_workspaces


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    """建一个空的工作区目录。

    Returns:
        工作区根目录
    """
    root = tmp_path / "workspace"
    root.mkdir()
    return root


@pytest.fixture
def outside(tmp_path: Path) -> Path:
    """建一个不属于任何工作区的外部目录。

    Returns:
        外部目录
    """
    root = tmp_path / "outside"
    root.mkdir()
    return root


@pytest.fixture
def registered(monkeypatch: pytest.MonkeyPatch, workspace: Path) -> list[Path]:
    """把 workspace 登记为工作区（替代 WebSocket 订阅）。

    Returns:
        已登记的工作区列表，测试里可以再往里加
    """
    roots = [workspace]
    monkeypatch.setattr(file_import, "_registered_workspaces", lambda extra=(): list(roots))
    return roots


@pytest.fixture
def client(tmp_db: Path, registered):
    """只挂外部粘贴路由的测试客户端，数据库用临时库。

    Yields:
        TestClient
    """
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(file_import.router)
    with TestClient(app) as test_client:
        yield test_client


def _write(path: Path, content: bytes = b"x") -> Path:
    """建文件（含父目录）。

    Args:
        path: 文件路径
        content: 文件内容

    Returns:
        文件路径
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def _names(directory: Path) -> list[str]:
    """目录下的项目名，按名称排序。"""
    return sorted(entry.name for entry in directory.iterdir())


class TestPlan:
    """POST /api/files/import/plan。"""

    def test_expands_folders_with_empty_dirs_and_missing(self, client, repo: Repo, workspace: Path, outside: Path):
        """目录逐级展开（含空目录），顶层文件 dir 为空，不存在的列进 missing，临时文件跳过。"""
        album = outside / "相册"
        _write(album / "a.jpg", b"aa")
        _write(album / "2024" / "b.jpg", b"bbb")
        (album / "空").mkdir()
        _write(album / f"x{UPLOAD_PART_SUFFIX}")
        loose = _write(outside / "单个.txt", b"1234")
        indexed = _write(workspace / "已入库.txt")
        row = repo.upsert_file(build_file_meta(indexed))
        repo.session.commit()
        ghost = outside / "不存在.txt"

        response = client.post("/api/files/import/plan", json={
            "sources": [str(album), str(loose), str(indexed), str(ghost)],
        })

        assert response.status_code == 200
        data = response.json()
        assert [(item["name"], item["kind"]) for item in data["items"]] == [
            ("相册", "folder"), ("单个.txt", "file"), ("已入库.txt", "file"),
        ]
        assert data["items"][0]["workspace"] is None
        assert data["items"][1]["file_id"] is None
        assert data["items"][2]["file_id"] == row.id
        assert data["items"][2]["workspace"] == workspace.as_posix()
        assert sorted(data["folders"]) == ["相册", "相册/2024", "相册/空"]
        files = {(item["dir"], item["name"]): item for item in data["files"]}
        assert set(files) == {("相册", "a.jpg"), ("相册/2024", "b.jpg"), ("", "单个.txt"), ("", "已入库.txt")}
        assert files[("相册/2024", "b.jpg")]["size"] == 3
        assert files[("", "单个.txt")]["source"] == loose.as_posix()
        assert files[("", "单个.txt")]["modified_ms"] == os.stat(loose).st_mtime_ns // 1_000_000
        assert data["missing"] == [ghost.as_posix()]
        assert data["unreadable"] == 0


class TestCopy:
    """POST /api/files/import/copy。"""

    def test_copies_with_rename_and_keeps_mtime(self, client, repo: Repo, workspace: Path, outside: Path):
        """同名时改名「名称 (1).ext」，保留修改时间，源文件不动，入库且不留临时文件。"""
        source = _write(outside / "照片.jpg", b"new")
        os.utime(source, (1_600_000_000, 1_600_000_000))
        _write(workspace / "照片.jpg", b"old")

        response = client.post("/api/files/import/copy", json={
            "root_path": str(workspace), "target_dir": str(workspace), "source": str(source),
        })

        assert response.status_code == 200
        copied = workspace / "照片 (1).jpg"
        assert response.json()["path"] == copied.as_posix()
        assert copied.read_bytes() == b"new"
        assert abs(copied.stat().st_mtime - 1_600_000_000) < 0.01
        assert source.read_bytes() == b"new"
        assert _names(workspace) == ["照片 (1).jpg", "照片.jpg"]
        assert repo.get_file_by_path(copied.as_posix()) is not None

    def test_missing_source_is_400(self, client, workspace: Path, outside: Path):
        """源不存在返回 400（不是 404，前端把 404 当致命错误），不留临时文件。"""
        response = client.post("/api/files/import/copy", json={
            "root_path": str(workspace), "target_dir": str(workspace), "source": str(outside / "无.txt"),
        })

        assert response.status_code == 400
        assert _names(workspace) == []

    def test_directory_source_is_400(self, client, workspace: Path, outside: Path):
        """源是目录时返回 400。"""
        response = client.post("/api/files/import/copy", json={
            "root_path": str(workspace), "target_dir": str(workspace), "source": str(outside),
        })

        assert response.status_code == 400

    def test_missing_target_is_404(self, client, workspace: Path, outside: Path):
        """目标目录不存在返回 404。"""
        source = _write(outside / "a.txt")
        response = client.post("/api/files/import/copy", json={
            "root_path": str(workspace), "target_dir": str(workspace / "无"), "source": str(source),
        })

        assert response.status_code == 404


class TestMove:
    """POST /api/files/import/move。"""

    def _move(self, client, workspace: Path, target: Path, source: Path):
        """调用移动接口。"""
        return client.post("/api/files/import/move", json={
            "root_path": str(workspace), "target_dir": str(target), "source": str(source),
        })

    def test_outside_file_is_moved_and_indexed(self, client, repo: Repo, workspace: Path, outside: Path):
        """工作区外的文件移进来后入库，同名时改名。"""
        source = _write(outside / "a.txt", b"new")
        _write(workspace / "a.txt", b"old")

        response = self._move(client, workspace, workspace, source)

        assert response.status_code == 200
        moved = workspace / "a (1).txt"
        assert response.json() == {"moved_files": 1, "target_path": moved.as_posix(), "skipped": False}
        assert not source.exists()
        assert moved.read_bytes() == b"new"
        assert repo.get_file_by_path(moved.as_posix()) is not None

    def test_outside_folder_is_moved_and_indexed(self, client, repo: Repo, workspace: Path, outside: Path):
        """工作区外的目录整棵移进来，里面的文件全部入库，空目录也在。"""
        album = outside / "相册"
        _write(album / "a.jpg")
        _write(album / "sub" / "b.jpg")
        (album / "空").mkdir()

        response = self._move(client, workspace, workspace, album)

        assert response.status_code == 200
        data = response.json()
        assert data["moved_files"] == 2
        assert data["target_path"] == (workspace / "相册").as_posix()
        assert not album.exists()
        assert (workspace / "相册" / "空").is_dir()
        for rel in ("a.jpg", "sub/b.jpg"):
            assert repo.get_file_by_path((workspace / "相册" / rel).as_posix()) is not None

    def test_indexed_file_keeps_id_and_tags(self, client, repo: Repo, tmp_path: Path, workspace: Path, registered):
        """已入库文件走应用内移动：文件 id 与标签保留，跨工作区时剥离旧工作区标签。"""
        other = tmp_path / "other"
        registered.append(other)
        source = _write(other / "a.jpg")
        row = repo.upsert_file(build_file_meta(source))
        global_tag = Tag(name="全局", workspace=None)
        foreign_tag = Tag(name="旧工作区", workspace=other.as_posix())
        repo.session.add_all([global_tag, foreign_tag])
        repo.session.flush()
        row.tags = [global_tag, foreign_tag]
        repo.session.commit()
        file_id = row.id

        response = self._move(client, workspace, workspace, source)

        assert response.status_code == 200
        assert response.json()["target_path"] == (workspace / "a.jpg").as_posix()
        repo.session.expire_all()
        moved = repo.get_file_by_id(file_id)
        assert moved is not None and moved.path == (workspace / "a.jpg").as_posix()
        assert [tag.name for tag in moved.tags] == ["全局"]

    def test_workspace_folder_keeps_ids_and_indexes_new_files(self, client, repo: Repo, workspace: Path):
        """工作区里的目录：已入库文件保留 id 与标签，还没入库的文件一并入库。"""
        source_dir = workspace / "src"
        target = workspace / "dst"
        target.mkdir()
        known = _write(source_dir / "known.jpg")
        _write(source_dir / "new.jpg")
        row = repo.upsert_file(build_file_meta(known))
        tag = Tag(name="保留", workspace=workspace.as_posix())
        repo.session.add(tag)
        repo.session.flush()
        row.tags = [tag]
        repo.session.commit()
        file_id = row.id

        response = self._move(client, workspace, target, source_dir)

        assert response.status_code == 200
        assert response.json()["moved_files"] == 2
        repo.session.expire_all()
        moved = repo.get_file_by_id(file_id)
        assert moved.path == (target / "src" / "known.jpg").as_posix()
        assert [t.name for t in moved.tags] == ["保留"]
        assert repo.get_file_by_path((target / "src" / "new.jpg").as_posix()) is not None

    def test_folder_into_itself_is_400(self, client, workspace: Path):
        """目录不能移进自身或子孙目录。"""
        source_dir = workspace / "src"
        inner = source_dir / "inner"
        inner.mkdir(parents=True)

        response = self._move(client, workspace, inner, source_dir)

        assert response.status_code == 400
        assert inner.is_dir()

    def test_same_directory_is_skipped(self, client, workspace: Path):
        """源本来就在目标目录里时跳过，不改名。"""
        source = _write(workspace / "a.txt")

        response = self._move(client, workspace, workspace, source)

        assert response.status_code == 200
        assert response.json() == {"moved_files": 0, "target_path": source.as_posix(), "skipped": True}
        assert _names(workspace) == ["a.txt"]

    def test_missing_source_is_400(self, client, workspace: Path, outside: Path):
        """源不存在返回 400。"""
        response = self._move(client, workspace, workspace, outside / "无.txt")

        assert response.status_code == 400

    def test_folder_containing_workspace_is_400(self, client, tmp_path: Path, workspace: Path, registered):
        """含已登记工作区的目录不能移动。"""
        holder = tmp_path / "holder"
        registered.append(holder / "ws2")
        (holder / "ws2").mkdir(parents=True)

        response = self._move(client, workspace, workspace, holder)

        assert response.status_code == 400
        assert (holder / "ws2").is_dir()


def _make_dir_link(link: Path, target: Path) -> None:
    """建一个指向 target 的目录链接：优先符号链接，没有权限时改用目录联接（junction）。

    Args:
        link: 要建的链接路径
        target: 链接指向的目录
    """
    try:
        os.symlink(target, link, target_is_directory=True)
        return
    except (OSError, NotImplementedError):
        pass
    try:
        import _winapi
    except ImportError:
        pytest.skip("无法创建目录链接")
    _winapi.CreateJunction(str(target), str(link))


class TestPlanUnreadable:
    """plan 对读不了的顶层源与整个磁盘的计数。"""

    def test_top_level_link_counts_as_top_unreadable(self, client, outside: Path, tmp_path: Path):
        """顶层源是链接计入 top_unreadable；目录里面的链接只计入 unreadable。"""
        real = tmp_path / "real"
        real.mkdir()
        top_link = outside / "顶层链接"
        _make_dir_link(top_link, real)
        album = outside / "相册"
        _write(album / "a.jpg")
        _make_dir_link(album / "内部链接", real)

        response = client.post("/api/files/import/plan", json={"sources": [str(top_link), str(album)]})

        assert response.status_code == 200
        data = response.json()
        assert [item["name"] for item in data["items"]] == ["相册"]
        assert data["unreadable"] == 2
        assert data["top_unreadable"] == 1

    def test_drive_root_is_skipped(self, client, tmp_path: Path):
        """源是盘符根目录时不展开，计入 unreadable 与 top_unreadable。"""
        drive_root = Path(tmp_path.anchor)

        response = client.post("/api/files/import/plan", json={"sources": [str(drive_root)]})

        assert response.status_code == 200
        data = response.json()
        assert data["items"] == [] and data["files"] == [] and data["folders"] == []
        assert data["unreadable"] == 1
        assert data["top_unreadable"] == 1

    def test_drive_root_detection(self):
        """盘符根与 UNC 共享根都按整个磁盘处理，普通目录不算。"""
        assert file_import._is_drive_root(Path("C:/"))
        assert file_import._is_drive_root(Path("//server/share/"))
        assert not file_import._is_drive_root(Path("C:/相册"))
        assert not file_import._is_drive_root(Path("//server/share/相册"))


class TestCopyCancel:
    """复制中途取消（客户端断开）。"""

    def test_copy_stops_and_removes_temp_when_cancelled(self, outside: Path, workspace: Path):
        """取消标记已设置时复制函数抛出，且不留临时文件。"""
        source = _write(outside / "a.bin", b"x" * 1024)
        temp_path = workspace / f"t{UPLOAD_PART_SUFFIX}"
        cancelled = threading.Event()
        cancelled.set()

        with pytest.raises(file_import._CopyCancelled):
            file_import._copy_to_temp(source, temp_path, cancelled)

        assert not temp_path.exists()
        assert _names(workspace) == []

    def test_commit_skipped_when_cancelled(self, workspace: Path):
        """复制完成后才取消时也不改名入库。"""
        temp_path = _write(workspace / f"t{UPLOAD_PART_SUFFIX}", b"x")
        cancelled = threading.Event()
        cancelled.set()

        with pytest.raises(file_import._CopyCancelled):
            file_import._commit_unless_cancelled(temp_path, workspace, "a.bin", 0, cancelled)

        assert _names(workspace) == [temp_path.name]

    def test_endpoint_returns_499_without_indexing(
        self, client, repo: Repo, monkeypatch: pytest.MonkeyPatch, outside: Path, workspace: Path
    ):
        """接口发现已断开时返回 499：不入库，不留临时文件与正式文件，不广播。"""

        def disconnected(request, cancelled):
            """模拟一开始就断开的客户端。"""
            cancelled.set()
            return asyncio.sleep(0)

        notices: list[bool] = []
        monkeypatch.setattr(file_import, "_watch_disconnect", disconnected)
        monkeypatch.setattr(file_import, "_notify_tree_changed_soon", lambda: notices.append(True))
        source = _write(outside / "a.bin", b"data")

        response = client.post("/api/files/import/copy", json={
            "root_path": str(workspace), "target_dir": str(workspace), "source": str(source),
        })

        assert response.status_code == 499
        assert _names(workspace) == []
        assert repo.get_file_by_path((workspace / "a.bin").as_posix()) is None
        assert notices == []
        assert source.read_bytes() == b"data"

    def test_watcher_sets_event_on_disconnect(self, monkeypatch: pytest.MonkeyPatch):
        """监视任务在客户端断开后设置取消标记。"""

        class FakeRequest:
            """前两次检查仍连着，第三次断开。"""

            def __init__(self) -> None:
                """初始化检查次数。"""
                self.calls = 0

            async def is_disconnected(self) -> bool:
                """返回是否已断开。"""
                self.calls += 1
                return self.calls >= 3

        monkeypatch.setattr(file_import, "DISCONNECT_POLL_SECONDS", 0.01)
        cancelled = threading.Event()
        request = FakeRequest()

        asyncio.run(asyncio.wait_for(file_import._watch_disconnect(request, cancelled), timeout=5))

        assert cancelled.is_set()
        assert request.calls == 3


class TestMoveSafety:
    """移动：跨盘写满、目录内含链接、整个磁盘。"""

    def _move(self, client, workspace: Path, target: Path, source: Path):
        """调用移动接口。"""
        return client.post("/api/files/import/move", json={
            "root_path": str(workspace), "target_dir": str(target), "source": str(source),
        })

    @staticmethod
    def _simulate_cross_device(monkeypatch: pytest.MonkeyPatch, source: Path) -> None:
        """让源目录的改名报 EXDEV，迫使 shutil.move 走 copytree + rmtree（模拟跨盘）。

        Args:
            monkeypatch: pytest 的 monkeypatch
            source: 要模拟跨盘的源目录
        """
        real_rename = os.rename

        def fake_rename(src, dst, *args, **kwargs):
            """源目录改名时报跨盘错误，其余照常。"""
            if Path(src) == source:
                raise OSError(errno.EXDEV, "跨盘", str(src))
            return real_rename(src, dst, *args, **kwargs)

        monkeypatch.setattr(os, "rename", fake_rename)

    def test_cross_device_disk_full_is_507_and_rolls_back(
        self, client, repo: Repo, monkeypatch: pytest.MonkeyPatch, workspace: Path, outside: Path
    ):
        """跨盘移动目录时目标盘写满：立即中断返回 507，源目录完好，目标不留残留，不入库。"""
        album = outside / "相册"
        _write(album / "a.jpg", b"aaa")
        _write(album / "b.jpg", b"bbb")
        _write(album / "c.jpg", b"ccc")
        self._simulate_cross_device(monkeypatch, album)

        real_copy2 = shutil.copy2
        calls: list[str] = []

        def full_copy2(src, dst, *args, **kwargs):
            """第二个文件写一半时磁盘写满。"""
            calls.append(Path(src).name)
            if len(calls) == 2:
                Path(dst).write_bytes(b"b")
                raise OSError(errno.ENOSPC, "磁盘已满", str(dst))
            return real_copy2(src, dst, *args, **kwargs)

        monkeypatch.setattr(shutil, "copy2", full_copy2)

        response = self._move(client, workspace, workspace, album)

        assert response.status_code == 507
        # 写满后不再复制剩下的文件
        assert len(calls) == 2
        assert {name: (album / name).read_bytes() for name in ("a.jpg", "b.jpg", "c.jpg")} == {
            "a.jpg": b"aaa", "b.jpg": b"bbb", "c.jpg": b"ccc",
        }
        assert not (workspace / "相册").exists()
        assert repo.get_file_by_path((workspace / "相册" / "a.jpg").as_posix()) is None

    def test_move_folder_into_keeps_enospc_as_cause(
        self, repo: Repo, monkeypatch: pytest.MonkeyPatch, workspace: Path, outside: Path
    ):
        """/api/folders/move 共用的 move_folder_into：仍报 500，__cause__ 是 ENOSPC 的 OSError。"""
        from fastapi import HTTPException

        from app.api.routes import move_folder_into

        album = outside / "相册"
        _write(album / "a.jpg", b"aaa")
        self._simulate_cross_device(monkeypatch, album)

        def full_copy2(src, dst, *args, **kwargs):
            """任何文件都写满。"""
            raise OSError(errno.ENOSPC, "磁盘已满", str(dst))

        monkeypatch.setattr(shutil, "copy2", full_copy2)

        with pytest.raises(HTTPException) as caught:
            move_folder_into(repo, album, workspace, workspace.as_posix())

        assert caught.value.status_code == 500
        assert isinstance(caught.value.__cause__, OSError)
        assert caught.value.__cause__.errno == errno.ENOSPC
        assert (album / "a.jpg").read_bytes() == b"aaa"
        assert not (workspace / "相册").exists()

    def test_cross_device_move_still_works(
        self, client, repo: Repo, monkeypatch: pytest.MonkeyPatch, workspace: Path, outside: Path
    ):
        """跨盘移动（无链接、空间够）照常完成并入库。"""
        album = outside / "相册"
        _write(album / "a.jpg", b"aaa")
        _write(album / "sub" / "b.jpg", b"bbb")
        self._simulate_cross_device(monkeypatch, album)

        response = self._move(client, workspace, workspace, album)

        assert response.status_code == 200
        assert response.json()["moved_files"] == 2
        assert not album.exists()
        assert (workspace / "相册" / "sub" / "b.jpg").read_bytes() == b"bbb"
        assert repo.get_file_by_path((workspace / "相册" / "a.jpg").as_posix()) is not None

    def test_folder_containing_link_is_400(self, client, workspace: Path, outside: Path, tmp_path: Path):
        """目录里任一层有链接或 junction 时拒绝移动，源目录与链接目标都不动。"""
        real = tmp_path / "real"
        _write(real / "secret.txt")
        album = outside / "相册"
        _write(album / "a.jpg")
        (album / "sub").mkdir()
        _make_dir_link(album / "sub" / "链接", real)

        response = self._move(client, workspace, workspace, album)

        assert response.status_code == 400
        assert response.json()["detail"] == "目录内含链接，不支持移动"
        assert (album / "a.jpg").exists()
        assert (real / "secret.txt").exists()
        assert not (workspace / "相册").exists()

    def test_drive_root_is_400(self, client, workspace: Path, tmp_path: Path):
        """源是盘符根目录时拒绝移动。"""
        response = self._move(client, workspace, workspace, Path(tmp_path.anchor))

        assert response.status_code == 400
        assert response.json()["detail"] == "不支持移动整个磁盘"


class TestReviewFixes:
    """复审确认的问题：工作区判定合并前端清单、同名顶层目录分开展开。"""

    def test_workspaces_from_request_used_when_not_watching(
        self, client, monkeypatch: pytest.MonkeyPatch, workspace: Path, outside: Path,
    ):
        """后端没有监听任何目录时，按请求带来的工作区清单标出所在工作区，并拒绝移动含工作区的目录。"""
        monkeypatch.setattr(file_import, "_registered_workspaces", _REAL_REGISTERED_WORKSPACES)
        parent = outside / "上级"
        nested = parent / "另一个工作区"
        inner = _write(nested / "a.txt")

        plan = client.post("/api/files/import/plan", json={
            "sources": [str(inner)], "workspaces": [nested.as_posix()],
        })
        assert plan.status_code == 200
        assert plan.json()["items"][0]["workspace"] == nested.as_posix()

        response = client.post("/api/files/import/move", json={
            "root_path": str(workspace), "target_dir": str(workspace), "source": str(parent),
            "workspaces": [workspace.as_posix(), nested.as_posix()],
        })
        assert response.status_code == 400
        assert parent.is_dir() and inner.is_file()
        assert _names(workspace) == []

    def test_same_named_folders_get_distinct_prefixes(self, client, outside: Path):
        """来自不同位置的同名顶层目录展开成不同前缀，文件不会混进同一个目录。"""
        first = outside / "甲" / "相册"
        second = outside / "乙" / "相册"
        _write(first / "a.jpg")
        _write(second / "b.jpg")
        (second / "空").mkdir()

        response = client.post("/api/files/import/plan", json={"sources": [str(first), str(second)]})

        assert response.status_code == 200
        data = response.json()
        assert [item["name"] for item in data["items"]] == ["相册", "相册"]
        assert sorted(data["folders"]) == ["相册", "相册 (1)", "相册 (1)/空"]
        assert {(item["dir"], item["name"]) for item in data["files"]} == {("相册", "a.jpg"), ("相册 (1)", "b.jpg")}

    def test_unique_folder_names_skip_taken_names(self):
        """改名时跳过已被别的顶层源占用的名字，大小写不同也算重名。"""
        names = file_import._unique_folder_names(["C:/x/A", "C:/y/a", "C:/z/A (1)"])
        assert names == {"C:/x/A": "A", "C:/y/a": "a (2)", "C:/z/A (1)": "A (1)"}
