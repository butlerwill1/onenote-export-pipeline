import json
from pathlib import Path

import pytest

from onenote_exporter.chatgpt_reader import (
    ChatGPTExportReader,
    detect_media_type,
    unique_name,
)


def write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value), encoding="utf-8")


def conversation(conversation_id: str) -> dict[str, object]:
    return {"id": conversation_id, "conversation_id": conversation_id, "mapping": {}}


def test_conversation_shards_are_sorted_numerically(tmp_path: Path) -> None:
    write_json(tmp_path / "conversations-010.json", [conversation("ten")])
    write_json(tmp_path / "conversations-002.json", [conversation("two")])

    reader = ChatGPTExportReader(tmp_path)

    assert [path.name for path in reader.conversation_shards()] == [
        "conversations-002.json",
        "conversations-010.json",
    ]
    assert [item.conversation_id for item in reader.iter_conversations()] == ["two", "ten"]


def test_reader_supports_unsharded_conversations_file(tmp_path: Path) -> None:
    write_json(tmp_path / "conversations.json", [conversation("only")])

    assert [item.conversation_id for item in ChatGPTExportReader(tmp_path).iter_conversations()] == [
        "only"
    ]


def test_reader_rejects_duplicate_conversation_ids(tmp_path: Path) -> None:
    write_json(
        tmp_path / "conversations-000.json",
        [conversation("duplicate"), conversation("duplicate")],
    )

    with pytest.raises(ValueError, match="Duplicate conversation ID"):
        list(ChatGPTExportReader(tmp_path).iter_conversations())


def test_reader_rejects_invalid_json(tmp_path: Path) -> None:
    (tmp_path / "conversations-000.json").write_text("not JSON", encoding="utf-8")

    with pytest.raises(ValueError, match="Invalid JSON"):
        list(ChatGPTExportReader(tmp_path).iter_conversations())


@pytest.mark.parametrize(
    ("header", "expected_type", "expected_extension"),
    [
        (b"\x89PNG\r\n\x1a\nmore", "image/png", ".png"),
        (b"\xff\xd8\xffmore", "image/jpeg", ".jpg"),
        (b"%PDF-1.7", "application/pdf", ".pdf"),
        (b"RIFF\x00\x00\x00\x00WAVE", "audio/wav", ".wav"),
        (b"PK\x03\x04more", "application/zip", ".zip"),
    ],
)
def test_detect_media_type_uses_binary_signatures(
    tmp_path: Path,
    header: bytes,
    expected_type: str,
    expected_extension: str,
) -> None:
    path = tmp_path / "opaque.dat"
    path.write_bytes(header)

    assert detect_media_type(path) == (expected_type, expected_extension)


def test_read_assets_restores_names_and_infers_unmapped_extensions(tmp_path: Path) -> None:
    write_json(tmp_path / "conversations-000.json", [])
    write_json(
        tmp_path / "conversation_asset_file_names.json",
        {"file-known.dat": "My screenshot.jpeg"},
    )
    (tmp_path / "file-known.dat").write_bytes(b"\xff\xd8\xffimage")
    (tmp_path / "file-unknown.dat").write_bytes(b"\x89PNG\r\n\x1a\nimage")

    assets = ChatGPTExportReader(tmp_path).read_assets()

    assert assets[0].original_name == "My screenshot.jpeg"
    assert assets[0].output_name == "file-known--My screenshot.jpeg"
    assert assets[1].output_name == "file-unknown--file-unknown.png"


def test_unique_name_is_case_insensitive() -> None:
    assert unique_name("File.png", {"file.png"}) == "File-2.png"
