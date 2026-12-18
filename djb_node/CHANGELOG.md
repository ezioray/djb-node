# TokenBank · 客户端变更日志（djb-node）

> 产品版本记录在这里（`__version__` / `pyproject.toml [project].version` / Helm `appVersion` 三处同源，
> 测试 `tests/test_machine_room.py` 会断言它们一致）。
> **协议**契约变更另见仓库根 `CHANGELOG-协议.md`（口径是 `spec/openapi.yaml` 的 `info.version`），两者不混。
> `VERSION.txt` 是**构建期生成**的（built_at / commit / platform），由 `ops/release/build/*` 写入包内，
> 仓库里不手写 —— 手写一份静态文件会被误读成构建时间。

## 0.7.8 · 2026-12-19

**客户端 UX 第二轮（CHG-20261219-02 §17 v2 / §18 v3 · E3 + E4）**。无协议契约变更（根
`spec/openapi.yaml` 1.23.0 不变）；接口只加不改、无新依赖、无新页面路由。

- **#1 启动/入口**：`client.startup_skeleton`、`client.snapshot_cache` 默认 **True**（expire
  2027-03-31）；`client.pricing_sync.enabled`、`client.tray.control.enabled` 默认 True
  （expire 2027-06-30）——三字段（owner / expire_at / rollback_rule）全保留。打包改单
  exe：`TokenBank.exe` + `_internal\`（onedir；无参数=GUI、`--cli …`=CLI、
  `-m djb_node …` / `-m djb_node.daemon` 兼容分发）；`ci/pkgbuild.py` windows-assets 的
  `start-windows.bat` 与 `tools/win_smoke.py`（新增 `--mode cli`）同步。
- **#4 Token Plan 向导 v2**：顶部步骤 tab（①…⑤）、每屏一行标题、「密钥」行内 4 态测试
  联通性、第 4 步模型清单一屏（每行 [设置三价] 弹窗，不再整表明细）。
- **#5 贡献显示页（第 6 屏）**：7 态状态机（上报中/正在共享/已暂停/已停止/已到期/门控中/
  离线，每态一句人话 + 一个下一步）；4 卡（共享状态 / 今日 Tokens / 今日收益 / 共享模型）
  + 实时调用清单（本机 receipts 近 20 条倒序，3 秒本地 tick）；暂停/恢复复用 `_control`，
  持续共享复用 `_set_auto_report`，停止 = 关自动续期 + 暂停接单（诚实文案：已上报报价到期
  由云端自动撤下，契约无立即撤回接口）；确认弹窗只有一个；费率写
  `facts.service_fee_percent`（15%）。
- **#6 Token Plan 向导**同 #4 改动面（第 3 步模型清单一屏、不再整表）。
- **#8 探针**：点「立即探测」后按钮 200 ms 内变「◌ 探测中… N / M」+ 进度条 + 行内「探测
  中…」；`http_503/502/504` 归一为「上游 503（对方服务暂时不可用，稍后重试）」；重试入口
  是同一颗「立即探测（全部上游）」（设计 08 的逐行「重试」按钮本版未做）。
- **#9 收据**：五个本机筛选（时间 / 状态 / 本机校验 / 模型 / 搜索）+ 60 秒缓存（TTL 内
  不重复打云端 `list_receipts`）+「刷新」强制重拉 + 缓存时间标注。
- **#10 接单**：「点即切」三档卡（点击即切换，不再先选后点）；顶部状态行；开关被关/过期
  时给说明块 + 去网页端而不是灰按钮。
- **#13 Agent 接入**：A2 提示词回流（38 行提示词卡 + 一键复制 + 三条边界 + 五字段说明）。
- **E4 / D-2**：`_ensure_cloud()` 在 `client_key` 变更后重建云端客户端（`auth --recover`
  不再 401 到重启）。
- **#2/#3 绑定码统一 v2**：一律叫「绑定码」（8 位 `XXXX-XXXX` 显示）+ 剩余时间 / 退避 /
  成功前不失效。
- **测试**：新增 `tests/test_client_078_{tokenplan_steps,contrib,d2,agent_a2,bind_unified,`
  `probe_loading,receipts_filter,yield_cards}_20261219.py`（8 个）；
  `test_desktop_click_smoke.py` 动作键 78 / Action 72；`test_client_074_20261215.py` 版本
  断言 → 0.7.8。

## 0.7.7 · 2026-12-18

**正常用户绑定闭环修复（CHG-20261218-02 / RM-090 D1·D4）**。无协议契约变更（根
`spec/openapi.yaml` 1.23.0 不变）。

- **D1a**：`recover_binding()` 成功后 `request_refresh(("account", "status"))`——
  以前只刷 account，快照 `status.reason=credential_invalid` 残留 → 再点「手输绑定码」/
  「在浏览器确认绑定」又被 `_binding_key_invalid()` 打回 `auth --recover`（真机 5 连）。
- **D1b**：daemon `_sync_reloaded_credentials()` 在 `client_key` 变更后清零
  `_consecutive_failures` / `_forbidden_failures`，`_next_heartbeat_at = now`——以前密钥
  换了也要等退避到点才重新心跳（真机 14 分钟）。
- **D4**：`LocalDataSource.cloud` 属性（`_ensure_cloud()` 惰性装配）——桌面端
  `_device_client()` 以前 `getattr(source, "cloud", None)` 永远 None →
  「绑定服务未开通（当前数据源没有云端客户端）」。
- **测试**：新增 `tests/test_client_077_20261218.py`（3 条）。

## 0.7.6 · 2026-12-18

**Token Plan 五步向导 UI 更新 + 本对话热修（REL-20261218-RM-088）**。无协议契约变更
（根 `spec/openapi.yaml` 1.23.0 不变）。仅客户端 UI/交互 + 缺陷修复 + 一个回滚开关默认值。

- **五步向导（owner 2026-12-18 01:09/01:19 更正定稿）**：① 绑定电脑 → ② 连接模型服务
  （只保留 协议 / 请求地址 / 共享 Key，**无价格输入**；主按钮「① 测试联通」→ 次按钮
  「② 保存链接」，未测通时置灰并给 reason「先测试联通」）→ ③ 展示全部模型 →
  ④ 逐模型设置价格 → ⑤ 开始共享；步骤名/导航/推荐步/`step_fields`/`step_actions` 同步。
- **`client.tokenplan_ui_v2` 默认 False → True**（0.7.6 默认走五步向导；登记
  `tests/feature_flag_policy.py` `DEFAULT_ON_APPROVED`；回滚 = 置 false 重启客户端 →
  旧 Token Plan 单页，零数据迁移）。`client.price_vector` 维持 False（计费口径切换未获
  owner 明确批准）。
- **R3-F1**：`_host_of` 对无 scheme 裸串（如把 Key 误填进「请求地址」）不再按 hostname
  回显，固定占位「（地址格式无法识别）」。
- **R4-F1**：联通测试 worker 在 `run_connectivity` 之外抛错时 `_apply_connectivity(error)`
  落 fail 结论（不再粘在「进行中」）。
- **绑定链路**：`account.bind_device` 先判 `_binding_key_invalid()` → `recover_binding()`；
  设备码成功（approved + bound_node_id）后解除手动步骤锁回推荐步。
- **测试**：新增 `tests/test_client_076_20261218.py`；`test_feature_flags` 补 TOKENPLAN
  两条开关的到期覆盖；`test_tokenplan_ui_v2_20261211` 对齐新默认值与第 3 步主按钮。

## 0.7.5 · 2026-12-17

**真人测试四项修复（CHG-20261217-04 / CHG-20261217-05：D1/D2）**。无协议契约变更
（根 `spec/openapi.yaml` 1.23.0 为服务端 additive 字段；本机兼容旧云端）。仅源码/测试，
构建、签名、发布与下载面回填仍需独立复核 + owner 新窗口 + release-manager。

- **本机身份 / 2FA**：云端 profile 401/不可用时账户页回退本机 `security.node_id` 与失败原因；
  `credential_invalid` 按真实 `status.reason` 判定（兼容旧 `reason_code`），直接说明节点密钥
  失效并给重新绑定路径；2FA 改为可选，未开启不出现「开启 2FA」入口，已开启仅非 primary 管理链接。
- **短码点击绑定**：解析云端 additive `verification_uri_complete`；旧云端只回 `verify_url` 时
  本机补 `?user_code=`；自动打开带码链接并保留手输兜底。
- **Token Plan 第 3 步**：`run_discover` 成功后覆盖旧 `connectivity=fail`（D2）；失败保留目标域名/
  底层原因并写持久状态；读取失败/保存动作与操作指引/按钮分层。
- **兼容边界**：旧客户端 0.7.4 忽略新增字段仍可用；新客户端对旧云端缺 `verification_uri_complete`
  走本机兜底；生产 `POST /api/v1/node/register` 500 需 owner 另票注入 `DJB_NODE_MASTER_KEY`
  （不是本版本代码可修）；#3 仍待 owner 提供第 3 步 URL 复现。

## 0.7.4 · 2026-12-15

**R2 保留 + Token Plan 向导自动步骤 + 收据本机验签 / `no_local` 修复 + 费率快照提示**
（W3 · `CR-20261215-TONIGHT-DEV`）。无协议契约变更；只做离线开发/测试，未构建、未签名、未发布。

- **Token Plan 向导**：移除 `step_explicit` 永久锁与 `step_all` 锁；按业务状态推荐下一步
  （未绑定/无上游/无模型/未设价/完成），发现上游、保存报价、绑定、联通成功、上报成功等
  业务成功后自动回到推荐步；保留 1 个主按钮与确认护栏。
- **收据密钥统一**：`daemon._register` 保存云端下发的 `signing_secret`（仅本机 0600，
  不进日志/描述）；`secure.provider_signing_key()` 用该密钥的 UTF-8 字节（与云端
  `derive_secret(node_id)` 同口径）；旧云端未下发时保留旧随机 key 并记警告事件。
- **本机验签与 `no_local`**：`ReceiptStatus` 可选字段（`canonical_fields` 与 W4 顶层
  `sig_provider`/`price_micro`/`tokens`/`model`/`request_id`）接入核对；本机用节点密钥
  复算 HMAC-SHA256 六字段，兼容缺失字段的旧接口并如实提示；平台/需方签名不宣称本机可独立验证。
  `accepted` 后保留本地密文副本（`receipts.acked=1` 增量列，旧 0.7.3 可忽略；迁移只加列、
  历史行不变），待发计数/退避/stale 仍只算未 ack。
- **费率提示**：设价弹窗/CLI 优先读服务端报价快照 `fee_mode`/`fee_bps`（QuoteAck 落本机 kv），
  读不到才回退默认 15%（`facts.SERVICE_FEE_BPS`），文案保留「以成交时服务端快照为准」。
- **基线修复**：Tk 9 滚轮事件、字体族别名回退、桌面 `_placeholder_active` 惰性初始化。

## 0.7.3 · 2026-12-14

**TokenBank 品牌统一 + V5 导航壳层 + V5 总览（CR-20261214-CLIENT-073）**。无协议契约变更
（根 `spec/openapi.yaml` 仍 1.22.0，仓内副本同 sha）；本版本只完成源码/测试/证据，
**未构建、未签名、未发布**，发布需另开 `REL-*` 并取得 owner 窗口。

- **C1 品牌**：客户端 16/24/32/48/256 与 `.ico` 全部换成网页端定版 TokenBank TB 标；
  头部字标 `TokenBank · 节点工作台`，窗口标题/托盘/服务名/CLI/引导/诊断包/README 去旧中文品牌名；
  `DJB_*` 环境变量、`djb-node` 服务名、协议头、日志前缀、字体族名保持兼容不动。
- **C2 V5 导航壳层**：侧栏 252px、置顶总览 + 4 组（SHARE / EARN / MACHINE / ACCOUNT）、
  框式分组（14/10px 圆角、32px 条目、13/700 品牌 + 17/700 标题）；保留折叠持久化、
  Ctrl+1..9 / Ctrl+Shift+1..4 快捷键、窄窗组合框、侧栏滚动与演示徽标；`DJB_UI_IA=legacy` 仍可回退。
- **C3 V5 总览**：`SHARE / TOKEN PLAN` 主卡 + 今日共享 / 今日收益 / 在途任务 / 上游模型四指标 +
  双 CTA（未绑定唯一主按钮「绑定 Token Plan」→ 账户与安全）；三卡（共享状态 / 今日收益 /
  最近回执）+ 右栏三卡（共享状态 / 接入进度 / 自动暂停）；数据全部来自既有 `Snapshot`，
  缺数据给「—」，空态不编数；暂停/恢复仍在「暂停接单」页。
- **未做**：P3 Agent 接入 `Segmented`（交接单 §2.1 可选项，owner 未单独加点）。

## 0.7.2 · 2026-12-13

**兜底可用性修复（REL-20261213-RM-073）**。无协议契约变更。

- **日探针单点否决**：每链接每天只抽 1 个代表模型，抽中模型 timeout 时旧判定把整条上游
  置 `rejected`，`quotes` 按 `upstream_gated` 跳过全部模型（2026-12-13 现场 7/7、rows=0）。
  改为：只要还有**本轮未判失败**且 25 h 内 L2 通过的模型，就保留上一轮上游结论；失败模型
  自身 `inference_ok=false`，报价按模型跳过。无近期正面证据（单模型 / 全部 timeout /
  不可达）仍判 `rejected`。新增 `tests/test_probe_daily.py` 两条例回归。
- **`djb quotes publish --allow-empty`**：无可行报价时按成功退出（打印 skipped 原因），
  供 systemd timer 使用；默认行为不变（无 flag 仍 exit 2，保护手工误发）。

## 0.7.1 · 2026-12-13

**导航恢复（CR-20261212-CLIENT-NAV-RESTORE）+ 并入 0.6.9 线全部修复**。无协议契约变更；
仓内 `openapi.yaml` 副本同步到根 spec 1.22.0。

- **侧栏恢复五组**：共享 → 运行 → 收益 → 接入 → 系统。13 个 key 一个不少、不改名。
- **Token Plan 置顶**：`token_plan` 第 1 项（模型与探针、本机设置紧随其后），
  客户第一眼看到「共享了什么、还能共享多少」。
- **GPU 改名「GPU 共享」**：仍是 BETA、仍在系统组第 11 项，副标写明
  「当前仅本机监控，共享能力后续开放」，不把后续能力说成已可用。
- **回滚仍在**：`DJB_UI_IA=legacy` 逐字还原 0.3.4 的 4 组顺序（含旧标题）。
- **继承 0.6.9 修复**：日探针槽位、重新登录假成功、绑定文案、清退恢复自锁、
  启动按钮文案、复制可达、置灰原因、click smoke 44+6 键。
- 新增 `tests/test_client_nav_restore_20261212.py`（4 条：顺序/置顶/文案/设计稿对齐），
  并更新 IA 与 legacy 表的既定断言；`click smoke` 覆盖 55+6=61 个动作键。

## 0.6.9 · 2026-12-13

**日探针槽位（REL066-I3）+ 2026-12-13 审计修复（P1×4 / P2 / P3）**。无协议契约变更。

- REL066-I3：日探针每天一个槽位，同天重复点只跑一次、跨天自动重跑，重启不丢槽位。
- P1-1 重新登录假成功：只有 `ok=True` 才回原页；失败留在原地、横幅还在。
- P1-2 引导绑定文案：绑定卡补「在浏览器确认绑定」+ 失败重试/停止等待，失败也刷新状态。
- P1-3 清退恢复自锁：停机原因写进 `state.last_reason` 并持久化，恢复路径读它。
- P1-4 启动按钮文案：主操作随阶段走，不再「写着开始共享、实际只是换页」。
- P2-1 复制键鼠可达；P2-4 置灰按钮必须带 reason。
- P3 click smoke 覆盖 44+6 键，并加「handler 无入口必须登记」的反向断言。

## 0.5.30 · 2026-11-24

**「上次检查」时间本地化（F51）**。真机 0.5.29 账户页印出 `2026-11-23T21:08:29.859090Z`——
UTC 带 6 位微秒，客户读成「昨天晚上 21:08」，实际是本地次日 05:08。改走 `_local_time()`。
与 F46（最后在线）、F50b（心跳时间）同一类：**凡是云端时间戳，一律本地化后再上屏**。
新增 1 条回归测试。

## 0.5.29 · 2026-11-24

**账户页动作区收拾干净（F47/F48/F49）+ 最大化快捷键（F34）**。无协议契约变更。

- F48：删掉禁用的「启用双因素验证」。同一件事以前有两颗按钮（一颗点不动、一颗能点），
  现在只留一颗「去控制台开启/管理 2FA」，标签随状态变。
- F47：「上次检查 还没检查过」与「上次结果 尚未检查」两行同义并存 → 合成一行
  `上次检查：<时间> · <结果>`。
- F49：「节点绑定」卡只有状态没有去处 → 卡内写清 `→ 下方「② 绑定节点」`（和动作区分组标题一字不差）。
- F34：新增最大化/还原 `_toggle_maximize()`，绑 `Alt+F10`、`Alt+Return`、`F11`、`Ctrl+Shift+M`
  四套键位（Windows 收不到 `Win+Up`，所以给 Tk 能收到的）；连续按两次回到原尺寸；
  状态栏快捷键提示同步加 `F11 最大化`。
- 新增 3 条回归测试（2FA 只有一颗 / 上次检查只有一行 / 绑定卡写出去处）。

## 0.5.28 · 2026-11-24

**接单卡上的心跳时间改成本地时区（F50b）**。真机 0.5.27 截图：客户本地约 12:00，
卡片写「按最近心跳 03:59」——那是 UTC。与 F46 同类，统一走 `_local_time()`。
新增 1 条回归测试（UTC 时间戳必须印成本地 HH:MM）。

## 0.5.27 · 2026-11-24

**接单状态：有证据就用，没证据说不知道（F50 收尾）**。`__version__` / `pyproject.toml` /
Chart `appVersion` 同源到 `0.5.27`；无协议契约变更。

- 0.5.26 把 `accepting` 改成「读不到就 None」之后，真机出现新情况：GUI 子进程里 pidfile 的
  命令行校验常失败（没有控制台），于是永远显示「未确认」——诚实但没用。
- 现在按**证据强度**三档：① pidfile 可校验 → 用快照；② 心跳新鲜（`heartbeat.last_ok_at`
  ≤ 95 s，3 个心跳周期）→ 仍用快照，但把来源标成 `heartbeat`，界面写
  「当前允许接单（按最近心跳 HH:MM）」；③ 都没有 → `None`（未确认）。
- 新增 `accepting_source` / `heartbeat_at` 两个只读字段（status JSON 只加不改）。
- 新增 2 条回归测试（心跳新鲜可用 / 心跳过期必须 None）。

## 0.5.26 · 2026-11-24

**F50 更正 + 根治：`accepting` 不许编（客户端）**。`__version__` / `pyproject.toml` /
Chart `appVersion` 同源到 `0.5.26`；无协议契约变更。

- **更正**：0.5.25 把这张卡写成「云端标记『不接新任务』，但本机仍在接单」是**错判**。
  真机复核（同一台机器、steady state 截图）证明云端没有下过这个结论；日志里今天也没有任何
  `daemon.paused` 事件。真机制在客户端：daemon 刚起、pidfile/控制口还没就绪时，
  `_offline_status` 把 `accepting` 压成 `False`，而 `state` 仍是快照里的 `online`，
  于是同一张卡里「正在接单」与「当前不接新任务」同屏。
- **根治**：`accepting` 读不到就是 `None`（未确认），不再返回 `False`；
  渲染层照实说「接单状态未确认（心跳/控制口还没回话，点右上「刷新」重试）」，
  节点不在线时再补一句当前状态。`暂停接单` 页的「接单」卡也改为「未确认」而不是「禁止」。
- 新增 2 条回归测试（离线回退不许编 False / 概览不许在未确认时说「不接新任务」）。

## 0.5.25 · 2026-11-24

**云端「不接新任务」与本机「正在接单」打架时，界面不许沉默（F50，P1 可见化）**。
`__version__` / `pyproject.toml` / Chart `appVersion` 同源到 `0.5.25`；无协议契约变更。

- 真机：概览标题「正在接单」、副标题「当前不接新任务」，而 `djb status` 是
  `state=online / accepting=true / reason=null`。原因是 `accepting` 有两个来源
  （云端 `yield_state` vs 本机快照），没人对账。
- 现在：云端说不接单、本机却在接单时，副标题直接写
  「云端标记「不接新任务」，但本机仍在接单 —— 两边对不上；点右上「刷新」重试，
  仍不一致请到「诊断」页导出日志」。**根治（两边同源）留待下一窗口**，
  本轮先把不一致变成看得见、可执行的一件事（不许静默、不许只挑一边说）。
- 新增 1 条回归测试。

## 0.5.24 · 2026-11-24

**概览「最近收据」同样把空态说了两遍（F39 同款）**。`__version__` / `pyproject.toml` /
Chart `appVersion` 同源到 `0.5.24`；无协议契约变更。

- 空表时 `note`（「还没有收据」）与空态（「还没有收据（完成后自动生成）」）是同一件事，
  只留后面那句；有行时 note 照旧显示。
- 新增 1 条回归测试。

## 0.5.23 · 2026-11-24

**键盘翻不到折线以下（F33，P1）**。`__version__` / `pyproject.toml` / Chart `appVersion`
同源到 `0.5.23`；无协议契约变更。

- 真机：内容区原来只认滚轮，`Page_Down` / `End` / 方向键什么都没绑 —— 只用键盘的客户
  到不了首屏以下的动作栏，等于按钮不存在。
- 现在：`PageUp` / `PageDown` 翻一屏（留一行上下文），`Ctrl+Home` / `Ctrl+End` 到顶/到底；
  指针在表格/日志框里时让它们自己滚，不抢。`↑↓` / `Home` / `End` 的原义**不动**
  （表格选择要用它们）。
- 状态栏提示补上「PageUp/PageDown 翻页」。

## 0.5.22 · 2026-11-24

**空收据页把「还没有收据」印两遍（F39）**。`__version__` / `pyproject.toml` / Chart
`appVersion` 同源到 `0.5.22`；无协议契约变更。

- `datasource` 在没有行时把 `note` 也写成「还没有收据」，而空表本身已经印了一次
  —— 同一页出现两遍同一句话。现在空表时丢掉这条与空态重复的 note（有行时照旧显示）。
- 新增 1 条回归测试（空收据页这句话只许出现一次）。

## 0.5.21 · 2026-11-24

**真机走查余下页面（收据 / 收益 / 暂停接单 / 账户与安全）暴露的文案与空态问题**。
`__version__` / `pyproject.toml` / Chart `appVersion` 同源到 `0.5.21`；无协议契约变更。

- **F46** 账户与安全「最后在线」直接印 UTC 原串（`2026-11-23T20:38:09.651933Z`）：客户读成
  「昨晚 8 点」，其实是本地凌晨 4:38。现在按本地时区印到分钟，解析不了就原样返回。
- **F40** 收据页副标题「双签名字段 · Merkle 路径 · 本地校验」是内部术语，改成
  「每张收据都有平台签名，本机可以独立核对；对不上就是有问题」。
- **F42** 收益页「余额（可用）」卡原本写「口径见本页副标题」，而副标题并没有定义它；
  改成直接说明「以云端账单为准（本页只显示云端下发的数）」，不编造公式。
- **F43** 表格为空或整块不可用时仍印「选中一行看详情（↑↓ 选择…）」，客户先去点空行；
  现在有行才给键盘提示。
- 新增 2 条回归测试（本地时间格式化 / 副标题不许出现内部术语）。

## 0.5.20 · 2026-11-24

**更正 0.5.19 的 CHANGELOG 措辞**（0.5.19 已发布，内容不改，只更正文字）。
`__version__` / `pyproject.toml` / Chart `appVersion` 同源到 `0.5.20`。

- 0.5.19 条目里「一次启动拉起两个 daemon」不成立：多出来的是 PyInstaller onefile 的
  引导父进程，`daemon.started` 每次启动只有一条。闸门保留为防御性加固。
- 无代码行为变化（`spawn.lock` 逻辑与 0.5.19 相同）。

## 0.5.19 · 2026-11-24

**启动闸门（防御性加固；原报的「一次拉起两个 daemon」经复核为误判）**。
`__version__` / `pyproject.toml` / Chart `appVersion` 同源到 `0.5.19`；无协议契约变更，无新增依赖。

- **更正**：真机上一次启动后进程表里能看到 2–3 个 `djb-node`，但 `logs/djb.log` 的
  `daemon.started` 每次启动**只有一条**——多出来的是 PyInstaller onefile 的引导父进程，
  不是第二个 daemon。原描述「一次拉起两个 daemon」不成立，此处更正。
- 加固：`bootstrap.start_daemon` 的「探测 → 拉起 → 等应答」段仍加跨进程闸门
  `runtime/spawn.lock`（`O_CREAT|O_EXCL`）。抢不到锁返回 `spawning`，桌面端说
  「节点正在启动（已有一个启动请求，稍等几秒）」，不再重复 spawn。
- 残锁（进程崩了没删）超过 20 秒直接抢过来 —— fail-open，绝不因为一把锁让节点起不来。
- 新增 2 条回归测试（并发只放一个 / 残锁可抢）。

## 0.5.18 · 2026-11-24

**概览「节点状态」卡自相矛盾（F37）**。`__version__` / `pyproject.toml` / Chart `appVersion`
同源到 `0.5.18`；无协议契约变更，无新增依赖。

- 卡片标题「正在接单」、副标题却写「接单状态未知」：yield 段没给 `accepting` 时旧实现直接
  吐「未知」。现在按节点状态推断（online 且未暂停 ⇒ 允许接单），并标注「（按节点状态推断）」，
  数据真缺时才说未知并写明缺的是哪一段。
- 新增 1 条回归测试（标题与副标题不许互斥）。

## 0.5.17 · 2026-11-24

**`djb status` 把「连不上控制口」误报成「daemon 未运行」（F35）**。`__version__` /
`pyproject.toml` / Chart `appVersion` 同源到 `0.5.17`；无协议契约变更，无新增依赖。

- Windows 的控制管道名把「会话号 + 完整性级别」算进哈希，所以在**另一个会话**里执行
  `djb status`（远程 SSH、服务账号、另一个用户的终端）永远连不上——即使 daemon 正在跑、
  每 30 秒心跳正常。旧实现把这种「连不上」写成 `daemon：未运行 / 接单：否`，
  运维据此判节点掉线，是**假阴性**。
- 现在：pid 文件里有可验证的 daemon 就如实说「运行中（本终端控制口不可达）」，
  「接单」「状态」按状态库快照回答（心跳在写它），下一步给出「在本机桌面终端执行」，
  周期复探注明「以 daemon 日志为准」而不是「daemon 未运行，启动后生效」。
- 真机对照：GUI 说 `daemon: 运行中`、SSH 里 `djb status` 说「未运行」——两份输出互相矛盾，
  客户/客服无从判断。修完两边口径一致。
- 新增 2 条回归测试（有 pid 文件 / 无 pid 文件两条路径）。

## 0.5.16 · 2026-11-24

**真机 0.5.15 复测：动作栏仍在折线以下（F32）**。`__version__` / `pyproject.toml` / Chart
`appVersion` 同源到 `0.5.16`；无协议契约变更，无新增依赖。

- 提供 Token Plan 表单每行说明都在 2–4 行，把「第 1 步 · 接入」动作栏压到 1080p 折线以下
  （客户看不到「测试联通性」= 上一轮「点了没反应」的同一根因）。说明压到一行：
  请求地址「到 /v1 为止」/ 密钥「只存本机（0600）；云端只知道已登记」/ 最低价
  「USD/百万 token，最小 0.01；低于此价不成交，平台抽 15%（客户实付 ×1.15）」/
  云端覆盖「云端 > 本机 > 未设价」。
- 联通性一栏的下一步文案去掉与页面副标题重复的一句。

## 0.5.15 · 2026-11-24

**0.5.14 真机复测发现的同类问题（F30/F31）**。`__version__` / `pyproject.toml` / Chart
`appVersion` 同源到 `0.5.15`；无协议契约变更，无新增依赖。

- **F30**：提供 Token Plan 页 7 颗按钮一行，1360px 宽时右侧被裁（「开启中继接入」只露一半）。
  按步骤分三组：「第 1 步 · 接入」/「第 2 步 · 测试与保存」/「第 3 步 · 定价与上报」，每组
  ≤4 颗；客户按顺序点即可。
- **F31**：缺接口提示改成「这项数据平台还没开通 —— 不是你的配置问题」（原来套了两层括号，
  真机显示成「暂不可用（…（…））」）；「本地已应用 暂不可用 · model-sync 状态」里的 CLI
  子命令名改成「本地同步状态」。
- 0.5.14 的「维护（不可逆）」组标题按事实改回「维护」：重载与跳转并非不可逆，
  只有「重新注册这台机器」是。
- 新增 2 条回归测试（分组数量与禁用词）。

## 0.5.14 · 2026-11-24

**真机复查：文案去工程化 + 按钮不再溢出（F25–F29）**。`__version__` / `pyproject.toml` 同源到
`0.5.14`；无协议契约变更，无新增依赖。

- **F27 按钮溢出**：本机设置页 5 颗按钮挤一行，最右一颗被卡片裁掉（真机只看到「绑定与…」）。
  改成两组（「接入配置」/「维护（不可逆）」），每行 ≤3 颗。
- **F28 操作焦点**：提供 Token Plan 页副标题改成「下一步：…」（填地址密钥→测联通 / 读清单 /
  选行设价），首屏直接给出该做什么；最低申报价的说明从 5 个概念压到 2 句
  （去掉「云端驳回」「牌价」「服务端快照」等黑话）。
- **F26 内部字段外泄**：任务队列页脚注原写 `inflight` / `recorded` / `settled`，改成
  「进行中 = 正在算；已完成 = 结果已记账」。
- **F29 缺接口文案**：云端没开的接口原样打印方法名（`model_catalog`）并说「未接线」，
  改成「这项数据平台还没开通（不是你的配置问题）」；方法名只进日志。
- **F25 CLI 对齐 GUI**：`djb status` 的 `凭据：已配置 · file-0600` → `仅本机可读（0600）`。
- 顺手修两条过期断言（`账户资料暂不可用` 文案早已改，测试没跟），新增 6 条回归测试。

## 0.5.13 · 2026-11-24

**Windows 让路探针认平台（P0）+ 两处客户可见术语**。`__version__` / `pyproject.toml` 同源到
`0.5.13`；无协议契约变更，无新增依赖。

- `limits.LoadProbe` 在 `nt` 上不再调 `os.getloadavg()`（Windows 没有这个 API，抛
  `AttributeError` 被判「检测器异常」→ INV-04 保守暂停 → 客户端**永久 paused、接单=否**）；
  `nt` 下返回 `not_applicable`（指标不存在 ≠ 探测失败）。
- `limits.RenderProbe` 在 `nt` 上改读系统自带 `tasklist /fo csv /nh`，进程名去 `.exe`、
  去尾号后与 `RENDER_PROCESSES` 比对；其他平台仍读 `/proc`。
- 账户与安全卡：`file-0600` → 「仅本机可读（0600）」；`unchecked` → 「尚未检查」。
- 新增 4 条回归测试（`tests/test_limits.py`）。

## 0.5.12 · 2026-11-24

**R2 生产 E2E 六处卡点**（详见 `changes/REL-20261124-R2-CANDIDATE.md` §12）。

- `envcheck`：Windows/macOS 走各自分支，不再报「未知发行版」并建议装 Linux 发行版。
- 运行时检查：`nt` 上跳过 POSIX 权限位判定（0o777 在 Windows 无意义）。
- 首屏 ERROR 卡带 CTA 与 `next_step`；`start` / `status` 不再自相矛盾。
- 绑定指路文案按新版网页导航改写；「清除本机节点身份（用于重新注册）」替代「解绑这台电脑」。

## 0.5.10 · 2026-11-22

**首启读取包内 config.json（离线，未发布）**。0.5.9 的 Windows 便携包已带生产
`config.json`，但 `init --preset` 按源码默认写 home，`update_source` 落回 mock；
新装用户因此收不到后续更新。

- 冻结包首启（home 下无 `config.json`）时，从 exe 同级 `config.json` 读取
  `gateway_url` / `update_source` / `edition` / `update_channel` 作为默认值。
- 显式命令行参数永远优先；已有 home 配置不被覆盖；源码运行不读包内文件（仍 mock）。
- `init --gateway` 帮助改为“默认取包内 config.json 或构建默认”，不再写已废弃的占位地址。
- 无协议契约变更，无新增依赖；`__version__` / `pyproject.toml` / Helm `appVersion` 同源到 `0.5.10`。

## 0.5.9 · 2026-11-22

**设备码绑定闭环（离线，零生产写入）**（CHG-20261122-BIND-CLAIM）。`__version__` /
`pyproject.toml` 同源升到 `0.5.9`；无协议契约变更，无新增依赖。

- `POST /api/v1/node/binding/device` 建码时带本机 `node_id`（注册后已有）；云端确认时才能把账户
  绑到这台节点。旧云端忽略该字段；旧客户端不传仍走原行为。
- 修 `DeviceFlowRunner` 的 start 请求体：只有拿到 node_id 才发，避免空字段污染旧云端。
- 仍不存 `device_code` 到磁盘、不自动重试；10 分钟过期与 5/15/30 秒退避不变。

## 0.3.6 · 2026-11-13

**接入页精简 + 收款地址提交云端**（owner 2026-11-13 三条客户端指令）。`__version__` /
`pyproject.toml` / Helm `appVersion` 同源升到 `0.3.6`（0.3.5 已发 macOS，Windows 用 0.3.6，
不覆盖已发布制品）；**没有**协议契约变更（`openapi.yaml` 未动），**没有**新增运行时依赖。

> ⚠ **合并说明**：本段（0.3.6）原在 `feat/ux-036-20261113` 上开发，基线 `5eea2fd`；
> 0.3.5 的内容（`7779281` 版本 bump、`8ad418a` 灰度阶梯 `(1,10,50,100)` + wave 0 内部档）
> 已于 `release/0.3.6` 通过 `--no-ff` 合并并入本版次，**不再缺失**
> （原提示见 `reports/UX-20261113/W5-CLIENT-036/REPORT.md` §6）。

### 接入配置页精简（owner：「接入的是贡献节点，不是要接入使用」）
- 页面口径改为**贡献节点**：绑定节点 → 填 USDT 收款地址 → 选价格模式；
  副标题不再提「上游地址」，说明文案改成「不再填 API Key / 上游地址」。
- **UI 移除三个字段**：`API Key`、`OpenAI 请求地址`、`Anthropic 请求地址`
  （`AccessConfig` 的 `api_key` / `openai_base_url` / `anthropic_base_url` 字段与
  `validate()` 规则**全部保留**，老配置文件照常读——**UI 移除、模型保留**）。
- 节点凭证（= 节点密钥，排障要用）保留但**折叠**进「高级（排障用）」区，默认不展开
  （`Field.advanced` / 渲染层 `_render_fields` 的折叠区）。
- 收款地址输入框不再预填掩码（`Field.prefill=False`）：旧行为下客户不动地址直接点「保存并回读」
  会把 `TQn9Xa…7f3d` 这种掩码当地址写回配置（必然校验失败）。
- 节点绑定区保留「复制节点 ID」并新增「粘贴绑定码绑定」（复用既有 `account.bind` 动作，不新造流程）。

### USDT 收款地址提交云端（owner 方案 B：客户端直接提交云端）
- 新增 `POST/GET /api/v1/node/payout-address`（头 `X-Client-Key`，与 cloud 侧契约逐字对齐）：
  `djb_node/desktop/nodecloud.py` 加 `payout_address()` / `submit_payout_address()`；
  `datasource.submit_payout_address()` 是**本层唯一写操作**，只在 worker 线程调用。
- 状态显示（字段 hint + 卡片）：未提交 / 待审核 / 已生效 / 已拒绝 / 已撤销 / 冷却中；
  **读不到就说「暂时读不到云端状态」**，绝不把未知渲染成「已生效」（`desktop/payout.py`）。
- 提交不阻塞 Tk 主线程：复用 W1 的 `RefreshWorker`（线程取数 + `after` 轮询回投），
  成功/失败都有 toast，**没有** `except: pass`。
- 401/403 给可执行文案（「节点还没绑定账户，先在网页端完成绑定」）；409 冷却 / 422 风控 /
  400 格式各自一句话，均带「地址未变更」。
- **只支持 Polygon（ERC20）地址**：提交前本地拦 `T` 开头（TRC20）并提示
  「TRC20 暂不支持，请填 Polygon（ERC20）地址」，不发请求；`validate_address()` 的 TRC20
  分支保留（老配置兼容）。理由见 cloud 侧三道闸（`CHAIN_ID=polygon` / 表约束
  `payout_addresses_chain_ck` / 入库 `address.lower()` 抹平 base58 大小写）。

### 包含 W1（`fix/ux-20261113`，基线 `5eea2fd`）的 4 条修复
- **S1 黑窗**：`platform/no_window.py` 唯一封装，`djb_node/` 16/16 子进程调用点全部无窗。
- **S2 主线程卡死**：`desktop/refresh_worker.py`，取数搬到 worker 线程 + `after` 轮询。
- **S3 节点 ID 空**：`DJB_HOME="None"`、绑定只查手填值、`NodeCloudClient` 缺 `binding()` 三个真 bug。
- **S4 复制无反馈**：`copy_text` + `clipboard.update()` + toast。

### 版本同源（三处 + Helm）
- `djb_node/__init__.py`（`__version__`，`facts.CLIENT_VERSION` 由它派生）＝
  `pyproject.toml [project].version` ＝ `deploy/machine-room/helm/djb-node/Chart.yaml appVersion`。
- `tests/rc8/t3_offline_verify.py` 的 `TARGET_VERSION` 抬到 `0.3.7`（必须比已装版本大，
  否则 update 判 `up_to_date`，三个正例会假红灯）。

### 未做 / 跨仓
- **未构建、未发布**：`win-build.py` / `ci/pkgbuild.py` 由 release-manager 在构建机跑。
- **TRC20 支持需独立立项**：要迁移出款链（Polygon → 多链）、加 `chain_id` 存储维度、
  接 TRON 出款轨；本版次只做「拦 + 说清楚」。
- 云端 `payout-address` 接口未部署（cloud 侧 `feat/ux-payout-20261113`），联调需等其发布。

## 0.3.5 · 2026-11-13

**灰度阶梯对齐硬约束 + 内部档**（RC12-B 配套）。`__version__` / `pyproject.toml` / Helm `appVersion`
同源升到 `0.3.5`（`7779281` 已完成 bump）；**没有**协议契约变更，**没有**新增运行时依赖。

### 灰度阶梯（`facts.UPDATE_BUCKET_WAVES`）
- 常量由 `(5, 25, 100)` 改为 **`(1, 10, 50, 100)`**：wave 1/2/3/4 = 1% / 10% / 50% / 100%。
- 新增 **wave 0 = 内部档**：只有 `update_channel=internal` 的机器可见，`stable`/`beta` 命中
  `not_in_wave_0(internal)`；`internal` 同时是**超集频道**（可收任一频道清单），
  `stable`/`beta` 仍严格匹配（0.3.4 行为不变）。
- 兼容：`rollout.wave` 缺省仍 = 最后一档（100%）；`wave: 0` 必须显式写
  （旧写法 `wave or len(...)` 会把 0 当缺省 → 100%，已修）。
- ⚠ **口径**：0.3.4 → 0.3.5 这次升级**不受益**——旧客户端代码里常量写死 `(5,25,100)`，
  本次实际仍只能 `0/5/25/100`；新阶梯从 0.3.5 → 0.3.6 起生效
  （`reports/RM-20261113/B-PREP/10-GRAY-LADDER.md` §2C）。

### 测试
- `tests/test_update.py`：`test_actions_and_bucket_eligibility` 按 1/10/50/100 重写（含 48h/72h 观测窗），
  新增 `test_wave_zero_is_internal_only`（含「`wave: 0` 不被 `or` 当缺省」回归）与
  `test_internal_channel_accepts_any_manifest_channel`（超集频道 vs stable 严格匹配）。

## 0.3.4 · 2026-11-12

**到期墙 + 五通道版**（RC10 配套）。版本号 `__version__` / `pyproject.toml` / Helm `appVersion`
同源升到 `0.3.4`；`tests/rc8/t3_offline_verify.py` 的 `CURRENT_VERSION` 改为跟随
`facts.CLIENT_VERSION`（不再手工同步）。**没有**协议契约变更（`openapi.yaml` 未动），
**没有**新增运行时依赖，**没有**改动更新信任锚。

### 到期墙（10 个开关 → 2027-06-30）
- `facts.FEATURE_FLAGS` 里 10 条 `expire_at` 由 `2026-12-31` 改为 `2027-06-30`：
  `client.token.compare` / `client.channel` / `client.ipc.windows` / `client.model_sync` /
  `client.notifications` / `client.quotes.publish` / `client.relay` / `client.tray.control` /
  `client.update.mock_signature` / `supply.attestation`（均以 `.enabled` 结尾）。
  到期语义是「强制为关闭」：`config.feature_flag()` 先判 `flag_expired()` 再读配置，
  所以**靠配置/环境变量续命无效**，只能重出包。
- 其中 `client.channel.enabled`（default=True）到期会让**所有未升级客户端接不到单**
  （派单 150 s 超时 → 503，而 `djb status` 仍显示接单=是）；`client.ipc.windows.enabled`
  （default=True）到期让 Windows 控制不可用。
- `client.probe.periodic.enabled` 0.3.3 已续到 2027-06-30，本次不动。
- 同步硬编码断言：`test_feature_flags`（EXPIRE_DAY / AFTER_EXPIRE / 默认值）、
  `test_channel_client` / `test_model_sync` / `test_notifications` / `test_token_compare` /
  `test_windows_ipc`（fixture 的假元数据一起改，避免 12-31 后测试自坏）、
  `ipc_windows.py` 注释、`tests/windows_control.py` docstring、`docs/rfc/windows-control-ipc.md`。

### 特供档（official-supply）到期哨兵
- 新增 `tests/test_official_supply_profile.py`（3 例）：profile 显式开启的开关必须已登记在
  `facts.FEATURE_FLAGS`；到期余量 < 90 天即红；`client.relay` / `client.quotes.publish`
  是业务模式锁（默认 False，不能从 profile 删）。目的：把「profile 写 true 但开关到期后被压成关」
  变成 CI 红灯，而不是客户侧报价环静默不启动。
- `profiles/official-supply/README.md`：写明三项靠 `facts` 续期、不是 profile 的 `true` 保命，
  并给排查口径（`djb flags --json` 看 `expire_at`）。
- profile 本身**不改**：三个 `true` 保留（`relay` / `quotes.publish` 的默认值是 False，删了就掉档位；
  `probe.periodic` 默认已是 True，保留仅为显式）。

### 五通道更新源 + `--edition`（cherry-pick 28cf9d1、ffffeb2）
- 新增 `djb_node/update_source.py`：五通道契约单一真源；`resolve()` 给
  `origin ∈ {config, edition, mock}`、`kind ∈ {official-manifest, file, custom, mock}`。
- `djb init --edition {consumer|machine-room|official-supply}`：落该通道的签名更新源
  （`--update-source` 优先级更高，已有自定义源不被覆盖）；`config.edition` 空则不写回，
  0.3.0 配置形状不变。`djb update --status` 增 `source_kind` / `source_origin` / `edition` /
  `source_channel`（只加不改）。
- 载体补齐：机房版 `offline/config.template.json` + `manifest.json#update_source` +
  `install.sh --update-source/--djb-home/--config-only`；Windows `config.json` +
  `start-windows.bat`；Linux 源码包 / official-supply 的 `VERSION.txt#update_source` +
  `README-INSTALL.txt` 的 `--edition` init 命令。
