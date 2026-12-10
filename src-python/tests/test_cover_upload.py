"""上传封面图的测试：保存与校验、上传接口、更换或恢复默认后的旧图回收、标签 DTO 的 workspace。"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path

import pytest
from PIL import Image

from app.api import library as library_api
from app.api import routes
from app.api.models import FolderCoverClearRequestDTO, FolderCoverRequestDTO, MediaMetaUpdateDTO, TagUpdateDTO
from app.config import settings
from app.db import Repo
from app.db.models import FolderCover
from app.services import cover_store
from app.services.cover_store import (
    CoverUploadError,
    is_uploaded_cover,
    release_uploaded_cover,
    save_uploaded_cover,
)
from tests.media_library_helpers import WS, add_facet, add_file, add_tag

def _image_bytes(image_format: str = "PNG", color: tuple[int, int, int] = (200, 40, 40), size=(8, 6)) -> bytes:
    """用 Pillow 生成一张小图的字节。

    Args:
        image_format: Pillow 的保存格式
        color: 填充色，不同颜色得到不同内容（不同的哈希）
        size: 图片尺寸

    Returns:
        图片字节
    """
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, image_format)
    return buffer.getvalue()


@pytest.fixture
def covers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """把封面目录指到临时目录。

    Returns:
        临时的 covers 目录（尚未创建）
    """
    target = tmp_path / "covers"
    monkeypatch.setattr(settings, "covers_dir", str(target))
    return target


# ---------- 保存与校验 ----------


class TestSaveUploadedCover:
    """save_uploaded_cover：校验格式、按内容命名、同一张只存一份。"""

    def test_png_is_saved_once_by_content(self, tmp_path: Path):
        """PNG 存成哈希命名的 .png；同一份字节再存返回同一路径，不留临时文件。"""
        raw = _image_bytes("PNG")
        first = save_uploaded_cover(raw, tmp_path)
        assert first.parent == tmp_path
        assert first.suffix == ".png" and len(first.stem) == 32
        assert all(ch in "0123456789abcdef" for ch in first.stem)
        assert first.read_bytes() == raw

        second = save_uploaded_cover(raw, tmp_path)
        assert second == first
        assert [entry.name for entry in tmp_path.iterdir()] == [first.name]

    def test_reupload_refreshes_mtime(self, tmp_path: Path):
        """重新上传已存在的图会刷新修改时间，让它回到清扫宽限期内。"""
        raw = _image_bytes("PNG")
        first = save_uploaded_cover(raw, tmp_path)
        os.utime(first, (1_000_000, 1_000_000))
        save_uploaded_cover(raw, tmp_path)
        assert first.stat().st_mtime > 1_000_000 + 3600

    def test_formats_map_to_extensions(self, tmp_path: Path):
        """JPEG 得到 .jpg，WebP、GIF、BMP 各用自己的扩展名。"""
        assert save_uploaded_cover(_image_bytes("JPEG"), tmp_path).suffix == ".jpg"
        assert save_uploaded_cover(_image_bytes("WEBP", (1, 2, 3)), tmp_path).suffix == ".webp"
        assert save_uploaded_cover(_image_bytes("GIF", (4, 5, 6)), tmp_path).suffix == ".gif"
        assert save_uploaded_cover(_image_bytes("BMP", (7, 8, 9)), tmp_path).suffix == ".bmp"

    @pytest.mark.parametrize("raw", [b"", b"not an image at all", _image_bytes("TIFF"), _image_bytes("ICO", size=(16, 16))])
    def test_rejects_non_images_and_unsupported_formats(self, tmp_path: Path, raw: bytes):
        """空字节、随便一段字节、TIFF/ICO 这类不支持的格式都拒绝，目录里不留文件。"""
        with pytest.raises(CoverUploadError):
            save_uploaded_cover(raw, tmp_path / "covers")
        assert not (tmp_path / "covers").exists() or not any((tmp_path / "covers").iterdir())

    def test_is_uploaded_cover_checks_name_and_folder(self, tmp_path: Path):
        """只有封面目录下按哈希命名的文件才算上传图。"""
        saved = save_uploaded_cover(_image_bytes(), tmp_path / "covers")
        assert is_uploaded_cover(saved.as_posix(), tmp_path / "covers")
        assert not is_uploaded_cover((tmp_path / saved.name).as_posix(), tmp_path / "covers")
        assert not is_uploaded_cover((tmp_path / "covers" / "poster.png").as_posix(), tmp_path / "covers")
        assert not is_uploaded_cover(None, tmp_path / "covers")


# ---------- 上传接口 ----------


def _upload_client():
    """搭一个只挂媒体库路由的测试客户端。

    Returns:
        TestClient
    """
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(library_api.router)
    return TestClient(app)


class TestUploadEndpoint:
    """POST /api/library/cover-upload。"""

    def test_upload_returns_a_path_inside_covers(self, covers: Path):
        """传 PNG 字节：200，返回的路径在 covers 目录下且文件存在。"""
        raw = _image_bytes()
        with _upload_client() as client:
            response = client.post("/api/library/cover-upload", content=raw, headers={"Content-Type": "image/png"})
        assert response.status_code == 200
        saved = Path(response.json()["path"])
        assert saved.parent.resolve() == covers.resolve()
        assert saved.is_file() and saved.read_bytes() == raw
        assert "\\" not in response.json()["path"]

    def test_empty_non_image_and_too_large(self, covers: Path, monkeypatch: pytest.MonkeyPatch):
        """空请求体 400；不是图片 415；超过上限 413。"""
        with _upload_client() as client:
            assert client.post("/api/library/cover-upload", content=b"").status_code == 400
            rejected = client.post("/api/library/cover-upload", content=b"hello", headers={"Content-Type": "text/plain"})
            assert rejected.status_code == 415
            assert rejected.json()["detail"] == "不是能识别的图片"
            monkeypatch.setattr(cover_store, "MAX_COVER_BYTES", 10)
            assert client.post("/api/library/cover-upload", content=b"x" * 11).status_code == 413
        assert not covers.exists() or not any(covers.iterdir())


# ---------- 旧图回收 ----------


def _upload(color: tuple[int, int, int]) -> str:
    """按上传接口的保存逻辑存一张图进 covers，返回它的路径（POSIX）。

    Args:
        color: 填充色，不同颜色得到不同的图

    Returns:
        保存后的路径
    """
    return save_uploaded_cover(_image_bytes("PNG", color)).as_posix()


class TestReleaseUploadedCover:
    """更换或恢复默认封面后，没人再用的上传图被删除。"""

    @pytest.mark.asyncio
    async def test_replacing_a_file_cover_removes_the_old_upload(self, repo: Repo, covers: Path):
        """换成另一张上传图：旧的删除；恢复默认：新的也删除。"""
        file = add_file(repo, "a.mkv")
        repo.session.commit()
        first, second = _upload((1, 1, 1)), _upload((2, 2, 2))

        await routes.update_media_meta(file.id, MediaMetaUpdateDTO(cover_path=first), repo=repo)
        assert Path(first).is_file()
        await routes.update_media_meta(file.id, MediaMetaUpdateDTO(cover_path=second), repo=repo)
        assert not Path(first).exists() and Path(second).is_file()

        # 只改片名：封面不动，图也不动
        await routes.update_media_meta(file.id, MediaMetaUpdateDTO(title="花样年华"), repo=repo)
        assert Path(second).is_file()

        reset = await routes.update_media_meta(file.id, MediaMetaUpdateDTO(cover_path=None), repo=repo)
        assert reset.cover_custom is False
        assert not Path(second).exists()

    @pytest.mark.asyncio
    async def test_switching_to_thumbnail_mode_removes_the_upload(self, repo: Repo, covers: Path):
        """从上传图改用视频截图：上传图没人用了就删除；还有别处在用时保留。"""
        one, two = add_file(repo, "a.mkv"), add_file(repo, "b.mkv")
        repo.session.commit()
        own, shared = _upload((5, 5, 5)), _upload((6, 6, 6))

        await routes.update_media_meta(one.id, MediaMetaUpdateDTO(cover_path=own), repo=repo)
        switched = await routes.update_media_meta(one.id, MediaMetaUpdateDTO(cover_mode="thumbnail"), repo=repo)
        assert (switched.cover_mode, switched.cover_custom) == ("thumbnail", False)
        assert not Path(own).exists()

        await routes.update_media_meta(one.id, MediaMetaUpdateDTO(cover_path=shared), repo=repo)
        await routes.update_media_meta(two.id, MediaMetaUpdateDTO(cover_path=shared), repo=repo)
        await routes.update_media_meta(one.id, MediaMetaUpdateDTO(cover_mode="thumbnail"), repo=repo)
        assert Path(shared).is_file()
        await routes.update_media_meta(two.id, MediaMetaUpdateDTO(cover_mode="thumbnail"), repo=repo)
        assert not Path(shared).exists()

    @pytest.mark.asyncio
    async def test_shared_uploads_are_kept(self, repo: Repo, covers: Path):
        """另一个文件、标签或目录封面还在用这张图时保留。"""
        one, two = add_file(repo, "a.mkv"), add_file(repo, "b.mkv")
        facet = add_facet(repo, "导演")
        value = add_tag(repo, "张三", parent=facet)
        repo.session.commit()
        shared = _upload((3, 3, 3))

        await routes.update_media_meta(one.id, MediaMetaUpdateDTO(cover_path=shared), repo=repo)
        await routes.update_media_meta(two.id, MediaMetaUpdateDTO(cover_path=shared), repo=repo)
        await routes.update_media_meta(one.id, MediaMetaUpdateDTO(cover_path=None), repo=repo)
        assert Path(shared).is_file()

        # 取值头像也在用：文件那边恢复默认后图仍保留；头像换掉后才删除
        await routes.update_tag(value.id, TagUpdateDTO(cover_path=shared), repo=repo)
        await routes.update_media_meta(two.id, MediaMetaUpdateDTO(cover_path=None), repo=repo)
        assert Path(shared).is_file()
        await routes.update_tag(value.id, TagUpdateDTO(cover_path=None), repo=repo)
        assert not Path(shared).exists()

        # 目录封面引用着的上传图同样保留
        folder_used = _upload((4, 4, 4))
        repo.session.add(FolderCover(folder_path=f"{WS}/movies", cover_path=folder_used, workspace=WS))
        repo.session.commit()
        await routes.update_media_meta(one.id, MediaMetaUpdateDTO(cover_path=folder_used), repo=repo)
        await routes.update_media_meta(one.id, MediaMetaUpdateDTO(cover_path=None), repo=repo)
        assert Path(folder_used).is_file()

    @pytest.mark.asyncio
    async def test_workspace_pictures_are_never_removed(self, repo: Repo, covers: Path, tmp_path: Path):
        """换掉工作区里的普通图片（不在 covers 目录、或不是哈希命名）时绝不删除。"""
        file = add_file(repo, "a.mkv")
        facet = add_facet(repo, "演员")
        value = add_tag(repo, "李四", parent=facet)
        repo.session.commit()
        poster = tmp_path / "poster.jpg"
        poster.write_bytes(_image_bytes("JPEG"))
        # 名字像哈希、却放在 covers 以外的图也不算上传图
        lookalike = tmp_path / ("a" * 32 + ".png")
        lookalike.write_bytes(_image_bytes())

        await routes.update_media_meta(file.id, MediaMetaUpdateDTO(cover_path=str(poster)), repo=repo)
        await routes.update_media_meta(file.id, MediaMetaUpdateDTO(cover_path=str(lookalike)), repo=repo)
        await routes.update_media_meta(file.id, MediaMetaUpdateDTO(cover_path=None), repo=repo)
        await routes.update_tag(value.id, TagUpdateDTO(cover_path=str(poster)), repo=repo)
        await routes.update_tag(value.id, TagUpdateDTO(cover_path=None), repo=repo)
        assert poster.is_file() and lookalike.is_file()

    @pytest.mark.asyncio
    async def test_folder_cover_replace_and_reset_remove_the_upload(
        self, repo: Repo, covers: Path, tmp_path: Path
    ):
        """目录封面（DLG-09 粘贴裁剪上传）：换成另一张或重置后，没人用的上传图删除；工作区图片不动。"""
        folder = (tmp_path / "movies").as_posix()
        poster = tmp_path / "poster.jpg"
        poster.write_bytes(_image_bytes("JPEG"))
        first, second = _upload((7, 7, 7)), _upload((8, 8, 8))

        await routes.set_folder_cover(FolderCoverRequestDTO(folder_path=folder, cover_path=first), repo=repo)
        await routes.set_folder_cover(FolderCoverRequestDTO(folder_path=folder, cover_path=second), repo=repo)
        assert not Path(first).exists() and Path(second).is_file()

        # 同一张再设一次：不删
        await routes.set_folder_cover(FolderCoverRequestDTO(folder_path=folder, cover_path=second), repo=repo)
        assert Path(second).is_file()

        # 另一个文件的封面也在用：重置目录封面后保留
        file = add_file(repo, "a.mkv")
        repo.session.commit()
        await routes.update_media_meta(file.id, MediaMetaUpdateDTO(cover_path=second), repo=repo)
        await routes.clear_folder_cover(FolderCoverClearRequestDTO(folder_path=folder), repo=repo)
        assert Path(second).is_file()
        await routes.update_media_meta(file.id, MediaMetaUpdateDTO(cover_path=None), repo=repo)
        assert not Path(second).exists()

        # 换成工作区里的图片再重置：原图绝不删除
        third = _upload((9, 9, 9))
        await routes.set_folder_cover(FolderCoverRequestDTO(folder_path=folder, cover_path=third), repo=repo)
        await routes.set_folder_cover(FolderCoverRequestDTO(folder_path=folder, cover_path=str(poster)), repo=repo)
        assert not Path(third).exists()
        await routes.clear_folder_cover(FolderCoverClearRequestDTO(folder_path=folder), repo=repo)
        assert poster.is_file()

    def test_release_ignores_missing_and_foreign_paths(self, repo: Repo, covers: Path):
        """路径为空、不是上传图时什么都不做；上传图已经不在了也不报错。"""
        assert release_uploaded_cover(repo.session, None) is False
        assert release_uploaded_cover(repo.session, "D:/media/poster.jpg") is False
        gone = (covers / ("b" * 32 + ".png")).as_posix()
        assert release_uploaded_cover(repo.session, gone) is False


# ---------- 标签 DTO 的 workspace ----------


@pytest.mark.asyncio
async def test_tag_dto_carries_its_workspace(repo: Repo):
    """工作区标签带 POSIX 形式的所属工作区，全局标签（含维度与取值）为空。"""
    local = add_tag(repo, "收藏")
    other = add_tag(repo, "待看", workspace="E:/films")
    shared = add_tag(repo, "全局", workspace=None)
    facet = add_facet(repo, "导演")
    value = add_tag(repo, "王五", parent=facet)
    repo.session.commit()

    listed = {tag.id: tag for tag in await routes.list_tags(roots=json.dumps([WS, "E:/films"]), repo=repo)}
    assert listed[local.id].workspace == WS
    assert listed[other.id].workspace == "E:/films"
    assert listed[shared.id].workspace is None
    assert listed[facet.id].workspace is None and listed[value.id].workspace is None
