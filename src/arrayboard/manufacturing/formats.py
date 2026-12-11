"""制造交付文件的实际解析器（Gerber ZIP / Excellon / BOM / PnP / 网表）。

只使用标准库：EDA 现场不一定能装额外的表格依赖。所有解析器都返回
"模型 + 结构性问题"而不抛异常（除非文件根本不是目标格式），便于验收层
一次性收集全部诊断，而不是遇到第一个问题就中断。
"""

from __future__ import annotations

import csv
import io
import json
import re
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Mapping, Sequence

MAX_ENTRY_BYTES = 32 * 1024 * 1024
MAX_ZIP_TOTAL_BYTES = 256 * 1024 * 1024
MAX_TABLE_ROWS = 20000
MAX_XLSX_SHEETS = 4

_TEXT_ENCODINGS = ("utf-8-sig", "gb18030", "latin-1")
_DRILL_SUFFIXES = {".drl", ".nc", ".ncd", ".xln", ".txt"}
_GERBER_SUFFIXES = {
    ".gtl", ".gbl", ".gto", ".gbo", ".gts", ".gbs", ".gtp", ".gbp",
    ".gko", ".gm1", ".gml", ".gdl", ".gdd", ".gbr", ".ger",
}
_COPPER = {".gtl": "top", ".gbl": "bottom"}
_SILK = {".gto": "top", ".gbo": "bottom"}
_MASK = {".gts": "top", ".gbs": "bottom"}
_PASTE = {".gtp": "top", ".gbp": "bottom"}


class FormatError(ValueError):
    """文件不是可解析的目标格式。"""


def decode_text(data: bytes) -> tuple[str, str]:
    """按 EDA 的常见编码探测：UTF-16 BOM → UTF-8 → GB18030 → Latin-1。"""
    if data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff"):
        return data.decode("utf-16"), "utf-16"
    for encoding in _TEXT_ENCODINGS:
        try:
            return data.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1", errors="replace"), "latin-1"


def normalize_header(value: str) -> str:
    text = value.replace("\ufeff", "").strip().lower()
    text = text.replace("_", " ").replace("-", " ")
    text = text.rstrip(":：").strip()
    return re.sub(r"\s+", " ", text)


