"""标签包里的封面与照片：导出带上、换机导入还原、损坏与缺失的处理"""

from __future__ import annotations

import gzip
import io
import json
import shutil
import struct
from pathlib import Path

import pytest
from fastapi import HTTPException
from PIL import Image

from app.api import routes
from app.api.models import (
    ImportCommitRequestDTO,
    ImportFileDecisionDTO,
    ImportPreviewRequestDTO,
    TagExportRequestDTO,
)
from app.config import settings
from app.db.models import File, FileTag, FolderCover, MediaMeta, MediaStill, Tag
from app.db.repo import Repo
from app.services import cover_store, tag_transfer
from app.services.import_session import get_import_store
from app.services.tag_transfer import MAGIC_HEADER, export_workspace


def _png(color: tuple[int, int, int], size: tuple[int, int] = (8, 6)) -> bytes:
    """生成一张纯色 PNG，不同颜色的内容不同。"""
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, "PNG")
    return buffer.getvalue()


@pytest.fixture
def dirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """把封面目录与照片目录指到临时目录。"""
    covers, stills = tmp_path / "data" / "covers", tmp_path / "data" / "stills"
    monkeypatch.setattr(settings, "covers_dir", str(covers))
    monkeypatch.setattr(settings, "stills_dir", str(stills))
    return covers, stills


