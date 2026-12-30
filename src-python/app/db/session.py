from __future__ import annotations

import functools
import re
import sys
from pathlib import Path
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session, declarative_base, sessionmaker
from sqlalchemy.pool import QueuePool

Base = declarative_base()
SessionLocal = sessionmaker(autoflush=False, autocommit=False)
_engine = None
_engine_path: Path | None = None

# 自然排序（natural sort）用的排序规则名称。
# SQLite 默认按字符串码点比较，导致 "10" 排在 "2" 前面；
# 该 collation 让文件名按 Windows 资源管理器的规则排序（符号 < 数字 < 字母，
# 且数字段按数值大小比较），实现 1,2,...,10,11 的直觉顺序。
NATURAL_COLLATION = "NATURAL"

# 拆分「连续数字」与「非数字」片段，供跨平台回退的自然排序键使用
_NATURAL_SPLIT_RE = re.compile(r"(\d+)")

# Windows 平台优先复用资源管理器同款排序函数 StrCmpLogicalW，
# 保证符号、数字、字母的相对顺序与文件管理器完全一致。
_STRCMPLOGICAL = None
if sys.platform == "win32":
    try:
        import ctypes
        from ctypes import wintypes

        _fn = ctypes.windll.shlwapi.StrCmpLogicalW
        _fn.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        _fn.restype = ctypes.c_int
        _STRCMPLOGICAL = _fn
    except Exception:  # pragma: no cover - 极端环境下 shlwapi 不可用时回退
        _STRCMPLOGICAL = None


def _natural_sort_key(value: str) -> list:
    """生成跨平台自然排序键：数字段转整数比较，其余按小写字符串比较

    仅在非 Windows（无 StrCmpLogicalW）时作为回退使用。
    例如 "img12.png" -> ["img", 12, ".png"]，使数字段按数值而非字典序排序。
    """
    parts = _NATURAL_SPLIT_RE.split(value or "")
    # 偶数索引为非数字片段（大小写不敏感），奇数索引为数字片段（转 int）
    return [
        int(part) if index % 2 == 1 else part.lower()
        for index, part in enumerate(parts)
    ]


def _natural_collation(a: str, b: str) -> int:
    """SQLite 自定义排序规则：按自然顺序比较两个字符串

    Windows 上直接委托给 StrCmpLogicalW（资源管理器同款）；其余平台走
    Python 分段回退。返回 -1 / 0 / 1，供 ORDER BY ... COLLATE NATURAL 调用。
    """
    if _STRCMPLOGICAL is not None:
        return _STRCMPLOGICAL(a or "", b or "")

    ka, kb = _natural_sort_key(a), _natural_sort_key(b)
    # list 之间可能因元素类型（int vs str）不同而无法直接比较，
    # 逐段比较并对类型不一致的段回退到字符串比较，避免 TypeError。
    for xa, xb in zip(ka, kb):
        if type(xa) is not type(xb):
            xa, xb = str(xa), str(xb)
        if xa < xb:
            return -1
        if xa > xb:
            return 1
    if len(ka) < len(kb):
        return -1
    if len(ka) > len(kb):
        return 1
    return 0


# 供 Python 端排序（如目录树）复用的 key，与 SQL 层 collation 行为一致
natural_sort_key = functools.cmp_to_key(_natural_collation)


def _register_natural_collation(engine) -> None:
    """在每个新建的 SQLite 连接上注册自然排序 collation

    连接池会复用/新建连接，需在 connect 事件上注册，确保池中每条
    DBAPI 连接都可用 COLLATE NATURAL。
    """

    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_conn, _connection_record):  # noqa: ANN001
        dbapi_conn.create_collation(NATURAL_COLLATION, _natural_collation)
        dbapi_conn.execute("PRAGMA foreign_keys=ON")
        dbapi_conn.execute("PRAGMA busy_timeout=30000")
        dbapi_conn.execute("PRAGMA synchronous=NORMAL")


# 写语句的开头关键字（含建表、删表等结构改动）。以 WITH 开头的写语句、触发器带出的改动
# 不靠关键字识别，由连接上累计改动的行数识别，见 _register_change_tracking
_WRITE_KEYWORDS = ("INSERT", "UPDATE", "DELETE", "REPLACE", "CREATE", "DROP", "ALTER")
# 连接信息字典里的标记：这条连接自借出以来改过数据（提交或回滚后随归还清除）
_PENDING_WRITE_KEY = "taghive_pending_write"
# 连接信息字典里记下的 sqlite3.Connection.total_changes，用来发现新的改动
_TOTAL_CHANGES_KEY = "taghive_total_changes"


