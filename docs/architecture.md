# 架构说明

## 1. 设计目标

把「触觉阵列参数 → 可制造读出板工程」做成一条可复现的流水线，而不是一次性的脚本。

三个硬约束：

1. **可验证**：每一步都有结构化输出，能自动比对，不靠人眼看图。
2. **可复现**：同一份 YAML、同一版本 EDA，输出应一致；失败要能定位到具体引脚。
3. **窄而深**：v1 只做 Nano + CD4051 + 1×8 排针，把这一条链路做透。

## 2. 模块边界

| 模块 | 输入 | 输出 | 不做什么 |
|---|---|---|---|
| `spec.py` | YAML | `DesignSpec` | 不做电气规划 |
| `planner.py` | `DesignSpec` + config | `DesignPlan`（器件/连接/BOM/引脚表） | 不碰 EDA |
| `netlist.py` | 网表文本 + `DesignPlan` | 差异列表 | 不生成工程 |
| `backend.py` | `DesignPlan` | `RunResult` + 统一产物 | 不关心后端实现 |
| `mock.py` | `DesignPlan` | 假工程 + 真网表 | 不代表真实 EDA |
| `lceda.py` | `DesignPlan` | 真工程 + 导出文件 | 不实现电气规则 |
| `agent.py` | 自然语言 | YAML | 不做布局 |
| `report.py` | `DesignPlan` + 结果 | CSV/Markdown | 不修改工程 |

## 3. 数据流

```text
spec.yaml
  └─ load_spec() → DesignSpec
        └─ build_plan() → DesignPlan
              ├─ to_dict() → plan.json → create.js / place.js / export.js
              ├─ BOM.csv
              ├─ pinmap.csv
              └─ host_pins.csv
        └─ backend.run()
              ├─ MockBackend → 假工程 + Protel2 网表
              └─ LcedaBackend → .eprj3 + 真实网表 + PNG
                    └─ verify_netlist() → acceptance_report.md
```

## 4. 关键设计决策

### 4.1 为什么先做规划器，再碰 EDA

EDA 里的错误难定位：可能是器件没搜到、引脚坐标读错、网络端口没连上、DRC 规则太严。
先把电气规则固化成纯 Python，能用单元测试覆盖；EDA 只负责“执行”。

### 4.2 为什么用网络端口而不是逐根走线

v1 的目标是电气正确 + 可验证。网络端口（net port）按网络名连接，避免复杂的走线避障算法；等原理图闭环稳定后，再把关键网络改成总线走线。

### 4.3 为什么 CD4051 引脚表要手写

CD4051 的引脚顺序不是 CH0..CH7 顺序排列：

```text
CH0=13, CH1=14, CH2=15, CH3=12, CH4=1, CH5=5, CH6=2, CH7=4
COM=3, INH=6, VEE=7, VSS=8, C=9, B=10, A=11, VDD=16
```

这是最容易写错的地方，所以在 `config/parts.yaml` 里显式列出，并配单元测试。

### 4.4 为什么 16×16 用 4 颗 CD4051 而不是 CD4067

- 复用同一个器件、同一套验证逻辑，BOM 更简单；
- 16×16 需要 2 颗行 mux + 2 颗列 mux，地址共享、使能分组；
- 避免引入 24 脚 CD4067 的新封装和新错误面。

### 4.5 为什么 Nano 排针要显式映射

Nano 的 D2–D13 不在同一排，D13 在模拟侧第 1 脚，D2 在数字侧第 11 脚。
如果按“顺序排针”想当然接线，PCB 会直接报废。`config/hosts.yaml` 把每个排针脚号到信号名固定下来。

## 5. 扩展点

### 5.1 新增宿主（ESP32 / XIAO）

1. 在 `config/hosts.yaml` 增加 `esp32` / `xiao` 的排针映射；
2. 在 `spec.py` 放开 `host.board` 枚举；
3. 在 `planner.py` 的 `digital_map` 增加该宿主的控制引脚；
4. 增加一个 `specs/08x08_esp32.yaml` 和对应测试。

### 5.2 新增扫描芯片（CD4067）

1. 在 `config/parts.yaml` 增加 `cd4067` 的引脚/通道表；
2. 在 `planner.py` 把“每 8 路一颗”改成“每 16 路一颗”；
3. 增加 16×16 单颗 CD4067 的对照案例。

### 5.3 新增连接器（FPC）

1. 在 `config/parts.yaml` 增加 FPC 型号与脚数；
2. 在 `planner.py` 把 `connector_count` 的计算从“每 8 路”改成“按连接器脚数”；
3. 在 `spec.py` 放开 `array.connector` 枚举。

## 6. EDA CLI 调用约定

- 所有调用都带 `--ext-uuid eda`；
- 每段 JS 的返回值必须是 JSON 可序列化对象；
- 失败必须 `throw new Error(...)`，由 CLI 转成 `ok:false`；
- Python 侧对每段调用记录 `step / ok / 耗时 / 返回摘要`；
- 不把大段二进制塞进 JSON，文件通过 `sys_FileSystem.saveFileToFileSystem` 落盘。

## 7. 已知技术债

1. `place.js` 的网络端口直接放在引脚坐标上，视觉上可能重叠；需要改成“短线 + 端口”或网络标签。
2. `pcb.js` 的 Gerber 导出参数用的是默认值，尚未逐项核对层设置。
3. 自动布线质量未评估；v1 只记录 DRC 结果。
4. 安装孔、丝印、装配图尚未实现。
5. 多模型兼容性只做了接口预留，尚未实测。
