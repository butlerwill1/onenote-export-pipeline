"""Replace expired ChatGPT image URLs in an Obsidian Databricks folder.

ChatGPT's temporary ``prod-files-secure`` URLs expire quickly.  The account
export retains each image locally, identified by the adjacent sediment asset
pointer.  This utility copies those images beside the notes and replaces only
the expired image embeds with relative Markdown embeds.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
from pathlib import Path
from urllib.parse import quote


REMOTE_IMAGE = re.compile(r"!\[(?P<alt>[^\]]*)\]\((?P<url>https?://[^)]+)\)")
ASSET_POINTER = re.compile(r'"asset_pointer"\s*:\s*"(?:sediment|file-service)://(?P<id>[^"/]+)"')
IMPORT_SCAFFOLDING = re.compile(
    r"(?m)^> Faithful silver-layer record generated from a ChatGPT account export\. "
    r"The exact source object is(?:\r?\n>?\s*preserved in the Raw conversation record section\.)?\r?\n*"
    r"|^>?\s*preserved in the Raw conversation record section\.\r?\n*"
    r"|^## Selected conversation path\r?\n*"
)
RAW_CONVERSATION_RECORD = re.compile(
    r"(?ms)^## Raw conversation record\r?\n\s*<details>.*?\r?\n</details>\r?\n?$"
)
MESSAGE_METADATA = re.compile(
    r"(?ms)<details>\s*<summary>Message metadata</summary>.*?"
    r"(?:\r?\n</details>\r?\n*|(?=^#{1,3} )|\Z)"
)
IMAGE_ASSET_METADATA = re.compile(
    r"(?ms)<details>\s*<summary>image_asset_pointer metadata</summary>.*?"
    r"(?:\r?\n</details>\r?\n*|(?=^#{1,3} )|\Z)"
)
NODE_ID_COMMENT = re.compile(r"(?m)^<!-- node_id: [^;\r\n]+; parent_id: [^>\r\n]* -->\r?\n*")
ENTITY_TOKEN = re.compile(r"entity(?P<payload>\[.*?\])")
IMAGE_GROUP_LINE = re.compile(r"(?m)^image_group.*?\s*(?:\r?\n)?")
MALFORMED_ENTITY = re.compile(r"entity[^\r\n]*")
MALFORMED_IMAGE_GROUP_LINE = re.compile(r"(?m)^image_group[^\r\n]*(?:\r?\n)?")
CONVERSATION_ID = re.compile(r'(?m)^conversation_id:\s*"?(?P<id>[0-9a-f-]+)"?\s*$')
CONVERSATION_FILENAME = re.compile(
    r"^\d{4}-\d{2}-\d{2} - (?P<title>.+)--[0-9a-f-]+$"
)
NOTE_TITLE = re.compile(r'(?m)^title:\s*(?P<value>"(?:[^"\\]|\\.)*")\s*$')
INVALID_FILENAME_CHARACTERS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--notes-dir", required=True, type=Path)
    parser.add_argument(
        "--assets-dir",
        required=True,
        type=Path,
        help="ChatGPT archive assets directory containing <asset-id>--<name> files.",
    )
    parser.add_argument(
        "--target-assets-dir-name",
        default="assets",
        help="Directory, relative to notes-dir, where restored images are placed.",
    )
    parser.add_argument(
        "--deduplicate-leading-titles",
        action="store_true",
        help="Remove leading H1 headings that repeat the Obsidian file title.",
    )
    parser.add_argument(
        "--remove-import-scaffolding",
        action="store_true",
        help="Remove the silver-layer notice and Selected conversation path heading.",
    )
    parser.add_argument(
        "--remove-raw-conversation-records",
        action="store_true",
        help="Remove the lossless raw JSON record appended to imported notes.",
    )
    parser.add_argument(
        "--remove-message-metadata",
        action="store_true",
        help="Remove per-message metadata details from imported notes.",
    )
    parser.add_argument(
        "--remove-image-asset-metadata",
        action="store_true",
        help="Remove image_asset_pointer metadata details from imported notes.",
    )
    parser.add_argument(
        "--remove-node-id-comments",
        action="store_true",
        help="Remove hidden node_id and parent_id comments from imported notes.",
    )
    parser.add_argument(
        "--clean-special-chatgpt-tokens",
        action="store_true",
        help="Replace entity annotations with plain labels and remove image-group prompt lines.",
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--conversation-manifest",
        type=Path,
        help="Manifest whose conversation IDs define the notes to change.",
    )
    parser.add_argument(
        "--recursive",
        action="store_true",
        help="Search for Markdown notes recursively below --notes-dir.",
    )
    parser.add_argument(
        "--rename-conversation-files",
        action="store_true",
        help="Rename generated date-and-ID filenames to their conversation titles.",
    )
    parser.add_argument(
        "--repair-remote-images",
        action="store_true",
        help="Replace expired ChatGPT image URLs with local asset links.",
    )
    return parser.parse_args()


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def find_asset(asset_id: str, assets_dir: Path) -> Path:
    matches = list(assets_dir.glob(f"{asset_id}--*"))
    if len(matches) != 1:
        raise FileNotFoundError(
            f"Expected exactly one archived file for {asset_id}; found {len(matches)} in {assets_dir}."
        )
    return matches[0]


def remove_leading_title_duplicates(text: str, title: str) -> tuple[str, int]:
    """Remove only leading H1s that duplicate the note's filename.

    Obsidian displays the filename as the note title.  Some imported files also
    have two or more generated H1s before their actual content, so retaining
    any of them creates a repeated visual title.  Headings later in the note
    are deliberately untouched.
    """

    lines = text.splitlines(keepends=True)
    index = removed = 0
    while index < len(lines):
        line = lines[index]
        if not line.strip():
            index += 1
            continue
        if line.rstrip("\r\n") == f"# {title}":
            removed += 1
            index += 1
            continue
        break
    if not removed:
        return text, 0
    remaining = "".join(lines[index:]).lstrip("\r\n")
    return remaining, removed


def remove_import_scaffolding(text: str) -> tuple[str, int]:
    """Remove display-only labels from the imported ChatGPT records."""

    return IMPORT_SCAFFOLDING.subn("", text)


def remove_raw_conversation_record(text: str) -> tuple[str, int]:
    """Remove the final, display-only raw JSON export record from a note."""

    return RAW_CONVERSATION_RECORD.subn("", text)


def remove_message_metadata(text: str) -> tuple[str, int]:
    """Remove only the collapsible per-message metadata details blocks."""

    return MESSAGE_METADATA.subn("", text)


def remove_image_asset_metadata(text: str) -> tuple[str, int]:
    """Remove image pointer details while preserving the preceding local image embed."""

    return IMAGE_ASSET_METADATA.subn("", text)


def remove_node_id_comments(text: str) -> tuple[str, int]:
    """Remove invisible graph IDs that are useful for export fidelity but not reading."""

    return NODE_ID_COMMENT.subn("", text)


def clean_special_chatgpt_tokens(text: str) -> tuple[str, int]:
    """Turn ChatGPT entity markup into labels and remove non-renderable image prompts."""

    replacements = 0

    def replace_entity(match: re.Match[str]) -> str:
        nonlocal replacements
        try:
            payload = json.loads(match.group("payload"))
        except json.JSONDecodeError:
            return match.group(0)
        if isinstance(payload, list) and len(payload) >= 2 and isinstance(payload[1], str):
            replacements += 1
            return payload[1]
        return match.group(0)

    cleaned = ENTITY_TOKEN.sub(replace_entity, text)
    cleaned, image_groups = IMAGE_GROUP_LINE.subn("", cleaned)
    cleaned, malformed_image_groups = MALFORMED_IMAGE_GROUP_LINE.subn("", cleaned)
    cleaned, malformed_entities = MALFORMED_ENTITY.subn("", cleaned)
    cleaned = re.sub(r"(?m)^\s*[-*]\s*\r?\n", "", cleaned)
    return cleaned, replacements + image_groups + malformed_image_groups + malformed_entities


def conversation_ids_from_manifest(path: Path) -> set[str]:
    """Read the selected conversation IDs from a Databricks staging manifest."""

    payload = json.loads(path.read_text(encoding="utf-8"))
    records = payload.get("conversations")
    if not isinstance(records, list):
        raise ValueError(f"Manifest has no conversations list: {path}")
    return {
        str(record["conversation_id"])
        for record in records
        if isinstance(record, dict) and isinstance(record.get("conversation_id"), str)
    }


def note_conversation_id(note: Path) -> str | None:
    """Return a conversation ID from the note's YAML front matter, if present."""

    match = CONVERSATION_ID.search(note.read_text(encoding="utf-8"))
    return match.group("id") if match else None


