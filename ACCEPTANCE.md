# ASDA 立项目标验收表（研发执行版）

本节对应已获审核通过的 ASDA 立项目标。下文 V0.1–V0.2.3 的历史验收原样保留，不将历史 EDA 通过等同于本项目最终验收。范围：阵列感知采集硬件、两层 PCB；以真实科研实验驱动研发。

| 编号 | 立项目标 | 验收判据与证据 | 当前状态 |
|---|---|---|---|
| G01 | 自然语言需求与约束 | 从自然语言提取阵列规模、功能、性能、成本与板框等约束；缺失或冲突时提示补充或拒绝；保留输入、结构化输出与校验记录 | 部分：V0.5.0-A 已把自然语言接入 Requirement/决策/DesignPlan，缺失参数返回 `needs_confirmation`；仍不支持开放域需求与多轮自主澄清 |
| G02 | 多架构决策 | 至少展示同一阵列尺寸在不同工程约束下选择不同主控/采集拓扑的案例；记录候选、选择依据、拒绝理由与规则校验，不能仅改尺寸 | 部分：V0.4.1/V0.5.0-A 有需求案例、2 个可选拓扑、预算/宿主/缺失参数/未实现拓扑四类正确阻塞；CD4067/TIA 仍为候选 |
| G03 | 真实 EDA 工程生成 | CLI 实际生成可打开、可编辑的两层原理图与 PCB 工程，导出 BOM、网表及验证记录；禁止 Mock 冒充实机 | Nano 基线已通过历史验收；新增架构待独立验证 |
| G04 | 工程验证 | 目标与实际网表零差异，布线完整、PCB DRC 无未解决违规、逐网单岛、无跨网短路或游离铜，独立重开一致；记录规则覆盖与限制 | Nano 基线已有历史证据；其他架构待验证 |
| G05 | 异常与增量改版 | 演示非法输入、器件不兼容、约束冲突或工程检查失败的诊断；至少展示需求变更后的受控改版、保留未变约束及复验记录；无法满足时明确失败 | 部分：V0.5.0-A 有有限次、用户显式 overrides 的纠错循环和失败关闭；无自主试错或自动改版 |
| G06 | 实物与制造准备 | 完成真实阵列采集硬件验证，留存测量条件、原始数据与修订依据；结合电气、机械、工艺约束审查两层候选板，制造放行需人工确认 | 待实测；不宣称量产能力 |
| G07 | 三个可复现案例 | 至少三个可运行案例，覆盖不同设计约束，计划经济型分压、进阶型单路 TIA、高性能多通道模拟前端；具体第三架构与性能阈值经实验和可行性确认，未验证的能力不得标为通过 | 当前三种 Nano 尺寸仅为回归案例，不替代最终多架构验收 |
| G08 | 模型接入及兼容性 | 至少一家厂商在真实模型调用下通过同一版本、同组任务；记录厂商、模型版本、命令、输入、预期及实际结果。报名计划五家，不等于已通过五家 | 已按最小口径通过：2026-12-14 同一 V0.6.0-B 基线、同一 11 例冻结案例（哈希 `f66a25bae807`）、温度 0、输出上限 2048、`max_retries: 0`；5 家真实落表——`qwen3.8-flash`、`deepseek-v4.1-flash` 均 0 错误放行 / 阻断 100% / 计划 100% / 字段 88.89%；`glm-5.2-fast-preview` 81.11% / 85.71%；`qwen3.7-plus` 78.89% / 计划 75%；`kimi-k2.6` 首轮字段 91.11% 但错误放行 1 次（冲突需求 C07）；接入文本层规模冲突检测后重跑，五家错误放行均为 0，`kimi-k2.6` 该例转为 `semantic_block`；`glm-5.2-fast-preview` 两次复跑均出现 2048 token 截断，记为模型侧缺陷；`MiniMax/MiniMax-M3.1-Flash` HTTP 400 未开通，未纳入。记录见 `docs/records/2026-12-14_多模型对比结论.md`；2026-12-14 另建 17 例扩展集（`experiments/llm_v060/cases_ext.yaml`）复跑三家，`qwen3.8-flash` 与 `deepseek-v4.1-flash` 均 0 错误放行 / 阻断 12/12，`kimi-k2.6` 在“缺规模”案例上编造规模被记 1 次错误放行（详见 `docs/records/2026-12-14_扩展案例集17例对照.md`）；11 例与 17 例都只能定性；V0.7.0 用历史原始响应离线回放复核（`cost=0`），纠正 kimi 的 C16（自填规模）与 C13（超范围被记成校验错误）两例，见 `docs/records/2026-12-14_历史响应回放.md` |
| G09 | 开源与复现 | 公开仓库、中文 README、目标验收表、连续真实提交、安装与运行命令及预期结果；在全新环境核验，公开资料须经安全审查 | 基础仓库已建立；随开发持续完善 |
| G10 | 演示与提交 | 演示真实输入、设计决策、EDA 输出、需求变化/异常处理、复现及当前限制；README 与视频简介保留赛事话题 | 部分完成：README 首屏已完成 PCB 成品图与三案例拼图（`docs/images/`）、英文摘要 `README.en.md`、离线 CI 工作流 `.github/workflows/ci.yml`、脱敏决策轨迹与运行对比记录（在 V0.6.0-B 分支 `docs/records/`）；**演示视频尚未录制**；分镜稿已写入 `docs/records/2026-12-14_演示视频分镜稿.md`（六段、约 100 秒、含录制前检查清单） |

最终验收须逐项更新实际证据、日期、版本和状态；不以计划中的功能替代真实结果。精度、速度、串扰、成本等量化门槛依据实际需求及实验确定，不预设未验证指标。现有回归命令见 [README](README.md)。

---

# V0.5.0-A Agent 核心研发

