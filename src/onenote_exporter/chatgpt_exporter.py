from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from onenote_exporter.chatgpt_models import ChatGPTAsset, ChatGPTExportSummary
from onenote_exporter.chatgpt_reader import ChatGPTExportReader
from onenote_exporter.chatgpt_renderer import ChatGPTMarkdownRenderer, format_timestamp
from onenote_exporter.filesystem import sanitize_path_component


LOGGER = logging.getLogger(__name__)


class ChatGPTSilverExporter:
    """Convert a raw ChatGPT account export into a faithful Markdown archive."""

    def __init__(self, source_root: Path, output_root: Path, *, overwrite: bool = False) -> None:
        self.reader = ChatGPTExportReader(source_root)
        self.output_root = output_root.resolve()
        self.overwrite = overwrite

    def export(self) -> ChatGPTExportSummary:
        """Copy assets, render conversations, and write audit indexes."""

        if self.output_root.exists() and any(self.output_root.iterdir()) and not self.overwrite:
            raise FileExistsError(
                f"{self.output_root} is not empty. Use --overwrite to replace generated files."
            )
        self.output_root.mkdir(parents=True, exist_ok=True)
        conversations_root = self.output_root / "conversations"
        assets_root = self.output_root / "assets"
        assets = self.reader.read_assets()
        summary = ChatGPTExportSummary()
        asset_manifest = self._copy_assets(assets, assets_root, summary)
        renderer = ChatGPTMarkdownRenderer(assets)
        catalogue: list[dict[str, Any]] = []

        for conversation in self.reader.iter_conversations():
            note_path = self._conversation_path(conversations_root, conversation.data)
            markdown, referenced, unresolved, content_counts = renderer.render_conversation(
                conversation,
                note_path,
                assets_root,
            )
            self._write_text(note_path, markdown)
            summary.conversations_written += 1
            summary.referenced_assets += len(referenced)
            summary.unresolved_asset_references.update(unresolved)
            for content_type, count in content_counts.items():
                summary.content_types[content_type] = (
                    summary.content_types.get(content_type, 0) + count
                )
            catalogue.append(
                {
                    "conversation_id": conversation.conversation_id,
                    "title": conversation.data.get("title"),
                    "create_time": format_timestamp(conversation.data.get("create_time")),
                    "update_time": format_timestamp(conversation.data.get("update_time")),
                    "path": note_path.relative_to(self.output_root).as_posix(),
                    "source_shard": conversation.shard_name,
                    "referenced_asset_count": len(referenced),
                }
            )
            if summary.conversations_written % 250 == 0:
                LOGGER.info("Rendered %d conversations.", summary.conversations_written)

        self._write_export_metadata(self.reader.read_supplemental_json())
        self._write_json(self.output_root / "asset-catalog.json", asset_manifest)
        self._write_json(self.output_root / "conversation-catalog.json", catalogue)
        self._write_json(self.output_root / "export-summary.json", summary_to_dict(summary))
        self._write_readme(summary)
        return summary

    def _copy_assets(
        self,
        assets: list[ChatGPTAsset],
        assets_root: Path,
        summary: ChatGPTExportSummary,
    ) -> list[dict[str, Any]]:
        assets_root.mkdir(parents=True, exist_ok=True)
        records: list[dict[str, Any]] = []
        for asset in assets:
            destination = assets_root / asset.output_name
            if destination.exists() and not self.overwrite:
                raise FileExistsError(f"Asset already exists: {destination}")
            shutil.copy2(asset.source_path, destination)
            sha256 = file_sha256(destination)
            summary.assets_copied += 1
            summary.source_bytes_copied += asset.size_bytes
            records.append(
                {
                    "source_name": asset.source_name,
                    "original_name": asset.original_name,
                    "output_name": asset.output_name,
                    "media_type": asset.media_type,
                    "size_bytes": asset.size_bytes,
                    "sha256": sha256,
                }
            )
        return records

    def _conversation_path(self, root: Path, data: dict[str, Any]) -> Path:
        timestamp = data.get("create_time")
        if isinstance(timestamp, (int, float)):
            created = datetime.fromtimestamp(timestamp, tz=UTC)
            year, month, day = created.strftime("%Y"), created.strftime("%m"), created.strftime("%Y-%m-%d")
        else:
            year, month, day = "unknown-date", "unknown-month", "unknown-date"
        title = sanitize_path_component(str(data.get("title") or "Untitled conversation"))
        conversation_id = str(data.get("conversation_id") or data.get("id") or "unknown")
        safe_id = sanitize_path_component(conversation_id)
        return root / year / month / f"{day} - {title}--{safe_id}.md"

    def _write_export_metadata(self, records: dict[str, Any]) -> None:
        lines = [
            "# ChatGPT export metadata",
            "",
            "This note preserves every non-conversation JSON record from the source export.",
            "",
        ]
        for filename, payload in records.items():
            lines.extend(
                [
                    f"## {filename}",
                    "",
                    "```json",
                    json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True),
                    "```",
                    "",
                ]
            )
        self._write_text(self.output_root / "export-metadata.md", "\n".join(lines))

    def _write_readme(self, summary: ChatGPTExportSummary) -> None:
        content = f"""# ChatGPT silver archive

This directory is a deterministic, faithful conversion of a raw ChatGPT account export.

- Conversations: {summary.conversations_written}
- Assets: {summary.assets_copied}
- Asset bytes: {summary.source_bytes_copied}
- Unique unresolved local asset references: {len(summary.unresolved_asset_references)}

`conversations/` contains one readable and lossless Markdown record per conversation.
`assets/` contains restored binary attachments. The JSON catalogues provide machine-readable
indexes and SHA-256 checksums. `export-metadata.md` preserves the remaining export JSON.
"""
        self._write_text(self.output_root / "README.md", content)

    def _write_text(self, path: Path, content: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        temporary.write_text(content + ("" if content.endswith("\n") else "\n"), encoding="utf-8")
        temporary.replace(path)

    def _write_json(self, path: Path, value: Any) -> None:
        self._write_text(path, json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))


def file_sha256(path: Path, chunk_size: int = 1024 * 1024) -> str:
    """Calculate a file hash without loading large assets into memory."""

    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def summary_to_dict(summary: ChatGPTExportSummary) -> dict[str, Any]:
    """Convert the mutable summary into stable JSON-compatible data."""

    return {
        "conversations_written": summary.conversations_written,
        "assets_copied": summary.assets_copied,
        "source_bytes_copied": summary.source_bytes_copied,
        "referenced_assets": summary.referenced_assets,
        "unresolved_asset_references": sorted(summary.unresolved_asset_references),
        "content_types": dict(sorted(summary.content_types.items())),
    }
