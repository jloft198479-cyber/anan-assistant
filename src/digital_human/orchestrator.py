from __future__ import annotations

import asyncio
import contextlib
import os
import random
import re
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

import numpy as np

from . import agent_memory, funnel
from .audio import SILENCE_MIN_AMP
from .config import Settings, log
from .lesson import ChunkRecord, Lesson, page_text
from .models import platform
from .providers import error_hint
from .providers.base import Asr, Embedder, Llm, ProviderError, Tts, TtsTask
from .retrieval import Hit, Retriever

# 两档共用的部分：身份、说话起伏、语气标签。**这里不写任何字数上限**——
# 句子多长只归 SentenceBuffer 那一层管（§3.0 数值收口），提示词一压长度，
# 模型就把题目和步骤砍掉半截。
_BASE_RULES = (
    "你是一位有形象的文件问答助手：老师把这批文件交给你，你基于它们回答问题；"
    "屏幕上正在显示的那一页，也能据此作答。回答要口语化、能直接念出来；"
    "这些字是要被念出声的，不是给人看的。\n"
    "硬约束：\n"
    "1. 先说结论，再讲过程；长回答拆成几段，一段一句说清楚。\n"
    "2. 长句拆成两句，逗号处就是换气；拆完还得像人话，别省成电报体。\n"
    "3. 夸要夸到点上：说出他哪一步做对了，别只喊“你真棒”“加油”。\n"
    "4. 情绪落到标点上：鼓励、提醒的地方用感叹号，一段里不超过两个；"
    "能反问着带学生的地方用问号。\n"
    "5. 回答的最前面带一个语气标签，方括号四选一：[讲解]/[鼓励]/[提醒]/[思考]。"
    "讲知识、答疑问用[讲解]；学生答对、有进步或情绪低要打气用[鼓励]；"
    "强调易错点、关键处用[提醒]；带学生琢磨、抛问题用[思考]。标签只出现这一个。\n"
)
# 材料自身的细节必须有据：两档都不许编（公开课和日常课一样会和屏幕打架）。
_MATERIAL_FACTS_RULES = (
    "6. 关于这份材料本身的具体细节（第几页、哪张图、老师刚才说过什么），"
    "【桌上的材料】里有就按原文说，没有就别编。\n"
    "7. 【页笔记】【资料：…】是老师拖进来之后软件提前准备好的材料，"
    "讲这一页时优先拿它举例、讲背景；"
    "它们和屏幕这一页说法不一样时，以屏幕这一页为准。\n"
)

# 语气 → (语速, 音高)，都是倍率。鼓励快一点亮一点，提醒慢一点沉一点，思考放慢。
# 这条映射是「盲听能分出来」的起点值，验听后按听感调。
TONES: dict[str, tuple[float, float]] = {
    "讲解": (1.00, 1.00),
    "鼓励": (1.05, 1.12),
    "提醒": (0.95, 0.90),
    "思考": (0.92, 1.00),
}


class ToneStripper:
    """剥掉回答最前面的语气标签：[鼓励]别灰心…… → 只把正文往下传。

    标签只认开头的 [讲解]/[鼓励]/[提醒]/[思考]（全角方括号也认）；
    别的字样原样放行——宁可念出半句怪话，也不能吞老师的答案。
    开头攒够 MAX_HEAD 字还没见到右括号，就当这次没有标签。
    """

    MAX_HEAD = 12

    def __init__(self) -> None:
        self._head = ""
        self._done = False
        self.tone: str | None = None

    def feed(self, delta: str) -> str:
        if self._done:
            return delta
        self._head += delta
        close = min(
            (i for i in (self._head.find("]"), self._head.find("］")) if i >= 0),
            default=-1,
        )
        if close < 0:
            if len(self._head) > self.MAX_HEAD:
                self._done = True
                return self._head
            return ""
        inner = self._head[:close].strip().lstrip("［[").strip()
        self._done = True
        if inner in TONES:
            self.tone = inner
            return self._head[close + 1 :].lstrip()
        return self._head

    def flush(self) -> str:
        """流到头了：开头缓冲里没等到右括号的残留，原样交还当正文。"""
        if self._done:
            return ""
        self._done = True
        return self._head

# 怎么用材料：两档口径只在这张表里声明，拼装函数只查表、不写分支。
# 键是「约束项」，值是这一档的说法；`_MODE_ORDER` 决定它们进提示词的先后。
#
# 「公开课」（严格）：宁可说“材料里没讲”，也不许自由发挥——评比场合一个字都不能错。
# 「日常」（通用，默认）：材料是参考不是边界，但要换自己的话讲、允许课堂过渡；
#   数字、定义、结论照样不许改，材料自身的细节照样不许编。
_MODE_ORDER = ("basis", "rewrite", "expand", "outside", "discourse", "listing")

_MODE_RULES: dict[str, dict[str, str]] = {
    "strict": {
        "basis": "只根据{labels}回答；没有依据就说“材料里没有讲这一点”。\n",
        "rewrite": "材料里怎么写就怎么讲，可以整句照引；数字、定义和结论一个字都别改。\n",
        "expand": "不许超出材料举例、打比方、出题；学生问到材料外，就说材料里没讲。\n",
        "outside": "和材料无关的问题，也只答“材料里没有讲这一点”。\n",
        "discourse": "不要“好的”“那么”“首先”“综上所述”这类开场和过渡，直接说事。\n",
        "listing": "不要用 Markdown、标题、列表，不要念页码，不要输出公式排版。\n",
        # 串讲的 user 侧要求（不在 system 里，放同一张表只为两档口径一处定）。
        "lecture": "这一轮按材料原文讲，可以整句照引；数字、定义、结论一个字都别改；"
        "不许拿材料外的例子、打比方；讲完问一句“接着讲下一段？”。",
    },
    "open": {
        "basis": "{labels}是参考材料，不是你的知识边界。\n",
        "rewrite": "数字、定义和结论按材料来，别改；但话要换成你自己的说法讲，别整句照抄原文。\n",
        "expand": "材料没覆盖的——举例、打比方、出题、说它有什么用、回答学生的追问——"
        "用你自己的知识答，开头加一句“补充一点”。\n",
        "outside": "问题跟这些文件无关（闲聊、问别的事）时，当普通对话正常回答，别往材料上拐；"
        "不要引用材料，也不要说“材料里没有”，更不要提页码。\n",
        "discourse": "可以有少量课堂过渡话（“我们来看”“注意这里”“换句话说”），"
        "但别用“好的”“那么”“综上所述”这类水词开场。\n",
        "listing": "不要用 Markdown 符号排版；嘴上分点可以说“第一…第二…”。\n",
        "lecture": "用你自己的话讲这一段，原文只作依据，不要整句照抄；"
        "先说这一段要解决什么，再讲清关键的一两步，举一个学生听得懂的例子，最后一句收口；"
        "数字、定义、结论不许改；讲完问一句“接着讲下一段？”。",
    },
}


def _material_block(mode: str, labels: str) -> str:
    """按 `_MODE_RULES` 拼「怎么用材料」这一段：档位差异全在表里，这里不判内容。"""
    table = _MODE_RULES[mode]
    return "怎么用材料：\n" + "".join(
        "· " + table[key].format(labels=labels) for key in _MODE_ORDER
    )


# 有档案时才加这一条：没档案还说"按你的档案来"，等于让它去找一个不存在的东西。
_MEMORY_RULE = (
    "8. 【我的档案】是你自己的背景——教什么、怎么说话，任何时候都按它来；"
    "档案里没写的事，别当成自己的经历编。\n"
)


