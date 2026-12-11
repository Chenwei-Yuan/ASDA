# 第三方组件声明与复用边界

ASDA V0.4.1（含 V0.3.0）只通过**独立进程**调用第三方 Skill/工具，不把其源码复制进本仓库，也不修改其许可证文件。源码检出位置、版本和 commit 记录在 `third_party.lock.json`。

## 运行时实际调用

| 组件 | 版本 / commit | 许可证 | 调用方式 | 用途 |
|---|---|---|---|---|
| easyeda-eprj3-skill | 2.2.11 / `acb1ed3a8c25cd4365cff95198885e46902b054d` | MIT | `node scripts/build.js`、`node scripts/eda.js` | 工程文件生成、系统库实例化、原理图/PCB 落盘、客户端自动布线、制造导出 |
| 嘉立创 EDA 专业版 CLI | 4.1.126.e878aa07 | 商业软件，按本机许可使用 | `lceda-pro` 子进程 | 打开工程、自动布线、DRC、网表、Gerber/BOM/PnP |

eprj3-skill 的源码、测试和文档不进入 ASDA 仓库；ASDA 只生成 `design.json` 并读取其 `build.json`/CLI JSON 结果。若分发包含 eprj3 源码的安装包，必须同时保留其 MIT LICENSE。

## 已评估但未接入生产链路

| 组件 | 版本 / commit | 许可证 | 状态 |
|---|---|---|---|
| easyeda-agent | 1.25.2 / `87bc690563209ef0f53366357198d89409ce2d79` | MIT；NOTICE 含 Apache-2.0 的 `Easy_EDA_PCB_Beautify` 4 个文件 | 未接入。官方 quick-start 明确要求宿主 V4（推荐 4.1.60+），本机 4.1.126 满足；manifest `engines.eda ~3.2.0` 与文档冲突，不能据此判 4.x 不兼容。连接器未侧载，完整链路未验证。`pcb layout` 离线求解器已实跑 6/6，可作为独立 sidecar 候选。 |
| easyeda-schematic-review-skill | 0.0.2 / `9158d0ee061f625abb6438081d93ace17ceb7297` | Apache-2.0 | 只读审查候选；未接入生成链路 |
| easyeda-cli-skill | `0bbcd31e0903db6b4ca2db35129d8a68fea27bb0` | Apache-2.0 | 仅用于环境/CLI 能力核对 |
| easyeda-mcp | `424ea0c367fc260973c0a1a6e830dddaa10939ef` | Apache-2.0 | 未验收，不引入 |
| pcbpilot | 0.12.11 / `a1137f25a72ce19aec57d375f7f34b5a486dc656` | MIT + Apache-2.0 片段 | 不引入（体积、自动更新、GPL 仿真器依赖） |

## 原创性与责任边界

- **工程文件生成**：eprj3-skill 负责按声明式 `design.json` 写 `.eprj3`/`.esch2`/`.epcb2`。
- **布局规划**：ASDA `Eprj3Backend` 生成板框、器件坐标和原理图引脚标签；没有复制任何历史工程的走线。
- **自动布线**：嘉立创 EDA 客户端 `pcb_Document.autoRouting`；ASDA 不把客户端走线宣称为自研算法。
- **网表/DRC/验收**：ASDA 逐引脚比对、客户端 DRC、独立重开和报告生成。
- 本仓库不包含上述第三方项目的源代码；`01_参赛仓库/.gitignore` 与调研目录共同阻止源码误提交。

## 许可证文本

各项目的完整 LICENSE/NOTICE 在其源码检出根目录保留。ASDA 自身代码的许可证以仓库根 `LICENSE` 为准；本文件不改变任何第三方许可证条款。
