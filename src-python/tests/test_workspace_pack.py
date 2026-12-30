"""工作区数据包的测试：标签数据随工作区保存，换机器、多工作区时自动读回并合并。

一台「机器」是一份独立的数据库加应用数据目录；同一时刻只有一台在用，切换时重连数据库。
"""

from __future__ import annotations

import asyncio
import ctypes
import io
import json
import os
import shutil
import subprocess
import sys
import time
import uuid
import zlib
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator

import pytest
from PIL import Image
from sqlalchemy import select

from app.config import settings
from app.core.query_cache import data_generation
from app.core.tag_manager import TagSpec
from app.db import Repo, session as db_session
from app.db.models import File, MediaLibrary, Tag, WorkspacePackPending
from app.db.session import get_session, init_db
from app.services import cover_store, pack_format
from app.services.scan_service import ScanService
from app.services.workspace_pack import PACK_FILE, WorkspacePackService, read_pack


def _reset_engine() -> None:
    """断开当前数据库。"""
    if db_session._engine is not None:
        db_session._engine.dispose()
    db_session._engine = None
    db_session._engine_path = None


class Machine:
    """一台装了 TagHive 的机器。"""

    def __init__(self, home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """准备独立的数据库与应用数据目录。"""
        self.home = home
        self.monkeypatch = monkeypatch
        self.service = WorkspacePackService()
        self.loaded: list[str] = []
        self.errors: list[tuple[str, str]] = []
        self.service.on_loaded = self.loaded.append
        self.service.on_error = lambda path, message: self.errors.append((path, message))
        home.mkdir()

    def use(self) -> None:
        """切换到这台机器。"""
        _reset_engine()
        self.monkeypatch.setattr(settings, "covers_dir", str(self.home / "covers"))
        self.monkeypatch.setattr(settings, "stills_dir", str(self.home / "stills"))
        init_db(self.home / "taghive.db")

    @contextmanager
    def repo(self) -> Iterator[Repo]:
        """在这台机器上读写数据库，结束时提交。"""
        self.use()
        with get_session() as session:
            repo = Repo(session)
            yield repo
            session.commit()
            repo.clear_all_caches()

    def open(self, *workspaces: Path) -> None:
        """启动软件：打开这些工作区，需要读数据包的先扫描再读。"""
        self.use()
        self.service._opened.clear()
        self.service._seen.clear()
        for key in self.service.open("client", [str(path) for path in workspaces]):
            self.scan(Path(key))
            self.service.sync(key)
        self.service.sync_opened()

    def scan(self, workspace: Path) -> None:
        """扫描工作区。"""
        self.use()
        with get_session() as session:
            ScanService(session).scan_workspace(workspace)
            session.commit()

    def save(self) -> None:
        """后台线程做的那一步：核对并保存。"""
        self.use()
        self.service.sync_opened()

    def tag(self, name: str, workspace: Path | None = None, parent: str | None = None, **fields) -> None:
        """新建标签；parent 是父标签的名字。"""
        with self.repo() as repo:
            above = _find_tag(repo, parent) if parent else None
            scope = above.workspace if above is not None else (workspace.as_posix() if workspace else None)
            row = repo.create_tag(TagSpec(name=name), workspace=scope, parent_id=above.id if above else None)
            for key, value in fields.items():
                setattr(row, key, value)

    def attach(self, file: Path, *names: str) -> None:
        """给文件加标签。"""
        with self.repo() as repo:
            row = repo.get_file_by_path(file.as_posix())
            repo.attach_tags_to_files([row.id], [_find_tag(repo, name).id for name in names])

    def edit(self, change: Callable[[Repo], None]) -> None:
        """在这台机器上做任意改动。"""
        with self.repo() as repo:
            change(repo)

    def tags_of(self, file: Path) -> list[str]:
        """文件上的标签名，升序。"""
        with self.repo() as repo:
            row = repo.get_file_by_path(file.as_posix())
            return sorted(tag.name for tag in row.tags) if row is not None else []

    def tag_names(self) -> list[str]:
        """全部标签名，升序。"""
        with self.repo() as repo:
            return sorted(repo.session.execute(select(Tag.name)).scalars())

    def libraries(self) -> dict[str, list[str]]:
        """媒体库名 → 范围目录。"""
        with self.repo() as repo:
            rows = repo.list_media_libraries()
            roots = repo.get_library_roots_map(row.id for row in rows)
            return {row.name: sorted(Path(root).as_posix() for root in roots[row.id]) for row in rows}

    def pending(self) -> list[str]:
        """还没找到文件的记录。"""
        with self.repo() as repo:
            return sorted(repo.session.execute(select(WorkspacePackPending.rel_path)).scalars())


def _find_tag(repo: Repo, name: str) -> Tag:
    """按名字取唯一的标签。"""
    return repo.session.execute(select(Tag).where(Tag.name == name)).scalars().one()


def _image(color: str = "red", size: int = 40) -> bytes:
    """一张纯色 PNG。"""
    buffer = io.BytesIO()
    Image.new("RGB", (size, size), color).save(buffer, "PNG")
    return buffer.getvalue()


def _files(root: Path, *rels: str) -> list[Path]:
    """在磁盘上建出内容各不相同的文件。"""
    paths = []
    for index, rel in enumerate(rels):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(rel.encode() * (index + 1))
        paths.append(path)
    return paths


def _pack(workspace: Path) -> Path:
    """工作区的数据包路径。"""
    return workspace / PACK_FILE


def _overwrite(path: Path, raw: bytes) -> None:
    """换掉整个文件。Windows 不让直接覆盖写隐藏文件，先删再写。"""
    path.unlink(missing_ok=True)
    path.write_bytes(raw)


def _pack_images(workspace: Path) -> set[str]:
    """数据包里现有的图片（内容哈希）。"""
    with open(_pack(workspace), "rb") as file:
        return set(pack_format._read_directory(file).images)


def _copy(source: Path, target: Path) -> Path:
    """连同数据包复制整个工作区，保留修改时间。"""
    shutil.copytree(source, target)
    return target


@pytest.fixture
def machines(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Machine, Machine]]:
    """两台互不相干的机器。"""
    yield Machine(tmp_path / "pc1", monkeypatch), Machine(tmp_path / "pc2", monkeypatch)
    _reset_engine()