def system_prompt(
    strict: bool = False,
    has_memory: bool = False,
    today: str = "",
    persona: str = "",
) -> str:
    """拼这一轮的 system。

    **这里没有任何"回答要多短"的字数上限**（D27 + §3.0 数值收口）：
    句子多长只归 `SentenceBuffer` 那一层管，提示词一压长度，模型就把题目和步骤砍掉半截。

    两档口径（公开课／日常）的差异全部声明在 `_MODE_RULES` 里，这里只查表拼装；
    要加一条新约束，改表不改这里。

    没有档案、没有人设时拼出来的提示词和之前一字不差：system 是缓存前缀，
    多两个字都算换了一套提示词，不该让没写档案的课付这个代价。

    `persona` 是老师给这个形象写的性格（口吻、称呼、口头禅）。它只改说话的样子，
    不改下面那些硬约束——所以放在最前面，同时明说别拿它盖规则。
    """
    labels = "【资料：…】【当前页】【页笔记】"
    text = _BASE_RULES + _material_block("strict" if strict else "open", labels)
    text += _MATERIAL_FACTS_RULES
    text += _MEMORY_RULE if has_memory else ""
    if persona:
        # 人设里可能有花括号，等 format 跑完再拼，别让它参与模板替换。
        text = (
            f"你的人设：{persona}\n"
            "人设只决定口吻、称呼和措辞，不改变下面的硬约束。\n" + text
        )
    # 日期放最末尾：一天只变一次，同一节课的前缀照样命中缓存；不写它，
    # 学生问“今天几号”只能干瞪眼（模型不知道今天）。
    return text + (f"\n今天是{today}。" if today else "")


_TERMINATORS = set("。！？!?；;\n")
_SOFT = set("，,、：:")
# 首句在 20 字处开始等标点，再多等 8 个字：25 字上下带句号的开场句很常见，
# 一到 20 字就切会断在词中间（“…牛顿／第二定律。”）。真没标点，28 字兜底。
FIRST_SLACK = 8
_TRAILING = set("”’）)]】》」』")
# 服务端在每两句之间各插半秒空白（实测 1.03 秒），一段话听下来像一句一顿。
# 只压这么长的停顿：正常的话内换气、逗号停顿本来就短，原样留着。
HEAD_PAUSE_S = 0.12    # 开口前留的气口
LONG_PAUSE_S = 0.5     # 超过这么长，多半是服务端插的空白；和验收口径（>0.5 秒算断气）对齐，
                       # 正常换气实测只有 0.35–0.4 秒，不会误伤
# 长空白压到多长：按这句话是哪种收尾分三档（方案 §3.4），再各加一点抖动。
# 三档都压得比 0.5 秒短，所以服务端插的空白一定被收掉；抖动让相邻两句不会一个拍子。
PAUSE_PARA_S = 0.42        # 换行收尾（标题、分段）：留最长的一口气
PAUSE_SENTENCE_S = 0.24    # 句末标点：和以前逐句裁完的听感一致
PAUSE_SOFT_S = 0.16        # 没有标点的软切：贴着说，别把一句拆散成两句
PAUSE_JITTER_S = 0.04

# 判「有声 / 安静」的最小单位：20 毫秒一帧、按整帧音量算（业内心跳/语音检测用的
# 10~30 毫秒帧）。**不能按单个采样点判**：说话波形每个周期都过零，过零那一下振幅
# 掉到门槛下，一句完整的话会被切成上万个 2 毫秒的碎片，每块又触发一次界面重画。
VOICE_FRAME_S = 0.02
# 短于它的安静当「字间的空隙 / 换气」并回语音；到它以上才算是停顿。
# 业界的断句静音阈值从 0.2 秒起，静音裁剪工具也不会剪掉这么短的间隙——剪了会把词粘在一起。
SHORT_GAP_S = 0.20


def _pause_keep(text: str) -> float:
    """这一句念完到下一句之间留多长的气口：换行 > 句末标点 > 没标点的软切。"""
    if text.endswith("\n"):
        base = PAUSE_PARA_S
    elif text and text[-1] in "。！？!?；;":
        base = PAUSE_SENTENCE_S
    else:
        base = PAUSE_SOFT_S
    return base + random.uniform(-PAUSE_JITTER_S, PAUSE_JITTER_S)


# 多轮对话保留几轮。2 轮太少：老师问"这题我不会"时它已经忘了自己刚出的题，
# 只能靠猜（实测编出过一道带 ABC 的假选择题）。6 轮约 900 字，每轮成本可接受。
HISTORY_TURNS = 6
# 生成长度的天花板：只挡跑飞的长输出，不限回答该说多长（D27：长回答一口气念完）。
# 按"深度档两千字 ≈ 2700 token"再留余量取的整；真机量到不够再抬。
ANSWER_TOKEN_CEILING = 3200

# 失败类别 → 给老师的话，表在 `providers/errors.py`；这里只转发，不自己拼文案。
# `kind` 由 `ProviderError.kind` 定，平台名从 catalog 取，业务层不写任何厂商名。
GENERIC_TURN_ERROR = error_hint("unknown", "")


def turn_error_hint(kind: str, platform_name: str, detail: str = "") -> str:
    """查同一张文案表：开头失败与流式途中失败都走这里，说的必须是同一句话。"""
    return error_hint(kind, platform_name, detail)


class SentenceBuffer:
    # 首句只认标点：攒到第一个标点就切；`first_limit` 是没有标点时的兜底字数。
    # 提示词里已经不压长度了（§3.0）：20 字起等标点，整句真没标点才在 28 字兜底——
    # 一到 20 字就切会断在词中间，是“别让人干等”和“别断在词中间”的折中。
    def __init__(self, first_limit: int = 20, max_len: int = 42) -> None:
        self.buf = ""
        self.first_done = False
        self.first_limit = first_limit
        self.max_len = max_len

    def push(self, delta: str) -> list[tuple[str, bool]]:
        self.buf += delta
        pieces: list[tuple[str, bool]] = []
        while True:
            is_first = not self.first_done
            cut = self._first_cut() if is_first else self._next_cut()
            if cut is None:
                break
            piece = self.buf[:cut].strip(" \t\r")
            self.buf = self.buf[cut:].lstrip()
            if piece.strip():
                pieces.append((piece, is_first))
                self.first_done = True
        return pieces

    def flush(self) -> list[tuple[str, bool]]:
        # 换行留着不剥：它是「换段」的信号，声音层靠它给最长的一档气口（§3.4）。
        piece = self.buf.strip(" \t\r")
        self.buf = ""
        if not piece.strip():
            return []
        result = [(piece, not self.first_done)]
        self.first_done = True
        return result

    def _first_cut(self) -> int | None:
        # 首句只认标点：整段先找标点，找到就切在标点后面。
        # 一直没标点才兜底——而且不能一到 20 字就切：新提示词鼓励长句，
        # 25 字带句号的开场句会被切断在词中间（“…牛顿／第二定律。”）。
        # 所以 20 字之后再多等 FIRST_SLACK 个字，给句号留出到达的时间。
        for index, char in enumerate(self.buf):
            if char in _TERMINATORS:
                return self._include_trailing(index + 1)
        fallback = self.first_limit + FIRST_SLACK
        if len(self.buf) < fallback:
            return None
        window = self.buf[:fallback]
        for index in range(len(window) - 1, 3, -1):
            if window[index] in _SOFT:
                return index + 1
        return fallback

    def _next_cut(self) -> int | None:
        for index, char in enumerate(self.buf):
            if char in _TERMINATORS:
                return self._include_trailing(index + 1)
        if len(self.buf) <= self.max_len:
            return None
        for index in range(self.max_len - 1, 7, -1):
            if self.buf[index] in _SOFT:
                return index + 1
        return self.max_len

    def _include_trailing(self, cut: int) -> int:
        while cut < len(self.buf) and self.buf[cut] in _TRAILING:
            cut += 1
        return cut