# 会改变标签数据的写语句，见 _changes_tag_data
_WRITE_TARGET = re.compile(r'\s*(INSERT|REPLACE|UPDATE|DELETE)\b(?:\s+OR\s+\w+)?(?:\s+(?:INTO|FROM))?\s+"?(\w+)', re.IGNORECASE)
_TAG_DATA_TABLES = frozenset((
    "tags", "file_tags", "media_meta", "media_stills", "folder_covers", "tag_orders",
    "media_libraries", "media_library_roots", "media_library_facets",
))
_SETS_FILE_PATH = re.compile(r"\bSET\b.*\bpath\s*=", re.IGNORECASE | re.DOTALL)
# 连接信息字典里的标记：这条连接自借出以来改过标签数据
_PENDING_TAG_WRITE_KEY = "taghive_pending_tag_write"


def _changes_tag_data(statement: str) -> bool:
    """判断一条写语句会不会改变存进工作区的标签数据。

    补探测时长、生成缩略图这类写入很频繁，与标签无关，不该让每个工作区重新核对一遍。

    Args:
        statement: 写语句

    Returns:
        改的是标签、关联、媒体信息、媒体库，或增删、移动了文件时为 True；认不出的也算
    """
    match = _WRITE_TARGET.match(statement)
    if match is None:
        return True
    verb, table = match.group(1).upper(), match.group(2).lower()
    if table == "files":
        return verb != "UPDATE" or _SETS_FILE_PATH.search(statement) is not None
    return table in _TAG_DATA_TABLES


def _is_write_statement(statement: str) -> bool:
    """判断一条 SQL 是否以写语句关键字开头。

    Args:
        statement: 即将执行的 SQL 文本

    Returns:
        以写语句关键字开头时为 True
    """
    return statement.lstrip()[:7].upper().startswith(_WRITE_KEYWORDS)


def _register_change_tracking(engine) -> None:
    """跟踪写入，维护 core.query_cache 的数据版本号。

    两种信号任一出现就算写入：语句以写语句关键字开头（执行前判断，语句执行失败也算），
    或者连接上累计改动的行数（sqlite3.Connection.total_changes，含触发器改动的行）
    比上次记下的多了（执行后判断，覆盖以 WITH 开头的 INSERT/UPDATE/DELETE）。
    出现写入时版本号立即加一，并给连接打上「有未提交的写入」标记；带标记的连接
    归还连接池时（Session 在提交或回滚后立即归还）再加一。第二次加一保证：提交之前
    按新版本号缓存的旧数据，在提交之后也不会再被取到。

    Args:
        engine: 刚创建的 SQLAlchemy 引擎
    """
    from ..core.query_cache import bump_data_generation, bump_tag_data_generation

    def mark_written(info: dict, statement: str) -> None:
        """给连接打上未提交写入的标记，版本号加一。"""
        info[_PENDING_WRITE_KEY] = True
        if not info.get(_PENDING_TAG_WRITE_KEY) and _changes_tag_data(statement):
            info[_PENDING_TAG_WRITE_KEY] = True
        bump_data_generation()

    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_conn, connection_record):  # noqa: ANN001
        connection_record.info[_TOTAL_CHANGES_KEY] = dbapi_conn.total_changes

    @event.listens_for(engine, "before_cursor_execute")
    def _on_before_execute(conn, _cursor, statement, _parameters, _context, _executemany):  # noqa: ANN001
        if _is_write_statement(statement):
            mark_written(conn.info, statement)

    @event.listens_for(engine, "after_cursor_execute")
    def _on_after_execute(conn, cursor, statement, _parameters, _context, _executemany):  # noqa: ANN001
        info = conn.info
        changes = cursor.connection.total_changes
        if changes != info.get(_TOTAL_CHANGES_KEY):
            info[_TOTAL_CHANGES_KEY] = changes
            mark_written(info, statement)

    @event.listens_for(engine, "checkin")
    def _on_checkin(dbapi_conn, connection_record):  # noqa: ANN001
        if connection_record is None:
            return
        info = connection_record.info
        written = info.pop(_PENDING_WRITE_KEY, False)
        if dbapi_conn is not None:
            # 执行失败的语句不触发 after_cursor_execute，它留下的改动在这里补上
            changes = dbapi_conn.total_changes
            written = written or changes != info.get(_TOTAL_CHANGES_KEY)
            info[_TOTAL_CHANGES_KEY] = changes
        if written:
            bump_data_generation()
        if info.pop(_PENDING_TAG_WRITE_KEY, False):
            bump_tag_data_generation()


