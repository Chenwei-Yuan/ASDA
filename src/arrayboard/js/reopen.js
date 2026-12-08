const { projectPath, projectName, schematicId, schematicName, pageId, pageName } = request;
const deadline = Date.now() + 25000;
const attempts = [];
let tabId;
let project;
let page;
let lastStage = "project";
for (let i = 0; i < 8 && Date.now() < deadline; i += 1) {
    lastStage = "project";
    const attempt = { number: i + 1 };
    attempts.push(attempt);
    attempt.state = await eda.dmt_Project.getReadyState(projectPath);
    if (attempt.state === "failed") break;

    // During CLI startup the RPC may return false before the project is registered.
    const remaining = deadline - Date.now();
    attempt.treeReady = remaining > 0
        && await eda.dmt_Project.waitForReady(projectPath, Math.min(2500, remaining));
    if (attempt.treeReady && Date.now() < deadline) {
        lastStage = "page";
        tabId = await eda.dmt_EditorControl.openDocument(pageId);
        attempt.tabId = tabId || null;
        if (tabId) {
            attempt.activated = await eda.dmt_EditorControl.activateDocument(tabId);
            const pageBudget = deadline - Date.now();
            attempt.pageReady = attempt.activated && pageBudget > 0
                && await eda.dmt_EditorControl.waitForDocumentReady(tabId, Math.min(5000, pageBudget));
            if (attempt.pageReady) {
                project = await eda.dmt_Project.getCurrentProjectInfo();
                page = await eda.dmt_Schematic.getCurrentSchematicPageInfo();
                const schematic = await eda.dmt_Schematic.getCurrentSchematicInfo();
                attempt.active = { project: project?.uuid, name: project?.name, page: page?.uuid, schematic: schematic?.uuid };
                if (project?.uuid && page?.uuid === pageId && page.name === pageName
                    && schematic?.uuid === schematicId && schematic.name === schematicName
                    && project.name?.split(/[\\/]/).pop() === projectName) break;
                return { ok: false, stage: "identity", attempts };
            }
        }
    }
    const pause = Math.min(650, deadline - Date.now());
    if (pause > 0 && i < 7) await new Promise(resolve => setTimeout(resolve, pause));
}
if (!project?.uuid || page?.uuid !== pageId) return { ok: false, stage: lastStage, attempts };

const barrier = await eda.sch_Document.waitForAllDocsConsistent({ timeoutMs: 15000 });
if (!barrier?.ok) return { ok: false, stage: "canvas", attempts, barrier };
const result = { ok: true, attempts, barrier, projectId: project.uuid, pageId: page.uuid, errors: [] };
for (const [name, read] of [
    ["netlist", () => eda.sch_Netlist.getNetlist("Protel2")],
    ["drc", () => eda.sch_Drc.check(true, false, true)],
]) {
    try {
        result[name] = await read();
        if (result[name] == null) result.errors.push(name + ": editor returned no data");
    } catch (error) {
        result.errors.push(name + ": " + String(error));
    }
}
return result;
