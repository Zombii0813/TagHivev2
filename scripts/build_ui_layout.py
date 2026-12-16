"""生成 docs/ui-layout.html：分场景的界面示意图，点区域即可查看模块编号、简述与代码位置。"""

import html
import json
import re
from pathlib import Path

from ui_module_registry import ENTRY_POINTS, MODULE_GROUPS, NAMING_RULES

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "ui-layout.html"

# 示意图里的缩略图配色，只用于区分卡片。
G = [
    "linear-gradient(135deg,#fbc2a4,#f78ca0)", "linear-gradient(135deg,#a1c4fd,#c2e9fb)",
    "linear-gradient(135deg,#84fab0,#8fd3f4)", "linear-gradient(135deg,#fccb90,#d57eeb)",
    "linear-gradient(135deg,#e0c3fc,#8ec5fc)", "linear-gradient(135deg,#f6d365,#fda085)",
    "linear-gradient(135deg,#96e6a1,#d4fc79)", "linear-gradient(135deg,#a18cd1,#fbc2eb)",
    "linear-gradient(135deg,#667eea,#764ba2)", "linear-gradient(135deg,#43e97b,#38f9d7)",
    "linear-gradient(135deg,#30cfd0,#330867)", "linear-gradient(135deg,#ff9a9e,#fecfef)",
]


def esc(value):
    """转义文本。

    Args:
        value: 任意值。

    Returns:
        可安全嵌入 HTML 的字符串。
    """
    return html.escape(str(value))


def m(ident, inner="", cls="", tag="div", style="", rep=False):
    """生成一个可点选的模块区域。

    Args:
        ident: 模块编号，写入 data-m。
        inner: 区域内的 HTML。
        cls: 额外的样式类。
        tag: 元素标签。
        style: 行内样式。
        rep: 是否为重复出现的同一模块（不再显示编号角标）。

    Returns:
        区域 HTML。
    """
    classes = " ".join(c for c in [cls, "rep" if rep else ""] if c)
    attrs = f' class="{classes}"' if classes else ""
    attrs += f' style="{style}"' if style else ""
    return f'<{tag}{attrs} data-m="{ident}">{inner}</{tag}>'


def row(icon, name, n="", act=False, dot=""):
    """生成侧栏里的一行条目。

    Args:
        icon: 图标字符。
        name: 名称。
        n: 行尾数量。
        act: 是否高亮。
        dot: 行尾色点颜色。

    Returns:
        条目 HTML。
    """
    tail = f'<span class="n">{n}</span>' if n else ""
    tail += f'<i class="dot" style="background:{dot}"></i>' if dot else ""
    return f'<div class="it{" act" if act else ""}"><span class="ico">{icon}</span>{name}{tail}</div>'


def tag_row(name, color, n="", icon="", level=1, caret="", facet=False, check=None):
    """生成标签树里的一行。

    Args:
        name: 标签名。
        color: 标签颜色。
        n: 文件计数。
        icon: 表情图标，为空时画色点。
        level: 层级，1 为顶级。
        caret: 展开箭头字符。
        facet: 是否为浏览维度。
        check: 管理模式下的勾选状态，None 表示不显示勾选框。

    Returns:
        标签行 HTML。
    """
    box = "" if check is None else f'<i class="cb{" on" if check else ""}"></i>'
    mark = '<i class="facet-ic" style="border-color:{0};color:{0}">◈</i>'.format(color) if facet else (
        f'<span>{icon}</span>' if icon else f'<i class="dot" style="background:{color}"></i>')
    badge = '<span class="fb">维度</span>' if facet else ""
    count = f'<span class="n">{n}</span>' if n else ""
    return f'<div class="tr l{level}">{box}<span class="caret">{caret}</span>{mark}{name}{badge}{count}</div>'


def sidebar(mode, library="电影"):
    """生成左侧导航栏。

    Args:
        mode: ws（工作区）、manage（标签管理模式）、lib（媒体库视角）、nofacet（库还没有维度）或 collapsed（折叠）。
        library: 媒体库视角下高亮的库名。

    Returns:
        侧栏 HTML。
    """
    if mode == "collapsed":
        rail = '<span class="ic act">▦</span><span class="ic">🎞</span><span class="ic">🖼</span>'
        tags = "".join(
            f'<span class="ic tg" style="border-color:{c};background:{c}22">{e or f"<i class=dot style=background:{c}></i>"}</span>'
            for e, c in [("🏞", "#22c55e"), ("🌊", "#0ea5e9"), ("", "#f59e0b"), ("", "#ef4444"), ("🎨", "#8b5cf6")])
        return m("UI-02", m("UI-02-01", '<span class="logo-i"></span>', "logo") + m("UI-02-09", rail, "vrail") + m("UI-02-08", tags, "vrail tags"), "side collapsed")
    lib = mode in ("lib", "nofacet")
    logo = m("UI-02-01", '<span class="logo-i"></span><b>TagHive</b>', "logo")
    ws = m("UI-02-02", row("▦", "全局视图") + row("📁", "照片", act=not lib, dot="#6366f1") + row("📁", "文档", dot="#f59e0b") + '<div class="add">＋ 添加工作区</div>', "wsp")
    libs = m("UI-02-09", '<div class="sec">媒体库<span>＋</span></div>' + row("🎞", "电影", "1,204", act=lib and library == "电影") + row("🖼", "图库", "356", act=lib and library == "图库"), "libp")
    head = f'<div class="sec">标签<span>{"" if lib else "＋ ⚙"}</span></div>'
    if mode == "manage":
        tools = m("UI-02-07", '已选 2 个<span class="sp"></span><span class="lnk">全选</span><span class="lnk red">删除</span>', "mbar")
        rows = (tag_row("风景", "#22c55e", "128", "🏞", caret="▾", check=True) + tag_row("海边", "#0ea5e9", "40", "🌊", 2, check=True)
                + tag_row("山", "#64748b", "32", "⛰", 2, check=False) + tag_row("家庭", "#f59e0b", "86", check=False)
                + tag_row("工作", "#ef4444", "54", check=False) + tag_row("设计", "#8b5cf6", "21", "🎨", caret="▸", check=False))
    elif mode == "lib":
        tools = m("UI-02-04", "🔍 搜索标签", "inp")
        rows = (tag_row("类型", "#8b5cf6", caret="▾", facet=True) + tag_row("科幻", "#8b5cf6", "24", level=2)
                + tag_row("剧情", "#a78bfa", "18", level=2) + tag_row("动作", "#c084fc", "15", level=2)
                + tag_row("演员", "#0ea5e9", caret="▸", facet=True) + tag_row("地区", "#10b981", caret="▸", facet=True))
    elif mode == "nofacet":
        tools = m("UI-02-04", "🔍 搜索标签", "inp")
        rows = '<div class="tr muted">这个库还没有维度</div>'
    else:
        tools = m("UI-02-04", "🔍 搜索标签", "inp") + m("UI-02-05", '<span class="on">含子标签</span><span>仅本标签</span><span>清除</span>', "fm")
        rows = (tag_row("风景", "#22c55e", "128", "🏞", caret="▾") + tag_row("海边", "#0ea5e9", "40", "🌊", 2)
                + tag_row("山", "#64748b", "32", "⛰", 2) + tag_row("家庭", "#f59e0b", "86") + tag_row("工作", "#ef4444", "54")
                + tag_row("设计", "#8b5cf6", "21", "🎨", caret="▸"))
    tagp = m("UI-02-03", head + tools + m("UI-02-06", rows, "tree"), "tagp")
    return m("UI-02", logo + ws + libs + tagp, "side")


