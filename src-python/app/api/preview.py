"""原文件预览沿用 Starlette 的范围解析与缓存校验，读取时允许 Windows 改名。"""

from __future__ import annotations

import os
import stat
from secrets import token_hex

import anyio
from starlette.datastructures import MutableHeaders
from starlette.responses import FileResponse, Response

from ..utils.media_reader import open_media


class PreviewResponse(FileResponse):
    """复用 FileResponse 的请求分派，三个响应分支共用同一个可改名的文件句柄。"""

    async def __call__(self, scope, receive, send):
        """从同一句柄取文件大小并读取数据，避免响应发出后旧路径已失效。"""
        try:
            stream = await anyio.to_thread.run_sync(open_media, self.path)
        except FileNotFoundError:
            # 列表返回后、请求开始前可能恰好改名。
            return await Response(status_code=404)(scope, receive, send)
        with stream:
            self.source = stream
            self.stat_result = os.fstat(stream.fileno())
            if not stat.S_ISREG(self.stat_result.st_mode):
                return await Response(status_code=404)(scope, receive, send)
            self.set_stat_headers(self.stat_result)
            # Uvicorn 在客户端断开后可能静默丢弃发送的数据。主动监听断开事件，
            # 避免拖动进度条时旧的 Range 请求继续读到文件末尾。
            async with anyio.create_task_group() as tasks:
                async def watch_disconnect():
                    """播放器取消请求时停止传输，让外层上下文关闭文件。"""
                    while True:
                        if (await receive())["type"] == "http.disconnect":
                            tasks.cancel_scope.cancel()
                            return

                tasks.start_soon(watch_disconnect)
                await super().__call__(scope, receive, send)
                tasks.cancel_scope.cancel()

    async def _handle_simple(self, send, send_header_only, send_pathsend):
        """发送整文件，避免服务器用路径重新打开一个不共享删除的句柄。"""
        await self._send_ranges(send, send_header_only, [(0, self.stat_result.st_size)])

    async def _handle_single_range(self, send, start, end, file_size, send_header_only):
        """发送浏览器播放和拖动进度条使用的单段数据。"""
        await self._send_ranges(send, send_header_only, [(start, end)], partial=True)

    async def _handle_multiple_ranges(self, send, ranges, file_size, send_header_only):
        """共享一个句柄发送所有区间，避免中途改名后按旧路径重新打开。"""
        await self._send_ranges(send, send_header_only, ranges, partial=True)

    async def _send_ranges(self, send, head, ranges, partial=False):
        """发送预览数据，断开连接或取消时也关闭文件。

        Args:
            send: ASGI 消息发送函数。
            head: 是否只发送响应头。
            ranges: 已校验、右端不含的字节区间。
            partial: 是否为范围请求。
        """
        headers = MutableHeaders(raw=list(self.raw_headers))
        size = self.stat_result.st_size
        multipart = len(ranges) > 1
        if multipart:
            boundary = token_hex(13)
            length, part_header = self.generate_multipart(ranges, boundary, size, headers["content-type"])
            headers["content-type"] = f"multipart/byteranges; boundary={boundary}"
            headers["content-length"] = str(length)
        elif partial:
            start, end = ranges[0]
            headers["content-range"] = f"bytes {start}-{end - 1}/{size}"
            headers["content-length"] = str(end - start)

        await send({"type": "http.response.start", "status": 206 if partial else self.status_code, "headers": headers.raw})
        if head:
            await send({"type": "http.response.body", "body": b""})
            return

        source = self.source
        for start, end in ranges:
            if multipart:
                await send({"type": "http.response.body", "body": part_header(start, end), "more_body": True})
            if start or multipart:
                await anyio.to_thread.run_sync(source.seek, start)
            while start < end:
                chunk = await anyio.to_thread.run_sync(source.read, min(self.chunk_size, end - start))
                if not chunk:
                    raise OSError("预览文件提前结束")
                start += len(chunk)
                await send({"type": "http.response.body", "body": chunk, "more_body": True})
            if multipart:
                await send({"type": "http.response.body", "body": b"\r\n", "more_body": True})
        ending = f"--{boundary}--".encode("ascii") if multipart else b""
        await send({"type": "http.response.body", "body": ending})
