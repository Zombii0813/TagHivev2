"""标签导入导出 (tag_transfer) 单元测试"""

from __future__ import annotations

import base64
import gzip
import io
import json
import tempfile
from pathlib import Path

import pytest
from fastapi import HTTPException

from app.api import routes
from app.api.models import ImportCommitRequestDTO, ImportPreviewRequestDTO
from app.db.models import File as FileModel, FileTag, MediaLibrary, MediaLibraryFacet, MediaLibraryRoot, MediaMeta, Tag
from app.db.repo import Repo, split_media_types
from app.services.import_session import get_import_store
from app.utils.paths import is_within
from app.services.tag_transfer import (
    EXPORT_SCHEMA_VERSION,
    MAGIC_HEADER,
    ExportedFile,
    ExportedLibrary,
    ExportedTag,
    ExportPayload,
    ImportPlan,
    ImportSummary,
    MatchResult,
    ThpackFormatError,
    commit_import,
    export_workspace,
    match_files,
    order_tags_parent_first,
    parse_thpack,
)


WORKSPACE = "E:/ws"


# ---------- 测试辅助 ----------


def _export(repo: Repo, workspace: str, **options) -> bytes:
    """导出成标签包，返回文件内容。"""
    with tempfile.TemporaryDirectory() as folder:
        target = Path(folder) / "out.thpack"
        export_workspace(repo, workspace, target, **options)
        return target.read_bytes()


def _parse(raw: bytes) -> ExportPayload:
    """从内存里的标签包内容解析。"""
    return parse_thpack(io.BytesIO(raw))


def _add_file(repo: Repo, path: str, *, size: int = 100, mtime: float = 1700000000.0) -> FileModel:
    posix = Path(path).as_posix()
    name = posix.rsplit("/", 1)[-1]
    parent_dir = posix.rsplit("/", 1)[0] if "/" in posix else ""
    f = FileModel(
        path=posix,
        parent_dir=parent_dir,
        name=name,
        ext="",
        size=size,
        type="document",
        modified_at=mtime,
    )
    repo.session.add(f)
    repo.session.flush()
    return f


def _add_tag(repo: Repo, name: str, *, workspace: str | None = WORKSPACE, parent_id: int | None = None) -> Tag:
    t = Tag(name=name, workspace=Path(workspace).as_posix() if workspace else None, parent_id=parent_id)
    repo.session.add(t)
    repo.session.flush()
    return t


def _link(repo: Repo, f: FileModel, t: Tag) -> None:
    repo.session.add(FileTag(file_id=f.id, tag_id=t.id))
    repo.session.flush()


# ---------- 序列化往返 ----------


def test_export_then_parse_roundtrip(repo: Repo):
    parent = _add_tag(repo, "项目")
    child = _add_tag(repo, "重要", parent_id=parent.id)
    f = _add_file(repo, f"{WORKSPACE}/docs/readme.md", size=2048, mtime=1733000000.0)
    _link(repo, f, child)

    raw = _export(repo, WORKSPACE)
    assert raw[:4] == MAGIC_HEADER
    assert raw[4] == EXPORT_SCHEMA_VERSION

    payload = _parse(raw)
    assert payload.schema_version == EXPORT_SCHEMA_VERSION
    assert payload.source_workspace == WORKSPACE
    assert {t.name for t in payload.tags} == {"项目", "重要"}

    # 父子关系应保留
    parent_export_id = next(t.export_id for t in payload.tags if t.name == "项目")
    child_meta = next(t for t in payload.tags if t.name == "重要")
    assert child_meta.parent_export_id == parent_export_id

    # 文件标记关联应保留
    assert len(payload.files) == 1
    ef = payload.files[0]
    assert ef.rel_path == "docs/readme.md"
    assert ef.size == 2048
    assert ef.mtime == 1733000000.0
    assert child_meta.export_id in ef.tag_export_ids


def test_export_only_selected_tags(repo: Repo):
    keep = _add_tag(repo, "A")
    drop = _add_tag(repo, "B")
    raw = _export(repo, WORKSPACE, tag_ids=[keep.id])
    payload = _parse(raw)
    assert {t.name for t in payload.tags} == {"A"}


# ---------- 缩略图序列化 ----------


def test_export_default_no_thumbnail(repo: Repo):
    tag = _add_tag(repo, "T")
    f = _add_file(repo, f"{WORKSPACE}/a.jpg", size=10, mtime=1000.0)
    f.type = "image"
    repo.session.flush()
    _link(repo, f, tag)

    raw = _export(repo, WORKSPACE)
    payload = _parse(raw)
    assert payload.files[0].thumbnail is None


def test_export_include_thumbnail(repo: Repo, tmp_path, monkeypatch):
    import base64
    from app.services import thumbnail_service as ts_mod

    tag = _add_tag(repo, "T")
    f = _add_file(repo, f"{WORKSPACE}/a.jpg", size=10, mtime=1000.0)
    f.type = "image"
    repo.session.flush()
    _link(repo, f, tag)

    fake_thumb = tmp_path / "fake.webp"
    fake_thumb.write_bytes(b"FAKE-THUMB-BYTES")

    class _StubService:
        def get_thumbnail_path(self, file_path: str, size: str):
            return fake_thumb

    monkeypatch.setattr(ts_mod, "get_thumbnail_service", lambda: _StubService())

    raw = _export(repo, WORKSPACE, include_thumbnails=True)
    payload = _parse(raw)
    assert payload.files[0].thumbnail == base64.b64encode(b"FAKE-THUMB-BYTES").decode("ascii")


# ---------- magic / version 校验 ----------


def test_parse_rejects_bad_magic():
    with pytest.raises(ThpackFormatError):
        _parse(b"XXXX\x01garbage")


def test_parse_rejects_unknown_version():
    bad = MAGIC_HEADER + bytes([99]) + b"garbage"
    with pytest.raises(ThpackFormatError):
        _parse(bad)


def test_parse_rejects_short():
    with pytest.raises(ThpackFormatError):
        _parse(b"abc")


def test_parse_rejects_corrupt_gzip():
    bad = MAGIC_HEADER + bytes([EXPORT_SCHEMA_VERSION]) + b"not-gzip"
    with pytest.raises(ThpackFormatError):
        _parse(bad)


# ---------- 匹配引擎：三类输出 ----------


def test_match_files_unique_multiple_unmatched(repo: Repo):
    tag = _add_tag(repo, "T")
    # 源 workspace 中的标记文件
    f1 = _add_file(repo, f"{WORKSPACE}/a.txt", size=100, mtime=1000.0)
    f2 = _add_file(repo, f"{WORKSPACE}/b.txt", size=200, mtime=2000.0)
    f3 = _add_file(repo, f"{WORKSPACE}/missing.txt", size=300, mtime=3000.0)
    _link(repo, f1, tag)
    _link(repo, f2, tag)
    _link(repo, f3, tag)
    raw = _export(repo, WORKSPACE)

    # 现在改造 DB 模拟「目标 workspace」：
    # - a.txt 有唯一匹配
    # - b.txt 有两个同名同 size 同 mtime 候选 → 多匹配
    # - missing.txt 被删除 → 未匹配
    repo.session.query(FileTag).delete()
    repo.session.query(FileModel).delete()
    repo.session.flush()
    _add_file(repo, f"{WORKSPACE}/a.txt", size=100, mtime=1000.0)
    _add_file(repo, f"{WORKSPACE}/sub1/b.txt", size=200, mtime=2000.0)
    _add_file(repo, f"{WORKSPACE}/sub2/b.txt", size=200, mtime=2000.0)

    payload = _parse(raw)
    result = match_files(repo, payload, WORKSPACE)

    unique_paths = {e.exported.rel_path for e in result.unique}
    multi_paths = {e.exported.rel_path for e in result.multiple}
    miss_paths = {e.exported.rel_path for e in result.unmatched}

    assert unique_paths == {"a.txt"}
    assert multi_paths == {"b.txt"}
    assert miss_paths == {"missing.txt"}
    multi_entry = result.multiple[0]
    assert len(multi_entry.candidates) == 2


