"""工作区数据包的合并规则（续）：删除、合并标签、改名改回、副本、数据包与文件先后到达。"""

from __future__ import annotations

import shutil
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from app.core.tag_manager import TagSpec
from app.db import Repo
from app.db.models import File, MediaLibrary, Tag
from app.services.workspace_pack import PACK_FILE, read_pack

from .test_workspace_pack import (  # noqa: F401  machines 是夹具
    Machine, _both_open, _copy, _files, _find_tag, _pack, _shared_library, machines,
)
from .test_workspace_pack_merge import _forget, _move_tag, _rename_tag, _two_workspaces


def _client() -> TestClient:
    """只挂接口的应用，不启动后台线程。"""
    from app.api.file_import import router as import_router
    from app.api.routes import router

    app = FastAPI()
    app.include_router(router)
    app.include_router(import_router)
    return TestClient(app)


def _age(machine: Machine, days: int = 2) -> None:
    """让已有的文件看起来早就入库了。"""
    machine.edit(lambda repo: repo.session.execute(update(File).values(created_at=datetime.utcnow() - timedelta(days=days))))


def _detach(machine: Machine, file: Path, name: str) -> None:
    """去掉文件上的一个标签。"""
    machine.edit(lambda repo: repo.detach_tag_from_files(
        [repo.get_file_by_path(file.as_posix()).id], _find_tag(repo, name).id,
    ))


def _merge(machine: Machine, source: str, target: str) -> None:
    """把一个标签合并到另一个。"""
    machine.edit(lambda repo: repo.merge_tags(_find_tag(repo, source).id, _find_tag(repo, target).id))


def _twins(root: Path) -> tuple[Path, Path]:
    """两份名称、大小、修改时间都相同的文件。"""
    one, = _files(root, "下载/a.mkv")
    two = root / "电影" / "a.mkv"
    two.parent.mkdir()
    shutil.copy2(one, two)
    return one, two


# ---------------------------------------------------------------- 在应用里删除、复制、浏览


@pytest.mark.parametrize("whole_folder", [False, True])
def test_deleting_a_duplicate_leaves_the_other_alone(machines, tmp_path, monkeypatch, whole_folder):
    """删掉重复文件中的一份，它的标签不会跑到留下的那份上；从回收站还原后标签还在。"""
    first, _ = machines
    ws, trash = tmp_path / "ws", tmp_path / "trash"
    one, two = _twins(ws)
    first.scan(ws)
    first.tag("重复", ws)
    first.attach(one, "重复")
    first.open(ws)
    monkeypatch.setattr("app.api.routes.trash_path", lambda path: shutil.move(str(path), str(trash)))
    client = _client()
    if whole_folder:
        response = client.post("/api/folders/delete", json={"root_path": str(ws), "folder_path": str(one.parent)})
    else:
        with first.repo() as repo:
            file_id = repo.get_file_by_path(one.as_posix()).id
        response = client.delete(f"/api/files/{file_id}")
    assert response.status_code == 200, response.text
    first.save()
    assert first.tags_of(two) == [] and first.pending() == ["下载/a.mkv"]
    shutil.move(str(trash), str(one.parent if whole_folder else one))
    first.scan(ws)
    first.save()
    assert first.tags_of(one) == ["重复"] and first.tags_of(two) == []


