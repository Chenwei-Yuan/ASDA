# 更新记录

本项目遵循语义化版本。日期为对应版本的开发完成日期；仓库提交时间以 Git 记录为准。

## 2026-12-29 — C01 参赛合规最小整改（无功能变更）

- `tests/test_e02_gate_v060.py`：E02 只读门禁测试改为在私有基准目录存在时才执行，公开仓库克隆不再因缺少私有文件而失败（条件跳过），断言与门禁逻辑未改。
- 公开仓库脱敏：`experiments/llm_v060/llm_real_deepseek_v41_flash.yaml` 的账本路径改为相对路径、专属工作空间端点改为公共兼容端点；`BASELINE_V0.3.0.md` 复现命令去掉本机绝对路径。
- 公开仓库脱敏（续）：`src/arrayboard/llm.py` 的百炼白名单移除账号专属工作空间端点，仅保留公共兼容端点；`tests/test_llm_v060.py` 对应 3 处测试改用公共端点与未确认示例域名。
- README 测试基线数字更新为实测值：公开克隆离线脚本 238 passed / 5 skipped；全量 pytest 无 EDA 会话 238 passed / 8 skipped，已连接 EDA 会话时 3 项真实原理图用例实跑通过（241 passed / 5 skipped）。
- R02-A：版本元数据统一 0.7.0；llm_eval 增加可注入计时器修复偶发耗时断言。
- R02-B CI 跨平台最小修复：`src/arrayboard/manufacturing/package.py` 的 `verify_package` 异常元组增加 `zlib.error`，修复 Linux CI（Python 3.12.16）上篡改 ZIP 时 `archive.testzip()` 抛未捕获 `zlib.error` 导致的 `test_tampered_zip_is_detected` 失败；完整性判定不变。

## 2026-12-11 — V0.5.0-A Agent 核心研发

- 新增 `agent-run`：中文需求 → Requirement → 参数来源确认 → 领域决策 → DesignPlan；旧 `parse`/`spec_from_text` 保留，LLM 仅做需求抽取。
- 修复输出帧率门禁：缺失 `output_overhead_ms` 且要求帧率时返回 `needs_confirmation`，不再用扫描上限冒充完整输出帧率；显式 `fps_basis: scan` 才允许按扫描验收。
- 修复缺失板框门禁：`board_max_mm` 缺失返回 `needs_confirmation`；只有显式 `accept_default_board: true` 才使用默认 50×35 mm。
- 评分改为使用 `digital_gpio_needed` 与完整 `output_fps`；新增 `score_inputs` 审计字段，`fps_basis=scan` 时解释与评分输入一致。
- 新增 `domain/feedback.py`：有限次、可审计纠错；最多 2 次，只接受用户显式 overrides，不自动放宽硬约束、不加预算、不把失败工程标记为成功。
- 新增 `tests/test_agent_v050.py` 10 项测试；离线回归 96 passed（V0.4.1 的 86 + 新增 10）。
- 完成一次自然语言驱动的 4×4 `native_cli` 真实闭环：17/17 网、215 走线/20 过孔、0 飞线、DRC 0、独立重开一致，65.0 s；指纹 ASDA 0.5.0 / commit `c187061`。
- 保留 `native_cli` 默认后端、EPRJ3 实验后端、V0.3.0 冻结基线和 V0.2.3 回归基线；未完成 Codex B 制造模块与 J1 制造文件完整性检查。

## 2026-12-11 — V0.4.1 领域计算修复与决策执行闭环

- 修正 GPIO 统计：16×16 为 6 地址 + 4 INH = 10 数字 GPIO，另 1 ADC，合计 11 信号；4×16 / 16×8 为 8 数字 + 1 ADC = 9。`gpio_available` 明确只统计数字 GPIO，ADC 另行校验。
- 修正灵敏度单位：`V/Ω → mV/kΩ` 改为 ×1e6；4×4 静息灵敏度 62.65173467 mV/kΩ、12.8311 codes/kΩ；新增解析导数与数值差分交叉测试。
- 新增需求输入有限性/正数/物理合法性检查；0 预算、负建立时间、NaN、0 参考电阻均拒绝。
- 新增 `conditional`、`needs_confirmation`、`not_implemented` 状态；预算跨上限不再 `selected`，缺失 Rrest/Rpress/Rref 不生成电气数值，CD4067/TIA 不参与选择。
- 新增 `domain/pipeline.py`：选定拓扑与有效需求作为 DesignPlan 唯一输入，校验宿主、GPIO、ADC、供电、Rref、连接器、板框；旧 spec 仅交叉核对，不一致返回失败。
- 新增 `decide-run`：blocked/conditional/needs_confirmation 在进入 EDA 前退出；4×4 真实 `native_cli` 闭环 17/17 网、215 走线 / 20 过孔、DRC 0、独立重开一致，60.7 s。
- 新增 07–11 需求案例与 13 项反例/边界测试；离线回归 86 passed（原 73 + 新增 13）。
- 版本升至 0.4.1；保留 `native_cli` 默认后端、EPRJ3 实验后端和 V0.3.0 冻结基线。

## 2026-12-11 — V0.4.0 阵列领域决策引擎