def test_match_files_mtime_tolerance(repo: Repo):
    """mtime 相差 ≤2 秒应命中"""
    tag = _add_tag(repo, "T")
    f = _add_file(repo, f"{WORKSPACE}/a.txt", size=10, mtime=1000.0)
    _link(repo, f, tag)
    raw = _export(repo, WORKSPACE)

    # 模拟目标 DB 中文件 mtime 偏移 1.5 秒（仍在 ±2s 容差内）
    repo.session.query(FileTag).delete()
    repo.session.query(FileModel).delete()
    repo.session.flush()
    _add_file(repo, f"{WORKSPACE}/a.txt", size=10, mtime=1001.5)

    payload = _parse(raw)
    result = match_files(repo, payload, WORKSPACE)
    assert len(result.unique) == 1
    assert not result.unmatched


def test_match_files_mtime_out_of_tolerance(repo: Repo):
    """mtime 相差 >2 秒视为未命中"""
    tag = _add_tag(repo, "T")
    f = _add_file(repo, f"{WORKSPACE}/a.txt", size=10, mtime=1000.0)
    _link(repo, f, tag)
    raw = _export(repo, WORKSPACE)

    repo.session.query(FileTag).delete()
    repo.session.query(FileModel).delete()
    repo.session.flush()
    _add_file(repo, f"{WORKSPACE}/a.txt", size=10, mtime=2000.0)

    payload = _parse(raw)
    result = match_files(repo, payload, WORKSPACE)
    assert len(result.unmatched) == 1
    assert not result.unique


# ---------- commit_import ----------


def test_commit_import_creates_tags_and_links(repo: Repo):
    # 源数据导出
    parent = _add_tag(repo, "项目")
    child = _add_tag(repo, "重要", parent_id=parent.id)
    f = _add_file(repo, f"{WORKSPACE}/a.txt", size=10, mtime=1000.0)
    _link(repo, f, child)
    raw = _export(repo, WORKSPACE)
    payload = _parse(raw)

    # 切换到「目标 workspace」：清空标签和关联，仅保留同名文件
    repo.session.query(FileTag).delete()
    repo.session.query(Tag).delete()
    repo.session.query(FileModel).delete()
    repo.session.flush()
    target_file = _add_file(repo, f"{WORKSPACE}/a.txt", size=10, mtime=1000.0)

    # 全部默认裁决
    plan = ImportPlan(workspace=WORKSPACE)
    plan.file_decisions["a.txt"] = [target_file.id]

    summary = commit_import(repo, payload, plan)
    repo.session.commit()

    assert summary.tags_created == 2
    assert summary.tags_reused == 0
    assert summary.files_linked == 1

    # 标签父子关系应正确重建
    new_tags = repo.session.query(Tag).all()
    by_name = {t.name: t for t in new_tags}
    assert by_name["重要"].parent_id == by_name["项目"].id
    # 文件应关联到子标签
    links = repo.session.query(FileTag).all()
    assert len(links) == 1
    assert links[0].tag_id == by_name["重要"].id


def test_commit_import_reuses_existing_tag_on_skip(repo: Repo):
    _add_tag(repo, "已存在")  # 目标 workspace 已有同名标签

    # 构造仅含一个标签的导入 payload（手动构造，避免依赖 export 当前 DB 状态）
    from app.services.tag_transfer import ExportPayload, ExportedTag

    payload = ExportPayload(
        schema_version=EXPORT_SCHEMA_VERSION,
        exported_at="",
        source_workspace="other",
        tags=(ExportedTag(
            export_id="t1",
            name="已存在",
            color=None,
            icon=None,
            description=None,
            parent_export_id=None,
        ),),
        files=(),
    )
    plan = ImportPlan(workspace=WORKSPACE)
    plan.tag_strategy["t1"] = "skip"

    summary = commit_import(repo, payload, plan)
    repo.session.commit()

    assert summary.tags_created == 0
    assert summary.tags_reused == 1
    # 仍只有一条标签
    assert repo.session.query(Tag).count() == 1


# ---------- 同级唯一：同名标签按父标签区分（TEST-003） ----------


def _exported(
    export_id: str,
    name: str,
    parent: str | None = None,
    *,
    facet_kind: str | None = None,
    facet_multi: bool = True,
) -> ExportedTag:
    """构造标签包里的一条标签记录。"""
    return ExportedTag(
        export_id=export_id,
        name=name,
        color=None,
        icon=None,
        description=None,
        parent_export_id=parent,
        facet_kind=facet_kind,
        facet_multi=facet_multi,
    )


def _payload(
    *tags: ExportedTag,
    files: tuple[ExportedFile, ...] = (),
    libraries: tuple[ExportedLibrary, ...] = (),
) -> ExportPayload:
    """手工构造标签包，不依赖当前数据库状态。"""
    return ExportPayload(
        schema_version=EXPORT_SCHEMA_VERSION,
        exported_at="",
        source_workspace="other",
        tags=tuple(tags),
        files=files,
        libraries=libraries,
    )


def test_order_tags_parent_first():
    """父标签排在子标签前面；父标签不在包里的照常保留。"""
    ordered = order_tags_parent_first(
        [
            _exported("leaf", "叶", "mid"),
            _exported("mid", "中", "root"),
            _exported("orphan", "孤", "not-in-pack"),
            _exported("root", "根"),
        ]
    )
    position = {tag.export_id: index for index, tag in enumerate(ordered)}
    assert len(ordered) == 4
    assert position["root"] < position["mid"] < position["leaf"]
    assert "orphan" in position


def test_commit_import_keeps_same_name_under_different_parents(repo: Repo):
    """包里的「导演 › 周星驰」与「演员 › 周星驰」各自落到对应的父标签下。"""
    target_a = _add_file(repo, f"{WORKSPACE}/a.mkv")
    target_b = _add_file(repo, f"{WORKSPACE}/b.mkv")
    payload = _payload(
        # 子标签故意排在父标签前面：处理顺序不能依赖包里的顺序
        _exported("d_zhou", "周星驰", "director"),
        _exported("a_zhou", "周星驰", "actor"),
        _exported("director", "导演"),
        _exported("actor", "演员"),
        files=(
            ExportedFile(rel_path="a.mkv", name="a.mkv", size=100, mtime=1700000000.0, tag_export_ids=("d_zhou",)),
            ExportedFile(rel_path="b.mkv", name="b.mkv", size=100, mtime=1700000000.0, tag_export_ids=("a_zhou",)),
        ),
    )
    plan = ImportPlan(workspace=WORKSPACE)
    plan.file_decisions = {"a.mkv": [target_a.id], "b.mkv": [target_b.id]}

    summary = commit_import(repo, payload, plan)
    repo.session.commit()

    assert summary.tags_created == 4 and summary.tags_reused == 0
    tags = repo.session.query(Tag).all()
    director = next(t for t in tags if t.name == "导演")
    actor = next(t for t in tags if t.name == "演员")
    zhous = {t.parent_id: t for t in tags if t.name == "周星驰"}
    assert set(zhous) == {director.id, actor.id}
    links = {(link.file_id, link.tag_id) for link in repo.session.query(FileTag).all()}
    assert links == {(target_a.id, zhous[director.id].id), (target_b.id, zhous[actor.id].id)}