def _index(repo: Repo, path: Path, content: bytes = b"movie", file_type: str = "video") -> File:
    """在磁盘上建一个文件并登记进库。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    stat = path.stat()
    row = File(
        path=path.as_posix(), parent_dir=path.parent.as_posix(), name=path.name, ext=path.suffix,
        size=stat.st_size, type=file_type, modified_at=stat.st_mtime,
    )
    repo.session.add(row)
    repo.session.flush()
    return row


def _tag(repo: Repo, name: str, parent: Tag | None = None, kind: str | None = None, cover: str | None = None) -> Tag:
    """新建一个全局标签，可带维度类型与封面。"""
    row = Tag(name=name, parent_id=parent.id if parent else None, facet_kind=kind, cover_path=cover)
    repo.session.add(row)
    repo.session.flush()
    return row


def _move_to_other_machine(repo: Repo, dirs: tuple[Path, Path], source: Path, target: Path, names: list[str]) -> dict[str, int]:
    """模拟换机：清空数据库与应用数据目录，把几个文件放进另一个工作区。

    Returns:
        {相对路径: 新的文件 ID}
    """
    for model in (MediaStill, MediaMeta, FileTag, FolderCover, File, Tag):
        repo.session.query(model).delete()
    repo.session.commit()
    repo.session.expire_all()
    for folder in dirs:
        shutil.rmtree(folder, ignore_errors=True)
    ids = {}
    for name in names:
        (target / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / name, target / name)
        stat = (target / name).stat()
        row = File(
            path=(target / name).as_posix(), parent_dir=(target / name).parent.as_posix(), name=Path(name).name,
            ext=Path(name).suffix, size=stat.st_size, type="video", modified_at=stat.st_mtime,
        )
        repo.session.add(row)
        repo.session.flush()
        ids[name] = int(row.id)
    repo.session.commit()
    return ids


async def _import(repo: Repo, pack: Path, workspace: Path, **decisions):
    """走一遍预览与提交接口，返回提交统计。"""
    preview = await routes.import_preview(ImportPreviewRequestDTO(workspace=str(workspace), path=str(pack)), repo=repo)
    summary = await routes.import_commit(ImportCommitRequestDTO(token=preview.token, **decisions), repo=repo)
    repo.session.expire_all()
    return summary


@pytest.mark.asyncio
async def test_covers_and_stills_survive_moving_to_another_machine(repo: Repo, dirs, tmp_path: Path):
    """头像、手动封面、照片墙、目录封面与没有标签的文件的片名，换一台机器后全部还原。"""
    ws, other, pack = tmp_path / "ws", tmp_path / "other", tmp_path / "out.thpack"
    avatar = cover_store.save_uploaded_cover(_png((1, 0, 0)))
    poster = cover_store.save_uploaded_still(_png((2, 0, 0)))
    second = cover_store.save_uploaded_still(_png((3, 0, 0)))
    folder_image = cover_store.save_uploaded_cover(_png((4, 0, 0)))
    actor = _tag(repo, "演员", kind="person")
    leslie = _tag(repo, "张国荣", parent=actor, cover=avatar.as_posix())
    tagged = _index(repo, ws / "电影" / "a.mkv", b"aaa")
    untagged = _index(repo, ws / "电影" / "b.mkv", b"bbbb")
    repo.session.add(FileTag(file_id=tagged.id, tag_id=leslie.id))
    repo.set_media_meta(tagged.id, {"cover_path": poster.as_posix()})
    for still in (second, poster):
        repo.add_media_still(tagged.id, still.as_posix())
    repo.set_media_meta(untagged.id, {"title": "春光乍泄", "year": 1997})
    repo.session.add(FolderCover(
        folder_path=(ws / "电影").as_posix(), cover_path=folder_image.as_posix(), workspace=ws.as_posix(),
    ))
    repo.session.commit()

    result = await routes.export_tags(TagExportRequestDTO(workspace=str(ws), target=str(pack)), repo=repo)
    assert (result.images, result.images_failed) == (4, 0)

    ids = _move_to_other_machine(repo, dirs, ws, other, ["电影/a.mkv", "电影/b.mkv"])
    summary = await _import(repo, pack, other)
    assert (summary.covers_written, summary.stills_written, summary.images_failed) == (3, 2, 0)
    assert (summary.files_linked, summary.files_skipped, summary.meta_written) == (1, 0, 1)

    covers, stills = dirs
    restored = repo.session.query(Tag).filter_by(name="张国荣").one()
    assert Path(restored.cover_path).read_bytes() == _png((1, 0, 0))
    assert Path(restored.cover_path).parent == covers
    paths = [row.path for row in repo.list_media_stills(ids["电影/a.mkv"])]
    assert [Path(path).read_bytes() for path in paths] == [_png((3, 0, 0)), _png((2, 0, 0))]
    metas = repo.get_media_meta_map(ids.values())
    # 照片同时当封面时两处是同一个文件，界面才认得出「当前封面」
    assert metas[ids["电影/a.mkv"]].cover_path == paths[1]
    assert Path(paths[1]).parent == stills
    assert (metas[ids["电影/b.mkv"]].title, metas[ids["电影/b.mkv"]].year) == ("春光乍泄", 1997)
    folder = repo.session.query(FolderCover).one()
    assert folder.folder_path == (other / "电影").as_posix()
    assert Path(folder.cover_path).read_bytes() == _png((4, 0, 0))

    # 再导入一次：都已经有了，什么都不重复写
    again = await _import(repo, pack, other)
    assert (again.covers_written, again.stills_written, again.meta_written, again.images_failed) == (0, 0, 0, 0)


@pytest.mark.asyncio
async def test_local_covers_are_kept(repo: Repo, dirs, tmp_path: Path):
    """本地已经设过的封面不覆盖，照片接在本地已有的后面。"""
    ws, pack = tmp_path / "ws", tmp_path / "out.thpack"
    theirs, still = cover_store.save_uploaded_cover(_png((1, 0, 0))), cover_store.save_uploaded_still(_png((2, 0, 0)))
    tag = _tag(repo, "类型", kind="category", cover=theirs.as_posix())
    movie = _index(repo, ws / "a.mkv")
    repo.set_media_meta(movie.id, {"cover_path": theirs.as_posix()})
    repo.add_media_still(movie.id, still.as_posix())
    repo.session.commit()
    export_workspace(repo, str(ws), pack)

    mine = cover_store.save_uploaded_cover(_png((9, 0, 0))).as_posix()
    own_still = cover_store.save_uploaded_still(_png((8, 0, 0))).as_posix()
    tag.cover_path = mine
    repo.set_media_meta(movie.id, {"cover_path": None, "cover_mode": "thumbnail"})
    repo.session.query(MediaStill).delete()
    repo.add_media_still(movie.id, own_still)
    repo.session.commit()

    summary = await _import(repo, pack, ws)
    assert (summary.covers_written, summary.stills_written) == (0, 1)
    assert repo.session.get(Tag, tag.id).cover_path == mine
    meta = repo.get_media_meta_map([movie.id])[movie.id]
    assert (meta.cover_path, meta.cover_mode) == (None, "thumbnail")
    assert [Path(row.path).name for row in repo.list_media_stills(movie.id)] == [Path(own_still).name, still.name]


@pytest.mark.asyncio
async def test_workspace_images_are_referenced_when_present(repo: Repo, dirs, tmp_path: Path):
    """用工作区里的图片或视频当封面：目标工作区有同一个文件时直接引用，没有才用包里的图。"""
    ws, other, pack = tmp_path / "ws", tmp_path / "other", tmp_path / "out.thpack"
    (ws / "图").mkdir(parents=True)
    (ws / "图" / "在.png").write_bytes(_png((1, 0, 0)))
    (ws / "图" / "不在.png").write_bytes(_png((2, 0, 0)))
    _index(repo, ws / "片.mkv", b"not an image")
    _tag(repo, "甲", cover=(ws / "图" / "在.png").as_posix())
    _tag(repo, "乙", cover=(ws / "图" / "不在.png").as_posix())
    _tag(repo, "丙", cover=(ws / "片.mkv").as_posix())
    _tag(repo, "丁", cover=(tmp_path / "已删除.png").as_posix())
    repo.session.commit()
    summary = export_workspace(repo, str(ws), pack)
    assert (summary.images, summary.images_failed) == (2, 1)

    _move_to_other_machine(repo, dirs, ws, other, ["片.mkv"])
    (other / "图").mkdir()
    shutil.copy2(ws / "图" / "在.png", other / "图" / "在.png")
    imported = await _import(repo, pack, other)
    assert (imported.covers_written, imported.images_failed) == (3, 0)
    covers = {tag.name: tag.cover_path for tag in repo.session.query(Tag)}
    assert covers["甲"] == (other / "图" / "在.png").as_posix()
    assert Path(covers["乙"]).parent == dirs[0]
    assert covers["丙"] == (other / "片.mkv").as_posix()
    assert covers["丁"] is None


def test_large_workspace_image_is_scaled_down(repo: Repo, dirs, tmp_path: Path):
    """工作区里的大图当封面时，包里带的是缩小后的版本。"""
    ws, pack = tmp_path / "ws", tmp_path / "out.thpack"
    ws.mkdir()
    Image.effect_noise((2400, 1200), 80).convert("RGB").save(ws / "大图.png")
    _tag(repo, "甲", cover=(ws / "大图.png").as_posix())
    repo.session.commit()
    export_workspace(repo, str(ws), pack)

    from app.services import pack_images

    with open(pack, "rb") as source:
        ((_, raw),) = pack_images._iter_images(tag_transfer.open_thpack(source), {"p_0"})
    with Image.open(io.BytesIO(raw)) as image:
        assert (image.format, image.size) == ("WEBP", (1600, 800))


def test_pack_with_images_is_still_one_json_object(repo: Repo, dirs, tmp_path: Path):
    """带图的标签包整体仍是一个合法的 JSON 对象，版本号不变，旧版本照常读取。"""
    ws, pack = tmp_path / "ws", tmp_path / "out.thpack"
    ws.mkdir()
    for index in range(3):
        _tag(repo, f"标签{index}", cover=cover_store.save_uploaded_cover(_png((index, 0, 0))).as_posix())
    repo.session.commit()
    export_workspace(repo, str(ws), pack)
    raw = pack.read_bytes()
    assert raw[:5] == MAGIC_HEADER + bytes([4])
    body = json.loads(gzip.decompress(raw[5:]).decode("utf-8"))
    assert len(body["images"]) == 3
    assert {tag["cover"]["image"] for tag in body["tags"]} == set(body["images"])


@pytest.mark.asyncio
async def test_skipped_files_bring_no_images(repo: Repo, dirs, tmp_path: Path):
    """用户选择跳过的文件，它的封面与照片不导入，也不落盘。"""
    ws, other, pack = tmp_path / "ws", tmp_path / "other", tmp_path / "out.thpack"
    movie = _index(repo, ws / "a.mkv")
    repo.set_media_meta(movie.id, {"cover_path": cover_store.save_uploaded_cover(_png((1, 0, 0))).as_posix()})
    repo.add_media_still(movie.id, cover_store.save_uploaded_still(_png((2, 0, 0))).as_posix())
    repo.session.commit()
    export_workspace(repo, str(ws), pack)
    _move_to_other_machine(repo, dirs, ws, other, ["a.mkv"])

    summary = await _import(repo, pack, other, file_decisions=[ImportFileDecisionDTO(rel_path="a.mkv", file_ids=[])])
    assert (summary.covers_written, summary.stills_written, summary.files_skipped) == (0, 0, 1)
    assert not dirs[0].exists() and not dirs[1].exists()


@pytest.mark.asyncio
async def test_changed_or_truncated_pack_is_rejected_before_writing(repo: Repo, dirs, tmp_path: Path):
    """预览之后标签包被改动、或图片那一段不完整：提交返回 400，数据库没有任何写入。"""
    ws, pack = tmp_path / "ws", tmp_path / "out.thpack"
    ws.mkdir()
    buffer = io.BytesIO()
    Image.effect_noise((400, 400), 80).convert("RGB").save(buffer, "PNG")
    _tag(repo, "甲", cover=cover_store.save_uploaded_cover(buffer.getvalue()).as_posix())
    repo.session.commit()
    export_workspace(repo, str(ws), pack)
    repo.session.query(Tag).delete()
    repo.session.commit()
    whole = pack.read_bytes()

    preview = await routes.import_preview(ImportPreviewRequestDTO(workspace=str(ws), path=str(pack)), repo=repo)
    pack.write_bytes(whole + b"\0")
    with pytest.raises(HTTPException) as changed:
        await routes.import_commit(ImportCommitRequestDTO(token=preview.token), repo=repo)
    get_import_store().discard(preview.token)
    assert changed.value.status_code == 400

    pack.write_bytes(whole[: len(whole) // 2])
    with pytest.raises(HTTPException) as truncated:
        await _import(repo, pack, ws)
    assert truncated.value.status_code == 400
    assert repo.session.query(Tag).count() == 0


@pytest.mark.asyncio
async def test_broken_image_is_counted_and_the_rest_imported(repo: Repo, dirs, tmp_path: Path):
    """包里某张图不是图片：其余照常导入，这张计入 images_failed。"""
    pack = tmp_path / "in.thpack"
    body = json.dumps({
        "schema_version": 4, "files": [],
        "tags": [{"export_id": "t_1", "name": "甲", "cover": {"image": "i_bad", "file": "../外面.png", "size": 1}}],
    })
    text = body[:-1] + ',"images":{\n"i_bad": "aGVsbG8="\n}}'
    pack.write_bytes(MAGIC_HEADER + bytes([4]) + gzip.compress(text.encode("utf-8")))
    summary = await _import(repo, pack, tmp_path)
    assert (summary.tags_created, summary.covers_written, summary.images_failed) == (1, 0, 1)
    assert repo.session.query(Tag).one().cover_path is None


def test_failed_export_keeps_the_previous_pack(repo: Repo, dirs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """导出中途失败：原来的标签包不变，也不留下临时文件。"""
    out = tmp_path / "out"
    out.mkdir()
    target = out / "a.thpack"
    target.write_bytes(b"old")

    def fail(*args):
        """模拟磁盘写满。"""
        raise OSError("磁盘已满")

    monkeypatch.setattr(tag_transfer.pack_images, "write_body", fail)
    with pytest.raises(OSError):
        export_workspace(repo, str(tmp_path / "ws"), target)
    assert [item.name for item in out.iterdir()] == ["a.thpack"]
    assert target.read_bytes() == b"old"


@pytest.mark.asyncio
async def test_photo_with_malformed_exif_does_not_break_export(repo: Repo, dirs, tmp_path: Path):
    """EXIF 不规范的大图转不了码：包里只留相对路径，其余内容照常导出。"""
    ws, pack = tmp_path / "ws", tmp_path / "out.thpack"
    ws.mkdir()
    # 方向标签要求旋转，而 XResolution 写成了文本：Pillow 旋转后重写 EXIF 时抛 TypeError
    exif = b"Exif\x00\x00" + b"II*\x00" + struct.pack("<IH", 8, 2)
    exif += struct.pack("<HHIHH", 0x0112, 3, 1, 6, 0) + struct.pack("<HHI4s", 0x011A, 2, 4, b"abc\x00") + bytes(4)
    photo = ws / "bad.jpg"
    Image.effect_noise((1600, 1600), 100).convert("RGB").save(photo, quality=95, exif=exif)
    assert photo.stat().st_size > 1024 * 1024
    repo.session.add(FolderCover(folder_path=ws.as_posix(), cover_path=photo.as_posix(), workspace=ws.as_posix()))
    repo.session.commit()

    result = await routes.export_tags(TagExportRequestDTO(workspace=str(ws), target=str(pack)), repo=repo)
    assert (result.images, result.images_failed) == (0, 0)
    with open(pack, "rb") as source:
        cover = tag_transfer.parse_thpack(source).folder_covers[0].cover
    assert (cover.file_rel, cover.image) == ("bad.jpg", None)


def test_export_removes_leftovers_of_an_interrupted_export(repo: Repo, tmp_path: Path):
    """上次导出中途被结束时留下的临时文件，下次导出到同一目录时清掉。"""
    ws = tmp_path / "ws"
    ws.mkdir()
    leftover = tmp_path / ".taghive-export.0123.tmp"
    leftover.write_bytes(b"partial")
    export_workspace(repo, str(ws), tmp_path / "out.thpack")
    assert (tmp_path / "out.thpack").is_file()
    assert not list(tmp_path.glob(".taghive-export.*"))


@pytest.mark.asyncio
async def test_folder_cover_follows_the_folder_name_on_disk(repo: Repo, dirs, tmp_path: Path):
    """两台机器上目录名大小写不同时，封面记在目标机器的实际写法上。"""
    ws, other, pack = tmp_path / "ws", tmp_path / "other", tmp_path / "out.thpack"
    (ws / "Movies" / "Old").mkdir(parents=True)
    (other / "movies" / "old").mkdir(parents=True)
    if not (other / "Movies").is_dir():
        pytest.skip("文件系统区分大小写")
    image = cover_store.save_uploaded_cover(_png((9, 9, 0)))
    repo.session.add(FolderCover(
        folder_path=(ws / "Movies" / "Old").as_posix(), cover_path=image.as_posix(), workspace=ws.as_posix(),
    ))
    repo.session.commit()
    export_workspace(repo, str(ws), pack)

    assert (await _import(repo, pack, other)).covers_written == 1
    folder = (other / "movies" / "old").as_posix()
    assert repo.get_folder_covers([folder])
    assert (await _import(repo, pack, other)).covers_written == 0


@pytest.mark.asyncio
async def test_manual_tag_order_survives_import(repo: Repo, dirs, tmp_path: Path):
    """手工排好的标签顺序：导入新建的标签按同样的先后列出。"""
    ws, other, pack = tmp_path / "ws", tmp_path / "other", tmp_path / "out.thpack"
    ws.mkdir()
    other.mkdir()
    first, second, third = (_tag(repo, name) for name in ("甲", "乙", "丙"))
    child_a, child_b = _tag(repo, "子一", parent=first), _tag(repo, "子二", parent=first)
    order = [third.id, child_b.id, first.id, child_a.id, second.id]
    repo.session.commit()
    await routes.export_tags(TagExportRequestDTO(workspace=str(ws), target=str(pack), tag_order=order), repo=repo)

    _move_to_other_machine(repo, dirs, ws, other, [])
    await _import(repo, pack, other)
    tags = repo.list_tags(str(other))
    assert [tag.name for tag in tags if tag.parent_id is None] == ["丙", "甲", "乙"]
    assert [tag.name for tag in tags if tag.parent_id is not None] == ["子二", "子一"]
