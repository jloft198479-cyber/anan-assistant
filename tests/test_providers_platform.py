"""三家可切换的最小闭环：五张表装配、能力前置拒绝、Key 按平台分槽、共用基类。"""

from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path

import pytest

from digital_human import config
from digital_human.models import (
    ASR,
    EMBED,
    KINDS,
    LLM,
    TTS,
    VISION,
    catalog,
    default_platform,
    embed_platform,
    resolve_model,
    voices_for,
)
from digital_human.providers import (
    _BUILDERS,
    ProviderError,
    _model_name,
    build_embedder,
    build_providers,
    build_vision,
)
from digital_human.providers.aliyun import DashScopeEmbed, DashScopeLlm, DashScopeVision
from digital_human.providers.ark import ArkLlm
from digital_human.providers.openai_compat import OpenAICompatibleLlm
from digital_human.providers.unsupported import UnsupportedAsr, UnsupportedTts


def _settings(**kwargs):
    base = {
        "brain_platform": "ark",
        "voice_platform": "ark",
        "api_key": "test-key",
        "provider_keys": {"ark": "ark-test", "dashscope": "sk-test"},
        "mock": False,
    }
    base.update(kwargs)
    return config.Settings(**base)


def test_catalog_lists_three_platforms_and_their_capabilities() -> None:
    ids = [item.id for item in catalog.platforms()]
    assert ids == ["dashscope", "ark", "deepseek"]
    assert default_platform() == ids[0]
    # 能力是声明出来的：没声明的当没有（默认拒绝），所以方舟只许有对话。
    assert catalog.supports(LLM, "dashscope")
    assert catalog.supports(VISION, "dashscope")
    assert catalog.supports(LLM, "ark")
    assert not catalog.supports(VISION, "ark")
    assert not catalog.supports(catalog.ASR, "ark")
    assert catalog.streams(LLM, "ark")
    # 按意思找只有百炼真有：方舟的文本向量已下线、DeepSeek 官方没有这服务（2026-11-05 核）。
    assert catalog.supports(EMBED, "dashscope")
    assert not catalog.supports(EMBED, "ark")
    assert not catalog.supports(EMBED, "deepseek")
    # 一次性请求，不算流式
    assert not catalog.streams(EMBED, "dashscope")


def test_the_tables_have_a_builder_for_every_declared_capability() -> None:
    """五张表齐全；声明了的能力必须有构造器——两边对不上就是装配时的哑炮。"""
    assert set(_BUILDERS) == set(KINDS)
    for info in catalog.platforms():
        for kind in info.capabilities:
            assert info.id in _BUILDERS[kind], f"{info.id} 声明了 {kind} 却没有构造器"
        for kind, table in _BUILDERS.items():
            if info.id in table:
                assert kind in info.capabilities, f"{info.id} 有 {kind} 构造器却没声明能力"