def test_commit_import_does_not_reuse_same_name_under_other_parent(repo: Repo):
    """目标工作区只有「演员 › 周星驰」时，导入「导演 › 周星驰」要新建，不能并过去。"""
    actor = _add_tag(repo, "演员")
    existing = _add_tag(repo, "周星驰", parent_id=actor.id)
    payload = _payload(_exported("director", "导演"), _exported("d_zhou", "周星驰", "director"))

    summary = commit_import(repo, payload, ImportPlan(workspace=WORKSPACE))
    repo.session.commit()

    assert summary.tags_created == 2 and summary.tags_reused == 0
    director = repo.session.query(Tag).filter(Tag.name == "导演").one()
    zhous = repo.session.query(Tag).filter(Tag.name == "周星驰").all()
    assert {t.parent_id for t in zhous} == {actor.id, director.id}
    assert existing.id in {t.id for t in zhous}


def test_commit_import_reuses_sibling_under_matching_parent(repo: Repo):
    """父标签对上了现有标签时，子标签在那个父标签下复用同名者。"""
    director = _add_tag(repo, "导演")
    existing = _add_tag(repo, "周星驰", parent_id=director.id)
    actor = _add_tag(repo, "演员")
    payload = _payload(
        _exported("director", "导演"),
        _exported("d_zhou", "周星驰", "director"),
        _exported("actor", "演员"),
        _exported("a_zhou", "周星驰", "actor"),
    )

    summary = commit_import(repo, payload, ImportPlan(workspace=WORKSPACE))
    repo.session.commit()

    assert summary.tags_reused == 3 and summary.tags_created == 1
    zhous = repo.session.query(Tag).filter(Tag.name == "周星驰").all()
    assert {t.parent_id for t in zhous} == {director.id, actor.id}
    assert existing.id in {t.id for t in zhous}


def test_export_import_roundtrip_with_duplicate_names(repo: Repo):
    """导出再导入：同名不同父的标签及各自的文件关联保持原样。"""
    director = _add_tag(repo, "导演")
    actor = _add_tag(repo, "演员")
    d_zhou = _add_tag(repo, "周星驰", parent_id=director.id)
    a_zhou = _add_tag(repo, "周星驰", parent_id=actor.id)
    file_a = _add_file(repo, f"{WORKSPACE}/a.mkv", size=11, mtime=1000.0)
    file_b = _add_file(repo, f"{WORKSPACE}/b.mkv", size=22, mtime=2000.0)
    _link(repo, file_a, d_zhou)
    _link(repo, file_b, a_zhou)
    file_a_id, file_b_id = file_a.id, file_b.id
    payload = _parse(_export(repo, WORKSPACE))

    # 模拟目标工作区：文件还在，标签与关联清空
    repo.session.query(FileTag).delete()
    repo.session.query(Tag).delete()
    repo.session.flush()
    repo.session.expire_all()

    match = match_files(repo, payload, WORKSPACE)
    plan = ImportPlan(workspace=WORKSPACE)
    for entry in match.unique:
        plan.file_decisions[entry.exported.rel_path] = list(entry.candidates)
    summary = commit_import(repo, payload, plan)
    repo.session.commit()

    assert summary.tags_created == 4 and summary.files_linked == 2
    placed: dict[int, tuple[str, str]] = {}
    for file_id, tag_id in repo.session.query(FileTag.file_id, FileTag.tag_id).all():
        tag = repo.session.get(Tag, tag_id)
        parent = repo.session.get(Tag, tag.parent_id)
        placed[file_id] = (parent.name, tag.name)
    assert placed == {file_a_id: ("导演", "周星驰"), file_b_id: ("演员", "周星驰")}


def test_commit_import_rename_reuses_existing_renamed_sibling(repo: Repo):
    """改名策略：改后的名字同级已存在时复用，不新建重名标签。"""
    _add_tag(repo, "收藏")
    payload = _payload(_exported("t1", "收藏"))
    plan = ImportPlan(workspace=WORKSPACE)
    plan.tag_strategy["t1"] = "rename"

    first = commit_import(repo, payload, plan)
    repo.session.commit()
    assert first.tags_created == 1 and first.tags_reused == 0
    assert {t.name for t in repo.session.query(Tag).all()} == {"收藏", "收藏 (导入)"}

    # 同一个包再导入一次：「收藏 (导入)」已存在，复用
    second = commit_import(repo, payload, plan)
    repo.session.commit()
    assert second.tags_created == 0 and second.tags_reused == 1
    assert repo.session.query(Tag).count() == 2


def test_preview_marks_only_same_parent_conflicts(repo: Repo):
    """预览只把「同一父标签下同名」标为冲突。"""
    director = _add_tag(repo, "导演")
    existing_zhou = _add_tag(repo, "周星驰", parent_id=director.id)
    actor = _add_tag(repo, "演员")
    top_comedy = _add_tag(repo, "喜剧")
    _add_tag(repo, "类型", workspace="E:/other")  # 别的工作区里的同名标签不算
    payload = _payload(
        _exported("d_zhou", "周星驰", "director"),
        _exported("director", "导演"),
        _exported("actor", "演员"),
        _exported("a_zhou", "周星驰", "actor"),
        _exported("genre", "类型"),
        _exported("comedy", "喜剧", "genre"),
        _exported("orphan", "喜剧", "not-in-pack"),
    )

    preview = routes._build_preview_dto("token", payload, WORKSPACE, repo, MatchResult())

    # 输出顺序与包里一致
    assert [t.export_id for t in preview.tags] == [t.export_id for t in payload.tags]
    conflicts = {t.export_id: t.existing_tag_id for t in preview.tags if t.conflict}
    assert conflicts == {
        "director": director.id,
        "d_zhou": existing_zhou.id,  # 父标签对上了，且其下已有同名
        "actor": actor.id,
        "orphan": top_comedy.id,  # 父标签不在包里，按顶级比
    }
    # 「演员 › 周星驰」目标里没有；「类型 › 喜剧」的父标签要新建，都不算冲突
    assert all(t.existing_tag_id is None for t in preview.tags if not t.conflict)


@pytest.mark.asyncio
async def test_cyclic_parent_links_rejected(repo: Repo, tmp_path: Path):
    """父子关系成环的包：提交时抛格式错误，预览阶段返回 400。"""
    for cyclic in (
        _payload(_exported("a", "甲", "b"), _exported("b", "乙", "a")),
        _payload(_exported("self", "己", "self")),
    ):
        with pytest.raises(ThpackFormatError):
            commit_import(repo, cyclic, ImportPlan(workspace=WORKSPACE))
    assert repo.session.query(Tag).count() == 0

    body = {
        "schema_version": EXPORT_SCHEMA_VERSION,
        "exported_at": "",
        "source_workspace": "other",
        "tags": [
            {"export_id": "a", "name": "甲", "parent_export_id": "b"},
            {"export_id": "b", "name": "乙", "parent_export_id": "a"},
        ],
        "files": [],
    }
    raw = MAGIC_HEADER + bytes([EXPORT_SCHEMA_VERSION]) + gzip.compress(json.dumps(body).encode("utf-8"))
    pack = tmp_path / "cyclic.thpack"
    pack.write_bytes(raw)
    with pytest.raises(HTTPException) as error:
        await routes.import_preview(ImportPreviewRequestDTO(workspace=WORKSPACE, path=str(pack)), repo=repo)
    assert error.value.status_code == 400


# ---------- 标签包 v3：维度、媒体库、片名与年份（TEST-021） ----------


def _add_facet(repo: Repo, name: str, kind: str = "person") -> Tag:
    """新建一个浏览维度（facet_kind 非空的顶级标签，全局标签）。"""
    tag = _add_tag(repo, name, workspace=None)
    tag.facet_kind = kind
    repo.session.flush()
    return tag


