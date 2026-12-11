# AGENTS.md｜ASDA（Array Sensing Design Agent）

## 先读

1. `README.md`：项目定位、命令、支持矩阵。
2. `ACCEPTANCE.md`：验收口径与当前状态。
3. `docs/architecture.md`：模块边界与设计决策。

## 常用命令

```powershell
./scripts/setup.ps1
./scripts/doctor.ps1
./scripts/test.ps1 -Arguments @('-q')
./scripts/lceda.ps1 -Arguments @('run-all','--backend','native_cli','--headless','--pcb','--route','--reopen')
.\.venv\Scripts\python.exe -X utf8 -m arrayboard decide --requirements requirements/decisions/03_16x16_expand.yaml
.\.venv\Scripts\python.exe -X utf8 -m arrayboard agent-run "做一块 4×4 触觉阵列，Nano，5V，12 个数字 GPIO，8 路 ADC，预算20元，至少20FPS，输出开销4ms，板框45×30mm" --backend mock --out build/v050/agent/mock
```

## 硬规则

- **不许把 Mock 通过写成真实 EDA 通过。** 真实链路必须有 `lceda-pro doctor` 的 `connected=true`、CLI 返回 JSON、工程截图、验收报告。
- **V0.3.0 为冻结基线**：`native_cli` 是默认真实后端；`eprj3` 仅实验性，8×8 不达标；easyeda-agent 只保留离线 solver 为局部候选。不得把 eprj3 或 solver 写成已替代 `native_cli`。
- **V0.4.1 领域决策边界**：只有 `cd4051_single`、`cd4051_banked` 可进入选择；`cd4067_divider`、`advanced_tia` 是 `candidate_only`/`not_implemented`，不输出电气数值。`gpio_available` 只统计数字 GPIO，ADC 单独校验；灵敏度单位必须为 mV/kΩ（V/Ω ×1e6）。决策只接受 `selected`，`conditional`/`needs_confirmation`/`blocked` 不得静默进入 DesignPlan 或真实 EDA。
- **V0.5.0-A Agent 边界**：`agent-run` 的 LLM 只做需求抽取，不生成电气数值、不参与拓扑评分；`min_fps` 默认指完整输出帧率，缺失 `output_overhead_ms` 时 `needs_confirmation`，只有显式 `fps_basis: scan` 才按扫描验收；缺失板框只有显式 `accept_default_board: true` 才使用默认尺寸；`CorrectionLoop` 最多 2 次，只接受用户显式 overrides，不自动放宽硬约束。
- **数值由确定性代码产生**：`domain/electrical.py` 负责计算，模型不得凭空填电压、GPIO、FPS、成本或灵敏度；信息不足时输出 `blocked`。
- **私有/公开隔离**：公开仓库只放脱敏 `config/domain/array_knowledge.yaml`；私有实验知识放 `../03_私有领域知识/`，通过 `--knowledge` 或 `ASDA_DOMAIN_KNOWLEDGE` 加载，不得把私有路径/数据写回公开配置。
- **当前 V0.2.3 回归基线**：Nano + CD4051 + 1×8 接口，4×4/8×8/16×16。保留现有回归行为。
- **本届研发边界**：阵列感知采集硬件、两层 PCB；STM32 与单路 TIA 按真实工程验证逐步适配，多通道模拟前端先评估。新增架构前补充规则依据和验收测试，不擅自扩大到通用电路、四层或六层板。
- **旧板只做测试基准**：不得把赛前已有的 8×8 板改名、换壳当作品提交。
- **配置即事实**：器件引脚、立创编号、Nano 排针映射只改 `config/`，不要在代码里写死第二份。
- **失败也留档**：错误输入、器件搜不到、DRC 失败，都要记录命令和返回，不要只留成功截图。
- **提交节奏**：每次有真实且可验证的增量工作时提交；commit message 写“做了什么/为什么”，不为凑频率制造空提交。

## 目录

- `src/arrayboard/`：Python 包；`js/` 是在 EDA 内执行的脚本。
- `config/`：器件库与宿主映射。
- `specs/`：三个必测案例。
- `tests/`：单元及实机测试。`scripts/test.ps1` 默认要求真实 EDA，`-Offline` 显式只跑离线测试。
- `docs/evidence/`：可公开的文字证据；`../99_过程留档/`：本地私有归档，不随仓库发布。
