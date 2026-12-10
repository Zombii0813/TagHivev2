"""标签同级唯一的测试：同一父标签下名称唯一，不同父标签下可以同名。

对应 plan/feature-media-library-1.md 的 TEST-001、TEST-002、TEST-004、TEST-005。
"""

from __future__ import annotations

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from app.api import routes
from app.api.models import TagCreateDTO, TagUpdateDTO
from app.core.tag_manager import TagSpec
from app.db import Repo
from app.db.models import FileTag, Tag
from tests.conftest import make_meta

WS = "D:/media"


def _tag(repo: Repo, name: str, parent: Tag | None = None, workspace: str | None = WS) -> Tag:
    """新建标签并落盘，返回带 id 的对象。"""
    tag = repo.create_tag(TagSpec(name=name), workspace=workspace, parent_id=parent.id if parent else None)
    repo.session.flush()
    return tag


def _file(repo: Repo, name: str, tags: tuple[Tag, ...] = ()) -> int:
    """登记一个文件并挂上标签，返回文件 id。"""
    row = repo.upsert_file(make_meta(f"{WS}/{name}", type_="video"))
    repo.attach_tags_to_files([row.id], [tag.id for tag in tags])
    return int(row.id)


def _files_of(repo: Repo, tag_id: int) -> set[int]:
    """标签直接关联的文件 id 集合。"""
    return set(repo.session.execute(select(FileTag.file_id).where(FileTag.tag_id == tag_id)).scalars())


def _link_rows(repo: Repo) -> int:
    """file_tags 的总行数。"""
    return repo.session.execute(select(func.count()).select_from(FileTag)).scalar()


def _parent_of(repo: Repo, tag_id: int) -> int | None:
    """从数据库重新读取标签的父标签 id。"""
    return repo.session.execute(select(Tag.parent_id).where(Tag.id == tag_id)).scalar()


def _exists(repo: Repo, tag_id: int) -> bool:
    """标签是否还在数据库里。"""
    return repo.session.execute(select(func.count()).select_from(Tag).where(Tag.id == tag_id)).scalar() == 1


# ---------- TEST-001：数据访问层 ----------


class TestSiblingLookup:
    """同名标签按父标签区分。"""

    def test_same_name_under_different_parents(self, repo: Repo):
        """「导演 › 周星驰」与「演员 › 周星驰」并存，各自能被精确找到。"""
        director = _tag(repo, "导演")
        actor = _tag(repo, "演员")
        as_director = _tag(repo, "周星驰", director)
        as_actor = _tag(repo, "周星驰", actor)
        repo.session.commit()

        assert as_director.id != as_actor.id
        assert repo.get_sibling_tag("周星驰", WS, director.id).id == as_director.id
        assert repo.get_sibling_tag("周星驰", WS, actor.id).id == as_actor.id
        assert repo.get_sibling_tag("周星驰", WS, None) is None
        assert repo.get_sibling_tag("导演", WS, None).id == director.id

    def test_sibling_lookup_respects_workspace(self, repo: Repo):
        """查重不跨工作区，全局标签（workspace 为空）单独成一组。"""
        mine = _tag(repo, "收藏")
        other = _tag(repo, "收藏", workspace="D:/other")
        shared = _tag(repo, "收藏", workspace=None)
        repo.session.commit()

        assert repo.get_sibling_tag("收藏", WS, None).id == mine.id
        assert repo.get_sibling_tag("收藏", "D:/other", None).id == other.id
        assert repo.get_sibling_tag("收藏", None, None).id == shared.id
        assert repo.get_sibling_tag("收藏", "", None).id == shared.id

    def test_legacy_lookup_does_not_raise_on_duplicates(self, repo: Repo):
        """不带层级的旧查询在同名并存时不抛异常，优先返回顶级标签。"""
        director = _tag(repo, "导演")
        actor = _tag(repo, "演员")
        _tag(repo, "周星驰", director)
        _tag(repo, "周星驰", actor)
        repo.session.commit()

        found = repo.get_tag_by_name_and_workspace("周星驰", WS)
        assert found is not None and found.name == "周星驰"
        assert repo.get_tag_by_name("周星驰") is not None

        top = _tag(repo, "周星驰")
        repo.session.commit()
        assert repo.get_tag_by_name_and_workspace("周星驰", WS).id == top.id

    def test_get_or_create_scoped_to_parent(self, repo: Repo):
        """父标签不同时各自创建，父标签相同时复用。"""
        director = _tag(repo, "导演")
        actor = _tag(repo, "演员")
        repo.session.commit()

        first = repo.get_or_create_tag(TagSpec(name="周星驰"), workspace=WS, parent_id=director.id)
        repo.session.commit()
        second = repo.get_or_create_tag(TagSpec(name="周星驰"), workspace=WS, parent_id=actor.id)
        repo.session.commit()
        again = repo.get_or_create_tag(TagSpec(name="周星驰"), workspace=WS, parent_id=director.id)
        repo.session.commit()

        assert first.id != second.id
        assert first.parent_id == director.id and second.parent_id == actor.id
        assert again.id == first.id


