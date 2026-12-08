"""Layout planning and verification using the actual PCB primitives and footprint library."""

from __future__ import annotations

from collections import Counter, defaultdict
from itertools import combinations
import json
from math import hypot, isfinite
from pathlib import Path

from .planner import DesignPlan

MM_PER_MIL = 0.0254
EDGE = 0.50
GAP = 0.25
TOL = 0.012
NANO_WIDTH = 18.0
NANO_ENVELOPE = 45.0
NANO_PITCH = 2.54
NANO_ROWS = 15.24
NANO_CENTER = (NANO_ENVELOPE / 2, 9.50)
NANO_SOURCE = "https://docs.arduino.cc/resources/datasheets/A000005-datasheet.pdf"
NANO_PINOUT = "https://docs.arduino.cc/resources/pinouts/A000005-full-pinout.pdf"


def archive_pcb(manifest: Path, schematic_id: str) -> dict:
    try:
        profile = json.loads(manifest.read_text(encoding="utf-8-sig"))["profile"]
        board_id = profile["schematics"][schematic_id]["board"]
        board = profile["boards"][board_id]
        matches = [item for item in profile["pcbs"].values() if item["board"] == board_id]
        if board["uuid"] != board_id or len(matches) != 1:
            raise ValueError("Board 必须唯一关联 PCB")
        pcb = matches[0]
        source = Path("pcb", pcb["title"] + ".epcb2")
        if source.parent != Path("pcb") or not (manifest.parent / source).is_file():
            raise ValueError("缺少 Board 关联的 PCB 源文件")
        return {
            "boardId": board_id, "boardName": board["title"], "pcbId": pcb["uuid"],
            "pcbName": pcb["title"], "pcbSource": source.as_posix(),
        }
    except (KeyError, TypeError) as exc:
        raise ValueError("工程清单缺少有效的 Board/PCB 归属") from exc


def synchronization(plan: DesignPlan, data: dict) -> dict:
    """Check every component, including NC pads, against the validated schematic."""
    expected = {item.ref: item for item in plan.components}
    expected_pins = {(conn.ref, conn.pin): conn.net for conn in plan.connections}
    components = data.get("components", [])
    errors = []
    refs = Counter(item["ref"] for item in components)
    for ref in sorted(set(refs) | set(expected)):
        if refs[ref] != int(ref in expected):
            errors.append(f"器件 {ref} 数量 {refs[ref]}，预期 {int(ref in expected)}")
    net_map = defaultdict(list)
    rows = []
    ids = set()
    for item in components:
        ref = item["ref"]
        comp = expected.get(ref)
        footprint = item.get("footprint") or {}
        if comp and (item.get("lcsc"), item.get("mpn"), footprint.get("name")) != (
            comp.lcsc, comp.mpn, comp.footprint
        ):
            errors.append(f"器件 {ref} 料号、型号或封装不一致")
        if not footprint.get("uuid"):
            errors.append(f"器件 {ref} 缺少实际封装 UUID")
        pads = item["pads"]
        pins = Counter(pad["pin"] for pad in pads)
        if comp and pins != Counter(str(n) for n in range(1, comp.pin_count + 1)):
            errors.append(f"焊盘 {ref} 编号或数量不匹配：{dict(pins)}")
        for pad in pads:
            pin, net = pad["pin"], pad["net"]
            planned = expected_pins.get((ref, pin), "")
            if pad["parent"] != item["id"] or pad["id"] in ids:
                errors.append(f"焊盘 {ref}.{pin} 父器件错误或 ID 重复")
            ids.add(pad["id"])
            rows.append({"ref": ref, "pin": pin, "pad": pin, "expected_net": planned, "actual_net": net})
            if net != planned:
                errors.append(f"焊盘 {ref}.{pin} 的网络为 {net!r}，预期 {planned!r}")
            if net:
                net_map[net].append((ref, pin))
    names = Counter(net["net"] for net in data.get("nets", []))
    if names != Counter(plan.nets.keys()):
        errors.append(f"PCB 网络列表不一致，缺少 {dict(Counter(plan.nets.keys()) - names)}，额外 {dict(names - Counter(plan.nets.keys()))}")
    for name in sorted(plan.nets.keys() | net_map.keys()):
        if Counter(net_map[name]) != Counter(plan.nets.get(name, [])):
            errors.append(f"网络 {name} 的端点与原理图不一致")
    return {
        "ok": not errors, "errors": errors, "device_count": len(components), "pad_count": len(rows),
        "assigned_pads": sum(bool(row["actual_net"]) for row in rows),
        "network_count": len(names), "networks": dict(net_map), "pad_map": rows,
        "parts": [{k: item[k] for k in ("ref", "id", "lcsc", "mpn", "footprint")} for item in components],
    }


