from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from digital_human.providers.aliyun import AliyunAsr, CosyVoiceTts, DashScopeEmbed, ProviderError


def _json(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _sentence(sentence_id: int, text: str, *, end: bool) -> str:
    return _json(
        {
            "header": {"event": "result-generated", "task_id": "task"},
            "payload": {
                "output": {
                    "sentence": {
                        "sentence_id": sentence_id,
                        "text": text,
                        "sentence_end": end,
                    }
                }
            },
        }
    )


def _tts_event(kind: str) -> str:
    return _json(
        {
            "header": {"event": "result-generated", "task_id": "task"},
            "payload": {"output": {"type": kind, "sentence": {"index": 0, "words": []}}},
        }
    )


@asynccontextmanager
async def fake_server(handler) -> AsyncIterator[str]:
    async with serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        yield f"ws://127.0.0.1:{port}/"


async def _say(tts: CosyVoiceTts, text: str) -> list[bytes]:
    task = tts.open()
    await task.push(text)
    await task.finish()
    chunks = [chunk.pcm async for chunk in task.audio()]
    await task.close()
    return chunks


async def test_asr_joins_final_sentences_and_sends_pcm() -> None:
    received = {"audio": b"", "run": None}

    async def handler(ws) -> None:
        received["run"] = json.loads(await ws.recv())
        await ws.send(_json({"header": {"event": "task-started", "task_id": "task"}, "payload": {}}))
        while True:
            message = await ws.recv()
            if isinstance(message, bytes):
                received["audio"] += message
                continue
            if json.loads(message)["header"]["action"] == "finish-task":
                await ws.send(_sentence(1, "什么是极限？", end=True))
                await ws.send(_sentence(2, "请再讲一遍。", end=True))
                await ws.send(
                    _json({"header": {"event": "task-finished", "task_id": "task"}, "payload": {}})
                )
                return

    async with fake_server(handler) as url:
        asr = AliyunAsr(api_key="test", model="fun-asr-realtime", endpoint=url)
        session = await asr.open(16000)
        pcm = b"\x00\x01" * 1600
        await session.push(pcm)
        text = await session.finish()
        await session.close()

    assert text == "什么是极限？请再讲一遍。"
    assert received["audio"] == pcm
    run = received["run"]
    assert run["payload"]["model"] == "fun-asr-realtime"
    assert run["payload"]["parameters"] == {"format": "pcm", "sample_rate": 16000}


async def test_asr_falls_back_to_partial_when_no_sentence_end() -> None:
    async def handler(ws) -> None:
        await ws.recv()
        await ws.send(_json({"header": {"event": "task-started", "task_id": "task"}, "payload": {}}))
        await ws.recv()
        await ws.send(_sentence(1, "老师的问题", end=False))
        await ws.send(_json({"header": {"event": "task-finished", "task_id": "task"}, "payload": {}}))

    async with fake_server(handler) as url:
        session = await AliyunAsr(api_key="test", model="fun-asr-realtime", endpoint=url).open(16000)
        await session.push(b"\x00\x00" * 320)
        text = await session.finish()
        await session.close()

    assert text == "老师的问题"


async def test_partial_keeps_the_sentences_already_finished() -> None:
    """说了两句、第二句还没说完：松手那一刻的中间结果必须是两句连起来。

    旧实现一旦有「没说完的那句」就只返回这一句——「刚才那道题。第二种解法怎么写」
    拿去提问的只剩后半句，指代没了，答非所问。本用例必须能红。
    """
    async def handler(ws) -> None:
        await ws.recv()
        await ws.send(_json({"header": {"event": "task-started", "task_id": "task"}, "payload": {}}))
        await ws.recv()
        await ws.send(_sentence(1, "刚才那道题。", end=True))
        await ws.send(_sentence(2, "第二种解法怎么写", end=False))
        await ws.recv()                                    # finish-task
        await ws.send(_sentence(2, "第二种解法怎么写？", end=True))
        await ws.send(_json({"header": {"event": "task-finished", "task_id": "task"}, "payload": {}}))

    async with fake_server(handler) as url:
        session = await AliyunAsr(api_key="test", model="fun-asr-realtime", endpoint=url).open(16000)
        await session.push(b"\x00\x00" * 320)
        for _ in range(200):                               # 等读循环把两句吃到
            if "怎么写" in session.partial:
                break
            await asyncio.sleep(0.01)
        eager = session.partial
        text = await session.finish()
        await session.close()

    assert eager == "刚才那道题。第二种解法怎么写"
    assert text == "刚才那道题。第二种解法怎么写？"


async def test_tts_sends_text_and_streams_pcm() -> None:
    received = {"run": None, "text": "", "actions": []}

    async def handler(ws) -> None:
        received["run"] = json.loads(await ws.recv())
        await ws.send(_json({"header": {"event": "task-started", "task_id": "task"}, "payload": {}}))
        follow = json.loads(await ws.recv())
        received["actions"].append(follow["header"]["action"])
        received["text"] = follow["payload"]["input"]["text"]
        finish = json.loads(await ws.recv())
        received["actions"].append(finish["header"]["action"])
        await ws.send(_tts_event("sentence-synthesis"))
        await ws.send(b"\x01\x02" * 240)
        await ws.send(_tts_event("sentence-synthesis"))
        await ws.send(b"\x03\x04" * 240)
        await ws.send(_tts_event("sentence-end"))
        await ws.send(_json({"header": {"event": "task-finished", "task_id": "task"}, "payload": {}}))

    async with fake_server(handler) as url:
        tts = CosyVoiceTts(
            api_key="test", model="cosyvoice-v3-flash",
            voice="longanyang", endpoint=url,
        )
        task = tts.open()
        await task.push("极限是什么？")
        await task.finish()
        chunks = [chunk async for chunk in task.audio()]
        await task.close()

    assert [chunk.pcm for chunk in chunks] == [b"\x01\x02" * 240, b"\x03\x04" * 240]
    assert received["text"] == "极限是什么？"
    assert received["actions"] == ["continue-task", "finish-task"]
    run = received["run"]
    assert run["payload"]["task"] == "tts"
    assert run["payload"]["model"] == "cosyvoice-v3-flash"
    parameters = run["payload"]["parameters"]
    assert parameters["voice"] == "longanyang"
    assert parameters["format"] == "pcm"
    assert parameters["sample_rate"] == 24000


async def test_tts_odd_length_frames_are_realigned_to_pcm_samples() -> None:
    """云端二进制帧可能切在半个采样中间（奇数长度）：攒齐再吐，下游 int16 解析才不炸。"""
    frames = [b"\x01\x02" * 10 + b"\x03", b"\x04\x05" * 5 + b"\x06", b"\x07\x08"]

    async def handler(ws) -> None:
        await ws.recv()
        await ws.send(_json({"header": {"event": "task-started", "task_id": "task"}, "payload": {}}))
        await ws.recv()
        await ws.recv()
        for frame in frames:
            await ws.send(frame)
        await ws.send(_json({"header": {"event": "task-finished", "task_id": "task"}, "payload": {}}))

    async with fake_server(handler) as url:
        tts = CosyVoiceTts(
            api_key="test", model="cosyvoice-v3-flash",
            voice="longanyang", endpoint=url,
        )
        task = tts.open()
        await task.push("你好")
        await task.finish()
        chunks = [chunk.pcm async for chunk in task.audio()]
        await task.close()

    assert all(len(item) % 2 == 0 for item in chunks)
    assert b"".join(chunks) == b"".join(frames)


async def test_tts_reuses_one_connection_for_later_sentences() -> None:
    """一句一连接的话，每句都要重新握手约 150 毫秒；连着的句子应该共用一条。"""
    connections = 0

    async def handler(ws) -> None:
        nonlocal connections
        connections += 1
        while True:
            try:
                run = json.loads(await ws.recv())
            except (ConnectionClosed, json.JSONDecodeError):
                return
            if run["header"]["action"] != "run-task":
                return
            task_id = run["header"]["task_id"]
            await ws.send(
                _json({"header": {"event": "task-started", "task_id": task_id}, "payload": {}})
            )
            await ws.recv()
            await ws.recv()
            await ws.send(b"\x01\x02" * 240)
            await ws.send(
                _json({"header": {"event": "task-finished", "task_id": task_id}, "payload": {}})
            )

    async with fake_server(handler) as url:
        tts = CosyVoiceTts(api_key="test", model="cosyvoice-v3-flash", voice="longanyang", endpoint=url)
        first = await _say(tts, "第一句。")
        second = await _say(tts, "第二句。")

    assert first == [b"\x01\x02" * 240]
    assert second == first
    assert connections == 1


async def test_tts_prewarm_opens_connection_before_first_sentence() -> None:
    connections = 0

    async def handler(ws) -> None:
        nonlocal connections
        connections += 1
        try:
            run = json.loads(await ws.recv())
        except (ConnectionClosed, json.JSONDecodeError):
            return
        task_id = run["header"]["task_id"]
        await ws.send(
            _json({"header": {"event": "task-started", "task_id": task_id}, "payload": {}})
        )
        await ws.recv()
        await ws.recv()
        await ws.send(b"\x05\x06" * 10)
        await ws.send(
            _json({"header": {"event": "task-finished", "task_id": task_id}, "payload": {}})
        )

    async with fake_server(handler) as url:
        tts = CosyVoiceTts(api_key="test", model="cosyvoice-v3-flash", voice="longanyang", endpoint=url)
        await tts.prewarm()
        assert connections == 1
        chunks = await _say(tts, "你好。")

    assert chunks == [b"\x05\x06" * 10]
    assert connections == 1


async def test_tts_failure_surfaces_server_reason() -> None:
    async def handler(ws) -> None:
        await ws.recv()
        await ws.send(_json({"header": {"event": "task-started", "task_id": "task"}, "payload": {}}))
        await ws.recv()
        await ws.recv()
        await ws.send(
            _json(
                {
                    "header": {
                        "event": "task-failed",
                        "task_id": "task",
                        "error_code": "InvalidVoice",
                        "error_message": "voice not found",
                    },
                    "payload": {},
                }
            )
        )

    async with fake_server(handler) as url:
        tts = CosyVoiceTts(api_key="test", model="cosyvoice-v3-flash", voice="longanyang", endpoint=url)
        task = tts.open()
        await task.push("你好")
        await task.finish()
        with pytest.raises(ProviderError, match="InvalidVoice"):
            async for _ in task.audio():
                pass


async def test_one_task_takes_many_sentences_in_order() -> None:
    """整段回答共用一条任务：连着送进去的句子按顺序接成一段语音。"""
    received: dict[str, list[str]] = {"runs": [], "continues": []}

    async def handler(ws) -> None:
        run = json.loads(await ws.recv())
        received["runs"].append(run["header"]["task_id"])
        await ws.send(
            _json({"header": {"event": "task-started", "task_id": run["header"]["task_id"]}, "payload": {}})
        )
        while True:
            message = json.loads(await ws.recv())
            action = message["header"]["action"]
            if action == "continue-task":
                received["continues"].append(message["payload"]["input"]["text"])
                continue
            break
        await ws.send(b"\x01\x02" * 240)
        await ws.send(
            _json({"header": {"event": "task-finished", "task_id": run["header"]["task_id"]}, "payload": {}})
        )

    async with fake_server(handler) as url:
        tts = CosyVoiceTts(api_key="test", model="cosyvoice-v3-flash", voice="longanyang", endpoint=url)
        task = tts.open()
        for sentence in ("第一句。", "第二句。", "第三句。"):
            await task.push(sentence)
        await task.finish()
        chunks = [chunk.pcm async for chunk in task.audio()]
        await task.close()

    assert len(received["runs"]) == 1
    assert received["continues"] == ["第一句。", "第二句。", "第三句。"]
    assert chunks == [b"\x01\x02" * 240]


async def test_opening_a_task_costs_nothing_until_there_is_text() -> None:
    """这一轮一个字都没出：不该为它连一次、开一个任务。"""
    connections = 0

    async def handler(ws) -> None:
        nonlocal connections
        connections += 1
        await ws.recv()

    async with fake_server(handler) as url:
        tts = CosyVoiceTts(api_key="test", model="cosyvoice-v3-flash", voice="longanyang", endpoint=url)
        task = tts.open()
        await task.finish()
        assert [chunk async for chunk in task.audio()] == []
        await task.close()

    assert connections == 0


def test_thinking_args_only_go_to_families_that_support_them() -> None:
    """思考参数只发验证过的家族：qwen3 带上限，deepseek 只发开关，别家一个都不发。"""
    from digital_human.providers.aliyun import DashScopeLlm

    qwen = DashScopeLlm("test", "qwen3.8-flash", thinking=True)
    assert qwen._extra_body() == {
        "enable_thinking": True,
        "thinking_budget": DashScopeLlm.THINKING_BUDGET,
    }
    assert DashScopeLlm("test", "qwen3.8-flash")._extra_body() == {
        "enable_thinking": False
    }
    assert DashScopeLlm("test", "deepseek-v4.1-flash", thinking=True)._extra_body() == {
        "enable_thinking": True
    }
    assert DashScopeLlm("test", "某家模型")._extra_body() is None


async def test_unfinished_task_is_dropped_so_the_next_one_starts_clean() -> None:
    """打断时半截任务还留在连接上，下一轮会先读到它的声音——只能丢掉重连。"""

    async def handler(ws) -> None:
        run = json.loads(await ws.recv())
        await ws.send(
            _json({"header": {"event": "task-started", "task_id": run["header"]["task_id"]}, "payload": {}})
        )
        try:
            await ws.recv()
        except ConnectionClosed:
            pass

    async with fake_server(handler) as url:
        tts = CosyVoiceTts(api_key="test", model="cosyvoice-v3-flash", voice="longanyang", endpoint=url)
        task = tts.open()
        await task.push("说了一半")
        await task.close()
        assert tts._ws is None


def test_brain_uses_the_preset_address() -> None:
    """答题地址只从预设来；Key 只有一把，大脑和耳朵嘴巴共用。"""
    from digital_human.config import Settings
    from digital_human.providers import build_providers

    settings = Settings(mock=False, api_key="sk-speech-000000")
    _, llm, _ = build_providers(settings)

    assert llm._client.api_key == "sk-speech-000000"


def _status_error(status: int, body: dict) -> object:
    import httpx
    from openai import APIStatusError

    request = httpx.Request("POST", "https://example.com/chat/completions")
    response = httpx.Response(status, request=request, json=body)
    return APIStatusError("boom", response=response, body=body)


def _dashscope_error(exc: object) -> object:
    """错误码表按平台查：这里用百炼本尊，FreeTierOnly 才归它自己那段。"""
    from digital_human.providers.aliyun import DashScopeLlm

    return DashScopeLlm(
        api_key="sk-test", model="deepseek-v4.1-flash", base_url="https://example.com/v1"
    )._status_error(exc)  # type: ignore[arg-type]


def test_free_tier_quota_is_not_reported_as_a_bad_key() -> None:
    """免费额度用完时百炼回 403：要提示充值，别让人以为 Key 填错了。"""
    exc = _status_error(
        403,
        {
            "error": {
                "message": "Free quota exhausted.",
                "type": "AllocationQuota.FreeTierOnly",
                "code": "AllocationQuota.FreeTierOnly",
            }
        },
    )
    error = _dashscope_error(exc)
    assert error.kind == "quota"
    assert "额度用完" in str(error)


def test_401_and_429_keep_their_own_messages() -> None:
    assert "鉴权失败" in str(_dashscope_error(_status_error(401, {"code": "InvalidApiKey"})))
    assert "限流" in str(_dashscope_error(_status_error(429, {})))


# ---------- 按意思找：坐标这一路 ----------


def _embedder(monkeypatch, create) -> DashScopeEmbed:
    embed = DashScopeEmbed(
        api_key="sk-test", model="text-embedding-v4", base_url="https://example.com/v1"
    )
    monkeypatch.setattr(embed._client.embeddings, "create", create)
    return embed


def _vectors(count: int, *, reverse: bool = False, base: int = 0) -> SimpleNamespace:
    """服务端回的 data：坐标里带上"这是第几段"，故意倒着回，逼实现按 index 排。"""
    order = list(range(count))[::-1] if reverse else list(range(count))
    return SimpleNamespace(
        data=[SimpleNamespace(index=i, embedding=[float(base + i), 1.0]) for i in order]
    )


async def test_embed_slices_by_the_house_limit_and_keeps_the_order(monkeypatch) -> None:
    """一次能收几条是厂商的事：交 25 段，实现自己切成 10/10/5，回来的坐标不许错位。"""
    sent: list[list[str]] = []

    async def create(*, model, input):
        assert model == "text-embedding-v4"
        sent.append(list(input))
        base = sum(len(batch) for batch in sent[:-1])
        return _vectors(len(input), reverse=True, base=base)

    got = await _embedder(monkeypatch, create).embed([f"第{i}段" for i in range(25)])
    assert [len(batch) for batch in sent] == [10, 10, 5]
    assert got == [[float(i), 1.0] for i in range(25)]


async def test_embed_refuses_a_short_answer_instead_of_misaligning(monkeypatch) -> None:
    """少回一条就不许用：坐标和文字错位比没有坐标更糟——会一本正经地翻错章。"""

    async def create(*, model, input):
        return _vectors(len(input) - 1)

    with pytest.raises(ProviderError) as caught:
        await _embedder(monkeypatch, create).embed(["甲", "乙"])
    assert caught.value.kind == "unknown"
    assert "只回来 1 条" in str(caught.value)


async def test_embed_with_nothing_to_send_costs_no_request(monkeypatch) -> None:
    async def create(**kwargs):
        raise AssertionError("没东西可算就不该发请求")

    assert await _embedder(monkeypatch, create).embed([]) == []


async def test_embed_quota_error_says_top_up_not_bad_key(monkeypatch) -> None:
    """坐标这一路的错误也走同两张表：免费额度用完要说充值，别让人去重贴 Key。"""

    async def create(**kwargs):
        raise _status_error(
            403,
            {
                "error": {
                    "message": "Free quota exhausted.",
                    "type": "AllocationQuota.FreeTierOnly",
                    "code": "AllocationQuota.FreeTierOnly",
                }
            },
        )

    with pytest.raises(ProviderError) as caught:
        await _embedder(monkeypatch, create).embed(["甲"])
    assert caught.value.kind == "quota"
    assert "额度用完" in str(caught.value)
