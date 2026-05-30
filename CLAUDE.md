<!-- v1 | 2026-05-30 -->
# Project Overview
A local macOS tool that parses Claude Code's JSONL session logs (`~/.claude/projects/`), aggregates token usage and cost across all four token types, and regenerates a self-contained `dashboard.html` on demand. One command, open in browser. No server required.

# Tech Stack
- **Python 3** (stdlib only + optional `rich`) — parser and cost aggregator
- **HTML/CSS/JS** (single self-contained file) — dashboard output
- **Chart.js** (CDN) — charts embedded in HTML
- **JSON** (inline in HTML) — data bridge between parser and dashboard

# Conventions & Standards
- All costs keyed to the `PRICING` dict at the top of `parse_usage.py` — update rates there only
- Projects keyed on full path internally; display name = last 2 path segments (e.g. `work/my-project`)
- Session ID displayed as first 8 chars of JSONL filename; full ID available on hover
- Token fields: always parse all four (`input_tokens`, `output_tokens`, `cache_read_input_tokens`, `cache_creation_input_tokens`)
- Cache savings = what would have been charged without caching; show as both absolute and %
- Date bucketing: weekly granularity for trend chart

# Coding Rules
- `--inspect` flag must be implemented and documented — dumps one parsed record, validates schema, exits cleanly
- Script must exit with a clear error message if expected JSONL fields are missing (no silent failures)
- HTML output must be fully self-contained — no external file dependencies at render time (Chart.js loaded from CDN is fine)
- No message content ever read, stored, or surfaced — token counts only
- Per-turn breakdown included in session drill-down: turn #, model, input, output, cache_read, cache_write, cost per turn

# Testing Requirements
- Test `--inspect` against a real `~/.claude/projects/` JSONL file before building full parser
- Validate all 4 token fields parse correctly and cost totals match manual spot-check
- Test HTML renders correctly in Safari and Chrome (macOS targets)
- Test with empty projects directory (zero sessions) — dashboard should render with empty state, not crash

# What NOT to Do
- Do NOT read or store message content — token counts only
- Do NOT add a server, live polling, or file watcher — regenerate on demand only
- Do NOT use external Python dependencies beyond stdlib (except optional `rich` for terminal output)
- Do NOT key projects on directory name alone — use full path to avoid collisions
- Do NOT hardcode `~/.claude/projects/` without also supporting `--log-dir` override flag

## Session Start
At the start of every session, read TODO.md and docs/architecture.md if they exist.
Print a one-line project status before proceeding.
