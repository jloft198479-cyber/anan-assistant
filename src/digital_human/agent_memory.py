"""数字人自己的档案：记忆.md。

不是写死的字段，是**文件**——老师想让它记住什么，就往 md 里加一行，
下次开口就生效，不用改代码、不用重启设置。这是"能力"，不是"表单"。

这里只有档案，没有账本。聊过的话只活在内存里这一轮（`orchestrator.history`）：
退出即清，清单一空也跟着作废，不把上一批文件的事带进下一批
（口径 D13 / D20 / D21，见 `docs/产品梳理-决策台账-2026-11-05.md`）。
"""

from __future__ import annotations

from pathlib import Path

from .config import data_dir

MEMORY_FILE = "记忆.md"

# 第一次打开给个骨架，不是必填项——空着也能用
# 最简骨架，整份都是括号占位——老师一个字没写就等于没档案，
# 不能因为模板自带例句就说"他配了档案"，那是替老师做主。
MEMORY_TEMPLATE = """# 我是谁

（比如：语文老师，教七年级）

# 我怎么说话

（比如：亲切、简短、不端着）

# 其他

（任何你希望它一直记住的事，一行一条，随时往下加）
"""

MEMORY_LIMIT = 4000      # 档案进上下文的字数上限，超了截断并说一句


def agent_dir() -> Path:
    folder = data_dir() / "agent"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def ensure_files() -> Path:
    """第一次运行时把模板落下去，老师打开文件夹就能改。"""
    folder = agent_dir()
    memory = folder / MEMORY_FILE
    if not memory.exists():
        memory.write_text(MEMORY_TEMPLATE, encoding="utf-8")
    return folder


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def _clean_memory(text: str) -> str:
    """去掉只有括号占位的空骨架；只剩标题的也算没写。"""
    text = text.strip()
    if not text:
        return ""
    kept = [
        line for line in text.splitlines()
        if line.strip() and not (line.strip().startswith("（") and line.strip().endswith("）"))
    ]
    if not any(not line.lstrip().startswith("#") for line in kept):
        return ""
    return "\n".join(kept).strip()


def read_memory(limit: int = MEMORY_LIMIT) -> str:
    """老师手写的通用档案。没写就是空串，提示词一个字不动。"""
    return _clean_memory(_read_text(agent_dir() / MEMORY_FILE))[:limit]
