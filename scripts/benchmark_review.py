"""用隔离合成库做性能基准，不访问用户文件，也不读写用户的数据库。

场景由 --scenario 选择，缺省为 search（与不带参数直接运行时的行为一致）：

- search：搜索首屏及深页，比较自然排序索引的效果，
  结果写入 reports/optimization-benchmark-2026-11-12.json；
- media-library：媒体库的取值墙、计数与带两组条件的文件首屏（TEST-022），
  结果写入 reports/media-library-benchmark-2026-11-18.json（2026-11-17 的同名文件是优化前的结果）；
- all：依次运行以上两个场景。

每个场景都在 <仓库>/.audit-tmp 下的临时目录里新建数据库，结束后释放连接并删除目录。
"""

import argparse
import asyncio
import gc
import json
import math
import platform
import random
import sqlite3
import statistics
import sys
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src-python'))
from sqlalchemy import func, insert, select, text
from app.core.query_cache import get_query_cache
from app.db import session as db
from app.db.models import File, FileTag, MediaMeta, Tag
from app.db.repo import Repo
from app.api import library as library_api
from app.api.routes import _build_search_result
from app.api.models import LibrarySummaryRequestDTO, MediaLibraryCreateDTO, SearchQueryDTO


@contextmanager
def isolated_database(prefix):
    """在 <仓库>/.audit-tmp 下建一个临时数据库并切换全局引擎到它。

    退出时（含异常）释放连接池并复位全局引擎，Windows 上临时目录才能删掉。

    Args:
        prefix: 临时目录名前缀

    Yields:
        临时数据库文件路径
    """
    (ROOT / '.audit-tmp').mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=prefix, dir=ROOT / '.audit-tmp', ignore_cleanup_errors=True) as directory:
        db_path = Path(directory) / 'benchmark.db'
        db.init_db(db_path)
        try:
            yield db_path
        finally:
            db._engine.dispose()
            db._engine = None; db._engine_path = None


def write_report(name, payload):
    """把基准结果写入 reports/ 下的 JSON。

    Args:
        name: 文件名
        payload: 可序列化为 JSON 的结果

    Returns:
        写入的文件路径
    """
    output = ROOT / 'reports' / name
    output.parent.mkdir(exist_ok=True)
    output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    return output


# ---------- 搜索场景 ----------


def measure(repo, offset):
    """记录首次请求及七次重复请求的 P50/P95（非 OS 冷缓存）。"""
    samples = []
    for _ in range(8):
        repo.session.expunge_all()
        start = time.perf_counter()
        result = _build_search_result(SearchQueryDTO(root='/benchmark', sort_by='name', offset=offset, limit=500), repo)
        assert len(result.files) == 500
        samples.append((time.perf_counter() - start) * 1000)
    warm = sorted(samples[1:])
    return {'first_request_ms': round(samples[0], 2), 'p50_ms': round(statistics.median(warm), 2),
            'p95_ms': round(warm[math.ceil(.95 * len(warm)) - 1], 2), 'samples': 7}


def run_search_scenario():
    """生成两种规模的基准，并比较自然排序索引效果。"""
    rows = []
    with isolated_database('optimization-benchmark-'):
        with db.get_session() as session:
            repo = Repo(session)
            previous = 0
            for count in [10000, 100000]:
                for start in range(previous, count, 1000):
                    session.execute(insert(File), [dict(path=f'/benchmark/folder-{i % 40}/file-{i}.png',
                        parent_dir=f'/benchmark/folder-{i % 40}', name=f'file-{i}.png', type='image',
                        size=i, modified_at=1700000000.) for i in range(start, min(count, start + 1000))])
                session.commit()
                for indexed in [False, True]:
                    if indexed:
                        session.execute(text('CREATE INDEX IF NOT EXISTS idx_files_name_natural ON files(name COLLATE "NATURAL", id)'))
                    else:
                        session.execute(text('DROP INDEX IF EXISTS idx_files_name_natural'))
                    session.commit()
                    for offset in [0, count - 500]:
                        row = dict(count=count, offset=offset, natural_index=indexed, **measure(repo, offset))
                        rows.append(row); print(json.dumps(row), flush=True)
                previous = count
    write_report('optimization-benchmark-2026-11-12.json', {'python': platform.python_version(), 'platform': platform.platform(),
        'scope': 'search API builder including count, 500 DTOs and tag query; warm process/OS cache; 7 repeated samples',
        'results': rows})