def _add_value(repo: Repo, name: str, facet: Tag) -> Tag:
    """在维度下新建一个取值（与维度一样是全局标签）。"""
    return _add_tag(repo, name, workspace=None, parent_id=facet.id)


def _roots(repo: Repo, library) -> list[str]:
    """媒体库的范围目录。"""
    return repo.get_library_roots_map([library.id])[library.id]


def _pack(version: int, body: dict) -> bytes:
    """按指定版本号手工封装一个 .thpack。"""
    return MAGIC_HEADER + bytes([version]) + gzip.compress(json.dumps(body, ensure_ascii=False).encode("utf-8"))


def _reset_to_target(repo: Repo) -> None:
    """模拟另一台机器上的目标工作区：文件还在，标签、关联、媒体库与媒体信息清空。"""
    for model in (MediaMeta, MediaLibraryFacet, MediaLibraryRoot, MediaLibrary, FileTag, Tag):
        repo.session.query(model).delete()
    repo.session.flush()
    repo.session.expire_all()


def _import_unique_matches(repo: Repo, payload: ExportPayload) -> ImportSummary:
    """唯一命中的文件全部关联、标签按默认裁决导入，并提交事务。"""
    plan = ImportPlan(workspace=WORKSPACE)
    for entry in match_files(repo, payload, WORKSPACE).unique:
        plan.file_decisions[entry.exported.rel_path] = list(entry.candidates)
    summary = commit_import(repo, payload, plan)
    repo.session.commit()
    return summary


def _media_file(rel_path: str, tag_export_ids: tuple[str, ...], **fields) -> ExportedFile:
    """构造一条文件记录，大小与修改时间和 _add_file 的默认值一致。"""
    return ExportedFile(
        rel_path=rel_path,
        name=rel_path.rsplit("/", 1)[-1],
        size=100,
        mtime=1700000000.0,
        tag_export_ids=tag_export_ids,
        **fields,
    )


def test_v3_roundtrip_restores_facets_libraries_and_meta(repo: Repo):
    """导出再导入：维度类型、媒体库、片名与年份都还原；本机的封面路径不进包。

    维度与取值是全局标签，随工作区一起导出；媒体库只带落在这个工作区里的范围目录。
    """
    genre = _add_facet(repo, "类型", "category")
    director = _add_facet(repo, "导演")
    actor = _add_facet(repo, "演员")
    drama = _add_value(repo, "剧情", genre)
    wong = _add_value(repo, "王家卫", director)
    leung = _add_value(repo, "梁朝伟", actor)
    leung.cover_path = f"{WORKSPACE}/头像/梁朝伟.jpg"
    film = _add_file(repo, f"{WORKSPACE}/电影/花样年华.mkv", size=700, mtime=1000.0)
    clip = _add_file(repo, f"{WORKSPACE}/片段/海边.mp4", size=50, mtime=2000.0)
    for tag in (drama, wong, leung):
        _link(repo, film, tag)
    _link(repo, clip, leung)
    repo.set_media_meta(film.id, {"title": "花样年华", "year": 2000, "cover_path": f"{WORKSPACE}/电影/poster.jpg"})
    repo.set_media_meta(clip.id, {"cover_path": f"{WORKSPACE}/片段/封面.jpg"})  # 只有封面，没有片名与年份
    repo.create_media_library(
        "电影", [f"{WORKSPACE}/电影", "F:/别的工作区"], "poster", ["video"], None, [genre.id, director.id, actor.id]
    )
    repo.create_media_library("全部", [WORKSPACE], "frame", ["video", "image"], "🎬", [actor.id])
    repo.create_media_library("别处", ["F:/别的工作区"], "poster", ["video"], None, [])
    film_id, clip_id = film.id, clip.id

    raw = _export(repo, WORKSPACE)

    # 包的版本号为 4；标签头像与媒体封面是本机绝对路径，不进包
    assert raw[4] == 4 == EXPORT_SCHEMA_VERSION
    text = gzip.decompress(raw[5:]).decode("utf-8")
    assert "cover_path" not in text and ".jpg" not in text
    payload = _parse(raw)
    assert payload.schema_version == 4
    kinds = {t.name: t.facet_kind for t in payload.tags}
    assert kinds == {
        "类型": "category", "导演": "person", "演员": "person", "剧情": None, "王家卫": None, "梁朝伟": None,
    }
    export_ids = {t.name: t.export_id for t in payload.tags}
    packed = {library.name: library for library in payload.libraries}
    # 范围里没有这个工作区目录的库不进包；别的工作区里的目录也不进包
    assert set(packed) == {"电影", "全部"}
    assert packed["电影"].root_rel == "电影" and packed["电影"].root_rels == ("电影",)
    assert packed["电影"].facet_export_ids == (export_ids["类型"], export_ids["导演"], export_ids["演员"])
    assert packed["全部"].root_rel == ""  # 工作区根本身
    assert (packed["全部"].card_style, packed["全部"].media_types, packed["全部"].icon) == (
        "frame", ("video", "image"), "🎬"
    )
    assert {f.rel_path: (f.title, f.year) for f in payload.files} == {
        "电影/花样年华.mkv": ("花样年华", 2000),
        "片段/海边.mp4": (None, None),
    }

    _reset_to_target(repo)
    summary = _import_unique_matches(repo, payload)

    assert (summary.tags_created, summary.files_linked) == (6, 2)
    assert (summary.libraries_created, summary.meta_written) == (2, 1)
    tags = {t.name: t for t in repo.session.query(Tag).all()}
    assert {name: tag.facet_kind for name, tag in tags.items()} == kinds
    assert all(tag.cover_path is None for tag in tags.values())
    # 维度树导入后同样是全局标签
    assert all(tag.workspace is None for tag in tags.values())
    libraries = repo.list_media_libraries()
    assert [library.name for library in libraries] == ["电影", "全部"]
    movies, everything = libraries
    assert (_roots(repo, movies), movies.card_style, split_media_types(movies.media_types), movies.icon) == (
        [f"{WORKSPACE}/电影"], "poster", ("video",), None
    )
    assert (_roots(repo, everything), everything.card_style, split_media_types(everything.media_types)) == (
        [WORKSPACE], "frame", ("video", "image")
    )
    assert everything.icon == "🎬"
    facets = repo.get_library_facets_map([movies.id, everything.id])
    assert facets[movies.id] == [tags["类型"].id, tags["导演"].id, tags["演员"].id]
    assert facets[everything.id] == [tags["演员"].id]
    meta = repo.get_media_meta_map([film_id, clip_id])
    assert (meta[film_id].title, meta[film_id].year, meta[film_id].cover_path) == ("花样年华", 2000, None)
    assert clip_id not in meta


def test_v3_library_facets_only_reference_exported_tags(repo: Repo):
    """只导出部分标签时，媒体库的维度列表只保留包里的标签。"""
    genre = _add_facet(repo, "类型", "category")
    director = _add_facet(repo, "导演")
    repo.create_media_library("电影", [WORKSPACE], "poster", ["video"], None, [genre.id, director.id])

    payload = _parse(_export(repo, WORKSPACE, tag_ids=[director.id]))

    assert [t.name for t in payload.tags] == ["导演"]
    assert [library.facet_export_ids for library in payload.libraries] == [(payload.tags[0].export_id,)]


