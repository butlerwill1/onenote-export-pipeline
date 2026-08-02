import json
from pathlib import Path

import pytest

from onenote_exporter.chatgpt_exporter import (
    ChatGPTSilverExporter,
    file_sha256,
    summary_to_dict,
)


def write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value), encoding="utf-8")


def test_silver_exporter_writes_complete_archive(tmp_path: Path) -> None:
    source = tmp_path / "raw"
    output = tmp_path / "silver"
    source.mkdir()
    conversation = {
        "conversation_id": "id-123",
        "id": "id-123",
        "title": "Example/Conversation",
        "create_time": 1_700_000_000,
        "update_time": 1_700_000_001,
        "current_node": "message",
        "mapping": {
            "message": {
                "id": "message",
                "parent": None,
                "message": {
                    "author": {"role": "user"},
                    "content": {
                        "content_type": "multimodal_text",
                        "parts": [
                            {"asset_pointer": "file-service://file-image", "content_type": "image"},
                            "Hello",
                        ],
                    },
                    "create_time": 1_700_000_000,
                    "id": "message",
                    "metadata": {},
                },
            }
        },
    }
    write_json(source / "conversations-000.json", [conversation])
    write_json(source / "conversation_asset_file_names.json", {"file-image.dat": "Photo.png"})
    write_json(source / "user.json", {"email": "private@example.com"})
    (source / "file-image.dat").write_bytes(b"\x89PNG\r\n\x1a\nimage")

    summary = ChatGPTSilverExporter(source, output).export()

    notes = list((output / "conversations").rglob("*.md"))
    assert len(notes) == 1
    assert notes[0].name == "2023-11-14 - Example-Conversation--id-123.md"
    note = notes[0].read_text(encoding="utf-8")
    assert "Hello" in note
    assert "Photo.png" in note
    assert "../../../assets/file-image--Photo.png" in note
    assert str(tmp_path).replace("\\", "/") not in note
    assert '"conversation_id": "id-123"' in note
    assert (output / "assets" / "file-image--Photo.png").read_bytes().startswith(b"\x89PNG")
    assert '"email": "private@example.com"' in (output / "export-metadata.md").read_text(
        encoding="utf-8"
    )
    catalogue = json.loads((output / "conversation-catalog.json").read_text(encoding="utf-8"))
    asset_catalogue = json.loads((output / "asset-catalog.json").read_text(encoding="utf-8"))
    assert catalogue[0]["conversation_id"] == "id-123"
    assert asset_catalogue[0]["sha256"] == file_sha256(output / "assets" / "file-image--Photo.png")
    assert summary_to_dict(summary)["conversations_written"] == 1


def test_silver_exporter_refuses_nonempty_output_without_overwrite(tmp_path: Path) -> None:
    source = tmp_path / "raw"
    output = tmp_path / "silver"
    source.mkdir()
    output.mkdir()
    (output / "existing.txt").write_text("keep", encoding="utf-8")
    write_json(source / "conversations.json", [])

    with pytest.raises(FileExistsError, match="--overwrite"):
        ChatGPTSilverExporter(source, output).export()


def test_file_sha256_streams_file(tmp_path: Path) -> None:
    path = tmp_path / "value.bin"
    path.write_bytes(b"abc")

    assert file_sha256(path, chunk_size=1) == (
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    )
