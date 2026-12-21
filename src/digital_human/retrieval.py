"""翻书：按意思为主、按字为辅，两路按名次融合（RRF）。

每一轮提问都跑一次，不是哪条逃生门才跑。大资料不常驻 system，靠它按问题把原文
捞回来；小课全文已在 system 里，它只当"引用/校验"用。

坐标（向量）在挂载那一刻算好、**只放内存**（D29）：退出即没、重拖重算。缓存键是
这批文字本身的哈希，不是文件身份——所以它永远不可能替一份已经不在桌面上的文件说话。
算不成或中途断了就退回纯按字找（BM25），说一句，不报错、不接不了话（D31）。
"""

from __future__ import annotations

import asyncio
import hashlib
import math
import re
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import numpy as np
from rank_bm25 import BM25Plus

from .config import log
from .lesson import ChunkRecord
from .providers import Embedder, ProviderError

# 内存里留最近几批坐标，再多自动挤掉（一批＝这一摊文件的全部段落）
VECTOR_KEEP = 4
_VECTORS: OrderedDict[str, list[list[float]]] = OrderedDict()
# 挂载线程 / 事件循环都可能碰这份缓存：字典读写统一进这把锁（N2）
_VECTORS_LOCK = threading.Lock()

RRF_K = 60          # 倒数排名融合的常数：两路分数量纲不同，只比名次，不硬凑分数
CANDIDATES = 24     # 每路先取这么多候选，融合完才裁到 top_k
# 问句坐标是增强项，不能拖住首字：最长等这么久，超了这一题先按字找（复查 P1-1）。
QUERY_TIMEOUT_S = 1.5

# 扩章的总字数线：问到某一块，那一章的原文要带全，但 user 侧不能无限吃。
# 锚在漏斗「单份摘录」同一量级；刻意不引 funnel 的常量（funnel 已依赖本模块，
# 反向引会成环）。这个数拿真机量完再调，别当产品规则。
SECTION_BUDGET = 12000

_TOKEN_RE = re.compile(r"[\u4e00-\u9fffa-zA-Z0-9]+")
_STOPWORDS = {
    "的", "了", "是", "在", "和", "与", "就", "都", "而", "及", "或", "一个",
    "我们", "你们", "他们", "这", "那", "有", "没有", "不", "也", "很", "到",
    "说", "要", "会", "可以", "什么", "怎么", "为什么",
}


def bigram_tokens(text: str) -> list[str]:
    """没装词典时的退路：中文两字一滚，英文数字整体留着。

    分得不如 jieba 准，但按字找这一路每轮都在跑、词典只是可选增强——
    不该为它让每个用户多背 30MB 词典。
    """
    tokens: list[str] = []
    for run in _TOKEN_RE.findall(text.lower()):
        if run.isascii() or len(run) == 1:
            tokens.append(run)
        else:
            tokens.extend(run[index : index + 2] for index in range(len(run) - 1))
    return tokens


def _load_cutter() -> Callable[[str], Iterable[str]]:
    try:
        import jieba
    except ImportError:
        return bigram_tokens
    return jieba.lcut_for_search


@lru_cache(maxsize=1)
def _cutter() -> Callable[[str], Iterable[str]]:
    # 分词器懒加载：启动不装词典（实测省 58 ms），第一次提问才付这份钱。
    return _load_cutter()


def tokenize(text: str) -> list[str]:
    tokens: list[str] = []
    for token in _cutter()(text.lower()):
        token = token.strip()
        if not token or token in _STOPWORDS:
            continue
        if _TOKEN_RE.fullmatch(token) is None:
            continue
        tokens.append(token)
    return tokens


@dataclass
class Hit:
    chunk: ChunkRecord
    score: float


def _page_boost(chunk: ChunkRecord, current_page: int | None) -> float:
    """屏幕上这一页优先、隔壁页次之。两路共用一把尺子——焦点只是坐标（D14）。"""
    if current_page is None or chunk.page is None:
        return 1.0
    if chunk.page == current_page:
        return 1.5
    if abs(chunk.page - current_page) == 1:
        return 1.15
    return 1.0


