"""原比例缩略图规格（medium-fit、large-fit 等）的回归测试。

文件卡片（UI-08-03）与媒体卡片（UI-08-15）的封面都取原比例规格 large-fit：后端只等比缩放、
不铺深色方形底，前端用 object-fit: cover 让画面填满封面框、居中裁剪，不再有黑边。
方形规格（medium 等）照旧铺在 (32, 32, 32) 的方形画布上，供详情预览、目录卡片、取值墙拼图、
头像等其他用途使用。
"""

from __future__ import annotations

import asyncio
import threading
from concurrent.futures import Future
from pathlib import Path

import pytest
from PIL import Image

from app.utils.thumbnail_render import (
    CANVAS_COLOR,
    fit_and_save,
    is_fit_size,
    normalize_size,
    size_bounds,
    thumbnail_extension,
)
from tests.conftest import make_meta


def _close(color: tuple[int, ...], expected: tuple[int, ...], tolerance: int = 6) -> bool:
    """判断两个颜色在有损编码的误差范围内是否一致。

    Args:
        color: 实际读到的像素颜色。
        expected: 期望的颜色。
        tolerance: 每个通道允许的误差。

    Returns:
        各通道误差都不超过 tolerance 时为 True。
    """
    return all(abs(a - b) <= tolerance for a, b in zip(color, expected))


def _wide_image(path: Path, size: tuple[int, int] = (1920, 1080), color: str = "red") -> Path:
    """在磁盘上写一张不透明的宽画面图片。

    Args:
        path: 输出路径。
        size: 图片尺寸。
        color: 填充颜色。

    Returns:
        写好的图片路径。
    """
    Image.new("RGB", size, color).save(path)
    return path


def _transparent_png(path: Path) -> Path:
    """写一张四角透明、中间不透明的 PNG。

    Args:
        path: 输出路径。

    Returns:
        写好的图片路径。
    """
    image = Image.new("RGBA", (400, 200), (0, 0, 0, 0))
    image.paste((0, 128, 255, 255), (100, 50, 300, 150))
    image.save(path)
    return path


# ── 渲染 ──


@pytest.mark.parametrize("webp", [True, False])
def test_fit_sizes_keep_ratio_without_canvas(tmp_path: Path, webp: bool):
    """原比例规格只等比缩放、不铺画布；方形规格仍是铺了深色底的方形。"""
    with Image.open(_wide_image(tmp_path / "wide.png")) as source:
        ext_fit = thumbnail_extension("medium-fit", webp)
        ext_square = thumbnail_extension("medium", webp)
        medium_fit = tmp_path / f"a_medium-fit.{ext_fit}"
        large_fit = tmp_path / f"a_large-fit.{ext_fit}"
        square = tmp_path / f"a_medium.{ext_square}"
        fit_and_save(source, medium_fit, "medium-fit", webp)
        fit_and_save(source, large_fit, "large-fit", webp)
        fit_and_save(source, square, "medium", webp)

    with Image.open(medium_fit) as thumb:
        # 16:9 的画面在 240×240 边界里缩成 240×135，没有上下的深色条
        assert thumb.size == (240, 135)
        # 完全不透明的画面输出 RGB，省掉透明通道
        assert thumb.mode == "RGB"
        assert _close(thumb.getpixel((0, 0)), (255, 0, 0), 12)
        assert _close(thumb.getpixel((239, 134)), (255, 0, 0), 12)
    with Image.open(large_fit) as thumb:
        assert thumb.size == (480, 270)
    with Image.open(square) as thumb:
        # 方形规格不变：240×240，上下是 (32, 32, 32) 的画布，中间是画面
        assert thumb.size == (240, 240)
        assert thumb.mode == "RGB"
        assert _close(thumb.getpixel((0, 0)), CANVAS_COLOR)
        assert _close(thumb.getpixel((239, 239)), CANVAS_COLOR)
        assert _close(thumb.getpixel((120, 120)), (255, 0, 0), 12)


