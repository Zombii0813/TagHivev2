"""工作区数据包的合并规则：几台机器、几个工作区、几块盘来回换，标签都不能丢。"""

from __future__ import annotations

import json
import random
import shutil
import threading
from pathlib import Path

import pytest
from sqlalchemy import delete, select

from app.core.query_cache import tag_data_generation
from app.core.tag_manager import TagSpec
from app.db import Repo
from app.db.models import File, MediaLibraryFacet, MediaMeta, Tag, TagOrder
from app.db.session import get_session
from app.services import pack_format, pack_images, pack_state, workspace_pack
from app.services.workspace_pack import read_pack

from .test_workspace_pack import (  # noqa: F401  machines 是夹具
    Machine, _both_open, _copy, _files, _find_tag, _image, _overwrite, _pack, _shared_library, machines,
)


def _set_uid(machine: Machine, name: str, uid: str) -> None:
    """指定标签的标识：合并时留较小的那个，测试要能控制是哪一个。"""
    machine.edit(lambda repo: setattr(_find_tag(repo, name), "uid", uid))


def _forget(machine: Machine, file: Path) -> None:
    """文件从索引里消失，与监听到删除时一样；本来就没入库时什么也不做。"""
    def drop(repo: Repo) -> None:
        """删掉这一行。"""
        row = repo.get_file_by_path(file.as_posix())
        if row is not None:
            repo.delete_files([row.id])

    machine.edit(drop)


def _rename_tag(machine: Machine, old: str, new: str) -> None:
    """给标签改名。"""
    machine.edit(lambda repo: setattr(_find_tag(repo, old), "name", new))


# ---------------------------------------------------------------- 文件不在，不等于标签被清空


def test_swapping_disks_on_the_same_path(machines, tmp_path):
    """同一个盘符先后接两块盘：换回来的那块数据还在，不会被本机的空数据盖掉。"""
    first, _ = machines
    ws, other = tmp_path / "ws", tmp_path / "other"
    a, _ = _both_open(first, first, ws, "a.txt", "b.txt")
    _files(other, "别的.txt")
    away = tmp_path / "away"
    ws.rename(away)
    other.rename(ws)
    first.open(ws)
    first.scan(ws)
    first.save()
    ws.rename(other)
    away.rename(ws)
    first.open(ws)
    first.scan(ws)
    first.save()
    assert first.tags_of(a) == ["乙", "甲"]
    assert read_pack(_pack(ws)).state["files"]["a.txt"]["tags"]


def test_nested_workspace_comes_back(machines, tmp_path):
    """软件开着时嵌套的子工作区被移走又还原，它的文件标签还在。"""
    first, _ = machines
    parent = tmp_path / "ws"
    child = parent / "子"
    c, = _files(child, "c.txt")
    first.scan(parent)
    first.tag("全局")
    first.tag("子签", child)
    first.attach(c, "全局", "子签")
    first.open(parent, child)
    away = tmp_path / "away"
    child.rename(away)
    _forget(first, c)
    first.save()
    away.rename(child)
    first.scan(parent)
    first.save()
    assert first.tags_of(c) == ["全局", "子签"]
    assert read_pack(_pack(child)).state["files"]["c.txt"]["tags"]


def test_missing_files_elsewhere_do_not_clear_tags(machines, tmp_path):
    """另一台机器本地没有某些文件，不影响这台机器上它们的标签；主动清空标签则照样生效。"""
    first, second = machines
    ws = tmp_path / "ws"
    a, b = _both_open(first, second, ws, "a.txt", "b.txt")
    first.attach(b, "甲")
    first.save()
    away = tmp_path / "a.txt"
    a.rename(away)
    second.open(ws)
    second.edit(lambda repo: repo.detach_tag_from_files(
        [repo.get_file_by_path(b.as_posix()).id], _find_tag(repo, "甲").id,
    ))
    second.save()
    assert len(read_pack(_pack(ws)).state["files"]["a.txt"]["tags"]) == 2
    away.rename(a)
    first.open(ws)
    assert first.tags_of(a) == ["乙", "甲"] and first.tags_of(b) == []


def test_record_expires_once_nobody_has_the_file(machines, tmp_path, monkeypatch):
    """两台机器都没有了的文件：记录留一段时间，到期从数据包里去掉。"""
    first, second = machines
    ws = tmp_path / "ws"
    a, b = _both_open(first, first, ws, "a.txt", "b.txt")
    first.attach(b, "甲")
    first.save()
    a.rename(tmp_path / "gone.txt")
    second.open(ws)
    assert second.pending() == ["a.txt"]
    _forget(first, a)
    for machine in (first, second, first):
        machine.open(ws)
    assert "missing" in read_pack(_pack(ws)).state["files"]["a.txt"]
    monkeypatch.setattr(pack_state, "_MISSING_KEEP_SECONDS", -1)
    for machine in (first, second, first):
        machine.open(ws)
    assert list(read_pack(_pack(ws)).state["files"]) == ["b.txt"]


def test_file_moved_outside_the_app_keeps_its_tags(machines, tmp_path):
    """在资源管理器里跨目录移动文件，标签跟过去；另一台机器读到时也认得。"""
    first, second = machines
    ws = tmp_path / "ws"
    a, _ = _both_open(first, second, ws, "a.txt", "b.txt")
    target = ws / "新目录" / "a.txt"
    target.parent.mkdir()
    a.rename(target)
    first.scan(ws)
    if first.tags_of(a):
        _forget(first, a)
    first.save()
    assert first.tags_of(target) == ["乙", "甲"]
    second.open(ws)
    assert second.tags_of(target) == ["乙", "甲"]


def _hook(monkeypatch, target, name: str, action) -> None:
    """在某个方法第一次返回之后插入一个动作。"""
    real, calls = getattr(target, name), []

    def wrapper(*args, **options):
        """先照常执行，再做一次插入的动作。"""
        result = real(*args, **options)
        if not calls:
            calls.append(1)
            action()
        return result

    monkeypatch.setattr(target, name, wrapper)


