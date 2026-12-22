"""自动更新核心链路：版本比较、清单校验、下载校验、解压安全、安装脚本。"""

from __future__ import annotations

import hashlib
import importlib.util
import os
import zipfile
from pathlib import Path

import httpx
import pytest

from digital_human import update

ROOT = Path(__file__).resolve().parents[1]


def _manifest(version: str = "0.2.0", sha: str = "a" * 64, size: int = 12,
              url: str = "https://github.com/jloft198479-cyber/anan-assistant/releases/download/v0.2.0/pkg.zip") -> dict:
    return {
        "version": version,
        "notes": "修复",
        "platforms": {"windows-x64": {"url": url, "sha256": sha, "size": size}},
    }


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_version_compare_handles_v_prefix_and_multi_digit() -> None:
    assert update.version_key("v0.2.0") == (0, 2, 0)
    assert update.version_key("0.10") == (0, 10, 0)
    assert update.is_newer("0.10.0", "0.9.9") is True
    assert update.is_newer("0.2.0", "0.2.0") is False
    with pytest.raises(update.UpdateError):
        update.version_key("不是版本号")


def test_manifest_must_point_to_github_https_and_carry_sha256() -> None:
    info = update.parse_manifest(_manifest())
    assert info.version == "0.2.0" and len(info.sha256) == 64

    bad = _manifest(url="http://github.com/x/y.zip")
    with pytest.raises(update.UpdateError):
        update.parse_manifest(bad)
    bad = _manifest(url="https://example.com/x/y.zip")
    with pytest.raises(update.UpdateError):
        update.parse_manifest(bad)
    bad = _manifest(sha="xyz")
    with pytest.raises(update.UpdateError):
        update.parse_manifest(bad)
    with pytest.raises(update.UpdateError):
        update.parse_manifest({"version": "0.2", "platforms": {}})


def test_check_update_returns_info_only_when_newer() -> None:
    client = _client(lambda request: httpx.Response(200, json=_manifest("0.2.0")))

    info = update.check_update("0.1.0", client=client)
    assert info is not None and info.version == "0.2.0"
    assert update.check_update("0.2.0", client=client) is None
    assert update.check_update("0.3.0", client=client) is None


def test_fetch_latest_network_error_becomes_readable_message() -> None:
    def boom(request):
        raise httpx.ConnectError("offline", request=request)

    with pytest.raises(update.UpdateError) as caught:
        update.fetch_latest(client=_client(boom))
    assert "连不上更新服务器" in str(caught.value)


def test_download_verifies_sha_and_reports_progress(tmp_path: Path) -> None:
    payload = b"hello update package"
    sha = hashlib.sha256(payload).hexdigest()
    info = update.UpdateInfo(
        version="0.2.0", notes="", url="https://github.com/x/y.zip",
        sha256=sha, size=len(payload),
    )
    progress: list[tuple[int, int]] = []
    client = _client(
        lambda request: httpx.Response(
            200, content=payload, headers={"content-length": str(len(payload))}
        )
    )
    dest = tmp_path / "update.zip"

    got = update.download_update(
        info, dest, client=client, progress=lambda done, total: progress.append((done, total))
    )

    assert got == dest
    assert dest.read_bytes() == payload
    assert progress and progress[-1][0] == len(payload)
    assert not (tmp_path / "update.zip.part").exists()


def test_download_rejects_wrong_checksum_and_leaves_nothing(tmp_path: Path) -> None:
    payload = b"tampered"
    info = update.UpdateInfo(
        version="0.2.0", notes="", url="https://github.com/x/y.zip",
        sha256="0" * 64, size=len(payload),
    )
    client = _client(lambda request: httpx.Response(200, content=payload))
    dest = tmp_path / "update.zip"

    with pytest.raises(update.UpdateError) as caught:
        update.download_update(info, dest, client=client)

    assert "校验" in str(caught.value)
    assert not dest.exists() and not (tmp_path / "update.zip.part").exists()