def test_fit_size_keeps_transparency(tmp_path: Path):
    """透明图：原比例规格保留透明（WebP 或回退的 PNG），方形规格合成到深色画布上。"""
    with Image.open(_transparent_png(tmp_path / "alpha.png")) as source:
        fit_and_save(source, tmp_path / "a.webp", "medium-fit", True)
        fit_and_save(source, tmp_path / "a.png", "medium-fit", False)
        fit_and_save(source, tmp_path / "a.jpg", "medium", False)

    with Image.open(tmp_path / "a.webp") as thumb:
        assert thumb.size == (240, 120)
        assert thumb.mode == "RGBA"
        assert thumb.getpixel((0, 0))[3] == 0
        assert thumb.getpixel((120, 60))[3] == 255
    # 不支持 WebP 时原比例规格回退 PNG（不是 JPEG），透明照样保留，不合成到底色上
    assert thumbnail_extension("medium-fit", False) == "png"
    with Image.open(tmp_path / "a.png") as thumb:
        assert thumb.format == "PNG"
        assert thumb.mode == "RGBA"
        assert thumb.size == (240, 120)
        assert thumb.getpixel((0, 0))[3] == 0
    # 方形规格的 JPEG 回退：透明处就是 (32, 32, 32) 的画布
    assert thumbnail_extension("medium", False) == "jpg"
    with Image.open(tmp_path / "a.jpg") as thumb:
        assert thumb.format == "JPEG"
        assert thumb.size == (240, 240)
        assert _close(thumb.getpixel((5, 5)), CANVAS_COLOR)


def test_normalize_size_and_bounds():
    """已知规格保持原名，未知名称（含路径片段）回落为 medium，原比例规格与方形规格同边界。"""
    for name in ("medium", "medium-fit", "large-fit", "xs-fit", "xl", "small-fit"):
        assert normalize_size(name) == name
    for name in ("bogus", "../evil", "", "medium-fit/../x", "MEDIUM"):
        assert normalize_size(name) == "medium"
    assert is_fit_size("medium-fit") and not is_fit_size("medium")
    assert size_bounds("large-fit") == size_bounds("large") == (480, 480)
    assert size_bounds("bogus") == (240, 240)
    assert thumbnail_extension("medium", True) == thumbnail_extension("medium-fit", True) == "webp"


# ── 缓存身份 ──


def _generators(tmp_path: Path):
    """同步服务与异步多尺寸生成器两个生成入口。

    Args:
        tmp_path: 临时目录。

    Returns:
        (名称, 生成器) 列表。
    """
    from app.core.async_thumbnail import MultiSizeThumbnailGenerator
    from app.services.thumbnail_service import ThumbnailService

    return [
        ("service", ThumbnailService(tmp_path / "sync")),
        ("multi", MultiSizeThumbnailGenerator(tmp_path / "async")),
    ]


def test_fit_and_square_caches_do_not_collide(tmp_path: Path):
    """同一文件的方形规格与原比例规格缓存路径不同，先后生成互不覆盖。"""
    source = str(_wide_image(tmp_path / "wide.png", (1600, 900)))
    for _, generator in _generators(tmp_path):
        square_path = generator.get_thumbnail_path(source, "medium")
        fit_path = generator.get_thumbnail_path(source, "medium-fit")
        assert square_path != fit_path
        assert square_path.parent == fit_path.parent
        # 文件名形如 {hash}_{size}.webp（不支持 WebP 时方形 .jpg、原比例 .png）
        assert fit_path.stem.endswith("_medium-fit")
        assert square_path.stem.endswith("_medium")
        # 未知规格不会把任意字符串拼进缓存文件名
        assert generator.get_thumbnail_path(source, "../evil") == square_path

        assert generator.generate_thumbnail(source, "medium")
        assert generator.generate_thumbnail(source, "medium-fit")
        with Image.open(square_path) as square, Image.open(fit_path) as fit:
            assert square.size == (240, 240)
            assert fit.size == (240, 135)
        # 反过来再生成一次（强制），两份缓存仍各是各的
        assert generator.generate_thumbnail(source, "medium", force=True)
        with Image.open(fit_path) as fit:
            assert fit.size == (240, 135)


# ── 接口 ──


def _thumbnail_client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, generator=None):
    """搭一个只挂缩略图路由的测试客户端，服务与异步生成器都换成临时目录里的实例。

    Args:
        monkeypatch: pytest 的 monkeypatch。
        tmp_path: 临时目录。
        generator: 换上的异步生成器；为空时不替换。

    Returns:
        (TestClient, ThumbnailService)。
    """
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api import thumbnails
    from app.services.thumbnail_service import ThumbnailService

    service = ThumbnailService(tmp_path / "thumbs")
    monkeypatch.setattr(thumbnails, "get_thumbnail_service", lambda: service)
    if generator is not None:
        monkeypatch.setattr(thumbnails, "get_async_thumbnail_generator", lambda: generator)
    app = FastAPI()
    app.include_router(thumbnails.router)
    return TestClient(app), service


