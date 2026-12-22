"""读取“老师现在放到第几页”：通过 COM 问 WPS / PowerPoint 要放映页码。

只用动态绑定（`dynamic.Dispatch`），不用早绑定缓存（gencache）：WPS 不兼容
早绑定，会直接报类型错误。实测读一次约 3 毫秒。

关键点：**绝不能顺手把 PowerPoint/WPS 拉起来**。所以先 `GetActiveObject`
找已经在跑的实例；找不到就返回“没在放映”，而不是用 `Dispatch` 新建一个。

注册名有两个都问（2026-10-25）：WPS 演示兼容 PowerPoint 的注册名
（"PowerPoint.Application"），另外还注册了自家的（"KWPP.Application"）。
只装一家的机器上，两个名字要么连到同一个实例、要么只有一家答得上来；
两家同时开着才有得挑——**谁真的在放幻灯片就听谁的**，都没在放就按注册名
顺序（PowerPoint 名字在前，和旧版行为一致）。

还有一个坑：切页动画的瞬间 `CurrentShowPosition` 会返回 0（OpenLP 在
PowerPoint 2013 上踩过，记在它源码注释里）。0 不是页码——拿 0 去答题就是
安静地答错页，所以这一瞬当“读不到”，返回 None。
"""

from __future__ import annotations

import time

import win32com.client
import win32com.client.dynamic

_PROGIDS = ("PowerPoint.Application", "KWPP.Application")

# 注册名 -> 已挂上的实例。挂过的不重挂；实例答不上话了（多半关了）在取属性时踢掉。
_apps: dict[str, object] = {}

# 对方正忙（冷启动、正在打开课件、切页）时，COM 会把调用打回来（RPC_E_*）。
# 这一拍问不出来很正常，但**不能当成"课件关了"**：歇一秒再问，别每 0.4 秒
# 反复去敲一个正忙的实例——那正是 2026-11-03 打开课件时进程消失的触发源。
_BUSY_COOLDOWN_S = 1.0
_busy_until = 0.0
_failed = False


def _note_failure() -> None:
    """这次读失败不是"没开课件"，是对方这一拍不答话：退让一秒再问。"""
    global _busy_until, _failed
    _busy_until = time.monotonic() + _BUSY_COOLDOWN_S
    _failed = True


def _attach_all() -> None:
    """把正在运行的演示软件都挂上。没在跑的那个名字挂不上，跳过即可。"""
    for name in _PROGIDS:
        if name not in _apps:
            try:
                _apps[name] = win32com.client.GetActiveObject(name)
            except Exception:
                pass


def _drop(app: object, *, failed: bool = True) -> None:
    """踢掉一个答不上话的实例。

    `failed=False` 表示"实例还在，只是这会儿没有打开的课件"——这是正常状态，
    不能触发退让，否则老师关掉课件后我们会一直以为它忙、永远报不出"已关闭"。
    """
    if failed:
        _note_failure()
    for name, attached in list(_apps.items()):
        if attached is app:
            del _apps[name]


def _presenting(app: object) -> bool:
    try:
        return int(app.SlideShowWindows.Count) >= 1
    except Exception:
        _drop(app)
        return False


def _usable(app: object) -> bool:
    """老师真能看见的实例才认。

    WPS 关掉文档后进程常驻，COM 里还留着一个 `Visible=0`、`Windows.Count=0`
    的隐形空壳，而且它还抱着上次那份课件。只按"能读出文件名"就认它，会得到
    “已打开课件”却永远读不到页码、也永远跟不到老师新开的那份——这就是
    “先开助教、再开课件，助教看不到课件”的根。放映中的实例另算（放映窗口在）。
    """
    try:
        visible = bool(app.Visible)
    except Exception:
        # 问不出来就别乱判：老版本 Office 和测试替身都没有这个属性
        return True
    if visible:
        return True
    try:
        return int(app.Windows.Count) >= 1
    except Exception:
        return True


