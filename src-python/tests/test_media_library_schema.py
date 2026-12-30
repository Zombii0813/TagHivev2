"""媒体库的数据库结构与迁移测试（TEST-006，v5 的媒体库与维度迁移，v6 的维度取值能否交叉，
v7 的封面来源与媒体截图）。"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Generator

import pytest

from app.db import session as db_session
from app.db.session import SCHEMA_VERSION, _natural_collation, init_db

# schema v2 时的建表语句：tags 还没有 facet_kind、cover_path，也没有媒体库的三张表
V2_SCHEMA = """
CREATE TABLE files (
    id INTEGER PRIMARY KEY, path TEXT NOT NULL UNIQUE, parent_dir TEXT, name TEXT NOT NULL,
    ext TEXT, size INTEGER NOT NULL, type TEXT NOT NULL, hash TEXT, modified_at FLOAT,
    duration FLOAT, width INTEGER, height INTEGER, bitrate INTEGER, media_probed INTEGER,
    created_at DATETIME, updated_at DATETIME
);
CREATE TABLE tags (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, color TEXT, icon TEXT, description TEXT,
    workspace TEXT, parent_id INTEGER REFERENCES tags(id) ON DELETE SET NULL, created_at DATETIME
);
CREATE TABLE file_tags (
    file_id INTEGER REFERENCES files(id) ON DELETE CASCADE,
    tag_id INTEGER REFERENCES tags(id) ON DELETE CASCADE,
    PRIMARY KEY (file_id, tag_id)
);
CREATE TABLE folder_covers (
    folder_path TEXT PRIMARY KEY, cover_path TEXT NOT NULL, workspace TEXT, updated_at DATETIME
);
CREATE INDEX idx_tags_parent_id ON tags(parent_id);
CREATE INDEX idx_files_name_natural ON files(name COLLATE "NATURAL", id);
CREATE INDEX idx_files_parent_name_natural ON files(parent_dir, name COLLATE "NATURAL", id);
"""


def _connect(path: Path) -> sqlite3.Connection:
    """打开带自然排序规则的原生连接（库里有用到它的索引）。"""
    connection = sqlite3.connect(path)
    connection.create_collation("NATURAL", _natural_collation)
    return connection


def _snapshot(path: Path) -> dict:
    """读出迁移关心的结构与数据。"""
    connection = _connect(path)
    try:
        return {
            "version": connection.execute("PRAGMA user_version").fetchone()[0],
            "tag_columns": {row[1] for row in connection.execute("PRAGMA table_info(tags)")},
            "tables": {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")},
            "indexes": {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='index'")},
            "tags": connection.execute("SELECT id, name, workspace, parent_id FROM tags ORDER BY id").fetchall(),
            "links": connection.execute("SELECT file_id, tag_id FROM file_tags ORDER BY file_id, tag_id").fetchall(),
            "files": connection.execute("SELECT id, path, name FROM files ORDER BY id").fetchall(),
            "library_columns": {row[1] for row in connection.execute("PRAGMA table_info(media_libraries)")},
            "media_meta_columns": {row[1] for row in connection.execute("PRAGMA table_info(media_meta)")},
        }
    finally:
        connection.close()


def _reset_engine() -> None:
    """丢弃全局引擎，下一次 init_db 重新走建表与迁移。"""
    if db_session._engine is not None:
        db_session._engine.dispose()
    db_session._engine = None
    db_session._engine_path = None


@pytest.fixture
def v2_db(tmp_path: Path) -> Generator[Path, None, None]:
    """用 SQL 造一个 schema v2 的数据库，带若干标签、文件和关联。"""
    _reset_engine()
    path = tmp_path / "legacy.db"
    connection = _connect(path)
    connection.executescript(V2_SCHEMA)
    connection.executemany(
        "INSERT INTO files (id, path, parent_dir, name, size, type) VALUES (?, ?, ?, ?, ?, ?)",
        [
            (1, "D:/media/a.mkv", "D:/media", "a.mkv", 10, "video"),
            (2, "D:/media/b.mkv", "D:/media", "b.mkv", 20, "video"),
        ],
    )
    connection.executemany(
        "INSERT INTO tags (id, name, workspace, parent_id) VALUES (?, ?, ?, ?)",
        [
            (1, "导演", "D:/media", None),
            (2, "王家卫", "D:/media", 1),
            (3, "收藏", None, None),
        ],
    )
    connection.executemany("INSERT INTO file_tags (file_id, tag_id) VALUES (?, ?)", [(1, 2), (2, 2), (2, 3)])
    connection.execute("PRAGMA user_version=2")
    connection.commit()
    connection.close()
    yield path
    _reset_engine()


def test_schema_version_is_eight():
    """当前应用的数据库版本号。"""
    assert SCHEMA_VERSION == 8


def test_v2_database_migrates_to_latest(v2_db: Path):
    """v2 的库升级后多出三列、两个索引和四张表，已有数据原样保留。"""
    before = _snapshot(v2_db)
    assert before["version"] == 2
    assert "facet_kind" not in before["tag_columns"]

    init_db(v2_db)
    _reset_engine()
    after = _snapshot(v2_db)

    assert after["version"] == SCHEMA_VERSION
    assert {"facet_kind", "cover_path", "facet_multi"} <= after["tag_columns"]
    assert {"media_libraries", "media_library_roots", "media_library_facets", "media_meta"} <= after["tables"]
    assert {"idx_tags_sibling_name", "idx_file_tags_tag_file", "idx_media_libraries_position"} <= after["indexes"]
    assert after["tags"] == before["tags"]
    assert after["links"] == before["links"]
    assert after["files"] == before["files"]

    # 新列在老数据上是空的
    connection = _connect(v2_db)
    try:
        assert connection.execute("SELECT COUNT(*) FROM tags WHERE facet_kind IS NOT NULL OR cover_path IS NOT NULL").fetchone()[0] == 0
        # 老数据一律可交叉
        assert connection.execute("SELECT COUNT(*) FROM tags WHERE facet_multi IS NOT 1").fetchone()[0] == 0
    finally:
        connection.close()


def test_migration_is_idempotent(v2_db: Path):
    """再次启动不重复迁移，结构与数据不变。"""
    init_db(v2_db)
    _reset_engine()
    first = _snapshot(v2_db)

    init_db(v2_db)
    _reset_engine()
    second = _snapshot(v2_db)

    assert second == first
    assert second["version"] == SCHEMA_VERSION


def test_fresh_database_starts_at_latest(tmp_db: Path):
    """全新的库直接建成最新结构：媒体库没有工作区与单一范围目录两列，标签带 facet_multi。"""
    _reset_engine()
    state = _snapshot(tmp_db)
    assert state["version"] == SCHEMA_VERSION
    assert {"facet_kind", "cover_path", "facet_multi"} <= state["tag_columns"]
    assert {"media_libraries", "media_library_roots", "media_library_facets", "media_meta"} <= state["tables"]
    assert {"idx_tags_sibling_name", "idx_file_tags_tag_file", "idx_media_libraries_position"} <= state["indexes"]
    assert state["library_columns"] == {"id", "name", "card_style", "media_types", "icon", "position", "uid", "changed_at", "created_at"}
    assert "cover_mode" in state["media_meta_columns"]
    assert "media_stills" in state["tables"]
    assert {"idx_media_stills_file_position", "idx_media_stills_path"} <= state["indexes"]


def test_v3_database_gains_tag_file_index(v2_db: Path):
    """v3 的库升级到 v4 只补上 file_tags(tag_id, file_id) 覆盖索引，数据不变。"""
    init_db(v2_db)
    _reset_engine()
    # 退回 v3：去掉 v4 新增的索引并把版本号改回 3
    connection = _connect(v2_db)
    connection.execute("DROP INDEX idx_file_tags_tag_file")
    connection.execute("PRAGMA user_version=3")
    connection.commit()
    connection.close()
    before = _snapshot(v2_db)
    assert "idx_file_tags_tag_file" not in before["indexes"]

    init_db(v2_db)
    _reset_engine()
    after = _snapshot(v2_db)

    assert after["version"] == SCHEMA_VERSION
    assert after["indexes"] == before["indexes"] | {"idx_file_tags_tag_file"}
    assert (after["tags"], after["links"], after["files"]) == (before["tags"], before["links"], before["files"])


# schema v4 时媒体库的三张表：每个库属于一个工作区、只有一个范围目录
V4_MEDIA_SCHEMA = """
ALTER TABLE tags ADD COLUMN facet_kind TEXT;
ALTER TABLE tags ADD COLUMN cover_path TEXT;
CREATE INDEX idx_tags_sibling_name ON tags(workspace, parent_id, name);
CREATE INDEX idx_file_tags_tag_file ON file_tags(tag_id, file_id);
CREATE TABLE media_libraries (
    id INTEGER NOT NULL, workspace TEXT NOT NULL, name TEXT NOT NULL, root_path TEXT NOT NULL,
    card_style TEXT NOT NULL, media_types TEXT NOT NULL, icon TEXT, position INTEGER NOT NULL,
    created_at DATETIME, PRIMARY KEY (id)
);
CREATE INDEX idx_media_libraries_workspace ON media_libraries (workspace, position);
CREATE TABLE media_library_facets (
    library_id INTEGER NOT NULL, tag_id INTEGER NOT NULL, position INTEGER NOT NULL,
    PRIMARY KEY (library_id, tag_id),
    FOREIGN KEY(library_id) REFERENCES media_libraries (id) ON DELETE CASCADE,
    FOREIGN KEY(tag_id) REFERENCES tags (id) ON DELETE CASCADE
);
CREATE INDEX idx_media_library_facets_tag ON media_library_facets (tag_id);
CREATE TABLE media_meta (
    file_id INTEGER NOT NULL, title TEXT, year INTEGER, cover_path TEXT, updated_at DATETIME,
    PRIMARY KEY (file_id), FOREIGN KEY(file_id) REFERENCES files (id) ON DELETE CASCADE
);
"""


@pytest.fixture
def v4_db(tmp_path: Path) -> Generator[Path, None, None]:
    """用 SQL 造一个 schema v4 的数据库：两个工作区各有维度和媒体库，名称互相撞。"""
    _reset_engine()
    path = tmp_path / "v4.db"
    connection = _connect(path)
    connection.executescript(V2_SCHEMA + V4_MEDIA_SCHEMA)
    connection.executemany(
        "INSERT INTO files (id, path, parent_dir, name, size, type) VALUES (?, ?, ?, ?, ?, ?)",
        [
            (1, "D:/media/movies/a.mkv", "D:/media/movies", "a.mkv", 10, "video"),
            (2, "D:/media/movies/b.mkv", "D:/media/movies", "b.mkv", 20, "video"),
            (3, "E:/films/c.mkv", "E:/films", "c.mkv", 30, "video"),
        ],
    )
    connection.executemany(
        "INSERT INTO tags (id, name, workspace, parent_id, facet_kind) VALUES (?, ?, ?, ?, ?)",
        [
            (1, "导演", "D:/media", None, "person"),
            (2, "王家卫", "D:/media", 1, None),
            (3, "收藏", None, None, None),
            (4, "导演", "E:/films", None, "person"),
            (5, "李安", "E:/films", 4, None),
            (6, "类型", None, None, None),
            (7, "类型", "D:/media", None, "category"),
            (8, "动作", "D:/media", 7, None),
            (9, "收藏", "D:/media", None, None),
        ],
    )
    connection.executemany(
        "INSERT INTO file_tags (file_id, tag_id) VALUES (?, ?)", [(1, 2), (2, 2), (2, 3), (2, 8), (3, 5)]
    )
    connection.executemany(
        "INSERT INTO media_libraries (id, workspace, name, root_path, card_style, media_types, icon, position)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (1, "D:/media", "电影", "D:/media/movies", "poster", "video", None, 0),
            (2, "D:/media", "个人", "D:/media", "frame", "video,image", "🎬", 1),
            (3, "E:/films", "电影", "E:/films", "poster", "video", None, 0),
        ],
    )
    connection.executemany(
        "INSERT INTO media_library_facets (library_id, tag_id, position) VALUES (?, ?, ?)",
        [(1, 1, 0), (1, 7, 1), (3, 4, 0)],
    )
    connection.execute("INSERT INTO media_meta (file_id, title, year) VALUES (1, '花样年华', 2000)")
    connection.execute("PRAGMA user_version=4")
    connection.commit()
    connection.close()
    yield path
    _reset_engine()


def test_v4_libraries_and_facets_migrate_to_latest(v4_db: Path):
    """v4 升到最新：范围目录搬进新表，库名全局唯一，维度连同取值改为全局标签，关联都不丢。"""
    before = _snapshot(v4_db)
    init_db(v4_db)
    _reset_engine()
    after = _snapshot(v4_db)

    assert after["version"] == SCHEMA_VERSION
    assert "facet_multi" in after["tag_columns"]
    assert after["library_columns"] == {"id", "name", "card_style", "media_types", "icon", "position", "uid", "changed_at", "created_at"}
    assert "idx_media_libraries_workspace" not in after["indexes"]
    assert "idx_media_libraries_position" in after["indexes"]
    assert after["links"] == before["links"] and after["files"] == before["files"]

    connection = _connect(v4_db)
    try:
        libraries = connection.execute(
            "SELECT id, name, card_style, media_types, icon, position FROM media_libraries ORDER BY position"
        ).fetchall()
        # 按「原工作区、原顺序」排成一份；别的工作区里的同名库加上原工作区名
        assert libraries == [
            (1, "电影", "poster", "video", None, 0),
            (2, "个人", "frame", "video,image", "🎬", 1),
            (3, "电影（films）", "poster", "video", None, 2),
        ]
        assert connection.execute(
            "SELECT library_id, path, position FROM media_library_roots ORDER BY library_id"
        ).fetchall() == [(1, "D:/media/movies", 0), (2, "D:/media", 0), (3, "E:/films", 0)]
        assert connection.execute(
            "SELECT library_id, tag_id, position FROM media_library_facets ORDER BY library_id, position"
        ).fetchall() == [(1, 1, 0), (1, 7, 1), (3, 4, 0)]
        tags = {row[0]: row[1:] for row in connection.execute("SELECT id, name, workspace, parent_id FROM tags")}
        # 维度与取值都成了全局标签；与已有的全局顶级标签重名的维度加上原工作区名
        assert tags[1] == ("导演", None, None) and tags[2] == ("王家卫", None, 1)
        assert tags[4] == ("导演（films）", None, None) and tags[5] == ("李安", None, 4)
        assert tags[7] == ("类型（media）", None, None) and tags[8] == ("动作", None, 7)
        # 普通标签不动
        assert tags[3] == ("收藏", None, None) and tags[6] == ("类型", None, None)
        assert tags[9] == ("收藏", "D:/media", None)
        assert connection.execute("SELECT title, year FROM media_meta").fetchall() == [("花样年华", 2000)]

        # 重建后的表仍与 media_library_roots、media_library_facets 级联
        connection.execute("PRAGMA foreign_keys=ON")
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        connection.execute("DELETE FROM media_libraries WHERE id = 3")
        assert connection.execute("SELECT COUNT(*) FROM media_library_roots WHERE library_id = 3").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM media_library_facets WHERE library_id = 3").fetchone()[0] == 0
        connection.rollback()
    finally:
        connection.close()

    # 再启动一次不重复迁移
    init_db(v4_db)
    _reset_engine()
    assert _snapshot(v4_db) == after


# schema v5 时的标签与媒体库结构：维度已是全局标签，但还没有 facet_multi
V5_SCHEMA = """
CREATE TABLE files (
    id INTEGER PRIMARY KEY, path TEXT NOT NULL UNIQUE, parent_dir TEXT, name TEXT NOT NULL,
    ext TEXT, size INTEGER NOT NULL, type TEXT NOT NULL, hash TEXT, modified_at FLOAT,
    duration FLOAT, width INTEGER, height INTEGER, bitrate INTEGER, media_probed INTEGER,
    created_at DATETIME, updated_at DATETIME
);
CREATE TABLE tags (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, color TEXT, icon TEXT, description TEXT,
    workspace TEXT, parent_id INTEGER REFERENCES tags(id) ON DELETE SET NULL,
    facet_kind TEXT, cover_path TEXT, created_at DATETIME
);
CREATE TABLE file_tags (
    file_id INTEGER REFERENCES files(id) ON DELETE CASCADE,
    tag_id INTEGER REFERENCES tags(id) ON DELETE CASCADE,
    PRIMARY KEY (file_id, tag_id)
);
CREATE TABLE folder_covers (
    folder_path TEXT PRIMARY KEY, cover_path TEXT NOT NULL, workspace TEXT, updated_at DATETIME
);
CREATE INDEX idx_tags_parent_id ON tags(parent_id);
CREATE INDEX idx_tags_sibling_name ON tags(workspace, parent_id, name);
CREATE INDEX idx_file_tags_tag_file ON file_tags(tag_id, file_id);
CREATE INDEX idx_files_name_natural ON files(name COLLATE "NATURAL", id);
CREATE INDEX idx_files_parent_name_natural ON files(parent_dir, name COLLATE "NATURAL", id);
"""


@pytest.fixture
def v5_db(tmp_path: Path) -> Generator[Path, None, None]:
    """用 SQL 造一个 schema v5 的数据库：有维度、取值、普通标签与关联，标签没有 facet_multi。"""
    _reset_engine()
    path = tmp_path / "v5.db"
    connection = _connect(path)
    connection.executescript(V5_SCHEMA)
    connection.executemany(
        "INSERT INTO files (id, path, parent_dir, name, size, type) VALUES (?, ?, ?, ?, ?, ?)",
        [
            (1, "D:/media/a.mkv", "D:/media", "a.mkv", 10, "video"),
            (2, "D:/media/b.mkv", "D:/media", "b.mkv", 20, "video"),
        ],
    )
    connection.executemany(
        "INSERT INTO tags (id, name, workspace, parent_id, facet_kind) VALUES (?, ?, ?, ?, ?)",
        [
            (1, "演员", None, None, "person"),
            (2, "梁朝伟", None, 1, None),
            (3, "张曼玉", None, 1, None),
            (4, "年代", None, None, "category"),
            (5, "2000s", None, 4, None),
            (6, "收藏", "D:/media", None, None),
        ],
    )
    connection.executemany(
        "INSERT INTO file_tags (file_id, tag_id) VALUES (?, ?)", [(1, 2), (1, 3), (1, 5), (2, 2), (2, 6)]
    )
    connection.execute("PRAGMA user_version=5")
    connection.commit()
    connection.close()
    yield path
    _reset_engine()


def test_v5_database_gains_facet_multi(v5_db: Path):
    """v5 升到 v6：标签补上 facet_multi，旧行（含维度）一律可交叉，标签与关联原样保留。"""
    before = _snapshot(v5_db)
    assert before["version"] == 5
    assert "facet_multi" not in before["tag_columns"]

    init_db(v5_db)
    _reset_engine()
    after = _snapshot(v5_db)

    assert after["version"] == SCHEMA_VERSION == 8
    assert after["tag_columns"] == before["tag_columns"] | {"facet_multi", "uid", "changed_at"}
    assert (after["tags"], after["links"], after["files"]) == (before["tags"], before["links"], before["files"])
    connection = _connect(v5_db)
    try:
        assert connection.execute("SELECT id, facet_multi FROM tags ORDER BY id").fetchall() == [
            (1, 1), (2, 1), (3, 1), (4, 1), (5, 1), (6, 1),
        ]
        # 新插入的行不写这一列时同样取默认值 1
        connection.execute("INSERT INTO tags (id, name) VALUES (7, '新标签')")
        assert connection.execute("SELECT facet_multi FROM tags WHERE id = 7").fetchone()[0] == 1
        connection.rollback()
    finally:
        connection.close()

    # 再启动一次不重复迁移
    init_db(v5_db)
    _reset_engine()
    assert _snapshot(v5_db) == after


# schema v6 时的结构：标签已有 facet_multi，media_meta 还没有 cover_mode，也没有 media_stills
V6_SCHEMA = V5_SCHEMA.replace(
    "facet_kind TEXT, cover_path TEXT, created_at DATETIME",
    "facet_kind TEXT, cover_path TEXT, facet_multi BOOLEAN NOT NULL DEFAULT 1, created_at DATETIME",
) + """
CREATE TABLE media_meta (
    file_id INTEGER PRIMARY KEY REFERENCES files(id) ON DELETE CASCADE,
    title TEXT, year INTEGER, cover_path TEXT, updated_at DATETIME
);
CREATE INDEX idx_media_meta_title ON media_meta(title);
CREATE INDEX idx_media_meta_year ON media_meta(year);
"""


@pytest.fixture
def v6_db(tmp_path: Path) -> Generator[Path, None, None]:
    """用 SQL 造一个 schema v6 的数据库：带文件、标签、关联与媒体信息，media_meta 没有 cover_mode。"""
    _reset_engine()
    path = tmp_path / "v6.db"
    connection = _connect(path)
    connection.executescript(V6_SCHEMA)
    connection.executemany(
        "INSERT INTO files (id, path, parent_dir, name, size, type) VALUES (?, ?, ?, ?, ?, ?)",
        [
            (1, "D:/media/a.mkv", "D:/media", "a.mkv", 10, "video"),
            (2, "D:/media/b.mkv", "D:/media", "b.mkv", 20, "video"),
        ],
    )
    connection.executemany(
        "INSERT INTO tags (id, name, workspace, parent_id, facet_kind, facet_multi) VALUES (?, ?, ?, ?, ?, ?)",
        [(1, "演员", None, None, "person", 1), (2, "梁朝伟", None, 1, None, 1)],
    )
    connection.executemany("INSERT INTO file_tags (file_id, tag_id) VALUES (?, ?)", [(1, 2), (2, 2)])
    connection.executemany(
        "INSERT INTO media_meta (file_id, title, year, cover_path) VALUES (?, ?, ?, ?)",
        [(1, "花样年华", 2000, "D:/media/poster.jpg"), (2, None, 1994, None)],
    )
    connection.execute("PRAGMA user_version=6")
    connection.commit()
    connection.close()
    yield path
    _reset_engine()


def test_v6_database_gains_cover_mode_and_stills(v6_db: Path):
    """v6 升到 v7：media_meta 补上 cover_mode（老行为空），新建 media_stills 表与索引，已有数据原样保留。"""
    before = _snapshot(v6_db)
    assert before["version"] == 6
    assert "cover_mode" not in before["media_meta_columns"]
    assert "media_stills" not in before["tables"]

    init_db(v6_db)
    _reset_engine()
    after = _snapshot(v6_db)

    assert after["version"] == SCHEMA_VERSION == 8
    assert after["media_meta_columns"] == before["media_meta_columns"] | {"cover_mode"}
    assert "media_stills" in after["tables"]
    assert {"idx_media_stills_file_position", "idx_media_stills_path"} <= after["indexes"]
    assert (after["tags"], after["links"], after["files"]) == (before["tags"], before["links"], before["files"])
    connection = _connect(v6_db)
    try:
        assert connection.execute(
            "SELECT file_id, title, year, cover_path, cover_mode FROM media_meta ORDER BY file_id"
        ).fetchall() == [(1, "花样年华", 2000, "D:/media/poster.jpg", None), (2, None, 1994, None, None)]
        still_columns = {row[1] for row in connection.execute("PRAGMA table_info(media_stills)")}
        assert still_columns == {"id", "file_id", "path", "position", "created_at"}
        # 截图随文件级联删除；同一文件同一张图只能登记一次
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("INSERT INTO media_stills (file_id, path, position) VALUES (1, 'S:/stills/a.png', 0)")
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute("INSERT INTO media_stills (file_id, path, position) VALUES (1, 'S:/stills/a.png', 1)")
        connection.execute("DELETE FROM files WHERE id = 1")
        assert connection.execute("SELECT COUNT(*) FROM media_stills").fetchone()[0] == 0
        connection.rollback()
    finally:
        connection.close()

    # 再启动一次不重复迁移
    init_db(v6_db)
    _reset_engine()
    assert _snapshot(v6_db) == after


def test_newer_database_is_rejected(tmp_path: Path):
    """库的版本高于应用支持的版本时拒绝启动，不动数据。"""
    _reset_engine()
    path = tmp_path / "future.db"
    connection = _connect(path)
    connection.executescript(V2_SCHEMA)
    connection.execute(f"PRAGMA user_version={SCHEMA_VERSION + 1}")
    connection.commit()
    connection.close()
    try:
        with pytest.raises(RuntimeError):
            init_db(path)
    finally:
        _reset_engine()
    assert _snapshot(path)["version"] == SCHEMA_VERSION + 1
