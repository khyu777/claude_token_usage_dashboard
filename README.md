# Claude Token Usage Dashboard

A local macOS tool that parses Claude Code's session logs, aggregates token usage and cost, and generates a self-contained `dashboard.html`. One command, open in browser. No server required.

## Requirements

- Python 3.10+
- Claude Code installed (logs at `~/.claude/projects/`)
- No external Python dependencies

## Usage

```bash
python3 parse_usage.py
open dashboard.html
```

### Options

| Flag | Default | Description |
|------|---------|-------------|
| `--output PATH` | `./dashboard.html` | Custom HTML output path |
| `--log-dir PATH` | `~/.claude/projects/` | Override the JSONL log directory |
| `--json` | — | Dump aggregated JSON to stdout instead of generating HTML |
| `--inspect` | — | Print one parsed record to validate schema, then exit |

### Examples

```bash
# Generate dashboard from default log location
python3 parse_usage.py

# Custom output path
python3 parse_usage.py --output ~/Desktop/usage.html

# Override log directory
python3 parse_usage.py --log-dir /path/to/logs

# Validate schema before first run
python3 parse_usage.py --inspect
```

## What it shows

- **Summary** — total tokens, estimated API-equivalent cost, cache savings (absolute + %)
- **Projects** — ranked by cost, with per-token-type breakdown
- **Models** — Opus / Sonnet / Haiku usage split
- **Weekly trend** — token burn and cost over time (Chart.js bar chart)
- **Session drill-down** — per-session rows expandable to per-turn detail (turn #, model, all 4 token types, cost)
- **Cost insights** — automatic tips on cache usage, model mix, and spending trends

## Pricing

API rates are fetched live from the [Anthropic docs](https://platform.claude.com/docs/en/about-claude/pricing) each time you run the script. If the fetch fails, hardcoded fallback rates are used and a warning is printed.

> **Note:** Costs shown are API-equivalent estimates based on published per-token rates. If you use a Claude Pro or Max subscription, your actual bill is a flat monthly fee — the dashboard shows what the same usage would cost at API rates.

The rates badge in the top-right corner of the dashboard shows exactly which rates were used and links to the source.

## Privacy

The script reads only token counts, model names, timestamps, and project paths from the JSONL logs. Message content is never read, stored, or surfaced.