- 新增仓内打包器 `ci/pkgbuild.py`（linux-src / official-supply / machine-room-offline /
  windows-assets，从 commit 出包 + 自检 + 拒绝写发布面）与 `ci/check_pkg_manifest.py`。
- 人读输出不打印清单 URL（构建自检对 `tkbank.ai` 是硬护栏），完整 URL 只在
  `update --status --json` 里。
- 机房版 fleet 模板补 `"edition": "machine-room"`（`deploy/machine-room/fleet/config.json.template`）：
  批量铺机时也带档位，`update --status` 能显示 `origin=config` 之外的 edition 归属。

### 合并说明
- 两个 cherry-pick 的冲突全在版本号与 CHANGELOG：按 0.3.3 基线解（版本保留 0.3.3，由本版次统一抬到 0.3.4），
  CHANGELOG 按 `0.3.3 → 0.3.2 → 0.3.1 → 0.3.0` 时间倒序合并（0.3.1 段此前不在主线）。
- `tests/rc8/t3_offline_verify.py` 取 incoming 方案（`CURRENT_VERSION = facts.CLIENT_VERSION`），
  `TARGET_VERSION` 由 `0.3.2` 抬到 `0.3.5`（必须比已装版本大，否则 update 判 up_to_date）。

### 未做 / 跨仓
- **未构建任何制品、未发布、未上传**。构建在 QA 通过后进行（`ci/pkgbuild.py` 已就位）。
- 云端同名开关 `supply.attestation.enabled`（`app/integrity/features.py`）仍 `2026-12-31`，
  待 88 号 §8「批次 2」在 cloud 仓同步，否则出现「客户端采、云端不认」。
