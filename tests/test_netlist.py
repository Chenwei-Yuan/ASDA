from pathlib import Path

import pytest

from arrayboard.netlist import (
    parse_protel2,
    render_protel2,
    unexpected_tokens,
    verify_netlist,
)
from arrayboard.planner import build_plan
from arrayboard.spec import load_spec

ROOT = Path(__file__).resolve().parents[1]
SPECS = ROOT / "specs"


@pytest.mark.parametrize("filename", ["04x04_nano.yaml", "08x08_nano.yaml", "16x16_nano.yaml"])
def test_rendered_netlist_verifies(filename):
    plan = build_plan(load_spec(SPECS / filename))
    text = render_protel2(plan)
    assert verify_netlist(plan, text) == []
    assert unexpected_tokens(plan, text) == []
    parsed = parse_protel2(text)
    assert set(parsed) == set(plan.nets)


def test_missing_pin_detected():
    plan = build_plan(load_spec(SPECS / "04x04_nano.yaml"))
    text = render_protel2(plan)
    # 删掉 ROW_0 中的一行
    lines = [line for line in text.splitlines() if line != "U1-13"]
    broken = "\n".join(lines)
    errors = verify_netlist(plan, broken)
    assert errors
    assert any("U1-13" in item for item in errors)


def test_wrong_net_detected():
    plan = build_plan(load_spec(SPECS / "04x04_nano.yaml"))
    text = render_protel2(plan)
    # 把 U1-13 从 ROW_0 挪到 ROW_1
    lines = [line for line in text.splitlines() if line != "U1-13"]
    out = []
    for line in lines:
        out.append(line)
        if line == "ROW_1":
            out.append("U1-13")
    broken = "\n".join(out)
    errors = verify_netlist(plan, broken)
    assert any("ROW_0" in item and "U1-13" in item for item in errors)


def test_real_protel2_records_and_extra_pins():
    plan = build_plan(load_spec(SPECS / "04x04_nano.yaml"))
    text = ("PROTEL NETLIST 2.0\r\n[\r\nDESIGNATOR\r\nU1\r\nDESCRIPTION\r\n制造商\r\n]\r\n"
            + render_protel2(plan).replace("U1-13\n", "U1-13 CD4051BM96-CH0 Passive\n"))
    assert verify_netlist(plan, text) == []
    broken = text.replace("ROW_0\n", "ROW_0\nU1-4\nU1-13\n") + "(\nEXTRA\nJH1-1\n)\n"
    errors = verify_netlist(plan, broken)
    assert "网络 ROW_0 额外连接 U1-4" in errors
    assert "网络 ROW_0 重复连接 U1-13" in errors
    assert "额外网络 EXTRA" in errors


def test_truncated_netlist_cannot_pass():
    plan = build_plan(load_spec(SPECS / "04x04_nano.yaml"))
    assert "网表包含未闭合的记录块" in verify_netlist(plan, render_protel2(plan)[:-2])