def _make_zip(path: Path, files: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return path


def test_extract_update_requires_exe_and_blocks_traversal(tmp_path: Path) -> None:
    good = _make_zip(
        tmp_path / "good.zip",
        {update.EXE_NAME: b"MZ", "_internal/a.txt": b"x"},
    )
    dest = update.extract_update(good, tmp_path / "out")
    assert (dest / update.EXE_NAME).is_file()
    assert (dest / "_internal" / "a.txt").read_bytes() == b"x"

    no_exe = _make_zip(tmp_path / "noexe.zip", {"readme.txt": b"x"})
    with pytest.raises(update.UpdateError):
        update.extract_update(no_exe, tmp_path / "out2")

    evil = _make_zip(tmp_path / "evil.zip", {update.EXE_NAME: b"MZ", "../evil.txt": b"x"})
    with pytest.raises(update.UpdateError):
        update.extract_update(evil, tmp_path / "out3")
    assert not (tmp_path / "evil.txt").exists()

    with_data = _make_zip(
        tmp_path / "withdata.zip",
        {update.EXE_NAME: b"MZ", "data/settings.json": b"secret"},
    )
    safe = update.extract_update(with_data, tmp_path / "out4")
    assert (safe / update.EXE_NAME).is_file()
    assert not (safe / "data").exists(), "更新包里的 data 不许碰用户数据"


def test_updater_script_is_ascii_and_never_mirrors_or_touches_data() -> None:
    script = update.updater_script()
    assert script.isascii()
    assert "/mir" not in script.lower(), "镜像会删掉老师自己放进安装目录的文件"
    assert "copy-item" in script.lower() and "copy verification failed" in script
    assert "old-files" in script and "RESTORED|" in script
    assert "--pet" in script
    assert "-status" in script
    assert "WAIT|parent process is still running" in script, (
        "旧进程 60 秒没退时不许再拉新实例（双开），要写 WAIT 状态并干净退出"
    )


def _run_install_script(
    tmp_path: Path, source: Path, target: Path, status: Path, failpoint: str = ""
) -> None:
    """用已经退出的父进程号跑真 PowerShell；测试环境不弹任何窗口。"""
    import os
    import subprocess

    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    script = work / "install.ps1"
    script.write_text(update.updater_script(), encoding="utf-8")
    powershell = Path(os.environ.get("systemroot", r"C:\Windows")) / (
        "System32/WindowsPowerShell/v1.0/powershell.exe"
    )
    env = dict(os.environ, ANAN_UPDATE_TEST="1")
    subprocess.run(
        [
            str(powershell), "-noprofile", "-executionpolicy", "bypass", "-file", str(script),
            "-parentpid", "999999", "-source", str(source), "-target", str(target),
            "-exe", str(target / update.EXE_NAME), "-log", str(work / "updater.log"),
            "-status", str(status), "-failpoint", failpoint,
        ],
        check=True, capture_output=True, timeout=90, env=env,
    )


@pytest.mark.skipif(
    not (Path(os.environ.get("systemroot", r"C:\Windows")) /
         "System32/WindowsPowerShell/v1.0/powershell.exe").exists(),
    reason="需要 Windows PowerShell",
)
def test_real_install_script_keeps_user_files_and_restores_a_bad_update(tmp_path: Path) -> None:
    """真实替换失败：旧 exe 还原、新增文件撤掉，个人文件和 data 不删。"""
    target = tmp_path / "安装目录"
    target.mkdir()
    exe = target / update.EXE_NAME
    exe.write_bytes(b"old-exe")
    (target / "old.dll").write_bytes(b"old-dll")
    (target / "老师的课件.pptx").write_bytes(b"keep-me")
    (target / "data").mkdir()
    (target / "data" / "settings.json").write_text("keep-key", encoding="utf-8")

    source = tmp_path / "new"
    source.mkdir()
    (source / update.EXE_NAME).write_bytes(b"new-exe")
    (source / "new.dll").write_bytes(b"new-dll")

    status = tmp_path / "status.txt"
    _run_install_script(tmp_path, source, target, status, failpoint="aftercopy")

    overwritten = tmp_path / "work" / "overwritten-exe.bin"
    assert overwritten.read_bytes() == b"new-exe", "故障注入前主程序应已真实覆盖"
    assert status.read_text(encoding="utf-8-sig").startswith("RESTORED|")
    assert exe.read_bytes() == b"old-exe"
    assert (target / "old.dll").read_bytes() == b"old-dll"
    assert (target / "老师的课件.pptx").read_bytes() == b"keep-me"
    assert (target / "data" / "settings.json").read_text(encoding="utf-8") == "keep-key"
    assert not (target / "new.dll").exists()


@pytest.mark.skipif(
    not (Path(os.environ.get("systemroot", r"C:\Windows")) /
         "System32/WindowsPowerShell/v1.0/powershell.exe").exists(),
    reason="需要 Windows PowerShell",
)
def test_real_install_script_success_keeps_extra_files(tmp_path: Path) -> None:
    """正常覆盖：新版到位，老师额外放进目录的课件仍在，data 不动。"""
    target = tmp_path / "app"
    target.mkdir()
    (target / update.EXE_NAME).write_bytes(b"old-exe")
    (target / "老师的课件.pptx").write_bytes(b"keep-me")
    (target / "data").mkdir()
    (target / "data" / "settings.json").write_text("keep-key", encoding="utf-8")
    source = tmp_path / "new"
    source.mkdir()
    (source / update.EXE_NAME).write_bytes(b"new-exe")
    status = tmp_path / "status.txt"

    _run_install_script(tmp_path, source, target, status)

    assert status.read_text(encoding="utf-8-sig").startswith("OK|")
    assert (target / update.EXE_NAME).read_bytes() == b"new-exe"
    assert (target / "老师的课件.pptx").read_bytes() == b"keep-me"
    assert (target / "data" / "settings.json").read_text(encoding="utf-8") == "keep-key"


def _short_path(path: Path) -> str:
    """Windows 8.3 短路径；当前盘没启用短文件名时返回空串，测试据此跳过。"""
    import ctypes

    buffer = ctypes.create_unicode_buffer(32768)
    length = ctypes.windll.kernel32.GetShortPathNameW(str(path), buffer, len(buffer))
    return buffer.value if length and buffer.value.lower() != str(path).lower() else ""


@pytest.mark.skipif(os.name != "nt", reason="需要 Windows 短路径")
def test_short_source_paths_restore_every_file(tmp_path: Path) -> None:
    """传 8.3 短路径时，不能按长路径长度切相对路径，否则漏备份、漏删除。"""
    target = tmp_path / "app"
    target.mkdir()
    (target / update.EXE_NAME).write_bytes(b"old-exe")
    (target / "old.dll").write_bytes(b"old-dll")
    source = tmp_path / "new-source-with-a-long-name"
    source.mkdir()
    (source / update.EXE_NAME).write_bytes(b"new-exe")
    (source / "new.dll").write_bytes(b"new-dll")
    short_source = _short_path(source)
    if not short_source:
        pytest.skip("此临时目录没有可用的 8.3 短路径")
    status = tmp_path / "status.txt"

    _run_install_script(
        tmp_path, Path(short_source), target, status, failpoint="missing"
    )

    assert status.read_text(encoding="utf-8-sig").startswith("RESTORED|")
    assert (target / update.EXE_NAME).read_bytes() == b"old-exe"
    assert (target / "old.dll").read_bytes() == b"old-dll"
    assert not (target / "new.dll").exists()


@pytest.mark.skipif(
    not (Path(os.environ.get("systemroot", r"C:\Windows")) /
         "System32/WindowsPowerShell/v1.0/powershell.exe").exists(),
    reason="需要 Windows PowerShell",
)
def test_missing_new_main_program_is_restored(tmp_path: Path) -> None:
    """复制后主程序不在：不能留下一个打不开的目录，必须还原旧 exe。"""
    target = tmp_path / "app"
    target.mkdir()
    exe = target / update.EXE_NAME
    exe.write_bytes(b"old-exe")
    source = tmp_path / "new"
    source.mkdir()
    (source / update.EXE_NAME).write_bytes(b"new-exe")
    status = tmp_path / "status.txt"

    _run_install_script(tmp_path, source, target, status, failpoint="missing")

    assert status.read_text(encoding="utf-8-sig").startswith("RESTORED|")
    assert exe.read_bytes() == b"old-exe"
    assert not (target / "new.dll").exists()


def test_update_status_notice_is_consumed_and_only_failures_speak(tmp_path: Path) -> None:
    """成功启动不弹喜报；失败恢复要说人话，状态文件读一次就清掉。"""
    status = update.status_file()
    status.parent.mkdir(parents=True, exist_ok=True)

    status.write_text("OK|", encoding="utf-8")
    assert update.take_update_notice() is None
    assert not status.exists()

    status.write_text("RESTORED|injected", encoding="utf-8")
    notice = update.take_update_notice()
    assert notice and "已恢复原来的版本" in notice
    assert update.take_update_notice() is None

    status.write_text("WAIT|injected", encoding="utf-8")
    notice = update.take_update_notice()
    assert notice and "先没动" in notice
    assert update.take_update_notice() is None


def test_launch_updater_starts_hidden_powershell_with_paths(monkeypatch, tmp_path: Path) -> None:
    captured: dict = {}

    def fake_popen(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return object()

    monkeypatch.setattr(update.subprocess, "Popen", fake_popen)
    app_dir = tmp_path / "anan助教"
    app_dir.mkdir()
    exe = app_dir / "anan助教.exe"
    exe.write_bytes(b"MZ")
    extracted = tmp_path / "new"
    extracted.mkdir()
    work_dir = tmp_path / "work"
    work_dir.mkdir()

    update.launch_updater(extracted, parent_pid=4321, exe_path=exe, work_dir=work_dir)

    cmd = captured["cmd"]
    assert "-windowstyle" in cmd and "hidden" in cmd
    assert cmd[cmd.index("-parentpid") + 1] == "4321"
    assert cmd[cmd.index("-target") + 1] == str(app_dir)
    assert cmd[cmd.index("-exe") + 1] == str(exe)
    assert (work_dir / "install_update.ps1").is_file()


def test_make_release_zip_excludes_user_data_and_manifest_parses(tmp_path: Path) -> None:
    spec = importlib.util.spec_from_file_location(
        "make_release", ROOT / "packaging" / "make_release.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    app = tmp_path / "anan助教"
    (app / "_internal").mkdir(parents=True)
    (app / "data").mkdir()
    (app / update.EXE_NAME).write_bytes(b"MZ")
    (app / "_internal" / "lib.pyd").write_bytes(b"x")
    (app / "data" / "settings.json").write_text(
        '{"provider_keys": {"dashscope": "sk-should-not-ship"}}', encoding="utf-8"
    )
    zip_path = tmp_path / "pkg.zip"

    sha256, size = mod.write_zip(app, zip_path)

    with zipfile.ZipFile(zip_path) as archive:
        names = archive.namelist()
    assert update.EXE_NAME in names and "_internal/lib.pyd" in names
    assert not any(name.startswith("data/") for name in names)
    manifest = mod.make_manifest("0.1.0", "anan-assistant-0.1.0-win64.zip", sha256, size, "测试")
    info = update.parse_manifest(manifest)
    assert info.version == "0.1.0"
    assert info.url.startswith("https://github.com/jloft198479-cyber/anan-assistant/releases/")