# ---------- 媒体库场景（TEST-022） ----------

MEDIA_WORKSPACE = 'D:/benchmark-media'
MEDIA_ROOT = f'{MEDIA_WORKSPACE}/movies'
MEDIA_FILE_COUNT = 100_000
MEDIA_FOLDER_COUNT = 1_000
MEDIA_TITLE_RATIO = .3          # 填了片名与年份的文件比例
MEDIA_SAMPLES = 30              # 首次请求之后的重复次数
MEDIA_TARGET_P95_MS = 150.0
MEDIA_SEED = 20261117
MEDIA_REPORT = 'media-library-benchmark-2026-11-18.json'
# 合成文件名与片名用的词
TITLE_WORDS = ('Silent', 'Golden', 'Midnight', 'Broken', 'Lost', 'Crimson', 'Last', 'Hidden', 'Eternal', 'Wild',
               'Northern', 'Paper', 'Iron', 'Glass', 'Velvet', 'Hollow', 'Burning')
TITLE_NOUNS = ('River', 'City', 'Dream', 'Road', 'Sky', 'Heart', 'Shadow', 'Garden', 'Storm', 'Mountain',
               'Harbor', 'Mirror', 'Letter', 'Island', 'Winter', 'Summer', 'Station', 'Empire', 'Echo')


@dataclass(frozen=True)
class FacetSpec:
    """合成数据里一个维度的形状。

    Attributes:
        name: 维度名称
        kind: facet_kind，person 或 category
        values: 取值个数（维度的直接子标签）
        per_file: 每个文件带几个该维度的取值，((个数, 概率), ...)
        exponent: 取值热度的 Zipf 指数，第 k 热的取值权重为 1/k^exponent，越大越集中在头部
    """

    name: str
    kind: str
    values: int
    per_file: tuple
    exponent: float


# 每个文件平均 1.6 + 1.05 + 3.35 = 6 个取值；5% 的文件没有导演，计入「未整理」
MEDIA_FACETS = (
    FacetSpec('类型', 'category', 60, ((1, .5), (2, .4), (3, .1)), 1.0),
    FacetSpec('导演', 'person', 400, ((0, .05), (1, .85), (2, .1)), .7),
    FacetSpec('演员', 'person', 1540, ((2, .2), (3, .35), (4, .35), (5, .1)), .6),
)


def zipf_cum_weights(count, exponent):
    """生成 Zipf 型的累计权重，供 random.choices 的 cum_weights 使用。

    Args:
        count: 取值个数
        exponent: Zipf 指数

    Returns:
        长度为 count 的累计权重列表
    """
    total, cumulative = 0.0, []
    for rank in range(1, count + 1):
        total += rank ** -exponent
        cumulative.append(total)
    return cumulative


def pick_distinct(rng, population, cum_weights, k):
    """按权重不重复地抽取 k 个取值。

    Args:
        rng: 随机数发生器
        population: 候选取值
        cum_weights: 与 population 对应的累计权重
        k: 要抽取的个数，不超过候选数

    Returns:
        抽中的取值集合
    """
    chosen = set()
    while len(chosen) < k:
        chosen.update(rng.choices(population, cum_weights=cum_weights, k=k - len(chosen)))
    return chosen


def media_file_row(index, rng):
    """生成一个合成视频文件的 files 行。

    Args:
        index: 文件序号
        rng: 随机数发生器

    Returns:
        可直接用于 insert(File) 的字典
    """
    folder = f'{MEDIA_ROOT}/shelf-{index % MEDIA_FOLDER_COUNT:03d}'
    name = f'{rng.choice(TITLE_WORDS)}.{rng.choice(TITLE_NOUNS)}.{index}.{1950 + index % 75}.1080p.mkv'
    return dict(path=f'{folder}/{name}', parent_dir=folder, name=name, ext='mkv', size=700_000_000 + index,
                type='video', modified_at=1700000000. + index, duration=4800. + index % 3600)


