# 阵列板 Copilot V0.2.1 架构

```text
YAML → 规格校验 → 电气规划 → 真实器件匹配 → EDA 原理图
                                               ↓
           报告 ← 网表 / BOM / DRC / 格式校验 ← 保存、回读、归档
```

`spec.py` 校验输入。 `planner.py` 按行列数计算复用器、地址、使能、连接器、分压与去耦。器件编号、EDA 封装、通道脚位和 Nano 排针定义来自 `config/`。真实入口为 `lceda.py` 和 `js/`。 `netlist.py`、`report.py` 供真实和 Mock 后端共用。

## 电气路径

选中通路为 +5 V → 列 CD4051 → 选中列 → 电阻型阵列 → 选中行 → 行 CD4051 → ADC 与 10 kΩ 下拉。理想单点近似 `Vadc = 5 V × 10 kΩ / (10 kΩ + R传感 + Ron列 + Ron行)`。逐轴使用 3 条共享地址，每组最多 8 个电极。通道 0–7 由 A/B/C 的二进制编码选择，A 为最低位。行列接口依次填入 1×8，4×4 使用同一接口的前后四脚。两只 1×15 直插排母构成 Nano 插座，电源和复位脚按 Nano V3 官方引脚图。每个 CD4051 独立去耦。

阵列的其他电极保持高阻。被抑制的 CD4051 不会额外把相同低三位地址对应的电极接入公共端。无源矩阵仍存在跨多个传感电阻的并联路径，尤其多点同时按压。导通电阻、泄漏、电极寄生和 ADC 获取时间需实测。

### 跨 8 路时的使能

| 轴 | A/B/C | 组 0 INH | 组 1 INH | COM |
|---|---|---|---|---|
| 行 | D2/D3/D4 | D10 | D8 | ADC |
| 列 | D5/D6/D7 | D11 | D9 | +5 V |

| 状态 | 组 0 INH | 组 1 INH |
|---|---:|---:|
| 复位 / 防重叠间隔 | 1 | 1 |
| 电极 0–7 | 0 | 1 |
| 电极 8–15 | 1 | 0 |