def has_pending_writes(session: Session) -> bool:
    """会话当前的事务里是否改过数据（尚未提交或回滚）。

    这样的会话能看到自己未提交的改动，读写共享缓存都会出错：
    存进去的结果别的会话看不到对应数据，取出来的结果又不含自己的改动。

    Args:
        session: 数据库会话

    Returns:
        有未提交的写入时为 True
    """
    return bool(session.connection().info.get(_PENDING_WRITE_KEY))

# 连接池配置常量
POOL_SIZE = 5              # 连接池保持的连接数
MAX_OVERFLOW = 10          # 连接池最大溢出连接数
POOL_TIMEOUT = 30          # 获取连接超时时间（秒）
POOL_RECYCLE = 3600        # 连接回收时间（秒），防止连接过期
BATCH_SIZE = 500           # 批量操作默认批次大小


def init_db(db_path: Path) -> None:
    """初始化数据库连接和表结构
    
    Args:
        db_path: SQLite 数据库文件路径
    """
    global _engine, _engine_path
    db_path.parent.mkdir(parents=True, exist_ok=True)
    
    if _engine is None or _engine_path != db_path:
        from . import models
        # 创建带连接池的引擎
        # 使用 QueuePool 实现连接复用，减少连接开销
        _engine = create_engine(
            f"sqlite:///{db_path}",
            connect_args={"check_same_thread": False},
            poolclass=QueuePool,
            pool_size=POOL_SIZE,
            max_overflow=MAX_OVERFLOW,
            pool_timeout=POOL_TIMEOUT,
            pool_recycle=POOL_RECYCLE,
            pool_pre_ping=True,  # 连接前 ping 检测，自动回收失效连接
        )
        _register_natural_collation(_engine)
        _register_change_tracking(_engine)
        # 换了数据库文件：上一个库的查询缓存全部作废
        from ..core.query_cache import bump_data_generation, get_query_cache
        bump_data_generation()
        get_query_cache().clear()
        SessionLocal.configure(bind=_engine)
        with _engine.connect() as connection:
            connection.exec_driver_sql("PRAGMA journal_mode=WAL")
        Base.metadata.create_all(bind=_engine, tables=_schema_tables())
        _ensure_schema()
        _init_fts5()
        _engine_path = db_path


SCHEMA_VERSION = 8