def _config_imports(path: Path) -> list[str]:
    """这个文件里伸向配置层的 import，返回原文好让报错点名。"""
    hits: list[str] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "config" or alias.name.startswith(("config.", "digital_human.config")):
                    hits.append(f"import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            named = ", ".join(alias.name for alias in node.names)
            if module in {"config", "digital_human.config"} or module.startswith(
                ("config.", "digital_human.config.")
            ):
                hits.append(f"from {'.' * node.level}{module} import {named}")
            elif module in {"", "digital_human"} and any(
                alias.name == "config" for alias in node.names
            ):
                # `from .. import config`（模块名空）和 `from digital_human import config`
                # 这两种：目标藏在被引名字里，光看模块名抓不到
                hits.append(f"from {'.' * node.level}{module} import {named}")
    return hits


def test_providers_never_import_the_config_layer() -> None:
    """装配层只认 `ModelSource` 这张自己声明的形状，不许回头 import 配置层。

    结构断言 R1 把 `config` 当"共享底座"放行了（`SHARED_MODULES`），所以这条越层依赖
    重新长回来时不会有任何门报红——只能在这儿钉住。例外只剩 `aliyun.py` 借一个 `log`，
    那处等契约层搬家时一并处理；例外清单写死，多一处就红。

    用 AST 而不是扫文本：`import digital_human.config`、`from .. import config`、
    `from digital_human import config` 这几种写法扫关键字会漏；子包也要查（P2 一拆
    `providers/aliyun/` 就藏在目录里），所以递归走 `rglob`。
    """
    root = Path(config.__file__).parent / "providers"
    offenders = {
        f"{path.relative_to(root).as_posix()}: {statement}"
        for path in sorted(root.rglob("*.py"))
        for statement in _config_imports(path)
    }
    assert offenders == {"aliyun.py: from ..config import log"}


def test_model_name_reads_the_field_that_belongs_to_each_kind() -> None:
    """五类各读自己的型号字段——查 `_model_name` 内部那五条分支。

    为什么单独查这一处：接错线**不会报错**。`_assemble` 只挡"名字属于别家平台"，同家的
    另一个类别（把嘴的名字给耳朵）和清单外的名字都原样透传，症状是按住说话没反应、日志里
    看不出来。函数内部和调用点是两处能接错的地方，所以这里直查分支，另一条端到端断言查调用点。
    """
    source = _settings(
        model="m-llm", vision_model="m-vision", asr_model="m-asr", tts_model="m-tts",
        embed_model="m-embed",
    )
    assert _model_name(source, LLM) == "m-llm"
    assert _model_name(source, VISION) == "m-vision"
    assert _model_name(source, ASR) == "m-asr"
    assert _model_name(source, TTS) == "m-tts"
    assert _model_name(source, EMBED) == "m-embed"


def test_each_kind_is_built_with_its_own_model() -> None:
    """五个调用点各把自己那一类的型号名交到装配里——查调用点，不查 `_model_name` 内部。

    为什么两条都要：上面那条直查 `_model_name`，它只能抓到"函数内部把 ASR 分支写成读
    tts_model"；真会出事的是调用点把类别实参抄错（`_assemble(source, ASR, ..., _model_name(source, TTS))`），
    那种错法内部完全正确，直查锁看不见。
    这条断言的效力取决于五个默认型号名互不相同——一旦两类共用一个名字就白写，所以先当场查一遍。
    """
    names = {
        kind: catalog.default_model(kind, "dashscope") for kind in (LLM, VISION, ASR, TTS, EMBED)
    }
    assert len(set(names.values())) == 5, f"五类默认型号不够区分，这条断言会失去意义：{names}"
    source = _settings(
        brain_platform="dashscope",
        voice_platform="dashscope",
        model=names[LLM],
        vision_model=names[VISION],
        asr_model=names[ASR],
        tts_model=names[TTS],
        embed_model=names[EMBED],
    )
    asr, llm, tts = build_providers(source)
    assert (asr._model, llm._model, tts._model, build_vision(source)._model) == (
        source.asr_model,
        source.model,
        source.tts_model,
        source.vision_model,
    )
    assert build_embedder(source).embedder._model == source.embed_model


def test_unknown_kind_is_refused_loudly() -> None:
    """冒出没见过的服务类别：明说不认识，不许悄悄当成某一类去读字段。"""
    with pytest.raises(ProviderError):
        _model_name(_settings(), "embedding")


def test_dashscope_platform_assembles_all_five() -> None:
    asr, llm, tts = build_providers(
        _settings(brain_platform="dashscope", voice_platform="dashscope",
                  api_key="sk-test")
    )
    assert type(asr).__name__ == "AliyunAsr"
    assert isinstance(llm, DashScopeLlm)
    assert type(tts).__name__ == "CosyVoiceTts"
    assert isinstance(
        build_vision(_settings(brain_platform="dashscope", voice_platform="dashscope",
                                api_key="sk-test")),
        DashScopeVision,
    )
    assert isinstance(
        build_embedder(_settings(brain_platform="dashscope", voice_platform="dashscope",
                                 api_key="sk-test")).embedder,
        DashScopeEmbed,
    )


def test_coordinates_follow_the_brain_and_stay_quiet_when_it_is_the_same_house() -> None:
    """脑子那家自己就有这服务：一把 Key 顺手用掉，老师什么都不用配、也不该被啰嗦一句。"""
    setup = build_embedder(_settings(brain_platform="dashscope", voice_platform="dashscope"))
    assert isinstance(setup.embedder, DashScopeEmbed)
    assert setup.embedder._client.api_key == "sk-test"
    assert setup.notice == ""


def test_coordinates_borrow_the_other_house_key_and_say_so() -> None:
    """D30/D31：脑子换成没有这服务的家，坐标借另一家**已有**的 Key，借了就要说一句。"""
    setup = build_embedder(_settings())          # 脑子是方舟，两家 Key 都在
    assert isinstance(setup.embedder, DashScopeEmbed)
    assert setup.embedder._client.api_key == "sk-test"      # 借的是百炼那把，不是方舟那把
    assert "借" in setup.notice
    assert catalog.platform("ark").name in setup.notice
    assert catalog.platform("dashscope").name in setup.notice


def test_deepseek_brain_still_gets_coordinates() -> None:
    """官方没有向量服务的那家当脑子，照样能按意思找——脑子和坐标是两件事。"""
    source = _settings(
        brain_platform="deepseek",
        provider_keys={"deepseek": "sk-d", "dashscope": "sk-a"},
    )
    assert not catalog.supports(EMBED, "deepseek")
    assert build_embedder(source).embedder._client.api_key == "sk-a"


def test_no_coordinate_key_means_lexical_search_not_an_error() -> None:
    """借不到就不配：退回按字找、说一句，**不许抛错把课堵上**（验收第 10 条）。"""
    setup = build_embedder(_settings(provider_keys={"ark": "ark-test"}))
    assert setup.embedder is None
    assert "按字找" in setup.notice
    assert catalog.platform("dashscope").name in setup.notice


def test_embed_platform_is_the_one_answer_both_layers_ask() -> None:
    """界面和装配挑同一家：脑子有就用脑子，没有就用接了这服务的那家。"""
    assert embed_platform("dashscope").id == "dashscope"
    assert embed_platform("ark").id == "dashscope"
    assert embed_platform("deepseek").id == "dashscope"
    assert embed_platform("").id == "dashscope"


def test_mock_never_reaches_the_coordinate_service() -> None:
    setup = build_embedder(_settings(mock=True))
    assert setup.embedder is None
    assert setup.notice == ""


def test_ark_platform_marks_voice_as_unsupported_instead_of_borrowing() -> None:
    """方舟没接语音：给"明说不支持"的占位，绝不回落到阿里云那把 Key。"""
    asr, llm, tts = build_providers(_settings())
    assert isinstance(llm, ArkLlm)
    assert isinstance(asr, UnsupportedAsr)
    assert isinstance(tts, UnsupportedTts)
    with pytest.raises(ProviderError) as caught:
        asyncio.run(asr.open(16000))
    assert "不能识别语音" in str(caught.value)
    with pytest.raises(ProviderError) as caught:
        tts.open()
    assert "不能合成语音" in str(caught.value)


def test_ark_vision_is_refused_before_any_client_is_built(monkeypatch) -> None:
    """能力声明是"调用前拒绝"：连客户端都不该建，更别说发请求。"""
    built: list[str] = []

    def boom(*args, **kwargs):
        built.append("client")
        raise AssertionError("不该建客户端")

    monkeypatch.setattr("digital_human.providers.openai_compat.AsyncOpenAI", boom)
    with pytest.raises(ProviderError) as caught:
        build_vision(_settings())
    assert "看不了图" in str(caught.value)
    assert caught.value.kind == "other"
    assert built == []


def test_both_llms_are_thin_subclasses_of_one_base() -> None:
    """两家只留差异：请求与流式解析都在公共底座里，谁都没再写一遍 `stream`。"""
    assert issubclass(ArkLlm, OpenAICompatibleLlm)
    assert issubclass(DashScopeLlm, OpenAICompatibleLlm)
    assert "stream" not in vars(ArkLlm)
    assert "stream" not in vars(DashScopeLlm)


def test_switching_platform_works_in_the_same_process() -> None:
    first = build_providers(
        _settings(brain_platform="dashscope", voice_platform="dashscope",
                  api_key="sk-test")
    )
    second = build_providers(_settings(brain_platform="ark", voice_platform="ark"))
    third = build_providers(
        _settings(brain_platform="dashscope", voice_platform="dashscope",
                  api_key="sk-test")
    )
    assert isinstance(first[1], DashScopeLlm)
    assert isinstance(second[1], ArkLlm)
    assert isinstance(third[1], DashScopeLlm)


def test_missing_platform_key_is_blocked_on_the_spot() -> None:
    with pytest.raises(ProviderError) as caught:
        build_providers(_settings(provider_keys={"dashscope": "sk-test"}, api_key=None))
    message = str(caught.value)
    assert "方舟" in message
    assert caught.value.kind == "auth"


def test_other_platforms_model_name_falls_back_to_local_default() -> None:
    """配置里存着百炼的型号名，切到方舟不能拿这个名字去问方舟。"""
    foreign = resolve_model(LLM, "qwen3.6-flash", platform_id="ark")
    assert foreign.platform_id == "dashscope"
    local = resolve_model(LLM, catalog.default_model(LLM, "ark"), platform_id="ark")
    assert local.platform_id == "ark"
    assert local.model == "deepseek-v4-flash-ga-260731"


def test_unavailable_kind_has_no_cross_vendor_default() -> None:
    """方舟没接语音：这类的出厂默认是空串，不会拿阿里云的型号名顶上。"""
    assert catalog.default_model(catalog.ASR, "ark") == ""


def test_keys_are_stored_per_platform(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.data_dir.cache_clear()
    payload = {
        "platform": "ark",
        "provider_keys": {"ark": "ark-test", "dashscope": "sk-test"},
    }
    (config.data_dir() / config.SETTINGS_NAME).write_text(
        json.dumps(payload), encoding="utf-8"
    )
    settings = config.build_settings()
    assert settings.brain_platform == "ark"
    assert settings.voice_platform == "ark"
    assert settings.api_key == "ark-test"
    assert settings.key_for("dashscope") == "sk-test"
    config.data_dir.cache_clear()


def test_legacy_single_key_belongs_to_current_platform(tmp_path, monkeypatch) -> None:
    """老配置只有一把 Key：它属于"当时所选平台"，绝不借给别家。"""
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    monkeypatch.delenv(config.KEY_ENV, raising=False)
    config.data_dir.cache_clear()
    (config.data_dir() / config.SETTINGS_NAME).write_text(
        json.dumps({"api_key": "sk-legacy"}), encoding="utf-8"
    )
    settings = config.build_settings()
    assert settings.api_key == "sk-legacy"
    assert settings.key_for(settings.brain_platform) == "sk-legacy"
    assert settings.key_for("ark") == ""
    config.data_dir.cache_clear()


def test_unknown_platform_id_is_refused_not_silently_aliased() -> None:
    """平台 id 打错（比如规划文档里的旧写法 aliyun）就拒绝，不许静默当第一家。"""
    with pytest.raises(ProviderError) as caught:
        build_providers(_settings(brain_platform="aliyun", voice_platform="aliyun"))
    assert caught.value.kind == "other"
    assert "aliyun" in str(caught.value)


def test_brain_and_voice_use_their_own_platforms_and_keys() -> None:
    """脑子走方舟、嘴走百炼：两件各自拿自己那家的 Key，谁也不借谁。"""
    settings = _settings(
        brain_platform="ark",
        voice_platform="dashscope",
        api_key=None,
        provider_keys={"ark": "ark-test", "dashscope": "sk-test"},
    )
    asr, llm, tts = build_providers(settings)
    assert isinstance(llm, ArkLlm)
    assert llm._client.api_key == "ark-test"
    assert type(asr).__name__ == "AliyunAsr"
    assert type(tts).__name__ == "CosyVoiceTts"


def test_voice_bundle_does_not_follow_the_brain_platform() -> None:
    """脑子在百炼、嘴在方舟：嘴缺的两门明说不支持，绝不借百炼顶上。"""
    settings = _settings(
        brain_platform="dashscope",
        voice_platform="ark",
        api_key="sk-test",
        provider_keys={"dashscope": "sk-test"},
    )
    asr, llm, tts = build_providers(settings)
    assert isinstance(llm, DashScopeLlm)
    assert isinstance(asr, UnsupportedAsr)
    assert isinstance(tts, UnsupportedTts)


def test_voice_platform_without_its_own_key_degrades_instead_of_raising() -> None:
    """嘴那家没填 Key：不借脑子那把，也不让整只桌宠起不来；语音降级为打字。"""
    settings = _settings(
        brain_platform="ark",
        voice_platform="dashscope",
        api_key="ark-test",
        provider_keys={"ark": "ark-test"},
    )
    asr, llm, tts = build_providers(settings)
    assert isinstance(llm, ArkLlm)
    assert isinstance(asr, UnsupportedAsr)
    assert isinstance(tts, UnsupportedTts)
    assert "还没填 Key" in str(asr._refuse())


def test_vision_follows_the_brain_platform() -> None:
    """看图属于脑子那个包：脑子在方舟就看不了图，不偷偷换百炼。"""
    with pytest.raises(ProviderError):
        build_vision(
            _settings(
                brain_platform="ark",
                voice_platform="dashscope",
                provider_keys={"ark": "ark-test", "dashscope": "sk-test"},
            )
        )


def test_voices_are_looked_up_per_platform() -> None:
    """音色清单按平台取：百炼有一整套，方舟没接合成就是空。"""
    assert len(voices_for("dashscope")) == 11
    assert voices_for("ark") == ()


def _status_error(status: int, body: dict) -> object:
    import httpx
    from openai import APIStatusError

    request = httpx.Request("POST", "https://example.com/chat/completions")
    response = httpx.Response(status, request=request, json=body)
    return APIStatusError("boom", response=response, body=body)


def test_ark_403_overdue_is_not_reported_as_bad_key() -> None:
    """方舟的 403 分好几种：欠费要提示充值，没权限才落 Key 错，别合成一类。"""
    llm = ArkLlm(api_key="ark-test", model=catalog.default_model(LLM, "ark"))
    overdue = llm._status_error(
        _status_error(
            403,
            {"error": {"code": "AccountOverdueError", "message": "account overdue"}},
        )
    )
    assert overdue.kind == "overdue"
    assert "欠费" in str(overdue)
    auth = llm._status_error(
        _status_error(403, {"error": {"code": "AccessDenied", "message": "denied"}})
    )
    assert auth.kind == "auth"
