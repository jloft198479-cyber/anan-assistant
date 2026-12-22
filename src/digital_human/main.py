"""程序入口：桌宠模式（--pet）是唯一产品入口。

旧版「课堂网页窗」（pywebview + web/index.html）已于 2026-12-21 清理下线；
web/ 目录只保留桌宠共用的内置形象素材（web/assets/characters）。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from .config import build_settings, load_api_key

APP_TITLE = "anan助教"


def resource_dir() -> Path:
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        return Path(bundle)
    return Path(__file__).resolve().parents[2]


def web_dir() -> Path:
    """静态资源根：现在只剩 web/assets/characters（桌宠内置形象包）。"""
    return resource_dir() / "web"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="digital-human", description=APP_TITLE)
    parser.add_argument("--lesson", type=Path, default=None, help="（已下线，保留参数兼容旧脚本）")
    parser.add_argument("--windowed", action="store_true", help="窗口模式，便于开发调试")
    parser.add_argument(
        "--pet",
        action="store_true",
        help="桌宠模式：只显示可拖动的数字人，课件由 PowerPoint/WPS 自己放映",
    )
    parser.add_argument("--setup-key", action="store_true", help="重新填写 API Key")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="严格模式：只讲课件里有的，不许自由发挥（公开课、评比课时用）",
    )
    parser.add_argument(
        "--cross-page",
        action="store_true",
        help="强制走检索：不用整份课件，只把词面相关的页塞给模型（排查用）",
    )
    parser.add_argument("--model", default=None, help="对话模型（默认取设置里的）")
    parser.add_argument("--voice", default=None, help="合成音色（默认取设置里的）")
    return parser.parse_args(argv)


def _cli_overrides(args: argparse.Namespace) -> dict[str, Any]:
    """命令行显式写了才覆盖盘上的偏好——没写就让人家用自己存的那份。

    开关类参数（--strict / --cross-page）默认是 False，这个 False 只是"没写"，
    不能当成"这次要关"：设置页里存的才是长期意图，否则重启一次就把它抹掉。
    """
    extras: dict[str, Any] = {}
    if args.model:
        extras["model"] = args.model
    if args.voice:
        extras["tts_voice"] = args.voice
    if args.strict:
        extras["strict_grounding"] = True
    if args.cross_page:
        extras["cross_page"] = True
    return extras


_CRASH_LOG = None


def _enable_crash_dump() -> None:
    """硬崩溃（访问违例之类）不走 Python 异常，只有 faulthandler 接得住。

    桌宠是 pythonw 拉起的，崩了原本只剩"窗口没了"，查不出原因。落一份
    `data/crash.log`，下次真崩了能直接看到是哪个 C 调用、哪个线程。

    `all_threads=False`：**只 dump 崩的那一条线程**。faulthandler 遍历别的
    线程时手上没有 GIL，对方正在跑 Python/画图，帧随时会被回收——2026-11-03
    的现场就是遍历主线程那一帧时读到失效指针（日志里 `File ???`），
    在 python312.dll 里访问违例，把整个程序带走。COM 报错会反复触发 dump，
    更不能每次都去摸别的线程。
    """
    global _CRASH_LOG
    import faulthandler

    from .config import data_dir

    try:
        # 句柄要活到进程结束：faulthandler 崩的那一刻才写，with 一走就没了
        _CRASH_LOG = open(data_dir() / "crash.log", "a", encoding="utf-8")  # noqa: SIM115
    except OSError:
        return
    faulthandler.enable(file=_CRASH_LOG, all_threads=False)


def _report_pet_crash() -> None:
    """桌宠由 pythonw 拉起，没有控制台。崩了必须留痕，否则用户只看到「双击没反应」。"""
    import traceback

    text = traceback.format_exc()
    log: Path | None = Path(__file__).resolve().parents[2] / "桌宠错误.log"
    try:
        log.write_text(text, encoding="utf-8")
    except OSError:
        log = None
    try:
        import tkinter as tk
        from tkinter import messagebox

        root = tk.Tk()
        root.withdraw()
        last = text.strip().splitlines()[-1]
        messagebox.showerror("桌宠启动失败", f"{last}\n\n完整信息：{log}")
        root.destroy()
    except Exception:
        pass


def main(argv: list[str] | None = None) -> int:
    args_list = sys.argv[1:] if argv is None else list(argv)
    args = parse_args(args_list)
    if not args.pet:
        # 旧网页课堂窗已下线：不再悄悄起一个 webview 窗口，直接说清楚怎么启动
        print("这个程序只有桌宠模式：请加 --pet 启动，或双击「启动桌宠.cmd」。", file=sys.stderr)
        return 2

    from .pet import run_pet

    _enable_crash_dump()
    # 没 Key 不再降级成"演示"，桌宠起来第一件事就是把设置窗摆出来让老师填。
    api_key = None if args.setup_key else load_api_key()
    try:
        return run_pet(
            build_settings(
                api_key=api_key,
                **_cli_overrides(args),
            )
        )
    except Exception:
        _report_pet_crash()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