- `client.update.mock_signature.enabled` 续期仅为消除到期噪声，**必须保持默认关闭**
  （它是验签旁路，开 = 安全事故）。
- macOS dmg 需 Apple 凭据与公证，不在本版次（`--edition` 代码路径已就绪）。

## 0.3.3 · 2026-11-12

**到期修复版**（RC10 配套）。**没有**协议契约变更（`openapi.yaml` 未动），**没有**新增运行时依赖；
版本号 `djb_node.__version__` / `pyproject.toml` / Helm `appVersion` 三处同源升到 `0.3.3`。

### 修复
- **探针开关到期续期**：`client.probe.periodic.enabled` 的 `expire_at` 由 `2026-12-15` 改为
  `2027-06-30`（`facts.py`）。原值会在 **2026-12-16 起静默 fail-closed**：`FeatureSwitch` 先判期
  再看 env，到期后 `DJB_FLAG_CLIENT_PROBE_PERIODIC_ENABLED=true` 也救不回来 ⇒ 周期复探关闭
  ⇒ 探针 15 min 过期后供方容量归零，而 `djb status` 仍显示「接单=是」。
  依据 `reports/RLS-20261109-CLIENT-025/DECISION-PROBE-FLAG-RENEWAL.md`（cherry-pick `e88e815`）。
