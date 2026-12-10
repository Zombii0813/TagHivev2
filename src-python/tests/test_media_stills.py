"""媒体截图的测试：Repo 原语、上传/列出/删除/重排/原图/另存为接口、引用计数回收、启动清扫与鉴权。"""

from __future__ import annotations

import io
import os
import time
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import func, select

from app.api import routes
from app.api import stills as stills_api
from app.api.models import MediaMetaUpdateDTO, TagUpdateDTO
from app.config import settings
from app.db import Repo
from app.db.models import FolderCover, MediaStill
from app.services import cover_store
from app.services.cover_store import (
    count_image_references,
    release_uploaded_cover,
    release_uploaded_still,
    save_uploaded_cover,
    save_uploaded_still,
    sweep_unused_uploads,
)
from tests.media_library_helpers import WS, add_facet, add_file, add_tag


def _image_bytes(color: tuple[int, int, int] = (200, 40, 40), image_format: str = "PNG") -> bytes:
    """用 Pillow 生成一张小图的字节。

    Args:
        color: 填充色，不同颜色得到不同内容（不同的哈希）
        image_format: Pillow 的保存格式

    Returns:
        图片字节
    """
    buffer = io.BytesIO()
    Image.new("RGB", (8, 6), color).save(buffer, image_format)
    return buffer.getvalue()


@pytest.fixture
def dirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """把封面目录与截图目录都指到临时目录。

    Returns:
        (covers 目录, stills 目录)，都尚未创建
    """
    covers, stills = tmp_path / "data" / "covers", tmp_path / "data" / "stills"
    monkeypatch.setattr(settings, "covers_dir", str(covers))
    monkeypatch.setattr(settings, "stills_dir", str(stills))
    return covers, stills


def _client():
    """搭一个只挂截图路由的测试客户端。

    Returns:
        TestClient
    """
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(stills_api.router)
    return TestClient(app)


def _still_rows(repo: Repo) -> int:
    """media_stills 的总行数。"""
    return repo.session.execute(select(func.count()).select_from(MediaStill)).scalar()


def _age(path: str | Path, seconds: float = 7200) -> None:
    """把文件的修改时间往前拨，让它超过清扫的宽限期。"""
    past = time.time() - seconds
    os.utime(path, (past, past))


# ---------- Repo 原语 ----------


class TestRepoStills:
    """add/list/get/delete/reorder_media_stills。"""

    def test_add_appends_and_dedupes(self, repo: Repo):
        """position 依次递增；同一文件同一张图只登记一次；不同文件可以共用同一张图。"""
        one, two = add_file(repo, "a.mkv"), add_file(repo, "b.mkv")
        first, created = repo.add_media_still(one.id, "S:/stills/a.png")
        second, _ = repo.add_media_still(one.id, "S:/stills/b.png")
        again, created_again = repo.add_media_still(one.id, "S:/stills/a.png")
        shared, shared_created = repo.add_media_still(two.id, "S:/stills/a.png")
        repo.session.commit()

        assert created and not created_again and shared_created
        assert again.id == first.id
        assert (first.position, second.position, shared.position) == (0, 1, 0)
        assert [still.path for still in repo.list_media_stills(one.id)] == ["S:/stills/a.png", "S:/stills/b.png"]
        assert _still_rows(repo) == 3

    def test_get_and_delete_check_ownership(self, repo: Repo):
        """取、删别的文件的截图得到 None，不动数据。"""
        one, two = add_file(repo, "a.mkv"), add_file(repo, "b.mkv")
        still, _ = repo.add_media_still(one.id, "S:/stills/a.png")
        repo.session.commit()

        assert repo.get_media_still(two.id, still.id) is None
        assert repo.delete_media_still(two.id, still.id) is None
        assert repo.get_media_still(one.id, still.id) is still
        assert repo.delete_media_still(one.id, still.id) == "S:/stills/a.png"
        assert _still_rows(repo) == 0

    def test_reorder(self, repo: Repo):
        """按给定顺序重写 position；缺漏、重复、混入别的文件的截图都报错。"""
        one, two = add_file(repo, "a.mkv"), add_file(repo, "b.mkv")
        a, _ = repo.add_media_still(one.id, "S:/a.png")
        b, _ = repo.add_media_still(one.id, "S:/b.png")
        c, _ = repo.add_media_still(one.id, "S:/c.png")
        other, _ = repo.add_media_still(two.id, "S:/d.png")
        for bad in ([a.id, b.id], [a.id, b.id, b.id], [a.id, b.id, c.id, other.id], [a.id, b.id, other.id]):
            with pytest.raises(ValueError):
                repo.reorder_media_stills(one.id, bad)
        ordered = repo.reorder_media_stills(one.id, [c.id, a.id, b.id])
        assert [still.id for still in ordered] == [c.id, a.id, b.id]
        assert [still.id for still in repo.list_media_stills(one.id)] == [c.id, a.id, b.id]

    def test_stills_follow_file_deletion(self, repo: Repo):
        """删除文件后截图行随外键级联消失。"""
        keep, gone = add_file(repo, "keep.mkv"), add_file(repo, "gone.mkv")
        repo.add_media_still(keep.id, "S:/a.png")
        repo.add_media_still(gone.id, "S:/b.png")
        repo.session.commit()

        repo.delete_files([gone.id])
        repo.session.commit()
        assert [still.path for still in repo.session.query(MediaStill).all()] == ["S:/a.png"]


