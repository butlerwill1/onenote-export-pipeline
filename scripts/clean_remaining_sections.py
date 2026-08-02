from __future__ import annotations

import argparse
import hashlib
import re
import shutil
from pathlib import Path
from urllib.parse import unquote


IMAGE_PATTERN = re.compile(r"!\[(?P<alt>[\s\S]*?)\]\((?P<path>[^)]+)\)")
REWRITTEN_IMAGE_PATTERN = re.compile(r"(!\[[^\]\n]*\]\(<[^>\n]+>\))")
MOJIBAKE_MARKERS = ("Ã", "Â", "â€", "â†", "ï¿", "�")
SENSITIVE_LABEL = (
    r"password|passphrase|secret(?:access)?key|api[ _-]?key|access[ _-]?token|"
    r"bot token|gmail(?:\\?_)?password|account number|sort code|"
    r"national insurance(?: number)?|national insurance \(ni\)|passport number|connection string"
)
SENSITIVE_VALUE = re.compile(
    rf"(?i)(?P<label>{SENSITIVE_LABEL})[\"']?\s*(?:\\?[=:]|\bis\b)\s*.+$"
)
SENSITIVE_LINE = re.compile(
    rf"(?i)^\s*(?:[-*+]\s+|#+\s+)?(?P<label>{SENSITIVE_LABEL})\s+.+$"
)
SENSITIVE_ASSIGNMENT = re.compile(
    r"(?i)^\s*(?:#+\s+)?(?P<label>[A-Za-z0-9_\\ -]*(?:api(?:\\?_)?key|token|"
    r"pass(?:word)?|secret|conn(?:\\?_)?string)[A-Za-z0-9_\\ -]*)\s*=\s*.+$"
)
TOKEN_PATTERNS = (
    re.compile(r"ghp(?:\\?_)[A-Za-z0-9]{20,}"),
    re.compile(r"sk(?:\\?-|-)[A-Za-z0-9]{20,}"),
    re.compile(r"sk(?:\\?-|-)or(?:\\?-|-)v1(?:\\?-|-)[A-Za-z0-9_-]{20,}"),
    re.compile(r"lsv2(?:\\?_)[A-Za-z0-9_\\-]{20,}"),
    re.compile(r"\b\d{8,10}:[A-Za-z0-9_\\-]{25,}\b"),
    re.compile(r"(?i)(mongodb(?:\+srv)?://[^:\s]+:)[^@\s]+(@)"),
)


def repair_text(value: str) -> str:
    current = value.replace("\ufeff", "").replace("\u00a0", " ")
    for _ in range(2):
        before = sum(current.count(marker) for marker in MOJIBAKE_MARKERS)
        try:
            candidate = current.encode("cp1252").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            break
        after = sum(candidate.count(marker) for marker in MOJIBAKE_MARKERS)
        if after >= before:
            break
        current = candidate
    return current


def redact_line(line: str) -> str:
    cleaned = line
    for pattern in TOKEN_PATTERNS:
        if pattern.groups == 2:
            cleaned = pattern.sub(r"\1[REDACTED]\2", cleaned)
        else:
            cleaned = pattern.sub("[REDACTED]", cleaned)
    sensitive = (
        SENSITIVE_VALUE.search(cleaned)
        or SENSITIVE_LINE.search(cleaned)
        or SENSITIVE_ASSIGNMENT.search(cleaned)
    )
    if sensitive:
        return sensitive.group("label").replace("\\_", "_") + ": [REDACTED]"
    if re.search(r"(?i)secretaccesskey", cleaned):
        return "SecretAccessKey: [REDACTED]"
    return cleaned