def _corpus_key(chunks: list[ChunkRecord]) -> str:
    """这批文字的哈希。按内容认、不按文件认：文字变了坐标自然重算，
    文件不在桌面上了这批文字压根不会进来，缓存也就替它说不了话。"""
    return hashlib.sha1(
        "\n".join(chunk.text for chunk in chunks).encode("utf-8")
    ).hexdigest()[:16]


def _cosine(left: list[float], right: list[float]) -> float:
    dot = sum(a * b for a, b in zip(left, right))
    norm = math.sqrt(sum(a * a for a in left)) * math.sqrt(sum(b * b for b in right))
    return dot / norm if norm else 0.0


def _as_matrix(vectors: list[list[float]]) -> Any:
    """把坐标摆成「每行一个单位向量」的矩阵：算距离时一次矩阵乘法顶几千次循环。

    纯 Python 逐段算余弦，2000 段就是 2000 次几千维的点积，每次提问 1.2 秒；
    numpy 一次算完是毫秒级（审查问题 16）。零向量保留为零（cosine 本来就是 0）。
    """
    matrix = np.asarray(vectors, dtype=np.float32)
    if matrix.ndim != 2:
        return matrix.reshape(len(vectors), -1)
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    return matrix / np.where(norms > 0, norms, 1.0)


def _fuse(*rankings: list[Hit]) -> list[Hit]:
    """RRF 倒数排名融合：每路只贡献 1/(K+名次)，量纲不同也不硬凑分数。

    同一段被两路都选中就加两次——这正是"按意思和按字都说它相关"该有的权重。
    名次并列时先来的那路（按字）在前，顺序固定，回答才可复现。
    """
    scores: dict[int, float] = {}
    picked: dict[int, Hit] = {}
    for ranking in rankings:
        for rank, hit in enumerate(ranking, start=1):
            key = hit.chunk.id
            scores[key] = scores.get(key, 0.0) + 1.0 / (RRF_K + rank)
            picked.setdefault(key, hit)
    return [
        Hit(chunk=hit.chunk, score=scores[hit.chunk.id])
        for hit in sorted(picked.values(), key=lambda item: -scores[item.chunk.id])
    ]


