const imported = await eda.pcb_Document.importChanges(undefined, true);
await new Promise((resolve) => setTimeout(resolve, 1200));
const raw = await eda.pcb_Drc.check(true, false, true);
const violations = Array.isArray(raw) ? raw : [];
return { imported, count: violations.length, violations };
