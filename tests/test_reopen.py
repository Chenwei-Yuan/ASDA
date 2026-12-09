import json
from pathlib import Path

import pytest

from arrayboard.archive import archive_target
from arrayboard.lceda import LcedaBackend, write_json
from arrayboard.netlist import render_protel2
from arrayboard.planner import build_plan
from arrayboard.spec import load_spec


@pytest.fixture
def archive(tmp_path):
    case = tmp_path / "归档 路径 #测试"
    manifest = case / "project" / "example.eprj3"
    manifest.parent.mkdir(parents=True)
    for name in ("target", "default"):
        page = manifest.parent / "sch" / name / "P1.esch2"
        page.parent.mkdir(parents=True)
        page.write_text("fixture", encoding="utf-8")
    write_json(manifest, {
        "format": "folder", "name": "example", "profile": {
            "schematics": {
                "sch-a": {"name": "target", "uuid": "sch-a"},
                "sch-b": {"name": "default", "uuid": "sch-b"},
            },
            "sheets": {
                "p-a": {"title": "P1", "uuid": "p-a", "schematic_uuid": "sch-a"},
                "p-b": {"title": "P1", "uuid": "p-b", "schematic_uuid": "sch-b"},
            },
        },
    })
    write_json(case / "project_format.json", {"generated_page": "sch/target/P1.esch2"})
    return manifest


def test_archive_target_selects_generated_page(archive):
    target = archive_target(archive)
    assert target["pageId"] == "p-a"
    assert target["schematicId"] == "sch-a"
    assert target["projectPath"] == archive.as_posix()


@pytest.mark.parametrize("page", ["sch/target/absent.esch2", "../target/P1.esch2"])
def test_cannot_open_unowned_or_outside_page(archive, page):
    with pytest.raises(ValueError, match=r"\.esch2"):
        archive_target(archive, page)


def test_archive_without_report_requires_explicit_page(archive):
    report = archive.parent.parent / "project_format.json"
    report.rename(report.with_suffix(".saved"))
    with pytest.raises(ValueError, match="--page"):
        archive_target(archive)
    assert archive_target(archive, "sch/target/P1.esch2")["pageId"] == "p-a"


def test_archive_without_report_recovers_the_board_page(archive):
    report = archive.parent.parent / "project_format.json"
    report.rename(report.with_suffix(".saved"))
    data = json.loads(archive.read_text(encoding="utf-8"))
    data["profile"]["boards"] = {"b-a": {"uuid": "b-a", "pcb": "pcb-a"}}
    data["profile"]["schematics"]["sch-a"]["board"] = "b-a"
    write_json(archive, data)
    assert archive_target(archive)["pageId"] == "p-a"


def test_reopen_fails_on_unready_and_closes_only_owned_session(archive, tmp_path, monkeypatch):
    backend = LcedaBackend()
    plan = build_plan(load_spec(Path(__file__).resolve().parents[1] / "specs/04x04_nano.yaml"))
    calls = []
    monkeypatch.setattr(backend, "doctor", lambda log: {"ok": True})

    def call(args, log, step, **kwargs):
        calls.append((step, args))
        if step == "sessions_before":
            return [{"sessionId": "user", "status": "alive"}]
        if step == "open_archive":
            return {"sessionId": "owned", "path": str(archive)}
        return {"status": "closed"}

    monkeypatch.setattr(backend, "_exec", call)
    monkeypatch.setattr(backend, "_invoke", lambda *a, **k: {
        "ok": False, "stage": "project", "attempts": [{"state": "loading"}],
    })
    result = backend.reopen(plan, archive, output_root=tmp_path)
    assert not result.ok and result.drc_passed is None
    assert "阶段 project" in result.errors[0]
    assert "netlist" not in result.artifacts
    assert calls[-1] == ("close_archive", ["session", "close", "--session", "owned", "--destroy"])


def test_unexplained_real_drc_warning_cannot_pass(archive, tmp_path, monkeypatch):
    backend = LcedaBackend()
    plan = build_plan(load_spec(Path(__file__).resolve().parents[1] / "specs/04x04_nano.yaml"))
    monkeypatch.setattr(backend, "doctor", lambda log: {"ok": True})
    monkeypatch.setattr(backend, "_exec", lambda args, log, step, **k: [] if step == "sessions_before" else {
        "sessionId": "new", "path": str(archive),
    })
    monkeypatch.setattr(backend, "_invoke", lambda *a, **k: {
        "ok": True, "netlist": render_protel2(plan), "drc": [{"type": "warn", "rule": "UNKNOWN"}],
    })
    result = backend.reopen(plan, archive, output_root=tmp_path)
    assert not result.ok and result.drc_passed is False
    assert not result.netlist_errors and "UNKNOWN" in result.errors[0]

    monkeypatch.setattr(backend, "_invoke", lambda *a, **k: {
        "ok": True, "netlist": render_protel2(plan), "drc": True,
    })
    malformed = backend.reopen(plan, archive, output_root=tmp_path)
    assert not malformed.ok and malformed.drc_passed is None
    assert Path(malformed.artifacts["log"]).is_file()
