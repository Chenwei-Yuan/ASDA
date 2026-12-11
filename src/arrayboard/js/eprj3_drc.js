const raw = await eda.pcb_Drc.check(true, false, true);
const violations = Array.isArray(raw) ? raw : [];
return { count: violations.length, violations };
