// request is serialized by the Python backend into the invocation file.
const { name, description } = request;
const projectId = await eda.dmt_Project.createProject(
    name, name, undefined, undefined, description, undefined, EDMT_ProjectFileFormat.EPRJ3
);
if (!projectId) throw new Error("createProject returned no project UUID");
const roots = await eda.sys_FileSystem.getProjectsPaths();
if (!roots?.length) throw new Error("EDA returned no project storage roots");
const projectDirs = roots.map(root => root.replace(/\\/g, "/").replace(/\/$/, "") + "/" + name);

// Return the UUID and paths before opening the project so later failures retain its identity.
return { projectId, projectDirs };
