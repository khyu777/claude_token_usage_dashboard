<!-- v1 | 2026-05-30 -->
## Phase 1 — Schema Validation
- [ ] Run `--inspect` against a real JSONL file in `~/.claude/projects/`
- [ ] Confirm field names: `input_tokens`, `output_tokens`, `cache_read_input_tokens`, `cache_creation_input_tokens`, `model`, timestamp field
- [ ] Note any unexpected fields worth capturing
- [ ] Document confirmed schema in `docs/architecture.md`

## Phase 2 — Parser & Aggregator
- [ ] Implement `parse_usage.py` with `--inspect` flag
- [ ] Implement `--log-dir` override (default: `~/.claude/projects/`)
- [ ] Parse all 4 token fields per turn per session
- [ ] Aggregate by: project (full path key, 2-segment display name), model, week
- [ ] Calculate cost per turn and per session using `PRICING` dict
- [ ] Calculate cache savings (absolute + %)
- [ ] Output aggregated JSON for HTML consumption
- [ ] Handle edge cases: missing fields, empty files, zero sessions

## Phase 3 — Dashboard HTML
- [ ] Build self-contained `dashboard.html` with embedded JSON
- [ ] Summary bar: total tokens, total cost, cache savings %
- [ ] Projects table: ranked by cost, columns for all 4 token types + cost + cache savings
- [ ] Model breakdown section: Sonnet vs Opus vs Haiku (token + cost split)
- [ ] Weekly trend chart (Chart.js line chart, token burn over time)
- [ ] Session drill-down: expandable per-project, session-level rows (sortable)
- [ ] Per-turn table inside each session row: turn #, model, input, output, cache_read, cache_write, cost
- [ ] Empty state handling (no sessions found)
- [ ] Test in Safari and Chrome

## Phase 4 — Polish & Docs
- [ ] Add `--output` flag to specify HTML output path (default: `./dashboard.html`)
- [ ] Add generation timestamp and log directory path to dashboard footer
- [ ] Write `README.md`: install, usage, how to update pricing
- [ ] Optional: add `rich` progress output during parse

## Backlog
- [ ] `--since` flag to filter by date range
- [ ] CSV export from dashboard
- [ ] Auto-open browser after generation (`open dashboard.html`)

## Done

## Risks
| Risk | Severity | Mitigation |
|---|---|---|
| JSONL schema differs from expected field names | high | Phase 1 --inspect step required before any parsing code |
| Cache token fields absent in older log entries | med | Treat missing fields as 0, not an error; log a warning |
| Projects with identical last-2-segment names | low | Key on full path; collision only affects display label, flag with tooltip |
| Pricing rates go stale | low | Single PRICING dict at top of script with comment linking to Anthropic pricing page |
| Large log directories slow parse | low | No optimization needed until confirmed slow; add progress indicator first |