# ---------------------------------------------------------------- 存进工作区、换机读回


def test_everything_travels_with_the_workspace(machines, tmp_path):
    """标签树、文件标签、媒体库、片名、封面、照片、目录封面、标签顺序都随工作区带到另一台机器。"""
    first, second = machines
    ws = tmp_path / "影视"
    movie, photo, _ = _files(ws, "电影/花样年华.mkv", "图/封面.png", "电影/无标签.mkv")
    photo.write_bytes(_image("green"))
    outside = tmp_path / "外面.png"
    outside.write_bytes(_image("yellow"))
    first.scan(ws)
    first.tag("待看", ws, color="#ff0000", icon="⭐", description="说明")
    first.tag("本周", parent="待看")
    first.tag("评级")
    first.tag("四星", parent="评级")
    first.tag("导演", facet_kind="person", facet_multi=False)
    first.tag("王家卫", parent="导演")
    first.attach(movie, "本周", "四星", "王家卫")

    def decorate(repo: Repo) -> None:
        """设片名、封面、照片、媒体库与顺序。"""
        row = repo.get_file_by_path(movie.as_posix())
        still = cover_store.save_uploaded_cover(_image("blue"), cover_store.stills_dir())
        repo.set_media_meta(row.id, {"title": "In the Mood for Love", "year": 2000, "cover_path": still.as_posix()})
        repo.add_media_still(row.id, still.as_posix())
        _find_tag(repo, "王家卫").cover_path = outside.as_posix()
        _find_tag(repo, "待看").cover_path = photo.as_posix()
        repo.set_folder_cover((ws / "电影").as_posix(), photo.as_posix(), ws.as_posix())
        repo.create_media_library("电影库", [(ws / "电影").as_posix()], "poster", ["video"], "🎬", [_find_tag(repo, "导演").id])
        from app.db.models import TagOrder
        order = [_find_tag(repo, name).uid for name in ("评级", "待看", "四星", "本周", "导演", "王家卫")]
        repo.session.add(TagOrder(workspace=ws.as_posix(), tag_uids=json.dumps(order)))

    first.edit(decorate)
    first.open(ws)
    assert _pack(ws).is_file() and first.errors == []

    # 换一台机器，工作区的位置也变了；原来的外部图片已经不在
    moved = _copy(ws, tmp_path / "移动硬盘" / "影视")
    outside.unlink()
    second.open(moved)
    assert second.loaded == [moved.as_posix()] and second.errors == []
    with second.repo() as repo:
        row = repo.get_file_by_path((moved / "电影/花样年华.mkv").as_posix())
        assert sorted(tag.name for tag in row.tags) == ["四星", "本周", "王家卫"]
        meta = repo.get_media_meta_map([row.id])[row.id]
        assert (meta.title, meta.year) == ("In the Mood for Love", 2000)
        stills = [Path(item.path) for item in repo.list_media_stills(row.id)]
        assert [Path(meta.cover_path)] == stills and stills[0].read_bytes() == _image("blue")
        assert stills[0].parent == second.home / "stills"
        todo, director = _find_tag(repo, "待看"), _find_tag(repo, "导演")
        assert (todo.workspace, todo.color, todo.icon, todo.description) == (moved.as_posix(), "#ff0000", "⭐", "说明")
        assert todo.cover_path == (moved / "图/封面.png").as_posix()
        assert _find_tag(repo, "本周").parent_id == todo.id
        assert _find_tag(repo, "评级").workspace is None
        assert (director.facet_kind, director.facet_multi, director.workspace) == ("person", False, None)
        assert Path(_find_tag(repo, "王家卫").cover_path).read_bytes() == _image("yellow")
        folder = (moved / "电影").as_posix()
        assert repo.get_folder_covers([folder]) == {folder: (moved / "图/封面.png").as_posix()}
        library = repo.session.execute(select(MediaLibrary)).scalars().one()
        assert (library.name, library.card_style, library.icon) == ("电影库", "poster", "🎬")
        assert repo.get_library_roots_map([library.id])[library.id] == [folder]
        assert repo.get_library_facets_map([library.id])[library.id] == [director.id]
        from app.db.models import TagOrder
        names = {tag.uid: tag.name for tag in repo.list_tags()}
        order = [names[uid] for uid in json.loads(repo.session.get(TagOrder, moved.as_posix()).tag_uids)]
        assert order == ["评级", "待看", "四星", "本周"]