def _ensure_schema() -> None:
    """事务化迁移历史结构；失败回滚并中止启动。"""
    raw = _engine.raw_connection()
    try:
        raw.execute("PRAGMA foreign_keys=OFF")
        raw.execute("BEGIN IMMEDIATE")
        version = raw.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise RuntimeError("数据库版本高于当前应用支持的版本")
        if version < SCHEMA_VERSION:
            # 触发器引用着标签表，不先去掉就没法重建它；迁移完在下面重新建
            raw.execute("DROP TRIGGER IF EXISTS files_pack_lost")
            raw.execute("DROP TRIGGER IF EXISTS files_pack_moved")
            raw.execute("DROP TRIGGER IF EXISTS tags_deleted")
        if version < 1:
            additions = {
                "files": {"modified_at": "FLOAT", "duration": "FLOAT", "width": "INTEGER",
                          "height": "INTEGER", "bitrate": "INTEGER", "media_probed": "INTEGER DEFAULT 0",
                          "parent_dir": "TEXT"},
                "tags": {"workspace": "TEXT", "icon": "TEXT",
                         "parent_id": "INTEGER REFERENCES tags(id) ON DELETE SET NULL"},
            }
            for table, columns in additions.items():
                existing = {row[1] for row in raw.execute(f"PRAGMA table_info({table})")}
                for name, definition in columns.items():
                    if name not in existing:
                        raw.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
            # 历史单列名称唯一约束必须移除，同时完整保留层级和关联。
            unique_name = any(row[2] and [col[2] for col in raw.execute(f'PRAGMA index_info("{row[1]}")')] == ["name"]
                              for row in raw.execute("PRAGMA index_list(tags)").fetchall())
            if unique_name:
                raw.execute("CREATE TABLE tags_new (id INTEGER PRIMARY KEY, name TEXT NOT NULL, color TEXT, icon TEXT, description TEXT, workspace TEXT, parent_id INTEGER REFERENCES tags(id) ON DELETE SET NULL, created_at DATETIME)")
                raw.execute("INSERT INTO tags_new SELECT id,name,color,icon,description,workspace,parent_id,created_at FROM tags")
                raw.execute("DROP TABLE tags")
                raw.execute("ALTER TABLE tags_new RENAME TO tags")
            raw.execute("UPDATE tags SET parent_id=NULL WHERE parent_id IS NOT NULL AND parent_id NOT IN (SELECT id FROM tags)")
            raw.execute("CREATE TABLE file_tags_new (file_id INTEGER REFERENCES files(id) ON DELETE CASCADE, tag_id INTEGER REFERENCES tags(id) ON DELETE CASCADE, PRIMARY KEY(file_id,tag_id))")
            raw.execute("INSERT OR IGNORE INTO file_tags_new SELECT ft.file_id,ft.tag_id FROM file_tags ft JOIN files f ON f.id=ft.file_id JOIN tags t ON t.id=ft.tag_id")
            raw.execute("DROP TABLE file_tags")
            raw.execute("ALTER TABLE file_tags_new RENAME TO file_tags")
            for fid, path in raw.execute("SELECT id,path FROM files WHERE parent_dir IS NULL").fetchall():
                raw.execute("UPDATE files SET parent_dir=? WHERE id=?", (str(path).replace(chr(92), "/").rsplit("/", 1)[0], fid))
            # 重建后恢复模型声明的全部索引。
            for table in _schema_tables():
                for index in table.indexes:
                    from sqlalchemy.schema import CreateIndex
                    raw.execute(str(CreateIndex(index, if_not_exists=True).compile(_engine)))
            raw.execute("PRAGMA user_version=1")
        if version < 2:
            raw.execute('CREATE INDEX IF NOT EXISTS idx_files_name_natural ON files(name COLLATE "NATURAL", id)')
            raw.execute('CREATE INDEX IF NOT EXISTS idx_files_parent_name_natural ON files(parent_dir, name COLLATE "NATURAL", id)')
            raw.execute("PRAGMA user_version=2")
        if version < 3:
            # 媒体库：标签可设为浏览维度并带头像或封面，同级查重有了专用索引。
            # media_libraries、media_library_facets、media_meta 三张新表已由
            # init_db 里先执行的 create_all 建好，这里不重复建表。
            existing = {row[1] for row in raw.execute("PRAGMA table_info(tags)")}
            if "facet_kind" not in existing:
                raw.execute("ALTER TABLE tags ADD COLUMN facet_kind TEXT")
            if "cover_path" not in existing:
                raw.execute("ALTER TABLE tags ADD COLUMN cover_path TEXT")
            raw.execute("CREATE INDEX IF NOT EXISTS idx_tags_sibling_name ON tags(workspace, parent_id, name)")
            raw.execute("PRAGMA user_version=3")
        if version < 4:
            # 媒体库的分面计数与交叉筛选按「取值 → 文件」查 file_tags：
            # 只有 (tag_id) 的索引还要回表取 file_id，这个覆盖索引免去回表
            raw.execute("CREATE INDEX IF NOT EXISTS idx_file_tags_tag_file ON file_tags(tag_id, file_id)")
            raw.execute("PRAGMA user_version=4")
        if version < 5:
            # 媒体库不再属于某个工作区：范围目录可以有多个、可以跨工作区，
            # 名称全局唯一；维度与取值随之改为全局标签
            _migrate_libraries_v5(raw)
            _globalize_facets_v5(raw)
            raw.execute("PRAGMA user_version=5")
        if version < 6:
            # 维度分可交叉与不可交叉两种；历史维度一律可交叉，保持原来的行为。
            # 全新的库已由 create_all 建出这一列，所以先判断列是否存在
            existing = {row[1] for row in raw.execute("PRAGMA table_info(tags)")}
            if "facet_multi" not in existing:
                raw.execute("ALTER TABLE tags ADD COLUMN facet_multi BOOLEAN NOT NULL DEFAULT 1")
            raw.execute("PRAGMA user_version=6")
        if version < 7:
            # 媒体信息加封面来源 cover_mode（NULL 即原来的默认行为，不用回填）；
            # 媒体截图表 media_stills 已由 create_all 建好，这里只补索引。
            # 全新的库与 v3 之前的库由 create_all 建出的 media_meta 已带这一列，先判断再加
            existing = {row[1] for row in raw.execute("PRAGMA table_info(media_meta)")}
            if "cover_mode" not in existing:
                raw.execute("ALTER TABLE media_meta ADD COLUMN cover_mode TEXT")
            raw.execute("CREATE INDEX IF NOT EXISTS idx_media_stills_file_position ON media_stills(file_id, position)")
            raw.execute("CREATE INDEX IF NOT EXISTS idx_media_stills_path ON media_stills(path)")
            raw.execute("PRAGMA user_version=7")
        if version < 8:
            # 标签与媒体库加跨机器不变的标识 uid，工作区数据包用它对应两台机器上的同一项；
            # 数据包用的几张表与标签顺序表已由 create_all 建好
            for table in ("tags", "media_libraries"):
                existing = {row[1] for row in raw.execute(f"PRAGMA table_info({table})")}
                if "uid" not in existing:
                    raw.execute(f"ALTER TABLE {table} ADD COLUMN uid TEXT")
                raw.execute(f"UPDATE {table} SET uid = lower(hex(randomblob(16))) WHERE uid IS NULL")
                if "changed_at" not in existing:
                    raw.execute(f"ALTER TABLE {table} ADD COLUMN changed_at FLOAT NOT NULL DEFAULT 0")
                    raw.execute(f"UPDATE {table} SET changed_at = COALESCE(CAST(strftime('%s', created_at) AS REAL), 0)")
            raw.execute("PRAGMA user_version=8")
        # 文件消失的那一刻就连同标签一起记下：上次保存的内容里可能还没有刚做的改动。
        # 关联要在删除文件时级联删掉，先删关联再删文件的话这里什么都读不到
        raw.execute("""
            CREATE TRIGGER IF NOT EXISTS files_pack_lost BEFORE DELETE ON files
            WHEN EXISTS (SELECT 1 FROM file_tags WHERE file_id = old.id)
                OR EXISTS (SELECT 1 FROM media_meta WHERE file_id = old.id)
                OR EXISTS (SELECT 1 FROM media_stills WHERE file_id = old.id)
            BEGIN
                INSERT OR REPLACE INTO workspace_pack_lost(workspace, rel_path, size, mtime, at, details)
                SELECT workspace, substr(old.path, length(rtrim(workspace, '/')) + 2), old.size, old.modified_at,
                    (julianday('now') - 2440587.5) * 86400.0,
                    json_object(
                        'tags', (SELECT json_group_array(tags.uid) FROM file_tags JOIN tags ON tags.id = file_tags.tag_id
                                 WHERE file_tags.file_id = old.id),
                        'title', (SELECT title FROM media_meta WHERE file_id = old.id),
                        'year', (SELECT year FROM media_meta WHERE file_id = old.id),
                        'cover_path', (SELECT cover_path FROM media_meta WHERE file_id = old.id),
                        'cover_mode', (SELECT cover_mode FROM media_meta WHERE file_id = old.id),
                        'stills', (SELECT json_group_array(path) FROM (
                            SELECT path FROM media_stills WHERE file_id = old.id ORDER BY position, id))
                    )
                FROM workspace_packs
                WHERE lower(substr(old.path, 1, length(rtrim(workspace, '/')) + 1)) = lower(rtrim(workspace, '/') || '/');
            END
        """)
        # 应用内移动、改名：标签跟着文件走，别的机器要知道旧位置的记录该去哪
        raw.execute("""
            CREATE TRIGGER IF NOT EXISTS files_pack_moved AFTER UPDATE OF path ON files
            WHEN lower(old.path) <> lower(new.path)
            BEGIN
                INSERT OR REPLACE INTO workspace_pack_moves(workspace, old_path, new_path)
                SELECT workspace, substr(old.path, length(rtrim(workspace, '/')) + 2),
                    substr(new.path, length(rtrim(workspace, '/')) + 2)
                FROM workspace_packs
                WHERE lower(substr(old.path, 1, length(rtrim(workspace, '/')) + 1)) = lower(rtrim(workspace, '/') || '/')
                    AND lower(substr(new.path, 1, length(rtrim(workspace, '/')) + 1)) = lower(rtrim(workspace, '/') || '/');
            END
        """)
        raw.execute("""
            CREATE TRIGGER IF NOT EXISTS tags_deleted AFTER DELETE ON tags
            WHEN old.workspace IS NULL AND old.uid IS NOT NULL
            BEGIN
                INSERT OR REPLACE INTO deleted_tags(uid, workspace, at) VALUES (old.uid, '', (julianday('now') - 2440587.5) * 86400.0);
            END
        """)
        violations = raw.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise RuntimeError(f"数据库外键校验失败: {violations[:5]}")
        raw.commit()
    except Exception:
        raw.rollback()
        raise
    finally:
        raw.execute("PRAGMA foreign_keys=ON")
        raw.close()


