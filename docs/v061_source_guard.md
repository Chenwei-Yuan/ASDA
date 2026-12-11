# V0.6.1 需求来源校验与离线整改

> 历史文档。V0.6.2 已把“显式字段遗漏直接抛错”改为进入 `pending_fields` / `needs_confirmation`，并补齐双向完整性校验；以 [v062_hard_constraint_guard.md](v062_hard_constraint_guard.md) 为准。

基线：`1ba3f14`（V0.6.0 首次真实 DeepSeek 实验后）。

本轮只改离线代码、测试与文档；不调用付费模型、不重跑真实 EDA、不启动 E02。

## 1. 处理链路

```text
用户原文
  → source_guard.preflight            确定性阻断矛盾阵列 / 不支持宿主 / 不支持架构
  → 规则解析 或 LLM 抽取
  → source_guard.sanitize_model_mapping
       - 原文没有的字段：剔除并写入 source_audit.removed_fields
       - 原文有但模型写错/漏掉：抛 SourceGuardError，整例失败关闭
  → requirement_from_mapping          唯一领域校验入口
  → DecisionEngine → DesignPlan
```

LLM 路径不产生任何默认值。间距、宿主能力、传感器阻值、板框等可信默认值仍由
`domain/requirements.py` / `config/hosts.yaml` 提供，并在 `parameter_sources`
中标记为 `assumption`、`host_default`、`host_capacity` 或 `unconfirmed`。

## 2. 本轮修复点

1. **来源校验**：新增 `src/arrayboard/source_guard.py`。模型输出的
   `host.logic_v`、`host.adc_bits`、`host.adc_vref`、`host.adc_pin`、
   `array.pitch_mm` 等字段如果在用户原文中找不到对应表述，不再被 `pick()`
   标成 `explicit`，而是直接剔除并记录。
2. **失败关闭**：阵列规模矛盾、ESP32/STM32 等未支持宿主、CD4067/TIA/ADG706
   等未实现架构由确定性 `preflight` 阻断；原文明确 `fps_basis=scan` 而模型
   漏写时抛 `SourceGuardError`，不再让默认 `output` 口径把错误掩盖成 selected。
3. **fabricated_fields**：不再只看 `forbidden_fields`；`source_audit` 中所有
   被剔除/写错的字段都并入逐例 `fabricated_fields`。
4. **固定分母**：`field_accuracy` 的分母固定为全部
   `expected.decision_status=selected` 案例的冻结字段总数（当前 4 例、52 项）；
   另保留 `field_accuracy_observed` 只作对照。语义阻断 `blocking_accuracy`
   与规划 `plan_completion_rate` 分开统计。
5. **finish_reason**：`LLMResult` 与 `calls.jsonl` 记录 `finish_reason`、
   `reasoning_tokens`；每次 `LLMGate` 初始化写
   `llm_request_config.json`，每通调用记录 `request_config_sha256`。
6. **历史证据不动**：`02_开发记录/证据_2026-12-11_V0.6.0-LLM-REAL/`
   保持原样；V0.6.1 只产生新的离线结果。

## 3. 验证

- 新增 `tests/test_source_guard_v061.py`：14 个独立反例，不复用 11 个案例的期望答案。
- 原 `tests/test_llm_v060.py` 的 Mock/网络/预算测试已按 preflight 语义修正：
  预检直接阻断的案例不再计入网络/模型/预算错误。
- 全量离线：**192 passed, 2 skipped**；两个 skip 仍是官方
  `schematic-review` 未安装。历史基线曾记录 178 passed, 2 skipped。

## 4. 边界

- 本轮没有真实付费调用，因此不能声称“真实 LLM 在 V0.6.1 下已重新通过”。
- 首次真实实验的 A/B 成绩仍是 V0.6.0 历史成绩，不能与 V0.6.1 新口径直接拼接。
- 真实 EDA、制造包、打板、下单、E02 均未执行。