# ---------- TEST-002：新建与修改的查重 ----------


class TestRouteDuplicateChecks:
    """接口层的同级查重。"""

    @pytest.mark.asyncio
    async def test_create_rejects_sibling_duplicate_only(self, repo: Repo):
        """同级重名 409，不同父级成功。"""
        director = await routes.create_tag(TagCreateDTO(name="导演", workspace=WS), repo=repo)
        actor = await routes.create_tag(TagCreateDTO(name="演员", workspace=WS), repo=repo)

        with pytest.raises(HTTPException) as error:
            await routes.create_tag(TagCreateDTO(name="导演", workspace=WS), repo=repo)
        assert error.value.status_code == 409
        assert error.value.detail == "同级已存在同名标签"

        one = await routes.create_tag(TagCreateDTO(name="周星驰", workspace=WS, parent_id=director.id), repo=repo)
        two = await routes.create_tag(TagCreateDTO(name="周星驰", workspace=WS, parent_id=actor.id), repo=repo)
        assert one.id != two.id
        assert one.parent_id == director.id and two.parent_id == actor.id

        with pytest.raises(HTTPException) as error:
            await routes.create_tag(TagCreateDTO(name="周星驰", workspace=WS, parent_id=actor.id), repo=repo)
        assert error.value.status_code == 409

        # 另一个工作区不受影响
        elsewhere = await routes.create_tag(TagCreateDTO(name="导演", workspace="D:/other"), repo=repo)
        assert elsewhere.id != director.id

    @pytest.mark.asyncio
    async def test_create_reports_bad_parent_before_duplicate(self, repo: Repo):
        """父标签非法时返回 400，而不是先报重名。"""
        with pytest.raises(HTTPException) as error:
            await routes.create_tag(TagCreateDTO(name="x", workspace=WS, parent_id=99999), repo=repo)
        assert error.value.status_code == 400

    @pytest.mark.asyncio
    async def test_update_rejects_rename_onto_sibling(self, repo: Repo):
        """改名后与同级重名 409，且不留下改了一半的数据。"""
        director = _tag(repo, "导演")
        wong = _tag(repo, "王家卫", director)
        zhang = _tag(repo, "张艺谋", director)
        repo.session.commit()

        with pytest.raises(HTTPException) as error:
            await routes.update_tag(zhang.id, TagUpdateDTO(name="王家卫", color="#ff0000"), repo=repo)
        assert error.value.status_code == 409
        assert error.value.detail == "同级已存在同名标签"
        repo.session.rollback()
        repo.session.expire_all()
        assert repo.session.get(Tag, zhang.id).name == "张艺谋"
        assert repo.session.get(Tag, zhang.id).color is None
        assert repo.session.get(Tag, wong.id).name == "王家卫"

    @pytest.mark.asyncio
    async def test_update_rejects_move_onto_sibling(self, repo: Repo):
        """改父级后与新同级重名 409；移到没有重名的父级成功。"""
        director = _tag(repo, "导演")
        actor = _tag(repo, "演员")
        author = _tag(repo, "作者")
        as_director = _tag(repo, "周星驰", director)
        _tag(repo, "周星驰", actor)
        repo.session.commit()

        with pytest.raises(HTTPException) as error:
            await routes.update_tag(as_director.id, TagUpdateDTO(parent_id=actor.id), repo=repo)
        assert error.value.status_code == 409
        repo.session.rollback()

        moved = await routes.update_tag(as_director.id, TagUpdateDTO(parent_id=author.id), repo=repo)
        assert moved.parent_id == author.id

        # 提升为顶级：顶级没有同名标签，成功
        promoted = await routes.update_tag(as_director.id, TagUpdateDTO(parent_id=None), repo=repo)
        assert promoted.parent_id is None

        # 另一个周星驰再提升为顶级就撞名了
        twin = repo.get_sibling_tag("周星驰", WS, actor.id)
        with pytest.raises(HTTPException) as error:
            await routes.update_tag(twin.id, TagUpdateDTO(parent_id=None), repo=repo)
        assert error.value.status_code == 409

    @pytest.mark.asyncio
    async def test_update_without_name_or_parent_change_succeeds(self, repo: Repo):
        """只改颜色或描述、或名称与父级都不变时不触发查重。"""
        director = _tag(repo, "导演")
        actor = _tag(repo, "演员")
        as_director = _tag(repo, "周星驰", director)
        _tag(repo, "周星驰", actor)
        repo.session.commit()

        colored = await routes.update_tag(as_director.id, TagUpdateDTO(color="#123456"), repo=repo)
        assert colored.color == "#123456"
        described = await routes.update_tag(as_director.id, TagUpdateDTO(description="导演身份"), repo=repo)
        assert described.description == "导演身份"
        same = await routes.update_tag(
            as_director.id, TagUpdateDTO(name="周星驰", parent_id=director.id), repo=repo
        )
        assert same.name == "周星驰" and same.parent_id == director.id

    @pytest.mark.asyncio
    async def test_update_rename_within_other_parent_is_free(self, repo: Repo):
        """改成另一个父标签下已有的名字不算重名。"""
        director = _tag(repo, "导演")
        actor = _tag(repo, "演员")
        _tag(repo, "周星驰", director)
        stephen = _tag(repo, "星爷", actor)
        repo.session.commit()

        renamed = await routes.update_tag(stephen.id, TagUpdateDTO(name="周星驰"), repo=repo)
        assert renamed.name == "周星驰" and renamed.parent_id == actor.id


