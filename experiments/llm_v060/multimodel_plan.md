# 多模型对比计划（V0.6.0-B）

## 结论先行

对比骨架已经就绪，**真实多模型数据还没有**：本轮没有密钥、也没有付费授权，因此没有任何一次真实 API 调用。当前能用的是两条 mock 记录（A 规则解析 vs B 冻结 Mock）和一次“同配置重跑”一致性检查。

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

- 真实密钥与预算授权（用户侧）；
- 两家模型的实跑结果与一页结论；
- 案例扩样到 30 例以上（当前 11 例，只能定性）。