def test_by_path_serves_fit_size_and_contains_bad_sizes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """by-path 接口：medium-fit 返回原比例图片；乱写的 size 回落为 medium，缓存不逃出 thumbs 目录。"""
    import io

    source = _wide_image(tmp_path / "cover.png", (1280, 720))
    client, service = _thumbnail_client(monkeypatch, tmp_path)
    with client:
        response = client.get("/api/thumbnails/by-path", params={"path": str(source), "size": "medium-fit"})
        assert response.status_code == 200
        with Image.open(io.BytesIO(response.content)) as thumb:
            assert thumb.size == (240, 135)

        response = client.get("/api/thumbnails/by-path", params={"path": str(source), "size": "../x"})
        assert response.status_code == 200
        with Image.open(io.BytesIO(response.content)) as thumb:
            assert thumb.size == (240, 240)

    thumbs_dir = (tmp_path / "thumbs").resolve()
    stems = sorted(path.stem for path in thumbs_dir.iterdir() if path.is_file())
    assert len(stems) == 2
    assert stems[0].endswith("_medium") and stems[1].endswith("_medium-fit")
    # thumbs 目录外没有多出缓存文件
    assert sorted(path.name for path in tmp_path.iterdir() if path.is_file()) == ["cover.png"]
    assert service.get_thumbnail_path(source.as_posix(), "../x").parent.resolve() == thumbs_dir


def test_video_poster(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, repo):
    """播放器取已解析的真实封面，手动封面与固定截图模式都优先于同名图。"""
    import io

    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video")
    image = _wide_image(tmp_path / "clip.png", (1280, 720))
    custom = _wide_image(tmp_path / "custom.png", (600, 1200))
    row = repo.upsert_file(make_meta(str(video), type_="video"))
    repo.upsert_file(make_meta(str(image)))
    repo.session.commit()
    url = f"/api/thumbnails/{row.id}/poster"
    client, service = _thumbnail_client(monkeypatch, tmp_path)
    with client:
        with Image.open(io.BytesIO(client.get(url).content)) as poster:
            assert poster.size == (800, 450)
        repo.set_media_meta(row.id, {"cover_path": custom.as_posix()})
        repo.session.commit()
        with Image.open(io.BytesIO(client.get(url).content)) as poster:
            assert poster.size == (400, 800)
        repo.set_media_meta(row.id, {"cover_mode": "thumbnail"})
        repo.session.commit()
        frame = service.get_thumbnail_path(video.as_posix(), "xl-fit")
        Image.new("RGB", (640, 480)).save(frame)
        assert client.get(url).content == frame.read_bytes()


def test_by_id_queues_fit_size_separately(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, repo):
    """按 id 接口：medium-fit 缓存未命中时回占位并按规格入队，与 medium 是两个独立任务。"""
    from app.core.async_thumbnail import AsyncThumbnailGenerator, Priority
    from app.utils.thumbnail_cache import thumbnail_identity

    source = _wide_image(tmp_path / "clip.png", (640, 360))
    row = repo.upsert_file(make_meta(str(source), type_="image"))
    repo.session.commit()
    # 不启动工作线程：任务停在队列里，便于检查入队的键与优先级
    generator = AsyncThumbnailGenerator(tmp_path / "queue", max_workers=1)
    client, _ = _thumbnail_client(monkeypatch, tmp_path, generator)
    try:
        with client:
            response = client.get(f"/api/thumbnails/{row.id}", params={"size": "medium-fit"})
            assert response.status_code == 200
            assert response.headers["X-Thumb-Status"] == "pending"
            assert response.headers["X-Thumb-Size"] == "medium-fit"
            identity = thumbnail_identity(row.path)
            assert set(generator._pending) == {f"{identity}:medium-fit"}
            task = generator._pending[f"{identity}:medium-fit"]
            assert task.size == "medium-fit" and task.priority == Priority.HIGH.value

            # 同一规格再请求一次：去重，不重复入队
            client.get(f"/api/thumbnails/{row.id}", params={"size": "medium-fit"})
            assert generator.task_queue.qsize() == 1
            # 方形 medium 是另一个任务
            response = client.get(f"/api/thumbnails/{row.id}", params={"size": "medium"})
            assert response.headers["X-Thumb-Size"] == "medium"
            assert set(generator._pending) == {f"{identity}:medium-fit", f"{identity}:medium"}
            assert generator.task_queue.qsize() == 2
            # 乱写的规格按 medium 处理，并入已有的 medium 任务
            response = client.get(f"/api/thumbnails/{row.id}", params={"size": "../evil"})
            assert response.headers["X-Thumb-Size"] == "medium"
            assert generator.task_queue.qsize() == 2
    finally:
        generator.stop()