def test_pack_file_stays_out_of_sight(machines, tmp_path):
    """目录树、资源管理器看不到数据包；粘贴、复制用过的工作区文件夹时不带上它。"""
    first, _ = machines
    ws, other = tmp_path / "ws", tmp_path / "other"
    _both_open(first, first, ws, "图/a.txt", "b.txt")
    _files(other, "c.txt")
    first.scan(other)
    client = _client()
    tree = client.get("/api/folders/tree", params={"root": str(ws)}).json()
    assert ".taghive" not in str(tree) and "图" in str(tree)
    contents = client.get("/api/folders/contents", params={"path": str(ws), "include_dirs": True}).json()
    assert [item["name"] for item in contents["dirs"]] == ["图"]
    assert client.get("/api/folders/info", params={"path": str(ws)}).json()["dir_count"] == 1

    plan = client.post("/api/files/import/plan", json={"sources": [str(ws)], "workspaces": []}).json()
    assert ".taghive" not in str(plan) and "ws/图" in str(plan)
    plan = client.post("/api/files/import/plan", json={"sources": [str(item) for item in ws.iterdir()], "workspaces": []}).json()
    assert ".taghive" not in str(plan) and plan["unreadable"] == 0 and len(plan["items"]) == 2
    response = client.post("/api/folders/copy", json={"source_path": str(ws), "target_dir": str(other)})
    assert response.status_code == 200, response.text
    assert sorted(item["name"] for item in response.json()["files"]) == ["a.txt", "b.txt"]
    assert not (other / "ws" / PACK_FILE).exists()


def test_interface_is_told_when_tags_come_back(machines, tmp_path):
    """文件在应用外挪了目录：标签补回后通知界面，不当成读入了别处的数据。"""
    first, _ = machines
    ws = tmp_path / "ws"
    a, _ = _both_open(first, first, ws, "a.txt", "b.txt")
    told: list[str] = []
    first.service.on_attached = told.append
    first.loaded.clear()
    target = ws / "新" / "a.txt"
    target.parent.mkdir()
    a.rename(target)
    _forget(first, a)
    first.scan(ws)
    first.save()
    assert first.tags_of(target) == ["乙", "甲"]
    assert told == [ws.as_posix()] and first.loaded == []
    first.save()
    assert len(told) == 1


# ---------------------------------------------------------------- 合并标签


def test_merging_tags_covers_missing_files(machines, tmp_path):
    """文件暂时不在时把它的标签并进另一个：文件回来带的是新标签，不管记录有没有来得及整理。"""
    first, _ = machines
    ws = tmp_path / "ws"
    a, b = _both_open(first, first, ws, "a.txt", "b.txt")
    first.attach(b, "甲")
    first.tag("新", ws)
    first.save()
    away = tmp_path / "away"
    away.mkdir()
    a.rename(away / "a.txt")
    _forget(first, a)
    first.save()
    b.rename(away / "b.txt")
    _forget(first, b)
    _merge(first, "甲", "新")
    first.save()
    (away / "a.txt").rename(a)
    (away / "b.txt").rename(b)
    first.scan(ws)
    first.save()
    assert first.tags_of(a) == ["乙", "新"] and first.tags_of(b) == ["新"] and first.pending() == []


def test_merging_tags_covers_other_workspaces_and_machines(machines, tmp_path):
    """没接上的工作区里新加的旧标签、另一台机器还没存的旧标签，都跟着换成新的。"""
    first, second = machines
    one, two, a, c = _two_workspaces(first, tmp_path)
    d, = _files(two, "d.txt")
    first.scan(two)
    first.tag("老")
    first.tag("新")
    first.attach(a, "老")
    first.attach(c, "老")
    first.open(one, two)
    second.open(one, two)
    second.attach(d, "老")
    second.save()
    first.open(one)
    _merge(first, "老", "新")
    first.save()
    first.open(one, two)
    assert first.tags_of(c) == ["新"] == first.tags_of(d)
    # 另一台机器读到之前又用旧标签加了一个文件
    b, = _files(one, "b.txt")
    second.scan(one)
    second.attach(b, "老")
    second.open(one, two)
    first.open(one, two)
    for machine in machines:
        assert machine.tag_names() == ["新"] and machine.errors == []
        assert [machine.tags_of(path) for path in (a, b, c, d)] == [["新"]] * 4


