"""程序入口。"""

from __future__ import annotations

import argparse
import asyncio
import html
import sys
import threading
import webbrowser
from dataclasses import replace
from pathlib import Path
from typing import Any

from .app import App, JsApi
from .config import KEY_ENV, Settings, build_settings, load_api_key, save_api_key
from .lesson import Lesson, LessonError, load_lesson
from .models import console_url

APP_TITLE = "anan助教"


def resource_dir() -> Path:
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        return Path(bundle)
    return Path(__file__).resolve().parents[2]


def web_dir() -> Path:
    return resource_dir() / "web"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="digital-human", description=APP_TITLE)
    parser.add_argument("--lesson", type=Path, default=None, help="课件文件夹或单个文件")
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


def default_lesson() -> Path | None:
    for candidate in (
        Path.cwd() / "fixtures" / "demo_lesson",
        resource_dir() / "fixtures" / "demo_lesson",
    ):
        if candidate.exists():
            return candidate
    return None


class RootApi:
    """One bridge for both the setup page and the classroom page."""

    def __init__(self, lesson: Lesson, settings: Settings, loop: asyncio.AbstractEventLoop) -> None:
        self._lesson = lesson
        self._settings = settings
        self._loop = loop
        self._window: Any = None
        self._app: App | None = None
        self._api: JsApi | None = None

    def bind(self, window: Any) -> None:
        self._window = window
        if self._app is not None:
            self._app.attach(window)

    def prepare(self, *, api_key: str | None) -> dict[str, Any]:
        if self._app is not None:
            return {"ok": True}
        settings = replace(self._settings, api_key=api_key)
        try:
            app = App(self._lesson, settings, self._loop)
        except Exception as exc:
            return {"ok": False, "message": f"程序没能启动：{exc}"}
        self._app = app
        self._api = JsApi(app)
        if self._window is not None:
            app.attach(self._window)
        return {"ok": True}

    # ---------- setup page ----------

    def save_key(self, value: Any) -> dict[str, Any]:
        key = str(value or "").strip()
        if (
            len(key) < 8
            or len(key) > 500
            or any(char.isspace() for char in key)
        ):
            return {"ok": False, "message": "Key 看起来不对：中间不能有空格。"}
        try:
            save_api_key(key)
        except OSError as exc:
            return {
                "ok": False,
                "message": f"没能写入 {exc.filename or '配置文件'}：{exc.strerror or exc}。"
                f"U 盘写保护了？也可以改用环境变量 {KEY_ENV}。",
            }
        result = self.prepare(api_key=key)
        if not result["ok"]:
            return result
        return {"ok": True}

    def open_console(self, kind: Any) -> dict[str, Any]:
        # 地址按当前平台取：同一句"去控制台拿 Key"在各家指向不同地方。
        url = console_url(str(kind), self._settings.brain_platform)
        if not url:
            return {"ok": False}
        webbrowser.open(url)
        return {"ok": True}

    # ---------- classroom page ----------

    def get_bootstrap(self) -> dict[str, Any]:
        return self._call("get_bootstrap") or {}

    def get_page(self, index: int | None = None) -> dict[str, Any]:
        return self._call("get_page", index) or {}

    def get_page_text(self, index: int) -> str:
        return self._call("get_page_text", index) or ""

    def goto_page(self, index: int) -> dict[str, Any]:
        return self._call("goto_page", index) or {}

    def next_page(self) -> dict[str, Any]:
        return self._call("next_page") or {}

    def prev_page(self) -> dict[str, Any]:
        return self._call("prev_page") or {}

    def ask_text(self, text: str) -> dict[str, Any]:
        return self._call("ask_text", text) or {"ok": False, "message": "还没配置 Key"}

    def start_listening(self) -> dict[str, Any]:
        return self._call("start_listening") or {"ok": False, "message": "还没配置 Key"}

    def stop_listening(self) -> dict[str, Any]:
        return self._call("stop_listening") or {"ok": False}

    def interrupt(self) -> dict[str, Any]:
        return self._call("interrupt") or {"ok": False}

    def toggle_fullscreen(self) -> dict[str, Any]:
        if self._app is not None:
            return self._app.toggle_fullscreen()
        if self._window is not None:
            self._window.toggle_fullscreen()
        return {"ok": True}

    def quit_app(self) -> dict[str, Any]:
        if self._app is not None:
            return self._app.quit_app()
        if self._window is not None:
            self._window.destroy()
        return {"ok": True}

    def _call(self, name: str, *args: Any) -> Any:
        if self._api is None:
            return None
        return getattr(self._api, name)(*args)

    def close(self) -> None:
        if self._app is not None:
            self._app.close()
            self._app = None
            self._api = None


