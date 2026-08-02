import json
from pathlib import Path
from unittest.mock import Mock

from notion_uploader.sync import (
    ImageReference,
    MarkdownToNotion,
    NotionDirectorySync,
)


def test_markdown_parser_preserves_image_position_and_formatting(tmp_path: Path):
    assets = tmp_path / "Note.assets"
    assets.mkdir()
    image = assets / "image-01.png"
    image.write_bytes(b"image")
    note = tmp_path / "Note.md"
    note.write_text(
        "# Note\n\n## Summary\n\nA **bold** idea.\n\n"
        "![A useful diagram](<Note.assets/image-01.png>)\n\n- Final point\n",
        encoding="utf-8",
    )

    items = MarkdownToNotion(tmp_path).parse(note)

    assert items[0]["type"] == "heading_2"
    assert items[1]["paragraph"]["rich_text"][1]["annotations"]["bold"] is True
    assert isinstance(items[2], ImageReference)
    assert items[2].path == image.resolve()
    assert items[3]["type"] == "bulleted_list_item"


def test_markdown_parser_converts_checklists_to_notion_todos(tmp_path: Path):
    note = tmp_path / "London.md"
    note.write_text(
        "# London\n\n- [ ] Visit a museum\n- [x] Booked activity\n",
        encoding="utf-8",
    )

    items = MarkdownToNotion(tmp_path).parse(note)

    assert items[0]["type"] == "to_do"
    assert items[0]["to_do"]["checked"] is False
    assert items[1]["type"] == "to_do"
    assert items[1]["to_do"]["checked"] is True


def test_markdown_parser_preserves_nested_lists_across_blank_lines(tmp_path: Path):
    note = tmp_path / "Databricks.md"
    note.write_text(
        "# Databricks\n\n"
        "- Delta Lake\n\n"
        "  - ACID transactions\n\n"
        "    - Atomicity\n\n"
        "      - Deeper detail is capped at the supported depth\n\n"
        "- Unity Catalog\n",
        encoding="utf-8",
    )

    items = MarkdownToNotion(tmp_path).parse(note)

    assert len(items) == 2
    delta = items[0]["bulleted_list_item"]
    acid = delta["children"][0]["bulleted_list_item"]
    assert acid["rich_text"][0]["text"]["content"] == "ACID transactions"
    assert len(acid["children"]) == 2
    assert (
        acid["children"][0]["bulleted_list_item"]["rich_text"][0]["text"]["content"]
        == "Atomicity"
    )
    assert (
        acid["children"][1]["bulleted_list_item"]["rich_text"][0]["text"]["content"]
        == "Deeper detail is capped at the supported depth"
    )
    assert (
        items[1]["bulleted_list_item"]["rich_text"][0]["text"]["content"]
        == "Unity Catalog"
    )


def test_markdown_parser_converts_markdown_tables_to_notion_tables(tmp_path: Path):
    note = tmp_path / "Databricks.md"
    note.write_text(
        "# Databricks\n\n"
        "| Command | Purpose |\n"
        "| --- | --- |\n"
        "| OPTIMIZE | Compact files |\n"
        "| VACUUM | Remove old files |\n",
        encoding="utf-8",
    )

    items = MarkdownToNotion(tmp_path).parse(note)

    assert len(items) == 1
    table = items[0]["table"]
    assert table["table_width"] == 2
    assert table["has_column_header"] is True
    assert len(table["children"]) == 3
    assert (
        table["children"][1]["table_row"]["cells"][0][0]["text"]["content"]
        == "OPTIMIZE"
    )


def test_markdown_parser_splits_tables_over_notion_row_limit(tmp_path: Path):
    note = tmp_path / "French.md"
    rows = "".join(f"| term {index} | meaning {index} |\n" for index in range(102))
    note.write_text(
        "# French\n\n| Term | Meaning |\n| --- | --- |\n" + rows,
        encoding="utf-8",
    )

    items = MarkdownToNotion(tmp_path).parse(note)

    assert len(items) == 2
    assert len(items[0]["table"]["children"]) == 100
    assert len(items[1]["table"]["children"]) == 4
    assert (
        items[1]["table"]["children"][0]["table_row"]["cells"][0][0]["text"]["content"]
        == "Term"
    )