def test_merging_in_opposite_directions(machines, tmp_path):
    """两台机器把同一对标签往相反方向合并：最后剩一个，文件都带着它。"""
    first, second = machines
    ws, copy = tmp_path / "ws", tmp_path / "copy"
    _both_open(first, first, ws, "a.txt", "b.txt")
    first.tag("丙", ws)
    first.attach(ws / "b.txt", "丙")
    first.save()
    _copy(ws, copy)
    second.open(copy)
    _merge(first, "甲", "丙")
    first.save()
    _merge(second, "丙", "甲")
    second.save()
    shutil.copy2(_pack(ws), _pack(copy))
    second.open(copy)
    shutil.copy2(_pack(copy), _pack(ws))
    first.open(ws)
    assert first.tag_names() == second.tag_names() and len(first.tag_names()) == 2
    assert first.tags_of(ws / "b.txt") == second.tags_of(copy / "b.txt") and len(first.tags_of(ws / "b.txt")) == 1
    assert len(first.tags_of(ws / "a.txt")) == 2 == len(second.tags_of(copy / "a.txt"))


def test_merging_leaves_a_backup_copy_alone(machines, tmp_path):
    """在工作区里合并了标签，之后打开合并前复制的备份：备份里的标签还是原样。"""
    first, second = machines
    ws, backup = tmp_path / "ws", tmp_path / "bak"
    _both_open(first, first, ws, "a.txt", "b.txt")
    _copy(ws, backup)
    _merge(first, "甲", "乙")
    first.save()
    for machine in (first, second):
        machine.open(ws, backup)
        assert machine.tags_of(ws / "a.txt") == ["乙"] and machine.tags_of(backup / "a.txt") == ["乙", "甲"]
    names = {tag["name"] for tag in read_pack(_pack(backup)).state["tags"].values()}
    assert names == {"甲", "乙"}


# ---------------------------------------------------------------- 删除


@pytest.mark.parametrize("merged", [False, True])
def test_deleted_parent_does_not_come_back_empty(machines, tmp_path, merged):
    """只开着一个工作区时删掉父标签、子标签提升：另一台机器不会因为子标签还在用就把父标签带回来。"""
    first, second = machines
    one, two, a, c = _two_workspaces(first, tmp_path)
    first.tag("类型")
    first.tag("科幻", parent="类型")
    first.attach(a, "科幻")
    first.attach(c, "科幻")
    first.open(one, two)
    second.open(one, two)
    first.open(one)

    def remove(repo: Repo) -> None:
        """子标签提升到顶级（或并进顶级的同名标签），再删父标签。"""
        child = _find_tag(repo, "科幻")
        if merged:
            twin = repo.create_tag(TagSpec(name="科幻"), workspace=None, parent_id=None)
            repo.session.flush()
            repo.merge_tags(child.id, twin.id)
        else:
            child.parent_id = None
            repo.session.flush()
        parent = _find_tag(repo, "类型")
        repo.session.expire(parent)
        repo.delete_tag(parent.id)

    first.edit(remove)
    first.save()
    for _ in range(2):
        second.open(one, two)
        first.open(one, two)
    for machine in machines:
        assert machine.tag_names() == ["科幻"] and machine.tags_of(a) == ["科幻"] == machine.tags_of(c)


@pytest.mark.parametrize("renamed", [False, True])
def test_deleted_tag_not_kept_by_waiting_records(machines, tmp_path, renamed):
    """文件删掉（或改名）后标签也删了：另一台机器不会因为等着文件的记录用过它就留着。"""
    first, second = machines
    one, two, a, c = _two_workspaces(first, tmp_path)
    first.tag("评级")
    first.attach(a, "评级")
    first.attach(c, "评级")
    first.open(one, two)
    second.open(one, two)
    first.open(one, two)
    if renamed:
        _move(first, c, two / "z.txt")
    else:
        c.unlink()
        first.edit(lambda repo: repo.delete_files([repo.get_file_by_path(c.as_posix()).id], by_user=True))
    first.edit(lambda repo: repo.delete_tag(_find_tag(repo, "评级").id))
    first.save()
    for machine in (second, first, second):
        machine.open(one, two)
    assert first.tag_names() == [] == second.tag_names()


