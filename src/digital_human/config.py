from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, replace
from dataclasses import field as dc_field
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from .models import (
    DEFAULT_ASR_MODEL,
    DEFAULT_EMBED_MODEL,
    DEFAULT_LLM_MODEL,
    DEFAULT_TTS_MODEL,
    DEFAULT_VISION_MODEL,
    default_platform,
    platforms,
)

APP_NAME = "DigitalHuman"
HOME_ENV = "DIGITAL_HUMAN_HOME"  # 手动指定数据目录：测试用，一人留多份配置也用
KEY_ENV = "DIGITAL_HUMAN_API_KEY"  # 临时换 Key 试一下，优先级最高
SETTINGS_NAME = "settings.json"
KEYRING_SERVICE = "digital-human"  # 旧版存 Key 的地方，只为搬家保留

DEFAULT_AVATAR = "marmot_v2"
DEFAULT_VOICE = "longanyang"
# 五类模型的出厂默认都在 models/catalog.py 里；这里留个旧名字，别处还在引用。
DEFAULT_MODEL = DEFAULT_LLM_MODEL

# 按住说话的键。为什么默认右 Ctrl：单字母键全跟 PPT 放映冲突（按 B 黑屏、按 W 白屏），
# 而 Ctrl 左右两个都留着时，右手那个平时没人按。
HOTKEYS: dict[str, tuple[str, int]] = {
    "rctrl": ("右 Ctrl", 0xA3),  # VK_RCONTROL
    "ralt": ("右 Alt", 0xA5),  # VK_RMENU
    "f9": ("F9", 0x78),
    "f10": ("F10", 0x79),
}
DEFAULT_HOTKEY = "rctrl"

# 组合键里每个修饰键的"按住了吗"判据。左右各算一个，通用码再兜一层。
MOD_VKS: dict[str, tuple[int, ...]] = {
    "ctrl": (0x11, 0xA2, 0xA3),   # VK_CONTROL / L / R
    "shift": (0x10, 0xA0, 0xA1),
    "alt": (0x12, 0xA4, 0xA5),
}

_VK_NAMES = {
    0x08: "退格", 0x09: "Tab", 0x0D: "Enter", 0x10: "Shift", 0x11: "Ctrl",
    0x12: "Alt", 0x13: "Pause", 0x14: "CapsLock", 0x1B: "Esc", 0x20: "空格",
    0x21: "PageUp", 0x22: "PageDown", 0x23: "End", 0x24: "Home",
    0x25: "←", 0x26: "↑", 0x27: "→", 0x28: "↓", 0x2C: "PrintScreen",
    0x2D: "Insert", 0x2E: "Delete", 0x5B: "Win", 0x5C: "Win", 0x5D: "菜单键",
    0x90: "NumLock", 0x91: "ScrollLock",
    0xA0: "左 Shift", 0xA1: "右 Shift", 0xA2: "左 Ctrl", 0xA3: "右 Ctrl",
    0xA4: "左 Alt", 0xA5: "右 Alt",
}

# 放映时这些键会被 PowerPoint 拿去用（黑屏、白屏、翻页、退出放映等）。
_PPT_PLAIN_KEYS = {
    0x09, 0x0D, 0x1B, 0x20, 0x21, 0x22, 0x23, 0x24,
    0x25, 0x26, 0x27, 0x28, 0x74,  # F5
}


def hotkey_name(vk: int) -> str:
    if vk in _VK_NAMES:
        return _VK_NAMES[vk]
    if 0x30 <= vk <= 0x39:
        return chr(vk)
    if 0x41 <= vk <= 0x5A:
        return chr(vk)
    if 0x70 <= vk <= 0x87:
        return f"F{vk - 0x6F}"
    return f"0x{vk:02X}"


def parse_hotkey(value: object) -> tuple[int, frozenset[str]] | None:
    """老名字（rctrl/ralt/f9/f10）和新格式（vk:0xA3+ctrl）都能读。

    认不出就当没设：宁可老师发现按了没反应，也别拿一个错键去触发录音。
    """
    text = str(value or "").strip()
    if text in HOTKEYS:
        return HOTKEYS[text][1], frozenset()
    if not text.startswith("vk:"):
        return None
    parts = text[3:].split("+")
    try:
        vk = int(parts[0], 0)
    except ValueError:
        return None
    if not 0 < vk <= 0xFF:
        return None
    return vk, frozenset(part for part in parts[1:] if part in MOD_VKS)


