# 阵列板 Copilot V0.5.0-A 架构

```text
自然语言/YAML → 需求抽取 → 参数来源确认 → 领域决策 → DesignPlan
                                                   ↓
           报告 ← 网表 / BOM / DRC / 格式校验 ← 保存、回读、归档 ← 真实 EDA
```

`agent.py` 负责自然语言到 `Requirement` 的抽取；`domain/requirements.py` 统一校验并记录显式值、默认假设与待确认项。`spec.py` 保留旧 YAML 入口。`planner.py` 按行列数计算复用器、地址、使能、连接器、分压与去耦。器件编号、EDA 封装、通道脚位和 Nano 排针定义来自 `config/`。真实入口为 `lceda.py` 和 `js/`。`netlist.py`、`report.py` 供真实和 Mock 后端共用。`domain/feedback.py` 只处理用户显式 overrides 的有限纠错。

## V0.2.3 制造准备整改

- 阵列接口角色由 `spec.array.connector` 决定：`header-1x8`（公针）或 `header-1x8-female`（母座）。8×8 用母座，4×4/16×16 保持公针。
- 去耦布置改为 0.2 mm 网格穷举，目标 `d(VDD,pad1)+d(pad2,GND)`，pad1 不得离 VDD 超过 4.0 mm；硬约束仍是板边、器件间隙和 Nano/USB 禁布区。
- 工程格式校验不再接受白名单：`pcb.repair_editor_records` 在 EDA 会话关闭后对归档快照补齐官方 schema 必填字段，再由 `project_format.json` 以 `error=0` 判定。
- 归档快照是交付物；编辑器再保存不会覆盖修复后的文件。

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

## V0.2.2 自动布局与布线

```text
已核对 PCB → 面向制造布局（去耦贴近、禁布区、通道）
   → route.routing_plan（分类/优先级/铜层方向）→ 官方引擎 startAutoRouting 逐档尝试
   → 回读铜箔 → 几何连通性 + 短路 + 游离铜 + DRC 判定 → 保存 → 磁盘核对 → 归档重开
```

布局在 V0.2.1 基础上只做位置优化，不改拓扑、板框、封装与规则。`pcb._cap_placement` 以 VDD 焊盘为起点枚举方向、距离与旋转，最小化 `dist(pad1→VDD)+dist(pad2→GND)`；`fits` 统一校核板边、器件间距、Nano 包络与 USB 禁布区；放置顺序固定为 mux → 分压电阻 → INH 上拉 → 去耦电容，避免抢占。三案去耦到供电焊盘由约 4.13 mm 降至 2.2 mm。

布线由 `route.py` 规划、`js/route.js` 执行。网络分类为 `PWR/GND/ADC/ADDR/ELECTRODE/SIGNAL`，优先级 40/30/25/20/10/15；铜层按板层取 `[1,2]` 或 `[1,2,15,16]`，层方向 H/V 交替并在第二档翻转；重试阶梯为 `ultra-fast/HV → ultra-fast/VH → ultra-fast/relaxed → completion/classic`，达到飞线 0 且无 DRC 违规即停止。引擎返回的 jobId 由 `getAutoJobStatus` 轮询，经典档用阻塞式 `autoRouting`。

判定不信任引擎自报。按真实焊盘形状（圆、胶囊、矩形）与走线宽度重建铜箔，过孔视为贯通所有铜层，通孔焊盘按 layer 12 处理；并查集求同网连通岛，同时检查跨网接触、无网络铜以及铜是否真的落在焊盘上，容差 0.012 mm。`evaluate` 汇总为“剩余飞线 / 物理连通 / 短路 / 游离铜 / 无网络铜 / DRC”六类原因，`diagnose` 给出逐网诊断。保存后 `pcb.persisted_routing` 核对磁盘 LINE/VIA 记录数，重开时再次复算并比对 `matches_original`。

保存后的时序坑：`pcb_Document.save()` 返回时 PCB 页签仍激活，`dmt_Project.getCurrentProjectInfo()` 会短暂（实测超过 28 s）返回空。布线阶段因此不读项目树，改用激活 PCB 的 `getCurrentPcbInfo()` 确认身份，必要时重新 `openDocument/activateDocument/waitForDocumentReady`。

