from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from notion_uploader.client import NotionClient


IMAGE_PATTERN = re.compile(r"^!\[(?P<alt>.*?)]\((?:<(?P<angled>[^>]+)>|(?P<plain>[^)]+))\)\s*$")
HEADING_PATTERN = re.compile(r"^(#{1,3})\s+(.+)$")
NUMBERED_PATTERN = re.compile(r"^\d+[.)]\s+(.+)$")
TODO_PATTERN = re.compile(r"^[-*+]\s+\[(?P<checked>[ xX])]\s+(.+)$")
BULLET_PATTERN = re.compile(r"^[-*+]\s+(.+)$")
TABLE_ROW_PATTERN = re.compile(r"^\s*\|.*\|\s*$")
LINK_PATTERN = re.compile(r"\[([^]]+)]\((https?://[^)]+)\)")
INLINE_PATTERN = re.compile(r"(`[^`]+`|\*\*[^*]+\*\*|(?<!\*)\*[^*]+\*(?!\*)|\[[^]]+]\(https?://[^)]+\))")
MARKDOWN_ESCAPE_PATTERN = re.compile(r"\\(_|[^\w\s])")


@dataclass(frozen=True, slots=True)
class ImageReference:
    path: Path
    caption: str


@dataclass(frozen=True, slots=True)
class SyncPlan:
    section_title: str
    source_dir: Path
    create_section: bool
    create_notes: tuple[str, ...]
    update_notes: tuple[str, ...]
    unchanged_notes: tuple[str, ...]
    image_references: int
    image_bytes: int
    largest_image_bytes: int


