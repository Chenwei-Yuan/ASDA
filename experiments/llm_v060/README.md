# V0.6.0-B LLM 实验目录

本目录只放对照实验的冻结输入、Mock 配置和预算/门禁文档；真实付费调用必须另行授权。

## 文件

| 文件 | 说明 |
|---|---|
| `cases.yaml` | 11 个冻结案例、期望字段、Mock 响应；真实实验也使用同一份案例 |
| `llm_mock_v060.yaml` | Mock provider，无密钥，预算 0 |
| `budget_plan.md` | 按冻结案例估算的付费预算建议 |
| `go_no_go.md` | 付费 LLM 实验与 E02 的 GO/NO-GO 清单 |
| `providers/*.example.yaml` | 两家 provider 的模板（无密钥、`allow_paid: false`，误跑会被门禁拒绝） |
| `multimodel_plan.md` | 多模型对比矩阵、执行顺序与当前状态（真实数据尚未产生） |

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

## 真实实验（本轮不执行）

必须同时满足：

1. 用户明确批准模型、provider、预算和试次窗口；
2. 另建真实配置，`provider` 为 `openai` 或 `bailian`，`allow_paid: true`，`budget_yuan > 0`，单价按实际合同填写；
3. 密钥只放在 `api_key_env` 指向的环境变量，不写入仓库、聊天或命令历史；
4. 使用冻结的 `cases.yaml` 和同一 prompt；不得把 `expected`/`mock_response` 发给模型；
5. 使用独立 `--out` 目录，账本初始为空；
6. 显式传入 `--mode real --i-know-this-costs-money`。

```powershell
python -m arrayboard.llm_eval `
  --config <真实配置>.yaml `
  --mode real `
  --out build\v060\llm_eval\real `
  --i-know-this-costs-money
```

真实运行前先确认 `llm_preflight.json` 全部 `ok`；任何预算不足、缺少密钥、协议错误都应停止，不降低门禁换取通过。

## 口径

- A 组：确定性规则解析，不调用模型。
- B 组：LLM 需求理解 + 同一 `requirement_from_mapping` / `DecisionEngine` / `DesignPlan`。
- 本轮 B 组为冻结 Mock；只能验证流程和评分器，不能证明真实 LLM 增益。
- 不把 ASDA 实验与 3D-ViTac E01/E02 混算。
