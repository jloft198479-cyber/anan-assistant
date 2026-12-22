"""五类模型的可选清单：平台 → 模型。纯数据，不建连接、不读配置。

这里只回答一个问题：**现在有哪些模型可选、各自什么脾性**。
谁要用模型，先来这儿查；以后加平台、换模型都只改这一个文件，
config / providers / 设置窗不再各自记一份默认值。

模型名和额度变化很快（实测见 `docs/模型清单.md`），所以每条都带一句
大白话备注：快不快、有没有额度、要不要单独开通。
"""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field as dc_field

from .voices import VOICES, Voice

# 五个类别。代码里只认这几个 id，界面标题也从这里取。
LLM = "llm"
VISION = "vision"
ASR = "asr"
TTS = "tts"
# 第五类：把文字变成坐标的服务，只管"按意思找"这一路。它跟着脑子走、但和脑子解耦
# （D30/D31）：脑子换成没有这服务的家，坐标照样能用另一家的 Key，不用换脑子。
EMBED = "embed"

KINDS: tuple[str, ...] = (LLM, VISION, ASR, TTS, EMBED)

KIND_LABELS: dict[str, str] = {
    LLM: "对话模型",
    VISION: "看图模型",
    ASR: "识别模型",
    TTS: "合成模型",
    EMBED: "按意思找",
}

# 对话、看图、按意思找走 OpenAI 兼容的 HTTP 地址；语音识别与合成走各自的 WebSocket，
# 地址写死在 providers/aliyun.py，这里不管。
DASHSCOPE_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
# 火山方舟：OpenAI 兼容 chat，实测 200/1.9 秒（deepseek-v4-flash-ga-260731）。
ARK_BASE_URL = "https://ark.cn-beijing.volces.com/api/v3"
# DeepSeek 官方：OpenAI 兼容 chat，实测 200（deepseek-flash，2026-11-04）。
DEEPSEEK_BASE_URL = "https://api.deepseek.com"


@dataclass(frozen=True)
class ModelOption:
    """一个可选的模型。

    `id` 就是调用时真正要传的名字；`name` 是给人看的；`note` 是一行大白话。
    """

    id: str
    name: str
    note: str
    recommended: bool = False
    # 参数形态名（见各 provider 的 PARAM_STYLES）；空串＝这个模型没有要发的开关参数，
    # 一个都不发，免得把人家不认识的参数怼过去（会直接 400）。
    param_style: str = ""
    # 这个模型默认要不要开思考（默认关）。深度档会在运行时统一打开。
    thinking: bool = False

    def describe(self) -> str:
        return f"{self.name} · {self.note}"


@dataclass(frozen=True)
class Platform:
    """一家供应商，以及它能提供的五类模型。

    `capabilities` 是这家**真的有**哪几类服务，`streaming` 是其中能边说边出的那几类。
    没有声明的能力就当没有（默认拒绝）：装配前先看这张表，不在调用炸了才发现。
    """

    id: str
    name: str
    base_url: str
    key_hint: str
    models: dict[str, tuple[ModelOption, ...]]
    capabilities: tuple[str, ...] = ()
    streaming: tuple[str, ...] = ()
    # 「下一步去哪」的地址：拿 Key、看额度都从这里取，业务层不许写厂商域名。
    consoles: dict[str, str] = dc_field(default_factory=dict)
    # 只在这家成立的提示（比如语音要去另一个控制台）；业务层直接显示，不自己拼。
    extra_hint: str = ""
    # 音色清单：合成这一档这一家真有的声音。换语音平台时界面只翻这份。
    voices: tuple[Voice, ...] = ()
    # 音色清单的官方出处：换音色时用来核对，别在业务层留厂商网址。
    voice_list_url: str = ""
    # 厂商域名与厂商词：业务层里出现就判红（tools/accept_multi.py 的 S5）。
    vendor_domains: tuple[str, ...] = ()
    vendor_words: tuple[str, ...] = ()
    # 这一类服务在这家的统一开关形态名：型号自己声明的优先，型号没声明、或老师手填
    # 了清单外的名字，就落到这里。有些家（DeepSeek）"什么都不发"等于开着思考，
    # 所以这一层必须有——真源在清单，不藏在 provider 类的属性上。
    param_style_defaults: dict[str, str] = dc_field(default_factory=dict)


