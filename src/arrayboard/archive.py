"""Resolve a generated schematic page from a folder-format EPRJ3 archive."""

from __future__ import annotations

import json
from pathlib import Path


def _only_connected_page(manifest: Path, data: dict) -> str:
    """Fallback for archives whose generation report is missing.

    A generated project holds one sheet that belongs to a board with a PCB; the
    editor's default sheet does not. Picking that page keeps old archives
    reopenable even when an earlier step crashed before writing the report.
    """
    profile = data["profile"]
    boards = profile.get("boards") or {}
    pages = []
    for page in profile["sheets"].values():
        schematic = profile["schematics"][page["schematic_uuid"]]
        board = boards.get(schematic.get("board") or "")
        if not board or not board.get("pcb"):
            continue
        relative = Path("sch", schematic["name"], page["title"] + ".esch2")
        if (manifest.parent / relative).is_file():
            pages.append(relative.as_posix())
    if len(pages) != 1:
        raise ValueError("找不到生成报告，请用 --page 指定工程内的 .esch2 路径")
    return pages[0]


def archive_target(manifest: Path, page_source: str | None = None) -> dict[str, str]:
    if manifest.suffix.lower() != ".eprj3" or not manifest.is_file():
        raise ValueError(f"缺少 EPRJ3 工程清单：{manifest}")
    try:
        data = json.loads(manifest.read_text(encoding="utf-8-sig"))
        if data["format"] != "folder":
            raise ValueError("重开验证需要文件夹式 EPRJ3")
        if page_source is None:
            report = manifest.parent.parent / "project_format.json"
            generated = None
            if report.is_file():
                generated = json.loads(report.read_text(encoding="utf-8-sig")).get("generated_page")
            page_source = generated or _only_connected_page(manifest, data)

        relative = Path(page_source)
        if relative.is_absolute() or ".." in relative.parts or relative.suffix != ".esch2":
            raise ValueError(f"需指定工程内的 .esch2 相对路径：{page_source}")
        profile = data["profile"]
        matches = []
        for page_id, page in profile["sheets"].items():
            schematic_id = page["schematic_uuid"]
            schematic = profile["schematics"][schematic_id]
            expected = Path("sch", schematic["name"], page["title"] + ".esch2")
            if expected == relative and page["uuid"] == page_id and schematic["uuid"] == schematic_id:
                matches.append((schematic_id, schematic["name"], page_id, page["title"]))
        if len(matches) != 1 or not (manifest.parent / relative).is_file():
            raise ValueError(f"EPRJ3 清单与图页无法唯一对应：{page_source}")
        schematic_id, schematic_name, page_id, page_name = matches[0]
        return {
            "projectPath": manifest.as_posix(), "projectName": data["name"],
            "schematicId": schematic_id, "schematicName": schematic_name,
            "pageId": page_id, "pageName": page_name,
        }
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError(f"EPRJ3 工程清单缺少有效的原理图/图页信息：{manifest}") from exc