def toolbar(lib=False, mode_on=False):
    """生成主工具栏。

    Args:
        lib: 是否为媒体库视角（不显示浏览模式选择器）。
        mode_on: 浏览模式按钮是否处于非“全部文件”状态。

    Returns:
        工具栏 HTML。
    """
    left = m("UI-03-01", "☰", "btn round", "span") + m("UI-03-02", f'🔍 {"搜索片名或文件名" if lib else "搜索文件名"}' + m("UI-03-03", "全部 ▾", "type", "span"), "search")
    mode = "" if lib else m("UI-03-06", "⬡", "btn round" + (" on" if mode_on else ""), "span")
    right = (m("UI-03-04", "⟳", "btn round", "span") + m("UI-03-05", "⇅ 名称 ▾", "btn", "span") + mode
             + m("UI-03-07", '<span class="btn on">▦</span><span class="btn">☰</span>', "grp", "span")
             + '<span class="btn round">⤢</span>' + m("UI-03-09", '<span class="btn round">›</span><span class="btn round">☾</span>', "grp2", "span"))
    return m("UI-03", left + '<span class="sp"></span>' + right, "toolbar")


def tabs(items):
    """生成浏览标签页栏。

    Args:
        items: (标题, 是否当前, 是否固定) 列表。

    Returns:
        标签页栏 HTML。
    """
    out = ""
    for title, act, pinned in items:
        tail = "" if pinned else "<i>×</i>"
        out += f'<span class="tab{" act" if act else ""}">{"📌 " if pinned else ""}{title}{tail}</span>'
    return m("UI-04", out + '<span class="tab add">＋</span>', "tabs")


WS_TABS = [("📁 照片", True, False), ("📁 文档", False, True)]


def status(task="⟳ 扫描中 · 42%"):
    """生成底部状态栏。

    Args:
        task: 后台任务入口文字。

    Returns:
        状态栏 HTML。
    """
    return m("UI-11", f'<span class="task">{task}</span><span class="sp"></span>' + m("UI-11-02", "已加载 120 / 共 1,024 个文件", "", "span"), "status")


FILES = ["海边日落.jpg", "旅行记录.mp4", "山间晨雾.jpg", "合影.png", "城市夜景.jpg", "方案草图.pdf",
         "生日.mp4", "街角.jpg", "花园.jpg", "雪山.jpg", "会议纪要.docx", "晚霞.jpg"]


def file_cards(count=12, selected=(1,), active=1, start=0):
    """生成文件卡片。

    Args:
        count: 卡片数量。
        selected: 选中的序号。
        active: 活动文件序号。
        start: 名称与配色的起始偏移。

    Returns:
        卡片 HTML。
    """
    out = ""
    for i in range(count):
        k = (i + start) % len(FILES)
        cls = "card" + (" sel" if i in selected else "") + (" act" if i == active else "")
        out += m("UI-08-03", f'<div class="th" style="background:{G[k]}"></div><div class="nm">{FILES[k]}</div><div class="mt">3.2 MB · <i class="dot" style="background:#0ea5e9"></i>2</div>', cls, rep=i > 0)
    return out


MOVIES = [("星际穿越", "2014"), ("火星救援", "2015"), ("降临", "2016"), ("银翼杀手 2049", "2017"), ("沙丘", "2021"), ("地心引力", "2013"), ("湮灭", "2018"), ("月球", "2009")]


def media_cards(count=8, ratio="2/3", active=0, missing=False, square=False):
    """生成媒体卡片。

    Args:
        count: 卡片数量。
        ratio: 封面宽高比。
        active: 活动卡片序号，-1 表示没有。
        missing: 是否标出缺少的维度（未整理清单）。
        square: 是否用图片库的命名。

    Returns:
        卡片 HTML。
    """
    out = ""
    for i in range(count):
        title, year = MOVIES[i % len(MOVIES)]
        if square:
            title, year = f"IMG_{2041 + i}", "2024"
        note = f'<div class="miss">缺 {"演员 · 地区" if i % 2 else "地区"}</div>' if missing else ""
        cls = "mcard" + (" sel act" if i == active else "")
        out += m("UI-08-15", f'<div class="th" style="aspect-ratio:{ratio};background:{G[(i + 3) % len(G)]}"></div><div class="nm">{title}</div><div class="mt">{year}{"" if square else " · 2:49"}</div>{note}', cls, rep=i > 0)
    return f'<div class="mgrid">{out}</div>'


def facet_rail(active, library="电影", facets=True):
    """生成媒体库维度条。

    Args:
        active: 当前页签名称。
        library: 库名，决定“随便挑一”的量词。
        facets: 库是否已有维度。

    Returns:
        维度条 HTML。
    """
    items = [("全部", "1,204" if facets else "356")]
    if facets:
        items += [("类型", "12"), ("演员", "86"), ("地区", "9"), ("未整理", "37")]
    tabs_html = "".join(f'<span class="rt{" on" if name == active else ""}">{name}<small>{n}</small></span>' for name, n in items)
    word = "部" if library == "电影" else "张"
    return m("UI-08-11", tabs_html + f'<span class="sp"></span><span class="btn">🎲 随便挑一{word}</span>', "frail")


def detail(kind):
    """生成右侧文件详情栏。

    Args:
        kind: file（普通文件）、media（媒体库文件）、folder（目录）或 empty（未选中）。

    Returns:
        详情栏 HTML。
    """
    if kind == "empty":
        return m("UI-09", '<div class="empty">未选中文件</div>', "detail")
    if kind == "folder":
        mosaic = "".join(f'<i style="background:{G[i]}"></i>' for i in range(4))
        body = m("UI-09-07", f'<div class="preview mosaic">{mosaic}</div><div class="fname">旅行</div><div class="kvt"><span>子目录</span><span>3</span><span>文件</span><span>48</span><span>含子目录</span><span>212 个 · 1.8 GB</span><span>路径</span><span class="path">D:/照片/2024/旅行 ⤢ ⧉</span><span>修改</span><span>2024-09-02</span></div><span class="btn wide">更换封面</span>', "fdetail")
        return m("UI-09", body, "detail")
    if kind == "media":
        still = "".join(f'<i style="background:{G[i + 5]}">{"<b>封面</b>" if i == 0 else ""}</i>' for i in range(4))
        body = (m("UI-09-01", "▶", "preview wide", style=f"background:{G[3]}")
                + m("UI-09-02", '<div class="fname">Interstellar.2014.mkv</div><div class="kvt"><span>大小</span><span>14.2 GB</span><span>路径</span><span class="path">D:/影视/星际穿越/…</span></div>', "info")
                + m("UI-09-06", f'<div class="mhead"><i class="mini" style="background:{G[3]}"></i><div><b>星际穿越</b> <span class="mt">2014</span> ✎</div></div>'
                    '<div class="frow"><span class="fk">类型</span><span class="tchip">科幻</span><span class="add2">更换</span></div>'
                    '<div class="frow"><span class="fk">演员</span><span class="tchip">马修</span><span class="tchip">安妮</span><span class="add2">＋ 添加</span></div>'
                    '<div class="frow"><span class="fk">地区</span><span class="add2">＋ 添加</span></div>'
                    '<div class="frow"><span class="fk">其他</span><span class="tchip">收藏</span><span class="add2">✎</span></div>', "minfo")
                + m("UI-09-08", f'<div class="sec2">照片墙 <small>4</small><span>＋ 添加</span></div><div class="stills">{still}</div>', "swall"))
        return m("UI-09", body, "detail")
    body = (m("UI-09-01", "▶", "preview", style=f"background:{G[1]}")
            + m("UI-09-02", '<div class="fname">旅行记录.mp4</div><div class="kvt"><span>类型</span><span>MP4 视频</span><span>大小</span><span>248 MB</span>'
                '<span>路径</span><span class="path">D:/照片/2024/… ' + m("UI-09-04", "⤢ ⧉", "pa", "span") + '</span><span>修改</span><span>2024-08-12</span></div>'
                + m("UI-09-05", '<div class="kvt"><span>时长</span><span>12:48</span><span>分辨率</span><span>3840×2160</span><span>比特率</span><span>18 Mbps</span></div>', "mm"), "info")
            + m("UI-09-03", '<div class="sec2">文件标签<span>＋</span></div><div class="chips"><span class="tchip">🌊 海边</span><span class="tchip">家庭</span></div>', "tags"))
    return m("UI-09", body, "detail")