def format_hotkey(vk: int, mods: frozenset[str] = frozenset()) -> str:
    order = [name for name in ("ctrl", "shift", "alt") if name in mods]
    tail = f"+{'+'.join(order)}" if order else ""
    return f"vk:0x{vk:02X}{tail}"


def hotkey_label(value: object) -> str:
    """给老师看的写法：右 Ctrl、Ctrl + Shift + A。"""
    spec = parse_hotkey(value)
    if spec is None:
        return "未设置"
    vk, mods = spec
    prefix = [name.capitalize() for name in ("ctrl", "shift", "alt") if name in mods]
    return " + ".join([*prefix, hotkey_name(vk)])


def hotkey_warning(vk: int, mods: frozenset[str]) -> str:
    """能录，但放映时可能惹麻烦的键：提示，不拦着。

    老师比程序更清楚自己那台电脑装的是 PowerPoint 还是 WPS，提示到位就行。
    """
    if vk in (0x5B, 0x5C) or "win" in mods:
        return "Win 键被系统占用，换一个"
    if vk in (0x13, 0x2C, 0x14, 0x90, 0x91):
        return "这个键被系统占用，换一个"
    if not mods and (0x30 <= vk <= 0x39 or 0x41 <= vk <= 0x5A or vk in _PPT_PLAIN_KEYS):
        return "放映时这个键会黑屏或翻页，建议 F9、F10 或右 Ctrl"
    if mods == frozenset({"alt"}):
        return "Alt 组合在放映时可能被 PowerPoint 占用，建议 Ctrl 组合"
    if "ctrl" in mods and vk in (0x41, 0x45, 0x48, 0x4C, 0x50, 0x53):
        return "这组 Ctrl 快捷键 PowerPoint 也在用，可能冲突"
    return ""


def local_app_data() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    return Path(base) if base else Path.home() / "AppData" / "Local"


