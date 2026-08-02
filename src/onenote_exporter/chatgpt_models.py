from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True, slots=True)
class ChatGPTAsset:
    """A binary file included in a ChatGPT account export."""

    source_path: Path
    output_name: str
    original_name: str
    media_type: str
    size_bytes: int

    @property
    def source_name(self) -> str:
        """Return the opaque filename used by the raw export."""

        return self.source_path.name

    @property
    def source_stem(self) -> str:
        """Return the asset identifier without the export's `.dat` suffix."""

        return self.source_path.stem


@dataclass(frozen=True, slots=True)
class ChatGPTConversation:
    """A conversation plus provenance describing its source shard."""

    data: dict[str, Any]
    shard_name: str
    index_in_shard: int

    @property
    def conversation_id(self) -> str:
        """Return the stable conversation identifier used for deduplication."""

        value = self.data.get("conversation_id") or self.data.get("id")
        if not value:
            raise ValueError(
                f"Conversation {self.index_in_shard} in {self.shard_name} has no identifier."
            )
        return str(value)


@dataclass(slots=True)
class ChatGPTExportSummary:
    """Counts collected while producing a silver-layer archive."""

    conversations_written: int = 0
    assets_copied: int = 0
    source_bytes_copied: int = 0
    referenced_assets: int = 0
    unresolved_asset_references: set[str] = field(default_factory=set)
    content_types: dict[str, int] = field(default_factory=dict)

    def count_content_type(self, content_type: str) -> None:
        """Increment the occurrence count for a ChatGPT content type."""

        self.content_types[content_type] = self.content_types.get(content_type, 0) + 1