def _schema_tables():
    """获取普通模型表，排除单独管理的虚拟表。"""
    return [table for table in Base.metadata.sorted_tables if table.name != "files_fts"]


def _path_label(path: str | None) -> str:
    """取路径末段作为显示名，迁移时给重名的媒体库、维度加后缀用。

    Args:
        path: 工作区路径；为空时返回空串

    Returns:
        路径末段；盘符根之类取不到末段时返回原串
    """
    trimmed = (path or "").replace("\\", "/").rstrip("/")
    return trimmed.rsplit("/", 1)[-1] or trimmed


def _unique_label(name: str, label: str, taken: set[str]) -> str:
    """给名称挑一个不在 taken 里的写法，并登记进 taken。

    先用原名；重名时加「（label）」；仍重名时再加序号。

    Args:
        name: 原名称
        label: 区分用的后缀（通常是原工作区名）
        taken: 已占用的名称，会被修改

    Returns:
        不重名的名称
    """
    candidates = [name]
    if label:
        candidates.append(f"{name}（{label}）")
    for candidate in candidates:
        if candidate not in taken:
            taken.add(candidate)
            return candidate
    base = f"{name}（{label}" if label else f"{name}（"
    number = 2
    while f"{base} {number}）" in taken:
        number += 1
    unique = f"{base} {number}）"
    taken.add(unique)
    return unique