@pytest.mark.parametrize("moment", ["prepare", "file_record"])
def test_file_vanishing_during_a_sync_keeps_its_tags(machines, tmp_path, monkeypatch, moment):
    """保存进行到一半时文件被挪走：标签、片名仍能找回来。"""
    first, _ = machines
    ws = tmp_path / "ws"
    a, b = _both_open(first, first, ws, "a.txt", "b.txt")
    first.attach(b, "乙")
    first.save()

    def drop(file: Path) -> None:
        """把文件挪进子目录，索引里旧的删掉、新的还没入库。"""
        (ws / "新").mkdir(exist_ok=True)
        file.rename(ws / "新" / file.name)
        with get_session() as session:
            repo = Repo(session)
            repo.delete_files([repo.get_file_by_path(file.as_posix()).id])
            session.commit()

    first.use()
    drop(a)
    target = pack_images.ImageReferences if moment == "prepare" else workspace_pack
    _hook(monkeypatch, target, moment, lambda: drop(b))
    for _ in range(3):
        first.save()
    first.scan(ws)
    first.save()
    assert first.tags_of(ws / "新/a.txt") == ["乙", "甲"] and first.tags_of(ws / "新/b.txt") == ["乙"]


def test_unsaved_edits_survive_a_move(machines, tmp_path):
    """刚改完标签、还没存进工作区，文件就被挪走：回来的是改过的，不是旧的。"""
    first, _ = machines
    ws = tmp_path / "ws"
    a, _ = _both_open(first, first, ws, "a.txt", "b.txt")

    def change(repo: Repo) -> None:
        """去掉一个标签，设片名和照片。"""
        row = repo.get_file_by_path(a.as_posix())
        repo.detach_tag_from_files([row.id], _find_tag(repo, "乙").id)
        repo.set_media_meta(row.id, {"title": "新片名", "year": 1999, "cover_mode": "thumbnail"})

    first.edit(change)
    target = ws / "新" / "a.txt"
    target.parent.mkdir()
    a.rename(target)
    _forget(first, a)
    first.scan(ws)
    first.save()
    assert first.tags_of(target) == ["甲"] and first.pending() == []
    with first.repo() as repo:
        row = repo.get_file_by_path(target.as_posix())
        meta = repo.get_media_meta_map([row.id])[row.id]
        assert (meta.title, meta.year) == ("新片名", 1999)


def test_outside_cover_unreadable_once_is_retried(machines, tmp_path, monkeypatch):
    """工作区以外的封面正被别的程序占用：这次不带，能读了以后补上。"""
    first, _ = machines
    ws = tmp_path / "ws"
    a, = _files(ws, "a.mkv")
    outside = tmp_path / "封面.png"
    outside.write_bytes(_image("red"))
    first.scan(ws)
    first.edit(lambda repo: repo.set_media_meta(
        repo.get_file_by_path(a.as_posix()).id, {"title": "片名", "cover_path": outside.as_posix()},
    ))
    real = pack_images.open_media

    def locked(path, *args, **options):
        """占用期间打不开。"""
        if Path(path) == outside:
            raise PermissionError(13, "被占用")
        return real(path, *args, **options)

    with monkeypatch.context() as patch:
        patch.setattr(pack_images, "open_media", locked)
        first.open(ws)
    assert "cover" not in read_pack(_pack(ws)).state["files"]["a.mkv"]
    first.open(ws)
    assert "image" in read_pack(_pack(ws)).state["files"]["a.mkv"]["cover"]


def test_waiting_tag_becomes_a_facet(machines, tmp_path):
    """还在等文件的记录用到的标签被改成浏览维度，文件到了以后照样能保存。"""
    first, second = machines
    ws = tmp_path / "ws"
    a, = _files(ws, "a.mkv")
    first.scan(ws)
    first.tag("主演")
    first.tag("其他")
    first.attach(a, "主演", "其他")
    first.open(ws)
    copy = _copy(ws, tmp_path / "copy")
    (copy / "a.mkv").rename(tmp_path / "later.mkv")
    second.open(copy)
    assert second.pending() == ["a.mkv"]
    second.edit(lambda repo: setattr(_find_tag(repo, "主演"), "facet_kind", "person"))
    (tmp_path / "later.mkv").rename(copy / "a.mkv")
    second.scan(copy)
    second.save()
    assert second.errors == [] and second.tags_of(copy / "a.mkv") == ["其他"]


# ---------------------------------------------------------------- 几个工作区共用的标签与媒体库


def test_tag_first_used_in_another_workspace_survives(machines, tmp_path):
    """没人用过的全局标签在一个工作区用上后，不会从其他工作区的数据包里消失。"""
    first, second = machines
    one, two, three = tmp_path / "one", tmp_path / "two", tmp_path / "three"
    a, = _files(one, "a.mkv")
    _files(two, "b.mkv")
    c, = _files(three, "c.mkv")
    for ws in (one, two):
        first.scan(ws)
    first.tag("评级")
    first.tag("四星", parent="评级")
    first.tag("类型")
    first.open(one, two)
    second.open(one, two)
    first.attach(a, "四星")
    first.tag("动作", parent="类型")
    first.attach(a, "动作")
    first.save()
    second.open(one, two)
    first.open(one, two)
    for machine in machines:
        assert machine.tags_of(a) == ["动作", "四星"]
        assert machine.tag_names() == ["动作", "四星", "类型", "评级"]
    # 只在对方没有的工作区里用上，也一样
    second.scan(three)
    second.tag("五星", parent="评级")
    second.open(one, two, three)
    first.open(one, two)
    second.attach(c, "五星")
    second.save()
    first.open(one, two)
    assert "五星" in first.tag_names()


