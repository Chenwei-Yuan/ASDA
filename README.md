# 阵列板 Copilot

> 面向柔性触觉阵列的读出板自动设计 Agent
>
> 参赛：嘉立创EDA「AI驱动硬件开发工具生态热身赛」· AI Agent 赛道
> 官方方向：#8 窄域量产级板卡端到端自动设计 Agent（精密传感器采集前端）
> 话题：`#嘉立创EDA AI生态热身赛`

输入「几行几列、什么主控、多大板框」，自动在嘉立创EDA专业版里生成一套可打样的触觉阵列读出板工程：原理图、PCB、BOM、Gerber、引脚对照表和验收报告。

---

## 1. 解决什么问题

柔性触觉阵列的读出板是典型的窄域量产板卡。每换一次阵列规模（4×4、6×6、8×8、16×16），硬件工程师都要重复：

1. 重新分配行/列扫描地址；
2. 重画 CD4051（或 CD4067）级联原理图；
3. 重排 PCB、重核封装；
4. 重出 BOM、Gerber、引脚表；
5. 再写一遍测试说明。

现有 EDA 的 AI 功能大多停留在“聊天”和“单步操作”，没有把「阵列参数 → 可制造工程」这条链路真正跑通。

**阵列板 Copilot 把这条链路做成一个垂直 Agent。**

---

## 2. 支持矩阵（v1）

| 案例 | 阵列 | 扫描 | 宿主 | 阵列连接器 | 状态 |
|---|---|---|---|---|---|
| T1 | 4×4 | 2× CD4051 | Arduino Nano | 1× 1×8 排针 | Mock 通过，待真实 EDA 验证 |
| T2 | 8×8 | 2× CD4051 | Arduino Nano | 2× 1×8 排针 | Mock 通过，待真实 EDA 验证 |
| T3 | 16×16 | 4× CD4051 | Arduino Nano | 4× 1×8 排针 | Mock 通过，待真实 EDA 验证 |

**v1 明确不做**：ESP32/其它宿主、CD4067、全自动高速布线、多品牌器件替代、外壳结构。

---

## 3. 它是怎么工作的

```text
自然语言 / YAML
      │
      ▼
┌──────────────┐
│ 规格解析与校验 │  rows/cols/host/board/mux
└──────────────┘
      │
      ▼
┌──────────────┐
│ 电气规划器     │  扫描拓扑、地址表、去耦、连接器引脚表、BOM
└──────────────┘
      │ plan.json
      ▼
┌──────────────┐
│ EDA 执行器     │  lceda-pro open / invoke --ext-uuid eda
│               │  createProject → 放器件 → 连网络 → DRC → 导出
└──────────────┘
      │
      ▼
┌──────────────┐
│ 验收与报告     │  网表比对、DRC、BOM、Gerber、引脚表、截图
└──────────────┘
```

### 3.1 电气规划

- 每 8 路电极用 1 颗 CD4051；行、列分开扫描。
- 行 mux 的 COM 接 ADC，列 mux 的 COM 接 +5V 激励。
- 地址线 A/B/C 按轴共享；16×16 增加 `ROW_EN1` / `COL_EN1` 两组使能。
- 每个 mux 配 100nF 去耦；ADC 加 10k 下拉。
- 输出每个电极的「mux → 通道 → 地址码 → 主控引脚 → 连接器引脚」对照表。

### 3.2 EDA 执行

通过嘉立创EDA专业版官方 CLI：

```text
lceda-pro open
lceda-pro invoke --session <id> --ext-uuid eda --code <js> --args <json>
lceda-pro session close --session <id> --destroy
```

三段 JS 分别负责：

| 脚本 | 作用 |
|---|---|
| `create.js` | 创建 `.eprj3` 工程并打开，返回工程目录 |
| `place.js` | 检索器件、放置、写位号、读引脚坐标、放网络端口、DRC |
| `export.js` | 导出网表、BOM、原理图 PNG |
| `pcb.js` | 板框、导入变更、自动布局、自动布线、PCB DRC、Gerber（可选） |

### 3.3 验收

- 解析 Protel2 网表，逐网络比对「规划连接」与「实际连接」。
- 原理图 DRC 违规数必须为 0。
- 生成 `acceptance_report.md`、`pinmap.csv`、`BOM.csv`、`netlist.net`。

---

## 4. 快速开始

### 4.1 环境

- Windows 10/11
- Python 3.10+
- 嘉立创EDA专业版 V4.1.60+（真实模式必需）
- Node.js 18+（CLI 运行环境，安装包会带）

### 4.2 安装

```powershell
git clone <your-repo-url>
cd arrayboard-copilot
python -m pip install -e .
```

### 4.3 先跑 Mock（不需要 EDA）

```powershell
python -m arrayboard plan specs/08x08_nano.yaml
python -m arrayboard run specs/08x08_nano.yaml --backend mock
```

预期：`[PASS] backend=mock ... netlist_errors=0`，并在 `build/mock/tactile-8x8-nano/` 下生成 BOM、引脚表、网表、验收报告。