def scene(key, label, side, top, ctx, browser, info, *, collapsed=False, error="", extras=""):
    """拼出一个完整窗口场景。

    Args:
        key: 场景标识。
        label: 场景名称。
        side: 侧栏 HTML。
        top: 工具栏与标签页栏 HTML。
        ctx: 上下文栏（UI-06 或 UI-07）HTML。
        browser: 文件浏览区内部 HTML。
        info: 详情栏 HTML。
        collapsed: 侧栏是否折叠（折叠时没有左侧调节条）。
        error: 查询提示栏 HTML。
        extras: 浮在中列上的浮层 HTML。

    Returns:
        场景 HTML。
    """
    grip = "" if collapsed else m("UI-12-01", "", "grip")
    center = f'<div class="center">{top}<div class="ctxrow">{ctx}</div>{m("UI-08", browser, "browser")}{error}{status()}{extras}</div>'
    body = f'<div class="body{" collapsed" if collapsed else ""}">{side}{grip}{center}{m("UI-12-02", "", "grip")}{info}</div>'
    menu = m("UI-01", "<span>文件</span><span>编辑</span><span>工具</span><span>帮助</span>", "menubar")
    return f'<div class="win" data-scene="{key}" data-label="{esc(label)}" hidden>{menu}{body}</div>'


def scenes():
    """生成全部场景。

    Returns:
        (场景标识, 名称) 列表与场景 HTML。
    """
    ws_ctx = m("UI-06", '<b>照片</b><span class="chip">图片</span><span class="chip">标签：风景</span><span class="sp"></span><span class="btn">筛选 ▾</span>', "ctx")
    sel_ctx = m("UI-07", '<span class="btn round">⌖</span><b>已选 3 项</b><small>1 项未显示</small><span class="sp"></span><span class="btn">批量标签</span><span class="btn danger">删除</span><span class="btn">取消</span><span class="btn round">⋯</span>', "ctx sel")
    lib_tabs = lambda title: tabs([(f"🎞 {title}", True, False), ("📁 照片", False, False)])
    list_rows = "".join(
        m("UI-08-04", f'<i class="cb{" on" if i in (1, 2, 4) else ""}"></i><i class="lth" style="background:{G[i]}"></i><span class="nm">{FILES[i]}</span><span class="mt">3.2 MB</span><span class="mt">2024-08-12</span><span class="mt"><i class="dot" style="background:#0ea5e9"></i> 2</span>',
          "lrow" + (" sel" if i in (1, 2, 4) else ""), rep=i > 0) for i in range(9))
    hexes = "".join(f'<i class="hex{" on" if i == 0 else ""}">{n}</i>' for i, n in enumerate(["2024", "旅行", "家庭", "工作", "↑"]))
    tree = '<div class="ft-h">目录树</div><div class="ftr">▾ 照片 <small>12</small></div><div class="ftr l2">▾ 2024 <small>8</small></div><div class="ftr l3 on">旅行 <small>48</small></div><div class="ftr l3">家庭 <small>20</small></div><div class="ftr l2">▸ 2023 <small>6</small></div>'
    dirs = "".join(f'<div class="dcard{" sel" if i == 0 else ""}"><div class="th mosaic">{"".join(f"<i style=background:{G[(i * 3 + j) % len(G)]}></i>" for j in range(4))}</div><div class="nm">{n}</div><div class="mt">{c} 个文件</div></div>'
                   for i, (n, c) in enumerate([("旅行", 48), ("家庭", 20), ("工作", 15)]))
    values = "".join(f'<div class="vcard"><div class="th" style="background:{G[(i + 6) % len(G)]}"></div><div class="nm">{n}</div><div class="mt">{c} 部</div></div>'
                     for i, (n, c) in enumerate([("科幻", 24), ("剧情", 18), ("动作", 15), ("动画", 9), ("悬疑", 7), ("喜剧", 5), ("纪录", 4), ("战争", 3)]))
    cross = ('<div class="xrow"><span class="fk">演员</span><span class="xc on">马修 6</span><span class="xc">安妮 4</span><span class="xc">杰西卡 2</span></div>'
             '<div class="xrow"><span class="fk">地区</span><span class="xc">美国 18</span><span class="xc">英国 4</span><span class="xc dash">中国 0</span></div>')
    size_pop = m("UI-03-08", '<div class="sz-h"><b>卡片大小</b><span>128<small>px</small></span>↺</div><div class="sz-t">−<i class="slider"><b></b></i>＋</div><div class="sz-p"><span>小</span><span class="on">中</span><span>大</span><span>特大</span></div>', "pop szpop")
    task_pop = ('<div class="pop taskpop">'
                + m("UI-11-01", '<b>扫描</b><i class="bar"><b style="width:42%"></b></i><div class="mt">412 / 980 · D:/照片/2024/旅行/…</div><span class="btn">取消全部</span>', "tk")
                + m("UI-05", '<b>时长</b><div class="mt">已知 820 / 1,024 个媒体</div><span class="btn">补探测</span>', "tk") + "</div>")
    lasso = m("UI-08-10", "", "lasso")
    items = [
        ("ws", "工作区 · 网格", scene("ws", "工作区 · 网格", sidebar("ws"), toolbar() + tabs(WS_TABS), ws_ctx,
                                     m("UI-08-01", file_cards(), "grid"), detail("file"))),
        ("multi", "多选 · 列表", scene("multi", "多选 · 列表", sidebar("manage"), toolbar() + tabs(WS_TABS), sel_ctx,
                                    m("UI-08-02", '<div class="lhead"><span></span><span></span><span>名称</span><span>大小</span><span>修改时间</span><span>标签</span></div>' + list_rows, "list") + lasso,
                                    detail("file"), error=m("UI-10", '查询失败：无法连接后台服务<span class="sp"></span><span class="btn">重试</span>', "qerr"))),
        ("explorer", "资源管理器", scene("explorer", "资源管理器", sidebar("ws"), toolbar(mode_on=True) + tabs(WS_TABS), ws_ctx,
                                      m("UI-08-05", "照片 › 2024 › <b>旅行</b>", "crumbs") + m("UI-08-06", dirs, "dirs") + m("UI-08-01", file_cards(6, selected=(), active=-1, start=2), "grid")
                                      + m("UI-08-18", '正在复制 3 / 12<i class="bar"><b style="width:25%"></b></i><span class="btn">取消</span>', "copybar"),
                                      detail("folder"), extras=size_pop)),
        ("nav", "蜂巢 / 目录树", scene("nav", "蜂巢 / 目录树", sidebar("ws"), toolbar(mode_on=True) + tabs(WS_TABS), ws_ctx,
                                     m("UI-08-01", file_cards(12, start=4), "grid") + m("UI-08-07", f'<div class="ft-h">蜂巢导航</div><div class="hexes">{hexes}</div>', "float hc")
                                     + m("UI-08-08", tree, "float ft"), detail("file"))),
        ("collapsed", "侧栏折叠 · 无结果", scene("collapsed", "侧栏折叠 · 无结果", sidebar("collapsed"), toolbar() + tabs(WS_TABS), ws_ctx,
                                          m("UI-08-09", '<div class="big">🔍</div><b>没有找到匹配的文件</b><span class="btn">清除筛选</span>', "emptyst"), detail("empty"), collapsed=True, extras=task_pop)),
        ("wall", "媒体库 · 取值墙", scene("wall", "媒体库 · 取值墙", sidebar("lib"), toolbar(lib=True) + lib_tabs("电影：类型"),
                                     m("UI-06", '<b>电影</b> › 类型<span class="sp"></span><span class="btn">筛选 ▾</span>', "ctx"),
                                     facet_rail("类型") + m("UI-08-12", f'<div class="wh"><span class="inp">🔍 查找取值</span><span class="sp"></span><span class="btn">按数量 ▾</span></div><div class="vgrid">{values}</div>', "wall"),
                                     detail("empty"))),
        ("value", "媒体库 · 取值页", scene("value", "媒体库 · 取值页", sidebar("lib"), toolbar(lib=True) + lib_tabs("电影：类型／科幻"),
                                      m("UI-07", '<span class="btn round">⌖</span><b>已选 1 项</b><span class="sp"></span><span class="btn">＋类型</span><span class="btn">＋演员</span><span class="btn">＋地区</span><span class="btn">批量标签</span><span class="btn danger">删除</span><span class="btn">取消</span>', "ctx sel"),
                                      facet_rail("类型") + m("UI-08-13", f'<i class="vcov" style="background:{G[6]}"></i><div><b>科幻</b><div class="mt">24 部</div></div><span class="sp"></span><span class="btn round">⋯</span>', "vhead")
                                      + m("UI-08-14", cross, "xf") + media_cards(), detail("media"))),
        ("unsorted", "媒体库 · 未整理", scene("unsorted", "媒体库 · 未整理", sidebar("lib"), toolbar(lib=True) + lib_tabs("电影：未整理"),
                                         m("UI-06", '<b>电影</b> › 未整理<span class="sp"></span><span class="btn">筛选 ▾</span>', "ctx"),
                                         facet_rail("未整理") + m("UI-08-17", '<span class="xc on">全部缺失 37</span><span class="xc">类型 12</span><span class="xc">演员 20</span><span class="xc dash">地区 0</span>', "uchips")
                                         + media_cards(missing=True, active=-1), detail("empty"))),
        ("nofacet", "媒体库 · 无维度", scene("nofacet", "媒体库 · 无维度", sidebar("nofacet", "图库"), toolbar(lib=True) + lib_tabs("图库"),
                                        m("UI-06", '<b>图库</b><span class="sp"></span><span class="btn">筛选 ▾</span>', "ctx"),
                                        facet_rail("全部", "图库", facets=False) + m("UI-08-16", '这个库还没有维度，添加后可以按维度浏览和筛选。<span class="sp"></span><span class="btn primary">添加维度</span>', "lhint")
                                        + media_cards(10, "1/1", active=-1, square=True), detail("empty"))),
    ]
    return [(k, label) for k, label, _ in items], "".join(h for _, _, h in items)