def _portable_root() -> Path:
    """程序自己所在的目录：打包后是 exe 同目录，源码运行是项目根。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def _ensure(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def _writable(path: Path) -> bool:
    """真写一次再回答。os.access 在只读 U 盘和 Program Files 下都会骗人。"""
    try:
        probe = _ensure(path) / f".probe-{os.getpid()}"
        probe.write_bytes(b"")
        probe.unlink()
        return True
    except OSError:
        return False


_DATA_FALLBACK = False


@lru_cache(maxsize=1)
def data_dir() -> Path:
    """数据目录跟着程序走：整个文件夹拷进 U 盘，插到哪台机器都是同一份。

    优先程序旁的 data/——这是"绿色软件"的全部含义：老师把文件夹拷走，
    日志、课件缓存、Key 全在里头，换台电脑插上接着用。
    程序装在 Program Files 或 U 盘写保护时才退回用户目录，功能不残缺；
    但回退必须让老师看见，不能界面还说“跟着 U 盘走”（遗留 15）。
    """
    global _DATA_FALLBACK
    override = os.environ.get(HOME_ENV)
    if override:
        _DATA_FALLBACK = False
        return _ensure(Path(override))
    portable = _portable_root() / "data"
    if _writable(portable):
        _DATA_FALLBACK = False
        return portable
    _DATA_FALLBACK = True
    return _ensure(local_app_data() / APP_NAME)


def data_location_notice() -> str | None:
    """便携目录写不进时的唯一一句提醒；正常便携模式不打扰。"""
    path = data_dir()
    if not _DATA_FALLBACK:
        return None
    return (
        "软件所在的文件夹写不进，设置和 Key 已改存到这台电脑："
        f"{path}。离开教室前请处理，避免留在这台电脑上。"
    )


# 老 Key 从 Windows 凭据管理器搬进 data 之后要告诉老师的那一句；说一次就清掉。
_KEY_MOVED_NOTICE = ""


def take_key_moved_notice() -> str:
    """启动时把「旧 Key 已搬进来」的提示取走（只提示一次，取完清空）。"""
    global _KEY_MOVED_NOTICE
    text, _KEY_MOVED_NOTICE = _KEY_MOVED_NOTICE, ""
    return text


def lessons_dir() -> Path:
    return _ensure(data_dir() / "lessons")


def settings_file() -> Path:
    return data_dir() / SETTINGS_NAME


_SETTINGS_UNREADABLE: set[str] = set()   # 读不出来的设置文件（被占用 / 权限）：下一次保存不许在上面合并


def _settings_key(path: Path) -> str:
    """同一个文件在 Git Bash 下可能是 8.3 短路径、别处是长路径、大小写也可能不同：
    统一成绝对路径再压大小写，按真身认。"""
    return os.path.normcase(os.path.abspath(str(path)))


def _backup_broken_settings(path: Path) -> None:
    """读坏的配置先挪去备份：下一次保存是合并写，不备份等于把其余设置一起抹掉（D9）。"""
    try:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        path.replace(path.with_name(f"{path.name}.bak-{stamp}"))
    except OSError:
        log(f"配置读坏了，备份也没做成：{path}")


def read_settings() -> dict[str, Any]:
    """读坏了就当没配过——一个坏配置文件绝不该挡住启动。坏文件先挪去备份，别让下一次保存清空一切。

    两种"读不出来"分开处理：
    - 文件在、但不是合法 JSON / 不是对象：挪去备份（文件已不在原位，之后保存是干净的）。
    - 文件在、却读不了（被别的程序占着、没权限）：**文件还在原位**。这时返回空字典，
      下一次保存就会拿空字典合并、把 Key 和其它设置一起冲掉——所以记下这个文件，
      `write_settings` 见到它就拒绝写，直到读得动为止。
    """
    path = settings_file()
    try:
        # utf-8-sig：带 BOM 的 UTF-8（Windows 记事本另存就会带）照样读得出来
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        _SETTINGS_UNREADABLE.discard(_settings_key(path))
        return {}
    except OSError:
        _SETTINGS_UNREADABLE.add(_settings_key(path))
        log(f"设置文件读不了（被占用或没权限），先不写它：{path}")
        return {}
    _SETTINGS_UNREADABLE.discard(_settings_key(path))
    try:
        data = json.loads(text)
    except ValueError:
        _backup_broken_settings(path)
        return {}
    if not isinstance(data, dict):
        _backup_broken_settings(path)
        return {}
    return data


def write_settings(*, strict: bool = False, **changes: Any) -> None:
    """合并写入。先写临时文件再替换：U 盘这时被拔掉也不会留下半个 JSON。

    上一次读不出这个文件（它还在、只是被占着）：拒绝写。否则就是拿空字典合并，
    把 Key 和其它设置一起冲掉，还一声不吭。
    `strict=True`（设置窗「保存」）把失败抛给调用方去告诉老师；其余调用方
    （记窗口坐标、一次性提示）静默放弃就行——它们本来就不该打断老师。
    """
    path = settings_file()
    # 上次读不了它。再试一次：读得动了就是占用的程序松手了，照常写；
    # 还是读不了才拒绝——不然这个标记会一直卡着，文件永远存不进去。
    if _settings_key(path) in _SETTINGS_UNREADABLE and read_settings() == {} \
            and _settings_key(path) in _SETTINGS_UNREADABLE:
        reason = f"设置文件刚才读不出来，这次没敢写（免得把原来的 Key 和设置冲掉）：{path}"
        if strict:
            raise OSError(reason)
        log(reason)
        return
    merged = {**read_settings(), **changes}
    path = settings_file()
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


def take_legacy_books_notice() -> str:
    """升级后第一次启动：以前在书库里加过的书还在，提一句"直接拖给我就能用"。

    **书库文件一个字节都不动**（冻结、不迁移）：里面是老师攒的书，删了可惜，
    但也不该再长第二套入口。这条提示只出现一次，说完就在设置里记个记号。

    没书、或者已经提过，都返回空串。
    """
    if read_settings().get("legacy_books_notice"):
        return ""
    path = data_dir() / "library" / "books.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    books = payload.get("books") if isinstance(payload, dict) else payload
    count = len(books) if isinstance(books, list) else 0
    if not count:
        return ""
    try:
        write_settings(legacy_books_notice=True)
    except OSError:
        return ""
    return f"以前加过的 {count} 本书还在，直接拖给我就能用"


def load_window_position() -> tuple[int, int] | None:
    """上次退出时小人停在哪。没存过或存坏了都当没存。"""
    saved = read_settings()
    try:
        return int(saved["pos_x"]), int(saved["pos_y"])
    except (KeyError, TypeError, ValueError):
        return None


def save_window_position(x: int, y: int) -> None:
    try:
        write_settings(pos_x=int(x), pos_y=int(y))
    except OSError as exc:
        log(f"窗口位置没记住：{exc}")


LOG_MAX_BYTES = 512 * 1024


def log(message: str) -> None:
    """桌宠没有控制台，出问题时靠这个文件回看。超过上限留一份 pet.log.1 再重开。"""
    try:
        path = data_dir() / "pet.log"
        if path.exists() and path.stat().st_size > LOG_MAX_BYTES:
            backup = path.with_name(path.name + ".1")
            try:
                backup.unlink(missing_ok=True)
                path.replace(backup)
            except OSError:
                path.write_text("", encoding="utf-8")
        with path.open("a", encoding="utf-8") as handle:
            handle.write(f"{datetime.now():%m-%d %H:%M:%S} {message}\n")
    except Exception:
        pass


def _platform_keys(saved: dict[str, Any]) -> dict[str, str]:
    """盘上按平台分槽的 Key；老配置没有这一项就是空。"""
    raw = saved.get("provider_keys")
    if not isinstance(raw, dict):
        return {}
    return {str(name): str(value).strip() for name, value in raw.items()
            if str(value).strip()}


def _legacy_platform(saved: dict[str, Any]) -> str:
    """老存档只有一个 `platform`：它就是当时脑子里那家。"""
    return str(saved.get("platform") or default_platform())


def _saved_key(saved: dict[str, Any], platform_id: str) -> str | None:
    """盘上"这一家"那把 Key 的唯一取舍：平台槽位 > 老的单把 Key > 旧钥匙串。

    分槽之后没有这一格就是没有，绝不去翻别家的；老存档那把 `api_key` 只归
    它当时选的那家（`platform`），不借给后来换的那家。
    老存档没有 `api_key_platform` 归属字段时，顶层那把只当"当时那家"的钥匙；
    如果它和某个已分槽的别家 Key 一模一样，说明它是别家的，不借。
    """
    keys = _platform_keys(saved)
    if platform_id in keys:
        return keys[platform_id]
    legacy = _legacy_platform(saved)
    top = str(saved.get("api_key") or "").strip()
    owner = str(saved.get("api_key_platform") or "").strip()
    if top:
        if owner:
            return top if owner == platform_id else None
        if platform_id == legacy and top not in keys.values():
            return top
    if isinstance(saved.get("provider_keys"), dict):
        return None
    if "api_key" in saved:
        return None
    return _migrate_legacy_key(platform_id)


def load_api_key() -> str | None:
    """环境变量最优先（临时借别人的 Key 试），其余取脑子那家那把。"""
    from_env = os.environ.get(KEY_ENV, "").strip()
    if from_env:
        return from_env
    saved = read_settings()
    platform_id = str(saved.get("brain_platform") or _legacy_platform(saved))
    return _saved_key(saved, platform_id)


def save_platform_key(platform_id: str, key: str) -> None:
    """把 Key 存进这一家自己的槽位；空串＝清掉这一格。只写 `provider_keys` 一本账。"""
    saved = read_settings()
    keys = dict(saved.get("provider_keys") or {})
    text = key.strip()
    if text:
        keys[platform_id] = text
    else:
        keys.pop(platform_id, None)
    write_settings(provider_keys=keys)


def save_api_key(key: str) -> None:
    """老入口：把 Key 存进脑子那家。新代码尽量走 `save_platform_key`。"""
    saved = read_settings()
    platform_id = str(saved.get("brain_platform") or _legacy_platform(saved))
    save_platform_key(platform_id, key)


def _migrate_legacy_key(platform_id: str) -> str | None:
    """老版本把 Key 存进 Windows 凭据管理器，那东西锁机器、跟不了 U 盘。

    读到就抄一份到盘上，老用户不必重填；抄成之后**立刻删掉本机凭据里的旧副本**，
    并在界面提示一句——不然删了 data 文件夹重启，旧 Key 又会从本机被搬回来
    （审查报告 P2-4）。写盘失败时不删旧副本，免得新地方没存住、旧地方也没了。
    """
    global _KEY_MOVED_NOTICE
    try:
        import keyring
        from keyring.errors import KeyringError
    except ImportError:
        return None
    try:
        raw = keyring.get_password(KEYRING_SERVICE, platform_id)
    except (KeyringError, OSError):
        return None
    key = (raw or "").strip()
    if not key:
        return None
    try:
        save_platform_key(platform_id, key)
    except OSError as exc:
        log(f"Key 在凭据管理器里，但没能写到 {settings_file()}：{exc}")
        return key
    log(f"Key 已从 Windows 凭据管理器抄到 {settings_file()}，以后跟着 U 盘走")
    try:
        keyring.delete_password(KEYRING_SERVICE, platform_id)
    except (KeyringError, OSError) as exc:
        log(f"旧 Key 已抄到盘上，但本机凭据里的旧副本没删掉：{exc}")
        _KEY_MOVED_NOTICE = "旧版 Key 已搬进 data 文件夹，但这台电脑的旧副本没删掉"
    else:
        _KEY_MOVED_NOTICE = "已把旧版 Key 搬进 data 文件夹，这台电脑的旧副本已清掉"
    return key


@dataclass(frozen=True)
class Settings:
    # 只在测试里用：让装配层换成假服务商（MockAsr/MockLlm/MockTts），产品入口不再
    # 有"演示模式"这个东西——没 Key 就是没 Key，先填再开课。
    mock: bool = False
    # 严格模式：只讲课件里有的，不许模型自由发挥（公开课/评比课时用）。
    # 默认放开——课件是参考材料，不是知识边界，否则数字人只会照本宣科。
    strict_grounding: bool = False
    # 强制走检索：不带整份课件和资料，只用词面匹配把相关页塞给模型。
    # 默认关——材料默认整份进 system，更准也更快。开着只用于排查：
    # 怀疑"材料太多把模型弄糊涂"时，用它对照旧行为。
    cross_page: bool = False
    windowed: bool = False
    # 两个包各选一家：脑子（答题 + 看图）、嘴和耳朵（识别 + 合成）。
    # 平台 id 都来自 models/catalog.py，默认清单第一家。
    brain_platform: str = dc_field(default_factory=default_platform)
    voice_platform: str = dc_field(default_factory=default_platform)
    model: str = DEFAULT_MODEL
    # 视觉、识别、合成、坐标四类各有一个模型位。清单和默认值都在 models/catalog.py，
    # 这里只存"老师选了谁"，解析交给 models.resolve。
    # 坐标那一位默认自动填、不让老师选（D31）：借得到 Key 就按意思找，借不到就按字找。
    vision_model: str = DEFAULT_VISION_MODEL
    embed_model: str = DEFAULT_EMBED_MODEL
    tts_model: str = DEFAULT_TTS_MODEL
    tts_voice: str = DEFAULT_VOICE
    tts_volume: int = 60
    asr_model: str = DEFAULT_ASR_MODEL
    avatar: str = DEFAULT_AVATAR
    hotkey: str = DEFAULT_HOTKEY
    speech_rate: float = 1.0
    answer_style: str = "fast"    # fast＝直接答；deep＝开思考（想得更久、答得更长），字数不设闸（D27）
    # 人设：这个形象说话的样子（口吻、称呼、口头禅）。空串＝不设，提示词和以前一字不差。
    persona: str = ""
    # 识别课件图片：备课阶段把每一页整页导出成图交给看图模型，不判断哪页有图。
    # 默认关——多数课图不影响回答，开着备课会多花几十秒和几分钱。
    # 看图写话、图片多的课再打开。
    image_scan: bool = False
    # 状态音（收下、备好、没听清、出错、收工各一声）。默认开，右键菜单一键关。
    sound: bool = True
    api_key: str | None = None
    # 每家一把 Key，按平台 id 分槽；`api_key` 是"当前所选平台"那一把的快捷方式。
    provider_keys: dict[str, str] = dc_field(default_factory=dict)
    input_sample_rate: int = 16000
    output_sample_rate: int = 24000
    top_k: int = 6
    export_timeout_s: int = 30

    @property
    def hotkey_vk(self) -> int | None:
        """按住说话的虚拟键码；配置里认不出的名字就当没设快捷键。"""
        spec = self.hotkey_spec
        return spec[0] if spec else None

    @property
    def hotkey_spec(self) -> tuple[int, frozenset[str]] | None:
        """主键 + 需要同时按住的修饰键。老配置没有修饰键。"""
        return parse_hotkey(self.hotkey)

    def key_for(self, platform_id: str) -> str:
        """只取这家自己的那把 Key，绝不借别家的。"""
        return str(self.provider_keys.get(platform_id) or "").strip()

    @property
    def has_brain_key(self) -> bool:
        """脑子那家有没有 Key：平台槽位优先，启动时临时传进来的那把也算。"""
        return bool(self.key_for(self.brain_platform) or self.api_key)


def _clamp_rate(value: object) -> float:
    try:
        return round(max(0.8, min(1.2, float(value))), 2)
    except (TypeError, ValueError):
        return 1.0


# 每个数字人一套出厂设置：选形象＝换整套声音（音色、语速、回答风格）。
# 人设出厂留空——没写过的课，提示词和旧版一字不差。
# 音色 id 以 models/voices.py 的清单为准；形象 id 以 characters 目录里的包为准。
PERSONAS: dict[str, dict[str, object]] = {
    "marmot_v2": {"voice": "longlaobo_v3", "rate": 0.95, "style": "fast"},
    "anan": {"voice": "longshanshan_v3", "rate": 1.05, "style": "fast"},
}

# 人设是一段老师自己能看懂的话，不是模板变量：写多了模型也会抓不住重点。
PERSONA_LIMIT = 200

_PROFILE_DEFAULTS: dict[str, object] = {
    "voice": DEFAULT_VOICE, "rate": 1.0, "style": "fast", "persona": "",
}


def persona_for(avatar: str) -> dict[str, object]:
    """这个形象的出厂设置；没登记过的形象给一套中性默认，别让界面空着。"""
    return PERSONAS.get(avatar, dict(_PROFILE_DEFAULTS))


def voice_sets(saved: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    """旧版按形象存的声音（音色＋语速）。只剩搬家用途，见 avatar_profiles。"""
    raw = (read_settings() if saved is None else saved).get("voice_sets")
    if not isinstance(raw, dict):
        return {}
    return {
        str(name): dict(value) for name, value in raw.items()
        if isinstance(value, dict)
    }


def persona_sets(saved: dict[str, Any] | None = None) -> dict[str, str]:
    """旧版按形象存的人设。只剩搬家用途，见 avatar_profiles。"""
    raw = (read_settings() if saved is None else saved).get("persona_sets")
    if not isinstance(raw, dict):
        return {}
    rows: dict[str, str] = {}
    for name, value in raw.items():
        text = str(value or "").strip()[:PERSONA_LIMIT]
        if text:
            rows[str(name)] = text
    return rows


def avatar_profiles(saved: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    """盘上每个形象自己那一套：音色、语速、人设（回答风格也在里面）。

    `avatar_profiles` 是唯一真相。旧版那两本账（voice_sets / persona_sets）只在
    读的时候并进来，并且新的优先；设置窗一保存就把旧键清空，数据不会两头各说各的。
    """
    data = read_settings() if saved is None else saved
    raw = data.get("avatar_profiles")
    merged: dict[str, dict[str, Any]] = {}
    if isinstance(raw, dict):
        for name, value in raw.items():
            if isinstance(value, dict):
                merged[str(name)] = dict(value)
    for name, value in voice_sets(data).items():
        slot = merged.setdefault(name, {})
        for key in ("voice", "rate"):
            if key in value:
                slot.setdefault(key, value[key])     # 新键说了算
    for name, text in persona_sets(data).items():
        merged.setdefault(name, {}).setdefault("persona", text)
    return merged


def profile_for(avatar: str, saved: dict[str, Any] | None = None) -> dict[str, Any]:
    """这个形象完整的一套：出厂 → 老师存过的，逐项盖上去。"""
    source = {**persona_for(avatar), **avatar_profiles(saved).get(avatar, {})}
    return {
        "voice": str(source.get("voice") or DEFAULT_VOICE),
        "rate": _clamp_rate(source.get("rate")),
        "persona": str(source.get("persona") or "").strip()[:PERSONA_LIMIT],
        "style": str(source.get("style") or "fast"),
    }


@dataclass(frozen=True)
class SettingField:
    """一个设置项的全部身份：界面键、盘上键、类型、默认值、改了要不要重启。

    读盘（build_settings）、存盘（设置窗）、热应用（桌宠）都遍历这张表：
    以后加一项设置只加一行，不必再记得去几个地方各补一遍。
    """

    attr: str                    # Settings 的属性名，也是界面交给桌宠的键
    kind: str                    # str / bool / percent / rate
    default: object = ""         # 取不到、转不动时用它
    disk: str | None = None      # settings.json 的键；None＝记在 avatar_profiles 里
    profile: str | None = None   # 从形象那一套里取哪一格（voice/rate/persona）
    restart: bool = False        # 改了要不要重建语音管线
    label: str = ""              # 日志里怎么称呼它


SETTING_FIELDS: tuple[SettingField, ...] = (
    SettingField("avatar", "str", DEFAULT_AVATAR, disk="avatar", label="形象"),
    SettingField("hotkey", "str", DEFAULT_HOTKEY, disk="hotkey", label="快捷键"),
    SettingField("tts_voice", "str", DEFAULT_VOICE, profile="voice",
                 restart=True, label="音色"),
    SettingField("speech_rate", "rate", 1.0, profile="rate",
                 restart=True, label="语速"),
    SettingField("persona", "str", "", profile="persona",
                 restart=True, label="人设"),
    SettingField("tts_volume", "percent", 60, disk="volume",
                 restart=True, label="音量"),
    SettingField("answer_style", "str", "fast", disk="answer_style",
                 restart=True, label="风格"),
    SettingField("strict_grounding", "bool", False, disk="strict_grounding",
                 restart=True, label="严格模式"),
    SettingField("image_scan", "bool", False, disk="image_scan",
                 restart=True, label="图片识别"),
    SettingField("sound", "bool", True, disk="sound", label="状态音"),
    SettingField("model", "str", DEFAULT_MODEL, disk="model",
                 restart=True, label="模型"),
    SettingField("brain_platform", "str", default_platform(), disk="brain_platform",
                 restart=True, label="脑子平台"),
    SettingField("voice_platform", "str", default_platform(), disk="voice_platform",
                 restart=True, label="语音平台"),
    SettingField("vision_model", "str", DEFAULT_VISION_MODEL,
                 disk="vision_model", restart=True, label="看图模型"),
    SettingField("asr_model", "str", DEFAULT_ASR_MODEL, disk="asr_model",
                 restart=True, label="识别模型"),
    SettingField("tts_model", "str", DEFAULT_TTS_MODEL, disk="tts_model",
                 restart=True, label="合成模型"),
    SettingField("embed_model", "str", DEFAULT_EMBED_MODEL, disk="embed_model",
                 restart=True, label="按意思找"),
)


def cast_value(kind: str, raw: object, fallback: object) -> Any:
    """把来路不明的值转成这一项该有的类型；转不动或空着就退回 fallback。"""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return fallback
    try:
        if kind == "bool":
            return bool(raw)
        if kind == "percent":
            return max(0, min(100, int(raw)))
        if kind == "rate":
            return _clamp_rate(raw)
        return str(raw).strip()
    except (TypeError, ValueError):
        return fallback


def read_field(
    field: SettingField, saved: dict[str, Any], profile: dict[str, Any]
) -> Any:
    """按表取一项：形象档案里的、盘上标量的，各自去自己的地方拿。"""
    if field.profile:
        raw = profile.get(field.profile)
    elif field.disk:
        raw = saved.get(field.disk)
    else:
        return field.default          # Key 由 load_api_key 单独给
    return cast_value(field.kind, raw, field.default)


def to_disk(values: dict[str, Any]) -> dict[str, Any]:
    """界面按属性名给的一批值 → settings.json 的键。形象那一套走 avatar_profiles。"""
    return {
        field.disk: values[field.attr]
        for field in SETTING_FIELDS
        if field.disk and field.attr in values
    }


def to_profiles(values: dict[str, Any], avatar: str) -> dict[str, dict[str, Any]]:
    """按形象存的那一套：和 `to_disk` 同源，只是换一张表读——不再让设置页手抄格子名。

    合并写而不是整块替换：档案里可能有这张表不认识的格子（出厂表带的 `style` 就是一例），
    整块写会把它抹掉，症状是"保存成功、某些东西从此再也回不来"。
    """
    profiles = avatar_profiles()
    fresh = {
        field.profile: values[field.attr]
        for field in SETTING_FIELDS
        if field.profile and field.attr in values
    }
    profiles[avatar] = {**profiles.get(avatar, {}), **fresh}
    return profiles


def apply_setting_changes(before: Settings, changes: dict[str, Any]) -> Settings:
    """把设置窗交回的一批值贴到运行中的配置上（认属性名，不认盘上的键）。"""
    updates = {
        field.attr: cast_value(
            field.kind, changes[field.attr], getattr(before, field.attr)
        )
        for field in SETTING_FIELDS
        if field.attr in changes
    }
    if "persona" in changes:
        # 人设是自由文本：清空保存＝真清空；不能按"空着当没填"退回旧值（D13）。
        updates["persona"] = str(changes.get("persona") or "").strip()
    # Key 分槽不在设置表里（它按平台各存各的），单独贴一次，换平台才能立刻用对 Key。
    keys = dict(before.provider_keys)
    if "provider_keys" in changes:
        keys = {
            str(name): str(value).strip()
            for name, value in (changes["provider_keys"] or {}).items()
            if str(value).strip()
        }
    updates["provider_keys"] = keys
    # `api_key` 只是"脑子那家那把"的快捷方式，不再单独存一份真账。
    brain = str(updates.get("brain_platform") or before.brain_platform)
    updates["api_key"] = keys.get(brain) or None
    return replace(before, **updates)


def needs_restart(before: Settings, after: Settings) -> bool:
    """这批改动里有没有影响下一句回答的：声音、模型、人设、Key 都算。"""
    if before.provider_keys != after.provider_keys:
        return True
    return any(
        getattr(after, field.attr) != getattr(before, field.attr)
        for field in SETTING_FIELDS
        if field.restart
    )


def describe_settings(settings: Settings) -> str:
    """写进日志的一行摘要；Key 只说有/无，绝不落明文。"""
    parts: list[str] = []
    for field in SETTING_FIELDS:
        value = getattr(settings, field.attr)
        if field.kind == "bool":
            text = "开" if value else "关"
        elif field.kind == "percent":
            text = f"{value}%"
        elif value in ("", None):
            text = "无"
        else:
            text = str(value)
        parts.append(f"{field.label}={text}")
    parts.append(f"Key={'有' if settings.api_key else '无'}")
    return " ".join(parts)


def _available_avatars() -> frozenset[str]:
    # 延迟导入：library 反过来要用这里的 data_dir
    from .avatar.library import avatar_choices

    return frozenset(row[0] for row in avatar_choices())


def platform_problem(settings: Settings) -> str:
    """平台 id 被改坏时，给老师一句能照做的提示；没问题返回空串。

    这里只做判断、不替老师改：程序照常能打开，设置窗里他自己重选一家就好。
    """
    known = {item.id for item in platforms()}
    for label, chosen in (
        ("脑子", str(settings.brain_platform or default_platform())),
        ("语音", str(settings.voice_platform or default_platform())),
    ):
        if chosen not in known:
            return f"设置里的{label}平台「{chosen}」不认识，请在设置里重选一家"
    return ""


def build_settings(**overrides: Any) -> Settings:
    """盘上存的偏好打底，调用方显式给的覆盖。

    命令行参数是"这一次"的意图（试一下、排查问题），设置界面里改过的才是
    长期偏好。所以显式给的优先，没传的字段一律取盘上的值。
    """
    saved = read_settings()
    avatar = str(saved.get("avatar") or DEFAULT_AVATAR)
    if avatar not in _available_avatars():
        # 形象包被删了/挪走了：退回默认，别让启动在 pack.py 里崩掉
        log(f"设置里的形象「{avatar}」找不到，改用默认形象 {DEFAULT_AVATAR}")
        avatar = DEFAULT_AVATAR
    # 声音/语速/人设都从形象这一套取：旧版那两个全局字段（voice/speech_rate）
    # 不再参与，它们正是"土拨鼠配着别人的声音"的来源。
    profile = profile_for(avatar, saved)
    base: dict[str, Any] = {}
    for field in SETTING_FIELDS:
        if field.attr == "answer_style":
            continue        # 风格的默认值按形象走，见下
        base[field.attr] = read_field(field, saved, profile)
    # 校验过的形象名盖回去：上面那轮读盘会把旧名字原样抄回来
    base["avatar"] = avatar
    # 老存档只有一个 `platform`：脑子、语音都先认它，再各自被新字段覆盖。
    legacy = _legacy_platform(saved)
    base["brain_platform"] = str(saved.get("brain_platform") or legacy)
    base["voice_platform"] = str(saved.get("voice_platform") or legacy)
    base["answer_style"] = str(saved.get("answer_style") or profile["style"])
    # Key 只认 `provider_keys` 一本账；老的单把 Key 只归它当时那家，不借给别家。
    keys: dict[str, str] = {}
    for platform_id in (base["brain_platform"], base["voice_platform"]):
        value = _saved_key(saved, platform_id)
        if value:
            keys[platform_id] = value
    for platform_id, value in _platform_keys(saved).items():
        keys.setdefault(platform_id, value)
    base["provider_keys"] = keys
    base.update(overrides)
    chosen_brain = str(base["brain_platform"])
    if "api_key" in overrides:
        base["api_key"] = overrides["api_key"]
    else:
        base["api_key"] = base["provider_keys"].get(chosen_brain) or None
    return Settings(**base)
