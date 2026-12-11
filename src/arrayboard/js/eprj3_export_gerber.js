function toBase64(buffer) {
  const bytes = new Uint8Array(buffer);
  let binary = "";
  const chunk = 0x8000;
  for (let index = 0; index < bytes.length; index += chunk) {
    binary += String.fromCharCode.apply(null, bytes.subarray(index, index + chunk));
  }
  return btoa(binary);
}
const file = await eda.pcb_ManufactureData.getGerberFile(
  "ASDA_V030_Gerber", false, ESYS_Unit.MILLIMETER,
  { integerNumber: 4, decimalNumber: 5 }
);
if (!file) throw new Error("getGerberFile returned nothing");
const buffer = await file.arrayBuffer();
return { name: file.name, size: buffer.byteLength, b64: toBase64(buffer) };