def build_data():
    """读取命名表，校验后整理成页面数据。

    Returns:
        (模块字典, 编号顺序, 分组列表)。

    Raises:
        AssertionError: 编号或名称重复、父模块缺失、源码锚点失效或入口指向未知模块。
    """
    modules = [(title, row_) for title, rows in MODULE_GROUPS for row_ in rows]
    ids = [r[0] for _, r in modules]
    assert len(set(ids)) == len(ids), "模块编号重复"
    assert len({r[1] for _, r in modules}) == len(ids), "模块名称重复"
    cache = {}
    data = {}
    for title, (ident, name, brief, purpose, visibility, refs) in modules:
        if ident.count("-") == 2:
            assert ident.rsplit("-", 1)[0] in ids, f"缺少父模块：{ident}"
        code = []
        for path, needle in refs:
            if path not in cache:
                cache[path] = (ROOT / path).read_text(encoding="utf-8-sig").splitlines()
            hits = [i + 1 for i, line in enumerate(cache[path]) if needle in line]
            assert hits, f"模块 {ident} 源码锚点失效：{path} / {needle}"
            code.append(f"{path}:{hits[0]}")
        data[ident] = {"n": name, "b": brief, "p": purpose, "v": visibility, "g": title, "c": code, "e": ENTRY_POINTS.get(ident, [])}
    overlays = {i for i in ids if not i.startswith("UI-")}
    assert set(ENTRY_POINTS) == overlays, f"入口表与弹窗、菜单不一致：{set(ENTRY_POINTS) ^ overlays}"
    for ident, targets in ENTRY_POINTS.items():
        for target in targets:
            assert target in data, f"{ident} 的入口 {target} 不存在"
    return data, ids, [title for title, _ in MODULE_GROUPS]


def index_html(data, ids, groups):
    """生成模块索引表。

    Args:
        data: 模块字典。
        ids: 编号顺序。
        groups: 分组标题。

    Returns:
        索引 HTML。
    """
    out = []
    for group in groups:
        rows = []
        for ident in ids:
            mod = data[ident]
            if mod["g"] != group:
                continue
            entries = "".join(f'<button class="lk" data-go="{e}"><code>{e}</code> {esc(data[e]["n"])}</button>' for e in mod["e"])
            entries = f'<div class="entries">入口：{entries}</div>' if entries else ""
            code = "".join(f'<code title="{esc(c)}">{esc(c.split("/")[-1])}</code>' for c in mod["c"][:2])
            text = esc(f'{ident} {mod["n"]} {mod["b"]}'.lower())
            rows.append(f'<tr data-id="{ident}" data-text="{text}"><td><button class="lk id" data-go="{ident}"><code>{ident}</code></button></td>'
                        f'<th scope="row">{esc(mod["n"])}</th><td>{esc(mod["b"])}{entries}</td><td class="code">{code}</td></tr>')
        out.append(f'<div class="group"><h3>{esc(group)}</h3><table><tbody>{"".join(rows)}</tbody></table></div>')
    return "".join(out)