def safe_member_name(name: str) -> tuple[str, str | None]:
    """返回 (规范化路径, 问题)。拒绝绝对路径、盘符和 .. 段。"""
    raw = name.replace("\\", "/").strip()
    if not raw:
        return raw, "空文件名"
    if raw.startswith("/"):
        return raw, "绝对路径"
    if re.match(r"^[A-Za-z]:", raw):
        return raw, "含 Windows 盘符"
    if "\x00" in raw:
        return raw, "含 NUL 字符"
    parts = [part for part in raw.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        return raw, "包含 .. 目录穿越"
    return "/".join(parts), None


def safe_basename(name: str) -> tuple[str, str | None]:
    normalized, problem = safe_member_name(name)
    if problem:
        return normalized, problem
    if "/" in normalized:
        return normalized, "只能提供文件名，不能带目录"
    if normalized in {"", ".", ".."}:
        return normalized, "非法文件名"
    return normalized, None


# --------------------------------------------------------------------- Gerber
@dataclass(frozen=True)
class ZipEntry:
    name: str
    bytes: int
    stored_crc: int
    computed_crc: int
    crc_ok: bool


@dataclass(frozen=True)
class GerberFileInfo:
    name: str
    bytes: int
    has_format: bool
    has_end: bool
    apertures: int
    file_function: str | None

    @property
    def ok(self) -> bool:
        return self.has_format and self.has_end and self.apertures > 0


@dataclass(frozen=True)
class GerberArchive:
    entries: tuple[ZipEntry, ...]
    layers: Mapping[str, bytes]
    drills: Mapping[str, bytes]
    problems: tuple[str, ...] = ()
    duplicate_names: tuple[str, ...] = ()
    unsafe_names: tuple[str, ...] = ()
    gerber_files: Mapping[str, GerberFileInfo] = field(default_factory=dict)

    @property
    def crc_ok(self) -> bool:
        return all(entry.crc_ok for entry in self.entries)

    def suffix_count(self, table: Mapping[str, str]) -> int:
        return sum(1 for name in self.layers if _suffix(name) in table)

    def describe(self) -> dict[str, object]:
        return {
            "entries": len(self.entries),
            "layers": sorted(self.layers),
            "drills": sorted(self.drills),
            "crc_ok": self.crc_ok,
            "duplicates": list(self.duplicate_names),
            "unsafe": list(self.unsafe_names),
        }


def _suffix(name: str) -> str:
    base = name.rsplit("/", 1)[-1]
    if "." not in base:
        return ""
    return "." + base.rsplit(".", 1)[-1].lower()


def read_gerber_archive(data: bytes) -> GerberArchive:
    """读取 Gerber ZIP：逐条校验 CRC、路径安全、层完整性与 Gerber 结构。"""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError) as exc:
        raise FormatError(f"不是有效的 ZIP：{exc}") from exc

    entries: list[ZipEntry] = []
    layers: dict[str, bytes] = {}
    drills: dict[str, bytes] = {}
    problems: list[str] = []
    duplicates: list[str] = []
    unsafe: list[str] = []
    total = 0
    seen: set[str] = set()

    with archive:
        infos = [info for info in archive.infolist() if not info.is_dir()]
        if not infos:
            problems.append("ZIP 为空")
        for info in infos:
            normalized, problem = safe_member_name(info.filename)
            folded = normalized.casefold()
            if problem:
                unsafe.append(info.filename)
                problems.append(f"{info.filename}：{problem}")
            if folded in seen:
                duplicates.append(info.filename)
                problems.append(f"重复条目：{info.filename}")
            seen.add(folded)
            if info.file_size > MAX_ENTRY_BYTES:
                problems.append(f"{info.filename} 超过单文件大小上限")
                continue
            total += info.file_size
            if total > MAX_ZIP_TOTAL_BYTES:
                problems.append("ZIP 解压总大小超过上限")
                break
            try:
                payload = archive.read(info)
            except (zipfile.BadZipFile, OSError, RuntimeError) as exc:
                problems.append(f"{info.filename} 读取失败：{exc}")
                continue
            crc = zipfile.crc32(payload) & 0xFFFFFFFF
            entries.append(ZipEntry(info.filename, len(payload), info.CRC & 0xFFFFFFFF, crc, crc == (info.CRC & 0xFFFFFFFF)))
            if crc != (info.CRC & 0xFFFFFFFF):
                problems.append(f"{info.filename} CRC 不匹配")
            suffix = _suffix(normalized)
            if suffix in _GERBER_SUFFIXES:
                layers[normalized] = payload
            elif suffix in _DRILL_SUFFIXES and (
                suffix == ".drl" or "drill" in normalized.lower() or suffix in {".nc", ".ncd", ".xln"}
            ):
                drills[normalized] = payload

    infos_by_name = {name: inspect_gerber(name, payload) for name, payload in layers.items()}
    for info in infos_by_name.values():
        if not info.ok:
            problems.append(f"{info.name} 不是完整 Gerber（FS/ADD/M02 缺失）")
    return GerberArchive(
        entries=tuple(entries), layers=layers, drills=drills, problems=tuple(problems),
        duplicate_names=tuple(duplicates), unsafe_names=tuple(unsafe), gerber_files=infos_by_name,
    )


def inspect_gerber(name: str, data: bytes) -> GerberFileInfo:
    text = data.decode("latin-1", errors="replace")
    tail = text[-4096:]
    function = None
    match = re.search(r"%?TF\.FileFunction,([^*%\r\n]+)", text)
    if match:
        function = match.group(1).strip()
    return GerberFileInfo(
        name=name,
        bytes=len(data),
        has_format="%FS" in text,
        has_end=bool(re.search(r"\bM02\*?\s*$", tail)),
        apertures=len(re.findall(r"%ADD\d+", text)),
        file_function=function,
    )


# --------------------------------------------------------------------- Drill
@dataclass(frozen=True)
class DrillFile:
    name: str
    units: str
    header_ok: bool
    program_end: bool
    tools: Mapping[int, float]
    holes: int
    holes_by_tool: Mapping[int, int]
    client: str | None
    problems: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return (
            self.header_ok and self.program_end and bool(self.tools)
            and self.holes > 0 and not self.problems
        )


_TOOL_RE = re.compile(r"^T(\d+)((?:[CFS][\d.]+)*)$")
_COORD_RE = re.compile(r"^(?:X(-?\d*\.?\d+))?(?:Y(-?\d*\.?\d+))?$")


