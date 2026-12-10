"""媒体库的分面统计测试：取值计数与封面拼图（TEST-010、TEST-011）。"""

from __future__ import annotations

from app.core.search import SearchQuery
from app.db import Repo
from tests.media_library_helpers import WS, add_facet, add_file, add_legacy_tag, add_tag

MOVIES = f"{WS}/movies"


def _base(**extra) -> SearchQuery:
    """媒体库的基础范围：movies 目录下的视频。"""
    return SearchQuery(root=MOVIES, types=("video",), **extra)


# ---------- TEST-010：facet_value_counts ----------


class TestFacetValueCounts:
    """取值计数：后代标签计入所属取值。"""

    def test_descendants_count_toward_value(self, repo: Repo):
        """历史数据里取值下面的子标签：带它的文件计入所属取值；同时带两者只计一次。"""
        genre = add_facet(repo, "类型", "category")
        action = add_tag(repo, "动作", genre)
        gunfight = add_legacy_tag(repo, "枪战", action)
        comedy = add_tag(repo, "喜剧", genre)
        add_tag(repo, "科幻", genre)  # 没有文件的取值

        add_file(repo, "movies/1.mkv", (action,))
        add_file(repo, "movies/2.mkv", (gunfight,))
        add_file(repo, "movies/3.mkv", (action, gunfight))
        add_file(repo, "movies/4.mkv", (comedy,))
        repo.session.commit()

        counts = repo.facet_value_counts([genre.id], _base())
        assert counts == {genre.id: {action.id: 3, comedy.id: 1}}

    def test_scope_limits_counted_files(self, repo: Repo):
        """范围目录之外、类型不收录的文件不计。"""
        genre = add_facet(repo, "类型", "category")
        action = add_tag(repo, "动作", genre)
        add_file(repo, "movies/in.mkv", (action,))
        add_file(repo, "other/out.mkv", (action,))
        add_file(repo, "movies/poster.jpg", (action,), type_="image")
        add_file(repo, "movies/in.mkv", (action,), root="D:/elsewhere")
        repo.session.commit()

        assert repo.facet_value_counts([genre.id], _base()) == {genre.id: {action.id: 1}}
        # 放宽到整个工作区、不限类型
        assert repo.facet_value_counts([genre.id], SearchQuery(root=WS)) == {genre.id: {action.id: 3}}

    def test_tag_groups_give_crossed_counts(self, repo: Repo):
        """base_query 带交叉条件时返回交叉后的数量。"""
        genre = add_facet(repo, "类型", "category")
        director = add_facet(repo, "导演")
        action = add_tag(repo, "动作", genre)
        comedy = add_tag(repo, "喜剧", genre)
        drama = add_tag(repo, "剧情", genre)
        wong = add_tag(repo, "王家卫", director)
        ang = add_tag(repo, "李安", director)

        add_file(repo, "movies/1.mkv", (action, wong))
        add_file(repo, "movies/2.mkv", (comedy, wong))
        add_file(repo, "movies/3.mkv", (comedy, ang))
        add_file(repo, "movies/4.mkv", (drama, ang))
        add_file(repo, "movies/5.mkv", (action,))
        repo.session.commit()

        crossed = repo.facet_value_counts(
            [genre.id, director.id], _base(tag_groups=((wong.id,),))
        )
        assert crossed == {
            genre.id: {action.id: 1, comedy.id: 1},
            director.id: {wong.id: 2},
        }

    def test_many_facets_equal_one_by_one(self, repo: Repo):
        """多个维度一次查询的结果与逐个维度查询一致；没有内容的维度是空表。"""
        genre = add_facet(repo, "类型", "category")
        director = add_facet(repo, "导演")
        actor = add_facet(repo, "演员")
        action = add_tag(repo, "动作", genre)
        wong = add_tag(repo, "王家卫", director)
        add_tag(repo, "梁朝伟", actor)
        add_file(repo, "movies/1.mkv", (action, wong))
        add_file(repo, "movies/2.mkv", (action,))
        repo.session.commit()

        together = repo.facet_value_counts([genre.id, director.id, actor.id], _base())
        separate = {}
        for facet in (genre, director, actor):
            separate.update(repo.facet_value_counts([facet.id], _base()))
        assert together == separate
        assert together == {genre.id: {action.id: 2}, director.id: {wong.id: 1}, actor.id: {}}
        assert repo.facet_value_counts([], _base()) == {}

    def test_same_name_values_under_different_facets_stay_apart(self, repo: Repo):
        """「导演 › 周星驰」与「演员 › 周星驰」各算各的。"""
        director = add_facet(repo, "导演")
        actor = add_facet(repo, "演员")
        as_director = add_tag(repo, "周星驰", director)
        as_actor = add_tag(repo, "周星驰", actor)
        add_file(repo, "movies/1.mkv", (as_director, as_actor))
        add_file(repo, "movies/2.mkv", (as_actor,))
        repo.session.commit()

        assert repo.facet_value_counts([director.id, actor.id], _base()) == {
            director.id: {as_director.id: 1},
            actor.id: {as_actor.id: 2},
        }