def main():
    """生成 docs/ui-layout.html，并校验示意图与命名表一一对应。"""
    data, ids, groups = build_data()
    scene_list, scene_html = scenes()
    used = set(re.findall(r'data-m="([^"]+)"', scene_html))
    unknown = used - set(data)
    assert not unknown, f"示意图里有未登记的模块：{sorted(unknown)}"
    missing = [i for i in ids if i.startswith("UI-") and not any(u == i or u.startswith(i + "-") for u in used)]
    assert not missing, f"示意图里缺少模块：{missing}"
    tabs_html = "".join(f'<button role="tab" data-scene="{k}">{esc(label)}</button>' for k, label in scene_list)
    payload = json.dumps({"mods": data, "order": ids, "scenes": scene_list}, ensure_ascii=False).replace("</", "<\\/")
    rules = "".join(f"<li>{esc(rule)}</li>" for rule in NAMING_RULES)
    page = (TEMPLATE.replace("__STYLES__", STYLES).replace("__TABS__", tabs_html).replace("__SCENES__", scene_html)
            .replace("__INDEX__", index_html(data, ids, groups)).replace("__RULES__", rules)
            .replace("__COUNT__", str(len(ids))).replace("__DATA__", payload).replace("__SCRIPT__", SCRIPT))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(page, encoding="utf-8")
    print(f"Generated {OUT} ({len(ids)} modules, {len(scene_list)} scenes)")


