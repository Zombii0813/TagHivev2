"""删除视频时连带删除同名封面图（DELETE /api/files/{id}?with_cover=true）。

在 tmp_path 里造真实文件，trash_path 换成直接删除，避免碰系统回收站。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.api import routes
from app.core.indexer import build_file_meta
from app.db import Repo


def _make_file(root: Path, rel: str) -> Path:
    """在磁盘上创建真实文件（含父目录），返回其路径。"""
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    return path


def _index(repo: Repo, path: Path) -> int:
    """把磁盘文件登记入库并提交，返回文件 ID（行对象删除后不能再读属性）。"""
    row = repo.upsert_file(build_file_meta(path))
    repo.session.commit()
    return int(row.id)


def _unlink(path: Path) -> None:
    """替代 trash_path：直接删掉文件。"""
    Path(path).unlink()


@pytest.fixture
def trashed(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """把 trash_path 换成直接删除，并记录被“移入回收站”的路径。"""
    calls: list[Path] = []

    def fake(path: Path) -> None:
        """记录并删除。"""
        calls.append(Path(path))
        _unlink(path)

    monkeypatch.setattr(routes, "trash_path", fake)
    monkeypatch.setattr(routes, "schedule_folder_tree_changed", lambda *args, **kwargs: None)
    return calls


def _exists(repo: Repo, file_id: int) -> bool:
    """文件索引是否还在。"""
    repo.session.expire_all()
    return repo.get_file_by_id(file_id) is not None


class TestDeleteWithCover:
    """with_cover=true 删视频时连带删同名图片。"""

    async def test_removes_indexed_and_unindexed_covers(self, repo: Repo, tmp_path: Path, trashed: list[Path]):
        """已入库、未入库、不同扩展名、主文件名大小写不同的同名图片都被删，别的文件不动。"""
        video = _index(repo, _make_file(tmp_path, "movie.mp4"))
        indexed = _index(repo, _make_file(tmp_path, "Movie.JPG"))
        unindexed = _make_file(tmp_path, "movie.png")
        other = _index(repo, _make_file(tmp_path, "other.jpg"))
        prefixed = _make_file(tmp_path, "movie.part.jpg")
        nested = _make_file(tmp_path, "sub/movie.jpg")

        result = await routes.delete_file(file_id=video, with_cover=True, repo=repo)

        assert result.success
        assert result.removed_cover_ids == [indexed]
        assert result.removed_covers == [(tmp_path / "Movie.JPG").as_posix(), unindexed.as_posix()]
        assert result.cover_failures == []
        assert not (tmp_path / "movie.mp4").exists()
        assert not (tmp_path / "Movie.JPG").exists()
        assert not unindexed.exists()
        assert prefixed.exists() and nested.exists()
        assert not _exists(repo, video)
        assert not _exists(repo, indexed)
        assert _exists(repo, other)

    async def test_without_flag_keeps_cover(self, repo: Repo, tmp_path: Path, trashed: list[Path]):
        """不传 with_cover 时只删视频，同名图片与索引都留着。"""
        video = _index(repo, _make_file(tmp_path, "movie.mp4"))
        cover = _index(repo, _make_file(tmp_path, "movie.jpg"))

        result = await routes.delete_file(file_id=video, repo=repo)

        assert result.removed_cover_ids == [] and result.removed_covers == []
        assert (tmp_path / "movie.jpg").exists()
        assert _exists(repo, cover)
        assert not _exists(repo, video)
        assert trashed == [tmp_path / "movie.mp4"]

    async def test_keeps_cover_shared_with_another_file(self, repo: Repo, tmp_path: Path, trashed: list[Path]):
        """同主文件名还有另一个视频时保留图片；删掉最后一个时才连带删。"""
        first = _index(repo, _make_file(tmp_path, "movie.mp4"))
        second = _index(repo, _make_file(tmp_path, "MOVIE.mkv"))
        cover = _index(repo, _make_file(tmp_path, "movie.jpg"))

        kept = await routes.delete_file(file_id=first, with_cover=True, repo=repo)
        assert kept.removed_covers == [] and kept.removed_cover_ids == []
        assert (tmp_path / "movie.jpg").exists()
        assert _exists(repo, cover)

        removed = await routes.delete_file(file_id=second, with_cover=True, repo=repo)
        assert removed.removed_cover_ids == [cover]
        assert not (tmp_path / "movie.jpg").exists()
        assert not _exists(repo, cover)

    async def test_sidecar_files_do_not_keep_cover(self, repo: Repo, tmp_path: Path, trashed: list[Path]):
        """同名字幕、.nfo 不是视频，不妨碍连带删除封面，自身也不删。"""
        video = _index(repo, _make_file(tmp_path, "movie.mp4"))
        cover = _index(repo, _make_file(tmp_path, "movie.jpg"))
        subtitle = _make_file(tmp_path, "movie.srt")
        nfo = _make_file(tmp_path, "movie.nfo")

        result = await routes.delete_file(file_id=video, with_cover=True, repo=repo)

        assert result.removed_cover_ids == [cover]
        assert not (tmp_path / "movie.jpg").exists()
        assert subtitle.exists() and nfo.exists()

    async def test_non_video_target_does_not_cascade(self, repo: Repo, tmp_path: Path, trashed: list[Path]):
        """目标不是视频时即使带了 with_cover 也不连带删。"""
        audio = _index(repo, _make_file(tmp_path, "song.mp3"))
        cover = _index(repo, _make_file(tmp_path, "song.jpg"))

        result = await routes.delete_file(file_id=audio, with_cover=True, repo=repo)

        assert result.removed_covers == []
        assert (tmp_path / "song.jpg").exists()
        assert _exists(repo, cover)
        assert not _exists(repo, audio)

    async def test_cover_trash_failure_reported(self, repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """图片移入回收站失败时视频照删，失败的图片保留索引并在响应里报出。"""
        video = _index(repo, _make_file(tmp_path, "movie.mp4"))
        stuck = _index(repo, _make_file(tmp_path, "movie.jpg"))
        loose = _index(repo, _make_file(tmp_path, "movie.png"))

        def fake(path: Path) -> None:
            """jpg 模拟失败，其余直接删。"""
            if Path(path).suffix == ".jpg":
                raise OSError("injected trash failure")
            _unlink(path)

        monkeypatch.setattr(routes, "trash_path", fake)
        monkeypatch.setattr(routes, "schedule_folder_tree_changed", lambda *args, **kwargs: None)

        result = await routes.delete_file(file_id=video, with_cover=True, repo=repo)

        assert result.success
        assert result.cover_failures == [(tmp_path / "movie.jpg").as_posix()]
        assert result.removed_cover_ids == [loose]
        assert not (tmp_path / "movie.mp4").exists()
        assert (tmp_path / "movie.jpg").exists()
        assert not _exists(repo, video)
        assert _exists(repo, stuck)
        assert not _exists(repo, loose)

    def test_query_parameter_over_http(self, repo: Repo, tmp_path: Path, trashed: list[Path]):
        """经 HTTP 调用时 with_cover 走查询参数，响应带上封面字段。"""
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        video = _index(repo, _make_file(tmp_path, "clip.mp4"))
        cover = _index(repo, _make_file(tmp_path, "clip.webp"))
        plain = _index(repo, _make_file(tmp_path, "plain.mp4"))
        _make_file(tmp_path, "plain.jpg")
        app = FastAPI()
        app.include_router(routes.router)

        with TestClient(app) as client:
            body = client.delete(f"/api/files/{video}", params={"with_cover": "true"}).json()
            untouched = client.delete(f"/api/files/{plain}").json()

        assert body == {
            "success": True,
            "removed_cover_ids": [cover],
            "removed_covers": [(tmp_path / "clip.webp").as_posix()],
            "cover_failures": [],
        }
        assert untouched["removed_covers"] == []
        assert (tmp_path / "plain.jpg").exists()
