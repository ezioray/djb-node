# SPDX-License-Identifier: Apache-2.0
"""客户端导航标题契约（0.7.3 起以 CR-20261208 A2 / V5 为准）。

0.7.1 的 CR-20261212-CLIENT-NAV-RESTORE 组序（五组）已被 0.7.3 的 A2 四组 + 置顶总览
（``changes/CR-20261208-CLIENT-NAV-VISUAL.md`` §3 / ``CR-20261214-CLIENT-073-HANDOFF.md``）
取代；**13 个页面标题契约不变**，本文件继续钉住它们与新的展平顺序。
设计稿 v3 是 0.7.1 的旧组序，已标 superseded，不再当作 0.7.3 的验收源。
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from djb_node.desktop import ia
from djb_node.desktop.views import VIEW_KEYS

EXPECTED = (
    "overview", "token_plan", "agent", "models", "tasks",
    "receipts", "earnings", "yield",
    "access", "bench", "gpu", "logs", "account",
)
TITLES = {
    "token_plan": "共享 Token Plan", "models": "模型与探针", "access": "本机设置",
    "overview": "总览", "bench": "性能基准", "tasks": "任务队列",
    "receipts": "收据", "earnings": "收益", "agent": "Agent 接入",
    "yield": "暂停接单", "gpu": "GPU 共享", "account": "账户与安全", "logs": "日志",
}
EXPECTED_TITLES = tuple(TITLES[key] for key in EXPECTED)

DESIGN = Path(__file__).resolve().parents[5] / "reports" / "TOKENPLAN-UX-20261211" / "design" / "v3" / "main.html"


def test_flat_order_matches_the_a2_contract():
    assert ia.flat_keys() == EXPECTED
    assert sorted(ia.flat_keys()) == sorted(VIEW_KEYS)
    assert len(set(ia.flat_keys())) == 13


def test_overview_is_pinned_and_gpu_is_eleventh_beta():
    assert ia.index_of("overview") == 0
    assert ia.index_of("token_plan") == 1
    assert ia.index_of("gpu") == 10
    gpu = ia.page("gpu")
    assert gpu.beta is True
    assert "GPU 共享" in gpu.title
    assert "本机监控" in gpu.subtitle
    assert ia.index_of("gpu") >= ia.MIN_GPU_INDEX
    assert ia.pinned_keys() == ("overview",)


def test_sidebar_titles_are_the_contract_copy():
    assert tuple(ia.page(key).title for key in EXPECTED) == EXPECTED_TITLES


@pytest.mark.skip(reason="设计稿 v3 是 0.7.1 旧组序（superseded by CR-20261208 A2 / V5）")
def test_design_v3_nav_matches_code():
    html = DESIGN.read_text(encoding="utf-8")
    nav = re.search(r"<nav>(.*?)</nav>", html, re.S)
    assert nav, "设计稿缺 <nav>"
    items = re.findall(r'<div class="navi[^"]*">(.*?)</div>', nav.group(1), re.S)
    texts = []
    for raw in items:
        text = re.sub(r"<[^>]+>", "", raw)
        text = re.sub(r"\s+", " ", text).strip()
        text = re.sub(r"\s*BETA$", "", text).strip()
        texts.append(text)
    assert tuple(texts) == EXPECTED_TITLES