验收日期 2026-12-11。范围仅 A 侧核心：剩余门禁、自然语言与领域决策集成、有限纠错、离线回归和一次自然语言驱动的真实 EDA；不新增芯片拓扑，不继续大规模开发 EPRJ3，不启动 E02、不调用付费模型、不打板/下单、不推送。

| 编号 | 项目 | 结果 | 证据 |
|---|---|---|---|
| V050-01 | 独立开发分支 | PASS | 从共同基线 `60b8cc5` 建 worktree `01_参赛仓库_wt_v050_core`，分支 `feature/v0.5.0-agent-core`；原工作区未切换 |
| V050-02 | 输出帧率门禁 | PASS | 缺失 `output_overhead_ms` 且要求 150 FPS → `needs_confirmation`，不返回 `selected`；显式 `fps_basis: scan` 才按扫描上限验收；默认评分使用 `output_fps` |
| V050-03 | 缺失板框门禁 | PASS | 缺失 `board_max_mm` → `needs_confirmation`；只有显式 `accept_default_board: true` 才使用默认 50×35 mm；禁止静默生成无板框工程 |
| V050-04 | 评分口径 | PASS | 评分使用 `digital_gpio_needed`，ADC 单独统计；默认使用完整输出 FPS；`score_inputs` 记录 `gpio_basis`、`gpio_used`、`total_signal_pins`、`performance_basis`、`fps_used`；`fps_basis=scan` 时解释与评分输入一致 |
| V050-05 | 自然语言闭环 | PASS | `agent-run`：中文需求 → `Requirement` → 参数来源确认 → 决策 → DesignPlan；旧 `parse`/`spec_from_text` 保留；LLM 仅抽取字段，不生成电气数值 |
| V050-06 | 有限纠错 | PASS | `domain/feedback.py`：最多 2 次，只接受用户显式 overrides，记录每轮需求/决策/反馈；不自动放宽硬约束、不加预算、不把失败工程标记为成功 |
| V050-07 | 离线回归 | PASS | 96 passed（V0.4.1 的 86 + 新增 10）；覆盖缺失输出开销/板框、扫描口径、数字 GPIO/输出 FPS 评分、自然语言决策、缺失参数、未知宿主、纠错上限、Mock 端到端 |
| V050-08 | 真实 EDA 闭环 | PASS | 4×4 中文需求直接生成工程：17/17 网、48 引脚、0 网表差异；215 走线/20 过孔/0 飞线；17/17 单岛、0 短路、0 游离铜；PCB DRC 0；独立重开 `matches_original=true`；65.0 s；指纹 ASDA 0.5.0 / commit `c187061` / EDA 4.1.126.e878aa07 |
| V050-09 | 工程完整性 | BLOCKED（制造导出未执行） | BOM 双源核对、原理图 DRC、工程严格格式 `strict_ok=true`；Gerber/PnP/制造 BOM 未由 A 侧导出，Codex B 制造模块未到位，J1 制造完整性未执行 |
| V050-10 | 边界 | PASS | 未启动 E02、未调用付费模型、未打板/下单、未推送 GitHub；私有知识与公开参赛代码隔离；未集成 M4/M5 |

证据根目录：`build/v050/agent/nl-4x4-final/`（本地，不随公开仓库发布）。最终真实 4×4 工程：`tactile-4x4-nano-20261211-140732-28e42bc8/`；重开：`reopen/reopen-tactile-4x4-nano-20261211-140837-749b9c81/`。完整报告见 `02_开发记录/2026-12-11_ASDA_V0.5.0-A_Agent核心研发验收报告.md`。

状态：`[证据]` 核心门禁、自然语言闭环、96 项离线测试、4×4 真实 EDA 完成；`[待确认]` 是否合入主线、8×8/16×16 真实 EDA、Codex B 制造模块与 J1 制造完整性。

---


# V0.3.0 开源复用最小集成验证

验收日期 2026-12-11。范围仅 M1–M3 与 Task 04/05；M4/M5 暂缓。V0.2.3 回归基线保留。

| 编号 | 项目 | 结果 | 证据 |
|---|---|---|---|
| V030-01 | 统一后端接口 | PASS | `ExecutionBackend`、`BackendFingerprint`、`NativeCliBackend`；`backend_fingerprint.json` 记录 ASDA 0.3.0、Git commit、Python/Node、EDA 4.1.126、超时 |
| V030-02 | 默认后端兼容 | PASS | 纯离线 `run` 仍 `mock`；`--pcb/--reopen` 未显式指定时用 `native_cli`；V0.2.3 离线 65 passed |
| V030-03 | 第三方声明 | PASS | `THIRD_PARTY_NOTICES.md`、`third_party.lock.json`；eprj3 2.2.11/MIT/commit 锁定 |
| V030-04 | 4×4 eprj3 | PASS | 17/17 网、DRC 0、143 走线/10 过孔、76 引脚网表 0 差异、重开 DRC 0；Gerber/BOM/PnP 导出 |
| V030-05 | 8×8 eprj3 | FAIL（不替换） | 23/25 网，`COL_4`/`COL_2` 未布通；DRC 1 组 Connection Error；重开 192/17/DRC 1 |
| V030-06 | 8×8 native 对照 | PASS | 271 走线/36 过孔/0 飞线/25 网单岛/DRC 0/重开一致；总耗时 63.8 s；指纹 commit `c5f4b2c` |
| V030-07 | easyeda-agent 兼容性 | BLOCKED（未改生产） | 官方文档要求 V4 4.1.60+，本机 4.1.126；manifest `~3.2.0` 为过时声明；连接器未侧载。离线 solver 6/6 |
| V030-08 | Benchmark 状态 | PASS | 入口统一为 E01 实跑 FAIL、E02 已备未启动、0 付费 |

