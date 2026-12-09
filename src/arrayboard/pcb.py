"""Layout planning and verification using the actual PCB primitives and footprint library."""

from __future__ import annotations

from collections import Counter, defaultdict
from itertools import combinations
import json
from math import hypot, isfinite
from pathlib import Path
from time import sleep

from .planner import DesignPlan

MM_PER_MIL = 0.0254
EDGE = 0.50
GAP = 0.25
TOL = 0.012
CAP_VDD_LIMIT_MM = 4.0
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


def _cap_placement(models, cap: str, vdd: tuple[float, float], gnd: tuple[float, float],
                   fits) -> tuple[float, float, int] | None:
    """Place the decoupling capacitor to minimise the real supply loop.

    V0.2.3 replaces the four-ray / six-distance probe with a deterministic
    0.2 mm grid search around the multiplexer. Every candidate keeps pad 1 on
    the supply side and pad 2 on the ground side, and is scored by the actual
    loop ``d(VDD, pad1) + d(pad2, GND)``. Pad 1 may not move farther than
    ``CAP_VDD_LIMIT_MM`` from VDD, so a shorter total loop can never be bought
    by abandoning the supply pin. Board edge, component gap and the Nano/USB
    keep-out remain hard limits inside ``fits``.
    """
    geometry = models[cap][1]
    step = 0.2
    x0 = min(vdd[0], gnd[0]) - 12.0
    x1 = max(vdd[0], gnd[0]) + 12.0
    y0 = min(vdd[1], gnd[1]) - 12.0
    y1 = max(vdd[1], gnd[1]) + 12.0
    best = None
    for angle in (0, 90, 180, 270):
        dx1, dy1 = _offset(geometry, "1", angle)
        dx2, dy2 = _offset(geometry, "2", angle)
        rows = int(round((x1 - x0) / step)) + 1
        cols = int(round((y1 - y0) / step)) + 1
        for i in range(rows):
            x = x0 + i * step
            for j in range(cols):
                y = y0 + j * step
                d1 = hypot(x + dx1 - vdd[0], y + dy1 - vdd[1])
                if d1 > CAP_VDD_LIMIT_MM:
                    continue
                d2 = hypot(x + dx2 - gnd[0], y + dy2 - gnd[1])
                score = d1 + d2
                key = (round(score, 6), round(d1, 6), round(x, 4), round(y, 4), angle)
                if best is not None and key >= best[0]:
                    continue
                if fits(_box(geometry, x, y, angle)):
                    best = (key, x, y, angle)
    return None if best is None else best[1:]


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
    module = (cx - NANO_ENVELOPE / 2, cy - NANO_WIDTH / 2, cx + NANO_ENVELOPE / 2, cy + NANO_WIDTH / 2)
    usb = (module[0] - 12., cy - 5., module[0] + 4., cy + 5.)

    def fits(box) -> bool:
        """Free copper-side space: inside the board, clear of parts and the Nano/USB keep-out."""
        if min(box[0], box[1], width - box[2], height - box[3]) < EDGE - TOL:
            return False
        if _gap(box, module) < GAP - TOL or _gap(box, usb) < GAP - TOL:
            return False
        return all(_gap(box, other) >= GAP - TOL for other in used)

    def place_near(ref: str, x: float, y: float) -> None:
        """Place at the nominal spot, or slide along Y until the keep-outs allow it."""
        for shift in (0.0, -2.0, -4.0, 2.0, -6.0, -8.0, 4.0, -10.0):
            if fits(_box(models[ref][1], x, y + shift, 0)):
                place(ref, x, y + shift)
                return
        raise ValueError(f"板框 {width:g}×{height:g} mm 无法为 {ref} 找到合法位置")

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
    frames = []
    for index, mux in enumerate(muxes, 1):
        mux_box = _box(models[mux][1], 0, 0, 0)
        mux_width = mux_box[2] - mux_box[0]
        if x + 3.9 + mux_width > right:
            x, y = EDGE, y + 9.2
        u_x, u_y = x + 3.9 - mux_box[0], y - mux_box[1]
        if u_x + mux_box[2] > right or u_y + mux_box[3] > ceiling - GAP + TOL:
            raise ValueError(f"板框过小：{width:g}×{height:g} mm，{mux} 功能区装不下")
        place(mux, u_x, u_y)
        frames.append((mux, index, u_x, u_y, x))
        x = u_x + mux_box[2] + 1.05

    # Decoupling parts go in after every multiplexer exists, so a capacitor can
    # never claim the footprint the next chip needs. The sample resistor claims
    # its row-scan spot first because it belongs to the analog input path.
    first_mux, _, first_x, first_y, _ = frames[0]
    place_near("R1", EDGE + 1.53, first_y - 2.5)

    # Pull-up resistors keep their established place beside each mux; the
    # decoupling capacitor search then works around them instead of the reverse.
    for mux, index, u_x, u_y, left in frames:
        _, vdd_dy = _offset(models[mux][1], mux_pins["supply"])
        if plan.spec.row_muxes > 1 or plan.spec.col_muxes > 1:
            inh_net = nets[(mux, mux_pins["inhibit"])]
            resistors = [item.ref for item in plan.components
                         if item.role == "inhibit_pullup" and nets[(item.ref, "2")] == inh_net]
            for ref in resistors:
                place_near(ref, left + 1.53, u_y + vdd_dy - 2.6)

    for mux, index, u_x, u_y, left in frames:
        cap = f"C{index}"
        vdd_dx, vdd_dy = _offset(models[mux][1], mux_pins["supply"])
        vdd = (u_x + vdd_dx, u_y + vdd_dy)
        mux_pads = {}
        for pad in models[mux][1]["pads"]:
            dx, dy = _offset(models[mux][1], pad["padNumber"])
            mux_pads[pad["padNumber"]] = (u_x + dx, u_y + dy)
        ground_pins = [pin for (ref, pin), net in nets.items() if ref == mux and net == "GND"]
        gnd = min((mux_pads[pin] for pin in ground_pins if pin in mux_pads),
                  key=lambda point: hypot(point[0] - vdd[0], point[1] - vdd[1]), default=vdd)
        near = _cap_placement(models, cap, vdd, gnd, fits)
        if near:
            place(cap, *near)
        else:
            place(cap, left + 1.53, u_y + vdd_dy)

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
    ground = {(c.ref, c.pin) for c in plan.connections if c.net == "GND"}
    muxes = [item.ref for item in plan.components if item.role.endswith("_mux")]
    for index, mux in enumerate(muxes, 1):
        cap = f"C{index}"
        if mux not in pads or cap not in pads:
            continue
        supply_pin = next(pin for pin in pads[cap] if (cap, pin) in power)
        distance = hypot(*(a - b for a, b in zip(pads[mux][supply], pads[cap][supply_pin], strict=True)))
        gnd_pins = [pin for pin in pads[cap] if (cap, pin) in ground]
        gnd_pin = gnd_pins[0] if gnd_pins else None
        gnd_distance = min((hypot(*(a - b for a, b in zip(pads[mux][pin], pads[cap][gnd_pin], strict=True)))
                            for pin in pads[mux] if (mux, pin) in ground), default=None)
        entry = {"mux": mux, "capacitor": cap, "supply_pin": supply_pin,
                 "supply_pad_distance_mm": round(distance, 3)}
        if gnd_distance is not None:
            entry.update(ground_pin=gnd_pin, ground_pad_distance_mm=round(gnd_distance, 3),
                         loop_mm=round(distance + gnd_distance, 3))
        decoupling.append(entry)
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



