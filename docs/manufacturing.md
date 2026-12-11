# 制造交付模块（V0.6.0）

> 范围：`src/arrayboard/manufacturing/`、`src/arrayboard/js/mfg_export_all.js`、
> `tests/test_manufacturing.py`。本模块不修改 `agent.py`、`domain/`、`planner.py`、`cli.py`。
> 真实 EDA 的 J1 联调由 A 负责；本模块只保证离线可验证的接口、规则与打包。

## 1. 目标与边界

**做**：把已有 EDA 工程导出为可交付的制造包，并给出结构化验收结论。

- Gerber ZIP（含钻孔层）
- 钻孔文件（从 Gerber ZIP 提取并单独归档）
- BOM（CSV / XLSX）
- PnP（CSV；兼容 EDA 的 UTF-16LE + TAB）
- Protel2 `.net` 与 EasyEDA `.enet`
- 文件清单、逐文件 SHA-256 / CRC32、外层 ZIP 的 CRC 与 SHA-256
- 工程版本、导出文件版本、EDA 版本一致性
- 导出成功与制造放行分离

**不做**：DFM 规则引擎、Gerber 图形正确性评审、下单/打板、上传任何制造平台、四层板。

## 2. 复用来源（Task 02）

| 来源 | 复用了什么 |
|---|---|
| `03_基准实验/.../tools/eda_bridge/bridge.py` | Gerber ZIP 的 `testzip()` CRC 检查、Excellon 钻孔存在性、产物 SHA-256 留档思路 |
| 同目录 `js/workflow.js` | `getGerberFile/getBomFile/getPickAndPlaceFile/getNetlistFile` 的真实调用参数；钻孔只能随 Gerber ZIP 导出 |
| `04_第三方技术调研/05_报告/06_下一阶段最小开发任务.md` M4/M5 | 交付物清单、SHA/CRC 要求、`.enet` + Protel2 双导出、P0/P1 阻断口径 |
| `04_第三方技术调研/01_源码/easyeda-schematic-review-skill` | `--source file --mode quick --no-ai` 离线审查路径、`report.json` 结构、退出码语义 |
| `build/v030/runs/tactile-4x4-nano-...` | 真实 Gerber ZIP / BOM XLSX / PnP 作为测试夹具（已复制到 `tests/fixtures/manufacturing/`，不依赖本地 build 目录） |

未从零重写：Gerber/钻孔/BOM/PnP 的真实导出仍由既有 EDA 后端执行；本模块负责验收、打包和放行。

## 3. 公开接口

```python
from arrayboard.manufacturing import (
    ManufacturingExporter, ManufacturingPolicy, ManufacturingRequest,
    DirectoryProvider, StaticProvider, ExportPayload,
    ReleaseAuthorization, verify_package, stamp_project_identity,
    SchematicReviewAdapter,
)
```

### 3.1 构造

```python
exporter = ManufacturingExporter(
    policy=ManufacturingPolicy(
        design_name="tactile-4x4-nano",     # 必须与工程/ BOM Project Title 一致
        design_version="0.6.0",             # 本次交付版本
        board_width_mm=45.0, board_height_mm=30.0,  # 用于 PnP 越界检查
    ),
    output_root="build/v050/manufacturing", # 受控输出根，构造时固定
    allowed_project_roots=["build/v050/runs"],  # 工程只能来自这些根
    provider=provider,                      # 受控导出后端
    clock=None,                             # 测试可注入固定时间
)
```

`ManufacturingPolicy` 由构建流程/配置构造，字段来自 `DesignPlan` 或 YAML，**不接受模型自由文本**。`design_name` 只允许 `[A-Za-z0-9._+-]`，从根上排除 `../` 注入。

### 3.2 导出

```python
result = exporter.export(ManufacturingRequest(project_dir=project_dir))
```