证据根目录：`build/v030/`（本地，不随公开仓库发布）。完整报告见 `02_开发记录/2026-12-11_ASDA_V0.3.0_最小集成验证报告.md`。

---

# V0.4.0 阵列领域决策引擎

验收日期 2026-12-11。范围仅阵列领域知识、候选拓扑决策、确定性电气计算、六案例与一次真实 EDA 回归；M4/M5 暂缓。V0.3.0 为冻结基线。

| 编号 | 项目 | 结果 | 证据 |
|---|---|---|---|
| V040-01 | V0.3.0 基线冻结 | PASS | tag `v0.3.0-baseline` 指向 `0bee22c`；`BASELINE_V0.3.0.md` 记录 native/eprj3/solver 的真实状态与已知 CLI 缺陷 |
| V040-02 | 领域知识分层 | PASS | 公开 `array_knowledge.yaml`：6 source / 8 knowledge / 4 topology；详细私有知识在仓库外 `03_私有领域知识/`，公开源路径不含私有目录 |
| V040-03 | 候选拓扑决策 | PASS（GPIO 数值已被 V0.4.1 修正） | 4×4、8×8 选 `cd4051_single`；16×16 选 `cd4051_banked`；GPIO 6、3.3 V、60 FPS 三案 `blocked`；CD4067/TIA 始终 `candidate_only`。当时 16×16 记为 9 GPIO，已被 V0.4.1 更正为 10 数字 + 1 ADC = 11 信号 |
| V040-04 | 确定性电气计算 | PASS（灵敏度单位已被 V0.4.1 修正） | 4×4：2 mux / 7 GPIO / 1 连接器 / 168.0 FPS；8×8：2/7/2/42.0 FPS；16×16：4/9/4/10.50 FPS；分压 1.770–4.082 V；板框占位 64.2%/68.6%/82.1%。当时灵敏度 0.063 mV/kΩ 少乘 1e3，V0.4.1 更正为 62.652 mV/kΩ |
| V040-05 | DesignPlan 一致性 | PASS | `decide --spec specs/04x04_nano.yaml` 生成 `plan.json`；plan/decision 的 mux=2、连接器=1 一致 |
| V040-06 | 真实 EDA 回归 | PASS | 不写 `--backend`，默认解析为 `native_cli`；4×4：17/17 网、215 走线 / 20 过孔、0 飞线、DRC 0、独立重开 `matches_original=true`；运行 60.8 s；指纹 ASDA 0.4.0 / commit `75be92b` |
| V040-07 | 离线测试 | PASS | `tests/test_domain.py` 覆盖知识分层、六案例、计算值与 `--spec` 一致性；全量离线 73 passed |
| V040-08 | 私有/公开隔离 | PASS | 私有知识库移到 `03_私有领域知识/array_knowledge.yaml`；公开测试断言 source 路径不含 `01_第三代全织物传感器` |
| V040-09 | 边界 | PASS | 未启动 E02、未调用付费模型、未打板/下单、未推送；未集成 M4/M5 |

证据根目录：`build/v040/`（本地，不随公开仓库发布）。真实 4×4 工程：`build/v040/runs/4x4-native-final/tactile-4x4-nano-20261211-125847-59e7fbc2/`。

---

# V0.4.1 领域计算修复与决策执行闭环

验收日期 2026-12-11。范围仅 V0.4.0 已发现缺陷的定向修复；不新增通用 EDA 功能，不继续大规模开发 EPRJ3，保留 `native_cli` 默认后端。

| 编号 | 项目 | 结果 | 证据 |
|---|---|---|---|
| V041-01 | GPIO 计算 | PASS | 16×16 为 6 地址 + 4 INH = 10 数字 GPIO，另 1 ADC，合计 11 信号；4×16 / 16×8 为 6 + 2 = 8 数字，另 1 ADC，合计 9；8/9 可用数字 GPIO 时 16×16 blocked，10/11 时 selected；ADC 单独统计 |
| V041-02 | 灵敏度单位 | PASS | `V/Ω × 1e6 = mV/kΩ`；Vexc 5 V、Rref 10 kΩ、Rrest 18 kΩ、两开关 250 Ω 时为 62.65173467 mV/kΩ；10 bit / 5 V ADC 为 12.8311 codes/kΩ；解析导数与数值差分一致 |
| V041-03 | 输入合法性 | PASS | NaN、负建立时间、0 预算、0 参考电阻均在需求解析阶段 `DomainError`；ADC 量程/参考、正数/有限性检查保留 |
| V041-04 | 硬约束语义 | PASS | 预算 12 元跨 9–20 元 → `conditional`，不选择；9 数字 GPIO 的 16×16、未知宿主 → `blocked`；缺失 Rrest/Rpress/Rref → `needs_confirmation`，不输出电气数值 |
| V041-05 | 拓扑计算隔离 | PASS | CD4051 两拓扑使用 `divider_cd4051*` 模型；CD4067 与 Advanced TIA 标 `not_implemented`，`calculations=null`，不参与选择；CD4051 的 Ron/建立时间/5 V 限制标注了器件条件与证据边界 |
| V041-06 | 决策→DesignPlan | PASS | `pipeline.py` 以选定拓扑和有效需求为唯一输入；校验宿主、GPIO、ADC、供电、Rref、连接器、板框；旧 spec 仅交叉核对；4×4/8×8/16×16 三档一致性均 true |
| V041-07 | 不一致失败 | PASS | 4×4 需求配 8×8 spec 时 `plan_consistency.ok=false`、退出 1；blocked/conditional/needs_confirmation 不生成 plan、不启动后端 |
| V041-08 | 离线回归 | PASS | 原有 73 项 + 新增 13 项 = **86 passed**；新增覆盖 GPIO 边界、非对称阵列、灵敏度交叉、非法输入、预算/宿主/缺失参数、未实现拓扑、闭环与失败关闭 |
| V041-09 | 真实 EDA 闭环 | PASS | `decide-run` 从 4×4 需求直接生成 DesignPlan；`native_cli`：17/17 网、215 走线 / 20 过孔、0 飞线、DRC 0、独立重开 `matches_original=true`；63.5 s；指纹 ASDA 0.4.1 / EDA 4.1.126.e878aa07 |
| V041-10 | 边界 | PASS | 未启动 E02、未调用付费模型、未打板/下单、未推送 GitHub；私有知识库仍在仓库外 |

