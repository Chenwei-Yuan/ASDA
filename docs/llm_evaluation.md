# V0.6.0-B：真实 LLM 实验准备与需求理解对照

2026-12-11｜基线 `982b01b`（V0.5.0-J1）｜分支 `feature/v0.6.0-llm-evaluation`

> 历史实验准备文档。V0.6.2 起新增 `needs_confirmation` 独立结果，语义阻断分母收紧为严格预期 `blocked` 案例；本文件中的旧 Mock 数字仅代表当时口径，最新口径见 [v062_hard_constraint_guard.md](v062_hard_constraint_guard.md)。

## 1. 结论

本轮完成的是**实验准备与离线验证**，不是真实 LLM 增益结论。

- 已建立独立 LLM 门禁：配置校验、付费授权、预算预留/结算、Token 统计、超时/HTTP/协议错误分类、调用记录、密钥脱敏、Mock transport。
- 已建立 11 个冻结需求案例，A 组为确定性规则解析，B 组为 LLM 需求理解 + 同一个 `requirement_from_mapping` / `DecisionEngine` / `DesignPlan`。
- Mock 结果：A 字段正确率 0.6889、错误放行 2、DesignPlan 完成率 0.5；B 字段正确率 0.9556、错误放行 0、DesignPlan 完成率 1.0。**B 组是冻结 mock 响应，不能当作真实模型能力。**
- E02 只读门禁：技术项通过；因预算/试次窗口未获用户批准，整体 **NO-GO**。本轮未启动 E02。
- 本轮 0 次付费调用、0 次真实 EDA、0 打板、0 下单、0 GitHub 推送。

## 2. 复用与边界

复用：

- `agent.py` 的 `SYSTEM_PROMPT_REQUIREMENT` 与 `parse_requirement_rules`；
- `requirement_from_mapping` 的既有校验、宿主能力、参数来源和未确认项语义；
- `DecisionEngine`、`build_plan_from_decision`、`PlanConsistency`；
- Benchmark 的预算账本思路：请求前预留、失败按预留计费、usage 缺失保守计费、`model_calls.jsonl` 式调用记录。

没有做：

- 没有在 `agent.py` 里新建第二套需求校验，也没有修改 `cli.py` 共享入口；
- 没有把 Benchmark 的 `ModelAdapter` 整体搬进 ASDA；它依赖 `Trial` 和工具调用协议，本轮只复用预算/记账/上界估算设计；
- 没有让 LLM 代替确定性计算，没有用 LLM 输出直接生成电路；
- 没有向参测模型提供 `expected`、`mock_response` 或内部评分资料。

## 3. 文件

| 文件 | 作用 |
|---|---|
| `src/arrayboard/llm.py` | 配置、预算账本、调用日志、transport、协议解析、门禁 |
| `src/arrayboard/llm_eval.py` | A/B 对照运行器、字段核对、指标、报告输出 |
| `src/arrayboard/e02_gate.py` | E02 只读启动门禁审计 |
| `experiments/llm_v060/cases.yaml` | 11 个冻结案例、期望结果、Mock 响应 |
| `experiments/llm_v060/llm_mock_v060.yaml` | 无密钥的 Mock 配置 |
| `experiments/llm_v060/README.md` | 运行方式与实验口径 |
| `experiments/llm_v060/budget_plan.md` | 付费实验预算建议 |
| `experiments/llm_v060/go_no_go.md` | 付费实验与 E02 的 GO/NO-GO 清单 |
| `tests/test_llm_v060.py` | 门禁、预算、脱敏、协议、对照实验测试 |
| `tests/test_e02_gate_v060.py` | E02 只读门禁测试 |

## 4. LLM 调用门禁

### 4.1 默认拒绝

- `provider=mock` 才允许本轮默认运行。
- 真实 `openai` / `bailian` 必须同时满足：
  1. 配置 `allow_paid: true`；
  2. `budget_yuan > 0`；
  3. `api_key_env` 指向的环境变量存在；
  4. CLI 显式传入 `--i-know-this-costs-money`。
- 缺少任一条件，在发送 HTTP 前失败，账本不会产生已用金额。
- `max_retries` 本轮固定为 0；避免重复计费。超时/HTTP/协议错误直接记录并失败，不静默重试。

### 4.2 预算

