"""Protel2 parsing and exact comparison of network endpoints."""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Iterable

from .planner import DesignPlan

_TOKEN_RE = re.compile(r"^([A-Za-z][A-Za-z0-9_]*)-(\d+)(?:\s|$)")


def _parse(text: str) -> tuple[dict[str, set[str]], list[str]]:
    nets: dict[str, set[str]] = {}
    errors: list[str] = []
    in_part = False
    in_net = False
    net: str | None = None
    for number, raw in enumerate(text.lstrip("\ufeff").splitlines(), start=1):
        line = raw.strip()
        if in_part:
            in_part = line != "]"
            continue
        if not line or line == "PROTEL NETLIST 2.0":
            continue
        if line == "[" and not in_net:
            in_part = True
            continue
        if line.startswith("(") and not in_net:
            in_net = True
            line = line[1:].strip()
            if not line:
                continue
        if line == ")" and in_net:
            if net is None:
                errors.append(f"第 {number} 行存在无名网络块")
            in_net, net = False, None
            continue
        if not in_net:
            errors.append(f"第 {number} 行存在无法识别的网表记录：{line}")
        elif net is None:
            net = line
            if net in nets:
                errors.append(f"重复的网络块 {net}")
            nets.setdefault(net, set())
        elif match := _TOKEN_RE.match(line):
            token = f"{match[1]}-{match[2]}"
            if token in nets[net]:
                errors.append(f"网络 {net} 重复连接 {token}")
            nets[net].add(token)
        else:
            errors.append(f"第 {number} 行含非法引脚记录：{line}")
    if in_part or in_net:
        errors.append("网表包含未闭合的记录块")
    return nets, errors


def parse_protel2(text: str) -> dict[str, set[str]]:
    """Extract net names and endpoints from a Protel2 export."""
    return _parse(text)[0]


def parse_protel2_parts(text: str) -> dict[str, dict[str, str]]:
    """Read EDA-exported component properties for the BOM identity check."""
    parts = {}
    for block in re.finditer(r"^\[\s*\r?\n(.*?)^\]\s*$", text, re.MULTILINE | re.DOTALL):
        lines = block[1].splitlines()
        props = dict(zip(lines[::2], lines[1::2]))
        ref = props.get("DESIGNATOR")
        if not ref or ref in parts:
            raise ValueError(f"Protel2 器件记录的位号为空或重复：{ref}")
        parts[ref] = props
    return parts


def render_protel2(plan: DesignPlan) -> str:
    """Render the planner's expected connectivity, also used by Mock."""
    lines: list[str] = []
    for net in sorted(plan.nets):
        lines.extend(["(", net])
        lines.extend(f"{ref}-{pin}" for ref, pin in sorted(plan.nets[net]))
        lines.append(")")
    return "\n".join(lines) + "\n"


def verify_netlist(plan: DesignPlan, text: str) -> list[str]:
    actual, errors = _parse(text)
    expected = {net: {f"{ref}-{pin}" for ref, pin in pins} for net, pins in plan.nets.items()}
    for net in sorted(expected.keys() - actual.keys()):
        errors.append(f"缺少网络 {net}")
    for net in sorted(actual.keys() - expected.keys()):
        errors.append(f"额外网络 {net}")

    token_to_nets: dict[str, set[str]] = defaultdict(set)
    for net, tokens in actual.items():
        for token in tokens:
            token_to_nets[token].add(net)
    for net, pins in expected.items():
        for pin in sorted(pins - actual.get(net, set())):
            errors.append(f"网络 {net} 缺少连接 {pin}（实际网络 {sorted(token_to_nets[pin])}）")
    for net, pins in actual.items():
        for pin in sorted(pins - expected.get(net, set())):
            errors.append(f"网络 {net} 额外连接 {pin}")
    for token, seen in token_to_nets.items():
        if len(seen) > 1:
            errors.append(f"引脚 {token} 同时出现在多个网络：{sorted(seen)}")
    return errors


def unexpected_tokens(plan: DesignPlan, text: str) -> list[str]:
    expected = {f"{ref}-{pin}" for pins in plan.nets.values() for ref, pin in pins}
    return sorted(
        f"{net}: {token}"
        for net, tokens in parse_protel2(text).items()
        for token in tokens - expected
    )


def summarize_nets(nets: dict[str, set[str]], limit: int = 10) -> list[str]:
    lines = [f"{net}: {len(nets[net])} pins" for net in sorted(nets)[:limit]]
    if len(nets) > limit:
        lines.append(f"... 共 {len(nets)} 个网络")
    return lines


def iter_connections(plan: DesignPlan) -> Iterable[tuple[str, str, str]]:
    for conn in plan.connections:
        yield conn.ref, conn.pin, conn.net
