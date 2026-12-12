# SPDX-License-Identifier: Apache-2.0
"""CR-20261212-CLIENT-NAV-RESTORE §6：客户端 0.7.1 导航恢复的可执行验收。

三条硬约束（一个都不许靠“看起来对”）：

1. 13 个 key 恰好覆盖一次，展平顺序 = CR §3 的目标顺序；
2. ``token_plan`` 是第 1 项（置顶），``gpu`` 是第 11 项且仍是 BETA 监控页；
3. 设计稿 v3 的侧栏文案与代码 ``ia.PAGES[*].title`` 逐项一致（设计稿缺席时 skip，
   不把“找不到文件”伪装成通过）。
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from djb_node.desktop import ia
from djb_node.desktop.views import VIEW_KEYS

EXPECTED = (
    "token_plan", "models", "access", "overview", "bench", "tasks",
    "receipts", "earnings", "agent", "yield", "gpu", "account", "logs",
)
EXPECTED_TITLES = (
    "共享 Token Plan", "模型与探针", "本机设置", "总览", "性能基准", "任务队列",
    "收据", "收益", "Agent 接入", "暂停接单", "GPU 共享", "账户与安全", "日志",
)

DESIGN = Path(__file__).resolve().parents[5] / "reports" / "TOKENPLAN-UX-20261211" / "design" / "v3" / "main.html"


def test_flat_order_matches_the_cr():
    assert ia.flat_keys() == EXPECTED
    assert sorted(ia.flat_keys()) == sorted(VIEW_KEYS)
    assert len(set(ia.flat_keys())) == 13


def test_token_plan_is_first_and_gpu_is_tenth():
    assert ia.index_of("token_plan") == 0
    assert ia.index_of("gpu") == 10
    gpu = ia.page("gpu")
    assert gpu.beta is True
    assert "GPU 共享" in gpu.title
    assert "本机监控" in gpu.subtitle
    assert ia.index_of("gpu") >= ia.MIN_GPU_INDEX


def test_sidebar_titles_are_the_contract_copy():
    assert tuple(ia.page(key).title for key in EXPECTED) == EXPECTED_TITLES


@pytest.mark.skipif(not DESIGN.exists(), reason="设计稿 v3 不在工作区（CI 只跑代码断言）")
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
