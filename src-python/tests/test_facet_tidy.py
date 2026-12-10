"""浏览维度历史违规数据的检查与整理。

违规数据有两类，都是加上维度约束之前留下的：直接挂在维度上的文件关联、
取值下面的子标签。现在的写入路径造不出来，用例里一律绕过 Repo 的拦截直接写库。
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api import library as library_api
from app.api import router as api_router
from app.api import routes
from app.api.models import (
    FacetIssuesDTO,
    FacetTidyResultDTO,
    LibrarySummaryRequestDTO,
    MediaLibraryCreateDTO,
)
from app.core.search import SearchQuery
from app.db import Repo
from app.db.models import FileTag, Tag
from app.db.repo import FACET_ISSUE_SAMPLES, FacetIssueSample
from app.db.session import has_pending_writes
from tests.media_library_helpers import (
    WS, add_facet, add_file, add_legacy_tag, add_tag, link_legacy, link_rows, tag_rows,
)


def _linked_tags(repo: Repo, file_id: int) -> list[int]:
    """文件现在挂着的标签 ID，升序；有重复行时会原样列出。"""
    return sorted(repo.session.execute(select(FileTag.tag_id).where(FileTag.file_id == file_id)).scalars())


def _parent_of(repo: Repo, tag_id: int) -> int | None:
    """直接从库里读一个标签的 parent_id。"""
    return repo.session.execute(select(Tag.parent_id).where(Tag.id == tag_id)).scalar_one()


def _both_kinds(repo: Repo) -> dict:
    """两类违规各造一份并提交：演员挂在 1 个文件上；类型 › 动作 › 枪战带 2 个文件。

    Returns:
        各标签与文件的 ID（提交后对象会过期，后面只用 ID）
    """
    actor = add_facet(repo, "演员")
    genre = add_facet(repo, "类型", "category")
    action = add_tag(repo, "动作", genre)
    comedy = add_tag(repo, "喜剧", genre)
    gunfight = add_legacy_tag(repo, "枪战", action)
    first = add_file(repo, "1.mkv", (gunfight,))
    second = add_file(repo, "2.mkv", (action, gunfight))
    third = add_file(repo, "3.mkv", (comedy,))
    fourth = add_file(repo, "4.mkv")
    link_legacy(repo, fourth, actor)
    ids = {
        "actor": actor.id, "genre": genre.id, "action": action.id, "comedy": comedy.id,
        "gunfight": gunfight.id,
        "files": [first.id, second.id, third.id, fourth.id],
    }
    repo.session.commit()
    return ids


class TestFacetTidyRepo:
    """Repo.find_facet_issues 与 Repo.tidy_facet_issues。"""

    def test_clean_data_reports_nothing(self, repo: Repo):
        """没有违规数据时检查与整理都是 0，什么都不动。"""
        genre = add_facet(repo, "类型", "category")
        action = add_tag(repo, "动作", genre)
        top = add_tag(repo, "收藏")
        middle = add_tag(repo, "2024", top)
        leaf = add_tag(repo, "春", middle)
        add_file(repo, "1.mkv", (action, leaf))
        add_file(repo, "2.mkv", (top, middle))
        repo.session.commit()
        tags_before, links_before = tag_rows(repo), link_rows(repo)

        issues = repo.find_facet_issues()
        assert (issues.facet_links, issues.deep_tags, issues.deep_links) == (0, 0, 0)
        assert issues.facet_link_samples == () and issues.deep_tag_samples == ()

        result = repo.tidy_facet_issues()
        repo.session.commit()
        assert (result.facet_links_removed, result.deep_tags_merged, result.deep_links_moved) == (0, 0, 0)
        assert result.merged == ()
        assert (tag_rows(repo), link_rows(repo)) == (tags_before, links_before)

    def test_issues_counts_and_samples(self, repo: Repo):
        """两类数据的数量与示例；检查本身不写库。"""
        actor = add_facet(repo, "演员")
        genre = add_facet(repo, "类型", "category")
        action = add_tag(repo, "动作", genre)
        gunfight = add_legacy_tag(repo, "枪战", action)
        alley = add_legacy_tag(repo, "巷战", gunfight)
        first = add_file(repo, "1.mkv", (gunfight,))
        second = add_file(repo, "2.mkv", (action, gunfight))
        add_file(repo, "3.mkv", (alley,))
        link_legacy(repo, first, actor)
        link_legacy(repo, second, actor)
        repo.session.commit()
        tags_before, links_before = tag_rows(repo), link_rows(repo)

        issues = repo.find_facet_issues()
        assert issues.facet_links == 2
        assert issues.facet_link_samples == (FacetIssueSample(name="演员", count=2),)
        assert issues.deep_tags == 2 and issues.deep_links == 3
        # 不论多深，名字都写到它将并入的那个取值
        assert issues.deep_tag_samples == (
            FacetIssueSample(name="类型 › 动作 › 枪战", count=2),
            FacetIssueSample(name="类型 › 动作 › 巷战", count=1),
        )

        assert not has_pending_writes(repo.session)
        assert (tag_rows(repo), link_rows(repo)) == (tags_before, links_before)

    def test_samples_are_capped(self, repo: Repo):
        """示例最多带回 FACET_ISSUE_SAMPLES 个，按关联数降序；数量仍是全部。"""
        assert FACET_ISSUE_SAMPLES == 5
        file = add_file(repo, "1.mkv")
        other = add_file(repo, "2.mkv")
        facets = [add_facet(repo, f"维度{index}") for index in range(7)]
        value = add_tag(repo, "取值", facets[0])
        for index in range(7):
            add_legacy_tag(repo, f"子{index}", value)
        for facet in facets:
            link_legacy(repo, file, facet)
        link_legacy(repo, other, facets[6])
        repo.session.commit()

        issues = repo.find_facet_issues()
        assert issues.facet_links == 8
        assert len(issues.facet_link_samples) == 5
        assert issues.facet_link_samples[0] == FacetIssueSample(name="维度6", count=2)
        assert [sample.name for sample in issues.facet_link_samples[1:]] == ["维度0", "维度1", "维度2", "维度3"]
        assert issues.deep_tags == 7 and issues.deep_links == 0
        assert [sample.name for sample in issues.deep_tag_samples] == [
            f"维度0 › 取值 › 子{index}" for index in range(5)
        ]
        assert all(sample.count == 0 for sample in issues.deep_tag_samples)

        assert len(repo.find_facet_issues(samples=2).facet_link_samples) == 2

    def test_tidy_removes_links_on_facets(self, repo: Repo):
        """挂在维度上的关联被移除；取值、普通标签、维度本身和「未整理」的数量都不变。"""
        actor = add_facet(repo, "演员")
        star = add_tag(repo, "周星驰", actor)
        plain = add_tag(repo, "收藏")
        first = add_file(repo, "1.mkv", (star, plain))
        second = add_file(repo, "2.mkv")
        link_legacy(repo, first, actor)
        link_legacy(repo, second, actor)
        actor_id, star_id, plain_id, first_id, second_id = actor.id, star.id, plain.id, first.id, second.id
        repo.session.commit()
        # 只挂着维度、没有取值的文件现在就算未整理
        assert repo.count_missing_facets([actor_id], [WS], ["video"]) == 1

        result = repo.tidy_facet_issues()
        repo.session.commit()

        assert result.facet_links_removed == 2
        assert (result.deep_tags_merged, result.deep_links_moved, result.merged) == (0, 0, ())
        assert _linked_tags(repo, first_id) == sorted([star_id, plain_id])
        assert _linked_tags(repo, second_id) == []
        kept = repo.session.get(Tag, actor_id)
        assert kept is not None and kept.facet_kind == "person" and kept.parent_id is None
        assert repo.count_missing_facets([actor_id], [WS], ["video"]) == 1

    def test_tidy_merges_deep_tags_into_value(self, repo: Repo):
        """取值下面的子标签（含更深的）并入所属取值：关联改挂并去重，子标签删除，计数不变。"""
        genre = add_facet(repo, "类型", "category")
        action = add_tag(repo, "动作", genre)
        comedy = add_tag(repo, "喜剧", genre)
        gunfight = add_legacy_tag(repo, "枪战", action)
        alley = add_legacy_tag(repo, "巷战", gunfight)
        first = add_file(repo, "1.mkv", (gunfight,))
        second = add_file(repo, "2.mkv", (action, gunfight))
        third = add_file(repo, "3.mkv", (alley,))
        fourth = add_file(repo, "4.mkv", (comedy,))
        genre_id, action_id, comedy_id, gunfight_id, alley_id = genre.id, action.id, comedy.id, gunfight.id, alley.id
        file_ids = [first.id, second.id, third.id, fourth.id]
        repo.session.commit()
        expected = {genre_id: {action_id: 3, comedy_id: 1}}
        assert repo.facet_value_counts([genre_id], SearchQuery(root=WS)) == expected
        # 让会话里留着这两个对象：批量删除之后 session.get 必须拿不到它们
        assert repo.session.get(Tag, gunfight_id) is not None and repo.session.get(Tag, alley_id) is not None

        result = repo.tidy_facet_issues()
        repo.session.commit()

        assert result.facet_links_removed == 0
        assert result.deep_tags_merged == 2 and result.deep_links_moved == 3
        assert result.merged == ((gunfight_id, action_id), (alley_id, action_id))
        assert repo.session.get(Tag, gunfight_id) is None
        assert repo.session.get(Tag, alley_id) is None
        assert [_linked_tags(repo, file_id) for file_id in file_ids] == [
            [action_id], [action_id], [action_id], [comedy_id],
        ]
        assert link_rows(repo) == 4
        assert tag_rows(repo) == 3
        assert repo.facet_value_counts([genre_id], SearchQuery(root=WS)) == expected

    def test_tidy_ignores_scope_mismatch(self, repo: Repo):
        """子标签与取值不在同一个作用域也照样并入（merge_tags 会因此抛 ValueError）。"""
        genre = add_facet(repo, "类型", "category")
        action = add_tag(repo, "动作", genre)
        stray = Tag(name="枪战", workspace=WS, parent_id=action.id)
        repo.session.add(stray)
        repo.session.flush()
        file = add_file(repo, "1.mkv", (stray,))
        action_id, stray_id, file_id = action.id, stray.id, file.id
        repo.session.commit()
        with pytest.raises(ValueError):
            repo.merge_tags(stray_id, action_id)
        repo.session.rollback()

        result = repo.tidy_facet_issues()
        repo.session.commit()

        assert result.merged == ((stray_id, action_id),)
        assert repo.session.get(Tag, stray_id) is None
        assert _linked_tags(repo, file_id) == [action_id]

    def test_tidy_leaves_plain_trees_alone(self, repo: Repo):
        """普通标签树、直接挂文件的顶级标签、取消了维度身份的原维度都不算违规，也不会被动到。"""
        top = add_tag(repo, "收藏")
        middle = add_tag(repo, "2024", top)
        leaf = add_tag(repo, "春", middle)
        # 原来是维度，后来取消了：下面有两层，自己也挂着文件
        former = add_tag(repo, "旧分类", workspace=None)
        former_value = add_tag(repo, "动作", former)
        former_deep = add_tag(repo, "枪战", former_value)
        # facet_kind 是空串的同样不算维度
        blank = add_tag(repo, "空串", workspace=None)
        blank.facet_kind = ""
        repo.session.flush()
        add_file(repo, "1.mkv", (top, leaf, former, former_deep))
        add_file(repo, "2.mkv", (middle, former_value, blank))
        tree = {
            tag.id: None if parent is None else parent.id
            for tag, parent in (
                (top, None), (middle, top), (leaf, middle),
                (former, None), (former_value, former), (former_deep, former_value), (blank, None),
            )
        }
        repo.session.commit()
        tags_before, links_before = tag_rows(repo), link_rows(repo)

        issues = repo.find_facet_issues()
        assert (issues.facet_links, issues.deep_tags, issues.deep_links) == (0, 0, 0)

        result = repo.tidy_facet_issues()
        repo.session.commit()

        assert (result.facet_links_removed, result.deep_tags_merged, result.deep_links_moved) == (0, 0, 0)
        assert (tag_rows(repo), link_rows(repo)) == (tags_before, links_before) == (7, 7)
        assert {tag_id: _parent_of(repo, tag_id) for tag_id in tree} == tree

    def test_tidy_spans_batches(self, repo: Repo):
        """子标签多于一批、父子落在不同批次时照样删干净，不会留下被置成顶级的子标签。"""
        genre = add_facet(repo, "类型", "category")
        action = add_tag(repo, "动作", genre)
        comedy = add_tag(repo, "喜剧", genre)
        # 按 ID 升序每 2 个一批：[d1, d3] [d2, d4] [d5]，d1 › d2 这对父子分在前后两批
        d1 = add_legacy_tag(repo, "d1", action)
        d3 = add_legacy_tag(repo, "d3", action)
        d2 = add_legacy_tag(repo, "d2", d1)
        d4 = add_legacy_tag(repo, "d4", action)
        d5 = add_legacy_tag(repo, "d5", comedy)
        deep = [d1, d3, d2, d4, d5]
        assert [tag.id for tag in deep] == sorted(tag.id for tag in deep)
        files = [add_file(repo, f"{index}.mkv", (tag,)) for index, tag in enumerate(deep)]
        # 同时带着取值和两个子标签：改挂后只留一条
        shared = add_file(repo, "shared.mkv", (action, d1, d2))
        action_id, comedy_id = action.id, comedy.id
        deep_ids = [tag.id for tag in deep]
        file_ids = [file.id for file in files]
        shared_id = shared.id
        repo.session.commit()

        result = repo.tidy_facet_issues(batch_size=2)
        repo.session.commit()

        assert result.deep_tags_merged == 5 and result.deep_links_moved == 7
        assert result.merged == tuple(
            (tag_id, comedy_id if index == 4 else action_id) for index, tag_id in enumerate(deep_ids)
        )
        assert repo.session.execute(select(Tag.id).where(Tag.id.in_(deep_ids))).all() == []
        # 只剩维度和两个取值
        assert tag_rows(repo) == 3
        assert [_linked_tags(repo, file_id) for file_id in file_ids] == [
            [action_id], [action_id], [action_id], [action_id], [comedy_id],
        ]
        assert _linked_tags(repo, shared_id) == [action_id]
        assert link_rows(repo) == 6

    def test_tidy_is_idempotent(self, repo: Repo):
        """整理一次之后，检查与再次整理的结果都是 0。"""
        _both_kinds(repo)

        first = repo.tidy_facet_issues()
        repo.session.commit()
        assert (first.facet_links_removed, first.deep_tags_merged, first.deep_links_moved) == (1, 1, 2)
        tags_after, links_after = tag_rows(repo), link_rows(repo)

        issues = repo.find_facet_issues()
        assert (issues.facet_links, issues.deep_tags, issues.deep_links) == (0, 0, 0)
        assert issues.facet_link_samples == () and issues.deep_tag_samples == ()

        second = repo.tidy_facet_issues()
        repo.session.commit()
        assert (second.facet_links_removed, second.deep_tags_merged, second.deep_links_moved) == (0, 0, 0)
        assert second.merged == ()
        assert (tag_rows(repo), link_rows(repo)) == (tags_after, links_after)

    def test_tidy_does_not_commit(self, repo: Repo):
        """整理不自己提交：调用方回滚后数据原样。"""
        ids = _both_kinds(repo)
        tags_before, links_before = tag_rows(repo), link_rows(repo)

        repo.tidy_facet_issues()
        assert has_pending_writes(repo.session)
        repo.session.rollback()

        assert (tag_rows(repo), link_rows(repo)) == (tags_before, links_before)
        assert repo.session.get(Tag, ids["gunfight"]) is not None
        assert _linked_tags(repo, ids["files"][3]) == [ids["actor"]]


class TestFacetTidyApi:
    """GET /api/tags/facets/issues 与 POST /api/tags/facets/tidy。"""

    @pytest.mark.asyncio
    async def test_endpoints_check_then_tidy(self, repo: Repo):
        """先检查再整理：返回的数量对得上，媒体库的取值墙与未整理数前后相同。"""
        ids = _both_kinds(repo)

        issues = await routes.get_facet_issues(repo=repo)
        assert isinstance(issues, FacetIssuesDTO)
        assert (issues.facet_links, issues.deep_tags, issues.deep_links) == (1, 1, 2)
        assert [(sample.name, sample.count) for sample in issues.facet_link_samples] == [("演员", 1)]
        assert [(sample.name, sample.count) for sample in issues.deep_tag_samples] == [("类型 › 动作 › 枪战", 2)]

        library = await library_api.create_library(
            MediaLibraryCreateDTO(name="电影", roots=[WS], facet_ids=[ids["genre"]]), repo=repo
        )
        # 先取一遍，让计数进缓存：整理之后必须重新计算
        wall = await library_api.get_facet_wall(library.id, facet_id=ids["genre"], repo=repo)
        counts = {value.tag_id: value.count for value in wall.values}
        assert counts == {ids["action"]: 2, ids["comedy"]: 1}
        summary = await library_api.get_library_summary(library.id, LibrarySummaryRequestDTO(), repo=repo)
        # 只带着子标签的文件算有取值；什么取值都没有的那个文件是未整理
        assert (summary.total, summary.unsorted) == (4, 1)

        result = await routes.tidy_facets(repo=repo)
        assert isinstance(result, FacetTidyResultDTO)
        assert (result.facet_links_removed, result.deep_tags_merged, result.deep_links_moved) == (1, 1, 2)
        assert result.merged == [[ids["gunfight"], ids["action"]]]
        assert not has_pending_writes(repo.session)

        wall = await library_api.get_facet_wall(library.id, facet_id=ids["genre"], repo=repo)
        assert {value.tag_id: value.count for value in wall.values} == counts
        after = await library_api.get_library_summary(library.id, LibrarySummaryRequestDTO(), repo=repo)
        assert (after.total, after.unsorted, after.facets) == (summary.total, summary.unsorted, summary.facets)

        issues = await routes.get_facet_issues(repo=repo)
        assert (issues.facet_links, issues.deep_tags, issues.deep_links) == (0, 0, 0)
        assert issues.facet_link_samples == [] and issues.deep_tag_samples == []

        again = await routes.tidy_facets(repo=repo)
        assert (again.facet_links_removed, again.deep_tags_merged, again.deep_links_moved) == (0, 0, 0)
        assert again.merged == []

    @pytest.mark.asyncio
    async def test_tidy_endpoint_rolls_back_on_failure(self, repo: Repo, monkeypatch: pytest.MonkeyPatch):
        """提交失败时整体回滚，两类数据都原样留着。"""
        ids = _both_kinds(repo)
        tags_before, links_before = tag_rows(repo), link_rows(repo)

        def raiser():
            """代替 commit：模拟提交失败。"""
            raise RuntimeError("commit failed")

        monkeypatch.setattr(repo.session, "commit", raiser)
        with pytest.raises(RuntimeError):
            await routes.tidy_facets(repo=repo)

        repo.session.expire_all()
        assert not has_pending_writes(repo.session)
        assert repo.session.get(Tag, ids["gunfight"]) is not None
        assert _parent_of(repo, ids["gunfight"]) == ids["action"]
        assert _linked_tags(repo, ids["files"][3]) == [ids["actor"]]
        assert _linked_tags(repo, ids["files"][0]) == [ids["gunfight"]]
        assert (tag_rows(repo), link_rows(repo)) == (tags_before, links_before)

    def test_fixed_paths_are_not_shadowed(self, repo: Repo):
        """两段固定路径不会被 /tags/{tag_id} 一类带参数的路由抢先匹配；经 HTTP 实际走一遍。"""
        ids = _both_kinds(repo)
        app = FastAPI()
        app.include_router(api_router)

        with TestClient(app) as client:
            checked = client.get("/api/tags/facets/issues")
            assert checked.status_code == 200
            assert checked.json() == {
                "facet_links": 1,
                "deep_tags": 1,
                "deep_links": 2,
                "facet_link_samples": [{"name": "演员", "count": 1}],
                "deep_tag_samples": [{"name": "类型 › 动作 › 枪战", "count": 2}],
            }

            # 检查是只读的，只接受 GET；整理只接受 POST
            assert client.post("/api/tags/facets/issues").status_code == 405
            assert client.get("/api/tags/facets/tidy").status_code == 405

            tidied = client.post("/api/tags/facets/tidy")
            assert tidied.status_code == 200
            assert tidied.json() == {
                "facet_links_removed": 1,
                "deep_tags_merged": 1,
                "deep_links_moved": 2,
                "merged": [[ids["gunfight"], ids["action"]]],
            }

            assert client.get("/api/tags/facets/issues").json()["deep_tags"] == 0
            assert client.post("/api/tags/facets/tidy").json()["merged"] == []

        # 请求用的是另一条连接，这里换一个事务再看
        repo.session.rollback()
        assert repo.session.get(Tag, ids["gunfight"]) is None
        assert _linked_tags(repo, ids["files"][3]) == []
        assert _linked_tags(repo, ids["files"][0]) == [ids["action"]]