def read_excellon(name: str, data: bytes) -> DrillFile:
    text, _ = decode_text(data)
    units = "unknown"
    header = False
    in_header = False
    ended = False
    tools: dict[int, float] = {}
    holes_by_tool: dict[int, int] = {}
    current: int | None = None
    client = None
    problems: list[str] = []
    holes = 0

    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith(";"):
            if "EasyEDA" in line or "Client" in line:
                client = line.lstrip("; ").strip()
            continue
        upper = line.upper()
        if upper == "M48":
            header = in_header = True
            continue
        if in_header and upper in {"%", "M95"}:
            in_header = False
            continue
        if upper.startswith("METRIC") or upper == "M71":
            units = "metric"
            continue
        if upper.startswith("INCH") or upper == "M72":
            units = "inch"
            continue
        if upper == "M30":
            ended = True
            continue
        if in_header:
            match = _TOOL_RE.match(upper)
            if match and "C" in match.group(2):
                diameter = re.search(r"C([\d.]+)", match.group(2))
                if diameter:
                    tool = int(match.group(1))
                    value = float(diameter.group(1))
                    tools[tool] = value
                    if value <= 0:
                        problems.append(f"刀具 T{tool} 直径非正：{value}")
            continue
        tool_only = re.fullmatch(r"T(\d+)", upper)
        if tool_only:
            current = int(tool_only.group(1))
            continue
        if upper.startswith(("G05", "G90", "G91", "G00", "G01", "M71", "M72", "FMAT")):
            continue
        match = _COORD_RE.match(upper)
        if match and (match.group(1) is not None or match.group(2) is not None):
            if current is None:
                problems.append("坐标出现在刀具选择之前")
                continue
            if current not in tools:
                problems.append(f"使用了未定义的刀具 T{current}")
                continue
            holes += 1
            holes_by_tool[current] = holes_by_tool.get(current, 0) + 1
            continue
        if upper.startswith(("M", "G")):
            continue
        problems.append(f"无法识别的钻孔记录：{line}")

    if not header:
        problems.append("缺少 M48 头")
    if not ended:
        problems.append("缺少 M30 结束标记")
    if units == "unknown":
        problems.append("缺少 METRIC/INCH 单位声明")
    if not tools:
        problems.append("没有刀具定义")
    if holes == 0:
        problems.append("没有钻孔坐标")
    return DrillFile(
        name=name, units=units, header_ok=header, program_end=ended, tools=tools,
        holes=holes, holes_by_tool=holes_by_tool, client=client, problems=tuple(problems),
    )


# ----------------------------------------------------------------------- BOM
_BOM_ALIASES: dict[str, tuple[str, ...]] = {
    "designator": ("designator", "ref", "reference", "reference designator", "位号", "器件位号"),
    "quantity": ("quantity", "qty", "数量"),
    "footprint": ("footprint", "package", "封装"),
    "supplier_part": (
        "supplier part", "supplier part number", "lcsc part", "lcsc", "lcsc part number",
        "商品编号", "供应商编号", "立创编号", "立创料号",
    ),
    "manufacturer_part": (
        "manufacturer part", "manufacturer part number", "mpn", "制造商料号", "厂家料号", "制造商型号",
    ),
    "value": ("value", "comment", "值", "规格", "参数"),
    "manufacturer": ("manufacturer", "制造商", "厂家"),
    "supplier": ("supplier", "供应商"),
}


@dataclass(frozen=True)
class BomRow:
    refs: tuple[str, ...]
    quantity: int
    fields: Mapping[str, str]
    raw: Mapping[str, str]


@dataclass(frozen=True)
class BomTable:
    rows: tuple[BomRow, ...]
    columns: tuple[str, ...]
    header_row: int
    sheet: str | None
    project_title: str | None
    totals_quantity: int | None
    problems: tuple[str, ...] = ()

    @property
    def refs(self) -> list[str]:
        return [ref for row in self.rows for ref in row.refs]


def _alias_map(aliases: Mapping[str, Sequence[str]]) -> dict[str, str]:
    return {alias: field for field, names in aliases.items() for alias in names}


_BOM_FIELDS = _alias_map(_BOM_ALIASES)


def _find_header(rows: Sequence[Sequence[str]], required: set[str], aliases: Mapping[str, str],
                 *, limit: int = 20) -> tuple[int, dict[int, str], dict[str, int]] | None:
    for index, row in enumerate(rows[:limit]):
        mapping: dict[int, str] = {}
        for column, value in enumerate(row):
            field = aliases.get(normalize_header(value))
            if field and field not in mapping.values():
                mapping[column] = field
        if required.issubset(set(mapping.values())):
            by_name = {field: column for column, field in mapping.items()}
            return index, mapping, by_name
    return None


