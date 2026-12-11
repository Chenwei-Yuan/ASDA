# V0.6.3 需求草案持久化与待确认边界

基线：`e0e7aaf`（V0.6.2）。

本轮只修复 `requirement_from_text` 保存 YAML 时未持久化 `pending_fields` 的 P0 缺陷；不扩展自然语言解析，不重建架构。

## 1. 缺陷

原文预算 1 元、GPIO 仅 2 个，模型漏抽这两项时：

```text
首次决策：needs_confirmation
YAML 序列化并 load_requirement 重新加载：selected
```

原因：`pending_fields` 只存在于内存 `Requirement`，没有写入需求 YAML；`load_requirement` 也没有恢复它。

## 2. 持久化格式

自然语言需求 YAML 新增顶层 `draft`：

```yaml
draft:
  schema: asda-requirement-draft-v1
  status: needs_confirmation   # parsed | needs_confirmation | confirmed
  source_sha256: <64 位小写 SHA-256>
  source_chars: 102
  pending_fields:
    - constraints.max_cost_cny
    - host.gpio_available
  confirmed_fields: []
```

- 只保存原文哈希，不保存原文正文。
- `status=parsed` 表示自然语言已解析，但领域默认值仍可能需要确认；`needs_confirmation` 表示原文显式字段遗漏；`confirmed` 表示遗漏项已由用户显式覆盖并重新校验。
- 旧的独立结构化需求没有 `draft`，继续按原有语义加载，`draft_status=structured`。

## 3. 加载与执行边界

```text
requirement_from_text
  → 清洗 / 来源校验
  → 写 YAML（含 draft）
  → 立即 load_requirement 回读
  → 校验 source_sha256 与 pending_fields 一致
  → 返回回读后的 Requirement

load_requirement
  → 读取 draft
  → 恢复 pending_fields
  → 并入 Requirement.unconfirmed
  → DecisionEngine 返回 needs_confirmation

DecisionEngine
  → pending 非空：不生成 DesignPlan

CorrectionLoop
  → 只移除被用户显式 override 覆盖的 pending 路径
  → 未覆盖项继续阻断
  → 全部覆盖并重新校验后才允许 selected

build_plan_from_decision
  → 非 selected 或仍有 pending_fields：拒绝生成
```

## 4. 元数据校验

`requirement_from_mapping` / `load_requirement` 会拒绝：

- 未知 `schema` 或 `status`；
- 非 64 位十六进制的 `source_sha256`；
- 非法 `source_chars`；
- `pending_fields` / `confirmed_fields` 不是字符串列表；
- 待确认与已确认字段重叠；
- `status=needs_confirmation` 但没有 `pending_fields`；
- `status=parsed/confirmed` 却携带 `pending_fields`。

`requirement_from_text` 写盘后立即回读校验；返回对象不是写盘前的临时对象。

## 5. 测试

新增 `tests/test_requirement_draft_v063.py`：

1. 保存 → 重载：`pending_fields`、`draft_status`、`source_sha256` 仍在；首次和重载决策均为 `needs_confirmation`。
2. CLI `decide` 读取持久化草案：返回 `needs_confirmation`，不生成 `plan.json`。
3. `CorrectionLoop`：只确认预算后仍待确认 GPIO；两项都确认后才 `selected`，并记录 `confirmed_fields`。
4. 旧结构化需求无 `draft`：`draft_status=structured`、`pending_fields=()`、`source_sha256=None`。
5. 篡改 `draft.status` 或 `source_sha256`：加载失败。

全量离线结果见验收报告。

## 6. 边界

- 未调用付费模型、未启动 E02、未运行真实 EDA、未打板/下单、未推送 GitHub。
- `draft.source_sha256` 在写入时校验；加载时校验格式与元数据一致性，不保存原文正文，因此不能从 YAML 单独重算哈希。
- 不新增 UI、拓扑或通用自然语言解析能力。
