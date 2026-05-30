<!-- v1 | 2026-05-30 -->
# Architecture — Claude Token Usage Dashboard

## Problem
Claude Code sessions accumulate token usage silently. Without visibility into which projects and models are consuming the most tokens (and cost), it's hard to optimize session design, catch expensive patterns, or understand how close you are to context limits. This tool surfaces that data from existing local logs with no API calls or external services.

## Stack Decision

| Stack | Fits because | Doesn't fit if | Migrate cost |
|---|---|---|---|
| Python 3 + stdlib | Zero dependencies, ships with macOS, fast enough for local log parsing | Log volume grows to millions of lines (unlikely) | low |
| Single HTML file + Chart.js CDN | No server needed, works offline after first load, easy to share or archive | Needed real-time updates or user auth | low |
| Embedded JSON in HTML | Self-contained, no fetch() required, opens directly from filesystem | Dataset exceeds ~5MB (would slow page load) | low |

**Chosen:** Python 3 parser → embedded JSON → self-contained HTML. Simplest possible path for a local personal tool with no infra.

## Directory Structure
```
claude-token-dashboard/
├── CLAUDE.md
├── TODO.md
├── README.md                  # usage, pricing update instructions
├── parse_usage.py             # main script
├── dashboard.html             # generated output (gitignore or commit as snapshot)
└── docs/
    └── architecture.md
```

## Data Flow

```
~/.claude/projects/
  └── <encoded-path>/
        └── <session-id>.jsonl     # one file per session
              └── lines: JSON objects, one per turn

          ↓  parse_usage.py

For each .jsonl file:
  - Extract: model, timestamp, input_tokens, output_tokens,
             cache_read_input_tokens, cache_creation_input_tokens
  - Calculate: cost per turn (all 4 fields × model rates)
  - Aggregate: by project (full path key), by model, by week

          ↓  aggregated data structure

{
  "generated_at": "ISO timestamp",
  "log_dir": "/path/used",
  "pricing": { ... },           // rates used, for display
  "summary": {
    "total_input": N,
    "total_output": N,
    "total_cache_read": N,
    "total_cache_creation": N,
    "total_cost": N,
    "cache_savings": N,
    "cache_savings_pct": N
  },
  "projects": [ ... ],          // ranked by cost
  "models": [ ... ],            // breakdown by model
  "weeks": [ ... ],             // weekly buckets for trend chart
  "sessions": [ ... ]           // session-level rows with per-turn arrays
}

          ↓  injected as inline <script> into dashboard.html template

          ↓  Chart.js + vanilla JS renders:
               - Summary bar
               - Projects table (sortable)
               - Model breakdown
               - Weekly trend chart
               - Session drill-down (expandable → per-turn table)
```

## Token Cost Model

Four token types, each billed differently:

| Field | Billing rate | Notes |
|---|---|---|
| `input_tokens` | Full input price | Standard prompt tokens |
| `output_tokens` | Full output price | Generated tokens |
| `cache_read_input_tokens` | ~10% of input price | Cache hit — significant savings |
| `cache_creation_input_tokens` | ~125% of input price | Cache write — costs slightly more |

Cache savings calculated as: `cache_read_input_tokens × (full_input_rate - cache_read_rate)`

All rates stored in `PRICING` dict at top of `parse_usage.py`:
```python
PRICING = {
    "claude-sonnet-4-5": {
        "input": 3.00,           # per million tokens
        "output": 15.00,
        "cache_read": 0.30,
        "cache_creation": 3.75,
    },
    # ... other models
    # Source: https://www.anthropic.com/pricing
}
```

## Dashboard UI Structure

```
┌─────────────────────────────────────────────┐
│  SUMMARY BAR                                │
│  Total cost | Total tokens | Cache savings  │
├─────────────────────────────────────────────┤
│  PROJECTS TABLE (ranked by cost)            │
│  Project | Input | Output | Cache | Cost    │
│  ▶ work/project-a    ...                    │
│    └─ SESSION TABLE (expanded)              │
│       Session | Date | Model | ... | Cost   │
│       ▶ abc12345  ...                       │
│         └─ TURN TABLE                       │
│            Turn | Model | In | Out | $ |    │
├─────────────────────────────────────────────┤
│  MODEL BREAKDOWN                            │
│  Sonnet / Opus / Haiku — tokens + cost      │
├─────────────────────────────────────────────┤
│  WEEKLY TREND CHART (Chart.js line)         │
│  Token burn over time                       │
└─────────────────────────────────────────────┘
│  Generated: <timestamp> | Source: <path>    │
```

## Key Decisions

- **Full path as project key, 2-segment display name** — prevents collisions between identically-named directories in different locations while keeping the UI readable
- **Per-turn data kept in sessions array, not aggregated away** — enables the drill-down table without a second parse pass
- **JSON embedded inline in HTML** — avoids fetch() and CORS issues when opening the file directly from the filesystem (`file://`)
- **No content ever read** — parser only accesses usage metadata fields; message role/content fields are skipped entirely
- **`--inspect` as first-run gate** — Claude Code's JSONL schema is undocumented; validating against a real file before building the full parser prevents silent failures

## Open Questions

- Exact field name for timestamp in JSONL turns (likely `created_at` or `timestamp` — confirm in Phase 1)
- Whether the encoded project directory name in `~/.claude/projects/` is reversible to the original path, or if we need to parse a metadata file inside each project directory
- Whether older sessions (pre-caching) have missing cache fields or zero values — affects whether to warn or silently treat as 0