# ---------- 接口 ----------


class TestStillEndpoints:
    """POST/GET/DELETE/PUT order /api/files/{id}/stills。"""

    def test_upload_list_and_duplicate(self, repo: Repo, dirs):
        """上传返回 201 与 stills 目录下的 POSIX 路径；同一张图再传返回 200 且不重复登记。"""
        _, stills = dirs
        file = add_file(repo, "a.mkv")
        repo.session.commit()
        raw, other = _image_bytes((1, 1, 1)), _image_bytes((2, 2, 2), "JPEG")
        with _client() as client:
            first = client.post(f"/api/files/{file.id}/stills", content=raw, headers={"Content-Type": "image/png"})
            second = client.post(f"/api/files/{file.id}/stills", content=other)
            again = client.post(f"/api/files/{file.id}/stills", content=raw)
            listed = client.get(f"/api/files/{file.id}/stills")

        assert (first.status_code, second.status_code, again.status_code) == (201, 201, 200)
        body = first.json()
        assert "\\" not in body["path"]
        saved = Path(body["path"])
        assert saved.parent.resolve() == stills.resolve() and saved.read_bytes() == raw
        assert again.json()["id"] == body["id"]
        assert listed.status_code == 200
        assert [(item["id"], item["position"]) for item in listed.json()] == [
            (body["id"], 0), (second.json()["id"], 1),
        ]
        assert Path(second.json()["path"]).suffix == ".jpg"

    def test_upload_errors(self, repo: Repo, dirs, monkeypatch: pytest.MonkeyPatch):
        """文件不存在 404 且不写图；空请求体 400；不是图片 415；超过上限 413。"""
        _, stills = dirs
        file = add_file(repo, "a.mkv")
        repo.session.commit()
        with _client() as client:
            assert client.post("/api/files/99999/stills", content=_image_bytes()).status_code == 404
            assert client.get("/api/files/99999/stills").status_code == 404
            assert client.post(f"/api/files/{file.id}/stills", content=b"").status_code == 400
            rejected = client.post(f"/api/files/{file.id}/stills", content=b"hello")
            assert rejected.status_code == 415 and rejected.json()["detail"] == "不是能识别的图片"
            monkeypatch.setattr(cover_store, "MAX_COVER_BYTES", 10)
            assert client.post(f"/api/files/{file.id}/stills", content=b"x" * 11).status_code == 413
        assert not stills.exists() or not any(stills.iterdir())
        assert _still_rows(repo) == 0

    def test_upload_reclaims_image_when_file_vanishes(self, repo: Repo, dirs, monkeypatch: pytest.MonkeyPatch):
        """保存图片后、登记前文件被删掉：返回 404，并回收刚存的图。"""
        _, stills = dirs
        file = add_file(repo, "a.mkv")
        repo.session.commit()
        file_id = file.id
        original = cover_store.save_uploaded_still

        def save_then_delete(raw: bytes) -> Path:
            """存图之后模拟文件被删除。"""
            saved = original(raw)
            repo.delete_files([file_id])
            repo.session.commit()
            return saved

        monkeypatch.setattr(cover_store, "save_uploaded_still", save_then_delete)
        with _client() as client:
            assert client.post(f"/api/files/{file_id}/stills", content=_image_bytes()).status_code == 404
        assert not any(stills.iterdir())

    def test_delete_and_reorder(self, repo: Repo, dirs):
        """删除别的文件的截图 404；重排时 ids 不完整 400，完整时按新顺序返回。"""
        one, two = add_file(repo, "a.mkv"), add_file(repo, "b.mkv")
        repo.session.commit()
        with _client() as client:
            ids = [
                client.post(f"/api/files/{one.id}/stills", content=_image_bytes((index, 0, 0))).json()["id"]
                for index in range(3)
            ]
            assert client.delete(f"/api/files/{two.id}/stills/{ids[0]}").status_code == 404
            assert client.put(f"/api/files/{one.id}/stills/order", json={"ids": ids[:2]}).status_code == 400
            assert client.put("/api/files/99999/stills/order", json={"ids": []}).status_code == 404
            reordered = client.put(f"/api/files/{one.id}/stills/order", json={"ids": ids[::-1]})
            assert reordered.status_code == 200
            assert [(item["id"], item["position"]) for item in reordered.json()] == [
                (ids[2], 0), (ids[1], 1), (ids[0], 2),
            ]
            assert client.delete(f"/api/files/{one.id}/stills/{ids[1]}").json() == {"success": True}
            assert [item["id"] for item in client.get(f"/api/files/{one.id}/stills").json()] == [ids[2], ids[0]]

    def test_preview_serves_registered_image(self, repo: Repo, dirs):
        """原图接口返回原始字节与需重新验证的缓存头；别的文件的截图 ID 404；图片不在磁盘上 404。"""
        one, two = add_file(repo, "a.mkv"), add_file(repo, "b.mkv")
        repo.session.commit()
        raw = _image_bytes((9, 9, 9))
        with _client() as client:
            still = client.post(f"/api/files/{one.id}/stills", content=raw).json()
            response = client.get(f"/api/files/{one.id}/stills/{still['id']}/preview")
            assert response.status_code == 200 and response.content == raw
            assert response.headers["content-type"] == "image/png"
            assert "no-cache" in response.headers["cache-control"]
            assert "immutable" not in response.headers["cache-control"]
            assert client.get(f"/api/files/{two.id}/stills/{still['id']}/preview").status_code == 404
            Path(still["path"]).unlink()
            assert client.get(f"/api/files/{one.id}/stills/{still['id']}/preview").status_code == 404

    def test_save_as(self, repo: Repo, dirs, tmp_path: Path):
        """另存为复制到绝对路径并覆盖已有文件；相对路径、父目录不存在、目标是目录都 400。"""
        file = add_file(repo, "a.mkv")
        repo.session.commit()
        raw = _image_bytes((7, 7, 7))
        out = tmp_path / "out"
        out.mkdir()
        target = out / "电影-截图01.png"
        target.write_bytes(b"old")
        with _client() as client:
            still = client.post(f"/api/files/{file.id}/stills", content=raw).json()
            url = f"/api/files/{file.id}/stills/{still['id']}/save-as"
            saved = client.post(url, json={"target": str(target)})
            assert saved.status_code == 200 and saved.json()["path"] == target.as_posix()
            assert target.read_bytes() == raw
            assert sorted(entry.name for entry in out.iterdir()) == [target.name]  # 不留临时文件

            assert client.post(url, json={"target": "relative/a.png"}).status_code == 400
            assert client.post(url, json={"target": str(tmp_path / "missing" / "a.png")}).status_code == 400
            assert client.post(url, json={"target": str(out)}).status_code == 400
            assert client.post(url, json={"target": "  "}).status_code == 400
            assert client.post(
                f"/api/files/{file.id}/stills/99999/save-as", json={"target": str(target)}
            ).status_code == 404