def _split_refs(value: str) -> tuple[str, ...]:
    parts = [item.strip() for item in re.split(r"[,;/\s]+", value) if item.strip()]
    return tuple(dict.fromkeys(parts))


def _parse_int(value: str) -> int | None:
    text = (value or "").strip().replace(",", "")
    if not text:
        return None
    try:
        number = float(text)
    except ValueError:
        return None
    if not number.is_integer() or number < 0:
        return None
    return int(number)


def read_bom(data: bytes, filename: str = "bom.csv") -> BomTable:
    """解析 BOM（CSV/TSV 或 XLSX）。表头可能不在第一行。"""
    if data[:2] == b"PK" or filename.lower().endswith(".xlsx"):
        sheets = read_xlsx(data)
        candidates = [(name, rows) for name, rows in sheets]
    else:
        text, _ = decode_text(data)
        candidates = [(None, read_delimited(text))]
    problems: list[str] = []
    for sheet, rows in candidates[:MAX_XLSX_SHEETS]:
        found = _find_header(rows, {"designator", "quantity"}, _BOM_FIELDS)
        if not found:
            continue
        header_index, mapping, by_name = found
        columns = tuple(str(value) for value in rows[header_index])
        parsed: list[BomRow] = []
        totals = None
        for row in rows[header_index + 1:]:
            if len(parsed) > MAX_TABLE_ROWS:
                problems.append("BOM 行数超过上限")
                break
            padded = list(row) + [""] * (len(columns) - len(row))
            raw = {columns[index]: padded[index] for index in range(len(columns)) if columns[index]}
            fields = {field: padded[column].strip() for column, field in mapping.items()}
            refs = _split_refs(fields.get("designator", ""))
            quantity = _parse_int(fields.get("quantity", ""))
            if not refs and quantity is None:
                continue
            if not refs:
                label = " ".join(value for value in padded if value).strip()
                if label and not re.search(r"total|合计|小计", label, re.I):
                    problems.append(f"BOM 行缺少位号：{label[:80]}")
                continue
            if quantity is None:
                problems.append(f"BOM 位号 {','.join(refs)} 的数量无效：{fields.get('quantity')!r}")
                quantity = len(refs)
            parsed.append(BomRow(refs=refs, quantity=quantity, fields=fields, raw=raw))
            if fields.get("quantity") and re.search(r"total|合计", fields.get("designator", ""), re.I):
                totals = quantity
        title = _project_title(rows[:header_index], rows[header_index + 1:])
        if not parsed:
            problems.append("BOM 表头之后没有有效器件行")
        if not title:
            problems.append("BOM 未记录 Project Title")
        return BomTable(
            rows=tuple(parsed), columns=columns, header_row=header_index, sheet=sheet,
            project_title=title, totals_quantity=totals, problems=tuple(problems),
        )
    raise FormatError("BOM 中找不到同时包含 Designator 与 Quantity 的表头")


def _project_title(preamble: Sequence[Sequence[str]], rows: Sequence[Sequence[str]]) -> str | None:
    for row in list(preamble) + list(rows[:5]):
        for index, value in enumerate(row):
            if normalize_header(str(value)) in {"project title", "项目名称", "工程名称"}:
                for candidate in row[index + 1:]:
                    if str(candidate).strip():
                        return str(candidate).strip()
    return None


def read_delimited(text: str, delimiter: str | None = None) -> list[list[str]]:
    if delimiter is None:
        sample = next((line for line in text.splitlines() if line.strip()), "")
        counts = {candidate: sample.count(candidate) for candidate in ("\t", ",", ";")}
        delimiter = max(counts, key=counts.get) if any(counts.values()) else ","
    reader = csv.reader(io.StringIO(text), delimiter=delimiter, quotechar='"', skipinitialspace=True)
    return [list(row) for row in reader]


# ----------------------------------------------------------------------- XLSX
_NS = {
    "m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
}
_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"


def _column_index(reference: str) -> int:
    match = re.match(r"^([A-Z]+)", reference.upper())
    if not match:
        return 0
    value = 0
    for char in match.group(1):
        value = value * 26 + ord(char) - 64
    return value - 1


