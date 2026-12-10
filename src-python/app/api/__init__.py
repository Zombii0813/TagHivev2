"""API 模块"""

from fastapi import APIRouter

from .routes import router as main_router
from .media import router as media_router
from .thumbnails import router as thumbnail_router
from .library import router as library_router
from .stills import router as stills_router
from .file_upload import router as file_upload_router
from .file_import import router as file_import_router

# 合并所有路由
router = APIRouter()
router.include_router(main_router)
router.include_router(thumbnail_router)
router.include_router(media_router)
router.include_router(library_router)
router.include_router(stills_router)
router.include_router(file_upload_router)
router.include_router(file_import_router)

__all__ = ["router"]