def test_pack_is_unreadable_outside_the_app(machines, tmp_path):
    """工作区里存的内容看不出标签名和文件名，图片也打不开。"""
    first, _ = machines
    ws = tmp_path / "ws"
    movie, = _files(ws, "secret-name.mkv")
    first.scan(ws)
    first.tag("secret-tag", ws)
    first.attach(movie, "secret-tag")

    def cover(repo: Repo) -> None:
        """设一张上传的封面。"""
        image = cover_store.save_uploaded_cover(_image(), cover_store.covers_dir())
        repo.set_media_meta(repo.get_file_by_path(movie.as_posix()).id, {"cover_path": image.as_posix()})

    first.edit(cover)
    first.open(ws)
    assert sorted(path.name for path in ws.iterdir()) == [PACK_FILE, "secret-name.mkv"]
    raw = _pack(ws).read_bytes()
    assert raw.startswith(b"THEPACK") and b"secret" not in raw and b"PNG" not in raw and len(raw) > len(_image())
    with pytest.raises(Exception):
        Image.open(io.BytesIO(raw)).load()


def test_workspace_without_tag_data_stays_clean(machines, tmp_path):
    """没有标签数据的工作区不会多出文件。"""
    first, _ = machines
    ws = tmp_path / "ws"
    _files(ws, "a.txt")
    first.scan(ws)
    first.open(ws)
    assert not _pack(ws).exists()


def test_changes_are_saved_and_unchanged_data_is_not_rewritten(machines, tmp_path):
    """有改动才写；没有改动时数据包不动，也不会因为自己写过又再写一遍。"""
    first, _ = machines
    ws = tmp_path / "ws"
    file, = _files(ws, "a.txt")
    first.scan(ws)
    first.tag("甲", ws)
    first.open(ws)
    before = _pack(ws).read_bytes()
    generation = data_generation()
    first.service.sync_opened()
    assert _pack(ws).read_bytes() == before and data_generation() == generation
    first.attach(file, "甲")
    first.save()
    assert _pack(ws).read_bytes() != before
    assert list(read_pack(_pack(ws)).state["files"]) == ["a.txt"]


def test_background_thread_saves_after_changes(machines, tmp_path):
    """后台线程在改动停下后自动写入，之后安静下来。"""
    first, _ = machines
    ws = tmp_path / "ws"
    _files(ws, "a.txt")
    first.scan(ws)
    first.use()
    first.service.open("client", [str(ws)])
    first.service.start()
    try:
        with get_session() as session:
            Repo(session).create_tag(TagSpec(name="新标签"), workspace=ws.as_posix())
            session.commit()
        deadline = time.monotonic() + 10
        while not _pack(ws).is_file() and time.monotonic() < deadline:
            time.sleep(0.1)
        assert _pack(ws).is_file()
        time.sleep(1.8)
        stamp, generation = _pack(ws).stat().st_mtime_ns, data_generation()
        time.sleep(1.8)
        assert (_pack(ws).stat().st_mtime_ns, data_generation()) == (stamp, generation)
    finally:
        first.service.stop()


# ---------------------------------------------------------------- 多工作区


def _shared_library(machine: Machine, one: Path, two: Path) -> tuple[Path, Path]:
    """建一个跨两个工作区的媒体库，两边各有一部片子。"""
    a, = _files(one, "片/一.mkv")
    b, = _files(two, "剧/二.mkv")
    machine.scan(one)
    machine.scan(two)
    machine.tag("导演", facet_kind="person")
    machine.tag("甲导", parent="导演")
    machine.tag("乙导", parent="导演")
    machine.tag("空取值", parent="导演")
    machine.attach(a, "甲导")
    machine.attach(b, "乙导")
    machine.edit(lambda repo: repo.create_media_library(
        "全部影片", [(one / "片").as_posix(), two.as_posix()], "poster", ["video"], None, [_find_tag(repo, "导演").id],
    ))
    machine.open(one, two)
    return a, b


def test_library_data_is_split_by_workspace(machines, tmp_path):
    """跨工作区的媒体库按工作区分开存，各自只有自己的范围、文件和取值。"""
    first, _ = machines
    one, two = tmp_path / "one", tmp_path / "two"
    _shared_library(first, one, two)
    left, right = read_pack(_pack(one)).state, read_pack(_pack(two)).state
    assert [item["roots"] for item in left["libraries"].values()] == [["片"]]
    assert [item["roots"] for item in right["libraries"].values()] == [[""]]
    assert list(left["files"]) == ["片/一.mkv"] and list(right["files"]) == ["剧/二.mkv"]
    assert {tag["name"] for tag in left["tags"].values()} == {"导演", "甲导", "空取值"}
    assert {tag["name"] for tag in right["tags"].values()} == {"导演", "乙导", "空取值"}


def test_available_workspaces_load_when_another_is_missing(machines, tmp_path):
    """有的工作区读不到时，先用能读到的；读到以后并进同一个媒体库。"""
    first, second = machines
    one, two = tmp_path / "one", tmp_path / "two"
    a, b = _shared_library(first, one, two)
    away = tmp_path / "unplugged"
    two.rename(away)

    second.open(one, two)
    assert second.loaded == [one.as_posix()] and second.errors == []
    assert second.libraries() == {"全部影片": [(one / "片").as_posix()]}
    assert second.tags_of(a) == ["甲导"] and second.tag_names() == ["导演", "甲导", "空取值"]
    assert not two.exists()

    away.rename(two)
    second.open(one, two)
    assert second.libraries() == {"全部影片": [(one / "片").as_posix(), two.as_posix()]}
    assert second.tags_of(b) == ["乙导"] and second.tag_names() == ["乙导", "导演", "甲导", "空取值"]
    # 再开一次不重复建
    second.open(one, two)
    assert len(second.libraries()) == 1


