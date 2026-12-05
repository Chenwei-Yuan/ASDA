// 环境探测：客户端类型、版本、工程根目录。
return {
	client: eda.sys_Environment.isClient(),
	version: eda.sys_Environment.getEditorCurrentVersion(),
	projects: await eda.sys_FileSystem.getProjectsPaths()
};
