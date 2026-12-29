# ASDA（Array Sensing Design Agent）

> 阵列感知硬件研发智能体 · 嘉立创EDA「AI驱动硬件开发工具生态热身赛」参赛项目
>
> 统一参赛话题：#嘉立创EDA AI生态热身赛
>
> English summary for reviewers: [README.en.md](README.en.md)

![CI](https://github.com/Chenwei-Yuan/ASDA/actions/workflows/ci.yml/badge.svg)
![version](https://img.shields.io/badge/version-V0.7.0-blue)
![tests](https://img.shields.io/badge/pytest-238%20passed%2C%208%20skipped-brightgreen)
![license](https://img.shields.io/badge/license-MIT-green)

![ASDA 自动布线结果：4×4 → 8×8 → 16×16，均由真实 EDA 会话导出](docs/images/route_progress.gif)

*三块板都是 ASDA 在嘉立创EDA专业版里自动布局布线后的真实结果（顶层铜箔红、底层蓝）：4×4 214 走线 / 21 过孔，8×8 271 / 36，16×16 635 / 125；三案飞线 0、DRC 0 违规、全部网络单岛、独立重开一致。*

ASDA 面向阵列感知采集板（电阻式触觉阵列、传感器矩阵等）的重复性工程设计：把阵列规模、宿主板、板框和接口约束，转换为可打开、可检查、可复现的嘉立创EDA专业版工程，并以网表、DRC、铜箔连通性和独立重开结果作为交付判据。

当前仓库是 ASDA 的工程技术基线，版本 **V0.7.0**（原「阵列板 Copilot」），V0.3.0 保留为冻结基线，V0.2.3 保留为回归基线。已打通 Arduino Nano + CD4051 的 4×4、8×8、16×16 三个案例；V0.4.1 修正领域计算的 GPIO/灵敏度口径、硬约束语义，并打通“需求→决策→DesignPlan→真实 EDA”的连续闭环；V0.5.0-A 进一步打通“自然语言→Requirement→参数确认→领域决策→DesignPlan→真实 EDA”，加入有限次可审计纠错；V0.6.0-A 完成 16×16 的 Nano + CD4051 分组扩展真实闭环（786 走线 / 145 过孔 / 45 网单岛 / DRC 0 / 独立重开一致）及 4×4/8×8/16×16 审查处置；V0.6.1～V0.6.3 补齐需求草案待确认状态、来源审计与字段溯源、跨入口统一付费门禁；V0.7.0 把上述工程线与今日的扩展案例集、真实多模型实验、离线回放、账本对账和提交物料（README 图、英文 README、CI、演示分镜）合成唯一候选集成线。模型只负责需求抽取与解释，数值和拓扑选择仍由确定性代码完成；自主改版、STM32 适配和多架构规划仍在研发中。

## 1. 真实场景与工程痛点

阵列感知板的规格变化很频繁：阵列从 4×4 改到 8×8、16×16，行/列复用器数量、地址脚、INH 扩展、接插件数量、板框和布局都要跟着重算。单块板批量不大，但改版次数多，人工在 EDA 里重复操作既慢又容易留下隐患。

实际开发中主要有四类问题：

- **改一个参数，牵连一串设计。** 阵列规模决定复用器数量与地址分配，接口性别决定装配方式，板框决定布局和禁布区，任何一项改错都要整轮返工。
- **生成容易，验收难。** 脚本可以写出工程文件，但网表是否与规划一致、去耦是否真的靠近电源脚、走线是否单网单岛、保存后重开是否仍然一致，必须独立回读，不能只看"生成成功"。
- **错误发现得太晚。** 公母头选反、封装焊盘映射错位、地址脚顺序接反，往往到打样或装配时才暴露。
- **窄域约束必须说清楚。** 本届比赛限定两层 PCB。两层板在给定板框内布不通时，ASDA 应明确报告冲突，而不是输出一个看起来合格的结果。

因此 ASDA 不追求"一次生成所有板"，而是把阵列采集这一窄域内的设计规则、执行工具和验收测试做深。

## 2. 技术架构

```text
自然语言 / YAML 规格
  → agent.py     规则或 LLM 抽取 → Requirement；不生成电气数值
  → domain/requirements.py  显式值 / 默认假设 / 待确认来源
  → spec.py       旧接口：校验阵列规模、宿主、板框、层数与接口
  → planner.py    电气规划：复用器、地址、INH、分压、去耦、连接器
  → config/       器件与宿主引脚：立创编号、MPN、封装、焊盘、Nano 排针
  → lceda.py + js/  在 EDA 内创建原理图 / PCB / 布局 / 自动布线
  → execution.py  统一后端协议与工具链指纹；native_cli 适配层
  → eprj3.py + js/eprj3_*.js  实验后端：eprj3 工程生成 + 客户端布线/导出
  → domain/  领域知识、需求/约束、确定性电气计算、候选拓扑决策、决策→DesignPlan 闭环、有限纠错
  → netlist.py / report.py  网表比对、BOM 双源核对、DRC 汇总
  → archive.py    归档工程与证据，独立会话重开复验
```

| 模块 | 职责 |
|---|---|
| `src/arrayboard/spec.py` | 规格校验与默认值，拒绝超出当前支持范围的输入 |
| `src/arrayboard/planner.py` | 行列扫描拓扑、地址与使能分配、分压与去耦、连接器规划 |
| `src/arrayboard/agent.py` | 自然语言 → Requirement / 旧规格 YAML；默认规则解析，可选 LLM 抽取；不生成电气数值 |
| `src/arrayboard/lceda.py` | EDA CLI 会话、工程创建、器件检索、原理图与 PCB 执行、回读 |
| `src/arrayboard/execution.py` | `ExecutionBackend` 协议、版本/commit/EDA/超时指纹、`native_cli` 适配 |
| `src/arrayboard/eprj3.py` | 实验后端：DesignPlan→design.json、eprj3 调用、属性注入、网表/DRC/重开/导出 |
| `src/arrayboard/domain/` | 四类知识分层、需求约束、电气计算、候选拓扑选择、单一 DesignPlan 闭环与阻塞理由 |
| `src/arrayboard/domain/feedback.py` | 有限次、可审计的错误反馈与纠错循环；只接受用户显式 overrides |
| `src/arrayboard/pcb.py` | PCB 关联、布局、板框与 Nano 机械约束、焊盘与网络核对 |
| `src/arrayboard/route.py` | 布线分类、优先级、重试阶梯与铜箔几何连通性判定 |
| `src/arrayboard/netlist.py` | 目标网表与真实 Protel2 网表逐网络比对 |
| `src/arrayboard/archive.py` | 工程归档、格式校验、落盘与重开证据 |
| `src/arrayboard/mock.py` | 无 EDA 的离线后端，用于规划与回归测试 |
| `src/arrayboard/js/` | 在 EDA 内执行的脚本：创建、放置、接线、PCB、布线、重开 |

详细模块边界与设计决策见 [docs/architecture.md](docs/architecture.md)。

## 3. 研发路线与边界

四项研发原则：

1. **窄域做深，而非广域做浅。** 只做阵列感知采集板，先把行列表扫、复用扩展、模拟读出这条链路吃透。
2. **真实可用，而非演示好看。** 以真实 EDA 回读、网表差异、DRC、铜箔连通性和独立重开作为判据。
3. **自主决策，而非模板拼接。** 目标是让 Agent 根据约束选择拓扑、器件和布局策略，而不是套固定模板。
4. **工程闭环，而非生成即结束。** 生成之后必须验证、归档、可复现；失败要给出诊断，不静默通过。

执行顺序按阶段推进：真实硬件验证 → 工程闭环 → 经验抽象为规则与测试 → Agent 实现 → 竞赛验收。当前处于“Agent 受限闭环”阶段：自然语言需求已能进入确定性领域决策并生成真实工程，但自主改版、开放域拓扑发现和模型直接生成电气数值仍未实现。

**当前版本能力：** V0.7.0 仍只支持 Arduino Nano 宿主与 CD4051 扫描架构；已用 `cd4051_banked` 打通 16×16 真实 EDA 闭环（786 走线 / 145 过孔 / 45 网单岛 / DRC 0 / 独立重开一致 / 制造包完整），`cd4067`/`advanced_tia` 仍只有候选资料，不能执行。`min_fps` 默认指完整数据输出帧率；缺失 `output_overhead_ms` 且要求帧率时返回 `needs_confirmation`，只有显式 `fps_basis: scan` 才按扫描上限验收。缺失板框也返回 `needs_confirmation`，只有显式 `accept_default_board: true` 才使用 50×35 mm。**原文没有给阵列规模、模型却自填规模时，V0.7.0 一律回到 `needs_confirmation`**；原文明确要求超出 2–16 的规模时记 `blocked` 而不是校验错误。真实后端 `native_cli` 为默认；带 `--pcb/--reopen` 时若未显式指定 `--backend`，自动使用 `native_cli`。纯离线 `run` 仍默认 `mock`，以保留 V0.2.3 回归行为。`eprj3` 是实验后端，未替换默认链路。

**本届研发范围：** 聚焦阵列感知采集硬件，仅做两层 PCB；基于真实硬件验证逐步扩展 STM32、单路 TIA 等采集架构，多通道模拟前端为待评估路线。四层、六层板教程仅作工具学习参考。两层板无法满足约束时，报告冲突，不强行给出合格结论。

## 4. 当前已经实现

截至 2026-12-11，以下能力已在真实环境中跑通：

- **规格驱动的电气规划。** 从 YAML 生成 4×4、8×8、16×16 三种阵列的复用器数量、地址/使能分配、分压电阻、去耦电容和连接器方案。
- **真实 EDA 原理图生成。** 通过嘉立创EDA专业版 CLI 创建独立工程、按立创编号检索器件、放置符号、按真实引脚坐标接线、标记 NC，导出 Protel2 网表和 DRC。
- **真实 PCB 生成与布局。** 建立 Board 关联、导入器件与网络、按板框和 Nano 机械约束计算初始布局，核对焊盘、网络、板框闭合与铜层数。
- **自动布线调用与独立验收。** 调用编辑器官方自动布线引擎，按 `PWR / GND / ADC / ADDR / ELECTRODE` 分类给定优先级和层方向，失败时按阶梯重试；布线后按真实焊盘形状和线宽重建铜箔，检查逐网单岛、跨网接触和游离铜。
- **工程闭环验收。** 网表逐网络差异、BOM 双源核对、原理图/PCB DRC、磁盘落盘记录数核对、独立会话重开比对，全部有结构化输出。
- **离线回归测试。** 不依赖 EDA 的测试可通过 `scripts/test.ps1 -Offline` 运行。公开仓库干净克隆中为 **238 passed / 5 skipped**（脚本忽略 3 项真实 EDA 用例；另有 2 项 E02 门禁用例因依赖私有基准文件条件跳过）；全量 `pytest -q` 在无 EDA 会话时为 238 passed / 8 skipped，若本机已连接嘉立创EDA会话则 3 项真实原理图用例实际运行并通过（241 passed / 5 skipped，约 3.5 分钟）。私有完整环境中 2 项 E02 门禁用例通过，全量 240 passed / 6 skipped（V0.5.0-J1 为 132，V0.6.x 增补门禁与策略测试，V0.7.0 再增付费门禁绕过与判定守卫反例）。
- **阵列领域决策（受限）。** 读取公开知识库与需求 YAML，按容量、GPIO、供电/逻辑/ADC、分压量程、帧预算、成本、板框占位做确定性计算；只允许 `cd4051_single`、`cd4051_banked` 进入选择，`cd4067_divider`、`advanced_tia` 仅作候选并明确阻塞。
- **自然语言入口（V0.5.0-A）。** 规则解析可把完整中文需求转成 `Requirement`，再进入领域决策和 DesignPlan；可选 `--llm` 只用于需求抽取，不参与电气数值、拓扑评分或布局决策。信息不足时返回 `needs_confirmation` 和具体待确认字段，不编造阻值、FPS、成本或宿主能力。
- **有限纠错（V0.5.0-A）。** `CorrectionLoop` 最多 2 次，只接受用户显式给出的 overrides；每轮记录 Requirement、overrides、决策状态和反馈，不自动放宽硬约束、不自动加预算、不把失败工程标记为成功。

V0.2.2 实测（2026-12-08，EDA 4.1.126 半离线模式）：4×4 为 214 走线 / 21 过孔，8×8 为 260 / 34，16×16 为 635 / 125；三案飞线均为 0，PCB DRC 均为 0 违规，全部网络单岛连通，独立重开一致。V0.2.3 对 8×8 做制造前整改后为 271 走线 / 36 过孔，25 个网络全部单岛，独立重开 `matches_original=true`。

V0.3.0 对照（2026-12-11，同一 `08x08_nano.yaml`）：`native_cli` 271 走线 / 36 过孔 / 0 飞线 / 25 网单岛 / DRC 0 / 重开一致；`eprj3` 23/25 网、DRC 1 组 Connection Error、192 走线 / 17 过孔。4×4 的 eprj3 可 17/17 布通且 DRC 0，但 8×8 不达标，因此**不整体替换 `native_cli`**。详见 `02_开发记录/2026-12-11_ASDA_V0.3.0_最小集成验证报告.md`。

V0.4.0 决策回归（2026-12-11，已被 V0.4.1 修正）：4×4 选 `cd4051_single`；8×8 选 `cd4051_single`；16×16 选 `cd4051_banked`，当时把 GPIO 算成 9（正确为 10 数字 + 1 ADC = 11 信号引脚），灵敏度单位也少乘 1e3。GPIO 仅 6、3.3 V 宿主、60 FPS 目标三案均明确 `blocked`。

V0.4.1 修正回归（2026-12-11）：4×4 为 2 mux / 6 数字 GPIO + 1 ADC = 7 信号 / 1 连接器 / 168.0 扫描 FPS / 100.5 完整输出 FPS；8×8 为 2 / 7 / 2 / 42.0 / 36.0；16×16 为 4 / 10 数字 + 1 ADC = 11 信号 / 4 / 10.5 / 10.1。静息灵敏度 62.652 mV/kΩ、12.831 codes/kΩ。预算 12 元跨 9–20 元区间时返回 `conditional`，不再 `selected`；9 个数字 GPIO 的 16×16 返回 `blocked`；未知宿主返回 `blocked`；缺失 Rrest/Rpress/Rref 返回 `needs_confirmation`；CD4067/TIA 标 `not_implemented` 且不输出计算值。`decide-run` 从 4×4 需求直接生成 DesignPlan 并跑通 `native_cli`：17/17 网、215 走线 / 20 过孔、0 飞线、DRC 0、独立重开 `matches_original=true`，63.5 s；指纹 ASDA 0.4.1 / EDA 4.1.126.e878aa07。

V0.5.0-A 闭环回归（2026-12-11，最终提交 `c187061`）：同一段中文需求先经 `agent-run` 抽取为 `Requirement`，决策 `selected` 选择 `cd4051_single`（得分 63.4），再由唯一 DesignPlan 驱动 `native_cli`。GPIO 6 数字 + 1 ADC；分压 1.770–4.082 V；扫描 168.0 FPS，完整输出 100.5 FPS，用户显式接受按扫描验收。真实工程 17/17 网、48 引脚、0 网表差异；215 走线 / 20 过孔 / 0 飞线、走线总长 348.26 mm；17/17 网络单岛、0 短路、0 游离铜；PCB DRC 0；独立重开 `matches_original=true`。总耗时 65.0 s；指纹 ASDA 0.5.0 / commit `c187061` / EDA 4.1.126.e878aa07。BOM 双源核对、原理图 DRC、工程严格格式均通过。制造文件导出与 Codex B 的独立制造模块未在本轮完成，不能宣称已具备制造放行。

以上是软件与 EDA 工程层面的结果，**不代表实物已打样、电气性能已达标或具备量产能力**。

## 5. 尚未实现

- **模型自主决策与自主改版。** 当前候选拓扑由确定性规则和知识库评分产生；LLM 只做需求抽取与解释，不生成电气数值、不参与方案比较或失败改版。纠错循环只接受用户显式 overrides，不是自主试错。
- **STM32 及其他宿主适配。** 代码与配置目前只支持 Arduino Nano 的 DesignPlan 生成；STM32、ESP32 与 CD4067 尚未接入真实 EDA 执行链。
- **多架构自动选型。** 仅 `cd4051_single`、`cd4051_banked` 可被选择；CD4067 分压与 Advanced TIA 只是 `candidate_only`，未进入 ASDA DesignPlan。
- **自研布局布线算法。** 布局是规则计算，布线调用编辑器自带引擎；没有自研的布局优化器或布线器。
- **实物验证与量产签核。** 没有打样、装配、采样精度、串扰、速率、温漂和成本数据；DFM 与量产放行仍需人工审核。
- **固件与上位机。** 扫描时序只作为设计约束写在文档里，仓库不包含正式固件和采集软件。
- **四层/六层板。** 不在本届范围内。

## 6. 安装与运行

### 环境

- Windows + PowerShell 7（`pwsh.exe`）
- CPython 3.12.x（实测 3.12.14）
- 嘉立创EDA专业版 4.1.126 或以上（仅真实 EDA 链路需要）
- 依赖锁定在 [requirements.txt](requirements.txt)，核心依赖为 PyYAML，测试使用 pytest
- 包版本：`pyproject.toml` 与 `arrayboard.__version__` 均为 `0.7.0`，与本文档及 `ACCEPTANCE.md` 的对外版本一致

### 初始化

```powershell
git clone https://github.com/Chenwei-Yuan/ASDA.git
cd ASDA
.\scripts\setup.ps1
```

`setup.ps1` 优先使用 `uv` 创建 `.venv` 并安装依赖，也支持虚拟环境内的 pip。Python 不在 PATH 时，可传 `-Python 'C:/实际路径/python.exe'`。

### 离线测试（不需要 EDA）

```powershell
.\scripts\test.ps1 -Offline -Arguments @('-q')
```

公开仓库干净克隆中为 **238 passed / 5 skipped**（`scripts/test.ps1 -Offline` 会忽略 3 项真实 EDA 用例；另有 2 项依赖私有 E02 基准文件的门禁用例条件跳过）。直接运行 `python -m pytest -q` 在无 EDA 会话时为 238 passed / 8 skipped；若本机已连接嘉立创EDA会话，3 项真实原理图用例会实际运行并通过（241 passed / 5 skipped）。只做规划或 Mock 回归也可以直接使用项目解释器：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m arrayboard plan specs/16x16_nano.yaml
.\.venv\Scripts\python.exe -X utf8 -m arrayboard run-all --backend mock
```

### 自然语言闭环（V0.5.0-A）

`agent-run` 把中文需求抽取为 `Requirement`，经参数来源确认和领域决策后生成 DesignPlan；离线可用 `mock`，真实 EDA 用 `native_cli`：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m arrayboard agent-run `
  "做一块 4×4 触觉阵列，Nano 宿主，5V 供电，12 个数字 GPIO，8 路 ADC，预算20元，至少20FPS，建立250us，输出开销4ms，静息电阻18k，按压电阻2k，参考电阻10k，板框45×30mm，按扫描FPS验收" `
  --backend mock --out build/v050/agent/mock-4x4
```

`--out` 根目录会保留 `requirement.yaml`、`decision.json`、`plan.json`、`plan_consistency.json`、`feedback.json`、`agent.json`。真实 EDA 增加 `--pcb --route --reopen --headless`；带 `--pcb/--reopen` 且不写 `--backend` 时默认 `native_cli`，真实工程写入 `--project-dir` 指定的时间戳目录。

需要严格按完整数据输出帧率验收时，必须提供 `output_overhead_ms`；只有用户明确接受按扫描上限验收，才在需求中写 `fps_basis: scan`。板框缺失时返回 `needs_confirmation`；只有用户明确接受默认 50×35 mm，才写 `accept_default_board: true`。`blocked`、`conditional`、`needs_confirmation` 都不会静默进入真实 EDA。

### 阵列领域决策

```powershell
.\.venv\Scripts\python.exe -X utf8 -m arrayboard knowledge
.\.venv\Scripts\python.exe -X utf8 -m arrayboard decide `
  --requirements requirements/decisions/03_16x16_expand.yaml `
  --out build/v041/decisions/03_16x16_expand
```

带 `--spec` 时，DesignPlan 由需求与选定拓扑直接生成，旧 spec 只做字段交叉核对；任一不一致返回 1，不进入 EDA：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m arrayboard decide `
  --requirements requirements/decisions/01_4x4_low_cost.yaml `
  --spec specs/04x04_nano.yaml `
  --out build/v041/decisions/01_4x4_low_cost
```

完整决策驱动闭环（真实 EDA）使用 `decide-run`；blocked/conditional/needs_confirmation 在生成 DesignPlan 前退出：

```powershell
.\scripts\lceda.ps1 -Arguments @('decide-run','--requirements','requirements/decisions/01_4x4_low_cost.yaml','--pcb','--route','--reopen','--headless')
```

公开仓库只带脱敏知识库。需要加载私有实验知识时，用 `--knowledge` 或环境变量
`ASDA_DOMAIN_KNOWLEDGE` 指向仓库外文件；私有文件不随仓库分发。

### 真实 EDA 链路

先启动嘉立创EDA专业版，确认 CLI 可用：

```powershell
$env:LCEDA_CLI = 'D:/lceda-pro/lceda-pro.exe'
.\scripts\doctor.ps1
```

生成 8×8 原理图 + PCB，自动布线并独立重开复验：

```powershell
.\scripts\lceda.ps1 -Arguments @('run','specs/08x08_nano.yaml','--backend','native_cli','--pcb','--route','--reopen','--headless')
```

三案全跑：

```powershell
.\scripts\lceda.ps1 -Arguments @('run-all','--backend','native_cli','--headless','--pcb','--route','--reopen')
```

完整参数与输出说明见 [ACCEPTANCE.md](ACCEPTANCE.md)。真实案例默认输出到 `build/lceda/`，每次运行创建独立的时间戳目录。

## 7. 三个 Nano 测试案例与预期结果

| 案例 | 规格 | CD4051 | 阵列接口 | 网络 / 连接 | 预期验收结果 |
|---|---|---:|---|---:|---|
| T1 | [4×4](specs/04x04_nano.yaml) | 2 | 1 个 1×8 公针 | 17 / 48 | 网表零差异、原理图 DRC 0、PCB DRC 0、飞线 0、全部网络单岛、重开一致 |
| T2 | [8×8](specs/08x08_nano.yaml) | 2 | 2 个 1×8 母座 | 25 / 64 | 同上；V0.2.3 额外要求工程格式 0 error、制造元数据齐全 |
| T3 | [16×16](specs/16x16_nano.yaml) | 4 | 4 个 1×8 公针 | 45 / 128 | 网表零差异、原理图 DRC 0、PCB DRC 0、飞线 0、全部网络单岛、重开一致 |

![三案例 PCB 实测：4×4、8×8、16×16，均由 ASDA 自动布线并导出](docs/images/three_cases_pcb.png)

*左：4×4（V0.4.1 运行）；中：8×8（V0.3.0 `native_cli`）；右：16×16（V0.2.2）。三张图均来自真实 EDA 会话的 `pcb_routed.png`，只做了同区域裁剪与等比拼接，未改动画布内容。*

实测布线结果：

| 案例 | 走线 / 过孔 | 飞线 | PCB DRC | 单岛网络 | 独立重开 |
|---|---:|---:|---:|---|---|
| 4×4（V0.2.2） | 214 / 21 | 0 | 0 违规 | 17 / 17 | 一致 |
| 8×8（V0.2.3） | 271 / 36 | 0 | 0 违规 | 25 / 25 | `matches_original=true` |
| 16×16（V0.2.2） | 635 / 125 | 0 | 0 违规 | 45 / 45 | 一致 |

PCB 机械规格：4×4 为 45×30 mm，8×8 为 50×35 mm，16×16 为 65×45 mm，均为两层板。Nano 按 A000005 经典版两排 15 针、2.54 mm 针距、15.24 mm 排距建模，模块占用区 45×18 mm。初始布局和 DRC 结果用于布线开发，实物装配与制造另行验收。[Arduino Nano 机械图](https://docs.arduino.cc/resources/datasheets/A000005-datasheet.pdf) [官方引脚图](https://docs.arduino.cc/resources/pinouts/A000005-full-pinout.pdf)

## 8. 后续多架构 Agent 研发计划

1. **完成真实采集硬件验证。** 在面包板和首板上核对供电、参考电压、模拟前端、开关通道、ADC 与阵列扫描，保留原始读数、固件版本和异常记录。
2. **把工程经验沉淀为规则与测试。** 每条拓扑选择、器件约束、引脚映射和错误修复都要有数据手册、计算或实验依据，并注明适用范围。
3. **接入模型决策。** 让 Agent 解析需求、提出候选架构、校验约束、调用真实 EDA、回读检查，并按失败原因改版；决策依据与失败处理要留日志。
4. **扩展宿主与读出架构。** 在 Nano + CD4051 之外，评估 STM32、多路复用扩展、单路 TIA 和多通道模拟前端；同一阵列尺寸下改变约束，检验架构决策是否真的不同。
5. **统一验收与多模型对比。** 至少三个可复现案例，统一版本、统一样例，比较不同模型的规划质量与工程闭环能力，公开限制说明。

以上均为计划，不代表已实现。

## 9. 决策记录与对照实验

下列记录原属 V0.6.0-B 研发线（`feature/v0.6.0-llm-evaluation`），现随 V0.7.0 集成线（`feature/v0.7.0-integration`）一并进入本仓，脚本 `scripts/replay_llm_runs.py`、`scripts/reconcile_llm_costs.py` 也已入库。

| 记录 | 内容 | 边界 |
|---|---|---|
| [多模型对比结论](docs/records/2026-12-14_多模型对比结论.md) | 五家真实调用：`qwen3.8-flash` / `deepseek-v4.1-flash` 均 0 错误放行、阻断 100%、计划 100%、字段 88.89%；`kimi-k2.6` 字段 91.11% 但错误放行 1 次 | 11 例定性；成本为按配置单价的估算，非账单 |
| [冲突兜底复跑](docs/records/2026-12-14_冲突兜底复跑.md) | 文本层规模冲突检测接入后重跑五家：`kimi-k2.6` 的 `C07` 由错误放行改为阻断，五家错误放行均为 0；`glm-5.2-fast-preview` 连续两次出现 JSON 截断 | 兜底只认同段文本里的两个阵列规模，不替代语义判定 |
| [扩展案例集 17 例](docs/records/2026-12-14_扩展案例集17例对照.md) | 11 例冻结集 + 6 例新边界，三家真实模型历史运行：`qwen3.8-flash` / `deepseek-v4.1-flash` 字段 87.96%、阻断 100%、0 错误放行；`kimi-k2.6` 字段 89.81%、错误放行 1 次。**V0.7.0 离线回放复算**：规则基线 56/56、三家模型 55/56，规则已不劣于模型（旧分母 108 与新分母 56 不可直接比较，详见文内两处口径说明） | 17 例仍以定性为主；模型唯一失分是 prompt 未要求的 `fps_basis` 字段，属评分口径问题 |
| [历史响应回放](docs/records/2026-12-14_历史响应回放.md) | 用三家历史 `result.json` 里的原始响应离线回放 V0.7.0 判定层：`cost=0`；kimi 的 C16（模型自填规模）与 C13（32×32 记成校验错误）两例被纠正为 `needs_confirmation` / `blocked` | 回放不重复来源审计，只检验判定层；不代表重新调用模型 |
| [27 本账本对账](docs/records/2026-12-14_27本账本对账.md) | 31 个 run 目录（27 本真实账本 + 4 个 mock）与 458 条调用记录对账：账本 2.935354 元、日志 2.465722 元、差额 0.469632 元，29 条金额不等全部是失败调用按预留 commit | 账本口径不是账单；真实账单以平台为准 |
| [多模型对比表](docs/records/2026-12-14_多模型对比.md) | 脚本生成的指标表与逐例差异 | 同上 |
| [需求理解决策轨迹](docs/records/2026-12-14_需求理解决策轨迹_脱敏.md) | 11 个案例逐例：需求 → 解析 → 决策 → DesignPlan → 阻断理由 | 该次为 Mock，真实调用 0 次 |
| [重复运行一致性](docs/records/2026-12-14_重复运行一致性.md) | 同一 `cases.yaml` 两次独立运行，11 例判定一致 | 只验证确定性，不代表模型增益 |

真实调用覆盖 5 家：`qwen3.8-flash`、`deepseek-v4.1-flash`、`glm-5.2-fast-preview`、`qwen3.7-plus`、`kimi-k2.6`；`MiniMax/MiniMax-M3.1-Flash` 返回 HTTP 400「product is not activated」，未纳入对比。1024 输出上限曾导致 JSON 截断的假失败，统一改为 2048 后重跑。

规模冲突不再交给模型判断：`src/arrayboard/domain/guard.py` 在文本层先判一次——同一段需求里出现两个不同阵列规模就直接阻断，判定与模型输出无关。上一轮 `kimi-k2.6` 在 `C07`（“4×4 阵列，但按 5×5 交付”）上的错误放行凭这一层消除；五家重跑后错误放行均为 0。`glm-5.2-fast-preview` 在同一配置下连续两次出现输出被 2048 token 截断，如实记录为模型侧缺陷，未再抬上限。

provider 模板与执行顺序见该分支 `experiments/llm_v060/multimodel_plan.md`。

## 10. 赛事信息

| 项 | 内容 |
|---|---|
| 赛事 | 嘉立创EDA「AI驱动硬件开发工具生态热身赛」 |
| 赛道 | AI Agent |
| 官方方向 | #8 窄域量产级板卡端到端自动设计 Agent |
| 报名名称 | ASDA——阵列感知硬件研发智能体 |
| 项目周期 | 2026-12-03 — 2027-02-12 |
| 作品提交截止 | 2027-02-12 |
| 统一参赛话题 | #嘉立创EDA AI生态热身赛 |
| 赛事页 | https://oshwhub.com/activities/ai-hardware-tool-ecosystem |

## 11. 目录结构

```text
ASDA/
├── README.md
├── ACCEPTANCE.md          # 目标验收表与历史验收结果
├── CHANGELOG.md           # 版本更新记录
├── LICENSE                # MIT
├── AGENTS.md              # 仓库内 AI 协作约定
├── pyproject.toml
├── requirements.txt
├── config/                # 器件库与宿主引脚映射（非敏感）
├── docs/                  # 架构文档与历史文字证据
├── scripts/               # 环境、诊断、执行与测试脚本
├── specs/                 # 4×4 / 8×8 / 16×16 输入规格
├── src/arrayboard/        # 核心 Python 包
│   └── js/                # 在 EDA 内执行的脚本
└── tests/                 # 单元与真实 EDA 测试
```

## 12. 本仓库不包含

- 报名回执、个人身份信息与联系方式；
- 科研项目的私有设计文件、实验数据与采购记录；
- 本机 EDA 工程归档、截图与运行日志（保存在本地 `99_过程留档/`，不随仓库发布）；
- 虚拟环境、缓存和构建产物；
- 未获得公开授权的第三方材料。

## 13. 许可证与结果边界

代码采用 [MIT License](LICENSE)。

仓库中的 DRC 0 违规、飞线 0、单岛连通和重开一致，都是**软件与 EDA 工程层面的验收结果**，不是实物性能或量产能力证明。采样精度、串扰、速率、温漂、成本、可制造性与长期可靠性均需实测和人工审核。ASDA 的目标是窄域量产级自动设计；当前版本尚未达到该目标。