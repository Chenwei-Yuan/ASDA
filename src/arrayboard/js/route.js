// Route the active PCB with the official job-model autorouter, then read back
// the real copper, ratlines and DRC. Every attempt is a parametric configuration
// supplied by arrayboard.route; this file owns no geometry of its own.
const { phase, target, attempts } = request;
const BOARD_OUTLINE = 11;
const result = { phase, stage: "identity", attempts: [], errors: [] };

async function readComponents() {
    const components = [];
    for (const item of await eda.pcb_PrimitiveComponent.getAll()) {
        const id = item.getState_PrimitiveId();
        const pads = [];
        for (const pad of await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(id)) {
            pads.push({
                id: pad.getState_PrimitiveId(), pin: pad.getState_PadNumber(), net: pad.getState_Net(),
                x: pad.getState_X(), y: pad.getState_Y(), layer: pad.getState_Layer(),
                shape: pad.getState_Pad(), hole: pad.getState_Hole(), rotation: pad.getState_Rotation(),
            });
        }
        components.push({
            id, ref: item.getState_Designator(), x: item.getState_X(), y: item.getState_Y(),
            rotation: item.getState_Rotation(), layer: item.getState_Layer(), pads,
        });
    }
    return components;
}

async function readLines() {
    const lines = [];
    for (const item of await eda.pcb_PrimitiveLine.getAll()) {
        lines.push({
            id: item.getState_PrimitiveId(), net: item.getState_Net(), layer: item.getState_Layer(),
            sx: item.getState_StartX(), sy: item.getState_StartY(),
            ex: item.getState_EndX(), ey: item.getState_EndY(), width: item.getState_LineWidth(),
        });
    }
    return lines;
}

async function readVias() {
    const vias = [];
    for (const item of await eda.pcb_PrimitiveVia.getAll()) {
        vias.push({
            id: item.getState_PrimitiveId(), net: item.getState_Net(), x: item.getState_X(), y: item.getState_Y(),
            hole: item.getState_HoleDiameter(), diameter: item.getState_Diameter(), viaType: item.getState_ViaType(),
        });
    }
    return vias;
}

async function readRatlines() {
    const ratlines = [];
    const cursors = new Set();
    let cursor;
    do {
        const page = await eda.pcb_Document.getRatlines({ cursor, limit: 200 });
        ratlines.push(...page.items);
        if (!page.hasMore) break;
        cursor = page.nextCursor;
        if (!cursor || cursors.has(cursor) || cursors.size >= 19) throw new Error("incomplete ratline pagination");
        cursors.add(cursor);
    } while (true);
    return ratlines;
}

async function readDrc() {
    const raw = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
    const violations = raw?.violations ?? [];
    const counts = {};
    for (const issue of violations) {
        const key = String(issue.ruleName) + "/" + String(issue.errorType);
        counts[key] = (counts[key] ?? 0) + 1;
    }
    return { raw, summary: { state: raw?.state, totalCount: raw?.totalCount, failedItems: raw?.failedItems, counts } };
}

async function readBoard() {
    return {
        components: await readComponents(), lines: await readLines(), vias: await readVias(),
        ratlines: await readRatlines(),
        copper: (await eda.pcb_Layer.getAllLayers())
            .filter(layer => layer.type === "SIGNAL" && layer.layerStatus === 1),
    };
}

async function render(tabId) {
    if (!await eda.pcb_Document.zoomToBoardOutline()) throw new Error("could not fit board to canvas");
    const blob = await eda.dmt_EditorControl.getCurrentRenderedAreaImage(tabId);
    if (!blob?.size || blob.type !== "image/png") throw new Error("no PCB canvas PNG");
    return await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result).split(",")[1]);
        reader.onerror = reject;
        reader.readAsDataURL(blob);
    });
}

async function ruleDefaults() {
    const config = await eda.pcb_Drc.getCurrentRuleConfiguration();
    const form = config?.config?.Physics?.Track?.copperThickness1oz?.form?.data?.["1"];
    const via = config?.config?.Physics?.["Via Size"]?.viaSize?.form
        ?? config?.config?.Physics?.["Via Size"]?.copperThickness1oz?.form;
    const spacing = config?.config?.["Spacing"]?.["Safe Spacing"]?.copperThickness1oz?.tables?.["1"]?.content;
    return {
        configName: config?.name ?? null,
        trackWidthMm: form?.defaultValue ?? null,
        trackMinMm: form?.minValue ?? null, trackMaxMm: form?.maxValue ?? null,
        viaHoleMm: via?.viaInnerdiameterDefault ?? null, viaDiaMm: via?.viaOuterdiameterDefault ?? null,
        trackClearanceMm: Array.isArray(spacing) ? spacing[0]?.[0] ?? null : null,
    };
}

