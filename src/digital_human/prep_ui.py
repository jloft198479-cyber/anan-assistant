"""备课框：老师把这一课要用的资料拖进来，而不是去文件夹里"选"。

为什么要换：桌面躺着七八十份课件时，随手选一份会连隔壁的课一起读进来。
拖进框里的动作本身就是"我只用这几份"的声明，不靠猜。

自己画、自己算命中，和右键菜单、参考资料窗同一套路：窗口 `WS_EX_NOACTIVATE`，
不抢全屏放映的 PPT 焦点。拖拽高亮走 OLE（见 `dropbox.py`）。
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Any

from PIL import Image

from . import aa, dropbox, materials
from .avatar.scene import fit_text, font
from .avatar.window import LayeredWindow, cursor_pos, virtual_screen_rect
from .prep import same_file
from .session import Session
from .ui import _to_bgra

PANEL_W = 470
PAD = 18
ROW_H = 28
ROWS_VISIBLE = 6
BOX_H = 104
# 拖进来就自动备课：老师不该再学"点一下才读"这一步。
# 等两秒是给"一次拖几份"留出松手间隔，不是等老师做决定。
AUTO_PREP = 2.0
LINGER = 2.0              # 备好之后留这么久让老师看清结果，再自动关
FADE = 0.12               # 每行入场淡入时长
DRAG_SLOP = 4             # 手抖 4 像素以内还当点击：按住挪窗和点按钮共用左键

BG = (255, 255, 255, 252)
BORDER = (214, 219, 228, 255)
INK = (32, 36, 46, 255)
MUTED = (116, 122, 134, 255)
HOVER = (238, 242, 249, 255)
LINE = (228, 231, 236, 255)
ACCENT = (193, 128, 38, 255)
WHITE = (255, 255, 255, 255)
HOT_BG = (252, 245, 233, 255)
OK = (38, 132, 84, 255)
BAD = (196, 62, 48, 255)

EDIT = "edit"             # 正往里拖资料
PREP = "prep"             # 清单已交出去，后台在读
DONE = "done"             # 备好了，停留一下自己关
FAIL = "fail"             # 没备成，框和清单都留着

_SUBTITLES = {
    EDIT: "拖进来就行，松手自动读；点一行换当前。",
    PREP: "正在读这几份，读完会在这儿说一声；框可以先关，备课照常跑。",
    DONE: "这一课已经读好了，直接按住说话就能问。",
    FAIL: "常见原因：整份是图片/扫描件，或者这份文件打不开。",
}

_UNSET = object()


@dataclass(frozen=True)
class Job:
    """框交回来的一件事：换当前、重跑备课，还是只记资料。"""

    mode: str                   # "prep"＝去备课；"focus"＝只换当前；"docs"＝只收资料
    folder: str
    files: tuple[str, ...]
    main: str


@dataclass
class _Row:
    path: str
    name: str
    added: float = 0.0
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)
    close: tuple[int, int, int, int] = (0, 0, 0, 0)


class PrepPanel:
    """拖拽备课窗。show 之后每帧 poll 一次，和右键菜单一个手感。"""

    def __init__(self, scale: float = 1.0, *, session: Session,
                 folder: str | None = None, prepared: str | None = None,
                 on_remove: Any = None) -> None:
        # 「当前是哪份」只有 session 一个出处：这里不留副本，也不自己排优先级。
        self._session = session
        self._on_remove = on_remove
        self._scale = max(0.75, scale)
        self._rows: list[_Row] = []
        self._added: dict[str, float] = {}   # 路径→入场时刻：重画时不整排闪
        self._hot = False
        self._hover: str | None = None
        self._window: LayeredWindow | None = None
        self._handle: Any = None
        self._w = self._h = 0
        self._left = self._top = 0
        self._opened_at = 0.0
        # 清单只交一次，但框不跟着关：备课要读几秒到几十秒，框一关，
        # 老师看到的就是“拖进去东西没了”，接着的结果也只剩卡片上闪四秒的字。
        self._pending: Any = _UNSET
        self._deferred_focus: str | None = None
        self._phase = EDIT
        self._status = ""
        self._done = 0
        self._total = 0
        self._dirty = False
        self._close_at: float | None = None
        self._auto_at: float | None = None   # 清单变了以后，到这个点自动开读
        self._note = ""
        self._note_until = 0.0
        self._close_rect = (0, 0, 0, 0)
        self._button_rect = (0, 0, 0, 0)
        self._box = (0, 0, 0, 0)
        self._cancel_rect = (0, 0, 0, 0)
        # 拖动：按下点用屏幕坐标算位移。窗口跟着手走，客户区坐标会自己抵消，
        # 拿它算位移会算出“动了但没动”，框就永远挪不动。
        self._press: tuple[int, int] | None = None
        self._press_screen = (0, 0)
        self._press_origin = (0, 0)
        self._moved = False
        # 上次备课成功的那份：和它一样就不重跑，只记资料
        self._prepared = prepared
        self._reprep = False
        # 备课跑着的时候又拖进来几份：先收下，手头这批读完接着读它们（D1）
        self._queued = False
        self._cancel_asked = False
        # 老师已经点了「取消」、这一轮还没停：状态卡得说「正在停下」，
        # 不然老师看着进度条继续走，以为按钮没生效。
        self._stopping = False
        deck = self._session.path
        self._folder_base = folder or (os.path.dirname(deck) if deck else "")
        self._rebuild_rows()

    # ---------- 清单 ----------

    def _rebuild_rows(self) -> None:
        """行永远照 `session` 的清单重画：这里不留第二份账。

        以前框里自己存一份、磁盘上存一份，两份迟早对不上（标签条删了、
        框里还回填）。现在清单只活一处，框和标签条都是它的视图。
        """
        now = time.monotonic()
        self._rows = [
            _Row(path=path, name=os.path.basename(path),
                 added=self._added.setdefault(path, now))
            for path in self._session.materials
        ]

    def _say(self, text: str, *, sticky: bool = False) -> None:
        """框里那行便签。平常留四秒；`sticky` 是一直留着，等下个动作把它换掉。"""
        self._note = text
        self._note_until = float("inf") if sticky else time.monotonic() + 4.0

    def add(
        self,
        paths: list[str],
        *,
        note: str | None = None,
        already_scanned: bool = False,
    ) -> None:
        """往框里加一批。当前是谁不归这里定：session 说谁就是谁。

        备课中和刚备好再拖也一样收下（D1）：文件先记进清单，手头这批读完
        接着读它们。早先这里拒收，小人气泡却说着「✓ 收下了」——话是假的，
        文件还丢了。

        `already_scanned` 只有「调用方已经用 `materials.scan` 扫过一遍、交过来的
        是收下的文件清单」时才该给 True（桌宠往小人身上拖的那条路）。默认 False：
        **框自己收到的拖放（`_on_files`）必须完整扫一遍**——展开文件夹、挡扫描版、
        给拒收提示。写死成 True 会让老师把文件夹拖进框里时一份都收不到、还一声不吭
        （2026-12-21 审核 P1-1）。
        """
        found, messages = materials.scan(paths, already_scanned=already_scanned)
        fresh = self._session.add_materials(str(path) for path in found)
        dup = len(found) - fresh
        self._rebuild_rows()
        if self._phase in (PREP, DONE):
            if fresh and self._phase == PREP:
                self._queued = True
            elif fresh and self._phase == DONE:
                self._reprep = True
                self._pending = self._payload()
            if messages:
                extra = f"，另有 {len(messages) - 1} 份没收下" if len(messages) > 1 else ""
                self._say(messages[0] + extra)
            elif fresh:
                self._say(
                    f"收下 {fresh} 份 · "
                    + ("手头这批读完就接着读" if self._phase == PREP else "这就接着读")
                )
            elif dup:
                self._say_already(found, dup)
            self._measure()
            self._paint()
            return
        if self._phase == FAIL:
            # 失败界面上就写着「补一份能读的资料」：收起提示、退回可编辑态。
            # 收下这份后两秒照常自动备课，老师不用再去点「再试一次」。
            self._phase = EDIT
            self._status = ""
        if note:
            # 显式说明优先：老师刚拖进来的这一批要换当前，这句话比"已经在框里"要紧
            self._say(note)
        elif messages:
            extra = f"，另有 {len(messages) - 1} 份没收下" if len(messages) > 1 else ""
            self._say(messages[0] + extra)
        elif dup and not fresh:
            self._say_already(found, dup)
        elif fresh:
            # 收下就是让它读：下一步不用老师再点什么
            self._say(f"收下 {fresh} 份 · 这就开始读")
        if fresh:
            self._later()
        self._measure()
        self._paint()

    def _say_already(self, found: list, dup: int) -> None:
        # 说得具体一点：老师重复拖的是哪一份，一眼能对上，才信"它真没重复加"
        one = found[0] if dup == 1 and found else None
        self._say(
            f"《{os.path.splitext(os.path.basename(str(one)))[0]}》"
            "已经在这一课里，没有重复加"
            if one is not None
            else "这几份已经在这一课里，没有重复加"
        )

    def _later(self) -> None:
        """清单变了就排一次自动备课：老师不用再点任何按钮。"""
        self._auto_at = time.monotonic() + AUTO_PREP

    def _remove(self, row: _Row) -> None:
        if self._on_remove is not None:
            # 走桌宠的统一删除路：笔记/语音/正在读的那份要一起作废，不能只改清单
            self._on_remove(row.path)
            return
        if not self._session.remove_material(row.path):
            return
        self._added.pop(row.path, None)
        self._rebuild_rows()
        if self._rows:
            self._later()               # 少了一份也得重读：上下文跟着清单走
        else:
            self._auto_at = None
        self._measure()
        self._paint()

    # ---------- 两个视图之间唯一的通道 ----------
    #
    # 标签条和这张框看的是**同一份清单**（`session.materials`）。下面两个方法是
    # 标签条那一侧的改动传进框这一侧的通道：清单只有一份，所以只需要重画，
    # 不存在"两份账要同步"。

    def paths(self) -> list[str]:
        """桌上现在有哪些文件（按拖入顺序）。"""
        return list(self._session.materials)

    def drop(self, path: str) -> bool:
        """标签条上点了错号：这一行跟着从桌上移出去，框当场重画。

        不这么做就分裂了：标签条删了、框里还在——他会觉得"删了又回来"。
        """
        removed = self._session.remove_material(path)
        # 排着队的点击/换当前如果指向刚删的这份，一起作废
        if self._deferred_focus and same_file(self._deferred_focus, path):
            self._deferred_focus = None
        if getattr(self._pending, "mode", None) == "focus" and same_file(
            self._pending.main, path
        ):
            self._pending = _UNSET
        self._added.pop(str(path), None)
        self._rebuild_rows()      # 账里已经没它了，行照样跟着走
        self._measure()
        self._paint()
        return removed

    def _choose(self, row: _Row) -> None:
        """点一行＝这份成为当前。判断只问 session，写入也交给它这一处。"""
        if self._session.locked and not same_file(row.path, self._session.locked):
            # 放映锁定：当前必须 = 屏幕那份，不然"第 5 页"会读成另一份的第 5 页
            self._say("正在放映，当前跟着屏幕走")
            self._paint()
            return
        main = self._current_main()
        if main and same_file(row.path, main):
            self._say(f"它就是当前这份：《{row.name}》")
            self._paint()
            return
        self._say(f"当前：《{row.name}》")
        # 只换"在看哪份"，不重读整批资料：资料集没变。
        # 已经排着的那轮备课（上一批读完接着读）不能被这次点击顶掉（B10）：
        # 先把换当前这一下单独记着，排队的备课仍然照跑。
        if getattr(self._pending, "mode", None) == "prep":
            self._deferred_focus = row.path
        else:
            self._pending = Job("focus", self.folder(), tuple(self.paths()), row.path)
        self._paint()

    def refresh(self) -> None:
        """放映/换页的事实已由桌宠报进 session，这里只跟着重画。"""
        self._paint()

    # ---------- 生命周期 ----------

    def show_at(self, x: int | None = None, y: int | None = None) -> None:
        if x is None or y is None:
            x, y = cursor_pos()
        self._measure()
        # 按“整个虚拟桌面”摆位：老师可能把桌宠放在投影那块副屏上，副屏在主屏左边
        # 时坐标是负的，只按主屏夹取会把框拽回主屏，看着像没打开。
        vx, vy, vw, vh = virtual_screen_rect()
        left = max(vx + 8, min(x, vx + vw - self._w - 8))
        top = max(vy + 8, min(y, vy + vh - self._h - 8))
        self._left, self._top = left, top
        self._window = LayeredWindow(
            self._w, self._h, left, top, "prep", quit_on_destroy=False
        )
        self._window.on_click = self._on_down
        self._window.on_release = self._on_up
        self._window.on_move = self._on_move
        self._window.on_capture_lost = self._on_capture_lost
        # 挂拖放：OLE 挂了就有悬停高亮，挂不上退回 WM_DROPFILES（能收，只是不亮）
        self._handle, _hot = dropbox.attach(
            self._window.hwnd, self._on_hot, self._on_files
        )
        self._window.on_drop_files = self._on_files
        # 建窗时先不画：调用方（拖入落地）马上会把刚收的文件 add 进来再画一遍，
        # 先画一张空框等于同一帧重绘两次（实测拖入落地因此卡 0.3~0.5 秒）。
        # 置 dirty 让下一帧 poll 兜底：没人接着调 add 时也会照常显出来。
        self._dirty = True
        self._opened_at = time.monotonic()

    def poll(self, now: float) -> tuple[bool, Any]:
        """返回 (框关了吗, 要不要交清单)。清单只交一次，框留着自己关。

        早先交完清单就 return done，桌宠当场把框收走——老师看到的是拖进去的
        东西“闪一下就没了”，接着备课成没成只剩卡片上四秒的一行字。
        """
        if self._deferred_focus:
            target, self._deferred_focus = self._deferred_focus, None
            return False, Job("focus", self.folder(), tuple(self.paths()), target)
        if self._pending is not _UNSET:
            result, self._pending = self._pending, _UNSET
            if getattr(result, "mode", "prep") == "prep":
                self._start_prep()
            return False, result
        if self._close_at is not None and now >= self._close_at:
            self._close()
            return True, None
        if self._window is None:
            return True, None
        if self._dirty:
            self._dirty = False
            self._paint()
        if self._note and now >= self._note_until:
            self._note = ""
            self._paint()
        # 自动备课：清单动过、等了两秒没有新动作，就自己开读。
        if (
            self._auto_at is not None
            and now >= self._auto_at
            and self._phase in (EDIT, FAIL)
            and any(row.path for row in self._rows)
        ):
            self._auto_at = None
            self._reprep = True             # 清单变了就得重读：资料跟着这一课走
            job = self._payload()
            if job.mode == "prep":
                self._start_prep()
            return False, job
        # 入场淡入只有 120 ms：这几帧补画，之后回到"只在状态变了才画"
        if any(row.added and now - row.added < FADE for row in self._rows):
            self._paint()
        return False, None

    @property
    def alive(self) -> bool:
        return self._window is not None

    def _start_prep(self) -> None:
        self._phase = PREP
        self._auto_at = None
        self._close_at = None              # 备好了再拖进新资料的那轮：先别自动关
        self._status = ""
        self._done = self._total = 0
        self._note = ""
        self._hot = False
        self._reprep = False
        self._queued = False
        self._cancel_asked = False
        self._stopping = False
        self._paint()

    def begin_again(self) -> None:
        """后台要重跑（语音迟到、老师补完资料、上一轮读完轮到这批）：把框拉回「正在备课」。

        编辑态也认：刚开的新框只收下清单、没开读，等上一轮停了才轮得到它（D1）。
        """
        if self._phase in (EDIT, FAIL, DONE):
            self._start_prep()

    def say(self, text: str) -> None:
        """桌宠让框里说一句（「资料已加 3 份」这类），说四秒。"""
        self._say(text)
        self._paint()

    @property
    def waiting_for_turn(self) -> bool:
        """刚收下清单、正等两秒后自动开读（这时上一轮要是还在跑，就该改口）。"""
        return self._phase == EDIT and self._auto_at is not None and self._pending is _UNSET

    def hold(self, message: str) -> None:
        """上一轮还在读，这批先只记着（D1）：框不插队，读完由桌宠接着排。

        框只认自己那一轮的结果；硬排进去，等回来的会是别人的结果，状态就搅混了。
        """
        if self._phase == PREP:
            self._phase = EDIT
            self._status = ""
            self._done = self._total = 0
        self._auto_at = None
        self._reprep = False
        self._say(message, sticky=True)
        self._paint()

    def has_next(self) -> bool:
        """`finish()` 刚排上的下一轮还等着桌宠领走。"""
        return getattr(self._pending, "mode", None) == "prep"

    def progress(self, done: int, total: int) -> bool:
        """后台每读完一页报一次。框不在这儿就返回 False，让桌宠退回卡片。"""
        if self._phase != PREP:
            return False
        self._done, self._total = done, total
        # 一页一次重绘，29 页挤在同一帧里就是 29 次整窗绘制；留到 poll 里画一次
        self._dirty = True
        return True

    def finish(self, ok: bool, message: str, cancelled: bool = False) -> bool:
        """备课出结果了：成，停一下自己关；取消，退回可再备；不成，框和清单都留着。

        备课跑着时又收过几份（D1）：手头这批读完不算完，接着读它们——
        下一轮当场排上，老师不用再点任何东西。
        """
        if self._phase != PREP:
            return False
        queued, self._queued = self._queued, False
        if cancelled:
            self._phase = EDIT
            self._status = ""
            self._stopping = False
            # 取消是老师亲手点的：结果得一直摆在那儿，四秒便签太容易被漏掉
            self._say("已取消；清单留着，动了清单就重新读", sticky=True)
            self._paint()
            return True
        self._stopping = False
        self._phase = DONE if ok else FAIL
        self._status = message
        self._dirty = False
        if ok and queued:
            self._reprep = True
            self._pending = self._payload()
        elif ok:
            self._close_at = time.monotonic() + LINGER
        self._paint()
        return True

    def take_cancel(self) -> bool:
        """框里刚点了「取消」：让桌宠去叫停后台那一轮。只报一次。"""
        asked, self._cancel_asked = self._cancel_asked, False
        return asked

    def close(self) -> None:
        self._close()

    def _close(self) -> None:
        window, self._window = self._window, None
        if window is not None:
            dropbox.detach(window.hwnd, self._handle)
            self._handle = None
            window.destroy()

    def _current_main(self) -> str | None:
        """这一课现在算哪份「当前」：只问 `session`，这里不排优先级。

        放映锁、点谁算谁，全在 `Session` 里一条规则说了算；框里的高亮、
        写进清单的、交给后台去读的，三处拿的都是同一个答案。
        """
        return self._session.path

    def _snapshot(self) -> tuple[str, list[str], str | None]:
        """清单现在长什么样：(备课从哪个文件夹读起, 全部文件, 当前)。"""
        files = self.paths()
        main = self._current_main()
        if main and not any(same_file(f, main) for f in files):
            # 当前本身没在清单里（老师只加了资料）：备课要读它，得一起算进去
            files.insert(0, main)
        base = os.path.dirname(main) if main else ""
        if not base and files:
            # 没有当前：备课从第一份文件所在的文件夹读起（2026-11-01 拍板）。
            # 不写进程序自己的目录，也不串到别处——文件在哪儿就从哪儿读。
            base = os.path.dirname(files[0])
        folder = base or self._folder_base
        return folder, files, main

    def folder(self) -> str:
        """备课从哪个文件夹读起。"""
        return self._snapshot()[0]

    def _payload(self) -> Job:
        """交出去的东西：(要不要重跑, 文件夹, 清单, 当前)。

        当前按「老师点过的 > 放映/打开那份 > 清单里第一份」定；
        和上次备过的那份一样时不重跑，只把资料记下。
        """
        folder, files, main = self._snapshot()
        if not files:
            return Job("docs", self._folder_base, (), "")
        if not main:
            # 没有当前是合法状态：照样把这几份资料读进来，按问题捞
            return Job("prep", folder, tuple(files), "")
        again = self._reprep or not self._prepared or not same_file(main, self._prepared)
        return Job("prep" if again else "docs", folder, tuple(files), main)

    # ---------- 几何 ----------

    def _px(self, value: float) -> int:
        return round(value * self._scale)

    def _measure(self) -> None:
        p = self._px
        self._w = p(PANEL_W)
        self._font_title = font(max(12, p(15)))
        self._font_sub = font(max(9, p(11)))
        self._font_row = font(max(10, p(12.5)))

        box_top = p(PAD) + p(26) + p(20) + p(18)
        self._box = (p(PAD), box_top, self._w - p(PAD) * 2, p(BOX_H))
        # 关闭在右上角；底部只留备课中/失败后的「取消 / 再试一次」一个按钮
        self._close_rect = (self._w - p(PAD) - p(26), p(PAD), p(26), p(26))
        list_top = box_top + p(BOX_H) + p(12)

        close = p(36)
        y = list_top
        for row in self._rows[:ROWS_VISIBLE]:
            row.rect = (p(PAD), y, self._w - p(PAD) * 2, p(ROW_H))
            row.close = (self._w - p(PAD) - close - p(2),
                         y + (p(ROW_H) - p(18)) // 2, close, p(18))
            y += p(ROW_H)
        # 窗口高度必须从头到尾一个样：`LayeredWindow.push` 对不上尺寸会直接拒收。
        # 早先按实际行数算高度，拖进第一份文件时窗口“长个子”，那一帧就被丢掉，
        # 表现就是松手后文件像没进来。空行照留位置，只是不画东西。
        self._rows_end = y
        y = list_top + p(ROW_H) * ROWS_VISIBLE
        self._overflow = max(0, len(self._rows) - ROWS_VISIBLE)
        y += p(18)                                # 溢出提示行，永远留着

        self._list_bottom = y
        # 提示行紧跟在最后一行下面；有“还有 N 份”时才往下让一格，免得两行叠在一起
        self._note_y = self._rows_end + (p(16) if self._overflow else p(2))
        y += p(24)                                # 提示/按钮行
        self._button_rect = (self._w - p(PAD) - p(96), y, p(96), p(32))
        # 备课中的「取消」就长在主按钮上：位置不变，老师的手不用重新找
        self._cancel_rect = self._button_rect
        self._h = y + p(32) + p(PAD)

    @staticmethod
    def _hit(rect: tuple[int, int, int, int], x: int, y: int) -> bool:
        left, top, width, height = rect
        return left <= x < left + width and top <= y < top + height

    # ---------- 交互 ----------

    def _on_hot(self, hot: bool) -> None:
        self._hot = hot
        self._paint()

    def _on_files(self, paths: list[str]) -> None:
        # 这段是在 OLE 的 Drop 回调里跑的：异常一旦出去，OLE 只当这次拖放失败，
        # 界面上就是“松手没反应”。兜住并记日志，至少留下线索。
        try:
            self.add(paths)
        except Exception as exc:  # noqa: BLE001 - OLE 回调里任何异常都等于“拖放失败”
            from .config import log

            log(f"拖拽收文件失败：{type(exc).__name__}: {exc}")
            self._say("这份没能收下，换个方式再试一次")

    def _on_move(self, x: int, y: int) -> None:
        window = self._window
        if window is None:
            return
        if self._press is not None:
            # 拖动中：位移按屏幕坐标算（客户区坐标会跟着窗口一起走，算不出位移）
            px, py = self._press_screen
            sx, sy = cursor_pos()
            dx, dy = sx - px, sy - py
            if not self._moved and max(abs(dx), abs(dy)) <= DRAG_SLOP:
                return
            if not self._moved:
                self._moved = True
                self._hover = None
                self._paint()
            window.move(self._press_origin[0] + dx, self._press_origin[1] + dy)
            return
        row = self._row_at(x, y)
        if row is None:
            key: str | None = None
        else:
            key = row.path or row.name
        if key != self._hover:
            self._hover = key
            self._paint()

    def _row_at(self, x: int, y: int) -> _Row | None:
        for row in self._rows[:ROWS_VISIBLE]:
            if self._hit(row.rect, x, y):
                return row
        return None

    def _on_down(self, x: int, y: int) -> None:
        if self._window is None:
            return
        self._moved = False
        self._press = (x, y)
        self._press_origin = (self._window.x, self._window.y)
        self._press_screen = (self._window.x + x, self._window.y + y)

    def _on_up(self, x: int, y: int) -> None:
        if self._window is None or self._press is None:
            return
        self._press = None
        if self._moved:                     # 拖过 = 只是挪了个位置，不算点击
            self._moved = False
            self._paint()
            return
        self._click(x, y)

    def _on_capture_lost(self) -> None:
        """拖到一半捕获被抢走：松手消息收不到了，别把“正按着”留在状态里。"""
        self._press = None
        if self._moved:
            self._moved = False
            self._paint()

    def _click(self, x: int, y: int) -> None:
        if self._phase == PREP:
            if self._hit(self._cancel_rect, x, y):
                self._cancel_asked = True
                self._stopping = True
                self._say("正在停下…")
                self._paint()
                return
            if self._hit(self._close_rect, x, y):
                self._close()
            return
        if self._phase == DONE:
            if self._hit(self._close_rect, x, y):
                self._close()
            return
        if not (0 <= x < self._w and 0 <= y < self._h):
            # 点窗外＝关掉，和右键菜单一致。清单已经在 `session` 里，关框不丢东西。
            # 已经排上自动备课的，就把这次读完再走——拖进来本来就是让它读。
            if self._phase == EDIT and self._auto_at is not None:
                self._auto_at = None
                self._reprep = True
                self._pending = self._payload()
            self._close()
            return
        row = self._row_at(x, y)
        if row is not None:
            if self._hit(row.close, x, y):
                self._remove(row)
                return
            if row.path:                    # 点行主体＝这份成为当前
                self._choose(row)
                return
        if self._phase == FAIL and self._hit(self._button_rect, x, y):
            # 失败后老师亲手点的「再试一次」：现在就备一次
            self._reprep = True
            self._pending = self._payload()
            return
        if self._hit(self._close_rect, x, y):
            if self._phase == EDIT and self._auto_at is not None:
                self._auto_at = None
                self._reprep = True
                self._pending = self._payload()
            self._close()

    # ---------- 画 ----------

    def _paint(self) -> None:
        window = self._window
        if window is None:
            return
        self._dirty = False
        image = self._render()
        bgra = _to_bgra(image)
        window.set_hit_map(bgra[:, :, 3])
        window.push(bgra)

    def _render(self) -> Image.Image:
        now = time.monotonic()
        p = self._px
        draw = aa.Canvas((self._w, self._h))
        draw.rounded_rectangle(
            (0, 0, self._w - 1, self._h - 1), radius=p(12), fill=BG, outline=BORDER
        )
        draw.text((p(PAD), p(PAD)), "这一课用哪些资料", font=self._font_title, fill=INK)
        # 右上角 ×：标准窗口的关闭位置，不再占底部一个按钮位
        cx, cy, cw, ch = self._close_rect
        draw.rounded_rectangle((cx, cy, cx + cw, cy + ch), radius=p(6), fill=HOVER)
        draw.text((cx + cw // 2, cy + ch // 2), "×",
                  font=self._font_sub, fill=MUTED, anchor="mm")
        draw.text(
            (p(PAD), p(PAD) + p(26)),
            self._subtitle(),
            font=self._font_sub, fill=MUTED,
        )
        self._paint_box(draw)
        # 当前只算一次：每行都去 stat 一遍等于一帧六次磁盘调用
        main = self._current_main()
        for row in self._rows[:ROWS_VISIBLE]:
            self._paint_row(draw, row, now, main)
        if self._overflow:
            draw.text(
                (p(PAD) + p(4), self._rows_end + p(2)),
                f"还有 {self._overflow} 份没显示（都已收下）",
                font=self._font_sub, fill=MUTED,
            )
        if self._note:
            draw.text((p(PAD), self._note_y), self._note,
                      font=self._font_sub, fill=ACCENT)
        if self._phase in (PREP, FAIL):
            # 编辑态没有主按钮：拖进来就自动读，老师不需要再点一下
            self._paint_button(
                draw, self._button_rect, self._primary_label(),
                primary=True, enabled=True,
            )
        return draw.finish()

    def _subtitle(self) -> str:
        """副标题：放映时说清楚"当前跟着屏幕走"，不然老师点不动会以为坏了。"""
        locked = self._session.locked
        if self._phase == EDIT and locked:
            return f"正在放映《{os.path.basename(locked)}》，当前跟着屏幕走。"
        return _SUBTITLES.get(self._phase, _SUBTITLES[EDIT])

    def _primary_label(self) -> str:
        if self._phase == PREP:
            return "取消"
        if self._phase == FAIL:
            return "再试一次"
        return ""

    def _paint_box(self, draw: aa.Canvas) -> None:
        p = self._px
        left, top, width, height = self._box
        if self._phase != EDIT:
            self._paint_status(draw, left, top, width, height)
            return
        draw.rounded_rectangle(
            (left, top, left + width, top + height), radius=p(10),
            fill=HOT_BG if self._hot else HOVER,
            outline=ACCENT if self._hot else BORDER,
        )
        if not self._rows:
            title = "松手就加入" if self._hot else "把资料拖到这里"
            draw.text((left + width // 2, top + height // 2 - p(8)), title,
                      font=self._font_title, fill=ACCENT if self._hot else INK,
                      anchor="mm")
            draw.text((left + width // 2, top + height // 2 + p(14)),
                      "文件或文件夹都行，一次拖几份也行",
                      font=self._font_sub, fill=MUTED, anchor="mm")
        else:
            title = "松手就加入" if self._hot else f"已收 {len(self._rows)} 份 · 马上开始读"
            draw.text((left + width // 2, top + height // 2 - p(6)), title,
                      font=self._font_title if self._hot else self._font_sub,
                      fill=ACCENT if self._hot else INK, anchor="mm")
            hint = "松手就收下" if self._hot else "点一行换当前；接着拖也收，拖完一起读"
            draw.text((left + width // 2, top + height // 2 + p(14)), hint,
                      font=self._font_sub, fill=MUTED, anchor="mm")

    def _paint_status(self, draw: aa.Canvas, left: int, top: int,
                      width: int, height: int) -> None:
        """备课中和结果都画回原地：老师的视线本来就停在这个框上。"""
        p = self._px
        cx = left + width // 2
        if self._phase == FAIL:
            outline = BAD
        elif self._phase == DONE:
            outline = OK
        else:
            outline = ACCENT
        draw.rounded_rectangle(
            (left, top, left + width, top + height), radius=p(10),
            fill=HOT_BG if self._phase != PREP else HOVER, outline=outline,
        )
        if self._phase == PREP:
            draw.text((cx, top + p(24)), "正在停下…" if self._stopping else "正在备课…",
                      font=self._font_title,
                      fill=ACCENT, anchor="mm")
            bar_left, bar_w = left + p(30), width - p(60)
            bar_top = top + p(46)
            draw.rounded_rectangle(
                (bar_left, bar_top, bar_left + bar_w, bar_top + p(6)),
                radius=p(3), fill=LINE,
            )
            ratio = self._done / self._total if self._total else 0.0
            filled = int(bar_w * ratio)
            if filled > 0:
                draw.rounded_rectangle(
                    (bar_left, bar_top, bar_left + max(p(6), filled), bar_top + p(6)),
                    radius=p(3), fill=ACCENT,
                )
            if self._stopping:
                detail = "这一份读完就停，清单都留着"
            elif self._total:
                detail = f"已读 {self._done}/{self._total} 页"
            else:
                detail = "正在拆课件…"
            draw.text((cx, bar_top + p(24)), detail, font=self._font_sub,
                      fill=MUTED, anchor="mm")
            return
        if self._phase == DONE:
            draw.text((cx, top + p(30)), "√ 备好了", font=self._font_title,
                      fill=OK, anchor="mm")
            label = fit_text(self._status, width - p(30), max(9, p(11)))
            draw.text((cx, top + p(58)), label, font=self._font_sub,
                      fill=MUTED, anchor="mm")
            return
        draw.text((cx, top + p(26)), "× 没备成", font=self._font_title,
                  fill=BAD, anchor="mm")
        label = fit_text(self._status, width - p(30), max(9, p(11)))
        draw.text((cx, top + p(52)), label, font=self._font_sub,
                  fill=INK, anchor="mm")
        draw.text((cx, top + p(76)), "清单还留着：补一份能读的资料会自动重读，也可以点“再试一次”",
                  font=self._font_sub, fill=MUTED, anchor="mm")

    def _paint_row(self, draw: aa.Canvas, row: _Row, now: float,
                   main: str | None = None) -> None:
        p = self._px
        left, top, width, height = row.rect
        is_main = bool(row.path and main and same_file(row.path, main))
        if self._hover == (row.path or row.name):
            draw.rounded_rectangle(
                (left, top, left + width, top + height - p(2)),
                radius=p(6), fill=HOVER,
            )
        elif is_main:
            draw.rounded_rectangle(
                (left, top, left + width, top + height - p(2)),
                radius=p(6), fill=HOT_BG,
            )

        # 圆点：单选的通用语言——"这几行里挑一个"，不用解释颜色含义
        dot_d = p(14)
        dot_x = left + p(8)
        dot_y = top + (height - dot_d) // 2
        if is_main:
            draw.ellipse((dot_x, dot_y, dot_x + dot_d, dot_y + dot_d),
                         fill=ACCENT, outline=ACCENT)
        else:
            draw.ellipse((dot_x, dot_y, dot_x + dot_d, dot_y + dot_d),
                         outline=(180, 178, 169, 255))

        # 「当前」徽章：直接写出来，零学习成本
        badge_w = 0
        if is_main:
            badge_w = p(40)
            badge_x = row.close[0] - p(8) - badge_w
            badge_y = top + (height - p(18)) // 2
            draw.rounded_rectangle(
                (badge_x, badge_y, badge_x + badge_w, badge_y + p(18)),
                radius=p(9), fill=ACCENT,
            )
            draw.text((badge_x + badge_w // 2, badge_y + p(9)), "当前",
                      font=self._font_sub, fill=WHITE, anchor="mm")

        alpha = 1.0
        if row.added:
            alpha = max(0.0, min(1.0, (now - row.added) / FADE))
        color = INK
        if alpha < 1.0:
            color = (int(color[0] + (255 - color[0]) * (1 - alpha)),
                     int(color[1] + (255 - color[1]) * (1 - alpha)),
                     int(color[2] + (255 - color[2]) * (1 - alpha)), 255)
        label = row.name
        # 文件名可用宽 = 整行 − 圆点区 − ×区 − 徽章区（选中时）
        text_w = width - p(32) - p(38) - (badge_w + p(8) if is_main else 0)
        label = fit_text(label, text_w, max(10, p(12.5)))
        draw.text((left + p(32), top + height // 2 + p(int((1 - alpha) * 6))),
                  label, font=self._font_row, fill=color, anchor="lm")
        cx, cy, cw, ch = row.close
        hovered = self._hover == (row.path or row.name)
        if hovered:
            draw.text((cx + cw // 2, cy + ch // 2), "×",
                      font=self._font_sub, fill=ACCENT, anchor="mm")
        else:
            inset = p(10)
            draw.line([(cx + inset, cy + ch // 2), (cx + cw - inset, cy + ch // 2)],
                      fill=MUTED, width=max(1, p(1)))

    def _paint_button(self, draw: aa.Canvas, rect: tuple[int, int, int, int],
                      label: str, *, primary: bool, enabled: bool = True) -> None:
        p = self._px
        left, top, width, height = rect
        if not enabled:
            fill, outline, color = LINE, LINE, MUTED
        elif primary:
            fill, outline, color = ACCENT, ACCENT, WHITE
        else:
            fill, outline, color = WHITE, BORDER, INK
        draw.rounded_rectangle(
            (left, top, left + width, top + height), radius=p(8),
            fill=fill, outline=outline,
        )
        draw.text((left + width // 2, top + height // 2), label,
                  font=self._font_row, fill=color, anchor="mm")