def test_v3_import_skips_library_with_existing_name(repo: Repo):
    """已有同名媒体库时不重复创建、也不改动它；同一个包再导入一次不再新建。"""
    existing = repo.create_media_library("电影", ["F:/旧目录"], "frame", ["image"], None, [])
    repo.session.commit()
    existing_id = existing.id
    payload = _payload(
        _exported("genre", "类型", facet_kind="category"),
        libraries=(
            ExportedLibrary(name="电影", root_rel="movies", facet_export_ids=("genre",)),
            ExportedLibrary(
                name="纪录片", root_rel="docs/纪录片", card_style="frame", position=1, facet_export_ids=("genre",)
            ),
        ),
    )

    first = commit_import(repo, payload, ImportPlan(workspace=WORKSPACE))
    repo.session.commit()
    second = commit_import(repo, payload, ImportPlan(workspace=WORKSPACE))
    repo.session.commit()

    assert (first.libraries_created, second.libraries_created) == (1, 0)
    movies, documentaries = repo.list_media_libraries()
    assert movies.id == existing_id
    assert (_roots(repo, movies), movies.card_style, movies.media_types) == (["F:/旧目录"], "frame", "image")
    assert (documentaries.name, _roots(repo, documentaries), documentaries.card_style) == (
        "纪录片", [f"{WORKSPACE}/docs/纪录片"], "frame"
    )
    genre = repo.session.query(Tag).filter(Tag.name == "类型").one()
    assert repo.get_library_facets_map([movies.id, documentaries.id]) == {
        movies.id: [],
        documentaries.id: [genre.id],
    }


def test_v3_import_fills_only_missing_facet_kind_and_meta(repo: Repo):
    """复用已有标签时只给本地没有维度类型、又满足维度约束的全局顶级标签补上；片名、年份只填本地空着的字段。

    维度本身不能挂文件：文件记录里直接引用维度的关联丢掉并报个数，只剩这种关联的文件算跳过，
    片名、年份照样补。
    """
    director = _add_tag(repo, "导演", workspace=None)  # 已有、还不是维度：补上 person
    genre = _add_facet(repo, "类型", "category")  # 已是分类维度：保持 category
    actor = _add_tag(repo, "演员", workspace=None)  # 直接挂着文件：不能补成维度
    favorite = _add_tag(repo, "收藏")
    child = _add_tag(repo, "子标签", parent_id=favorite.id)  # 子标签不能当维度
    titled = _add_file(repo, f"{WORKSPACE}/a.mkv")
    untitled = _add_file(repo, f"{WORKSPACE}/b.mkv")
    skipped = _add_file(repo, f"{WORKSPACE}/c.mkv")
    facet_only = _add_file(repo, f"{WORKSPACE}/d.mkv")
    _link(repo, skipped, actor)
    repo.set_media_meta(titled.id, {"title": "本地片名"})
    payload = _payload(
        _exported("director", "导演", facet_kind="person"),
        _exported("wong", "王家卫", "director"),
        _exported("genre", "类型", facet_kind="person"),
        _exported("drama", "剧情", "genre"),
        _exported("actor", "演员", facet_kind="person"),
        _exported("favorite", "收藏"),
        _exported("child", "子标签", "favorite", facet_kind="person"),
        _exported("new_child", "新子标签", "favorite", facet_kind="category"),
        files=(
            _media_file("a.mkv", ("director", "wong"), title="导入片名", year=1999),
            _media_file("b.mkv", ("drama",), title="新片名", year=2001),
            _media_file("c.mkv", ("genre",), title="不该写入", year=2002),
            _media_file("d.mkv", ("genre",), title="只挂维度", year=2003),
        ),
    )
    plan = ImportPlan(workspace=WORKSPACE)
    plan.file_decisions = {"a.mkv": [titled.id], "b.mkv": [untitled.id], "c.mkv": [], "d.mkv": [facet_only.id]}

    summary = commit_import(repo, payload, plan)
    repo.session.commit()

    assert (summary.tags_reused, summary.tags_created) == (5, 3)
    assert (director.facet_kind, genre.facet_kind, actor.facet_kind, child.facet_kind) == (
        "person", "category", None, None
    )
    wong = repo.session.query(Tag).filter(Tag.name == "王家卫").one()
    assert (wong.parent_id, wong.workspace) == (director.id, None)
    new_child = repo.session.query(Tag).filter(Tag.name == "新子标签").one()
    assert (new_child.parent_id, new_child.facet_kind, new_child.workspace) == (favorite.id, None, WORKSPACE)
    assert (summary.meta_written, summary.files_linked, summary.files_skipped) == (3, 2, 2)
    assert summary.facet_links_dropped == 2  # a.mkv×导演、d.mkv×类型；没选本地文件的 c.mkv 不算
    links = {(link.file_id, link.tag_id) for link in repo.session.query(FileTag).all()}
    assert (titled.id, wong.id) in links and (titled.id, director.id) not in links
    assert not any(file_id == facet_only.id for file_id, _ in links)
    meta = repo.get_media_meta_map([titled.id, untitled.id, skipped.id, facet_only.id])
    assert (meta[titled.id].title, meta[titled.id].year) == ("本地片名", 1999)
    assert (meta[untitled.id].title, meta[untitled.id].year) == ("新片名", 2001)
    assert (meta[facet_only.id].title, meta[facet_only.id].year) == ("只挂维度", 2003)
    assert skipped.id not in meta


def test_import_counts_dropped_facet_links(repo: Repo):
    """指向维度本身的关联不写入，按本地文件 × 维度报个数。

    没选本地文件的记录不算，同一对只计一次；本地补不成维度的标签照常关联、不算丢弃。
    """
    director = _add_facet(repo, "导演")
    actor = _add_tag(repo, "演员", workspace=None)
    first = _add_file(repo, f"{WORKSPACE}/a.mkv")
    second = _add_file(repo, f"{WORKSPACE}/a-副本.mkv")
    other = _add_file(repo, f"{WORKSPACE}/e.mkv")  # 只用来占住「演员」，不参与裁决
    _link(repo, other, actor)  # 直接挂着文件：导入时补不成维度
    payload = _payload(
        _exported("director", "导演", facet_kind="person"),
        _exported("wong", "王家卫", "director"),
        _exported("genre", "类型", facet_kind="category"),
        _exported("actor", "演员", facet_kind="person"),
        files=(
            _media_file("a.mkv", ("director", "genre", "wong")),
            _media_file("b.mkv", ("director",)),
            _media_file("c.mkv", ("genre",)),
            _media_file("d.mkv", ("director",)),
            _media_file("e.mkv", ("actor",)),
        ),
    )
    plan = ImportPlan(workspace=WORKSPACE)
    # d.mkv 不给裁决；包里的 e.mkv 裁决到 first 上
    plan.file_decisions = {"a.mkv": [first.id, second.id], "b.mkv": [first.id], "c.mkv": [], "e.mkv": [first.id]}

    summary = commit_import(repo, payload, plan)
    repo.session.commit()

    # a.mkv：2 个本地文件 × 2 个维度；b.mkv 的（first, 导演）与前面重复不再计；
    # c、d 没选本地文件不计；e 指向的「演员」本地不是维度不计
    assert summary.facet_links_dropped == 4
    # 关联：a 的 2 个文件加 e 的 1 个；跳过：b 只引用维度、c 裁决为空、d 没有裁决
    assert (summary.files_linked, summary.files_skipped) == (3, 3)
    assert actor.facet_kind is None
    wong = repo.session.query(Tag).filter(Tag.name == "王家卫").one()
    genre = repo.session.query(Tag).filter(Tag.name == "类型").one()
    assert (wong.parent_id, genre.facet_kind) == (director.id, "category")
    # 没有任何一行指向「导演」或「类型」
    assert {(link.file_id, link.tag_id) for link in repo.session.query(FileTag).all()} == {
        (other.id, actor.id), (first.id, wong.id), (second.id, wong.id), (first.id, actor.id),
    }


