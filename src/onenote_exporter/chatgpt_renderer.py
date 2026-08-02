from __future__ import annotations

import json
import math
import os
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from onenote_exporter.chatgpt_models import ChatGPTAsset, ChatGPTConversation


class ChatGPTMarkdownRenderer:
    """Render readable, lossless Markdown from ChatGPT conversation graphs."""

    def __init__(self, assets: Iterable[ChatGPTAsset]) -> None:
        self.assets = list(assets)
        self._assets_by_stem = {asset.source_stem: asset for asset in self.assets}
        self._assets_by_original_name = {
            asset.original_name.casefold(): asset for asset in self.assets
        }

    def render_conversation(
        self,
        conversation: ChatGPTConversation,
        note_path: Path,
        asset_directory: Path,
    ) -> tuple[str, set[str], set[str], dict[str, int]]:
        """Render a conversation and report resolved and unresolved asset IDs."""

        data = conversation.data
        mapping = data.get("mapping")
        if not isinstance(mapping, dict):
            mapping = {}

        primary_node_ids = self.primary_path(mapping, data.get("current_node"))
        primary_set = set(primary_node_ids)
        alternative_node_ids = [
            node_id
            for node_id in self.sorted_node_ids(mapping)
            if node_id not in primary_set and self._has_message(mapping[node_id])
        ]
        referenced, unresolved = self.find_referenced_assets(data)
        # `os.path.relpath` understands the active platform's drive semantics;
        # converting the result to `Path` later gives Markdown a POSIX separator.
        relative_asset_dir = Path(os.path.relpath(asset_directory, note_path.parent))
        content_counts: dict[str, int] = {}

        title = str(data.get("title") or "Untitled conversation").strip()
        lines = [
            "---",
            f"type: {json.dumps('chatgpt-conversation', ensure_ascii=False)}",
            f"conversation_id: {json.dumps(conversation.conversation_id, ensure_ascii=False)}",
            f"title: {json.dumps(title, ensure_ascii=False)}",
            f"created: {json.dumps(format_timestamp(data.get('create_time')), ensure_ascii=False)}",
            f"updated: {json.dumps(format_timestamp(data.get('update_time')), ensure_ascii=False)}",
            f"source_shard: {json.dumps(conversation.shard_name, ensure_ascii=False)}",
            f"archived: {str(bool(data.get('is_archived'))).lower()}",
            f"primary_message_count: {sum(self._has_message(mapping[node]) for node in primary_node_ids)}",
            f"alternative_message_count: {len(alternative_node_ids)}",
            f"referenced_asset_count: {len(referenced)}",
            "---",
            "",
            f"# {escape_heading(title)}",
            "",
            "> Faithful silver-layer record generated from a ChatGPT account export. "
            "The exact source object is preserved in the Raw conversation record section.",
            "",
            "## Selected conversation path",
            "",
        ]
        message_number = 0
        for node_id in primary_node_ids:
            node = mapping[node_id]
            if not self._has_message(node):
                continue
            message_number += 1
            rendered, content_type = self.render_message(
                node_id,
                node,
                relative_asset_dir,
                message_number=message_number,
            )
            content_counts[content_type] = content_counts.get(content_type, 0) + 1
            lines.extend(rendered)

        if alternative_node_ids:
            lines.extend(
                [
                    "## Alternative and unselected nodes",
                    "",
                    "These messages are present in the source graph but are not on the selected "
                    "path. Parent node IDs preserve their original branching relationships.",
                    "",
                ]
            )
            for index, node_id in enumerate(alternative_node_ids, start=1):
                node = mapping[node_id]
                rendered, content_type = self.render_message(
                    node_id,
                    node,
                    relative_asset_dir,
                    message_number=index,
                    alternative=True,
                )
                content_counts[content_type] = content_counts.get(content_type, 0) + 1
                lines.extend(rendered)

        lines.extend(self.render_asset_section(referenced, relative_asset_dir))
        if unresolved:
            lines.extend(
                [
                    "## Unresolved local asset references",
                    "",
                    *[f"- `{escape_inline_code(value)}`" for value in sorted(unresolved)],
                    "",
                ]
            )

        # Embedding the untouched object makes the Markdown lossless even when
        # OpenAI adds fields or content types that this renderer does not know.
        raw_json = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True)
        lines.extend(
            [
                "## Raw conversation record",
                "",
                "<details>",
                "<summary>Exact JSON object from the source export</summary>",
                "",
                "```json",
                raw_json,
                "```",
                "",
                "</details>",
                "",
            ]
        )
        return "\n".join(lines), referenced, unresolved, content_counts

    @staticmethod
    def primary_path(mapping: Mapping[str, Any], current_node: Any) -> list[str]:
        """Follow parent links from the selected node and return chronological IDs."""

        path: list[str] = []
        seen: set[str] = set()
        node_id = str(current_node) if current_node is not None else ""
        while node_id and node_id in mapping and node_id not in seen:
            seen.add(node_id)
            path.append(node_id)
            node = mapping[node_id]
            node_id = str(node.get("parent") or "") if isinstance(node, dict) else ""
        path.reverse()
        return path

    @staticmethod
    def sorted_node_ids(mapping: Mapping[str, Any]) -> list[str]:
        """Sort graph nodes deterministically by message time and source order."""

        source_order = {node_id: index for index, node_id in enumerate(mapping)}

        def key(node_id: str) -> tuple[float, int]:
            node = mapping[node_id]
            message = node.get("message") if isinstance(node, dict) else None
            timestamp = message.get("create_time") if isinstance(message, dict) else None
            numeric_time = normalized_epoch_seconds(timestamp)
            if numeric_time is None:
                numeric_time = float("inf")
            return numeric_time, source_order[node_id]

        return sorted(mapping, key=key)

    def render_message(
        self,
        node_id: str,
        node: Mapping[str, Any],
        relative_asset_dir: Path,
        *,
        message_number: int,
        alternative: bool = False,
    ) -> tuple[list[str], str]:
        """Render one graph node without omitting non-text content."""

        message = node.get("message") or {}
        author = message.get("author") or {}
        role = str(author.get("role") or author.get("name") or "unknown").replace("_", " ").title()
        timestamp = format_timestamp(message.get("create_time"))
        content = message.get("content") or {}
        content_type = str(content.get("content_type") or "unknown")
        heading_level = "###" if alternative else "##"
        heading = f"{heading_level} {role} {message_number}"
        if timestamp:
            heading += f" — {timestamp}"
        parent = node.get("parent")
        lines = [heading, "", f"<!-- node_id: {node_id}; parent_id: {parent or ''} -->", ""]
        lines.extend(self.render_content(content, relative_asset_dir))
        metadata = message.get("metadata")
        if metadata:
            lines.extend(
                [
                    "<details><summary>Message metadata</summary>",
                    "",
                    *fenced_json(metadata),
                    "</details>",
                    "",
                ]
            )
        if not lines[-1].endswith("\n"):
            lines.append("")
        return lines, content_type

    def render_content(self, content: Mapping[str, Any], relative_asset_dir: Path) -> list[str]:
        """Render every currently observed content shape with a JSON fallback."""

        content_type = str(content.get("content_type") or "unknown")
        if content_type in {"text", "multimodal_text"}:
            rendered: list[str] = []
            parts = content.get("parts")
            if not isinstance(parts, list):
                return fenced_json(content)
            for part in parts:
                if isinstance(part, str):
                    rendered.extend([part, ""])
                elif isinstance(part, dict):
                    rendered.extend(self.render_structured_part(part, relative_asset_dir))
                else:
                    rendered.extend(fenced_json(part))
            return rendered or ["_Empty message content._", ""]
        if content_type == "code":
            language = safe_fence_language(content.get("language"))
            return [f"```{language}", str(content.get("text") or ""), "```", ""]
        if content_type == "reasoning_recap":
            return ["**Reasoning recap**", "", render_scalar(content.get("content")), ""]
        if content_type == "thoughts":
            return ["**Exported thoughts/status data**", "", *fenced_json(content), ""]
        return [f"**Unsupported content type:** `{escape_inline_code(content_type)}`", "", *fenced_json(content), ""]

    def render_structured_part(
        self, part: Mapping[str, Any], relative_asset_dir: Path
    ) -> list[str]:
        """Render a multimodal part and retain its exact structure below it."""

        pointer = first_pointer(part)
        asset = self.resolve_asset(pointer) if pointer else None
        part_type = str(part.get("content_type") or "structured content")
        lines: list[str] = []
        if asset:
            link = markdown_path(relative_asset_dir / asset.output_name)
            if asset.media_type.startswith("image/"):
                lines.append(f"![{escape_link_text(asset.original_name)}]({link})")
            else:
                lines.append(f"[{escape_link_text(asset.original_name)}]({link})")
            lines.append("")
        elif isinstance(part.get("text"), str):
            lines.extend([str(part["text"]), ""])
        lines.extend(
            [
                f"<details><summary>{escape_html(part_type)} metadata</summary>",
                "",
                *fenced_json(part),
                "</details>",
                "",
            ]
        )
        return lines

    def find_referenced_assets(self, data: Any) -> tuple[set[str], set[str]]:
        """Resolve asset pointers found anywhere in a conversation record."""

        resolved: set[str] = set()
        unresolved: set[str] = set()
        for value in walk_strings(data):
            candidate = pointer_candidate(value)
            if not candidate:
                continue
            asset = self.resolve_asset(value)
            if asset:
                resolved.add(asset.source_name)
            elif value.startswith(("file-service://", "sediment://")):
                unresolved.add(value)
        return resolved, unresolved

    def resolve_asset(self, pointer: str | None) -> ChatGPTAsset | None:
        """Resolve a file-service ID, source filename, or original filename."""

        if not pointer:
            return None
        candidate = pointer_candidate(pointer)
        if not candidate:
            return None
        stem = Path(candidate).stem if candidate.endswith(".dat") else candidate
        return self._assets_by_stem.get(stem) or self._assets_by_original_name.get(
            candidate.casefold()
        )

    def render_asset_section(
        self, referenced_source_names: set[str], relative_asset_dir: Path
    ) -> list[str]:
        """Render links and preservation metadata for conversation assets."""

        if not referenced_source_names:
            return []
        by_source_name = {asset.source_name: asset for asset in self.assets}
        lines = ["## Referenced assets", ""]
        for source_name in sorted(referenced_source_names):
            asset = by_source_name[source_name]
            link = markdown_path(relative_asset_dir / asset.output_name)
            lines.append(
                f"- [{escape_link_text(asset.original_name)}]({link}) "
                f"— `{asset.media_type}`, {asset.size_bytes} bytes, source `{asset.source_name}`"
            )
        lines.append("")
        return lines

    @staticmethod
    def _has_message(node: Any) -> bool:
        return isinstance(node, dict) and isinstance(node.get("message"), dict)


