"""导入形象包：选文件夹或 zip，体检过了才收，同名先问再备份。

这里的判据都是"用户会看到什么"：拒收要说得出哪一步不对、坏包不许落地、
覆盖要留一份能退回去的旧包。
"""

from __future__ import annotations

import errno
import json
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from digital_human import sound
from digital_human.avatar import importing, library


@pytest.fixture
def user_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(library, "data_dir", lambda: tmp_path)
    return tmp_path / "characters"


def _make_pack(root: Path, name: str = "小熊", canvas=(200, 300), states=None,
               marker: str = "") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    frames = root / "frames"
    frames.mkdir(exist_ok=True)
    states = states or {"idle": ["idle-0.png"]}
    for files in states.values():
        for file in files:
            path = frames / file
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                Image.new("RGBA", (100, 150), (200, 80, 40, 255)).save(path)
    spec = {"name": name, "canvas": list(canvas), "states": states}
    (root / "avatar.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    if marker:
        (root / "version.txt").write_text(marker, encoding="utf-8")
    return root


def test_healthy_pack_imports_and_leaves_no_scratch(user_dir, tmp_path) -> None:
    src = _make_pack(tmp_path / "src")

    result = importing.import_pack(src)

    assert result.ok, result.message
    assert result.pack_id == "小熊"
    installed = user_dir / "小熊"
    assert (installed / "avatar.json").is_file()
    assert (installed / "frames" / "idle-0.png").is_file()
    assert [p.name for p in user_dir.iterdir()] == ["小熊"]


def test_pack_inside_one_wrapper_folder_is_found(user_dir, tmp_path) -> None:
    _make_pack(tmp_path / "src" / "小熊")

    result = importing.import_pack(tmp_path / "src")

    assert result.ok, result.message


def test_zip_pack_imports(user_dir, tmp_path) -> None:
    src = _make_pack(tmp_path / "src")
    archive = tmp_path / "小熊.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        for path in src.rglob("*"):
            if path.is_file():
                zf.write(path, Path("小熊") / path.relative_to(src))

    result = importing.import_pack(archive)

    assert result.ok, result.message
    assert (user_dir / "小熊" / "frames" / "idle-0.png").is_file()


def test_gbk_zip_names_are_decoded() -> None:
    """Windows 自带压缩不打 UTF-8 标记，中文名读进来是 cp437 乱码。"""
    mojibake = "眨眼中.png".encode("gbk").decode("cp437")

    assert importing.decode_zip_name(mojibake, 0) == "眨眼中.png"
    assert importing.decode_zip_name("眨眼中.png", 0x800) == "眨眼中.png"


def test_zip_slip_is_refused(user_dir, tmp_path) -> None:
    archive = tmp_path / "evil.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("../evil.txt", "x")

    result = importing.import_pack(archive)

    assert not result.ok
    assert ".." in result.message
    assert not (tmp_path / "characters").exists() or not any(
        p.name == "evil.txt" for p in tmp_path.rglob("evil.txt")
    )


def test_builtin_name_is_refused(user_dir, tmp_path) -> None:
    result = importing.import_pack(_make_pack(tmp_path / "src", name="anan"))

    assert not result.ok
    assert "重名" in result.message


def test_builtin_display_name_is_refused_too(user_dir, tmp_path, monkeypatch) -> None:
    """列表认显示名：内置 anan 显示「安安」，用户包也叫「安安」会出现两行同名。"""
    monkeypatch.setattr(
        importing, "builtin_choices", lambda: [("anan", "安安", "内置")],
    )

    result = importing.import_pack(_make_pack(tmp_path / "src", name="安安"))

    assert not result.ok
    assert "重名" in result.message


def test_dot_name_is_refused(user_dir, tmp_path) -> None:
    """点开头的目录会被列表跳过，所以从源头就不许起这种名字。"""
    result = importing.import_pack(_make_pack(tmp_path / "src", name=".hidden"))

    assert not result.ok
    assert "点开头" in result.message


def test_write_failure_tells_the_user_instead_of_raising(user_dir, tmp_path, monkeypatch) -> None:
    """磁盘满、U 盘写保护、杀毒锁文件都会在这里变成 OSError，不能让窗口静默。"""

    def broken_install(root, pack_id):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(importing, "_install", broken_install)

    result = importing.import_pack(_make_pack(tmp_path / "src"))

    assert not result.ok
    assert "磁盘满了" in result.message
    assert not (user_dir / "小熊").exists()
    # 暂存的半成品也得清掉
    assert not user_dir.exists() or list(user_dir.iterdir()) == []


def test_too_many_files_are_refused_before_copying(user_dir, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(importing, "MAX_PACK_FILES", 1)

    result = importing.import_pack(_make_pack(tmp_path / "src"))

    assert not result.ok
    assert "太大" in result.message
    assert not user_dir.exists() or list(user_dir.iterdir()) == []


def test_zip_over_the_size_cap_is_refused(user_dir, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(importing, "MAX_PACK_BYTES", 1024 * 1024)
    src = _make_pack(tmp_path / "src")
    (src / "frames" / "big.bin").write_bytes(b"x" * (2 * 1024 * 1024))
    archive = tmp_path / "big.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in src.rglob("*"):
            if path.is_file():
                zf.write(path, Path("小熊") / path.relative_to(src))

    result = importing.import_pack(archive)

    assert not result.ok
    assert "太大" in result.message
    assert not user_dir.exists() or list(user_dir.iterdir()) == []


def test_canvas_that_would_not_fit_is_refused(user_dir, tmp_path) -> None:
    result = importing.import_pack(_make_pack(tmp_path / "src", canvas=(800, 600)))

    assert not result.ok
    assert "画布" in result.message


def test_missing_idle_is_refused(user_dir, tmp_path) -> None:
    src = _make_pack(tmp_path / "src", states={"blink": ["blink-0.png"]})

    result = importing.import_pack(src)

    assert not result.ok
    assert "idle" in result.message


def test_image_outside_the_pack_is_refused(user_dir, tmp_path) -> None:
    src = _make_pack(tmp_path / "src", states={"idle": ["../evil.png"]})
    Image.new("RGBA", (10, 10)).save(tmp_path / "evil.png")

    result = importing.import_pack(src)

    assert not result.ok
    assert ".." in result.message


def test_overwrite_asks_first_then_keeps_one_backup(user_dir, tmp_path) -> None:
    first = _make_pack(tmp_path / "v1", marker="第一版")
    assert importing.import_pack(first).ok

    second = _make_pack(tmp_path / "v2", marker="第二版")
    asked = importing.import_pack(second)
    assert not asked.ok and asked.needs_overwrite
    assert (user_dir / "小熊" / "version.txt").read_text(encoding="utf-8") == "第一版"

    done = importing.import_pack(second, overwrite=True)
    assert done.ok, done.message
    assert (user_dir / "小熊" / "version.txt").read_text(encoding="utf-8") == "第二版"
    backups = [p.name for p in user_dir.iterdir() if p.name.startswith("小熊.bak-")]
    assert len(backups) == 1
    assert (user_dir / backups[0] / "version.txt").read_text(encoding="utf-8") == "第一版"


def test_unknown_state_only_warns_and_suggests_the_close_name(user_dir, tmp_path) -> None:
    src = _make_pack(tmp_path / "src", states={
        "idle": ["idle-0.png"],
        "speeking": ["s.png"],
    })

    result = importing.import_pack(src)

    assert result.ok, result.message
    assert any("speaking" in note and "不在时机清单" in note for note in result.details)


def test_unplayable_sound_is_only_a_hint(user_dir, tmp_path) -> None:
    src = _make_pack(tmp_path / "src")
    sound.write_wav(src / "sounds" / "working.wav", "take")

    result = importing.import_pack(src)

    assert result.ok, result.message
    assert any("永远播不到" in note for note in result.details)


def test_non_portable_data_dir_is_told_honestly(user_dir, tmp_path, monkeypatch) -> None:
    """数据目录退到系统用户文件夹时，要明说"不会跟着文件夹拷走"，不能还宣传便携。"""
    from digital_human import config

    monkeypatch.setattr(config, "local_app_data", lambda: tmp_path)

    result = importing.import_pack(_make_pack(tmp_path / "src"))

    assert result.ok, result.message
    assert any("拷走" in note for note in result.details)