def _turn(x: float, y: float, angle: int) -> tuple[float, float]:
    return {0: (x, y), 90: (-y, x), 180: (-x, -y), 270: (y, -x)}[angle % 360]


def _box(geometry: dict, x: float, y: float, angle: int) -> tuple[float, float, float, float]:
    bounds = geometry["fullBBox"]
    corners = [_turn(bounds[a] * MM_PER_MIL, bounds[b] * MM_PER_MIL, angle)
               for a in ("minX", "maxX") for b in ("minY", "maxY")]
    xs, ys = zip(*corners, strict=True)
    return min(xs) + x, min(ys) + y, max(xs) + x, max(ys) + y


def _offset(geometry: dict, pin: str, angle: int = 0) -> tuple[float, float]:
    pad = next(pad for pad in geometry["pads"] if pad["padNumber"] == pin)
    return _turn(pad["x"] * MM_PER_MIL, pad["y"] * MM_PER_MIL, angle)


def footprint_models(plan: DesignPlan, data: dict) -> dict[str, tuple[dict, dict]]:
    models = {}
    geometries = data.get("geometries", {})
    for item in data["components"]:
        ref = item["ref"]
        geometry = geometries.get(item["footprint"]["uuid"])
        box = (geometry or {}).get("fullBBox", {})
        if not geometry or not all(isinstance(box.get(key), (int, float)) and isfinite(box[key])
                                   for key in ("minX", "maxX", "minY", "maxY")):
            raise ValueError(f"封装 {ref} 缺少有效包围盒")
        if (box["minX"] >= box["maxX"] or box["minY"] >= box["maxY"]
            or Counter(pad["padNumber"] for pad in geometry.get("pads", [])) !=
                Counter(pad["pin"] for pad in item["pads"])):
            raise ValueError(f"封装 {ref} 的几何和实际 PCB 焊盘不一致")
        models[ref] = (item, geometry)
    if models.keys() != {item.ref for item in plan.components}:
        raise ValueError("布局所需封装不完整")
    return models


