# 阵列板 Copilot

面向柔性触觉阵列的读出板自动设计工具。V0.1 从 YAML 生成 Nano + CD4051 原理图，在嘉立创EDA专业版中回读网表、器件和 BOM，并生成验收报告。

| 案例 | 规格 | CD4051 | 阵列接口 | 预期网络 / 连接 |
|---|---|---:|---|---:|
| T1 | [4×4](specs/04x04_nano.yaml) | 2 | 1 个 1×8 | 17 / 48 |
| T2 | [8×8](specs/08x08_nano.yaml) | 2 | 2 个 1×8 | 25 / 64 |
| T3 | [16×16](specs/16x16_nano.yaml) | 4 | 4 个 1×8 | 45 / 128 |

## 运行

需要 Windows、Python 3.10+、PowerShell 7 和嘉立创EDA专业版 4.1.126+。本版实测 4.1.126.e878aa07 半离线模式。启动编辑器并确保立创器件库可用，随后在本目录执行：

```powershell
python -m pip install -e ".[dev]"
# 如果 lceda-pro 不在 PATH，填写实际的安装路径
$env:LCEDA_CLI = 'D:/lceda-pro/lceda-pro.exe'
.\scripts\lceda.ps1 -Arguments @('doctor')
.\scripts\lceda.ps1 -Arguments @('run-all','--backend','lceda','--headless')
.\scripts\lceda.ps1 -Module pytest -Arguments @('-q','-s')
```

如需指定 Python，给脚本加 `-Python '.\.venv\Scripts\python.exe'`。PowerShell 脚本通过 UTF-8 转交 CLI 输出，可在编辑器限制 Python 直接启动 CLI 的 Windows 环境使用。允许直接调用时，同样支持 `python -m arrayboard run-all --backend lceda --headless`。

生成单个案例及复核已有网表：

```powershell
.\scripts\lceda.ps1 -Arguments @('run','specs/08x08_nano.yaml','--backend','lceda','--out','build/lceda')
python -m arrayboard verify specs/08x08_nano.yaml <实际网表路径>
```

只做规划、生成 YAML 或运行模拟回归：

```powershell
python -m arrayboard plan specs/16x16_nano.yaml
python -m arrayboard parse "做一块 8×8 的触觉阵列读出板，板框 50×35mm" --out build/generated.yaml
python -m arrayboard run-all --backend mock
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

生成失败返回非零状态，已取得的输入、工程和 CLI 证据会保留。验收范围及当前结果见 [ACCEPTANCE.md](ACCEPTANCE.md)。V0.1 的验证范围止于原理图和文件，扫描固件、模拟性能、实物装配及 PCB 制造验证留待后续阶段。

## License

[MIT](LICENSE)