def build_media_library_data(session, rng):
    """在空库里生成媒体库的合成数据并提交。

    内容：3 个维度及其取值、MEDIA_FILE_COUNT 个位于范围目录下的视频、
    按 MEDIA_FACETS 的分布挂上的取值、MEDIA_TITLE_RATIO 比例文件的片名与年份。
    写入走与扫描相同的 ORM 表（files_fts 由触发器维护），不直写 FTS 表。

    Args:
        session: 绑定到临时数据库的 Session
        rng: 固定种子的随机数发生器，保证数据可复现

    Returns:
        [(FacetSpec, 维度标签 ID, [取值 ID ...]), ...]，顺序同 MEDIA_FACETS
    """
    facets = []
    for spec in MEDIA_FACETS:
        # 维度与取值是全局标签（媒体库可以跨工作区）
        facet = Tag(name=spec.name, workspace=None, facet_kind=spec.kind)
        session.add(facet)
        session.flush()
        session.execute(insert(Tag), [dict(name=f'{spec.name}{number:04d}', workspace=None,
                                           parent_id=facet.id) for number in range(1, spec.values + 1)])
        value_ids = list(session.execute(select(Tag.id).where(Tag.parent_id == facet.id).order_by(Tag.id)).scalars())
        facets.append((spec, int(facet.id), value_ids))

    for start in range(0, MEDIA_FILE_COUNT, 5000):
        session.execute(insert(File), [media_file_row(index, rng)
                                       for index in range(start, min(MEDIA_FILE_COUNT, start + 5000))])
    file_ids = list(session.execute(select(File.id).order_by(File.id)).scalars())

    pickers = []
    for spec, _, value_ids in facets:
        counts, probabilities = zip(*spec.per_file)
        pickers.append((counts, probabilities, value_ids, zipf_cum_weights(len(value_ids), spec.exponent)))
    links = []
    for file_id in file_ids:
        for counts, probabilities, value_ids, cum_weights in pickers:
            for value_id in pick_distinct(rng, value_ids, cum_weights, rng.choices(counts, probabilities)[0]):
                links.append({'file_id': file_id, 'tag_id': value_id})
        if len(links) >= 50_000:
            session.execute(insert(FileTag), links)
            links = []
    if links:
        session.execute(insert(FileTag), links)

    titled = rng.sample(file_ids, int(len(file_ids) * MEDIA_TITLE_RATIO))
    session.execute(insert(MediaMeta), [dict(file_id=file_id, title=f'{rng.choice(TITLE_WORDS)} {rng.choice(TITLE_NOUNS)} {file_id}',
                                             year=1950 + file_id % 75) for file_id in titled])
    session.commit()
    return facets


def describe_media_data(session, facets):
    """统计实际生成的数据形状，写进报告。

    Args:
        session: 绑定到临时数据库的 Session
        facets: build_media_library_data 的返回值

    Returns:
        数据形状字典
    """
    def scalar(statement):
        """执行一条只返回一个值的查询。"""
        return session.execute(statement).scalar() or 0

    files = scalar(select(func.count()).select_from(File))
    shape = {'files': files, 'video_files': scalar(select(func.count()).select_from(File).where(File.type == 'video')),
             'folders': scalar(select(func.count(func.distinct(File.parent_dir)))),
             'root': MEDIA_ROOT, 'facets': []}
    total_links = 0
    for spec, facet_id, value_ids in facets:
        per_value = dict(session.execute(select(FileTag.tag_id, func.count()).where(FileTag.tag_id.in_(value_ids))
                                         .group_by(FileTag.tag_id)).all())
        links = sum(per_value.values())
        total_links += links
        shape['facets'].append({'name': spec.name, 'kind': spec.kind, 'facet_id': facet_id, 'values': len(value_ids),
                                'values_with_files': len(per_value), 'links': links,
                                'mean_values_per_file': round(links / files, 2),
                                'files_of_largest_value': max(per_value.values()), 'files_of_smallest_value': min(per_value.values()),
                                'zipf_exponent': spec.exponent})
    shape.update(values=sum(len(value_ids) for _, _, value_ids in facets), links=total_links,
                 mean_values_per_file=round(total_links / files, 2),
                 untagged_director_files=files - scalar(select(func.count(func.distinct(FileTag.file_id)))
                                                        .where(FileTag.tag_id.in_(facets[1][2]))),
                 media_meta_rows=scalar(select(func.count()).select_from(MediaMeta)))
    return shape


