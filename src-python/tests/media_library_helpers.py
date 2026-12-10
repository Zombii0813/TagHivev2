"""媒体库测试共用的造数据函数。"""

from __future__ import annotations

from sqlalchemy import func, insert, select

from app.core.tag_manager import TagSpec
from app.db import Repo
from app.db.models import File, FileTag, Tag
from tests.conftest import make_meta

WS = "D:/media"


def add_tag(repo: Repo, name: str, parent: Tag | None = None, workspace: str | None = WS) -> Tag:
    """新建标签并落盘，返回带 id 的对象。

    子标签与父标签同属一个作用域：给了 parent 时 workspace 不起作用。
    """
    scope = parent.workspace if parent is not None else workspace
    tag = repo.create_tag(TagSpec(name=name), workspace=scope, parent_id=parent.id if parent else None)
    repo.session.flush()
    return tag


def add_facet(repo: Repo, name: str, kind: str = "person", workspace: str | None = None) -> Tag:
    """新建一个浏览维度（facet_kind 非空的顶级标签）。

    维度与取值是全局标签（媒体库可以跨工作区），默认 workspace 为空；
    传了 workspace 时造出的是 v5 之前留下的工作区维度，只给迁移类的用例用。
    """
    tag = add_tag(repo, name, workspace=workspace)
    tag.facet_kind = kind
    repo.session.flush()
    return tag


def add_legacy_tag(repo: Repo, name: str, parent: Tag) -> Tag:
    """直接写库造一个取值下面的子标签。

    维度下只能有一层取值，应用层不再允许这样建；历史数据里可能已经有，
    兼容这类数据的用例用它绕过校验。
    """
    tag = Tag(name=name, workspace=parent.workspace, parent_id=parent.id)
    repo.session.add(tag)
    repo.session.flush()
    return tag


def link_legacy(repo: Repo, file: File, tag: Tag) -> None:
    """直接写库把标签挂到文件上，绕过「维度不能加给文件」的校验，造历史数据用。"""
    repo.session.execute(insert(FileTag).values(file_id=file.id, tag_id=tag.id))
    repo.session.flush()


def add_file(
    repo: Repo,
    rel_path: str,
    tags: tuple[Tag, ...] = (),
    type_: str = "video",
    root: str = WS,
) -> File:
    """登记一个文件并挂上标签，返回文件行。rel_path 相对 root。"""
    row = repo.upsert_file(make_meta(f"{root}/{rel_path}", type_=type_))
    repo.attach_tags_to_files([row.id], [tag.id for tag in tags])
    return row


def link_rows(repo: Repo) -> int:
    """file_tags 的总行数。"""
    return repo.session.execute(select(func.count()).select_from(FileTag)).scalar()


def tag_rows(repo: Repo) -> int:
    """tags 的总行数。"""
    return repo.session.execute(select(func.count()).select_from(Tag)).scalar()
