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
./scripts/lceda.ps1 -Arguments @('run-all','--backend','lceda','--headless','--pcb','--route','--reopen')
```

## 硬规则

- **不许把 Mock 通过写成真实 EDA 通过。** 真实链路必须有 `lceda-pro doctor` 的 `connected=true`、CLI 返回 JSON、工程截图、验收报告。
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
