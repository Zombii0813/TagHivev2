"""维度的取值能否交叉（facet_multi）测试：不可交叉维度的替换语义、接口与统计。"""

from __future__ import annotations

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.api import library as library_api
from app.api import routes
from app.api.models import (
    AssignValuesRequestDTO,
    FileTagsUpdateDTO,
    TagCreateDTO,
    TagMergeRequestDTO,
    TagUpdateDTO,
)
from app.db import Repo
from app.db.models import FileTag, Tag
from tests.media_library_helpers import (
    add_facet, add_file, add_legacy_tag, add_tag, link_legacy, link_rows, tag_rows,
)


async def _status(awaitable) -> int:
    """等待一次预期失败的调用，返回它的 HTTP 状态码。"""
    with pytest.raises(HTTPException) as error:
        await awaitable
    return error.value.status_code


def _linked_tags(repo: Repo, file_id: int) -> set[int]:
    """文件现在挂着的标签 ID。"""
    return set(repo.session.execute(select(FileTag.tag_id).where(FileTag.file_id == file_id)).scalars())


def _single(repo: Repo, name: str, kind: str = "category") -> Tag:
    """新建一个不可交叉的维度。"""
    facet = add_facet(repo, name, kind)
    facet.facet_multi = False
    repo.session.flush()
    return facet


# ---------- Repo 写入原语 ----------


def test_multi_value_facet_keeps_both_values(repo: Repo):
    """可交叉维度：再加第二个取值时两个都保留，与原来的行为一致。"""
    actor = add_facet(repo, "演员")
    tony = add_tag(repo, "梁朝伟", actor)
    file = add_file(repo, "a.mkv", (tony,))
    repo.session.commit()

    outcome = repo.assign_facet_values([file.id], actor.id, ["张曼玉"])
    repo.session.commit()

    assert actor.facet_multi is True
    assert (outcome.removed_tag_ids, outcome.replaced_files) == ((), 0)
    assert _linked_tags(repo, file.id) == {tony.id, outcome.tags[0].id}


def test_single_value_facet_replaces_existing_value(repo: Repo):
    """不可交叉维度：文件原有 A，加 B 之后只剩 B，并报出被替换的标签与文件数。"""
    era = _single(repo, "年代")
    nineties = add_tag(repo, "1990s", era)
    keep = add_tag(repo, "收藏")
    file = add_file(repo, "a.mkv", (nineties, keep))
    other = add_file(repo, "b.mkv")
    repo.session.commit()

    outcome = repo.assign_facet_values([file.id, other.id], era.id, ["2000s"])
    repo.session.commit()

    new_value = outcome.tags[0]
    assert (outcome.removed_tag_ids, outcome.replaced_files) == ((nineties.id,), 1)
    assert _linked_tags(repo, file.id) == {new_value.id, keep.id}
    assert _linked_tags(repo, other.id) == {new_value.id}


def test_single_value_facet_drops_deep_tags_of_other_values(repo: Repo):
    """历史深层标签归到所属取值上：加 B 时 A 下的深层标签被去掉，B 下的保留。"""
    era = _single(repo, "年代")
    a = add_tag(repo, "1990s", era)
    b = add_tag(repo, "2000s", era)
    d1 = add_legacy_tag(repo, "1995", a)
    d2 = add_legacy_tag(repo, "2003", b)
    file = add_file(repo, "a.mkv")
    link_legacy(repo, file, d1)
    link_legacy(repo, file, d2)
    repo.session.commit()

    outcome = repo.assign_facet_values([file.id], era.id, ["2000s"])
    repo.session.commit()

    assert outcome.tags[0].id == b.id
    assert outcome.removed_tag_ids == (d1.id,)
    assert _linked_tags(repo, file.id) == {b.id, d2.id}


@pytest.mark.asyncio
async def test_single_value_facet_rejects_two_names(repo: Repo):
    """不可交叉维度一次给两个名称：Repo 抛 ValueError、不新建取值；接口返回 400。"""
    era = _single(repo, "年代")
    file = add_file(repo, "a.mkv")
    repo.session.commit()
    before = tag_rows(repo)

    with pytest.raises(ValueError):
        repo.assign_facet_values([file.id], era.id, ["1990s", "2000s"])
    repo.session.rollback()
    assert tag_rows(repo) == before

    assert await _status(library_api.assign_values(
        AssignValuesRequestDTO(file_ids=[file.id], facet_id=era.id, names=["1990s", "2000s"]), repo=repo
    )) == 400
    assert tag_rows(repo) == before and link_rows(repo) == 0
    # 同一个名称重复给不算两个
    result = await library_api.assign_values(
        AssignValuesRequestDTO(file_ids=[file.id], facet_id=era.id, names=[" 1990s", "1990s"]), repo=repo
    )
    assert [tag.name for tag in result.tags] == ["1990s"]