def initial_layout(plan: DesignPlan, data: dict) -> list[dict]:
    models = footprint_models(plan, data)
    width, height = plan.spec.board.width_mm, plan.spec.board.height_mm
    if width < NANO_ENVELOPE:
        raise ValueError(f"板框过小：{width:g} mm，Nano 横向模块至少需 {NANO_ENVELOPE:g} mm")
    positions = []
    used = []

    def place(ref: str, x: float, y: float, angle: int = 0) -> None:
        item, geometry = models[ref]
        positions.append({"ref": ref, "id": item["id"], "x": x / MM_PER_MIL,
                          "y": y / MM_PER_MIL, "rotation": angle})
        used.append(_box(geometry, x, y, angle))

    cx, cy = NANO_CENTER
    for index, ref in enumerate(("JH1", "JH2")):
        dx, dy = _offset(models[ref][1], "1")
        place(ref, cx - 7 * NANO_PITCH - dx, cy + (index - .5) * NANO_ROWS - dy)

    connectors = [item.ref for item in plan.components if item.role == "array_connector"]
    # Keep an outward-facing row at the upper edge and spill remaining
    # connectors onto the right-hand edge, outside the Nano envelope.
    left = EDGE
    vertical = []
    for ref in connectors:
        bounds = _box(models[ref][1], 0, 0, 0)
        part_width = bounds[2] - bounds[0]
        if left + part_width <= width - EDGE - (4.5 if len(connectors) > 2 else 0):
            place(ref, left - bounds[0], height - EDGE - bounds[3])
            left += part_width + .85
        else:
            vertical.append(ref)
    right = width - EDGE
    bottom = EDGE
    for ref in vertical:
        bounds = _box(models[ref][1], 0, 0, 90)
        place(ref, width - EDGE - bounds[2], bottom - bounds[1], 90)
        right = min(right, used[-1][0] - .85)
        bottom = used[-1][3] + .85
    if bottom - .85 > height - EDGE:
        raise ValueError(f"板框过小：{width:g}×{height:g} mm，右侧阵列接口无法保留边距")
    connector_top = used[2:len(used) - len(vertical)]
    ceiling = min((box[1] for box in connector_top), default=height - EDGE)
    x, y = EDGE, cy + NANO_WIDTH / 2 + GAP
    muxes = [item.ref for item in plan.components if item.role.endswith("_mux")]
    nets = {(c.ref, c.pin): c.net for c in plan.connections}
    mux_pins = plan.meta["mux_pins"]
    for index, mux in enumerate(muxes, 1):
        cap = f"C{index}"
        mux_box = _box(models[mux][1], 0, 0, 0)
        mux_width = mux_box[2] - mux_box[0]
        if x + 3.9 + mux_width > right:
            x, y = EDGE, y + 9.2
        u_x, u_y = x + 3.9 - mux_box[0], y - mux_box[1]
        if u_x + mux_box[2] > right or u_y + mux_box[3] > ceiling - GAP + TOL:
            raise ValueError(f"板框过小：{width:g}×{height:g} mm，{mux} 功能区装不下")
        place(mux, u_x, u_y)
        _, vdd_y = _offset(models[mux][1], mux_pins["supply"])
        place(cap, x + 1.53, u_y + vdd_y)
        if plan.spec.row_muxes > 1 or plan.spec.col_muxes > 1:
            # Identify each INH resistor by its real schematic network.
            inh_net = nets[(mux, mux_pins["inhibit"])]
            resistors = [item.ref for item in plan.components
                         if item.role == "inhibit_pullup" and nets[(item.ref, "2")] == inh_net]
            for ref in resistors:
                place(ref, x + 1.53, u_y + vdd_y - 2.6)
        x = u_x + mux_box[2] + 1.05

    # Sample resistor remains within the first row-scan zone by its input.
    first = next(pos for pos in positions if pos["ref"] == muxes[0])
    u_x, u_y = first["x"] * MM_PER_MIL, first["y"] * MM_PER_MIL
    place("R1", EDGE + 1.53, u_y - 2.5)
    issues, _, _ = layout_checks(plan, models, positions, readback=False)
    if issues:
        raise ValueError(f"板框 {width:g}×{height:g} mm 无法容纳初始布局：" + "；".join(issues))
    return positions


def _gap(a: tuple, b: tuple) -> float:
    return max(a[0] - b[2], b[0] - a[2], a[1] - b[3], b[1] - a[3])


