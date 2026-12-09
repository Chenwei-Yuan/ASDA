"""Parametric routing planning, geometric connectivity proof and verdicts.

The router itself is the editor's official job-model engine (`startAutoRouting`).
This module owns everything around it: which nets exist and what they mean
electrically, in which order and on which layers they are routed, which ladder of
parametric attempts is allowed, and the independent proof that the copper the
editor produced really connects every planned net without touching another one.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from math import hypot
from typing import Any, Iterable

from .planner import DesignPlan

MM_PER_MIL = 0.0254
CONTACT_TOL = 0.012          # mm; two copper shapes closer than this are joined
TOP = 1
BOTTOM = 2
THROUGH_HOLE_LAYER = 12
INNER_LAYERS = (15, 16)

# Electrical role -> routing class. Priority decides the order inside one attempt:
# supply rails are routed first because everything else can via over them.
CLASS_RULES = (
    ("PWR", ("+5V", "VCC", "VBUS", "3V3", "+3V3"), 40),
    ("GND", ("GND", "AGND", "DGND"), 30),
    ("ADC", ("ADC", "SENSE", "SIG"), 25),
    ("ADDR", ("_A", "_B", "_C", "_EN", "INH"), 20),
    ("ELECTRODE", ("ROW_", "COL_"), 10),
)


def classify_net(name: str) -> str:
    upper = name.upper()
    for label, keys, _ in CLASS_RULES:
        if any(key in upper for key in keys):
            return label
    return "SIGNAL"


def routing_plan(plan: DesignPlan) -> dict:
    """Unified, data-driven routing plan: same code for every array size."""
    groups: dict[str, list[str]] = defaultdict(list)
    for name in plan.nets:
        groups[classify_net(name)].append(name)
    priority = {label: rank for label, _, rank in CLASS_RULES}
    priority.setdefault("SIGNAL", 15)
    classes = [
        {"name": label, "nets": sorted(nets), "priority": priority[label]}
        for label, nets in sorted(groups.items(), key=lambda item: -priority[item[0]])
    ]
    copper = [TOP, BOTTOM, *INNER_LAYERS] if plan.spec.board.layers > 2 else [TOP, BOTTOM]
    return {
        "classes": classes, "copperLayers": copper,
        "netRoles": {name: classify_net(name) for name in plan.nets},
    }


def route_attempts(plan: DesignPlan, routing: dict | None = None) -> list[dict]:
    """Bounded, ordered retry ladder - every entry is legal on the same board."""
    routing = routing or routing_plan(plan)
    layers = routing["copperLayers"]
    horizontal = [{"id": layers[index], "dir": "H" if index % 2 == 0 else "V"}
                  for index in range(len(layers))]
    vertical = [{"id": item["id"], "dir": "V" if item["dir"] == "H" else "H"} for item in horizontal]
    return [
        {
            "label": "ultra-fast/HV", "engine": "ultra",
            "props": {
                "optimization": 2, "cornerStyle": 0, "existingPrimitiveMode": "remove",
                "engineConfig": {"layers": horizontal, "classes": routing["classes"], "rounds": 2},
            },
        },
        {
            "label": "ultra-fast/VH", "engine": "ultra",
            "props": {
                "optimization": 2, "cornerStyle": 0, "existingPrimitiveMode": "remove",
                "engineConfig": {"layers": vertical, "classes": routing["classes"], "rounds": 2},
            },
        },
        {
            "label": "ultra-fast/relaxed", "engine": "ultra",
            "props": {
                "optimization": 2, "cornerStyle": 0, "existingPrimitiveMode": "remove",
                "engineConfig": {
                    "layers": [{"id": item["id"], "dir": None} for item in horizontal],
                    "classes": routing["classes"], "rounds": 6, "pfPasses": 6, "maxRip": 0,
                    "cluster": [200, 400, 800], "clusterTries": 3,
                },
            },
        },
        {
            "label": "completion/classic", "engine": "classic",
            "props": {
                "optimization": 1, "cornerStyle": 0, "existingPrimitiveMode": "remove",
                "layers": layers,
            },
        },
    ]


def _pad_geometry(item: dict) -> dict:
    """Real copper footprint of a pad: circle, stadium (oval) or rectangle.

    Connector pads are round, SOIC pads are stadiums. Treating a 1.7 mm round pad
    as its bounding box invents copper in the corners and turns legal clearance
    into a phantom short, so the shape itself is kept.
    """
    shape = item.get("shape") or []
    kind = str(shape[0]).upper() if shape else "RECT"
    if kind in {"ELLIPSE", "OVAL", "RECT", "RECTANGLE"} and len(shape) >= 3:
        width, height = float(shape[1]) * MM_PER_MIL, float(shape[2]) * MM_PER_MIL
    else:
        width = height = 0.0
    if item.get("rotation") and round(item["rotation"]) % 180 == 90:
        width, height = height, width
    x, y = item["x"] * MM_PER_MIL, item["y"] * MM_PER_MIL
    if kind in {"ELLIPSE", "OVAL"} and width and height:
        if abs(width - height) < 1e-6:
            return {"kind": "circle", "c": (x, y), "r": width / 2}
        if width > height:
            return {"kind": "capsule", "a": (x - (width - height) / 2, y),
                    "b": (x + (width - height) / 2, y), "r": height / 2}
        return {"kind": "capsule", "a": (x, y - (height - width) / 2),
                "b": (x, y + (height - width) / 2), "r": width / 2}
    return {"kind": "rect", "box": (x - width / 2, y - height / 2, x + width / 2, y + height / 2)}


def _boxes(item: dict) -> tuple[float, float, float, float]:
    """Axis-aligned pad box in mm (kept for reporting and rectangle pads)."""
    geometry = _pad_geometry(item)
    if geometry["kind"] == "rect":
        return geometry["box"]
    if geometry["kind"] == "circle":
        (x, y), r = geometry["c"], geometry["r"]
        return (x - r, y - r, x + r, y + r)
    (ax, ay), (bx, by), r = geometry["a"], geometry["b"], geometry["r"]
    return (min(ax, bx) - r, min(ay, by) - r, max(ax, bx) + r, max(ay, by) + r)


def _point_segment(px, py, ax, ay, bx, by) -> float:
    dx, dy = bx - ax, by - ay
    if dx == 0 and dy == 0:
        return hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return hypot(px - ax - t * dx, py - ay - t * dy)


def _segment_segment(a, b, c, d) -> float:
    """Minimum distance between two finite segments (0 when they really cross)."""
    def orient(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    d1, d2 = orient(c, d, a), orient(c, d, b)
    d3, d4 = orient(a, b, c), orient(a, b, d)
    if ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0)):
        return 0.0
    return min(_point_segment(*a, *c, *d), _point_segment(*b, *c, *d),
               _point_segment(*c, *a, *b), _point_segment(*d, *a, *b))


def _point_box(px, py, box) -> float:
    dx = max(box[0] - px, 0.0, px - box[2])
    dy = max(box[1] - py, 0.0, py - box[3])
    return hypot(dx, dy)


def _segment_box(a, b, box) -> float:
    if _point_box(*a, box) == 0 or _point_box(*b, box) == 0:
        return 0.0
    corners = [(box[0], box[1]), (box[2], box[1]), (box[2], box[3]), (box[0], box[3])]
    best = min(_point_box(*a, box), _point_box(*b, box))
    for index in range(4):
        best = min(best, _segment_segment(a, b, corners[index], corners[(index + 1) % 4]))
    return best


def _shape(item: dict) -> dict:
    if item["kind"] == "pad":
        return item["shape"]
    if item["kind"] == "line":
        return {"kind": "capsule", "a": (item["sx"], item["sy"]), "b": (item["ex"], item["ey"]),
                "r": item["width"] / 2}
    return {"kind": "circle", "c": (item["x"], item["y"]), "r": item["diameter"] / 2}


def _distance(first: dict, second: dict) -> float:
    a, b = _shape(first), _shape(second)
    if a["kind"] == "rect" and b["kind"] == "rect":
        gap_x = max(a["box"][0] - b["box"][2], b["box"][0] - a["box"][2], 0.0)
        gap_y = max(a["box"][1] - b["box"][3], b["box"][1] - a["box"][3], 0.0)
        return hypot(gap_x, gap_y)
    if a["kind"] == "rect" and b["kind"] == "capsule":
        return max(0.0, _segment_box(b["a"], b["b"], a["box"]) - b["r"])
    if a["kind"] == "capsule" and b["kind"] == "rect":
        return max(0.0, _segment_box(a["a"], a["b"], b["box"]) - a["r"])
    if a["kind"] == "rect" and b["kind"] == "circle":
        return max(0.0, _point_box(*b["c"], a["box"]) - b["r"])
    if a["kind"] == "circle" and b["kind"] == "rect":
        return max(0.0, _point_box(*a["c"], b["box"]) - a["r"])
    if a["kind"] == "capsule" and b["kind"] == "capsule":
        return max(0.0, _segment_segment(a["a"], a["b"], b["a"], b["b"]) - a["r"] - b["r"])
    if a["kind"] == "capsule" and b["kind"] == "circle":
        return max(0.0, _point_segment(*b["c"], *a["a"], *a["b"]) - a["r"] - b["r"])
    if a["kind"] == "circle" and b["kind"] == "capsule":
        return max(0.0, _point_segment(*a["c"], *b["a"], *b["b"]) - a["r"] - b["r"])
    return max(0.0, hypot(a["c"][0] - b["c"][0], a["c"][1] - b["c"][1]) - a["r"] - b["r"])


class _Union:
    def __init__(self) -> None:
        self.parent: dict[str, str] = {}

    def find(self, item: str) -> str:
        self.parent.setdefault(item, item)
        while self.parent[item] != item:
            self.parent[item] = self.parent[self.parent[item]]
            item = self.parent[item]
        return item

    def join(self, first: str, second: str) -> None:
        a, b = self.find(first), self.find(second)
        if a != b:
            self.parent[b] = a


def _copper_items(data: dict, copper_layers: Iterable[int]) -> list[dict]:
    layers = list(copper_layers)
    items: list[dict] = []
    for component in data.get("components", []):
        for pad in component["pads"]:
            pad_layers = layers if pad.get("layer") == THROUGH_HOLE_LAYER else [pad.get("layer")]
            items.append({
                "id": "pad:" + pad["id"], "kind": "pad", "net": pad.get("net") or "",
                "layers": [layer for layer in pad_layers if layer in layers],
                "shape": _pad_geometry(pad), "box": _boxes(pad), "ref": component["ref"], "pin": pad["pin"],
            })
    for line in data.get("lines", []):
        items.append({
            "id": "line:" + line["id"], "kind": "line", "net": line.get("net") or "",
            "layers": [line["layer"]], "sx": line["sx"] * MM_PER_MIL, "sy": line["sy"] * MM_PER_MIL,
            "ex": line["ex"] * MM_PER_MIL, "ey": line["ey"] * MM_PER_MIL,
            "width": line["width"] * MM_PER_MIL,
        })
    for via in data.get("vias", []):
        items.append({
            "id": "via:" + via["id"], "kind": "via", "net": via.get("net") or "",
            "layers": list(layers), "x": via["x"] * MM_PER_MIL, "y": via["y"] * MM_PER_MIL,
            "diameter": via["diameter"] * MM_PER_MIL, "hole": via["hole"] * MM_PER_MIL,
        })
    return [item for item in items if item["layers"]]


def connectivity(plan: DesignPlan, data: dict, copper_layers: Iterable[int]) -> dict:
    """Prove that every planned net is one physical copper island, and no two touch."""
    layers = list(copper_layers)
    items = _copper_items(data, layers)
    union = _Union()
    contacts = 0
    for index, first in enumerate(items):
        for second in items[index + 1:]:
            if not set(first["layers"]) & set(second["layers"]):
                continue
            if not first["net"] or not second["net"]:
                continue
            if first["net"] != second["net"]:
                continue
            if _distance(first, second) <= CONTACT_TOL:
                union.join(first["id"], second["id"])
                contacts += 1

    shorts = []
    for index, first in enumerate(items):
        for second in items[index + 1:]:
            if not set(first["layers"]) & set(second["layers"]):
                continue
            if first["net"] == second["net"] or not first["net"] or not second["net"]:
                continue
            if _distance(first, second) <= CONTACT_TOL:
                shorts.append({"net": first["net"], "other": second["net"],
                               "a": first["id"], "b": second["id"]})

    pads = [item for item in items if item["kind"] == "pad" and item["net"]]
    floating = []
    for item in items:
        if not item["net"] or item["kind"] == "pad":
            continue
        root = union.find(item["id"])
        if not any(union.find(pad["id"]) == root for pad in pads if pad["net"] == item["net"]):
            floating.append(item)
    nets: dict[str, dict] = {}
    for name, pins in plan.nets.items():
        members = [item for item in pads if item["net"] == name]
        groups: dict[str, list[dict]] = defaultdict(list)
        for item in members:
            groups[union.find(item["id"])].append(item)
        largest = max(groups.values(), key=len) if groups else []
        isolated = [{"ref": item["ref"], "pin": item["pin"], "id": item["id"]}
                    for group in groups.values() if group is not largest for item in group]
        missing = [{"ref": ref, "pin": pin} for ref, pin in pins
                   if not any(item["ref"] == ref and item["pin"] == str(pin) for item in members)]
        nets[name] = {
            "pads": len(members), "expected": len(pins), "islands": len(groups),
            "connected": len(groups) == 1 and not missing, "isolated": isolated, "missing": missing,
        }
    nets_with_copper = {item["net"] for item in items if item["net"] and item["kind"] != "pad"}
    unconnected = sorted(name for name, value in nets.items() if not value["connected"])
    return {
        "ok": not unconnected and not shorts and not floating,
        "layers": layers, "copper_items": len(items), "contacts": contacts,
        "nets": nets, "unconnected": unconnected, "shorts": shorts,
        "floating_copper": [{"id": item["id"], "net": item["net"]} for item in floating],
        "nets_with_copper": len(nets_with_copper),
        "single_island_nets": sum(1 for value in nets.values() if value["connected"]),
    }


def metrics(data: dict) -> dict:
    lines = data.get("lines", [])
    vias = data.get("vias", [])
    lengths: dict[str, float] = defaultdict(float)
    for line in lines:
        lengths[line["net"]] += hypot(line["ex"] - line["sx"], line["ey"] - line["sy"]) * MM_PER_MIL
    widths = Counter(round(line["width"] * MM_PER_MIL, 3) for line in lines)
    return {
        "trace_count": len(lines), "via_count": len(vias),
        "ratline_count": len(data.get("ratlines", [])),
        "trace_length_mm": round(sum(lengths.values()), 2),
        "widths_mm": dict(sorted(widths.items())),
        "width_min_mm": min(widths) if widths else None, "width_max_mm": max(widths) if widths else None,
        "layers_used": dict(Counter(line["layer"] for line in lines)),
        "vias_by_net": dict(Counter(via["net"] for via in vias)),
        "nets_with_traces": len(lengths),
        "net_length_mm": {name: round(value, 2) for name, value in sorted(lengths.items())},
        "unassigned_copper": sorted({line["id"] for line in lines if not line["net"]}
                                    | {via["id"] for via in vias if not via["net"]}),
    }


def drc_verdict(data: dict) -> dict:
    raw = data.get("drc") or {}
    violations = raw.get("violations", [])
    ratline_nets = {item.get("net") for item in data.get("ratlines", [])}
    pads = {pad["id"]: pad for component in data.get("components", []) for pad in component["pads"]}
    expected_open, unexplained = [], []
    for issue in violations:
        net = pads.get(issue.get("obj1"), {}).get("net") if issue.get("obj1") in pads else None
        if (issue.get("ruleName"), issue.get("errorType")) == ("Common", "No Connection") and net in ratline_nets:
            expected_open.append(issue)
        else:
            unexplained.append(issue)
    complete = (raw.get("state") in {"done", "passed", "failed", "success"}
                and raw.get("failedItems") == 0 and raw.get("totalCount") == len(violations))
    grouped = Counter(f"{issue.get('ruleName')}/{issue.get('errorType')}" for issue in unexplained)
    return {
        "ok": complete and not unexplained, "complete": complete, "state": raw.get("state"),
        "total": raw.get("totalCount"), "violations": len(violations),
        "unexplained": unexplained, "unexplained_counts": dict(grouped),
        "expected_unrouted": len(expected_open), "raw": raw,
    }


def evaluate(plan: DesignPlan, data: dict, copper_layers: Iterable[int], attempts: list[dict]) -> dict:
    routing = metrics(data)
    conn = connectivity(plan, data, copper_layers)
    drc = drc_verdict(data)
    reasons: list[str] = []
    if routing["ratline_count"]:
        reasons.append(f"剩余飞线 {routing['ratline_count']} 条")
    if conn["unconnected"]:
        reasons.append("物理连通失败：" + "、".join(conn["unconnected"]))
    if conn["shorts"]:
        reasons.append(f"铜箔短路 {len(conn['shorts'])} 处")
    if conn["floating_copper"]:
        reasons.append(f"游离铜 {len(conn['floating_copper'])} 段")
    if routing["unassigned_copper"]:
        reasons.append(f"无网络归属铜 {len(routing['unassigned_copper'])} 段")
    if not drc["ok"]:
        reasons.append("PCB DRC 未通过：" + "，".join(f"{k}×{v}" for k, v in drc["unexplained_counts"].items()))
    diagnosed = diagnose(data, routing, conn, attempts)
    return {
        "ok": not reasons, "reasons": reasons, "metrics": routing, "connectivity": conn,
        "drc": drc, "diagnosis": diagnosed, "attempts": attempts,
    }


def diagnose(data: dict, routing: dict, conn: dict, attempts: list[dict]) -> list[dict]:
    """Classify why a route did not close, instead of a bare failure code."""
    findings: list[dict] = []
    by_net = defaultdict(list)
    for ratline in data.get("ratlines", []):
        by_net[ratline.get("net")].append(ratline)
    for net, items in by_net.items():
        pins = sorted({str(item.get("startId")) for item in items} | {str(item.get("endId")) for item in items})
        findings.append({
            "net": net, "remaining_ratlines": len(items),
            "kind": "router incomplete: net still split into " + str(conn["nets"].get(net, {}).get("islands", "?")) + " islands",
            "endpoints": pins[:6],
        })
    for net in conn["unconnected"]:
        value = conn["nets"][net]
        if value["missing"]:
            findings.append({"net": net, "kind": "pad without copper", "pads": value["missing"]})
        if value["islands"] > 1 and net not in by_net:
            findings.append({"net": net, "kind": f"{value['islands']} copper islands", "pads": value["isolated"][:6]})
    for entry in attempts:
        if entry.get("remaining_ratlines"):
            findings.append({"net": "*", "kind": "attempt left ratlines", "attempt": entry.get("label"),
                             "remaining_ratlines": entry["remaining_ratlines"],
                             "drc_violations": entry.get("drc_violations")})
    if not findings:
        return []
    return findings
