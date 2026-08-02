from __future__ import annotations

import json
import mimetypes
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from onenote_exporter.chatgpt_models import ChatGPTAsset, ChatGPTConversation
from onenote_exporter.filesystem import sanitize_path_component


CONVERSATION_SHARD_PATTERN = re.compile(r"^conversations-(\d+)\.json$")


class ChatGPTExportReader:
    """Read and validate the documented structures in a ChatGPT data export.

    ChatGPT's export schema can gain fields over time. The reader therefore
    validates only the minimum structure required for conversion and retains
    every original dictionary unchanged for lossless serialization.
    """

    def __init__(self, export_root: Path) -> None:
        self.export_root = export_root.resolve()
        if not self.export_root.is_dir():
            raise FileNotFoundError(f"ChatGPT export directory not found: {export_root}")

    def conversation_shards(self) -> list[Path]:
        """Return numbered conversation shards in numeric order."""

        shards: list[tuple[int, Path]] = []
        for path in self.export_root.iterdir():
            match = CONVERSATION_SHARD_PATTERN.match(path.name)
            if match and path.is_file():
                shards.append((int(match.group(1)), path))
        if not shards:
            fallback = self.export_root / "conversations.json"
            if fallback.is_file():
                return [fallback]
            raise FileNotFoundError(
                f"No conversations JSON file was found in {self.export_root}."
            )
        return [path for _, path in sorted(shards)]

    def iter_conversations(self) -> Iterator[ChatGPTConversation]:
        """Yield conversations without retaining all shards in memory."""

        seen_ids: set[str] = set()
        for shard in self.conversation_shards():
            payload = self._read_json(shard)
            if not isinstance(payload, list):
                raise ValueError(f"{shard.name} must contain a JSON array.")
            for index, item in enumerate(payload):
                if not isinstance(item, dict):
                    raise ValueError(
                        f"Conversation {index} in {shard.name} must be a JSON object."
                    )
                conversation = ChatGPTConversation(item, shard.name, index)
                conversation_id = conversation.conversation_id
                if conversation_id in seen_ids:
                    raise ValueError(f"Duplicate conversation ID: {conversation_id}")
                seen_ids.add(conversation_id)
                yield conversation

    def read_assets(self) -> list[ChatGPTAsset]:
        """Describe every exported `.dat` file and restore a useful extension."""

        name_map_path = self.export_root / "conversation_asset_file_names.json"
        name_map: dict[str, Any] = {}
        if name_map_path.is_file():
            payload = self._read_json(name_map_path)
            if not isinstance(payload, dict):
                raise ValueError(f"{name_map_path.name} must contain a JSON object.")
            name_map = payload

        assets: list[ChatGPTAsset] = []
        used_names: set[str] = set()
        for source_path in sorted(self.export_root.glob("*.dat"), key=lambda path: path.name):
            mapped_name = name_map.get(source_path.name)
            original_name = (
                str(mapped_name) if isinstance(mapped_name, str) and mapped_name else source_path.stem
            )
            media_type, inferred_extension = detect_media_type(source_path)
            if media_type == "application/octet-stream":
                media_type = mimetypes.guess_type(original_name)[0] or media_type
            extension = Path(original_name).suffix.lower() or inferred_extension
            safe_original = sanitize_path_component(Path(original_name).stem)
            candidate = f"{source_path.stem}--{safe_original}{extension}"
            output_name = unique_name(candidate, used_names)
            used_names.add(output_name.casefold())
            assets.append(
                ChatGPTAsset(
                    source_path=source_path,
                    output_name=output_name,
                    original_name=original_name,
                    media_type=media_type,
                    size_bytes=source_path.stat().st_size,
                )
            )
        return assets

    def read_supplemental_json(self) -> dict[str, Any]:
        """Return non-conversation JSON records for the export metadata note."""

        excluded = {path.name for path in self.conversation_shards()}
        records: dict[str, Any] = {}
        for path in sorted(self.export_root.glob("*.json"), key=lambda item: item.name):
            if path.name not in excluded:
                records[path.name] = self._read_json(path)
        return records

    @staticmethod
    def _read_json(path: Path) -> Any:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as error:
            raise ValueError(f"Invalid JSON in {path}: {error}") from error


def detect_media_type(path: Path) -> tuple[str, str]:
    """Detect common export attachment formats from file signatures."""

    with path.open("rb") as stream:
        header = stream.read(16)
    signatures = (
        (header.startswith(b"\x89PNG\r\n\x1a\n"), "image/png", ".png"),
        (header.startswith(b"\xff\xd8\xff"), "image/jpeg", ".jpg"),
        (header.startswith(b"%PDF-"), "application/pdf", ".pdf"),
        (
            header.startswith(b"RIFF") and header[8:12] == b"WAVE",
            "audio/wav",
            ".wav",
        ),
        (header.startswith(b"PK\x03\x04"), "application/zip", ".zip"),
    )
    for matches, media_type, extension in signatures:
        if matches:
            return media_type, extension
    guessed_type, _ = mimetypes.guess_type(path.name)
    return guessed_type or "application/octet-stream", ".bin"


def unique_name(candidate: str, used_names: set[str]) -> str:
    """Return a case-insensitively unique filename."""

    if candidate.casefold() not in used_names:
        return candidate
    path = Path(candidate)
    counter = 2
    while True:
        numbered = f"{path.stem}-{counter}{path.suffix}"
        if numbered.casefold() not in used_names:
            return numbered
        counter += 1
