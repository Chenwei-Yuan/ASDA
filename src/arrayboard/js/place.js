const { target, components, pinsByRef } = request;
const { projectId, schematicName, pageName } = target;
const location = { projectId, schematicName, pageName };
const info = await eda.dmt_Project.getCurrentProjectInfo();
if (info?.uuid !== projectId) throw new Error("active project differs from the generated project");

function requireValue(result, stage) {
    if (!result?.ok || result.value === undefined) {
        throw new Error(stage + ": " + JSON.stringify(result));
    }
    return result.value;
}

async function resolveDevice(comp) {
    const candidates = await eda.lib_Device.search(comp.lcsc, undefined, undefined, undefined, 25, 1);
    const matches = (candidates || []).map(item => ({
        item,
        lcsc: item.otherProperty?.["Supplier Part"],
        mpn: item.otherProperty?.["Manufacturer Part"],
        value: item.otherProperty?.Value,
        footprint: item.footprint?.name,
    }));
    const exact = matches.filter(candidate =>
        candidate.lcsc === comp.lcsc && candidate.mpn === comp.mpn
        && candidate.footprint === comp.footprint
        && (comp.library_value == null || candidate.value === comp.library_value)
    );
    if (exact.length !== 1 || !exact[0].item.symbol?.uuid) {
        const observed = matches.map(({ item, ...identity }) => ({ name: item.name, ...identity }));
        throw new Error("PART_MATCH " + JSON.stringify({
            ref: comp.ref, lcsc: comp.lcsc, mpn: comp.mpn, footprint: comp.footprint,
            value: comp.library_value, exactCount: exact.length, candidates: observed,
        }));
    }
    console.log("PART_MATCH " + JSON.stringify({ role: comp.part, lcsc: comp.lcsc, mpn: comp.mpn, footprint: comp.footprint }));
    const item = exact[0].item;
    const { uuid, libraryUuid } = item.symbol;
    const symbol = await eda.lib_Symbol.get(uuid, libraryUuid);
    const units = symbol?.subPartNames?.length ? symbol.subPartNames : [undefined];
    const unitGeometries = [];
    for (const unit of units) {
        const geometry = await eda.lib_Symbol.getGeometry(uuid, libraryUuid, unit);
        if (!geometry?.pins?.length || !geometry.fullBBox) {
            throw new Error("missing symbol geometry for " + comp.mpn + " " + (unit || ""));
        }
        unitGeometries.push({ unit, geometry });
    }
    const pins = new Set(unitGeometries.flatMap(({ geometry }) =>
        geometry.pins.map(pin => String(pin.pinNumber))
    ));
    const standardPinNumbers = Array.from({ length: comp.pin_count }, (_, index) => String(index + 1));
    if (pins.size !== comp.pin_count || standardPinNumbers.some(pin => !pins.has(pin))) {
        throw new Error("symbol pin mismatch " + comp.mpn + ": " + [...pins].join(","));
    }
    return { item, unitGeometries };
}

const catalog = new Map();
const jobs = [];
for (const comp of components) {
    if (!catalog.has(comp.part)) catalog.set(comp.part, await resolveDevice(comp));
    const { item, unitGeometries } = catalog.get(comp.part);
    for (const unit of unitGeometries) jobs.push({ comp, item, ...unit });
}

// Compact shelf layout using library bounds. Tall connector symbols share a
// shelf while short passive parts occupy the remaining space.
const snapUp = value => Math.ceil(value / 10) * 10;
const stub = 50;
const steps = { left: [-stub, 0], right: [stub, 0], top: [0, stub], bottom: [0, -stub] };
const cells = jobs.map(job => {
    const { fullBBox: box, pins } = job.geometry;
    const verticalPins = pins.some(pin => pin.side === "top" || pin.side === "bottom");
    const marginY = verticalPins ? 70 : 25;
    return {
        ...job, box, marginY, width: snapUp(box.maxX - box.minX + 120),
        height: snapUp(box.maxY - box.minY + 2 * marginY),
    };
}).sort((a, b) => b.height - a.height);
// A new EDA page uses the A4 frame. Reserve the title block in the
// lower-right corner and arrange rows from the upper margin down.
let left = 40, top = 790, shelfHeight = 0;
for (const cell of cells) {
    let bottom = top - Math.max(shelfHeight, cell.height);
    if (left + cell.width > (bottom < 220 ? 450 : 1080)) {
        left = 40;
        top -= shelfHeight;
        shelfHeight = 0;
        bottom = top - cell.height;
    }
    if (bottom < 40 || left + cell.width > (bottom < 220 ? 450 : 1080)) {
        throw new Error("symbols do not fit in the default A4 drawing area");
    }
    cell.x = snapUp(left + 55 - cell.box.minX);
    cell.y = snapUp(top - cell.marginY - cell.box.maxY - 10);
    left += cell.width;
    shelfHeight = Math.max(shelfHeight, cell.height);
}
const allWires = [];
const allPins = [];
const placed = [];
const wiredPins = new Set();
const nc = [];

