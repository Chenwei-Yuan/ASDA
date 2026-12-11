// ASDA V0.5.0 制造交付导出（独立脚本，不修改既有 export.js / eprj3_* 脚本）
//
// 在已打开目标 PCB 文档的 EDA CLI 会话内执行。只调用只读制造数据 API：
//   gerber  -> getGerberFile：ZIP，钻孔层随包导出（官方没有独立钻孔 API）
//   bom     -> getBomFile(csv)
//   pnp     -> getPickAndPlaceFile(csv, mm)：实际为 UTF-16LE + TAB，由 Python 侧解析
//   .enet   -> getNetlistFile(JLCEDA_PRO)
//   .net    -> getNetlistFile(PROTEL2)
//
// 不使用 getManufactureData()：官方注释写明仅私有化部署版有效，公版必 throw。
// 不在 JS 内计算哈希：SHA-256/CRC 由 Python 侧对收到的事实字节复算。

function toBase64(buffer) {
  const bytes = new Uint8Array(buffer);
  let binary = "";
  const chunk = 0x8000;
  for (let index = 0; index < bytes.length; index += chunk) {
    binary += String.fromCharCode.apply(null, bytes.subarray(index, index + chunk));
  }
  return btoa(binary);
}

async function pack(file) {
  if (!file) return null;
  const buffer = await file.arrayBuffer();
  return { name: file.name, size: buffer.byteLength, b64: toBase64(buffer) };
}

async function attempt(key, task, errors) {
  try {
    const value = await task();
    if (value == null) {
      errors.push(key + ": editor returned no data");
      return null;
    }
    return value;
  } catch (error) {
    errors.push(key + ": " + String(error));
    return null;
  }
}

const base = String(request.fileBase || "ASDA_V050").replace(/[^A-Za-z0-9._-]/g, "_");
const errors = [];

const gerber = await attempt("gerber", async () => {
  const file = await eda.pcb_ManufactureData.getGerberFile(
    base + "_Gerber",
    false,
    ESYS_Unit.MILLIMETER,
    { integerNumber: 4, decimalNumber: 5 },
    {
      metallicDrillingInformation: true,
      nonMetallicDrillingInformation: true,
      drillTable: true,
      flyingProbeTestingFile: false,
    },
  );
  return await pack(file);
}, errors);

const bom = await attempt("bom", async () =>
  await pack(await eda.pcb_ManufactureData.getBomFile(base + "_BOM", "csv")), errors);

const pnp = await attempt("pnp", async () =>
  await pack(await eda.pcb_ManufactureData.getPickAndPlaceFile(base + "_PnP", "csv", ESYS_Unit.MILLIMETER)), errors);

const enet = await attempt("enet", async () =>
  await pack(await eda.pcb_ManufactureData.getNetlistFile(base + "_design", ESYS_NetlistType.JLCEDA_PRO)), errors);

const netlist = await attempt("netlist", async () =>
  await pack(await eda.pcb_ManufactureData.getNetlistFile(base + "_netlist", ESYS_NetlistType.PROTEL2)), errors);

return { ok: errors.length === 0, gerber, bom, pnp, enet, netlist, errors };
