"""聊天框命令：哪句话算命令、哪句话只是提问。

**只认整句。** "我们重来一遍这道题"必须当问题去问模型——识别结果只要沾一个
字就当命令，一节课能被坑好几次。判错也不会出事：每条命令都对应老师本来就
会做的动作，最多白清一次。

打字必须带 `/`（输入框里会提示，斜杠就是"我在下命令"）；语音可以不带——
老师嘴上打不出斜杠。但会清东西、关程序的那两条只收打字（见 `parse`）。

这里是纯字符串逻辑：不碰界面、不碰文件，单测里直接问。
"""

from __future__ import annotations

NAMES = {
    "重来": "forget",
    "退出": "quit",
}

# 界面上宣传哪几条。`退出` 故意不列：课堂上误识别一次就把助教关了，代价太大。
PUBLIC = ("重来",)

UNKNOWN = "__unknown__"          # 打了斜杠但不认识：回一句，别丢给模型瞎编
TYPED_ONLY = "__typed_only__"    # 语音说了只收打字的那条

_TAIL_PUNCT = "。．.！!？?，,、；;：: 　"
_TAIL_SOFT = "吧啊呀呢哈嘛哦噢"


def parse(text: str, *, typed: bool) -> str | None:
    """命令返回内部名，不是命令返回 None（照常交给模型）。

    `typed=True` 是打字那条路（`voice.ask_text`），`False` 是语音识别出来的
    （`voice._answer`）。两条路共用这一个判定，别各写一套。
    """
    raw = (text or "").strip()
    if not raw:
        return None
    if raw[0] in "/／":
        return NAMES.get(_clean(raw[1:]), UNKNOWN)
    if typed:
        return None                  # 打字不带斜杠：当普通提问
    name = _clean(raw)
    if not name:
        return None
    command = NAMES.get(name)
    if command in ("forget", "quit"):
        # 这两条会把当前这份忘掉、或直接把助教关掉；语音误识别一次代价太大，
        # 只收打字。老师顺口说一句"重来吧"不能被听成"把课件忘干净"。
        return TYPED_ONLY
    return command


def hint() -> str:
    """不认识的那句提示。命令名只有上表一处，这里现拼，别另写一份。"""
    return "没这个命令。能用的：" + "、".join(f"/{name}" for name in PUBLIC)


def match(body: str) -> list[str]:
    """边打边过滤的候选：`body` 是斜杠后面那半句。

    只列界面上宣传的几条（`PUBLIC`），按前缀匹配；空串就是全部列出。
    命令名还是只有 `NAMES` 一处，这里不另写全表。
    """
    plain = _clean(body)
    return [name for name in PUBLIC if name.startswith(plain)]


def _clean(body: str) -> str:
    """去掉句尾的标点和语气词："重来吧。" → "重来"。

    标点和语气词会交替出现（"重来吧？"），所以要剥到不再变化为止。
    """
    text = body.strip()
    for _ in range(3):
        before = text
        text = text.rstrip(_TAIL_PUNCT).rstrip(_TAIL_SOFT)
        if text == before:
            break
    return text