def read_xlsx(data: bytes) -> list[tuple[str, list[list[str]]]]:
    """最小 XLSX 读取器：共享字符串 + 内联字符串，忽略样式。"""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError) as exc:
        raise FormatError(f"不是有效的 XLSX：{exc}") from exc
    with archive:
        names = set(archive.namelist())
        if "xl/workbook.xml" not in names:
            raise FormatError("XLSX 缺少 workbook.xml")
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
            for item in root.findall("m:si", _NS):
                shared.append("".join(node.text or "" for node in item.iter() if node.tag.endswith("}t")))
        workbook = ET.fromstring(archive.read("xl/workbook.xml"))
        rels: dict[str, str] = {}
        if "xl/_rels/workbook.xml.rels" in names:
            rel_root = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
            for rel in rel_root.findall(f"{{{_REL_NS}}}Relationship"):
                rels[rel.get("Id", "")] = rel.get("Target", "")
        sheets: list[tuple[str, str]] = []
        for sheet in workbook.findall("m:sheets/m:sheet", _NS):
            target = rels.get(sheet.get(f"{{{_NS['r']}}}id", ""), "")
            if not target:
                continue
            if target.startswith("/"):
                target = target.lstrip("/")
            elif not target.startswith("xl/"):
                target = "xl/" + target
            if target in names:
                sheets.append((sheet.get("name", target), target))
        if not sheets:
            raise FormatError("XLSX 中没有可读工作表")
        result: list[tuple[str, list[list[str]]]] = []
        for name, target in sheets[:MAX_XLSX_SHEETS]:
            result.append((name, _read_sheet(archive.read(target), shared)))
        return result


def _read_sheet(data: bytes, shared: Sequence[str]) -> list[list[str]]:
    root = ET.fromstring(data)
    rows: list[list[str]] = []
    for row in root.iter(f"{{{_NS['m']}}}row"):
        values: dict[int, str] = {}
        implicit = 0
        for cell in row.findall("m:c", _NS):
            reference = cell.get("r")
            column = _column_index(reference) if reference else implicit
            implicit = column + 1
            kind = cell.get("t")
            text = ""
            if kind == "inlineStr":
                node = cell.find("m:is", _NS)
                if node is not None:
                    text = "".join(item.text or "" for item in node.iter() if item.tag.endswith("}t"))
            else:
                value = cell.find("m:v", _NS)
                if value is not None and value.text is not None:
                    text = value.text
                    if kind == "s":
                        try:
                            text = shared[int(text)]
                        except (ValueError, IndexError):
                            text = ""
            values[column] = text
        if values:
            width = max(values) + 1
            rows.append([values.get(index, "") for index in range(width)])
        if len(rows) > MAX_TABLE_ROWS:
            break
    return rows


# ------------------------------------------------------------------------ PnP
_PNP_ALIASES: dict[str, tuple[str, ...]] = {
    "designator": ("designator", "ref", "reference", "位号"),
    "mid_x": ("mid x", "center x", "centre x", "posx", "x", "midx"),
    "mid_y": ("mid y", "center y", "centre y", "posy", "y", "midy"),
    "ref_x": ("ref x", "reference x"),
    "ref_y": ("ref y", "reference y"),
    "layer": ("layer", "side", "tb", "面", "层"),
    "rotation": ("rotation", "rot", "angle", "旋转"),
    "footprint": ("footprint", "package", "封装"),
    "value": ("value", "comment", "值"),
    "smd": ("smd", "smd/nsmd"),
}
_PNP_FIELDS = _alias_map(_PNP_ALIASES)


@dataclass(frozen=True)
class PnpRow:
    designator: str
    x: float
    y: float
    layer: str
    rotation: float
    fields: Mapping[str, str]


@dataclass(frozen=True)
class PnpTable:
    rows: tuple[PnpRow, ...]
    columns: tuple[str, ...]
    header_row: int
    units: str
    problems: tuple[str, ...] = ()

    @property
    def refs(self) -> list[str]:
        return [row.designator for row in self.rows]


_NUMBER_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)")


def _parse_number(value: str) -> tuple[float | None, str | None]:
    text = (value or "").strip().replace("°", "")
    match = _NUMBER_RE.match(text)
    if not match:
        return None, None
    number = float(match.group(0))
    rest = text[match.end():].strip().lower()
    units = None
    if rest.startswith("mm"):
        units = "mm"
    elif rest.startswith("mil"):
        units = "mil"
    elif rest.startswith("in") or rest.startswith('"'):
        units = "inch"
    return number, units