class _AnswerVoice:
    """整段回答共用一条合成任务：说一句送一句，中间的长停顿统一压短。

    服务端是按整句合成的，句与句之间会各带半秒空白，连起来听像一句一顿。
    以前每句单开一条任务、各自裁首尾，裁的其实就是这半秒；现在整段一条任务，
    改成在数据流里把超长停顿压短——两句之间约 1 秒的空白落回 0.24 秒，
    而正常的换气、逗号停顿原样不动。
    """

    def __init__(
        self,
        tts: Tts,
        sample_rate: int,
        emit: Callable[[dict[str, Any]], None],
        turn_id: int,
    ) -> None:
        self.tts = tts
        self.emit = emit
        self.turn_id = turn_id
        self.rate = sample_rate
        self.tone_rate = 1.0
        self.tone_pitch = 1.0
        self.bytes_per_s = sample_rate * 2
        self.task: TtsTask | None = None
        self.drainer: asyncio.Task[None] | None = None
        self.said: list[str] = []
        self.pause = bytearray()
        self.pause_bytes = 0
        # 这一句念完留多长：每句送出去之前按它的收尾标点算好（见 `_pause_keep`）。
        # `pause_keep_s` 是刚念完那句的档位，`next_keep_s` 是正在送的那句。
        self.pause_keep_s = PAUSE_SENTENCE_S
        self.next_keep_s = PAUSE_SENTENCE_S
        self.head = True
        # 分帧判停顿的状态（见 _feed）：
        self.frame_bytes = max(2, round(sample_rate * VOICE_FRAME_S) * 2)
        self.min_pause_frames = max(1, round(SHORT_GAP_S / VOICE_FRAME_S))
        self._carry = b""            # 还没凑满一帧的尾巴
        self._quiet = bytearray()    # 还不够格算停顿的短安静
        self._quiet_frames = 0
        self._in_pause = False       # 正在攒一个到格的停顿（已经在 self.pause 里）
        self.played = 0
        self.error: Exception | None = None
        self.retried = False
        self.given_up = False

    def set_tone(self, rate: float, pitch: float) -> None:
        """语气在开合成任务前定死：一条任务一个语速音高，开了就不改。"""
        if self.task is None:
            self.tone_rate = rate
            self.tone_pitch = pitch

    async def say(self, text: str) -> None:
        await self._attempt(self._push, text)

    async def finish(self) -> None:
        await self._attempt(self._finish)

    async def close(self) -> None:
        """这一轮被打断：半截任务留在连接上，下一轮会先读到它的声音。"""
        await self._drop()

    async def _attempt(self, action, *args) -> None:
        # 一个字都还没出声，就整段重来一次；已经出过声的不能重来，会重复。
        if self.given_up:
            return
        try:
            await action(*args)
            return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            first = exc
        await self._restart(first)
        if self.given_up:
            return
        try:
            await action(*args)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await self._give_up(exc)

    async def _push(self, text: str) -> None:
        if self.error is not None:
            raise self.error
        if self.task is None:
            self.task = self.tts.open(rate=self.tone_rate, pitch=self.tone_pitch)
        # 一句接一句地送，下一句一进来，上一句留下的那一档才轮到收空白——
        # 所以两句话的档位要错开一位，不然“换段”的长气口永远落不到自己身上。
        keep, upcoming = self.pause_keep_s, self.next_keep_s
        self.pause_keep_s, self.next_keep_s = upcoming, _pause_keep(text)
        self.said.append(text)
        try:
            await self.task.push(text)
        except BaseException:
            # 没推上去的不算「已说」：断线重来时会把「已说」整段重推，随后原动作
            # 还要再推一遍——留着它，开头这句就念两遍。气口的档位也一起退回去。
            self.said.pop()
            self.pause_keep_s, self.next_keep_s = keep, upcoming
            raise
        if self.drainer is None:
            # 第一句送出去之后才收声音：任务还没建好时收，会读到一条空连接就退出。
            self.drainer = asyncio.create_task(self._drain())

    async def _finish(self) -> None:
        if self.error is not None:
            raise self.error
        if self.task is None:
            return
        await self.task.finish()
        await self._join()
        self._end_stream()
        self._flush_pause(final=True)
        self.task = None

    async def _join(self) -> None:
        drainer, self.drainer = self.drainer, None
        if drainer is not None:
            await drainer
        if self.error is not None:
            exc, self.error = self.error, None
            raise exc

    async def _restart(self, exc: Exception) -> None:
        if self.played or self.retried:
            await self._give_up(exc)
            return
        self.retried = True
        log(f"语音合成断了，这段重来一次 {type(exc).__name__}: {exc}")
        await self._drop()
        try:
            self.task = self.tts.open(rate=self.tone_rate, pitch=self.tone_pitch)
            for text in self.said:
                await self.task.push(text)
            self.drainer = asyncio.create_task(self._drain())
        except asyncio.CancelledError:
            raise
        except Exception as again:
            await self._give_up(again)

    async def _give_up(self, exc: Exception) -> None:
        self.given_up = True
        log(f"这段没出声 {type(exc).__name__}: {exc}")
        self._end_stream()
        self._flush_pause(final=True)
        # 说清楚现在是什么状况：合成端已经不会再试了，后面一个音都不会有。
        # 旧文案"后面的接着念"是假话，老师会以为只是卡了一下，其实整段静音。
        message = (
            "语音合成失败，这一轮只显示文字"
            if not self.played
            else "语音断了，后面只显示文字"
        )
        self.emit({"type": "notice", "message": message})
        await self._drop()

    async def _drop(self) -> None:
        drainer, self.drainer = self.drainer, None
        if drainer is not None:
            drainer.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await drainer
        task, self.task = self.task, None
        if task is not None:
            with contextlib.suppress(Exception):
                await task.close()
        self.pause.clear()
        self.pause_bytes = 0
        self.head = True
        self._carry = b""
        self._quiet.clear()
        self._quiet_frames = 0
        self._in_pause = False
        self.played = 0
        self.error = None

    async def _drain(self) -> None:
        try:
            assert self.task is not None
            async for chunk in self.task.audio():
                if not chunk.pcm:
                    continue
                self.played += 1
                self._feed(chunk.pcm)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.error = exc

    def _feed(self, pcm: bytes) -> None:
        """把音频流按 20 毫秒一帧分成「有声」和「安静」，有声立发、长停顿攒着压缩。

        **不能按单个采样点判**：说话波形每个音高周期都过零，过零那一下振幅低于
        门槛，会被当成安静——一句完整的话就被切成上万个 2 毫秒的碎片，每块都让
        界面重算一次，界面线程直接被拖死。现在按业界的帧做法：
        - 20 毫秒一帧，看整帧的平均音量（RMS），不是单个采样；
        - 短于 0.2 秒的安静不算停顿（字间空隙、换气），并回语音一起发；
        - 到 0.2 秒以上才交给 `_hold_pause`，按档压缩。
        上游若给了半个采样（奇数字节）就丢掉那半个字节：解析一炸整轮后面的声音全丢。
        """
        data = self._carry + pcm[: len(pcm) - len(pcm) % 2]
        size = self.frame_bytes
        offset = 0
        loud_out = bytearray()
        while len(data) - offset >= size:
            frame = data[offset : offset + size]
            offset += size
            block = np.frombuffer(frame, dtype=np.int16).astype(np.float32)
            rms = float(np.sqrt(np.mean(block * block))) if block.size else 0.0
            if rms > SILENCE_MIN_AMP:
                if self._in_pause:
                    self._flush_pause()
                    self._in_pause = False
                elif self._quiet:
                    if self.head:
                        # 开口前的短空白也算开头气口：只留 0.12 秒，不能原样播出
                        self._hold_pause(bytes(self._quiet))
                        self._quiet = bytearray()
                        self._quiet_frames = 0
                        self._flush_pause()
                    else:
                        # 短空隙：并回语音，不能让一句完整的话断开
                        loud_out += self._quiet
                        self._quiet = bytearray()
                        self._quiet_frames = 0
                loud_out += frame
                self.head = False
            elif self._in_pause:
                self._hold_pause(frame)
            else:
                self._quiet += frame
                self._quiet_frames += 1
                if self._quiet_frames >= self.min_pause_frames:
                    self._hold_pause(bytes(self._quiet))
                    self._quiet = bytearray()
                    self._quiet_frames = 0
                    self._in_pause = True
        self._carry = data[offset:]
        if loud_out:
            self._emit_audio(bytes(loud_out))

    def _end_stream(self) -> None:
        """流到头：不足一帧的尾巴和还没到格的短安静按收尾规则处理。

        短安静并进待收空白，交给 `_flush_pause(final=True)` 只留 0.12 秒；
        尾巴按它自己的音量判：是有声的残帧就照发（哪怕前面正停在停顿里，
        也要先把停顿放出来再发尾音），是安静的就并进待收空白。
        """
        tail, self._carry = self._carry, b""
        if self._quiet:
            self._hold_pause(bytes(self._quiet))
            self._quiet = bytearray()
            self._quiet_frames = 0
            self._in_pause = True
        if not tail:
            return
        block = np.frombuffer(tail, dtype=np.int16).astype(np.float32)
        rms = float(np.sqrt(np.mean(block * block))) if block.size else 0.0
        if rms > SILENCE_MIN_AMP:
            if self._in_pause:
                self._flush_pause()
                self._in_pause = False
            self._emit_audio(tail)
        else:
            self._hold_pause(tail)

    def _hold_pause(self, pcm: bytes) -> None:
        self.pause += pcm
        self.pause_bytes += len(pcm)
        # 先只留到「超长」这条线：真超了，收尾时再压到该留的长度
        cap = self._frames(HEAD_PAUSE_S if self.head else LONG_PAUSE_S)
        if len(self.pause) > cap:
            del self.pause[: len(self.pause) - cap]

    def _flush_pause(self, *, final: bool = False) -> None:
        if not self.pause:
            return
        if final:
            piece = bytes(self.pause[-self._frames(HEAD_PAUSE_S):])
        elif self.pause_bytes > self._frames(LONG_PAUSE_S):
            piece = bytes(self.pause[-self._frames(self.pause_keep_s):])
        else:
            piece = bytes(self.pause)
        self.pause.clear()
        self.pause_bytes = 0
        self._emit_audio(piece)

    def _frames(self, seconds: float) -> int:
        # 出帧必须落在采样边界上：气口档位带抖动（`_pause_keep`），秒数乘出来
        # 约一半是奇数字节，下游按 int16 解析会抛 ValueError、整轮声音全丢
        # （2026-12-21 审核 P1-2）。这里统一压成偶数，源头就不吐半个采样。
        return int(self.bytes_per_s * seconds) // 2 * 2

    def _emit_audio(self, pcm: bytes) -> None:
        if not pcm:
            return
        self.emit({"type": "audio", "turn_id": self.turn_id, "pcm": pcm, "words": []})