def test_facet_deleted_where_other_workspaces_are_unknown(machines, tmp_path):
    """只有一个工作区的机器删掉媒体库连同维度，另一台机器上别的工作区还在用的取值不动。"""
    first, second = machines
    one, two = tmp_path / "one", tmp_path / "two"
    _, b = _shared_library(first, one, two)
    second.open(one)
    second.edit(lambda repo: repo.delete_media_library(repo.list_media_libraries()[0].id))
    second.save()
    first.open(one, two)
    assert first.libraries() == {"全部影片": [two.as_posix()]} and first.tags_of(b) == ["乙导"]
    with first.repo() as repo:
        facet = _find_tag(repo, "导演")
        assert facet.facet_kind == "person" and _find_tag(repo, "乙导").parent_id == facet.id


def test_global_tag_moved_into_a_workspace_elsewhere(machines, tmp_path):
    """另一台机器把全局标签挪进某个工作区，这台机器上别的工作区还在用的仍是全局标签。"""
    first, second = machines
    one, two = tmp_path / "one", tmp_path / "two"
    _files(one, "a.txt")
    c, = _files(two, "c.txt")
    first.scan(one)
    first.scan(two)
    first.tag("评级")
    first.open(one, two)
    second.open(one)
    first.attach(c, "评级")
    first.save()

    def move(repo: Repo) -> None:
        """挪到工作区标签下面。"""
        tag, above = _find_tag(repo, "评级"), _find_tag(repo, "归类")
        tag.parent_id, tag.workspace = above.id, above.workspace

    second.tag("归类", one)
    second.edit(move)
    second.save()
    first.open(one, two)
    with first.repo() as repo:
        assert _find_tag(repo, "评级").workspace is None
    assert first.tags_of(c) == ["评级"]
    assert read_pack(_pack(two)).state["files"]["c.txt"]["tags"]


def test_library_survives_losing_its_folder(machines, tmp_path):
    """媒体库的范围目录被删，库还在，另一台机器上的也还在。"""
    first, second = machines
    ws = tmp_path / "ws"
    a, _ = _files(ws, "电影/a.mkv", "b.mkv")
    first.scan(ws)
    first.tag("导演", facet_kind="person")
    first.tag("王", parent="导演")
    first.edit(lambda repo: repo.create_media_library(
        "库", [(ws / "电影").as_posix()], "poster", ["video"], None, [_find_tag(repo, "导演").id],
    ))
    first.open(ws)
    second.open(ws)
    first.edit(lambda repo: repo.drop_library_roots_within((ws / "电影").as_posix()))
    shutil.rmtree(ws / "电影")
    _forget(first, a)
    first.save()
    second.open(ws)
    assert second.libraries() == {"库": []} and second.tag_names() == ["导演", "王"]


def test_workspace_taken_out_of_a_library(machines, tmp_path):
    """把一个工作区移出媒体库、同时改了库的样式：两处改动在另一台机器上都生效。"""
    first, second = machines
    one, two = tmp_path / "one", tmp_path / "two"
    _shared_library(first, one, two)
    second.open(one, two)
    first.edit(lambda repo: repo.update_media_library(
        repo.list_media_libraries()[0].id, {"card_style": "frame"}, roots=[two.as_posix()],
    ))
    first.save()
    second.open(one, two)
    first.open(one, two)
    for machine in machines:
        assert machine.libraries() == {"全部影片": [two.as_posix()]}
        with machine.repo() as repo:
            assert repo.list_media_libraries()[0].card_style == "frame"


@pytest.mark.parametrize("smaller", ["影片", "电影"])
def test_two_local_libraries_become_one(machines, tmp_path, smaller):
    """对方改名后与本机另一个媒体库同名：合成一个，范围取并集。"""
    first, second = machines
    ws, other = tmp_path / "ws", tmp_path / "other"
    _files(ws, "x/a.mkv", "y/b.mkv")
    _files(other, "c.mkv")

    def create(name: str, *roots: Path):
        """建一个标识可控的媒体库。"""
        def change(repo: Repo) -> None:
            """写入媒体库。"""
            row = repo.create_media_library(name, [root.as_posix() for root in roots], "poster", ["video"], None, [])
            row.uid = "a" * 32 if name == smaller else "b" * 32
        return change

    first.scan(ws)
    first.edit(create("影片", ws / "x"))
    first.open(ws)
    second.open(ws)
    second.edit(create("电影", ws / "y", other))
    first.edit(lambda repo: setattr(repo.list_media_libraries()[0], "name", "电影"))
    first.save()
    second.open(ws)
    assert second.libraries() == {"电影": sorted(path.as_posix() for path in (ws / "x", ws / "y", other))}
    first.open(ws)
    assert first.libraries() == {"电影": [(ws / "x").as_posix(), (ws / "y").as_posix()]}


# ---------------------------------------------------------------- 同名标签合成一个


@pytest.mark.parametrize("renamed", [False, True])
def test_tags_added_under_the_old_identity(machines, tmp_path, renamed):
    """同名标签合成一个后，另一台机器还没读到就又用它加了标签：不丢。"""
    first, second = machines
    ws, copy = tmp_path / "ws", tmp_path / "copy"
    a, b = _files(ws, "a.txt", "b.txt")
    shutil.copytree(ws, copy)
    for machine, root, uid in ((first, ws, "b" * 32), (second, copy, "a" * 32)):
        machine.scan(root)
        machine.tag("甲", root)
        _set_uid(machine, "甲", uid)
    first.attach(a, "甲")
    first.open(ws)
    second.open(copy)
    shutil.copy2(_pack(ws), _pack(copy))
    second.open(copy)
    assert second.tag_names() == ["甲"]
    if renamed:
        _rename_tag(first, "甲", "甲改")
    first.attach(b, "甲改" if renamed else "甲")
    shutil.copy2(_pack(copy), _pack(ws))
    first.open(ws)
    name = "甲改" if renamed else "甲"
    assert first.tag_names() == [name] and first.tags_of(a) == [name] == first.tags_of(b)