def _candidates() -> list[object]:
    """该听谁的话，按顺序排好：正在放映的在前，同档按注册名顺序。"""
    _attach_all()
    apps = list(_apps.values())
    presenting = [app for app in apps if _presenting(app)]
    front = {id(app) for app in presenting}
    rest = [app for app in _apps.values() if id(app) not in front]
    return presenting + rest


def current_page() -> int | None:
    """正在放映时返回当前页码（从 1 开始）；没在放映返回 None。"""
    for app in _candidates():
        try:
            windows = app.SlideShowWindows
            if int(windows.Count) < 1:
                continue
            page = int(windows(1).View.CurrentShowPosition)
        except Exception:
            _drop(app)
            continue
        if page >= 1:
            return page
    return None


def snapshot() -> tuple[str | None, int | None, bool]:
    """课件路径、当前页码、是否放映中——三样从**同一个**演示实例读，保证互相配对。

    以前文件、页码分开各问各的：双开两份课件（上一份没关就开了新的）时，
    文件可能来自甲、页码来自乙，数字人从此答的全是另一份的页。
    有实例在放映就听它的（文件=它正在放的那份）；都没在放，才读编辑窗口。
    """
    for app in _candidates():
        try:
            windows = app.SlideShowWindows
            if int(windows.Count) < 1:
                continue
            page = int(windows(1).View.CurrentShowPosition)
        except Exception:
            _drop(app)
            continue
        if page >= 1:
            return _file_of(app), page, True
    for app in _candidates():
        if not _usable(app):
            continue
        try:
            page = int(app.ActiveWindow.View.Slide.SlideIndex)
        except Exception:
            # 没打开课件也是这个报错：实例还在，只是手里空着
            _drop(app, failed=False)
            continue
        return _file_of(app), page, False
    return None, None, False


def _file_of(app: object) -> str | None:
    try:
        return str(app.ActivePresentation.FullName)
    except Exception:
        try:
            return str(app.Presentations(1).FullName)
        except Exception:
            return None


def open_files() -> list[str]:
    """所有打开着的课件（含没在放映的），按出现顺序。

    双开两份时卡片要靠它说一句"还开着《x》"，右键靠它给"改用"；
    只读，取不到就当没有，绝不因为一份读失败影响别的。
    """
    result: list[str] = []
    for app in _candidates():
        try:
            items = app.Presentations
            count = int(items.Count)
        except Exception:
            _drop(app)
            continue
        for index in range(1, count + 1):
            try:
                name = str(items(index).FullName)
            except Exception:
                name = ""
            if name and name not in result:
                result.append(name)
    return result


def editing_page() -> int | None:
    """没在放映时，编辑窗口里当前选中的那一页；取不到返回 None。"""
    for app in _candidates():
        if not _usable(app):
            continue
        try:
            return int(app.ActiveWindow.View.Slide.SlideIndex)
        except Exception:
            _drop(app, failed=False)
            continue
    return None


def current_file() -> str | None:
    """正在放映/打开的那份课件的完整路径；取不到返回 None。"""
    for app in _candidates():
        if not _usable(app):
            continue
        try:
            return str(app.ActivePresentation.FullName)
        except Exception:
            pass
        try:
            return str(app.Presentations(1).FullName)
        except Exception:
            # 连 Presentations 都是空的：实例还在，只是没开课件
            _drop(app, failed=False)
    return None


def poll() -> tuple[str | None, int | None, bool] | None:
    """盯课件用的一拍读数。

    `None` 表示**这一拍问不出来**（对方正冷启动、正在开文件、正在退出）：
    调用方要保留上一次的读数，不能当成"课件关了"。
    """
    global _failed
    if time.monotonic() < _busy_until:
        return None
    _failed = False
    try:
        result = snapshot()
    except Exception:
        _note_failure()
        return None
    return None if _failed else result


def reset() -> None:
    """COM 线程收尾：把挂着的实例全部放掉。

    这些代理是在调用 `CoInitialize` 的那个线程里拿到的，必须**在同一个线程、
    在 `CoUninitialize` 之前**释放。留给解释器退出或别的线程去回收，
    轻则报错，重则访问违例。
    """
    global _failed, _busy_until
    _apps.clear()
    _failed = False
    _busy_until = 0.0
