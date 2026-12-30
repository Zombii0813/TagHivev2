"""TagHive Python Sidecar - FastAPI Application"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from app.security import ALLOWED_ORIGINS, authorize_request
import socketio

from app.api import router
from app.api.websocket import sio
from app.db import init_db
from app.config import settings
from app.version import get_app_version

# 配置日志 - 使用自定义格式器避免 uvicorn 的 isatty 问题
class SafeFormatter(logging.Formatter):
    """安全的日志格式器，不依赖 sys.stdout.isatty()"""
    def __init__(self, fmt=None, datefmt=None, style='%', validate=True):
        super().__init__(fmt, datefmt, style, validate)

    def format(self, record):
        return super().format(record)

# 配置根日志记录器
handler = logging.StreamHandler(sys.stderr if sys.stderr else open(os.devnull, 'w'))
handler.setFormatter(SafeFormatter(
    fmt="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S"
))

logging.basicConfig(
    level=logging.INFO,
    handlers=[handler],
)

logger = logging.getLogger(__name__)


def _sweep_unused_uploads() -> int:
    """在独立的数据库会话里清扫一次无人引用的上传图（封面与截图）。

    Returns:
        删除的文件数
    """
    from app.db import get_session
    from app.services.cover_store import sweep_unused_uploads

    session = get_session()
    try:
        return sweep_unused_uploads(session)
    finally:
        session.close()


async def _sweep_uploads_in_background() -> None:
    """启动后在线程池里清扫上传图，失败只记日志。

    只读数据库、删少量文件，进程被 taskkill/SIGTERM 强杀时随之结束，不需要善后。
    """
    try:
        removed = await asyncio.to_thread(_sweep_unused_uploads)
        if removed:
            logger.info("Removed %d unused uploaded images", removed)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("Failed to sweep unused uploaded images")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期管理"""
    # 启动时初始化数据库
    logger.info(f"Initializing database at {settings.db_path}")
    init_db(Path(settings.db_path))

    # 启动文件监控服务
    from app.services.watch_service import WatchService
    app.state.watch_service = WatchService()

    # 保存主事件循环引用 + 启动异步缩略图生成器，注册广播回调
    from app.api.websocket import set_main_loop, schedule_thumbnail_broadcast
    from app.core.async_thumbnail import get_async_thumbnail_generator
    set_main_loop(asyncio.get_running_loop())
    async_thumb = get_async_thumbnail_generator()
    async_thumb.register_on_complete(schedule_thumbnail_broadcast)
    app.state.async_thumb = async_thumb

    # 标签数据随工作区保存：后台跟随改动写入，读入别处的改动后通知前端
    from app.api.websocket import schedule_pack_event
    from app.services.workspace_pack import get_pack_service
    packs = get_pack_service()
    packs.on_loaded = lambda path: schedule_pack_event("workspace_pack_loaded", {"path": path})
    packs.on_attached = lambda path: schedule_pack_event("workspace_pack_attached", {"path": path})
    packs.on_error = lambda path, message: schedule_pack_event("workspace_pack_error", {"path": path, "message": message})
    packs.start()

    # 后台清扫上传图：文件被删除后级联掉的封面、截图引用会留下孤儿图
    app.state.upload_sweep = asyncio.create_task(_sweep_uploads_in_background())

    logger.info("TagHive Sidecar started successfully")
    yield

    from app.api.websocket import active_watches, _scan_jobs
    from app.api.media import cancel_probe
    cancel_probe()
    upload_sweep = getattr(app.state, "upload_sweep", None)
    if upload_sweep is not None and not upload_sweep.done():
        upload_sweep.cancel()
    for job in list(_scan_jobs.values()):
        job["cancel"].set()
    for service in list(active_watches.values()):
        await asyncio.to_thread(service.stop)
    active_watches.clear()
    await asyncio.to_thread(packs.stop)

    # 关闭时清理资源
    if hasattr(app.state, 'watch_service'):
        app.state.watch_service.stop()
    if hasattr(app.state, 'async_thumb'):
        app.state.async_thumb.stop()
    logger.info("TagHive Sidecar stopped")


# 创建 FastAPI 应用
app = FastAPI(
    title="TagHive API",
    description="TagHive Python Sidecar API",
    version=get_app_version(),
    lifespan=lifespan,
)


class UnhandledErrorMiddleware:
    """把未捕获的异常转成 JSON 500 响应，让它经过 CORS 中间件带上跨源头。

    Starlette 默认由最外层的 ServerErrorMiddleware 生成 500，它在 CORS 之外，
    响应不带 Access-Control-Allow-Origin。Tauri 里前端与后端跨源，浏览器会拦下
    这个响应，前端只看到 Network Error，无法区分「服务端出错」与「请求没送达」。
    响应已经开始发送（流式响应中途出错）时无法改写，原样抛出。
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def tracking_send(message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, tracking_send)
        except Exception:
            if started:
                raise
            logger.exception("Unhandled error: %s %s", scope.get("method"), scope.get("path"))
            response = JSONResponse({"detail": "Internal Server Error"}, status_code=500)
            await response(scope, receive, send)


# 先加的中间件在内层。由外到内：TrustedHost → CORS → 鉴权 → 异常兜底 → 路由。
# 异常兜底与鉴权都在 CORS 之内，它们生成的 500、401、403 才带跨源头：
# Tauri 里前端与后端跨源，不带这些头的响应会被浏览器拦下，前端只看到 Network Error，
# 无法据 401 换凭据重发，也无法显示后端的错误说明
app.add_middleware(UnhandledErrorMiddleware)
app.middleware("http")(authorize_request)

# 配置 CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "[::1]"])

# 挂载 REST API
app.include_router(router)

# 挂载 Socket.IO
socket_app = socketio.ASGIApp(sio, other_asgi_app=app)


# 用于直接运行的入口
def main():
    """主入口函数"""
    import uvicorn

    # 强制 stdout/stderr 使用 UTF-8。中文 Windows 默认本地编码 (GBK/CP936)，
    # 而 Rust 端按 UTF-8 读取日志管道，含中文时会解码失败。Rust 侧已设置
    # PYTHONUTF8/PYTHONIOENCODING，此处 reconfigure 为独立运行等场景兜底。
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
        except (AttributeError, ValueError):
            # 流不支持 reconfigure（如已被重定向为非 TextIOWrapper）时忽略
            pass

    # 启动父进程监控：宿主（Tauri 主进程）异常退出时自我终止，避免孤儿残留
    from app.utils.parent_watch import start_parent_watchdog
    start_parent_watchdog()

    port = int(os.environ.get("TAGHIVE_PORT", 8721))
    host = os.environ.get("TAGHIVE_HOST", "127.0.0.1")

    logger.info(f"Starting TagHive Sidecar on {host}:{port}")

    # 禁用 reload 功能，避免 watchfiles 监控日志文件导致循环
    # sidecar 进程不需要热重载功能
    # 禁用默认日志配置，使用我们自己的配置
    uvicorn.run(
        "app.main:socket_app",
        host=host,
        port=port,
        # Windows 客户端提前重置连接时，Proactor 的 shutdown() 可能抛出
        # WinError 10054，中断后续的套接字关闭和服务端连接清理。
        loop="asyncio:SelectorEventLoop" if sys.platform == "win32" else "auto",
        reload=False,
        log_level="info",
        access_log=False,  # 媒体查询参数含会话凭据，禁止写入访问日志。
        log_config=None,  # 禁用 uvicorn 的默认日志配置
    )


if __name__ == "__main__":
    main()
