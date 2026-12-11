let myPages = await eda.dmt_Schematic.getAllSchematicPagesInfo();
for (let index = 0; index < 20 && (!Array.isArray(myPages) || !myPages.length); index += 1) {
  await new Promise((resolve) => setTimeout(resolve, 500));
  myPages = await eda.dmt_Schematic.getAllSchematicPagesInfo();
}
let mySchs = await eda.dmt_Schematic.getAllSchematicsInfo();
for (let index = 0; index < 20 && (!Array.isArray(mySchs) || !mySchs.length); index += 1) {
  await new Promise((resolve) => setTimeout(resolve, 500));
  mySchs = await eda.dmt_Schematic.getAllSchematicsInfo();
}
const projectId = mySchs[0].parentProjectUuid;
const refs = ["C1", "C2", "J1", "JH1", "JH2", "R1", "U1", "U2"];
const blocked = new Set([
  "Symbol", "SymbolName", "Device", "DeviceName", "Devices",
  "Footprint", "FootprintName", "Footprints", "Unique ID"
]);
const out = [];
for (const ref of refs) {
  try {
    const got = await eda.sch_SourcePrimitiveComponent.get({
      projectId, schematicName: mySchs[0].name, pageName: myPages[0].name, designator: ref
    });
    const detail = got && got.ok !== false ? (got.value || got) : null;
    if (!detail || !detail.primitiveId) {
      out.push({ ref, ok: false, error: "component not found" });
      continue;
    }
    const source = detail.properties || {};
    const properties = {};
    for (const [key, value] of Object.entries(source)) {
      if (!blocked.has(key)) properties[key] = value;
    }
    if (!properties["Value"]) {
      properties["Value"] = source["Pin Structure"] || source["Holes Structure"]
        || source["Manufacturer Part"] || source["LCSC Part Name"] || "";
    }
    if (!properties["Supplier Part"] && source["Supplier Part"]) {
      properties["Supplier Part"] = source["Supplier Part"];
    }
    if (!properties["Manufacturer Part"] && source["Manufacturer Part"]) {
      properties["Manufacturer Part"] = source["Manufacturer Part"];
    }
    const updated = await eda.sch_SourcePrimitiveComponent.update({
      projectId, schematicName: mySchs[0].name, pageName: myPages[0].name,
      primitiveId: detail.primitiveId, properties
    });
    out.push({ ref, ok: !!(updated && updated.ok !== false), value: properties["Value"],
               lcsc: properties["Supplier Part"], mpn: properties["Manufacturer Part"] });
  } catch (error) {
    out.push({ ref, ok: false, error: String(error && error.message || error) });
  }
}
try { await eda.sch_SourceDocument.waitForPersistReady(); } catch (error) {}
await eda.sch_Document.save().catch(() => {});
await new Promise((resolve) => setTimeout(resolve, 1200));
return out;