def test_batch_attach_sets_every_file_to_one_value(repo: Repo):
    """批量添加不可交叉维度的取值：三个文件都变成只有 B，残留一并清掉。"""
    era = _single(repo, "年代")
    a = add_tag(repo, "1990s", era)
    b = add_tag(repo, "2000s", era)
    c = add_tag(repo, "2010s", era)
    has_a = add_file(repo, "a.mkv", (a,))
    has_b_and_c = add_file(repo, "b.mkv", (b,))
    link_legacy(repo, has_b_and_c, c)  # 历史残留：同一不可交叉维度两个取值
    empty = add_file(repo, "c.mkv")
    repo.session.commit()

    result = repo.attach_tags_to_files([has_a.id, has_b_and_c.id, empty.id], [b.id])
    repo.session.commit()

    assert (result.removed_tag_ids, result.replaced_files) == ((a.id, c.id), 2)
    for file in (has_a, has_b_and_c, empty):
        assert _linked_tags(repo, file.id) == {b.id}

    with pytest.raises(ValueError):
        repo.attach_tags_to_files([empty.id], [a.id, c.id])


def test_facet_place_maps_deep_tags_to_values(repo: Repo):
    """facet_place：取值返回它自己，深层标签归到所属取值，维度与普通标签为 None。"""
    era = _single(repo, "年代")
    a = add_tag(repo, "1990s", era)
    deep = add_legacy_tag(repo, "1995", a)
    plain = add_tag(repo, "收藏")

    assert repo.facet_place(a.id) == (era, a)
    assert repo.facet_place(deep.id) == (era, a)
    assert repo.facet_place(era.id) is None
    assert repo.facet_place(plain.id) is None
    assert repo.facet_place(99999) is None
    assert repo.single_value_targets([deep.id, plain.id]) == {era.id: a.id}


# ---------- 接口 ----------


@pytest.mark.asyncio
async def test_update_file_tags_replaces_and_reports(repo: Repo):
    """PUT /files/{id}/tags：add 模式替换生效；replace 模式只按新加的取值替换。"""
    era = _single(repo, "年代")
    a = add_tag(repo, "1990s", era)
    b = add_tag(repo, "2000s", era)
    c = add_tag(repo, "2010s", era)
    keep = add_tag(repo, "收藏")
    file = add_file(repo, "a.mkv", (a, keep))
    repo.session.commit()

    added = await routes.update_file_tags(file.id, FileTagsUpdateDTO(tag_ids=[b.id], mode="add"), repo=repo)
    assert added["tag_ids"] == sorted([b.id, keep.id])
    assert added["removed_tag_ids"] == [a.id]
    assert _linked_tags(repo, file.id) == {b.id, keep.id}

    # 历史残留：文件同时带着 A 与 B。replace 请求原样带着两者：不报错也不删除
    link_legacy(repo, file, a)
    repo.session.commit()
    kept = await routes.update_file_tags(
        file.id, FileTagsUpdateDTO(tag_ids=[a.id, b.id, keep.id], mode="replace"), repo=repo
    )
    assert kept["removed_tag_ids"] == []
    assert _linked_tags(repo, file.id) == {a.id, b.id, keep.id}

    # 同时新加 C：A、B 被替换
    replaced = await routes.update_file_tags(
        file.id, FileTagsUpdateDTO(tag_ids=[a.id, b.id, c.id, keep.id], mode="replace"), repo=repo
    )
    assert sorted(replaced["removed_tag_ids"]) == sorted([a.id, b.id])
    assert replaced["tag_ids"] == sorted([c.id, keep.id])
    assert _linked_tags(repo, file.id) == {c.id, keep.id}

    # 一次新加同一维度的两个取值返回 400，什么都不改
    assert await _status(routes.update_file_tags(
        file.id, FileTagsUpdateDTO(tag_ids=[a.id, b.id], mode="add"), repo=repo
    )) == 400
    assert _linked_tags(repo, file.id) == {c.id, keep.id}


@pytest.mark.asyncio
async def test_batch_assign_reports_replacements(repo: Repo):
    """POST /tags/batch-assign：响应带被替换的标签与文件数；维度本身照旧 400。"""
    era = _single(repo, "年代")
    a = add_tag(repo, "1990s", era)
    b = add_tag(repo, "2000s", era)
    first = add_file(repo, "a.mkv", (a,))
    second = add_file(repo, "b.mkv")
    repo.session.commit()

    result = await routes.batch_assign_tags([first.id, second.id], [b.id], repo=repo)

    assert result["removed_tag_ids"] == [a.id]
    assert result["replaced_files"] == 1
    assert _linked_tags(repo, first.id) == {b.id} and _linked_tags(repo, second.id) == {b.id}
    assert await _status(routes.batch_assign_tags([first.id], [era.id], repo=repo)) == 400

    # 可交叉维度的响应里没有替换
    actor = add_facet(repo, "演员")
    tony = add_tag(repo, "梁朝伟", actor)
    repo.session.commit()
    plain = await routes.batch_assign_tags([first.id], [tony.id], repo=repo)
    assert (plain["removed_tag_ids"], plain["replaced_files"]) == ([], 0)