def _normalize_layer(value: str) -> str | None:
    text = normalize_header(value)
    if text in {"t", "top", "toplayer", "top layer", "front", "上", "顶层"}:
        return "T"
    if text in {"b", "bottom", "bottomlayer", "bottom layer", "back", "下", "底层"}:
        return "B"
    return None


def read_pnp(data: bytes, filename: str = "pnp.csv") -> PnpTable:
    """解析坐标文件。EDA 的 csv 常为 UTF-16LE + TAB，也接受逗号。"""
    if data[:2] == b"PK" or filename.lower().endswith(".xlsx"):
        sheets = read_xlsx(data)
        candidates = [(name, rows) for name, rows in sheets]
    else:
        text, _ = decode_text(data)
        candidates = [(None, read_delimited(text))]
    problems: list[str] = []
    for _sheet, rows in candidates:
        found = _find_header(rows, {"designator", "layer", "rotation"}, _PNP_FIELDS)
        if not found:
            continue
        header_index, mapping, _by_name = found
        fields_present = set(mapping.values())
        if not ({"mid_x", "ref_x"} & fields_present and {"mid_y", "ref_y"} & fields_present):
            continue
        columns = tuple(str(value) for value in rows[header_index])
        parsed: list[PnpRow] = []
        units = "mm"
        for row in rows[header_index + 1:]:
            padded = list(row) + [""] * (len(columns) - len(row))
            fields = {field: padded[column].strip() for column, field in mapping.items()}
            designator = fields.get("designator", "")
            if not designator:
                continue
            x_raw = fields.get("mid_x") or fields.get("ref_x") or ""
            y_raw = fields.get("mid_y") or fields.get("ref_y") or ""
            x, x_unit = _parse_number(x_raw)
            y, y_unit = _parse_number(y_raw)
            rotation, _ = _parse_number(fields.get("rotation", ""))
            layer = _normalize_layer(fields.get("layer", ""))
            if x is None or y is None:
                problems.append(f"PnP 位号 {designator} 坐标无效：{x_raw!r},{y_raw!r}")
                continue
            if rotation is None:
                problems.append(f"PnP 位号 {designator} 旋转角无效：{fields.get('rotation')!r}")
                rotation = -1.0
            if layer is None:
                problems.append(f"PnP 位号 {designator} 层属性无效：{fields.get('layer')!r}")
                layer = "?"
            if x_unit:
                units = x_unit
            parsed.append(PnpRow(
                designator=designator, x=x, y=y, layer=layer, rotation=rotation, fields=fields,
            ))
        if not parsed:
            problems.append("PnP 表头之后没有有效器件行")
        return PnpTable(
            rows=tuple(parsed), columns=columns, header_row=header_index,
            units=units, problems=tuple(problems),
        )
    raise FormatError("PnP 中找不到同时包含 Designator/Layer/Rotation 的表头")


# -------------------------------------------------------------------- netlist
@dataclass(frozen=True)
class NetlistModel:
    format: str
    refs: frozenset[str]
    pin_net: Mapping[tuple[str, str], str]
    version: str | None = None
    problems: tuple[str, ...] = ()

    @property
    def pins(self) -> int:
        return len(self.pin_net)

    @property
    def nets(self) -> dict[str, set[tuple[str, str]]]:
        grouped: dict[str, set[tuple[str, str]]] = {}
        for pin, net in self.pin_net.items():
            grouped.setdefault(net, set()).add(pin)
        return grouped


_PROTEL_TOKEN = re.compile(r"^([A-Za-z][A-Za-z0-9_]*)-(\d+)\s*$")