def format_timestamp(value: Any) -> str:
    """Convert an epoch timestamp to stable UTC ISO 8601 text."""

    seconds = normalized_epoch_seconds(value)
    if seconds is None:
        return ""
    try:
        return datetime.fromtimestamp(seconds, tz=UTC).isoformat().replace("+00:00", "Z")
    except (OSError, OverflowError, ValueError):
        return f"invalid-epoch:{value}"


def normalized_epoch_seconds(value: Any) -> float | None:
    """Normalize seconds or millisecond epoch values observed in exports.

    A small number of ChatGPT message records use milliseconds while surrounding
    records use seconds. The raw number remains untouched in the embedded JSON;
    normalization is only for readable chronology and sorting.
    """

    if not isinstance(value, (int, float)):
        return None
    numeric = float(value)
    if not math.isfinite(numeric):
        return None
    if abs(numeric) >= 100_000_000_000:
        numeric /= 1000
    return numeric


def walk_strings(value: Any) -> Iterable[str]:
    """Yield all string leaves from a nested JSON-compatible structure."""

    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for child in value.values():
            yield from walk_strings(child)
    elif isinstance(value, list):
        for child in value:
            yield from walk_strings(child)


def first_pointer(part: Mapping[str, Any]) -> str | None:
    """Return the first known local-media pointer from a multimodal part."""

    for key in (
        "asset_pointer",
        "audio_asset_pointer",
        "video_container_asset_pointer",
    ):
        value = part.get(key)
        if isinstance(value, str):
            return value
    return None


