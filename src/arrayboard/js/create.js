// 建立会话后：创建 .eprj3 工程并返回工程目录。
const a = __CLI__.args;
const friendly = a.friendlyName;
const slug = a.slug;
const description = a.description || '';

const uuid = await eda.dmt_Project.createProject(
	friendly,
	slug,
	undefined,
	undefined,
	description,
	undefined,
	EDMT_ProjectFileFormat.EPRJ3
);
if (!uuid) {
	throw new Error('createProject 返回 undefined，工程创建失败');
}

await eda.dmt_Project.openProject(uuid);
await new Promise((r) => setTimeout(r, 3000));

const info = await eda.dmt_Project.getCurrentProjectInfo();
const roots = await eda.sys_FileSystem.getProjectsPaths();
const root = String(roots[0]).replace(/\\/g, '/').replace(/\/$/, '');
const projectDir = root + '/' + friendly + '/';

return { uuid, projectDir, info };
