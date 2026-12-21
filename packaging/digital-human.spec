# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path

from PyInstaller.utils.hooks import copy_metadata

ROOT = Path(SPECPATH).parent
NAME = "anan助教"

datas = [
    (str(ROOT / "web"), "web"),
    (str(ROOT / "fixtures" / "demo_lesson"), "fixtures/demo_lesson"),
    # 给老师看的说明跟着成品走：换台电脑打开就能读，不用回仓库找。
    # 「备课资料方案」「数字人最佳方案」两份在 2026-11-19 正本重写时已归档
    # （docs/archive/），内容被正本覆盖、口径已过期——发给老师等于塞旧说法，
    # 所以不再打包。老师手上的说明书是 packaging/使用说明.txt。
    # 自定义形象：标准 + 体检脚本跟着成品走。老师（或帮他出图的 AI）拿到的
    # 是同一份文档，不用回仓库找；出完图在 frames 目录跑一遍就知道合不合格。
    (str(ROOT / "docs" / "数字人形象素材标准.md"), "."),
    (str(ROOT / "tools" / "check_avatar.py"), "tools"),
    *copy_metadata("keyring"),
]

a = Analysis(
    [str(ROOT / "packaging" / "entry.py")],
    pathex=[str(ROOT / "src")],
    binaries=[],
    datas=datas,
    hiddenimports=[
        "webview.platforms.edgechromium",
        "webview.platforms.winforms",
        "keyring.backends.Windows",
        "win32ctypes.pywin32",
        "digital_human.update",
        # 桌宠（--pet）走的是 Win32 分层窗口 + COM 读页码，这几个都是运行时才导入
        "pythoncom",
        "win32com.client",
        "win32com.client.dynamic",
        # 备课框的拖放：RegisterDragDrop 要 win32com.server.util 把 Python 类包成
        # COM 对象。它只在函数体里导入，静态分析扫不到，漏了就只能退回松手才收文件。
        "win32com.server.util",
        "win32com.server.policy",
        "PIL._tkinter_finder",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # tkinter 不能排除：桌宠崩溃提示走它（main._report_pet_crash）。
    # 桌宠窗口本身是 Win32 分层窗口，和 tkinter 无关。
    # jieba 排掉：它只是跨页检索的词法器，词典 30MB 占整包的 1/4，而这项能力默认关着。
    # 没它时 retrieval 自动降级成二字切（retrieval.bigram_tokens），功能不残缺。
    excludes=["pytest", "jieba"],
    noarchive=False,
)
pyz = PYZ(a.pure)

# tcl 运行时里有 609 个文件是时区库（_tcl_data/tzdata），桌宠从不查时区。
# U 盘上真正磨人的不是体积而是碎文件数——每少一个，教室那台老机器就少一次寻道。
a.datas = [
    item for item in a.datas
    if "_tcl_data/tzdata/" not in item[0].replace("\\", "/")
]

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=NAME,
    icon=str(ROOT / "packaging" / "anan.ico"),
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name=NAME,
)