def note_title(note: Path) -> str | None:
    """Return the conversation title stored in the note's YAML front matter."""

    match = NOTE_TITLE.search(note.read_text(encoding="utf-8"))
    return json.loads(match.group("value")) if match else None


def filename_from_title(title: str) -> str:
    """Make a Windows-safe Markdown filename while retaining the readable title."""

    stem = INVALID_FILENAME_CHARACTERS.sub("-", title).strip(" .") or "Untitled conversation"
    return f"{stem}.md"


def rename_conversation_files(notes_dir: Path, *, dry_run: bool) -> tuple[int, int]:
    """Remove generated dates and conversation IDs from Markdown filenames.

    The year/month folders and YAML properties retain chronological and identity
    information.  A numeric suffix is added only when title-only names collide
    in the same directory.
    """

    by_directory: dict[Path, list[Path]] = {}
    for note in notes_dir.rglob("*.md"):
        if note_title(note) is not None:
            by_directory.setdefault(note.parent, []).append(note)

    plan: list[tuple[Path, Path]] = []
    suffixes = 0
    for directory, notes in by_directory.items():
        targets = set(notes)
        used_names = {path.name.casefold() for path in directory.glob("*.md") if path not in targets}
        for note in sorted(notes, key=lambda path: path.name.casefold()):
            title = note_title(note)
            assert title is not None
            counter = 1
            candidate = filename_from_title(title)
            while candidate.casefold() in used_names:
                counter += 1
                candidate = f"{Path(filename_from_title(title)).stem} ({counter}).md"
            if counter > 1:
                suffixes += 1
            used_names.add(candidate.casefold())
            destination = directory / candidate
            if note != destination:
                plan.append((note, destination))

    if dry_run:
        return len(plan), suffixes

    temporary_plan: list[tuple[Path, Path]] = []
    for index, (source, destination) in enumerate(plan, start=1):
        temporary = source.with_name(f".{source.name}.{os.getpid()}.{index}.rename-tmp")
        if temporary.exists():
            raise FileExistsError(f"Temporary rename path already exists: {temporary}")
        source.replace(temporary)
        temporary_plan.append((temporary, destination))
    for temporary, destination in temporary_plan:
        temporary.replace(destination)
    return len(plan), suffixes


