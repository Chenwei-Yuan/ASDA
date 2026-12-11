# V0.6.0 首次真实 LLM 实验 GO / NO-GO

2026-12-11｜**本轮真实实验：GO，已完成；第二轮：NO-GO（未授权）；E02：NO-GO。**

## 1. 本轮已完成

- [x] 用户明确批准模型 `deepseek-v4.1-flash`、provider 百炼、11 个冻结案例、1 轮、累计上限 0.50 元。
- [x] 精确白名单放行模型与 E01 工作空间 compatible-mode 端点，未放开任意模型/域名。
- [x] 密钥仅通过 `DASHSCOPE_API_KEY` 环境变量提供；证据只记录 `api_key_present=true`。
- [x] 配置固定账本：`02_开发记录/证据_2026-12-11_V0.6.0-LLM-REAL/budget_ledger.json`。
- [x] 首例 C01 单独执行并核验 `HTTP 200`、`usage.source=api`、费用结算，再执行 C02–C11；C01 未重复调用。
- [x] 真实调用 11 次，全部 `HTTP 200`/`status=ok`；0 重试、0 网络/协议/预算/门禁异常。
- [x] 累计 7,077 Token；本地计费 0.021642 元；账本期末 `reserved=0`。
- [x] 请求体不含 `expected`、`mock_response` 或内部评分资料。
- [x] 全量离线测试 178 passed, 2 skipped；skip 仍为官方 `schematic-review` 未安装。
- [x] 未启动 E02、未运行真实 EDA、未打板、未下单、未推送 GitHub。

**结果：**

- A 规则：字段 0.6889，语义阻断 0.7143，错误放行 2，规划完成率 0.5。
- B 真实 LLM：字段 0.8889，语义阻断 1.0，错误放行 0，规划完成率 1.0。
- 仅 selected 案例字段：A 1.0，B 0.9808。

## 2. 本轮暴露的阻断项（第二轮前必须处理）

- [ ] C01 漏掉显式 `fps_basis=scan`。
- [ ] C01 补造未要求的宿主字段 `logic_v`、`adc_bits`、`adc_vref`、`adc_pin`。
- [ ] C11 补造未要求的 `pitch_mm=5`。
- [ ] 调用日志未保存 `finish_reason` 与 reasoning token 明细；本轮以 JSON 完整、completion 远低于 2048 判断未截断，但观测不完整。
- [ ] 只做 1 轮，没有稳定性重复；不能据此宣称模型已收敛。

**第二轮结论：NO-GO。** 需先收紧“只输出显式字段”的提示词/字段白名单校验，补齐 `finish_reason` 记录，并由用户再次明确授权预算与轮次。

## 3. E02

- [x] 只读复核通过：配置/任务书/测试存在，`trials/E02` 不存在。
- [x] 本轮未启动 E02、未创建试次、未发请求。
- [ ] 用户尚未批准 E02 ≤10 元预算与试次窗口。

**E02 结论：NO-GO（只差预算/窗口批准）。**

## 4. 统计边界

- 本轮 ASDA 需求理解实验：`deepseek-v4.1-flash`、11 个冻结案例、`enable_thinking=false`、`max_output_tokens=2048`、单价 2/8。
- E02 是 3D-ViTac 独立 PCB 基准，使用独立预算/账本；不得与 ASDA 需求理解结果混算。
- E01 历史结果、E01 账本不得作为 E02 或本轮 ASDA 结论。
- Mock 结果不是真实 LLM 增益；本轮真实结果只对冻结配置和案例有效。

## 5. V0.6.1 离线整改状态

- [x] 模型字段来源校验：无原文支撑字段剔除并记录。
- [x] 矛盾阵列、不支持宿主/架构、显式 `fps_basis=scan` 遗漏均确定性失败关闭。
- [x] `fabricated_fields` 覆盖所有被剔除/写错字段。
- [x] 字段准确率改为可行案例固定分母，另保留实际已跑案例对照。
- [x] `finish_reason` / `reasoning_tokens` / 请求配置指纹写入调用日志。
- [x] 独立反例测试 14 项；全量离线 192 passed, 2 skipped。
- [ ] **真实复测：NO-GO（未授权）**；本轮未调用付费模型，首次真实成绩仍按 V0.6.0 原始证据保留。