def test_missing_workspace_keeps_its_share_untouched(machines, tmp_path):
    """工作区不在时改动其余数据，不影响它自己存的那份；回来后仍完整。"""
    first, _ = machines
    one, two = tmp_path / "one", tmp_path / "two"
    _, b = _shared_library(first, one, two)
    saved = _pack(two).read_bytes()
    away = tmp_path / "unplugged"
    two.rename(away)
    first.tag("新标签", one)
    first.open(one, two)
    assert _pack(away).read_bytes() == saved
    away.rename(two)
    first.open(one, two)
    assert first.tags_of(b) == ["乙导"]
    assert first.libraries() == {"全部影片": [(one / "片").as_posix(), two.as_posix()]}


def test_only_the_changed_workspace_is_written(machines, tmp_path):
    """给一个工作区的文件加标签，只重写这个工作区的数据包。"""
    first, _ = machines
    one, two = tmp_path / "one", tmp_path / "two"
    a, _ = _shared_library(first, one, two)
    first.tag("私有", one)
    first.save()
    before = _pack(two).read_bytes()
    first.attach(a, "私有")
    first.save()
    assert read_pack(_pack(one)).state["files"]["片/一.mkv"]["tags"]
    assert _pack(two).read_bytes() == before


def test_workspace_copy_on_the_same_machine(machines, tmp_path):
    """把工作区复制一份再添加进来：两份各有自己的标签，互不影响，媒体库收录两边。"""
    first, _ = machines
    ws = tmp_path / "ws"
    movie, = _files(ws, "a.mkv")
    first.scan(ws)
    first.tag("待看", ws)
    first.attach(movie, "待看")
    first.edit(lambda repo: repo.create_media_library("库", [ws.as_posix()], "poster", ["video"], None, []))
    first.open(ws)
    copy = _copy(ws, tmp_path / "copy")
    first.open(ws, copy)
    assert first.tags_of(copy / "a.mkv") == ["待看"] and first.tag_names() == ["待看", "待看"]
    assert first.libraries() == {"库": [copy.as_posix(), ws.as_posix()]}

    def drop(repo: Repo) -> None:
        """删掉副本里的标签。"""
        row = repo.session.execute(select(Tag).where(Tag.workspace == copy.as_posix())).scalars().one()
        repo.delete_tag(row.id)

    first.edit(drop)
    first.save()
    first.open(ws, copy)
    assert first.tags_of(movie) == ["待看"] and first.tags_of(copy / "a.mkv") == []


# ---------------------------------------------------------------- 两台机器来回改


def _both_open(first: Machine, second: Machine, ws: Path, *rels: str) -> list[Path]:
    """两台机器都打开过同一个工作区，数据一致。"""
    files = _files(ws, *rels)
    first.scan(ws)
    first.tag("甲", ws)
    first.tag("乙", ws)
    first.attach(files[0], "甲", "乙")
    first.open(ws)
    second.open(ws)
    assert second.tags_of(files[0]) == ["乙", "甲"]
    return files


def test_edits_and_deletes_follow(machines, tmp_path):
    """一台机器上的增删改，另一台下次打开时照样生效。"""
    first, second = machines
    ws = tmp_path / "ws"
    a, b = _both_open(first, second, ws, "a.txt", "b.txt")

    def change(repo: Repo) -> None:
        """改名、删标签、摘标签、加标签。"""
        _find_tag(repo, "甲").name = "甲改"
        repo.delete_tag(_find_tag(repo, "乙").id)

    second.edit(change)
    second.tag("丙", ws, parent="甲改")
    second.attach(b, "丙")
    second.save()
    first.open(ws)
    assert first.tag_names() == ["丙", "甲改"]
    assert first.tags_of(a) == ["甲改"] and first.tags_of(b) == ["丙"]
    # 读入以后两边一致，不再写
    before = _pack(ws).read_bytes()
    first.save()
    second.open(ws)
    assert _pack(ws).read_bytes() == before


def test_both_sides_edited(machines, tmp_path):
    """两台机器在不知道对方改动的情况下各改各的，合并后都在。"""
    first, second = machines
    ws = tmp_path / "ws"
    a, b = _both_open(first, second, ws, "a.txt", "b.txt")
    # second 离线改（还没写进工作区），first 改了并写进工作区
    second.tag("二机新", ws)
    second.attach(b, "二机新")
    second.edit(lambda repo: repo.detach_tag_from_files([repo.get_file_by_path(a.as_posix()).id], _find_tag(repo, "乙").id))
    first.tag("一机新", ws)
    first.attach(a, "一机新")
    first.edit(lambda repo: setattr(_find_tag(repo, "甲"), "color", "#123456"))
    first.save()

    second.open(ws)
    assert second.tags_of(a) == ["一机新", "甲"] and second.tags_of(b) == ["二机新"]
    first.open(ws)
    assert first.tags_of(a) == ["一机新", "甲"] and first.tags_of(b) == ["二机新"]
    with first.repo() as repo:
        assert _find_tag(repo, "甲").color == "#123456"