@pytest.mark.asyncio
async def test_create_tag_with_facet_multi(repo: Repo):
    """POST /tags：维度可以建成不可交叉；普通标签带 facet_multi 返回 400；省略时可交叉。"""
    era = await routes.create_tag(TagCreateDTO(name="年代", facet_kind="category", facet_multi=False), repo=repo)
    assert (era.facet_kind, era.facet_multi) == ("category", False)
    assert repo.session.get(Tag, era.id).facet_multi is False

    actor = await routes.create_tag(TagCreateDTO(name="演员", facet_kind="person"), repo=repo)
    assert actor.facet_multi is True
    plain = await routes.create_tag(TagCreateDTO(name="收藏"), repo=repo)
    assert plain.facet_multi is True

    assert await _status(routes.create_tag(TagCreateDTO(name="甲", facet_multi=False), repo=repo)) == 400
    assert await _status(routes.create_tag(TagCreateDTO(name="乙", facet_multi=True), repo=repo)) == 400


@pytest.mark.asyncio
async def test_update_tag_facet_multi(repo: Repo):
    """PUT /tags/{id}：切换为不可交叉不删关联；非维度 400；取消维度后恢复为可交叉；只改名不动它。"""
    actor = add_facet(repo, "演员")
    tony = add_tag(repo, "梁朝伟", actor)
    maggie = add_tag(repo, "张曼玉", actor)
    file = add_file(repo, "a.mkv", (tony, maggie))
    plain = add_tag(repo, "收藏")
    repo.session.commit()
    links_before = link_rows(repo)

    updated = await routes.update_tag(actor.id, TagUpdateDTO(facet_multi=False), repo=repo)
    assert updated.facet_multi is False
    assert link_rows(repo) == links_before
    assert _linked_tags(repo, file.id) == {tony.id, maggie.id}

    renamed = await routes.update_tag(actor.id, TagUpdateDTO(name="主演"), repo=repo)
    assert (renamed.name, renamed.facet_multi) == ("主演", False)
    # 显式传 null 也不改
    unchanged = await routes.update_tag(actor.id, TagUpdateDTO(facet_multi=None), repo=repo)
    assert unchanged.facet_multi is False

    assert await _status(routes.update_tag(plain.id, TagUpdateDTO(facet_multi=False), repo=repo)) == 400
    assert await _status(routes.update_tag(tony.id, TagUpdateDTO(facet_multi=True), repo=repo)) == 400

    cleared = await routes.update_tag(actor.id, TagUpdateDTO(facet_kind=None), repo=repo)
    assert (cleared.facet_kind, cleared.facet_multi) == (None, True)


@pytest.mark.asyncio
async def test_count_multi_value_files(repo: Repo):
    """统计多值文件：A 与 A 的深层标签只算一个取值，A 加 B 算两个；非维度 400，不存在 404。"""
    actor = add_facet(repo, "演员")
    a = add_tag(repo, "梁朝伟", actor)
    b = add_tag(repo, "张曼玉", actor)
    deep = add_legacy_tag(repo, "早期", a)
    one = add_file(repo, "a.mkv", (a,))
    link_legacy(repo, one, deep)  # 同一取值子树：只算一个
    add_file(repo, "b.mkv", (a, b))  # 两个取值
    add_file(repo, "c.mkv", (b,))
    repo.session.commit()

    assert repo.count_multi_value_files(actor.id) == 1
    result = await routes.get_multi_value_files(actor.id, repo=repo)
    assert result.files == 1
    assert await _status(routes.get_multi_value_files(a.id, repo=repo)) == 400
    assert await _status(routes.get_multi_value_files(99999, repo=repo)) == 404


@pytest.mark.asyncio
async def test_merge_within_single_value_facet(repo: Repo):
    """在同一个不可交叉维度内合并两个取值：不报错，文件去重后只剩目标取值。"""
    era = _single(repo, "年代")
    a = add_tag(repo, "九十年代", era)
    b = add_tag(repo, "1990s", era)
    file = add_file(repo, "a.mkv", (a,))
    link_legacy(repo, file, b)
    repo.session.commit()

    await routes.merge_tag(a.id, TagMergeRequestDTO(target_id=b.id), repo=repo)

    assert _linked_tags(repo, file.id) == {b.id}
    assert repo.session.get(Tag, a.id) is None