def top_values(session, value_ids, limit):
    """按文件数从多到少取前几个取值。

    Args:
        session: 绑定到临时数据库的 Session
        value_ids: 候选取值
        limit: 取几个

    Returns:
        [(取值 ID, 文件数), ...]
    """
    count = func.count().label('files')
    return [(int(tag_id), int(files)) for tag_id, files in session.execute(
        select(FileTag.tag_id, count).where(FileTag.tag_id.in_(value_ids))
        .group_by(FileTag.tag_id).order_by(count.desc(), FileTag.tag_id).limit(limit)).all()]


def measure_media_request(call, check, uncached=False):
    """测一个接口：首次请求单列，之后 MEDIA_SAMPLES 次取 P50/P95。

    每次请求新建 Session 与 Repo，与接口的依赖注入（get_db、get_repo）一致；
    开始前释放连接池并清空查询缓存，首次请求从新连接开始（SQLite 页缓存是冷的，
    操作系统文件缓存是热的）。

    Args:
        call: 接收 Repo、发出一次请求并返回响应 DTO 的函数
        check: 校验响应的函数，不对时抛 AssertionError
        uncached: 为真时每次请求前都清空查询缓存（不计入耗时），测的是每次都重新
            计算的开销，即写入之后第一次请求的情形；为假时按 TEST-022 的原定测法，
            重复请求可以命中上一次留下的计数、封面拼图与当页文件 ID 缓存

    Returns:
        耗时统计字典
    """
    db._engine.dispose()
    get_query_cache().clear()
    gc.collect()
    timings = []
    for _ in range(MEDIA_SAMPLES + 1):
        if uncached:
            get_query_cache().clear()
        session = db.get_session()
        try:
            start = time.perf_counter()
            result = call(Repo(session))
            timings.append((time.perf_counter() - start) * 1000)
        finally:
            session.close()
        check(result)
    warm = sorted(timings[1:])
    p95 = warm[math.ceil(.95 * len(warm)) - 1]
    return {'first_request_ms': round(timings[0], 2), 'p50_ms': round(statistics.median(warm), 2),
            'p95_ms': round(p95, 2), 'max_ms': round(warm[-1], 2), 'samples': len(warm),
            'target_met': p95 <= MEDIA_TARGET_P95_MS}


