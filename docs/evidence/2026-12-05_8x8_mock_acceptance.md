# 验收报告｜8×8 触觉阵列读出板

- 工程名：`tactile-8x8-nano`
- 生成时间：2026-12-05 15:29:39
- 后端：`mock`
- 结论：**PASS**

## 1. 规格

- 阵列：8 行 × 8 列，共 64 个交叉点
- 电极：16 条
- 扫描：1 颗行 mux + 1 颗列 mux
- 宿主：nano @ 5.0 V，ADC = A0
- 板框：50.0 × 35.0 mm，2 层

## 2. 生成统计

- 器件：9 个
- 连接：65 条
- 网络：25 个
- BOM 行：5 行

## 3. 检查结果

- 原理图 DRC：PASS
- 网表比对：PASS

## 4. 产物

- bom: `build\mock\tactile-8x8-nano\BOM.csv`
- pinmap: `build\mock\tactile-8x8-nano\pinmap.csv`
- host_pins: `build\mock\tactile-8x8-nano\host_pins.csv`
- netlist: `build\mock\tactile-8x8-nano\netlist.net`

## 5. 备注

- Mock 后端只验证规划、网表比对与报告链路，不代表嘉立创EDA真实生成结果。
- 真实运行请使用 `--backend lceda`，并确保专业版客户端已启动。