def test_import_flattens_deep_facet_trees(repo: Repo):
    """包里维度下超过一层的标签并入它所属的取值，文件关联记到取值上。"""
    target = _add_file(repo, f"{WORKSPACE}/a.mkv")
    payload = _payload(
        _exported("director", "导演", facet_kind="person"),
        _exported("wong", "王家卫", "director"),
        _exported("early", "早期", "wong"),
        _exported("earlier", "更早", "early"),
        files=(_media_file("a.mkv", ("earlier",)),),
    )
    plan = ImportPlan(workspace=WORKSPACE)
    plan.file_decisions = {"a.mkv": [target.id]}

    summary = commit_import(repo, payload, plan)
    repo.session.commit()

    assert summary.tags_created == 2
    names = {tag.name for tag in repo.session.query(Tag).all()}
    assert names == {"导演", "王家卫"}
    wong = repo.session.query(Tag).filter(Tag.name == "王家卫").one()
    assert [(link.file_id, link.tag_id) for link in repo.session.query(FileTag).all()] == [(target.id, wong.id)]


def test_preview_marks_deep_facet_tags_as_merged(repo: Repo):
    """预览与提交一致：取值下面的标签标成并入取值，不算冲突，也不报已有的同名标签。"""
    director = _add_facet(repo, "导演")
    wong = _add_value(repo, "王家卫", director)
    # 历史数据：取值下面还挂着子标签，预览不该把它当成可复用的冲突
    _add_tag(repo, "早期", workspace=None, parent_id=wong.id)
    plain = _add_tag(repo, "项目")
    _add_tag(repo, "早期", parent_id=plain.id)
    payload = _payload(
        _exported("director", "导演", facet_kind="person"),
        _exported("wong", "王家卫", "director"),
        _exported("early", "早期", "wong"),
        _exported("earlier", "更早", "early"),
        _exported("genre", "类型", facet_kind="category"),
        _exported("drama", "剧情", "genre"),
        _exported("art", "文艺", "drama"),
        _exported("plain", "项目"),
        _exported("p_early", "早期", "plain"),
        _exported("p_deep", "更早", "p_early"),
    )

    preview = routes._build_preview_dto("token", payload, WORKSPACE, repo, MatchResult())

    by_id = {t.export_id: t for t in preview.tags}
    assert {eid for eid, t in by_id.items() if t.merged_into_value} == {"early", "earlier", "art"}
    assert not any(t.conflict for t in preview.tags if t.merged_into_value)
    # 普通标签的多层级不受影响
    assert by_id["p_early"].conflict and not by_id["p_deep"].merged_into_value


def test_import_cleans_library_roots_like_the_api(repo: Repo):
    """导入的媒体库范围目录与接口同一套规则：嵌套的只留外层，超过上限的整条不建。"""
    too_many = tuple(f"d{i}" for i in range(65))
    payload = _parse(_pack(3, {
        "schema_version": 3,
        "exported_at": "",
        "source_workspace": "E:/old",
        "tags": [],
        "files": [],
        "libraries": [
            {"name": "嵌套", "root_rels": ["a/b", "a", "c", "A/x"]},
            {"name": "太多", "root_rels": list(too_many)},
        ],
    }))

    assert [library.name for library in payload.libraries] == ["嵌套"]
    summary = commit_import(repo, payload, ImportPlan(workspace=WORKSPACE))
    repo.session.commit()

    assert summary.libraries_created == 1
    (nested,) = repo.list_media_libraries()
    expected = [f"{WORKSPACE}/a", f"{WORKSPACE}/c"]
    if not is_within(f"{WORKSPACE}/A/x", f"{WORKSPACE}/a"):
        # 大小写敏感的平台上 A/x 不在 a 之内
        expected.append(f"{WORKSPACE}/A/x")
    assert _roots(repo, nested) == expected


def test_v3_import_keeps_library_in_workspace_with_valid_facets(repo: Repo):
    """范围目录会跳出工作区的媒体库不建；维度换不到本地标签、或本地标签不是维度的丢弃。"""
    payload = _payload(
        _exported("plain", "普通标签"),
        _exported("genre", "类型", facet_kind="category"),
        libraries=(
            ExportedLibrary(name="越界", root_rel="../outside"),
            ExportedLibrary(name="电影", facet_export_ids=("plain", "missing", "genre")),
            ExportedLibrary(name="多目录", root_rel="a", root_rels=("a", "../x", "b"), position=1),
        ),
    )

    summary = commit_import(repo, payload, ImportPlan(workspace=WORKSPACE))
    repo.session.commit()

    assert summary.libraries_created == 2
    movies, several = repo.list_media_libraries()
    genre = repo.session.query(Tag).filter(Tag.name == "类型").one()
    assert (movies.name, _roots(repo, movies)) == ("电影", [WORKSPACE])
    assert repo.get_library_facets_map([movies.id])[movies.id] == [genre.id]
    # 多个范围目录：跳出工作区的那个丢掉，其余照用
    assert (several.name, _roots(repo, several)) == ("多目录", [f"{WORKSPACE}/a", f"{WORKSPACE}/b"])


@pytest.mark.parametrize("version", [1, 2])
def test_legacy_v1_v2_packages_still_import(repo: Repo, version: int):
    """版本 1、2 的旧包照常解析与导入，新字段取默认值。"""
    record = {"rel_path": "a.txt", "name": "a.txt", "size": 10, "mtime": 1000.0, "tag_export_ids": ["t2"]}
    if version == 2:
        record["thumbnail"] = base64.b64encode(b"THUMB").decode("ascii")
    body = {
        "schema_version": version,
        "exported_at": "2025-01-01T00:00:00+00:00",
        "source_workspace": "E:/old",
        "tags": [
            {"export_id": "t1", "name": "项目", "color": "#ff0000", "icon": None,
             "description": None, "parent_export_id": None},
            {"export_id": "t2", "name": "重要", "color": None, "icon": "⭐",
             "description": "旧包", "parent_export_id": "t1"},
        ],
        "files": [record],
    }
    target_id = _add_file(repo, f"{WORKSPACE}/a.txt", size=10, mtime=1000.0).id

    payload = _parse(_pack(version, body))

    assert (payload.schema_version, payload.libraries) == (version, ())
    assert [t.facet_kind for t in payload.tags] == [None, None]
    assert [t.facet_multi for t in payload.tags] == [True, True]
    assert (payload.files[0].title, payload.files[0].year) == (None, None)
    assert (payload.files[0].thumbnail is not None) == (version == 2)
    summary = _import_unique_matches(repo, payload)
    assert (summary.tags_created, summary.files_linked) == (2, 1)
    assert (summary.libraries_created, summary.meta_written, summary.facet_links_dropped) == (0, 0, 0)
    child = repo.session.query(Tag).filter(Tag.name == "重要").one()
    assert (child.parent.name, child.facet_kind, child.description) == ("项目", None, "旧包")
    assert [(link.file_id, link.tag_id) for link in repo.session.query(FileTag).all()] == [(target_id, child.id)]