def run(lesson_path: Path, settings: Settings, *, setup: bool) -> int:
    """旧版「课堂网页窗」。**已下线，非现行入口**（2026-12-16 校对登记 B-01）。

    现行唯一入口是 `启动桌宠.cmd` → `--pet`（`pet.run_pet`，Win32 分层窗口＋横条）。
    这条分支和它用的 `web/` 页面还活着，但里面的快捷键（V 键、空格翻页）与徽标都是旧口径，
    别照它写文档、别当它是在跑的产品形态。清理清单见 `web/README.md`。
    """
    import webview

    try:
        lesson = load_lesson(lesson_path, settings)
    except LessonError as exc:
        return show_error(str(exc))
    except Exception as exc:
        return show_error(f"{type(exc).__name__}: {exc}")

    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, name="dh-loop", daemon=True)
    thread.start()

    root = RootApi(lesson, settings, loop)
    if not setup:
        result = root.prepare(api_key=settings.api_key)
        if not result["ok"]:
            loop.call_soon_threadsafe(loop.stop)
            thread.join(timeout=2)
            loop.close()
            return show_error(result["message"], "程序没能启动")

    url = web_dir() / ("setup.html" if setup else "index.html")
    window = webview.create_window(
        APP_TITLE,
        url=str(url),
        js_api=root,
        width=1280,
        height=800,
        min_size=(960, 600),
        fullscreen=not settings.windowed,
        background_color="#0b0d12",
        text_select=False,
    )
    root.bind(window)

    try:
        webview.start(http_server=True, debug=False)
    finally:
        root.close()
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=2)
        loop.close()
    return 0


def show_error(message: str, title: str = "课件没能打开") -> int:
    import webview

    safe = html.escape(message)
    heading = html.escape(title)
    command = Path(sys.executable).name if getattr(sys, "frozen", False) else "digital-human"
    html_page = f"""
    <html><head><meta charset="utf-8"><style>
    body {{ background:#0b0d12; color:#e8ecf4; font-family:"Microsoft YaHei UI","Microsoft YaHei",sans-serif;
            display:flex; align-items:center; justify-content:center; height:100vh; margin:0; }}
    main {{ max-width:720px; padding:32px; }}
    h1 {{ font-size:22px; margin:0 0 16px; }}
    p {{ line-height:1.8; color:#aab3c5; white-space:pre-wrap; }}
    code {{ background:#1b2030; padding:2px 6px; border-radius:4px; color:#9fd0ff; }}
    </style></head><body><main>
    <h1>{heading}</h1>
    <p>{safe}</p>
    <p>用法：<code>{html.escape(command)} --lesson "课件文件夹"</code></p>
    </main></body></html>
    """
    webview.create_window(APP_TITLE, html=html_page, width=760, height=420)
    webview.start()
    return 1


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
    from pathlib import Path

    text = traceback.format_exc()
    log = Path(__file__).resolve().parents[2] / "桌宠错误.log"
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
    if args.pet:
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
    if args.lesson is None:
        args.lesson = default_lesson()
    if args.lesson is None:
        return show_error("没有找到课件。请用 --lesson 指定课件文件夹。")

    api_key = None if args.setup_key else load_api_key()
    setup = not api_key
    settings = build_settings(
        windowed=args.windowed,
        api_key=api_key,
        **_cli_overrides(args),
    )
    return run(args.lesson, settings, setup=setup)


if __name__ == "__main__":
    raise SystemExit(main())
