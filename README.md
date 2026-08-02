# OneNote Knowledge Export Pipeline

Phase 1 Python application for exporting Microsoft OneNote notebooks into a portable, AI-friendly archive.

## What it does

- Authenticates with Microsoft Graph using delegated auth for a personal Microsoft account.
- Enumerates notebooks, sections, section groups, and pages.
- Downloads full page HTML content.
- Downloads embedded images and file attachments where OneNote exposes a resource URL.
- Preserves hierarchy in a filesystem archive.
- Converts page content to Markdown and writes page metadata as JSON.
- Rewrites OneNote page links to local Markdown links where a matching exported page can be identified.

## Output layout

```text
knowledge/
    Notebook/
        Section/
            Page.md
            Page.metadata.json
            Page.assets/
                image-001.png
                attachment.pdf
```

Nested section groups are exported as nested folders between notebook and section.

## Microsoft setup

You need an Azure app registration configured for delegated authentication.

1. Create an app registration in Azure.
2. Set supported account types to include personal Microsoft accounts.
3. Add delegated Microsoft Graph permissions:
   - `Notes.Read`
   - `User.Read`
   - `offline_access`
4. Copy the application (client) ID into `.env`.

The exporter uses device code flow, so no client secret is required.

## Quick start

```bash
python -m venv .venv
. .venv/Scripts/activate
pip install -e ".[dev]"
copy .env.example .env
onenote-export --output-dir knowledge
```

You can also run:

```bash
python -m onenote_exporter --output-dir knowledge
```

## Configuration

Configuration is loaded from environment variables and optionally a local `.env` file.

| Variable | Required | Default | Purpose |
| --- | --- | --- | --- |
| `ONENOTE_EXPORTER_CLIENT_ID` | Yes | none | Azure app registration client ID |
| `ONENOTE_EXPORTER_TENANT_ID` | No | `consumers` | Authority tenant. `consumers` is suitable for personal Microsoft accounts |
| `ONENOTE_EXPORTER_OUTPUT_DIR` | No | `knowledge` | Export root |
| `ONENOTE_EXPORTER_TOKEN_CACHE_PATH` | No | `.cache/msal_token_cache.bin` | Persistent MSAL token cache |
| `ONENOTE_EXPORTER_GRAPH_BASE_URL` | No | `https://graph.microsoft.com/v1.0` | Graph API base URL |
| `ONENOTE_EXPORTER_LOG_LEVEL` | No | `INFO` | Logging level |
| `ONENOTE_EXPORTER_TIMEOUT_SECONDS` | No | `60` | HTTP timeout |
| `ONENOTE_EXPORTER_MAX_RETRIES` | No | `5` | Retry count for throttling and transient failures |
| `ONENOTE_EXPORTER_MIN_REQUEST_INTERVAL_SECONDS` | No | `10` | Minimum delay between Graph requests; the default stays below OneNote's per-user hourly limit |
| `ONENOTE_EXPORTER_OVERWRITE` | No | `false` | Replace existing export files |

Exports are written as a normal folder tree containing Markdown pages, metadata JSON,
and downloaded attachments. The resulting folder can be uploaded or synchronised to
Google Drive without running the OneNote download again.

## Architecture

The codebase is split into modules for:

- `auth`: MSAL device code authentication and token cache management
- `graph_client`: Microsoft Graph HTTP client and pagination
- `extractor`: hierarchy discovery for notebooks, section groups, sections, and pages
- `html_parser`: asset discovery from OneNote HTML
- `asset_downloader`: resource download and local HTML rewriting
- `markdown_converter`: internal link rewriting and Markdown conversion
- `filesystem`: safe path planning and hierarchy preservation
- `writer`: Markdown and metadata persistence
- `exporter`: end-to-end orchestration

## Testing

```bash
pytest
```

The test suite focuses on the deterministic parts of the pipeline: HTML parsing, markdown conversion, and file writing.

## ChatGPT silver-layer conversion

An extracted ChatGPT account export can be converted into one readable, lossless Markdown
record per conversation. Binary attachments are restored into a shared asset directory,
alternate response branches are retained, and each Markdown note embeds its exact source
conversation object for forward-compatible preservation.

```bash
chatgpt-export chatgpt-download --output-dir knowledge/ChatGPT --overwrite
```

The raw account export may contain private conversations and account information. Keep it
outside version control; the conventional `chatgpt-download/` directory is ignored by this
repository.