# ---------- TEST-005：合并 ----------


class TestMergeTags:
    """Repo.merge_tags 的行为。"""

    def test_merge_unions_file_links(self, repo: Repo):
        """文件关联取并集，已同时带两者的文件不产生重复行。"""
        actor = _tag(repo, "演员")
        tony = _tag(repo, "梁朝伟", actor)
        alias = _tag(repo, "Tony Leung", actor)
        only_tony = _file(repo, "a.mkv", (tony,))
        both = _file(repo, "b.mkv", (tony, alias))
        only_alias = _file(repo, "c.mkv", (alias,))
        repo.session.commit()

        moved = repo.merge_tags(alias.id, tony.id)
        repo.session.commit()

        assert moved == 2
        assert _files_of(repo, tony.id) == {only_tony, both, only_alias}
        assert _link_rows(repo) == 3
        assert not _exists(repo, alias.id)

    def test_merge_moves_and_merges_children(self, repo: Repo):
        """子标签改挂到目标下；目标已有同名子标签时递归合并。"""
        genre = _tag(repo, "类型")
        action = _tag(repo, "动作", genre)
        action_dup = _tag(repo, "动作片", genre)
        gun = _tag(repo, "枪战", action)
        gun_dup = _tag(repo, "枪战", action_dup)
        kungfu = _tag(repo, "功夫", action_dup)
        wire = _tag(repo, "吊威亚", gun_dup)
        f_gun = _file(repo, "1.mkv", (gun,))
        f_gun_dup = _file(repo, "2.mkv", (gun_dup,))
        f_kungfu = _file(repo, "3.mkv", (kungfu,))
        f_wire = _file(repo, "4.mkv", (wire,))
        repo.session.commit()

        repo.merge_tags(action_dup.id, action.id)
        repo.session.commit()
        repo.session.expire_all()

        assert not _exists(repo, action_dup.id)
        assert not _exists(repo, gun_dup.id)
        assert _parent_of(repo, kungfu.id) == action.id
        assert _parent_of(repo, gun.id) == action.id
        assert _parent_of(repo, wire.id) == gun.id
        assert _files_of(repo, gun.id) == {f_gun, f_gun_dup}
        assert _files_of(repo, kungfu.id) == {f_kungfu}
        assert _files_of(repo, wire.id) == {f_wire}

    def test_merge_survives_loaded_relationships(self, repo: Repo):
        """source 的 children / files 集合已被加载过时，子标签仍改挂成功。"""
        genre = _tag(repo, "类型")
        keep = _tag(repo, "动作", genre)
        drop = _tag(repo, "动作片", genre)
        child = _tag(repo, "枪战", drop)
        file_id = _file(repo, "1.mkv", (drop,))
        repo.session.commit()
        # 模拟接口里常见的访问：提前把关系集合读进内存
        assert [c.id for c in drop.children] == [child.id]
        assert len(drop.files) == 1

        repo.merge_tags(drop.id, keep.id)
        repo.session.commit()

        assert _parent_of(repo, child.id) == keep.id
        assert _files_of(repo, keep.id) == {file_id}
        assert not _exists(repo, drop.id)

    def test_merge_rejects_invalid_pairs(self, repo: Repo):
        """合并到自身、合并到自己的后代、跨工作区、标签不存在都被拒绝。"""
        genre = _tag(repo, "类型")
        action = _tag(repo, "动作", genre)
        gun = _tag(repo, "枪战", action)
        foreign = _tag(repo, "动作", workspace="D:/other")
        repo.session.commit()

        for source, target in [
            (action.id, action.id),
            (genre.id, gun.id),
            (action.id, gun.id),
            (action.id, foreign.id),
            (action.id, 99999),
            (99999, action.id),
        ]:
            with pytest.raises(ValueError):
                repo.merge_tags(source, target)
        assert _exists(repo, genre.id) and _exists(repo, action.id) and _exists(repo, gun.id)

    def test_merge_child_into_ancestor(self, repo: Repo):
        """把子标签并入它的祖先是允许的：文件和孙标签上移。"""
        genre = _tag(repo, "类型")
        action = _tag(repo, "动作", genre)
        gun = _tag(repo, "枪战", action)
        file_id = _file(repo, "1.mkv", (action,))
        repo.session.commit()

        repo.merge_tags(action.id, genre.id)
        repo.session.commit()

        assert not _exists(repo, action.id)
        assert _parent_of(repo, gun.id) == genre.id
        assert _files_of(repo, genre.id) == {file_id}


