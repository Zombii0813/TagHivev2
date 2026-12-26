"""媒体库接口测试：媒体库增删改查、按名称添加取值、媒体信息、封面、维度及其约束（TEST-012 至 TEST-016）。"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import func, select

from app.api import library as library_api
from app.api import routes
from app.api.models import (
    AssignValuesRequestDTO,
    FileTagsUpdateDTO,
    LibraryDeleteResultDTO,
    LibraryFacetCountsRequestDTO,
    LibrarySummaryRequestDTO,
    MediaLibraryCreateDTO,
    MediaLibraryUpdateDTO,
    MediaMetaUpdateDTO,
    SearchQueryDTO,
    TagCreateDTO,
    TagMergeRequestDTO,
    TagUpdateDTO,
)
from app.db import Repo
from app.db.models import FileTag, MediaLibraryFacet, MediaMeta, Tag
from tests.media_library_helpers import (
    WS, add_facet, add_file, add_legacy_tag, add_tag, link_legacy, link_rows, tag_rows,
)

OTHER_WS = "E:/films"


def _meta_rows(repo: Repo) -> int:
    """media_meta 的总行数。"""
    return repo.session.execute(select(func.count()).select_from(MediaMeta)).scalar()


def _facet_rows(repo: Repo, tag_id: int | None = None) -> int:
    """media_library_facets 的行数，可按维度标签过滤。"""
    stmt = select(func.count()).select_from(MediaLibraryFacet)
    if tag_id is not None:
        stmt = stmt.where(MediaLibraryFacet.tag_id == tag_id)
    return repo.session.execute(stmt).scalar()


async def _create(repo: Repo, **fields):
    """新建媒体库，范围默认是测试工作区的根。"""
    return await library_api.create_library(
        MediaLibraryCreateDTO(**{"name": "电影", "roots": [WS], **fields}), repo=repo
    )


def _linked_tags(repo: Repo, file_id: int) -> set[int]:
    """文件现在挂着的标签 ID。"""
    return set(repo.session.execute(select(FileTag.tag_id).where(FileTag.file_id == file_id)).scalars())


async def _status(awaitable) -> int:
    """等待一次预期失败的调用，返回它的 HTTP 状态码。"""
    with pytest.raises(HTTPException) as error:
        await awaitable
    return error.value.status_code


# ---------- TEST-012：媒体库增删改查 ----------


class TestLibraryCrud:
    """媒体库的新建、列出、修改、删除与输入校验。"""

    @pytest.mark.asyncio
    async def test_create_list_update_delete(self, repo: Repo):
        """完整走一遍增删改查；媒体库不属于任何工作区，范围可以跨工作区。"""
        genre = add_facet(repo, "类型", "category")
        director = add_facet(repo, "导演")
        actor = add_facet(repo, "演员")
        repo.session.commit()

        movies = await _create(
            repo, roots=[f"{WS}/movies", OTHER_WS], facet_ids=[genre.id, director.id]
        )
        assert movies.name == "电影" and movies.roots == [f"{WS}/movies", OTHER_WS]
        assert movies.card_style == "poster" and movies.media_types == ["video"]
        assert movies.facet_ids == [genre.id, director.id]
        assert not hasattr(movies, "workspace")

        works = await _create(
            repo, name="个人作品", card_style="frame", media_types=["video", "image"], icon="🎬"
        )
        assert works.roots == [WS]
        assert works.card_style == "frame" and works.media_types == ["video", "image"]
        assert works.icon == "🎬" and works.facet_ids == []
        assert works.position > movies.position

        # 只有一份清单，与当前在哪个工作区无关
        listed = await library_api.list_libraries(repo=repo)
        assert [library.id for library in listed] == [movies.id, works.id]
        assert listed[0].facet_ids == [genre.id, director.id]
        assert listed[0].roots == [f"{WS}/movies", OTHER_WS]

        # 修改：维度顺序与范围目录的先后与提交的一致，其余字段只改传入的
        updated = await library_api.update_library(
            movies.id,
            MediaLibraryUpdateDTO(name="华语电影", facet_ids=[actor.id, genre.id, director.id]),
            repo=repo,
        )
        assert updated.name == "华语电影"
        assert updated.facet_ids == [actor.id, genre.id, director.id]
        assert updated.roots == [f"{WS}/movies", OTHER_WS] and updated.card_style == "poster"

        rerooted = await library_api.update_library(
            movies.id, MediaLibraryUpdateDTO(roots=[OTHER_WS, f"{WS}/series"]), repo=repo
        )
        assert rerooted.roots == [OTHER_WS, f"{WS}/series"]
        assert rerooted.facet_ids == [actor.id, genre.id, director.id]

        reordered = await library_api.update_library(
            movies.id, MediaLibraryUpdateDTO(facet_ids=[director.id, actor.id]), repo=repo
        )
        assert reordered.facet_ids == [director.id, actor.id]
        assert reordered.name == "华语电影" and reordered.roots == [OTHER_WS, f"{WS}/series"]

        cleared = await library_api.update_library(
            works.id, MediaLibraryUpdateDTO(icon=None, card_style="poster"), repo=repo
        )
        assert cleared.icon is None and cleared.card_style == "poster"
        assert cleared.media_types == ["video", "image"]

        # 没有维度的库：只删库本身，不带走任何标签
        assert await library_api.delete_library(works.id, repo=repo) == LibraryDeleteResultDTO(
            success=True, deleted_facet_ids=[], deleted_tag_ids=[]
        )
        remaining = await library_api.list_libraries(repo=repo)
        assert [library.id for library in remaining] == [movies.id]

    @pytest.mark.asyncio
    async def test_roots_validation(self, repo: Repo):
        """范围目录至少一个、都是绝对路径、不含 ..；写法统一，被包住的目录并进外层。"""
        for bad in (
            [], ["   "], ["media/movies"], [f"{WS}/../secret"], [WS, "relative"], ["\\\\?\\D:\\media"],
        ):
            assert await _status(_create(repo, roots=bad)) == 400
        # UNC 共享根与工作区的写法一致，不带尾斜杠
        nas = await _create(repo, name="NAS", roots=["\\\\nas\\share"])
        assert nas.roots == ["//nas/share"]

        merged = await _create(
            repo, roots=[f"{WS}/movies/", f"{WS}/movies/2024", "E:\\films", f"{WS}/movies"]
        )
        assert merged.roots == [f"{WS}/movies", "E:/films"]
        # 后选的外层目录包住了先选的：只留外层
        wider = await _create(repo, name="全部", roots=[f"{WS}/movies", WS])
        assert wider.roots == [WS]

        assert await _status(
            library_api.update_library(merged.id, MediaLibraryUpdateDTO(roots=["movies"]), repo=repo)
        ) == 400
        assert await _status(
            library_api.update_library(merged.id, MediaLibraryUpdateDTO(roots=[]), repo=repo)
        ) == 400
        listed = {library.id: library.roots for library in await library_api.list_libraries(repo=repo)}
        assert listed[merged.id] == [f"{WS}/movies", "E:/films"]

    @pytest.mark.asyncio
    async def test_input_validation(self, repo: Repo):
        """名称、卡片样式、收录类型不合法返回 400；媒体库名称全局唯一，重名返回 409。"""
        assert await _status(_create(repo, name="   ")) == 400
        assert await _status(_create(repo, card_style="wall")) == 400
        assert await _status(_create(repo, media_types=["video", "doc"])) == 400
        assert await _status(_create(repo, media_types=[])) == 400
        # 旧版本的字段不再接受，免得静默建出范围不对的库
        with pytest.raises(ValidationError):
            MediaLibraryCreateDTO(workspace=WS, name="电影", roots=[WS])
        with pytest.raises(ValidationError):
            MediaLibraryUpdateDTO(root_path=WS)

        first = await _create(repo)
        assert await _status(_create(repo)) == 409
        # 范围在别的工作区也一样：名称不再按工作区区分
        assert await _status(_create(repo, roots=[OTHER_WS])) == 409
        second = await _create(repo, name="剧集")
        assert await _status(
            library_api.update_library(second.id, MediaLibraryUpdateDTO(name="电影"), repo=repo)
        ) == 409
        # 改成自己现在的名字不算重名
        kept = await library_api.update_library(first.id, MediaLibraryUpdateDTO(name="电影"), repo=repo)
        assert kept.name == "电影"

        assert await _status(
            library_api.update_library(first.id, MediaLibraryUpdateDTO(card_style="x"), repo=repo)
        ) == 400
        # 五种封面比例都能保存：2:3、16:9、3:4、4:3、1:1
        for style in ("poster", "frame", "portrait", "landscape", "square"):
            saved = await library_api.update_library(first.id, MediaLibraryUpdateDTO(card_style=style), repo=repo)
            assert saved.card_style == style
        assert await _status(
            library_api.update_library(first.id, MediaLibraryUpdateDTO(media_types=["pdf"]), repo=repo)
        ) == 400

    @pytest.mark.asyncio
    async def test_facets_must_be_global_top_level_facets(self, repo: Repo):
        """维度不是顶级标签、不是维度或不是全局标签时返回 400。"""
        genre = add_facet(repo, "类型", "category")
        value = add_tag(repo, "动作", genre)
        plain = add_tag(repo, "收藏")
        scoped = add_facet(repo, "导演", workspace=WS)  # v5 之前留下的工作区维度
        repo.session.commit()

        for bad in (value.id, plain.id, scoped.id, 99999):
            assert await _status(_create(repo, facet_ids=[genre.id, bad])) == 400
        library = await _create(repo, facet_ids=[genre.id, genre.id])
        assert library.facet_ids == [genre.id]  # 重复的维度只保留一个
        assert await _status(
            library_api.update_library(library.id, MediaLibraryUpdateDTO(facet_ids=[plain.id]), repo=repo)
        ) == 400
        assert (await library_api.list_libraries(repo=repo))[0].facet_ids == [genre.id]

    @pytest.mark.asyncio
    async def test_missing_library_is_404(self, repo: Repo):
        """媒体库不存在返回 404。"""
        assert await _status(
            library_api.update_library(404, MediaLibraryUpdateDTO(name="x"), repo=repo)
        ) == 404
        assert await _status(library_api.delete_library(404, repo=repo)) == 404
        assert await _status(library_api.get_facet_wall(404, facet_id=1, repo=repo)) == 404
        assert await _status(
            library_api.get_library_summary(404, LibrarySummaryRequestDTO(), repo=repo)
        ) == 404

    @pytest.mark.asyncio
    async def test_delete_library_removes_its_own_facets(self, repo: Repo):
        """删除媒体库时，只有它在用的维度连同取值与文件关联一并删除；文件与普通标签不动。

        共用维度、历史子标签、回滚等情形见 test_media_library_delete.py。
        """
        genre = add_facet(repo, "类型", "category")
        action = add_tag(repo, "动作", genre)
        plain = add_tag(repo, "收藏")
        file = add_file(repo, "a.mkv", (action, plain))
        repo.session.commit()
        library = await _create(repo, facet_ids=[genre.id])
        tags_before, links_before = tag_rows(repo), link_rows(repo)
        # 删除后被删的 ORM 对象脱离会话，先记下 ID
        genre_id, action_id, plain_id, file_id = genre.id, action.id, plain.id, file.id

        result = await library_api.delete_library(library.id, repo=repo)

        assert result == LibraryDeleteResultDTO(
            success=True, deleted_facet_ids=[genre_id], deleted_tag_ids=[genre_id, action_id], unlinked_files=1
        )
        assert tag_rows(repo) == tags_before - 2 and link_rows(repo) == links_before - 1
        assert _facet_rows(repo) == 0
        assert repo.session.get(Tag, genre_id) is None and repo.session.get(Tag, action_id) is None
        assert _linked_tags(repo, file_id) == {plain_id}
        assert repo.get_file_by_id(file_id) is not None

    @pytest.mark.asyncio
    async def test_deleting_facet_tag_shrinks_library(self, repo: Repo):
        """删除一个维度标签后该库的 facet_ids 自动少一项。"""
        genre = add_facet(repo, "类型", "category")
        director = add_facet(repo, "导演")
        repo.session.commit()
        library = await _create(repo, facet_ids=[genre.id, director.id])

        await routes.delete_tags_atomic({"ids": [genre.id], "mode": "promote"}, repo=repo)

        listed = await library_api.list_libraries(repo=repo)
        assert listed[0].id == library.id and listed[0].facet_ids == [director.id]


# ---------- 取值墙与计数 ----------


class TestWallAndSummary:
    """取值墙与交叉计数接口。"""

    async def _movies(self, repo: Repo) -> dict:
        """造一个带类型、导演两个维度的电影库。"""
        genre = add_facet(repo, "类型", "category")
        director = add_facet(repo, "导演")
        action = add_tag(repo, "动作", genre)
        # 历史数据：取值下面还挂着子标签，它的文件仍计入所属取值
        gunfight = add_legacy_tag(repo, "枪战", action)
        comedy = add_tag(repo, "喜剧", genre)
        empty = add_tag(repo, "科幻", genre)
        wong = add_tag(repo, "王家卫", director)
        ang = add_tag(repo, "李安", director)
        files = {
            "1": add_file(repo, "movies/1.mkv", (action, wong)).id,
            "2": add_file(repo, "movies/2.mkv", (gunfight, wong)).id,
            "3": add_file(repo, "movies/3.mkv", (comedy, ang)).id,
            "4": add_file(repo, "movies/4.mkv", (comedy,)).id,
            "5": add_file(repo, "movies/5.mkv").id,
        }
        add_file(repo, "movies/poster.jpg", (action,), type_="image")
        add_file(repo, "other/x.mkv", (action, wong))
        repo.session.commit()
        library = await _create(
            repo, roots=[f"{WS}/movies"], facet_ids=[genre.id, director.id]
        )
        return {
            "library": library, "genre": genre, "director": director, "action": action,
            "gunfight": gunfight, "comedy": comedy, "empty": empty, "wong": wong, "ang": ang,
            "files": files,
        }

    @pytest.mark.asyncio
    async def test_wall_lists_values_with_content(self, repo: Repo):
        """取值墙只列出有内容的取值，按条目数降序；分类维度带封面拼图。"""
        data = await self._movies(repo)
        library, files = data["library"], data["files"]

        wall = await library_api.get_facet_wall(library.id, facet_id=data["genre"].id, repo=repo)
        assert wall.library_id == library.id and wall.facet_id == data["genre"].id
        assert wall.total == 5
        assert [(value.tag_id, value.count) for value in wall.values] == [
            (data["action"].id, 2), (data["comedy"].id, 2),
        ]
        covers = {value.tag_id: value.cover_file_ids for value in wall.values}
        assert covers[data["action"].id] == [files["1"], files["2"]]
        assert covers[data["comedy"].id] == [files["3"], files["4"]]
        # 同一批文件带着路径、大小与修改时间：前端按路径对应 thumbnail_ready，缩略图生成后自动换上
        for value in wall.values:
            assert [cover.id for cover in value.cover_files] == value.cover_file_ids
            assert all(cover.path for cover in value.cover_files)

        people = await library_api.get_facet_wall(library.id, facet_id=data["director"].id, repo=repo)
        assert [(value.tag_id, value.count) for value in people.values] == [
            (data["wong"].id, 2), (data["ang"].id, 1),
        ]
        # 人物维度用头像，不附带封面文件
        assert all(value.cover_file_ids == [] and value.cover_files == [] for value in people.values)

    @pytest.mark.asyncio
    async def test_wall_rejects_foreign_facet(self, repo: Repo):
        """维度不属于该库时返回 400。"""
        data = await self._movies(repo)
        actor = add_facet(repo, "演员")
        repo.session.commit()
        assert await _status(
            library_api.get_facet_wall(data["library"].id, facet_id=actor.id, repo=repo)
        ) == 400

    @pytest.mark.asyncio
    async def test_summary_counts(self, repo: Repo):
        """计数接口：总数、未整理数与各维度的交叉计数。"""
        data = await self._movies(repo)
        library = data["library"]
        genre, director = data["genre"].id, data["director"].id

        plain = await library_api.get_library_summary(library.id, LibrarySummaryRequestDTO(), repo=repo)
        assert plain.total == 5
        assert plain.unsorted == 2  # 4.mkv 缺导演，5.mkv 两个维度都缺
        # 5.mkv 缺类型；4.mkv、5.mkv 缺导演；2.mkv 只挂历史子标签「枪战」，按后代算有类型
        assert plain.unsorted_facets == {genre: 1, director: 2}
        assert plain.facets == {
            genre: {data["action"].id: 2, data["comedy"].id: 2},
            director: {data["wong"].id: 2, data["ang"].id: 1},
        }

        # 条件：喜剧（取值连同它的后代作为一组）
        crossed = await library_api.get_library_summary(
            library.id, LibrarySummaryRequestDTO(tag_groups=[[data["comedy"].id]]), repo=repo
        )
        assert crossed.total == 2
        assert crossed.unsorted == 2  # 不受当前条件影响
        assert crossed.unsorted_facets == {genre: 1, director: 2}
        assert crossed.facets == {
            genre: {data["comedy"].id: 2},
            director: {data["ang"].id: 1},
        }

        nothing = await library_api.get_library_summary(
            library.id,
            LibrarySummaryRequestDTO(tag_groups=[[data["comedy"].id], [data["wong"].id]]),
            repo=repo,
        )
        assert nothing.total == 0 and nothing.facets == {genre: {}, director: {}}
        assert nothing.unsorted_facets == {genre: 1, director: 2}

    @pytest.mark.asyncio
    async def test_summary_text_and_types(self, repo: Repo):
        """计数接口的搜索词同时匹配片名；types 只能在收录类型里收窄。"""
        data = await self._movies(repo)
        library, files = data["library"], data["files"]
        repo.set_media_meta(files["3"], {"title": "饮食男女"})
        repo.session.commit()

        by_title = await library_api.get_library_summary(
            library.id, LibrarySummaryRequestDTO(text="饮食"), repo=repo
        )
        assert by_title.total == 1
        assert by_title.facets[data["genre"].id] == {data["comedy"].id: 1}

        videos = await library_api.get_library_summary(
            library.id, LibrarySummaryRequestDTO(types=["video"]), repo=repo
        )
        assert videos.total == 5
        images = await library_api.get_library_summary(
            library.id, LibrarySummaryRequestDTO(types=["image"]), repo=repo
        )
        # 这个库只收录视频：要求图片时没有任何结果，而不是退回不限类型
        assert images.total == 0 and images.unsorted == 2
        assert images.unsorted_facets == {data["genre"].id: 1, data["director"].id: 2}
        assert images.facets == {data["genre"].id: {}, data["director"].id: {}}

    @pytest.mark.asyncio
    async def test_roots_in_two_workspaces(self, repo: Repo):
        """范围跨两个工作区时取值墙、计数与文件列表都按两处之和算，范围外的不算。"""
        genre = add_facet(repo, "类型", "category")
        action = add_tag(repo, "动作", genre)
        here = add_file(repo, "movies/a.mkv", (action,))
        there = add_file(repo, "b.mkv", (action,), root=OTHER_WS)
        add_file(repo, "c.mkv", root=OTHER_WS)
        add_file(repo, "outside/d.mkv", (action,))
        repo.session.commit()
        library = await _create(repo, roots=[f"{WS}/movies", OTHER_WS], facet_ids=[genre.id])

        wall = await library_api.get_facet_wall(library.id, facet_id=genre.id, repo=repo)
        assert wall.total == 3
        assert [(value.tag_id, value.count) for value in wall.values] == [(action.id, 2)]
        summary = await library_api.get_library_summary(library.id, LibrarySummaryRequestDTO(), repo=repo)
        assert summary.total == 3 and summary.unsorted == 1

        result = routes._build_search_result(
            SearchQueryDTO(roots=library.roots, types=["video"], tag_groups=[[action.id]]), repo
        )
        assert {file.id for file in result.files} == {here.id, there.id}

    @pytest.mark.asyncio
    async def test_library_without_facets(self, repo: Repo):
        """没有维度的库：未整理数为 0，计数为空。"""
        add_file(repo, "a.mkv")
        repo.session.commit()
        library = await _create(repo)
        summary = await library_api.get_library_summary(library.id, LibrarySummaryRequestDTO(), repo=repo)
        assert summary.total == 1 and summary.unsorted == 0 and summary.facets == {}
        assert summary.unsorted_facets == {}

    async def _facet_counts(self, repo: Repo, library_id: int, scopes: list, **extra) -> dict:
        """调一次分面计数接口，返回响应里的 facets。

        Args:
            repo: 数据访问层
            library_id: 媒体库 ID
            scopes: 各组条件，每项是 (维度 ID 列表, tag_groups)
            **extra: 请求体的其余字段（text、types）

        Returns:
            {维度 ID: {取值 ID: 条目数}}
        """
        payload = LibraryFacetCountsRequestDTO(
            scopes=[{"facet_ids": facet_ids, "tag_groups": groups} for facet_ids, groups in scopes],
            **extra,
        )
        result = await library_api.get_library_facet_counts(library_id, payload, repo=repo)
        return result.facets

    @pytest.mark.asyncio
    async def test_facet_counts_narrow_by_other_facets(self, repo: Repo):
        """分面计数：一个维度的取值按别的维度上的条件统计，范围与后代归并同整库计数。"""
        data = await self._movies(repo)
        library = data["library"]
        genre, director = data["genre"].id, data["director"].id
        action, gunfight = data["action"].id, data["gunfight"].id

        # 选了「喜剧」：导演一行只剩李安；没请求的类型维度不在响应里
        assert await self._facet_counts(repo, library.id, [([director], [[data["comedy"].id]])]) == {
            director: {data["ang"].id: 1}
        }
        # 选了「王家卫」：2.mkv 只挂历史子标签「枪战」，归到「动作」；
        # 范围外的 other/x.mkv 不计
        assert await self._facet_counts(repo, library.id, [([genre], [[data["wong"].id]])]) == {
            genre: {action: 2}
        }
        # 条件组里带不带后代由调用方决定：带上「枪战」才把 2.mkv 算进去
        assert await self._facet_counts(repo, library.id, [([director], [[action, gunfight]])]) == {
            director: {data["wong"].id: 2}
        }
        assert await self._facet_counts(repo, library.id, [([director], [[action]])]) == {
            director: {data["wong"].id: 1}
        }
        # 库没收录的类型：两个维度都有取值的图片也不计
        add_file(repo, "movies/still.jpg", (data["action"], data["wong"]), type_="image")
        repo.session.commit()
        assert await self._facet_counts(repo, library.id, [([genre], [[data["wong"].id]])]) == {
            genre: {action: 2}
        }
        assert await self._facet_counts(repo, library.id, [([director], [[action]])]) == {
            director: {data["wong"].id: 1}
        }

    @pytest.mark.asyncio
    async def test_facet_counts_narrow_by_the_same_facet(self, repo: Repo):
        """分面计数：条件与统计的维度可以是同一个，只剩与条件有共同文件的取值。"""
        data = await self._movies(repo)
        library, genre = data["library"], data["genre"].id
        action, comedy = data["action"].id, data["comedy"].id

        assert await self._facet_counts(repo, library.id, [([genre], [[comedy]])]) == {genre: {comedy: 2}}
        add_file(repo, "movies/both.mkv", (data["action"], data["comedy"]))
        repo.session.commit()
        assert await self._facet_counts(repo, library.id, [([genre], [[comedy]])]) == {
            genre: {comedy: 3, action: 1}
        }

    @pytest.mark.asyncio
    async def test_facet_counts_each_scope_has_its_own_conditions(self, repo: Repo):
        """分面计数：每个 scope 用自己的条件，本维度上的条件不收窄本维度。"""
        data = await self._movies(repo)
        library = data["library"]
        genre, director = data["genre"].id, data["director"].id
        comedy, wong = data["comedy"].id, data["wong"].id

        # 同时选了「喜剧」和「王家卫」：文件列表是空的，两行各自仍列出换一个就有结果的取值
        both = await library_api.get_library_summary(
            library.id, LibrarySummaryRequestDTO(tag_groups=[[comedy], [wong]]), repo=repo
        )
        assert both.total == 0
        assert await self._facet_counts(
            repo, library.id, [([genre], [[wong]]), ([director], [[comedy]])]
        ) == {genre: {data["action"].id: 2}, director: {data["ang"].id: 1}}

    @pytest.mark.asyncio
    async def test_facet_counts_edge_cases(self, repo: Repo):
        """分面计数的边界：库不存在、没有 scope、别的库的维度、重复的维度、类型与搜索词。"""
        data = await self._movies(repo)
        library, files = data["library"], data["files"]
        genre, director = data["genre"].id, data["director"].id
        comedy, wong = data["comedy"].id, data["wong"].id

        assert await _status(library_api.get_library_facet_counts(
            library.id + 100, LibraryFacetCountsRequestDTO(), repo=repo
        )) == 404
        assert await self._facet_counts(repo, library.id, []) == {}

        # 不属于这个库的维度跳过：响应里没有它的键
        actor = add_facet(repo, "演员")
        add_tag(repo, "梁朝伟", actor)
        repo.session.commit()
        assert await self._facet_counts(repo, library.id, [([actor.id], [[wong]])]) == {}
        assert await self._facet_counts(repo, library.id, [([actor.id, genre], [[wong]])]) == {
            genre: {data["action"].id: 2}
        }

        # 同一维度出现两次（同一个 scope 里或跨 scope）：以第一个 scope 的条件为准
        assert await self._facet_counts(
            repo, library.id, [([genre, genre], [[wong]]), ([genre, director], [[comedy]])]
        ) == {genre: {data["action"].id: 2}, director: {data["ang"].id: 1}}

        # 这个库只收录视频：要求图片时被请求的维度都是空的，而不是退回不限类型
        assert await self._facet_counts(
            repo, library.id, [([genre], [[wong]]), ([director], [[comedy]])], types=["image"]
        ) == {genre: {}, director: {}}

        # 空的条件组不可能命中：维度有键，值是空的
        assert await self._facet_counts(repo, library.id, [([genre], [[]])]) == {genre: {}}

        # 搜索词同时匹配片名；没有条件组时就是按搜索词的整库计数
        repo.set_media_meta(files["3"], {"title": "饮食男女"})
        repo.session.commit()
        assert await self._facet_counts(repo, library.id, [([genre], [])], text="饮食") == {
            genre: {comedy: 1}
        }


# ---------- TEST-013：按名称添加取值 ----------


class TestAssignValues:
    """assign-values 接口。"""

    @pytest.mark.asyncio
    async def test_reuses_existing_and_creates_missing(self, repo: Repo):
        """维度下已有的取值复用，没有的在维度下新建；更深层的同名标签（历史数据）不算取值。"""
        actor = add_facet(repo, "演员")
        actor.color = "#3366ff"
        tony = add_tag(repo, "梁朝伟", actor)
        group = add_tag(repo, "香港", actor)
        maggie = add_legacy_tag(repo, "张曼玉", group)  # 历史数据：取值下面的子标签
        first = add_file(repo, "a.mkv")
        second = add_file(repo, "b.mkv", root=OTHER_WS)
        repo.session.commit()
        tags_before = tag_rows(repo)

        result = await library_api.assign_values(
            AssignValuesRequestDTO(
                file_ids=[first.id, second.id], facet_id=actor.id,
                names=["梁朝伟", "张曼玉", "刘嘉玲"],
            ),
            repo=repo,
        )

        assert result.files == 2
        assert [tag.name for tag in result.tags] == ["梁朝伟", "张曼玉", "刘嘉玲"]
        assert result.tags[0].id == tony.id
        assert result.tags[1].id != maggie.id
        assert tag_rows(repo) == tags_before + 2
        for created in result.tags[1:]:
            assert created.parent_id == actor.id and created.color == "#3366ff"
            assert created.facet_kind is None
            # 取值与维度一样是全局标签：两个工作区的文件都能挂
            assert repo.session.get(Tag, created.id).workspace is None
        assert all(tag.file_count == 2 for tag in result.tags)
        for file in (first, second):
            assert _linked_tags(repo, file.id) == {tag.id for tag in result.tags}

    @pytest.mark.asyncio
    async def test_names_are_trimmed_and_deduplicated(self, repo: Repo):
        """名称去空白、去重，空白名称被忽略。"""
        actor = add_facet(repo, "演员")
        file = add_file(repo, "a.mkv")
        repo.session.commit()

        result = await library_api.assign_values(
            AssignValuesRequestDTO(
                file_ids=[file.id], facet_id=actor.id,
                names=["  周星驰 ", "周星驰", "", "   ", "吴孟达"],
            ),
            repo=repo,
        )

        assert [tag.name for tag in result.tags] == ["周星驰", "吴孟达"]
        assert tag_rows(repo) == 3  # 维度加两个取值
        assert link_rows(repo) == 2

    @pytest.mark.asyncio
    async def test_repeat_submission_adds_no_duplicate_links(self, repo: Repo):
        """重复提交不产生重复的 file_tags 行，也不重复建标签。"""
        actor = add_facet(repo, "演员")
        first = add_file(repo, "a.mkv")
        second = add_file(repo, "b.mkv")
        repo.session.commit()
        request = AssignValuesRequestDTO(
            file_ids=[first.id, second.id, first.id], facet_id=actor.id, names=["周星驰"]
        )

        await library_api.assign_values(request, repo=repo)
        again = await library_api.assign_values(request, repo=repo)

        assert link_rows(repo) == 2 and tag_rows(repo) == 2
        assert again.files == 2

    @pytest.mark.asyncio
    async def test_same_name_in_other_facet_is_not_reused(self, repo: Repo):
        """另一个维度下的同名取值不会被复用：导演和演员各有各的「周星驰」。"""
        director = add_facet(repo, "导演")
        actor = add_facet(repo, "演员")
        as_actor = add_tag(repo, "周星驰", actor)
        file = add_file(repo, "a.mkv")
        repo.session.commit()

        result = await library_api.assign_values(
            AssignValuesRequestDTO(file_ids=[file.id], facet_id=director.id, names=["周星驰"]),
            repo=repo,
        )

        assert result.tags[0].id != as_actor.id
        assert result.tags[0].parent_id == director.id

    @pytest.mark.asyncio
    async def test_missing_files_are_ignored(self, repo: Repo):
        """不存在的文件 ID 被忽略，不影响其余文件。"""
        actor = add_facet(repo, "演员")
        file = add_file(repo, "a.mkv")
        repo.session.commit()

        result = await library_api.assign_values(
            AssignValuesRequestDTO(file_ids=[file.id, 99999], facet_id=actor.id, names=["周星驰"]),
            repo=repo,
        )
        assert result.files == 1 and link_rows(repo) == 1

    @pytest.mark.asyncio
    async def test_facet_id_must_be_a_facet(self, repo: Repo):
        """facet_id 不是维度时返回 400，不留下任何标签。"""
        actor = add_facet(repo, "演员")
        value = add_tag(repo, "周星驰", actor)
        plain = add_tag(repo, "收藏")
        file = add_file(repo, "a.mkv")
        repo.session.commit()
        before = tag_rows(repo)

        for bad in (value.id, plain.id, 99999):
            assert await _status(library_api.assign_values(
                AssignValuesRequestDTO(file_ids=[file.id], facet_id=bad, names=["x"]), repo=repo
            )) == 400
        assert tag_rows(repo) == before and link_rows(repo) == 0


# ---------- TEST-014：媒体信息 ----------


class TestMediaMeta:
    """片名、年份、封面的读写。"""

    @pytest.mark.asyncio
    async def test_update_touches_only_given_fields(self, repo: Repo, tmp_path: Path):
        """只更新传入的字段；三项都置空后该行被删除。"""
        file = add_file(repo, "a.mkv")
        repo.session.commit()
        cover = tmp_path / "cover.jpg"
        cover.write_bytes(b"jpg")

        titled = await routes.update_media_meta(file.id, MediaMetaUpdateDTO(title="  花样年华 "), repo=repo)
        assert (titled.title, titled.year, titled.cover_path, titled.cover_custom) == ("花样年华", None, None, False)

        dated = await routes.update_media_meta(file.id, MediaMetaUpdateDTO(year=2000), repo=repo)
        assert (dated.title, dated.year) == ("花样年华", 2000)

        covered = await routes.update_media_meta(file.id, MediaMetaUpdateDTO(cover_path=str(cover)), repo=repo)
        assert covered.cover_path == cover.as_posix() and covered.cover_custom is True
        assert (covered.title, covered.year) == ("花样年华", 2000)
        assert _meta_rows(repo) == 1

        untitled = await routes.update_media_meta(file.id, MediaMetaUpdateDTO(title=None), repo=repo)
        assert (untitled.title, untitled.year, untitled.cover_path) == (None, 2000, cover.as_posix())

        # 什么都不传：不改任何东西
        same = await routes.update_media_meta(file.id, MediaMetaUpdateDTO(), repo=repo)
        assert (same.title, same.year, same.cover_path) == (None, 2000, cover.as_posix())

        emptied = await routes.update_media_meta(
            file.id, MediaMetaUpdateDTO(year=None, cover_path=""), repo=repo
        )
        assert (emptied.title, emptied.year, emptied.cover_path, emptied.cover_custom) == (None, None, None, False)
        assert _meta_rows(repo) == 0

    @pytest.mark.asyncio
    async def test_validation(self, repo: Repo, tmp_path: Path):
        """年份超出范围或封面不存在返回 400；文件不存在返回 404。"""
        file = add_file(repo, "a.mkv")
        repo.session.commit()

        for year in (1799, 2201, 0, -5):
            assert await _status(
                routes.update_media_meta(file.id, MediaMetaUpdateDTO(year=year), repo=repo)
            ) == 400
        for year in (1800, 2200):
            assert (await routes.update_media_meta(file.id, MediaMetaUpdateDTO(year=year), repo=repo)).year == year
        assert await _status(routes.update_media_meta(
            file.id, MediaMetaUpdateDTO(cover_path=str(tmp_path / "missing.jpg")), repo=repo
        )) == 400
        assert await _status(routes.update_media_meta(
            file.id, MediaMetaUpdateDTO(cover_path=str(tmp_path)), repo=repo
        )) == 400  # 目录不是文件
        assert await _status(
            routes.update_media_meta(99999, MediaMetaUpdateDTO(title="x"), repo=repo)
        ) == 404
        assert _meta_rows(repo) == 1

    @pytest.mark.asyncio
    async def test_meta_follows_file_deletion(self, repo: Repo):
        """删除文件后 media_meta 的对应行随外键级联消失。"""
        keep = add_file(repo, "keep.mkv")
        gone = add_file(repo, "gone.mkv")
        repo.session.commit()
        await routes.update_media_meta(keep.id, MediaMetaUpdateDTO(title="留下"), repo=repo)
        await routes.update_media_meta(gone.id, MediaMetaUpdateDTO(title="删掉"), repo=repo)
        assert _meta_rows(repo) == 2

        repo.delete_files([gone.id])
        repo.session.commit()

        assert _meta_rows(repo) == 1
        assert set(repo.get_media_meta_map([keep.id, gone.id])) == {keep.id}

    @pytest.mark.asyncio
    async def test_cover_mode_thumbnail_for_video(self, repo: Repo, tmp_path: Path):
        """视频改用自身截图：摘要带 cover_mode，不下发封面路径；只有 cover_mode 时行保留，恢复默认后删行。"""
        file = add_file(repo, "one/movie.mkv")
        add_file(repo, "one/movie.jpg", type_="image")
        repo.session.commit()
        cover = tmp_path / "cover.jpg"
        cover.write_bytes(b"jpg")

        # 默认：同目录同名图片
        default = await routes.update_media_meta(file.id, MediaMetaUpdateDTO(title="花样年华"), repo=repo)
        assert (default.cover_path, default.cover_custom, default.cover_mode) == (f"{WS}/one/movie.jpg", False, None)

        # 先指定一张图，再改用截图：手动封面被清掉
        await routes.update_media_meta(file.id, MediaMetaUpdateDTO(cover_path=str(cover)), repo=repo)
        own = await routes.update_media_meta(file.id, MediaMetaUpdateDTO(cover_mode="thumbnail"), repo=repo)
        assert (own.cover_path, own.cover_custom, own.cover_mode) == (None, False, "thumbnail")
        assert own.title == "花样年华"
        meta = repo.get_media_meta_map([file.id])[file.id]
        assert (meta.cover_path, meta.cover_mode) == (None, "thumbnail")

        # 只剩 cover_mode 时这一行保留
        only_mode = await routes.update_media_meta(file.id, MediaMetaUpdateDTO(title=None), repo=repo)
        assert (only_mode.title, only_mode.cover_mode) == (None, "thumbnail")
        assert _meta_rows(repo) == 1

        # 恢复默认（cover_path: null）一并清掉 cover_mode，回到同名图片，行被删除
        reset = await routes.update_media_meta(file.id, MediaMetaUpdateDTO(cover_path=None), repo=repo)
        assert (reset.cover_path, reset.cover_custom, reset.cover_mode) == (f"{WS}/one/movie.jpg", False, None)
        assert _meta_rows(repo) == 0

        # 显式传 cover_mode: null 也能退出截图模式
        await routes.update_media_meta(file.id, MediaMetaUpdateDTO(cover_mode="thumbnail"), repo=repo)
        cleared = await routes.update_media_meta(file.id, MediaMetaUpdateDTO(cover_mode=None), repo=repo)
        assert (cleared.cover_mode, cleared.cover_path) == (None, f"{WS}/one/movie.jpg")

        # 截图模式下指定图片：回到手动封面
        await routes.update_media_meta(file.id, MediaMetaUpdateDTO(cover_mode="thumbnail"), repo=repo)
        picked = await routes.update_media_meta(file.id, MediaMetaUpdateDTO(cover_path=str(cover)), repo=repo)
        assert (picked.cover_path, picked.cover_custom, picked.cover_mode) == (cover.as_posix(), True, None)

    @pytest.mark.asyncio
    async def test_cover_mode_validation(self, repo: Repo, tmp_path: Path):
        """非视频设截图模式 400；同时给截图模式与非空封面 400；不认识的取值被 DTO 拒绝。"""
        picture = add_file(repo, "a.jpg", type_="image")
        track = add_file(repo, "a.mp3", type_="audio")
        movie = add_file(repo, "a.mkv")
        repo.session.commit()
        cover = tmp_path / "cover.jpg"
        cover.write_bytes(b"jpg")

        for file in (picture, track):
            assert await _status(routes.update_media_meta(
                file.id, MediaMetaUpdateDTO(cover_mode="thumbnail"), repo=repo
            )) == 400
            # 非视频传 null 不算设置，照常通过
            assert (await routes.update_media_meta(
                file.id, MediaMetaUpdateDTO(cover_mode=None), repo=repo
            )).cover_mode is None
        assert await _status(routes.update_media_meta(
            movie.id, MediaMetaUpdateDTO(cover_mode="thumbnail", cover_path=str(cover)), repo=repo
        )) == 400
        assert _meta_rows(repo) == 0
        # 截图模式与 cover_path: null 一起给：按截图模式写入
        both = await routes.update_media_meta(
            movie.id, MediaMetaUpdateDTO(cover_mode="thumbnail", cover_path=None), repo=repo
        )
        assert (both.cover_mode, both.cover_path) == ("thumbnail", None)
        with pytest.raises(ValidationError):
            MediaMetaUpdateDTO(cover_mode="frame")


class TestSetMediaMetaCoverMode:
    """Repo.set_media_meta 里封面图片与封面来源的互斥规则。"""

    def test_mutual_exclusion(self, repo: Repo):
        """cover_mode='thumbnail' 清掉 cover_path；出现 cover_path 键（含 None）清掉 cover_mode。"""
        file = add_file(repo, "a.mkv")
        repo.set_media_meta(file.id, {"cover_path": "D:/covers/a.png"})
        meta = repo.set_media_meta(file.id, {"cover_mode": "thumbnail"})
        assert (meta.cover_path, meta.cover_mode) == (None, "thumbnail")

        meta = repo.set_media_meta(file.id, {"cover_path": "D:/covers/b.png"})
        assert (meta.cover_path, meta.cover_mode) == ("D:/covers/b.png", None)

        repo.set_media_meta(file.id, {"cover_mode": "thumbnail"})
        assert repo.set_media_meta(file.id, {"cover_path": None}) is None  # 四项都空，删行
        assert _meta_rows(repo) == 0

        # 只改片名不影响封面来源
        repo.set_media_meta(file.id, {"cover_mode": "thumbnail"})
        meta = repo.set_media_meta(file.id, {"title": "片名"})
        assert (meta.title, meta.cover_mode) == ("片名", "thumbnail")

    def test_rejects_unknown_mode_and_conflicts(self, repo: Repo):
        """不认识的封面来源、同时给非空 cover_path 与 cover_mode 都抛 ValueError，不写库。"""
        file = add_file(repo, "a.mkv")
        with pytest.raises(ValueError):
            repo.set_media_meta(file.id, {"cover_mode": "frame"})
        with pytest.raises(ValueError):
            repo.set_media_meta(file.id, {"cover_mode": "thumbnail", "cover_path": "D:/covers/a.png"})
        assert _meta_rows(repo) == 0
        # 空串按没有处理
        assert repo.set_media_meta(file.id, {"cover_mode": "  "}) is None


# ---------- TEST-015：封面解析 ----------


class TestResolveMediaCovers:
    """resolve_media_covers 的优先级。"""

    def _covers(self, repo: Repo, *files) -> dict[int, str]:
        """对一批文件解析封面。"""
        repo.session.commit()
        rows = repo.get_files_by_ids([file.id for file in files])
        return repo.resolve_media_covers(rows, repo.get_media_meta_map([row.id for row in rows]))

    def test_priority_manual_then_same_name_then_directory(self, repo: Repo):
        """手动封面优先，其次同名图片，再次单片目录里的 poster 类图片。"""
        manual = add_file(repo, "one/movie.mkv")
        add_file(repo, "one/movie.jpg", type_="image")
        add_file(repo, "one/poster.jpg", type_="image")
        repo.set_media_meta(manual.id, {"cover_path": "D:/covers/custom.png"})

        same_name = add_file(repo, "two/Movie.2010.mkv")
        add_file(repo, "two/movie.2010.JPG", type_="image")  # 大小写不同也算同名
        add_file(repo, "two/poster.jpg", type_="image")

        by_directory = add_file(repo, "three/film.mkv")
        add_file(repo, "three/folder.jpg", type_="image")
        add_file(repo, "three/cover.png", type_="image")
        add_file(repo, "three/still.jpg", type_="image")

        covers = self._covers(repo, manual, same_name, by_directory)
        assert covers == {
            manual.id: "D:/covers/custom.png",
            same_name.id: f"{WS}/two/movie.2010.JPG",
            by_directory.id: f"{WS}/three/cover.png",  # poster、cover、folder 里靠前的一个
        }

    def test_thumbnail_mode_skips_every_picture(self, repo: Repo):
        """截图模式的视频不返回封面：同名图片、poster、残留的手动封面都不用。"""
        own = add_file(repo, "one/movie.mkv")
        add_file(repo, "one/movie.jpg", type_="image")
        add_file(repo, "one/poster.jpg", type_="image")
        repo.set_media_meta(own.id, {"cover_mode": "thumbnail"})
        # 直接写库造出两项同时有值的脏数据：cover_mode 优先
        dirty = add_file(repo, "two/film.mkv")
        repo.session.add(MediaMeta(file_id=dirty.id, cover_path="D:/covers/x.png", cover_mode="thumbnail"))
        normal = add_file(repo, "three/clip.mkv")
        add_file(repo, "three/clip.png", type_="image")

        assert self._covers(repo, own, dirty, normal) == {normal.id: f"{WS}/three/clip.png"}

        # 恢复默认后回到同名图片
        repo.set_media_meta(own.id, {"cover_path": None})
        assert self._covers(repo, own) == {own.id: f"{WS}/one/movie.jpg"}

    def test_directory_cover_needs_single_video(self, repo: Repo):
        """目录内有两个及以上视频时不使用 poster 类图片，同名图片仍然有效。"""
        first = add_file(repo, "pack/a.mkv")
        second = add_file(repo, "pack/b.mkv")
        add_file(repo, "pack/poster.jpg", type_="image")
        add_file(repo, "pack/b.png", type_="image")

        assert self._covers(repo, first, second) == {second.id: f"{WS}/pack/b.png"}

    def test_no_cover_means_no_key(self, repo: Repo):
        """都没有时不返回该文件的键；别的目录里的图片不会被拿来用。"""
        lonely = add_file(repo, "solo/a.mkv")
        add_file(repo, "elsewhere/a.jpg", type_="image")
        add_file(repo, "elsewhere/poster.jpg", type_="image")
        add_file(repo, "solo/a.txt", type_="doc")

        assert self._covers(repo, lonely) == {}

    def test_images_do_not_borrow_covers(self, repo: Repo):
        """图片条目自己就是画面，不借同名图片或目录封面；音频只认同名图片。"""
        picture = add_file(repo, "mix/shot.jpg", type_="image")
        add_file(repo, "mix/shot.png", type_="image")
        add_file(repo, "mix/poster.jpg", type_="image")
        track = add_file(repo, "mix/song.mp3", type_="audio")
        add_file(repo, "mix/song.jpg", type_="image")
        other_track = add_file(repo, "mix/other.mp3", type_="audio")
        only_video = add_file(repo, "mix/clip.mkv")

        assert self._covers(repo, picture, track, other_track, only_video) == {
            track.id: f"{WS}/mix/song.jpg",
            only_video.id: f"{WS}/mix/poster.jpg",  # 目录里只有这一个视频
        }

    def test_search_results_carry_resolved_cover(self, repo: Repo):
        """搜索接口带 with_media_meta 时把解析出的封面一并下发。"""
        movie = add_file(repo, "one/movie.mkv")
        add_file(repo, "one/poster.jpg", type_="image")
        repo.session.commit()

        result = routes._build_search_result(
            SearchQueryDTO(root=WS, types=["video"], with_media_meta=True), repo
        )
        assert [(file.id, file.cover_path, file.cover_custom) for file in result.files] == [
            (movie.id, f"{WS}/one/poster.jpg", False)
        ]
        plain = routes._build_search_result(SearchQueryDTO(root=WS, types=["video"]), repo)
        assert plain.files[0].cover_path is None


# ---------- TEST-016：浏览维度 ----------


class TestFacetKind:
    """标签的 facet_kind 与 cover_path。"""

    @pytest.mark.asyncio
    async def test_only_top_level_tags_can_be_facets(self, repo: Repo):
        """给非顶级标签设置 facet_kind 返回 400；取值只接受 person、category 或空。"""
        parent = await routes.create_tag(TagCreateDTO(name="人物", workspace=WS), repo=repo)
        child = await routes.create_tag(
            TagCreateDTO(name="导演", workspace=WS, parent_id=parent.id), repo=repo
        )

        assert await _status(routes.create_tag(
            TagCreateDTO(name="演员", workspace=WS, parent_id=parent.id, facet_kind="person"), repo=repo
        )) == 400
        assert await _status(
            routes.update_tag(child.id, TagUpdateDTO(facet_kind="person"), repo=repo)
        ) == 400
        assert await _status(
            routes.create_tag(TagCreateDTO(name="类型", workspace=WS, facet_kind="genre"), repo=repo)
        ) == 400
        assert await _status(
            routes.update_tag(parent.id, TagUpdateDTO(facet_kind="genre"), repo=repo)
        ) == 400

        created = await routes.create_tag(
            TagCreateDTO(name="类型", workspace=WS, facet_kind="category"), repo=repo
        )
        assert created.facet_kind == "category" and created.parent_id is None
        # 维度一律是全局标签，请求里的工作区不起作用
        assert repo.session.get(Tag, created.id).workspace is None
        promoted = await routes.update_tag(parent.id, TagUpdateDTO(facet_kind="person"), repo=repo)
        assert promoted.facet_kind == "person"
        # 设为维度时连同子标签改为全局标签
        repo.session.expire_all()
        assert repo.session.get(Tag, parent.id).workspace is None
        assert repo.session.get(Tag, child.id).workspace is None
        # 不带 facet_kind 的更新不动它
        recolored = await routes.update_tag(parent.id, TagUpdateDTO(color="#ff0000"), repo=repo)
        assert recolored.facet_kind == "person" and recolored.color == "#ff0000"

    @pytest.mark.asyncio
    async def test_facet_cannot_move_under_parent(self, repo: Repo):
        """把带 facet_kind 的标签移动到某个父标签下返回 400；先取消维度再移动可以。"""
        facet = add_facet(repo, "导演")
        holder = add_tag(repo, "人物", workspace=None)
        repo.session.commit()

        assert await _status(
            routes.update_tag(facet.id, TagUpdateDTO(parent_id=holder.id), repo=repo)
        ) == 400
        repo.session.rollback()
        assert repo.session.get(Tag, facet.id).parent_id is None

        moved = await routes.update_tag(
            facet.id, TagUpdateDTO(parent_id=holder.id, facet_kind=None), repo=repo
        )
        assert moved.parent_id == holder.id and moved.facet_kind is None

    @pytest.mark.asyncio
    async def test_clearing_facet_kind_removes_it_from_libraries(self, repo: Repo):
        """facet_kind 置空时 media_library_facets 中该标签的行被删除。"""
        genre = add_facet(repo, "类型", "category")
        director = add_facet(repo, "导演")
        repo.session.commit()
        movies = await _create(repo, facet_ids=[genre.id, director.id])
        works = await _create(repo, name="个人作品", facet_ids=[director.id])
        assert _facet_rows(repo, director.id) == 2

        # 改成另一种维度类型：仍是维度，不从库里移除
        switched = await routes.update_tag(director.id, TagUpdateDTO(facet_kind="category"), repo=repo)
        assert switched.facet_kind == "category" and _facet_rows(repo, director.id) == 2

        cleared = await routes.update_tag(director.id, TagUpdateDTO(facet_kind=""), repo=repo)
        assert cleared.facet_kind is None
        assert _facet_rows(repo, director.id) == 0
        listed = {library.id: library.facet_ids
                  for library in await library_api.list_libraries(repo=repo)}
        assert listed == {movies.id: [genre.id], works.id: []}

    @pytest.mark.asyncio
    async def test_cover_path_and_listing(self, repo: Repo, tmp_path: Path):
        """cover_path 必须是存在的文件；GET /tags 带出 facet_kind 与 cover_path。"""
        avatar = tmp_path / "avatar.png"
        avatar.write_bytes(b"png")
        actor = await routes.create_tag(
            TagCreateDTO(name="演员", workspace=WS, facet_kind="person"), repo=repo
        )
        tony = await routes.create_tag(
            TagCreateDTO(name="梁朝伟", workspace=WS, parent_id=actor.id, cover_path=str(avatar)),
            repo=repo,
        )
        assert tony.cover_path == avatar.as_posix()

        assert await _status(routes.update_tag(
            tony.id, TagUpdateDTO(cover_path=str(tmp_path / "missing.png")), repo=repo
        )) == 400
        assert await _status(routes.create_tag(
            TagCreateDTO(name="张曼玉", workspace=WS, parent_id=actor.id,
                         cover_path=str(tmp_path / "missing.png")),
            repo=repo,
        )) == 400

        listed = {tag.id: tag for tag in await routes.list_tags(root=WS, repo=repo)}
        assert listed[actor.id].facet_kind == "person" and listed[actor.id].cover_path is None
        assert listed[tony.id].facet_kind is None and listed[tony.id].cover_path == avatar.as_posix()
        assert (await routes.get_tag(tony.id, repo=repo)).cover_path == avatar.as_posix()

        removed = await routes.update_tag(tony.id, TagUpdateDTO(cover_path=None), repo=repo)
        assert removed.cover_path is None
        renamed = await routes.update_tag(actor.id, TagUpdateDTO(name="主演"), repo=repo)
        assert renamed.facet_kind == "person"


# ---------- 维度的两条约束 ----------


class TestFacetConstraints:
    """维度本身不能加给文件；维度下只有一层取值。"""

    @pytest.mark.asyncio
    async def test_facet_itself_cannot_be_attached(self, repo: Repo):
        """批量加标签、文件标签的 add 与 replace 都拒绝新加维度；取值照常能加。"""
        actor = add_facet(repo, "演员")
        tony = add_tag(repo, "梁朝伟", actor)
        plain = add_tag(repo, "收藏")
        first = add_file(repo, "a.mkv")
        second = add_file(repo, "b.mkv")
        repo.session.commit()

        assert await _status(routes.batch_assign_tags([first.id, second.id], [tony.id, actor.id], repo=repo)) == 400
        assert link_rows(repo) == 0  # 整批都没写
        assert await _status(routes.update_file_tags(
            first.id, FileTagsUpdateDTO(tag_ids=[actor.id], mode="add"), repo=repo
        )) == 400
        assert await _status(routes.update_file_tags(
            first.id, FileTagsUpdateDTO(tag_ids=[plain.id, actor.id], mode="replace"), repo=repo
        )) == 400
        assert _linked_tags(repo, first.id) == set()

        with pytest.raises(ValueError):
            repo.attach_tags_to_files([first.id], [actor.id])
        repo.session.rollback()

        await routes.batch_assign_tags([first.id, second.id], [tony.id], repo=repo)
        assert _linked_tags(repo, first.id) == {tony.id}

    @pytest.mark.asyncio
    async def test_legacy_facet_link_survives_replace(self, repo: Repo):
        """文件原来就挂着维度（历史数据）时，replace 照样能改别的标签，也能把它拿掉。"""
        actor = add_facet(repo, "演员")
        tony = add_tag(repo, "梁朝伟", actor)
        plain = add_tag(repo, "收藏")
        file = add_file(repo, "a.mkv")
        link_legacy(repo, file, actor)
        repo.session.commit()

        await routes.update_file_tags(
            file.id, FileTagsUpdateDTO(tag_ids=[actor.id, tony.id, plain.id], mode="replace"), repo=repo
        )
        assert _linked_tags(repo, file.id) == {actor.id, tony.id, plain.id}
        await routes.update_file_tags(
            file.id, FileTagsUpdateDTO(tag_ids=[tony.id], mode="replace"), repo=repo
        )
        assert _linked_tags(repo, file.id) == {tony.id}
        # 拿掉之后再加回去就是新加，不行
        assert await _status(routes.update_file_tags(
            file.id, FileTagsUpdateDTO(tag_ids=[tony.id, actor.id], mode="replace"), repo=repo
        )) == 400

    @pytest.mark.asyncio
    async def test_values_cannot_have_children(self, repo: Repo):
        """取值下面不能新建或挪进子标签；带子标签的标签不能挪到维度下面。"""
        actor = add_facet(repo, "演员")
        tony = add_tag(repo, "梁朝伟", actor)
        group = add_tag(repo, "香港演员", workspace=None)
        add_tag(repo, "某人", group)
        loose = add_tag(repo, "张曼玉")  # 工作区里的普通标签
        repo.session.commit()

        assert await _status(routes.create_tag(
            TagCreateDTO(name="早期作品", workspace=WS, parent_id=tony.id), repo=repo
        )) == 400
        assert await _status(
            routes.update_tag(loose.id, TagUpdateDTO(parent_id=tony.id), repo=repo)
        ) == 400
        assert await _status(
            routes.update_tag(group.id, TagUpdateDTO(parent_id=actor.id), repo=repo)
        ) == 400
        repo.session.rollback()

        # 维度下新建取值：不管请求里带哪个工作区，都跟维度一样是全局标签
        maggie = await routes.create_tag(
            TagCreateDTO(name="张曼玉", workspace=WS, parent_id=actor.id), repo=repo
        )
        assert maggie.parent_id == actor.id
        assert repo.session.get(Tag, maggie.id).workspace is None

    @pytest.mark.asyncio
    async def test_moving_plain_tag_under_facet_makes_it_global(self, repo: Repo):
        """工作区里没有子标签的普通标签可以挪到维度下当取值，作用域随之改为全局。"""
        actor = add_facet(repo, "演员")
        add_tag(repo, "梁朝伟", actor)
        loose = add_tag(repo, "刘嘉玲")
        twin = add_tag(repo, "梁朝伟")
        file = add_file(repo, "a.mkv", (loose,))
        repo.session.commit()

        moved = await routes.update_tag(loose.id, TagUpdateDTO(parent_id=actor.id), repo=repo)
        assert moved.parent_id == actor.id
        assert repo.session.get(Tag, loose.id).workspace is None
        assert _linked_tags(repo, file.id) == {loose.id}
        # 维度下已有同名取值：409
        assert await _status(
            routes.update_tag(twin.id, TagUpdateDTO(parent_id=actor.id), repo=repo)
        ) == 409

    @pytest.mark.asyncio
    async def test_legacy_grandchild_can_still_be_edited(self, repo: Repo):
        """取值下面的历史子标签不挪动父级时照样能改名；编辑弹窗每次都带着 parent_id。"""
        actor = add_facet(repo, "演员")
        tony = add_tag(repo, "梁朝伟", actor)
        legacy = add_legacy_tag(repo, "早期作品", tony)
        repo.session.commit()

        renamed = await routes.update_tag(
            legacy.id, TagUpdateDTO(name="八十年代", parent_id=tony.id), repo=repo
        )
        assert renamed.name == "八十年代" and renamed.parent_id == tony.id

    @pytest.mark.asyncio
    async def test_setting_facet_requires_a_clean_tag(self, repo: Repo):
        """直接挂着文件、或下面不止一层的标签不能设为维度；同名的全局顶级标签返回 409。"""
        tagged = add_tag(repo, "导演")
        file = add_file(repo, "a.mkv", (tagged,))
        deep = add_tag(repo, "演员")
        middle = add_tag(repo, "香港", deep)
        add_tag(repo, "梁朝伟", middle)
        clean = add_tag(repo, "类型")
        add_tag(repo, "动作", clean)
        add_facet(repo, "地区", "category")
        clash = add_tag(repo, "地区")
        repo.session.commit()

        assert await _status(routes.update_tag(tagged.id, TagUpdateDTO(facet_kind="person"), repo=repo)) == 400
        assert await _status(routes.update_tag(deep.id, TagUpdateDTO(facet_kind="person"), repo=repo)) == 400
        assert await _status(routes.update_tag(clash.id, TagUpdateDTO(facet_kind="category"), repo=repo)) == 409
        repo.session.rollback()
        assert repo.session.get(Tag, tagged.id).facet_kind is None

        # 文件改挂到子标签上之后就可以了
        await routes.update_file_tags(file.id, FileTagsUpdateDTO(tag_ids=[tagged.id], mode="remove"), repo=repo)
        made = await routes.update_tag(tagged.id, TagUpdateDTO(facet_kind="person"), repo=repo)
        assert made.facet_kind == "person"
        genre = await routes.update_tag(clean.id, TagUpdateDTO(facet_kind="category"), repo=repo)
        assert genre.facet_kind == "category"

    @pytest.mark.asyncio
    async def test_merge_respects_facet_rules(self, repo: Repo):
        """带文件的标签不能并入维度；带子标签的标签不能并入取值。"""
        actor = add_facet(repo, "演员")
        tony = add_tag(repo, "梁朝伟", actor)
        with_files = add_tag(repo, "演员", workspace=None)
        add_file(repo, "a.mkv", (with_files,))
        with_children = add_tag(repo, "香港", workspace=None)
        add_tag(repo, "某人", with_children)
        repo.session.commit()

        assert await _status(
            routes.merge_tag(with_files.id, TagMergeRequestDTO(target_id=actor.id), repo=repo)
        ) == 400
        assert await _status(
            routes.merge_tag(with_children.id, TagMergeRequestDTO(target_id=tony.id), repo=repo)
        ) == 400
        assert repo.session.get(Tag, with_files.id) is not None
        assert repo.session.get(Tag, with_children.id) is not None

    @pytest.mark.asyncio
    async def test_legacy_deep_tags_cannot_grow(self, repo: Repo):
        """历史数据里取值下面的子标签不能再往下挂：新建、挪进、合并带子标签的都不行。"""
        genre = add_facet(repo, "类型", "category")
        action = add_tag(repo, "动作", genre)
        gunfight = add_legacy_tag(repo, "枪战", action)
        group = add_tag(repo, "分组", workspace=None)
        add_tag(repo, "某项", group)
        loose = add_tag(repo, "港片", workspace=None)
        repo.session.commit()

        assert await _status(routes.create_tag(
            TagCreateDTO(name="巷战", parent_id=gunfight.id), repo=repo
        )) == 400
        assert await _status(
            routes.update_tag(loose.id, TagUpdateDTO(parent_id=gunfight.id), repo=repo)
        ) == 400
        assert await _status(
            routes.merge_tag(group.id, TagMergeRequestDTO(target_id=gunfight.id), repo=repo)
        ) == 400
        # 普通标签树的多层级不受影响
        deeper = await routes.create_tag(TagCreateDTO(name="更深", parent_id=add_tag(repo, "a", group).id), repo=repo)
        assert deeper.parent_id is not None

    @pytest.mark.asyncio
    async def test_global_tag_can_move_back_into_workspace(self, repo: Repo):
        """误挪进维度的标签可以挪回工作区的标签树；子树有文件在别的工作区时给出明确原因。"""
        people = add_facet(repo, "人物")
        colleagues = add_tag(repo, "同事")
        zhang = add_tag(repo, "张三")
        file = add_file(repo, "a.mkv", (zhang,))
        repo.session.commit()

        await routes.update_tag(zhang.id, TagUpdateDTO(parent_id=people.id), repo=repo)
        assert repo.session.get(Tag, zhang.id).workspace is None
        back = await routes.update_tag(zhang.id, TagUpdateDTO(parent_id=colleagues.id), repo=repo)
        assert back.parent_id == colleagues.id
        assert repo.session.get(Tag, zhang.id).workspace == WS
        assert _linked_tags(repo, file.id) == {zhang.id}

        li = add_tag(repo, "李四", people)
        add_file(repo, "x.mkv", (li,), root=OTHER_WS)
        repo.session.commit()
        with pytest.raises(HTTPException) as error:
            await routes.update_tag(li.id, TagUpdateDTO(parent_id=colleagues.id), repo=repo)
        assert error.value.status_code == 400 and "不在工作区" in error.value.detail
        assert repo.session.get(Tag, li.id).workspace is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("bulk", [False, True])
    async def test_promote_renames_child_that_clashes_with_facet(self, repo: Repo, bulk: bool):
        """删除时提升的子标签与维度同名、又挂着文件：改名后提升，不让整次删除失败。"""
        people = add_facet(repo, "人物")
        director_value = add_tag(repo, "导演", people)
        file = add_file(repo, "a.mkv", (director_value,))
        director_facet = add_facet(repo, "导演", "role")
        empty_value = add_tag(repo, "编剧", people)
        writer_facet = add_facet(repo, "编剧", "role")
        repo.session.commit()

        if bulk:
            result = await routes.delete_tags_atomic(payload={"ids": [people.id], "mode": "promote"}, repo=repo)
        else:
            result = await routes.delete_tag(people.id, repo=repo)

        assert repo.session.get(Tag, people.id) is None
        promoted = repo.session.get(Tag, director_value.id)
        assert (promoted.name, promoted.parent_id) == ("导演（人物）", None)
        assert result["renamed"] == [[director_value.id, "导演（人物）"]]
        assert _linked_tags(repo, file.id) == {director_value.id}
        assert repo.session.get(Tag, director_facet.id).facet_kind == "role"
        # 不带文件的同名取值照旧并入维度（合并不违反维度的限制）
        assert repo.session.get(Tag, empty_value.id) is None
        assert result["merged"] == [[empty_value.id, writer_facet.id]]


# ---------- 合并与删除 ----------


class TestMergeAndDelete:
    """合并端点，以及单个删除时对同级唯一的保持。"""

    @pytest.mark.asyncio
    async def test_merge_endpoint(self, repo: Repo):
        """合并端点把文件并到目标并删除来源；非法组合返回 400。"""
        actor = add_facet(repo, "演员")
        tony = add_tag(repo, "梁朝伟", actor)
        alias = add_tag(repo, "Tony Leung", actor)
        first = add_file(repo, "a.mkv", (alias,))
        second = add_file(repo, "b.mkv", (alias, tony))
        repo.session.commit()

        result = await routes.merge_tag(alias.id, TagMergeRequestDTO(target_id=tony.id), repo=repo)

        assert result == {"success": True, "target_id": tony.id, "files": 2}
        assert repo.session.get(Tag, alias.id) is None
        linked = set(repo.session.execute(
            select(FileTag.file_id).where(FileTag.tag_id == tony.id)
        ).scalars())
        assert linked == {first.id, second.id} and link_rows(repo) == 2

        for source, target in ((tony.id, tony.id), (tony.id, 99999), (actor.id, tony.id)):
            assert await _status(
                routes.merge_tag(source, TagMergeRequestDTO(target_id=target), repo=repo)
            ) == 400
        assert repo.session.get(Tag, tony.id) is not None

    @pytest.mark.asyncio
    async def test_single_delete_merges_colliding_children(self, repo: Repo):
        """删除单个标签时，子标签升为顶级；与已有顶级标签同名的并过去。"""
        people = add_tag(repo, "人物")
        top_zhou = add_tag(repo, "周星驰")
        child_zhou = add_tag(repo, "周星驰", people)
        child_wong = add_tag(repo, "王家卫", people)
        same_as_parent = add_tag(repo, "人物", people)
        f_top = add_file(repo, "a.mkv", (top_zhou,))
        f_child = add_file(repo, "b.mkv", (child_zhou,))
        repo.session.commit()

        result = await routes.delete_tag(people.id, repo=repo)
        repo.session.expire_all()

        assert result == {"success": True, "merged": [[child_zhou.id, top_zhou.id]], "renamed": []}
        assert repo.session.get(Tag, people.id) is None
        assert repo.session.get(Tag, child_zhou.id) is None
        assert repo.session.get(Tag, child_wong.id).parent_id is None
        # 与被删父标签同名的子标签直接顶替它成为顶级标签
        assert repo.session.get(Tag, same_as_parent.id).parent_id is None
        linked = set(repo.session.execute(
            select(FileTag.file_id).where(FileTag.tag_id == top_zhou.id)
        ).scalars())
        assert linked == {f_top.id, f_child.id}
        # 顶级不再有重名
        names = repo.session.execute(
            select(Tag.name).where(Tag.parent_id.is_(None), Tag.workspace == WS)
        ).scalars().all()
        assert sorted(names) == sorted(set(names))

        assert await routes.delete_tag(99999, repo=repo) == {"success": True, "merged": [], "renamed": []}