证据根目录：`build/v041/`（本地，不随公开仓库发布）。真实 4×4 工程：`build/v041/runs/4x4-decide-v041-final/tactile-4x4-nano-20261211-134255-ce7913c1/`。完整报告见 `02_开发记录/2026-12-11_ASDA_V0.4.1_领域计算修复与决策执行闭环验收报告.md`。

---

# V0.2.3 制造准备与工程整改验收

验收日期 2026-12-08。对象为 8×8 + Arduino Nano 5 V + CD4051BM96 候选演示板；4×4 与 16×16 保持 V0.2.2 状态不动。环境同下。

> 说明：文中 `99_过程留档/` 为本地私有证据归档，不随本仓库发布。公开仓库保留验收结论、判据与复现命令；证据路径仅作本地交接索引。

| 编号 | 项目 | 结果 | 证据 |
|---|---|---|---|
| T42 | 阵列接口性别 | PASS | J1/J2 改 1×8 母座 C2905417 / KH-2.54FH-1X8P-H8.5 / HDR-TH_8P-P2.54-V-F；8 针、2.54 mm、孔 1.10 mm、Pin1 方盘；与现有「母-公」杜邦线匹配 |
| T43 | 去耦布局 | PASS（几何受限） | 0.2 mm 网格穷举；C1 环路 11.328→10.914 mm，GND 9.128→8.518 mm；实际 GND 铜路径 12.015 mm，受 SOIC-16 对角引脚限制 |
| T44 | 工程格式 5 条错误 | PASS | 按官方 schema 补 `PREFERENCE.preferenceConfig` 与 4 条 `PRIMITIVE.display`；删除白名单；5 文档 error=0 |
| T45 | 电气审查 | PASS | U1/U2 电源/INH/A/B/C/COM 逐脚核对；通道与 CD4051 数据手册一致；25 网 / 64 引脚无悬空输入 |
| T46 | 机械装配核对 | 标称 PASS / 实测 BLOCKED | 2.54 / 15.24 / 43.2×18 / USB 16×10 禁布 / 板边 0.5 / 间隙 0.25；实物高度与插拔力未测 |
| T47 | 原理图 DRC 与网表 | PASS | 0 违规；25 网、64 引脚、0 差异 |
| T48 | PCB DRC 与连通 | PASS | 271 走线 / 36 过孔 / 0 飞线；DRC 8 类全 0；25/25 单岛；短路 0；游离铜 0 |
| T49 | 保存与独立重开 | PASS | 271/36/0，DRC passed，`matches_original=true` |
| T50 | 严格格式复验 | PASS | `ok=true, strict_ok=true`；仅余 warning/info，无 error |
| T51 | 回归与 BOM | PASS | 离线 60 passed；全量 63 passed（164.19 s）；BOM 5 行均含 LCSC/MPN/封装 |

证据：`99_过程留档/V0.2.3/8x8实测/tactile-8x8-nano-20261208-224958-6062eb33/`；对照图 `99_过程留档/V0.2.3/对比/V0.2.3_布局对比.png`。

# V0.2.2 自动布局布线验收

验收日期 2026-12-08。环境为嘉立创EDA专业版 4.1.126.e878aa07 半离线模式、CPython 3.12 和 PowerShell 7.6.4。三案均从 YAML 新生成，经布局优化后用官方自动布线引擎布线，再由本项目独立判定几何连通性与 DRC，最后以单独会话重开归档工程复验。

| 编号 | 项目 | 结果 | 证据 |
|---|---|---|---|
| T30 | 布线 API 验证 | PASS | 独立工程真实创建走线、过孔并验证网络连通与飞线变化，参数与返回见 `99_过程留档/V0.2.2/API探测/原始返回/` |
| T31 | 布线规划 | PASS | `route.routing_plan` / `route.route_attempts` 统一生成分类、优先级、铜层方向与四级重试，三案同源无分支 |
| T32 | 8×8 自动布线 | PASS | 260 走线、34 过孔、飞线 39→0，25 个网络全部单岛连通 |
| T33 | 4×4 自动布线 | PASS | 214 走线、21 过孔、飞线 31→0，17 个网络全部单岛连通 |
| T34 | 16×16 自动布线 | PASS | 635 走线、125 过孔、飞线 83→0，45 个网络全部单岛连通 |
| T35 | 网络完整性 | PASS | 三案缺失、额外、错误连接均为 0；跨网接触与无网络铜均为 0 |
| T36 | 剩余飞线 | PASS | 0 / 0 / 0 |
| T37 | PCB DRC | PASS | 三案 state=passed、totalCount=0；无短路、开路、间距违规 |
| T38 | 模拟与供电布局 | PASS | 去耦电容到 VDD 焊盘 4.13→2.2 mm；ADC 与地址/控制网络分类隔离；`pcb_layout.json` ok |
| T39 | 工程保存与重开 | PASS | 磁盘 `.epcb2` 中 LINE/VIA 数与编辑器一致；重开复算走线、过孔、飞线、连通性与 `matches_original` 全一致 |
| T40 | 异常处理 | PASS | identity 竞态、缺 boardId、缺生成报告三类故障均诊断退出并留档，不静默通过 |
| T41 | 回归测试 | PASS | 完整 62 项通过（V0.2.1 的 52 项 + 10 项新增：几何连通、短路、游离铜、过孔跨层、DRC 语义、重试阶梯度、归档兜底等），其中离线 59 项、真实 EDA 链路 3 项 |

