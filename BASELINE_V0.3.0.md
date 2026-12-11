# ASDA V0.3.0 基线冻结记录

> 冻结日期：2026-12-11
> 基线提交：`0bee22c`（`feature/v0.3.0-backend-integration`）
> 本地 tag：`v0.3.0-baseline`（未推送）
> 后续开发分支：`feature/v0.4.0-domain-decision`

## 1. 冻结范围

| 项 | 冻结状态 |
|---|---|
| `native_cli` | 保留为默认真实执行后端；V0.3.0 的 `BackendFingerprint`、`NativeCliBackend` 不再改动行为 |
| `eprj3` | 保留为实验性后端；4×4 可用、8×8 不达标；不继续大规模整改 |
| easyeda-agent | 只保留 `pcb layout` 离线求解器为局部布线辅助候选；不集成整个 Agent，不侧载连接器 |
| 开源来源/许可证 | `THIRD_PARTY_NOTICES.md`、`third_party.lock.json` 原样保留 |
| 测试与证据 | `build/v030/` 本地证据保留；不删除、不改写结论 |

## 2. 真实验证状态（不得改写）

| 链路 | 状态 | 证据 |
|---|---|---|
| eprj3 4×4 分阶段 CLI | **通过** | 17/17 网、DRC 0、143 走线/10 过孔、76 引脚网表 0 差异 |
| eprj3 4×4 Python 一键调用 | **未通过** | Python 子进程启动 EDA 返回 `CLI_NOT_CONNECTED`，未能端到端 |
| eprj3 8×8 | **未通过** | 23/25 网，`COL_4`/`COL_2` 失败，DRC 1 组 Connection Error |
| native 8×8 | **通过** | 25/25、271 走线/36 过孔、DRC 0、重开一致；总耗时 63.8 s |
| easyeda-agent 连接器 | **未验证** | 官方文档要求 V4/4.1.60+，本机 4.1.126 满足；连接器未侧载，未改生产 EDA |
| easyeda-agent 离线 solver | **6/6** | `pcb layout eval` 离线通过；仅局部候选，不替代客户端布线 |

## 3. 冻结后发现的已知问题

V0.3.0 的 `main()` 在解析默认后端之前就执行 `--pcb/--reopen` 校验，导致“不显式写 `--backend` 时自动用 `native_cli`”这一设计在 CLI 层会报错。该问题不影响已提交的 4×4/8×8 显式 `--backend` 证据，但属于基线缺陷。

处理：在 `feature/v0.4.0-domain-decision` 修复，不移动 `v0.3.0-baseline` tag；V0.4.0 验收报告记录该修复。

## 4. 冻结策略

- 不实现 M4/M5 完整集成，不引入新的通用 EDA 框架。
- 不把 eprj3 设为默认后端；不把 8×8 eprj3 工程作为可制造板。
- 不删除 V0.2.3/V0.3.0 历史证据；不推送 GitHub。
- 后续阵列领域决策代码放在 `src/arrayboard/domain/`，不重写 `planner.py` 的既有 Nano + CD4051 生成路径。

## 5. 复现基线

```powershell
cd D:\++++资料库\academic\os\#1\05_竞赛与项目申报\嘉立创EDA_AI硬件工具赛_2026\01_参赛仓库
git show v0.3.0-baseline:src/arrayboard/execution.py
git show v0.3.0-baseline:THIRD_PARTY_NOTICES.md
.\.venv\Scripts\python.exe -m pytest tests --ignore=tests/test_real_cli.py -q
```