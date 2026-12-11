# V0.6.2 硬约束完整性定向整改

基线：`fde3119`（V0.6.1 定向整改后）。

> V0.6.3 已补上 `requirement_from_text` 的草案持久化，`pending_fields` 现在随 YAML 保存并在 `load_requirement` 恢复；见 [v063_draft_persistence.md](v063_draft_persistence.md)。本文保留 V0.6.2 的校验设计。

本轮只做离线代码、测试和文档整改：不调用付费模型、不启动 E02、不运行真实 EDA、不打板/下单、不推送 GitHub。

## 1. 问题与目标

V0.6.1 已能剔除“原文没有、模型自行补造”的字段，但只做了单向校验。ChatGPT 零网络反例进一步暴露六类问题：

| 编号 | 缺陷 | V0.6.2 处理 |
|---|---|---|
| 1 | 原文预算 1 元、GPIO 仅 2 个，模型漏掉两项后仍 `selected`，预算变成无上限、GPIO 变成 12 | 原文显式字段遗漏进入 `pending_fields`，需求进入 `needs_confirmation`，不生成 DesignPlan |
| 2 | `4×4` 阵列 + `30×25 mm` 板框被误判为阵列矛盾 | 板框/外形尺寸不再计入阵列规模，单位、前后缀和上下文共同判定 |
| 3 | `not CD4067` / `不使用 CD4067` 被误判为要求使用 CD4067 | 否定词回看同一分句；`CD4067` 子串不再被当成独立 `4067` 正向提及 |
| 4 | 原文 5 V 供电、ADC Vref 3.3 V，模型写 `supply_v=3.3` 仍通过 | 电压按供电、ADC Vref、逻辑电平区分语义角色；写错显式值直接失败关闭 |
| 5 | 预算 10 元与 60 元同时出现时可直接接受 60 | 同一预算分句提取全部金额，多值即冲突；区间“10 到 60 元”取上限 60 |
| 6 | 原文明示扫描 FPS 验收，模型省略整个 `constraints` 映射时未拦截 | 显式 `fps_basis=scan` 由来源校验独立提取；模型漏掉时进入待确认 |

目标不是支持无限复杂自然语言，也不是重建解析器；只把“用户明确说出的硬约束”变成可核对的边界。

## 2. 处理链路

```text
用户原文
  → source_guard.preflight
       - 阵列规模矛盾 / 预算多值冲突 / GPIO 多值冲突 / 供电多值冲突
       - 未支持宿主 / 未实现架构（含否定语义排除）
  → 规则解析 或 LLM 抽取
  → source_guard.sanitize_model_mapping
       - 原文没有的字段：剔除，记入 removed_fields
       - 原文明确、模型写错：抛 SourceGuardError
       - 原文明确、模型漏掉：记入 pending_fields
  → requirement_from_mapping(pending_fields=...)
       - pending 并入 Requirement.unconfirmed
  → DecisionEngine
       - unconfirmed 非空 → needs_confirmation，不生成 DesignPlan
```

关键原则：

- `pending_fields` 只表示“原文明确、模型遗漏”，不会用 `max_cost=None`、宿主默认 GPIO 或默认板框静默补齐。
- 领域默认值仍由 `domain/requirements.py` / `config/hosts.yaml` 提供，并继续在 `parameter_sources` 标记 `assumption`、`host_default`、`host_capacity` 或 `unconfirmed`。
- 原文自相矛盾、模型写错显式值、未支持架构仍失败关闭，不进入待确认。

## 3. 代码变更

- `src/arrayboard/source_guard.py`
  - 新增 `explicit_text_claims(text)`：确定性提取原文显式字段，返回 `values`、`conflicts`、`normalized`。
  - 新增 `missing_explicit_fields(data, text)`：返回原文明确但数据缺失的字段路径。
  - `preflight()` 统一处理阵列/预算/GPIO/电压冲突、未支持宿主与架构，并识别否定语义。
  - `_array_sizes()` 排除板框、外形、尺寸维度；`30×25 mm` 不再算阵列。
  - `_is_negated()` 回看同一分句，支持中英文否定词。
  - `_voltage_role()` / `_voltage_values()` 区分供电、ADC Vref、逻辑电平。
  - `_cost_values()` 按预算分句提取全部金额；多值冲突，区间取上限。
  - `source_audit` 新增 `pending_fields`、`explicit_fields`、`conflicts`。