def test_restored_old_backup_does_not_roll_back(machines, tmp_path):
    """旧的数据包被放回来时以本机较新的为准，并重写一份。"""
    first, second = machines
    ws = tmp_path / "ws"
    a, _ = _both_open(first, second, ws, "a.txt", "b.txt")
    old = _pack(ws).read_bytes()
    first.edit(lambda repo: repo.delete_tag(_find_tag(repo, "乙").id))
    first.save()
    _overwrite(_pack(ws), old)
    first.open(ws)
    assert first.tag_names() == ["甲"]
    assert {tag["name"] for tag in read_pack(_pack(ws)).state["tags"].values()} == {"甲"}


def test_same_name_tags_created_separately_become_one(machines, tmp_path):
    """两台机器各自建过同名标签和同名媒体库：合成一个，来回打开不再变化。"""
    first, second = machines
    ws, copy = tmp_path / "ws", tmp_path / "copy"
    a, b = _files(ws, "a.txt", "b.txt")
    shutil.copytree(ws, copy)
    for machine, root, file in ((first, ws, "a.txt"), (second, copy, "b.txt")):
        machine.scan(root)
        machine.tag("同名", root)
        machine.tag("子", parent="同名")
        machine.tag("评级")
        machine.attach(root / file, "子", "评级")
        machine.edit(lambda repo: repo.create_media_library("库", [root.as_posix()], "poster", ["video"], None, []))
        machine.open(root)
    # 把 first 的数据包放到 second 的工作区里
    shutil.copy2(_pack(ws), _pack(copy))
    second.open(copy)
    assert second.tag_names() == ["同名", "子", "评级"]
    assert second.tags_of(copy / "a.txt") == ["子", "评级"] == second.tags_of(copy / "b.txt")
    assert second.libraries() == {"库": [copy.as_posix()]}
    shutil.copy2(_pack(copy), _pack(ws))
    first.open(ws)
    assert first.tag_names() == ["同名", "子", "评级"]
    assert first.tags_of(a) == ["子", "评级"] == first.tags_of(b)
    before = _pack(ws).read_bytes()
    shutil.copy2(_pack(ws), _pack(copy))
    second.open(copy)
    assert _pack(copy).read_bytes() == before


def test_library_removed_elsewhere_keeps_other_workspaces(machines, tmp_path):
    """另一台机器删掉了媒体库：只有这一个工作区的删掉，还收录别处的留着。"""
    first, second = machines
    one, two = tmp_path / "one", tmp_path / "two"
    _shared_library(first, one, two)
    second.open(one)
    second.edit(lambda repo: repo.session.delete(repo.list_media_libraries()[0]))
    second.save()
    first.open(one, two)
    assert first.libraries() == {"全部影片": [two.as_posix()]}


def test_exclusive_facet_keeps_the_local_value(machines, tmp_path):
    """取值不可交叉的维度，两边给了不同取值时留本机的。"""
    first, second = machines
    ws = tmp_path / "ws"
    a, = _files(ws, "a.mkv")
    first.scan(ws)
    first.tag("评分", facet_kind="category", facet_multi=False)
    first.tag("高", parent="评分")
    first.tag("低", parent="评分")
    first.edit(lambda repo: repo.create_media_library("库", [ws.as_posix()], "poster", ["video"], None, [_find_tag(repo, "评分").id]))
    first.open(ws)
    second.open(ws)
    second.attach(a, "低")
    first.attach(a, "高")
    first.save()
    second.open(ws)
    assert second.tags_of(a) == ["低"]
    first.open(ws)
    assert first.tags_of(a) == ["低"]


def test_tag_and_facet_with_the_same_name(machines, tmp_path):
    """数据包里的普通标签与本机的维度同名：普通标签换名，不会把维度加到文件上。"""
    first, second = machines
    ws = tmp_path / "ws"
    a, = _files(ws, "a.mkv")
    first.scan(ws)
    first.tag("导演")
    first.attach(a, "导演")
    first.open(ws)
    second.tag("导演", facet_kind="person")
    second.open(ws)
    assert second.tags_of(a) == ["导演（标签）"] and second.tag_names() == ["导演", "导演（标签）"]


# ---------------------------------------------------------------- 文件对不上


def test_files_that_arrive_later_get_their_tags(machines, tmp_path):
    """标签数据先到、文件后到（复制还没完成）：先留着，文件一出现就补上，期间不丢。"""
    first, second = machines
    ws = tmp_path / "ws"
    a, b = _both_open(first, first, ws, "a.txt", "sub/b.txt")
    first.attach(b, "乙")

    def cover(repo: Repo) -> None:
        """给晚到的文件设封面。"""
        image = cover_store.save_uploaded_cover(_image("purple"), cover_store.covers_dir())
        repo.set_media_meta(repo.get_file_by_path(b.as_posix()).id, {"title": "晚到", "cover_path": image.as_posix()})

    first.edit(cover)
    first.save()
    later = tmp_path / "later"
    copy = _copy(ws, tmp_path / "copy")
    (copy / "sub").rename(later)
    second.open(copy)
    assert second.pending() == ["sub/b.txt"] and second.tags_of(copy / "a.txt") == ["乙", "甲"]
    second.tag("二机", copy)
    second.save()
    assert "sub/b.txt" in read_pack(_pack(copy)).state["files"]
    generation = data_generation()
    second.service.sync_opened()
    assert data_generation() == generation  # 有等待中的记录时也要安静

    shutil.rmtree(second.home / "covers")  # 没被引用的图片会被启动清扫删掉
    later.rename(copy / "sub")
    second.scan(copy)
    second.save()
    assert second.pending() == [] and second.tags_of(copy / "sub/b.txt") == ["乙"]
    with second.repo() as repo:
        row = repo.get_file_by_path((copy / "sub/b.txt").as_posix())
        assert Path(repo.get_media_meta_map([row.id])[row.id].cover_path).read_bytes() == _image("purple")


