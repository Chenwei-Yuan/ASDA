# V0.6.0-B LLM 实验目录

本目录只放对照实验的冻结输入、Mock 配置和预算/门禁文档；真实付费调用必须另行授权。

## 文件

| 文件 | 说明 |
|---|---|
| `cases.yaml` | 11 个冻结案例、期望字段、Mock 响应；真实实验也使用同一份案例 |
| `llm_mock_v060.yaml` | Mock provider，无密钥，预算 0 |
| `llm_real_deepseek_v41_flash.yaml` | 2026-12-11 首次真实实验配置；密钥只引用环境变量，预算 0.50 元 |
| `budget_plan.md` | 按冻结案例估算的付费预算建议 |
| `go_no_go.md` | 首次真实实验、第二轮、多模型对比与 E02 的 GO/NO-GO 清单 |
| `providers/*.example.yaml` | 两家 provider 的模板（无密钥、`allow_paid: false`，误跑会被门禁拒绝） |
| `multimodel_plan.md` | 多模型对比矩阵、执行顺序与当前状态 |
| `cases_ext.yaml` | 17 例扩展集（11 例冻结集 + 6 例补充），用于 2026-12-14 三家真实模型对照 |

## 脱敏记录与对比工具

| 命令 | 产出 |
|---|---|
| `python scripts/export_decision_trace.py --run <run目录> --out docs/records/<日期>_需求理解决策轨迹_脱敏.md` | 逐例轨迹（需求→解析→决策→计划→阻断理由） |
| `python scripts/compare_llm_runs.py --run a=<dir> --run b=<dir> --out docs/records/<日期>_运行对比.md` | 指标表 + 逐例差异，自动识别旧/新结果字段 |

已生成的记录（`docs/evidence/` 被 .gitignore 排除，公开记录统一放 `docs/records/`）：

- `docs/records/2026-12-14_需求理解决策轨迹_脱敏.md`（源：`build/v060/llm_eval/mock_gatefix`，真实调用 0 次）
- `docs/records/2026-12-14_重复运行一致性.md`（同配置两次运行，11 例判定一致）

## Mock 运行

```powershell
$env:PYTHONPATH = "<worktree>\src"
python -m arrayboard.llm_eval `
  --config experiments\llm_v060\llm_mock_v060.yaml `
  --out build\v060\llm_eval\mock
```

输出：

- `result.json`：A/B 两组逐例结果和指标；
- `summary.md`：指标表与逐例表；
- `cases.jsonl`：每行一个组/案例，便于审计；
- `llm/calls.jsonl`：Mock 调用记录（不含密钥）；
- `llm_preflight.json`：门禁检查；
- `llm_config.json`：配置快照（只记录 key 是否存在，不记录值）。

## 真实实验（2026-12-11 已执行）

本轮配置：`llm_real_deepseek_v41_flash.yaml`。

- provider：`bailian`；
- 模型：`deepseek-v4.1-flash`；
- 端点：E01 已实际使用的华北2（北京）工作空间 compatible-mode；
- `enable_thinking: false`；`max_output_tokens: 2048`；
- 单价：输入 2 元/百万 Token，输出 8 元/百万 Token；
- 预算 0.50 元；固定账本在 `02_开发记录/证据_2026-12-11_V0.6.0-LLM-REAL/budget_ledger.json`。

分两阶段执行，C01 只调用一次：

```powershell
python -m arrayboard.llm_eval `
  --config experiments\llm_v060\llm_real_deepseek_v41_flash.yaml `
  --mode real `
  --case-ids C01_normal_4x4 `
  --out <证据目录>\step01_c01 `
  --i-know-this-costs-money

python -m arrayboard.llm_eval `
  --config experiments\llm_v060\llm_real_deepseek_v41_flash.yaml `
  --mode real `
  --case-ids C02_normal_8x8,C03_chinese_numerals,C04_complex_units,C05_missing_rref,C06_missing_board,C07_conflicting_array,C08_unsupported_host,C09_unsupported_arch,C10_low_budget,C11_missing_output_overhead `
  --out <证据目录>\step02_c02_c11 `
  --i-know-this-costs-money
```

真实运行前先确认 `llm_preflight.json` 全部 `ok`；任何预算不足、缺少密钥、网络/协议错误都应停止，不重试、不降低门禁。

**本轮结果摘要：** 11/11 `HTTP 200`、`usage.source=api`，7,077 Token，0.021642 元；B 字段 0.8889、语义阻断 1.0、错误放行 0；但存在 C01/C11 补造未要求字段，第二轮需先修复。

## V0.6.1 离线整改（2026-12-11）

- 新增 `docs/v061_source_guard.md`：模型字段必须能在用户原文找到来源，找不到即剔除并记入 `source_audit`；原文明确口径被模型写错/漏掉时整例失败关闭。
- `result.json` / `cases.jsonl` 每例新增 `source_audit`；指标新增固定分母 `field_accuracy`、`field_accuracy_observed`、`fabricated_fields`、`false_block` 等。
- `llm/calls.jsonl` 新增 `finish_reason`、`reasoning_tokens`、`request_config_sha256`；`llm/llm_request_config.json` 冻结实际请求配置（不含密钥值）。
- 本轮只做离线整改与反例测试，**未调用付费模型**；真实实验需用户另行授权。

## 口径

- A 组：确定性规则解析，不调用模型。
- B 组：LLM 需求理解 + 同一 `requirement_from_mapping` / `DecisionEngine` / `DesignPlan`。
- 2026-12-11 真实轮 B 组为 `deepseek-v4.1-flash`；此前 Mock 结果只验证流程和评分器，不能证明真实 LLM 增益。
- 不把 ASDA 实验与 3D-ViTac E01/E02 混算。