@pytest.mark.parametrize("with_library", [False, True])
def test_deleted_facet_leaves_no_values_behind(machines, tmp_path, with_library):
    """维度的取值分别用在不同工作区：删掉维度后，另一台机器上不会剩下顶级的取值。"""
    first, second = machines
    one, two, a, c = _two_workspaces(first, tmp_path)
    first.tag("导演", facet_kind="category")
    first.tag("王", parent="导演")
    first.tag("李", parent="导演")
    first.attach(a, "王")
    first.attach(c, "李")
    first.edit(lambda repo: repo.create_media_library(
        "库", [one.as_posix(), two.as_posix()], "poster", ["video"], None, [_find_tag(repo, "导演").id],
    ))
    first.open(one, two)
    second.open(one, two)

    def remove(repo: Repo) -> None:
        """删库，或只删维度连同取值。"""
        if with_library:
            repo.delete_media_library(1)
        else:
            for name in ("王", "李", "导演"):
                repo.delete_tag(_find_tag(repo, name).id)

    first.edit(remove)
    first.save()
    for machine in (second, first, second):
        machine.open(one, two)
    assert first.tag_names() == [] == second.tag_names()


def test_edit_after_an_earlier_delete_wins(machines, tmp_path):
    """删得早、改得晚：就算删除的那台机器之后又存过，也按真正删除的时间比。"""
    first, second = machines
    ws, copy = tmp_path / "ws", tmp_path / "copy"
    a, b = _files(ws, "a.txt", "b.txt")
    first.scan(ws)
    first.tag("评级")
    first.attach(a, "评级")
    first.open(ws)
    _copy(ws, copy)
    second.open(copy)
    first.edit(lambda repo: repo.delete_tag(_find_tag(repo, "评级").id))
    first.save()
    _rename_tag(second, "评级", "评分")
    second.attach(copy / "b.txt", "评分")
    second.save()
    first.tag("无关", ws)
    first.save()
    # 网盘把先存的那份换成了后存的
    shutil.copy2(_pack(ws), _pack(copy))
    second.open(copy)
    assert second.tag_names() == ["无关", "评分"] and second.tags_of(copy / "b.txt") == ["评分"]


# ---------------------------------------------------------------- 改名、改回、挪动


def test_library_name_reused(machines, tmp_path):
    """媒体库改名后又用原名新建一个：另一台机器上仍是两个库。"""
    first, second = machines
    one, two, _, _ = _two_workspaces(first, tmp_path)
    make = lambda name, root: lambda repo: repo.create_media_library(name, [root.as_posix()], "poster", ["video"], None, [])  # noqa: E731
    first.edit(make("电影", one))
    first.open(one, two)
    second.open(one, two)
    first.edit(lambda repo: repo.update_media_library(1, {"name": "影片"}))
    first.save()
    first.edit(make("电影", two))
    first.save()
    for machine in (second, first):
        machine.open(one, two)
    for machine in machines:
        assert machine.libraries() == {"影片": [one.as_posix()], "电影": [two.as_posix()]} and machine.errors == []


def test_changing_back_is_a_change(machines, tmp_path):
    """改了又改回去的名称与样式：之后接上还停在中间那次改动的工作区，不会被改掉。"""
    first, second = machines
    one, two, a, c = _two_workspaces(first, tmp_path)
    first.tag("评分")
    first.attach(a, "评分")
    first.attach(c, "评分")
    first.edit(lambda repo: repo.create_media_library("库", [one.as_posix(), two.as_posix()], "poster", ["video"], None, []))
    first.open(one, two)
    second.open(one, two)
    style = lambda value: lambda repo: repo.update_media_library(1, {"card_style": value})  # noqa: E731
    _rename_tag(first, "评分", "评价")
    first.edit(style("frame"))
    first.save()
    second.open(one)
    assert second.tag_names() == ["评价"]
    _rename_tag(second, "评价", "评分")
    second.edit(style("poster"))
    second.save()
    for machine in (second, first):
        machine.open(one, two)
    for machine in machines:
        assert machine.tag_names() == ["评分"]
        with machine.repo() as repo:
            assert repo.session.execute(select(MediaLibrary.card_style)).scalars().all() == ["poster"]