PLATFORMS: tuple[Platform, ...] = (
    Platform(
        id="dashscope",
        name="阿里云百炼",
        base_url=DASHSCOPE_BASE_URL,
        key_hint="一把 Key 管五类；千问AI平台（maas.qianwenaiapi.com）与它共用额度",
        capabilities=(LLM, VISION, ASR, TTS, EMBED),
        # 看图是一次性请求（整页图片进、整段文字出），不算流式。
        streaming=(LLM, ASR, TTS),
        consoles={
            "bailian": "https://bailian.console.aliyun.com/",
            "qianwen": "https://platform.qianwenai.com/home/api-keys",
        },
        voice_list_url="https://help.aliyun.com/zh/model-studio/cosyvoice-voice-list",
        voices=VOICES,
        vendor_domains=("aliyun.com", "aliyuncs.com", "qianwenai.com"),
        vendor_words=("aliyun", "aliyuncs", "bailian", "qianwenai", "cosyvoice"),
        models={
            LLM: (
                ModelOption(
                    "qwen3.6-flash", "千问 3.6 Flash",
                    "首字约 0.24 秒；2026-11-03 实测 200，出厂默认",
                    recommended=True, param_style="enable_thinking_budget",
                ),
                ModelOption(
                    "deepseek-v4.1-flash-1017", "DeepSeek V4.1 快照版",
                    "2026-11-03 实测额度用完（insufficient_quota），别当默认",
                    param_style="enable_thinking",
                ),
                ModelOption(
                    "deepseek-v4-flash-0731", "DeepSeek V4 Flash 旧快照",
                    "首字约 1.1 秒；有额度",
                    param_style="enable_thinking",
                ),
                ModelOption(
                    "qwen3.8-flash", "千问 3.8 Flash",
                    "原默认款；这个 Key 下免费额度已耗尽",
                    param_style="enable_thinking_budget",
                ),
                ModelOption(
                    "deepseek-v4.1-flash", "DeepSeek V4.1 Flash",
                    "验证过的稳定款；这个 Key 下免费额度已耗尽",
                    param_style="enable_thinking",
                ),
                ModelOption(
                    "qwen3.8-max", "千问 3.8 Max",
                    "质量最强但慢，课堂问答不推荐",
                    param_style="enable_thinking_budget",
                ),
                ModelOption(
                    "qwen3.8-omni-flash", "千问 3.8 Omni Flash",
                    "原生多模态；首字偏慢，提示词缓存命中低",
                    param_style="enable_thinking_budget",
                ),
            ),
            VISION: (
                ModelOption(
                    "qwen3.8-flash", "千问 3.8 Flash（多模态）",
                    "复用对话模型；这个 Key 下免费额度已耗尽，看图前先开额度",
                    recommended=True,
                ),
                ModelOption(
                    "qwen3-vl-plus", "千问 VL Plus",
                    "专用视觉，抄字和图表更强；要先开通付费",
                ),
                ModelOption(
                    "qwen3-vl-flash", "千问 VL Flash",
                    "视觉轻量档，适合大批量扫页；待验证",
                ),
                ModelOption(
                    "qwen-vl-ocr", "千问 VL OCR",
                    "纯文字页更快更便宜；图表说明弱",
                ),
            ),
            ASR: (
                ModelOption(
                    "fun-asr-realtime", "Fun ASR 实时版",
                    "当前在用：流式、带标点", recommended=True,
                ),
                ModelOption(
                    "paraformer-realtime-v2", "Paraformer 实时 V2",
                    "百炼老牌流式，稳定",
                ),
                ModelOption(
                    "gummy-realtime-v1", "Gummy 实时 V1",
                    "新流式，中英混说更强；待验证",
                ),
            ),
            TTS: (
                ModelOption(
                    "cosyvoice-v3-flash", "CosyVoice V3 Flash",
                    "当前在用：便宜、流式；音色清单就是这一档", recommended=True,
                ),
            ),
            EMBED: (
                ModelOption(
                    "text-embedding-v4", "通用文本向量 V4",
                    "按意思找用的坐标服务，2026-11-05 照官方文档核过：走 /embeddings、"
                    "与对话同一把 Key；一次最多 10 段、单段 8192 token；要先单独开通",
                    recommended=True,
                ),
                ModelOption(
                    "qwen3.7-text-embedding", "千问 3.7 文本向量",
                    "官方「纯文本推荐」这一款（称当前性能最强）：一次 20 段、"
                    "单段 12.8 万 token；同样走 /embeddings",
                ),
            ),
        },
    ),
    Platform(
        id="ark",
        name="火山方舟",
        base_url=ARK_BASE_URL,
        key_hint=(
            "预置 Model ID 直连、不用建接入点；一把 Key 复用所有已开通模型；"
            "没开通的模型即使 Key 有效也调不通"
        ),
        # 语音识别/合成/看图要另开产品，这一轮只接了对话——没接的不声明。
        capabilities=(LLM,),
        streaming=(LLM,),
        extra_hint="方舟的语音、看图在另一个控制台（豆包语音 openspeech），要另办 Key。",
        vendor_domains=("volces.com", "bytedance.com"),
        vendor_words=("volces", "bytedance", "openspeech", "doubao"),
        models={
            LLM: (
                ModelOption(
                    "deepseek-v4-flash-ga-260731", "DeepSeek V4 Flash（方舟）",
                    "实测 200、1.9 秒出答案", recommended=True,
                ),
                ModelOption(
                    "glm-5-3-flash-260828", "GLM 5.3 Flash",
                    "实测 200，约 8 秒；比快档慢",
                ),
                ModelOption(
                    "doubao-seed-2-1-pro-260915", "豆包 Seed 2.1 Pro",
                    "实测 200，但单问要 50 秒，课堂问答不适合",
                    param_style="thinking",
                ),
                ModelOption(
                    "deepseek-v4-1-flash-261017", "DeepSeek V4.1 Flash（方舟）",
                    "实测 200，但默认带思考、把额度吃光后答空",
                    param_style="reasoning_effort",
                ),
            ),
            # 语音识别 / 合成 / 看图：方舟这三类要另开产品，本轮不接（缺就明说，不假装有）。
            # 按意思找也不接：官方「兼容 OpenAI SDK」页明写向量化模型不走 OpenAI API，
            # 且文本向量模型已进入下线公告（2026-11-05 核）。这一路只有百炼有。
        },
    ),
    Platform(
        id="deepseek",
        name="DeepSeek",
        base_url=DEEPSEEK_BASE_URL,
        key_hint=(
            "官方单独注册、按余额扣费（Key 在 platform.deepseek.com 的 API Keys 页创建）；"
            "与阿里、火山两家的 Key 不通用"
        ),
        # 这家只做脑子两件事：答题 + 看图。识别/合成没接，不声明就等于没有。
        # 只做脑子：这家没有实时麦克风推流那一档识别，嘴耳朵不声明、也不借别家。
        # 按意思找更没有：官方模型清单里没有任何向量服务（2026-11-05 核，见 D30）——
        # 所以选这家当脑子时，坐标那一路只能借百炼的 Key，借不到就按字找。
        capabilities=(LLM, VISION),
        # 看图是一次性请求（整页图片进、整段文字出），不算流式。
        streaming=(LLM,),
        extra_hint="这家管答题和看图；念话和听话还得用另一家的 Key。",
        vendor_domains=("deepseek.com",),
        vendor_words=("deepseek",),
        # 这家只有这一套开关：清单外的手填名字也按它走，别退成"什么都不发"。
        param_style_defaults={LLM: "thinking", VISION: "thinking"},
        models={
            LLM: (
                ModelOption(
                    "deepseek-flash", "DeepSeek Flash",
                    "2026-11-04 实测：关思考可见首字中位 0.75 秒、开思考 1.0 秒；"
                    "官方上下文 1M",
                    recommended=True, param_style="thinking",
                ),
                ModelOption(
                    "deepseek-v4-pro", "DeepSeek V4 Pro",
                    "实测关不掉思考（传了关仍出 reasoning），课堂别选它；也不支持看图",
                    param_style="thinking",
                ),
            ),
            VISION: (
                ModelOption(
                    "deepseek-flash", "DeepSeek Flash 看图",
                    "2026-11-04 实测整页抄出 275 字中文（约 2.3 秒）；必须显式关思考，"
                    "不然一个字都不出",
                    recommended=True, param_style="thinking",
                ),
            ),
        },
    ),
)

