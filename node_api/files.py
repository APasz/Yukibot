from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from apps._node_api import required_int, required_string
from .transport import parse_records


@dataclass(frozen=True, slots=True)
class NodeSaveRootEntry:
    id: str
    label: str

    @classmethod
    def from_mapping(cls, payload: Mapping[str, object]) -> "NodeSaveRootEntry":
        return cls(
            id=required_string(payload, "id"),
            label=required_string(payload, "label"),
        )

    def to_mapping(self) -> dict[str, str]:
        return {
            "id": self.id,
            "label": self.label,
        }


@dataclass(frozen=True, slots=True)
class NodeSaveEntry:
    id: str
    label: str
    relative_path: str
    root_id: str
    root_label: str
    kind: str
    size_bytes: int
    size_text: str
    modified_at: str

    @classmethod
    def from_mapping(cls, payload: Mapping[str, object]) -> NodeSaveEntry:
        return cls(
            id=required_string(payload, "id"),
            label=required_string(payload, "label"),
            relative_path=required_string(payload, "relative_path"),
            root_id=required_string(payload, "root_id"),
            root_label=required_string(payload, "root_label"),
            kind=required_string(payload, "kind"),
            size_bytes=required_int(payload, "size_bytes"),
            size_text=required_string(payload, "size_text"),
            modified_at=required_string(payload, "modified_at"),
        )

    def to_mapping(self) -> dict[str, object]:
        return {
            "id": self.id,
            "label": self.label,
            "relative_path": self.relative_path,
            "root_id": self.root_id,
            "root_label": self.root_label,
            "kind": self.kind,
            "size_bytes": self.size_bytes,
            "size_text": self.size_text,
            "modified_at": self.modified_at,
        }


@dataclass(frozen=True, slots=True)
class NodeSaveList:
    app_name: str
    app_friendly: str
    node: str
    roots: tuple[NodeSaveRootEntry, ...]
    saves: tuple[NodeSaveEntry, ...]

    @classmethod
    def from_mapping(cls, payload: Mapping[str, object]) -> NodeSaveList:
        return cls(
            app_name=required_string(payload, "app_name"),
            app_friendly=required_string(payload, "app_friendly"),
            node=required_string(payload, "node"),
            roots=parse_records(
                NodeSaveRootEntry, payload.get("roots", ()),
                error="Node save list roots are invalid.",
                item_error="Node save list contains an invalid root entry.",
            ),
            saves=parse_records(
                NodeSaveEntry, payload.get("saves"),
                error="Node save list saves are invalid.",
                item_error="Node save list contains an invalid save entry.",
            ),
        )

    def to_mapping(self) -> dict[str, object]:
        return {
            "app_name": self.app_name,
            "app_friendly": self.app_friendly,
            "node": self.node,
            "roots": [root.to_mapping() for root in self.roots],
            "saves": [entry.to_mapping() for entry in self.saves],
        }