def _migrate_libraries_v5(raw) -> None:
    """schema v5：媒体库去掉 workspace 与 root_path 两列。

    原来的范围目录搬进 media_library_roots（这张表已由 create_all 建好）；
    不同工作区里的同名库加上原工作区名区分；侧栏顺序按「原工作区、原顺序」
    合成一份全局顺序。SQLite 不能直接删带索引的列，这里照 v1 的做法重建表。
    新安装的库已经是新结构，什么都不做。

    Args:
        raw: 已开启事务、关闭外键检查的原生连接
    """
    columns = {row[1] for row in raw.execute("PRAGMA table_info(media_libraries)")}
    if "root_path" not in columns:
        return
    from sqlalchemy.schema import CreateIndex, CreateTable
    from .models import MediaLibrary

    raw.execute(
        "INSERT OR IGNORE INTO media_library_roots (library_id, path, position) "
        "SELECT id, root_path, 0 FROM media_libraries WHERE root_path IS NOT NULL AND root_path != ''"
    )
    order_by = "workspace, position, id" if "workspace" in columns else "position, id"
    workspace_column = "workspace" if "workspace" in columns else "NULL"
    rows = raw.execute(
        f"SELECT id, {workspace_column}, name FROM media_libraries ORDER BY {order_by}"
    ).fetchall()
    taken: set[str] = set()
    updates = [
        (_unique_label(name, _path_label(workspace), taken), index, library_id)
        for index, (library_id, workspace, name) in enumerate(rows)
    ]

    create_sql = str(CreateTable(MediaLibrary.__table__).compile(_engine))
    raw.execute(create_sql.replace("media_libraries", "media_libraries_v5", 1))
    raw.execute(
        "INSERT INTO media_libraries_v5 (id, name, card_style, media_types, icon, position, created_at) "
        "SELECT id, name, card_style, media_types, icon, position, created_at FROM media_libraries"
    )
    raw.executemany("UPDATE media_libraries_v5 SET name = ?, position = ? WHERE id = ?", updates)
    raw.execute("DROP TABLE media_libraries")
    raw.execute("ALTER TABLE media_libraries_v5 RENAME TO media_libraries")
    for index in MediaLibrary.__table__.indexes:
        raw.execute(str(CreateIndex(index, if_not_exists=True).compile(_engine)))