# 每类的出厂默认。用户没选、或者配置被手改坏时，就落到这儿。
DEFAULT_LLM_MODEL = "qwen3.6-flash"
DEFAULT_VISION_MODEL = "qwen3.8-flash"
DEFAULT_ASR_MODEL = "fun-asr-realtime"
DEFAULT_TTS_MODEL = "cosyvoice-v3-flash"
DEFAULT_EMBED_MODEL = "text-embedding-v4"

DEFAULT_MODELS: dict[str, str] = {
    LLM: DEFAULT_LLM_MODEL,
    VISION: DEFAULT_VISION_MODEL,
    ASR: DEFAULT_ASR_MODEL,
    TTS: DEFAULT_TTS_MODEL,
    EMBED: DEFAULT_EMBED_MODEL,
}


def platforms() -> tuple[Platform, ...]:
    return PLATFORMS


def default_platform() -> str:
    """配置里没写平台时默认用哪家：清单第一家，别处不再写死平台 id。"""
    return PLATFORMS[0].id


def platform(platform_id: str = "") -> Platform:
    """按 id 取平台；认不出就用第一家。"""
    text = (platform_id or "").strip()
    for item in PLATFORMS:
        if item.id == text:
            return item
    return PLATFORMS[0]


def console_url(kind: str, platform_id: str = "") -> str:
    """界面上「去这里拿 Key / 看额度」的地址；这家没登记就给空串。"""
    return platform(platform_id).consoles.get(kind, "")