# ---------- 引用计数回收 ----------


class TestReleaseStills:
    """删除截图后按四列引用计数回收图片。"""

    def test_unused_image_is_removed(self, repo: Repo, dirs):
        """没人用的图随截图删除；还被另一个文件的截图用着时保留。"""
        one, two = add_file(repo, "a.mkv"), add_file(repo, "b.mkv")
        repo.session.commit()
        raw = _image_bytes((3, 3, 3))
        with _client() as client:
            first = client.post(f"/api/files/{one.id}/stills", content=raw).json()
            second = client.post(f"/api/files/{two.id}/stills", content=raw).json()
            assert first["path"] == second["path"]
            client.delete(f"/api/files/{one.id}/stills/{first['id']}")
            assert Path(first["path"]).is_file()
            client.delete(f"/api/files/{two.id}/stills/{second['id']}")
            assert not Path(first["path"]).exists()

    @pytest.mark.asyncio
    async def test_still_used_as_cover_survives(self, repo: Repo, dirs):
        """截图设为封面后删除截图：图保留；之后恢复默认封面：图回收。"""
        file = add_file(repo, "a.mkv")
        repo.session.commit()
        with _client() as client:
            still = client.post(f"/api/files/{file.id}/stills", content=_image_bytes((4, 4, 4))).json()
        path = still["path"]
        await routes.update_media_meta(file.id, MediaMetaUpdateDTO(cover_path=path), repo=repo)
        with _client() as client:
            client.delete(f"/api/files/{file.id}/stills/{still['id']}")
        assert Path(path).is_file()
        await routes.update_media_meta(file.id, MediaMetaUpdateDTO(cover_path=None), repo=repo)
        assert not Path(path).exists()

    @pytest.mark.asyncio
    async def test_cover_change_keeps_image_still_in_use(self, repo: Repo, dirs):
        """截图设为封面后再换掉封面：截图还在用这张图，保留。"""
        file = add_file(repo, "a.mkv")
        repo.session.commit()
        path = save_uploaded_still(_image_bytes((5, 5, 5))).as_posix()
        repo.add_media_still(file.id, path)
        repo.session.commit()
        await routes.update_media_meta(file.id, MediaMetaUpdateDTO(cover_path=path), repo=repo)
        await routes.update_media_meta(file.id, MediaMetaUpdateDTO(cover_mode="thumbnail"), repo=repo)
        assert Path(path).is_file()

    @pytest.mark.asyncio
    async def test_counts_all_four_columns(self, repo: Repo, dirs):
        """封面目录里的图被截图引用时，换掉封面也不删；四列计数都生效。"""
        file = add_file(repo, "a.mkv")
        facet = add_facet(repo, "导演")
        value = add_tag(repo, "张三", parent=facet)
        repo.session.commit()
        path = save_uploaded_cover(_image_bytes((6, 6, 6))).as_posix()
        await routes.update_media_meta(file.id, MediaMetaUpdateDTO(cover_path=path), repo=repo)
        await routes.update_tag(value.id, TagUpdateDTO(cover_path=path), repo=repo)
        repo.session.add(FolderCover(folder_path=f"{WS}/movies", cover_path=path, workspace=WS))
        repo.add_media_still(file.id, path)
        repo.session.commit()
        assert count_image_references(repo.session, path) == 4

        await routes.update_media_meta(file.id, MediaMetaUpdateDTO(cover_path=None), repo=repo)
        await routes.update_tag(value.id, TagUpdateDTO(cover_path=None), repo=repo)
        repo.session.query(FolderCover).delete()
        repo.session.commit()
        assert release_uploaded_cover(repo.session, path) is False and Path(path).is_file()

        still = repo.list_media_stills(file.id)[0]
        repo.delete_media_still(file.id, still.id)
        repo.session.commit()
        assert release_uploaded_still(repo.session, path) is True
        assert not Path(path).exists()

    def test_release_ignores_foreign_paths(self, repo: Repo, dirs, tmp_path: Path):
        """不在两个上传目录里、或不是哈希命名的图绝不删除。"""
        lookalike = tmp_path / ("a" * 32 + ".png")
        lookalike.write_bytes(_image_bytes())
        _, stills = dirs
        stills.mkdir(parents=True)
        named = stills / "poster.png"
        named.write_bytes(_image_bytes())
        assert release_uploaded_still(repo.session, lookalike.as_posix()) is False
        assert release_uploaded_still(repo.session, named.as_posix()) is False
        assert release_uploaded_still(repo.session, None) is False
        assert lookalike.is_file() and named.is_file()