@pytest.mark.parametrize("renamed", [False, True])
def test_identity_changed_by_another_workspace(machines, tmp_path, renamed):
    """读一个工作区时全局标签换了标识，另一个工作区里用原标识加的标签照样认得。"""
    first, second = machines
    third = Machine(tmp_path / "pc3", first.monkeypatch)
    one, two = tmp_path / "one", tmp_path / "two"
    _files(one, "a.txt")
    c, d = _files(two, "c.txt", "d.txt")
    first.scan(two)
    first.tag("评级")
    _set_uid(first, "评级", "b" * 32)
    first.attach(d, "评级")
    first.open(two)
    second.open(two)
    third.scan(one)
    third.tag("评级")
    _set_uid(third, "评级", "a" * 32)
    third.open(one)

    first.open(one)
    if renamed:
        _rename_tag(second, "评级", "评分")
    second.attach(c, "评分" if renamed else "评级")
    second.save()
    first.open(one, two)
    second.open(two)
    name = "评分" if renamed else "评级"
    for machine in (first, second):
        assert machine.errors == [] and machine.tags_of(c) == [name] == machine.tags_of(d)


def test_waiting_record_follows_a_new_identity(machines, tmp_path):
    """还在等文件的记录，用到的全局标签被另一个工作区换了标识：文件到了照样有标签。"""
    first, second = machines
    one, two = tmp_path / "one", tmp_path / "two"
    _files(one, "a.txt")
    c, = _files(two, "c.txt")
    first.scan(two)
    first.tag("评级")
    _set_uid(first, "评级", "b" * 32)
    first.attach(c, "评级")
    first.open(two)
    away = tmp_path / "c.txt"
    c.rename(away)
    second.open(two)
    assert second.pending() == ["c.txt"]
    third = Machine(tmp_path / "pc3", first.monkeypatch)
    third.scan(one)
    third.tag("评级")
    _set_uid(third, "评级", "a" * 32)
    third.open(one)
    second.open(one, two)
    away.rename(c)
    second.scan(two)
    second.save()
    assert second.tags_of(c) == ["评级"]
    assert read_pack(_pack(two)).state["files"]["c.txt"]["tags"] == ["a" * 32]


def test_new_facet_value_keeps_its_place(machines, tmp_path):
    """新建取值并拖到最前，到另一台机器后仍在最前，也不会反过来改掉这台机器的顺序。"""
    first, second = machines
    ws = tmp_path / "ws"
    _files(ws, "a.mkv")

    def order(*names: str):
        """写入共用的标签顺序。"""
        return lambda repo: repo.session.merge(TagOrder(
            workspace="", tag_uids=json.dumps([_find_tag(repo, name).uid for name in names]),
        ))

    def names(machine: Machine) -> list[str]:
        """读出共用的标签顺序。"""
        with machine.repo() as repo:
            by_uid = {tag.uid: tag.name for tag in repo.list_tags()}
            return [by_uid[uid] for uid in json.loads(repo.session.get(TagOrder, "").tag_uids)]

    first.scan(ws)
    first.tag("导演", facet_kind="person")
    for name in ("X", "Y"):
        first.tag(name, parent="导演")
    first.edit(lambda repo: repo.create_media_library("库", [ws.as_posix()], "poster", ["video"], None, [_find_tag(repo, "导演").id]))
    first.edit(order("导演", "Y", "X"))
    first.open(ws)
    second.open(ws)
    first.tag("N", parent="导演")
    first.edit(order("导演", "N", "Y", "X"))
    first.save()
    second.open(ws)
    first.open(ws)
    assert names(first) == ["导演", "N", "Y", "X"] == names(second)


def test_merged_values_leave_no_duplicate_in_the_order(machines, tmp_path):
    """两个本机都有的同名取值合成一个后，共用顺序里不留重复，之后仍能读写。"""
    first, second = machines
    ws = tmp_path / "ws"
    _files(ws, "a.mkv")
    first.scan(ws)
    first.tag("导演", facet_kind="person")
    first.tag("王加卫", parent="导演")
    first.edit(lambda repo: repo.create_media_library("库", [ws.as_posix()], "poster", ["video"], None, [_find_tag(repo, "导演").id]))
    first.open(ws)
    second.open(ws)
    _rename_tag(first, "王加卫", "王家卫")
    first.save()
    second.tag("王家卫", parent="导演")
    second.edit(lambda repo: repo.session.merge(TagOrder(
        workspace="", tag_uids=json.dumps([_find_tag(repo, name).uid for name in ("导演", "王家卫", "王加卫")]),
    )))
    second.open(ws)
    first.open(ws)
    assert second.errors == [] == first.errors and first.tag_names() == ["导演", "王家卫"] == second.tag_names()


# ---------------------------------------------------------------- 几份数据包里新旧不一


