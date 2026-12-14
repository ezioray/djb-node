# SPDX-License-Identifier: Apache-2.0
"""V5 导航壳层（CR-20261208 A2 / CR-20261214-CLIENT-073）：置顶总览 + 四组
（共享/收益/本机/账户）+ 组标题可折叠 + 折叠状态持久化。

三条硬要求，一条一个测试面：

1. **分组渲染**：置顶独立项总览 + 四组、组序固定、13 项一个不少；
2. **折叠持久化**：默认全展开；折叠后写进客户端偏好（``nav_collapsed``），重开窗口仍是折叠；
3. **13 个入口仍可达**：侧栏项都在（折叠只是不显示，不是删掉）、``show_view`` 都能到，
   去折叠组里的页会自动展开该组（置顶项不折叠）。
"""
from __future__ import annotations

import json

import pytest

from djb_node.desktop import app as app_module
from djb_node.desktop import ia, theme
from djb_node.desktop.controller import DesktopController
from djb_node.desktop.datasource import FakeDataSource
from djb_node.desktop.views import VIEW_KEYS

from tests.tk_support import needs_tk, new_root


def _app(root, tmp_path):
    """真窗口 + 临时偏好目录（不碰真实 ~/.djb）。"""
    controller = DesktopController(FakeDataSource(dict(app_module._DEMO_SECTIONS), source="test"))
    return app_module.DesktopApp(controller, root=root, prefs_home=str(tmp_path))

#: CR-20261208 §3 / 0.7.3 V5：共享 / 收益 / 本机 / 账户；总览是置顶独立项
EXPECTED_GROUPS = (
    ("share", "共享", ("token_plan", "agent", "models", "tasks")),
    ("earn", "收益", ("receipts", "earnings", "yield")),
    ("machine", "本机", ("access", "bench", "gpu", "logs")),
    ("account", "账户", ("account",)),
)


def _groups(plan):
    return [(section, items, folded) for section, items, folded in plan
            if not getattr(section, "pinned", False)]


# ───────────────────────────────────────────────────── 1) 分组渲染（GUI-free）
def test_four_groups_plus_pinned_overview_cover_all_thirteen_views():
    plan = app_module.nav_plan(ia.resolve_ia(None))
    first_section, first_items, first_folded = plan[0]
    assert first_section.pinned is True and first_folded is False
    assert [item[0] for item in first_items] == ["overview"]
    groups = _groups(plan)
    assert [(section.key, section.title, tuple(section.keys)) for section, _i, _f in groups]         == list(EXPECTED_GROUPS)
    flat = [item[0] for _section, items, _folded in plan for item in items]
    assert tuple(flat) == ia.flat_keys()
    assert sorted(flat) == sorted(VIEW_KEYS)
    assert len(set(flat)) == 13
    assert [section.latin for section, _i, _f in groups] == ["SHARE", "EARN", "MACHINE", "ACCOUNT"]


def test_group_titles_are_chinese_and_have_no_english():
    for section, _items, _folded in app_module.nav_plan(ia.resolve_ia(None)):
        assert not ia.has_english(section.title), section.title
        assert not ia.has_english(section.micro), section.micro


def test_plan_reports_collapsed_state_per_group():
    plan = app_module.nav_plan(ia.resolve_ia(None), {"earn", "machine"})
    folded = {section.key: folded for section, _items, folded in plan}
    assert folded == {"": False, "share": False, "earn": True,
                      "machine": True, "account": False}


# ───────────────────────────────────────────────────── 2) 折叠 + 持久化（真窗口）
@needs_tk
def test_sidebar_starts_fully_expanded(tmp_path):
    root = new_root()
    try:
        app = _app(root, tmp_path)
        for key in ("share", "earn", "machine", "account"):
            assert app._nav_section_bodies[key].winfo_ismapped(), key
        assert app._nav_buttons["overview"].winfo_ismapped()
    finally:
        root.destroy()


@needs_tk
def test_collapsing_a_group_hides_items_and_persists(tmp_path):
    root = new_root()
    try:
        app = _app(root, tmp_path)
        root.update()
        app._toggle_nav_section("earn")
        root.update()
        assert not app._nav_section_bodies["earn"].winfo_ismapped()
        # 偏好文件里记着这个组（默认不写 = 全展开）
        prefs = json.loads(theme.prefs_path(str(tmp_path)).read_text(encoding="utf-8"))
        assert prefs["nav_collapsed"] == ["earn"]
        # 其它组不受影响
        assert app._nav_section_bodies["share"].winfo_ismapped()
        assert app._nav_buttons["overview"].winfo_ismapped()
    finally:
        root.destroy()


