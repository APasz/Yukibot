"""Requests for replacing one mod-provided name pool."""

from pydantic import BaseModel, ConfigDict, Field, StrictStr

from .transport import NodeString, NodeTuple


class NodeNameGroupUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    names: NodeTuple[StrictStr]
    expected_revision: NodeString = Field(pattern=r"^[0-9a-f]{64}$")