class MarkdownToNotion:
    _MAX_LIST_DEPTH = 2

    def __init__(self, source_root: Path) -> None:
        self._source_root = source_root.resolve()

    def parse(self, note_path: Path) -> list[dict[str, Any] | ImageReference]:
        lines = note_path.read_text(encoding="utf-8").splitlines()
        if lines and lines[0].startswith("# "):
            lines = lines[1:]

        result: list[dict[str, Any] | ImageReference] = []
        paragraph: list[str] = []
        code_lines: list[str] | None = None
        list_stack: list[tuple[int, dict[str, Any]]] = []

        def flush_paragraph() -> None:
            if paragraph:
                text = " ".join(item.strip() for item in paragraph).strip()
                if text:
                    result.extend(self._text_blocks("paragraph", text))
                paragraph.clear()

        def append_list_blocks(blocks: list[dict[str, Any]], indent: int) -> None:
            for block in blocks:
                while list_stack and indent <= list_stack[-1][0]:
                    list_stack.pop()

                if list_stack and len(list_stack) > self._MAX_LIST_DEPTH:
                    list_stack.pop()

                if list_stack:
                    parent = list_stack[-1][1]
                    parent[parent["type"]].setdefault("children", []).append(block)
                else:
                    result.append(block)
                list_stack.append((indent, block))

        index = 0
        while index < len(lines):
            line = lines[index]
            index += 1
            stripped = line.strip()
            if stripped.startswith("<!--") or stripped.endswith("-->"):
                continue
            if stripped.startswith("```"):
                flush_paragraph()
                list_stack.clear()
                if code_lines is None:
                    code_lines = []
                else:
                    result.append(self._code_block("\n".join(code_lines)))
                    code_lines = None
                continue
            if code_lines is not None:
                code_lines.append(line)
                continue
            if not stripped:
                flush_paragraph()
                continue

            if TABLE_ROW_PATTERN.match(line):
                table_lines = [line]
                while index < len(lines) and TABLE_ROW_PATTERN.match(lines[index]):
                    table_lines.append(lines[index])
                    index += 1
                tables = self._table_blocks(table_lines)
                if tables is not None:
                    flush_paragraph()
                    list_stack.clear()
                    result.extend(tables)
                    continue

            indent = len(line.expandtabs(4)) - len(line.expandtabs(4).lstrip())
            todo_match = TODO_PATTERN.match(stripped)
            if todo_match:
                flush_paragraph()
                append_list_blocks(
                    self._todo_blocks(
                        todo_match.group(2),
                        checked=todo_match.group("checked").casefold() == "x",
                    ),
                    indent,
                )
                continue
            bullet_match = BULLET_PATTERN.match(stripped)
            if bullet_match:
                flush_paragraph()
                append_list_blocks(
                    self._text_blocks("bulleted_list_item", bullet_match.group(1)),
                    indent,
                )
                continue
            numbered_match = NUMBERED_PATTERN.match(stripped)
            if numbered_match:
                flush_paragraph()
                append_list_blocks(
                    self._text_blocks("numbered_list_item", numbered_match.group(1)),
                    indent,
                )
                continue

            list_stack.clear()
            image_match = IMAGE_PATTERN.match(stripped)
            if image_match:
                flush_paragraph()
                relative = unquote(image_match.group("angled") or image_match.group("plain"))
                image_path = (note_path.parent / relative).resolve()
                if not image_path.is_relative_to(self._source_root):
                    raise ValueError(f"Image path escapes source directory: {relative}")
                if not image_path.is_file():
                    raise FileNotFoundError(image_path)
                result.append(ImageReference(image_path, image_match.group("alt").strip()))
                continue

            heading_match = HEADING_PATTERN.match(stripped)
            if heading_match:
                flush_paragraph()
                level = len(heading_match.group(1))
                result.extend(self._text_blocks(f"heading_{level}", heading_match.group(2)))
                continue
            if stripped.startswith("> "):
                flush_paragraph()
                result.extend(self._text_blocks("quote", stripped[2:]))
                continue
            if stripped in {"---", "***", "___"}:
                flush_paragraph()
                result.append({"object": "block", "type": "divider", "divider": {}})
                continue
            paragraph.append(stripped)

        flush_paragraph()
        if code_lines is not None:
            result.append(self._code_block("\n".join(code_lines)))
        return result

    def _text_blocks(self, block_type: str, text: str) -> list[dict[str, Any]]:
        chunks = [text[index : index + 1900] for index in range(0, len(text), 1900)] or [""]
        return [
            {
                "object": "block",
                "type": block_type,
                block_type: {"rich_text": self._rich_text(chunk)},
            }
            for chunk in chunks
        ]

    def _todo_blocks(self, text: str, *, checked: bool) -> list[dict[str, Any]]:
        chunks = [text[index : index + 1900] for index in range(0, len(text), 1900)] or [""]
        return [
            {
                "object": "block",
                "type": "to_do",
                "to_do": {
                    "rich_text": self._rich_text(chunk),
                    "checked": checked,
                },
            }
            for chunk in chunks
        ]

    def _table_blocks(self, lines: list[str]) -> list[dict[str, Any]] | None:
        rows = [self._split_table_row(line) for line in lines]
        if len(rows) < 2 or not all(
            re.fullmatch(r":?-{3,}:?", cell.replace(" ", ""))
            for cell in rows[1]
        ):
            return None

        width = max(len(row) for row in rows)
        header = rows[0]
        data_rows = rows[2:]
        chunks = [
            data_rows[index : index + 99]
            for index in range(0, len(data_rows), 99)
        ] or [[]]
        tables = []
        for chunk in chunks:
            children = []
            for row in [header, *chunk]:
                padded = [*row, *([""] * (width - len(row)))]
                children.append(
                    {
                        "object": "block",
                        "type": "table_row",
                        "table_row": {
                            "cells": [self._rich_text(cell) for cell in padded],
                        },
                    }
                )
            tables.append(
                {
                    "object": "block",
                    "type": "table",
                    "table": {
                        "table_width": width,
                        "has_column_header": True,
                        "has_row_header": False,
                        "children": children,
                    },
                }
            )
        return tables

    @staticmethod
    def _split_table_row(line: str) -> list[str]:
        content = line.strip()[1:-1]
        return [
            cell.replace(r"\|", "|").strip()
            for cell in re.split(r"(?<!\\)\|", content)
        ]

    @classmethod
    def _code_block(cls, text: str) -> dict[str, Any]:
        return {
            "object": "block",
            "type": "code",
            "code": {
                "language": "plain text",
                "rich_text": [
                    {
                        "type": "text",
                        "text": {"content": cls._unescape_markdown(text)[:2000]},
                    }
                ],
            },
        }

    @classmethod
    def _rich_text(cls, text: str) -> list[dict[str, Any]]:
        text = cls._unescape_markdown(text)
        output: list[dict[str, Any]] = []
        position = 0
        for match in INLINE_PATTERN.finditer(text):
            if match.start() > position:
                output.append({"type": "text", "text": {"content": text[position : match.start()]}})
            token = match.group(0)
            annotations: dict[str, bool] = {}
            link: dict[str, str] | None = None
            content = token
            link_match = LINK_PATTERN.fullmatch(token)
            if link_match:
                content, url = link_match.groups()
                link = {"url": url}
            elif token.startswith("**"):
                content = token[2:-2]
                annotations["bold"] = True
            elif token.startswith("*"):
                content = token[1:-1]
                annotations["italic"] = True
            elif token.startswith("`"):
                content = token[1:-1]
                annotations["code"] = True
            item: dict[str, Any] = {"type": "text", "text": {"content": content}}
            if link:
                item["text"]["link"] = link
            if annotations:
                item["annotations"] = annotations
            output.append(item)
            position = match.end()
        if position < len(text):
            output.append({"type": "text", "text": {"content": text[position:]}})
        return output or [{"type": "text", "text": {"content": ""}}]

    @staticmethod
    def _unescape_markdown(text: str) -> str:
        return MARKDOWN_ESCAPE_PATTERN.sub(r"\1", text)