三案实测目录：`99_过程留档/V0.2.2/三案实测/tactile-4x4-nano-20261208-214434-d99d7fc3`、`tactile-8x8-nano-20261208-214218-4f5f8450`、`tactile-16x16-nano-20261208-214622-25173239`。每案包含布线前后截图、铜箔数据、连通性报告、DRC 原始报告、尝试记录、落盘核对、重开报告与完整回归日志。

V0.2.2 阶段这 5 条 PCB 显示元数据缺项仍按历史记录保留：`project_format.json` 保留原始严格结果，`strict_ok=false`，仅当差异正好等于这五条时允许继续板级验收。V0.2.3 已按官方 schema 在真实文件中补齐并删除该例外逻辑，严格校验为 0 error。

# V0.2.1 PCB 工程验收

验收环境为嘉立创EDA专业版 4.1.126.e878aa07 半离线模式、CPython 3.12.14 和 PowerShell 7.7.0。三案均从 YAML 新生成，以单独会话重新打开归档的 EPRJ3。

| 编号 | 项目 | 结果 | 证据 |
|---|---|---|---|
| T18 | PCB API 探测 | PASS | 独立工程的 Board、PCB 激活、非交互导入、焊盘、板框、层设置、坐标、网络、保存、渲染和独立重开均有真实返回 |
| T19 | 原理图与 Board 关联 | PASS | 三案按实体 UUID 绑定，工程清单与活动 PCB、原理图的 UUID 一致 |
| T20 | 器件同步 | PASS | 8／9／19，缺失、额外及重复器件均为 0 |
| T21 | 封装与焊盘映射 | PASS | 料号、型号、封装和焊盘编号通过核对，实际焊盘 76／84／144，逐脚核对 NC |
| T22 | PCB 网络 | PASS | 17／25／45 个网络，48／64／128 个已分配焊盘，网络与端点差异均为 0 |
| T23 | 板框与铜层 | PASS | 45×30／50×35／65×45 mm，均为闭合矩形、2 铜层。补测 4×4 四铜层保存和重开 |
| T24 | Nano 机械约束 | PASS | 两排各 15 个通孔，2.54 mm 针距、15.24 mm 排距，逐针核查。JH1 模拟排在下、JH2 数字排在上，1 脚靠左侧 USB |
| T25 | 初始布局 | PASS | 三案包围盒无重叠或越界，最小板边距 0.50 mm、器件包围盒最小间距约 0.258 mm，去耦供电焊盘间距约 4.13 mm |
| T26 | 保存和独立重开 | PASS | 三案磁盘位姿核对通过，重开的 Board、器件、坐标、焊盘、网络、板框及层数均通过复核 |
| T27 | PCB DRC | PASS | 未解释违规 0／0／0。未布线 DRC 提示 48／64／128，实际飞线 31／39／83。重开重复检查相同 |
| T28 | 回归 | PASS | 52 项通过，含原 47 项和 5 项新增 PCB 检查。真实 PCB 验收单独执行 |
| T29 | 异常处理 | PASS | 42 mm 过窄板框及错误封装配置均退出 1 并留档。游离 PCB 同步探针返回 false，器件 0 |