- `project_dir` 必须是绝对路径，且位于 `allowed_project_roots` 内；目录内必须恰好一个 `.eprj3`。
- `request.output_root` 若给出，必须等于构造时的 `output_root`，否则拒绝。
- 工程目录需在生成后调用 `stamp_project_identity(project_dir, design_name=..., design_version=..., spec_name=...)`。缺版本声明时导出照常完成，但验收 `MFG-VER-001` 阻断放行。

返回 `ManufacturingResult`：

| 字段 | 含义 |
|---|---|
| `status` | `packaged` / `blocked` / `export_failed` / `rejected` |
| `export_ok` | 必需文件是否全部产出且非空 |
| `checks_ok` | 制造验收是否无 error |
| `release_ready` | 可提交人工放行（不等于已放行） |
| `released` | 已记录人工放行 |
| `artifacts` | 各交付物在包内的绝对路径 |
| `package_zip` / `package_sha256` | 外层制造包与哈希 |
| `diagnostics` | 结构化诊断（稳定 code + detail） |

### 3.3 导出后端协议

```python
class ManufacturingProvider(Protocol):
    name: str
    def export(self, project_dir: Path, policy: ManufacturingPolicy) -> Sequence[ExportPayload]:
        ...
```

`ExportPayload(kind, filename, data)`：

- `kind ∈ {gerber, drill, bom, pnp, netlist, enet}`
- `filename` 只能是文件名（不能带目录）；落盘名由本模块决定
- `data` 为内存字节；本模块不执行任何 provider 提供的命令或路径

已提供 `DirectoryProvider`（从受控目录按固定 `{kind: 文件名}` 读取）与 `StaticProvider`（内存字节，测试/适配器使用）。

### 3.4 A 的集成方式（建议）

在 A 的 `eprj3` 或 `native_cli` 适配层新增一个 provider，内部调用既有导出能力，**不要修改本模块**：

```python
class Eprj3ManufacturingProvider:
    name = "eprj3"

    def __init__(self, backend):          # backend: Eprj3Backend
        self.backend = backend

    def export(self, project_dir, policy):
        value = self.backend._eda(        # A 可改为公开方法 export_manufacturing()
            "run", project_dir,
            ["--file", str(JS_DIR / "mfg_export_all.js"), "--pcb"],
            timeout=300, step="export_manufacturing",
        )
        payload = value.get("value", value)
        out = []
        for kind in ("gerber", "bom", "pnp", "netlist", "enet"):
            item = payload.get(kind)
            if item and item.get("b64"):
                out.append(ExportPayload(kind, item["name"], base64.b64decode(item["b64"])))
        return out
```

`native_cli` 侧用 `LcedaBackend._invoke(session, temp, "mfg_export_all", {"fileBase": ...})`，再把返回的 `b64` 转成 `ExportPayload`。`mfg_export_all.js` 的请求只有 `fileBase`，文件名由 JS 固定拼接；不要接受模型传入的脚本路径。

若 J1 发现 PCB 侧 `getNetlistFile(PROTEL2)` 不可用，provider 可继续使用既有原理图 `export.js` 已导出的 `netlist.net`，只从本脚本取 `.enet`；验收规则不变（两份网表仍须逐引脚一致）。

### 3.5 人工放行

```python
decision = exporter.authorize_release(result, ReleaseAuthorization(
    authorized_by="Yuan",                  # 独立人工角色
    authorized_at="2026-12-11T14:00:00+08:00",
    note="人工核对 Gerber/BOM/PnP 后放行",
    scope=result.package_sha256,           # 必须是当前包哈希
))
```

拒绝条件：`release_ready=False`、放行人为 `agent/model/assistant/auto/bot/system/ai/llm`、`decision != "release"`、备注为空、`scope` 与当前包哈希不符、放行前完整性复算失败。通过后写入 `release_decision.json` 并移除 `BLOCKED.txt`。

### 3.6 复算

```python
report = verify_package(package_dir)
# IntegrityReport(ok, package_sha256, checked, errors)
```

复算内容：manifest 中每个文件的 bytes/SHA-256/CRC32、`SHA256SUMS.txt`、外层 ZIP 的 SHA-256、ZIP `testzip()`、ZIP 条目与磁盘文件逐条哈希、未列入清单的额外文件。

