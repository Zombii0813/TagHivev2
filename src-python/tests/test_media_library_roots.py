"""媒体库范围目录跟随应用内的目录移动与删除。

Repo 层的用例用假路径直接调 relocate_library_roots / drop_library_roots_within；
接口层的用例在 tmp_path 的子目录里造真实目录，走 move_folder / delete_folder。
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from app.api import library as library_api
from app.api import routes
from app.api import websocket
from app.api.models import (
    FileCopyRequestDTO,
    FileMoveRequestDTO,
    FolderCopyRequestDTO,
    FolderDeleteRequestDTO,
    FolderMoveRequestDTO,
    LibrarySummaryRequestDTO,
    MediaLibraryUpdateDTO,
)
from app.core.indexer import build_file_meta
from app.db import Repo
from app.db.models import File, MediaLibraryRoot, Tag
from tests.conftest import make_meta
from tests.media_library_helpers import WS, add_facet, add_file, add_tag

OTHER_WS = "E:/films"


def _library(repo: Repo, name: str, roots: list[str], facets: tuple[Tag, ...] = ()) -> int:
    """直接经 Repo 建一个只收视频的媒体库并提交，返回它的 ID。"""
    library = repo.create_media_library(name, roots, "poster", ["video"], None, [facet.id for facet in facets])
    repo.session.commit()
    return int(library.id)


def _roots(repo: Repo, library_id: int) -> list[str]:
    """读回一个媒体库现在的范围目录。"""
    return repo.get_library_roots_map([library_id])[library_id]


def _root_rows(repo: Repo, library_id: int) -> int:
    """media_library_roots 里某个库的行数。"""
    return repo.session.execute(
        select(func.count()).select_from(MediaLibraryRoot).where(MediaLibraryRoot.library_id == library_id)
    ).scalar()


def _make_file(root: Path, rel: str, content: bytes = b"x") -> Path:
    """在磁盘上创建真实文件（含父目录），返回其路径。"""
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def _index(repo: Repo, path: Path) -> File:
    """把磁盘文件登记入库，返回 File 记录。"""
    return repo.upsert_file(build_file_meta(path))


async def _total(repo: Repo, library_id: int) -> int:
    """媒体库不带条件时的条目总数。"""
    summary = await library_api.get_library_summary(library_id, LibrarySummaryRequestDTO(), repo=repo)
    return summary.total


async def _status(awaitable) -> int:
    """等待一次预期失败的调用，返回它的 HTTP 状态码。"""
    with pytest.raises(HTTPException) as error:
        await awaitable
    return error.value.status_code


@pytest.fixture
def notified(monkeypatch: pytest.MonkeyPatch) -> list[list[int]]:
    """记录接口发出的媒体库清单变更通知（每次调用的 library_ids）。"""
    calls: list[list[int]] = []
    monkeypatch.setattr(routes, "schedule_libraries_changed", calls.append)
    return calls


# ---------- Repo 层：目录移动 ----------


class TestRelocate:
    """relocate_library_roots：范围目录跟着被移动的目录走。"""

    def test_rewrites_root_and_descendants(self, repo: Repo):
        """等于被移动目录或在其下的范围换成新前缀，名字相近的兄弟目录与先后顺序不受影响。"""
        first = _library(repo, "电影", [f"{WS}/movies", OTHER_WS])
        second = _library(repo, "新片", [f"{WS}/movies/2024", f"{WS}/moviesX"])

        changed = repo.relocate_library_roots(f"{WS}/movies", f"{WS}/archive/movies")
        repo.session.commit()

        assert changed == [first, second]
        assert _roots(repo, first) == [f"{WS}/archive/movies", OTHER_WS]
        assert _roots(repo, second) == [f"{WS}/archive/movies/2024", f"{WS}/moviesX"]

    def test_leaves_ancestor_and_unrelated_roots(self, repo: Repo):
        """包住被移动目录的上级范围、与它无关的范围都原样不动。"""
        ancestor = _library(repo, "全部", [WS])
        unrelated = _library(repo, "别处", [OTHER_WS])

        changed = repo.relocate_library_roots(f"{WS}/movies", f"{WS}/archive/movies")
        repo.session.commit()

        assert changed == []
        assert _roots(repo, ancestor) == [WS]
        assert _roots(repo, unrelated) == [OTHER_WS]

    def test_collapses_into_sibling_root(self, repo: Repo):
        """改写后被同库别的范围包住、或与之重合的，并成一条。"""
        nested = _library(repo, "并入外层", [f"{WS}/a/x", f"{WS}/b"])
        assert repo.relocate_library_roots(f"{WS}/a/x", f"{WS}/b/x") == [nested]
        repo.session.commit()
        assert _roots(repo, nested) == [f"{WS}/b"]

        # 后一条是早先留下的同名路径：移动后两条指向同一个目录
        same = _library(repo, "重合", [f"{WS}/a", f"{WS}/c/a"])
        assert repo.relocate_library_roots(f"{WS}/a", f"{WS}/c/a") == [same]
        repo.session.commit()
        assert _roots(repo, same) == [f"{WS}/c/a"]
        assert _root_rows(repo, same) == 1

    async def test_follows_across_workspaces(self, repo: Repo):
        """目录移到另一个工作区时范围跟着文件走，库里的内容不变。"""
        rows = [add_file(repo, "movies/1.mkv"), add_file(repo, "movies/sub/2.mkv")]
        library = _library(repo, "电影", [f"{WS}/movies"])
        before = await _total(repo, library)
        assert before == 2

        assert repo.relocate_library_roots(f"{WS}/movies", f"{OTHER_WS}/movies") == [library]
        for row in rows:
            moved = f"{OTHER_WS}/movies" + row.path[len(f"{WS}/movies"):]
            repo.upsert_file(make_meta(moved, type_="video"), existing_id=row.id)
        repo.session.commit()

        assert _roots(repo, library) == [f"{OTHER_WS}/movies"]
        assert await _total(repo, library) == before

    @pytest.mark.skipif(os.name != "nt", reason="只有 Windows 的路径不区分大小写")
    def test_case_insensitive_on_windows(self, repo: Repo):
        """大小写写法不同的同一个目录也认得出，范围里它之下的部分保留原来的写法。"""
        library = _library(repo, "电影", ["D:/Media/Movies", "D:/Media/Movies2"])
        nested = _library(repo, "新片", ["D:/Media/Movies/New"])

        changed = repo.relocate_library_roots("d:/media/movies", "D:/media/films")
        repo.session.commit()

        assert changed == [library, nested]
        assert _roots(repo, library) == ["D:/media/films", "D:/Media/Movies2"]
        assert _roots(repo, nested) == ["D:/media/films/New"]

    @pytest.mark.skipif(os.name != "nt", reason="Windows 会把目录名尾部的点规范化掉")
    def test_mismatched_spelling_is_left_alone(self, repo: Repo):
        """源路径规范化后与范围相同、原始写法却长度对不上时，范围原样不动，不写出拼错的路径。"""
        # 尾部多一个点：切出的后缀落在目录名中间
        one_dot = _library(repo, "一个点", [f"{WS}/movies/2024"])
        # 尾部多两个点：切出的后缀恰好以 / 开头，但少了一段
        two_dots = _library(repo, "两个点", [f"{WS}/movies/a/b"])

        assert repo.relocate_library_roots(f"{WS}/movies.", f"{WS}/films") == []
        assert repo.relocate_library_roots(f"{WS}/movies..", f"{WS}/films") == []
        repo.session.commit()

        assert _roots(repo, one_dot) == [f"{WS}/movies/2024"]
        assert _roots(repo, two_dots) == [f"{WS}/movies/a/b"]


# ---------- Repo 层：目录删除 ----------


class TestDrop:
    """drop_library_roots_within：去掉落在被删目录里的范围，媒体库保留。"""

    async def test_removes_roots_within_and_keeps_library(self, repo: Repo):
        """落在被删目录里的范围被去掉；范围删空的库还在，维度不变。"""
        genre = add_facet(repo, "类型", "category")
        actor = add_facet(repo, "演员")
        first = _library(repo, "电影", [f"{WS}/movies", OTHER_WS], (genre,))
        second = _library(repo, "新片", [f"{WS}/movies/2024"], (actor, genre))
        ancestor = _library(repo, "全部", [WS])
        sibling = _library(repo, "相近", [f"{WS}/moviesX"])

        changed = repo.drop_library_roots_within(f"{WS}/movies")
        repo.session.commit()

        assert changed == [first, second]
        assert _roots(repo, first) == [OTHER_WS]
        assert _roots(repo, second) == []
        assert _roots(repo, ancestor) == [WS]
        assert _roots(repo, sibling) == [f"{WS}/moviesX"]

        listed = {library.id: library for library in await library_api.list_libraries(repo=repo)}
        assert set(listed) == {first, second, ancestor, sibling}
        assert listed[second].roots == []
        assert listed[second].facet_ids == [actor.id, genre.id]
        assert listed[first].facet_ids == [genre.id]

    async def test_empty_scope_library_still_answers(self, repo: Repo):
        """范围为空的库照常回答计数与取值墙（都是空的），还能改名、重新选范围。"""
        genre = add_facet(repo, "类型", "category")
        action = add_tag(repo, "动作", genre, workspace=None)
        add_file(repo, "movies/2024/1.mkv", (action,))
        add_file(repo, "movies/2024/2.mkv")
        library = _library(repo, "新片", [f"{WS}/movies/2024"], (genre,))
        assert await _total(repo, library) == 2

        assert repo.drop_library_roots_within(f"{WS}/movies") == [library]
        repo.session.commit()

        summary = await library_api.get_library_summary(library, LibrarySummaryRequestDTO(), repo=repo)
        assert (summary.total, summary.unsorted) == (0, 0)
        wall = await library_api.get_facet_wall(library, genre.id, repo=repo)
        assert (wall.total, wall.values) == (0, [])

        renamed = await library_api.update_library(library, MediaLibraryUpdateDTO(name="新名"), repo=repo)
        assert (renamed.name, renamed.roots) == ("新名", [])

        restored = await library_api.update_library(library, MediaLibraryUpdateDTO(roots=[WS]), repo=repo)
        assert restored.roots == [WS]
        assert await _total(repo, library) == 2


# ---------- 接口层：移动目录 ----------


class TestFolderMoveFollows:
    """move_folder：范围与文件路径在同一个事务里改写。"""

    async def test_move_folder_rewrites_scope(self, repo: Repo, tmp_path: Path, notified: list[list[int]]):
        """移动后范围指向新位置，被同库别的范围包住的并进外层；库里的内容与计数不变。"""
        ws_a, ws_b = tmp_path / "wsA", tmp_path / "wsB"
        ws_b.mkdir()
        album = ws_a / "album"
        _index(repo, _make_file(ws_a, "album/a.mp4"))
        _index(repo, _make_file(ws_a, "album/sub/b.mp4"))
        first = _library(repo, "专辑", [album.as_posix()])
        second = _library(repo, "合集", [(album / "sub").as_posix(), ws_b.as_posix()])
        # 先取一次计数，让它进缓存
        assert await _total(repo, first) == 2

        await routes.move_folder(
            FolderMoveRequestDTO(source_path=str(album), target_dir=str(ws_b)), repo=repo
        )

        assert _roots(repo, first) == [(ws_b / "album").as_posix()]
        assert _roots(repo, second) == [ws_b.as_posix()]
        assert await _total(repo, first) == 2
        assert await _total(repo, second) == 2
        assert notified == [[first, second]]

    async def test_name_collision_uses_actual_destination(self, repo: Repo, tmp_path: Path, notified: list[list[int]]):
        """目标处已有同名目录时，范围跟到带序号的实际落点。"""
        ws_a, ws_b = tmp_path / "wsA", tmp_path / "wsB"
        (ws_b / "album").mkdir(parents=True)
        album = ws_a / "album"
        _index(repo, _make_file(ws_a, "album/a.mp4"))
        library = _library(repo, "专辑", [album.as_posix()])

        result = await routes.move_folder(
            FolderMoveRequestDTO(source_path=str(album), target_dir=str(ws_b)), repo=repo
        )

        landed = ws_b / "album (1)"
        assert result.target_dir == landed.as_posix()
        assert _roots(repo, library) == [landed.as_posix()]
        assert await _total(repo, library) == 1

    async def test_empty_folder_still_moves_scope(self, repo: Repo, tmp_path: Path, notified: list[list[int]]):
        """目录里没有任何已入库文件时范围也照样跟着走。"""
        ws_a, ws_b = tmp_path / "wsA", tmp_path / "wsB"
        ws_b.mkdir()
        album = ws_a / "album"
        album.mkdir(parents=True)
        library = _library(repo, "专辑", [album.as_posix()])

        await routes.move_folder(
            FolderMoveRequestDTO(source_path=str(album), target_dir=str(ws_b)), repo=repo
        )

        assert _roots(repo, library) == [(ws_b / "album").as_posix()]
        assert notified == [[library]]

    async def test_database_failure_keeps_scope(
        self, repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, notified: list[list[int]]
    ):
        """数据库提交失败时目录恢复原位，范围随事务一起回滚，也不发通知。"""
        ws_a, ws_b = tmp_path / "wsA", tmp_path / "wsB"
        ws_b.mkdir()
        album = ws_a / "album"
        row = _index(repo, _make_file(ws_a, "album/a.mp4"))
        original = row.path
        library = _library(repo, "专辑", [album.as_posix()])

        def fail():
            """模拟提交故障。"""
            raise OSError("injected database commit failure")

        monkeypatch.setattr(repo.session, "commit", fail)
        with pytest.raises(OSError):
            await routes.move_folder(
                FolderMoveRequestDTO(source_path=str(album), target_dir=str(ws_b)), repo=repo
            )

        assert Path(original).exists()
        assert not list(ws_b.iterdir())
        assert _roots(repo, library) == [album.as_posix()]
        assert notified == []

    async def test_notifies_only_changed_libraries(self, repo: Repo, tmp_path: Path, notified: list[list[int]]):
        """通知只带范围变了的库；移动与任何库无关的目录时带的是空列表（不广播）。"""
        ws_a, ws_b = tmp_path / "wsA", tmp_path / "wsB"
        ws_b.mkdir()
        _index(repo, _make_file(ws_a, "album/a.mp4"))
        _index(repo, _make_file(ws_a, "misc/b.mp4"))
        first = _library(repo, "专辑", [(ws_a / "album").as_posix()])
        other = _library(repo, "别处", [OTHER_WS])

        await routes.move_folder(
            FolderMoveRequestDTO(source_path=str(ws_a / "album"), target_dir=str(ws_b)), repo=repo
        )
        assert notified == [[first]]

        await routes.move_folder(
            FolderMoveRequestDTO(source_path=str(ws_a / "misc"), target_dir=str(ws_b)), repo=repo
        )
        assert notified == [[first], []]
        assert _roots(repo, other) == [OTHER_WS]


# ---------- 接口层：删除目录 ----------


class TestFolderDeleteFollows:
    """delete_folder：落在被删目录里的范围与索引清理同一次提交。"""

    async def test_delete_folder_drops_scope_and_keeps_library(
        self, repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, notified: list[list[int]]
    ):
        """删除目录后它里面的范围被去掉，媒体库都还在，通知带上范围变了的库。"""
        ws = tmp_path / "ws"
        album, other = ws / "album", ws / "other"
        _index(repo, _make_file(ws, "album/a.mp4"))
        _index(repo, _make_file(ws, "album/sub/b.mp4"))
        _index(repo, _make_file(ws, "other/c.mp4"))
        first = _library(repo, "专辑", [album.as_posix(), other.as_posix()])
        second = _library(repo, "子集", [(album / "sub").as_posix()])
        monkeypatch.setattr(routes, "trash_path", shutil.rmtree)

        result = await routes.delete_folder(
            FolderDeleteRequestDTO(root_path=str(ws), folder_path=str(album)), repo=repo
        )

        assert result["files_removed"] == 2
        assert _roots(repo, first) == [other.as_posix()]
        assert _roots(repo, second) == []
        assert {library.id for library in await library_api.list_libraries(repo=repo)} == {first, second}
        assert await _total(repo, first) == 1
        assert await _total(repo, second) == 0
        assert notified == [[first, second]]

    async def test_delete_workspace_root_empties_scopes(
        self, repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, notified: list[list[int]]
    ):
        """删除的是工作区根目录时，范围在该工作区里的库全部变空，范围在别处的库不变。"""
        ws, elsewhere = tmp_path / "ws", tmp_path / "elsewhere"
        elsewhere.mkdir()
        _index(repo, _make_file(ws, "album/a.mp4"))
        whole = _library(repo, "整个工作区", [ws.as_posix()])
        inner = _library(repo, "专辑", [(ws / "album").as_posix()])
        mixed = _library(repo, "跨工作区", [(ws / "album").as_posix(), elsewhere.as_posix()])
        outside = _library(repo, "别处", [elsewhere.as_posix()])
        monkeypatch.setattr(routes, "trash_path", shutil.rmtree)

        await routes.delete_folder(
            FolderDeleteRequestDTO(root_path=str(ws), folder_path=str(ws)), repo=repo
        )

        assert _roots(repo, whole) == []
        assert _roots(repo, inner) == []
        assert _roots(repo, mixed) == [elsewhere.as_posix()]
        assert _roots(repo, outside) == [elsewhere.as_posix()]
        assert notified == [[whole, inner, mixed]]

    async def test_trash_failure_keeps_scope(
        self, repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, notified: list[list[int]]
    ):
        """进回收站失败时接口返回 409，范围与索引都不动，也不发通知。"""
        ws = tmp_path / "ws"
        album = ws / "album"
        row = _index(repo, _make_file(ws, "album/a.mp4"))
        library = _library(repo, "专辑", [album.as_posix()])

        def fail(path: Path) -> None:
            """模拟回收站操作失败。"""
            raise OSError("injected trash failure")

        monkeypatch.setattr(routes, "trash_path", fail)
        status = await _status(routes.delete_folder(
            FolderDeleteRequestDTO(root_path=str(ws), folder_path=str(album)), repo=repo
        ))

        assert status == 409
        assert album.exists()
        assert repo.get_file_by_id(row.id) is not None
        assert _roots(repo, library) == [album.as_posix()]
        assert notified == []


# ---------- 不影响范围的操作 ----------


class TestUnaffected:
    """不会让目录变化或消失的操作不碰范围。"""

    async def test_copy_and_file_moves_leave_scope(self, repo: Repo, tmp_path: Path, notified: list[list[int]]):
        """复制范围目录、把范围里的文件移到别处之后，库的范围与操作前相同。"""
        ws_a, ws_b = tmp_path / "wsA", tmp_path / "wsB"
        ws_b.mkdir()
        album = ws_a / "album"
        row = _index(repo, _make_file(ws_a, "album/a.mp4"))
        _index(repo, _make_file(ws_a, "album/sub/b.mp4"))
        file_id = row.id
        library = _library(repo, "专辑", [album.as_posix()])
        nested = _library(repo, "子集", [(album / "sub").as_posix()])

        await routes.copy_folder(
            FolderCopyRequestDTO(source_path=str(album), target_dir=str(ws_b)), repo=repo
        )
        await routes.move_files(FileMoveRequestDTO(file_ids=[file_id], target_dir=str(ws_b)), repo=repo)
        await routes.copy_files(FileCopyRequestDTO(file_ids=[file_id], target_dir=str(ws_a)), repo=repo)

        assert _roots(repo, library) == [album.as_posix()]
        assert _roots(repo, nested) == [(album / "sub").as_posix()]
        assert not any(notified)


# ---------- 通知 ----------


class TestNotification:
    """libraries_changed 事件的载荷与发出条件。"""

    async def test_broadcast_payload(self, monkeypatch: pytest.MonkeyPatch):
        """有客户端连着时广播 libraries_changed，载荷是 {"library_ids": [...]}；没有客户端时不发。"""
        emitted: list[tuple[str, dict]] = []

        async def emit(event: str, data: dict) -> None:
            """记录发出的事件。"""
            emitted.append((event, data))

        monkeypatch.setattr(websocket.sio, "emit", emit)
        monkeypatch.setattr(websocket, "connected_clients", set())
        await websocket.broadcast_libraries_changed([3])
        assert emitted == []

        monkeypatch.setattr(websocket, "connected_clients", {"sid"})
        await websocket.broadcast_libraries_changed([3, 5])
        assert emitted == [("libraries_changed", {"library_ids": [3, 5]})]

    def test_schedule_skips_empty_list(self, monkeypatch: pytest.MonkeyPatch):
        """没有库受影响时不调度广播；有库受影响时把广播交给主事件循环。"""
        scheduled: list[object] = []

        def run(coroutine, loop) -> None:
            """记录被调度的协程并立即关闭，避免「从未等待」的告警。"""
            scheduled.append(loop)
            coroutine.close()

        marker = object()
        monkeypatch.setattr(websocket, "connected_clients", {"sid"})
        monkeypatch.setattr(websocket, "get_main_loop", lambda: marker)
        monkeypatch.setattr(websocket.asyncio, "run_coroutine_threadsafe", run)

        websocket.schedule_libraries_changed([])
        assert scheduled == []

        websocket.schedule_libraries_changed([7])
        assert scheduled == [marker]