for (const { comp, item, unit, geometry, x, y } of cells) {
    const result = requireValue(await eda.sch_SourcePrimitiveComponent.add({
        ...location, libraryUuid: item.libraryUuid, name: item.name,
        designator: comp.ref, x, y, ...(unit ? { subPartName: unit } : {}),
    }), "place " + comp.ref);
    const { primitiveId } = result;
    if (result.designator !== comp.ref || !primitiveId) {
        throw new Error("EDA changed the designator for " + comp.ref + ": " + JSON.stringify(result));
    }
    const pinOptions = { ...location, primitiveId };
    const actualPins = requireValue(await eda.sch_SourcePin.getGeometry(pinOptions), "pins " + comp.ref);
    // Source can return every pin of the device for each sub-unit.
    const allowed = new Set(geometry.pins.map(pin => String(pin.pinNumber)));
    const unitPins = actualPins.filter(pin => allowed.has(String(pin.pinNumber)));
    if (unitPins.length !== allowed.size || new Set(unitPins.map(pin => String(pin.pinNumber))).size !== allowed.size
        || (!unit && actualPins.length !== allowed.size)) {
        throw new Error("placed symbol pin mismatch " + comp.ref + " " + (unit || ""));
    }
    const pinMap = pinsByRef[comp.ref];
    for (const pin of unitPins) {
        const pinNumber = String(pin.pinNumber);
        const label = comp.ref + "-" + pinNumber;
        const net = pinMap[pinNumber];
        const { x: px, y: py } = pin;
        if (!Number.isFinite(px) || !Number.isFinite(py)) throw new Error("invalid pin geometry " + label);
        allPins.push({ px, py, label });
        if (!net) {
            nc.push({ ...pinOptions, pinId: pin.pinId, label });
            continue;
        }
        if (wiredPins.has(label)) throw new Error("duplicate physical pin " + label);
        wiredPins.add(label);
        const direction = steps[pin.side];
        if (!direction) throw new Error("unknown pin direction " + label + ": " + pin.side);
        const [dx, dy] = direction;
        allWires.push({ line: [px, py, px + dx, py + dy], net, label });
    }
    placed.push({ ref: comp.ref, primitiveId, unit, x, y, lcsc: comp.lcsc, pinCount: unitPins.length });
}
const requiredPins = Object.values(pinsByRef).reduce((count, map) => count + Object.keys(map).length, 0);
if (wiredPins.size !== requiredPins) throw new Error("placed symbols do not cover all planned pins");

// All strokes are axis-aligned. Box intersection also detects endpoints touching.
function bounds([x1, y1, x2, y2]) {
    return [Math.min(x1, x2), Math.min(y1, y2), Math.max(x1, x2), Math.max(y1, y2)];
}
function intersects(a, b) {
    return a[0] <= b[2] && b[0] <= a[2] && a[1] <= b[3] && b[1] <= a[3];
}
const wireBounds = allWires.map(wire => bounds(wire.line));
for (const [index, wire] of allWires.entries()) {
    for (let next = index + 1; next < allWires.length; next += 1) {
        if (intersects(wireBounds[index], wireBounds[next])) {
            throw new Error("wire collision " + wire.label + " / " + allWires[next].label);
        }
    }
    for (const pin of allPins) {
        if (wire.label !== pin.label && intersects(wireBounds[index], [pin.px, pin.py, pin.px, pin.py])) {
            throw new Error("wire touches a foreign pin " + wire.label + " / " + pin.label);
        }
    }
}

for (const { line, net, label } of allWires) {
    requireValue(await eda.sch_SourcePrimitiveWire.add({ ...location, line, net }), "wire " + label);
}
for (const { label, ...options } of nc) {
    requireValue(await eda.sch_SourcePin.setNoConnect({ ...options, noConnect: true }), "NC " + label);
}

return { placed, wireCount: allWires.length, ncCount: nc.length };