def test_file_moved_to_another_folder_is_recognised(machines, tmp_path):
    """文件在工作区里换了目录：文件名、大小、修改时间都一样的认作同一个。"""
    first, second = machines
    ws = tmp_path / "ws"
    _both_open(first, first, ws, "a.txt", "b.txt")
    copy = _copy(ws, tmp_path / "copy")
    (copy / "新目录").mkdir()
    (copy / "a.txt").rename(copy / "新目录/a.txt")
    second.open(copy)
    assert second.tags_of(copy / "新目录/a.txt") == ["乙", "甲"] and second.pending() == []


def test_same_name_but_different_file_is_not_matched(machines, tmp_path):
    """同名但大小或时间不同的文件不会错加标签。"""
    first, second = machines
    ws = tmp_path / "ws"
    _both_open(first, first, ws, "a.txt", "b.txt")
    copy = _copy(ws, tmp_path / "copy")
    (copy / "a.txt").unlink()
    _files(copy, "别处/a.txt")
    os.utime(copy / "别处/a.txt", (1, 1))
    second.open(copy)
    assert second.tags_of(copy / "别处/a.txt") == [] and second.pending() == ["a.txt"]


def test_workspace_restored_from_recycle_bin(machines, tmp_path):
    """工作区在应用里删掉、索引清空后又还原：从数据包读回，不会被空数据覆盖。"""
    first, _ = machines
    ws = tmp_path / "ws"
    a, _ = _both_open(first, first, ws, "a.txt", "b.txt")
    away = tmp_path / "recycled"
    ws.rename(away)
    first.edit(lambda repo: repo.delete_files([row.id for row in repo.session.execute(select(File)).scalars()]))
    first.open()
    away.rename(ws)
    first.open(ws)
    first.scan(ws)
    first.save()
    assert first.tags_of(a) == ["乙", "甲"]


# ---------------------------------------------------------------- 数据包有问题


def test_damaged_pack_is_set_aside(machines, tmp_path):
    """数据包损坏：改名留着，用本机的数据重写一份，并告诉用户。"""
    first, _ = machines
    ws = tmp_path / "ws"
    a, _ = _both_open(first, first, ws, "a.txt", "b.txt")
    broken = _pack(ws).read_bytes()[:12_300]
    _overwrite(_pack(ws), broken)
    first.open(ws)
    aside = list(ws.glob(".taghive.damaged-*.thepack"))
    assert len(aside) == 1 and aside[0].read_bytes() == broken
    assert len(first.errors) == 1 and "已损坏" in first.errors[0][1]
    assert first.tags_of(a) == ["乙", "甲"] and read_pack(_pack(ws)).state["files"]


def test_pack_from_a_newer_version_is_left_alone(machines, tmp_path):
    """更新版本保存的数据包：不读也不覆盖，提示升级，同一问题只报一次。"""
    first, second = machines
    ws = tmp_path / "ws"
    _both_open(first, first, ws, "a.txt", "b.txt")
    raw = bytearray(_pack(ws).read_bytes())
    raw[7] = pack_format.FORMAT_VERSION + 1
    _overwrite(_pack(ws), bytes(raw))
    second.scan(ws)
    second.open(ws)
    second.tag("本机", ws)
    second.save()
    second.save()
    assert _pack(ws).read_bytes() == bytes(raw)
    assert len(second.errors) == 1 and "升级" in second.errors[0][1]
    assert second.tag_names() == ["本机"]


def test_failed_write_is_reported_and_retried(machines, tmp_path, monkeypatch):
    """写不进去时提示一次，标签仍在本机；能写了以后补上。"""
    first, _ = machines
    ws = tmp_path / "ws"
    _files(ws, "a.txt")
    first.scan(ws)
    first.tag("甲", ws)
    original = pack_format.save

    def refuse(*_args) -> None:
        """模拟只读盘。"""
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(pack_format, "save", refuse)
    first.open(ws)
    first.save()
    assert [message for _, message in first.errors] == ["标签数据没能存进工作区：没有写入权限，或文件正被其他程序占用。标签仍保存在本机。"]
    monkeypatch.setattr(pack_format, "save", original)
    first.save()
    assert read_pack(_pack(ws)).state["tags"]


def test_failed_load_changes_nothing(machines, tmp_path, monkeypatch):
    """读入到一半出错：数据库保持原样，数据包也不被覆盖。"""
    first, second = machines
    ws = tmp_path / "ws"
    _both_open(first, first, ws, "a.txt", "b.txt")
    before = _pack(ws).read_bytes()
    from app.services import workspace_pack

    real = workspace_pack.apply_merge

    def half(*args) -> None:
        """写完后出错。"""
        real(*args)
        raise RuntimeError("中途出错")

    monkeypatch.setattr(workspace_pack, "apply_merge", half)
    second.open(ws)
    second.save()
    assert second.tag_names() == [] and _pack(ws).read_bytes() == before and len(second.errors) == 1
    monkeypatch.setattr(workspace_pack, "apply_merge", real)
    second.open(ws)
    assert second.tag_names() == ["乙", "甲"]