def _two_workspaces(machine: Machine, tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    """两个工作区各一个文件，都扫描过。"""
    one, two = tmp_path / "one", tmp_path / "two"
    a, = _files(one, "a.txt")
    c, = _files(two, "c.txt")
    machine.scan(one)
    machine.scan(two)
    return one, two, a, c


def _move_tag(machine: Machine, name: str, parent: str | None, workspace: Path | None) -> None:
    """换父级并改作用域，与接口的做法一致。"""
    def change(repo: Repo) -> None:
        """写入新的父标签与作用域。"""
        tag = _find_tag(repo, name)
        tag.parent_id = _find_tag(repo, parent).id if parent else None
        repo.move_subtree_to_scope(tag.id, workspace.as_posix() if workspace else None)

    machine.edit(change)


def test_tag_moved_into_a_workspace_and_still_used_in_another(machines, tmp_path):
    """只有一个工作区的机器把全局标签挪进去，之后又打开还用着它的另一个：两边都不丢，也不多出一个。"""
    first, second = machines
    one, two, a, c = _two_workspaces(first, tmp_path)
    first.tag("评级")
    first.attach(a, "评级")
    first.attach(c, "评级")
    first.open(one, two)
    second.open(two)
    second.tag("归类", two)
    _move_tag(second, "评级", "归类", two)
    second.save()
    for machine in (second, first, second, first):
        machine.open(one, two)
    for machine in machines:
        assert machine.tags_of(a) == ["评级"] == machine.tags_of(c)
        assert machine.tag_names() == ["归类", "评级"] and machine.errors == []


@pytest.mark.parametrize("copied", [False, True])
def test_workspace_tag_becomes_a_facet(machines, tmp_path, copied):
    """工作区标签设为浏览维度（自动变成全局）：另一台机器只有一个维度，取值都在它下面。"""
    first, second = machines
    one, two, a, c = _two_workspaces(first, tmp_path)
    if copied:
        first.tag("导演", one)
        first.open(one)
        shutil.rmtree(two)
        _copy(one, two)
        c = two / "a.txt"
        first.open(one, two)
    else:
        first.tag("导演", one)
        first.open(one, two)
    second.open(one, two)

    def become_facet(repo: Repo) -> None:
        """把 one 里的那个设为维度，建取值并加给另一个工作区的文件。"""
        tag = repo.session.execute(select(Tag).where(Tag.name == "导演", Tag.workspace == one.as_posix())).scalars().one()
        repo.move_subtree_to_scope(tag.id, None)
        tag.facet_kind = "category"
        value = repo.create_tag(TagSpec(name="王"), workspace=None, parent_id=tag.id)
        repo.create_media_library("库", [one.as_posix(), two.as_posix()], "poster", ["video"], None, [tag.id])
        repo.attach_tags_to_files([repo.get_file_by_path(c.as_posix()).id], [value.id])

    first.edit(become_facet)
    first.save()
    for machine in (second, first, second):
        machine.open(one, two)
    for machine in machines:
        assert machine.tags_of(c) == ["王"] and machine.errors == []
        with machine.repo() as repo:
            facets = [tag for tag in repo.list_tags() if tag.facet_kind]
            assert [tag.name for tag in facets] == ["导演"] and _find_tag(repo, "王").parent_id == facets[0].id
            assert repo.get_library_facets_map([1])[1] == [facets[0].id]
            assert sum(tag.name == "导演" for tag in repo.list_tags()) == (2 if copied else 1)


def test_old_name_reused_by_a_new_tag(machines, tmp_path):
    """全局标签改名后，又用原名新建了一个：另一台机器不会把它们当成同一个。"""
    first, second = machines
    one, two, a, c = _two_workspaces(first, tmp_path)
    first.tag("待看")
    first.attach(c, "待看")
    first.open(one, two)
    second.open(one, two)
    _rename_tag(first, "待看", "已看")
    first.save()
    first.tag("待看")
    first.attach(a, "待看")
    first.save()
    second.open(one, two)
    first.open(one, two)
    for machine in machines:
        assert machine.tags_of(a) == ["待看"] and machine.tags_of(c) == ["已看"]


def test_newer_name_wins_where_the_tag_is_first_used(machines, tmp_path):
    """改名后的全局标签第一次用在某个工作区：没读到改名的机器打开它，采用新名字，不改回去。"""
    first, second = machines
    one, two, a, c = _two_workspaces(first, tmp_path)
    first.tag("评级")
    first.attach(c, "评级")
    first.open(one, two)
    second.open(one, two)
    _rename_tag(first, "评级", "评分")
    first.attach(a, "评分")
    first.save()
    second.open(one)
    assert second.tags_of(a) == ["评分"]
    first.open(one, two)
    second.open(one, two)
    for machine in machines:
        assert machine.tags_of(a) == ["评分"] == machine.tags_of(c) and "评级" not in machine.tag_names()


def test_cancelled_facet_used_as_a_plain_tag(machines, tmp_path):
    """维度取消后当普通标签加给另一个工作区的文件：换机器后标签还在。"""
    first, second = machines
    one, two, a, _ = _two_workspaces(first, tmp_path)
    first.tag("系列", facet_kind="category")
    first.edit(lambda repo: repo.create_media_library("库", [two.as_posix()], "poster", ["video"], None, [_find_tag(repo, "系列").id]))
    first.open(one, two)
    second.open(one, two)

    def cancel(repo: Repo) -> None:
        """取消维度，并从媒体库里去掉。"""
        _find_tag(repo, "系列").facet_kind = None
        repo.update_media_library(1, {}, [])

    first.edit(cancel)
    first.save()
    first.attach(a, "系列")
    first.save()
    second.open(one, two)
    first.open(one, two)
    for machine in machines:
        assert machine.tags_of(a) == ["系列"] and machine.errors == []


@pytest.mark.parametrize("deleted_by_editor", [False, True])
def test_deleted_tag_does_not_come_back(machines, tmp_path, deleted_by_editor):
    """只打开部分工作区时改过的全局标签，之后被删：不会因为别的工作区里还是旧样子而复活。"""
    first, second = machines
    one, two, a, c = _two_workspaces(first, tmp_path)
    first.tag("评级")
    first.attach(a, "评级")
    first.attach(c, "评级")
    first.open(one, two)
    second.open(one, two)
    recolor = lambda repo: setattr(_find_tag(repo, "评级"), "color", "#123456")  # noqa: E731
    remove = lambda repo: repo.delete_tag(_find_tag(repo, "评级").id)  # noqa: E731
    if deleted_by_editor:
        first.edit(recolor)
        first.save()
        second.open(two)
        second.edit(remove)
        second.save()
    else:
        second.open(two)
        second.edit(recolor)
        second.save()
        first.open(one, two)
        first.edit(remove)
        first.save()
    for machine in (second, first, second):
        machine.open(one, two)
    assert first.tag_names() == [] == second.tag_names()


def test_file_tagged_right_after_being_moved(machines, tmp_path):
    """文件在应用外换了目录，旧记录还没清理就先加了标签、还存过一次：原有标签一样跟过去。"""
    first, _ = machines
    ws = tmp_path / "ws"
    a, _ = _both_open(first, first, ws, "a.txt", "b.txt")
    first.tag("丙", ws)
    target = ws / "新" / "a.txt"
    target.parent.mkdir()
    shutil.copy2(a, target)
    first.scan(ws)
    first.attach(target, "丙")
    first.save()
    a.unlink()
    _forget(first, a)
    first.save()
    assert first.tags_of(target) == ["丙", "乙", "甲"] and first.pending() == []


def test_move_already_handled_elsewhere(machines, tmp_path):
    """另一台机器挪了文件又去掉一个标签：这台机器看到旧文件消失时，不会把去掉的标签加回来。"""
    first, second = machines
    ws, copy = tmp_path / "ws", tmp_path / "copy"
    a, _ = _both_open(first, first, ws, "a.txt", "b.txt")
    _copy(ws, copy)
    second.open(copy)
    target = ws / "新" / "a.txt"
    target.parent.mkdir()
    a.rename(target)
    _forget(first, a)
    first.scan(ws)
    first.save()
    first.edit(lambda repo: repo.detach_tag_from_files([repo.get_file_by_path(target.as_posix()).id], _find_tag(repo, "甲").id))
    first.save()
    shutil.copy2(_pack(ws), _pack(copy))
    second.open(copy)
    (copy / "新").mkdir()
    (copy / "a.txt").rename(copy / "新/a.txt")
    second.scan(copy)
    second.save()
    assert second.tags_of(copy / "新/a.txt") == ["乙"] and second.pending() == []


# ---------------------------------------------------------------- 同时写、断网、大图


def test_unreachable_drive_does_not_stop_saving(machines, tmp_path, monkeypatch):
    """网络盘报错时跳过它，其余工作区照常保存。"""
    first, _ = machines
    bad, good = tmp_path / "bad", tmp_path / "good"
    for ws in (bad, good):
        _files(ws, "a.txt")
        first.scan(ws)
        first.tag(ws.name, ws)
    first.use()
    first.service.open("client", [str(bad), str(good)])
    real = Path.is_dir

    def is_dir(path: Path, **options) -> bool:
        """访问坏掉的盘时报网络错误。"""
        if path == bad:
            raise OSError(22, "指定的网络名不再可用", str(path), 64)
        return real(path, **options)

    monkeypatch.setattr(Path, "is_dir", is_dir)
    first.service.sync_opened()
    assert _pack(good).is_file() and not _pack(bad).exists()


def test_pack_changed_just_before_writing(machines, tmp_path, monkeypatch):
    """正要写时另一台机器刚好保存：先读入对方的，再把两边合起来写。"""
    first, second = machines
    ws = tmp_path / "ws"
    a, b = _both_open(first, second, ws, "a.txt", "b.txt")
    old = _pack(ws).read_bytes()
    second.attach(b, "甲")
    second.save()
    theirs = _pack(ws).read_bytes()
    _overwrite(_pack(ws), old)
    first.open(ws)
    first.tag("丙", ws)
    first.attach(a, "丙")
    real, calls = pack_format.save, []

    def save(*args) -> bool:
        """正要写的那一刻，对方的数据包到了。"""
        if not calls:
            calls.append(1)
            _overwrite(_pack(ws), theirs)
        return real(*args)

    monkeypatch.setattr(pack_format, "save", save)
    first.save()
    assert first.tags_of(a) == ["丙", "乙", "甲"] and first.tags_of(b) == ["甲"]
    second.open(ws)
    assert second.tags_of(a) == ["丙", "乙", "甲"] and second.tags_of(b) == ["甲"]


def test_file_details_alone_are_not_rewritten(machines, tmp_path):
    """两台机器记录的文件大小、修改时间不同，不会来回重写数据包。"""
    first, second = machines
    ws = tmp_path / "ws"
    a, _ = _both_open(first, second, ws, "a.txt", "b.txt")
    second.edit(lambda repo: setattr(repo.get_file_by_path(a.as_posix()), "modified_at", 12345.0))
    before = _pack(ws).read_bytes()
    second.save()
    first.open(ws)
    assert _pack(ws).read_bytes() == before


def test_outside_covers_are_computed_once(machines, tmp_path, monkeypatch):
    """工作区以外的封面只读一次：重启后不再重算，换了图片才重算。"""
    first, _ = machines
    ws = tmp_path / "ws"
    a, = _files(ws, "a.mkv")
    outside = tmp_path / "封面.png"
    outside.write_bytes(_image("red"))
    first.scan(ws)
    first.edit(lambda repo: repo.set_media_meta(repo.get_file_by_path(a.as_posix()).id, {"cover_path": outside.as_posix()}))
    computed: list[Path] = []
    real = pack_images.ImageReferences._compute
    monkeypatch.setattr(
        pack_images.ImageReferences, "_compute", staticmethod(lambda source: computed.append(source) or real(source)),
    )
    first.open(ws)
    assert computed == [outside]
    first.service._images = pack_images.ImageReferences()
    first.open(ws)
    assert computed == [outside]
    outside.write_bytes(_image("blue", 50))
    first.service._images = pack_images.ImageReferences()
    first.open(ws)
    assert computed == [outside, outside]


def test_opening_does_not_wait_for_a_running_sync(machines, tmp_path):
    """正在读写一个很大的数据包时，登记工作区不用等它结束。"""
    first, _ = machines
    ws = tmp_path / "ws"
    _files(ws, "a.txt")
    first.use()
    with first.service._sync_lock:
        done = threading.Event()
        threading.Thread(target=lambda: (first.service.open("client", [str(ws)]), first.service.close("client"), done.set())).start()
        assert done.wait(5)


def test_unrelated_writes_do_not_trigger_a_check(machines, tmp_path):
    """补探测时长这类写入不触发核对；改标签、增删或移动文件才触发。"""
    first, _ = machines
    ws = tmp_path / "ws"
    a, _ = _files(ws, "a.mkv", "b.mkv")
    first.scan(ws)
    first.tag("甲", ws)

    def triggers(change) -> bool:
        """这个改动会不会触发核对。"""
        before = tag_data_generation()
        with get_session() as session:
            change(Repo(session))
            session.commit()
        return tag_data_generation() != before

    def file_of(repo: Repo) -> File:
        """测试用的文件。"""
        return repo.get_file_by_path(a.as_posix())

    assert not triggers(lambda repo: setattr(file_of(repo), "duration", 12.5))
    assert triggers(lambda repo: repo.attach_tags_to_files([file_of(repo).id], [_find_tag(repo, "甲").id]))
    assert triggers(lambda repo: setattr(_find_tag(repo, "甲"), "color", "#111111"))
    assert triggers(lambda repo: setattr(file_of(repo), "path", (ws / "c.mkv").as_posix()))
    assert triggers(lambda repo: repo.delete_files([repo.get_file_by_path((ws / "c.mkv").as_posix()).id]))


# ---------------------------------------------------------------- 随机操作


def _snapshot(machine: Machine, workspaces: list[Path]) -> dict[str, object]:
    """一台机器上用户看得到的内容，不含标识；先扫描，跟上文件的移动。"""
    for ws in workspaces:
        machine.scan(ws)
    machine.save()
    with machine.repo() as repo:
        tags = {tag.id: tag for tag in repo.list_tags()}

        def place(tag: Tag) -> str:
            """标签在树里的位置。"""
            above = tags.get(tag.parent_id)
            return f"{place(above) if above is not None else tag.workspace or ''}/{tag.name}"

        rows = repo.session.execute(select(File)).scalars().all()
        libraries = repo.list_media_libraries()
        roots = repo.get_library_roots_map(row.id for row in libraries)
        titles = dict(repo.session.execute(select(MediaMeta.file_id, MediaMeta.title)).all())
        return {
            "tags": sorted((place(tag), tag.color, tag.facet_kind) for tag in tags.values()),
            "files": {row.path: (sorted(place(tag) for tag in row.tags), titles.get(row.id)) for row in rows},
            "libraries": {row.name: (row.card_style, sorted(Path(root).as_posix() for root in roots[row.id])) for row in libraries},
        }


def _random_change(rng: random.Random, machine: Machine, workspaces: list[Path], files: list[Path], serial: list[int]) -> None:
    """随便改一处。"""
    def change(repo: Repo) -> None:
        """按随机数选一种操作。"""
        session = repo.session
        plain = [tag for tag in repo.list_tags() if not tag.facet_kind]
        libraries = repo.list_media_libraries()
        row = repo.get_file_by_path(rng.choice(files).as_posix())
        if row is None:
            return  # 另一台机器刚把它挪走，这台还没扫描
        kind = rng.choice(("new", "new", "attach", "attach", "attach", "detach", "delete", "rename", "color", "title", "library", "roots", "style", "parent", "parent", "facet", "merge", "move", "remove"))
        serial[0] += 1
        if kind == "new":
            above = rng.choice([None, *(tag for tag in repo.list_tags() if tag.parent_id is None or tag.parent_id in {item.id for item in plain})])
            scope = above.workspace if above is not None else rng.choice([None, *(ws.as_posix() for ws in workspaces)])
            repo.create_tag(TagSpec(name=f"标签{serial[0]}"), workspace=scope, parent_id=above.id if above is not None else None)
        elif kind == "attach" and plain:
            usable = [tag for tag in plain if tag.workspace is None or row.path.startswith(tag.workspace + "/")]
            if usable:
                repo.attach_tags_to_files([row.id], [rng.choice(usable).id])
        elif kind == "detach" and row.tags:
            repo.detach_tag_from_files([row.id], rng.choice(row.tags).id)
        elif kind == "delete" and plain and rng.random() < 0.5:
            leaves = [tag for tag in plain if not any(other.parent_id == tag.id for other in plain)]
            repo.delete_tag(rng.choice(leaves).id)
        elif kind == "rename" and plain:
            rng.choice(plain).name = f"改名{serial[0]}"
        elif kind == "color" and plain:
            rng.choice(plain).color = f"#{rng.randrange(1 << 24):06x}"
        elif kind == "parent" and plain:
            tag, above = rng.choice(plain), rng.choice([None, *plain])
            below = {tag.id, *session.execute(repo._descendant_ids_select(tag.id)).scalars()}
            scope = above.workspace if above is not None else tag.workspace
            taken = any(other.name == tag.name and other.parent_id == (above.id if above else None) for other in plain)
            in_facet = above is not None and above.parent_id is not None and above.parent_id not in {item.id for item in plain}
            outside = scope is not None and repo.count_subtree_files_outside(tag.id, scope)
            if (above is None or above.id not in below) and not taken and not in_facet and not outside and tag.parent_id != (above.id if above else None):
                tag.parent_id = above.id if above is not None else None
                repo.move_subtree_to_scope(tag.id, scope)
        elif kind == "facet":
            facets = [tag for tag in repo.list_tags() if tag.facet_kind]
            fresh = [tag for tag in plain if tag.parent_id is None and not tag.files and not any(other.parent_id == tag.id for other in plain)]
            if facets and rng.random() < 0.4:
                facet = rng.choice(facets)
                facet.facet_kind = None
                session.execute(delete(MediaLibraryFacet).where(MediaLibraryFacet.tag_id == facet.id))
            elif fresh:
                facet = rng.choice(fresh)
                repo.move_subtree_to_scope(facet.id, None)
                facet.facet_kind = "category"
        elif kind == "merge" and len(plain) > 1:
            source, target = rng.sample(plain, 2)
            try:
                repo.merge_tags(source.id, target.id)
            except ValueError:
                pass  # 作用域不同，或一个在另一个下面：界面上也不让合并
        elif kind == "move":
            # 在应用里改名或换目录：数据库里还是同一行
            old = Path(row.path)
            root = next(ws for ws in workspaces if ws in old.parents)
            new = old.with_name(f"文件{serial[0]}.mkv") if rng.random() < 0.5 else root / f"移到{serial[0]}" / old.name
            new.parent.mkdir(exist_ok=True)
            old.rename(new)
            row.path, row.name = new.as_posix(), new.name
            files[files.index(old)] = new
        elif kind == "remove" and len(files) > 4:
            Path(row.path).unlink()
            files.remove(Path(row.path))
            repo.delete_files([row.id], by_user=True)
        elif kind == "title":
            repo.set_media_meta(row.id, {"title": f"片名{serial[0]}"})
        elif kind == "library" and len(libraries) < 3:
            facet = repo.create_tag(TagSpec(name=f"维度{serial[0]}"))
            facet.facet_kind = "category"
            session.flush()
            chosen = rng.sample(workspaces, rng.randint(1, len(workspaces)))
            repo.create_media_library(f"库{serial[0]}", [ws.as_posix() for ws in chosen], "poster", ["video"], None, [facet.id])
        elif kind == "roots" and libraries:
            chosen = rng.sample(workspaces, rng.randint(1, len(workspaces)))
            repo.update_media_library(rng.choice(libraries).id, {}, roots=[ws.as_posix() for ws in chosen])
        elif kind == "style" and libraries:
            repo.update_media_library(rng.choice(libraries).id, {"card_style": rng.choice(["poster", "frame", "square"])})

    if rng.random() < 0.08:
        # 复制出一份完全相同的
        source = rng.choice(files)
        root = next(ws for ws in workspaces if ws in source.parents)
        twin = root / f"副本{serial[0]}" / source.name
        twin.parent.mkdir(exist_ok=True)
        if not twin.exists():
            shutil.copy2(source, twin)
            files.append(twin)
            machine.scan(root)
    if rng.random() < 0.06:
        # 在资源管理器里把文件挪到另一个目录，监听到之后扫描
        index = rng.randrange(len(files))
        old = files[index]
        root = next(ws for ws in workspaces if ws in old.parents)
        files[index] = root / f"目录{serial[0]}" / old.name
        files[index].parent.mkdir()
        old.rename(files[index])
        _forget(machine, old)
        machine.scan(root)
    machine.edit(change)


@pytest.mark.parametrize("seed", range(4))
def test_taking_turns_gives_identical_machines(machines, tmp_path, seed):
    """两台机器轮流用（每次先打开再改）：不论改了什么，换机后看到的都与上一台完全相同。"""
    rng, serial = random.Random(seed), [0]
    workspaces = [tmp_path / "one", tmp_path / "two"]
    files = [path for ws in workspaces for path in _files(ws, "a.mkv", "b.mkv", "c/d.mkv")]
    for machine in machines:
        for ws in workspaces:
            machine.scan(ws)
    machines[0].open(*workspaces)
    for turn in range(8):
        machine, other = machines[turn % 2], machines[1 - turn % 2]
        for _ in range(rng.randint(1, 5)):
            _random_change(rng, machine, workspaces, files, serial)
            if rng.random() < 0.5:
                machine.save()
        machine.save()
        expected = _snapshot(machine, workspaces)
        other.open(*workspaces)
        assert _snapshot(other, workspaces) == expected, f"第 {turn} 轮"
        assert machine.errors == [] == other.errors


@pytest.mark.parametrize("seed", range(4))
def test_editing_at_the_same_time_settles_down(machines, tmp_path, seed):
    """两台机器同时改：互相打开几次后两边一致，之后不再改写数据包。"""
    rng, serial = random.Random(100 + seed), [0]
    workspaces = [tmp_path / "one", tmp_path / "two"]
    files = [path for ws in workspaces for path in _files(ws, "a.mkv", "b.mkv", "c/d.mkv")]
    for machine in machines:
        for ws in workspaces:
            machine.scan(ws)
        machine.open(*workspaces)
    for turn in range(4):
        for machine in machines:
            for _ in range(rng.randint(1, 5)):
                _random_change(rng, machine, workspaces, files, serial)
        for machine in (*machines, *machines, *machines):
            machine.open(*workspaces)
        packs = [_pack(ws).read_bytes() for ws in workspaces if _pack(ws).exists()]
        for machine in machines:
            machine.open(*workspaces)
        assert [_pack(ws).read_bytes() for ws in workspaces if _pack(ws).exists()] == packs, f"第 {turn} 轮还在改写"
        left, right = (_snapshot(machine, workspaces) for machine in machines)
        assert left == right, f"第 {turn} 轮"
        assert machines[0].errors == [] == machines[1].errors


@pytest.mark.parametrize("seed", range(4))
def test_opening_only_some_workspaces(machines, tmp_path, seed):
    """有时只打开其中一个工作区：最后都打开时两边一致，不再改写，也没有同名的重复标签。"""
    rng, serial = random.Random(200 + seed), [0]
    workspaces = [tmp_path / "one", tmp_path / "two"]
    files = [path for ws in workspaces for path in _files(ws, "a.mkv", "b.mkv", "c/d.mkv")]
    for machine in machines:
        for ws in workspaces:
            machine.scan(ws)
        machine.open(*workspaces)
    for turn in range(6):
        for machine in machines:
            chosen = rng.choice([workspaces, workspaces[:1], workspaces[1:]])
            machine.open(*chosen)
            reachable = [path for path in files if any(ws in path.parents for ws in chosen)]
            for _ in range(rng.randint(1, 4)):
                moving = list(reachable)
                _random_change(rng, machine, chosen, moving, serial)
                files = [path for path in files if path not in reachable] + moving
                reachable = moving
            machine.save()
        for machine in (*machines, *machines, *machines):
            machine.open(*workspaces)
        left, right = (_snapshot(machine, workspaces) for machine in machines)
        for machine in machines:
            machine.open(*workspaces)
        packs = [_pack(ws).read_bytes() for ws in workspaces if _pack(ws).exists()]
        for machine in machines:
            machine.open(*workspaces)
        assert [_pack(ws).read_bytes() for ws in workspaces if _pack(ws).exists()] == packs, f"第 {turn} 轮还在改写"
        assert left == right, f"第 {turn} 轮"
        assert len({item[0] for item in left["tags"]}) == len(left["tags"])
        assert machines[0].errors == [] == machines[1].errors