def repair_note(
    note: Path,
    assets_dir: Path,
    target_assets_dir: Path,
    *,
    dry_run: bool,
    deduplicate_leading_titles: bool,
    remove_scaffolding: bool,
    remove_raw_records: bool,
    remove_metadata: bool,
    remove_image_metadata: bool,
    remove_node_comments: bool,
    clean_special_tokens: bool,
    repair_remote_images: bool,
) -> tuple[int, int, int, int, int, int, int, int]:
    text = note.read_text(encoding="utf-8")
    replacements: list[tuple[int, int, str, Path]] = []
    if repair_remote_images:
        images = list(REMOTE_IMAGE.finditer(text))
        for index, image in enumerate(images):
            url = image.group("url")
            if "prod-files-secure.s3" not in url:
                continue
            next_start = images[index + 1].start() if index + 1 < len(images) else len(text)
            pointer = ASSET_POINTER.search(text, image.end(), next_start)
            if pointer is None:
                # This can be an ordinary external image, rather than a ChatGPT
                # export asset. Leave it unchanged when running other cleanups.
                continue
            source = find_asset(pointer.group("id"), assets_dir)
            encoded_name = quote(source.name, safe="-._~")
            replacement = f"![{image.group('alt')}]({target_assets_dir.name}/{encoded_name})"
            replacements.append((image.start(), image.end(), replacement, source))

    updated, title_count = (
        remove_leading_title_duplicates(text, note.stem)
        if deduplicate_leading_titles
        else (text, 0)
    )
    updated, scaffolding_count = (
        remove_import_scaffolding(updated) if remove_scaffolding else (updated, 0)
    )
    updated, raw_record_count = (
        remove_raw_conversation_record(updated) if remove_raw_records else (updated, 0)
    )
    updated, metadata_count = (
        remove_message_metadata(updated) if remove_metadata else (updated, 0)
    )
    updated, image_metadata_count = (
        remove_image_asset_metadata(updated) if remove_image_metadata else (updated, 0)
    )
    updated, node_comment_count = (
        remove_node_id_comments(updated) if remove_node_comments else (updated, 0)
    )
    updated, special_token_count = (
        clean_special_chatgpt_tokens(updated) if clean_special_tokens else (updated, 0)
    )
    if not any((replacements, title_count, scaffolding_count, raw_record_count, metadata_count, image_metadata_count, node_comment_count, special_token_count)):
        return 0, 0, 0, 0, 0, 0, 0, 0

    if not dry_run:
        target_assets_dir.mkdir(parents=True, exist_ok=True)
        for _, _, _, source in replacements:
            destination = target_assets_dir / source.name
            if destination.exists():
                if sha256(destination) != sha256(source):
                    raise FileExistsError(f"Refusing to overwrite a different asset: {destination}")
            else:
                shutil.copy2(source, destination)
        updated = text
        for start, end, replacement, _ in reversed(replacements):
            updated = updated[:start] + replacement + updated[end:]
        if title_count:
            updated, removed = remove_leading_title_duplicates(updated, note.stem)
            assert removed == title_count
        if scaffolding_count:
            updated, removed = remove_import_scaffolding(updated)
            assert removed == scaffolding_count
        if raw_record_count:
            updated, removed = remove_raw_conversation_record(updated)
            assert removed == raw_record_count
        if metadata_count:
            updated, removed = remove_message_metadata(updated)
            assert removed == metadata_count
        if image_metadata_count:
            updated, removed = remove_image_asset_metadata(updated)
            assert removed == image_metadata_count
        if node_comment_count:
            updated, removed = remove_node_id_comments(updated)
            assert removed == node_comment_count
        if special_token_count:
            updated, removed = clean_special_chatgpt_tokens(updated)
            assert removed == special_token_count
        temporary = note.with_name(f".{note.name}.{os.getpid()}.tmp")
        temporary.write_text(updated, encoding="utf-8", newline="\n")
        temporary.replace(note)
    return (
        len(replacements),
        title_count,
        scaffolding_count,
        raw_record_count,
        metadata_count,
        image_metadata_count,
        node_comment_count,
        special_token_count,
    )


