"""两家可切换最小闭环的现场取证：真实调用，不写 data/、不出网以外的事。

跑法：`.venv\\Scripts\\python.exe tools\\accept_two.py`
它做三件事：阿里云答一遍 → 同一进程里切到方舟再答一遍 → 再切回阿里云答一遍。
Key 只从 `data/settings.json` 的 `provider_keys` 里读，不打印明文。
"""

from __future__ import annotations

import asyncio
import sys
import time
from dataclasses import replace
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from digital_human.config import build_settings
from digital_human.models import LLM, default_model, platform, resolve_model
from digital_human.providers import build_providers

QUESTION = "用一句话解释什么是极限"


async def _ask(llm, question: str) -> tuple[float, float, str]:
    """返回（首字耗时, 总耗时, 回答）。"""
    start = time.perf_counter()
    first = 0.0
    text = ""
    async for chunk in llm.stream([{"role": "user", "content": question}], max_tokens=200):
        if not first:
            first = time.perf_counter() - start
        text += chunk
    return first, time.perf_counter() - start, text.strip()


def _status(base_url: str, key: str) -> str:
    try:
        with httpx.Client(timeout=20) as client:
            response = client.get(
                f"{base_url.rstrip('/')}/models", headers={"Authorization": f"Bearer {key}"}
            )
        return f"HTTP {response.status_code}"
    except (httpx.HTTPError, OSError) as exc:  # 取证脚本：连不上也要如实打出来
        return f"{type(exc).__name__}: {exc}"


def _resolved_model(settings) -> str:
    """按工厂同一条规则算出"实际会用的型号"，只用于打印。"""
    choice = resolve_model(LLM, settings.model, platform_id=settings.brain_platform)
    if choice.platform_id != settings.brain_platform:
        choice = resolve_model(
            LLM, default_model(LLM, settings.brain_platform), platform_id=settings.brain_platform
        )
    return choice.model


def run_one(settings) -> tuple[bool, str]:
    info = platform(settings.brain_platform)
    key = settings.key_for(settings.brain_platform)
    if not key:
        return False, f"{info.name}：没有 Key，跳过（缺密钥的平台会被工厂当场拦住）"
    model = _resolved_model(settings)
    status = _status(info.base_url, key)
    try:
        _asr, llm, _tts = build_providers(settings)
        first, cost, text = asyncio.run(_ask(llm, QUESTION))
    except Exception as exc:  # noqa: BLE001 - 取证脚本要把任何失败原样打出来
        return False, f"{info.name}/{model}：{status}，失败 {type(exc).__name__}: {exc}"
    head = text[:30].replace("\n", " ")
    return True, f"{info.name}/{model}：{status}，首字 {first:.2f}s，总 {cost:.2f}s，答「{head}」"


def main() -> int:
    base = build_settings()
    print(f"配置里的脑子平台 = {base.brain_platform}")
    ok_all = True

    for platform_id in ("dashscope", "ark", "dashscope"):
        settings = replace(
            base, brain_platform=platform_id, api_key=base.key_for(platform_id)
        )
        ok, line = run_one(settings)
        print(("PASS " if ok else "FAIL ") + line)
        ok_all = ok_all and ok

    print(f"同一个进程内完成切来切去（pid={__import__('os').getpid()}，没重启、没重新加载配置）")
    return 0 if ok_all else 1


if __name__ == "__main__":
    raise SystemExit(main())