def image_extension(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return ".webp"
    if data.startswith((b"II*\x00", b"MM\x00*")):
        return ".tiff"
    if data.startswith(b"BM"):
        return ".bmp"
    return None


def clean_caption(value: str, number: int) -> str:
    caption = repair_text(value)
    caption = re.sub(r"(?i)^\s*(?:Machine generated alternative text:|Image result for)\s*", "", caption)
    caption = re.sub(r"\S+\.assets[/\\]\S+", "", caption)
    caption = re.sub(r"\$value(?:-\d+)?\.bin", "", caption)
    caption = re.sub(r"[\r\n\t]+", " ", caption)
    caption = re.sub(r"\s{2,}", " ", caption).strip(" -:[]()")
    if not caption:
        caption = f"Image {number} from the original OneNote page"
    if len(caption) > 180:
        caption = caption[:177].rstrip() + "..."
    return caption.replace("<", "").replace(">", "")


def rewrite_images(text: str, source_note: Path, output_section: Path) -> tuple[str, int]:
    image_number = 0
    hash_to_name: dict[str, str] = {}

    def replace(match: re.Match[str]) -> str:
        nonlocal image_number
        raw_relative = unquote(match.group("path").strip("<> ")).replace("/", "\\")
        source_asset = source_note.parent / raw_relative
        if not source_asset.is_file():
            return ""
        data = source_asset.read_bytes()
        extension = image_extension(data)
        if extension is None:
            return ""
        image_number += 1
        asset_directory_name = f"{source_note.stem}.assets"
        asset_directory = output_section / asset_directory_name
        asset_directory.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256(data).hexdigest()
        filename = hash_to_name.get(digest)
        if filename is None:
            filename = f"image-{len(hash_to_name) + 1:02d}{extension}"
            (asset_directory / filename).write_bytes(data)
            hash_to_name[digest] = filename
        caption = clean_caption(match.group("alt"), image_number)
        return f"![{caption}](<{asset_directory_name}/{filename}>)"

    rewritten = IMAGE_PATTERN.sub(replace, text)
    rewritten = REWRITTEN_IMAGE_PATTERN.sub(r"\n\n\1\n\n", rewritten)
    return rewritten, image_number


def structural_cleanup(text: str, title: str) -> str:
    text = repair_text(text).replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+\n", "\n", text)
    raw_lines = text.splitlines()
    output: list[str] = []
    in_code = False
    seen_title = False

    for index, raw in enumerate(raw_lines):
        line = raw.replace("\t", "  ").rstrip()
        stripped = line.strip()
        if stripped.startswith("```"):
            in_code = not in_code
            output.append(line)
            continue
        if not in_code:
            line = redact_line(line)
            line = re.sub(r"^\s*[•·▪◦‣]\s*", "- ", line)
            line = re.sub(r"^\s*[oO]\s{2,}", "- ", line)
            stripped = line.strip()
            if re.fullmatch(r"[-*+]\s*", stripped):
                continue
            if re.fullmatch(r"[A-Za-z]", stripped) and stripped.casefold() not in {"a", "i"}:
                continue
            if stripped.casefold() == f"# {title}".casefold():
                if seen_title:
                    continue
                seen_title = True
                output.append(f"# {title}")
                continue
            if stripped.startswith("# ") and not seen_title:
                seen_title = True
                output.append(f"# {title}")
                continue
            line = re.sub(r"^\s*[-*+]\s+[-*+]\s+", "- ", line)
            line = re.sub(r"\\([=+\-])", r"\1", line)
            line = line.replace("ï¿¼", "").replace("￼", "")
            stripped = line.strip()
            next_nonblank = ""
            for later in raw_lines[index + 1 :]:
                if later.strip():
                    next_nonblank = later.strip()
                    break
            if (
                stripped
                and not stripped.startswith(("#", "-", "*", "+", ">", "|", "[", "<", "!", "```"))
                and len(stripped) <= 70
                and not stripped.endswith((".", ",", ";", "?", "!", ")"))
                and (
                    next_nonblank.startswith(("- ", "* ", "+ "))
                    or stripped.rstrip(":").istitle()
                    or stripped.rstrip(":").isupper()
                )
                and (not output or not output[-1].strip())
            ):
                line = "## " + stripped.rstrip(":")
        if output and line.strip() and output[-1].strip().casefold() == line.strip().casefold():
            continue
        output.append(line)

    if not seen_title:
        output.insert(0, f"# {title}")
        output.insert(1, "")
    cleaned = "\n".join(output)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip() + "\n"
    return cleaned


def clean_section(source_section: Path, output_section: Path) -> tuple[int, int]:
    output_section.mkdir(parents=True, exist_ok=True)
    note_count = 0
    image_count = 0
    for source_note in sorted(source_section.glob("*.md")):
        text = source_note.read_text(encoding="utf-8")
        text, images = rewrite_images(text, source_note, output_section)
        text = structural_cleanup(text, source_note.stem)
        (output_section / source_note.name).write_text(text, encoding="utf-8", newline="\n")
        note_count += 1
        image_count += images
    readme = (
        f"# {source_section.name}: cleaned notes\n\n"
        f"This directory contains cleaned versions of all {note_count} notes in the "
        "section. Original files remain unchanged under `knowledge`.\n\n"
        "The cleanup repairs encoding and extraction artefacts, removes empty and duplicate "
        "fragments, improves lightweight heading structure, redacts credential values, and "
        f"preserves {image_count} inline image placements.\n"
    )
    (output_section / "README.md").write_text(readme, encoding="utf-8", newline="\n")
    return note_count, image_count


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--sections", nargs="+", required=True)
    args = parser.parse_args()
    for section in args.sections:
        notes, images = clean_section(
            args.source_root / section,
            args.output_root / section,
        )
        print(f"{section}: {notes} notes, {images} inline images")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