def options(kind: str, platform_id: str = "") -> tuple[ModelOption, ...]:
    """这类模型在某平台下有哪些可选；该平台没有这类服务就给空。"""
    return platform(platform_id).models.get(kind, ())


def voices_for(platform_id: str = "") -> tuple[Voice, ...]:
    """这家能选的音色；没登记就是空，不借别家的清单。"""
    return platform(platform_id).voices


def supports(kind: str, platform_id: str = "") -> bool:
    """这家有没有这类服务。没声明就等于没有——默认拒绝，别等到调用才炸。"""
    return kind in platform(platform_id).capabilities


def streams(kind: str, platform_id: str = "") -> bool:
    """这类服务是不是边说边出（流式）。"""
    return kind in platform(platform_id).streaming


def embed_platform(brain_id: str = "") -> Platform | None:
    """按意思找这一路该用哪家：脑子那家有就用它，没有就找清单里接了这类的。

    只回答"哪家有这个服务"，不看 Key——借不借得到 Key 是装配层的事
    （`providers.build_embedder`）。界面和装配都问这一个函数，不许各挑一家。
    一家都没有就返回 None，调用方据此退回按字找（D30/D31）。
    """
    if brain_id and supports(EMBED, brain_id):
        return platform(brain_id)
    return next((item for item in PLATFORMS if supports(EMBED, item.id)), None)


def default_model(kind: str, platform_id: str = "") -> str:
    """专属于这一类的出厂默认。

    给了 `platform_id`，就只问这家：它有这类服务就取推荐的那条；没有就返回空串——
    绝不拿别家的型号名顶上（那正是"回落"，装配前就会被能力声明拦掉）。
    不给平台时才用全局出厂默认。
    """
    if platform_id:
        choices = options(kind, platform_id)
        if choices:
            picked = next((item for item in choices if item.recommended), choices[0])
            return picked.id
        return ""
    return DEFAULT_MODELS.get(kind, "")


def model_param_style(kind: str, model_id: str, platform_id: str = "") -> str:
    """这个模型该用哪种参数形态名（形态的定义在各 provider 的 PARAM_STYLES）。

    先看型号自己声明的；型号没声明、或这个名字不在清单里（老师手填的新款），
    落到这一家这一类的统一形态。哪家都没声明就返回空串——provider 据此一个参数
    都不发，绝不按模型名前缀猜。
    """
    found = find(kind, model_id, platform_id)
    if found and found[1].param_style:
        return found[1].param_style
    return platform(platform_id).param_style_defaults.get(kind, "")


def find(
    kind: str, model_id: str, platform_id: str = ""
) -> tuple[Platform, ModelOption] | None:
    """按模型名反查它属于哪家、是哪一条；清单外的名字返回 None。

    给了 `platform_id` 就先在选中的这家找；名字属于别家时仍如实返回归属，
    由调用方决定是"切回去"还是"改用这家的默认"。
    """
    text = (model_id or "").strip()
    if not text:
        return None
    scope = [platform(platform_id)] if platform_id else PLATFORMS
    rest = [item for item in PLATFORMS if item not in scope]
    for item in [*scope, *rest]:
        for option in item.models.get(kind, ()):
            if option.id == text:
                return item, option
    return None
