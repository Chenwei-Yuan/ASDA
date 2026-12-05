// 导出网表、BOM、原理图 PNG，并再次确认 DRC。
// 入参：__CLI__.args = { plan, projectDir }
const a = __CLI__.args;
const plan = a.plan;
const dir = String(a.projectDir).replace(/\\/g, '/').replace(/\/?$/, '/');
const out = { artifacts: [] };

function sleep(ms) {
	return new Promise((r) => setTimeout(r, ms));
}

await eda.sch_Document.save();
await sleep(6000);

// 网表
const netlistFile = await eda.sch_ManufactureData.getNetlistFile(
	plan.spec.name + '_NET',
	'Protel2'
);
if (netlistFile) {
	const text = await netlistFile.text();
	await eda.sys_FileSystem.saveFileToFileSystem(
		dir + 'netlist.net',
		new Blob([text], { type: 'text/plain' }),
		undefined,
		true
	);
	out.netlist = text;
	out.artifacts.push('netlist.net');
}

// BOM
const bomFile = await eda.sch_ManufactureData.getBomFile('BOM', 'csv');
if (bomFile) {
	const text = await bomFile.text();
	await eda.sys_FileSystem.saveFileToFileSystem(
		dir + 'eda_BOM.csv',
		new Blob([text], { type: 'text/csv' }),
		undefined,
		true
	);
	out.bom = text;
	out.artifacts.push('eda_BOM.csv');
}

// 原理图截图
const png = await eda.sch_ManufactureData.getPngFile('schematic', { width: 1600 });
if (png) {
	await eda.sys_FileSystem.saveFileToFileSystem(
		dir + 'schematic.png',
		png,
		undefined,
		true
	);
	out.artifacts.push('schematic.png');
}

out.drcPassed = await eda.sch_Drc.check(true, false, false);
return out;