- 测试口径随之改为**从 `expire_at` 推导到期日**（+1 天），下次续期不再需要改测试逻辑；
  并补齐 `tests/test_upstream_gating.py` 中同一条写死 `2026-12-15` 的断言（上游 `e88e815`
  漏改该文件，pick 后该用例会转红）。

### 影响面
- 仅影响 **0.3.3 及之后**的构建。已分发的 0.3.2 包内仍是 `2026-12-15`，**必须在 12-15 前替换**，
  否则到期后现网供方会静默掉容量（不报错，只表现为没人接单）。
- 回滚：`git revert` 本版本，或回退到 0.3.2 制品；开关本身可用
  `DJB_FLAG_CLIENT_PROBE_PERIODIC_ENABLED=false` / `djb flags --disable` 立即停用。

## 0.3.2 · 2026-11-11

RC9 **生产分发**（Windows x64 便携包 + Linux x64 源码包）。**没有**协议契约变更（`openapi.yaml` 未动），
**没有**新增运行时依赖；版本号 `djb_node.__version__` / `pyproject.toml` / Helm `appVersion` 三处同源升到 `0.3.2`。

### 修复
- 官方特供预置档 `profiles/official-supply/config.json` 的 `gateway_url` 由占位域
  `https://gateway.example.invalid` 改为正式环境 `https://tkbank.ai`（与 `update_source` 同源；
  0.3.0 分发物仍带占位域，是本轮的发布缺陷）。
