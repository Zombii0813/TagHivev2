"""外部文件拖入复制的测试：按流写盘、重名改名、建目录、失败与中断不留文件。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from starlette.requests import ClientDisconnect

from app.api import file_upload
from app.db import Repo
from app.utils.ignore import UPLOAD_PART_SUFFIX, should_ignore


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    """建一个空的工作区目录。

    Returns:
        工作区根目录
    """
    root = tmp_path / "workspace"
    root.mkdir()
    return root


@pytest.fixture
def client(tmp_db: Path):
    """只挂拖入复制路由的测试客户端，数据库用临时库。

    Yields:
        TestClient
    """
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(file_upload.router)
    with TestClient(app) as test_client:
        yield test_client


def _upload(client, root: Path, target: Path, name: str, content: bytes, **params):
    """上传一个文件。

    Args:
        client: 测试客户端
        root: 工作区根目录
        target: 目标目录
        name: 文件名
        content: 文件内容
        **params: 追加的查询参数

    Returns:
        响应
    """
    return client.post(
        "/api/files/upload",
        params={"root_path": str(root), "target_dir": str(target), "name": name, **params},
        content=content,
        headers={"Content-Type": "application/octet-stream"},
    )


def _names(directory: Path) -> list[str]:
    """目录下的项目名，按名称排序。"""
    return sorted(entry.name for entry in directory.iterdir())


class TestUploadFile:
    """POST /api/files/upload。"""

    def test_writes_content_and_indexes_file(self, client, repo: Repo, workspace: Path):
        """文件内容原样写入目标目录并入库，修改时间设回原文件的，不留临时文件。"""
        content = os.urandom(file_upload.FLUSH_BYTES + 12345)  # 跨过一次落盘阈值
        response = _upload(client, workspace, workspace, "片段.bin", content, modified_ms=1_600_000_000_000)

        assert response.status_code == 200
        saved = workspace / "片段.bin"
        assert saved.read_bytes() == content
        assert saved.stat().st_mtime == pytest.approx(1_600_000_000, abs=2)
        assert _names(workspace) == ["片段.bin"]

        body = response.json()
        assert body["path"] == saved.as_posix()
        assert body["size"] == len(content)
        assert body["tag_ids"] == []
        row = repo.get_file_by_path(saved.as_posix())
        assert row is not None and row.id == body["id"]

    def test_existing_name_is_kept_and_copy_gets_a_suffix(self, client, repo: Repo, workspace: Path):
        """目标目录已有同名文件：不覆盖，新文件改名为「名称 (1)」。"""
        (workspace / "a.txt").write_bytes(b"old")
        response = _upload(client, workspace, workspace, "a.txt", b"new")

        assert response.status_code == 200
        assert response.json()["name"] == "a (1).txt"
        assert (workspace / "a.txt").read_bytes() == b"old"
        assert (workspace / "a (1).txt").read_bytes() == b"new"

    def test_empty_file_is_accepted(self, client, workspace: Path):
        """空文件照常复制。"""
        response = _upload(client, workspace, workspace, "empty.txt", b"")
        assert response.status_code == 200
        assert (workspace / "empty.txt").stat().st_size == 0

    def test_target_outside_workspace_is_rejected(self, client, workspace: Path, tmp_path: Path):
        """目标目录不在工作区内：400，什么也不写。"""
        outside = tmp_path / "outside"
        outside.mkdir()
        response = _upload(client, workspace, outside, "a.txt", b"x")
        assert response.status_code == 400
        assert _names(outside) == []

    def test_missing_target_is_rejected(self, client, workspace: Path):
        """目标目录不存在：404。"""
        response = _upload(client, workspace, workspace / "missing", "a.txt", b"x")
        assert response.status_code == 404

    @pytest.mark.parametrize("name", ["../a.txt", "sub/a.txt", "a?.txt", "CON", ""])
    def test_invalid_name_is_rejected(self, client, workspace: Path, name: str):
        """文件名带路径、非法字符或是保留名称：400，什么也不写。"""
        response = _upload(client, workspace, workspace, name, b"x")
        assert response.status_code in (400, 422)
        assert _names(workspace) == []

    def test_failure_after_receiving_leaves_nothing(self, client, repo: Repo, workspace: Path, monkeypatch):
        """收完文件后入库前出错：正式文件与临时文件都不留，也不入库。"""

        def fail(path: Path):
            """模拟读取文件信息失败。"""
            raise OSError("injected failure")

        monkeypatch.setattr(file_upload, "build_file_meta", fail)
        response = _upload(client, workspace, workspace, "a.txt", b"data")

        assert response.status_code == 500
        assert _names(workspace) == []
        assert repo.get_file_by_path((workspace / "a.txt").as_posix()) is None

    def test_full_disk_reports_507(self, client, workspace: Path, monkeypatch):
        """磁盘已满：507，不留文件。"""
        import errno

        async def fail(request, path: Path):
            """模拟写盘时磁盘已满。"""
            path.write_bytes(b"partial")
            raise OSError(errno.ENOSPC, "No space left on device")

        monkeypatch.setattr(file_upload, "_receive_to_file", fail)
        response = _upload(client, workspace, workspace, "a.txt", b"data")

        assert response.status_code == 507
        assert _names(workspace) == []

    async def test_client_disconnect_leaves_nothing(self, tmp_db: Path, workspace: Path):
        """请求体没传完就断开：已收到的部分随临时文件删除。"""

        class BrokenRequest:
            """传了一块就断开的请求。"""

            async def stream(self):
                """先给一块数据，再报告客户端断开。"""
                yield b"partial"
                raise ClientDisconnect()

        response = await file_upload.upload_file(
            BrokenRequest(), root_path=str(workspace), target_dir=str(workspace), name="a.bin"
        )

        assert response.status_code == file_upload.CLIENT_CLOSED_REQUEST
        assert _names(workspace) == []

    def test_part_files_are_ignored_by_scan_and_watch(self, workspace: Path):
        """没收完整的临时文件不会被扫描或监听索引。"""
        assert should_ignore(workspace / f"abc{UPLOAD_PART_SUFFIX}", workspace)
        assert should_ignore(workspace / "sub" / f"ABC{UPLOAD_PART_SUFFIX.upper()}", workspace)
        assert not should_ignore(workspace / "movie.part", workspace)


class TestCreateUploadFolders:
    """POST /api/files/upload/folders。"""

    def _create(self, client, root: Path, target: Path, folders: list[str]):
        """按给定结构建目录。

        Returns:
            响应
        """
        return client.post(
            "/api/files/upload/folders",
            json={"root_path": str(root), "target_dir": str(target), "folders": folders},
        )

    def test_creates_nested_and_empty_folders(self, client, workspace: Path):
        """按原结构建出各级目录，空目录也建；没有列出的上级目录一并建出。"""
        response = self._create(client, workspace, workspace, ["相册", "相册/2024", "相册/空", "资料/合同/扫描件"])

        assert response.status_code == 200
        assert response.json()["roots"] == {"相册": "相册", "资料": "资料"}
        assert (workspace / "相册" / "2024").is_dir()
        assert (workspace / "相册" / "空").is_dir()
        assert (workspace / "资料" / "合同" / "扫描件").is_dir()

    def test_conflicting_top_folder_is_renamed(self, client, workspace: Path):
        """顶层目录重名：建成「名称 (1)」，已有目录不动，下级目录跟着进新目录。"""
        (workspace / "相册" / "旧").mkdir(parents=True)
        response = self._create(client, workspace, workspace, ["相册/2024", "相册"])

        assert response.status_code == 200
        assert response.json()["roots"] == {"相册": "相册 (1)"}
        assert _names(workspace / "相册") == ["旧"]
        assert _names(workspace / "相册 (1)") == ["2024"]

    def test_invalid_folder_name_creates_nothing(self, client, workspace: Path):
        """有一个目录名不合法：400，一个目录也不建。"""
        response = self._create(client, workspace, workspace, ["相册", "相册/../外面"])
        assert response.status_code == 400
        assert _names(workspace) == []

    def test_target_outside_workspace_is_rejected(self, client, workspace: Path, tmp_path: Path):
        """目标目录不在工作区内：400。"""
        outside = tmp_path / "outside"
        outside.mkdir()
        response = self._create(client, workspace, outside, ["相册"])
        assert response.status_code == 400
        assert _names(outside) == []

    def test_upload_into_created_folder(self, client, repo: Repo, workspace: Path):
        """先建目录再把文件写进改名后的目录：文件落在新目录里并入库。"""
        (workspace / "相册").mkdir()
        roots = self._create(client, workspace, workspace, ["相册/2024"]).json()["roots"]
        target = workspace / roots["相册"] / "2024"

        response = _upload(client, workspace, target, "a.jpg", b"image")

        assert response.status_code == 200
        assert (workspace / "相册 (1)" / "2024" / "a.jpg").read_bytes() == b"image"
        assert _names(workspace / "相册") == []
        assert repo.get_file_by_path((target / "a.jpg").as_posix()) is not None