def test_markdown_parser_removes_extraction_escape_characters(tmp_path: Path):
    note = tmp_path / "Databricks.md"
    note.write_text(
        "# Databricks\n\n"
        "Use sales\\_bronze when CPU is \\> 80% and return \\[1,2,3\\].\n\n"
        "```\nSELECT sales\\_bronze WHERE utilisation \\> 80\n```\n",
        encoding="utf-8",
    )

    items = MarkdownToNotion(tmp_path).parse(note)

    paragraph_text = "".join(
        item["text"]["content"]
        for item in items[0]["paragraph"]["rich_text"]
    )
    assert paragraph_text == "Use sales_bronze when CPU is > 80% and return [1,2,3]."
    assert (
        items[1]["code"]["rich_text"][0]["text"]["content"]
        == "SELECT sales_bronze WHERE utilisation > 80"
    )


def test_plan_is_idempotent_when_manifest_fingerprint_matches(tmp_path: Path):
    note = tmp_path / "Note.md"
    note.write_text("# Note\n\nContent\n", encoding="utf-8")
    state_path = tmp_path / "state.json"
    client = Mock()
    sync = NotionDirectorySync(
        client,
        source_dir=tmp_path,
        parent_page_id="parent",
        state_path=state_path,
        section_title="Psychology",
    )
    fingerprint = sync._fingerprint(note)
    state_path.write_text(
        json.dumps(
            {
                "version": 1,
                "section_page_id": "section",
                "pages": {
                    "Note.md": {"page_id": "page", "fingerprint": fingerprint}
                },
            }
        ),
        encoding="utf-8",
    )

    plan = sync.plan()

    assert plan.create_section is False
    assert plan.unchanged_notes == ("Note",)
    assert plan.create_notes == ()
    assert plan.update_notes == ()
    assert plan.image_references == 0


def test_apply_uploads_local_image_and_records_page_id(tmp_path: Path):
    assets = tmp_path / "Note.assets"
    assets.mkdir()
    image = assets / "image.png"
    image.write_bytes(b"image")
    note = tmp_path / "Note.md"
    note.write_text(
        "# Note\n\nBefore\n\n![Diagram](<Note.assets/image.png>)\n",
        encoding="utf-8",
    )
    state_path = tmp_path / "state.json"
    client = Mock()
    client.create_child_page.side_effect = [{"id": "section"}, {"id": "note"}]
    client.upload_file.return_value = "upload"
    sync = NotionDirectorySync(
        client,
        source_dir=tmp_path,
        parent_page_id="parent",
        state_path=state_path,
        section_title="Psychology",
    )

    sync.apply()

    client.upload_file.assert_called_once_with(image.resolve())
    blocks = client.append_blocks.call_args.args[1]
    assert blocks[1]["image"]["file_upload"]["id"] == "upload"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["section_page_id"] == "section"
    assert state["pages"]["Note.md"]["page_id"] == "note"


def test_plan_reports_images_that_will_be_uploaded(tmp_path: Path):
    assets = tmp_path / "Note.assets"
    assets.mkdir()
    image = assets / "image.png"
    image.write_bytes(b"123456")
    (tmp_path / "Note.md").write_text(
        "# Note\n\n![Diagram](<Note.assets/image.png>)\n", encoding="utf-8"
    )
    sync = NotionDirectorySync(
        Mock(),
        source_dir=tmp_path,
        parent_page_id="parent",
        state_path=tmp_path / "state.json",
    )

    plan = sync.plan()

    assert plan.image_references == 1
    assert plan.image_bytes == 6
    assert plan.largest_image_bytes == 6