# ---------- TEST-004：删除父标签并提升子标签 ----------


class TestPromoteMerges:
    """delete_tags_atomic 的 promote 模式遇到同名时合并。"""

    @pytest.mark.asyncio
    async def test_promoted_child_merges_into_same_name(self, repo: Repo):
        """被提升的子标签与目的层级同名时合并，其余照常提升。"""
        people = _tag(repo, "人物")
        top_zhou = _tag(repo, "周星驰")
        child_zhou = _tag(repo, "周星驰", people)
        child_wong = _tag(repo, "王家卫", people)
        grand = _tag(repo, "早期", child_zhou)
        f_top = _file(repo, "a.mkv", (top_zhou,))
        f_both = _file(repo, "b.mkv", (top_zhou, child_zhou))
        f_child = _file(repo, "c.mkv", (child_zhou,))
        f_wong = _file(repo, "d.mkv", (child_wong,))
        repo.session.commit()

        result = await routes.delete_tags_atomic({"ids": [people.id], "mode": "promote"}, repo=repo)
        repo.session.expire_all()

        assert result["deleted_ids"] == [people.id]
        assert result["merged"] == [[child_zhou.id, top_zhou.id]]
        assert not _exists(repo, people.id)
        assert not _exists(repo, child_zhou.id)
        assert _files_of(repo, top_zhou.id) == {f_top, f_both, f_child}
        assert _parent_of(repo, grand.id) == top_zhou.id
        assert _parent_of(repo, child_wong.id) is None
        assert _files_of(repo, child_wong.id) == {f_wong}
        # 并集且无重复行：周星驰 3 行加王家卫 1 行
        assert _link_rows(repo) == 4

    @pytest.mark.asyncio
    async def test_no_conflict_reports_empty_merged(self, repo: Repo):
        """没有同名时 merged 为空，descendants 模式同样带这个字段。"""
        parent = _tag(repo, "人物")
        child = _tag(repo, "王家卫", parent)
        other = _tag(repo, "类型")
        sub = _tag(repo, "动作", other)
        repo.session.commit()

        promoted = await routes.delete_tags_atomic({"ids": [parent.id], "mode": "promote"}, repo=repo)
        assert promoted["merged"] == []
        assert _parent_of(repo, child.id) is None

        removed = await routes.delete_tags_atomic({"ids": [other.id], "mode": "descendants"}, repo=repo)
        assert removed["merged"] == []
        assert not _exists(repo, sub.id)

    @pytest.mark.asyncio
    async def test_two_promoted_children_with_same_name_merge(self, repo: Repo):
        """两个被删父标签下的同名子标签提升到同一层级时合并成一个。"""
        director = _tag(repo, "导演")
        actor = _tag(repo, "演员")
        as_director = _tag(repo, "周星驰", director)
        as_actor = _tag(repo, "周星驰", actor)
        f_one = _file(repo, "a.mkv", (as_director,))
        f_two = _file(repo, "b.mkv", (as_actor,))
        repo.session.commit()

        result = await routes.delete_tags_atomic({"ids": [director.id, actor.id], "mode": "promote"}, repo=repo)
        repo.session.expire_all()

        assert len(result["merged"]) == 1
        source_id, target_id = result["merged"][0]
        assert {source_id, target_id} == {as_director.id, as_actor.id}
        assert not _exists(repo, source_id)
        assert _parent_of(repo, target_id) is None
        assert _files_of(repo, target_id) == {f_one, f_two}

    @pytest.mark.asyncio
    async def test_deleted_tag_under_merged_tag_is_not_merged(self, repo: Repo):
        """一并删除的孙标签不会被并进目标的同名子标签，它的文件关联直接消失。"""
        people = _tag(repo, "人物")
        top_zhou = _tag(repo, "周星驰")
        top_early = _tag(repo, "早期", top_zhou)
        child_zhou = _tag(repo, "周星驰", people)
        child_early = _tag(repo, "早期", child_zhou)
        f_keep = _file(repo, "a.mkv", (top_early,))
        _file(repo, "b.mkv", (child_early,))
        repo.session.commit()

        result = await routes.delete_tags_atomic(
            {"ids": [people.id, child_early.id], "mode": "promote"}, repo=repo
        )
        repo.session.expire_all()

        assert result["merged"] == [[child_zhou.id, top_zhou.id]]
        assert not _exists(repo, child_early.id)
        assert _files_of(repo, top_early.id) == {f_keep}

    @pytest.mark.asyncio
    async def test_nested_merges_run_deepest_first(self, repo: Repo):
        """合并目标位于另一个合并来源的子树里时，两处合并都要完成。"""
        # 目的层级：顶级已有 X，X 下有 Y
        top_x = _tag(repo, "X")
        top_y = _tag(repo, "Y", top_x)
        # 待删的 P 下有 X（要并入顶级 X），这个 X 下有 Y 和待删的 Q，Q 下还有一个 Y
        p = _tag(repo, "P")
        inner_x = _tag(repo, "X", p)
        inner_y = _tag(repo, "Y", inner_x)
        q = _tag(repo, "Q", inner_x)
        deep_y = _tag(repo, "Y", q)
        f_top = _file(repo, "a.mkv", (top_y,))
        f_inner = _file(repo, "b.mkv", (inner_y,))
        f_deep = _file(repo, "c.mkv", (deep_y,))
        repo.session.commit()

        result = await routes.delete_tags_atomic({"ids": [p.id, q.id], "mode": "promote"}, repo=repo)
        repo.session.expire_all()

        assert sorted(result["merged"]) == sorted([[inner_x.id, top_x.id], [deep_y.id, inner_y.id]])
        survivors = repo.session.execute(select(Tag.name, Tag.parent_id)).all()
        assert sorted(survivors, key=lambda row: row[0]) == [("X", None), ("Y", top_x.id)]
        assert _files_of(repo, top_y.id) == {f_top, f_inner, f_deep}
