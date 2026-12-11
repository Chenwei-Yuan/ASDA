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
const bom = await eda.pcb_ManufactureData.getBomFile("ASDA_V030_BOM", "xlsx");
const pnp = await eda.pcb_ManufactureData.getPickAndPlaceFile("ASDA_V030_PnP", "csv", "mm");
return { bom: await pack(bom), pnp: await pack(pnp) };