- 桌面端首启竞态：daemon 尚未注册完成时账户页永久显示「未登录节点」、绑定入口被藏（`9cdb002`）。

### 分发
- Windows 便携包内置 `config.json`：显式 `gateway_url=https://tkbank.ai` +
  `update_source=https://tkbank.ai/download/files/update-manifest.json`，不再依赖空值（内置 mock 源）。
- 未签名：owner 已接受公测阶段 Windows 未签名出包，清单如实标 `unsigned-test`（不再等 EV 证书）。
- `tests/rc8/t3_offline_verify.py` 的 `CURRENT_VERSION` 常量随版本同步到 `0.3.2`。
## 0.3.1 · 2026-11-11

RC8.3-C **收口版**：把 0.3.0 留下的 P1（五通道 `update_source` 未显式化）与 B7（CI `linux-matrix`
占位）关掉。**没有**协议契约变更（`openapi.yaml` 未动），**没有**新增运行时依赖，
**没有**改动更新信任锚（验签仍由 `facts.UPDATE_KEYRING` 的 Ed25519 钥环负责）。

### 五通道更新源显式化（P1-3 收口）
- 新增 `djb_node/update_source.py`：五通道契约单一真源（channel / edition / carrier /
  update_source），五通道**指向同一份签名清单**——多份清单 = 多套签名 = 回滚面翻倍。
