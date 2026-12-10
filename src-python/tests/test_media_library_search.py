"""媒体库的搜索条件测试：标签分组、未整理、片名与年份排序（TEST-007 至 TEST-009）。"""

from __future__ import annotations

import pytest

from app.api import media as media_api
from app.api import routes
from app.api.models import SearchQueryDTO
from app.core.search import SearchQuery
from app.db import Repo
from app.db.sorting import file_order
from tests.media_library_helpers import WS, add_facet, add_file, add_legacy_tag, add_tag, link_legacy


def _ids(repo: Repo, query: SearchQuery) -> list[int]:
    """按查询取回全部文件 id（保持排序）。"""
    return [item.file_id for item in repo.search_with_offset(query, offset=0, limit=1000).items]


def _names(repo: Repo, query: SearchQuery) -> list[str]:
    """按查询取回全部文件名（保持排序）。"""
    return [item.name for item in repo.search_with_offset(query, offset=0, limit=1000).items]


# ---------- TEST-007：tag_groups ----------


class TestTagGroups:
    """组与组之间是「且」，一组内部是「或」。"""

    def test_groups_are_anded(self, repo: Repo):
        """两组时只返回同时命中两组的文件。"""
        a, b, c = add_tag(repo, "a"), add_tag(repo, "b"), add_tag(repo, "c")
        both = add_file(repo, "both.mkv", (a, b))
        add_file(repo, "only_a.mkv", (a,))
        add_file(repo, "only_b.mkv", (b,))
        add_file(repo, "only_c.mkv", (c,))
        add_file(repo, "none.mkv")
        repo.session.commit()

        query = SearchQuery(tag_groups=((a.id,), (b.id,)))
        assert _ids(repo, query) == [both.id]
        assert repo.count_search(query) == 1

    def test_tags_inside_a_group_are_ored(self, repo: Repo):
        """一组内含多个标签时命中任意一个即可，同一文件不重复出现。"""
        a, b, c = add_tag(repo, "a"), add_tag(repo, "b"), add_tag(repo, "c")
        both = add_file(repo, "1.mkv", (a, b))
        only_a = add_file(repo, "2.mkv", (a,))
        only_c = add_file(repo, "3.mkv", (c,))
        add_file(repo, "4.mkv", (b,))
        repo.session.commit()

        query = SearchQuery(tag_groups=((a.id, c.id),))
        assert _ids(repo, query) == [both.id, only_a.id, only_c.id]
        assert repo.count_search(query) == 3

        crossed = SearchQuery(tag_groups=((a.id, c.id), (b.id,)))
        assert _ids(repo, crossed) == [both.id]

    def test_empty_group_matches_nothing(self, repo: Repo):
        """出现空组时整条查询没有结果。"""
        a = add_tag(repo, "a")
        add_file(repo, "1.mkv", (a,))
        repo.session.commit()

        query = SearchQuery(tag_groups=((a.id,), ()))
        assert _ids(repo, query) == []
        assert repo.count_search(query) == 0

    def test_combined_with_root_types_text(self, repo: Repo):
        """与范围目录、文件类型、搜索词组合。"""
        a = add_tag(repo, "a")
        hit = add_file(repo, "movies/holiday.mkv", (a,))
        add_file(repo, "movies/holiday.jpg", (a,), type_="image")
        add_file(repo, "movies/weekday.mkv", (a,))
        add_file(repo, "other/holiday.mkv", (a,))
        add_file(repo, "movies/holiday2.mkv")
        add_file(repo, "holiday.mkv", (a,), root="D:/elsewhere")
        repo.session.commit()

        query = SearchQuery(
            root=f"{WS}/movies", types=("video",), text="holiday", tag_groups=((a.id,),)
        )
        assert _ids(repo, query) == [hit.id]
        assert repo.count_search(query) == 1

    def test_combined_with_plain_tag_filter(self, repo: Repo):
        """与原有的 tags 过滤同时使用时互不干扰。"""
        a, b, c = add_tag(repo, "a"), add_tag(repo, "b"), add_tag(repo, "c")
        hit = add_file(repo, "1.mkv", (a, b))
        add_file(repo, "2.mkv", (a,))
        add_file(repo, "3.mkv", (b,))
        also = add_file(repo, "4.mkv", (a, b, c))
        repo.session.commit()

        any_tag = SearchQuery(tags=(a.id, c.id), tag_groups=((b.id,),))
        assert _ids(repo, any_tag) == [hit.id, also.id]
        assert repo.count_search(any_tag) == 2

        all_tags = SearchQuery(tags=(a.id, c.id), match_all_tags=True, tag_groups=((b.id,),))
        assert _ids(repo, all_tags) == [also.id]
        assert repo.count_search(all_tags) == 1

    def test_count_matches_paged_total(self, repo: Repo):
        """count_search 的结果与分页取回的总数一致。"""
        a, b = add_tag(repo, "a"), add_tag(repo, "b")
        for index in range(25):
            add_file(repo, f"{index}.mkv", (a, b) if index % 2 else (a,))
        repo.session.commit()

        query = SearchQuery(tag_groups=((a.id,), (b.id,)), sort_by="name")
        total = repo.count_search(query)
        fetched: list[int] = []
        offset = 0
        while True:
            page = repo.search_with_offset(query, offset=offset, limit=5).items
            if not page:
                break
            fetched.extend(item.file_id for item in page)
            offset += 5
        assert total == 12
        assert len(fetched) == total and len(set(fetched)) == total

    def test_search_cache_distinguishes_groups(self, repo: Repo):
        """带缓存的 search 不会把条件不同的查询当成同一个。"""
        a, b = add_tag(repo, "a"), add_tag(repo, "b")
        in_a = add_file(repo, "1.mkv", (a,))
        in_b = add_file(repo, "2.mkv", (b,))
        repo.session.commit()

        assert [row.file_id for row in repo.search(SearchQuery(tag_groups=((a.id,),)))] == [in_a.id]
        assert [row.file_id for row in repo.search(SearchQuery(tag_groups=((b.id,),)))] == [in_b.id]

    def test_search_endpoint_accepts_groups(self, repo: Repo):
        """文件搜索接口把 tag_groups 透传给查询，空列表等于没有条件。"""
        a, b = add_tag(repo, "a"), add_tag(repo, "b")
        both = add_file(repo, "1.mkv", (a, b))
        add_file(repo, "2.mkv", (a,))
        repo.session.commit()

        result = routes._build_search_result(SearchQueryDTO(tag_groups=[[a.id], [b.id]]), repo)
        assert [file.id for file in result.files] == [both.id]
        assert result.total == 1 and result.has_more is False

        everything = routes._build_search_result(SearchQueryDTO(tag_groups=[]), repo)
        assert everything.total == 2