def repair_notes(
    notes_dir: Path,
    assets_dir: Path,
    target_assets_dir_name: str,
    *,
    dry_run: bool,
    deduplicate_leading_titles: bool = False,
    remove_scaffolding: bool = False,
    remove_raw_records: bool = False,
    remove_metadata: bool = False,
    conversation_manifest: Path | None = None,
    recursive: bool = False,
    remove_image_metadata: bool = False,
    remove_node_comments: bool = False,
    clean_special_tokens: bool = False,
    repair_remote_images: bool = False,
) -> tuple[int, int, int, int, int, int, int, int, int]:
    notes_dir = notes_dir.resolve()
    assets_dir = assets_dir.resolve()
    if not notes_dir.is_dir() or not assets_dir.is_dir():
        raise FileNotFoundError("Both --notes-dir and --assets-dir must be existing directories.")
    target_assets_dir = notes_dir / target_assets_dir_name
    selected_ids = conversation_ids_from_manifest(conversation_manifest) if conversation_manifest else None
    note_paths = notes_dir.rglob("*.md") if recursive else notes_dir.glob("*.md")
    note_count = image_count = title_count = scaffolding_count = raw_record_count = metadata_count = 0
    image_metadata_count = node_comment_count = 0
    special_token_count = 0
    for note in sorted(note_paths):
        if selected_ids is not None and note_conversation_id(note) not in selected_ids:
            continue
        images, titles, scaffolding, raw_records, metadata, image_metadata, node_comments, special_tokens = repair_note(
            note,
            assets_dir,
            target_assets_dir,
            dry_run=dry_run,
            deduplicate_leading_titles=deduplicate_leading_titles,
            remove_scaffolding=remove_scaffolding,
            remove_raw_records=remove_raw_records,
            remove_metadata=remove_metadata,
            remove_image_metadata=remove_image_metadata,
            remove_node_comments=remove_node_comments,
            clean_special_tokens=clean_special_tokens,
            repair_remote_images=repair_remote_images,
        )
        if any((images, titles, scaffolding, raw_records, metadata, image_metadata, node_comments, special_tokens)):
            note_count += 1
            image_count += images
            title_count += titles
            scaffolding_count += scaffolding
            raw_record_count += raw_records
            metadata_count += metadata
            image_metadata_count += image_metadata
            node_comment_count += node_comments
            special_token_count += special_tokens
    return (
        note_count,
        image_count,
        title_count,
        scaffolding_count,
        raw_record_count,
        metadata_count,
        image_metadata_count,
        node_comment_count,
        special_token_count,
    )


def main() -> int:
    args = parse_args()
    notes, images, titles, scaffolding, raw_records, metadata, image_metadata, node_comments, special_tokens = repair_notes(
        args.notes_dir,
        args.assets_dir,
        args.target_assets_dir_name,
        dry_run=args.dry_run,
        deduplicate_leading_titles=args.deduplicate_leading_titles,
        remove_scaffolding=args.remove_import_scaffolding,
        remove_raw_records=args.remove_raw_conversation_records,
        remove_metadata=args.remove_message_metadata,
        conversation_manifest=args.conversation_manifest,
        recursive=args.recursive,
        remove_image_metadata=args.remove_image_asset_metadata,
        remove_node_comments=args.remove_node_id_comments,
        clean_special_tokens=args.clean_special_chatgpt_tokens,
        repair_remote_images=args.repair_remote_images,
    )
    renamed, collision_suffixes = (
        rename_conversation_files(args.notes_dir.resolve(), dry_run=args.dry_run)
        if args.rename_conversation_files
        else (0, 0)
    )
    state = "Would repair" if args.dry_run else "Repaired"
    print(
        f"{state} {images} images, removed {titles} duplicate titles, and removed "
        f"{scaffolding} import labels, {raw_records} raw records, and {metadata} message "
        f"metadata blocks, {image_metadata} image-asset metadata blocks, and {node_comments} "
        f"node-ID comments, and {special_tokens} special tokens in {notes} notes; renamed "
        f"{renamed} files ({collision_suffixes} collision suffixes)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