def test_stale_pack_does_not_pull_a_tag_back(machines, tmp_path):
    """全局标签挪进一个工作区后，再读到另一个没用它的工作区的旧数据：挪动保留。"""
    first, second = machines
    one, two, a, c = _two_workspaces(first, tmp_path)
    first.tag("评级")
    first.open(one, two)
    first.attach(a, "评级")
    first.save()
    second.open(one, two)
    first.open(one)
    first.tag("组", one)
    _move_tag(first, "评级", "组", one)
    first.save()
    second.open(two)
    second.tag("无关", two)
    second.save()
    for machine in (first, second, first):
        machine.open(one, two)
    for machine in machines:
        assert machine.tags_of(a) == ["评级"] and machine.tag_names() == ["无关", "组", "评级"]
        with machine.repo() as repo:
            tag = _find_tag(repo, "评级")
            assert tag.workspace == one.as_posix() and tag.parent.name == "组"


def test_copy_of_a_workspace_keeps_its_own_tag(machines, tmp_path):
    """另一台机器还开着工作区的副本：原工作区的标签设为维度，不牵连副本里的那个。"""
    first, second = machines
    one, copy = tmp_path / "one", tmp_path / "copy"
    a, = _files(one, "a.txt")
    first.scan(one)
    first.tag("导演", one)
    first.open(one)
    _copy(one, copy)
    second.open(one, copy)
    directors = lambda repo, ws: repo.session.execute(  # noqa: E731
        select(Tag).where(Tag.name == "导演", Tag.workspace == (ws.as_posix() if ws else None))
    ).scalars().one()
    second.edit(lambda repo: repo.attach_tags_to_files(
        [repo.get_file_by_path((copy / "a.txt").as_posix()).id], [directors(repo, copy).id],
    ))
    second.save()

    def become_facet(repo: Repo) -> None:
        """设为维度并建媒体库。"""
        tag = directors(repo, one)
        repo.move_subtree_to_scope(tag.id, None)
        tag.facet_kind = "category"
        repo.create_media_library("库", [one.as_posix()], "poster", ["video"], None, [tag.id])

    first.edit(become_facet)
    first.save()
    for _ in range(2):
        second.open(one, copy)
        first.open(one)
    for machine in machines:
        with machine.repo() as repo:
            facet = directors(repo, None)
            assert facet.facet_kind == "category" and repo.get_library_facets_map([1])[1] == [facet.id]
    assert second.tags_of(copy / "a.txt") == ["导演"]
    with second.repo() as repo:
        assert directors(repo, copy).facet_kind is None


# ---------------------------------------------------------------- 文件与记录先后到达


def test_new_machine_does_not_guess_where_a_missing_file_went(machines, tmp_path):
    """删掉的副本的记录还在数据包里：新机器首次读入时，不会加到另一份相同的文件上。"""
    first, second = machines
    ws = tmp_path / "ws"
    one, two = _twins(ws)
    first.scan(ws)
    _age(first)
    first.tag("待看", ws)
    first.tag("已看", ws)
    first.attach(one, "待看")
    first.attach(two, "已看")
    first.open(ws)
    one.unlink()
    _forget(first, one)
    first.save()
    assert first.pending() == ["下载/a.mkv"]
    for machine in (second, first):
        machine.open(ws)
        assert machine.tags_of(two) == ["已看"]


def _move(machine: Machine, source: Path, target: Path) -> None:
    """在应用里移动或改名：数据库里还是同一行。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    source.rename(target)

    def change(repo: Repo) -> None:
        """改路径与文件名。"""
        row = repo.get_file_by_path(source.as_posix())
        row.path, row.name, row.parent_dir = target.as_posix(), target.name, target.parent.as_posix()

    machine.edit(change)


def _move_outside(machine: Machine, source: Path, target: Path) -> None:
    """在资源管理器里移动，监听到之后扫描。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    source.rename(target)
    _forget(machine, source)
    machine.scan(next(parent for parent in source.parents if (parent / PACK_FILE).exists()))