# ---------- TEST-011：facet_value_covers ----------


class TestFacetValueCovers:
    """封面拼图：每个取值最多四个文件，按名称自然序。"""

    def test_values_without_thumbnails_do_not_hold_up_others(self, repo: Repo):
        """范围内只有音频的取值没有封面；其余取值照常挑满，排在它后面的文件也挑得到。"""
        genre = add_facet(repo, "类型", "category")
        action = add_tag(repo, "动作", genre)
        music = add_tag(repo, "音乐", genre)
        add_file(repo, "movies/a.mp3", (music,), type_="audio")
        late = add_file(repo, "movies/z.mkv", (action,))
        early = add_file(repo, "movies/b.mkv", (action,))
        repo.session.commit()

        scope = SearchQuery(root=MOVIES, types=("video", "audio"))
        assert repo.facet_value_counts([genre.id], scope) == {genre.id: {action.id: 2, music.id: 1}}
        assert repo.facet_value_covers(genre.id, scope) == {action.id: [early.id, late.id]}
        assert repo.facet_value_covers(genre.id, scope, per_value=0) == {}

    def test_at_most_four_in_natural_order(self, repo: Repo):
        """每个取值最多返回 4 个文件 id，顺序为名称自然序。"""
        genre = add_facet(repo, "类型", "category")
        action = add_tag(repo, "动作", genre)
        comedy = add_tag(repo, "喜剧", genre)
        add_tag(repo, "科幻", genre)
        action_files = {
            index: add_file(repo, f"movies/{index}.mkv", (action,)).id for index in (10, 2, 1, 12, 3, 11)
        }
        comedy_files = [add_file(repo, f"movies/c{index}.mkv", (comedy,)).id for index in (2, 1)]
        repo.session.commit()

        covers = repo.facet_value_covers(genre.id, _base())
        # 自然序是 1, 2, 3, 10；字典序会是 1, 10, 11, 12
        assert covers[action.id] == [action_files[1], action_files[2], action_files[3], action_files[10]]
        assert covers[comedy.id] == [comedy_files[1], comedy_files[0]]
        assert set(covers) == {action.id, comedy.id}

    def test_descendants_and_duplicates(self, repo: Repo):
        """历史数据里取值的子标签上的文件也能当封面；同时带取值与它的文件只出现一次。"""
        genre = add_facet(repo, "类型", "category")
        action = add_tag(repo, "动作", genre)
        gunfight = add_legacy_tag(repo, "枪战", action)
        first = add_file(repo, "movies/1.mkv", (gunfight,))
        second = add_file(repo, "movies/2.mkv", (action, gunfight))
        repo.session.commit()

        assert repo.facet_value_covers(genre.id, _base()) == {action.id: [first.id, second.id]}

    def test_only_thumbnailable_files_in_scope(self, repo: Repo):
        """只挑范围内能生成缩略图的图片与视频。"""
        genre = add_facet(repo, "类型", "category")
        action = add_tag(repo, "动作", genre)
        video = add_file(repo, "movies/b.mkv", (action,))
        image = add_file(repo, "movies/a.jpg", (action,), type_="image")
        add_file(repo, "movies/0.mp3", (action,), type_="audio")
        add_file(repo, "other/0.mkv", (action,))
        repo.session.commit()

        scope = SearchQuery(root=MOVIES, types=("video", "image", "audio"))
        assert repo.facet_value_covers(genre.id, scope) == {action.id: [image.id, video.id]}
        assert repo.facet_value_covers(genre.id, _base(), per_value=1) == {action.id: [video.id]}
