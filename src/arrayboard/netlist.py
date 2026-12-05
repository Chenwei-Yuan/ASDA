"""Protel2 网表解析与连接比对。"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Iterable

from .planner import DesignPlan

_TOKEN_RE = re.compile(r"^([A-Za-z][A-Za-z0-9_]*)-(\d+)\b")


def parse_protel2(text: str) -> dict[str, set[str]]:
    """解析 Protel2 网表，返回 net -> {"REF-PIN", ...}。"""
    nets: dict[str, set[str]] = {}
    current: str | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("("):
            rest = line[1:].strip()
            current = rest if rest else None
            if current:
                nets.setdefault(current, set())
            continue
        if line == ")":
            current = None
            continue
        if current is None:
            # 没有括号包裹的简化格式：第一行是网络名
            current = line
            nets.setdefault(current, set())
            continue
        match = _TOKEN_RE.match(line)
        if match:
            nets[current].add(f"{match.group(1)}-{match.group(2)}")
    return nets


def render_protel2(plan: DesignPlan) -> str:
    """从计划生成 Protel2 网表，用于 mock 测试和人工对照。"""
    lines: list[str] = []
    for net in sorted(plan.nets):
        lines.append("(")
        lines.append(net)
        for ref, pin in sorted(plan.nets[net]):
            lines.append(f"{ref}-{pin}")
        lines.append(")")
    return "\n".join(lines) + "\n"


def verify_netlist(plan: DesignPlan, text: str) -> list[str]:
    """逐网络比对规划连接与实际网表，返回 human-readable 错误列表。"""
    actual = parse_protel2(text)
    errors: list[str] = []

    token_to_nets: dict[str, set[str]] = defaultdict(set)
    for net, tokens in actual.items():
        for token in tokens:
            token_to_nets[token].add(net)

    for net, expected_pins in plan.nets.items():
        actual_tokens = actual.get(net, set())
        for ref, pin in expected_pins:
            token = f"{ref}-{pin}"
            if token not in actual_tokens:
                errors.append(
                    f"网络 {net} 缺少连接 {token}（实际网表中该引脚在 "
                    f"{sorted(token_to_nets.get(token, [])) or '未找到'}）"
                )

    expected_tokens = {
        f"{ref}-{pin}" for pins in plan.nets.values() for ref, pin in pins
    }
    for token, net_set in token_to_nets.items():
        if token in expected_tokens and len(net_set) > 1:
            errors.append(f"引脚 {token} 同时出现在多个网络：{sorted(net_set)}")

    return errors


def unexpected_tokens(plan: DesignPlan, text: str) -> list[str]:
    """列出网表中出现、但计划中没有的引脚（用于发现短路/误连）。"""
    actual = parse_protel2(text)
    expected = {
        f"{ref}-{pin}" for pins in plan.nets.values() for ref, pin in pins
    }
    extras: list[str] = []
    for net, tokens in actual.items():
        for token in tokens:
            if token not in expected:
                extras.append(f"{net}: {token}")
    return sorted(extras)


def summarize_nets(nets: dict[str, set[str]], limit: int = 10) -> list[str]:
    """生成简短网络摘要，便于日志。"""
    lines = []
    for net in sorted(nets)[:limit]:
        lines.append(f"{net}: {len(nets[net])} pins")
    if len(nets) > limit:
        lines.append(f"... 共 {len(nets)} 个网络")
    return lines


def iter_connections(plan: DesignPlan) -> Iterable[tuple[str, str, str]]:
    for conn in plan.connections:
        yield conn.ref, conn.pin, conn.net