- `src/arrayboard/domain/requirements.py`
  - `Requirement` 新增 `pending_fields`；`requirement_from_mapping(..., pending_fields=...)` 将其并入 `unconfirmed`。
  - 仅因模型漏掉显式宿主时，不再把 `host.board=unknown` 误判为 `unsupported_host`，交由待确认处理。
- `src/arrayboard/agent.py`
  - 规则解析用 `explicit_text_claims()` 补齐正则未覆盖的同义写法，只写原文明确字段。
  - LLM 路径把 `pending_fields` 传入 `requirement_from_mapping`，并把 `source_audit` 写入 `llm_sink`。
  - 规则路径同样检查显式字段遗漏。
- `src/arrayboard/llm_eval.py`
  - 新增 `OUTCOME_NEEDS_CONFIRMATION`，与 `semantic_block`、网络/模型/预算错误分开统计。
  - `blocking_accuracy` 分母收紧为严格预期 `blocked` 的案例；待确认单独计算 `confirmation_accuracy`。
  - 新增 `pending_cases`、`non_selected_cases`、`confirmation_cases` 等字段，避免用待确认虚增阻断准确率。

## 4. 六项独立反例

新增 `tests/test_source_guard_v062.py`，不复用 11 个冻结案例的期望答案：

1. 预算 1 元、GPIO 仅 2 个且模型遗漏 → `needs_confirmation`，`pending_fields` 含两项，不返回 `selected`。
2. `4×4 阵列，板框 30×25 mm` → 无阵列冲突。
3. `不使用 CD4067` / `not CD4067` / `禁止使用 CD4067` → 不阻断；正向 `用 CD4067` 仍阻断。
4. `5 V 供电，ADC Vref 3.3 V` → 供电与 Vref 角色不串位；模型写 `supply_v=3.3` 抛错。
5. 预算 10 元与 60 元同时出现 → 失败关闭；`10 到 60 元` → 上限 60。
6. 整个 `constraints` 缺失且原文要求扫描 FPS → `fps_basis` 进入待确认。

另覆盖显式 `min_fps`、`board_max_mm`、`host.supply_v` 遗漏，以及自动完成/待确认/错误放行三类结果分开统计。

## 5. 验证与证据

```powershell
python -m pytest tests --ignore=tests/test_real_cli.py -q -rs
```

本机结果：**201 passed, 2 skipped**。两个 skip 仍是 `tests/test_manufacturing.py` 中 node / 官方 `schematic-review` 不可用。

离线 Mock 复跑：

- A 规则组：字段 0.4615、语义阻断 1.0、错误放行 0、可行案例失败关闭 2。
- B Mock 组：字段 1.0000、语义阻断 1.0、待确认 1.0、错误放行 0、规划 1.0。
- **Mock 是冻结响应，不是真实 LLM 增益。**

历史 V0.6.0 真实 raw 离线回放：35 个无原文支撑字段仍被识别；C01 的 `fps_basis` 进入待确认；C07/C08/C09 由 preflight 阻断。`证据_2026-12-11_V0.6.0-LLM-REAL/` 未改动。

## 6. 边界

- 本轮没有真实付费调用，不能声称“真实 LLM 在 V0.6.2 下已复测通过”。
- 真实复测仍需另行授权；E02、真实 EDA、制造、打板、下单、GitHub 推送均未执行。
- 规则覆盖仍是窄域：未识别的同义表达可能进入领域默认值；无法可靠识别时应进入待确认，而不是静默放宽。
- 历史 V0.6.0/V0.6.1 成绩保持不变，不能与 V0.6.2 新口径直接拼接。
