// 生成 PCB：板框、导入变更、自动布局、自动布线、PCB DRC、Gerber。
// 入参：__CLI__.args = { plan, projectDir }
const a = __CLI__.args;
const plan = a.plan;
const dir = String(a.projectDir).replace(/\\/g, '/').replace(/\/?$/, '/');
const out = { artifacts: [] };

function sleep(ms) {
	return new Promise((r) => setTimeout(r, ms));
}

const info = await eda.dmt_Project.getCurrentProjectInfo();
const pcbUuid = info.data[0].pcb.uuid;
await eda.dmt_EditorControl.openDocument(pcbUuid);
await sleep(3000);

const widthMil = Math.round((plan.spec.board.width_mm / 0.0254));
const heightMil = Math.round((plan.spec.board.height_mm / 0.0254));

// 板框：layerId 11 = BOARD_OUTLINE
const path = [0, 0, 'L', widthMil, 0, widthMil, heightMil, 0, heightMil, 0, 0];
const poly = eda.pcb_MathPolygon.createPolygon(path);
const outline = await eda.pcb_PrimitivePolyline.create('', 11, poly, 10, false);
out.outline = outline && outline.getState_PrimitiveId ? outline.getState_PrimitiveId() : null;

// 从原理图导入变更
await eda.pcb_Document.importChanges();
await sleep(5000);

// 自动布局 / 自动布线
out.layout = await eda.pcb_Document.autoLayout();
await sleep(2000);
out.route = await eda.pcb_Document.autoRouting();
await sleep(2000);

// PCB DRC
try {
	out.drcPassed = await eda.pcb_Drc.check(true, false, false);
} catch (err) {
	out.drcPassed = false;
	out.drcError = String(err && err.message ? err.message : err);
}

await eda.pcb_Document.save();
await sleep(3000);

// Gerber
try {
	const gerber = await eda.pcb_ManufactureData.getGerberFile('Gerber');
	if (gerber) {
		await eda.sys_FileSystem.saveFileToFileSystem(
			dir + (gerber.name || 'Gerber.zip'),
			gerber,
			undefined,
			true
		);
		out.artifacts.push(gerber.name || 'Gerber.zip');
	}
} catch (err) {
	out.gerberError = String(err && err.message ? err.message : err);
}

return out;
