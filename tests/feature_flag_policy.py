# SPDX-License-Identifier: Apache-2.0
"""默认开启的开关必须**逐条批准并留痕**（task-13）。

硬约束是「特性开关默认关闭」。例外只能逐条登记在这里，并写明批准依据（文件/小节），
否则一律按默认关闭校验 —— 想悄悄把某个开关改成默认开，会在
`tests/test_feature_flags.py` / `tests/test_cli_s2.py` / `tests/test_token_compare.py` 三处同时红。

登记进来的开关仍必须是**真开关**：`owner` / `expire_at` / `rollback_rule` 三字段一个都不能少
（少任何一个就回滚不回去，那不叫开关）。
"""
from __future__ import annotations

__all__ = ["DEFAULT_ON_APPROVED"]

DEFAULT_ON_APPROVED: dict[str, str] = {
    "client.ipc.windows.enabled":
        "决策人 2026-11-05 拍板：Windows 本地控制口首发开启。"
        "留痕 ops/release/LAUNCH-ENV-CONSTRAINTS-2026-11-05.md §7（task-13）",
    "client.channel.enabled":
        "ROUND2-20261108 00-PLAN §2.1 P4（客户端出站通道默认开）：默认关闭时云端派单必然"
        " 150 s 超时 → 503 50901，而客户端 status 仍显示「接单=是」，两侧都不说人话。"
        "留痕 reports/E2E-20261107-FULL/TICKETS.md E2E-04 + RELEASE-PREP/PATCHES.md P4；"
        "显式 flags --disable 优先于服务端协商 ⇒ 仍是真开关",
    "client.binding.device_flow.enabled":
        "CHG-20261118-BIND-DEVICE-ENABLE（设备码自动绑定）：2026-11-18 三端（契约/云端/网页）"
        "设备授权流全部上线，客户端自 0.3.12 起默认开启；0.3.13 随"
        " REL-2026-11-19-BIND-PAYOUT-0.3.13 发布。三字段：owner=lead /"
        " expire_at=2027-03-31 / rollback_rule=djb flags --disable 或置 false ⇒ 只显示「粘贴"
        "绑定码」老入口，云端 N1–N4 端点保留但不再被调用（仍是真开关）。"
        "注：本行是 2026-11-19 补登记——该开关默认开启已两个版本，登记表此前漏记，"
        "tests/test_cli_s2.py 因此一直红。",
    "client.probe.periodic.enabled":
        "ROUND3-20261109 DECISIONS.md §D-R3-01（Lead 签发）：默认关闭 ⇒ 探针 15 min 过期即掉容量，"
        "供方只能人工 djb upstream probe 续命（Windows 0.2.4 真机 status 原文见"
        " reports/ROUND3-20261109/client/win-probe.json）。三字段：owner=client-seat /"
        " expire_at=2027-06-30T00:00:00+08:00（2026-11-09 复核续期，原 2026-12-15） / rollback_rule=djb flags --disable 或"
        " DJB_FLAG_CLIENT_PROBE_PERIODIC_ENABLED=false 或 revert ⇒ 仍是真开关",
    "client.startup_skeleton":
        "CHG-20261219-02 §17.1（owner 2026-12-19 01:52「按照推荐」；DEC-20261219-0152）："
        "0.7.8 起默认开（原 False，到期 2026-12-31）→ 到期续 2027-03-31。三字段：owner=ezio /"
        " expire_at=2027-03-31 / rollback_rule=置 false 即回首屏不画骨架（0.5.10 行为，仍是真开关）",
    "client.snapshot_cache":
        "CHG-20261219-02 §17.1（同上）：0.7.8 起默认开（原 False，到期 2026-12-31）→"
        " 到期续 2027-03-31。三字段：owner=ezio / expire_at=2027-03-31 / rollback_rule=置 false"
        " 即回启动不读不写快照缓存（仍是真开关）",
    "client.pricing_sync.enabled":
        "CHG-20261219-02 §17.1 / 图 01·05（owner 2026-12-19 01:52「按照推荐」）：0.7.8 起默认开"
        " → 云端建议价显示才有数据（#5）。三字段：owner=client-seat / expire_at=2027-06-30 /"
        " rollback_rule=关闭后停拉取、保留本机已缓存建议价（不清 kv）（仍是真开关）",
    "client.tray.control.enabled":
        "CHG-20261219-02 §17.1 / 图 10（owner 2026-12-19 01:52「按照推荐」）：0.7.8 起默认开"
        " → 「暂停接单」主路径直接可点（#10）。三字段：owner=client-seat / expire_at=2027-06-30 /"
        " rollback_rule=关闭后托盘暂停/恢复退回命令指南（仍是真开关）",
    "client.tokenplan_ui_v2":
        "REL-20261218-RM-088（0.7.6 Token Plan 五步向导 UI 更新）：owner ezio 2026-12-18 "
        "01:09/01:19 更正定稿 + 01:33 开窗授权（reports/OPEN-WINDOW-REPAIR-20261217/"
        "OWNER-DECISIONS-20261217.md §DEC-20261218-0133-OWNER-WINDOW-RM088）；"
        "0.7.6 起默认走五步向导（第 2 步 ① 测试联通 → ② 保存链接）。三字段：owner=lead /"
        " expire_at=2027-03-31 / rollback_rule=置 false 或 djb flags --disable "
        "client.tokenplan_ui_v2 重启客户端 ⇒ 回旧 Token Plan 单页，零数据迁移（仍是真开关）",
}