def test_hostile_content_stays_inside_the_workspace(machines, tmp_path):
    """数据包可能来自别人：跳出工作区的路径、循环的父标签、错误类型都进不了数据库。"""
    first, _ = machines
    ws = tmp_path / "ws"
    a, = _files(ws, "a.txt")
    one, two, three = (uuid.uuid4().hex for _ in range(3))
    state = {
        "tags": {
            one: {"name": "环一", "parent": two}, two: {"name": "环二", "parent": one},
            three: {"name": "好的", "cover": {"file": "../../secret.png"}, "parent": 5}, "bad": {"name": 3}, "worse": [],
        },
        "files": {
            "a.txt": {"size": "x", "mtime": True, "tags": [three, "nope", 7], "year": 99999, "stills": ["../../x.png"]},
            "../outside.txt": {"tags": [three]}, "C:/windows/x.txt": {"tags": [three]},
        },
        "libraries": {"l1": {"name": "库", "roots": [".."], "facets": []}, "l2": {"name": "库二", "roots": [""], "facets": [three]}},
        "folders": {"..": {"file": "a.txt"}, "x": {"image": "covers/../../evil.jpg"}},
        "order": [three, 1, one],
    }
    body = {"revision": "r", "history": [], "saved_at": 1, "state": state}
    pack_format.save(_pack(ws), zlib.compress(json.dumps(body).encode()), [], lambda _: None, None)
    first.open(ws)
    assert first.errors == []
    assert first.tags_of(a) == ["好的"] and first.pending() == []
    assert first.libraries() == {"库二": [ws.as_posix()]}
    with first.repo() as repo:
        assert _find_tag(repo, "好的").cover_path is None
        tags = {tag.id: tag.parent_id for tag in repo.list_tags()}
        assert len(tags) == 3 and sum(parent is None for parent in tags.values()) == 2


def _set_cover(name: str):
    """给标签换一张上传的封面。"""
    def edit(repo: Repo) -> None:
        """写进数据库。"""
        buffer = io.BytesIO()
        Image.effect_noise((300, 300), 90).convert("RGB").save(buffer, "PNG")
        path = cover_store.save_uploaded_cover(buffer.getvalue(), cover_store.covers_dir())
        _find_tag(repo, name).cover_path = path.as_posix()
    return edit


def test_saving_only_appends(machines, tmp_path):
    """改标签时图片不重写，只在末尾追加；作废的内容多了会整理掉，不再用的图片也随之去掉。"""
    first, second = machines
    ws = tmp_path / "ws"
    a, _ = _both_open(first, first, ws, "a.txt", "b.txt")
    first.edit(_set_cover("甲"))
    first.save()
    images, before = _pack_images(ws), _pack(ws).read_bytes()
    assert len(images) == 1
    first.tag("丙", ws)
    first.save()
    after = _pack(ws).read_bytes()
    assert after[12288:len(before)] == before[12288:] and len(after) - len(before) < 5000

    first.edit(_set_cover("甲"))
    first.save()
    assert len(_pack_images(ws)) == 1 and _pack_images(ws) != images
    size = _pack(ws).stat().st_size
    pack_format._COMPACT_MIN_BYTES, original = 0, pack_format._COMPACT_MIN_BYTES
    try:
        first.tag("丁", ws)
        first.save()
    finally:
        pack_format._COMPACT_MIN_BYTES = original
    assert _pack(ws).stat().st_size < size * 0.7
    assert sorted(path.name for path in ws.iterdir()) == [PACK_FILE, "a.txt", "b.txt"]
    compacted = _pack(ws).read_bytes()
    first.open(ws)
    first.save()
    assert _pack(ws).read_bytes() == compacted and first.errors == []
    second.open(ws)
    assert second.tag_names() == ["丁", "丙", "乙", "甲"] and second.tags_of(a) == ["乙", "甲"]
    with second.repo() as repo:
        assert Path(_find_tag(repo, "甲").cover_path).is_file()