def test_renamed_and_renamed_back(machines, tmp_path):
    """在应用里改名又改回来，中途去掉的标签不会回来，别的机器也不留下旧名字的记录。"""
    first, second = machines
    ws = tmp_path / "ws"
    a, _ = _both_open(first, second, ws, "a.txt", "b.txt")
    _age(first)
    first.open(ws)
    _move(first, a, ws / "z.txt")
    first.save()
    second.open(ws)
    assert second.pending() == [] and second.tags_of(ws / "z.txt") == ["乙", "甲"]
    first.open(ws)
    _detach(first, ws / "z.txt", "甲")
    _move(first, ws / "z.txt", a)
    first.save()
    second.open(ws)
    for machine in machines:
        assert machine.tags_of(a) == ["乙"] and machine.pending() == []


def test_pack_arrives_before_the_move(machines, tmp_path):
    """网盘先同步了标签数据、文件还在旧位置：去掉的标签不回来；这期间在旧位置加的标签跟到新位置。"""
    first, second = machines
    ws, copy = tmp_path / "ws", tmp_path / "copy"
    a, b = _both_open(first, first, ws, "a.txt", "b.txt")
    first.attach(b, "甲", "乙")
    first.save()
    _age(first)
    _copy(ws, copy)
    second.open(copy)
    _age(second)
    for file in (a, b):
        _move_outside(first, file, ws / "新" / file.name)
    first.save()
    for name in ("a.txt", "b.txt"):
        _detach(first, ws / "新" / name, "甲")
    first.save()
    shutil.copy2(_pack(ws), _pack(copy))
    second.open(copy)
    second.tag("丙", copy)
    second.attach(copy / "b.txt", "丙")
    second.save()
    shutil.copy2(_pack(copy), _pack(ws))
    first.open(ws)
    assert first.tags_of(ws / "新" / "a.txt") == ["乙"]
    # 文件也同步到位
    for name in ("a.txt", "b.txt"):
        _move_outside(second, copy / name, copy / "新" / name)
    second.save()
    shutil.copy2(_pack(copy), _pack(ws))
    first.open(ws)
    for machine, root in ((first, ws), (second, copy)):
        assert machine.tags_of(root / "新" / "a.txt") == ["乙"]
        assert machine.tags_of(root / "新" / "b.txt") == ["丙", "乙"]
        assert machine.pending() == [] and machine.errors == []


@pytest.mark.parametrize("inside", [True, False])
def test_moved_there_and_back(machines, tmp_path, inside):
    """一台机器挪走、另一台挪回来：标签跟着，数据包里也有，新装的机器读得到。"""
    first, second = machines
    ws = tmp_path / "ws"
    a, _ = _both_open(first, second, ws, "x/a.mkv", "b.txt")
    move = _move if inside else _move_outside
    first.open(ws)
    move(first, a, ws / "y/a.mkv")
    first.save()
    second.open(ws)
    move(second, ws / "y/a.mkv", a)
    second.save()
    assert second.tags_of(a) == ["乙", "甲"]
    assert len(read_pack(_pack(ws)).state["files"]["x/a.mkv"]["tags"]) == 2
    first.open(ws)
    assert first.tags_of(a) == ["乙", "甲"] and first.pending() == [] == second.pending()


def test_new_file_where_another_was_moved_away(machines, tmp_path):
    """文件挪走后，原处又来了一个同名的新文件：它的标签照样存进工作区。"""
    first, second = machines
    ws = tmp_path / "ws"
    a, _ = _both_open(first, second, ws, "x/a.mkv", "b.txt")
    first.open(ws)
    _move(first, a, ws / "y/a.mkv")
    first.save()
    second.open(ws)
    a.write_bytes(b"another one")
    second.scan(ws)
    second.attach(a, "甲", "乙")
    second.save()
    first.open(ws)
    assert first.tags_of(a) == ["乙", "甲"] == first.tags_of(ws / "y/a.mkv")


