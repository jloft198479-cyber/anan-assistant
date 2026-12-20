"""全局隔离：任何一条用例都不许碰老师自己的 data/。

2026-10-30 踩过：两条形象用例漏了数据目录隔离，跑一次测试就把真实
settings.json 的 avatar 从土拨鼠改成安安，老师重开桌宠发现形象变了。
"""

from __future__ import annotations

import pytest

from digital_human import config


@pytest.fixture(autouse=True)
def _never_touch_real_data(monkeypatch: pytest.MonkeyPatch, tmp_path):
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path / "home"))
    config.data_dir.cache_clear()
    yield
    config.data_dir.cache_clear()