STYLES = r'''
:root{--bg:#f4f5f9;--ink:#1a1a2e;--muted:#64708a;--line:#e1e4ec;--accent:#6366f1;--sel:#f59e0b;--entry:#10b981}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.6 system-ui,"Microsoft YaHei",sans-serif}
header{padding:18px 24px 6px;max-width:1640px;margin:auto;display:flex;align-items:baseline;gap:16px;flex-wrap:wrap}header h1{font-size:22px;margin:0}header p{margin:0;color:var(--muted)}
main{max-width:1640px;margin:auto;padding:0 24px 40px}
#viewer{display:grid;grid-template-columns:minmax(0,1fr) 340px;gap:16px;align-items:start;scroll-margin-top:8px}
.topbar{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:10px 0}
.scene-tabs{display:flex;gap:4px;flex-wrap:wrap}.scene-tabs button{font:inherit;font-size:13px;border:1px solid var(--line);background:#fff;border-radius:16px;padding:3px 12px;cursor:pointer;color:var(--ink)}
.scene-tabs button[aria-selected=true]{background:var(--accent);border-color:var(--accent);color:#fff}
.topbar .sp{flex:1}.topbar label{font-size:13px;color:var(--muted);display:flex;gap:4px;align-items:center}
#q{font:inherit;font-size:13px;padding:4px 10px;border:1px solid var(--line);border-radius:8px;width:220px}
#stage{position:relative;overflow:hidden}#stage-inner{position:absolute;left:0;top:0;width:1200px;height:720px;transform-origin:0 0}
#info{position:sticky;top:12px;background:#fff;border:1px solid var(--line);border-radius:12px;padding:16px;max-height:calc(100vh - 24px);overflow:auto}
#info .id{font:700 13px Consolas,monospace;color:var(--accent)}#info h2{margin:2px 0 4px;font-size:20px}#info .brief{margin:0 0 10px;color:var(--muted)}
#info .kv{display:flex;gap:6px;flex-wrap:wrap;align-items:baseline;margin:8px 0;font-size:13px}#info .kv>span:first-child{color:var(--muted);width:44px;flex:none}
#info .codes code{display:block;font-size:12px;overflow-wrap:anywhere}#info details{margin-top:12px;font-size:13px}#info summary{cursor:pointer;color:var(--accent)}#info details p{margin:6px 0}
.legend{display:flex;gap:12px;flex-wrap:wrap;font-size:12px;color:var(--muted);margin-top:10px}.legend i{display:inline-block;width:14px;height:10px;margin-right:4px;vertical-align:-1px;border:2px solid}
.lk{font:inherit;font-size:12px;border:1px solid var(--line);background:#f7f8fb;border-radius:6px;padding:1px 7px;cursor:pointer;color:var(--ink);margin:1px 2px 1px 0}.lk:hover{border-color:var(--accent);background:#eef0ff}.lk code{color:var(--accent);font-weight:600}
.lk.id{background:none;border:none;padding:0}
#tip{position:fixed;z-index:50;pointer-events:none;background:#1e1b4b;color:#fff;font-size:12px;padding:5px 9px;border-radius:6px;max-width:300px;box-shadow:0 4px 14px rgba(0,0,0,.25)}#tip b{font-family:Consolas,monospace;margin-right:6px;color:#c7d2fe}#tip div{color:#cbd5e1}
#index{margin-top:28px}#index h2{font-size:18px;margin:0 0 4px}.groups{columns:2 640px;column-gap:20px}.group{break-inside:avoid;background:#fff;border:1px solid var(--line);border-radius:12px;padding:10px 14px;margin-bottom:16px}.group h3{margin:2px 0 6px;font-size:15px}
table{width:100%;border-collapse:collapse;font-size:13px}td,th{padding:5px 6px;border-top:1px solid var(--line);text-align:left;vertical-align:top}th{white-space:nowrap;font-weight:600}td:first-child{white-space:nowrap;width:1%}td.code{color:var(--muted);width:1%;white-space:nowrap}td.code code{display:block;font-size:11px}
tr.cur{background:#fff7e6}tr[hidden],.group[hidden]{display:none}.entries{margin-top:2px;font-size:12px;color:var(--muted)}
#rules{margin-top:12px;font-size:13px;color:var(--muted)}#rules ul{margin:4px 0;padding-left:20px}#rules code{color:var(--ink)}
@media(max-width:1180px){#viewer{grid-template-columns:1fr}#info{position:static;max-height:none}}
/* 界面示意图 */
.win{position:absolute;inset:0;display:flex;flex-direction:column;background:#fff;color:#1a1a2e;font:12px/1.4 system-ui,"Microsoft YaHei",sans-serif;border-radius:10px;overflow:hidden;border:1px solid #d5d9e4;box-shadow:0 10px 30px rgba(30,27,75,.08)}.win[hidden]{display:none}
.win i{font-style:normal}.win small{color:#8b8ba7;font-size:10px}
.menubar{height:28px;flex:none;display:flex;align-items:center;gap:18px;padding:0 14px;background:#f1f3f6;border-bottom:1px solid #e3e5ec;color:#4a4a68}
.body{flex:1;display:grid;grid-template-columns:216px 6px minmax(0,1fr) 6px 270px;min-height:0}.body.collapsed{grid-template-columns:56px minmax(0,1fr) 6px 270px}
.side{background:#f8f9fa;display:flex;flex-direction:column;gap:8px;padding:8px;min-height:0;overflow:hidden}
.side.collapsed{align-items:center;padding:8px 4px}
.logo{display:flex;align-items:center;gap:8px;font-size:15px;padding:4px 6px}.logo-i{width:24px;height:24px;border-radius:7px;background:linear-gradient(135deg,#6366f1,#8b5cf6);display:inline-block;flex:none}
.wsp,.libp{display:flex;flex-direction:column;gap:1px}.it{display:flex;align-items:center;gap:6px;padding:4px 8px;border-radius:6px;color:#4a4a68}.it.act{background:rgba(99,102,241,.12);color:#4f46e5;font-weight:600}
.it .n{margin-left:auto;color:#8b8ba7;font-size:11px}.it .dot{margin-left:auto}.ico{width:16px;text-align:center}.add{color:#8b8ba7;padding:3px 8px}
.sec{display:flex;align-items:center;justify-content:space-between;padding:2px 8px;color:#8b8ba7;font-size:11px;font-weight:600}
.tagp{flex:1;display:flex;flex-direction:column;gap:6px;min-height:0;border-top:1px solid #eceef3;padding-top:6px}
.inp{display:block;border:1px solid #dfe2ea;background:#fff;border-radius:6px;padding:4px 8px;color:#8b8ba7}
.fm{display:flex;gap:4px}.fm span{flex:1;text-align:center;padding:2px 0;border-radius:5px;background:#eef0f5;font-size:11px}.fm span.on{background:#6366f1;color:#fff}
.mbar{display:flex;align-items:center;gap:8px;padding:5px 8px;border-radius:6px;background:#eef0ff;color:#4f46e5;font-size:11px}.lnk{color:#4f46e5}.lnk.red{color:#ef4444}
.tree{display:flex;flex-direction:column;gap:1px}.tr{display:flex;align-items:center;gap:5px;padding:4px 6px;border-radius:5px;color:#2c2c48}.tr.l2{padding-left:24px}.tr.muted{color:#8b8ba7}.tr .n{margin-left:auto;color:#8b8ba7;font-size:11px}
.caret{width:10px;color:#8b8ba7;font-size:10px}.dot{width:8px;height:8px;border-radius:50%;display:inline-block;flex:none}.fb{font-size:9px;padding:0 4px;border-radius:4px;background:#ede9fe;color:#6d28d9}
.facet-ic{font-size:11px;width:16px;height:16px;border:1.5px solid;border-radius:4px;display:inline-flex;align-items:center;justify-content:center}
.cb{width:11px;height:11px;border:1.5px solid #b8bdd0;border-radius:3px;display:inline-block;flex:none}.cb.on{background:#6366f1;border-color:#6366f1}
.vrail{display:flex;flex-direction:column;gap:6px;align-items:center;padding:4px}.vrail.tags{border-top:1px solid #e3e5ec;padding-top:8px}
.ic{width:32px;height:32px;border-radius:8px;display:flex;align-items:center;justify-content:center;background:#eef0f5;font-size:15px}.ic.act{background:rgba(99,102,241,.18);color:#4f46e5}.ic.tg{border:2px solid;font-size:14px}
.grip{background:#eef0f5;border-left:1px solid #e3e5ec;border-right:1px solid #e3e5ec}
.center{display:flex;flex-direction:column;min-width:0;min-height:0;position:relative}
.toolbar{height:48px;flex:none;display:flex;align-items:center;gap:6px;padding:0 10px;border-bottom:1px solid #eceef3}
.btn{display:inline-flex;align-items:center;justify-content:center;gap:4px;height:24px;min-width:24px;padding:0 8px;border:1px solid #dfe2ea;border-radius:6px;background:#fff;color:#4a4a68;white-space:nowrap;font-size:11px}
.btn.round{border-radius:50%;padding:0;width:24px}.btn.on{background:#eef0ff;color:#4f46e5;border-color:#c7cbfa}.btn.danger{color:#ef4444}.btn.primary{background:#6366f1;color:#fff;border-color:#6366f1}.btn.wide{width:100%;height:28px}
.search{flex:1;display:flex;align-items:center;gap:6px;height:28px;border:1px solid #dfe2ea;border-radius:8px;padding:0 3px 0 10px;color:#8b8ba7;max-width:320px}
.type{margin-left:auto;padding:2px 8px;background:#f1f3f6;border-radius:5px;color:#4a4a68}
.sp{flex:1}.grp,.grp2{display:inline-flex;gap:0}.grp .btn{border-radius:0}.grp .btn:first-child{border-radius:6px 0 0 6px}.grp .btn:last-child{border-radius:0 6px 6px 0;margin-left:-1px}.grp2{gap:6px}
.tabs{height:34px;flex:none;display:flex;align-items:flex-end;gap:2px;padding:0 8px;background:#f5f6f9;border-bottom:1px solid #eceef3}
.tab{display:flex;align-items:center;gap:8px;height:28px;padding:0 12px;border-radius:7px 7px 0 0;color:#4a4a68}.tab.act{background:#fff;color:#1a1a2e;font-weight:600;box-shadow:0 -1px 0 #e3e5ec}.tab i{color:#aab}.tab.add{color:#8b8ba7}
.ctxrow{height:40px;flex:none;display:flex;border-bottom:1px solid #eceef3}.ctx{flex:1;display:flex;align-items:center;gap:6px;padding:0 10px}.ctx.sel{background:#f5f5ff}
.chip{padding:1px 8px;border-radius:10px;background:#f1f3f6;color:#4a4a68;font-size:11px}
.browser{flex:1;min-height:0;position:relative;overflow:hidden;padding:10px;display:flex;flex-direction:column;gap:8px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(92px,1fr));gap:8px;align-content:start}
.card,.mcard,.dcard,.vcard{display:flex;flex-direction:column;gap:2px;padding:4px;border-radius:8px;min-width:0}.th{aspect-ratio:1;border-radius:7px;box-shadow:0 1px 3px rgba(0,0,0,.15)}
.card.sel,.mcard.sel,.dcard.sel{background:rgba(99,102,241,.1)}.card.act .th,.mcard.act .th{box-shadow:0 0 0 2px #6366f1}
.nm{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-size:11px}.mt{font-size:10px;color:#8b8ba7;display:flex;align-items:center;gap:3px}
.list{display:flex;flex-direction:column}.lhead,.lrow{display:grid;grid-template-columns:16px 22px 1fr 60px 80px 34px;gap:8px;align-items:center;padding:4px 6px;border-radius:5px}.lhead{color:#8b8ba7;font-size:10px;border-bottom:1px solid #eceef3}.lrow.sel{background:rgba(99,102,241,.1)}.lth{width:22px;height:22px;border-radius:4px;display:block}
.lasso{position:absolute;left:150px;top:62px;width:260px;height:120px;border:1.5px dashed #6366f1;background:rgba(99,102,241,.08);border-radius:3px}
.status{height:30px;flex:none;display:flex;align-items:center;gap:8px;padding:0 10px;border-top:1px solid #eceef3;color:#8b8ba7;font-size:11px}.task{padding:1px 8px;border-radius:10px;background:#eef0ff;color:#4f46e5}
.qerr{flex:none;display:flex;align-items:center;gap:8px;padding:5px 10px;background:#fef2f2;color:#b91c1c;border-top:1px solid #fecaca}
.pop{position:absolute;background:#fff;border:1px solid #e3e5ec;border-radius:10px;box-shadow:0 10px 25px rgba(0,0,0,.15);padding:10px;z-index:4}
.taskpop{left:8px;bottom:34px;width:270px;display:flex;flex-direction:column;gap:8px}.tk{display:flex;flex-direction:column;gap:4px;align-items:flex-start;padding:4px}.bar{display:block;width:100%;height:5px;border-radius:3px;background:#eceef3}.bar b{display:block;height:100%;border-radius:3px;background:#6366f1}
.szpop{right:60px;top:44px;width:200px;display:flex;flex-direction:column;gap:8px}.sz-h{display:flex;gap:8px;align-items:center}.sz-h span{margin-left:auto}.sz-t{display:flex;gap:8px;align-items:center}.slider{flex:1;height:4px;background:#e3e5ec;border-radius:2px;position:relative}.slider b{position:absolute;left:0;top:0;bottom:0;width:45%;background:#6366f1;border-radius:2px}.sz-p{display:flex;gap:4px}.sz-p span{flex:1;text-align:center;border:1px solid #dfe2ea;border-radius:5px;padding:1px 0}.sz-p .on{background:#6366f1;color:#fff;border-color:#6366f1}
.crumbs{padding:2px 4px;color:#4a4a68}.dirs{display:grid;grid-template-columns:repeat(auto-fill,minmax(92px,1fr));gap:8px}.mosaic{display:grid!important;grid-template-columns:1fr 1fr;grid-template-rows:1fr 1fr;align-items:stretch!important;gap:2px;overflow:hidden;padding:0}.mosaic i{display:block;min-height:0}
.copybar{position:absolute;left:50%;bottom:10px;transform:translateX(-50%);display:flex;gap:10px;align-items:center;background:#fff;border:1px solid #e3e5ec;border-radius:10px;box-shadow:0 6px 18px rgba(0,0,0,.14);padding:6px 10px;width:300px}.copybar .bar{flex:1}
.float{position:absolute;background:rgba(255,255,255,.95);border:1px solid #e3e5ec;border-radius:12px;box-shadow:0 8px 24px rgba(0,0,0,.14);padding:8px;z-index:3}
.hc{left:14px;bottom:14px;width:190px}.hexes{display:flex;flex-wrap:wrap;gap:4px;justify-content:center;padding-top:4px}.hex{width:50px;height:44px;clip-path:polygon(25% 0,75% 0,100% 50%,75% 100%,25% 100%,0 50%);background:#e0e7ff;display:flex;align-items:center;justify-content:center;font-size:10px}.hex.on{background:#6366f1;color:#fff}
.ft{right:14px;top:60px;width:170px}.ft-h{font-weight:600;color:#4a4a68;padding:0 4px 4px;border-bottom:1px solid #eceef3}.ftr{padding:3px 4px;border-radius:4px;display:flex;gap:4px}.ftr small{margin-left:auto}.ftr.l2{padding-left:14px}.ftr.l3{padding-left:26px}.ftr.on{background:#eef0ff;color:#4f46e5}
.emptyst{flex:1;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:8px;color:#4a4a68}.big{font-size:34px}
.frail{display:flex;align-items:center;gap:4px;padding:2px 0 6px;border-bottom:1px solid #eceef3}.rt{padding:3px 10px;border-radius:14px;color:#4a4a68;display:flex;gap:4px;align-items:baseline}.rt.on{background:#6366f1;color:#fff}.rt.on small{color:#e0e7ff}
.wall{display:flex;flex-direction:column;gap:8px}.wh{display:flex;gap:8px;align-items:center}.wh .inp{width:180px}.vgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(88px,1fr));gap:10px}.vcard .th{aspect-ratio:3/4}
.vhead{display:flex;gap:10px;align-items:center;padding:4px}.vcov{width:42px;aspect-ratio:3/4;border-radius:6px;display:block}
.xf{display:flex;flex-direction:column;gap:4px;padding:4px;border:1px solid #eceef3;border-radius:8px}.xrow{display:flex;gap:5px;align-items:center}.fk{width:44px;color:#8b8ba7;flex:none}
.xc{padding:1px 8px;border-radius:10px;border:1px solid #d9dcf3;color:#4a4a68;font-size:11px}.xc.on{background:#8b5cf6;border-color:#8b5cf6;color:#fff}.xc.dash{border-style:dashed;color:#9aa}
.mgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(84px,1fr));gap:8px;align-content:start}.miss{font-size:10px;color:#d97706}
.uchips{display:flex;gap:6px;padding:2px 4px}.lhint{display:flex;align-items:center;gap:8px;padding:8px 10px;border-radius:8px;background:#f5f5ff;color:#4a4a68}
.detail{background:#fff;border-left:1px solid #eceef3;display:flex;flex-direction:column;gap:10px;padding:10px;overflow:hidden;min-height:0}
.detail .empty{margin:auto;color:#8b8ba7}
.preview{height:140px;flex:none;border-radius:8px;display:flex;align-items:center;justify-content:center;color:#fff;font-size:28px}.preview.wide{height:130px}
.fname{font-weight:600;font-size:13px;margin-bottom:4px}.kvt{display:grid;grid-template-columns:52px 1fr;gap:3px 8px;font-size:11px}.kvt>span:nth-child(odd){color:#8b8ba7}.path{display:flex;gap:4px;min-width:0}
.pa{color:#6366f1;margin-left:auto}.mm{margin-top:4px;padding-top:4px;border-top:1px dashed #eceef3}
.sec2{display:flex;align-items:center;gap:6px;font-weight:600;color:#4a4a68;margin-bottom:4px}.sec2 span{margin-left:auto;color:#6366f1;font-weight:400}
.chips{display:flex;gap:4px;flex-wrap:wrap}.tchip{padding:1px 8px;border-radius:10px;background:#e0f2fe;color:#0369a1;font-size:11px}.add2{color:#6366f1;font-size:11px;margin-left:auto}
.minfo{display:flex;flex-direction:column;gap:6px}.mhead{display:flex;gap:8px;align-items:center}.mini{width:40px;height:60px;border-radius:5px;display:block}.frow{display:flex;gap:4px;align-items:center}
.stills{display:grid;grid-template-columns:repeat(4,1fr);gap:4px}.stills i{aspect-ratio:4/3;border-radius:4px;display:flex;align-items:flex-end;justify-content:center}.stills i:first-child{box-shadow:0 0 0 2px #6366f1}.stills b{font-size:9px;color:#fff;background:#6366f1;padding:0 3px;border-radius:3px}
/* 区域交互 */
.win [data-m]{position:relative;cursor:pointer}.win [data-m].hov{outline:2px solid var(--accent);outline-offset:-2px;background-color:rgba(99,102,241,.07)}
.win [data-m].sel-m{outline:2.5px solid var(--sel);outline-offset:-2px;background-color:rgba(245,158,11,.12)}
.win [data-m].entry-m{outline:2.5px dashed var(--entry);outline-offset:-2px;background-color:rgba(16,185,129,.1)}
.ids .win [data-m]:not(.rep)::after{content:attr(data-m);position:absolute;top:2px;left:2px;z-index:6;font:700 9px/1 Consolas,monospace;color:#fff;background:var(--accent);padding:2px 3px;border-radius:3px;pointer-events:none;opacity:.92;white-space:nowrap}
.ids .win [data-m].kids:not(.rep)::after{left:auto;right:2px;background:#334155}
.ids .win [data-m].tiny:not(.rep)::after{top:-8px;left:50%;right:auto;transform:translateX(-50%)}
.win .lasso,.win .float,.win .pop,.win .copybar{position:absolute}
.ids .win .grip::after{writing-mode:vertical-rl;top:45%!important;left:-1px!important;right:auto!important}
.ids .win [data-m].sel-m::after{background:var(--sel)!important}.ids .win [data-m].entry-m::after{background:var(--entry)!important}
'''


