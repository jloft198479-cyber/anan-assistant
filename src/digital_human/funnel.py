"""资料漏斗：老师只管一股脑丢，分档、预算、缓存全在这儿，不用他学任何概念。

一份资料进来只有三种命运：

- **L1 全文**：单份不超过 1.5 万字。老师自己的教案、学案、例题就这个量级，
  全文永远比捞段落准。
- **L2 相关段落**：更大的书。拿这一课每页的字去里面捞，单份最多 1.5 万字。
- **L3 目录兜底**：一段都捞不到（跟这课毫不相干）。给标题和开头，
  让模型知道"有这么一份东西"，而不是整份消失。

所有资料共用**一份预算**（3 万字）。跨份按"跟这一页多相关"分配，但每份保底
2000 字——纯按得分排会让最相关的一本吃光预算，老师会觉得"我拖的书它根本没读"。

捞好的结果按**文件指纹**记在进程内存里（`_PEELS`）：同一份资料再备一次不重
新解析、不重新分词。它不落盘——重新算一遍就有的东西，存成文件迟早和桌面上
这一摊对不上（D13 退出即清）。真正值钱的那份缓存是课件原文（`lesson.py`）。
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

from .config import Settings, log
from .lesson import (
    ChunkRecord,
    Lesson,
    _merge_pieces,
    slide_query,
)
from .retrieval import Retriever

DIGEST_KEEP = 40        # 内存里留着最近备好的那几十份，再多自动挤掉

# 缓存分两层（复查 P2-6）：
# - 文件层 `_FILES`：指纹 → 全文/开头/目录/章摘要。章摘要一次模型调用只该为
#   这份文件花一次——换了一份课件、页文字变了，也不该重新摘。
# - 查询层 `_PEELS`：`指纹|页查询哈希` → 按这一摊页捞出来的段与页归属。页文字一变
#   就重捞，旧结果绝不借用。
# 都只在进程内存里，退出跟着没（D13）。只当性能用，绝不拿它当事实。
_FILES: OrderedDict[str, dict] = OrderedDict()
_PEELS: OrderedDict[str, dict] = OrderedDict()
# 备课 / 挂载 / 问答重拼分属三条线程：这两份全局缓存的字典操作统一进这把锁（N2）
_PEELS_LOCK = threading.Lock()

# 总水闸：所有文件合计进 system 的字数上限（不再单独给主讲件留一份）。
# 调它只看一个客观口径——首字延迟实测超过 1.5 秒就拧小，不凭手感。
# 2026-12-21 实测（默认 fast 档，8k/30k/60k 字材料首字 291–338ms 基本持平）：
# 常见材料（本机 6 份课件 5 份 <8 千字）直接全文更好；只有真正的大书才走检索与章地图。
SUPPLEMENT_BUDGET = 50000
# 单份超过它才走检索捞段落/章地图；L1 与 L2 各用这个数当单份天花板
SUPPLEMENT_FULL_LIMIT = 40000
SUPPLEMENT_EXCERPT_LIMIT = 15000
FLOOR_CHARS = 2000      # 每份资料的保底字数：谁都不许整份消失
RELATED_TOP_K = 3       # 每页文字去一份资料里捞几段
TOC_LIMIT = 800         # 目录/开头最多这么多字
# 章摘要「这次没做成」记多久：过了这段时间再给一次机会（网络恢复后能自愈）。
NOTES_RETRY_S = 600.0
CHAPTER_HEAD = 300      # 给「每章一句话」那一步看的章开头：够判断这章讲什么就停，
                        # 别把整章塞给它。质量和耗时的平衡拿真机量，别当产品规则。
# 一段挂到某一页的笔记上时，它对那一页的得分不能低于该页头名的这么一小截：
# 免得一段被第 7 页强命中、被第 3 页以 0.01 分蹭进 top-3，就同时挂上第 3 页。
RELATIVE_CUTOFF = 0.4


class Cancelled(RuntimeError):
    """老师点了取消：这一轮漏斗算到一半，扔掉不缓存。"""


class Peel(NamedTuple):
    """一段相关段落：得分、正文、它被哪些页命中（页码, 该页对它的得分）。

    页归属是给**笔记**用的（笔记 = AI 实际拿到的，见 `Layout.pages`）；
    分数只在同一份资料内部可比，跨份比较前要除以这份的头名得分。
    """

    score: float
    text: str
    hits: tuple[tuple[int, float], ...]


@dataclass(frozen=True)
class Source:
    """一份资料：名字、磁盘路径（可能没有）、已经切好的片段（可能还没读）。"""

    name: str
    path: Path | None = None
    chunks: tuple[ChunkRecord, ...] = ()


@dataclass
class Peeling:
    """一份资料备好的料。能进缓存的就这几个字段——分档在 `_compose` 里现算。"""

    name: str
    chars: int = 0
    full: str = ""      # 不超过单份上限时给全文，否则空
    head: str = ""      # 开头 TOC_LIMIT 字，L3 兜底用
    toc: str = ""       # 标题串，比开头更像目录
    peels: tuple[Peel, ...] = ()   # 按得分降序的相关段落
    chapter_notes: tuple[tuple[str, str], ...] = ()  # (章标题, 一句话)；空＝没做成


# 每章一句话怎么算，漏斗不管：钩子爱调模型调模型、爱查表查表。
# 返回的句子按位置对章；某几章没做成就在对应位置留 None（只缺那几章），
# 整个返回 None（全没做成）地图退回目录＋开头。长度对不上仍整份当没做成，
# 免得把 A 章的话错位挂到 B 章名下。
Summarizer = Callable[[str, list[tuple[str, str]]], "list[str | None] | None"]


@dataclass
class Layout:
    """漏斗算完的结果：拼好的原文、分档说明、给老师的一句话、每页的笔记素材。

    **不变量**：`pages` 里每段文字都必须是 `text` 的子串（笔记只能是上下文的
    视图，不许有正文里没有的东西——"笔记 = AI 实际拿到的"就靠这条钉住）。
    注意方向：L1 全文资料整份在 `text` 里，但不进 `pages`（全文挂在某页的笔记
    里只会重复），所以准确说法是「笔记 ⊆ 上下文」。
    """

    text: str = ""
    tiers: list[str] = field(default_factory=list)
    notice: str = ""
    cached: int = 0     # 其中几份是读缓存来的
    pages: dict[int, list[tuple[str, str]]] = field(default_factory=dict)  # 页码→[(资料名, 段落)]
    full_texts: list[str] = field(default_factory=list)  # 整份全文进上下文的资料名（L1）


# ---------- 对外：一条漏斗 ----------


def build(
    lesson: Lesson,
    *,
    settings: Settings | None = None,
    budget: int = SUPPLEMENT_BUDGET,
    progress: Callable[[int, int], None] | None = None,
    check: Callable[[], bool] | None = None,
    defer_large: bool = False,
    summarize: Summarizer | None = None,
) -> Layout:
    """把这一课的全部资料算成一段可直接进 system 的原文。

    资料只有一个来源：老师拖进来的那几份（`lesson.chunks` 里已经切好了）。
    `progress(done, total)` 按资料份数报；`check()` 返回 True 表示老师点了
    取消（抛 `Cancelled`）——备课的取消按钮就挂在这两根钩子上。
    `summarize` 只该在备课期给（大文件摘「每章一句话」用，D23）；问答层
    那次 build 绝不传——提问路径上一毫秒都不该花在调模型上，地图靠缓存。
    """
    queries = [
        (slide.index, text)
        for slide in lesson.slides
        if (text := slide_query(slide))
    ]
    store = _Store()
    sources = _sources(lesson)
    peelings: list[Peeling] = []
    for done, source in enumerate(sources, start=1):
        _check_cancel(check)
        peeling = store.peel(
            source, queries, settings, summarize=summarize, check=check,
            defer_large=defer_large,
        )
        if peeling is not None:
            peelings.append(peeling)
        if progress is not None:
            progress(done, len(sources))
    _check_cancel(check)
    layout = _compose(peelings, budget, defer_large)
    layout.cached = store.cached
    return layout


def _sources(lesson: Lesson) -> list[Source]:
    """这一课的资料来源：拖进来的那几份，切片已经在内存里。

    扁平后按**文件**分账，不按"主讲件/资料"：主讲件的页切片和资料切片同权，
    都进漏斗。顺序按名字排——顺序固定，缓存前缀才稳定。
    """
    grouped: dict[str, list[ChunkRecord]] = {}
    main_name = next(
        (str(item.get("name") or "") for item in lesson.sources
         if item.get("role") == "main"),
        "",
    )
    for chunk in lesson.chunks:
        if chunk.source.startswith("~$"):
            continue
        # 主讲件的页切片按一份算（缓存里旧记录没有 file 字段时也一样），
        # 否则每页会变成一份独立"资料"，各自抢保底额度。
        key = chunk.file or (
            (main_name or "主课件") if chunk.page is not None else chunk.source
        )
        grouped.setdefault(key, []).append(chunk)
    paths = {
        str(item.get("name") or ""): str(item.get("path") or "")
        for item in lesson.sources
    }

    return [
        Source(name=name, path=Path(paths[name]) if paths.get(name) else None,
               chunks=tuple(chunks))
        for name, chunks in sorted(grouped.items())
    ]


# ---------- 分档与预算 ----------


def _head(name: str, tier: str) -> str:
    return f"【资料：{name}·{tier}】\n"


def _compose(
    peelings: list[Peeling], budget: int, defer_large: bool = False,
) -> Layout:
    """按"小份先装满 → 每份保底 → 谁相关谁多占"分预算，拼成一段原文。

    `defer_large=True`（问答层默认走这条）时，单份超过 SUPPLEMENT_FULL_LIMIT 的
    大文件在 system 里**只留一张地图**（目录 + 开头），正文由问答层每轮按问题现取。
    **谁都不因为"它是当前那份"多拿一分**（D14/D20：所有文件平等，焦点只是坐标）。
    备课阶段保持 False：那一轮要把段落捞到页笔记上。
    """
    blocks = [item for item in peelings if item.chars > 0]
    if not blocks:
        return Layout()
    # 延后的大文件：不进「全文」档、不参与段落分配，只走最后那档（地图）
    mapped = {
        item.name for item in blocks if defer_large and item.chars > SUPPLEMENT_FULL_LIMIT
    }

    # 块与块之间有空行，也算进额度：只数正文的话，十几份加起来会悄悄多出一截
    left = budget - 2 * len(blocks)
    full: set[str] = set()
    # 小的先装满：老师自己的备案、学案优先；出版社的大部头本来也只会走检索
    for item in sorted(blocks, key=lambda item: (item.chars, item.name)):
        cost = len(_head(item.name, "全文")) + item.chars
        if item.full and item.name not in mapped and cost <= left:
            full.add(item.name)
            left -= cost

    shares = [
        _Share(item) for item in blocks
        if item.name not in full and item.name not in mapped
    ]
    left = _fill(shares, left)

    texts: list[str] = []
    tiers: list[str] = []
    excerpt_chars = 0
    excerpt_names: list[str] = []
    # 哪几份没读正文：直接在这里按档位记名字，不回头去切 `tiers` 的字符串
    # （文件名里带「 目录(」会被切错，2026-12-21 审核 P3-1）。
    shut_out: list[str] = []
    toc_only: list[str] = []
    for item in sorted(blocks, key=lambda item: item.name):
        if item.name in full:
            texts.append(f"{_head(item.name, '全文')}{item.full}")
            tiers.append(f"{item.name} 全文({item.chars}字)")
            continue
        share = next((slot for slot in shares if slot.peeling.name == item.name), None)
        if share is not None and share.taken:
            body = "\n\n".join(peel.text for peel in share.taken)
            texts.append(f"{_head(item.name, '相关段落')}{body}")
            tiers.append(f"{item.name} 相关段落 {len(share.taken)} 段({item.chars}字)")
            excerpt_chars += len(body)
            excerpt_names.append(item.name)
            continue
        # 一段都捞不到（跟这一课多半不相干），或是那份大文件只留地图：
        # 给标题和开头，让模型知道"有这么一份东西"，而不是整份消失。
        # 不能只给标题（一本书只有一个"# 大书"时，目录两个字等于没给）。
        # 这一档也吃预算——不给它留位置，十几份不相干的资料就能把水闸顶穿。
        head = _head(item.name, "目录")
        if item.chapter_notes:
            # 地图升级（D23）：目录之外每章一句话，模型不看正文也知道哪章讲
            # 什么；问到某章由问答层按问题现取原文。没摘成（超时/服务挂了）
            # chapter_notes 就是空的，走下面那档——课照上，不卡（D24）。
            lines = [item.toc] if item.toc else []
            lines += [f"{heading}：{note}" for heading, note in item.chapter_notes]
            body = "\n".join(lines)
        else:
            body = "\n".join(part for part in (item.toc, item.head) if part)
        body = body[: max(0, left - len(head))]
        if not body:
            tiers.append(f"{item.name} 没进上下文（额度用完了）")
            shut_out.append(item.name)
            continue
        left -= len(head) + len(body)
        texts.append(f"{head}{body}")
        tiers.append(f"{item.name} 目录({item.chars}字)")
        toc_only.append(item.name)

    notice = ""
    if excerpt_names:
        notice = f"从{_titles(excerpt_names)}捞了 {excerpt_chars} 字相关内容"
    if left <= 0 and excerpt_names:
        notice += "（内容太多，只挑了最相关的）"
    # 有文件没读正文：得明说。只进日志的话，老师以为它读过了（审查问题 10）。
    # 两种都没读正文：一个字没进（额度用完），或只留了目录/开头（大文件、不相干的）。
    def _named(names: list[str]) -> str:
        head = "、".join(names[:3]) + ("…" if len(names) > 3 else "")
        return f"{head} 等 {len(names)} 份" if len(names) > 1 else names[0]

    if shut_out:
        notice += f"；{_named(shut_out)} 没读进来"
    if toc_only:
        notice += f"；{_named(toc_only)} 只看了目录，问到时现查"
    return Layout(
        text="\n\n".join(texts), tiers=tiers, notice=notice,
        pages=_page_notes(shares),
        full_texts=sorted(full),
    )


def _page_notes(shares: list[_Share]) -> dict[int, list[tuple[str, str]]]:
    """把"进了上下文的相关段落"按页挂好——这就是每页的笔记素材。

    **只认被选中的段落**（预算裁完剩下的）：笔记 = AI 实际拿到的，不能把
    没进上下文的候选段也写进笔记，那正好把两套口径又分开。
    页内按"这段对这份资料有多典型"排（跟预算分配同一套归一化），同一页里
    两本书的段落谁前谁后才有据可依；但**截断按这一页自己的得分**——
    整份归一化只回答"这段对这本书典型不典型"，回答不了"这对第 3 页重要不重要"。
    """
    pages: dict[int, list[tuple[float, float, str, str]]] = {}
    for share in shares:
        top = share.top
        for peel in share.taken:
            norm = (peel.score / top) if top > 0 else 0.0
            for page, page_score in peel.hits:
                if page_score <= 0:
                    continue
                pages.setdefault(page, []).append(
                    (norm, page_score, share.peeling.name, peel.text)
                )
    # 相对截断：这段对那一页的得分不到该页头名的 RELATIVE_CUTOFF 就不挂过去，
    # 免得强命中第 7 页的段落被第 3 页以 0.01 分蹭挂上
    result: dict[int, list[tuple[str, str]]] = {}
    for page, slots in pages.items():
        slots.sort(key=lambda item: -item[0])
        best = max(item[1] for item in slots)
        picked = [
            (name, text) for _norm, page_score, name, text in slots
            if best <= 0 or page_score >= best * RELATIVE_CUTOFF
        ]
        if picked:
            result[page] = picked
    return result


def _fill(shares: list[_Share], left: int) -> int:
    """先每份保底，再按归一化得分全局填。返回还剩多少字没用完。"""
    if not shares or left <= 0:
        return left
    floor = min(FLOOR_CHARS, left // len(shares))
    for share in shares:
        want = floor
        while want > 0 and left > 0:
            got = share.take(min(want, left))
            if got <= 0:
                break
            want -= got
            left -= got
    while left > 0:
        ready = [share for share in shares if share.ready]
        if not ready:
            break
        best = max(ready, key=lambda share: share.tops)
        got = best.take(left)
        if got <= 0:
            break
        left -= got
    return left


class _Share:
    """一份资料在预算里的位置：已经吃了多少、下一段值多少分。

    得分只在同一份资料内部可比（BM25 的 IDF 是各自算的），跨份比较前
    除以这份自己的头名得分——比的是"这段对这份资料有多典型"，不是原始分数。
    """

    def __init__(self, peeling: Peeling) -> None:
        self.peeling = peeling
        self.pieces = list(peeling.peels)
        self.top = self.pieces[0].score if self.pieces else 0.0
        self.cursor = 0
        self.used = 0
        self.taken: list[Peel] = []

    @property
    def ready(self) -> bool:
        return self.cursor < len(self.pieces)

    @property
    def tops(self) -> float:
        """下一段相对这份资料头名的比重；头名本身可能为 0（全零分）。"""
        if not self.ready or self.top <= 0:
            return 0.0
        return self.pieces[self.cursor].score / self.top

    def take(self, limit: int) -> int:
        """取下一段，放不下就截断并收工。返回真吃了多少字。"""
        if limit <= 0 or not self.ready:
            return 0
        piece = self.pieces[self.cursor]
        self.cursor += 1
        text = piece.text if len(piece.text) <= limit else piece.text[:limit]
        text = text.strip()
        if not text:
            return 0
        self.taken.append(Peel(piece.score, text, piece.hits))
        self.used += len(text)
        return len(text)


def _titles(names: Iterable[str]) -> str:
    """「《甲》《乙》」：书名号连着写，中间不加顿号。"""
    shown = [Path(name).stem for name in names]
    text = "".join(f"《{name}》" for name in shown[:3])
    return text + ("等" if len(shown) > 3 else "")


def _backfill_peels(
    source: Source, entry: dict, queries: list[tuple[int, str]], *, defer_large: bool,
) -> None:
    """问答层先来过（大文件没捞段）、这次备课层要段：补捞一次并回写（审查问题 16）。

    和 `_backfill_notes` 同一个思路：缓存里缺的那一块按需补，不因为省了问答层的时间
    让备课层少段。这次仍是问答层（`defer_large`）就什么都不做。
    """
    if defer_large or not entry.get("peels_deferred"):
        return
    chunks = list(source.chunks)
    entry["peels"] = [
        [peel.score, peel.text, [[page, score] for page, score in sorted(peel.hits)]]
        for peel in _top_pieces(chunks, queries)
    ]
    entry["peels_deferred"] = False


# ---------- 缓存 ----------


def _check_cancel(check: Callable[[], bool] | None) -> None:
    """老师点了取消就抛 `Cancelled`；单份资料内部也算数（D18）。"""
    if check is not None and check():
        raise Cancelled()


class _Store:
    """把「读这份文件」和「按这一摊页捞段」分开缓存（复查 P2-6）。

    文件层 `_FILES` 按文件指纹记：指纹 = 规范路径 + 大小 + 修改时间。
    查询层 `_PEELS` 按「指纹 + 页查询哈希」记：页文字一变就重捞，旧结果绝不借用。
    两层各只留最近 `DIGEST_KEEP` 份，多出来的自动挤掉。
    """

    def __init__(self) -> None:
        self.cached = 0

    def peel(
        self, source: Source, queries: list[tuple[int, str]], settings: Settings | None,
        summarize: Summarizer | None = None,
        check: Callable[[], bool] | None = None,
        defer_large: bool = False,
    ) -> Peeling | None:
        fp = _fingerprint(source)
        asked = _queries_key(queries)
        qkey = f"{fp}|{asked}"
        _check_cancel(check)
        # 锁里只做字典读写，算料/调模型留在锁外（N2）
        with _PEELS_LOCK:
            file_entry = _FILES.get(fp)
            if file_entry is not None:
                _FILES.move_to_end(fp)
            query_entry = _PEELS.get(qkey)
            if query_entry is not None:
                _PEELS.move_to_end(qkey)          # 刚用上的，轮到最后才被挤掉
        if file_entry is None:
            file_entry = _digest_file(source, summarize, check=check)
            if file_entry is None:
                return None
            _check_cancel(check)
            with _PEELS_LOCK:
                _FILES[fp] = file_entry
                _FILES.move_to_end(fp)
                while len(_FILES) > DIGEST_KEEP:
                    _FILES.popitem(last=False)
        else:
            _backfill_notes(source, file_entry, summarize, check=check)
            _check_cancel(check)
        if query_entry is not None:
            self.cached += 1
            _backfill_peels(source, query_entry, queries, defer_large=defer_large)
            _check_cancel(check)
            with _PEELS_LOCK:
                if _PEELS.get(qkey) is query_entry:
                    _PEELS.move_to_end(qkey)
            return _from_entry(source.name, file_entry, query_entry)
        large = int(file_entry.get("chars") or 0) > SUPPLEMENT_FULL_LIMIT
        # 大文件在问答层（`defer_large`）只留地图，捞的段根本不会用：不捞（审查问题 16）。
        # 备课层照捞；问答层先来过的那份，备课层会在缓存里补算（`_backfill_peels`）。
        peels = () if (large and defer_large) else _top_pieces(list(source.chunks), queries)
        _check_cancel(check)
        query_entry = {
            "queries": asked,
            "peels_deferred": bool(large and defer_large),
            "peels": [
                [peel.score, peel.text,
                 [[page, score] for page, score in sorted(peel.hits)]]
                for peel in peels
            ],
        }
        with _PEELS_LOCK:
            _PEELS[qkey] = query_entry
            _PEELS.move_to_end(qkey)
            while len(_PEELS) > DIGEST_KEEP:
                _PEELS.popitem(last=False)
        return _from_entry(source.name, file_entry, query_entry)


def _backfill_notes(
    source: Source, entry: dict, summarize: Summarizer | None,
    check: Callable[[], bool] | None = None,
) -> None:
    """缓存命中但章笔记是空的、这次又带了钩子：补摘一次并回写（D2）。

    挂载（问答层）先跑漏斗且不带钩子，大文件按「章笔记为空」记进缓存；
    两秒后的自动备课带着钩子再跑，若命中缓存直接返回，地图就永远停在
    目录＋开头。这里只补摘这一块，捞段落那些重活照样吃缓存。
    小文件本来就不做地图（章笔记空是正常状态），别为它白跑一次。
    """
    if summarize is None or entry.get("chapter_notes") or _notes_failed_recently(entry):
        return
    if int(entry.get("chars") or 0) <= SUPPLEMENT_FULL_LIMIT:
        return
    _check_cancel(check)
    notes = _chapter_notes(source.name, list(source.chunks), summarize, check=check)
    if notes:
        entry["chapter_notes"] = [[heading, note] for heading, note in notes]
        entry.pop("notes_failed_at", None)
    else:
        # 摘不成记一笔时刻：冷却期内同一份不再每次备课重烧，过了再给一次机会
        entry["notes_failed_at"] = time.monotonic()


def _notes_failed_recently(entry: dict) -> bool:
    """这份的章摘要最近刚失败过（冷却期内）？返回 True 就别再调模型。"""
    at = entry.get("notes_failed_at")
    if at is None:
        return False
    return time.monotonic() - float(at) < NOTES_RETRY_S


def _from_entry(name: str, entry: dict, query_entry: dict | None = None) -> Peeling:
    """拼回一份 Peeling：`entry` 是文件层（或旧格式的合并条目），`query_entry` 是查询层。"""
    peels_entry = query_entry if query_entry is not None else entry
    peels: list[Peel] = []
    for item in peels_entry.get("peels") or []:
        # 防御解析：旧格式（两元组）或半截数据不该 KeyError，当没页归属处理
        try:
            score, text = float(item[0]), str(item[1])
            hits = tuple(
                (int(page), float(pscore)) for page, pscore in (item[2] if len(item) > 2 else [])
            )
        except (IndexError, TypeError, ValueError):
            continue
        peels.append(Peel(score, text, hits))
    return Peeling(
        name=name,
        chars=int(entry.get("chars") or 0),
        full=str(entry.get("full") or ""),
        head=str(entry.get("head") or ""),
        toc=str(entry.get("toc") or ""),
        peels=tuple(peels),
        chapter_notes=tuple(
            (str(item[0]), str(item[1]))
            for item in entry.get("chapter_notes") or []
            if isinstance(item, (list, tuple)) and len(item) == 2
        ),
    )


def _fingerprint(source: Source) -> str:
    """文件指纹；没有路径（纯内存切片）时退回内容指纹。"""
    if source.path is not None:
        try:
            stat = source.path.stat()
            head = os.path.normcase(os.path.abspath(str(source.path)))
            return f"{head}|{stat.st_size}|{int(stat.st_mtime)}"
        except OSError:
            pass
    digest = hashlib.sha1(
        "\n".join(chunk.text for chunk in source.chunks).encode("utf-8")
    ).hexdigest()[:16]
    return f"{source.name}|{digest}"


def _queries_key(queries: list[tuple[int, str]]) -> str:
    """缓存键必须**连页码一起哈希**：只哈希文字的话，换页序、插空白页都不失效，
    而段落的页归属已经全错位——笔记会挂到张冠李戴的页上，还不报错。"""
    return hashlib.sha1(
        json.dumps(queries, ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:16]


# ---------- 从文件到料 ----------


def _digest_file(
    source: Source,
    summarize: Summarizer | None = None,
    check: Callable[[], bool] | None = None,
) -> dict | None:
    """读一份文件那一段（和这一摊页无关）：全文/开头/目录/章摘要。

    每章一句话只给大文件做：小份全文都进上下文了，地图没有存在的意义。
    没传钩子（问答层、mock、测试）就跳过，行为同从前。
    """
    chunks = list(source.chunks)
    if not chunks:
        return None
    text = _merge_pieces([chunk.text for chunk in chunks if chunk.text.strip()])
    if not text:
        return None
    headings = list(dict.fromkeys(chunk.heading for chunk in chunks if chunk.heading))
    large = len(text) > SUPPLEMENT_FULL_LIMIT
    chapter_notes: tuple[tuple[str, str], ...] = ()
    failed_at: float | None = None
    if summarize is not None and large:
        chapter_notes = _chapter_notes(source.name, chunks, summarize, check=check)
        if not chapter_notes:
            # 这次带钩子摘过、但一句都没摘成：记一笔时刻，冷却期内不再重复烧模型（审查问题 7）
            failed_at = time.monotonic()
    _check_cancel(check)
    return {
        "chars": len(text),
        "full": text if not large else "",
        "head": text[:TOC_LIMIT],
        "toc": " / ".join(headings)[:TOC_LIMIT],
        "chapter_notes": [[heading, note] for heading, note in chapter_notes],
        "notes_failed_at": failed_at,
    }


def _chapter_notes(
    name: str, chunks: list[ChunkRecord], summarize: Summarizer,
    check: Callable[[], bool] | None = None,
) -> tuple[tuple[str, str], ...]:
    """大文件的地图升级：每章一句话，模型不看正文也知道哪章讲什么（D23）。

    章怎么切这里不发明：切块时标题落在哪，章就在哪。钩子超时、挂了、返回
    对不上数，都退回空——地图变回目录＋开头，绝不让一份大文件卡住整批
    （D24 硬约束），也不得把「摘了句子」当成「读懂了整本」。
    """
    heads: list[tuple[str, str]] = []
    seen: set[str] = set()
    for chunk in chunks:
        heading = chunk.heading.strip()
        if not heading or heading in seen:
            continue
        seen.add(heading)
        heads.append((heading, chunk.text[:CHAPTER_HEAD]))
    if len(heads) < 2:
        return ()      # 只有一章的「地图」就是那份开头，不值得花这一次
    _check_cancel(check)
    try:
        notes = summarize(name, heads)
    except Exception as exc:
        log(f"每章一句话没做成《{name}》 {type(exc).__name__}: {exc}")
        return ()
    _check_cancel(check)
    if not notes:
        return ()
    # 行数对不上就整份不要：zip 截断会把 A 章的话错位挂到 B 章名下，比没有更糟
    if len(notes) != len(heads):
        log(f"《{name}》章句子 {len(notes)} 行对不上 {len(heads)} 章，整份退回目录")
        return ()
    # 某几章是 None（那一批没做成）：只跳过它们，其余照用（审查问题 7）
    return tuple(
        (heading, note.strip())
        for (heading, _), note in zip(heads, notes)
        if isinstance(note, str) and note.strip()
    )


def _top_pieces(
    chunks: list[ChunkRecord], queries: list[tuple[int, str]]
) -> tuple[Peel, ...]:
    """拿这一课每页的文字去这份资料里捞；同一段被五页命中只留一次，
    但**记下它被哪几页命中、每页给了多少分**——页归属是笔记的原料。"""
    if not chunks or not queries:
        return ()
    retriever = Retriever(chunks)
    best: dict[int, tuple[float, str, dict[int, float]]] = {}
    for page, query in queries:
        for hit in retriever.search(query, top_k=RELATED_TOP_K):
            text = hit.chunk.text.strip()
            if not text:
                continue
            old = best.get(hit.chunk.id)
            if old is None:
                best[hit.chunk.id] = (hit.score, text, {page: hit.score})
                continue
            old[2][page] = hit.score
            if hit.score > old[0]:
                best[hit.chunk.id] = (hit.score, text, old[2])

    ordered = sorted(best.values(), key=lambda item: -item[0])
    kept: list[Peel] = []
    used = 0
    for score, text, hits in ordered:
        if used >= SUPPLEMENT_EXCERPT_LIMIT:
            break
        if used + len(text) > SUPPLEMENT_EXCERPT_LIMIT:
            text = text[: SUPPLEMENT_EXCERPT_LIMIT - used]
        if not text:
            break
        kept.append(Peel(score, text, tuple(sorted(hits.items()))))
        used += len(text)
    return tuple(kept)