- 冻结 V0.3.0 基线（tag `v0.3.0-baseline`）：`native_cli` 默认真实后端、eprj3 实验后端、离线 solver 局部候选。
- 新增 `domain/knowledge.py` 与 `config/domain/array_knowledge.yaml`：四类知识分层、10 条知识、4 个拓扑、10 个来源。
- 新增 `domain/requirements.py`：需求/约束解析；`domain/electrical.py`：通道、GPIO、分压、ADC 量程、灵敏度、帧预算、电流/电平检查。
- 新增 `domain/decision.py`：硬约束过滤 + 确定性加权评分 + 选择/排除/阻塞理由；`cd4051_single`/`cd4051_banked` 可选，`cd4067_divider`/`advanced_tia` 仅为候选。
- 新增 `arrayboard decide`、`arrayboard knowledge`；新增 6 个需求案例与 `tests/test_domain.py`。
- 修复 V0.3.0 CLI 在未显式 `--backend` 时对 `--pcb/--reopen` 的默认后端校验顺序。
- 复用 `DesignPlan` + `native_cli` 完成 4×4 真实 EDA 回归；离线测试 73 passed。

## 2026-12-11 — V0.3.0 开源复用最小集成验证

- 新增 `ExecutionBackend` 协议、`BackendFingerprint` 与 `NativeCliBackend`；`native_cli` 只是 `LcedaBackend` 的适配层，既有 `RunResult` 行为不变。
- 新增 `Eprj3Backend`：DesignPlan→design.json、系统库实例化、placed-only PCB、客户端自动布线、属性注入、逐引脚网表、DRC、独立重开与 Gerber/BOM/PnP 导出。
- 4×4 eprj3：17/17 网布通、DRC 0、143 走线/10 过孔、网表 76 引脚 0 差异。
- 8×8 对照：native 25/25、271 走线/36 过孔、DRC 0、重开一致；eprj3 23/25、DRC 1 组 Connection Error。**不替换 native_cli。**
- 新增 `THIRD_PARTY_NOTICES.md`、`third_party.lock.json`；版本升至 0.3.0。
- 纯离线 `run` 仍默认 `mock`；带 `--pcb/--reopen` 时默认 `native_cli`，保留 V0.2.3 回归行为。

## 2026-12-09 — 仓库初始化复核整改

- 同步包版本至 0.2.3，保持现有代码和命令标识符不变。
- 修正 README、AGENTS 的三案完整布线与重开复现命令，区分当前回归基线与本届研发目标。
- 在 ACCEPTANCE 中补充 ASDA 立项目标验收表，历史验收原样保留；新增目标按真实完成状态记录。

## 2026-12-09 — GitHub 仓库初始化

- 建立公开仓库，保留 V0.1 → V0.2.3 的连续开发提交。
- 补全中文 README：应用场景、技术架构、已实现与未实现功能、三案例预期结果、后续计划、赛事信息。
- 新增 CHANGELOG；完善 `.gitignore`，排除虚拟环境、构建产物、EDA 工程与本地证据。
- 代码基线不变，仍为 V0.2.3。

## V0.2.3 — 2026-12-08

制造准备与工程整改，对象为 8×8 候选演示板。

- 阵列接口由 1×8 公针改为 1×8 母座，匹配现有"母-公"杜邦线。
- 去耦布局改为 0.2 mm 网格穷举，按真实几何优化 VDD-GND 回路。
- 按官方 schema 补齐工程必填元数据，移除格式校验白名单，5 份文档 error=0。
- 8×8 实测：271 走线 / 36 过孔 / 0 飞线，PCB DRC 0 违规，25 网全部单岛，独立重开一致。
- 回归：离线 60 项、全量 63 项通过。

## V0.2.2 — 2026-12-08

自动布局布线。

- 接入编辑器官方自动布线引擎，按网络类别给定优先级与层方向。
- 增加四级重试阶梯（`ultra-fast/HV` → `ultra-fast/VH` → `ultra-fast/relaxed` → `completion/classic`）。
- 布线后按真实焊盘形状与线宽重建铜箔，检查单岛连通、跨网接触与游离铜。
- 三案实测：4×4 214/21、8×8 260/34、16×16 635/125（走线/过孔），飞线 0，DRC 0，重开一致。
- 回归 62 项通过。

## V0.2.1 — 2026-12-08

PCB 工程生成。

- 新建 Board 并按实体 UUID 与原理图关联，导入器件与网络。
- 计算初始布局，核对板框、铜层、Nano 机械约束、焊盘与网络映射。
- 保存后从磁盘 `.epcb2` 核对 LINE/VIA 记录，独立会话重开复验。
- 三案 PCB DRC 未解释违规 0；回归 52 项通过。

## V0.1.1 — 2026-12-08

归档与重开修复。

- 修复工程树未就绪时读取默认工程的问题，按 EPRJ3 清单定位并激活目标图页。
- 重开时核对工程与图页身份，重新导出网表与 DRC。
- 统一项目独立 CPython 3.12 环境与 PowerShell 7 执行方式。

## V0.1 — 2026-12-08

Nano 阵列原理图生成与真实 EDA 验收。

- 从 YAML 生成 Nano + CD4051 原理图，按立创编号检索并放置器件。
- 按真实 Source 引脚坐标接线，未用脚标记 NC；导出 Protel2 网表、DRC、BOM 与渲染图。
- 4×4 / 8×8 / 16×16 三案网表差异 0，原理图 DRC 0。

## W1 — 2026-12-05

项目骨架与 Mock 闭环。

- 建立规格校验、电气规划器、网表比对、BOM 与报告链路。
- 三个 Mock 案例通过；补充 JS 语法检查与自然语言规格解析。
- 首批离线测试与证据归档。
