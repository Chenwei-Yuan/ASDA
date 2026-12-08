const { projectId, schematicId, pageId } = request;
const pcbId = await eda.dmt_Pcb.createPcb();
if (!pcbId || !await eda.dmt_Project.waitForReady(projectId, 15000)) throw new Error("createPcb not ready");
const loose = await eda.dmt_Pcb.getPcbInfo(pcbId);
const boardName = await eda.dmt_Board.createBoard(schematicId, pcbId);
if (!boardName || !await eda.dmt_Project.waitForReady(projectId, 15000)) throw new Error("createBoard not ready");
const board = await eda.dmt_Board.getBoardInfo(boardName);
if (board?.pcb?.uuid !== pcbId || board?.schematic?.uuid !== schematicId ||
    board.parentProjectUuid !== projectId || !board.schematic.page.some(page => page.uuid === pageId)) {
    throw new Error("invalid relationship: " + JSON.stringify(board));
}
return {boardName, pcbId, pcbName: board.pcb.name, loose, board};