# ---------- 启动清扫 ----------


class TestSweepUnusedUploads:
    """sweep_unused_uploads：只删超过宽限期、无人引用、按哈希命名的上传图。"""

    def test_sweep_removes_old_orphans_only(self, repo: Repo, dirs, tmp_path: Path):
        """文件删除后级联掉引用的旧图被清走；宽限期内的新图、仍被引用的图、非哈希名与目录外的图保留。"""
        covers, stills = dirs
        gone = add_file(repo, "gone.mkv")
        keep = add_file(repo, "keep.mkv")
        repo.session.commit()

        orphan_still = save_uploaded_still(_image_bytes((10, 0, 0))).as_posix()
        orphan_cover = save_uploaded_cover(_image_bytes((11, 0, 0))).as_posix()
        fresh_cover = save_uploaded_cover(_image_bytes((12, 0, 0))).as_posix()  # 刚上传、还没写引用
        used_still = save_uploaded_still(_image_bytes((13, 0, 0))).as_posix()
        used_cover = save_uploaded_cover(_image_bytes((14, 0, 0))).as_posix()
        repo.add_media_still(gone.id, orphan_still)
        repo.set_media_meta(gone.id, {"cover_path": orphan_cover})
        repo.add_media_still(keep.id, used_still)
        repo.set_media_meta(keep.id, {"cover_path": used_cover})
        repo.session.commit()
        repo.delete_files([gone.id])
        repo.session.commit()

        stills_named = stills / "poster.png"
        stills_named.write_bytes(_image_bytes())
        lookalike = tmp_path / ("c" * 32 + ".png")
        lookalike.write_bytes(_image_bytes())
        for path in (orphan_still, orphan_cover, used_still, used_cover, stills_named, lookalike):
            _age(path)

        assert sweep_unused_uploads(repo.session) == 2
        assert not Path(orphan_still).exists() and not Path(orphan_cover).exists()
        for path in (fresh_cover, used_still, used_cover, stills_named, lookalike):
            assert Path(path).is_file()

        # 宽限期设为 0：刚上传的新图也算孤儿
        assert sweep_unused_uploads(repo.session, min_age_seconds=0) == 1
        assert not Path(fresh_cover).exists()

    def test_sweep_without_directories(self, repo: Repo, dirs):
        """两个目录都还没建时什么都不做。"""
        assert sweep_unused_uploads(repo.session) == 0

    @pytest.mark.asyncio
    async def test_background_sweep_swallows_errors(self, monkeypatch: pytest.MonkeyPatch):
        """启动时的后台清扫出错只记日志，不往外抛。"""
        from app import main

        def boom() -> int:
            """模拟清扫失败。"""
            raise RuntimeError("boom")

        monkeypatch.setattr(main, "_sweep_unused_uploads", boom)
        await main._sweep_uploads_in_background()


# ---------- 鉴权 ----------


def test_preview_accepts_query_session_but_other_routes_do_not(repo: Repo, dirs):
    """截图原图以 /preview 结尾，<img> 可以用 ?session= 带凭据；列表等接口只认请求头。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.security import SESSION_TOKEN, authorize_request

    file = add_file(repo, "a.mkv")
    repo.session.commit()
    path = save_uploaded_still(_image_bytes((20, 20, 20))).as_posix()
    still, _ = repo.add_media_still(file.id, path)
    repo.session.commit()

    app = FastAPI()
    app.middleware("http")(authorize_request)
    app.include_router(stills_api.router)
    with TestClient(app) as client:
        preview = f"/api/files/{file.id}/stills/{still.id}/preview"
        assert client.get(preview).status_code == 401
        assert client.get(preview, params={"session": SESSION_TOKEN}).status_code == 200
        listing = f"/api/files/{file.id}/stills"
        assert client.get(listing, params={"session": SESSION_TOKEN}).status_code == 401
        assert client.get(listing, headers={"Authorization": f"Bearer {SESSION_TOKEN}"}).status_code == 200