def pointer_candidate(value: str) -> str | None:
    """Extract a possible asset ID or filename from an exported string."""

    if value.startswith(("file-service://", "sediment://")):
        parsed = urlparse(value)
        return (parsed.netloc + parsed.path).strip("/") or None
    if value.startswith("sandbox:"):
        return Path(value.removeprefix("sandbox:")).name or None
    if value.startswith(("file-", "file_")) and "/" not in value and "\\" not in value:
        return value
    return None


def fenced_json(value: Any) -> list[str]:
    """Render arbitrary JSON-compatible data in a Markdown code fence."""

    return ["```json", json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True), "```", ""]


def render_scalar(value: Any) -> str:
    """Render scalar recap text, falling back to JSON for structured values."""

    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)


def safe_fence_language(value: Any) -> str:
    """Restrict a code-fence language to harmless identifier characters."""

    candidate = str(value or "").strip()
    return "".join(character for character in candidate if character.isalnum() or character in "+#_-")


def markdown_path(path: Path) -> str:
    """Return a URL-safe-enough POSIX path for local Markdown links."""

    return path.as_posix().replace(" ", "%20").replace("(", "%28").replace(")", "%29")


def escape_heading(value: str) -> str:
    return value.replace("\n", " ").replace("\r", " ").replace("#", "\\#")


def escape_link_text(value: str) -> str:
    return value.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")


def escape_inline_code(value: str) -> str:
    return value.replace("`", "\\`")


def escape_html(value: str) -> str:
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