def test_v3_parse_sanitizes_untrusted_fields():
    """不认识的维度类型、越界年份、卡片样式与文件类型按缺失处理；会跳出工作区的范围目录整条丢弃。"""
    body = {
        "schema_version": 3,
        "exported_at": "",
        "source_workspace": "E:/src",
        "tags": [
            {"export_id": "a", "name": "甲", "parent_export_id": None, "facet_kind": "place"},
            {"export_id": "b", "name": "乙", "parent_export_id": None, "facet_kind": "person"},
        ],
        "files": [
            {"rel_path": "x.mkv", "name": "x.mkv", "size": 1, "mtime": 1.0, "tag_export_ids": ["b"],
             "title": "  片名  ", "year": 3000},
            {"rel_path": "y.mkv", "name": "y.mkv", "size": 1, "mtime": 1.0, "tag_export_ids": ["b"],
             "title": "   ", "year": "1999"},
        ],
        "libraries": [
            {"name": " 电影 ", "root_rel": "movies\\华语/", "card_style": "wall",
             "media_types": ["video", "document", "video"], "position": 2, "facet_export_ids": ["b", "a"]},
            {"name": "缺省"},
            {"name": "多目录", "root_rel": "a", "root_rels": ["a", "../x", "b\\c", 5, "a"]},
            {"name": "全越界", "root_rels": ["../x", "/abs"]},
            {"name": "越界", "root_rel": "../secret"},
            {"name": "绝对路径", "root_rel": "/etc"},
            {"name": "盘符", "root_rel": "C:/Windows"},
            {"name": "   "},
        ],
    }

    payload = _parse(_pack(3, body))

    assert [t.facet_kind for t in payload.tags] == [None, "person"]
    assert [(f.title, f.year) for f in payload.files] == [("片名", None), (None, None)]
    assert payload.libraries == (
        ExportedLibrary(
            name="电影", root_rel="movies/华语", root_rels=("movies/华语",), card_style="poster",
            media_types=("video",), position=2, facet_export_ids=("b", "a"),
        ),
        ExportedLibrary(name="缺省", root_rels=("",)),
        ExportedLibrary(name="多目录", root_rel="a", root_rels=("a", "b/c")),
    )


# ---------- 标签包 v4：维度的取值能否交叉 ----------


def test_export_carries_facet_multi_and_v3_defaults_to_multi(repo: Repo):
    """导出包里的维度带 facet_multi；v3 的旧包没有这个字段，解析为可交叉。"""
    era = _add_facet(repo, "年代", "category")
    era.facet_multi = False
    actor = _add_facet(repo, "演员")
    _add_value(repo, "1990s", era)
    repo.session.flush()

    payload = _parse(_export(repo, WORKSPACE))
    multi = {t.name: t.facet_multi for t in payload.tags}
    assert multi == {"年代": False, "演员": True, "1990s": True}
    assert actor.facet_multi is True

    body = {
        "schema_version": 3,
        "exported_at": "",
        "source_workspace": "E:/src",
        "tags": [
            {"export_id": "a", "name": "年代", "parent_export_id": None, "facet_kind": "category"},
            {"export_id": "b", "name": "演员", "parent_export_id": None, "facet_kind": "person", "facet_multi": "no"},
            {"export_id": "c", "name": "导演", "parent_export_id": None, "facet_kind": "person", "facet_multi": False},
        ],
        "files": [],
    }
    legacy = _parse(_pack(3, body))
    # 只有字面值 false 是不可交叉，缺失与不认识的取值一律可交叉
    assert [t.facet_multi for t in legacy.tags] == [True, True, False]


def test_import_applies_facet_multi_only_to_new_facets(repo: Repo):
    """新建的维度、这次才补成维度的本地标签采用包里的设置；本地已是维度的保留本地设置。"""
    local_facet = _add_facet(repo, "演员")  # 本地可交叉：包里不可交叉也不覆盖
    promoted = _add_tag(repo, "导演", workspace=None)  # 本地还不是维度：补成维度时一并采用包里的
    payload = _payload(
        _exported("era", "年代", facet_kind="category", facet_multi=False),
        _exported("actor", "演员", facet_kind="person", facet_multi=False),
        _exported("director", "导演", facet_kind="person", facet_multi=False),
        _exported("genre", "类型", facet_kind="category"),
    )

    commit_import(repo, payload, ImportPlan(workspace=WORKSPACE))
    repo.session.commit()

    tags = {t.name: t for t in repo.session.query(Tag).all()}
    assert tags["年代"].facet_multi is False
    assert tags["类型"].facet_multi is True
    assert local_facet.facet_multi is True
    assert (promoted.facet_kind, promoted.facet_multi) == ("person", False)


def test_import_keeps_local_value_in_single_value_facet(repo: Repo):
    """不可交叉维度：同一条记录带两个取值只写第一个；本地已有别的取值时保留本地；整个导入不报错。"""
    era = _add_facet(repo, "年代", "category")
    era.facet_multi = False
    eighties = _add_value(repo, "1980s", era)
    favorite = _add_tag(repo, "收藏")
    local = _add_file(repo, f"{WORKSPACE}/a.mkv")
    fresh = _add_file(repo, f"{WORKSPACE}/b.mkv")
    same = _add_file(repo, f"{WORKSPACE}/c.mkv")
    _link(repo, local, eighties)  # 本地已有别的取值
    payload = _payload(
        _exported("era", "年代", facet_kind="category", facet_multi=False),
        _exported("nineties", "1990s", "era"),
        _exported("zeros", "2000s", "era"),
        _exported("deep", "1995", "nineties"),  # 并入 1990s
        _exported("favorite", "收藏"),
        files=(
            _media_file("a.mkv", ("nineties", "favorite")),
            _media_file("b.mkv", ("nineties", "zeros")),
            _media_file("c.mkv", ("deep", "nineties")),
        ),
    )
    plan = ImportPlan(workspace=WORKSPACE)
    plan.file_decisions = {"a.mkv": [local.id], "b.mkv": [fresh.id], "c.mkv": [same.id]}

    summary = commit_import(repo, payload, plan)
    repo.session.commit()

    nineties = repo.session.query(Tag).filter(Tag.name == "1990s").one()
    zeros = repo.session.query(Tag).filter(Tag.name == "2000s").one()
    links = {(link.file_id, link.tag_id) for link in repo.session.query(FileTag).all()}
    # a.mkv：本地已有 1980s，保留本地；普通标签照常写入
    assert (local.id, eighties.id) in links and (local.id, nineties.id) not in links
    assert (local.id, favorite.id) in links
    # b.mkv：同一条记录两个取值只写第一个
    assert (fresh.id, nineties.id) in links and (fresh.id, zeros.id) not in links
    # c.mkv：深层标签并入 1990s，与 1990s 是同一个取值，不算第二个
    assert {tag_id for file_id, tag_id in links if file_id == same.id} == {nineties.id}
    # 未覆盖：a 的 1990s、b 的 2000s
    assert summary.single_value_skipped == 2
    assert summary.files_linked == 3


@pytest.mark.asyncio
async def test_import_routes_report_single_value_skipped(repo: Repo):
    """导入预览带出 facet_multi；提交接口返回 single_value_skipped。"""
    era = _add_facet(repo, "年代", "category")
    era.facet_multi = False
    eighties = _add_value(repo, "1980s", era)
    local = _add_file(repo, f"{WORKSPACE}/a.mkv")
    _link(repo, local, eighties)
    repo.session.commit()
    body = {
        "schema_version": 4,
        "exported_at": "",
        "source_workspace": "E:/src",
        "tags": [
            {"export_id": "era", "name": "年代", "parent_export_id": None, "facet_kind": "category",
             "facet_multi": False},
            {"export_id": "nineties", "name": "1990s", "parent_export_id": "era"},
        ],
        "files": [
            {"rel_path": "a.mkv", "name": "a.mkv", "size": 100, "mtime": 1700000000.0,
             "tag_export_ids": ["nineties"]},
        ],
    }
    payload = _parse(_pack(4, body))
    match = match_files(repo, payload, WORKSPACE)
    preview = routes._build_preview_dto("token", payload, WORKSPACE, repo, match)
    assert {t.name: t.facet_multi for t in preview.tags} == {"年代": False, "1990s": True}

    token = get_import_store().create(payload, match, None, WORKSPACE)
    summary = await routes.import_commit(ImportCommitRequestDTO(token=token), repo=repo)

    assert summary.single_value_skipped == 1
    assert {(link.file_id, link.tag_id) for link in repo.session.query(FileTag).all()} == {(local.id, eighties.id)}