- 客户端侧显式化：`resolve()` 返回 `origin ∈ {config, edition, mock}`、
  `kind ∈ {official-manifest, file, custom, mock}`；`djb update --status` 新增
  `source_kind` / `source_origin` / `edition` / `source_channel` 四个**只加不改**的字段。
- `djb init --edition {consumer|machine-room|official-supply}`：显式落该通道的签名更新源；
  `--update-source` 优先级更高；**已有自定义源（内网镜像/本地目录）不会被 `--edition` 覆盖**。
- 载体补齐（0.3.0 时只有 official-supply 有）：
  - 机房版：`offline/config.template.json` + `manifest.json#update_source` +
    `install.sh --update-source/--djb-home/--config-only`（装完直接落 0600 的 config.json）；
  - Windows：`ci/pkgbuild.py --kind windows-assets` 产出 `config.json` + 带
    `--update-source` 的 `start-windows.bat`（并入 zip 的步骤见发布单 §Windows）；
  - Linux 源码包 / official-supply：`VERSION.txt#update_source` + `README-INSTALL.txt`
    里那条带 `--edition/--update-source` 的 init 命令。
- **0.3.0 兼容**：`update_source` 为空且没给 edition → 仍走 mock（不联网）；写回配置形状不变
  （没有 edition 时不写 `edition` 键）；旧客户端读到 `edition` 当未知字段进 `extra`；0.3.0 的
  `update-manifest.json`（不含 `key_id`）照旧可验签。
