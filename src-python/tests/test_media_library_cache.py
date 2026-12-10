"""媒体库计数缓存与失效测试（RISK-003）。

搜索总数、分面计数、未整理数、封面拼图与当页文件 ID 按「条件 + 数据版本号」缓存在
QueryCache 里；
数据库连接上的任何写入都让版本号加一，之前的结果不再命中。测试里绕过应用的连接
直接改库（版本号不变），借此看出结果是不是取自缓存。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import text

from app.api import library as library_api
from app.api.models import LibraryFacetCountsRequestDTO, MediaLibraryCreateDTO
from app.core.query_cache import data_generation, get_query_cache
from app.core.search import SearchQuery
from app.db import Repo
from app.db import repo as repo_module
from app.db.session import _natural_collation, get_session, has_pending_writes
from tests.media_library_helpers import WS, add_facet, add_file, add_legacy_tag, add_tag

MOVIES = f"{WS}/movies"


def _base(**extra) -> SearchQuery:
    """媒体库的基础范围：movies 目录下的视频。"""
    return SearchQuery(root=MOVIES, types=("video",), **extra)


def _sneak_link(db_path: Path, file_id: int, tag_id: int) -> None:
    """绕过应用的连接直接写一条关联：数据版本号不变，缓存里的旧结果仍会命中。

    Args:
        db_path: 测试数据库文件
        file_id: 文件 ID
        tag_id: 标签 ID
    """
    connection = sqlite3.connect(db_path)
    connection.create_collation("NATURAL", _natural_collation)
    try:
        connection.execute("INSERT INTO file_tags (file_id, tag_id) VALUES (?, ?)", (file_id, tag_id))
        connection.commit()
    finally:
        connection.close()


class TestCountCache:
    """计数类结果在两次写入之间复用，写入之后重新计算。"""

    def test_counts_are_reused_until_a_write(self, repo: Repo, tmp_db: Path):
        """同一条件的计数取自缓存；经应用写入并提交后重新计算。"""
        genre = add_facet(repo, "类型", "category")
        action = add_tag(repo, "动作", genre)
        comedy = add_tag(repo, "喜剧", genre)
        first = add_file(repo, "movies/1.mkv", (action,))
        second = add_file(repo, "movies/2.mkv")
        repo.session.commit()

        comedies = _base(tag_groups=((comedy.id,),))
        assert repo.facet_value_counts([genre.id], _base()) == {genre.id: {action.id: 1}}
        assert repo.count_search(comedies) == 0

        _sneak_link(tmp_db, second.id, comedy.id)
        # 版本号没变：两份结果都取自缓存，看不到绕过应用写入的关联
        assert repo.facet_value_counts([genre.id], _base()) == {genre.id: {action.id: 1}}
        assert repo.count_search(comedies) == 0

        # 经应用写入并提交：版本号加一，重新计算，两条新关联都看得到
        generation = data_generation()
        repo.attach_tags_to_files([first.id], [comedy.id])
        repo.session.commit()
        assert data_generation() > generation
        assert repo.facet_value_counts([genre.id], _base()) == {genre.id: {action.id: 1, comedy.id: 2}}
        assert repo.count_search(comedies) == 2

    def test_conditions_are_cached_apart(self, repo: Repo):
        """条件不同（交叉条件、类型、排序以外的任何字段）的结果各存各的。"""
        genre = add_facet(repo, "类型", "category")
        action = add_tag(repo, "动作", genre)
        comedy = add_tag(repo, "喜剧", genre)
        add_file(repo, "movies/1.mkv", (action, comedy))
        add_file(repo, "movies/2.mkv", (action,))
        add_file(repo, "movies/3.jpg", (comedy,), type_="image")
        repo.session.commit()

        assert repo.facet_value_counts([genre.id], _base()) == {genre.id: {action.id: 2, comedy.id: 1}}
        assert repo.facet_value_counts([genre.id], _base(tag_groups=((comedy.id,),))) == {
            genre.id: {action.id: 1, comedy.id: 1}
        }
        everything = SearchQuery(root=MOVIES, types=("video", "image"))
        assert repo.facet_value_counts([genre.id], everything) == {genre.id: {action.id: 2, comedy.id: 2}}
        # 排序不影响计数，按片名排序的同一条件复用同一份结果
        assert repo.count_search(_base(sort_by="title")) == repo.count_search(_base()) == 2

    def test_unsorted_count_follows_writes(self, repo: Repo, tmp_db: Path):
        """未整理数同样缓存，给文件补上取值并提交后重新计算。"""
        director = add_facet(repo, "导演")
        wong = add_tag(repo, "王家卫", director)
        tagged = add_file(repo, "movies/1.mkv", (wong,))
        bare = add_file(repo, "movies/2.mkv")
        repo.session.commit()

        assert repo.count_missing_facets([director.id], [MOVIES], ("video",)) == 1
        _sneak_link(tmp_db, bare.id, wong.id)
        assert repo.count_missing_facets([director.id], [MOVIES], ("video",)) == 1

        repo.detach_tag_from_files([tagged.id], wong.id)
        repo.session.commit()
        assert repo.count_missing_facets([director.id], [MOVIES], ("video",)) == 1
        assert repo.facet_value_counts([director.id], _base()) == {director.id: {wong.id: 1}}

    def test_unsorted_by_facet_matches_and_follows_writes(self, repo: Repo, tmp_db: Path):
        """分维度的未整理数与逐个维度统计的口径一致，同样缓存、写入提交后重新计算。"""
        genre = add_facet(repo, "类型", "category")
        director = add_facet(repo, "导演")
        action = add_tag(repo, "动作", genre)
        # 历史数据：取值下面还挂着子标签，按后代算有类型
        gunfight = add_legacy_tag(repo, "枪战", action)
        wong = add_tag(repo, "王家卫", director)
        add_file(repo, "movies/1.mkv", (action, wong))
        add_file(repo, "movies/2.mkv", (gunfight,))
        bare = add_file(repo, "movies/3.mkv")
        add_file(repo, "movies/4.jpg", type_="image")
        add_file(repo, "other/5.mkv")
        repo.session.commit()

        facets = [genre.id, director.id]
        total, counts = repo.count_missing_by_facet(facets, [MOVIES], ("video",))
        assert (total, counts) == (2, {genre.id: 1, director.id: 2})
        # 与旧方法口径一致：总数等于「至少缺一个」，分维度等于逐个维度统计
        assert total == repo.count_missing_facets(facets, [MOVIES], ("video",))
        assert counts == {
            facet_id: repo.count_missing_facets([facet_id], [MOVIES], ("video",)) for facet_id in facets
        }
        # 重复的维度只算一次，顺序按首次出现
        assert repo.count_missing_by_facet([director.id, genre.id, director.id], [MOVIES], ("video",)) == (
            2, {director.id: 2, genre.id: 1}
        )

        # 版本号没变：取自缓存，看不到绕过应用写入的关联
        _sneak_link(tmp_db, bare.id, action.id)
        assert repo.count_missing_by_facet(facets, [MOVIES], ("video",)) == (2, {genre.id: 1, director.id: 2})

        # 经应用写入并提交后重新计算，绕过应用写入的那条也算上
        repo.attach_tags_to_files([bare.id], [wong.id])
        repo.session.commit()
        assert repo.count_missing_by_facet(facets, [MOVIES], ("video",)) == (1, {genre.id: 0, director.id: 1})

    def test_unsorted_by_facet_edge_cases(self, repo: Repo):
        """没有维度时返回 (0, {})；范围为空时每个维度都是 0；返回的字典改动不影响缓存。"""
        genre = add_facet(repo, "类型", "category")
        add_file(repo, "movies/1.mkv")
        repo.session.commit()

        assert repo.count_missing_by_facet([], [MOVIES], ("video",)) == (0, {})
        assert repo.count_missing_by_facet([genre.id], [], ("video",)) == (0, {genre.id: 0})

        _, counts = repo.count_missing_by_facet([genre.id], [MOVIES], ("video",))
        assert counts == {genre.id: 1}
        counts[genre.id] = 99
        assert repo.count_missing_by_facet([genre.id], [MOVIES], ("video",)) == (1, {genre.id: 1})

    def test_covers_follow_writes(self, repo: Repo, tmp_db: Path):
        """封面拼图同样缓存，写入之后重新挑。"""
        genre = add_facet(repo, "类型", "category")
        action = add_tag(repo, "动作", genre)
        early = add_file(repo, "movies/a.mkv")
        late = add_file(repo, "movies/b.mkv", (action,))
        repo.session.commit()

        assert repo.facet_value_covers(genre.id, _base()) == {action.id: [late.id]}
        _sneak_link(tmp_db, early.id, action.id)
        assert repo.facet_value_covers(genre.id, _base()) == {action.id: [late.id]}

        third = add_file(repo, "movies/c.mkv", (action,))
        repo.session.commit()
        assert repo.facet_value_covers(genre.id, _base()) == {action.id: [early.id, late.id, third.id]}
        assert repo.facet_value_covers(genre.id, _base(), per_value=1) == {action.id: [early.id]}

    def test_returned_results_are_copies(self, repo: Repo):
        """调用方改动返回的字典与列表，不影响缓存里的结果。"""
        genre = add_facet(repo, "类型", "category")
        action = add_tag(repo, "动作", genre)
        file = add_file(repo, "movies/1.mkv", (action,))
        repo.session.commit()

        counts = repo.facet_value_counts([genre.id], _base())
        counts[genre.id][action.id] = 99
        covers = repo.facet_value_covers(genre.id, _base())
        covers[action.id].append(-1)
        page = repo.search_page_files(_base(), 0, 10)
        page.clear()

        assert repo.facet_value_counts([genre.id], _base()) == {genre.id: {action.id: 1}}
        assert repo.facet_value_covers(genre.id, _base()) == {action.id: [file.id]}
        assert repo.search_page_files(_base(), 0, 10) == [file]

    async def test_facet_counts_endpoint_shares_the_cache(self, repo: Repo, tmp_db: Path):
        """分面计数接口的结果同样取自计数缓存，经应用写入并提交后重新计算。"""
        genre = add_facet(repo, "类型", "category")
        director = add_facet(repo, "导演")
        action = add_tag(repo, "动作", genre)
        wong = add_tag(repo, "王家卫", director)
        ang = add_tag(repo, "李安", director)
        add_file(repo, "movies/1.mkv", (action, wong))
        second = add_file(repo, "movies/2.mkv", (ang,))
        third = add_file(repo, "movies/3.mkv", (action,))
        repo.session.commit()
        library = await library_api.create_library(
            MediaLibraryCreateDTO(name="电影", roots=[MOVIES], facet_ids=[genre.id, director.id]),
            repo=repo,
        )
        payload = LibraryFacetCountsRequestDTO(
            scopes=[{"facet_ids": [director.id], "tag_groups": [[action.id]]}]
        )

        async def counts() -> dict:
            """调一次接口，返回 facets。"""
            return (await library_api.get_library_facet_counts(library.id, payload, repo=repo)).facets

        assert await counts() == {director.id: {wong.id: 1}}
        # 版本号没变：取自缓存，看不到绕过应用写入的关联
        _sneak_link(tmp_db, second.id, action.id)
        assert await counts() == {director.id: {wong.id: 1}}

        # 经应用写入并提交后重新计算，绕过应用写入的那条也算上
        repo.attach_tags_to_files([third.id], [ang.id])
        repo.session.commit()
        assert await counts() == {director.id: {wong.id: 1, ang.id: 2}}


class TestPageCache:
    """当页文件 ID 在两次写入之间复用，写入之后重新计算。"""

    def test_pages_are_reused_until_a_write(self, repo: Repo, tmp_db: Path):
        """同一页的 ID 取自缓存，文件行照样按主键取回；经应用写入并提交后重新取页。"""
        genre = add_facet(repo, "类型", "category")
        action = add_tag(repo, "动作", genre)
        first = add_file(repo, "movies/1.mkv", (action,))
        second = add_file(repo, "movies/2.mkv")
        repo.session.commit()

        actions = _base(tag_groups=((action.id,),), sort_by="title")
        assert [f.name for f in repo.search_page_files(actions, 0, 10)] == ["1.mkv"]

        _sneak_link(tmp_db, second.id, action.id)
        # 版本号没变：当页 ID 取自缓存，看不到绕过应用写入的关联
        assert [f.name for f in repo.search_page_files(actions, 0, 10)] == ["1.mkv"]

        # 经应用写入并提交：重新筛选、排序，两个新成员都在
        third = add_file(repo, "movies/0.mkv", (action,))
        repo.session.commit()
        assert [f.id for f in repo.search_page_files(actions, 0, 10)] == [third.id, first.id, second.id]

    def test_pages_are_keyed_by_sort_and_range(self, repo: Repo):
        """排序方向、偏移、条数不同的页各存各的。"""
        ids = {number: add_file(repo, f"movies/{number}.mkv").id for number in (3, 1, 10, 2)}
        repo.session.commit()

        by_name = _base(sort_by="name")
        ascending = [ids[number] for number in (1, 2, 3, 10)]
        assert [f.id for f in repo.search_page_files(by_name, 0, 10)] == ascending
        assert [f.id for f in repo.search_page_files(_base(sort_by="name", sort_desc=True), 0, 10)] == ascending[::-1]
        assert [f.id for f in repo.search_page_files(by_name, 1, 2)] == ascending[1:3]
        assert [f.id for f in repo.search_page_files(by_name, 0, 2)] == ascending[:2]
        assert [f.id for f in repo.search_page_files(by_name, 0, 10)] == ascending

    def test_large_pages_are_not_cached(self, repo: Repo, tmp_db: Path):
        """每页条数超过上限的请求每次都直接查询。"""
        genre = add_facet(repo, "类型", "category")
        action = add_tag(repo, "动作", genre)
        first = add_file(repo, "movies/1.mkv", (action,))
        second = add_file(repo, "movies/2.mkv")
        repo.session.commit()

        actions = _base(tag_groups=((action.id,),))
        big = repo_module.PAGE_CACHE_MAX_LIMIT + 1
        assert [f.id for f in repo.search_page_files(actions, 0, big)] == [first.id]
        _sneak_link(tmp_db, second.id, action.id)
        assert [f.id for f in repo.search_page_files(actions, 0, big)] == [first.id, second.id]


class TestWriteTracking:
    """数据版本号覆盖各种写法的写入。"""

    def test_with_prefixed_write_invalidates(self, repo: Repo):
        """以 WITH 开头的 DELETE 不以写语句关键字开头，靠连接上的改动行数识别。"""
        genre = add_facet(repo, "类型", "category")
        action = add_tag(repo, "动作", genre)
        add_file(repo, "movies/1.mkv", (action,))
        repo.session.commit()
        assert repo.facet_value_counts([genre.id], _base()) == {genre.id: {action.id: 1}}

        generation = data_generation()
        repo.session.execute(
            text("WITH doomed(id) AS (SELECT :tag) DELETE FROM file_tags WHERE tag_id IN (SELECT id FROM doomed)"),
            {"tag": action.id},
        )
        repo.session.commit()
        assert data_generation() > generation
        assert repo.facet_value_counts([genre.id], _base()) == {genre.id: {}}

    def test_reads_do_not_invalidate(self, repo: Repo):
        """只读查询（含递归 CTE）不改变版本号，缓存一直有效。"""
        genre = add_facet(repo, "类型", "category")
        action = add_tag(repo, "动作", genre)
        # 历史数据里取值下面的子标签：让分面计数走递归 CTE 那条路
        add_legacy_tag(repo, "枪战", action)
        add_file(repo, "movies/1.mkv", (action,))
        repo.session.commit()
        genre_id = genre.id
        # 关闭会话，连接归还连接池：之后的读取从干净的连接开始
        repo.session.close()

        generation = data_generation()
        repo.facet_value_counts([genre_id], _base())
        repo.facet_value_covers(genre_id, _base())
        repo.count_missing_facets([genre_id], [MOVIES], ("video",))
        repo.search_page_files(_base(sort_by="title"), 0, 10)
        repo.session.close()
        assert data_generation() == generation

    def test_uncommitted_writes_bypass_cache(self, repo: Repo):
        """有未提交写入的会话看得到自己的改动，结果也不会存进缓存给别的会话。"""
        genre = add_facet(repo, "类型", "category")
        action = add_tag(repo, "动作", genre)
        comedy = add_tag(repo, "喜剧", genre)
        file = add_file(repo, "movies/1.mkv", (action,))
        repo.session.commit()
        assert repo.facet_value_counts([genre.id], _base()) == {genre.id: {action.id: 1}}

        repo.attach_tags_to_files([file.id], [comedy.id])
        repo.session.flush()
        assert has_pending_writes(repo.session)
        assert repo.facet_value_counts([genre.id], _base()) == {genre.id: {action.id: 1, comedy.id: 1}}

        other = Repo(get_session())
        try:
            # 别的会话看不到未提交的关联，也不会取到上面那份结果
            assert not has_pending_writes(other.session)
            assert other.facet_value_counts([genre.id], _base()) == {genre.id: {action.id: 1}}
        finally:
            other.session.close()

        repo.session.rollback()
        assert not has_pending_writes(repo.session)
        assert repo.facet_value_counts([genre.id], _base()) == {genre.id: {action.id: 1}}


class TestCountCacheStore:
    """计数缓存只保留最新版本号的条目。"""

    @pytest.fixture(autouse=True)
    def _isolated_store(self, monkeypatch: pytest.MonkeyPatch):
        """用独立的版本号记录，测试结束清空缓存，不影响别的测试。"""
        monkeypatch.setattr(repo_module, "_count_cache_generation", -1)
        get_query_cache().clear()
        yield
        get_query_cache().clear()

    def test_newer_generation_replaces_older_entries(self):
        """存入新版本号的结果时清掉旧版本号的计数条目；更旧的结果直接丢弃。"""
        cache = get_query_cache()
        cache.set("tags:list:D:/media", ["保留"])
        older = repo_module._count_cache_key(5, "search", "a")
        repo_module._store_count(older, 5, 1)
        assert cache.get(older) == 1

        newer = repo_module._count_cache_key(6, "search", "a")
        repo_module._store_count(newer, 6, 2)
        assert cache.get(older) is None and cache.get(newer) == 2

        stale = repo_module._count_cache_key(5, "search", "b")
        repo_module._store_count(stale, 5, 3)
        assert cache.get(stale) is None
        # 别的缓存不受计数缓存清理影响
        assert cache.get("tags:list:D:/media") == ["保留"]
