"""Windows 下视频预览、外部占用与重命名的并发回归。"""

import asyncio
import os
from pathlib import Path

import pytest
from fastapi import HTTPException

from app.api.models import FileRenameRequestDTO
from app.api.routes import get_file_preview, rename_file
from app.core.indexer import build_file_meta
from app.db import Repo
from app.utils.media_reader import open_media


@pytest.mark.parametrize("byte_range", [None, b"bytes=37-", b"bytes=0-100,70000-70100"])
async def test_rename_during_live_preview(repo: Repo, tmp_path: Path, byte_range):
    """预览传输尚未结束，视频、同名图片可以一起改名且后续字节不丢失。"""
    video = tmp_path / "原名.mp4"
    image = video.with_suffix(".jpg")
    content = bytes(range(256)) * 1024
    video.write_bytes(content)
    image.write_bytes(b"cover")
    file_id = repo.upsert_file(build_file_meta(video)).id
    repo.session.commit()
    preview = await get_file_preview(file_id, repo=repo)
    headers = [(b"range", byte_range)] if byte_range else []
    messages = []
    renamed = False

    async def send(message):
        """在第一段响应数据发出但文件仍打开时，执行真实改名请求。"""
        nonlocal renamed
        messages.append(message)
        if message.get("body") and message.get("more_body") and not renamed:
            result = await rename_file(file_id, FileRenameRequestDTO(new_name="新名.mp4", with_cover=True), repo=repo)
            assert result.id == file_id and result.name == "新名.mp4"
            renamed = True

    with open_media(image) as cover:
        await preview({"type": "http", "method": "GET", "headers": headers}, asyncio.Event().wait, send)
        assert cover.read() == b"cover"
    assert renamed and not video.exists() and not image.exists()
    assert (tmp_path / "新名.jpg").read_bytes() == b"cover"
    assert (tmp_path / "新名.mp4").read_bytes() == content
    assert messages[0]["status"] == (206 if byte_range else 200)
    response_headers = dict(messages[0]["headers"])
    body = b"".join(m["body"] for m in messages[1:])
    assert len(body) == int(response_headers[b"content-length"])
    if byte_range is None:
        assert body == content
    elif b"," in byte_range:
        assert b"multipart/byteranges" in response_headers[b"content-type"]
        assert content[:101] in body and content[70000:70101] in body
    else:
        assert body == content[37:]
        assert response_headers[b"content-range"] == b"bytes 37-262143/262144"


@pytest.mark.skipif(os.name != "nt", reason="Windows 文件共享模式")
async def test_locked_cover_identified_and_video_rolled_back(repo: Repo, tmp_path: Path):
    """外部程序占用同名图片时指出具体文件，已经改名的视频及其索引恢复原状。"""
    video = tmp_path / "原名.mp4"
    image = video.with_suffix(".jpg")
    video.write_bytes(b"video")
    image.write_bytes(b"cover")
    file_id = repo.upsert_file(build_file_meta(video)).id
    repo.session.commit()
    with image.open("rb"), pytest.raises(HTTPException) as error:
        await rename_file(file_id, FileRenameRequestDTO(new_name="新名.mp4", with_cover=True), repo=repo)
    assert error.value.status_code == 409 and image.name in error.value.detail
    assert video.read_bytes() == b"video" and image.read_bytes() == b"cover"
    assert not (tmp_path / "新名.mp4").exists()
    assert Path(repo.get_file_by_id(file_id).path) == video
