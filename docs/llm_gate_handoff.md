# 旧 `agent.py --llm` 接入新 LLM 门禁：最小交接方案

2026-12-11｜V0.6.0-B 付费门禁整改｜**已于 V0.6.0-J1 由集成人实施**

## 1. 为什么不能直接放行

当前旧入口确实绕过了 `LLMGate`：

| 位置 | 现状 | 风险 |
|---|---|---|
| `agent.py:262 _llm_json` | 直接读取 `LLM_API_KEY` / `LLM_BASE_URL` / `LLM_MODEL`，直接发 HTTP | 无预算预留、无付费授权、无调用日志 |
| `agent.py:322 requirement_from_text(..., use_llm=True)` | 直接调用 `_llm_json` | 无法统计 Token/费用，无法阻止并发超预算 |
| `agent.py:375 evaluate_text(..., use_llm=True)` | 经 `requirement_from_text` 走旧路径 | 错误不分类，失败可能被当成“没有结果” |
| `cli.py:633 agent-run --llm` | 直接把 `args.llm` 传入 | 用户看不到预算、模型、协议和调用记录 |
| `cli.py:389 use_llm` | 传给 `evaluate_text` | 与 V0.6.0-B 门禁完全脱节 |

因此，**不能只把 `--llm` 保留为静默旧路径**。旧路径可以保留签名，但真实调用必须经过统一门禁。

## 2. 最小接口

### 2.1 Python 层

在 `agent.py` 增加可选参数，保持旧调用兼容：

```python
def requirement_from_text(
    text: str,
    *,
    use_llm: bool = False,
    llm_gate: LLMGate | None = None,
) -> Requirement: ...

def evaluate_text(
    text: str,
    *,
    use_llm: bool = False,
    llm_gate: LLMGate | None = None,
) -> dict: ...
```

行为约定：

1. `use_llm=False`：完全走现有确定性规则，忽略 `llm_gate`。
2. `use_llm=True` 且 `llm_gate is not None`：调用
   `llm_gate.complete(text, SYSTEM_PROMPT_REQUIREMENT, case_id=...)`，
   得到 JSON 后仍交给 `requirement_from_mapping`，不得跳过校验。
3. `use_llm=True` 且 `llm_gate is None`：**明确拒绝**，抛出
   `LLMPaidCallNotAuthorized` 或 `LLMConfigError`，错误信息说明“必须通过 CLI 构造门禁”。
   不再静默调用 `_llm_json`。
4. `_llm_json` 仅保留为内部兼容函数；可以标记 `legacy`，但真实网络调用应删除或只在
   显式测试开关下使用。不要让它成为第二条真实计费路径。

### 2.2 CLI 层

`cli.py` 的 `agent-run` 增加：

```text
--llm-config PATH           LLM YAML 配置（不含密钥值）
--llm-out DIR               调用日志与预算账本目录
--llm-mode {mock,real}      默认 mock
--i-know-this-costs-money   真实付费显式确认
```

构造顺序：

1. 读取 `--llm-config`，`LLMConfig.from_mapping()` 严格校验；
2. 若 `--llm-mode real`，要求 `--i-know-this-costs-money`、`allow_paid=true`、正预算、有效单价、密钥环境存在；
3. `gate = LLMGate(config, llm_out)`；
4. 把 `gate` 注入 `evaluate_text(..., use_llm=True, llm_gate=gate)`；
5. `finally: gate.close()`，释放预算账本独占锁；
6. 捕获 `LLMError`，输出稳定错误码与下一步建议，不把失败工程标成成功。

### 2.3 兼容性

- 旧 Python 调用 `requirement_from_text(text)` / `evaluate_text(text)` 不变。
- 旧 `--llm` 参数可以保留为“启用 LLM 意图”的布尔开关，但必须再配合
  `--llm-config` / `--llm-out`；只传 `--llm` 时明确报错，不隐式读取环境变量发请求。
- 若必须保留纯旧行为，增加显式 `--legacy-llm-unmetered`，默认关闭，并在日志中标注
  “未计费/未审计”；不建议在正式入口保留。

## 3. 必须补的测试

1. 有 `llm_gate` 时：请求前预算预留、调用日志写入、usage/费用进入结果。
2. 无 `llm_gate` 且 `use_llm=True`：在发 HTTP 前抛出明确错误，transport 调用次数为 0。
3. 预算不足：不发送 HTTP，返回 `LLM-003`，不生成 selected 工程。
4. Mock 结果：不写真实费用，不读取密钥，标记 `mock`。
5. 真实 provider：缺 `--i-know-this-costs-money` 时拒绝；有授权时调用次数、日志、账本一致。
6. 旧 `use_llm=False` 回归：输出与 V0.5.0-J1 一致。

## 4. 文件权限

| 文件 | 本轮 | J1 |
|---|---|---|
| `src/arrayboard/agent.py` | 不改 | J1 集成人修改 |
| `src/arrayboard/cli.py` | 不改 | J1 集成人修改 |
| `src/arrayboard/llm.py` | 已整改 | 只读复用 |
| `tests/test_llm_v060.py` | 已补门禁反例 | J1 补接口接入测试 |
| `docs/llm_gate_handoff.md` | 本文件 | 作为实施依据 |

本方案不改变 `LLMGate` 的预算、授权、日志和错误分类语义；接入层只负责构造、注入和释放。

## 5. J1 实施结果（2026-12-11）

- `agent.py` 新增唯一请求函数 `_gated_llm_json(...)`；`_llm_json` / `_llm_chat` 保留名称但直接抛 `LLMPaidCallNotAuthorized`，不再读环境变量、不再发 HTTP。
- `spec_from_text`、`requirement_from_text`、`evaluate_text` 均接受 `llm_gate`；`use_llm=True` 且无 gate 时拒绝。`requirement_from_text` 另有 `llm_sink`，`AgentOutcome.llm` 记录 provider/model/usage/cost/mock。
- `cli.py` 的 `parse` 与 `agent-run` 统一使用 `_add_llm_args` / `_make_llm_gate`；只传 `--llm` 缺配置、真实模式缺付费确认、真实模式缺稳定 `budget_ledger` 均拒绝。
- `LLMConfig` 新增 `budget_ledger`；真实模式必须配置稳定账本，`LLMGate` 用它而不是 `--llm-out` 下的默认账本，因此换输出目录不会重置预算。
- 真实 provider 只允许确认过的 HTTPS 端点与模型前缀；配置或 `extra_body` 改接未确认端点会被拒绝。
- 新增 `tests/test_agent_llm_gate_v060.py`：Mock → Requirement → 决策 → DesignPlan、无 gate 拒绝、预算不足、协议错误、不支持需求、CLI 拒绝路径。
- 本轮未调用付费模型；真实实验仍为 NO-GO，等待用户授权。
