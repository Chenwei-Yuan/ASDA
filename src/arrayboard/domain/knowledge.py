"""加载并校验阵列电路领域知识。

知识库只负责“事实分层”和拓扑参数，不做选择；选择由 decision.py 完成。
"""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import yaml


DEFAULT_KNOWLEDGE_PATH = (
    Path(__file__).resolve().parents[3] / "config" / "domain" / "array_knowledge.yaml"
)
KNOWLEDGE_PATH_ENV = "ASDA_DOMAIN_KNOWLEDGE"

EVIDENCE_RANK = {
    "design_assumption": 0,
    "design_docs": 1,
    "design_reviewed": 1,
    "hardware_partial": 2,
    "eda_validated": 3,
}

ALLOWED_KNOWLEDGE_CATEGORIES = {
    "hardware_validated",
    "eda_validated",
    "candidate",
    "design_assumption",
}


class DomainError(ValueError):
    """领域知识或需求不合法。"""


@dataclass(frozen=True)
class Source:
    id: str
    title: str
    path: str
    evidence_level: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class KnowledgeEntry:
    id: str
    category: str
    statement: str
    evidence: str
    sources: tuple[str, ...]
    limits: str

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["sources"] = list(self.sources)
        return data


@dataclass(frozen=True)
class Topology:
    id: str
    display: str
    status: str
    evidence_level: str
    evidence_note: str
    family: str
    model: str
    model_implemented: bool
    supported_hosts: tuple[str, ...]
    parameter_notes: tuple[str, ...]
    channels_per_mux: int
    max_rows: int
    max_cols: int
    supply_v: float
    logic_v: float
    adc_bits_min: int
    address_gpio_per_axis: int
    enable_gpio_per_extra_bank: int
    adc_gpio: int
    cost_low_cny: float
    cost_high_cny: float
    excitation_v: float
    r_on_ohm: float
    default_settle_us: float
    adc_conversion_us: float
    overhead_us: float
    source_refs: tuple[str, ...]
    limitations: tuple[str, ...]

    @property
    def evidence_rank(self) -> int:
        return EVIDENCE_RANK.get(self.evidence_level, 0)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["source_refs"] = list(self.source_refs)
        data["limitations"] = list(self.limitations)
        data["supported_hosts"] = list(self.supported_hosts)
        data["parameter_notes"] = list(self.parameter_notes)
        data["evidence_rank"] = self.evidence_rank
        return data