@pytest.mark.parametrize("renamed", [False, True])
def test_unsaved_tag_follows_a_move_made_elsewhere(machines, tmp_path, renamed):
    """拔盘后在本机加的标签、去掉的标签，盘在别处把文件挪了位置或改了名，接回来都跟过去。"""
    first, second = machines
    ws = tmp_path / "ws"
    a, _ = _both_open(first, second, ws, "x/a.mkv", "b.txt")
    second.tag("丙", ws)
    second.attach(a, "丙")
    _detach(second, a, "甲")
    target = ws / "y" / ("新名字.mkv" if renamed else "a.mkv")
    first.open(ws)
    _move(first, a, target)
    first.save()
    second.open(ws)
    first.open(ws)
    for machine in machines:
        assert machine.tags_of(target) == ["丙", "乙"] and machine.pending() == []


@pytest.mark.parametrize("inside", [True, False])
@pytest.mark.parametrize("saved_between", [True, False])
def test_cleared_then_moved(machines, tmp_path, inside, saved_between):
    """去掉全部标签再挪走：另一台机器不会把旧标签加回来。"""
    first, second = machines
    ws = tmp_path / "ws"
    a, _ = _both_open(first, second, ws, "x/a.mkv", "b.txt")
    first.open(ws)
    _detach(first, a, "甲")
    _detach(first, a, "乙")
    if saved_between:
        first.save()
    (_move if inside else _move_outside)(first, a, ws / "y/a.mkv")
    first.save()
    for machine in (second, first):
        machine.open(ws)
        assert machine.tags_of(ws / "y/a.mkv") == [] and machine.pending() == []


@pytest.mark.parametrize("cleared", [False, True])
def test_file_arrives_before_the_pack(machines, tmp_path, cleared):
    """去掉标签又挪了文件，网盘先同步了文件：标签数据到了以后照样去掉，对方在新位置加的留下。"""
    first, second = machines
    ws, copy = tmp_path / "ws", tmp_path / "copy"
    _both_open(first, first, ws, "x/a.mkv", "b.txt")
    _copy(ws, copy)
    second.open(copy)
    _detach(first, ws / "x/a.mkv", "甲")
    if cleared:
        _detach(first, ws / "x/a.mkv", "乙")
    _move(first, ws / "x/a.mkv", ws / "y/a.mkv")
    first.save()
    _move_outside(second, copy / "x/a.mkv", copy / "y/a.mkv")
    second.tag("丙", copy)
    second.attach(copy / "y/a.mkv", "丙")
    shutil.copy2(_pack(ws), _pack(copy))
    second.open(copy)
    shutil.copy2(_pack(copy), _pack(ws))
    first.open(ws)
    expected = ["丙"] if cleared else ["丙", "乙"]
    assert second.tags_of(copy / "y/a.mkv") == expected == first.tags_of(ws / "y/a.mkv")


def test_tag_on_a_copy_waits_for_the_copy(machines, tmp_path):
    """网盘先同步了标签数据、文件副本还没到：副本的标签不会加到早就在的原件上。"""
    first, second = machines
    ws, cloud = tmp_path / "ws", tmp_path / "cloud"
    a, b = _files(ws, "电影/a.mkv", "b.txt")
    first.scan(ws)
    first.tag("待剪", ws)
    first.attach(b, "待剪")
    first.open(ws)
    _copy(ws, cloud)
    second.open(cloud)
    _age(first)
    _age(second)
    (ws / "工作").mkdir()
    shutil.copy2(a, ws / "工作/a.mkv")
    first.scan(ws)
    first.attach(ws / "工作/a.mkv", "待剪")
    first.save()
    shutil.copy2(_pack(ws), _pack(cloud))
    second.open(cloud)
    assert second.tags_of(cloud / "电影/a.mkv") == [] and second.pending() == ["工作/a.mkv"]
    (cloud / "工作").mkdir()
    shutil.copy2(a, cloud / "工作/a.mkv")
    second.scan(cloud)
    second.save()
    assert second.tags_of(cloud / "工作/a.mkv") == ["待剪"] and second.tags_of(cloud / "电影/a.mkv") == []


