from __future__ import annotations

import itertools
import json
import random
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from digital_human.avatar import AvatarAnimator, AvatarError, load_pack
from digital_human.avatar.scene import CACHE_MAX, Scene


def _write(path: Path, size: tuple[int, int], color: tuple[int, int, int, int]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGBA", size, color).save(path)


def _pack(tmp_path: Path, states: dict[str, list[tuple[str, int]]],
          mouth: dict[str, int] | None = None) -> Path:
    """states: 状态 -> [(文件名, 宽度)]，高度统一 40。"""
    root = tmp_path / "pack"
    frames = root / "frames"
    frames.mkdir(parents=True, exist_ok=True)
    spec: dict[str, list[str]] = {}
    for state, items in states.items():
        spec[state] = []
        for name, width in items:
            _write(frames / name, (width, 40), (10, 20, 30, 255))
            spec[state].append(name)
    manifest: dict = {"name": "测试", "talk_fps": 8, "states": spec}
    if mouth is not None:
        manifest["mouth"] = mouth
    (root / "avatar.json").write_text(json.dumps(manifest), encoding="utf-8")
    return root


def _three_tier_pack(tmp_path: Path) -> Path:
    """三档口型包：speaking 三张，mouth 映射写着 0=大张 1=闭 2=半开。"""
    return _pack(
        tmp_path,
        {"idle": [("a.webp", 20)],
         "speaking": [("s0.webp", 20), ("s1.webp", 20), ("s2.webp", 20)]},
        mouth={"a": 0, "m": 1, "e": 2},
    )


def test_pack_pads_frames_to_one_canvas(tmp_path: Path) -> None:
    root = _pack(tmp_path, {"idle": [("a.webp", 20)], "speaking": [("b.webp", 40)]})
    pack = load_pack(root)
    assert pack.size == (40, 40)
    assert all(image.size == (40, 40) for group in pack.states.values() for image in group)


def test_pack_requires_idle(tmp_path: Path) -> None:
    root = _pack(tmp_path, {"speaking": [("a.webp", 20)]})
    with pytest.raises(AvatarError):
        load_pack(root)


def test_pack_reports_missing_image(tmp_path: Path) -> None:
    root = _pack(tmp_path, {"idle": [("a.webp", 20)]})
    (root / "frames" / "a.webp").unlink()
    with pytest.raises(AvatarError):
        load_pack(root)


def test_pack_rejects_malformed_manifest_structures(tmp_path: Path) -> None:
    """manifest 写歪结构要报 AvatarError（桌宠才能退回默认包），不能抛 AttributeError 崩掉（D10）。"""
    root = _pack(tmp_path, {"idle": [("a.webp", 20)]})
    manifest = root / "avatar.json"

    manifest.write_text(json.dumps({"states": ["idle"]}), encoding="utf-8")
    with pytest.raises(AvatarError):
        load_pack(root)

    manifest.write_text(json.dumps({"states": {"idle": [["a.webp"]]}}), encoding="utf-8")
    with pytest.raises(AvatarError):
        load_pack(root)

    manifest.write_text(
        json.dumps({"states": {"idle": ["a.webp"]}, "mouth": ["a"]}), encoding="utf-8"
    )
    with pytest.raises(AvatarError):
        load_pack(root)

    manifest.write_text(json.dumps(["not", "an", "object"]), encoding="utf-8")
    with pytest.raises(AvatarError):
        load_pack(root)


def test_unknown_state_falls_back_to_idle(tmp_path: Path) -> None:
    root = _pack(tmp_path, {"idle": [("a.webp", 20)], "thinking": [("b.webp", 20)]})
    animator = AvatarAnimator(load_pack(root), rng=random.Random(0))
    assert animator.pose("whatever", 0.0).state == "idle"
    assert animator.pose("thinking", 0.0).state == "thinking"


def test_speaking_alternates_frames_at_talk_fps(tmp_path: Path) -> None:
    root = _pack(tmp_path, {"idle": [("a.webp", 20)], "speaking": [("x.webp", 20), ("y.webp", 20)]})
    animator = AvatarAnimator(load_pack(root), rng=random.Random(0))
    assert animator.pose("speaking", 0.0).index == 0
    assert animator.pose("speaking", 0.05).index == 0
    assert animator.pose("speaking", 0.13).index == 1


def test_speaking_mouth_follows_audio_level(tmp_path: Path) -> None:
    """有音量数据时不再按固定帧率抖：声音大张嘴，静音闭嘴。"""
    root = _pack(tmp_path, {"idle": [("a.webp", 20)], "speaking": [("x.webp", 20), ("y.webp", 20)]})
    animator = AvatarAnimator(load_pack(root), rng=random.Random(0))
    assert animator.pose("speaking", 0.0, 0.0).index == 1
    assert animator.pose("speaking", 0.10, 0.8).index == 0
    assert animator.pose("speaking", 0.20, 0.05).index == 1


def test_mouth_ignores_level_changes_faster_than_hold(tmp_path: Path) -> None:
    root = _pack(tmp_path, {"idle": [("a.webp", 20)], "speaking": [("x.webp", 20), ("y.webp", 20)]})
    animator = AvatarAnimator(load_pack(root), rng=random.Random(0))
    assert animator.pose("speaking", 0.0, 0.9).index == 0
    # 70 毫秒内音量掉下去也不立刻闭嘴，否则嘴会抖
    assert animator.pose("speaking", 0.03, 0.0).index == 0
    assert animator.pose("speaking", 0.10, 0.0).index == 1


def test_single_speaking_frame_keeps_index_but_still_moves(tmp_path: Path) -> None:
    root = _pack(tmp_path, {"idle": [("a.webp", 20)], "speaking": [("x.webp", 20)]})
    animator = AvatarAnimator(load_pack(root), rng=random.Random(0))
    poses = [animator.pose("speaking", t) for t in (0.0, 0.13)]
    assert [pose.index for pose in poses] == [0, 0]
    assert poses[0].dy != poses[1].dy


def test_blink_only_when_idle_and_only_with_blink_frames(tmp_path: Path) -> None:
    root = _pack(
        tmp_path,
        {
            "idle": [("a.webp", 20)],
            "listening": [("b.webp", 20)],
            "blink": [("c.webp", 20)],
        },
    )
    animator = AvatarAnimator(load_pack(root), rng=random.Random(0))
    assert animator.pose("listening", 10.0).state == "listening"
    assert animator.pose("idle", 0.0).state == "idle"
    assert animator.pose("idle", 10.0).state == "blink"
    assert animator.pose("idle", 10.2).state == "idle"


def test_no_blink_frames_means_no_blink(tmp_path: Path) -> None:
    root = _pack(tmp_path, {"idle": [("a.webp", 20)]})
    animator = AvatarAnimator(load_pack(root), rng=random.Random(0))
    assert {animator.pose("idle", t).state for t in (0.0, 10.0, 20.0)} == {"idle"}


# ---------- 2026-10-30：口型三档 / 摆动 / 眨眼 / 插播 ----------

def test_mouth_splits_into_three_tiers_by_loudness(tmp_path: Path) -> None:
    """说话时：中位数响度＝半开，明显更响＝大张，没声音＝闭嘴。"""
    animator = AvatarAnimator(load_pack(_three_tier_pack(tmp_path)), rng=random.Random(0))
    t = 0.0

    def feed(level: float, rms: float, seconds: float = 0.6) -> int:
        nonlocal t
        pose = animator.pose("speaking", t, level, rms)
        end = t + seconds
        while t < end:
            pose = animator.pose("speaking", t, level, rms)
            t += 0.06
        return pose.index

    feed(0.6, 0.08)                  # 先说话把"本段响度中位数"立起来
    assert feed(0.6, 0.08) == 2      # 等于中位数 → 半开
    assert feed(0.9, 0.2) == 0       # 明显更响 → 大张
    assert feed(0.6, 0.08) == 2      # 回中位数 → 半开
    assert feed(0.0, 0.0) == 1       # 电平归零 → 闭嘴


def test_mouth_tiers_follow_relative_loudness_not_absolute(tmp_path: Path) -> None:
    """音量滑杆整体调响四倍，档位序列必须一模一样（分档阈值按本段中位数折算）。"""
    def run(scale: float) -> list[int]:
        animator = AvatarAnimator(load_pack(_three_tier_pack(tmp_path)), rng=random.Random(0))
        out: list[int] = []
        t = 0.0
        for level, rms in ((0.6, 0.05), (0.6, 0.05), (0.6, 0.05), (0.9, 0.12),
                           (0.9, 0.12), (0.6, 0.05), (0.6, 0.05), (0.0, 0.0), (0.0, 0.0)):
            for _ in range(6):
                out.append(animator.pose("speaking", t, level, rms * scale).index)
                t += 0.06
        return out

    assert run(1.0) == run(4.0)


def test_old_pack_without_mouth_map_still_opens_and_closes(tmp_path: Path) -> None:
    """老包没写 mouth：退回"第 0 张开、第 1 张闭"，不能崩也不能不动。"""
    root = _pack(tmp_path, {"idle": [("a.webp", 20)],
                            "speaking": [("x.webp", 20), ("y.webp", 20)]})
    animator = AvatarAnimator(load_pack(root), rng=random.Random(0))
    t = 0.0

    def feed(level: float, rms: float) -> int:
        nonlocal t
        pose = animator.pose("speaking", t, level, rms)
        for _ in range(7):
            pose = animator.pose("speaking", t, level, rms)
            t += 0.06
        return pose.index

    feed(0.6, 0.1)
    assert feed(0.9, 0.3) == 0
    assert feed(0.0, 0.0) == 1


def test_blink_gaps_are_not_fixed(tmp_path: Path) -> None:
    """眨眼间隔取对数正态：有长有短，也有下限，不会是等间隔。"""
    root = _pack(tmp_path, {"idle": [("a.webp", 20)], "blink": [("b.webp", 20)]})
    animator = AvatarAnimator(load_pack(root), rng=random.Random(7))
    starts: list[float] = []
    last = ""
    t = 0.0
    while t < 120.0:
        state = animator.pose("idle", t).state
        if state == "blink" and last != "blink":
            starts.append(t)
        last = state
        t += 0.06
    gaps = [b - a for a, b in itertools.pairwise(starts)]
    assert len(gaps) > 12
    assert min(gaps) >= 1.2 - 1e-6
    assert max(gaps) - min(gaps) > 1.0


def _blink_pack(tmp_path: Path) -> Path:
    return _pack(tmp_path, {"idle": [("a.webp", 20)], "blink": [("b.webp", 20)],
                            "speaking": [("s0.webp", 20), ("s1.webp", 20)]})


def test_blink_waits_for_a_real_pause_while_speaking(tmp_path: Path) -> None:
    """说话中只在真停顿眨：一直有声就不眨，声音归零就该眨。"""
    animator = AvatarAnimator(load_pack(_blink_pack(tmp_path)), rng=random.Random(3))
    loud = [animator.pose("speaking", i * 0.06, 0.6, 0.15).state for i in range(200)]
    assert "blink" not in loud
    quiet = [animator.pose("speaking", 12.0 + i * 0.06, 0.0, 0.0).state for i in range(200)]
    assert "blink" in quiet


def test_blink_does_not_treat_the_closed_mouth_tier_as_a_pause(tmp_path: Path) -> None:
    """闭嘴档 ≠ 停顿：电平下来了但还有声（拖长的尾音），不许拿它当眨眼时机。

    2026-10-30 的坑：闭嘴档占说话的大头，按它眨眼等于说话时一直在眨。
    """
    animator = AvatarAnimator(load_pack(_blink_pack(tmp_path)), rng=random.Random(3))
    states = [animator.pose("speaking", i * 0.06, 0.0, 0.08).state for i in range(300)]
    assert "blink" not in states


def test_sway_angles_are_quantized_and_small(tmp_path: Path) -> None:
    """身子一直在摆、角度量化到 0.2°，且不超过 0.8°（再大 2× 放大就贴边）。"""
    root = _pack(tmp_path, {"idle": [("a.webp", 20)]})
    animator = AvatarAnimator(load_pack(root), rng=random.Random(0))
    angles = [animator.pose("idle", i * 0.06).angle for i in range(600)]   # 36 秒
    assert all(abs(a) <= 0.8 + 1e-9 for a in angles)
    assert all(abs(a / 0.2 - round(a / 0.2)) < 1e-6 for a in angles)
    assert len(set(angles)) >= 5


def test_override_shows_one_frame_then_returns(tmp_path: Path) -> None:
    root = _pack(tmp_path, {"idle": [("a.webp", 20)],
                            "speaking": [("s0.webp", 20), ("s1.webp", 20)],
                            "nod": [("k.webp", 20)]})
    animator = AvatarAnimator(load_pack(root), rng=random.Random(0))
    animator.pose("speaking", 0.0, None, 0.1)
    animator.override("nod", 1.0, 0.7)
    assert animator.pose("speaking", 1.2, None, 0.1).state == "nod"
    assert animator.pose("speaking", 1.8, None, 0.1).state == "speaking"


def test_override_ignores_frames_the_pack_lacks(tmp_path: Path) -> None:
    root = _pack(tmp_path, {"idle": [("a.webp", 20)],
                            "speaking": [("s0.webp", 20), ("s1.webp", 20)]})
    animator = AvatarAnimator(load_pack(root), rng=random.Random(0))
    animator.pose("speaking", 0.0, None, 0.1)
    animator.override("nod", 1.0, 0.7)
    assert animator.pose("speaking", 1.2, None, 0.1).state == "speaking"


def test_rotation_is_cached_per_angle_and_bounded(tmp_path: Path) -> None:
    """同角度只算一次；缓存有上限，不会随帧数无限长大（一张 2× 预乘图 1.2MB）。"""
    pack = load_pack(_three_tier_pack(tmp_path))
    scene = Scene(pack.size, 2.0)
    lay = scene.place(1.0)
    first, second = pack.states["speaking"][0], pack.states["speaking"][1]

    assert scene.sprite(first, lay, 0.4) is scene.sprite(first, lay, 0.4)
    assert scene.sprite(first, lay, 0.6) is not scene.sprite(first, lay, 0.4)
    # 换帧不清缓存（清了就每帧重转），但条数必须封顶
    for i in range(40):
        scene.sprite(second, lay, i * 0.2)
    assert len(scene._sprites) <= CACHE_MAX


def test_switching_scale_drops_the_cache(tmp_path: Path) -> None:
    """换缩放尺寸就变了，旧缓存全废——留着只会白占内存。"""
    pack = load_pack(_three_tier_pack(tmp_path))
    scene = Scene(pack.size, 2.0)
    frame = pack.states["idle"][0]
    scene.sprite(frame, scene.place(1.0), 0.4)
    scene.sprite(frame, scene.place(2.0), 0.4)
    assert len(scene._sprites) == 1


def test_switching_frame_keeps_the_old_sprite_cached(tmp_path: Path) -> None:
    """换帧不能清缓存：说话时三档口型来回切，清了就是每帧重新旋转（实测 8.4ms/帧）。

    只断「条数有上限」锁不住这个行为——条数照样合规，但命中率是 0。
    """
    pack = load_pack(_three_tier_pack(tmp_path))
    scene = Scene(pack.size, 2.0)
    lay = scene.place(1.0)
    first, second = pack.states["speaking"][0], pack.states["speaking"][1]

    scene.sprite(first, lay, 0.4)
    sprite = scene.sprite(second, lay, 0.4)
    assert (id(first), lay.scale, 0.4) in scene._sprites      # 旧帧还在
    assert scene.sprite(second, lay, 0.4) is sprite           # 新帧命中的是同一个数组


def test_rotation_pivots_on_the_bottom_center(tmp_path: Path) -> None:
    """锚点必须在底边中点：放中心就是"纸片被风吹"，放底边才像人在转移重心。

    用一根贴着底边的窄竖条量：底部锚转 10° 后**最底一行的中心几乎不动**，
    中心锚会横向甩出去约 4px。只看"图变了"锁不住这件事。
    """
    root = tmp_path / "pack"
    frames = root / "frames"
    frames.mkdir(parents=True)
    bar = Image.new("RGBA", (40, 80), (0, 0, 0, 0))
    for y in range(80):
        for x in range(16, 24):
            bar.putpixel((x, y), (10, 20, 30, 255))
    bar.save(frames / "a.webp")
    (root / "avatar.json").write_text(
        json.dumps({"name": "竖条", "talk_fps": 8, "states": {"idle": ["a.webp"]}}),
        encoding="utf-8",
    )

    pack = load_pack(root)
    scene = Scene(pack.size, 2.0)
    lay = scene.place(1.0)
    frame = pack.states["idle"][0]

    def bottom_row(angle: float) -> np.ndarray:
        alpha = scene.sprite(frame, lay, angle)[:, :, 3].astype(float)
        return alpha[-1, :]

    def center_of(row: np.ndarray) -> float:
        return float((row * np.arange(row.size)).sum() / max(row.sum(), 1e-9))

    straight = bottom_row(0.0)
    for angle in (10.0, -10.0):
        tilted = bottom_row(angle)
        assert abs(center_of(tilted) - center_of(straight)) < 1.5     # 底边中点不动
        assert tilted.sum() > straight.sum() * 0.8                    # 底边没被甩掉


def test_rotation_actually_tilts_the_sprite(tmp_path: Path) -> None:
    """转过的图必须真的和没转的不一样（角度没被吃掉）。"""
    pack = load_pack(_three_tier_pack(tmp_path))
    scene = Scene(pack.size, 2.0)
    lay = scene.place(1.0)
    frame = pack.states["idle"][0]
    straight = scene.sprite(frame, lay, 0.0)[:, :, 3].astype(int)
    tilted = scene.sprite(frame, lay, 0.8)[:, :, 3].astype(int)
    assert int(np.abs(straight - tilted).sum()) > 0


def test_one_quiet_audio_block_does_not_shut_the_mouth(tmp_path: Path) -> None:
    """字缝里单个 40ms 的响度掉音不许把嘴关死。

    2026-10-30 真机"说话时嘴一直闭着"就是它：开合按绝对响度判，字与字之间
    40–100ms 的近静音每次都会合嘴，而合嘴立刻生效 → 18 秒里 43 个字缝把嘴
    按死在闭嘴档（实测闭嘴帧 85%）。开合只认音节电平：电平没掉就还在说字。
    """
    animator = AvatarAnimator(load_pack(_three_tier_pack(tmp_path)), rng=random.Random(0))
    t = 0.0

    def frame(level: float, rms: float) -> int:
        nonlocal t
        pose = animator.pose("speaking", t, level, rms)
        t += 0.06
        return pose.index

    for _ in range(20):                        # 立中位数，稳定在说话
        frame(0.6, 0.08)
    assert [frame(0.6, 0.0) for _ in range(5)] == [2] * 5   # 响度掉、电平没掉：嘴不关
    assert frame(0.0, 0.0) == 1                             # 电平也掉了：这是真停顿，合嘴


def test_mouth_follows_the_syllable_signal(tmp_path: Path) -> None:
    """音节电平一阵阵来，嘴就该一阵阵开合——不能因为响度判档慢半拍就不动。"""
    animator = AvatarAnimator(load_pack(_three_tier_pack(tmp_path)), rng=random.Random(0))
    t = 0.0
    out: list[int] = []
    for _ in range(4):                         # 4 个"音节"：响 3 帧、停 2 帧
        for _ in range(3):
            out.append(animator.pose("speaking", t, 0.6, 0.08).index)
            t += 0.06
        for _ in range(2):
            out.append(animator.pose("speaking", t, 0.0, 0.0).index)
            t += 0.06
    assert out.count(2) >= 8                   # 开着的帧占多数
    assert out.count(1) >= 4                   # 每个字缝也确实合上了
    assert any(a != b for a, b in itertools.pairwise(out))   # 不是一动不动