# ---------- TEST-008：missing_facets ----------


class TestMissingFacets:
    """未整理：至少有一个维度下没有任何取值。"""

    def test_returns_files_lacking_any_facet(self, repo: Repo):
        """缺任一维度的返回；全都有的不返回。"""
        director = add_facet(repo, "导演")
        actor = add_facet(repo, "演员")
        wong = add_tag(repo, "王家卫", director)
        early = add_legacy_tag(repo, "早期", wong)  # 历史数据：取值下面的子标签
        tony = add_tag(repo, "梁朝伟", actor)

        add_file(repo, "complete.mkv", (wong, tony))
        no_actor = add_file(repo, "no_actor.mkv", (wong,))
        add_file(repo, "via_descendant.mkv", (early, tony))
        # 历史数据：维度本身直接挂在文件上（现在已不允许新加）
        root_only = add_file(repo, "facet_root_only.mkv", (tony,))
        link_legacy(repo, root_only, director)
        untagged = add_file(repo, "untagged.mkv")
        repo.session.commit()

        query = SearchQuery(root=WS, types=("video",), missing_facets=(director.id, actor.id), sort_by="name")
        assert set(_ids(repo, query)) == {no_actor.id, root_only.id, untagged.id}
        assert repo.count_search(query) == 3

    def test_descendant_counts_as_covered_and_root_does_not(self, repo: Repo):
        """历史数据里只带取值的后代标签算已覆盖；只带维度根标签本身算未覆盖。"""
        genre = add_facet(repo, "类型", "category")
        action = add_tag(repo, "动作", genre)
        gunfight = add_legacy_tag(repo, "枪战", action)
        deep = add_legacy_tag(repo, "双枪", gunfight)

        add_file(repo, "value.mkv", (action,))
        add_file(repo, "child.mkv", (gunfight,))
        add_file(repo, "grandchild.mkv", (deep,))
        root_only = add_file(repo, "root.mkv")
        link_legacy(repo, root_only, genre)
        repo.session.commit()

        assert _ids(repo, SearchQuery(missing_facets=(genre.id,))) == [root_only.id]

    def test_respects_root_and_types(self, repo: Repo):
        """范围目录之外、类型不收录的文件不算在未整理里。"""
        genre = add_facet(repo, "类型", "category")
        add_tag(repo, "动作", genre)
        inside = add_file(repo, "movies/a.mkv")
        add_file(repo, "movies/a.jpg", type_="image")
        add_file(repo, "other/b.mkv")
        repo.session.commit()

        query = SearchQuery(root=f"{WS}/movies", types=("video",), missing_facets=(genre.id,))
        assert _ids(repo, query) == [inside.id]
        assert repo.count_missing_facets([genre.id], [f"{WS}/movies"], ("video",)) == 1
        # 范围是多个目录时取并集；没有范围目录时什么都不算
        assert repo.count_missing_facets([genre.id], [f"{WS}/movies", f"{WS}/other"], ("video",)) == 2
        assert repo.count_missing_facets([genre.id], [], ("video",)) == 0

    def test_no_facets_means_nothing_is_missing(self, repo: Repo):
        """没有维度时未整理数为 0；重复的维度 id 不影响结果。"""
        genre = add_facet(repo, "类型", "category")
        action = add_tag(repo, "动作", genre)
        add_file(repo, "a.mkv", (action,))
        lacking = add_file(repo, "b.mkv")
        repo.session.commit()

        assert repo.count_missing_facets([], [WS], ("video",)) == 0
        assert _ids(repo, SearchQuery(missing_facets=(genre.id, genre.id))) == [lacking.id]

    def test_combined_with_groups(self, repo: Repo):
        """未整理条件可以再叠加标签分组。"""
        director = add_facet(repo, "导演")
        actor = add_facet(repo, "演员")
        wong = add_tag(repo, "王家卫", director)
        ang = add_tag(repo, "李安", director)
        hit = add_file(repo, "1.mkv", (wong,))
        add_file(repo, "2.mkv", (ang,))
        add_file(repo, "3.mkv")
        repo.session.commit()

        query = SearchQuery(missing_facets=(director.id, actor.id), tag_groups=((wong.id,),))
        assert _ids(repo, query) == [hit.id]