### 4.4 再跑真实 EDA

1. 手动启动嘉立创EDA专业版并登录。
2. 确认 CLI 能连上：

```powershell
python -m arrayboard doctor
```

预期：

```json
{
  "ok": true,
  "connected": true,
  "endpoint": "http://127.0.0.1:xxxxx"
}
```

3. 生成 8×8 原理图：

```powershell
python -m arrayboard run specs/08x08_nano.yaml --backend lceda
```

4. 加 PCB 阶段（板框、布局、布线、Gerber）：

```powershell
python -m arrayboard run specs/08x08_nano.yaml --backend lceda --pcb
```

### 4.5 自然语言输入

```powershell
python -m arrayboard parse "做一块 8×8 的触觉阵列读出板，板框 50×35mm" --out specs/generated.yaml
```

接大模型（OpenAI 兼容接口）：

```powershell
$env:LLM_API_KEY="sk-..."
$env:LLM_BASE_URL="https://api.deepseek.com/v1"
$env:LLM_MODEL="deepseek-chat"
python -m arrayboard parse "..." --out specs/generated.yaml --llm
```

---

## 5. 命令一览

| 命令 | 作用 |
|---|---|
| `python -m arrayboard doctor` | 检查 `lceda-pro` 是否连接编辑器 |
| `python -m arrayboard plan <spec>` | 只做电气规划，输出器件/网络/BOM |
| `python -m arrayboard run <spec> --backend mock` | 无 EDA 的回归测试 |
| `python -m arrayboard run <spec> --backend lceda [--pcb]` | 真实生成工程 |
| `python -m arrayboard run-all --backend mock` | 跑全部 3 个案例 |
| `python -m arrayboard parse "<文本>" --out <yaml>` | 自然语言 → 规格 |
| `python -m arrayboard verify <spec> <netlist>` | 用已有网表核对规划 |

---

## 6. 产物说明

一个案例跑完后，工程目录下应有：

| 文件 | 说明 |
|---|---|
| `*.eprj3` | 嘉立创EDA专业版工程 |
| `netlist.net` | Protel2 网表 |
| `BOM.csv` | 自算 BOM（含立创编号、位号、数量） |
| `eda_BOM.csv` | EDA 导出的 BOM（真实模式） |
| `pinmap.csv` | 电极 → mux → 地址 → 主控 → 连接器引脚表 |
| `host_pins.csv` | Nano 排针逐脚映射 |
| `schematic.png` | 原理图截图（真实模式） |
| `acceptance_report.md` | 验收报告（PASS/FAIL + 统计 + DRC + 网表比对） |
| `plan.json` | 完整设计计划，可复现 |

---

## 7. 目录结构

```text
arrayboard-copilot/
├── config/
│   ├── parts.yaml          # 器件库映射（立创编号、引脚、通道）
│   └── hosts.yaml          # 宿主排针映射（Nano）
├── specs/
│   ├── 04x04_nano.yaml
│   ├── 08x08_nano.yaml
│   └── 16x16_nano.yaml
├── src/arrayboard/
│   ├── spec.py             # 规格模型与校验
│   ├── planner.py          # 电气规划器
│   ├── netlist.py          # Protel2 解析与比对
│   ├── backend.py          # 后端抽象与统一收尾
│   ├── mock.py             # Mock 后端
│   ├── lceda.py            # 嘉立创EDA CLI 后端
│   ├── agent.py            # 自然语言 → 规格
│   ├── report.py           # BOM / 引脚表 / 验收报告
│   ├── cli.py              # 命令行
│   └── js/                 # 在 EDA 里执行的 JS
├── tests/
├── docs/
├── scripts/
├── ACCEPTANCE.md
└── README.md
```

---

## 8. 已知限制（v1，如实写）

1. **真实 EDA 链路尚在联调**：当前仓库的 3 个案例先通过 Mock 后端验证规划、网表比对和报告链路；`lceda` 后端代码已完成，但需要在安装专业版的机器上跑通并留档。
2. **只支持 Nano + CD4051 + 1×8 排针**：ESP32、CD4067、FPC 连接器在路线图中。
3. **PCB 阶段是实验性的**：自动布局/自动布线的质量不做保证；v1 验收以原理图闭环、BOM、网表、DRC 为主，PCB 结果单独记录。
4. **网络连接方式**：v1 用网络端口（net port）连接，优先保证电气正确和可验证；后续会改成更接近人工画法的总线走线。
5. **不做器件替代**：BOM 只保证所列立创编号；缺货时报告失败，不自动换料。

---

## 9. 开发计划与验收

- 10 周里程碑：[`../02_开发记录/10周计划.md`](../02_开发记录/10周计划.md)
- 验收表：[`ACCEPTANCE.md`](ACCEPTANCE.md)
- 报名立项底稿：[`../00_报名立项/立项表.md`](../00_报名立项/立项表.md)

---

## 10. License

MIT，见 [`LICENSE`](LICENSE)。
