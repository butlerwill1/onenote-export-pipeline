from pathlib import Path

from onenote_exporter.chatgpt_models import ChatGPTAsset, ChatGPTConversation
from onenote_exporter.chatgpt_renderer import (
    ChatGPTMarkdownRenderer,
    format_timestamp,
    normalized_epoch_seconds,
    pointer_candidate,
)


def message(role: str, text: str, timestamp: float, **metadata: object) -> dict[str, object]:
    return {
        "author": {"role": role, "name": None},
        "content": {"content_type": "text", "parts": [text]},
        "create_time": timestamp,
        "id": f"message-{timestamp}",
        "metadata": metadata,
    }


def test_primary_path_follows_parent_links_and_excludes_branch() -> None:
    mapping = {
        "root": {"id": "root", "parent": None, "message": None},
        "user": {"id": "user", "parent": "root", "message": message("user", "Q", 1)},
        "old": {"id": "old", "parent": "user", "message": message("assistant", "Old", 2)},
        "new": {"id": "new", "parent": "user", "message": message("assistant", "New", 3)},
    }

    assert ChatGPTMarkdownRenderer.primary_path(mapping, "new") == ["root", "user", "new"]


def test_render_conversation_includes_selected_branch_alternatives_metadata_and_raw_json(
    tmp_path: Path,
) -> None:
    data = {
        "conversation_id": "conversation-1",
        "id": "conversation-1",
        "title": "A # heading",
        "create_time": 1,
        "update_time": 3,
        "current_node": "new",
        "mapping": {
            "root": {"id": "root", "parent": None, "message": None},
            "user": {"id": "user", "parent": "root", "message": message("user", "Question", 1)},
            "old": {"id": "old", "parent": "user", "message": message("assistant", "Old", 2)},
            "new": {
                "id": "new",
                "parent": "user",
                "message": message("assistant", "Selected", 3, model_slug="test-model"),
            },
        },
    }
    record = ChatGPTConversation(data, "conversations-000.json", 0)

    rendered, referenced, unresolved, counts = ChatGPTMarkdownRenderer([]).render_conversation(
        record,
        tmp_path / "conversations" / "note.md",
        tmp_path / "assets",
    )

    assert "# A \\# heading" in rendered
    assert rendered.index("\nQuestion\n") < rendered.index("\nSelected\n") < rendered.index("\nOld\n")
    assert "## Alternative and unselected nodes" in rendered
    assert "Message metadata" in rendered
    assert '"model_slug": "test-model"' in rendered
    assert "## Raw conversation record" in rendered
    assert '"current_node": "new"' in rendered
    assert referenced == set()
    assert unresolved == set()
    assert counts == {"text": 3}


def test_multimodal_asset_is_linked_and_structural_metadata_is_preserved(tmp_path: Path) -> None:
    source = tmp_path / "file-image.dat"
    source.write_bytes(b"image")
    asset = ChatGPTAsset(source, "file-image--picture.png", "picture.png", "image/png", 5)
    renderer = ChatGPTMarkdownRenderer([asset])
    content = {
        "content_type": "multimodal_text",
        "parts": [
            {
                "content_type": "image_asset_pointer",
                "asset_pointer": "file-service://file-image",
                "width": 100,
            },
            "Please inspect this.",
        ],
    }

    rendered = "\n".join(renderer.render_content(content, Path("../../assets")))

    assert "![picture.png](../../assets/file-image--picture.png)" in rendered
    assert '"asset_pointer": "file-service://file-image"' in rendered
    assert "Please inspect this." in rendered


def test_unknown_content_type_falls_back_to_json() -> None:
    rendered = "\n".join(
        ChatGPTMarkdownRenderer([]).render_content(
            {"content_type": "future_type", "future_field": {"answer": 42}},
            Path("assets"),
        )
    )

    assert "Unsupported content type" in rendered
    assert '"answer": 42' in rendered


def test_find_referenced_assets_reports_missing_local_pointer(tmp_path: Path) -> None:
    source = tmp_path / "file-known.dat"
    source.write_bytes(b"known")
    asset = ChatGPTAsset(source, "known.png", "known.png", "image/png", 5)
    renderer = ChatGPTMarkdownRenderer([asset])

    resolved, unresolved = renderer.find_referenced_assets(
        {
            "one": "file-service://file-known",
            "two": "sediment://file-missing",
            "remote": "https://example.com/file-image",
        }
    )

    assert resolved == {"file-known.dat"}
    assert unresolved == {"sediment://file-missing"}


def test_pointer_candidate_and_timestamp_helpers() -> None:
    assert pointer_candidate("file-service://file-abc") == "file-abc"
    assert pointer_candidate("sediment://file_123") == "file_123"
    assert pointer_candidate("sandbox:/mnt/data/report.pdf") == "report.pdf"
    assert pointer_candidate("https://example.com/file-abc") is None
    assert format_timestamp(0) == "1970-01-01T00:00:00Z"
    assert format_timestamp(1_749_230_363_639) == "2025-06-06T17:19:23.639000Z"
    assert normalized_epoch_seconds(float("inf")) is None
