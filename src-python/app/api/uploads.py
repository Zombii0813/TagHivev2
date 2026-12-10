"""上传图片请求体的公共读取

封面上传（POST /api/library/cover-upload）与媒体截图上传（POST /api/files/{id}/stills）
都把图片的原始字节放在请求体里（不用 multipart，避免引入 python-multipart 依赖），
按流读取并累计大小，超过上限立即中止。
"""

from __future__ import annotations

from fastapi import HTTPException, Request

from ..services import cover_store


def image_too_large() -> HTTPException:
    """图片超过大小上限时的 413 错误。

    Returns:
        HTTPException(413)
    """
    limit_mb = cover_store.MAX_COVER_BYTES // (1024 * 1024)
    return HTTPException(status_code=413, detail=f"图片太大，不能超过 {limit_mb} MB" if limit_mb else "图片太大")


async def read_image_body(request: Request) -> bytes:
    """按流读取上传图片的请求体，超过 cover_store.MAX_COVER_BYTES 立即中止。

    先看 content-length，声明超限直接拒绝；再边读边累计，防止不带或谎报长度。

    Args:
        request: 原始请求

    Returns:
        请求体字节，非空

    Raises:
        HTTPException: 请求体为空（400）、超过大小上限（413）
    """
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > cover_store.MAX_COVER_BYTES:
        raise image_too_large()
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > cover_store.MAX_COVER_BYTES:
            raise image_too_large()
        chunks.append(chunk)
    raw = b"".join(chunks)
    if not raw:
        raise HTTPException(status_code=400, detail="没有收到图片")
    return raw
