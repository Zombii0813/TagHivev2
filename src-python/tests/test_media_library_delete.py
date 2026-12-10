"""删除媒体库的连带范围。

只有它在用的维度连同下面的全部标签一并删除；共用的维度保留，但它下面只属于被删库范围的
文件关联解除，因此失去全部关联的取值一并删除。删除预览与实际删除结果一致。
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.api import library as library_api
from app.api import routes
from app.api.models import (
    LibraryDeleteFacetDTO,
    LibraryDeletePreviewDTO,
    LibraryDeleteResultDTO,
    LibraryKeptFacetDTO,
    MediaLibraryCreateDTO,
)
from app.db import Repo
from app.db.models import File, FileTag, MediaLibraryFacet, Tag
from app.db.session import has_pending_writes
from tests.media_library_helpers import (
    WS, add_facet, add_file, add_legacy_tag, add_tag, link_legacy, link_rows, tag_rows,
)

OTHER_WS = "E:/films"


async def _create(repo: Repo, name: str, facets: list[int]):
    """新建媒体库，范围是测试工作区的根。

    Args:
        repo: 数据访问层
        name: 媒体库名称
        facets: 媒体库的维度 ID，按顺序

    Returns:
        新建媒体库的 DTO
    """
    return await library_api.create_library(
        MediaLibraryCreateDTO(name=name, roots=[WS], facet_ids=list(facets)), repo=repo
    )


def _linked_tags(repo: Repo, file_id: int) -> set[int]:
    """文件现在挂着的标签 ID。

    Args:
        repo: 数据访问层
        file_id: 文件 ID

    Returns:
        标签 ID 集合
    """
    return set(repo.session.execute(select(FileTag.tag_id).where(FileTag.file_id == file_id)).scalars())


def _library_facets(repo: Repo, library_id: int) -> list[int]:
    """媒体库的维度 ID，按显示顺序。

    Args:
        repo: 数据访问层
        library_id: 媒体库 ID

    Returns:
        维度标签 ID 列表
    """
    return repo.get_library_facets_map([library_id])[library_id]


def _file_rows(repo: Repo) -> int:
    """files 表的总行数。"""
    return len(repo.session.execute(select(File.id)).scalars().all())


def _alive(repo: Repo, *tag_ids: int) -> list[bool]:
    """逐个判断标签是否还在。

    Args:
        repo: 数据访问层
        *tag_ids: 要判断的标签 ID

    Returns:
        与传入顺序对应的存在标记
    """
    repo.session.expire_all()
    return [repo.session.get(Tag, tag_id) is not None for tag_id in tag_ids]


@pytest.fixture
def world(repo: Repo):
    """两个库的维度格局。

    - genre（分类）只给「电影」用，下面有取值 action，action 下面还有历史子标签 gunfight；
    - director（人物）同时给「电影」与「剧集」用，下面有取值 nolan；
    - studio（分类）只给「剧集」用，下面有取值 hbo；
    - orphan（人物）没被任何库用；plain 是普通标签。

    文件 a 在库范围内，挂 action、nolan、plain；文件 b 在别的工作区，挂 gunfight、hbo。
    返回的都是 ID：删除后被删的 ORM 对象脱离会话，不能再读它的属性。
    """
    genre = add_facet(repo, "类型", "category")
    action = add_tag(repo, "动作", genre)
    gunfight = add_legacy_tag(repo, "枪战", action)
    director = add_facet(repo, "导演")
    nolan = add_tag(repo, "诺兰", director)
    studio = add_facet(repo, "出品方", "category")
    hbo = add_tag(repo, "HBO", studio)
    orphan = add_facet(repo, "编剧")
    plain = add_tag(repo, "收藏")
    file_a = add_file(repo, "a.mkv", (action, nolan, plain))
    file_b = add_file(repo, "b.mkv", (hbo,), root=OTHER_WS)
    repo.session.execute(FileTag.__table__.insert().values(file_id=file_b.id, tag_id=gunfight.id))
    repo.session.commit()
    rows = {
        "genre": genre, "action": action, "gunfight": gunfight,
        "director": director, "nolan": nolan,
        "studio": studio, "hbo": hbo, "orphan": orphan, "plain": plain,
        "a": file_a, "b": file_b,
    }
    return {key: int(row.id) for key, row in rows.items()}


class TestDeleteLibraryCascade:
    """删除媒体库时连带删除独占维度。"""

    @pytest.mark.asyncio
    async def test_exclusive_facet_goes_shared_facet_stays(self, repo: Repo, world):
        """独占维度连同取值、历史子标签与它们的全部文件关联删除；共用维度、别的库与普通标签不动。

        「剧集」与「电影」范围相同，共用维度 director 上的关联都还在「剧集」范围内，一条都不解除。
        """
        w = world
        movies = await _create(repo, "电影", [w["director"], w["genre"]])
        series = await _create(repo, "剧集", [w["studio"], w["director"]])
        files_before, links_before = _file_rows(repo), link_rows(repo)

        result = await library_api.delete_library(movies.id, repo=repo)

        assert result == LibraryDeleteResultDTO(
            success=True,
            deleted_facet_ids=[w["genre"]],
            deleted_tag_ids=[w["genre"], w["action"], w["gunfight"]],
            unlinked_files=2,
        )
        assert _alive(repo, w["genre"], w["action"], w["gunfight"]) == [False, False, False]
        assert _alive(repo, w["director"], w["nolan"], w["studio"], w["hbo"], w["orphan"], w["plain"]) == [True] * 6
        # 库范围之外、别的工作区里的文件上的关联也一并删掉
        assert _linked_tags(repo, w["a"]) == {w["nolan"], w["plain"]}
        assert _linked_tags(repo, w["b"]) == {w["hbo"]}
        assert link_rows(repo) == links_before - 2
        assert _file_rows(repo) == files_before
        # 另一个库的维度原样
        assert _library_facets(repo, series.id) == [w["studio"], w["director"]]
        # 被删的库在关联表里不留行
        assert not repo.session.execute(
            select(MediaLibraryFacet).where(MediaLibraryFacet.library_id == movies.id)
        ).first()

    @pytest.mark.asyncio
    async def test_shared_facet_goes_with_the_last_library(self, repo: Repo, world):
        """共用维度等最后一个用它的库删除时才删。"""
        w = world
        movies = await _create(repo, "电影", [w["director"], w["genre"]])
        series = await _create(repo, "剧集", [w["studio"], w["director"]])
        await library_api.delete_library(movies.id, repo=repo)

        result = await library_api.delete_library(series.id, repo=repo)

        # 维度在前（按库里的维度顺序），后面是它们的全部后代
        assert result.deleted_facet_ids == [w["studio"], w["director"]]
        assert result.deleted_tag_ids == [w["studio"], w["director"], w["hbo"], w["nolan"]]
        assert _alive(repo, w["studio"], w["hbo"], w["director"], w["nolan"]) == [False] * 4
        assert _alive(repo, w["orphan"], w["plain"]) == [True, True]
        assert _linked_tags(repo, w["a"]) == {w["plain"]}
        assert _linked_tags(repo, w["b"]) == set()

    @pytest.mark.asyncio
    async def test_library_without_exclusive_facets_keeps_every_tag(self, repo: Repo, world):
        """维度都与范围相同的别的库共用、或者库没有维度：不动任何标签与关联。"""
        w = world
        await _create(repo, "电影", [w["director"], w["genre"]])
        series = await _create(repo, "剧集", [w["director"]])
        bare = await library_api.create_library(
            MediaLibraryCreateDTO(name="空库", roots=[WS]), repo=repo
        )
        tags_before, links_before = tag_rows(repo), link_rows(repo)

        for library in (series, bare):
            result = await library_api.delete_library(library.id, repo=repo)
            assert result == LibraryDeleteResultDTO(success=True, deleted_facet_ids=[], deleted_tag_ids=[])

        assert (tag_rows(repo), link_rows(repo)) == (tags_before, links_before)

    @pytest.mark.asyncio
    async def test_deleted_facets_leave_tag_list(self, repo: Repo, world):
        """删库后被删的维度与取值不再出现在标签列表接口里。"""
        w = world
        movies = await _create(repo, "电影", [w["genre"]])

        await library_api.delete_library(movies.id, repo=repo)

        listed = {tag.id for tag in await routes.list_tags(repo=repo)}
        assert w["genre"] not in listed and w["action"] not in listed and w["gunfight"] not in listed
        assert {w["director"], w["nolan"], w["plain"]} <= listed

    @pytest.mark.asyncio
    async def test_missing_library_is_404(self, repo: Repo):
        """库不存在时返回 404，什么都不改。"""
        with pytest.raises(Exception) as error:
            await library_api.delete_library(987654, repo=repo)
        assert getattr(error.value, "status_code", None) == 404

    @pytest.mark.asyncio
    async def test_rolls_back_on_commit_failure(self, repo: Repo, world, monkeypatch: pytest.MonkeyPatch):
        """提交失败时整体回滚：库、维度、取值与文件关联都原样留着。"""
        w = world
        movies = await _create(repo, "电影", [w["genre"]])
        tags_before, links_before = tag_rows(repo), link_rows(repo)

        def raiser():
            """代替 commit：模拟提交失败。"""
            raise RuntimeError("commit failed")

        monkeypatch.setattr(repo.session, "commit", raiser)
        with pytest.raises(RuntimeError):
            await library_api.delete_library(movies.id, repo=repo)

        repo.session.expire_all()
        assert not has_pending_writes(repo.session)
        assert repo.get_media_library(movies.id) is not None
        assert _library_facets(repo, movies.id) == [w["genre"]]
        assert (tag_rows(repo), link_rows(repo)) == (tags_before, links_before)
        assert _alive(repo, w["genre"], w["action"], w["gunfight"]) == [True, True, True]


class TestRepoDeleteMediaLibrary:
    """Repo 层：独占维度的判定与不自己提交。"""

    @pytest.mark.asyncio
    async def test_exclusive_facets_follow_library_order(self, repo: Repo, world):
        """独占维度按库里的维度顺序列出，共用的不算，被取消维度身份的也不算。"""
        w = world
        movies = await _create(repo, "电影", [w["director"], w["genre"], w["orphan"]])
        await _create(repo, "剧集", [w["director"]])

        assert repo.get_exclusive_library_facets(movies.id) == [w["genre"], w["orphan"]]

        # 关联表里还指着、但已经不是维度的标签是普通标签，不随库删除
        repo.session.get(Tag, w["orphan"]).facet_kind = None
        repo.session.flush()
        assert repo.get_exclusive_library_facets(movies.id) == [w["genre"]]
        assert repo.get_exclusive_library_facets(987654) == []

    @pytest.mark.asyncio
    async def test_does_not_commit(self, repo: Repo, world):
        """Repo 方法不自己提交：调用方回滚后数据原样。"""
        w = world
        movies = await _create(repo, "电影", [w["genre"]])
        tags_before, links_before = tag_rows(repo), link_rows(repo)

        deletion = repo.delete_media_library(movies.id)
        assert deletion is not None and deletion.facet_ids == (w["genre"],)
        assert has_pending_writes(repo.session)
        repo.session.rollback()

        assert repo.get_media_library(movies.id) is not None
        assert (tag_rows(repo), link_rows(repo)) == (tags_before, links_before)

    def test_missing_library_returns_none(self, repo: Repo):
        """库不存在时返回 None，调用方据此给出 404。"""
        assert repo.delete_media_library(987654) is None

    @pytest.mark.asyncio
    async def test_small_batches_delete_every_tag(self, repo: Repo, world):
        """分批删除时父子跨批也删干净（父先删、子的 parent_id 被置空后仍按 id 删除）。"""
        w = world
        movies = await _create(repo, "电影", [w["genre"], w["director"]])

        deletion = repo.delete_media_library(movies.id, batch_size=1)
        repo.session.commit()

        assert len(deletion.tag_ids) == 5
        assert _alive(repo, w["genre"], w["action"], w["gunfight"], w["director"], w["nolan"]) == [False] * 5
        assert _linked_tags(repo, w["a"]) == {w["plain"]}


async def _create_scoped(repo: Repo, name: str, roots: list[str], facets: list[int], types: list[str] | None = None):
    """新建指定范围与收录类型的媒体库。

    Args:
        repo: 数据访问层
        name: 媒体库名称
        roots: 范围目录
        facets: 媒体库的维度 ID，按顺序
        types: 收录的文件类型，默认只收视频

    Returns:
        新建媒体库的 DTO
    """
    return await library_api.create_library(
        MediaLibraryCreateDTO(name=name, roots=roots, facet_ids=list(facets), media_types=types or ["video"]),
        repo=repo,
    )


def _tag_links(repo: Repo, tag_id: int) -> set[int]:
    """挂着某个标签的文件 ID。

    Args:
        repo: 数据访问层
        tag_id: 标签 ID

    Returns:
        文件 ID 集合
    """
    return set(repo.session.execute(select(FileTag.file_id).where(FileTag.tag_id == tag_id)).scalars())


@pytest.fixture
def shared_world(repo: Repo):
    """「电影」与「剧集」共用导演维度，范围不同。

    - 「电影」：范围 WS/movies，只收视频，维度 genre（独占）、director（共用）；
    - 「剧集」：范围 WS/series 与 WS/movies/both，只收视频，维度 director。

    director 下的取值：nolan（电影与剧集里都有）、wong（只在电影范围里，下面还有历史子标签
    wong_early）、kubrick（电影里有一部视频，另有一张图片不在电影收录的类型里）、
    spielberg（没有任何关联）。m1 上还有一条直接挂在维度 director 上的历史关联。
    genre 下的取值 action 挂在 m1 与别的工作区的 b 上。
    返回的都是 ID：删除后被删的 ORM 对象脱离会话，不能再读它的属性。
    """
    genre = add_facet(repo, "类型", "category")
    action = add_tag(repo, "动作", genre)
    director = add_facet(repo, "导演")
    nolan = add_tag(repo, "诺兰", director)
    wong = add_tag(repo, "王家卫", director)
    wong_early = add_legacy_tag(repo, "早期", wong)
    kubrick = add_tag(repo, "库布里克", director)
    spielberg = add_tag(repo, "斯皮尔伯格", director)
    m1 = add_file(repo, "movies/1.mkv", (action, nolan, wong))
    m2 = add_file(repo, "movies/2.mkv")
    link_legacy(repo, m2, wong_early)
    link_legacy(repo, m1, director)
    m3 = add_file(repo, "movies/3.mkv", (kubrick,))
    poster = add_file(repo, "movies/k.jpg", (kubrick,), type_="image")
    both = add_file(repo, "movies/both/x.mkv", (nolan,))
    s1 = add_file(repo, "series/1.mkv", (nolan,))
    outside = add_file(repo, "other/o.mkv", (nolan,))
    b = add_file(repo, "b.mkv", (action,), root=OTHER_WS)
    repo.session.commit()
    rows = {
        "genre": genre, "action": action, "director": director, "nolan": nolan,
        "wong": wong, "wong_early": wong_early, "kubrick": kubrick, "spielberg": spielberg,
        "m1": m1, "m2": m2, "m3": m3, "poster": poster, "both": both, "s1": s1, "outside": outside, "b": b,
    }
    return {key: int(row.id) for key, row in rows.items()}


async def _shared_libraries(repo: Repo, w: dict):
    """按 shared_world 的说明建好「电影」与「剧集」两个库。

    Returns:
        (电影库 DTO, 剧集库 DTO)
    """
    movies = await _create_scoped(repo, "电影", [f"{WS}/movies"], [w["genre"], w["director"]])
    series = await _create_scoped(repo, "剧集", [f"{WS}/series", f"{WS}/movies/both"], [w["director"]])
    return movies, series


class TestSharedFacetUnlink:
    """共用维度：只解除被删库范围内、且不在其他引用库范围内的关联。"""

    @pytest.mark.asyncio
    async def test_unlinks_only_files_owned_by_deleted_library(self, repo: Repo, shared_world):
        """共用维度上只属于被删库的关联解除；另一引用库范围内的、类型不在被删库收录范围的、库范围外的都保留。"""
        w = shared_world
        movies, series = await _shared_libraries(repo, w)
        files_before = _file_rows(repo)

        result = await library_api.delete_library(movies.id, repo=repo)

        # 独占维度 genre 连同 action 删除；wong 整棵子树因此失去全部关联，一并删除
        assert result == LibraryDeleteResultDTO(
            success=True,
            deleted_facet_ids=[w["genre"]],
            deleted_tag_ids=[w["genre"], w["action"], w["wong"], w["wong_early"]],
            unlinked_files=4,
        )
        assert _alive(repo, w["genre"], w["action"], w["wong"], w["wong_early"]) == [False] * 4
        assert _alive(repo, w["director"], w["nolan"], w["kubrick"], w["spielberg"]) == [True] * 4
        # m1 在电影范围内、不在剧集范围内：维度上的关联全部解除（含直接挂在维度上的历史关联）
        assert _linked_tags(repo, w["m1"]) == set()
        assert _linked_tags(repo, w["m2"]) == set()
        assert _linked_tags(repo, w["m3"]) == set()
        # 落在剧集范围里的、在电影范围外的、类型不是视频的：都保留
        assert _tag_links(repo, w["nolan"]) == {w["both"], w["s1"], w["outside"]}
        assert _tag_links(repo, w["kubrick"]) == {w["poster"]}
        assert _tag_links(repo, w["director"]) == set()
        assert _tag_links(repo, w["spielberg"]) == set()
        assert _linked_tags(repo, w["b"]) == set()
        assert _file_rows(repo) == files_before
        assert _library_facets(repo, series.id) == [w["director"]]

    @pytest.mark.asyncio
    async def test_other_library_types_limit_its_scope(self, repo: Repo):
        """另一引用库只收图片：它范围目录里的视频不受它保护，图片保留。"""
        director = add_facet(repo, "导演")
        nolan = add_tag(repo, "诺兰", director)
        video = add_file(repo, "a/1.mkv", (nolan,))
        image = add_file(repo, "a/1.jpg", (nolan,), type_="image")
        repo.session.commit()
        nolan_id, video_id, image_id = nolan.id, video.id, image.id
        movies = await _create_scoped(repo, "电影", [f"{WS}/a"], [director.id], ["video", "image"])
        await _create_scoped(repo, "剧照", [f"{WS}/a"], [director.id], ["image"])

        result = await library_api.delete_library(movies.id, repo=repo)

        assert result.deleted_tag_ids == [] and result.unlinked_files == 1
        assert _tag_links(repo, nolan_id) == {image_id}
        assert _linked_tags(repo, video_id) == set()

    @pytest.mark.asyncio
    async def test_value_with_links_elsewhere_or_empty_is_kept(self, repo: Repo, shared_world):
        """取值只是失去部分关联、或删除前就没有关联时都保留；清空的取值才删。"""
        w = shared_world
        movies, _ = await _shared_libraries(repo, w)

        plan = repo.plan_media_library_deletion(movies.id)

        assert plan.facet_ids == (w["genre"],) and plan.kept_facet_ids == (w["director"],)
        assert plan.cleared_value_ids == (w["wong"],)
        assert dict(plan.unlinks) == {
            w["director"]: (w["m1"],),
            w["nolan"]: (w["m1"],),
            w["wong"]: (w["m1"],),
            w["wong_early"]: (w["m2"],),
            w["kubrick"]: (w["m3"],),
        }
        assert w["kubrick"] not in plan.tag_ids and w["spielberg"] not in plan.tag_ids

    @pytest.mark.asyncio
    async def test_value_kept_when_descendant_linked_outside_scope(self, repo: Repo):
        """取值自身的关联全在被删库范围内，但它的历史子标签在范围外还有关联时，取值与子标签都保留。"""
        director = add_facet(repo, "导演")
        nolan = add_tag(repo, "诺兰", director)
        wong = add_tag(repo, "王家卫", director)
        early = add_legacy_tag(repo, "早期", wong)
        m1 = add_file(repo, "movies/1.mkv", (wong,))
        outside = add_file(repo, "other/o.mkv")
        link_legacy(repo, outside, early)
        add_file(repo, "series/1.mkv", (nolan,))
        repo.session.commit()
        director_id, wong_id, early_id, m1_id, outside_id = director.id, wong.id, early.id, m1.id, outside.id
        movies = await _create_scoped(repo, "电影", [f"{WS}/movies"], [director_id])
        await _create_scoped(repo, "剧集", [f"{WS}/series"], [director_id])

        plan = repo.plan_media_library_deletion(movies.id)
        assert plan.cleared_value_ids == ()
        assert dict(plan.unlinks) == {wong_id: (m1_id,)}

        result = await library_api.delete_library(movies.id, repo=repo)

        assert result.deleted_tag_ids == [] and result.unlinked_files == 1
        assert _alive(repo, wong_id, early_id) == [True, True]
        assert _tag_links(repo, early_id) == {outside_id}
        assert _linked_tags(repo, m1_id) == set()

    @pytest.mark.asyncio
    async def test_library_without_the_facet_does_not_protect(self, repo: Repo, shared_world):
        """范围覆盖文件、但不引用该共用维度的库不保护关联：只看仍引用这个维度的库。"""
        w = shared_world
        movies, _ = await _shared_libraries(repo, w)
        region = add_facet(repo, "地区", "category")
        repo.session.commit()
        region_id = region.id
        # 第三个库范围与「电影」重合，但只引用无关的维度「地区」
        await _create_scoped(repo, "收藏", [f"{WS}/movies"], [region_id])

        result = await library_api.delete_library(movies.id, repo=repo)

        assert result == LibraryDeleteResultDTO(
            success=True,
            deleted_facet_ids=[w["genre"]],
            deleted_tag_ids=[w["genre"], w["action"], w["wong"], w["wong_early"]],
            unlinked_files=4,
        )
        # m1 只落在「收藏」的范围里，「收藏」不引用导演维度，导演子树上的关联照样解除
        assert _linked_tags(repo, w["m1"]) == set()
        assert _linked_tags(repo, w["m2"]) == set()
        assert _alive(repo, w["wong"], w["wong_early"]) == [False, False]
        assert _tag_links(repo, w["nolan"]) == {w["both"], w["s1"], w["outside"]}
        assert _alive(repo, region_id) == [True]

    @pytest.mark.asyncio
    async def test_preview_matches_deletion(self, repo: Repo, shared_world):
        """预览与实际删除用同一份计划：维度、删掉的标签数与失去关联的文件数都一致。"""
        w = shared_world
        movies, _ = await _shared_libraries(repo, w)

        preview = await library_api.get_delete_preview(movies.id, repo=repo)
        result = await library_api.delete_library(movies.id, repo=repo)

        assert preview == LibraryDeletePreviewDTO(
            deleted_facets=[LibraryDeleteFacetDTO(id=w["genre"], name="类型", values=1)],
            kept_facets=[LibraryKeptFacetDTO(id=w["director"], name="导演")],
            deleted_values=3,
            unlinked_files=4,
        )
        assert [facet.id for facet in preview.deleted_facets] == result.deleted_facet_ids
        assert preview.deleted_values == len(result.deleted_tag_ids) - len(result.deleted_facet_ids)
        assert preview.unlinked_files == result.unlinked_files

    @pytest.mark.asyncio
    async def test_preview_matches_deletion_for_exclusive_facets(self, repo: Repo, world):
        """只有独占维度（含历史子标签、库范围外的关联）时，预览与实际删除也一致。"""
        w = world
        movies = await _create(repo, "电影", [w["director"], w["genre"], w["orphan"]])
        await _create(repo, "剧集", [w["studio"], w["director"]])

        preview = await library_api.get_delete_preview(movies.id, repo=repo)
        result = await library_api.delete_library(movies.id, repo=repo)

        assert [(facet.id, facet.values) for facet in preview.deleted_facets] == [(w["genre"], 2), (w["orphan"], 0)]
        assert [facet.id for facet in preview.kept_facets] == [w["director"]]
        assert result.deleted_facet_ids == [w["genre"], w["orphan"]]
        assert preview.deleted_values == len(result.deleted_tag_ids) - len(result.deleted_facet_ids) == 2
        assert preview.unlinked_files == result.unlinked_files == 2

    @pytest.mark.asyncio
    async def test_preview_does_not_touch_database(self, repo: Repo, shared_world):
        """预览只读：不留未提交的写入，标签、关联与库都原样，重复取结果相同。"""
        w = shared_world
        movies, _ = await _shared_libraries(repo, w)
        tags_before, links_before = tag_rows(repo), link_rows(repo)

        first = await library_api.get_delete_preview(movies.id, repo=repo)
        second = await library_api.get_delete_preview(movies.id, repo=repo)

        assert first == second
        assert not has_pending_writes(repo.session)
        assert (tag_rows(repo), link_rows(repo)) == (tags_before, links_before)
        assert repo.get_media_library(movies.id) is not None
        assert _library_facets(repo, movies.id) == [w["genre"], w["director"]]

    @pytest.mark.asyncio
    async def test_preview_of_missing_library_is_404(self, repo: Repo):
        """库不存在时预览返回 404。"""
        with pytest.raises(Exception) as error:
            await library_api.get_delete_preview(987654, repo=repo)
        assert getattr(error.value, "status_code", None) == 404
        assert repo.plan_media_library_deletion(987654) is None

    @pytest.mark.asyncio
    async def test_small_batches_unlink_every_file(self, repo: Repo, shared_world):
        """分批解除共用维度关联时每一批都删到（每批一个文件 ID）。"""
        w = shared_world
        movies, _ = await _shared_libraries(repo, w)
        repo.session.execute(FileTag.__table__.insert().values(file_id=w["m3"], tag_id=w["nolan"]))
        repo.session.commit()

        deletion = repo.delete_media_library(movies.id, batch_size=1)
        repo.session.commit()

        assert deletion.unlinked_files == 4
        assert _tag_links(repo, w["nolan"]) == {w["both"], w["s1"], w["outside"]}
        assert _linked_tags(repo, w["m3"]) == set()


class TestDeleteFacetTag:
    """在标签面板删除维度（连同全部取值）时，媒体库对它的引用随外键一并删除。"""

    @pytest.mark.asyncio
    async def test_deleting_facet_with_descendants_drops_library_references(self, repo: Repo, world):
        """descendants 模式删除维度：取值与关联删除，引用它的库的维度列表少一项。"""
        w = world
        movies = await _create(repo, "电影", [w["director"], w["genre"]])
        series = await _create(repo, "剧集", [w["studio"], w["director"]])

        result = await routes.delete_tags_atomic({"ids": [w["director"]], "mode": "descendants"}, repo=repo)

        assert result["deleted_ids"] == sorted([w["director"], w["nolan"]])
        assert _alive(repo, w["director"], w["nolan"]) == [False, False]
        assert not repo.session.execute(
            select(MediaLibraryFacet).where(MediaLibraryFacet.tag_id == w["director"])
        ).first()
        assert _library_facets(repo, movies.id) == [w["genre"]]
        assert _library_facets(repo, series.id) == [w["studio"]]
        assert _linked_tags(repo, w["a"]) == {w["action"], w["plain"]}
        listed = {library.id: library.facet_ids for library in await library_api.list_libraries(repo=repo)}
        assert listed == {movies.id: [w["genre"]], series.id: [w["studio"]]}
