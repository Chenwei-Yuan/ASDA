const { projectId, pageId } = request;
const consistent = await eda.sch_Document.waitForAllDocsConsistent({ timeoutMs: 30000 });
if (!consistent?.ok) throw new Error("canvas barrier: " + JSON.stringify(consistent));
if (!await eda.sch_Document.save()) throw new Error("save failed");
const persisted = await eda.sch_SourceDocument.waitForPersistReady({
    projectId, docIds: [pageId], timeoutMs: 60000,
});
if (!persisted?.ok) throw new Error("persist barrier: " + JSON.stringify(persisted));

const result = { consistent, persisted, errors: [] };
for (const [key, read] of [
    ["netlist", () => eda.sch_Netlist.getNetlist("Protel2")],
    ["drc", () => eda.sch_Drc.check(true, false, true)],
    ["bom", async () => (await eda.sch_ManufactureData.getBomFile("BOM", "csv"))?.text()],
    ["png", async () => {
        const file = await eda.sch_ManufactureData.getPngFile("schematic", { width: 2300 });
        if (!file?.size) return undefined;
        return await new Promise((resolve, reject) => {
            const reader = new FileReader();
            reader.onerror = reject;
            reader.onload = () => resolve(String(reader.result).split(",")[1]);
            reader.readAsDataURL(file);
        });
    }],
]) {
    try {
        result[key] = await read();
        if (result[key] == null) result.errors.push(key + ": editor returned no data");
    } catch (error) {
        result.errors.push(key + ": " + String(error));
    }
}
return result;