def persisted_routing(source: Path, traces: int, vias: int) -> bool:
    """Confirm the saved record stream really contains the routed copper."""
    if traces <= 0:
        return False
    found = {"LINE": 0, "VIA": 0}
    for line in source.read_text(encoding="utf-8-sig").splitlines():
        header, separator, body = line.partition("||")
        if not separator:
            continue
        try:
            record = json.loads(header)
        except json.JSONDecodeError:
            continue
        kind = record.get("type")
        if kind in found and '"netName"' in body:
            found[kind] += 1
    return found["LINE"] >= traces and found["VIA"] >= vias


EDITOR_REQUIRED_DEFAULTS = {
    ("PREFERENCE", "PREFERENCE"): {"preferenceConfig": "user"},
}


def repair_editor_records(source: Path) -> list[dict]:
    """Add required metadata the 4.1.126 writer omits from real project files.

    The official ``format-types`` schema marks ``PREFERENCE.preferenceConfig``
    and every ``PRIMITIVE`` record's ``display`` as required. The desktop
    writer leaves them out for four view records (DRC / PROHIBITEDREGION /
    BOARDSHAPE / PARTITION) and for the single PREFERENCE record, so a freshly
    saved project fails strict validation even though its geometry is valid.
    This function repairs the actual ``.epcb2`` records in place; it does not
    relax the checker, and it only adds fields whose schema type is known.
    """
    text = source.read_text(encoding="utf-8-sig")
    newline = "\r\n" if "\r\n" in text else "\n"
    bom = source.read_bytes().startswith(b"\xef\xbb\xbf")
    fixed = []
    output = []
    for line in text.splitlines(keepends=True):
        payload = line.rstrip("\r\n")
        header, separator, body = payload.partition("||")
        if not separator or not body.endswith("|"):
            output.append(line)
            continue
        try:
            record = json.loads(header)
            value = json.loads(body.removesuffix("|"))
        except json.JSONDecodeError:
            output.append(line)
            continue
        kind = record.get("type")
        changed = None
        if kind == "PREFERENCE":
            for field, default in EDITOR_REQUIRED_DEFAULTS[("PREFERENCE", "PREFERENCE")].items():
                if field not in value:
                    value[field] = default
                    changed = field
        elif kind == "PRIMITIVE":
            name = json.loads(record.get("id", "[]"))[1] if record.get("id", "").startswith("[") else ""
            if name in ("DRC", "PROHIBITEDREGION", "BOARDSHAPE", "PARTITION") and "display" not in value:
                value["display"] = True
                changed = "display"
        if changed is None:
            output.append(line)
            continue
        body_text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        output.append(
            json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "||" + body_text + "|" + newline
        )
        fixed.append({"type": kind, "id": record.get("id"), "field": changed})
    if fixed:
        text_out = "".join(output)
        for attempt in range(40):
            try:
                source.write_text(text_out, encoding="utf-8-sig" if bom else "utf-8", newline="")
                break
            except PermissionError:
                # The editor process can hold the handle for a few seconds after
                # the session-close call returns. Never give up silently.
                if attempt == 39:
                    raise
                sleep(0.5)
    return fixed
