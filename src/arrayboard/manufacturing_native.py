"""native_cli 制造导出适配器。

把 A 的 :class:`LcedaBackend` 接到 B 的制造模块：只调用真实客户端导出的
Gerber/BOM/PnP/Protel2/.enet 字节，不生成预期网表，也不在适配层计算或
伪造验收结论。
"""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .lceda import LcedaBackend, LcedaError
from .manufacturing import ExportPayload, ManufacturingError, ManufacturingPolicy


@dataclass
class NativeCliManufacturingProvider:
    """在已归档工程上执行 `mfg_export_all.js` 的受控 provider。"""

    backend: LcedaBackend
    name: str = "native_cli"
    page_source: str | None = None

    def export(self, project_dir: Path, policy: ManufacturingPolicy) -> list[ExportPayload]:
        manifests = sorted(Path(project_dir).glob("*.eprj3"))
        if len(manifests) != 1:
            raise ManufacturingError("制造导出要求工程目录恰好包含一个 .eprj3")
        base = policy.design_name.replace("-", "_").replace(".", "_")
        try:
            data = self.backend.manufacturing_export(
                manifests[0], page_source=self.page_source, file_base=base,
            )
        except LcedaError as exc:
            raise ManufacturingError(f"native_cli 制造导出失败：{exc}") from exc
        errors = [str(item) for item in data.get("errors") or [] if str(item).strip()]
        if errors:
            raise ManufacturingError("；".join(errors))

        payloads: list[ExportPayload] = []
        for key, kind in (("gerber", "gerber"), ("bom", "bom"), ("pnp", "pnp"),
                          ("netlist", "netlist"), ("enet", "enet")):
            item = data.get(key)
            if not isinstance(item, dict) or not item.get("b64"):
                # 仅 Protel2 允许回退到同一工程原理图导出的事实网表；
                # .enet 必须来自本次真实 PCB 文档。
                if key == "netlist":
                    fallback = Path(project_dir).parent / "netlist.net"
                    if fallback.is_file():
                        payloads.append(ExportPayload("netlist", "netlist.net", fallback.read_bytes()))
                        continue
                raise ManufacturingError(f"制造导出缺少 {key} 原始字节")
            try:
                raw = base64.b64decode(str(item["b64"]), validate=True)
            except (binascii.Error, ValueError, TypeError) as exc:
                raise ManufacturingError(f"{key} base64 解码失败：{exc}") from exc
            filename = str(item.get("name") or f"{base}_{kind}")
            if kind == "gerber" and not filename.lower().endswith(".zip"):
                filename += ".zip"
            payloads.append(ExportPayload(kind, Path(filename).name, raw))
        return payloads