class Retriever:
    """翻书的两路：按字（BM25，同步）＋按意思（坐标，挂载时算好）。

    每一轮提问都跑，不是哪条逃生门才跑。大资料不常驻 system，靠它按问题把原文
    捞回来；小课全文已在 system 里，它只当"引用/校验"用。

    `search` 是纯按字那一路：漏斗给页笔记选段也用它（不联网、不花钱）。
    提问走 `search_hybrid`，两路各出一份名次再融合；坐标没算成就只剩按字那路。

    词面索引等第一次 search 才建：建课件时顺手分词一遍是白花 0.6 秒
    （jieba 首次分词要装词典），挂在课件上那一瞬不该付这份钱。
    """

    def __init__(
        self, chunks: list[ChunkRecord], *, embedder: Embedder | None = None
    ) -> None:
        self.chunks = chunks
        self._embedder = embedder
        self._bm25: BM25Plus | None = None
        self._token_sets: list[set[str]] = []
        self._built = False
        self._build_lock = threading.Lock()
        self._vectors: list[list[float]] | None = None
        self._matrix: Any = None      # `_vectors` 的矩阵版：算距离用，不另存一份数据的真相
        # 这一课里断过一次就不再每轮重试：课堂上反复超时比退回按字找更糟
        self._semantic_off = False
        self._notice = ""

    def take_notice(self) -> str:
        """降级要说一句，但只说一次：取走就清空，别每轮都啰嗦。"""
        text, self._notice = self._notice, ""
        return text

    async def prepare(self) -> None:
        """挂载时把这一批文字的坐标算好；提问时只算问句那一条，所以不变慢。

        算不成不抛错：退回按字找，留一句话让界面说一声（D29/D31）。
        """
        if self._embedder is None or not self.chunks:
            return
        key = _corpus_key(self.chunks)
        with _VECTORS_LOCK:
            cached = _VECTORS.get(key)
            if cached is not None:
                _VECTORS.move_to_end(key)      # 刚用上的，轮到最后才被挤掉
        if cached is not None:
            # 先装矩阵再装 vectors：后台算完热替换时，提问线程看到 vectors 就已经有矩阵
            self._matrix = _as_matrix(cached)
            self._vectors = cached
            return
        try:
            vectors = await self._embedder.embed([chunk.text for chunk in self.chunks])
        except ProviderError as exc:
            self._semantic_off = True
            self._notice = "按意思找没做成，这一课先按字找"
            log(f"坐标没算成 {type(exc).__name__}: {exc}")
            return
        matrix = _as_matrix(vectors)
        self._matrix = matrix
        self._vectors = vectors
        with _VECTORS_LOCK:
            _VECTORS[key] = vectors
            _VECTORS.move_to_end(key)
            while len(_VECTORS) > VECTOR_KEEP:
                _VECTORS.popitem(last=False)
        log(f"坐标算好 {len(vectors)} 段（只在内存，不落盘）")

    def _build(self) -> None:
        """建词面索引。可以在后台线程先建好（`warm`），提问时就不用等那 3.5 秒。"""
        with self._build_lock:
            if self._built:
                return
            tokenized = [tokenize(chunk.text) for chunk in self.chunks]
            # Okapi 对“所有片段都含的高频词”给出负 IDF，单文档课件会一条都搜不到
            self._bm25 = BM25Plus(tokenized) if any(tokenized) else None
            # BM25Plus 给"一个查询词都不含"的段落也留了一份底分（实测：两段语料里问
            # "光合作用"，讲极限的那段照样拿 4.39 分）。按名次融合时这份底分会把毫不相干
            # 的段落顶进候选，所以先按"真有一个词对上"筛一遍。
            self._token_sets = [set(tokens) for tokens in tokenized]
            self._built = True

    def warm(self) -> None:
        """挂载后顺手把词面索引建好：第一次提问就不用现分词（审查问题 16）。

        以前等第一次 search 才建，而 search 跑在负责念字的那条线程上——
        2000 段的书第一次提问要先卡 3.5 秒建索引，老师以为它没听见。

        注意这是「提前建」不是「不卡」：索引没建完老师就提问，`search()` 照样
        阻塞在同一把 `_build_lock` 上等它建完（2026-12-21 审核 P3-3）。
        """
        if not self._built:
            self._build()

    def search(self, query: str, current_page: int | None = None, top_k: int = 6) -> list[Hit]:
        """纯按字那一路（BM25）。同步、不联网，漏斗选页笔记段落时也走它。"""
        self._build()
        if self._bm25 is None:
            return []
        query_tokens = tokenize(query)
        if not query_tokens:
            return []

        scores = self._bm25.get_scores(query_tokens)
        wanted = set(query_tokens)
        hits = [
            Hit(chunk=chunk, score=float(score * _page_boost(chunk, current_page)))
            for chunk, score, tokens in zip(self.chunks, scores, self._token_sets)
            if score > 0 and wanted & tokens
        ]
        hits.sort(key=lambda hit: hit.score, reverse=True)
        return hits[:top_k]

    async def search_hybrid(
        self, query: str, current_page: int | None = None, top_k: int = 6
    ) -> list[Hit]:
        """提问走这一条：按意思为主、按字为辅，两路按名次融合（D28/D29）。

        融合后的 top_k 是**命中点数**不是返回条数：命中的段再向它所在的章扩
        （`_widen`），问到某一章时那一章的原文要带全，所以返回可能多于 top_k 条。
        """
        lexical = self.search(query, current_page=current_page, top_k=CANDIDATES)
        semantic = await self._semantic(query, current_page)
        if not semantic:
            return self._widen(lexical[:top_k])
        return self._widen(_fuse(lexical, semantic)[:top_k])

    def _widen(self, hits: list[Hit]) -> list[Hit]:
        """命中段往它所在的章扩：问到某一块，依据得是那一块的完整原文（D25）。

        章＝同一份文件、同一个标题下的所有段——切块时超长的章会拆成多段，
        只回命中的那一段就是话说一半。扩法不认死切法：章跟着命中点走、
        章内按文档序（id 序）补齐，最相关的章先整章进；装不下整章就按文档序
        装到字数线为止。没有章结构的散段（标题为空）不扩，原样保留——
        引用不丢，也不给没有边界的文字硬造边界。
        """
        chapters: dict[tuple[str, str], list[ChunkRecord]] = {}
        for hit in hits:
            if not hit.chunk.heading:
                continue
            key = (hit.chunk.file or hit.chunk.source, hit.chunk.heading)
            if key not in chapters:
                chapters[key] = sorted(
                    (
                        chunk
                        for chunk in self.chunks
                        if (chunk.file or chunk.source) == key[0]
                        and chunk.heading == key[1]
                    ),
                    key=lambda chunk: chunk.id,
                )
        widened: list[Hit] = []
        seen: set[int] = set()
        budget = SECTION_BUDGET
        for hit in hits:                      # 融合名次优先：最相关的章先装
            key = (hit.chunk.file or hit.chunk.source, hit.chunk.heading)
            members = chapters.get(key)
            if members is None:               # 散段或线已到：命中原样保留
                if hit.chunk.id not in seen:
                    seen.add(hit.chunk.id)
                    widened.append(hit)
                continue
            for chunk in members:             # 整章按文档序进
                if chunk.id in seen:
                    continue
                # 线只管扩进来的段；命中点自己豁免——它本是 top_k 的一员，
                # 丢了模型就完全看不见那块资料，宁可超线几百字。
                if len(chunk.text) > budget and chunk.id != hit.chunk.id:
                    break                     # 这章到线为止；线外的章整章让位
                seen.add(chunk.id)
                budget -= len(chunk.text)
                widened.append(Hit(chunk=chunk, score=hit.score))
            if hit.chunk.id not in seen:
                # 线被前面的扩章段吃满、命中原段又排在后面：豁免补进来，引用不丢
                seen.add(hit.chunk.id)
                widened.append(Hit(chunk=hit.chunk, score=hit.score))
        return widened

    async def _semantic(self, query: str, current_page: int | None) -> list[Hit]:
        """按意思那一路：只算问句这一条坐标，其余在挂载时就算好了。"""
        if self._embedder is None or self._vectors is None or self._semantic_off:
            return []
        try:
            # 问句坐标是增强项：给个短预算，超了这一题先用按字找，别拖住首字。
            # 超时不关掉这一课（下次网络好了还能用）；明确报错才按原样降级。
            vector = (
                await asyncio.wait_for(
                    self._embedder.embed([query]), QUERY_TIMEOUT_S
                )
            )[0]
        except TimeoutError:
            log(f"问句坐标超过 {QUERY_TIMEOUT_S:.1f} 秒，这一题先按字找")
            return []
        except ProviderError as exc:
            self._semantic_off = True
            self._notice = "按意思找断了，这一课改用按字找"
            log(f"问句坐标没算成 {type(exc).__name__}: {exc}")
            return []
        if (
            self._matrix is not None
            and self._matrix.shape[0] == len(self.chunks)
            and self._matrix.shape[1] == len(vector)
        ):
            # 一次矩阵乘法算完所有段的余弦（矩阵各行已是单位向量）
            query_vector = np.asarray(vector, dtype=np.float32)
            norm = float(np.linalg.norm(query_vector))
            if norm > 0:
                query_vector = query_vector / norm
            sims = self._matrix @ query_vector
            scores = [float(value) for value in sims]
        else:
            # 维度对不上时退回逐段算（`zip` 会截断，照旧行为）：矩阵乘法在这里会抛
            # ValueError，而这一路只捕 ProviderError，一抛就是整轮问不了（审核 P3-2）。
            if self._matrix is not None and self._matrix.shape[1] != len(vector):
                log(f"问句坐标 {len(vector)} 维、语料 {self._matrix.shape[1]} 维对不上：这一路改回逐段算")
            scores = [_cosine(vector, other) for other in self._vectors]
        hits = [
            Hit(chunk=chunk, score=score * _page_boost(chunk, current_page))
            for chunk, score in zip(self.chunks, scores)
        ]
        hits = [hit for hit in hits if hit.score > 0]
        hits.sort(key=lambda hit: hit.score, reverse=True)
        return hits[:CANDIDATES]
