from pathlib import Path
from runpy import run_path


CLEANUP_SCRIPT = (
    Path(__file__).resolve().parents[1] / "scripts" / "clean_remaining_sections.py"
)
structural_cleanup = run_path(str(CLEANUP_SCRIPT))["structural_cleanup"]


def test_structural_cleanup_normalizes_onenote_bullets() -> None:
    source = "# Notes\n\n• First item\n\n· Second item\n\n▪ Third item\n\no   Fourth item\n"

    result = structural_cleanup(source, "Notes")

    assert result == (
        "# Notes\n\n- First item\n\n- Second item\n\n- Third item\n\n- Fourth item\n"
    )