CD4051 的 INH 高电平断开全部通道。上拉让 Nano 引脚高阻时保持两颗关闭。固件初始化应先置 INH 输出锁存为高再使能输出，扫描时先禁用、再更新地址、随后仅使能目标并留出稳定时间。单组轴的 INH 接 GND，复位时该轴的地址可能尚未确定，待固件设置后采样。 `pinmap.csv` 的 `selected_inh` 和 `deselected_inh` 给出电平。 `ROW_EN*` / `COL_EN*` 网络名沿用既有规划，实际为低电平使能。 [TI 数据手册](https://www.ti.com/lit/ds/symlink/cd4051b.pdf) [Arduino Nano 引脚图](https://docs.arduino.cc/resources/pinouts/A000005-full-pinout.pdf)

## EDA 执行与判定

1. 检查 CLI 连接、桥接版本和本地工程模式。创建独立会话与 EPRJ3，显式创建并打开图页。工程、图页、器件 UUID 均在本次运行中取得。
2. 按立创编号检索。结果须唯一匹配编号、制造商料号、库封装、配置指定的阻容值和符号脚号；全部器件确认后才放置。符号包围盒用于布局，已放置的 Source 引脚坐标用于接线。对每个子单元以库几何中的脚号缩小 Source API 的回读范围。
3. 引脚短线带真实网络名。落笔前检查线段相交、端点相触和外部引脚接触。未用脚由 Source API 标 NC。回读比较每条网络的全部端点以及额外、重复的网络和引脚。
4. 等待画布一致后保存，再等待 Source 落盘。读取真实 Protel2、详细 DRC、EDA BOM 和 PNG。独立核对网表及 BOM 的位号、物料号、制造商料号、封装和 BOM 数量。
5. 用工程清单定位图页并校验归属。对工程所有 `.esch2`、`.epcb2`、`.epan2` 记录流执行严格格式检查。EDA 自动附带空白模板文档。每次运行归档独立工程和日志，正常关闭本次会话。

Windows CLI 的 JSON 由 Python 直接读 UTF-8，或由 `scripts/lceda.ps1` 使用官方文档的 `| Out-String` 方式读取。大型请求使用 UTF-8 `--code-file`，避免系统命令行长度和转义问题。 [嘉立创EDA CLI 文档](https://prodocs.lceda.cn/cn/api/guide/cli.html)

## V0.1.1 归档重开

读取 EPRJ3 清单与生成报告，定位文件、所属原理图 UUID 和图页 UUID。CLI 新会话的路径必须与清单一致。使用明确的路径等待工程树，兼顾渲染器尚未初始化时就绪接口快速返回的情形。就绪后以清单的图页 UUID 打开并激活文档，核对当前工程和页的身份，再等待画布一致。随后从 EDA 分别导出真实 Protel2 和完整 DRC，网表与规划逐网络比对。工程等待最多 8 次、25 秒，画布等待上限 15 秒，JS 调用预算 60 秒。会话关闭与各阶段原始结果均留档。

PowerShell 7 从 EDA CLI 的原始标准输出文件按 UTF-8 读取 JSON。调用通过结构化参数和 Windows 参数转义传递路径，并设置 CLI 进程超时。初始化时以项目目录为工作目录安装 editable 包，显式保存依赖版本。


## V0.2.1 PCB 工程

```text
已核对的原理图 → 新建 PCB → 按实体 UUID 关联 Board → 导入变更
   → 回读器件、焊盘、网络、工程库封装 → 计算初始摆放
   → 写板框、铜层和坐标 → 保存并读回 PCB 源文件 → 归档
   → 新 CLI 会话独立打开相同 Board 的原理图与 PCB → 复验
```

原理图沿用现有生成路径。先保存原理图，再以 `dmt_Pcb.createPcb` 创建游离 PCB，用 `dmt_Board.createBoard(schematicId, pcbId)` 显式绑定。根据 API 回读的 Board 与工程内清单双向核对 UUID。编辑器自动附带的模板 Board 和空白 PCB 保留。目标 PCB 由清单中的关联确定。

`pcb_Document.importChanges(schematicId, true)` 在当前活动 PCB 非交互同步。`pcb_PrimitiveComponent.getAll` 和 `getAllPinsByPrimitiveId` 提供实际器件和焊盘归属，用 `pcb_Net.getAllNets` 核对网络集合。每个连接按位号、针号和网络精确比对，未连原理图引脚在 PCB 须为空网。读取实际工程库封装的包围盒和焊盘几何，供布局和回读校验共用。

板框为 OUTLINE 层闭合矩形，坐标用 mil，1 mil 等于 0.0254 mm。铜层数按 YAML 写入。读取已启用的信号层验证板层，`getAllLayers` 同时包含禁用的内层定义，所以只统计启用项。初始布局使用顶层、0.50 mm 器件距板边和 0.25 mm 封装包围盒间距。行列 MUX 各自邻近去耦，分压电阻归入行扫描区。电极接口沿上边和右边布置，面向相应边缘预留插拔方向。适配 A000005 的 Nano 排母按同一机械组放置，逐针核查排距、针距、孔径和 USB 侧。45×18 mm 宿主包络之外，沿 USB 口预留 10 mm 宽的插拔走廊，该值是布局裕量。

`pcb_Document.save` 返回后在 12 秒内从磁盘读取 PCB 文档头和实际器件位置。归档再用新的会话核对关联、真实 PCB 器件、坐标、铜层、板框、网络与 DRC。采集原始 `checkDetailed` 返回及实际飞线列表。`No Connection` 只有归属实际已命名飞线网络时才计为预期未布线。规则检查失败项或其他告警会让 PCB 验收失败。 [嘉立创EDA CLI 文档](https://prodocs.lceda.cn/cn/api/guide/cli.html)
