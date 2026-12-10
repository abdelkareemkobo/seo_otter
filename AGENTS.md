# AGENTS.md — seootter v2

Pure Python 3.12+ SEO intelligence CLI and MCP server (`src/seootter/`). No `nbdev` notebooks; edit `src/seootter/` directly.

## Dev workflow

```sh
uv sync --extra dev
uv run ruff check src tests
uv run pytest -v
uv tool install --reinstall --editable .
```

## Architecture

| Path | Responsibility |
| :--- | :--- |
| `src/seootter/config.py` | Safe DB/credential resolution (`SEOOTTER_*` env vars, never trusts cwd token paths) |
| `src/seootter/db.py` | Zero-ORM `sqlite3` repository compatible with v1/v2 `seo.db` + read-only SQL engine |
| `src/seootter/adapters/` | `SiteSource`/`SiteWriter` protocols (`seootter.adapters` entry points) + built-in `WebSource` |
| `src/seootter/providers/` | `GSCProvider` (OAuth JSON / Service Account, `scope=generativeAi`, `type=webMultimodal`), `BingWebmasterProvider`, `IndexNowClient`, `PageSpeedProvider` |
| `src/seootter/analysis/` | `search.py`, `gaps.py`, `audit.py`, `brief.py`, `geo.py`, `digest.py`, `links.py` |
| `src/seootter/cli.py` | Single Typer CLI (`seootter <command>`) |
| `src/seootter/mcp_server.py` | Strictly read-only FastMCP/MCPServer (`seootter mcp`, compact `{columns, rows}`) |

## Rules & invariants

- Keep core dependencies minimal (~10 packages, no heavy ML/LLM libraries).
- Keep `seootter mcp` strictly read-only (`interactive=False` for auth, no IndexNow or store mutations).
- External CMS/store writers (`seootter-wuilt`, `seootter-markdown`) live in separate repos and plug in via `[project.entry-points."seootter.adapters"]` with dry-run diff by default (`--apply` to mutate).