class KnowledgeBase:
    def __init__(
        self,
        sources: dict[str, Source],
        entries: list[KnowledgeEntry],
        topologies: dict[str, Topology],
        version: int = 1,
        updated: str = "",
    ):
        self.sources = sources
        self.entries = entries
        self.topologies = topologies
        self.version = version
        self.updated = updated
        self._entries_by_id = {e.id: e for e in entries}

    @classmethod
    def load(cls, path: str | Path | None = None) -> "KnowledgeBase":
        path = Path(path) if path else Path(os.environ.get(KNOWLEDGE_PATH_ENV) or DEFAULT_KNOWLEDGE_PATH)
        if not path.is_file():
            raise DomainError(f"领域知识库不存在：{path}")
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeError, yaml.YAMLError) as exc:
            raise DomainError(f"领域知识库解析失败：{exc}") from exc
        if not isinstance(raw, dict):
            raise DomainError("领域知识库顶层必须是映射")

        raw_sources = raw.get("sources")
        if not isinstance(raw_sources, dict) or not raw_sources:
            raise DomainError("领域知识库缺少 sources")
        sources: dict[str, Source] = {}
        for source_id, item in raw_sources.items():
            if not isinstance(item, dict):
                raise DomainError(f"source {source_id} 必须是映射")
            sources[str(source_id)] = Source(
                id=str(source_id),
                title=str(item.get("title", "")),
                path=str(item.get("path", "")),
                evidence_level=str(item.get("evidence_level", "design_docs")),
            )

        raw_entries = raw.get("knowledge")
        if not isinstance(raw_entries, list) or not raw_entries:
            raise DomainError("领域知识库缺少 knowledge 列表")
        entries: list[KnowledgeEntry] = []
        seen_entries: set[str] = set()
        for item in raw_entries:
            if not isinstance(item, dict):
                raise DomainError("knowledge 条目必须是映射")
            entry_id = str(item.get("id", "")).strip()
            if not entry_id or entry_id in seen_entries:
                raise DomainError(f"knowledge id 为空或重复：{entry_id!r}")
            category = str(item.get("category", "")).strip()
            if category not in ALLOWED_KNOWLEDGE_CATEGORIES:
                raise DomainError(f"knowledge {entry_id} 的 category 不合法：{category!r}")
            refs = item.get("sources") or []
            if not isinstance(refs, list):
                raise DomainError(f"knowledge {entry_id} 的 sources 必须是列表")
            missing = [str(ref) for ref in refs if str(ref) not in sources]
            if missing:
                raise DomainError(f"knowledge {entry_id} 引用了不存在的 source：{missing}")
            entries.append(KnowledgeEntry(
                id=entry_id,
                category=category,
                statement=str(item.get("statement", "")).strip(),
                evidence=str(item.get("evidence", "")).strip(),
                sources=tuple(str(ref) for ref in refs),
                limits=str(item.get("limits", "")).strip(),
            ))
            seen_entries.add(entry_id)

        raw_topologies = raw.get("topologies")
        if not isinstance(raw_topologies, dict) or not raw_topologies:
            raise DomainError("领域知识库缺少 topologies")
        topologies: dict[str, Topology] = {}
        for topology_id, item in raw_topologies.items():
            if not isinstance(item, dict):
                raise DomainError(f"topology {topology_id} 必须是映射")
            status = str(item.get("status", ""))
            if status not in {"supported", "candidate_only"}:
                raise DomainError(f"topology {topology_id} 的 status 不合法：{status!r}")
            refs = item.get("source_refs") or []
            if not isinstance(refs, list):
                raise DomainError(f"topology {topology_id} 的 source_refs 必须是列表")
            missing = [str(ref) for ref in refs if str(ref) not in sources]
            if missing:
                raise DomainError(f"topology {topology_id} 引用了不存在的 source：{missing}")
            topologies[str(topology_id)] = Topology(
                id=str(topology_id),
                display=str(item.get("display", topology_id)),
                status=status,
                evidence_level=str(item.get("evidence_level", "design_docs")),
                evidence_note=str(item.get("evidence_note", "")),
                family=str(item.get("family", "")),
                model=str(item.get("model", "divider_cd4051" if status == "supported" else "not_implemented")),
                model_implemented=bool(item.get(
                    "model_implemented", status == "supported"
                )),
                supported_hosts=tuple(str(x) for x in (item.get("supported_hosts") or (["nano"] if status == "supported" else []))),
                parameter_notes=tuple(str(x) for x in (item.get("parameter_notes") or [])),
                channels_per_mux=int(item["channels_per_mux"]),
                max_rows=int(item["max_rows"]),
                max_cols=int(item["max_cols"]),
                supply_v=float(item["supply_v"]),
                logic_v=float(item["logic_v"]),
                adc_bits_min=int(item["adc_bits_min"]),
                address_gpio_per_axis=int(item["address_gpio_per_axis"]),
                enable_gpio_per_extra_bank=int(item.get("enable_gpio_per_extra_bank", 1)),
                adc_gpio=int(item.get("adc_gpio", 1)),
                cost_low_cny=float(item["cost_low_cny"]),
                cost_high_cny=float(item["cost_high_cny"]),
                excitation_v=float(item["excitation_v"]),
                r_on_ohm=float(item.get("r_on_ohm", 0)),
                default_settle_us=float(item.get("default_settle_us", 250)),
                adc_conversion_us=float(item.get("adc_conversion_us", 100)),
                overhead_us=float(item.get("overhead_us", 10)),
                source_refs=tuple(str(ref) for ref in refs),
                limitations=tuple(str(x) for x in (item.get("limitations") or [])),
            )

        return cls(
            sources=sources,
            entries=entries,
            topologies=topologies,
            version=int(raw.get("version", 1)),
            updated=str(raw.get("updated", "")),
        )

    def entry(self, entry_id: str) -> KnowledgeEntry:
        if entry_id not in self._entries_by_id:
            raise DomainError(f"不存在知识条目：{entry_id}")
        return self._entries_by_id[entry_id]

    def topology(self, topology_id: str) -> Topology:
        if topology_id not in self.topologies:
            raise DomainError(f"不存在拓扑：{topology_id}")
        return self.topologies[topology_id]

    def by_category(self, category: str) -> list[KnowledgeEntry]:
        return [e for e in self.entries if e.category == category]

    def summary(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "updated": self.updated,
            "source_count": len(self.sources),
            "knowledge_count": len(self.entries),
            "by_category": {
                category: len(self.by_category(category))
                for category in sorted(ALLOWED_KNOWLEDGE_CATEGORIES)
            },
            "topologies": {
                topology_id: {
                    "status": topology.status,
                    "evidence_level": topology.evidence_level,
                    "model": topology.model,
                    "model_implemented": topology.model_implemented,
                    "supported_hosts": list(topology.supported_hosts),
                    "display": topology.display,
                }
                for topology_id, topology in self.topologies.items()
            },
        }