# ---------- TEST-009：片名、年份排序与片名搜索 ----------


class TestMediaSorting:
    """title 与 year 两个排序键，以及 include_title。"""

    def _library(self, repo: Repo) -> dict[str, int]:
        """造一批带或不带媒体信息的文件，返回 {文件名: id}。"""
        files = {
            name: add_file(repo, name).id
            for name in ("zeta.mkv", "10.mkv", "2.mkv", "alpha.mkv", "mid.mkv")
        }
        repo.set_media_meta(files["zeta.mkv"], {"title": "阿飞正传", "year": 1990})
        repo.set_media_meta(files["alpha.mkv"], {"title": "Zulu", "year": 1964})
        repo.set_media_meta(files["mid.mkv"], {"title": "Beta", "year": 1990})
        repo.set_media_meta(files["10.mkv"], {"year": 2001})
        repo.session.commit()
        return files

    def test_sort_by_title_uses_title_then_name(self, repo: Repo):
        """有片名按片名、没有按文件名，一起做自然排序。"""
        self._library(repo)
        ascending = _names(repo, SearchQuery(sort_by="title"))
        # 自然序：数字段按数值比较（2 在 10 前面）；片名「Beta」「Zulu」「阿飞正传」
        # 分别顶替 mid.mkv、alpha.mkv、zeta.mkv 参与比较
        assert ascending == ["2.mkv", "10.mkv", "mid.mkv", "alpha.mkv", "zeta.mkv"]
        assert _names(repo, SearchQuery(sort_by="title", sort_desc=True)) == ascending[::-1]

    def test_sort_by_year_puts_missing_last(self, repo: Repo):
        """没有年份的排在最后；同年按片名排。"""
        self._library(repo)
        assert _names(repo, SearchQuery(sort_by="year")) == [
            "alpha.mkv",  # 1964
            "mid.mkv",    # 1990，片名 Beta
            "zeta.mkv",   # 1990，片名 阿飞正传
            "10.mkv",     # 2001
            "2.mkv",      # 没有年份
        ]
        assert _names(repo, SearchQuery(sort_by="year", sort_desc=True)) == [
            "10.mkv",
            "mid.mkv",
            "zeta.mkv",
            "alpha.mkv",
            "2.mkv",      # 降序时没有年份的仍在最后
        ]

    def test_media_sort_keeps_count_consistent(self, repo: Repo):
        """按片名或年份排序不改变结果集。"""
        files = self._library(repo)
        for key in ("title", "year"):
            query = SearchQuery(sort_by=key)
            assert repo.count_search(query) == len(files)
            assert sorted(_ids(repo, query)) == sorted(files.values())

    def test_include_title_searches_title(self, repo: Repo):
        """include_title 时用片名里的词能搜到文件名不含该词的文件。"""
        files = self._library(repo)
        assert _ids(repo, SearchQuery(text="阿飞")) == []
        with_title = SearchQuery(text="阿飞", include_title=True)
        assert _ids(repo, with_title) == [files["zeta.mkv"]]
        assert repo.count_search(with_title) == 1
        # 文件名照常能搜到，通配符仍按字面处理
        assert _ids(repo, SearchQuery(text="alpha", include_title=True)) == [files["alpha.mkv"]]
        assert _ids(repo, SearchQuery(text="%", include_title=True)) == []

    def test_file_order_without_media_falls_back_to_name(self):
        """不连接 media_meta 的查询里，title 与 year 退化为按名称排序。"""
        by_name = [str(clause) for clause in file_order("name")]
        for key in ("title", "year"):
            fallback = [str(clause) for clause in file_order(key)]
            assert fallback == by_name
            assert all("media_meta" not in clause for clause in fallback)
        assert any("media_meta" in str(clause) for clause in file_order("title", with_media=True))
        assert any("media_meta" in str(clause) for clause in file_order("year", with_media=True))

    def test_search_endpoint_returns_media_meta_on_request(self, repo: Repo):
        """with_media_meta 为真时结果带片名与年份，否则不带。"""
        files = self._library(repo)
        plain = routes._build_search_result(SearchQueryDTO(sort_by="title"), repo)
        assert all(file.title is None and file.year is None for file in plain.files)

        rich = routes._build_search_result(
            SearchQueryDTO(sort_by="year", with_media_meta=True, include_title=True), repo
        )
        by_id = {file.id: file for file in rich.files}
        assert [file.name for file in rich.files][:2] == ["alpha.mkv", "mid.mkv"]
        assert by_id[files["zeta.mkv"]].title == "阿飞正传"
        assert by_id[files["zeta.mkv"]].year == 1990
        assert by_id[files["10.mkv"]].title is None and by_id[files["10.mkv"]].year == 2001
        assert by_id[files["2.mkv"]].title is None and by_id[files["2.mkv"]].year is None


@pytest.mark.asyncio
async def test_media_coverage_accepts_library_scope(repo: Repo):
    """时长覆盖率接口复用搜索条件：带媒体库字段的范围不报错并且生效。"""
    a = add_tag(repo, "a")
    add_file(repo, "1.mkv", (a,))
    add_file(repo, "2.mkv")
    add_file(repo, "3.jpg", (a,), type_="image")
    repo.session.commit()

    scope = media_api.MediaScope(
        root=WS, tag_groups=[[a.id]], missing_facets=[], include_title=True, with_media_meta=True,
        sort_by="title",
    )
    assert (await media_api.coverage(scope, repo=repo))["total"] == 1
    assert (await media_api.coverage(media_api.MediaScope(root=WS), repo=repo))["total"] == 2