SCRIPT = r'''
const D=JSON.parse(document.getElementById('data').textContent),M=D.mods;
const $=s=>document.querySelector(s),$$=(s,r=document)=>[...r.querySelectorAll(s)];
const wins=$$('.win'),tip=$('#tip'),info=$('#info'),stage=$('#stage'),inner=$('#stage-inner');
const esc=s=>String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
let cur=null,scene=null,hov=null;
for(const el of $$('.win [data-m]'))if(el.querySelector('[data-m]'))el.classList.add('kids');
function sizeTags(){for(const el of $$('.win:not([hidden]) [data-m]'))el.classList.toggle('tiny',el.offsetHeight<30&&el.offsetWidth<240)}
const parentOf=id=>id.split('-').length===3?id.slice(0,id.lastIndexOf('-')):null;
function els(id,root=document){let r=$$(`.win [data-m="${id}"]`,root);if(!r.length)r=$$(`.win [data-m^="${id}-"]`,root);return r}
function uiTargets(id,seen=new Set()){if(seen.has(id))return[];seen.add(id);if(id.startsWith('UI-'))return[id];return(M[id].e||[]).flatMap(x=>uiTargets(x,seen))}
const targetsOf=id=>id.startsWith('UI-')?[id]:uiTargets(id);
const scenesOf=id=>wins.filter(w=>targetsOf(id).some(t=>els(t,w).length));
function mark(){$$('.sel-m,.entry-m').forEach(e=>e.classList.remove('sel-m','entry-m'));if(!cur)return;const cls=cur.startsWith('UI-')?'sel-m':'entry-m';for(const t of targetsOf(cur))els(t).forEach(e=>e.classList.add(cls))}
function show(key){scene=key;for(const w of wins)w.hidden=w.dataset.scene!==key;for(const b of $$('.scene-tabs button'))b.setAttribute('aria-selected',b.dataset.scene===key);sizeTags();mark()}
const link=x=>`<button class="lk" data-go="${x}"><code>${x}</code> ${esc(M[x].n)}</button>`;
function render(id){
  if(!id){info.innerHTML=`<div class="id">使用方法</div><h2>点界面里的区域</h2><p class="brief">悬停看编号与简述，点击查看所属、代码位置与完整说明；上方切换不同状态的界面。改界面时用“编号 + 名称”指明位置。</p><div class="legend"><span><i style="border-color:var(--accent)"></i>悬停</span><span><i style="border-color:var(--sel)"></i>选中</span><span><i style="border-color:var(--entry);border-style:dashed"></i>弹窗或菜单的入口</span></div>`;return}
  const m=M[id],chain=[];for(let p=parentOf(id);p;p=parentOf(p))chain.unshift(p);
  const kids=D.order.filter(x=>parentOf(x)===id),opens=D.order.filter(x=>(M[x].e||[]).includes(id));
  const sc=scenesOf(id).map(w=>`<button class="lk" data-scene-go="${w.dataset.scene}">${esc(w.dataset.label)}</button>`).join('');
  const row=(k,v)=>v?`<div class="kv"><span>${k}</span><div>${v}</div></div>`:'';
  info.innerHTML=`<div class="id">${id} · ${esc(m.g)}</div><h2>${esc(m.n)}</h2><p class="brief">${esc(m.b)}</p>`
   +row('所属',chain.map(link).join(' › '))+row('子模块',kids.map(link).join(''))+row('入口',(m.e||[]).map(link).join(''))
   +row('可打开',opens.map(link).join(''))+row('场景',sc)+row('代码',`<div class="codes">${m.c.map(c=>`<code>${esc(c)}</code>`).join('')}</div>`)
   +`<details><summary>完整说明</summary><p>${esc(m.p)}</p><p><b>显示：</b>${esc(m.v)}</p></details>`;
}
function select(id,scroll){
  if(!M[id])return;cur=id;const ts=targetsOf(id),hits=w=>ts.filter(t=>els(t,w).length).length;
  const best=wins.reduce((a,w)=>hits(w)>hits(a)||(hits(w)===hits(a)&&w.dataset.scene===scene)?w:a,wins.find(w=>w.dataset.scene===scene));
  if(hits(best)&&best.dataset.scene!==scene)show(best.dataset.scene);else mark();
  render(id);$$('tr.cur').forEach(r=>r.classList.remove('cur'));const tr=$(`tr[data-id="${id}"]`);if(tr)tr.classList.add('cur');
  history.replaceState(null,'','#'+id);if(scroll)$('#viewer').scrollIntoView({behavior:'smooth',block:'start'});
}
stage.addEventListener('mouseover',e=>{const el=e.target.closest('[data-m]');if(el===hov)return;if(hov)hov.classList.remove('hov');hov=el;if(!el){tip.hidden=true;return}el.classList.add('hov');const m=M[el.dataset.m];tip.innerHTML=`<b>${el.dataset.m}</b>${esc(m.n)}<div>${esc(m.b)}</div>`;tip.hidden=false});
stage.addEventListener('mousemove',e=>{if(tip.hidden)return;const x=Math.min(e.clientX+14,innerWidth-tip.offsetWidth-8),y=e.clientY+18+tip.offsetHeight>innerHeight?e.clientY-tip.offsetHeight-10:e.clientY+18;tip.style.left=x+'px';tip.style.top=y+'px'});
stage.addEventListener('mouseleave',()=>{if(hov)hov.classList.remove('hov');hov=null;tip.hidden=true});
stage.addEventListener('click',e=>{const el=e.target.closest('[data-m]');if(el)select(el.dataset.m,false)});
document.addEventListener('click',e=>{const go=e.target.closest('[data-go]');if(go){select(go.dataset.go,!go.closest('#info'));return}const s=e.target.closest('[data-scene-go]');if(s)show(s.dataset.sceneGo)});
for(const b of $$('.scene-tabs button'))b.addEventListener('click',()=>show(b.dataset.scene));
const ids=$('#ids');try{ids.checked=localStorage.getItem('taghive-ui-ids')!=='0'}catch{}
const applyIds=()=>{document.body.classList.toggle('ids',ids.checked);try{localStorage.setItem('taghive-ui-ids',ids.checked?'1':'0')}catch{}};ids.addEventListener('change',applyIds);applyIds();
$('#q').addEventListener('input',e=>{const t=e.target.value.trim().toLowerCase();for(const r of $$('#index tr'))r.hidden=!!t&&!r.dataset.text.includes(t);for(const g of $$('#index .group'))g.hidden=!$$('tr',g).some(r=>!r.hidden)});
$('#q').addEventListener('keydown',e=>{if(e.key!=='Enter')return;const r=$$('#index tr').find(r=>!r.hidden);if(r)select(r.dataset.id,true)});
new ResizeObserver(()=>{const k=stage.clientWidth/1200;inner.style.transform=`scale(${k})`;stage.style.height=720*k+'px'}).observe(stage);
show(wins[0].dataset.scene);const h=decodeURIComponent(location.hash.slice(1));if(M[h])select(h,false);else render(null);
'''