def layout_checks(plan, models, positions, *, readback=True):
    b = plan.spec.board
    boxes, pads, issues = {}, {}, []
    for item in positions:
        ref = item["ref"]
        x, y = item["x"] * MM_PER_MIL, item["y"] * MM_PER_MIL
        angle = round(item["rotation"]) % 360
        if angle not in (0, 90, 180, 270) or abs(item["rotation"] - round(item["rotation"])) > .01:
            issues.append(f"{ref} 旋转角度异常")
            continue
        actual, geometry = models[ref]
        box = boxes[ref] = _box(geometry, x, y, angle)
        if min(box[0], box[1], b.width_mm - box[2], b.height_mm - box[3]) < EDGE - TOL:
            issues.append(f"{ref} 越界或板边余量不足 {EDGE:g} mm")
        pads[ref] = {}
        actual_pads = {pad["pin"]: pad for pad in actual["pads"]}
        for pad in geometry["pads"]:
            pin = pad["padNumber"]
            dx, dy = _turn(pad["x"] * MM_PER_MIL, pad["y"] * MM_PER_MIL, angle)
            observed = actual_pads[pin]
            px, py = observed["x"] * MM_PER_MIL, observed["y"] * MM_PER_MIL
            pads[ref][pin] = (px, py) if readback else (x + dx, y + dy)
            if readback and hypot(px - x - dx, py - y - dy) > TOL:
                issues.append(f"{ref}.{pin} 焊盘位置与实际封装变换不一致")
        if readback and actual.get("layer") != 1:
            issues.append(f"{ref} 未置于顶层")
    for a, c in combinations(boxes, 2):
        if _gap(boxes[a], boxes[c]) < GAP - TOL:
            issues.append(f"{a}/{c} 包围盒重叠或间隙小于 {GAP:g} mm")

    cx, cy = NANO_CENTER
    module = (cx - NANO_ENVELOPE / 2, cy - NANO_WIDTH / 2, cx + NANO_ENVELOPE / 2, cy + NANO_WIDTH / 2)
    usb = (module[0] - 12., cy - 5., module[0] + 4., cy + 5.)
    if min(module[0], module[1], b.width_mm - module[2], b.height_mm - module[3]) < -TOL:
        issues.append("Nano 模块超出板框")
    for ref, box in boxes.items():
        if ref not in ("JH1", "JH2") and (_gap(box, module) < GAP - TOL or _gap(box, usb) < GAP - TOL):
            issues.append(f"{ref} 侵入 Nano 本体或 USB 插拔区")

    pins_report = []
    nano_errors = []
    if {"JH1", "JH2"} <= pads.keys():
        for n in range(1, 16):
            a, c = pads["JH1"][str(n)], pads["JH2"][str(n)]
            expected_x = cx + (n - 8) * NANO_PITCH
            if max(abs(a[0] - expected_x), abs(c[0] - expected_x), abs((c[1] - a[1]) - NANO_ROWS),
                   abs((a[1] + c[1]) / 2 - cy)) > TOL:
                nano_errors.append(f"Nano 第 {n} 针两排坐标不符合中心距、针距或 USB 朝向")
            pins_report.append({"pin": n, "JH1_analog_mm": a, "JH2_digital_mm": c})
    else:
        nano_errors.append("缺少 Nano 插座")
    if readback:
        for ref in ("JH1", "JH2"):
            if ref not in models:
                continue
            item, geometry = models[ref]
            holes = {pad["padNumber"]: pad.get("holeDiameter") for pad in geometry["pads"]}
            for pad in item["pads"]:
                hole = pad.get("hole")
                if (pad["layer"] != 12 or not hole or hole[0] != "ROUND"
                    or holes[pad["pin"]] is None or abs(hole[1] - holes[pad["pin"]]) > .05):
                    nano_errors.append(f"{ref}.{pad['pin']} 通孔与插座封装不一致")
    nano = {"ok": not nano_errors, "errors": nano_errors, "pitch_mm": NANO_PITCH,
            "row_spacing_mm": NANO_ROWS, "pins": pins_report, "module_box_mm": module,
            "usb_clearance_mm": usb, "usb_direction": "-X; D13/D12 at pin 1",
            "mechanical_pcb_mm": [43.2, 18.0], "layout_envelope_mm": [NANO_ENVELOPE, NANO_WIDTH],
            "datasheet": NANO_SOURCE, "pinout": NANO_PINOUT, "signals": plan.host_pins}
    issues.extend(nano_errors)

    decoupling = []
    supply = plan.meta["mux_pins"]["supply"]
    power = {(c.ref, c.pin) for c in plan.connections if c.net == "+5V"}
    muxes = [item.ref for item in plan.components if item.role.endswith("_mux")]
    for index, mux in enumerate(muxes, 1):
        cap = f"C{index}"
        if mux not in pads or cap not in pads:
            continue
        supply_pin = next(pin for pin in pads[cap] if (cap, pin) in power)
        distance = hypot(*(a - b for a, b in zip(pads[mux][supply], pads[cap][supply_pin], strict=True)))
        decoupling.append({"mux": mux, "capacitor": cap, "supply_pad_distance_mm": round(distance, 3)})
        if distance > 6.0:
            issues.append(f"{cap} 到 {mux}.{supply} 的距离超过 6 mm")
    return issues, nano, {"bounds_mm": boxes, "edge_min_mm": EDGE, "gap_min_mm": GAP,
                           "decoupling": decoupling}


