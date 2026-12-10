"""explorer 浏览模式子目录派生测试

验证 _build_child_dirs：
- 直接子目录来自文件系统扫描（含空目录），按资源管理器规则排序
- file_count 为直接子文件数
- cover_file_ids 取子目录内（含深层）前若干个 image/video 文件
- cover_files 与 cover_file_ids 同一批，带路径、大小与修改时间
- get_folder_info：资源管理器详情栏的目录统计（子树统计走路径索引，不整表扫描）
- path_range_prefix：与 path_prefix 取到同一批行的区间版子树条件
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.api.routes import _build_child_dirs, _COVER_LIMIT
from app.db import Repo
from tests.conftest import make_meta


def _seed(root: Path, repo: Repo) -> None:
    """在磁盘建目录结构，并把媒体文件写入 DB。

    结构：
        root/
          a/           (2 张图 + 1 个深层视频)
            1.jpg, 2.jpg
            sub/3.mp4
          b/           (空目录，无文件)
          c/           (仅 1 个非媒体 txt)
            note.txt
    """
    for d in ["a", "a/sub", "b", "c"]:
        (root / d).mkdir(parents=True, exist_ok=True)

    rp = root.as_posix()
    repo.upsert_file(make_meta(f"{rp}/a/1.jpg", type_="image"))
    repo.upsert_file(make_meta(f"{rp}/a/2.jpg", type_="image"))
    repo.upsert_file(make_meta(f"{rp}/a/sub/3.mp4", type_="video"))
    repo.upsert_file(make_meta(f"{rp}/c/note.txt", type_="document"))


def test_child_dirs_listed_with_empty_dir(repo: Repo, tmp_path: Path):
    """三个子目录均返回，含空目录 b"""
    root = tmp_path / "ws"
    root.mkdir()
    _seed(root, repo)

    dirs = _build_child_dirs(root, root.as_posix(), repo)
    names = [d.name for d in dirs]
    assert names == ["a", "b", "c"]


def test_child_dir_file_count_is_direct(repo: Repo, tmp_path: Path):
    """file_count 只统计直接子文件，不含深层"""
    root = tmp_path / "ws"
    root.mkdir()
    _seed(root, repo)

    by_name = {d.name: d for d in _build_child_dirs(root, root.as_posix(), repo)}
    assert by_name["a"].file_count == 2  # 1.jpg, 2.jpg（不含 sub/3.mp4）
    assert by_name["b"].file_count == 0
    assert by_name["c"].file_count == 1  # note.txt


def test_child_dir_cover_includes_deep_media(repo: Repo, tmp_path: Path):
    """封面取深层媒体文件，非媒体与空目录封面为空"""
    root = tmp_path / "ws"
    root.mkdir()
    _seed(root, repo)

    by_name = {d.name: d for d in _build_child_dirs(root, root.as_posix(), repo)}
    # a 目录：2 张图 + 深层 1 个视频 = 3 个封面候选（不超过上限）
    assert len(by_name["a"].cover_file_ids) == 3
    assert len(by_name["a"].cover_file_ids) <= _COVER_LIMIT
    # b 空目录、c 仅有非媒体文件 → 无封面
    assert by_name["b"].cover_file_ids == []
    assert by_name["c"].cover_file_ids == []


def test_child_dir_cover_capped(repo: Repo, tmp_path: Path):
    """封面数量不超过 _COVER_LIMIT"""
    root = tmp_path / "ws"
    root.mkdir()
    (root / "many").mkdir()
    rp = root.as_posix()
    for i in range(_COVER_LIMIT + 5):
        repo.upsert_file(make_meta(f"{rp}/many/{i}.jpg", type_="image"))

    by_name = {d.name: d for d in _build_child_dirs(root, rp, repo)}
    assert len(by_name["many"].cover_file_ids) == _COVER_LIMIT


def test_child_dir_custom_cover_returned(repo: Repo, tmp_path: Path):
    """设置自定义封面后，_build_child_dirs 在 cover_path 中返回该路径"""
    root = tmp_path / "ws"
    root.mkdir()
    _seed(root, repo)
    rp = root.as_posix()

    # 未设置时 cover_path 为 None
    before = {d.name: d for d in _build_child_dirs(root, rp, repo)}
    assert before["a"].cover_path is None

    # 设置 a 目录自定义封面
    repo.set_folder_cover(f"{rp}/a", f"{rp}/a/1.jpg", rp)
    after = {d.name: d for d in _build_child_dirs(root, rp, repo)}
    assert after["a"].cover_path == f"{rp}/a/1.jpg"
    # 九宫格候选仍返回，前端优先用自定义封面
    assert len(after["a"].cover_file_ids) > 0
    # 其他目录不受影响
    assert after["b"].cover_path is None

    # 清除后恢复 None
    repo.clear_folder_cover(f"{rp}/a")
    cleared = {d.name: d for d in _build_child_dirs(root, rp, repo)}
    assert cleared["a"].cover_path is None


def test_child_dir_cover_files_carry_paths(repo: Repo, tmp_path: Path):
    """cover_files 与 cover_file_ids 是同一批文件，带路径、大小与修改时间（前端按路径对应 thumbnail_ready）"""
    root = tmp_path / "ws"
    root.mkdir()
    _seed(root, repo)

    by_name = {d.name: d for d in _build_child_dirs(root, root.as_posix(), repo)}
    a = by_name["a"]
    assert [c.id for c in a.cover_files] == a.cover_file_ids
    paths = sorted(c.path for c in a.cover_files)
    assert paths[0].endswith("/a/1.jpg")
    assert paths[1].endswith("/a/2.jpg")
    assert paths[2].endswith("/a/sub/3.mp4")
    for cover in a.cover_files:
        assert cover.size == 1024
        assert cover.modified_at == 1700000000.0
    assert by_name["b"].cover_files == []
    assert by_name["c"].cover_files == []


@pytest.mark.asyncio
async def test_folder_info_counts(repo: Repo, tmp_path: Path):
    """目录详情：直接子目录数、直接子文件数、含子目录的文件数与总大小；不存在的目录 404"""
    from fastapi import HTTPException

    from app.api.routes import get_folder_info

    root = tmp_path / "ws"
    root.mkdir()
    _seed(root, repo)
    rp = root.as_posix()
    repo.session.commit()

    info = await get_folder_info(path=f"{rp}/a", repo=repo)
    assert info.path == f"{rp}/a"
    assert info.dir_count == 1  # sub
    assert info.file_count == 2  # 1.jpg、2.jpg
    assert info.deep_file_count == 3  # 含 sub/3.mp4
    assert info.deep_size == 3 * 1024
    assert info.modified_at is not None

    empty = await get_folder_info(path=f"{rp}/b", repo=repo)
    assert (empty.dir_count, empty.file_count, empty.deep_file_count, empty.deep_size) == (0, 0, 0, 0)

    # 同名前缀的兄弟目录不算进来（a 与 ab）
    (root / "ab").mkdir()
    repo.upsert_file(make_meta(f"{rp}/ab/x.jpg", type_="image"))
    repo.session.commit()
    again = await get_folder_info(path=f"{rp}/a", repo=repo)
    assert again.deep_file_count == 3

    with pytest.raises(HTTPException) as excinfo:
        await get_folder_info(path=f"{rp}/missing", repo=repo)
    assert excinfo.value.status_code == 404


@pytest.mark.parametrize("include_self", [False, True])
def test_path_range_prefix_matches_like_prefix(repo: Repo, tmp_path: Path, include_self: bool):
    """区间版子树条件与 LIKE 版取到同一批行：同名前缀的兄弟目录、通配符、中文和目录本身都不错位"""
    from sqlalchemy import select

    from app.db.models import File
    from app.utils.paths import path_prefix, path_range_prefix

    rp = (tmp_path / "ws").as_posix()
    names = [
        "a", "a/1.jpg", "a/sub/2.jpg", "a/sub/deep/3.mp4",  # a 本身、直接子文件与深层文件
        "ab/x.jpg", "a0/x.jpg", "a.b/x.jpg", "a b/x.jpg", "a-b/x.jpg",  # 与 a 同前缀的兄弟
        "a_b/x.jpg", "a%b/x.jpg", "中文/图.jpg", "中文目录/图.jpg",  # 通配符与非 ASCII
    ]
    for name in names:
        repo.upsert_file(make_meta(f"{rp}/{name}"))
    repo.session.commit()

    for root in (f"{rp}/a", f"{rp}/a/", f"{rp}/a_b", f"{rp}/a%b", f"{rp}/中文", rp):
        like_rows = set(repo.session.scalars(select(File.path).where(path_prefix(File.path, root, include_self))))
        range_rows = set(repo.session.scalars(select(File.path).where(path_range_prefix(File.path, root, include_self))))
        assert range_rows == like_rows, root
    # a 的子树只有它自己的三个文件（include_self 时再加上路径恰好等于 a 的那一行）
    subtree = set(repo.session.scalars(select(File.path).where(path_range_prefix(File.path, f"{rp}/a", include_self))))
    expected = {f"{rp}/a/1.jpg", f"{rp}/a/sub/2.jpg", f"{rp}/a/sub/deep/3.mp4"}
    assert subtree == (expected | {f"{rp}/a"} if include_self else expected)


@pytest.mark.asyncio
async def test_folder_info_subtree_stats_use_path_index(repo: Repo, tmp_path: Path):
    """目录详情的子树统计走 idx_files_path 的区间查找，不整表扫描 files"""
    from sqlalchemy import event

    from app.api.routes import get_folder_info

    root = tmp_path / "ws"
    root.mkdir()
    _seed(root, repo)
    rp = root.as_posix()
    repo.session.commit()

    captured: list[tuple[str, tuple]] = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        """记下子树统计那条聚合查询（带 sum(files.size) 的那条）。"""
        if "sum(files.size)" in statement:
            captured.append((statement, tuple(parameters)))

    engine = repo.session.get_bind()
    event.listen(engine, "before_cursor_execute", capture)
    try:
        info = await get_folder_info(path=f"{rp}/a", repo=repo)
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert info.deep_file_count == 3

    assert len(captured) == 1
    statement, parameters = captured[0]
    assert " LIKE " not in statement.upper()
    plan = repo.session.connection().exec_driver_sql(f"EXPLAIN QUERY PLAN {statement}", parameters).all()
    detail = " | ".join(str(row[-1]) for row in plan)
    # 按路径索引取区间（idx_files_path，或等价的 path 唯一约束索引），不是整表扫描
    assert "SCAN files" not in detail, detail
    assert "SEARCH files USING" in detail, detail