TEMPLATE = r'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>TagHive · 界面布局</title>
<style>__STYLES__</style></head><body>
<header><h1>TagHive 界面布局</h1><p>点界面里的区域查看模块；共 __COUNT__ 个模块。</p></header>
<main>
<section id="viewer"><div>
<div class="topbar"><div class="scene-tabs" role="tablist">__TABS__</div><span class="sp"></span><label><input type="checkbox" id="ids" checked>显示编号</label><input id="q" type="search" placeholder="搜编号或名称，回车定位" aria-label="搜索模块"></div>
<div id="stage"><div id="stage-inner">__SCENES__</div></div>
</div><aside id="info" aria-live="polite"></aside></section>
<section id="index"><h2>模块索引</h2><div class="groups">__INDEX__</div></section>
<section id="rules"><ul>__RULES__</ul><p>本页由 <code>scripts/build_ui_layout.py</code> 根据 <code>scripts/ui_module_registry.py</code> 生成，不要手改；改命名表后运行 <code>src-python/.venv/Scripts/python.exe scripts/build_ui_layout.py</code>。</p></section>
</main><div id="tip" hidden></div>
<script type="application/json" id="data">__DATA__</script>
<script>__SCRIPT__</script></body></html>'''


if __name__ == "__main__":
    main()