- 人读输出（`env` / `--version` / `--help` / 打包器 stdout）**不打印清单 URL**：
  构建自检对 `tkbank.ai` 是硬护栏（命中即不出包），完整 URL 只在 `update --status --json`
  与 `BUILD_RESULT` 的机器可读字段里。

### CI / 构建（B7 去占位）
- 新增仓内打包器 `ci/pkgbuild.py`（`linux-src` / `official-supply` / `machine-room-offline` /
  `windows-assets`）：从 commit 出包（`git archive` 白名单）、内置启动器、`VERSION.txt`、
  `SHA256SUMS.txt`、自检（`./djb --version` + `tkbank.ai` 护栏）、拒绝写发布面。
  与 `ops/release/build/*.sh` 的区别：前者假设 NAS 工作区布局，CI 里跑不了。
- 新增 `ci/check_pkg_manifest.py`：包内自洽（`VERSION.txt` / `SHA256SUMS.txt` / wheel）+
  **五个包逐个断言显式 `update_source`** + 可选与 MANIFEST 草案逐项对齐。
- `.github/workflows/ci.yml`：新增 `package` job（4 kind 并行构建 + 上传 artifact）；
  `linux-matrix-l0` 从「无制品就 exit 0」改成**下载真实制品 → 缺制品即失败**，
  再跑 T1 矩阵（4 发行版 × 3 制品容器校验）。

### 测试
- 新增 `tests/test_update_source.py`（38 例）：通道表/分类/解析优先级、0.3.0 兼容、
  CLI `init --edition`、`update --status` 新字段、四个打包 kind 的载体断言、发布面保护。
- `tests/test_machine_room.py`：离线包清单从 3 文件变 4（新增 `config.template.json`），
  新增「`--djb-home` 落显式 update_source / `--dry-run` 不写盘 / `--config-only` 缺参数即拒」。
- 基线红修正（随 96194dc 回合）：`test_update.py` 的占位公钥断言改为「owner 已注入真实锚」。

### 已知未闭（不阻塞发版，见发布单）
- Windows Authenticode：无 EV 证书 ⇒ 仍 `unsigned-test`；SmartScreen 首启会拦一次。
- macOS：0.3.1 只给构建脚本与验收清单；真 dmg + 公证需 Apple 凭据（owner/djb-release）。
- 自动更新放量仍是 `rollout.wave=1`（5%）；wave 2 需 owner 在 24h 观察后决定。

## 0.3.0 · 2026-11-10

RC8 **全客户端同步版本**：Windows onefile / macOS arm64 dmg / Linux 源码包 / 机房端离线包 / 官方特供版
五通道统一 `0.3.0`、同一 commit、同一 `djb_node.__version__`、同一 `update_source` 与同一份 MANIFEST。
**没有**协议契约变更（`openapi.yaml` 未动），**没有**新增运行时依赖。

### 安全（更新链）
- 更新信任锚改为**钥环**（`facts.UPDATE_KEYRING`：primary + transition）：清单声明 `key_id` 时**精确取钥**，
  未知/已吊销/过渡到期的 key_id 一律拒；制品签名与清单钥绑定。
- primary 当前是**占位公钥**（仓库内无对应私钥）：`ops/release/update_anchor.py` 的 release gate 拒绝签名/发版，
  直到 owner 在离线签名机生成最终公钥并注入（`ops/release/set-update-anchor.py`）。
- 旧 E2E 锚 `djb-e2e-2026-11-02` **默认吊销**（`UPDATE_REVOKED_KEY_IDS`）；应急覆盖
  `UPDATE_TRANSITION_OVERRIDE` 默认关，且不得越过 `2026-11-24` 硬上限。
- 下载分类修正：制品 HTTP 非 200 => `state=download_failed`（退出码 6），不再冒充 `failed_verify`（7）。

### 分发
- 默认 `update_source` 指向 `https://tkbank.ai/download/files/update-manifest.json`
  （official-supply 预置档 / 机房版 fleet 默认）；`ops/fnos/install-linux-client.sh`
  新增显式 `--update-source` 参数（**默认不写 config**，保持原安装行为）。
- 机房版离线包签名统一 Ed25519（`openssl pkeyutl -rawin`；OpenSSL 3 不支持 dgst+Ed25519），
  `verify.sh` 默认严格验签（有签名无公钥即失败）。

### 测试
- 新增 T1 四发行版 × 三制品矩阵、T2 核心链路（假网关 + `--port 17171`）、T3-a 离线验签 16 用例；
  CI 增加 pytest(3.10/3.11/3.12) / 验签矩阵 / 私钥泄漏自检 / L0 矩阵 job。

## 0.2.5 · 2026-11-09

ROUND3（C-01b）+ 基线红收敛。**没有**协议/契约变更（`openapi.yaml` 未动），也**没有**新增运行时依赖。

### 功能
- **C-01b 周期复探默认开启**：`client.probe.periodic.enabled` 的 `default` 改为 `true`。
  修前默认关闭 ⇒ 探针一过期（15 min）就掉容量，而 `djb status` 仍显示「接单=是」，
  供方只能靠人工 `djb upstream probe` 维持（Windows 0.2.4 真机原文见 ROUND3 报告 win-probe.json）。
  三字段：owner=`client-seat`；expire_at=`2026-12-15T00:00:00+08:00`；rollback_rule=
  `djb flags --disable client.probe.periodic.enabled` 或 **环境变量**
  `DJB_FLAG_CLIENT_PROBE_PERIODIC_ENABLED=false`（压过配置）或 revert 本提交。
  决策留痕：`reports/ROUND3-20261109/DECISIONS.md §D-R3-01`。