async function runAttempt(attempt) {
    const record = { label: attempt.label, engine: attempt.engine, props: attempt.props };
    const started = Date.now();
    if (attempt.engine === "classic") {
        // Blocking engine: returns its own completion summary.
        record.engineResult = await eda.pcb_Document.autoRouting(attempt.props);
    } else {
        const job = await eda.pcb_Document.startAutoRouting(attempt.props);
        record.jobId = job.jobId;
        const polls = [];
        for (;;) {
            const status = await eda.pcb_Document.getAutoJobStatus(job.jobId);
            polls.push({ state: status?.state, progress: status?.progress });
            if (!status || ["completed", "failed", "canceled"].includes(status.state)) {
                record.status = status?.state ?? null;
                record.error = status?.error ?? null;
                break;
            }
            if (Date.now() - started > (attempt.budgetSeconds ?? 420) * 1000) {
                record.status = "timeout";
                record.canceled = await eda.pcb_Document.cancelAutoJob(job.jobId);
                break;
            }
            await new Promise(resolve => setTimeout(resolve, 800));
        }
        record.polls = polls.filter((item, index) => index === 0 || item.progress !== polls[index - 1].progress);
    }
    record.durationS = Math.round((Date.now() - started) / 100) / 10;
    record.ratlines = (await readRatlines()).length;
    const drc = await readDrc();
    record.drcViolations = drc.summary.counts;
    record.drcState = drc.summary.state;
    return record;
}

try {
    // The PCB tab stays active after the layout save, where the project tree
    // accessors are not guaranteed to answer. The document identity is therefore
    // resolved from the active PCB itself and re-activated until it matches.
    let active = null;
    let tabId = null;
    for (let attempt = 0; attempt < 6; attempt += 1) {
        active = await eda.dmt_Pcb.getCurrentPcbInfo();
        if (active?.uuid === target.pcbId) break;
        tabId = await eda.dmt_EditorControl.openDocument(target.pcbId);
        if (tabId && await eda.dmt_EditorControl.activateDocument(tabId)) {
            await eda.dmt_EditorControl.waitForDocumentReady(tabId, 15000);
        }
        await new Promise(resolve => setTimeout(resolve, 600));
        active = await eda.dmt_Pcb.getCurrentPcbInfo();
        if (active?.uuid === target.pcbId) break;
    }
    if (active?.uuid !== target.pcbId) {
        throw new Error("active PCB differs from target: " + JSON.stringify(active ?? null));
    }
    if (!tabId) tabId = await eda.dmt_EditorControl.openDocument(target.pcbId);
    result.identity = { projectId: target.projectId, boardName: target.boardName, boardId: target.boardId,
        pcbId: active.uuid, pcbName: active.name, parentBoardName: active.parentBoardName ?? null,
        schematicId: target.schematicId, tabId };
    result.rules = await ruleDefaults();

    if (phase === "route") {
        result.stage = "route";
        const before = await readBoard();
        result.before = { components: before.components.length, lines: before.lines.length,
            vias: before.vias.length, ratlines: before.ratlines.length };
        for (const attempt of attempts) {
            const record = await runAttempt(attempt);
            result.attempts.push(record);
            if (record.ratlines === 0 && Object.keys(record.drcViolations ?? {}).length === 0) break;
        }
        result.stage = "save";
        result.saved = await eda.pcb_Document.save();
        if (result.saved !== true) throw new Error("PCB save failed");
    }

    result.stage = "readback";
    Object.assign(result, await readBoard());
    const drc = await readDrc();
    result.drc = drc.raw;
    result.drcSummary = drc.summary;
    result.outlines = (await eda.pcb_PrimitivePolyline.getAll(undefined, BOARD_OUTLINE))
        .map(item => item.getState_Polygon().getSource());
    result.stage = "render";
    result.png = await render(tabId);
    result.stage = "complete";
} catch (error) {
    result.errors.push(String(error) + (error?.stack ? " | " + error.stack.split("\n").slice(0, 3).join(" ") : ""));
}
return result;
