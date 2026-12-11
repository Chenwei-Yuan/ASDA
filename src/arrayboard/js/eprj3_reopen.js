const tab = await eda.dmt_EditorControl.openDocument(pcbs[0].uuid);
if (tab) await eda.dmt_EditorControl.waitForDocumentReady(tab).catch(() => false);
await new Promise((resolve) => setTimeout(resolve, 1500));
const raw = await eda.pcb_Drc.check(true, false, true);
const violations = Array.isArray(raw) ? raw : [];
let components = [];
let tracks = [];
let vias = [];
try { components = await eda.pcb_PrimitiveComponent.getAll(); } catch (error) {}
try { tracks = await eda.pcb_PrimitiveLine.getAll(); } catch (error) {}
try { vias = await eda.pcb_PrimitiveVia.getAll(); } catch (error) {}
return {
  pcb: pcbs[0].name,
  components: components.length,
  tracks: tracks.length,
  vias: vias.length,
  drcPassed: violations.length === 0,
  drcCount: violations.length,
  drc: violations
};
