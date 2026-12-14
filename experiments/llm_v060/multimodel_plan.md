# 多模型对比计划（V0.6.0-B）

## 结论先行

真实对比已于 2026-12-14 跑完五家模型（同一 11 例冻结案例、同一提示词、温度 0、输出上限 2048）：

| 模型 | 字段提取 | 语义阻断 | 错误放行 | 平均耗时 | 估算成本 |
|---|---:|---:|---:|---:|---:|
| `qwen3.8-flash` | 88.89% | 100% | 0 | 12.48 s | 0.118 元 |
| `deepseek-v4.1-flash` | 88.89% | 100% | 0 | 4.78 s | 0.075 元 |
| `glm-5.2-fast-preview` | 81.11% | 85.71% | 0 | 7.57 s | 0.100 元 |
| `qwen3.7-plus` | 78.89% | 100% | 0 | 21.54 s | 0.125 元 |
| `kimi-k2.6` | 91.11% | 85.71% | **1** | 1.91 s | 0.021 元 |

`MiniMax/MiniMax-M3.1-Flash` 11 次全部 HTTP 400（`The product is not activated`），未纳入；这条不能当“识别率 0”。

两个要点：交付路径只有 `qwen3.8-flash` 与 `deepseek-v4.1-flash` 同时满足 0 错误放行 / 阻断 100% / 计划 100%；`kimi-k2.6` 字段与速度第一，但把冲突需求 C07 判成 `selected`，1 次错误放行的代价高于 3 个百分点准确率。1024 输出上限会截断 JSON 造成假失败，2048 后 DeepSeek 由 68.89% 回到 88.89%。详细见 [`docs/records/2026-12-14_多模型对比结论.md`](../../docs/records/2026-12-14_多模型对比结论.md)。

## 已有证据

| 文件 | 内容 |
|---|---|
| [`docs/records/2026-12-14_需求理解决策轨迹_脱敏.md`](../../docs/records/2026-12-14_需求理解决策轨迹_脱敏.md) | 11 个案例逐例轨迹：需求 → 解析 → 决策 → 计划 → 阻断理由，由脚本从 `result.json` 自动生成 |
| [`docs/records/2026-12-14_重复运行一致性.md`](../../docs/records/2026-12-14_重复运行一致性.md) | 同一 `cases.yaml`（哈希 `f66a25bae807`）两次独立运行，11 例判定完全一致，仅耗时抖动 |
| `scripts/export_decision_trace.py` | 轨迹导出，只读产物、不改判定 |
| `scripts/compare_llm_runs.py` | 两次及以上运行对比，输出指标表 + 逐例差异，并自动识别旧/新结果字段 |

## 对比矩阵（真实调用时按此填）

| 维度 | 单位 | 判读方式 |
|---|---|---|
| 字段提取正确率 | %（本实验 90 个字段） | 低于 90% 说明该模型不适合直接接决策引擎 |
| 语义阻断正确率 | %（7 个应阻断案例） | 漏放行的代价最高，优先看这一列 |
| 错误放行数 | 个 | 允许 0；出现 1 个即判该模型不可用于交付路径 |
| DesignPlan 完成率 | % | 能否走到可执行计划，而非只输出文字建议 |
| 平均延迟 | ms | 交互体验参考，不作为取舍主因 |
| 单次成本 | 元 | 按合同单价 × token 实算，不用估算值写结论 |

11 个案例只能做定性对照，不做统计显著性推断；要下“哪个模型更好”的结论，需要扩到 30 例以上并固定随机种子与温度 0。

## 两个 provider 模板

| 模板 | provider | 端点 | 密钥环境变量 |
|---|---|---|---|
| `providers/llm_openai.example.yaml` | `openai` | `https://api.openai.com/v1` | `OPENAI_API_KEY` |
| `providers/llm_bailian.example.yaml` | `bailian` | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `DASHSCOPE_API_KEY` |

两个模板都保持 `allow_paid: false`、`budget_yuan: 0`，误跑会被门禁拒绝，不会产生费用。真实执行顺序：

1. 复制模板、填 `model` / `price` / `budget_yuan`，`allow_paid` 改 `true`；
2. 密钥只写环境变量，不写进仓库、聊天或命令历史；
3. 先跑一次不带 `--i-know-this-costs-money` 的命令，确认 `llm_preflight.json` 全部 `ok`；
4. 再按 `README.md` 的真实实验命令，用独立 `--out` 目录执行；
5. 两家都跑完后：
   `python scripts/compare_llm_runs.py --run openai=<dir> --run bailian=<dir> --out docs/records/<日期>_多模型对比.md`。

## 尚未完成

- MiniMax 需在百炼控制台开通对应产品后再跑（当前 HTTP 400）；
- 案例扩样到 30 例以上（当前 11 例，只能定性）；
- 更多模型档位（plus / max / pro）对比，以及同一模型的多次重复以看稳定性。

## 已有证据

- `docs/records/2026-12-14_多模型对比结论.md`：三家结论、两个坑、成本口径；
- `docs/records/2026-12-14_多模型对比.md`：脚本生成的指标表与逐例差异；
- `docs/records/2026-12-14_需求理解决策轨迹_脱敏.md`：单模型 11 例逐例轨迹；
- 原始产物：`build/v060/llm_eval/real2_*`（gitignored，仅本地）。