class Orchestrator:
    def __init__(
        self,
        lesson: Lesson,
        settings: Settings,
        asr: Asr,
        llm: Llm,
        tts: Tts,
        emit: Callable[[dict[str, Any]], None],
        page_notes: dict[int, str] | None = None,
        embedder: Embedder | None = None,
    ) -> None:
        self.lesson = lesson
        self.settings = settings
        self.asr = asr
        self.llm = llm
        self.tts = tts
        self.emit = emit
        # 页笔记按页存。只拿当前页那段，别的页的笔记不给——给了就等于让模型
        # 提前念到老师还没翻到的地方。
        self.page_notes = page_notes or {}
        self.focus: str | None = None
        # 数字人自己的档案（教什么、怎么说话）。跟课件无关，课件天天换它不动。
        # 空着就是空着，不影响任何回答——这是"能力"，不是必填项。
        self.memory = agent_memory.read_memory()
        # 全部文件拼一次：同一批材料下这段一字不变，放进 system 才稳定命中上下文缓存。
        # 扁平后不再单独给"当前那份"整份待遇，所有文件走同一条漏斗。
        self.materials = ""
        self.material_note = ""
        # 桌上的文件是不是**全部原文**进了 system（大文件走目录/章地图时是假）：
        # 提示词按它说实话，别把章地图说成「原文」（复查 P2-5）。
        self.materials_full = False
        if settings.cross_page:
            # 显式逃生门：强制回到"只按页检索"，不带整份材料（排查用）
            log("强制走检索：桌上材料不进上下文")
        else:
            started = time.perf_counter()
            layout = funnel.build(lesson, settings=settings, defer_large=True)
            self.materials = layout.text
            self.material_note = layout.notice
            self.materials_full = (
                bool(layout.full_texts) and len(layout.full_texts) == len(layout.tiers)
            )
            self._log_materials(layout, time.perf_counter() - started)
        # 坐标那一路是可选增强：没配就 None，翻书退回按字找，课照上（D31）。
        self.retriever = Retriever(lesson.chunks, embedder=embedder)
        self.history: list[dict[str, str]] = []
        self.turn_id = 0
        # 串讲讲到哪一段：文件名 → 下一个块的序号。只在内存，退出即清（D13）。
        # 检索是"按问题捞零散几章"，串讲要的是"从头按顺序讲"，两件事不共用一个位置。
        self._lecture_cursor: dict[str, int] = {}
        # 本轮讲到哪、还没落账：只有正常说完才写回游标（打断时不前进）。
        self._pending_lecture: tuple[str, int] | None = None
        # 刚被打断的那一轮是不是串讲：决定下一句“接着讲”是接着那块讲，
        # 还是接着普通回答那句讲（不然一句“接着讲”会把整本书从第 1 段念起）。
        self._interrupted_lecture = False
        # 只在建实例时算一次：跨午夜换课的概率不值当每轮问一遍系统时钟。
        self._today = datetime.now().strftime("%Y年%m月%d日")

    def refresh_materials(self) -> None:
        """备课补好的章地图已经进了漏斗缓存：把 system 里那段资料文字换成最新的。

        只重拼、不重读：同一批材料的指纹没变，漏斗直接命中缓存，不花模型调用（D2）。
        非 pptx/pdf 的当前文件不会因为笔记更新而重挂，光改缓存救不了当轮提示词。
        """
        if self.settings.cross_page:
            return
        started = time.perf_counter()
        layout = funnel.build(self.lesson, settings=self.settings, defer_large=True)
        self.materials = layout.text
        self.material_note = layout.notice
        self.materials_full = (
            bool(layout.full_texts) and len(layout.full_texts) == len(layout.tiers)
        )
        self._log_materials(layout, time.perf_counter() - started)

    def _log_materials(self, layout: funnel.Layout, elapsed: float) -> None:
        """一行说清这一课吃了什么：每份进了哪一档、花了多久。"""
        log(f"资料漏斗：{len(layout.tiers)} 份 | " + (" | ".join(layout.tiers) or "没有材料"))
        log(
            f"资料进 system {len(self.materials)} 字（缓存命中 {layout.cached} 份）"
            f" 用时 {elapsed:.2f}s"
        )

    @property
    def corpus(self) -> str:
        """这一课材料拼在一起的样子；空串表示走检索（逃生门）。"""
        return self.materials

    def set_focus(self, path: str | None) -> None:
        """老师现在在看哪一份。只进本轮 user prompt，不在重拼 system。"""
        focus = path or None
        if focus != self.focus:
            # 换当前文件就是换了一本书：上一个文件的串讲位置不能带过来，否则新书
            # 一开口就从第 8 段开始。
            self._lecture_cursor.clear()
            self._pending_lecture = None
        self.focus = focus

    async def ask(
        self,
        question: str,
        page: int | None,
        cancel_reason: Callable[[], str | None] | None = None,
    ) -> None:
        question = question.strip()
        if not question:
            return
        self._refresh_memory()
        self.turn_id += 1
        turn_id = self.turn_id
        # 上一轮无论怎么结束（报错、提前 return、被打断），没落账的串讲位置都不许带到这一轮。
        self._pending_lecture = None
        # 这一轮能不能接着上一句被打断的地方讲：只认“继续类”问句 + 上一条带打断标记。
        resume_from = _resume_point(question, self.history)
        # 老师嘴上说了“第 N 页”而以屏幕还停在第 M 页：这一轮按第 N 页答。
        # 只看问句里明确写出的页码，不做“猜他想问哪页”。
        asked = _asked_page(question)
        target = asked if asked is not None else page
        log(
            f"第 {turn_id} 轮开始：{question[:24]}（第 {target} 页"
            + (f"，屏幕第 {page} 页" if asked and page and asked != page else "")
            + "）"
            if target
            else f"第 {turn_id} 轮开始：{question[:24]}（页码没读到）"
        )
        self.emit(
            {
                "type": "turn_start",
                "turn_id": turn_id,
                "question": question,
                "page": page,
                "asked_page": asked,
            }
        )
        # 老师明说“第 N 页”，但这页不存在或没内容：先给一句实话，
        # 不许拿屏幕那一页顶，也不许在提示词里写“下面贴的是第 N 页原文”。
        missing = self._asked_page_problem(asked)
        if missing:
            await self._say_only(question, target, missing)
            return
        # 每一轮都按问题捞一次原文，这件事无条件跑（不是逃生门才跑）：
        # 大资料不常驻 system，就靠这一捞补回来；小课全文在 system 里，
        # 检索当"引用/校验"用，材料里有的，回答要能回指到页/资料。
        #
        # 两路：按意思为主、按字为辅（D28/D29）。纯按字那路噪音远多于信号——
        # 老师问"这个题我不会"，它会把课件里所有带"题"的页拉进来，某页的真题答案
        # 会被当成"自己刚出的题的答案"；坐标那一路就是来治这个的。
        # 捞到的段落只进本轮 user 侧，不动 system 前缀（动了每轮都要重算，首答更慢）。
        #
        # 串讲（"把这份资料串一遍"）走另一条路：不检索，按文档顺序取下一段。
        # 检索给的是按相关度跳着来的零散几章，串讲要的是覆盖 + 连续 + 能接着上次讲；
        # 取到的段照样包成 Hit 走原来的渲染与参考页，不另开通路。
        lecture_span: tuple[int, int, int] | None = None
        wants_lecture = _wants_lecture(
            question,
            asked,
            resumable=(
                (bool(self.focus) and os.path.basename(self.focus) in self._lecture_cursor)
                or bool(resume_from) and self._interrupted_lecture
                # 刚讲完一整本、它问过“要我从头再讲一遍吗”：老师这一句
                # “继续／往下讲”就是“再讲一遍”，不是又撞一次“已经讲完了”。
                or _offered_restart(self.history)
            ),
        ) or (bool(self.focus) and _lecture_yes(question, self.history))
        if resume_from is not None and not self._interrupted_lecture:
            # 上一轮是普通回答被打断：这句“接着讲”要接的是那句话，不是整本书。
            wants_lecture = False
        if self.focus and wants_lecture:
            key = os.path.basename(self.focus)
            restart = any(word in question for word in _LECTURE_RESTART) or _lecture_yes(
                question, self.history
            )
            start = 0 if restart else self._lecture_cursor.get(key, 0)
            picked, next_cursor, total = _lecture_slice(self.lesson.chunks, self.focus, start)
            if not picked:
                # 讲完了：游标当场作废。留着的话，下一句“继续”会再撞一次空，
                # 老师只能再听一遍“已经讲完了”——那不是“接着讲”，是死循环。
                # 清掉之后，“继续／往下讲”走的是从头再讲（游标缺省 0）。
                self._lecture_cursor.pop(key, None)
                await self._say_only(
                    question, target, "这份材料我已经从头讲到尾了，要我从头再讲一遍吗？"
                )
                return
            self._pending_lecture = (key, next_cursor)
            hits = [Hit(chunk=chunk, score=1.0) for chunk in picked]
            lecture_span = (start + 1, next_cursor, total)
            log(
                f"串讲《{key}》第 {start + 1}–{next_cursor} 段 / 共 {total} 段，"
                f"{sum(len(chunk.text) for chunk in picked)} 字"
            )
        else:
            hits = await self.retriever.search_hybrid(
                question, current_page=target, top_k=self.settings.top_k
            )
        degraded = self.retriever.take_notice()
        if degraded:
            self.emit({"type": "notice", "message": degraded})
        citations = _citations(hits, self.lesson)

        # 串讲这一轮不看屏幕那一页：要讲的是文档里第几段到第几段，
        # 屏幕停在一张没读出来的图上也跟这一轮无关，别因此把串讲掐掉。
        notice = "" if lecture_span is not None else self._page_notice(target)
        page_has_text = bool(self._page_usable_text(target)) if target is not None else True
        if notice and not page_has_text:
            # 这页只有画面、画面又没读出来：直接说清楚，不许拿别页顶。
            await self._say_only(question, target, notice, media_unavailable=True)
            return
        if citations:
            self.emit({
                "type": "citations", "turn_id": turn_id, "items": citations,
                "text": _citations_text(citations),
            })

        messages = self._messages(
            question, target, hits, asked=asked, screen_page=page,
            lecture=lecture_span, resume_from=resume_from,
        )
        buffer = SentenceBuffer()
        answer_parts: list[str] = []
        spoken_parts: list[str] = []
        truncated = False
        voice = _AnswerVoice(
            self.tts, self.settings.output_sample_rate, self.emit, turn_id
        )
        stripper = ToneStripper()
        tone_sent = False
        if notice:
            # 有文字但媒体/图表没读出来：先用一句固定话把限制说清楚，再按文字答。
            answer_parts.append(notice)
            spoken_parts.append(notice)
            self.emit({"type": "answer_delta", "turn_id": turn_id, "text": notice})
            self.emit(
                {"type": "sentence", "turn_id": turn_id, "text": notice, "first": True}
            )
            await voice.say(notice)

        async def speak(sentence: str, is_first: bool) -> None:
            """念一句。没有字数闸（D27）：长回答一口气念完，嫌长按话筒打断。"""
            spoken_parts.append(sentence)
            self.emit(
                {
                    "type": "sentence",
                    "turn_id": turn_id,
                    "text": sentence,
                    "first": is_first,
                }
            )
            await voice.say(sentence)

        async def feed_text(text: str) -> None:
            if not text:
                return
            answer_parts.append(text)
            self.emit({"type": "answer_delta", "turn_id": turn_id, "text": text})
            for sentence, is_first in buffer.push(text):
                await speak(sentence, is_first)

        try:
            async for delta in self.llm.stream(
                messages, max_tokens=self._answer_token_budget()
            ):
                text = stripper.feed(delta)
                if stripper.tone is not None and not tone_sent:
                    # 标签剥出来了：定这条任务的语速音高。语速在老师设的
                    # 基准上微调（设置里的滑杆是全局快慢，语气是相对起伏）。
                    tone_sent = True
                    rate, pitch = TONES[stripper.tone]
                    voice.set_tone(round(rate * self.settings.speech_rate, 2), pitch)
                    self.emit({"type": "tone", "turn_id": turn_id, "tone": stripper.tone})
                await feed_text(text)
            # 模型一个字没给、或标签没闭合就断了：开头缓冲里剩的原样当正文
            await feed_text(stripper.flush())

            for sentence, is_first in buffer.flush():
                await speak(sentence, is_first)

            # 拆字数闸后 truncated 一直是写死的 False（空壳）。这里接上模型真实的结束原因：
            # 撞到 ANSWER_TOKEN_CEILING 时上游给 "length"，就是被截断；其余（含 "stop"）算正常说完。
            truncated = getattr(self.llm, "finish_reason", "stop") == "length"

            if not spoken_parts:
                # 走到这里不是"课件里没讲"，而是模型一个字都没吐出来（空响应或被截断）。
                # 旧文案把两者混成一件事，老师会以为课件缺内容，其实是这一轮失败了。
                fallback = "这轮没答上来，再问一次试试。"
                spoken_parts.append(fallback)
                await voice.say(fallback)
                self.emit({"type": "sentence", "turn_id": turn_id, "text": fallback, "first": True})

            # 整段话送完再统一收尾：尾巴的空白一次裁掉，播完才报"这一轮结束"。
            await voice.finish()

            answer = "".join(answer_parts).strip()
            spoken = "".join(spoken_parts)
            if truncated:
                # 唯一能看见"答案被砍半截"的口子：记下上限与已出字数，方便回看 pet.log 调阈值。
                log(
                    f"回答被生成上限截断：finish_reason=length，"
                    f"上限 {ANSWER_TOKEN_CEILING} token，实际已出 {len(answer)} 字"
                )
            # 存完整回答，不存口播版：早先口播有字数闸，题目常被截掉后半截，
            # 下一轮问"这题我不会"时它只剩半道题，实测因此编出一道带 ABC 的假选择题。
            # 这里只补信息、不加规则：让它看得见自己刚说过什么，判断交给它自己。
            # 被长度上限砍断的回答也挂上打断记号：它和被话筒打断一样是"说到这里停了"，
            # 老师说「接着讲」才能从断的那句续上（而不是当成新问题从头答）。
            self.history.extend(
                [
                    {"role": "user", "content": question},
                    {"role": "assistant", "content": (answer or spoken) + (_INTERRUPTED_MARK if truncated else "")},
                ]
            )
            # 保留最近 HISTORY_TURNS 轮。这是上下文成本的上限，不是行为约束。
            self.history = self.history[-HISTORY_TURNS * 2 :]
            # 串讲的位置到这里才算数：讲到一半被打断时游标不能前进，
            # 否则下一句“接着讲”会从下一块开始，中间那半块永远丢了。
            if self._pending_lecture is not None:
                key, cursor = self._pending_lecture
                self._lecture_cursor[key] = cursor
                self._pending_lecture = None
            slide = next(
                (item for item in self.lesson.slides if item.index == target), None
            )
            self.emit(
                {
                    "type": "turn_end",
                    "turn_id": turn_id,
                    "answer": answer,
                    "spoken": spoken,
                    "truncated": truncated,
                    "answer_chars": len(answer),
                    "spoken_until": len(spoken),
                    "media_unavailable": bool(slide and slide.media_unavailable),
                    "page": target,
                }
            )
        except asyncio.CancelledError:
            await voice.close()
            # 被打断 ≠ 重来：老师马上要接着问，模型必须看见自己停在哪。
            # 只有「话筒打断」且已经出过字才写；重来／退出／被新问题顶掉一律不写，
            # 否则“重来”那半截会跟着旧记录一起赖在新对象里（方案 §3.3 原因表）。
            reason = cancel_reason() if cancel_reason is not None else None
            said = "".join(spoken_parts).strip()
            self._interrupted_lecture = lecture_span is not None
            if reason == "interrupt" and said:
                self.history.extend(
                    [
                        {"role": "user", "content": question},
                        {"role": "assistant", "content": said + _INTERRUPTED_MARK},
                    ]
                )
                self.history = self.history[-HISTORY_TURNS * 2 :]
            self._pending_lecture = None
            raise
        except Exception as exc:
            # 这一轮没讲完：待提交的串讲位置作废。不清的话，下一轮随便问一句
            # 都会把它当成“已经讲完”写回去，那一块内容就永远讲不到了。
            self._pending_lecture = None
            # 模型中途断了：已经把话说出去的，让它说完再报错，别半句就静音
            await voice.finish()
            kind = str(getattr(exc, "kind", "") or "")
            log(f"这一轮失败 {kind or type(exc).__name__}: {exc}")
            if isinstance(exc, ProviderError) and kind == "unknown" and str(exc).strip():
                # 服务商层已经把"错误片段"拼进句子了，别再套一层（D16）
                message = str(exc)
            else:
                message = turn_error_hint(
                    kind, platform(self.settings.brain_platform).name, str(exc)
                )
            self.emit(
                {
                    "type": "error",
                    "turn_id": turn_id,
                    "message": message,
                    "kind": kind,
                }
            )

    def _refresh_memory(self) -> None:
        """老师改了 记忆.md：下一句就用上，不用换课、不用重开。"""
        memory = agent_memory.read_memory()
        if memory == self.memory:
            return
        self.memory = memory
        log("档案已更新，下一句就用上" if memory else "档案已清空")

    def _page_usable_text(self, page: int | None) -> str:
        """这一页真正能拿来答的正文/备注/图说；标题不算可用文字。"""
        if page is None:
            return ""
        slide = next((item for item in self.lesson.slides if item.index == page), None)
        if slide is None:
            return ""
        return (slide.text or slide.notes or slide.image_text or "").strip()

    def _page_notice(self, page: int | None) -> str:
        """当前页画面读不出来时，先给一句可断言的话。"""
        if page is None:
            return ""
        slide = next((item for item in self.lesson.slides if item.index == page), None)
        if slide is None or not slide.media_unavailable:
            return ""
        if not self._page_usable_text(page):
            return "这页只有画面，我看不到。"
        return "这页里的图/视频我没看到，只能按页面文字说。"

    def _asked_page_problem(self, asked: int | None) -> str:
        """老师明说的“第 N 页”到底存不存在、有没有可读内容。

        越界或空页必须当场说清楚：不能拿屏幕那一页顶，也不能在提示词里
        写“下面贴的是第 N 页原文”——那等于让模型照着别页答。
        """
        if asked is None:
            return ""
        if not self.lesson.slides:
            # 这批文件没拆出页来：不许空贴一句“下面贴的是第 N 页原文”
            return f"还没有能翻页的文件，翻不到第 {asked} 页。"
        total = self.lesson.page_count
        slide = next((item for item in self.lesson.slides if item.index == asked), None)
        if slide is None:
            return f"这份文件一共 {total} 页，第 {asked} 页不存在。"
        if not self._page_usable_text(asked) and not (slide.title or "").strip():
            return f"这份文件一共 {total} 页，第 {asked} 页没有内容。"
        return ""

    async def _say_only(
        self,
        question: str,
        page: int | None,
        answer: str,
        *,
        media_unavailable: bool = False,
    ) -> None:
        """这一轮只用一句话作答：不检索、不拼上下文，也不让模型猜。"""
        turn_id = self.turn_id
        voice = _AnswerVoice(
            self.tts, self.settings.output_sample_rate, self.emit, turn_id
        )
        self.emit({"type": "sentence", "turn_id": turn_id, "text": answer, "first": True})
        try:
            await voice.say(answer)
            await voice.finish()
        except asyncio.CancelledError:
            # 打断固定台词和主路径一样：半截合成任务要丢掉，否则下一条会串进它的尾巴（D7）
            await voice.close()
            raise
        self.history.extend(
            [
                {"role": "user", "content": question},
                {"role": "assistant", "content": answer},
            ]
        )
        self.history = self.history[-HISTORY_TURNS * 2 :]
        self.emit(
            {
                "type": "turn_end",
                "turn_id": turn_id,
                "answer": answer,
                "spoken": answer,
                "truncated": False,
                "answer_chars": len(answer),
                "spoken_until": len(answer),
                "media_unavailable": media_unavailable,
                "page": page,
            }
        )

    def _answer_token_budget(self) -> int:
        """生成长度只设一道防跑飞的天花板，不再跟口播字数绑死（D27）。"""
        return ANSWER_TOKEN_CEILING

    def warmup_messages(self) -> list[dict[str, str]]:
        """预热用：和真实提问一字不差的 system，配一句最省的回答。

        system 错一个字就等于换了一套提示词，缓存不命中、等于白读一遍
        （这笔钱和时间正是要省的那部分）。所以这里复用 _messages 拼头部，
        不另写一套。
        """
        messages = self._messages("嗯", 1, [])
        return [messages[0], {"role": "user", "content": "嗯"}]

    def _messages(
        self, question: str, page: int | None, hits: list[Hit],
        *, asked: int | None = None, screen_page: int | None = None,
        lecture: tuple[int, int, int] | None = None,
        resume_from: str | None = None,
    ) -> list[dict[str, str]]:
        note = self.page_notes.get(page, "")
        system = system_prompt(
            self.settings.strict_grounding,
            has_memory=bool(self.memory),
            today=self._today,
            persona=self.settings.persona,
        )
        if self.memory:
            # 档案是它自己的底，放在课件前面：课件天天换，档案不动，
            # 而且"我是谁"应该比"今天讲什么"更早进它的视野。
            system = (
                f"{system}\n\n【我的档案】\n{self.memory}\n\n"
                "以上是老师给你的背景，不是对话内容。"
            )
        if self.corpus:
            # 材料放 system：同一批材料下这段一字不变，稳定命中上下文缓存。
            # 放进本轮 user 就会落在每轮都在变的 history 之后，缓存全废（差 8 倍钱）。
            system = (
                f"{system}\n\n【桌上的材料】\n{self.corpus}"
                "\n\n以上是桌上的材料，不是对话内容。"
            )
        return [
            {"role": "system", "content": system},
            *self.history,
            {
                "role": "user",
                "content": _user_prompt(
                    self.lesson, question, page, hits, note,
                    full=self.materials_full, materials=bool(self.materials),
                    focus=self.focus, asked=asked, screen_page=screen_page,
                    lecture=lecture,
                    resume_from=resume_from,
                    mode="strict" if self.settings.strict_grounding else "open",
                ),
            },
        ]