@needs_tk
def test_collapsed_state_survives_a_restart(tmp_path):
    root = new_root()
    try:
        app = _app(root, tmp_path)
        root.update()
        app._set_nav_collapsed("machine", True)
        root.update()
    finally:
        root.destroy()

    second_root = new_root()
    try:
        again = _app(second_root, tmp_path)
        second_root.update()
        assert "machine" in again._collapsed_sections
        assert not again._nav_section_bodies["machine"].winfo_ismapped()
        assert again._nav_section_chevrons["machine"].cget("text") == "▸"
        # 再点一次展开并落盘
        again._toggle_nav_section("machine")
        second_root.update()
        assert again._nav_section_bodies["machine"].winfo_ismapped()
        prefs = json.loads(theme.prefs_path(str(tmp_path)).read_text(encoding="utf-8"))
        assert prefs["nav_collapsed"] == []
    finally:
        second_root.destroy()


@needs_tk
def test_unknown_saved_group_keys_are_ignored(tmp_path):
    """换了 IA 表/回滚 legacy 后，旧偏好里不存在的组 key 不能把侧栏搞坏。"""
    theme.save_list("nav_collapsed", ["earn", "machine", "no_such_group"], str(tmp_path))
    root = new_root()
    try:
        app = _app(root, tmp_path)
        root.update()
        assert app._collapsed_sections == {"earn", "machine"}
        for key in ("share", "account"):
            assert app._nav_section_bodies[key].winfo_ismapped(), key
    finally:
        root.destroy()


# ───────────────────────────────────────────────────── 3) 13 个入口仍可达
@needs_tk
def test_every_view_is_reachable_even_when_its_group_is_collapsed(tmp_path):
    root = new_root()
    try:
        app = _app(root, tmp_path)
        root.update()
        for key in ("share", "earn", "machine", "account"):
            app._set_nav_collapsed(key, True)
        root.update()
        for key in VIEW_KEYS:
            assert key in app._nav_buttons, key          # 折叠不等于删掉
            app.show_view(key)
            root.update_idletasks()
            assert app._controller.view == key
            section = ia.section_for(key)
            if section is None:
                # 置顶独立项不折叠：总览按钮永远可见
                assert app._nav_buttons[key].winfo_ismapped(), key
            else:
                # 去折叠组里的页 → 该组自动展开（选中项不许藏在收起的组里）
                assert app._nav_section_bodies[section.key].winfo_ismapped(), key
    finally:
        root.destroy()


@needs_tk
def test_nav_items_keep_the_i18n_titles(tmp_path):
    """13 个入口不许改名：侧栏标题就是 ``ia.PAGES`` 里的注册名。"""
    root = new_root()
    try:
        app = _app(root, tmp_path)
        root.update()
        for key in VIEW_KEYS:
            assert app._nav_buttons[key].text == ia.page(key).title, key
    finally:
        root.destroy()

@needs_tk
def test_sidebar_is_252px_and_uses_v5_nav_tokens(tmp_path):
    """V5 壳层规格：252px 侧栏、条目高 32 / 圆角 10、分类框圆角 14、浅紫侧栏底。"""
    root = new_root()
    try:
        root.geometry("1440x900")
        app = _app(root, tmp_path)
        root.update()
        kit = app._kit
        # 252 是 96dpi 设计值；物理像素随 ``_scale`` 缩放（本机 Xvfb ~1.04 → 262）
        assert app.SIDEBAR_W == 252
        assert int(app._side.winfo_width()) == app._px(app.SIDEBAR_W)
        assert kit.NAV_ITEM_HEIGHT == 32
        assert kit.NAV_RADIUS_ITEM == 10 and kit.NAV_RADIUS_GROUP == 14
        assert kit.NAV_TYPE["brand"] == 13.0 and kit.NAV_TYPE["title"] == 17.0
        assert kit.nav_color("side") == "#EFE9F8"
        assert int(app._nav_buttons["overview"].winfo_height()) == app._px(32)
        assert int(app._nav_buttons["token_plan"].winfo_height()) == app._px(32)
    finally:
        root.destroy()