`No Connection` 只有对应的真实焊盘属于实际飞线网络时才作未布线提示。板级 DRC 原始结果和飞线分开保存，DRC 规则启用状态与等级沿用编辑器设置。T24 和 T25 为标称几何校验，实物安装和线缆插拔仍待验证。经典 Nano A000005 采用 Mini-B、2×15 针的机械基准。 [Arduino Nano 机械图](https://docs.arduino.cc/resources/datasheets/A000005-datasheet.pdf) [Nano 官方引脚图](https://docs.arduino.cc/resources/pinouts/A000005-full-pinout.pdf)

4.1.126 原生生成的三份目标 PCB 中，严格格式检查各报 5 条显示元数据缺项。具体为 `PREFERENCE.preferenceConfig` 以及 DRC、PROHIBITEDREGION、BOARDSHAPE、PARTITION 四类视图记录的 `display`。`project_format.json` 保留原始错误等级并标明 `strict_ok=false`。仅当目标 PCB 的全部校验差异正好匹配这五条时，允许继续板级数据核对和独立重开，其余格式错误仍判失败。这个结果支持进入 V0.2.2 的自动布局布线开发。制造验收另行执行。

证据索引位于赛事项目 `99_过程留档/V0.2.1/README.md`。复现命令见 [README](README.md)。

# V0.1.1 验收修复

验收日期 2026-12-08。真实环境为嘉立创EDA专业版 4.1.126.e878aa07 半离线模式，桥接版本匹配。

| 编号 | 判定条件 | 实测结果 |
|---|---|---|
| T10 | 4×4、8×8、16×16 独立重开 | 通过。三套 V0.1 工程副本均重开，8×8 在同一路径用无头与可见会话复验 |
| T11 | 新目录三轮生成并重开 | 通过。三轮 9/9，各用独立 EPRJ3 和新会话 |
| T12 | 重开后真实网表零差异 | 通过。每轮 4×4 为 17 网络 / 48 连接，8×8 为 25 / 64，16×16 为 45 / 128 |
| T13 | 重开后原理图 DRC | 通过。九次均 0 error、0 fatalError、0 warn |
| T14 | 重建项目环境 | 通过。CPython 3.12.14、PowerShell 7.7.0。默认 .venv 和中文、空格、# 路径中的新环境均通过 doctor，后者另跑 44 项离线测试 |
| T15 | 全量 pytest | 通过。47 项含 3 项真实 EDA 生成与重开、6 项新增回归，退出 0 |
| T16 | 仓库清理 | 通过。确认旧 CLI 探针占用后保留诊断输出，移走遗留目录，工作区交付时无未跟踪临时文件 |
| T17 | 文档和证据 | 通过。正式九次复验、历史失败诊断、环境初始化和回归各自保留日志与命令 |

原有 8×8 归档与独立验收副本逐文件一致。原失败表现来自渲染器和工程树尚未就绪时读取默认工程。CLI 返回会话 ID 后，记录中仍可见 `notLoaded` 到 `loading` 的过程。修复以实际归档路径等待工程树，使用 EPRJ3 清单图页 UUID 打开并激活目标页，再核对身份、等待画布和重新执行网表、DRC。重开的工程 UUID 由客户端重新分配，可与生成时不同。历史证据与新发布证据在竞赛项目的 `99_过程留档/V0.1/` 及 `99_过程留档/V0.1.1/`。复现见 [README](README.md)。

原理图网表可交接给 V0.2。PCB 关联和导出，以及实物装配、采样时序和串扰，须在后续阶段独立验证。

## V0.1 基线验收

验收日期 2026-12-08。真实链路使用嘉立创EDA专业版 4.1.126.e878aa07 半离线模式。

| 编号 | 判定标准 | 实测结果 |
|---|---|---|
| T0 | CLI 已连接且桥接版本匹配 | 通过，`connected=true`，`versionMatch=true` |
| T1 | 4×4 真实生成并回读 | 通过，8 个器件、17 个网络、48 个连接，差异 0 |
| T2 | 8×8 真实生成并回读 | 通过，9 个器件、25 个网络、64 个连接，差异 0 |
| T3 | 16×16 真实生成并回读 | 通过，19 个器件、45 个网络、128 个连接，差异 0 |
| T4 | 非法输入给出具体原因 | 通过，32 行在规格阶段被拒绝，退出码 2 |
| T5 | 库搜索返回错误候选时拒绝 | 通过，C1591 与要求的 CD4051BM96 型号及封装不匹配，放置前失败，退出码 1 |
| T6 | 真实原理图 0 error / fatalError，解释警告 | 通过，三案例最终均为 0 error / fatalError / warn |
| T7 | 工程源文件严格格式检查 0 error | 通过，三案例各验证 4 份记录流。提示见下文 |
| T8 | 同规格产生独立工程并保持相同连接 | 通过，三案独立复跑，工程 UUID 与归档名不同；真实网表、EDA BOM、引脚表一致，首轮 24 个文件哈希相符 |
| T9 | 执行完整测试套件 | 通过，41 项（含 3 项真实 EDA），Mock 三案例另跑 3/3 |

## 判定细节

- 网表比对覆盖缺失、额外、重复网络或引脚。每条阵列电极网包含对应 CD4051 通道及接口引脚。真实 Protel2 和 EDA BOM 的料号、型号、封装及 BOM 数量均与计划一致。
- 16×16 的行列地址相互独立。每颗扩展组芯片独立控制 INH，硬件上拉保证复位默认断开。规划测试逐个验证电极寻址、COM 归属、独立使能和上拉。原理图验证范围不含模拟采样、固件时序和实物。
- `ATTRMATCHCODE` 为器件标准化规则。受控对照中原 C14663 引发警告，三颗对照电容未触发。使用同规格 C30926 后，正式三案重新运行完整 DRC，未调整任何规则的启用状态或等级。
- 当前编辑器生成的 2 个原理图页、1 个空白 PCB 和 1 个空白面板，每个记录流均有 1 条 `COMPANION_MISSING`，表示缺少可由编辑器提供默认配置的 CANVAS。两个原理图页和空白 PCB 各有 1 条 `REF_UNVERIFIABLE` 信息，表示单文件模式看不到其他文档的引用目标。生成图页的归属由 EPRJ3 清单核对。各案例合计 0 错误、4 警告、3 信息，原始明细全量保留。
- 运行证据在竞赛项目的 `99_过程留档/V0.1/`。原理图渲染、真实报表和失败返回均可查阅。复现命令见 [README](README.md)。

V0.1 通过的范围是原理图生成。PCB 文档为编辑器模板，PCB 布局布线、制造资料和实物验证单列到后续版本。

---

# V0.6.0-A 16×16 工程闭环与设计审查

验收日期 2026-12-11。分支 `feature/v0.6.0-engineering`，基线 `982b01b`，最终制造包绑定 `154e14e`。仅使用现有 Nano + CD4051 分组扩展架构，不引入新拓扑。

| 编号 | 项目 | 结果 | 证据 |
|---|---|---|---|
| V060-01 | 16×16 自然语言闭环 | PASS | 需求→`selected`/`cd4051_banked`→DesignPlan：19 器件/45 网/128 引脚 |
| V060-02 | 真实原理图/PCB | PASS | 65×45 mm 两层板；原理图 DRC 0；工程严格格式 `strict_ok=true` |
| V060-03 | 网表 | PASS | expected/actual 45 网、128 引脚，errors=[] |
| V060-04 | 布线 | PASS | 786 走线 / 145 过孔 / 0 飞线，总长 1957.23 mm，线宽 0.254 mm |
| V060-05 | 连通与 DRC | PASS | 45/45 网单岛，0 短路/悬空/游离铜；PCB DRC 0 |
| V060-06 | 独立重开 | PASS | `matches_original=true`，786/145/0；重开 DRC 0 |
| V060-07 | 制造包 | PASS | Gerber 13 条目/10 层/CRC ok；2 个钻孔 207+145 孔；BOM/PnP 19 位号；Protel2/.enet 128 引脚一致 |
| V060-08 | 包完整性 | PASS | `verify_package` ok，7 文件 144,016 B；SHA-256 `c68d785e...74aa3e7`；`pending_human_review`，未放行 |
| V060-09 | 审查处置 | PASS | 4×4 30 / 8×8 22 / 16×16 20 条 P2 全部归类；0 工具误报、0 电气风险；R005/R026 补传后执行 |
| V060-10 | 失败关闭 | PASS | 缺失 DRC/重开/飞线/连通字段一律失败；新增 5 项测试；全量 137 passed |
| V060-11 | 边界 | PASS | 未启动 E02、未调用付费模型、未打板/下单、未自动放行、未推送 GitHub |

制造包与 16×16 工程均为本地 `build/v060/16x16/final/` 证据，不随公开仓库发布。审查逐项处置见 `docs/review_disposition_v060.md`。
# V0.7.0 唯一候选集成线（2026-12-14 晚）

集成基线 `d623e5b`（V0.6.3），分支 `feature/v0.7.0-integration`。目的只有一个：把已验收的工程线 V0.6.1～V0.6.3 与今日的提交物料（扩展案例集、真实多模型实验、离线回放、账本对账、README 图、英文 README、CI、演示分镜）合成唯一候选，消除“新支线基于旧版 V0.4.0、且旧 HTTP 入口可绕过付费门禁”这两个验收问题。

| 编号 | 项目 | 结果 | 证据 |
|---|---|---|---|
| V070-01 | 集成分支拓扑 | PASS | 从 `d623e5b` 起 `feature/v0.7.0-integration`；先合 `ccc462d`（`60cc2b7`），再合 `e5ab33d`；V0.6.1～V0.6.3 与制造追溯全部保留 |
| V070-02 | 冲突处理 | PASS | 5 处冲突全部按“保留 V0.6.3 实现 + 接入今日新增”解决；未用旧实现覆盖新实现，未删除已通过测试 |
| V070-03 | 付费门禁绕过 | PASS | `UrllibTransport` 必须绑定 `LLMGate` 且只在受控窗口内可发请求；新增 6 条负例（裸构造 / 非 gate / 窗口外 / 未授权 / 无账本 / mock 不暴露 HTTP） |
| V070-04 | 判定守卫 | PASS | 原文无阵列规模而模型自填规模 → `needs_confirmation`；原文明确超 2–16 → `blocked`；反例测试 `tests/test_missing_size_guard_v070.py` |
| V070-05 | 历史响应离线回放 | PASS | `scripts/replay_llm_runs.py`，`cost=0`：三家历史原始响应重跑判定层，kimi 的 C16/C13 两例被纠正，其余无回归 |
| V070-06 | 账本对账 | PASS | `scripts/reconcile_llm_costs.py`：31 个 run 目录（27 真实 + 4 mock）、458 条调用；账本 2.935354 元、日志 2.465722 元、差额 0.469632 元，29 条金额不等全部为失败调用按预留 commit |
| V070-07 | 报告一致性 | PASS | 17 例报告 A 组基线由 `ext_mock2` 数字恢复为 `fin_*` 原始 85/108、11/12、fs=1；新增“分母 108 → 56”口径说明 |
| V070-08 | 全量离线回归 | PASS | `PYTHONPATH=src`、`LCEDA_CLI` 指向不存在路径（模拟无 EDA 会话）下 **236 passed / 6 skipped** |
| V070-09 | 边界 | PASS | 未新增付费调用、未启动 E02、未重跑真实 EDA 布线、未打板/下单、未推送 GitHub、未扩展新功能 |

公开仓库不包含 `build/`、账本原始 JSON 与调用日志；对账与回放的输入路径写在两份记录正文里，本机可复算。

# V0.7.0 最终验收收口（2026-12-14 深夜，离线冻结）

基线 `37b4b32`。ChatGPT 独立环境验收 238 passed / 1 skipped；本机独立复跑 **240 passed / 6 skipped**（差异只在 skip 口径，见 V071-07）。本节只做收口，不扩展功能。

| 编号 | 项目 | 结果 | 证据 |
|---|---|---|---|
| V071-01 | 完整流程回放模式 | PASS | `scripts/replay_llm_runs.py --mode full`：用历史响应依次执行现行 `preflight` → `source_guard` → 决策 → 计划；与 `--mode decision`（只跑判定层）分两节报告，不合并、不取平均 |
| V071-02 | 回放局限如实记录 | PASS | 历史 `raw` 是来源审计**之后**的版本（网关未保存原始响应），full 模式等于审计施加两次。C01 的 `fps_basis` 因此稳定落进待确认，计划 4/5；报告写明这是回放假象，不是模型错误，也不是回归 |
| V071-03 | C01 缺 `fps_basis` 分类核实 | PASS（记录不改） | `SYSTEM_PROMPT_REQUIREMENT` 的 constraints schema 不含 `fps_basis`/`require_evidence`/`mechanical_hard`，这三个只由规则从原文派生；模型“缺”它们是必然。判定为伪待确认，属评分口径问题。修改需动提示词并重跑付费实验，超出离线收口边界，故本轮只记录 |
| V071-04 | C16 缺规模分类修正确认 | PASS（已修） | 原文未给规模时：模型省略 `array` → 合规省略，判 `needs_confirmation`；模型自填 → 剔除并留痕（`removed_fields` 记 `user_text_absent`），判 `needs_confirmation`，编造值不进 Requirement。原文给了规模而模型漏掉/给错 → 仍抛 `SourceGuardError` / 阻断。反例 `tests/test_array_absence_policy_v070.py` 4 例 |
| V071-05 | 待确认计数口径 | PASS（已修） | 旧代码“缺规模”分支 `decision_status=needs_confirmation` 却把 `outcome` 记成 `semantic_block`，`confirmation_correct` 按 `outcome` 统计，恒少算一例（3/4）。改为 outcome 跟随状态；规则解析器 `_classify_rule_error` 同改 |
| V071-06 | 三家模型复测核对 | PASS | 判定层回放：三家均 55/56 字段、7/7 硬阻断、4/4 待确认、0 错误放行、5/5 计划；kimi 的 C13 `validation_error→blocked`、C16 `selected→needs_confirmation` 被纠正，qwen/dsv 零变化。完整流程回放：同前三项，计划 4/5、误阻断 1（原因仅 C01 伪待确认） |
| V071-07 | 全量离线回归 | PASS | `PYTHONPATH=src`、`LCEDA_CLI` 指向不存在路径：**240 passed / 6 skipped**，0 failed。6 个 skip 是需要真实 EDA 会话/串口的用例，离线不可执行，不是失败 |
| V071-08 | 负面实验结论保留 | PASS | 17 例上规则基线 100%（56/56）已不低于三家模型 98.21%（55/56）；模型唯一失分字段 `fps_basis` 属提示词未定义。**无法证明 LLM 在本案例集有增量价值**的科学结论写入回放记录、17 例记录与本表，未因集成完成而删除 |
| V071-09 | 边界与冻结 | PASS | 无新增付费调用、未启动 E02、未重跑真实 EDA 布线、未打板/下单、未推送 GitHub、未新增功能。离线工具链冻结于本次本地提交（见文末冻结行） |

冻结说明：本轮之后不再对 V0.7.0 离线工具链做功能改动；后续如需改动，先解冻并在新记录中列明理由、影响面与回归命令。唯一候选分支为 `feature/v0.7.0-integration`，其余分支仅作证据。


**冻结行（2026-12-14 深夜）**：代码冻结于 `b66ac40`（本节定稿另有一次文档提交）；配套文档提交在 `#1` 仓库 `f4b613a`；离线回归 240 passed / 6 skipped（0 failed）。本节之后对 V0.7.0 离线工具链的任何改动，须先在本表新增“解冻”条目并写明理由、影响面与回归命令。

# C01 参赛合规终审解冻条目（2026-12-29）

解冻理由：C01-ASDA-SUBMISSION-R01 在公开仓库干净克隆中复现 README 测试命令时，两处合规阻塞被实测发现，仅做最小修复，不新增功能：
① `tests/test_e02_gate_v060.py` 依赖私有基准文件 `03_基准实验/Benchmark_01_3DViTac`，公开克隆缺这些文件时 2 项用例失败（2 failed / 238 passed / 6 skipped）；现改为基准目录存在时才执行，否则带原因条件跳过，门禁逻辑与断言本身未改。
② 公开仓库文本脱敏：`experiments/llm_v060/llm_real_deepseek_v41_flash.yaml` 中的本机绝对路径账本与账号专属工作空间端点、`BASELINE_V0.3.0.md` 中的本机绝对路径 `cd` 命令；README 测试基线数字同步为实测值。

影响面：`tests/test_e02_gate_v060.py`、`experiments/llm_v060/llm_real_deepseek_v41_flash.yaml`、`BASELINE_V0.3.0.md`、`README.md`、本表；未改 `src/` 运行逻辑，未新增功能，未新增付费调用，未运行真实 EDA。

回归命令（公开仓库干净克隆，CPython 3.12 全新 venv）：
`pwsh -File scripts/setup.ps1` → `pwsh -File scripts/test.ps1 -Offline -Arguments @('-q')` → `python -X utf8 -m pytest -q`

回归结果（2026-12-29 实测，公开克隆 + 全新 venv）：离线脚本 **238 passed / 5 skipped / 0 failed**；全量 pytest 在无 EDA 会话时 **238 passed / 8 skipped / 0 failed**，在本机已连接嘉立创EDA专业版 4.1.128 会话时 3 项真实原理图用例实际运行并通过（**241 passed / 5 skipped / 0 failed**，216.03 s）。私有完整环境保留的 2 项 E02 用例照旧执行。

后续脱敏（2026-12-29，同一解冻条目）：`src/arrayboard/llm.py` 的 `CONFIRMED_BASE_URLS["bailian"]` 移除账号专属工作空间端点，仅保留公共兼容端点 `https://dashscope.aliyuncs.com/compatible-mode/v1`；`tests/test_llm_v060.py` 对应 3 处测试同步改为公共端点与未确认示例域名，未放宽任何门禁。
详见 `../../05_宣传与参赛资料/C01_ASDA参赛合规终审报告.md`。

R02-A 解冻增量（2026-12-29 晚，同一解冻条目）：① 版本元数据统一为 `0.7.0`（`pyproject.toml`、`src/arrayboard/__init__.py`，README 环境说明补充）；② `src/arrayboard/llm_eval.py` 的 `_run_rules`/`_run_llm`/`run_experiment` 增加可注入计时器（默认 `time.perf_counter` 不变，仅测试注入步进时钟），修复 `tests/test_llm_v060.py::test_mock_experiment_is_offline_and_reports_gap` 依赖真实墙钟排序的偶发失败。理由：发布前消除版本自述不一致与 CI 偶发红灯；影响面仅版本字符串与计时注入，不改变判定、门禁与统计口径；回归：该用例连续 20 次、相关测试、全量离线测试与隔离克隆回归见 `05_宣传与参赛资料/C01_ASDA_R02-A发布前安全与稳定性验收报告.md`。

R02-B CI 最小修复（2026-12-29 晚，同一解冻条目）：GitHub Actions 首轮在 Linux/Python 3.12.16 上 `tests/test_manufacturing.py::test_tampered_zip_is_detected` 因 `zipfile.testzip()` 抛 `zlib.error: invalid distance too far back` 未捕获而失败；仅在 `src/arrayboard/manufacturing/package.py` 的 `verify_package` 异常元组增加 `zlib.error`（附说明注释），不改变完整性判定逻辑。影响面 1 个源文件；回归见 R02-B 验收报告。