## V0.4.1 阵列领域决策层

```text
需求 YAML → domain.requirements（显式/默认/宿主能力/待确认来源）
         → domain.electrical（bank/数字 GPIO/ADC/分压/灵敏度/扫描与输出帧率/电流/机械占位）
         → domain.decision（硬约束 + conditional/needs_confirmation/not_implemented）
         → domain.pipeline（选中拓扑与有效需求 → 唯一 DesignPlan）
         → plan_consistency.json → native_cli / 真实 EDA
```

- `domain/knowledge.py` 只提供分层事实和拓扑参数；`model_implemented=false` 的拓扑不计算、不选择。
- `domain/electrical.py` 产生所有数值，模型不代填；`gpio_available` 只统计数字 GPIO，ADC 单独校验；灵敏度单位固定 mV/kΩ（V/Ω ×1e6）。
- `domain/decision.py` 只有 `selected` 可进入工程；预算跨上限为 `conditional`，关键参数缺失为 `needs_confirmation`，未知宿主为 `blocked`。
- `domain/pipeline.py` 是单一可信设计数据源：Rref、宿主、供电、ADC、连接器、板框从需求传入 DesignPlan；旧 spec 只做交叉核对，不一致即失败。
- 公开仓库只带脱敏 `config/domain/array_knowledge.yaml`；私有实验知识通过 `ASDA_DOMAIN_KNOWLEDGE` 或 `--knowledge` 加载。
- 真实执行仍走 V0.3.0 的 `ExecutionBackend`：`native_cli` 默认，`eprj3` 实验性；领域决策不直接生成走线。


## V0.5.0-A Agent 核心层

```text
自然语言 → agent.parse_requirement_rules / requirement_from_text
        → Requirement（显式值 / 默认假设 / 待确认）
        → DecisionEngine（硬约束 + conditional / needs_confirmation / blocked）
        → DesignPlan（domain.pipeline）
        → native_cli / mock
        → feedback.py（用户显式 overrides，最多 2 次）
```

- `agent.py` 保留旧 `parse_text_rules` / `spec_from_text`，新增 `parse_requirement_rules`、`requirement_from_text`、`evaluate_text`。LLM 只抽取用户明确说出的字段，不补造电阻、成本、帧率、板框或宿主能力。`source_guard.py` 双向核对原文显式字段：补造剔除、遗漏转待确认、写错或原文冲突失败关闭。
- `requirements.py` 统一 `requirement_from_mapping` 校验入口；`constraints.board_max_mm` 缺失时标 `unconfirmed`，只有 `accept_default_board: true` 才使用 50×35 mm；`output_overhead_ms` 缺失且存在 `min_fps` 时同样 `unconfirmed`。自然语言需求 YAML 带 `draft` 元数据（状态、原文 SHA-256、待确认/已确认字段），`load_requirement` 会恢复 `pending_fields`，旧的结构化需求无 `draft` 仍按原语义加载。
- `electrical.py` 的 `pending_reasons` 区分 `hard_failure`、`conditional`、`pending`；板框/输出开销属于工程可执行性前置条件，由候选逐项暴露，不整体短路决策。
- `decision.py` 的 `needs_confirmation` 汇总所有候选 pending；未知宿主优先 `blocked`；评分使用 `digital_gpio_needed` 与完整 `output_fps`，`fps_basis=scan` 时才使用 `scan_fps`，`score_inputs` 保留审计字段。
- `feedback.py` 的 `CorrectionLoop` 最多 2 次，只接受用户显式 overrides；每轮记录 Requirement、overrides、决策状态、反馈；不自动放宽硬约束、不加预算、不把失败工程标记为成功。只有覆盖了对应 pending 字段，才从待确认集合中移除；未覆盖项继续阻断。
- `pipeline.py` 的 `build_plan_from_decision` 拒绝非 `selected` 或仍有 `pending_fields` 的需求，防止绕过决策直接生成工程。
- `cli.py` 的 `agent-run` 把证据写入 `--out` 根目录，真实工程写入 `--project-dir` 时间戳目录；`decide`/`decide-run` 失败时写 `feedback.json`，真实执行/重开失败不会静默返回成功。