- **周期常量与不变式对齐**：`PROBE_PERIODIC_DEFAULT_S` 600 → **450**（= `PROBE_FRESH_S // 2`）。
  修前 600 恒被 `PROBE_PERIODIC_CAP_S`(450) 钳制，常量与实际行为自相矛盾；现在「基础周期 ≤ 半新鲜度」
  是恒成立的不变式，P6 的新鲜度语义（900 s）不变。
- **`djb status` 周期行精确化**：`每 8 分钟`（= `round(450/60)`，已越过自己的上限）→
  `每 7.5 分钟（450 秒，上限 7.5 分钟（450 秒）…）`；`probe.cap_s` 进 status payload，
  渲染层不必再猜上限。其余「还剩多久掉容量」类文案改为**向下取整**（宁可少说 0.5 分钟，不夸大剩余新鲜度）。
- **特性开关支持环境变量闸门**：`config.feature_flag` 取值优先级改为
  「环境变量（`DJB_FLAG_<NAME>`）> 配置 > 登记表默认」；未设该变量时行为与改前逐字一致。
  用途：真机取证/事故处置不必先改配置文件。

### 修复
- **同进程多窗口导航行高漂移**（真缺陷，Xvfb 实测）：`app._build_shell` 曾写
  `kit.NavItem.HEIGHT = self._px(kit.NavItem.HEIGHT)` —— 对**类属性**原地乘 DPI 比例，
  第 N 个根窗口的导航项高 34→35→36→37→41 px，13 项于是在 900 高下「放不下」、侧栏凭空出滚动条。
  现改为从基常量 `kit.NAV_ITEM_HEIGHT` 派生（幂等）；100%/125% 下连续开 5 个窗口高度不漂移（有用例钉住）。
- **`djb status` 安装行不再并列两个版本**：`安装：` 打的是**本机 home 安装记录**
  （只在 `djb init` / 自升级 apply·rollback 时写），覆盖安装不会更新它。记录与运行版本不一致时
  追加事实括注「（本机 home 记录，运行版本 X）」，一致时输出与改前逐字相同。
- `_spawn_daemon` 的 `"daemon.out"` 改用 `_DAEMON_OUT_NAME` 常量（单一口径）；
  删除零引用的 `cli._control_reachable()`（无调用方，见 ROUND3 报告零引用证明）。

### 测试
- **基线红收敛（3/3 有结论）**：
  - `tests/test_daemon_leak_guard.py` 2 failed 根因不是「环境」而是 `tests/process_tree.py::wait_gone`
    把**僵尸进程**（SIGKILL 后未 reap，`/proc/<pid>` 仍在）当成活着 ⇒ 改为按 `/proc/<pid>/stat`
    的状态位判定（Z/X 视为已退出并顺手 `waitpid`）。
  - `test_short_window_scrolls_the_nav_and_keeps_every_item_reachable` 的顺序敏感由上面那条
    **导航行高漂移**导致，已按产品缺陷修复（不动断言）。
  - `test_main_returns_headless_code_without_display` 不再依赖「运行环境没有 DISPLAY」：
    注入「连不上显示」的 Tk 桩 + 清空 `DISPLAY`/`WAYLAND_DISPLAY`，有/无显示器都能跑，
    不再需要 `--deselect`。
- 新增：C-01b 三路径（默认开 / 显式关（配置+环境变量）/ 非法值回退）、周期显示值 ≤ 上限、
  DPI 多窗口不漂移、安装行括注、环境变量开关优先级。

### 已知限制
- macOS 仍无真机验证（仅代码级 + 单测），沿用 0.2.4 结论。
- `安装：` 行的记录版本只在自升级时更新；覆盖安装后它会落后于二进制，属既定设计（status 已加括注说明）。

## 0.2.4 · 2026-11-08

本轮 = 客户端 UI R2 合入 + E2E 补丁包 P4/P6 + 缺陷单 E2E-06 / E2E-09。

### 合并
- 合入 `feat/desktop-ui-parity-20261107@56e9584`：字体 7 档（**中文不进 mono**）、侧栏 4 分区
  （运行 / 收益 / 接入 / 系统，13 视图不删不并）、13 视图宽窄窗不裁切、Windows/Linux DPI 感知
  （125% 不再被 DWM 拉伸）、Linux 滚轮 / 换主题 / 部分刷新 / 备注行四个真 bug 修复，
  以及 0.2.3 的 Windows UTF-8 解码、环境误报、日志页崩溃修复。
- 冲突处保留 1.8.1 契约线语义：共享 Token Plan 视图（仍在「接入配置」之前）、
  `DJB_BOOTSTRAP_DISABLE` 自举开关、限额读不到时不谎报「周/月未启用」。

### 修复
- **P4 / E2E-04 出站通道**：`client.channel.enabled` 默认**开启**（默认关闭时云端派单必然 150 s 超时）；
  心跳响应新增 `channel_required` 时客户端也视为开（落盘 `store.kv=channel`，跨重启生效）；
  **本地显式关闭始终优先** —— `djb flags --disable` 仍是可靠的回滚路径。
- **P4 可见性**：`djb status` 新增「通道：已连接 / 未开启 / 已断开」，只按 wanted/running/state 说证据，
  状态不一致时宁可报已断开，不谎报已连接。
- **P6 / E2E-11 探针超时**：`PROBE_TIMEOUT_S` 改为环境变量可配（`DJB_NODE_PROBE_TIMEOUT_S`，默认 20 s，
  非法/越界回退默认值）。本地 Ollama / thinking 模型（实测 16–21 s）不再必然被判 timeout。
- **P6 / E2E-12 退避越界**：周期复探（含失败退避、模型数缩放）钳到 `PROBE_FRESH_S / 2`，
  杜绝「一次失败退避到 1200 s > 900 s 窗口 ⇒ 每周期掉 5 分钟容量，两次失败永久 0 容量」。
- **P6 可见性**：`djb upstream list` 每行带「最近探针：ok/timeout @ 时间（X 分钟后掉容量）」；
  `djb status` 新增「容量：N/M 个模型可广播」与逐模型「掉容量原因」（未探测 / 探针未通过(分类) / 过期 / 已停用）；
  模型级新增本地字段 `probe_error_class`（只在失败时写，成功即清；不上行）。
- **E2E-06 让路暂停**：`djb resume` 现在会清掉 `paused(yield_paused)` 并**关闭自动让路**
  （重新打开：`djb limits --yield`；`djb status` 的 resume_note 里直接给这条命令）；
  daemon 未运行时按持久化快照走等价路径（改本机 profile），下次 start 不会又回到让路暂停。
  `djb status` 新增「暂停细节」，把让路信号 / 资源超限说清楚，并与用户暂停区分。
- **E2E-09 端口竞态**：`djb stop` 等**端口真正释放**才说「已停止」；等不到就说
  「控制口已关闭，但端口 X 仍被 pid=Y 占用」，不再打一句「已停止」了事；
  `djb start` 失败时回显占用者 pid 与 `daemon.out` 尾行（`[Errno 98]` 这类真实原因），退出码语义不变。

### 测试
- 新增 `tests/test_cli_ports.py`（E2E-09 端口/停止竞态）、`tests/test_cli_status_visibility.py`
  （通道三态 / 最近探针 / 掉容量原因 / 暂停细节），以及通道协商（P4-B）、resume 清让路（E2E-06）用例。
- 收窄套件（desktop + probe + facts + cli + daemon）全绿；13 视图 Xvfb 冒烟 1440×900 / 1180×780 / 900×620
  全部 13/13。逐项证据见 `reports/ROUND2-20261108/client/`。

### 已知限制
- macOS 仍无真机验证（沿用 UI R2 结论：仅代码级 + 单测）。
- `test_daemon_leak_guard` 在本机（NAS）与改前基线（6f4ef66）**同样失败**：进程树回收超时，属环境问题，
  与本版改动无关（对照证据见报告）。