## 4. 交付包结构

```text
tactile-16x16-nano-0.6.0-mfg-20261211-074952-c1b145e7/
  artifacts/
    gerber.zip
    drill/Drill_PTH_Through.DRL
    drill/Drill_PTH_Through_Via.DRL
    bom.xlsx
    pnp.csv
    netlist.net
    design.enet
  manifest.json              清单 + 工程指纹 + 策略 + 逐文件 SHA/CRC
  SHA256SUMS.txt             sha256sum -c 可直接用
  manufacturing_package.zip  外层包（固定时间戳，输入相同则哈希相同）
  acceptance.json            验收结果（export_ok / checks_ok / release_ready）
  verification.json          ZIP SHA-256、逐条 CRC、哈希一致性
  BLOCKED.txt                仅验收未通过时存在
  release_decision.json      仅人工放行后存在
```

`manifest.json` 不记录 ZIP 自身哈希（避免自引用）；ZIP 哈希在 `verification.json` 与 `ManufacturingResult.package_sha256`。

## 5. 验收规则

| Check | 内容 | 主要诊断 |
|---|---|---|
| `artifacts.required` | 必需交付物齐全、非空、未超限 | `MFG-ART-001..004` |
| `paths.safety` | ZIP 条目/文件名无绝对路径、盘符、`..` | `MFG-PATH-003` |
| `gerber.zip` | ZIP 可读、CRC、无重复条目、铜层/丝印/阻焊/板框、Gerber `%FS`+`%ADD`+`M02` | `MFG-ZIP-001..006` |
| `drill.files` | Gerber ZIP 内存在 Excellon；M48/METRIC/刀具/坐标/M30 | `MFG-DRILL-001..005` |
| `bom.structure` | 表头探测、数量与位号数一致、位号不重复 | `MFG-BOM-001/005` |
| `bom.attributes` | Footprint / Supplier Part / Manufacturer Part / Value 完整；LCSC 编号格式 | `MFG-BOM-002/003` |
| `bom.refs` | BOM 位号与网表位号完全一致 | `MFG-BOM-004` |
| `pnp.structure` | 必需列、坐标/旋转/层可解析、位号不重复 | `MFG-PNP-001/002/005` |
| `pnp.coverage` | PnP 覆盖 BOM 全部位号；坐标在板框内 | `MFG-PNP-003/004` |
| `netlist.structure` | Protel2 与 `.enet` 均可解析 | `MFG-NET-001` |
| `netlist.consistency` | 两份网表逐引脚网络名一致 | `MFG-NET-002` |
| `version.project` | 工程 `design_name/design_version` 与策略一致 | `MFG-VER-001/002` |
| `version.exports` | BOM Project Title、钻孔文件 EDA 版本与工程一致 | `MFG-VER-002` |
| `version.stable` | 导出前后工程源码指纹不变 | `MFG-VER-003` |
| `package.integrity` | 打包后 SHA/CRC 复算 | `MFG-INT-001` |

error 阻断 `release_ready`；warning 只记录。解析失败会额外给出 `MFG-BOM-006 / MFG-PNP-006 / MFG-NET-004 / MFG-ENET-006 / MFG-DRILL-005 / MFG-ZIP-006` 等细节 code。

## 6. 原理图审查（Task 04）

官方 `easyeda-schematic-review-skill` 的离线路径：

```bash
node <skill>/scripts/review.mjs run \
  --source file --netlist design.enet \
  --mode quick --no-ai --no-screenshots --lang zh \
  --out <受控输出目录>
```

Python 接入：

```python
adapter = SchematicReviewAdapter(
    skill_dir=os.environ["ASDA_SCHEMATIC_REVIEW_SKILL"],
    allowed_input_roots=["build/v050/runs"],
    output_root="build/v050/reviews",
)
result = adapter.review("build/v050/runs/.../design.enet")
for finding in result.findings:
    print(finding.severity, finding.rule_id, finding.message)
```