def board_checks(plan: DesignPlan, data: dict) -> dict:
    b = plan.spec.board
    outlines = data.get("outlines", [])
    path = outlines[0] if len(outlines) == 1 else []
    points = [tuple(path[:2]), *zip(path[3::2], path[4::2])] if path else []
    closed = len(path) == 11 and path[2] == "L" and len(points) == 5 and points[0] == points[-1]
    corners = {(0, 0), (0, b.height_mm), (b.width_mm, 0), (b.width_mm, b.height_mm)}
    mm_points = [(round(x * MM_PER_MIL, 3), round(y * MM_PER_MIL, 3)) for x, y in points] if closed else []
    actual = set(mm_points[:4])
    rectangular = closed and all(a[0] == c[0] or a[1] == c[1] for a, c in zip(points, points[1:]))
    sized = len(actual) == 4 and all(any(hypot(x - u, y - v) <= TOL for u, v in actual) for x, y in corners)
    layers = data.get("copper", [])
    layer_ids = {layer["id"] for layer in layers}
    expected = {1, 2} if b.layers == 2 else {1, 2, 15, 16}
    return {"ok": rectangular and sized and layer_ids == expected and len(layers) == b.layers,
            "expected_mm": [b.width_mm, b.height_mm], "closed": closed, "rectangle": rectangular,
            "outline_mil": outlines, "points_mm": mm_points, "copper_layers": layers}


def drc_checks(data: dict) -> dict:
    raw = data.get("drc") or {}
    violations = raw.get("violations", [])
    pads = {pad["id"]: pad["net"] for item in data.get("components", []) for pad in item["pads"]}
    expected_open = []
    unexpected = []
    ratlines = data.get("ratlines", [])
    ratline_nets = {rat["net"] for rat in ratlines}
    for issue in violations:
        net = pads.get(issue.get("obj1"))
        if (issue.get("ruleName"), issue.get("errorType")) == ("Common", "No Connection") and net in ratline_nets:
            expected_open.append(issue)
        else:
            unexpected.append(issue)
    complete = (raw.get("state") in {"done", "passed", "failed", "success"}
                and raw.get("failedItems") == 0 and raw.get("totalCount") == len(violations))
    return {"ok": complete and not unexpected, "raw": raw, "complete": complete,
            "expected_unrouted": len(expected_open), "unexplained": unexpected, "ratlines": ratlines}

def persisted_placement(source: Path, pcb_id: str, components: list[dict]) -> bool:
    """Confirm the saved PCB record stream contains the current top-side placements."""
    expected = {item["id"]: item for item in components}
    if not expected:
        return False
    actual = {}
    in_target = False
    for line in source.read_text(encoding="utf-8-sig").splitlines():
        header, separator, body = line.partition("||")
        if not separator:
            continue
        record = json.loads(header)
        if record["type"] == "DOCHEAD":
            identity = json.loads(body.removesuffix("|"))
            in_target = identity.get("docType") == "PCB" and identity.get("uuid") == pcb_id
        if in_target and record["type"] == "COMPONENT":
            actual[record["id"]] = json.loads(body.removesuffix("|"))
    return expected.keys() == actual.keys() and all(
        abs(item["x"] - actual[id_]["x"]) * MM_PER_MIL < TOL
        and abs(item["y"] - actual[id_]["y"]) * MM_PER_MIL < TOL
        and item["rotation"] % 360 == actual[id_]["angle"] % 360
        and item["layer"] == actual[id_]["layerId"]
        for id_, item in expected.items()
    )



def editor_format_findings(value: dict, pcb_id: str) -> list[dict]:
    """Isolate the 4.1.126-generated GUI metadata omissions from PCB data validation."""
    expected = {("PREFERENCE", "PREFERENCE", "preferenceConfig")}
    expected.update(("PRIMITIVE", json.dumps(["PRIMITIVE", name, 0], separators=(",", ":")), "display")
                    for name in ("DRC", "PROHIBITEDREGION", "BOARDSHAPE", "PARTITION"))
    errors = [issue for issue in value.get("problems", []) if issue.get("severity") == "error"]
    if value.get("summary", {}).get("error") != len(expected) or len(errors) != len(expected):
        return []
    if any((issue.get("docType"), issue.get("docUuid"), issue.get("code")) !=
           ("PCB", pcb_id, "SCHEMA_REQUIRED") for issue in errors):
        return []
    if {(issue.get("type"), issue.get("id"), issue.get("field")) for issue in errors} != expected:
        return []
    return errors
