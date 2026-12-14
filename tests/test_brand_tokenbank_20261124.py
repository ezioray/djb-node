# SPDX-License-Identifier: Apache-2.0
"""品牌统一（D16 → owner 2026-12-14 更严口径）：客户端用户可见品牌位全部 ``TokenBank``。

两条边界互相牵制，缺一条就会跑偏：

* **品牌位**（窗口标题 / 托盘 / 对话框标题 / macOS 关于菜单 / 通知 app_name /
  界面文案 / 诊断包说明 / CLI 帮助）→ ``TokenBank``，**不再出现旧中文品牌名**；
* **标识**（目录名 ``DJB``、``DJB_*`` 环境变量、``djb-node`` 服务名、``DJB-*`` 协议头、
  Tk 字体族名 ``DJB.Body``、包名 ``djb_node``、日志文件名）→ **一个都不许动**，动了就是兼容性事故。

2026-12-14 交接票收紧：服务 ``display_name`` / 安装计划标题也归品牌位，旧口径的
``BRAND_PENDING`` 清单已清空（扫描覆盖整个 ``djb_node`` 包，含注释与 docstring）。
"""
from __future__ import annotations

import inspect
import pathlib

from djb_node import diagnose, facts
from djb_node.desktop import app as desktop_app
from djb_node.desktop import platform_ui, ui_kit, views
from djb_node.platform import paths as platform_paths
from djb_node.platform import service as platform_service
from djb_node.platform import service_plan as service_plan_module
from djb_node import protocol
from djb_node.tray import app as tray_app

PACKAGE = pathlib.Path(desktop_app.__file__).resolve().parents[1]

#: 禁止出现的旧中文品牌名（拆开拼，免得测试文件自己成为扫描命中）
FORBIDDEN = "联" + "脑"

#: 旧口径允许残留的文件清单：已清空（2026-12-14）
BRAND_PENDING: set[str] = set()


def _brand_hits() -> list[tuple[str, int, str]]:
    """扫出 ``djb_node`` 包里旧中文品牌名的命中行（注释/docstring 也算）。"""
    hits: list[tuple[str, int, str]] = []
    for path in sorted(PACKAGE.rglob("*.py")):
        if path.name in BRAND_PENDING:
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if FORBIDDEN in line:
                hits.append((str(path.relative_to(PACKAGE)), number, line.strip()[:90]))
    return hits


def test_no_old_chinese_brand_left_in_code():
    """``djb_node`` 包内（含注释/docstring）不许再出现旧中文品牌名。"""
    assert _brand_hits() == []


def test_repo_brand_scan_files_are_clean():
    """交接票 DoD 的扫描面：djb_node / tests / pyproject / README / ci / profiles / deploy / tools。"""
    root = PACKAGE.parent
    targets = [PACKAGE, root / "tests", root / "pyproject.toml", root / "README-CLIENT.md",
               root / "ci", root / "profiles", root / "deploy", root / "tools"]
    bad: list[str] = []
    for target in targets:
        paths = [target] if target.is_file() else sorted(target.rglob("*"))
        for path in paths:
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            if FORBIDDEN in text:
                bad.append(str(path.relative_to(root)))
    assert bad == []


def test_identifiers_are_untouched():
    """标识类一个不许动：目录名 / 环境变量 / 服务单元名 / 协议头 / 字体族名 / 日志文件名。"""
    assert platform_paths.APP_DIRNAME == "DJB"                    # %APPDATA%\DJB
    assert platform_paths.DJB_HOME_ENV == "DJB_HOME"
    assert facts.LOCAL_TOKEN_ENV == "DJB_LOCAL_TOKEN"
    assert facts.DAEMON_SINGLE_INSTANCE_ENV == "DJB_DAEMON_SINGLE_INSTANCE"
    assert facts.UPDATE_TEST_ENV == "DJB_ENV"
    assert facts.LOG_FILE == "djb.log"          # 日志文件名/前缀是标识，不是品牌
    assert protocol.PROTOCOL_HEADER == "DJB-Protocol-Version"
    assert protocol.IDEMPOTENCY_HEADER == "X-DJB-Idempotency-Key"
    assert ui_kit.Fonts.NAMES["body"].startswith("DJB.")
    spec = platform_service.default_spec() if hasattr(platform_service, "default_spec") else None
    if spec is not None:                                          # pragma: no cover - 平台相关
        assert platform_service.systemd_unit_name(spec).startswith("djb-node")


def test_window_and_tray_titles_use_tokenbank():
    assert tray_app.DEFAULT_TITLE == "TokenBank"
    signature = inspect.signature(desktop_app.DesktopApp.__init__)
    assert signature.parameters["title"].default == "TokenBank · 桌面控制台"


def test_about_menu_and_notification_app_name_use_tokenbank():
    """macOS「关于 …」菜单与通知 app_name 的默认值走同一处（``platform_ui``）。"""
    source = pathlib.Path(platform_ui.__file__).read_text(encoding="utf-8")
    assert 'actions.get("app_name") or "TokenBank"' in source
    assert "关于 " + "DJB" not in source


def test_service_display_name_is_branded_but_service_name_is_not():
    """显示名是品牌位（services.msc / systemd Description），服务名是标识。"""
    spec = platform_service.ServiceSpec(name="djb-node", argv=("/usr/bin/python3", "-m"))
    assert spec.display_name == "TokenBank 节点客户端"
    assert spec.description.startswith("TokenBank 共享节点客户端")
    assert spec.name == "djb-node"                                # 服务 key 不动
    unit = platform_service.render_systemd_unit(spec)
    assert "Description=TokenBank 共享节点客户端" in unit
    assert "djb-node" in platform_service.systemd_unit_name(spec)
    # 纯文本安装计划标题也是用户可见品牌位（release-manager 会原样贴进交接单）
    plan = service_plan_module.ServicePlan(
        platform="linux", install_cmds=("true",), uninstall_cmds=("true",),
        verify_cmds=("true",))
    assert plan.render_text().splitlines()[0].startswith("TokenBank · ")


def test_views_copy_and_diagnose_bundle_use_tokenbank():
    assert "TokenBank 下行" in pathlib.Path(views.__file__).read_text(encoding="utf-8")
    assert diagnose.BUNDLE_README.splitlines()[0].startswith("TokenBank · 诊断包")


def test_onboarding_and_upstream_copy_use_tokenbank():
    for module in ("onboarding.py", "upstream.py"):
        source = (PACKAGE / module).read_text(encoding="utf-8")
        assert "TokenBank" in source, module
        assert FORBIDDEN not in source, module
