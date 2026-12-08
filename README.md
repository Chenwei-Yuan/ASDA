# 阵列板 Copilot

面向柔性触觉阵列的读出板自动设计工具。V0.1.1 从 YAML 生成 Nano + CD4051 原理图，在嘉立创EDA专业版中回读网表、器件和 BOM，并生成验收报告。

| 案例 | 规格 | CD4051 | 阵列接口 | 预期网络 / 连接 |
|---|---|---:|---|---:|
| T1 | [4×4](specs/04x04_nano.yaml) | 2 | 1 个 1×8 | 17 / 48 |
| T2 | [8×8](specs/08x08_nano.yaml) | 2 | 2 个 1×8 | 25 / 64 |
| T3 | [16×16](specs/16x16_nano.yaml) | 4 | 4 个 1×8 | 45 / 128 |

## 运行

项目脚本使用 Windows 上的 PowerShell 7（`pwsh.exe`）和项目独立的 CPython 3.12.x。嘉立创EDA专业版需要 4.1.126 或以上。本机验收使用 Python 3.12.14、PowerShell 7.7.0 和 EDA 4.1.126.e878aa07 半离线模式。Windows PowerShell 5.1 的输出编码及参数转交方式不同，项目脚本要求 PowerShell 7。

在正式仓库打开 PowerShell 7，初始化环境并启动 EDA 后执行：

```powershell
.\scripts\setup.ps1
$env:LCEDA_CLI = 'D:/lceda-pro/lceda-pro.exe'
.\scripts\doctor.ps1
.\scripts\lceda.ps1 -Arguments @('run-all','--backend','lceda','--headless','--reopen')
.\scripts\test.ps1 -Arguments @('-q')
```

使用 [requirements.txt](requirements.txt) 中锁定的依赖版本。初始化脚本优先通过现有 `uv` 安装依赖，也支持虚拟环境内的 pip。Python 3.12 可由 `uv`、Windows Launcher 或 PATH 查找。查找失败时使用 `.\scripts\setup.ps1 -Python 'C:/实际路径/python.exe'`。默认使用 `.venv`。另建环境可传 `-Venv`，随后给 `doctor.ps1`、`test.ps1` 或 `lceda.ps1` 传对应的 `-Python`。若 CLI 不在 PATH，填写实际的 `LCEDA_CLI` 或传 `-Cli`。

若 `pwsh` 不在 PATH，可从 CMD 使用 PowerShell 7 可执行文件的完整路径。标准安装示例如下：

```bat
"C:\Program Files\PowerShell\7\pwsh.exe" -NoProfile -File "scripts\setup.ps1" -Python "C:\实际安装目录\python.exe"
"C:\Program Files\PowerShell\7\pwsh.exe" -NoProfile -File "scripts\doctor.ps1" -Cli "D:\lceda-pro\lceda-pro.exe"
```

非标准安装使用本机 PowerShell 7 位置。包含空格、中文和 `#` 的仓库、虚拟环境与 EDA 输出路径已实测。

### 独立重开归档

```powershell
.\scripts\lceda.ps1 -Arguments @('reopen','specs/08x08_nano.yaml','D:/某次案例/project/某次案例.eprj3')
.\scripts\test.ps1 -Offline -Arguments @('-q')
```

`reopen` 使用同批次的 `project_format.json` 定位生成图页。单独分发工程时，可传 `--page 'sch/Schematic1/P1.esch2'` 指明工程内图页。每次使用新 EDA 会话，核查活动工程和图页后导出真实网表和 DRC。诊断保存在独立输出目录。复现三轮时，在三个新 `--out` 目录分别执行 `run-all --backend lceda --headless --reopen`。

只做规划或 Mock 回归可使用项目解释器：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m arrayboard plan specs/16x16_nano.yaml
.\.venv\Scripts\python.exe -X utf8 -m arrayboard run-all --backend mock
```

## 电气约定

- Nano V3 使用 5 V 供电。列 COM 提供激励，行 COM 接 ADC，ADC 以 10 kΩ 下拉，与选中交叉点形成分压。
- 行地址 D2/D3/D4，列地址 D5/D6/D7，分别按 A/B/C 从低位到高位。每颗 CD4051 接一颗 100 nF 去耦，VSS 与 VEE 均接 GND。
- 单组时 INH 固定为低。扩展时每颗 INH 独立接 Nano，10 kΩ 上拉，复位时默认抑制。行组 0/1 分别使用 D10/D8，列组 0/1 分别使用 D11/D9。
- 扫描固件先把扩展组的 INH 全置高，写行列地址，再把所选组 INH 拉低，等待模拟信号稳定后采样。每个轴只允许一组导通。详细时序和边界见[架构文档](docs/architecture.md)。

## 输出

真实案例默认在 `build/lceda/` 下创建独立的带时间戳和随机后缀的目录。可通过 `--out` 指定证据保存根目录。EDA 在自己的工程库创建工作副本，程序关闭本次会话后归档一份 EPRJ3 文件夹工程。重新打开工程后，在图页树展开生成原理图并打开 P1。生成页路径记录在 project_format.json。

| 产物 | 内容 |
|---|---|
| `project/*.eprj3`、`project/sch/`、`schematic.png` | 可打开的工程、原理图源文件和 EDA 渲染图 |
| `input.yaml`、`plan.json` | 原始 YAML 和电气规划 |
| `expected.net`、`netlist.net`、`netlist_diff.json` | 目标网表、真实 Protel2 网表及连接差异 |
| `BOM.csv`、`eda_BOM.csv`、`bom_check.json` | 规划 BOM、EDA 原始 BOM 导出及双源物料核对 |
| `pinmap.csv`、`host_pins.csv` | 电极和 Nano 排针的逐脚映射 |
| `schematic_drc.json`、`project_format.json` | 原始 DRC 明细及严格格式检查 |
| `acceptance_report.md`、`execution.json`、`environment.json` | 结论、运行时间、CLI 步骤及环境信息 |

生成失败返回非零状态，已取得的输入、工程和 CLI 证据会保留。验收范围及当前结果见 [ACCEPTANCE.md](ACCEPTANCE.md)。V0.1.1 的验证范围止于原理图和文件，扫描固件、模拟性能、实物装配及 PCB 制造验证留待后续阶段。

## License

[MIT](LICENSE)