def _globalize_facets_v5(raw) -> None:
    """schema v5：维度与它的全部后代改为全局标签（workspace 为空）。

    媒体库可以跨工作区以后，维度与取值必须在每个工作区都能用。改作用域可能与
    已有的全局顶级标签重名，这时给维度加上原工作区名区分；维度下的标签都挂在
    维度自己下面，不会重名。

    Args:
        raw: 已开启事务、关闭外键检查的原生连接
    """
    facets = raw.execute(
        "SELECT id, name, workspace FROM tags "
        "WHERE parent_id IS NULL AND facet_kind IS NOT NULL AND facet_kind != '' AND workspace IS NOT NULL "
        "ORDER BY id"
    ).fetchall()
    if not facets:
        return
    taken = {
        row[0] for row in raw.execute("SELECT name FROM tags WHERE workspace IS NULL AND parent_id IS NULL")
    }
    for facet_id, name, workspace in facets:
        unique = _unique_label(name, _path_label(workspace), taken)
        raw.execute(
            "WITH RECURSIVE subtree(id) AS ("
            " SELECT ? UNION SELECT t.id FROM tags t JOIN subtree s ON t.parent_id = s.id"
            ") UPDATE tags SET workspace = NULL WHERE id IN (SELECT id FROM subtree)",
            (facet_id,),
        )
        if unique != name:
            raw.execute("UPDATE tags SET name = ? WHERE id = ?", (unique, facet_id))


def _get_table_sql(connection, table_name: str) -> str | None:
    """读取表定义，用于检测历史结构。"""
    result = connection.execute(
        text("SELECT sql FROM sqlite_master WHERE type='table' AND name=:name"),
        {"name": table_name},
    )
    return result.scalar()


def _is_fts5_table_sql(sql: str | None) -> bool:
    if not sql:
        return False
    lowered = sql.lower()
    return "create virtual table" in lowered and "fts5" in lowered


def _init_fts5() -> None:
    """初始化 trigram 子串索引及同步触发器，不支持时保留 LIKE 回退。"""
    with _engine.begin() as connection:
        try:
            connection.exec_driver_sql("CREATE VIRTUAL TABLE temp.trigram_probe USING fts5(name, tokenize='trigram')")
            connection.exec_driver_sql("DROP TABLE temp.trigram_probe")
        except Exception as exc:
            if "no such tokenizer" in str(exc) or "no such module: fts5" in str(exc):
                return
            raise
        existing = _get_table_sql(connection, "files_fts")
        rebuild = not existing or "trigram" not in existing.lower()
        for suffix in ("ai", "ad", "au"):
            connection.exec_driver_sql(f"DROP TRIGGER IF EXISTS files_{suffix}")
        if rebuild:
            connection.exec_driver_sql("DROP TABLE IF EXISTS files_fts")
            connection.exec_driver_sql("CREATE VIRTUAL TABLE files_fts USING fts5(name, content='files', content_rowid='id', tokenize='trigram')")
        connection.exec_driver_sql("CREATE TRIGGER files_ai AFTER INSERT ON files BEGIN INSERT INTO files_fts(rowid,name) VALUES(new.id,new.name); END")
        connection.exec_driver_sql("CREATE TRIGGER files_ad AFTER DELETE ON files BEGIN INSERT INTO files_fts(files_fts,rowid,name) VALUES('delete',old.id,old.name); END")
        connection.exec_driver_sql("CREATE TRIGGER files_au AFTER UPDATE OF name ON files WHEN old.name IS NOT new.name BEGIN INSERT INTO files_fts(files_fts,rowid,name) VALUES('delete',old.id,old.name); INSERT INTO files_fts(rowid,name) VALUES(new.id,new.name); END")
        if rebuild:
            connection.exec_driver_sql("INSERT INTO files_fts(files_fts) VALUES('rebuild')")


def get_session() -> Session:
    """获取数据库会话
    
    Returns:
        新的数据库 Session 对象
    """
    return SessionLocal()


def get_session_context():
    """获取会话上下文管理器
    
    使用示例:
        with get_session_context() as session:
            repo = Repo(session)
            repo.create_file(...)
    
    Returns:
        上下文管理器，自动处理 commit/rollback
    """
    return SessionContext()


class SessionContext:
    """会话上下文管理器 - 自动管理事务"""
    
    def __enter__(self) -> Session:
        self.session = SessionLocal()
        return self.session
    
    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if exc_type is None:
            self.session.commit()
        else:
            self.session.rollback()
        self.session.close()