def test_interrupted_save_keeps_the_previous_one(machines, tmp_path, monkeypatch):
    """写到一半断电：任何一步停下，读到的都是上一次完整保存的内容，之后能接着保存。"""
    first, _ = machines
    ws = tmp_path / "ws"
    _both_open(first, first, ws, "a.txt", "b.txt")
    before = pack_format.read_data(_pack(ws))
    real = pack_format._write_at
    data = b"new" * 500
    for step in range(4):
        calls = []

        def cut(file, position, raw) -> None:
            """第几次写入时只写下一半。"""
            calls.append(position)
            if len(calls) > step:
                real(file, position, raw[:len(raw) // 2])
                raise OSError(5, "断电")
            real(file, position, raw)

        monkeypatch.setattr(pack_format, "_write_at", cut)
        with pytest.raises(OSError):
            pack_format.save(
                _pack(ws), data, ["x" * 32], lambda _: b"image" * 100, pack_format.file_stamp(_pack(ws)),
            )
        assert pack_format.read_data(_pack(ws)) == before
    monkeypatch.setattr(pack_format, "_write_at", real)
    assert pack_format.save(_pack(ws), data, ["x" * 32], lambda _: b"image" * 100, pack_format.file_stamp(_pack(ws)))
    assert pack_format.read_data(_pack(ws)) == data
    assert list(pack_format.read_images(_pack(ws), ["x" * 32, "y" * 32], 1000)) == [b"image" * 100, None]


@pytest.mark.skipif(sys.platform != "win32", reason="隐藏属性只有 Windows 有")
def test_pack_is_hidden_unless_the_user_shows_it(tmp_path):
    """新建的数据包默认隐藏；用户取消隐藏后，保存和整理都不再改回去。"""
    path = tmp_path / PACK_FILE
    assert pack_format.save(path, b"1", [], lambda _: None, None) and pack_format._is_hidden(path)
    ctypes.windll.kernel32.SetFileAttributesW(str(path), 128)
    assert pack_format.save(path, b"2", [], lambda _: None, pack_format.file_stamp(path))
    assert pack_format._write_new(path, pack_format.file_stamp(path), lambda file: None)
    assert not pack_format._is_hidden(path)


def test_two_programs_saving_at_once(tmp_path):
    """两个程序同时往一个文件里保存：不会互相盖掉，文件始终读得出来。"""
    path = tmp_path / PACK_FILE
    pack_format.save(path, b"0", [], lambda _: None, None)
    script = (
        "import sys; from pathlib import Path; from app.services import pack_format as p\n"
        "path, name, done = Path(sys.argv[1]), sys.argv[2], 0\n"
        "while done < 60:\n"
        "    stamp = p.file_stamp(path); p.read_data(path)\n"
        "    done += p.save(path, (name * 3000 + str(done)).encode(), [], lambda _: None, stamp)\n"
    )
    root = Path(__file__).parents[1]
    running = [subprocess.Popen([sys.executable, "-c", script, str(path), name], cwd=root) for name in "ab"]
    assert [process.wait(timeout=60) for process in running] == [0, 0]
    with open(path, "rb") as file:
        assert pack_format._read_directory(file).sequence == 121


def test_tag_order_covers_both_copies_of_a_workspace(machines, tmp_path):
    """同一个文件夹有两份时标签 uid 相同：全局视图排好的顺序对两份都有效。"""
    from app.api.models import TagOrderDTO
    from app.api.routes import get_tag_order, set_tag_order

    first, _ = machines
    ws = tmp_path / "ws"
    ws.mkdir()
    for name in ("甲", "乙", "丙"):
        first.tag(name, ws)
    first.open(ws)
    first.open(ws, _copy(ws, tmp_path / "copy"))
    with first.repo() as repo:
        ids = {(tag.workspace == ws.as_posix(), tag.name): tag.id for tag in repo.list_tags()}
        mine = [ids[True, name] for name in ("丙", "乙", "甲")]
        asyncio.run(set_tag_order(TagOrderDTO(tag_ids=mine), repo=repo))
        order = asyncio.run(get_tag_order(repo=repo)).tag_ids
    assert [tag_id for tag_id in order if tag_id in mine] == mine and len(order) == 6


def test_tag_order_api_round_trip(machines, tmp_path):
    """标签顺序接口：没排过时为空，保存后按顺序读回，删掉的标签不再出现。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api.routes import router

    first, _ = machines
    ws = tmp_path / "ws"
    ws.mkdir()
    first.tag("甲", ws)
    first.tag("乙", ws)
    with first.repo() as repo:
        ids = [_find_tag(repo, "乙").id, _find_tag(repo, "甲").id]
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    assert client.get("/api/tags/order", params={"root": str(ws)}).json()["tag_ids"] is None
    assert client.put("/api/tags/order", json={"root": str(ws), "tag_ids": [*ids, 999]}).status_code == 200
    assert client.get("/api/tags/order", params={"root": str(ws)}).json()["tag_ids"] == ids
    assert client.get("/api/tags/order").json()["tag_ids"] is None
    first.edit(lambda repo: repo.delete_tag(ids[0]))
    assert client.get("/api/tags/order", params={"root": str(ws)}).json()["tag_ids"] == ids[1:]


# ---------------------------------------------------------------- 打开软件的完整流程


@pytest.mark.asyncio
async def test_opening_the_app_scans_and_loads_by_itself(machines, tmp_path, monkeypatch):
    """前端只要报上工作区列表：该读的自动扫描并读入，读不到的跳过；同时发起的手动扫描不报错。"""
    from app.api import websocket
    from app.services import workspace_pack

    first, second = machines
    one, two = tmp_path / "one", tmp_path / "two"
    a, _ = _shared_library(first, one, two)
    two.rename(tmp_path / "unplugged")

    events: list[tuple[str, dict]] = []

    async def emit(event, data=None, **_kwargs) -> None:
        """记下发给前端的事件。"""
        events.append((event, data))

    second.use()
    monkeypatch.setattr(websocket.sio, "emit", emit)
    monkeypatch.setattr(workspace_pack, "_service", second.service)
    websocket.connected_clients.add("sid")
    try:
        await websocket.subscribe_workspace("sid", {"paths": [str(one), str(two)]})
        await websocket.start_scan("sid", {"path": str(one)})
        deadline = time.monotonic() + 15
        while websocket._pack_scans and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        names = [name for name, _ in events]
        assert names.count("scan_completed") == 1 and "scan_error" not in names
        assert second.loaded == [one.as_posix()]
        assert second.service._opened == {"sid": {one.as_posix(), two.as_posix()}}
        # 再订阅一次（窗口刷新、重连）：没有新内容，不再扫描
        events.clear()
        await websocket.subscribe_workspace("sid", {"paths": [str(one), str(two)]})
        assert not websocket._pack_scans and "scan_started" not in [name for name, _ in events]
    finally:
        await websocket.disconnect("sid")
    assert second.service._opened == {}
    assert second.tags_of(a) == ["甲导"]
