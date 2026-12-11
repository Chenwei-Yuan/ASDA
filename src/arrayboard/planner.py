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
    pin_count: int
    library_value: str | None = None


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

    pin_nets: dict[tuple[str, str], str] = {}
    host_pin_lookup: dict[str, list[tuple[str, str]]] = {}
    for header_ref, header in host["headers"].items():
        for pin, signal in header["pins"].items():
            host_pin_lookup.setdefault(signal, []).append((header_ref, str(pin)))

    def add_connection(ref: str, pin: str, net: str) -> None:
        key = (ref, str(pin))
        previous = pin_nets.get(key)
        if previous is not None:
            if previous != net:
                raise SpecError(f"{ref}-{pin} 同时分配给 {previous} 和 {net}")
            return
        pin_nets[key] = net
        connections.append(Connection(ref, key[1], net, _net_kind(net)))
        nets.setdefault(net, []).append(key)

    def add_component(ref: str, role: str, part_key: str) -> None:
        p = lib.part(part_key)
        components.append(Component(
            ref, role, part_key, p["lcsc"], p["mpn"], p["value"],
            p["footprint"], p["pin_count"], p.get("library_value"),
        ))

    def connect_host(signal: str, net: str) -> None:
        pins = host_pin_lookup.get(signal)
        if not pins:
            raise SpecError(f"宿主配置中找不到 {signal}")
        for ref, pin in pins:
            add_connection(ref, pin, net)

    connector_refs = [f"J{i + 1}" for i in range(spec.connector_count)]
    for ref in connector_refs:
        add_component(ref, "array_connector", spec.connector_part)

    for header_ref, header in host["headers"].items():
        add_component(header_ref, "host_header", header["part"])
    connect_host("5V", "+5V")
    connect_host("GND", "GND")
    connect_host(spec.host.adc_pin, "ADC")

    add_component("R1", "pulldown", "res_10k")
    add_connection("R1", "1", "ADC")
    add_connection("R1", "2", "GND")

    mux_index = 0
    pullup_index = 1
    for axis, count, banks, offset in (
        ("ROW", spec.rows, spec.row_muxes, 0),
        ("COL", spec.cols, spec.col_muxes, spec.rows),
    ):
        control = host["scan"][axis]
        for bit, signal in zip("ABC", control["address"], strict=True):
            connect_host(signal, f"{axis[0]}A_{bit}")

        for bank in range(banks):
            mux_index += 1
            ref = f"U{mux_index}"
            add_component(ref, f"{axis.lower()}_mux", "cd4051")
            for key, net in (
                ("vdd_pin", "+5V"), ("vss_pin", "GND"), ("vee_pin", "GND"),
                ("com_pin", "ADC" if axis == "ROW" else "+5V"),
            ):
                add_connection(ref, mux_part[key], net)
            for bit in "ABC":
                add_connection(ref, mux_part["addr_pins"][bit], f"{axis[0]}A_{bit}")

            enable_net, host_enable = "", ""
            if banks > 1:
                enable_net = f"{axis}_EN{bank}"
                host_enable = control["inhibit"][bank]
                connect_host(host_enable, enable_net)
                pullup_index += 1
                pullup = f"R{pullup_index}"
                add_component(pullup, "inhibit_pullup", "res_10k")
                add_connection(pullup, "1", "+5V")
                add_connection(pullup, "2", enable_net)
            add_connection(ref, mux_part["inh_pin"], enable_net or "GND")

            capacitor = f"C{mux_index}"
            add_component(capacitor, "decoupling", "cap_100n")
            add_connection(capacitor, "1", "+5V")
            add_connection(capacitor, "2", "GND")

            for electrode in range(8 * bank, min(count, 8 * (bank + 1))):
                channel = electrode % 8
                pin = str(mux_part["channel_pins"][channel])
                connector_index, connector_pin = divmod(offset + electrode, 8)
                connector_ref = connector_refs[connector_index]
                connector_pin = str(connector_pin + 1)
                net = f"{axis}_{electrode}"
                add_connection(ref, pin, net)
                add_connection(connector_ref, connector_pin, net)
                code = _channel_code(channel)
                pinmap.append({
                    "axis": axis, "index": electrode, "net": net, "mux": ref,
                    "channel": channel, "mux_pin": pin, "connector": connector_ref,
                    "connector_pin": connector_pin, "addr_a": code["A"],
                    "addr_b": code["B"], "addr_c": code["C"],
                    "enable_net": enable_net, "host_addr": "/".join(control["address"]),
                    "host_enable": host_enable, "selected_inh": 0, "deselected_inh": 1 if enable_net else "",
                })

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
    for header_ref, header in host["headers"].items():
        for pin, signal in header["pins"].items():
            net = pin_nets.get((header_ref, str(pin)), "")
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
        "mux_pins": {"supply": str(mux_part["vdd_pin"]), "inhibit": str(mux_part["inh_pin"])},
        "connector_count": spec.connector_count,
        "r_ref_kohm": spec.array.r_ref_kohm,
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
