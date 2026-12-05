// 放置器件、写位号、按引脚坐标放网络端口/电源地标识，保存并跑原理图 DRC。
// 入参：__CLI__.args = { plan, projectDir }
const a = __CLI__.args;
const plan = a.plan;

if (!plan || !plan.components) {
	throw new Error('缺少 plan.components');
}

const sysLib = await eda.lib_LibrariesList.getSystemLibraryUuid();
const deviceCache = {};

async function resolveDevice(comp) {
	const key = comp.lcsc || comp.mpn;
	if (deviceCache[key]) return deviceCache[key];

	let items = [];
	if (comp.lcsc) {
		items = await eda.lib_Device.searchByProperties(
			{ supplierId: comp.lcsc },
			undefined,
			undefined,
			undefined,
			5,
			1
		);
	}
	if ((!items || !items.length) && comp.alternate_lcsc) {
		items = await eda.lib_Device.searchByProperties(
			{ supplierId: comp.alternate_lcsc },
			undefined,
			undefined,
			undefined,
			5,
			1
		);
	}
	if ((!items || !items.length) && comp.mpn) {
		items = await eda.lib_Device.search(comp.mpn);
	}
	if ((!items || !items.length) && comp.alternate_mpn) {
		items = await eda.lib_Device.search(comp.alternate_mpn);
	}
	if (!items || !items.length) {
		throw new Error('器件库找不到：' + (comp.lcsc || '') + ' / ' + (comp.mpn || ''));
	}

	const item = items[0];
	const dev = {
		libraryType: '3',
		libraryUuid: item.libraryUuid || sysLib,
		uuid: item.uuid
	};
	deviceCache[key] = dev;
	return dev;
}

const info = await eda.dmt_Project.getCurrentProjectInfo();
const pageUuid = info.data[0].schematic.page[0].uuid;
await eda.dmt_EditorControl.openDocument(pageUuid);
await new Promise((r) => setTimeout(r, 2500));

const pinIndex = {};
const placed = [];

for (const comp of plan.components) {
	const dev = await resolveDevice(comp);
	const created = await eda.sch_PrimitiveComponent.create(
		dev,
		comp.x,
		comp.y,
		undefined,
		comp.rotation || 0,
		false,
		true,
		true
	);
	if (!created) {
		throw new Error('放置失败：' + comp.ref);
	}
	const id = created.getState_PrimitiveId();
	const pre = (await eda.sch_PrimitiveComponent.get(id)).getState_OtherProperty();
	await eda.sch_PrimitiveComponent.modify(id, {
		designator: comp.ref,
		otherProperty: pre
	});

	const pins = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(id);
	pinIndex[comp.ref] = {};
	for (const p of pins) {
		pinIndex[comp.ref][String(p.pinNumber)] = {
			x: p.x,
			y: p.y,
			rotation: p.rotation || 0
		};
	}
	placed.push({ ref: comp.ref, id, pins: pins.length });
}

const portLog = [];
for (const cn of plan.connections) {
	const p = pinIndex[cn.ref] && pinIndex[cn.ref][String(cn.pin)];
	if (!p) {
		throw new Error('找不到引脚坐标：' + cn.ref + '-' + cn.pin);
	}
	let obj = null;
	if (cn.kind === 'power') {
		obj = await eda.sch_PrimitiveComponent.createNetFlag(
			'Power',
			cn.net,
			p.x,
			p.y,
			0,
			false
		);
	} else if (cn.kind === 'ground') {
		obj = await eda.sch_PrimitiveComponent.createNetFlag(
			'Ground',
			cn.net,
			p.x,
			p.y,
			0,
			false
		);
	} else {
		obj = await eda.sch_PrimitiveComponent.createNetPort(
			'BI',
			cn.net,
			p.x,
			p.y,
			0,
			false
		);
	}
	portLog.push({
		ref: cn.ref,
		pin: cn.pin,
		net: cn.net,
		id: obj && obj.getState_PrimitiveId ? obj.getState_PrimitiveId() : null
	});
}

await eda.sch_Document.save();
await new Promise((r) => setTimeout(r, 8000));

let violations = [];
let drcPassed = false;
try {
	const verbose = await eda.sch_Drc.check(true, false, true);
	violations = (verbose || []).map((v) => {
		const prims = (v.primitives || []).map((p) => p.name || '').join('|');
		return String(v.rule) + '(' + String(v.type) + '):' + prims;
	});
	drcPassed = await eda.sch_Drc.check(true, false, false);
} catch (err) {
	violations = ['DRC 调用失败：' + String(err && err.message ? err.message : err)];
}

return {
	placed,
	ports: portLog.length,
	drcPassed,
	violations
};
