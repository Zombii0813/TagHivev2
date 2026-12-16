"""视频播放时数据库连接和文件句柄的生命周期。"""

import asyncio
from pathlib import Path

import pytest
from fastapi import FastAPI

from app.api.preview import PreviewResponse
from app.api.routes import get_file_media_info, router
from app.core.indexer import build_file_meta
from app.db import Repo
from app.utils import media_info, video_stream


@pytest.fixture
def video_id(repo: Repo, tmp_path: Path) -> int:
    """登记一个跨多个读取块的临时视频。"""
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"v" * (4 * PreviewResponse.chunk_size))
    file_id = repo.upsert_file(build_file_meta(video)).id
    repo.session.commit()
    return file_id


@pytest.mark.parametrize("endpoint, status", [("preview", 206), ("transcode", 200)])
async def test_playback_releases_db_before_streaming(repo: Repo, video_id: int, monkeypatch, endpoint, status):
    """通过真实依赖注入调用路由，检查响应开始时连接已经归还。"""
    app = FastAPI()
    app.include_router(router)
    pool = repo.session.get_bind().pool
    monkeypatch.setattr(video_stream, "stream_fmp4", lambda path: iter([b"fragment"]))
    messages = []

    async def receive():
        """模拟保持连接的播放器。"""
        await asyncio.Future()

    async def send(message):
        """记录发送时刻的连接占用，等响应结束后再断言。"""
        messages.append((message, pool.checkedout()))

    await app({
        "type": "http", "method": "GET", "path": f"/api/files/{video_id}/{endpoint}",
        "query_string": b"", "headers": [(b"range", b"bytes=37-")],
    }, receive, send)
    assert messages[0][0]["status"] == status
    assert messages[1][0]["body"]
    assert all(checked_out == 0 for _, checked_out in messages)


async def test_probe_releases_db_before_reading_video(repo: Repo, video_id: int, monkeypatch):
    """探测文件期间不占用连接，探测结果仍写回缓存。"""
    pool = repo.session.get_bind().pool

    def probe(path):
        """检查慢速读取开始时的连接占用。"""
        assert pool.checkedout() == 0
        return media_info.MediaInfoResult(duration=12.5)

    monkeypatch.setattr(media_info, "extract_media_info", probe)
    await get_file_media_info(video_id, repo=repo)
    assert repo.get_file_by_id(video_id).duration == 12.5


async def test_preview_stops_reading_on_disconnect(tmp_path: Path):
    """拖动进度条会取消旧请求，即使发送函数静默返回也应停止读取并关文件。"""
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"v" * (8 * PreviewResponse.chunk_size))
    response = PreviewResponse(video)
    disconnected = asyncio.Event()
    sent = 0

    async def receive():
        """播放器收到第一块后断开。"""
        await disconnected.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        """模拟 Uvicorn 在断开后仍允许调用发送函数。"""
        nonlocal sent
        if message.get("body"):
            sent += len(message["body"])
            disconnected.set()

    await response({"type": "http", "method": "GET", "headers": [(b"range", b"bytes=0-")]}, receive, send)
    assert 0 < sent < video.stat().st_size
    assert response.source.closed
