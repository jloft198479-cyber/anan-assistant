"""人工项自动跑：COM 打开 7.2.pptx，自动放映跳页，再走产品问答链路。

用途：验收 A4/A5/S2/S5，并自造一份临时第二课件验 S3。
环境要求：必须安装 PowerPoint（支持 PowerPoint COM）；WPS 兼容性未保证。
只读打开课件、不保存；临时课件放系统临时目录，跑完自动删。
"""

from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pythoncom
import win32com.client
from pptx import Presentation
from pptx.util import Inches

from digital_human import show
from digital_human.config import Settings, build_settings
from digital_human.lesson import Lesson, load_lesson, read_page_image
from digital_human.orchestrator import Orchestrator
from digital_human.pet import PetWindow
from digital_human.providers import build_providers
from digital_human.session import Session
from digital_human.voice import PetVoice

DECK = Path(r"实测教程\7.2.pptx")


class SilentTask:
    async def push(self, _text: str) -> None:
        return None

    async def finish(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def audio(self):
        if False:
            yield None


class SilentTts:
    def open(self, **_kwargs):
        return SilentTask()



def ask_with_lesson(lesson: Lesson, settings: Settings, question: str, page: int) -> tuple[dict, list[dict], float]:
    _, llm, _ = build_providers(settings)
    events: list[dict] = []
    orchestrator = Orchestrator(
        lesson, settings, None, llm, SilentTts(), events.append,
    )
    started = time.monotonic()
    import asyncio

    asyncio.run(orchestrator.ask(question, page))
    elapsed = time.monotonic() - started
    end = next((event for event in events if event.get("type") == "turn_end"), {})
    return end, events, elapsed


def _make_deck(path: Path, texts: list[str]) -> None:
    prs = Presentation()
    blank = prs.slide_layouts[6]
    for text in texts:
        slide = prs.slides.add_slide(blank)
        box = slide.shapes.add_textbox(Inches(0.8), Inches(0.8), Inches(7), Inches(2))
        box.text_frame.text = text
    prs.save(path)


def _wait(condition, timeout: float = 8.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.1)
    return False


def check_s3(app) -> bool:
    """自造两份同池 pptx：自动放映第二份，再看产品切换是否无空档。"""
    settings = Settings(mock=True)
    with tempfile.TemporaryDirectory(prefix="accept-s3-") as tmp:
        folder = Path(tmp)
        a = folder / "甲课.pptx"
        b = folder / "乙课.pptx"
        _make_deck(a, ["甲课第一页", "甲课第二页"])
        _make_deck(b, ["乙课第一页", "乙课第二页"])

        deck_b = app.Presentations.Open(str(b), True, False, True)
        deck_b.SlideShowSettings.Run()
        time.sleep(0.5)
        file_name, page, showing = show.snapshot()
        if not showing or Path(file_name or "").name != b.name or page != 1:
            print(f"未验  S3  COM 放映第二份失败：file={file_name} page={page} showing={showing}")
            try:
                deck_b.Close()
            except Exception:
                pass
            return False

        events: list[dict] = []
        voice = PetVoice(settings, events.append)
        try:
            pet = object.__new__(PetWindow)
            pet._session = Session()
            pet._pending_file = None
            pet._voice = voice
            sess = pet._sess()
            sess.pin(str(a))
            sess.begin_loading(str(a))
            voice.attach_lesson_folder(str(folder))
            if not _wait(lambda: voice.lesson is not None):
                print("FAIL  S3  第一份没加载出来")
                return False
            old_lesson = voice.lesson
            old_version = (1, 2, 3.0)
            sess.mark_loaded(str(a), old_version, old_lesson)

            sess.pin(str(b))
            pet._load_current(str(b))
            # 切换的瞬间不能空：旧内容还在、门还开着
            if sess.loaded_lesson is not old_lesson or sess.status != "ready":
                print("FAIL  S3  切换瞬间出现空档")
                return False
            if not _wait(lambda: voice.lesson is not None and "乙课第一页" in "".join(
                slide.text for slide in voice.lesson.slides
            )):
                print("FAIL  S3  第二份没加载出来")
                return False
            sess.mark_loaded(str(b), (1, 2, 4.0), voice.lesson)
            text = "".join(slide.text for slide in sess.loaded_lesson.slides)
            ok = "乙课第一页" in text and sess.loaded_path == str(b) and sess.status == "ready"
            print(f"{'PASS' if ok else 'FAIL'}  S3  第二份页锚={Path(sess.loaded_path or '').name}  "
                  f"text={'乙课第一页' in text}  during_load_kept_old=True")
            return ok
        finally:
            voice.close()
            try:
                deck_b.Close()
            except Exception:
                pass


def _quota_blocked(events: list[dict]) -> bool:
    """额度用完不是产品失败：这一轮根本没答，标“未验”，不许记 FAIL。"""
    return any(
        event.get("type") == "error" and event.get("kind") == "quota"
        for event in events
    )


def main() -> int:
    if not DECK.exists():
        print("FAIL  A4/A5/S2/S5  缺课件", DECK)
        return 2
    # 用老师真实配置（模型/Key/音色），不拿出厂默认模型冒充：
    # 默认模型可能没开免费额度，会被 403 挡成“额度用完”，和实际配置无关。
    settings = build_settings()
    if not settings.api_key:
        print("FAIL  缺 API Key，无法走真实问答")
        return 2
    lesson = load_lesson(DECK, settings=settings)
    session = Session()
    app = None
    deck = None
    blocked = False
    try:
        pythoncom.CoInitialize()
        app = win32com.client.DispatchEx("PowerPoint.Application")
        try:
            app.Visible = True
            app.DisplayAlerts = 1
        except Exception:
            pass
        deck = app.Presentations.Open(str(DECK.resolve()), True, False, True)
        window = deck.SlideShowSettings.Run()
        time.sleep(0.6)
        file_name, page, showing = show.snapshot()
        if not showing or page is None:
            print(f"未验  COM 抓不到放映页：showing={showing} page={page} file={file_name}")
            return 2

        session.watch(file_name, showing)
        session.set_page(page)
        session.begin_loading(file_name)
        session.mark_loaded(file_name, (1, 2, 3.0), lesson)

        def goto(target: int) -> int | None:
            window.View.GotoSlide(target)
            time.sleep(0.35)
            _, got, is_showing = show.snapshot()
            return got if is_showing else None

        # A4：第 16 页有文字
        got = goto(16)
        if got != 16:
            print(f"FAIL  A4  COM 跳页失败：期望16，读到{got}")
        else:
            end, events, elapsed = ask_with_lesson(lesson, settings, "这一页讲什么？", 16)
            if _quota_blocked(events):
                print("未验  A4  额度用完（403 Quota），这一轮没答")
                blocked = True
            else:
                answer = str(end.get("answer") or "")
                citations = [item.get("page") for event in events if event.get("type") == "citations" for item in event.get("items", [])]
                ok = bool(answer) and (16 in citations or any(word in answer for word in ("和谐", "集体环境", "规则", "正气")))
                print(f"{'PASS' if ok else 'FAIL'}  A4  {elapsed:.1f}s  page={16}  cites={citations[:4]}  answer={answer[:40]!r}")

        # A5：第 2 页纯图
        got = goto(2)
        if got != 2:
            print(f"FAIL  A5  COM 跳页失败：期望2，读到{got}")
        else:
            started = time.monotonic()
            image_ok = __import__("asyncio").run(read_page_image(lesson, 2, settings))
            image_s = time.monotonic() - started
            slide = next(item for item in lesson.slides if item.index == 2)
            end, events, elapsed = ask_with_lesson(lesson, settings, "这页图讲什么？", 2)
            if _quota_blocked(events):
                print("未验  A5  额度用完（403 Quota），这一轮没答")
                blocked = True
            else:
                answer = str(end.get("answer") or "")
                ok = bool(answer) and (image_ok or end.get("media_unavailable") is True)
                print(f"{'PASS' if ok else 'FAIL'}  A5  {image_s + elapsed:.1f}s  image={slide.image_status}  media_unavailable={end.get('media_unavailable')}  answer={answer[:40]!r}")

        # S2：第 17 页追问，确认不拿 16 页的答案
        got = goto(17)
        if got != 17:
            print(f"FAIL  S2  COM 跳页失败：期望17，读到{got}")
        else:
            end, events, elapsed = ask_with_lesson(lesson, settings, "这一页讲什么？", 17)
            if _quota_blocked(events):
                print("未验  S2  额度用完（403 Quota），这一轮没答")
                blocked = True
            else:
                answer = str(end.get("answer") or "")
                start = next((event for event in events if event.get("type") == "turn_start"), {})
                ok = start.get("page") == 17 and bool(answer)
                print(f"{'PASS' if ok else 'FAIL'}  S2  {elapsed:.1f}s  提问页={start.get('page')}  answer={answer[:40]!r}")

        # S5：第 23 页 MEDIA，看是否静默空
        got = goto(23)
        if got != 23:
            print(f"FAIL  S5  COM 跳页失败：期望23，读到{got}")
        else:
            started = time.monotonic()
            image_ok = __import__("asyncio").run(read_page_image(lesson, 23, settings))
            image_s = time.monotonic() - started
            slide = next(item for item in lesson.slides if item.index == 23)
            end, events, elapsed = ask_with_lesson(lesson, settings, "这一页讲什么？", 23)
            if _quota_blocked(events):
                print("未验  S5  额度用完（403 Quota），这一轮没答")
                blocked = True
            else:
                answer = str(end.get("answer") or "")
                ok = bool(answer) and (image_ok or end.get("media_unavailable") is True)
                print(f"{'PASS' if ok else 'FAIL'}  S5  {image_s + elapsed:.1f}s  image={slide.image_status}  media_unavailable={end.get('media_unavailable')}  answer={answer[:40]!r}")

        # S3：先收掉 7.2 的放映，再自造第二份同池课件
        try:
            window.View.Exit()
        except Exception:
            pass
        try:
            deck.Close()
        except Exception:
            pass
        deck = None
        check_s3(app)
        if blocked:
            print("未验  A4/A5/S2/S5：额度用完（403 Quota），真实问答没跑；S3 已验")
        return 2 if blocked else 0
    except Exception as exc:
        print(f"未验  COM 自动化失败：{type(exc).__name__}: {exc}")
        return 2
    finally:
        try:
            if deck is not None:
                deck.Close()
        except Exception:
            pass
        try:
            if app is not None:
                app.Quit()
        except Exception:
            pass
        pythoncom.CoUninitialize()


if __name__ == "__main__":
    raise SystemExit(main())
