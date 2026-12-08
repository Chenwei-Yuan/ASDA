const { projectId } = request;
if (!await eda.dmt_Project.openProject(projectId)) throw new Error("openProject failed");
if (!await eda.dmt_Project.waitForReady(projectId, 30000)) throw new Error("project not ready");
const schematicId = await eda.dmt_Schematic.createSchematic();
if (!schematicId) throw new Error("createSchematic failed");
if (!await eda.dmt_Project.waitForReady(projectId, 30000)) throw new Error("schematic tree not ready");

const schematic = await eda.dmt_Schematic.getSchematicInfo(schematicId);
const page = schematic?.page?.[0];
if (!page?.uuid || !page.name || !schematic.name) throw new Error("missing schematic page");
const tabId = await eda.dmt_EditorControl.openDocument(page.uuid);
if (!tabId || !await eda.dmt_EditorControl.waitForDocumentReady(tabId, 30000)) {
    throw new Error("schematic page not ready");
}
return { projectId, schematicId, schematicName: schematic.name, pageName: page.name, pageId: page.uuid };