def read_protel2(data: bytes) -> NetlistModel:
    text, _ = decode_text(data)
    refs: set[str] = set()
    pin_net: dict[tuple[str, str], str] = {}
    problems: list[str] = []
    in_part = in_net = False
    net: str | None = None
    part_lines: list[str] = []
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip().lstrip("\ufeff")
        if not line or line.upper() == "PROTEL NETLIST 2.0":
            continue
        if in_part:
            if line == "]":
                in_part = False
                if len(part_lines) >= 2:
                    ref = part_lines[part_lines.index("DESIGNATOR") + 1] if "DESIGNATOR" in part_lines[:-1] else ""
                    if ref:
                        refs.add(ref.strip())
                part_lines = []
            else:
                part_lines.append(line)
            continue
        if line == "[":
            in_part = True
            continue
        if line.startswith("("):
            if in_net:
                problems.append(f"第 {number} 行网络块未闭合")
            in_net, net = True, line[1:].strip() or None
            continue
        if line == ")":
            if not in_net:
                problems.append(f"第 {number} 行多余的右括号")
            in_net, net = False, None
            continue
        if in_net and net is None:
            net = line
            continue
        if in_net and net:
            match = _PROTEL_TOKEN.match(line)
            if not match:
                problems.append(f"第 {number} 行非法引脚：{line}")
                continue
            pin = (match.group(1), match.group(2))
            if pin in pin_net and pin_net[pin] != net:
                problems.append(f"引脚 {pin[0]}-{pin[1]} 同时位于 {pin_net[pin]} 与 {net}")
                continue
            pin_net[pin] = net
            refs.add(pin[0])
        elif not in_net:
            problems.append(f"第 {number} 行无法识别：{line}")
    if in_part or in_net:
        problems.append("网表存在未闭合的记录块")
    if not pin_net:
        problems.append("没有解析到任何连接")
    return NetlistModel(format="protel2", refs=frozenset(refs), pin_net=pin_net, problems=tuple(problems))


def read_enet(data: bytes) -> NetlistModel:
    try:
        payload = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FormatError(f".enet 不是有效 JSON：{exc}") from exc
    if not isinstance(payload, dict):
        raise FormatError(".enet 顶层必须是对象")
    components = payload.get("components")
    if not isinstance(components, dict):
        raise FormatError(".enet 缺少 components 对象")
    version = payload.get("version")
    problems: list[str] = []
    if not isinstance(version, str) or not version.startswith("2."):
        problems.append(f"未验证的 .enet 版本：{version!r}")
    refs: set[str] = set()
    pin_net: dict[tuple[str, str], str] = {}
    for uid, component in components.items():
        props = (component or {}).get("props") or {}
        ref = str(props.get("Designator") or "").strip()
        if not ref:
            problems.append(f"器件 {uid} 缺少 Designator")
            continue
        if ref in refs:
            problems.append(f"重复位号 {ref}")
            continue
        refs.add(ref)
        pins = (component or {}).get("pinInfoMap") or {}
        for number, pin in pins.items():
            net = str((pin or {}).get("net") or "").strip()
            if not net:
                continue
            pin_net[(ref, str(number))] = net
    if not refs:
        problems.append(".enet 没有器件")
    if not pin_net:
        problems.append(".enet 没有已连接引脚")
    return NetlistModel(
        format="enet", refs=frozenset(refs), pin_net=pin_net,
        version=str(version) if version else None, problems=tuple(problems),
    )


def compare_netlists(left: NetlistModel, right: NetlistModel, limit: int = 12) -> list[str]:
    """逐引脚比对两份网表；返回人类可读差异（最多 limit 条）。"""
    problems: list[str] = []
    refs_left, refs_right = set(left.refs), set(right.refs)
    if refs_left != refs_right:
        missing = sorted(refs_left - refs_right)
        extra = sorted(refs_right - refs_left)
        if missing:
            problems.append(f"{right.format} 缺少器件：{', '.join(missing[:limit])}")
        if extra:
            problems.append(f"{right.format} 多出器件：{', '.join(extra[:limit])}")
    left_pins, right_pins = set(left.pin_net), set(right.pin_net)
    only_left = sorted(left_pins - right_pins)
    only_right = sorted(right_pins - left_pins)
    if only_left:
        problems.append(
            "仅一份网表有连接："
            + ", ".join(f"{ref}-{pin}" for ref, pin in only_left[:limit])
        )
    if only_right:
        problems.append(
            "仅另一份网表有连接："
            + ", ".join(f"{ref}-{pin}" for ref, pin in only_right[:limit])
        )
    mismatched = sorted(
        pin for pin in left_pins & right_pins
        if left.pin_net[pin] != right.pin_net[pin]
    )
    if mismatched:
        sample = ", ".join(
            f"{ref}-{pin}({left.pin_net[(ref, pin)]}≠{right.pin_net[(ref, pin)]})"
            for ref, pin in mismatched[:limit]
        )
        problems.append(f"同一引脚网络名不一致：{sample}")
    if left.pins != right.pins:
        problems.append(f"引脚数不一致：{left.pins} ≠ {right.pins}")
    return problems
