from __future__ import annotations

import argparse
import logging
from pathlib import Path

from onenote_exporter.chatgpt_exporter import ChatGPTSilverExporter
from onenote_exporter.logging_utils import configure_logging


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line interface for ChatGPT silver exports."""

    parser = argparse.ArgumentParser(
        description="Convert a ChatGPT account export into faithful Markdown records."
    )
    parser.add_argument("source", type=Path, help="Extracted ChatGPT account export directory.")
    parser.add_argument("--output-dir", required=True, type=Path, help="Silver archive directory.")
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Replace files in a previously generated archive.",
    )
    parser.add_argument("--log-level", default="INFO", help="Python logging level.")
    return parser


def main() -> int:
    """Run the ChatGPT export command and return a process exit status."""

    args = build_parser().parse_args()
    configure_logging(args.log_level)
    try:
        summary = ChatGPTSilverExporter(
            args.source,
            args.output_dir,
            overwrite=args.overwrite,
        ).export()
    except Exception:
        logging.getLogger(__name__).exception("ChatGPT conversion failed.")
        return 1
    logging.getLogger(__name__).info("Finished ChatGPT conversion: %s", summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