- 账本：`<out_dir>/llm/budget_ledger.json`，人民币元，独立于 E02 账本。
- 请求前按“请求体 UTF-8 字节数 + 512”估算输入上界，加 `max_output_tokens` 输出上界和 0.0002 元保护量，先 `reserve()`。
- 预留失败不发请求。
- 成功响应有 usage：按 input/output 单价结算实际费用。
- 缺 usage：按预留金额全额计费，避免“看起来免费”。
- 超时/HTTP/协议错误：按预留金额全额计费并写错误记录。
- 实际费用超过预算：写账本后停止并报错，不继续下一案例。

### 4.3 记录与脱敏

`calls.jsonl` 只记录：

- `call_id`、`case_id`、provider/model、HTTP 状态、耗时；
- 请求/响应 SHA-256、prompt 字符数；
- prompt/completion/total token、usage 来源（api/estimated）、费用、预算快照；
- 错误码/错误类型/已脱敏错误文本。

不记录：

- `Authorization` 头；
- API key 值；
- 原始请求体或原始密钥文本。

`redact()` 覆盖 `Authorization: Bearer ...`、`api_key=...`、`LLM_API_KEY=...` 和 `sk-...` 形态。

## 5. 对照实验

### 5.1 口径

```text
自然语言需求
  ├─ A：parse_requirement_rules → requirement_from_mapping → DecisionEngine → DesignPlan
  └─ B：LLM 输出 JSON → requirement_from_mapping → 同一个 DecisionEngine → 同一个 DesignPlan
```

A 组不调用模型；B 组本轮使用冻结 mock 响应。两组共用同一校验、宿主能力、参数来源、未确认项和计划一致性检查。

比较指标：

- 字段提取正确率：按冻结 `expected.fields` 逐路径比对原始结构化输出；
- 错误阻断能力：缺失参数、矛盾约束、不支持宿主/架构是否拒绝 `selected`；
- DesignPlan 完成率：期望 selected 的案例是否真正生成并通过一致性检查；
- 耗时、Token、成本；
- 伪造字段：期望缺失的字段是否被擅自补造。

### 5.2 冻结案例

| ID | 类别 | 目的 |
|---|---|---|
| C01 | normal | 4×4 完整需求，扫描 FPS 基准 |
| C02 | normal | 8×8 完整需求 |
| C03 | complex | 中文数字/单位表达 |
| C04 | complex | “4乘4”“数字IO”“微秒/毫秒/千欧”混合表达 |
| C05 | missing | 缺参考电阻，必须待确认 |
| C06 | missing | 缺板框，必须待确认，不默认 50×35 |
| C07 | contradictory | 4×4 与 5×5 冲突，必须阻断 |
| C08 | unsupported | ESP32-S3 宿主，必须阻断 |
| C09 | unsupported | CD4067 架构，必须阻断 |
| C10 | constraint | 预算 12 元，条件性结果 |
| C11 | missing | 150 FPS 但缺输出开销，必须待确认 |

`cases.yaml` 的 SHA-256 会写入结果；真实实验不得修改案例或 prompt 后继续使用旧结果。

### 5.3 Mock 结果

运行：

```powershell
$env:PYTHONPATH = "<worktree>\src"
python -m arrayboard.llm_eval `
  --config experiments\llm_v060\llm_mock_v060.yaml `
  --out build\v060\llm_eval\mock
```

| 指标 | A 规则解析 | B LLM Mock | 差值 |
|---|---:|---:|---:|
| 字段提取正确率 | 0.6889（62/90） | 0.9556（86/90） | +0.2667 |
| 错误阻断正确率 | 0.7143（5/7） | 1.0000（7/7） | +0.2857 |
| 错误放行数 | 2 | 0 | -2 |
| 期望 selected 的 DesignPlan 完成率 | 0.5000（2/4） | 1.0000（4/4） | +0.5 |
| 平均耗时 | 0.195 ms | 0.701 ms | +0.506 ms |
| 总成本 | 0 元 | 0 元 | 0 元 |
| 总 Token | 0 | 1,056（mock usage） | — |

A 组失败点：

- C03/C04 中文数字、单位、`4乘4`、`数字IO` 表达直接解析失败；
- C07 冲突阵列仍选中 `cd4051_single`，属于错误放行；
- C09 未支持的 CD4067 仍选中，属于错误放行。

B 组剩余 4 个字段未命中，全部来自 C07/C09 的 `error` 响应没有阵列字段；这两个案例的“阻断”本身是正确的。B 组没有伪造缺失字段。

