// Read and write the target Board's PCB through the editor API.
const { phase, target, boardSpec, positions } = request;
const BOARD_OUTLINE = 11;
const TOP = 1;
const MM_PER_MIL = 0.0254;
const result = { phase, stage: "identity", errors: [] };

async function readComponents(withGeometry) {
    const components = [];
    const geometries = {};
    for (const item of await eda.pcb_PrimitiveComponent.getAll()) {
        const id = item.getState_PrimitiveId();
        const footprint = item.getState_Footprint();
        const pads = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(id);
        const ref = item.getState_Designator();
        if (withGeometry && footprint?.uuid && !(footprint.uuid in geometries)) {
            geometries[footprint.uuid] = (await eda.lib_Footprint.getGeometry(footprint.uuid, "project")) ?? null;
        }
        components.push({
            id, ref, footprint, lcsc: item.getState_SupplierId(), mpn: item.getState_ManufacturerId(),
            x: item.getState_X(), y: item.getState_Y(), rotation: item.getState_Rotation(),
            layer: item.getState_Layer(),
            pads: pads.map(pad => ({
                id: pad.getState_PrimitiveId(), parent: pad.getState_ParentComponentPrimitiveId(),
                pin: pad.getState_PadNumber(), net: pad.getState_Net(), x: pad.getState_X(),
                y: pad.getState_Y(), layer: pad.getState_Layer(), hole: pad.getState_Hole(),
                shape: pad.getState_Pad(), rotation: pad.getState_Rotation(),
            })),
        });
    }
    return { components, geometries };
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

try {
    const project = await eda.dmt_Project.getCurrentProjectInfo();
    const board = await eda.dmt_Board.getBoardInfo(target.boardName);
    if (!project?.uuid || project.uuid !== target.projectId || board?.parentProjectUuid !== project.uuid
        || board.schematic?.uuid !== target.schematicId || board.pcb?.uuid !== target.pcbId) {
        throw new Error("PCB Board / schematic relationship differs from target");
    }
    const tabId = await eda.dmt_EditorControl.openDocument(target.pcbId);
    if (!tabId || !await eda.dmt_EditorControl.activateDocument(tabId)
        || !await eda.dmt_EditorControl.waitForDocumentReady(tabId, 15000)) {
        throw new Error("PCB document not ready");
    }
    const active = await eda.dmt_Pcb.getCurrentPcbInfo();
    if (active?.uuid !== target.pcbId || active.parentBoardName !== target.boardName) {
        throw new Error("active PCB differs from target");
    }
    result.identity = { projectId: project.uuid, boardName: board.name, boardId: board.uuid,
        pcbId: active.uuid, pcbName: active.name, schematicId: board.schematic.uuid, tabId };

    if (phase === "sync") {
        result.stage = "sync";
        result.imported = await eda.pcb_Document.importChanges(target.schematicId, true);
        if (result.imported !== true) throw new Error("editor rejected schematic to PCB synchronization");
    }
    if (phase === "layout") {
        result.stage = "outline";
        if ((await eda.pcb_PrimitivePolyline.getAll(undefined, BOARD_OUTLINE)).length) {
            throw new Error("target PCB unexpectedly contains an existing outline");
        }
        const width = boardSpec.width_mm / MM_PER_MIL;
        const height = boardSpec.height_mm / MM_PER_MIL;
        const polygon = eda.pcb_MathPolygon.createPolygon([0, 0, "L", width, 0, width, height, 0, height, 0, 0]);
        if (!(await eda.pcb_PrimitivePolyline.create("", BOARD_OUTLINE, polygon, 10, false))?.getState_PrimitiveId()) {
            throw new Error("creating board outline failed");
        }
        if (!await eda.pcb_Layer.setTheNumberOfCopperLayers(boardSpec.layers)) {
            throw new Error("setting copper layers failed");
        }
        result.stage = "placement";
        for (const { id, ref, x, y, rotation } of positions) {
            const item = await eda.pcb_PrimitiveComponent.modify(id, { x, y, rotation, layer: TOP });
            if (!item || item.getState_Designator() !== ref) throw new Error("failed to move " + ref);
        }
        result.stage = "save";
        result.saved = await eda.pcb_Document.save();
        if (result.saved !== true) throw new Error("PCB save failed");
    }

    result.stage = "readback";
    Object.assign(result, await readComponents(phase !== "layout"));
    result.nets = await eda.pcb_Net.getAllNets();
    if (phase !== "sync") {
        result.outlines = (await eda.pcb_PrimitivePolyline.getAll(undefined, BOARD_OUTLINE))
            .map(item => item.getState_Polygon().getSource());
        result.copper = (await eda.pcb_Layer.getAllLayers()).filter(layer => layer.type === "SIGNAL" && layer.layerStatus === 1);
        result.ratlines = [];
        const cursors = new Set();
        let cursor;
        do {
            const page = await eda.pcb_Document.getRatlines({ cursor, limit: 200 });
            result.ratlines.push(...page.items);
            if (!page.hasMore) break;
            cursor = page.nextCursor;
            if (!cursor || cursors.has(cursor) || cursors.size >= 19) throw new Error("incomplete PCB ratline pagination");
            cursors.add(cursor);
        } while (true);
        result.lines = (await eda.pcb_PrimitiveLine.getAll()).map(item => ({
            id: item.getState_PrimitiveId(), net: item.getState_Net(), layer: item.getState_Layer(),
            sx: item.getState_StartX(), sy: item.getState_StartY(),
            ex: item.getState_EndX(), ey: item.getState_EndY(), width: item.getState_LineWidth(),
        }));
        result.vias = (await eda.pcb_PrimitiveVia.getAll()).map(item => ({
            id: item.getState_PrimitiveId(), net: item.getState_Net(), x: item.getState_X(),
            y: item.getState_Y(), hole: item.getState_HoleDiameter(), diameter: item.getState_Diameter(),
        }));
        result.stage = "drc";
        result.drc = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
        if (phase === "layout") {
            result.stage = "render";
            result.png = await render(tabId);
        }
    }
    result.stage = "complete";
} catch (error) {
    result.errors.push(String(error));
}
return result;