def test_parse_rejects_malformed_records():
    """记录缺少必需字段或字段类型不对时报格式错误，而不是抛出未处理的异常。"""
    for body in (
        {"tags": [{"name": "缺 export_id"}], "files": []},
        {"tags": ["不是对象"], "files": []},
        {"tags": [], "files": [{"rel_path": "a", "name": "a", "size": "大"}]},
        {"tags": [], "files": [], "libraries": {"name": "不是列表"}},
        {"tags": [], "files": [], "libraries": ["不是对象"]},
    ):
        with pytest.raises(ThpackFormatError):
            _parse(_pack(3, body))


@pytest.mark.asyncio
async def test_import_routes_carry_facet_kind_and_new_counts(repo: Repo):
    """导入预览带出维度类型；提交接口返回新建媒体库数、写入片名数与未导入的维度关联数。"""
    _add_file(repo, f"{WORKSPACE}/a.mkv")
    repo.session.commit()
    existing = _add_facet(repo, "导演")
    repo.session.commit()
    payload = _payload(
        _exported("director", "导演", facet_kind="person"),
        _exported("wong", "王家卫", "director"),
        files=(_media_file("a.mkv", ("director", "wong"), title="片名", year=2000),),
        libraries=(ExportedLibrary(name="电影", facet_export_ids=("director",)),),
    )
    match = match_files(repo, payload, WORKSPACE)
    preview = routes._build_preview_dto("token", payload, WORKSPACE, repo, match)
    assert [(t.name, t.facet_kind) for t in preview.tags] == [("导演", "person"), ("王家卫", None)]
    # 维度在全局作用域里比对：本地的全局维度「导演」算同级同名
    assert [(t.conflict, t.existing_tag_id) for t in preview.tags] == [(True, existing.id), (False, None)]

    token = get_import_store().create(payload, match, None, WORKSPACE)
    result = await routes.import_commit(ImportCommitRequestDTO(token=token), repo=repo)

    assert (result.tags_created, result.tags_reused, result.files_linked) == (1, 1, 1)
    assert (result.libraries_created, result.meta_written) == (1, 1)
    assert result.facet_links_dropped == 1


def test_new_card_styles_round_trip(repo: Repo):
    """3:4、4:3、1:1 三种卡片样式导出、解析、导入都原样保留；导入白名单与接口白名单一致。"""
    from app.api.library import CARD_STYLES
    from app.services import tag_transfer

    assert tag_transfer._CARD_STYLES == CARD_STYLES
    styles = ("portrait", "landscape", "square")
    for style in styles:
        repo.create_media_library(f"库{style}", [WORKSPACE], style, ["video"], None, [])
    repo.session.commit()

    payload = _parse(_export(repo, WORKSPACE))
    assert {library.name: library.card_style for library in payload.libraries} == {
        f"库{style}": style for style in styles
    }

    imported = _payload(libraries=tuple(
        ExportedLibrary(name=f"导入{style}", root_rel="", card_style=style, position=index)
        for index, style in enumerate(styles)
    ))
    commit_import(repo, imported, ImportPlan(workspace=WORKSPACE))
    repo.session.commit()
    created = {library.name: library.card_style for library in repo.list_media_libraries()}
    assert {name: created[name] for name in (f"导入{style}" for style in styles)} == {
        f"导入{style}": style for style in styles
    }


# ---------- 标签包 v4 补充：文件的封面来源 cover_mode ----------


def _add_video(repo: Repo, path: str) -> FileModel:
    """登记一个视频文件（_add_file 默认是文档类型）。"""
    f = _add_file(repo, path)
    f.type = "video"
    repo.session.flush()
    return f


def test_export_carries_cover_mode_only_when_set(repo: Repo):
    """设过封面来源的文件导出 cover_mode，没设的不写这个键；版本号不变；截图不进包。"""
    director = _add_facet(repo, "导演")
    wong = _add_value(repo, "王家卫", director)
    own = _add_video(repo, f"{WORKSPACE}/own.mkv")
    plain = _add_video(repo, f"{WORKSPACE}/plain.mkv")
    for f in (own, plain):
        _link(repo, f, wong)
    repo.set_media_meta(own.id, {"cover_mode": "thumbnail"})
    repo.session.commit()

    raw = _export(repo, WORKSPACE)

    assert raw[4] == EXPORT_SCHEMA_VERSION == 4
    body = json.loads(gzip.decompress(raw[5:]).decode("utf-8"))
    records = {item["rel_path"]: item for item in body["files"]}
    assert records["own.mkv"]["cover_mode"] == "thumbnail"
    assert "cover_mode" not in records["plain.mkv"]
    assert "stills" not in json.dumps(body)
    payload = _parse(raw)
    assert {f.rel_path: f.cover_mode for f in payload.files} == {"own.mkv": "thumbnail", "plain.mkv": None}


def test_parse_ignores_unknown_cover_mode():
    """不认识的封面来源按缺失处理；旧包没有这个字段时为 None。"""
    body = {
        "schema_version": 4, "exported_at": "", "source_workspace": "E:/src", "tags": [],
        "files": [
            {"rel_path": "a.mkv", "name": "a.mkv", "size": 1, "mtime": 1.0, "tag_export_ids": [],
             "cover_mode": "thumbnail"},
            {"rel_path": "b.mkv", "name": "b.mkv", "size": 1, "mtime": 1.0, "tag_export_ids": [],
             "cover_mode": "frame"},
            {"rel_path": "c.mkv", "name": "c.mkv", "size": 1, "mtime": 1.0, "tag_export_ids": [],
             "cover_mode": 1},
            {"rel_path": "d.mkv", "name": "d.mkv", "size": 1, "mtime": 1.0, "tag_export_ids": []},
        ],
    }
    payload = _parse(_pack(4, body))
    assert [f.cover_mode for f in payload.files] == ["thumbnail", None, None, None]


def test_import_cover_mode_only_for_videos_without_local_cover(repo: Repo):
    """导入只给视频、且本地既没有手动封面也没有封面来源时写 cover_mode；不覆盖本地设置。"""
    director = _add_facet(repo, "导演")
    blank = _add_video(repo, f"{WORKSPACE}/blank.mkv")
    titled = _add_video(repo, f"{WORKSPACE}/titled.mkv")
    custom = _add_video(repo, f"{WORKSPACE}/custom.mkv")
    document = _add_file(repo, f"{WORKSPACE}/notes.mkv")  # 类型是文档：不能用截图封面
    repo.set_media_meta(titled.id, {"title": "本地片名"})
    repo.set_media_meta(custom.id, {"cover_path": f"{WORKSPACE}/poster.jpg"})
    repo.session.commit()
    ids = {"blank": blank.id, "titled": titled.id, "custom": custom.id, "document": document.id}
    payload = _payload(
        _exported("director", "导演", facet_kind="person"),
        _exported("wong", "王家卫", "director"),
        files=tuple(
            _media_file(f"{name}.mkv", ("wong",), cover_mode="thumbnail")
            for name in ("blank", "titled", "custom", "notes")
        ),
    )
    plan = ImportPlan(workspace=WORKSPACE)
    plan.file_decisions = {
        "blank.mkv": [ids["blank"]], "titled.mkv": [ids["titled"]],
        "custom.mkv": [ids["custom"]], "notes.mkv": [ids["document"]],
    }

    summary = commit_import(repo, payload, plan)
    repo.session.commit()

    assert summary.meta_written == 2  # blank、titled
    meta = repo.get_media_meta_map(ids.values())
    assert (meta[ids["blank"]].cover_mode, meta[ids["blank"]].cover_path) == ("thumbnail", None)
    assert (meta[ids["titled"]].title, meta[ids["titled"]].cover_mode) == ("本地片名", "thumbnail")
    assert (meta[ids["custom"]].cover_path, meta[ids["custom"]].cover_mode) == (f"{WORKSPACE}/poster.jpg", None)
    assert ids["document"] not in meta