class NotionDirectorySync:
    def __init__(
        self,
        client: NotionClient,
        *,
        source_dir: Path,
        parent_page_id: str,
        state_path: Path,
        section_title: str | None = None,
    ) -> None:
        self._client = client
        self._source_dir = source_dir.resolve()
        self._parent_page_id = parent_page_id
        self._state_path = state_path
        self._section_title = section_title or self._source_dir.name
        self._converter = MarkdownToNotion(self._source_dir)

    def plan(self) -> SyncPlan:
        state = self._load_state()
        pages = state.get("pages", {})
        creates: list[str] = []
        updates: list[str] = []
        unchanged: list[str] = []
        images: list[Path] = []
        for note in self._notes():
            key = note.relative_to(self._source_dir).as_posix()
            record = pages.get(key)
            fingerprint = self._fingerprint(note)
            if not record or not record.get("page_id"):
                creates.append(note.stem)
            elif record.get("fingerprint") != fingerprint:
                updates.append(note.stem)
            else:
                unchanged.append(note.stem)
            images.extend(
                item.path
                for item in self._converter.parse(note)
                if isinstance(item, ImageReference)
            )
        return SyncPlan(
            section_title=self._section_title,
            source_dir=self._source_dir,
            create_section=not bool(state.get("section_page_id")),
            create_notes=tuple(creates),
            update_notes=tuple(updates),
            unchanged_notes=tuple(unchanged),
            image_references=len(images),
            image_bytes=sum(path.stat().st_size for path in images),
            largest_image_bytes=max((path.stat().st_size for path in images), default=0),
        )

    def apply(self, *, max_pages: int | None = None) -> SyncPlan:
        plan = self.plan()
        state = self._load_state()
        if not state.get("section_page_id"):
            section = self._client.create_child_page(
                self._parent_page_id, self._section_title
            )
            state["section_page_id"] = section["id"]
            state.setdefault("pages", {})
            self._write_state(state)

        changed = set(plan.create_notes) | set(plan.update_notes)
        processed = 0
        for note in self._notes():
            if note.stem not in changed:
                continue
            if max_pages is not None and processed >= max_pages:
                break
            self._sync_note(note, state)
            processed += 1
        return plan

    def _sync_note(self, note: Path, state: dict[str, Any]) -> None:
        key = note.relative_to(self._source_dir).as_posix()
        record = state.setdefault("pages", {}).get(key, {})
        if record.get("page_id"):
            page_id = str(record["page_id"])
            self._client.replace_page_content(page_id, note.stem)
        else:
            page = self._client.create_child_page(str(state["section_page_id"]), note.stem)
            page_id = str(page["id"])

        blocks: list[dict[str, Any]] = []
        for item in self._converter.parse(note):
            if isinstance(item, ImageReference):
                upload_id = self._client.upload_file(item.path)
                blocks.append(
                    {
                        "object": "block",
                        "type": "image",
                        "image": {
                            "type": "file_upload",
                            "file_upload": {"id": upload_id},
                            "caption": MarkdownToNotion._rich_text(item.caption[:1900]),
                        },
                    }
                )
            else:
                blocks.append(item)
        self._client.append_blocks(page_id, blocks)
        state["pages"][key] = {
            "page_id": page_id,
            "title": note.stem,
            "fingerprint": self._fingerprint(note),
        }
        self._write_state(state)

    def _fingerprint(self, note: Path) -> str:
        digest = hashlib.sha256(note.read_bytes())
        for item in self._converter.parse(note):
            if isinstance(item, ImageReference):
                digest.update(item.path.relative_to(self._source_dir).as_posix().encode())
                digest.update(item.path.read_bytes())
        return digest.hexdigest()

    def _notes(self) -> list[Path]:
        return sorted(
            path
            for path in self._source_dir.glob("*.md")
            if path.name.casefold() != "readme.md"
        )

    def _load_state(self) -> dict[str, Any]:
        if not self._state_path.exists():
            return {"version": 1, "pages": {}}
        return json.loads(self._state_path.read_text(encoding="utf-8"))

    def _write_state(self, state: dict[str, Any]) -> None:
        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._state_path.with_suffix(self._state_path.suffix + ".tmp")
        temporary.write_text(
            json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        temporary.replace(self._state_path)
