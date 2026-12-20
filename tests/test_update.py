"""自动更新核心链路：版本比较、清单校验、下载校验、解压安全、安装脚本。"""

from __future__ import annotations

import hashlib
import importlib.util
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


def test_updater_script_is_ascii_and_preserves_data() -> None:
    script = update.updater_script()
    assert script.isascii()
    assert "/mir" in script and "/xd" in script
    assert "robocopy.exe" in script
    assert "--pet" in script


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