def test_duplicate_deleted_on_another_machine(machines, tmp_path):
    """一台机器复制出副本再删掉原件：原件的标签不会在另一台机器上跑到副本上。"""
    first, second = machines
    ws = tmp_path / "ws"
    a, _ = _both_open(first, second, ws, "c/a.mkv", "b.txt")
    first.open(ws)
    (ws / "dir").mkdir()
    shutil.copy2(a, ws / "dir/a.mkv")
    first.scan(ws)
    first.save()
    a.unlink()
    first.edit(lambda repo: repo.delete_files([repo.get_file_by_path(a.as_posix()).id], by_user=True))
    first.save()
    for machine in (second, first):
        machine.open(ws)
        assert machine.tags_of(ws / "dir/a.mkv") == []


def test_duplicate_deleted_outside_the_app(machines, tmp_path):
    """刚添加的工作区里，在资源管理器删掉重复文件中的一份：标签不会跑到留下的那份上。"""
    first, _ = machines
    ws = tmp_path / "ws"
    one, two = _twins(ws)
    first.scan(ws)
    first.edit(lambda repo: repo.session.execute(update(File).values(created_at=datetime.utcnow() - timedelta(minutes=5))))
    first.tag("待删", ws)
    first.attach(one, "待删")
    first.open(ws)
    one.unlink()
    _forget(first, one)
    first.scan(ws)
    first.save()
    assert first.tags_of(two) == [] and first.pending() == ["下载/a.mkv"]


def test_parent_folder_renamed_with_duplicates_inside(machines, tmp_path):
    """上层目录改了名，里面有两份相同的文件：按里面的相对位置认回来。"""
    first, _ = machines
    ws = tmp_path / "ws"
    one, = _files(ws, "剧/s1/a.mkv")
    (ws / "剧/s2").mkdir()
    shutil.copy2(one, ws / "剧/s2/a.mkv")
    first.scan(ws)
    first.tag("甲", ws)
    first.attach(one, "甲")
    first.open(ws)
    (ws / "剧").rename(ws / "剧集")
    first.scan(ws)
    first.save()
    assert first.tags_of(ws / "剧集/s1/a.mkv") == ["甲"] and first.tags_of(ws / "剧集/s2/a.mkv") == []


def test_only_the_case_of_a_name_changes(machines, tmp_path):
    """只改了文件名的大小写：另一台机器打开过之后标签还在。"""
    first, second = machines
    ws = tmp_path / "ws"
    a, _ = _both_open(first, second, ws, "Movie/a.mkv", "b.txt")
    first.open(ws)
    _move(first, a, ws / "Movie/A.mkv")
    first.save()
    for _ in range(2):
        second.open(ws)
        first.open(ws)
        assert first.tags_of(ws / "Movie/A.mkv") == ["乙", "甲"] and second.pending() == []


def test_edit_right_before_a_file_vanishes(machines, tmp_path):
    """本机刚加了标签文件就不见了，另一台机器也给它加了别的：两边加的都留下。"""
    first, second = machines
    ws, copy = tmp_path / "ws", tmp_path / "copy"
    a, _ = _both_open(first, first, ws, "a.txt", "b.txt")
    _copy(ws, copy)
    second.open(copy)
    second.tag("丁", copy)
    second.attach(copy / "a.txt", "丁")
    second.save()
    first.tag("丙", ws)
    first.attach(a, "丙")
    a.rename(tmp_path / "a.txt")
    _forget(first, a)
    shutil.copy2(_pack(copy), _pack(ws))
    first.open(ws)
    (tmp_path / "a.txt").rename(a)
    first.scan(ws)
    first.save()
    assert first.tags_of(a) == ["丁", "丙", "乙", "甲"] and first.errors == []
