# -*- coding: utf-8 -*-
"""冻结包里只读 CLI 的命令行选择（2026-11-24）。

为什么盯这个：onefile 里 `sys.executable` 是桌面端自己，`-m djb_node` 会让它
再解包一次（首屏前两次 ⇒ 十几秒）。有兄弟 `djb-node.exe` 时必须用它；
没有时必须**逐字**回到旧命令，别为了提速把源码运行搞坏。

2026-12-17（CHG-20261217-07）：桌面动作通道 `app._make_cli_runner` 也改为共用
同一口径——0.7.5 冻结包 windowed 入口执行 `djb-desktop.exe -m djb_node ...`
exit 0 但 stdout 为空，导致「保存共享模型/保存接入」必失败。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

from djb_node.desktop.datasource import LocalDataSource


def _ds() -> LocalDataSource:
    # 只测命令行拼装，不碰任何实例状态
    return object.__new__(LocalDataSource)


def test_frozen_uses_sibling_cli(tmp_path, monkeypatch):
    exe = tmp_path / ("djb-desktop.exe" if os.name == "nt" else "djb-desktop")
    exe.write_bytes(b"")
    sibling = tmp_path / ("djb-node.exe" if os.name == "nt" else "djb-node")
    sibling.write_bytes(b"")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    cmd = _ds()._cli_command(["status", "--json"])
    assert cmd[0] == str(sibling)
    assert cmd[1:] == ["status", "--json"]


def test_frozen_without_sibling_falls_back(tmp_path, monkeypatch):
    exe = tmp_path / ("djb-desktop.exe" if os.name == "nt" else "djb-desktop")
    exe.write_bytes(b"")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    assert _ds()._cli_command(["status"]) == [sys.executable, "-m", "djb_node", "status"]


def test_source_checkout_unchanged(tmp_path, monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert _ds()._cli_command(["model-sync", "status"]) == [
        sys.executable, "-m", "djb_node", "model-sync", "status"]


# ───────────────────────────────── 桌面动作通道 app._make_cli_runner（CHG-20261217-07）
class _Done:
    """subprocess.run 的最小替身（不真的起进程）。"""

    def __init__(self, returncode: int = 0, stdout: str = "{}", stderr: str = "") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _desktop_exe(tmp_path, *, sibling: bool = True):
    exe = tmp_path / ("djb-desktop.exe" if os.name == "nt" else "djb-desktop")
    exe.write_bytes(b"")
    sib = tmp_path / ("djb-node.exe" if os.name == "nt" else "djb-node")
    if sibling:
        sib.write_bytes(b"")
    return exe, sib


def test_frozen_cli_runner_uses_sibling_without_minus_m(tmp_path, monkeypatch):
    """冻结 + 同目录有兄弟 CLI：跑兄弟文件，参数是原始 argv + --json 规则。"""
    from djb_node.desktop import app as desktop_app

    exe, sibling = _desktop_exe(tmp_path)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    calls = []

    def fake_run(command, **kwargs):
        calls.append((list(command), dict(kwargs)))
        return _Done(0, '{"upstreams": [{"id": "up-1"}]}')

    monkeypatch.setattr(subprocess, "run", fake_run)
    runner = desktop_app._make_cli_runner(str(tmp_path))

    payload = runner(["upstream", "list"])

    assert payload == {"upstreams": [{"id": "up-1"}]}
    command, kwargs = calls[0]
    assert command == [str(sibling), "upstream", "list", "--json"]
    assert "-m" not in command and "djb_node" not in command
    assert kwargs.get("env", {}).get("DJB_HOME") == str(tmp_path)

    # 已有 --json 不重复追加
    runner(["status", "--json"])
    assert calls[1][0] == [str(sibling), "status", "--json"]


def test_frozen_cli_runner_without_sibling_falls_back_to_module(tmp_path, monkeypatch):
    from djb_node.desktop import app as desktop_app

    exe, _ = _desktop_exe(tmp_path, sibling=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    seen = {}

    def fake_run(command, **kwargs):
        seen["command"] = list(command)
        seen["env"] = kwargs.get("env") or {}
        return _Done(0, '{"state": "stopped"}')

    monkeypatch.setattr(subprocess, "run", fake_run)
    payload = desktop_app._make_cli_runner(str(tmp_path))(["status"])

    assert payload == {"state": "stopped"}
    assert seen["command"] == [sys.executable, "-m", "djb_node", "status", "--json"]
    assert seen["env"].get("DJB_HOME") == str(tmp_path)


def test_source_checkout_cli_runner_unchanged(tmp_path, monkeypatch):
    """源码模式与旧行为逐字一致：就算同目录有兄弟文件也不许用。"""
    from djb_node.desktop import app as desktop_app

    monkeypatch.delattr(sys, "frozen", raising=False)
    fake_python = tmp_path / ("python.exe" if os.name == "nt" else "python3")
    fake_python.write_bytes(b"")
    (tmp_path / ("djb-node.exe" if os.name == "nt" else "djb-node")).write_bytes(b"")
    monkeypatch.setattr(sys, "executable", str(fake_python))
    seen = []

    def fake_run(command, **kwargs):
        seen.append((list(command), dict(kwargs)))
        return _Done(0, '{"state": "online"}')

    monkeypatch.setattr(subprocess, "run", fake_run)
    payload = desktop_app._make_cli_runner(str(tmp_path))(["status"])

    assert payload == {"state": "online"}
    assert seen[0][0] == [sys.executable, "-m", "djb_node", "status", "--json"]
    assert seen[0][1].get("env", {}).get("DJB_HOME") == str(tmp_path)


def test_frozen_cli_runner_selects_windows_exe_sibling(tmp_path, monkeypatch):
    """Windows 名字分支（os.name=='nt'）：兄弟文件名是 djb-node.exe。"""
    from djb_node.desktop import app as desktop_app

    exe = tmp_path / "djb-desktop.exe"
    sibling = tmp_path / "djb-node.exe"
    exe.write_bytes(b"")
    sibling.write_bytes(b"")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    monkeypatch.setattr(os, "name", "nt")
    seen = []

    def fake_run(command, **kwargs):
        seen.append(list(command))
        return _Done(0, "{}")

    monkeypatch.setattr(subprocess, "run", fake_run)
    desktop_app._make_cli_runner(str(tmp_path))(["status"])

    assert seen[0] == [str(sibling), "status", "--json"]


def test_frozen_runner_unblocks_upstream_list_and_save(tmp_path, monkeypatch):
    """动作级回归：0.7.5 冻结包「读取模型清单/保存接入」不能报「本机命令通道不可用」。"""
    from djb_node.desktop import app as desktop_app
    from djb_node.desktop.controller import DesktopController
    from djb_node.desktop.datasource import FakeDataSource

    exe, sibling = _desktop_exe(tmp_path)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    calls = []

    def fake_run(command, **kwargs):
        cmd = list(command)
        calls.append((cmd, dict(kwargs)))
        if cmd[1:3] == ["upstream", "list"]:
            return _Done(0, json.dumps({"upstreams": [
                {"id": "up-1", "base_url": "https://old.example.com/v1"}]}))
        if cmd[1:3] == ["upstream", "add"]:
            return _Done(0, json.dumps({
                "upstream": {"id": "up-2"},
                "declare": {"declared": False, "reason": "offline"}}))
        return _Done(1, "", "unexpected command: " + " ".join(cmd[1:]))

    monkeypatch.setattr(subprocess, "run", fake_run)
    controller = DesktopController(source=FakeDataSource({}),
                                   cli=desktop_app._make_cli_runner(str(tmp_path)))

    assert controller._upstream_endpoints() == {"https://old.example.com/v1": "up-1"}

    saved, forget = controller._save_discovered_upstream(
        "https://api.example.com/v1/", "openai-chat", "sk-test-secret", ["m-1", "m-2"])

    assert "不可用" not in saved
    assert "已添加上游 up-2" in saved
    assert forget == ["upstream_secret"]
    # 显式 list 一次；保存时 _save_discovered_upstream 再 list（查重）一次 + add 一次
    assert [cmd[1:3] for cmd, _ in calls] == [
        ["upstream", "list"], ["upstream", "list"], ["upstream", "add"]]
    for cmd, kwargs in calls:
        assert cmd[0] == str(sibling)
        assert "-m" not in cmd
        assert kwargs.get("env", {}).get("DJB_HOME") == str(tmp_path)
    add_cmd, add_kwargs = calls[-1]
    assert add_cmd[1:3] == ["upstream", "add"]
    assert "--base-url" in add_cmd and "https://api.example.com/v1" in add_cmd
    assert "--models" in add_cmd and "m-1,m-2" in add_cmd
    assert "--json" in add_cmd
    assert "sk-test-secret" not in " ".join(add_cmd)
    assert add_kwargs.get("input") == "sk-test-secret\n"
