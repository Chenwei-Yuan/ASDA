"""电气规划器：把阵列规格变成可执行的器件/网络/BOM/引脚表计划。"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .spec import DesignSpec, SpecError


DEFAULT_CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"


@dataclass
class Component:
    ref: str
    role: str
    part: str
    lcsc: str
    mpn: str
    value: str
    footprint: str
    x: int
    y: int
    rotation: int = 0
    alternate_lcsc: str | None = None
    alternate_mpn: str | None = None


@dataclass
class Connection:
    ref: str
    pin: str
    net: str
    kind: str = "signal"  # signal | power | ground


@dataclass
class DesignPlan:
    spec: DesignSpec
    components: list[Component]
    connections: list[Connection]
    nets: dict[str, list[tuple[str, str]]]
    bom: list[dict[str, Any]]
    pinmap: list[dict[str, Any]]
    host_pins: list[dict[str, Any]]
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "spec": {
                "name": self.spec.name,
                "title": self.spec.title,
                "description": self.spec.description,
                "rows": self.spec.rows,
                "cols": self.spec.cols,
                "pitch_mm": self.spec.array.pitch_mm,
                "host": self.spec.host.board,
                "supply_v": self.spec.host.supply_v,
                "adc_pin": self.spec.host.adc_pin,
                "board": asdict(self.spec.board),
            },
            "components": [asdict(c) for c in self.components],
            "connections": [asdict(c) for c in self.connections],
            "nets": {k: [list(p) for p in v] for k, v in self.nets.items()},
            "bom": self.bom,
            "pinmap": self.pinmap,
            "host_pins": self.host_pins,
            "meta": self.meta,
        }


class PartLibrary:
    def __init__(self, config_dir: str | Path | None = None):
        self.config_dir = Path(config_dir) if config_dir else DEFAULT_CONFIG_DIR
        self.parts = self._load("parts.yaml")["parts"]
        self.hosts = self._load("hosts.yaml")["hosts"]

    def _load(self, name: str) -> dict[str, Any]:
        path = self.config_dir / name
        if not path.exists():
            raise SpecError(f"配置文件不存在：{path}")
        return yaml.safe_load(path.read_text(encoding="utf-8"))

    def part(self, key: str) -> dict[str, Any]:
        if key not in self.parts:
            raise SpecError(f"器件库中不存在角色：{key}")
        return self.parts[key]

    def host(self, key: str) -> dict[str, Any]:
        if key not in self.hosts:
            raise SpecError(f"宿主库中不存在：{key}")
        return self.hosts[key]


def _net_kind(net: str) -> str:
    if net in ("+5V", "VCC", "3V3", "+3V3"):
        return "power"
    if net == "GND":
        return "ground"
    return "signal"


def _channel_code(channel: int) -> dict[str, int]:
    """CD4051：A 为最低位，C 为最高位。"""
    return {"A": channel & 1, "B": (channel >> 1) & 1, "C": (channel >> 2) & 1}


def build_plan(spec: DesignSpec, config_dir: str | Path | None = None) -> DesignPlan:
    lib = PartLibrary(config_dir)
    host = lib.host(spec.host.board)
    mux_part = lib.part("cd4051")

    components: list[Component] = []
    connections: list[Connection] = []
    nets: dict[str, list[tuple[str, str]]] = OrderedDict()
    pinmap: list[dict[str, Any]] = []

    def add_connection(ref: str, pin: str, net: str) -> None:
        pin = str(pin)
        kind = _net_kind(net)
        item = Connection(ref=ref, pin=pin, net=net, kind=kind)
        # 同一 (ref,pin,net) 只保留一条
        for existing in connections:
            if existing.ref == ref and existing.pin == pin and existing.net == net:
                return
        connections.append(item)
        nets.setdefault(net, []).append((ref, pin))

    def add_component(
        ref: str,
        role: str,
        part_key: str,
        x: int,
        y: int,
        rotation: int = 0,
    ) -> Component:
        p = lib.part(part_key)
        comp = Component(
            ref=ref,
            role=role,
            part=part_key,
            lcsc=p["lcsc"],
            mpn=p["mpn"],
            value=p["value"],
            footprint=p.get("footprint", ""),
            x=x,
            y=y,
            rotation=rotation,
            alternate_lcsc=p.get("alternate_lcsc"),
            alternate_mpn=p.get("alternate_mpn"),
        )
        components.append(comp)
        return comp

    # ---------- 1. 阵列连接器 ----------
    connector_refs: list[str] = []
    for i in range(spec.connector_count):
        ref = f"J{i + 1}"
        connector_refs.append(ref)
        add_component(ref, "array_connector", "header_1x8", 140, 700 - i * 130)

    # ---------- 2. 扫描 mux ----------
    row_mux_refs: list[str] = []
    col_mux_refs: list[str] = []
    for i in range(spec.row_muxes):
        ref = f"U{i + 1}"
        row_mux_refs.append(ref)
        add_component(
            ref,
            "row_mux",
            "cd4051",
            420 + (i % 2) * 230,
            680 - (i // 2) * 170,
        )
    for i in range(spec.col_muxes):
        ref = f"U{spec.row_muxes + i + 1}"
        col_mux_refs.append(ref)
        add_component(
            ref,
            "col_mux",
            "cd4051",
            420 + (i % 2) * 230,
            680 - (i // 2) * 170,
        )

    # ---------- 3. mux 电源、地址、使能 ----------
    for axis, refs in (("ROW", row_mux_refs), ("COL", col_mux_refs)):
        for idx, ref in enumerate(refs):
            add_connection(ref, mux_part["vdd_pin"], "+5V")
            add_connection(ref, mux_part["vss_pin"], "GND")
            add_connection(ref, mux_part["vee_pin"], "GND")
            # COM：行侧接 ADC 读，列侧接 +5V 激励
            add_connection(
                ref, mux_part["com_pin"], "ADC" if axis == "ROW" else "+5V"
            )
            # 地址
            for bit in ("A", "B", "C"):
                add_connection(ref, mux_part["addr_pins"][bit], f"{axis[0]}A_{bit}")
            # 使能：第一颗常开，第二颗由 MCU 控制
            if idx == 0:
                add_connection(ref, mux_part["inh_pin"], "GND")
            else:
                add_connection(ref, mux_part["inh_pin"], f"{axis}_EN{idx}")

    # ---------- 4. 阵列电极与 mux 通道 ----------
    for r in range(spec.rows):
        mux_idx = r // 8
        channel = r % 8
        ref = row_mux_refs[mux_idx]
        pin = str(mux_part["channel_pins"][channel])
        net = f"ROW_{r}"
        add_connection(ref, pin, net)
        conn = connector_refs[r // 8]
        add_connection(conn, str(1 + r % 8), net)
        code = _channel_code(channel)
        pinmap.append(
            {
                "axis": "ROW",
                "index": r,
                "net": net,
                "mux": ref,
                "channel": channel,
                "mux_pin": pin,
                "connector": conn,
                "connector_pin": str(1 + r % 8),
                "addr_a": code["A"],
                "addr_b": code["B"],
                "addr_c": code["C"],
                "enable_net": "" if mux_idx == 0 else f"ROW_EN{mux_idx}",
                "host_addr": "D2/D3/D4",
                "host_enable": "" if mux_idx == 0 else "D8",
            }
        )

    for c in range(spec.cols):
        mux_idx = c // 8
        channel = c % 8
        ref = col_mux_refs[mux_idx]
        pin = str(mux_part["channel_pins"][channel])
        net = f"COL_{c}"
        add_connection(ref, pin, net)
        line_index = spec.rows + c
        conn = connector_refs[line_index // 8]
        add_connection(conn, str(1 + line_index % 8), net)
        code = _channel_code(channel)
        pinmap.append(
            {
                "axis": "COL",
                "index": c,
                "net": net,
                "mux": ref,
                "channel": channel,
                "mux_pin": pin,
                "connector": conn,
                "connector_pin": str(1 + line_index % 8),
                "addr_a": code["A"],
                "addr_b": code["B"],
                "addr_c": code["C"],
                "enable_net": "" if mux_idx == 0 else f"COL_EN{mux_idx}",
                "host_addr": "D5/D6/D7",
                "host_enable": "" if mux_idx == 0 else "D9",
            }
        )

    # ---------- 5. 去耦电容 ----------
    for i, ref_mux in enumerate(row_mux_refs + col_mux_refs):
        ref = f"C{i + 1}"
        add_component(ref, "decoupling", "cap_100n", 560 + i * 90, 220)
        add_connection(ref, "1", "+5V")
        add_connection(ref, "2", "GND")

    # ---------- 6. ADC 下拉 ----------
    add_component("R1", "pulldown", "res_10k", 420, 220)
    add_connection("R1", "1", "ADC")
    add_connection("R1", "2", "GND")

    # ---------- 7. 宿主排针 ----------
    host_pin_lookup: dict[str, list[tuple[str, str]]] = {}
    for header_ref, header in host["headers"].items():
        add_component(
            header_ref,
            "host_header",
            header["part"],
            950,
            620 if header_ref == "JH1" else 380,
        )
        for pin, signal in header["pins"].items():
            host_pin_lookup.setdefault(signal, []).append((header_ref, str(pin)))

    # 电源与 ADC
    for signal, net in (
        ("5V", "+5V"),
        ("GND", "GND"),
        (spec.host.adc_pin, "ADC"),
    ):
        for ref, pin in host_pin_lookup.get(signal, []):
            add_connection(ref, pin, net)

    # 数字控制
    digital_map: list[tuple[str, str]] = [
        ("D2", "RA_A"),
        ("D3", "RA_B"),
        ("D4", "RA_C"),
        ("D5", "CA_A"),
        ("D6", "CA_B"),
        ("D7", "CA_C"),
        ("D8", "ROW_EN1"),
        ("D9", "COL_EN1"),
    ]
    for signal, net in digital_map:
        # 单组 mux 时不需要对应的组使能
        if net == "ROW_EN1" and spec.row_muxes <= 1:
            continue
        if net == "COL_EN1" and spec.col_muxes <= 1:
            continue
        for ref, pin in host_pin_lookup.get(signal, []):
            add_connection(ref, pin, net)

    # ---------- 8. BOM ----------
    bom_groups: dict[str, dict[str, Any]] = OrderedDict()
    for comp in components:
        key = comp.lcsc
        if key not in bom_groups:
            bom_groups[key] = {
                "lcsc": comp.lcsc,
                "mpn": comp.mpn,
                "value": comp.value,
                "footprint": comp.footprint,
                "quantity": 0,
                "refs": [],
            }
        bom_groups[key]["quantity"] += 1
        bom_groups[key]["refs"].append(comp.ref)
    bom = list(bom_groups.values())

    # ---------- 9. 宿主引脚表 ----------
    host_pins: list[dict[str, Any]] = []
    used = {(c.ref, c.pin) for c in connections}
    for header_ref, header in host["headers"].items():
        for pin, signal in header["pins"].items():
            if (header_ref, str(pin)) in used:
                net = next(
                    c.net
                    for c in connections
                    if c.ref == header_ref and c.pin == str(pin)
                )
            else:
                net = ""
            host_pins.append(
                {
                    "header": header_ref,
                    "pin": str(pin),
                    "signal": signal,
                    "net": net,
                }
            )

    meta = {
        "rows": spec.rows,
        "cols": spec.cols,
        "crosspoints": spec.crosspoints,
        "electrode_count": spec.electrode_count,
        "row_muxes": spec.row_muxes,
        "col_muxes": spec.col_muxes,
        "mux_count": spec.mux_count,
        "connector_count": spec.connector_count,
        "component_count": len(components),
        "connection_count": len(connections),
        "net_count": len(nets),
        "bom_lines": len(bom),
    }

    return DesignPlan(
        spec=spec,
        components=components,
        connections=connections,
        nets=nets,
        bom=bom,
        pinmap=pinmap,
        host_pins=host_pins,
        meta=meta,
    )