- 只读：不调用 create/modify/save/order/openProject；输出只写 `output_root`。
- 固定命令：不接收模型提供的参数；`--no-ai` 保证不调用付费模型。
- 结构化：读取 `report.json`（或 `findings.final.json`），归一化为 `ReviewFinding`。
- 状态：`ok`（退出码 0）、`partial`（有 findings 但非零）、`blocked`（Node/skill/输入不满足）、`failed`（超时/其他）。
- 已知限制：只支持 `.enet`（不支持 Protel2）；file 模式无原理图截图；AI 段需要宿主，不在本模块内；`coverage.rulesEvaluated` 不是“已执行规则集”，不要当覆盖率。
- P0/P1 的阻断策略由 A 的领域层决定：`blocking_findings(result, waivers=...)` 直接返回未豁免的 P0/P1。建议写入 DesignPlan 的 `erc_review` 段并保留 `report.html` 路径。

## 7. 测试

```bash
# 制造模块（29 项，含真实产物与七类失败注入）
PYTHONPATH=src ../01_参赛仓库/.venv/Scripts/python.exe -m pytest tests/test_manufacturing.py -q

# 原理图审查（需要 Node 18+ 与本地 skill）
ASDA_SCHEMATIC_REVIEW_SKILL=<skill_dir> PYTHONPATH=src \
  ../01_参赛仓库/.venv/Scripts/python.exe -m pytest tests/test_manufacturing.py -q

# 全量离线回归（不跑真实 EDA）
PYTHONPATH=src ../01_参赛仓库/.venv/Scripts/python.exe -m pytest --ignore=tests/test_real_cli.py -q
```

覆盖：ZIP 损坏/截断、钻孔缺失、BOM 属性缺失、PnP 缺件/越界、工程版本不一致、导出失败、路径越界（工程根、输出根、文件名、ZIP 条目）、包哈希复算、人工放行拒绝、`.enet` 与 Protel2 不一致、真实 XLSX/UTF-16 PnP 解析、审查适配器离线运行、制造 JS 契约（Node mock EDA）。

夹具来源说明：`gerber.zip` / `bom.xlsx` / `pnp.csv` 是 V0.3.0 真实 EDA 导出；`netlist.net` 与 `design.enet` 由该 4×4 设计的 `expected.net` 连接关系派生，用于让 BOM/PnP/网表交叉校验可复现，**不代表一次真实的 `.enet` 导出**。真实 `.enet` 的字段差异（尤其物料属性缺失）已在第 8 节列为 J1 待验证项。

## 8. 已知限制 / 后续验证

1. **真实 EDA 已完成 4×4/8×8/16×16**：V0.5.0-J1 与 V0.6.0 均通过 `NativeCliManufacturingProvider` 实跑；客户端版本变化后仍需复核 `getNetlistFile(..., PROTEL2)` 与原理图 Protel2 逐引脚一致。
2. **BOM/PnP 列名随客户端语言变化**。解析器支持中英文别名与表头前 20 行探测；若企业版列名不同，补别名而不是改规则。
3. **PnP 旋转/镜像语义未做封装级校验**。本模块只校验列存在、数值有效、位号覆盖与板框范围；贴装方向仍需人工/DFM 复核。
4. **Gerber 只做结构校验**（层齐全、`%FS`/`%ADD`/`M02`、CRC），不证明图形正确；DFM 由后续模块或人工完成。
5. **钻孔只能随 Gerber ZIP 导出**。官方没有独立钻孔 API；若某客户端版本未生成 `.DRL`，`MFG-DRILL-001` 会阻断，需检查 `metallicDrillingInformation/nonMetallicDrillingInformation/drillTable` 参数。
6. **`.enet` 属性不完整**。实测 `.enet` 可能没有 Value/Supplier Part；BOM 属性校验只以 BOM 为准，不要求 `.enet` 带物料字段。
7. **包哈希确定性**依赖固定时钟；生产默认使用当前 UTC 时间，因此同一工程不同时间的包哈希不同，这是预期行为（manifest 记录 `generated_at`）。