# ── 异步生成器 ──


def test_async_result_and_broadcast_report_fit_size(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """任务完成后结果与全局回调里的规格都是 medium-fit，thumbnail_ready 广播原样带出。"""
    from app.api import websocket
    from app.core.async_thumbnail import AsyncThumbnailGenerator, ThumbnailTask

    generator = AsyncThumbnailGenerator(tmp_path / "queue")
    seen = []
    generator.register_on_complete(lambda result, task: seen.append((result.size, task.size, result.success)))
    broadcasts = []

    async def fake_broadcast(file_path: str, size: str, success: bool) -> None:
        """记录广播参数，代替真实的 Socket.IO 广播。

        Args:
            file_path: 文件路径。
            size: 规格名。
            success: 是否生成成功。
        """
        broadcasts.append((file_path, size, success))

    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(websocket, "broadcast_thumbnail_ready", fake_broadcast)
    monkeypatch.setattr(websocket, "get_main_loop", lambda: loop)
    monkeypatch.setattr(websocket, "connected_clients", {"sid"})
    generator.register_on_complete(websocket.schedule_thumbnail_broadcast)
    try:
        task = ThumbnailTask(0, "/demo/a.mp4", "medium-fit", key="k:medium-fit")
        future: Future = Future()
        future.set_result("file:///thumbs/k_medium-fit.webp")
        generator._slots.acquire()
        generator._on_task_complete(future, task)
        result = generator.result_queue.get_nowait()
        assert result.size == "medium-fit" and result.success
        assert seen == [("medium-fit", "medium-fit", True)]
        deadline = threading.Event()
        for _ in range(100):
            if broadcasts:
                break
            deadline.wait(0.02)
        assert broadcasts == [("/demo/a.mp4", "medium-fit", True)]
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(2)
        loop.close()
        generator.stop()


def test_visible_files_evict_fit_grid_tasks_only(tmp_path: Path):
    """视口变化：不可见文件排队中的网格封面任务被淘汰，large 保留；可见文件的网格封面任务提为高优先级。

    网格封面规格包括文件卡片与媒体卡片现在用的 large-fit，以及保留给其他网格的 medium-fit。
    """
    from app.core.async_thumbnail import AsyncThumbnailGenerator, Priority

    generator = AsyncThumbnailGenerator(tmp_path / "queue")
    try:
        generator.generate_async("gone", "medium-fit", Priority.NORMAL)
        generator.generate_async("gone", "large-fit", Priority.NORMAL)
        generator.generate_async("gone", "large", Priority.NORMAL)
        generator.generate_async("seen", "medium-fit", Priority.LOW)
        generator.generate_async("seen", "large-fit", Priority.LOW)
        assert generator.task_queue.qsize() == 5
        generator.set_visible_files(["seen"])
        left = {(task.file_path, task.size): task.priority for task in generator.task_queue.queue}
        assert left == {
            ("gone", "large"): Priority.NORMAL.value,
            ("seen", "medium-fit"): Priority.HIGH.value,
            ("seen", "large-fit"): Priority.HIGH.value,
        }
        assert len(generator._pending) == 3
        # 可见文件按指定规格高优先级入队
        generator.add_visible_file("new", "medium-fit")
        assert any(task.file_path == "new" and task.size == "medium-fit" and task.priority == Priority.HIGH.value
                   for task in generator.task_queue.queue)
    finally:
        generator.stop()


def test_prefetcher_uses_requested_size(tmp_path: Path):
    """滚动预取按传入的规格低优先级入队；不传时仍是 medium。"""
    from app.core.async_thumbnail import AsyncThumbnailGenerator, Priority, ThumbnailPrefetcher

    generator = AsyncThumbnailGenerator(tmp_path / "queue")
    try:
        files = [f"f{i}" for i in range(10)]
        ThumbnailPrefetcher(generator, prefetch_distance=2).on_scroll(files, 0, 3, "down", size="medium-fit")
        queued = sorted((task.file_path, task.size, task.priority) for task in generator.task_queue.queue)
        assert queued == [("f3", "medium-fit", Priority.LOW.value), ("f4", "medium-fit", Priority.LOW.value)]
        ThumbnailPrefetcher(generator, prefetch_distance=1).on_scroll(files, 5, 7, "down")
        assert any(task.file_path == "f7" and task.size == "medium" for task in generator.task_queue.queue)
    finally:
        generator.stop()