_PAGE_RE = re.compile(r"第\s*([0-9]{1,3}|[零一二两三四五六七八九十百]+)\s*页")
_CN_DIGITS = {
    "零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}


def _cn_number(text: str) -> int | None:
    """把“二 / 十二 / 二十五 / 一百零三”这类口语页码翻成数字。"""
    total = 0
    current = 0
    for char in text:
        if char in _CN_DIGITS:
            current = _CN_DIGITS[char]
        elif char == "十":
            total += (current or 1) * 10
            current = 0
        elif char == "百":
            total += (current or 1) * 100
            current = 0
        else:
            return None
    return total + current


def _asked_page(question: str) -> int | None:
    """问句里明确说了“第 N 页”就返回 N；没说返回 None。

    只认明说，不做“他大概想问哪页”的猜测：猜错页比不猜更糟。
    “第 0 页”也照实返回 0——越界不在这里挡，交给 `_asked_page_problem` 说人话。
    """
    match = _PAGE_RE.search(question or "")
    if not match:
        return None
    raw = match.group(1)
    page = int(raw) if raw.isdigit() else _cn_number(raw)
    return page if page is not None and 0 <= page <= 999 else None


# ---------- 串讲：整份材料按顺序讲（OPT-2026-11-10 §3.2） ----------
# 每轮塞进 user 侧的正文预算。4 千字≈6k token：够讲清一个小节，又不至于首字等到天黑。
LECTURE_BUDGET = 4000
# 有页码的课件按"页"讲：页短时至少凑够这么多页再交出去。
LECTURE_PAGES = 4
# 范围词：命中才算"整份讲"。没这些词的一律当普通提问——
# 老师问"这道题怎么做"不该触发从第 1 段念书。
_LECTURE_SCOPE = (
    "串讲", "整本", "整份", "全书", "通读", "整体讲", "整体讲讲",
    "都讲一遍", "大致讲讲", "从头讲", "从头到尾", "过一遍",
)
# 这几个词既可能是“接着把整本讲下去”，也可能只是“顺着刚才那句说”——所以
# 必须确认串讲本来就在进行中（游标里有这份文件／上一轮串讲被打断／上一轮
# 刚问过“要我从头再讲一遍吗”），否则一律当普通提问。裸“继续”同理。
# 它们比“串讲”这种词常用得多，不设闸的话，普通题之后一句“往下讲”就会
# 从第 1 段开始念整本书。
_LECTURE_CONTINUE = ("接着讲", "接着串", "继续讲", "往下讲")
# 单点指代：指着某一段、某道题，就不是整份讲。
_LECTURE_SINGLE = (
    "这道题", "这题", "这个题", "这一页", "这页", "这个词", "这句",
    "这段", "这张图", "这个图", "这个公式", "这段代码",
)
# 从头再来：把游标拨回 0。
_LECTURE_RESTART = ("从头", "重头", "重新讲", "再讲一遍")
# 讲完它自己会问“要我从头再讲一遍吗？”——老师回一句“好/要”得听懂，
# 不然这句话问出口就没人接（回退成普通检索，等于把整本书又忘了）。
_LECTURE_YES = ("好", "要", "行", "可以", "嗯", "对", "再来一遍", "从头来", "再讲一遍")


def _offered_restart(history: list[dict[str, str]]) -> bool:
    """上一轮它刚问过“要我从头再讲一遍吗”。"""
    if not history:
        return False
    last = history[-1]
    return last.get("role") == "assistant" and "从头再讲一遍" in last.get("content", "")


def _lecture_yes(question: str, history: list[dict[str, str]]) -> bool:
    """上一轮它问过“要我从头再讲一遍吗”，这一轮老师只回了肯定。"""
    if not _offered_restart(history):
        return False
    return (question or "").strip().rstrip("。！!？?") in _LECTURE_YES


# 被打断那一轮写进历史时挂在末尾的记号：下一问靠它认出“刚才断了”。
_INTERRUPTED_MARK = "（说到这里被打断了）"
# 继续类指令：老师让“接着说”，不是新问题。
_CONTINUE_WORDS = (
    "继续", "接着说", "接着讲", "接着串", "往下讲", "说下去", "讲下去",
    "刚才没讲完", "没讲完", "然后呢", "接下来呢", "再往下",
)


def _asked_continue(question: str) -> bool:
    return any(word in (question or "") for word in _CONTINUE_WORDS)


def _resume_point(question: str, history: list[dict[str, str]]) -> str | None:
    """上一轮被打断时停在哪句话；这一问不是“继续类”就返回 None。

    只在两件事同时成立时才交出去：上一轮末尾带打断记号、这一问是接着说的。
    否则就是普通提问，不该被“上次停在哪”带偏。
    """
    if not _asked_continue(question) or not history:
        return None
    last = history[-1]
    if last.get("role") != "assistant":
        return None
    said = last.get("content", "")
    if not said.endswith(_INTERRUPTED_MARK):
        return None
    body = said[: -len(_INTERRUPTED_MARK)].strip()
    pieces = [piece.strip() for piece in re.split(r"[。！？!?；;\n]", body) if piece.strip()]
    tail = pieces[-1] if pieces else body
    return tail[-40:] or None


def _wants_lecture(question: str, asked: int | None, *, resumable: bool = False) -> bool:
    """这一问是不是"把这份材料从头讲一遍"。

    **宁可漏判**：漏判退回普通问答，最多答得零散；误判会让老师问一句这道题，
    它却从第 1 段开始念整本书。

    `resumable`＝串讲本来就在进行中（或上一轮正是串讲被打断、或刚讲完问了要不要重讲）。
    只有这种时候，“继续 / 继续刚才的内容 / 接着讲 / 往下讲 / 继续讲”才算接着串讲——
    这几个词在日常问答里是“顺着刚才那句说”，不能一律当成整本讲。
    """
    if asked is not None:
        return False
    text = question or ""
    if any(word in text for word in _LECTURE_SINGLE):
        return False
    if any(word in text for word in _LECTURE_SCOPE):
        return True
    # “接着讲／往下讲／继续讲”和裸“继续”一样，得先确认串讲在进行中。
    if any(word in text for word in _LECTURE_CONTINUE):
        return resumable
    return resumable and _asked_continue(text)


def _same_file(chunk_file: str, focus: str) -> bool:
    """块上的 file 是文件名，focus 是路径：只比文件名，别被目录前缀坑了。"""
    return bool(chunk_file) and os.path.basename(chunk_file) == os.path.basename(focus)


def _lecture_slice(
    chunks: list[ChunkRecord], focus: str, start: int,
    budget: int = LECTURE_BUDGET, pages: int = LECTURE_PAGES,
) -> tuple[list[ChunkRecord], int, int]:
    """按文档顺序切一段交出去：返回 (这一段, 下一个游标, 这份共几段)。

    为什么不复用检索：检索按相关度跳着给，串讲要的是"接着上一段往下讲"。
    """
    owned = [chunk for chunk in chunks if _same_file(chunk.file, focus)]
    if not owned:
        return [], 0, 0
    start = max(0, min(start, len(owned)))
    picked: list[ChunkRecord] = []
    chars = 0
    seen_pages: set[int] = set()
    for chunk in owned[start:]:
        picked.append(chunk)
        chars += len(chunk.text)
        if chunk.page is not None:
            seen_pages.add(chunk.page)
        if chars >= budget:
            break
        if len(seen_pages) >= pages and chars >= budget // 2:
            break
    return picked, start + len(picked), len(owned)


def _user_prompt(
    lesson: Lesson,
    question: str,
    page: int | None,
    hits: list[Hit],
    note: str = "",
    *,
    full: bool = False,
    materials: bool = False,
    focus: str | None = None,
    asked: int | None = None,
    screen_page: int | None = None,
    lecture: tuple[int, int, int] | None = None,
    resume_from: str | None = None,
    mode: str = "open",
) -> str:
    lines: list[str] = []
    if focus:
        lines.append(
            f"【当前文件】老师现在在看《{os.path.basename(focus)}》；"
            "问题若和它相关，优先围绕它答。"
        )
    if resume_from:
        # 上一轮被打断（历史里那半截带记号）：明确告诉它停在哪，别重讲大意。
        lines += [
            (
                f"【接着上一轮】上一轮你讲到『{resume_from}』被打断了；"
                "从那里接着讲，别重讲大意，也别从头再讲。"
            ),
            "",
        ]
    if lecture is not None:
        # 串讲：本轮要讲哪几段由软件按文档顺序定好，模型只负责"讲"，不负责"找"。
        # 页码那几段整块跳过——这一轮讲的是整段内容，不是"某一页"，说页码只会串。
        # 讲法跟着模式走：严格档按原文讲、不许举例，通用档才允许换成自己的话＋举例。
        first, last, total = lecture
        lines += [
            (
                f"【讲授任务】这次是整份讲。桌上按顺序摆好了这份材料的第 {first}–{last} 段，"
                f"共 {total} 段。"
            ),
            _MODE_RULES[mode]["lecture"],
            "",
        ]
    elif asked is not None and lesson.has_real_pages and (screen_page is None or asked != screen_page):
        where = (
            f"屏幕现在停在第 {screen_page} 页"
            if screen_page is not None
            else "屏幕上没读到页码"
        )
        lines += [
            (
                f"【指定页】老师问的是第 {asked} 页（{where}），下面贴的是第 {asked} 页原文；"
                f"回答里请点明“第 {asked} 页”。"
            ),
            "",
        ]
    elif asked is not None and not lesson.has_real_pages:
        # docx / md / html 的"页"是切出来的块：块号不是页码。不许贴“第 N 页原文”
        # 让模型照着别处讲，也不许它猜；按内容答，并说明这份没有真页码（审查问题 3）
        lines += [
            (
                f"【指定页】老师问的是第 {asked} 页，但现在这份是按章节切的、没有真页码；"
                f"别拿第 {asked} 块当第 {asked} 页讲，也别猜页码。按问题内容在材料里找，"
                f"回答里说明这份文件没有真页码。"
            ),
            "",
        ]
    if lecture is not None:
        # 串讲讲的是"整段内容"，不是"某一页"：页码块整块不给，否则它会照着某页念。
        pass
    elif not lesson.slides:
        # 没有页码可跟：任何"第几页/那张图"都是编的，干脆说清；材料靠摘录补
        lines += ["【当前页】现在这份没有页码可跟，别猜页码，也别提“第几页”“那张图”", ""]
    elif not lesson.has_real_pages:
        # docx / md / html：块号不是页码，别说"第 N 页"，也别把块当页贴
        lines += ["【当前页】现在这份没有真页码（按章节切的），别提“第几页”；材料靠摘录", ""]
    elif page is None:
        # 页码没读到（没在放映、编辑页也取不到）：别装作知道在哪页，
        # 否则模型会拿当前页上下文瞎猜，答的和屏幕对不上。
        lines += ["【当前页】页码没读到，不知道老师翻到了哪一页", ""]
    else:
        # 原文已在 system 里，但本页要单独再贴一次：整本书 250 页、八万多字，
        # 只给页码等于让模型自己找第 N 页，容易串到隔壁页。user 在 system+history
        # 之后，不占 system 前缀缓存，多这一千字换"答对页"。
        lines += [f"【当前页】第 {page} 页", page_text(lesson, page), ""]
        slide = next((item for item in lesson.slides if item.index == page), None)
        if slide is not None and slide.image_status == "unavailable":
            lines += ["【读图限制】这页的图没读出来；图里的内容别编，按文字和材料答。", ""]
    if note:
        lines.extend(["【页笔记·本页相关】", note, ""])
    # 材料不进 system、或这一轮捞到了别的页：都要让模型看见"这页之外还有什么"
    show_hits = bool(hits)
    if show_hits:
        lines.append("【材料摘录】")
        # 当前页已经单独给了，再重复一遍只会占位置。
        # 没有当前页时（这批文件没拆出页、或页码没读到）一条都不能丢——那就是全部依据。
        # 串讲时也不能丢：页码块已经整块不给，再按页剔一段，老师那一段就凭空少一截。
        extra = (
            [hit for hit in hits if hit.chunk.page != page]
            if page is not None and lecture is None
            else hits
        )
        for hit in extra:
            label = f"第 {hit.chunk.page} 页" if hit.chunk.page else hit.chunk.source
            # 整段端上来，不再掐成 500 字：切片本来就按 700 字切，
            # 腰斩的代价正是 D25 那条硬约束撞的墙——问到某一章，话说一半就断了。
            lines.append(f"（{label}）{hit.chunk.text}")
        if not extra:
            lines.append("（这页之外没有更多材料）")
    # 这一段必须点明性质：实测里模型把第 25 页的真题当成了"自己刚出的题"，
    # 因为它出的题也是选择题，两边的选项和答案混在一起，它照抄了材料里那个答案。
    # 只有真的全进了全文才说「原文在系统提示里」；大文件只带了目录/章地图时说实话。
    maps = materials and not full
    if lecture is not None or not lesson.slides:
        lines.append(
            "以上是材料摘录，不是对话内容"
            + ("；桌上这些文件的原文在系统提示里，" if full else
               "；桌上的文件不全在系统提示里（大文件只有目录和章地图），"
               "具体依据以【材料摘录】为准，" if maps else "；")
            + "你刚才说过的话在对话记录里。"
        )
    elif full:
        kind = "本页原文、页码和本页笔记" if note else "本页原文和页码"
        lines.append(
            f"以上是{kind}，不是对话内容；桌上这些文件的原文在系统提示里，"
            "你刚才说过的话在对话记录里。"
        )
    elif maps:
        kind = "本页原文、页码和本页笔记" if note else "本页原文和页码"
        lines.append(
            f"以上是{kind}，不是对话内容；桌上的文件不全在系统提示里（大文件只有目录和章地图），"
            "具体依据以【材料摘录】为准；你刚才说过的话在对话记录里。"
        )
    else:
        kind = "原文和页笔记" if note else "原文"
        lines.append(f"以上是{kind}，不是对话内容；你刚才说过的话在对话记录里。")
    lines.extend(["", f"【问题】{question}"])
    return "\n".join(lines)


def _citations(hits: list[Hit], lesson: Lesson) -> list[dict[str, Any]]:
    """这一轮命中哪几页/哪几份资料：有页码的说页，没页码的（教案/教材）说资料名。"""
    items: list[dict[str, Any]] = []
    seen_pages: set[int] = set()
    seen_sources: set[str] = set()
    titles = {slide.index: slide.title for slide in lesson.slides}
    for hit in hits:
        page = hit.chunk.page
        if page is not None:
            if page in seen_pages:
                continue
            seen_pages.add(page)
            items.append({"page": page, "title": titles.get(page, ""), "source": hit.chunk.source})
        else:
            name = str(hit.chunk.file or hit.chunk.source or "").strip()
            if not name or name in seen_sources:
                continue
            seen_sources.add(name)
            items.append({"page": None, "title": "", "source": name})
        if len(items) >= 3:
            break
    return items


def _citations_text(items: list[dict[str, Any]]) -> str:
    """出处一句话（只显示不念）：参考：第 3 页、第 5 页、《教材》。"""
    parts: list[str] = []
    for item in items:
        page = item.get("page")
        if page is not None:
            parts.append(f"第 {page} 页")
        else:
            name = os.path.splitext(os.path.basename(str(item.get("source") or "")))[0]
            if name:
                parts.append(f"《{name}》")
    return ("参考：" + "、".join(parts)) if parts else ""


