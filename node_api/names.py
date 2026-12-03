"""Requests for replacing one mod-provided name pool."""

from pydantic import BaseModel, ConfigDict, StrictStr

from apps._names import NameRevision

from .transport import NodeTuple


class NodeNameGroupUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    names: NodeTuple[StrictStr]
    expected_revision: NameRevision