def run_media_library_scenario():
    """媒体库场景（TEST-022）：合成库上测取值墙、带一个条件的计数、带两组条件的文件首屏。"""
    with isolated_database('media-library-benchmark-'), asyncio.Runner() as runner:
        started = time.perf_counter()
        with db.get_session() as session:
            facets = build_media_library_data(session, random.Random(MEDIA_SEED))
            library = runner.run(library_api.create_library(MediaLibraryCreateDTO(
                name='电影', roots=[MEDIA_ROOT], card_style='poster',
                media_types=['video'], facet_ids=[facet_id for _, facet_id, _ in facets]), repo=Repo(session)))
            generation_seconds = time.perf_counter() - started
            shape = describe_media_data(session, facets)
            shape['generation_seconds'] = round(generation_seconds, 1)
            # 最大的维度：取值最多的那个（演员）
            wall_spec, wall_facet, wall_values = max(facets, key=lambda item: len(item[2]))
            genre_spec, genre_facet, genre_values = facets[0]
            (first_genre, first_files), (second_genre, _) = top_values(session, genre_values, 2)
            both_files = session.execute(text(
                'SELECT count(*) FROM file_tags a JOIN file_tags b ON b.file_id = a.file_id AND b.tag_id = :second '
                'WHERE a.tag_id = :first'), {'first': first_genre, 'second': second_genre}).scalar()
        print(json.dumps({'data': shape}, ensure_ascii=False), flush=True)

        files_query = dict(roots=library.roots, types=library.media_types, tag_groups=[[first_genre], [second_genre]],
                           include_title=True, with_media_meta=True, sort_by='title', offset=0)
        page_size = min(500, both_files)

        def check_wall(wall):
            """取值墙列出了这个维度下全部有内容的取值。"""
            assert wall.total == MEDIA_FILE_COUNT and len(wall.values) == len(wall_values)

        def check_summary(summary):
            """计数与直接查 file_tags 的结果一致。"""
            assert summary.total == first_files and set(summary.facets) == set(library.facet_ids)
            assert summary.facets[genre_facet][first_genre] == first_files

        def check_files(page):
            """首屏条数与总数都对。"""
            assert page.total == both_files and len(page.files) == page_size

        measurements = [
            ('wall', f'GET /api/library/{{id}}/wall?facet_id=（最大的维度「{wall_spec.name}」，{len(wall_values)} 个取值）',
             lambda repo: runner.run(library_api.get_facet_wall(library.id, facet_id=wall_facet, repo=repo)), check_wall),
            ('summary', f'POST /api/library/{{id}}/summary（一个条件：「{genre_spec.name}」中文件最多的取值，{first_files} 个文件）',
             lambda repo: runner.run(library_api.get_library_summary(
                 library.id, LibrarySummaryRequestDTO(tag_groups=[[first_genre]]), repo=repo)), check_summary),
            ('files', f'POST /api/files 首屏（两组 tag_groups：「{genre_spec.name}」文件最多的两个取值，交集 {both_files} 个文件；'
                      f'按片名排序，带媒体信息，每页 {page_size} 条）',
             lambda repo: _build_search_result(SearchQueryDTO(**files_query), repo), check_files),
        ]

        def check_genre_wall(wall):
            """分类维度的取值墙：全部取值都有内容，每个都挑到了 4 个封面文件。"""
            assert len(wall.values) == len(genre_values)
            assert all(len(value.cover_file_ids) == 4 for value in wall.values)

        # 不属于 TEST-022：分类维度的取值墙另要挑封面拼图，单列供参考
        extras = [
            ('wall_category', f'GET /api/library/{{id}}/wall?facet_id=（分类维度「{genre_spec.name}」，'
                              f'{len(genre_values)} 个取值，带封面拼图；不属于 TEST-022，供参考）',
             lambda repo: runner.run(library_api.get_facet_wall(library.id, facet_id=genre_facet, repo=repo)),
             check_genre_wall),
        ]

        def run_rows(items):
            """每项先按 TEST-022 的原定测法测一组，再每次清空查询缓存测一组。"""
            rows = []
            for key, label, call, check in items:
                row = {'name': key, 'request': label, **measure_media_request(call, check)}
                row['uncached'] = measure_media_request(call, check, uncached=True)
                rows.append(row)
                print(json.dumps(row, ensure_ascii=False), flush=True)
            return rows

        results = run_rows(measurements)
        extra_results = run_rows(extras)

    output = write_report(MEDIA_REPORT, {
        'python': platform.python_version(), 'platform': platform.platform(), 'sqlite': sqlite3.sqlite_version,
        'scope': (f'进程内直接调用接口函数：媒体库接口经 @threaded 包装后的协程，/api/files 调 _build_search_result；'
                  f'每次请求新建 Session 与 Repo，含 SQL、ORM 加载与 DTO 构造，不含 HTTP 传输与 JSON 序列化。'
                  f'每组开始前释放连接池并清空查询缓存，首次请求从新连接开始（SQLite 页缓存冷、操作系统文件缓存热），'
                  f'之后 {MEDIA_SAMPLES} 次重复请求取 P50/P95（最近秩）。results 各项按 TEST-022 的原定测法，'
                  f'重复请求可以命中上一次留下的计数、封面拼图与当页文件 ID 缓存（RISK-003）；'
                  f'各项的 uncached 每次请求前都清空查询缓存'
                  f'（不计入耗时），即写入之后第一次请求的开销。extra_results 不属于 TEST-022，供参考。'
                  f'不执行 ANALYZE（应用本身也不执行）。'),
        'target_p95_ms': MEDIA_TARGET_P95_MS,
        'data': shape,
        'library': {'id': library.id, 'roots': library.roots, 'media_types': library.media_types,
                    'facet_ids': library.facet_ids},
        'results': results,
        'extra_results': extra_results,
        'target_met': all(row['target_met'] for row in results),
        'uncached_target_met': all(row['uncached']['target_met'] for row in results),
    })
    print(f'已写入 {output.relative_to(ROOT).as_posix()}', flush=True)


def main(argv=None):
    """按命令行选择的场景运行基准。

    Args:
        argv: 命令行参数，None 时读取 sys.argv
    """
    parser = argparse.ArgumentParser(description='用隔离合成库做性能基准，结果写入 reports/。')
    parser.add_argument('--scenario', choices=('search', 'media-library', 'all'), default='search',
                        help='search：搜索首屏与深页（缺省）；media-library：媒体库 TEST-022；all：两者都跑')
    args = parser.parse_args(argv)
    if args.scenario in ('search', 'all'):
        run_search_scenario()
    if args.scenario in ('media-library', 'all'):
        run_media_library_scenario()


if __name__ == '__main__':
    main()