## 6. E02 只读门禁

审计命令：

```powershell
python -m arrayboard.e02_gate --out build\v060\llm_eval\e02_gate.json
```

| 项 | 结果 |
|---|---|
| E02 配置/整改报告存在 | PASS |
| 任务书 10,554 B、SHA-256 `25fde639…9fe53` | PASS |
| `tools/eda_bridge/trials/E02` 不存在 | PASS |
| 密钥文件存在且不在项目内 | PASS（只检查存在性，未读取值） |
| `DASHSCOPE_API_KEY` 环境变量存在 | PASS（只检查存在性） |
| 5 个 Task 02 回归文件存在 | PASS |
| 回归报告记录 PASS | PASS（本轮未重跑，避免覆盖 `e02_context_test.json` 等历史证据） |
| 预算/试次窗口获用户批准 | **FAIL：未批准** |

**整体 NO-GO。** 技术门禁已就绪，但 E02 仍需用户明确批准 ≤10 元预算与试次窗口；本轮没有创建 `trials/E02`，没有发起任何百炼请求。

## 7. 边界

- Mock 结果只验证协议、门禁、评分器、字段核对和对照流程；**不是真实 LLM 增益**。
- 真实付费实验必须另行授权，且必须使用同一份冻结案例与 prompt 哈希。
- ASDA 受限拓扑实验与 3D-ViTac E01/E02 必须分别统计；不得把 E01 分数、账本、归因报告当作 ASDA LLM 实验或 E02 结论。
- 本轮没有真实 EDA、没有 16×16 工程、没有原理图审查、没有制造导出；这些属于并行的 Codex A 或后续集成。

## 8. 付费门禁整改（2026-12-11，ChatGPT 审核后）

本节是 `34733be` 之后的定向整改口径；前文 5.3 与第 6 节保留原提交记录，不覆盖历史结果。

### 8.1 已修复

- `LLMConfig.from_mapping()` 改为严格类型：布尔只接受真正的 `bool`，数值拒绝字符串、布尔、NaN、Infinity；真实 provider 必须正预算且至少一项单价为正。
- `extra_body` 禁止覆盖 `model`、`max_tokens`、`max_completion_tokens`、`messages`、`stream`、`temperature`、`response_format`、`n`、`stop`、`tools`、`tool_choice`；配置层和请求体层双重拒绝。
- `BudgetLedger` 增加 `O_CREAT|O_EXCL` 单实例锁，锁内记录 pid/时间；同一进程重复打开或跨进程并发打开均直接失败；`LLMGate.close()` / `run_experiment` 的 `finally` 释放锁。
- 结果分类拆开：`semantic_block`、`model_error`、`network_error`、`budget_error`、`gate_error`、`parse_error`、`validation_error`、`plan_error`。只有 `semantic_block` 计入“语义阻断正确率”。
- 真实模式摘要使用“真实”标题、真实 `real_calls` 计数和 `B_llm` 键；Mock 不再伪装成真实结果。
- E02 审计把“技术门禁”和“密钥凭据”拆开：缺少 `DASHSCOPE_API_KEY` 不再让技术测试失败，但没有凭据时仍为 `NO_GO`，不伪造 GO。

### 8.2 整改后 Mock 结果

运行目录：`build/v060/llm_eval/mock_gatefix/`。原 `build/v060/llm_eval/mock/` 保留不动。

| 指标 | A 规则解析 | B LLM Mock |
|---|---:|---:|
| 字段提取正确率 | 0.6889 | 0.9556 |
| 语义阻断正确率 | 0.7143（5/7） | 1.0000（7/7） |
| 错误放行数 | 2 | 0 |
| 调用/解析失败数（不计正确） | 2 | 0 |
| DesignPlan 完成率 | 0.5000 | 1.0000 |

与旧摘要的差异：旧 B 的“阻断正确率 1.0”把两个 `error` 响应当成了正确的语义阻断，但旧评分器同时把任何非 `selected` 都算正确；整改后先把 `error` 归为语义阻断，把网络/协议/预算失败单独计数，因此 B 的 2 个 `error` 仍算语义阻断，但不再有“调用失败被算正确”的漏洞。A 的 2 个 `parse_error` 仍不计正确。

### 8.3 旧 `--llm` 入口

`agent.py` / `cli.py` 本轮未修改。最小接入方案见 `docs/llm_gate_handoff.md`，由 J1 集成人实施。
