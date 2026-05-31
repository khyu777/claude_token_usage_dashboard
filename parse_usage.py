#!/usr/bin/env python3
"""
parse_usage.py — Claude Code token usage parser + dashboard generator

Usage:
  python parse_usage.py                      # generate ./dashboard.html
  python parse_usage.py --output path.html   # custom HTML output path
  python parse_usage.py --json               # dump aggregated JSON to stdout
  python parse_usage.py --inspect            # schema discovery, exits after first record
  python parse_usage.py --log-dir /path      # override default ~/.claude/projects/
"""

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

# Injected blocks to strip from user message text before treating as a real prompt.
# Claude Code injects these via hooks; the user's actual words come after.
_STRIP_XML = re.compile(
    r'<[a-z][a-z0-9_-]*(?:\s[^>]*)?>.*?</[a-z][a-z0-9_-]*>',
    re.DOTALL | re.IGNORECASE,
)
# Bracketed system messages that occupy a full line, e.g. [Request interrupted by user]
_STRIP_BRACKETED = re.compile(r'^\[.*?\]\s*$', re.MULTILINE)

PRICING_DOCS_URL = "https://platform.claude.com/docs/en/about-claude/pricing"

# Fallback hardcoded rates (per million tokens). Used if live fetch fails.
# Source: https://claude.com/pricing#api
_PRICING_FALLBACK: dict[str, dict[str, float]] = {
    "claude-opus-4-8":          {"input": 5.00,  "output": 25.00, "cache_read": 0.50, "cache_creation": 6.25},
    "claude-opus-4-7":          {"input": 5.00,  "output": 25.00, "cache_read": 0.50, "cache_creation": 6.25},
    "claude-opus-4-6":          {"input": 5.00,  "output": 25.00, "cache_read": 0.50, "cache_creation": 6.25},
    "claude-sonnet-4-6":        {"input": 3.00,  "output": 15.00, "cache_read": 0.30, "cache_creation": 3.75},
    "claude-haiku-4-5-20251001":{"input": 1.00,  "output":  5.00, "cache_read": 0.10, "cache_creation": 1.25},
}

# Maps substrings (lowercased) found in the pricing table's model column → API IDs
_MODEL_KEY_TO_IDS: dict[str, list[str]] = {
    "opus 4.8":   ["claude-opus-4-8"],
    "nextopus":   ["claude-opus-4-8"],
    "opus 4.7":   ["claude-opus-4-7"],
    "opus 4.6":   ["claude-opus-4-6"],
    "sonnet 4.6": ["claude-sonnet-4-6"],
    "sonnet 4.5": ["claude-sonnet-4-5-20250929"],
    "haiku 4.5":  ["claude-haiku-4-5-20251001"],
}


def _fetch_pricing_live() -> tuple[dict, bool]:
    """Fetch current rates from the Anthropic docs page.

    Returns (pricing_dict, live) where live=False means we fell back to hardcoded values.
    Column order in the pricing table:
      [0] Model  [1] Base Input  [2] 5m Cache Write  [3] 1h Cache Write  [4] Cache Read  [5] Output
    """
    import urllib.request

    try:
        req = urllib.request.Request(
            PRICING_DOCS_URL,
            headers={"User-Agent": "Mozilla/5.0 (compatible; token-usage-dashboard)"},
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            html = resp.read().decode("utf-8", errors="replace")
    except Exception:
        return _PRICING_FALLBACK, False

    tag_re   = re.compile(r"<[^>]+>")
    row_re   = re.compile(r"<tr[^>]*>(.*?)</tr>", re.DOTALL | re.IGNORECASE)
    cell_re  = re.compile(r"<t[dh][^>]*>(.*?)</t[dh]>", re.DOTALL | re.IGNORECASE)
    price_re = re.compile(r"\$([\d.]+)")

    result: dict[str, dict[str, float]] = {}

    for row_m in row_re.finditer(html):
        cells = [tag_re.sub("", c.group(1)).strip() for c in cell_re.finditer(row_m.group(1))]
        if len(cells) < 6:
            continue
        model_str = cells[0].lower()
        ids = next((v for k, v in _MODEL_KEY_TO_IDS.items() if k in model_str), None)
        if ids is None:
            continue

        def price(cell: str) -> float | None:
            m = price_re.search(cell)
            return float(m.group(1)) if m else None

        input_p = price(cells[1]); cache_write_p = price(cells[2])
        cache_read_p = price(cells[4]); output_p = price(cells[5])
        if None in (input_p, cache_write_p, cache_read_p, output_p):
            continue
        rates = {"input": input_p, "output": output_p, "cache_read": cache_read_p, "cache_creation": cache_write_p}
        for mid in ids:
            result[mid] = rates

    if result:
        return result, True
    return _PRICING_FALLBACK, False


# Populated at generation time; treated as the authoritative rates dict.
PRICING: dict[str, dict[str, float]] = {}

DEFAULT_LOG_DIR = Path.home() / ".claude" / "projects"

# ---------------------------------------------------------------------------
# HTML template — __DATA_JSON__ is replaced at generation time
# ---------------------------------------------------------------------------
HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Claude Token Usage Dashboard</title>
<style>
  :root {
    --bg: #0d1117;
    --card-bg: #161b22;
    --border: #30363d;
    --text: #e6edf3;
    --text-muted: #8b949e;
    --accent: #58a6ff;
    --green: #3fb950;
    --orange: #f78166;
    --purple: #d2a8ff;
    --row-hover: #1c2128;
    --expand-bg: #0a0e14;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    background: var(--bg);
    color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    font-size: 14px;
    line-height: 1.5;
  }
  .container { max-width: 1400px; margin: 0 auto; padding: 24px 32px; }
  h1 { font-size: 22px; font-weight: 700; }
  .section-label {
    font-size: 11px;
    font-weight: 600;
    color: var(--text-muted);
    text-transform: uppercase;
    letter-spacing: 0.06em;
    margin: 32px 0 10px;
  }

  /* Summary cards */
  .summary-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
    gap: 12px;
    margin-bottom: 8px;
  }
  .card {
    background: var(--card-bg);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 16px 20px;
  }
  .card-label { font-size: 11px; color: var(--text-muted); text-transform: uppercase; letter-spacing: 0.05em; margin-bottom: 6px; }
  .card-value { font-size: 26px; font-weight: 700; font-family: "SF Mono", "Fira Code", monospace; }
  .card-sub { font-size: 12px; color: var(--text-muted); margin-top: 3px; }
  .card-tip { position: relative; cursor: default; }
  .card-tip .tip-box {
    display: none; position: absolute; bottom: calc(100% + 8px); left: 50%; transform: translateX(-50%);
    background: #1c2128; border: 1px solid var(--border); border-radius: 6px;
    padding: 10px 14px; font-size: 12px; color: var(--text-main); white-space: nowrap;
    z-index: 200; pointer-events: none;
    box-shadow: 0 4px 12px rgba(0,0,0,0.4);
  }
  .card-tip .tip-box::after {
    content: ''; position: absolute; top: 100%; left: 50%; transform: translateX(-50%);
    border: 6px solid transparent; border-top-color: var(--border);
  }
  .card-tip:hover .tip-box { display: block; }
  .tip-row { display: flex; justify-content: space-between; gap: 24px; margin-bottom: 4px; }
  .tip-row:last-child { margin-bottom: 0; }
  .tip-label { color: var(--text-muted); }
  .tip-val { font-family: "SF Mono","Fira Code",monospace; font-weight: 600; }
  .tip-divider { border: none; border-top: 1px solid var(--border); margin: 6px 0; }
  .green { color: var(--green); }
  .cost { color: var(--orange); }
  .accent { color: var(--accent); }

  /* Tables */
  .table-wrap {
    background: var(--card-bg);
    border: 1px solid var(--border);
    border-radius: 8px;
    overflow: hidden;
    margin-bottom: 8px;
  }
  table { width: 100%; border-collapse: collapse; }
  thead { background: #1c2128; }
  th {
    padding: 9px 12px;
    text-align: left;
    font-size: 11px;
    font-weight: 600;
    color: var(--text-muted);
    text-transform: uppercase;
    letter-spacing: 0.05em;
    white-space: nowrap;
  }
  th.r, td.r { text-align: right; }
  td {
    padding: 7px 12px;
    border-top: 1px solid var(--border);
    font-size: 13px;
    vertical-align: middle;
  }
  tr.data-row:hover > td { background: var(--row-hover); }

  /* Expand button */
  .xbtn {
    background: none;
    border: none;
    cursor: pointer;
    color: var(--text-muted);
    font-size: 10px;
    padding: 2px 4px;
    transition: transform 0.15s;
    display: inline-block;
    line-height: 1;
    user-select: none;
  }
  .xbtn.open { transform: rotate(90deg); color: var(--accent); }

  /* Expand row */
  .xrow { display: none; }
  .xrow.open { display: table-row; }
  .xcell {
    padding: 0 !important;
    border-top: none !important;
    background: var(--expand-bg) !important;
  }
  .nest { margin: 10px 10px 10px 44px; }
  .nest .table-wrap { border-color: #21262d; margin-bottom: 10px; }
  .nest thead { background: #161b22; }
  .nest2 { margin: 8px 8px 8px 36px; }
  .nest2 .table-wrap { border-color: #1a1f28; margin-bottom: 8px; }
  .nest2 thead { background: #0d1117; }

  /* Tags */
  .tag {
    display: inline-block;
    background: #21262d;
    border: 1px solid var(--border);
    border-radius: 4px;
    padding: 1px 6px;
    font-size: 11px;
    color: var(--text-muted);
    margin: 1px 2px;
    white-space: nowrap;
  }
  .tag.warn { border-color: var(--orange); color: var(--orange); }
  .tag.info { border-color: var(--purple); color: var(--purple); }

  /* Recommendations */
  .rec-grid {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(340px, 1fr));
    gap: 12px;
    margin-bottom: 8px;
  }
  .rec-card {
    background: var(--card-bg);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 14px 16px;
  }
  .rec-card.good  { border-left: 3px solid var(--green); }
  .rec-card.tip   { border-left: 3px solid var(--accent); }
  .rec-card.warn  { border-left: 3px solid var(--orange); }
  .rec-badge {
    display: inline-block;
    font-size: 10px;
    font-weight: 700;
    letter-spacing: 0.06em;
    padding: 1px 6px;
    border-radius: 3px;
    margin-bottom: 6px;
    text-transform: uppercase;
  }
  .rec-badge.good { background: rgba(63,185,80,0.15); color: var(--green); }
  .rec-badge.tip  { background: rgba(88,166,255,0.15); color: var(--accent); }
  .rec-badge.warn { background: rgba(247,129,102,0.15); color: var(--orange); }
  .rec-title  { font-size: 13px; font-weight: 600; margin-bottom: 4px; }
  .rec-detail { font-size: 12px; color: var(--text-muted); line-height: 1.6; }

  /* Filter bar */
  .filter-bar {
    display: flex;
    align-items: center;
    gap: 16px;
    flex-wrap: wrap;
    padding: 10px 16px;
    background: var(--card-bg);
    border: 1px solid var(--border);
    border-radius: 8px;
    margin-bottom: 24px;
    font-size: 12px;
    color: var(--text-muted);
  }
  .filter-bar label { display: flex; align-items: center; gap: 6px; }
  .filter-bar input[type=date] {
    background: var(--bg);
    border: 1px solid var(--border);
    border-radius: 4px;
    color: var(--text);
    font-size: 12px;
    padding: 3px 8px;
    outline: none;
    color-scheme: dark;
  }
  .filter-bar input[type=date]:focus { border-color: var(--accent); }
  .filter-btn {
    background: none;
    border: 1px solid var(--border);
    border-radius: 4px;
    color: var(--text-muted);
    font-size: 12px;
    padding: 3px 10px;
    cursor: pointer;
  }
  .filter-btn:hover { border-color: var(--accent); color: var(--accent); }
  #filter-note { margin-left: auto; color: var(--accent); font-weight: 500; }

  /* Prompt text */
  .prompt-text {
    font-size: 12px;
    color: var(--text);
    font-family: "SF Mono", "Fira Code", monospace;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    max-width: 480px;
    display: inline-block;
    vertical-align: middle;
    cursor: default;
  }
  .prompt-null { color: var(--text-muted); font-style: italic; font-size: 12px; }

  /* Chart */
  .chart-wrap {
    background: var(--card-bg);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 20px 24px;
    margin-bottom: 8px;
  }
  #weekly-chart { max-height: 280px; }

  /* Footer */
  footer {
    border-top: 1px solid var(--border);
    margin-top: 48px;
    padding-top: 16px;
    font-size: 12px;
    color: var(--text-muted);
    display: flex;
    gap: 24px;
    flex-wrap: wrap;
  }

  /* Mono */
  .mono { font-family: "SF Mono", "Fira Code", monospace; }

  /* Empty state */
  .empty-state { text-align: center; padding: 64px 24px; color: var(--text-muted); }
  .empty-state .icon { font-size: 40px; margin-bottom: 16px; }
  .hidden { display: none !important; }
  .rates-popup table { border-collapse: collapse; width: 100%; }
  .rates-popup td { padding: 2px 8px 2px 0; color: var(--text-muted); }
  .rates-popup td:first-child { color: var(--text); font-weight: 500; min-width: 180px; }
  .rates-popup td.r { text-align: right; font-family: "SF Mono","Fira Code",monospace; color: var(--text); }
</style>
</head>
<body>
<div class="container">

  <div style="display:flex;align-items:baseline;gap:16px;margin-bottom:6px;justify-content:space-between">
    <h1>Claude Token Usage</h1>
    <div id="rates-badge" style="position:relative;cursor:pointer" onclick="this.querySelector('.rates-popup').classList.toggle('hidden')">
      <span style="font-size:11px;color:var(--text-muted);border:1px solid var(--border);border-radius:4px;padding:2px 8px;white-space:nowrap">API rates &#9432;</span>
      <div class="rates-popup hidden" style="position:absolute;right:0;top:calc(100% + 6px);background:var(--card-bg);border:1px solid var(--border);border-radius:6px;padding:12px 14px;font-size:12px;z-index:100;white-space:nowrap;min-width:340px">
        <div style="font-weight:600;margin-bottom:8px;color:var(--text)">Rates used (per million tokens)</div>
        <div id="rates-table"></div>
        <div style="margin-top:10px;color:var(--text-muted);font-size:11px">Costs are API-equivalent estimates, not subscription charges. <a id="rates-src-link" href="#" target="_blank" style="color:var(--accent)"></a></div>
      </div>
    </div>
  </div>
  <p id="subtitle" style="color:var(--text-muted);font-size:13px;margin-bottom:20px"></p>

  <div class="filter-bar">
    <span style="font-weight:600;text-transform:uppercase;letter-spacing:0.05em">Filter</span>
    <label>From <input type="date" id="f-from" onchange="applyFilter()"></label>
    <label>To&nbsp;&nbsp; <input type="date" id="f-to" onchange="applyFilter()"></label>
    <button class="filter-btn" onclick="resetFilter()">Reset</button>
    <span id="filter-note"></span>
  </div>

  <!-- empty state -->
  <div id="empty-state" class="empty-state" style="display:none">
    <div class="icon">&#128331;</div>
    <div>No sessions found.</div>
    <div style="margin-top:8px;font-size:12px">Check the log directory and try again.</div>
  </div>

  <!-- main content -->
  <div id="main">
    <div class="summary-grid" id="cards"></div>

    <div class="section-label">Top 10 Most Expensive Prompts</div>
    <div class="table-wrap">
      <table>
        <thead><tr>
          <th style="width:28px"></th>
          <th>Prompt</th>
          <th>Project</th>
          <th>Session</th>
          <th>Date</th>
          <th class="r">API Calls</th>
          <th class="r">Input</th>
          <th class="r">Output</th>
          <th class="r">Cache Read</th>
          <th class="r">Cost</th>
        </tr></thead>
        <tbody id="top-prompts-body"></tbody>
      </table>
    </div>

    <div class="section-label">Projects</div>
    <div class="table-wrap">
      <table>
        <thead><tr>
          <th style="width:28px"></th>
          <th>Project</th>
          <th class="r">Sessions</th>
          <th class="r">Input</th>
          <th class="r">Output</th>
          <th class="r">Cache Read</th>
          <th class="r">Cache Write</th>
          <th class="r">Cost</th>
        </tr></thead>
        <tbody id="proj-body"></tbody>
      </table>
    </div>

    <div class="section-label">Models</div>
    <div class="table-wrap">
      <table>
        <thead><tr>
          <th>Model</th>
          <th class="r">Input</th>
          <th class="r">Output</th>
          <th class="r">Cache Read</th>
          <th class="r">Cache Write</th>
          <th class="r">Cost</th>
          <th></th>
        </tr></thead>
        <tbody id="model-body"></tbody>
      </table>
    </div>

    <div class="section-label">Weekly Token Burn</div>
    <div class="chart-wrap">
      <canvas id="weekly-chart"></canvas>
    </div>

    <div class="section-label">Recommendations</div>
    <div class="rec-grid" id="recs"></div>
  </div>

  <footer>
    <span>Generated <span id="ft-ts"></span></span>
    <span>Source: <code id="ft-dir" style="font-size:11px"></code></span>
    <span><span id="ft-files"></span> files</span>
    <span id="ft-skip" style="display:none"><span id="ft-skip-n"></span> lines skipped</span>
  </footer>
</div>

<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.4/dist/chart.umd.min.js"></script>
<script>
const DATA = __DATA_JSON__;

// ── Formatters ────────────────────────────────────────────────────────────────
const M = (n,d=1) => n>=1e9?(n/1e9).toFixed(d)+'B':n>=1e6?(n/1e6).toFixed(d)+'M':n>=1e3?(n/1e3).toFixed(d)+'K':String(n);
const $ = n => n>=100?'$'+n.toFixed(2):n>=1?'$'+n.toFixed(3):'$'+n.toFixed(4);
const pct = n => n.toFixed(1)+'%';
const esc = s => String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
const trunc = (s,n=120) => s && s.length>n ? s.slice(0,n)+'…' : s;

// ── Filtered view (rebuilt on filter change) ──────────────────────────────────
let VIEW = null;

function isoWeek(ts) {
  if (!ts) return 'unknown';
  const d = new Date(ts);
  const utc = new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate()));
  utc.setUTCDate(utc.getUTCDate() + 4 - (utc.getUTCDay() || 7));
  const y1 = new Date(Date.UTC(utc.getUTCFullYear(), 0, 1));
  const wk = Math.ceil(((utc - y1) / 86400000 + 1) / 7);
  return `${utc.getUTCFullYear()}-W${String(wk).padStart(2,'0')}`;
}

function buildView(sessions) {
  const projMap = {}, modelMap = {}, weekMap = {};
  let tIn=0, tOut=0, tCR=0, tCC=0, tCost=0, cacheSavings=0;

  for (const sess of sessions) {
    for (const p of sess.prompts) {
      for (const t of p.turns) {
        tIn+=t.input; tOut+=t.output; tCR+=t.cache_read; tCC+=t.cache_creation; tCost+=t.cost;

        if (!t.unpriced && DATA.pricing[t.model]) {
          const r = DATA.pricing[t.model];
          cacheSavings += t.cache_read * (r.input - r.cache_read) / 1e6;
        }

        // projects
        const pk = sess.project_path;
        if (!projMap[pk]) projMap[pk] = {project_path:pk, display_name:sess.display_name, display_name_collision:false, input:0,output:0,cache_read:0,cache_creation:0,cost:0};
        const pm = projMap[pk]; pm.input+=t.input; pm.output+=t.output; pm.cache_read+=t.cache_read; pm.cache_creation+=t.cache_creation; pm.cost+=t.cost;

        // models
        const mk = t.model||'<unknown>';
        if (!modelMap[mk]) modelMap[mk] = {model:mk,input:0,output:0,cache_read:0,cache_creation:0,cost:0,unpriced:t.unpriced};
        const mm = modelMap[mk]; mm.input+=t.input; mm.output+=t.output; mm.cache_read+=t.cache_read; mm.cache_creation+=t.cache_creation; mm.cost+=t.cost;

        // weeks
        const wk = isoWeek(t.timestamp);
        if (!weekMap[wk]) weekMap[wk] = {week:wk,input:0,output:0,cache_read:0,cache_creation:0,cost:0};
        const wm = weekMap[wk]; wm.input+=t.input; wm.output+=t.output; wm.cache_read+=t.cache_read; wm.cache_creation+=t.cache_creation; wm.cost+=t.cost;
      }
    }
  }

  // collision flags
  const dnCounts = {};
  for (const p of Object.values(projMap)) dnCounts[p.display_name] = (dnCounts[p.display_name]||0)+1;
  for (const p of Object.values(projMap)) p.display_name_collision = dnCounts[p.display_name] > 1;

  // projSess index
  const projSess = {};
  for (const s of sessions) (projSess[s.project_path] = projSess[s.project_path]||[]).push(s);

  // top 10 most expensive prompts
  const allPrompts = [];
  for (const s of sessions)
    for (const p of s.prompts)
      allPrompts.push({...p, _sess_display: s.display_name, _sess_id_short: s.session_id_short, _sess_date: s.date});
  const topPrompts = allPrompts.sort((a,b)=>b.cost-a.cost).slice(0,10);

  const tw = tCost + cacheSavings;
  return {
    sessions,
    projSess,
    topPrompts,
    projects: Object.values(projMap).sort((a,b)=>b.cost-a.cost),
    models:   Object.values(modelMap).sort((a,b)=>b.cost-a.cost),
    weeks:    Object.values(weekMap).sort((a,b)=>a.week<b.week?-1:1),
    summary: {
      total_input:tIn, total_output:tOut, total_cache_read:tCR, total_cache_creation:tCC,
      total_cost:tCost, cache_savings:cacheSavings, cache_savings_pct: tw>0 ? cacheSavings/tw*100 : 0,
    },
  };
}

function applyFilter() {
  const from = document.getElementById('f-from').value;
  const to   = document.getElementById('f-to').value;
  let sessions = DATA.sessions;
  if (from) sessions = sessions.filter(s => s.date >= from);
  if (to)   sessions = sessions.filter(s => s.date <= to);
  VIEW = buildView(sessions);
  const note = document.getElementById('filter-note');
  note.textContent = (from||to) ? `${sessions.length} of ${DATA.sessions.length} sessions` : '';
  renderSummary(); renderProjects(); renderTopPrompts(); renderModels(); renderChart(); renderRecs();
}

function resetFilter() {
  const dates = DATA.sessions.map(s => s.date).filter(Boolean).sort();
  document.getElementById('f-from').value = dates[0] || '';
  document.getElementById('f-to').value   = dates[dates.length - 1] || '';
  applyFilter();
}

// ── Toggle expand/collapse ────────────────────────────────────────────────────
function toggle(btn) {
  const row = document.getElementById(btn.dataset.t);
  if (!row) return;
  const open = row.classList.toggle('open');
  btn.classList.toggle('open', open);
}

// ── Turns table (depth 3) ─────────────────────────────────────────────────────
function turnsHtml(turns) {
  if (!turns?.length) return '';
  return `<div class="nest2"><div class="table-wrap"><table>
    <thead><tr>
      <th>#</th><th>Model</th>
      <th class="r">Input</th><th class="r">Output</th>
      <th class="r">Cache Read</th><th class="r">Cache Write</th>
      <th class="r">Cost</th>
    </tr></thead>
    <tbody>${turns.map(t=>`<tr class="data-row">
      <td class="mono" style="color:var(--text-muted);font-size:12px">${t.turn}</td>
      <td><span class="tag">${esc(t.model||'?')}</span></td>
      <td class="r mono">${M(t.input)}</td>
      <td class="r mono">${M(t.output)}</td>
      <td class="r mono">${M(t.cache_read)}</td>
      <td class="r mono">${M(t.cache_creation)}</td>
      <td class="r mono${t.cost>0.1?' cost':''}">${$(t.cost)}${t.unpriced?' <span class="tag warn">unpriced</span>':''}</td>
    </tr>`).join('')}</tbody>
  </table></div></div>`;
}

// ── Prompts table (depth 2) ───────────────────────────────────────────────────
function promptsHtml(session) {
  const prompts = [...(session.prompts||[])].sort((a,b) => b.cost - a.cost);
  if (!prompts.length) return '<p style="padding:10px 12px;color:var(--text-muted);font-size:12px">No prompts</p>';
  return `<div class="nest"><div class="table-wrap"><table>
    <thead><tr>
      <th style="width:28px"></th>
      <th>#</th>
      <th>Prompt</th>
      <th class="r">API Calls</th>
      <th class="r">Input</th><th class="r">Output</th>
      <th class="r">Cache Read</th>
      <th class="r">Cost</th>
    </tr></thead>
    <tbody>${prompts.map(p => {
      const pid = 'P' + session.session_id + '_' + p.prompt_num;
      const multiTurn = p.turns.length > 1;
      const promptDisplay = p.prompt_text
        ? `<span class="prompt-text" title="${esc(p.prompt_text)}">${esc(trunc(p.prompt_text))}</span>`
        : `<span class="prompt-null">(no prompt text)</span>`;
      return `<tr class="data-row">
        <td>${multiTurn ? `<button class="xbtn" data-t="${esc(pid)}" onclick="toggle(this)">&#9658;</button>` : ''}</td>
        <td class="mono" style="color:var(--text-muted);font-size:12px">${p.prompt_num}</td>
        <td>${promptDisplay}</td>
        <td class="r mono">${p.turns.length}</td>
        <td class="r mono">${M(p.input)}</td>
        <td class="r mono">${M(p.output)}</td>
        <td class="r mono">${M(p.cache_read)}</td>
        <td class="r mono${p.cost>1?' cost':''}">${$(p.cost)}</td>
      </tr>
      ${multiTurn ? `<tr class="xrow" id="${esc(pid)}"><td class="xcell" colspan="8">${turnsHtml(p.turns)}</td></tr>` : ''}`;
    }).join('')}</tbody>
  </table></div></div>`;
}

// ── Sessions table (depth 1) ──────────────────────────────────────────────────
function sessionsHtml(sessions) {
  if (!sessions?.length) return '<p style="padding:10px 12px;color:var(--text-muted);font-size:12px">No sessions</p>';
  const sorted = [...sessions].sort((a,b) => b.cost - a.cost);
  return `<div class="nest"><div class="table-wrap"><table>
    <thead><tr>
      <th style="width:28px"></th>
      <th>Session</th><th>Date</th><th>Models</th>
      <th class="r">Prompts</th>
      <th class="r">Input</th><th class="r">Output</th>
      <th class="r">Cache Read</th>
      <th class="r">Cost</th>
    </tr></thead>
    <tbody>${sorted.map(s => {
      const id = 'S' + s.session_id;
      return `<tr class="data-row">
        <td><button class="xbtn" data-t="${esc(id)}" onclick="toggle(this)">&#9658;</button></td>
        <td><span class="mono" title="${esc(s.session_id)}" style="cursor:help;font-size:12px">${esc(s.session_id_short)}</span></td>
        <td style="color:var(--text-muted);font-size:12px">${esc(s.date)}</td>
        <td>${s.models.map(m=>`<span class="tag">${esc(m)}</span>`).join('')}</td>
        <td class="r mono">${s.prompts.length}</td>
        <td class="r mono">${M(s.input)}</td>
        <td class="r mono">${M(s.output)}</td>
        <td class="r mono">${M(s.cache_read)}</td>
        <td class="r mono${s.cost>1?' cost':''}">${$(s.cost)}</td>
      </tr>
      <tr class="xrow" id="${esc(id)}">
        <td class="xcell" colspan="9">${promptsHtml(s)}</td>
      </tr>`;
    }).join('')}</tbody>
  </table></div></div>`;
}

// ── Projects table ────────────────────────────────────────────────────────────
function renderProjects() {
  const tb = document.getElementById('proj-body');
  if (!VIEW.projects?.length) {
    tb.innerHTML = '<tr><td colspan="8" style="padding:32px;text-align:center;color:var(--text-muted)">No projects</td></tr>';
    return;
  }
  tb.innerHTML = VIEW.projects.map(p => {
    const id = 'PROJ' + encodeURIComponent(p.project_path);
    const scount = (VIEW.projSess[p.project_path]||[]).length;
    return `<tr class="data-row">
      <td><button class="xbtn" data-t="${esc(id)}" onclick="toggle(this)">&#9658;</button></td>
      <td>
        <span style="font-weight:500">${esc(p.display_name)}</span>
        ${p.display_name_collision?`<span class="tag info" title="${esc(p.project_path)}">name collision</span>`:''}
        <div style="font-size:11px;color:var(--text-muted);margin-top:1px">${esc(p.project_path)}</div>
      </td>
      <td class="r mono">${scount}</td>
      <td class="r mono">${M(p.input)}</td>
      <td class="r mono">${M(p.output)}</td>
      <td class="r mono">${M(p.cache_read)}</td>
      <td class="r mono">${M(p.cache_creation)}</td>
      <td class="r mono${p.cost>10?' cost':''}">${$(p.cost)}</td>
    </tr>
    <tr class="xrow" id="${esc(id)}">
      <td class="xcell" colspan="8">${sessionsHtml(VIEW.projSess[p.project_path])}</td>
    </tr>`;
  }).join('');
}

// ── Top prompts table ─────────────────────────────────────────────────────────
function renderTopPrompts() {
  const tb = document.getElementById('top-prompts-body');
  const prompts = VIEW.topPrompts || [];
  if (!prompts.length) {
    tb.innerHTML = '<tr><td colspan="10" style="padding:32px;text-align:center;color:var(--text-muted)">No prompts</td></tr>';
    return;
  }
  tb.innerHTML = prompts.map((p, i) => {
    const pid = 'TP' + i;
    const multiTurn = p.turns.length > 1;
    const promptDisplay = p.prompt_text
      ? `<span class="prompt-text" title="${esc(p.prompt_text)}">${esc(trunc(p.prompt_text))}</span>`
      : `<span class="prompt-null">(no prompt text)</span>`;
    return `<tr class="data-row">
      <td>${multiTurn ? `<button class="xbtn" data-t="${esc(pid)}" onclick="toggle(this)">&#9658;</button>` : ''}</td>
      <td>${promptDisplay}</td>
      <td style="font-size:12px;color:var(--text-muted)">${esc(p._sess_display)}</td>
      <td class="mono" style="font-size:12px;color:var(--text-muted)">${esc(p._sess_id_short)}</td>
      <td style="font-size:12px;color:var(--text-muted)">${esc(p._sess_date)}</td>
      <td class="r mono">${p.turns.length}</td>
      <td class="r mono">${M(p.input)}</td>
      <td class="r mono">${M(p.output)}</td>
      <td class="r mono">${M(p.cache_read)}</td>
      <td class="r mono${p.cost>1?' cost':''}">${$(p.cost)}</td>
    </tr>
    ${multiTurn ? `<tr class="xrow" id="${esc(pid)}"><td class="xcell" colspan="10">${turnsHtml(p.turns)}</td></tr>` : ''}`;
  }).join('');
}

// ── Models table ──────────────────────────────────────────────────────────────
function renderModels() {
  document.getElementById('model-body').innerHTML = VIEW.models.map(m => `
    <tr class="data-row">
      <td class="mono">${esc(m.model)}</td>
      <td class="r mono">${M(m.input)}</td>
      <td class="r mono">${M(m.output)}</td>
      <td class="r mono">${M(m.cache_read)}</td>
      <td class="r mono">${M(m.cache_creation)}</td>
      <td class="r mono${m.cost>10?' cost':''}">${$(m.cost)}</td>
      <td>${m.unpriced?'<span class="tag warn">unpriced — shown as $0</span>':''}</td>
    </tr>`).join('');
}

// ── Weekly chart ──────────────────────────────────────────────────────────────
let _chart = null;
function renderChart() {
  if (_chart) { _chart.destroy(); _chart = null; }
  if (!VIEW.weeks?.length) return;
  const labels = VIEW.weeks.map(w => w.week);
  const costs  = VIEW.weeks.map(w => +w.cost.toFixed(4));
  const tokens = VIEW.weeks.map(w => w.input + w.output + w.cache_read + w.cache_creation);
  _chart = new Chart(document.getElementById('weekly-chart'), {
    data: {
      labels,
      datasets: [
        { type:'bar',  label:'Cost ($)',     data:costs,  backgroundColor:'rgba(247,129,102,0.65)', borderColor:'#f78166', borderWidth:1, yAxisID:'yC' },
        { type:'line', label:'Total Tokens', data:tokens, borderColor:'#58a6ff', backgroundColor:'rgba(88,166,255,0.08)', borderWidth:2, pointRadius:4, pointBackgroundColor:'#58a6ff', fill:true, yAxisID:'yT', tension:0.3 }
      ]
    },
    options: {
      responsive:true,
      interaction:{mode:'index',intersect:false},
      plugins:{
        legend:{labels:{color:'#8b949e',font:{size:12},boxWidth:14}},
        tooltip:{callbacks:{label:ctx=>ctx.dataset.label==='Cost ($)'?' '+$(ctx.raw):' '+M(ctx.raw)+' tokens'}}
      },
      scales:{
        x: {ticks:{color:'#8b949e'},grid:{color:'#21262d'}},
        yC:{position:'left', title:{display:true,text:'Cost ($)',color:'#8b949e'}, ticks:{color:'#8b949e',callback:v=>'$'+v}, grid:{color:'#21262d'}},
        yT:{position:'right',title:{display:true,text:'Tokens', color:'#8b949e'}, ticks:{color:'#8b949e',callback:v=>M(v)},  grid:{drawOnChartArea:false}}
      }
    }
  });
}

// ── Summary cards ─────────────────────────────────────────────────────────────
function renderSummary() {
  const s = VIEW.summary;
  const tot = s.total_input + s.total_output + s.total_cache_read + s.total_cache_creation;
  const N = n => n.toLocaleString();
  const totTip = `
    <div class="tip-row"><span class="tip-label">Input</span><span class="tip-val">${M(s.total_input)} (${N(s.total_input)})</span></div>
    <div class="tip-row"><span class="tip-label">Output</span><span class="tip-val">${M(s.total_output)} (${N(s.total_output)})</span></div>
    <div class="tip-row"><span class="tip-label">Cache read</span><span class="tip-val">${M(s.total_cache_read)} (${N(s.total_cache_read)})</span></div>
    <div class="tip-row"><span class="tip-label">Cache write</span><span class="tip-val">${M(s.total_cache_creation)} (${N(s.total_cache_creation)})</span></div>
    <hr class="tip-divider">
    <div class="tip-row"><span class="tip-label">Total</span><span class="tip-val">${M(tot)} (${N(tot)})</span></div>`;
  const cacheTip = `
    <div class="tip-row"><span class="tip-label">Served from cache</span><span class="tip-val">${M(s.total_cache_read)} tokens</span></div>
    <div class="tip-row"><span class="tip-label">Written to cache</span><span class="tip-val">${M(s.total_cache_creation)} tokens</span></div>
    <hr class="tip-divider">
    <div class="tip-row"><span class="tip-label">Cache hit ratio</span><span class="tip-val">${pct(s.total_cache_read / (s.total_cache_read + s.total_cache_creation) * 100)}</span></div>`;
  const savTip = `
    <div class="tip-row"><span class="tip-label">Actual cost</span><span class="tip-val">${$(s.total_cost)}</span></div>
    <div class="tip-row"><span class="tip-label">Cost without caching</span><span class="tip-val">${$(s.total_cost + s.cache_savings)}</span></div>
    <hr class="tip-divider">
    <div class="tip-row"><span class="tip-label">Saved</span><span class="tip-val">${$(s.cache_savings)} (${pct(s.cache_savings_pct)})</span></div>`;
  const cards = [
    {label:'Total Cost',    val:$(s.total_cost),       cls:'cost',   sub:`across ${VIEW.sessions.length} sessions`, tip:savTip},
    {label:'Cache Savings', val:$(s.cache_savings),    cls:'green',  sub:`${pct(s.cache_savings_pct)} vs. no caching`, tip:savTip},
    {label:'Total Tokens',  val:M(tot),                cls:'accent', sub:`${M(s.total_input)} in · ${M(s.total_output)} out · ${M(s.total_cache_read)} cached · ${M(s.total_cache_creation)} written`, tip:totTip},
    {label:'Cache Tokens',  val:M(s.total_cache_read), cls:'',       sub:`${M(s.total_cache_read)} read · ${M(s.total_cache_creation)} written`, tip:cacheTip},
  ];
  document.getElementById('cards').innerHTML = cards.map(c=>`<div class="card card-tip">
    <div class="card-label">${esc(c.label)}</div>
    <div class="card-value mono ${esc(c.cls)}">${esc(c.val)}</div>
    <div class="card-sub">${esc(c.sub)}</div>
    <div class="tip-box">${c.tip}</div>
  </div>`).join('');
  const filtered = VIEW.sessions.length < DATA.sessions.length;
  const sessLabel = filtered ? `${VIEW.sessions.length} of ${DATA.sessions.length} sessions` : `${DATA.sessions.length} sessions`;
  document.getElementById('subtitle').textContent =
    `${$(s.total_cost)} total · ${$(s.cache_savings)} saved (${pct(s.cache_savings_pct)}) · ${sessLabel} · ${DATA.files_parsed} files`;
}

// ── Rates badge ───────────────────────────────────────────────────────────────
function renderRates() {
  const labels = {input:'Input', output:'Output', cache_read:'Cache Read', cache_creation:'Cache Write'};
  const rows = Object.entries(DATA.pricing).map(([model, rates]) => {
    const cells = ['input','output','cache_read','cache_creation']
      .map(k => `<td class="r">$${rates[k].toFixed(2)}</td>`).join('');
    return `<tr><td>${model}</td>${cells}</tr>`;
  }).join('');
  const header = ['input','output','cache_read','cache_creation']
    .map(k => `<td class="r" style="color:var(--text-muted);font-size:11px">${labels[k]}</td>`).join('');
  document.getElementById('rates-table').innerHTML =
    `<table><thead><tr><td></td>${header}</tr></thead><tbody>${rows}</tbody></table>`;
  const srcLink = document.getElementById('rates-src-link');
  srcLink.href = DATA.pricing_source;
  srcLink.textContent = DATA.pricing_source.replace('https://', '');
  document.addEventListener('click', e => {
    const badge = document.getElementById('rates-badge');
    if (!badge.contains(e.target)) badge.querySelector('.rates-popup').classList.add('hidden');
  });
}

// ── Footer ────────────────────────────────────────────────────────────────────
function renderFooter() {
  document.getElementById('ft-ts').textContent  = DATA.generated_at;
  document.getElementById('ft-dir').textContent  = DATA.log_dir;
  document.getElementById('ft-files').textContent = DATA.files_parsed;
  if (DATA.skipped_lines > 0) {
    document.getElementById('ft-skip').style.display = '';
    document.getElementById('ft-skip-n').textContent = DATA.skipped_lines;
  }
}

// ── Recommendations ───────────────────────────────────────────────────────────
function computeRecs() {
  const s = VIEW.summary;
  const recs = [];

  // 1. Cache efficiency — positive or negative
  if (s.cache_savings_pct >= 60) {
    recs.push({ kind:'good',
      title: `Cache efficiency: ${pct(s.cache_savings_pct)} of spend avoided`,
      detail: `Prompt caching saved you ${$(s.cache_savings)} this period. Long sessions with repeated context are working strongly in your favour — keep it up.`
    });
  } else {
    recs.push({ kind:'tip',
      title: `Cache hit rate is low (${pct(s.cache_savings_pct)} savings)`,
      detail: `Cache builds within a session. Starting fewer new sessions and using /compact instead of /clear will increase reuse and lower cost.`
    });
  }

  // 2. Project cost concentration
  if (VIEW.projects.length > 0) {
    const top = VIEW.projects[0];
    const topPct = top.cost / s.total_cost * 100;
    if (topPct > 40) {
      recs.push({ kind: topPct > 65 ? 'warn' : 'tip',
        title: `"${top.display_name}" is ${topPct.toFixed(0)}% of total spend (${$(top.cost)})`,
        detail: `One project dominates your bill. Scoping sessions to a single task and using /compact before switching contexts will reduce token bleed between tasks.`
      });
    }
  }

  // 3. Opus vs Sonnet mix
  const opusCost = VIEW.models
    .filter(m => m.model.includes('opus'))
    .reduce((sum, m) => sum + m.cost, 0);
  const opusPct = opusCost / s.total_cost * 100;
  if (opusPct > 50) {
    recs.push({ kind:'tip',
      title: `Opus is ${opusPct.toFixed(0)}% of spend — consider /model sonnet for lighter tasks`,
      detail: `Opus costs 5× more per token than Sonnet 4.6. Tasks like reading files, running tests, or formatting are well-handled by Sonnet at a fraction of the cost.`
    });
  }

  // 4–6. Top-prompt insights
  const top10 = VIEW.topPrompts || [];
  if (top10.length > 0) {
    const p1 = top10[0];

    // 4a. Single dominant prompt — if #1 is ≥3× the cost of #2 it's an outlier
    const p2cost = top10[1]?.cost || 0;
    if (p1.cost > 0.5 && (p2cost === 0 || p1.cost / p2cost >= 3)) {
      const label = p1.prompt_text ? `"${trunc(p1.prompt_text, 70)}"` : '(no prompt text)';
      recs.push({ kind: p1.cost > 5 ? 'warn' : 'tip',
        title: `Outlier prompt: ${$(p1.cost)} — ${p1.turns.length} API call${p1.turns.length !== 1 ? 's' : ''}`,
        detail: `${label} in ${p1._sess_display}. This single prompt is ${p2cost > 0 ? (p1.cost/p2cost).toFixed(1)+'× more expensive than the next' : 'your costliest by far'}. Narrowing the scope upfront typically cuts tool-chain depth significantly.`
      });
    } else if (p1.cost > 0.5) {
      // 4b. Multiple expensive prompts — show top cluster
      const top3cost = top10.slice(0,3).reduce((s,p)=>s+p.cost,0);
      const totalCost = s.total_cost;
      const top3pct = totalCost > 0 ? top3cost / totalCost * 100 : 0;
      if (top3pct > 20) {
        const label = p1.prompt_text ? `"${trunc(p1.prompt_text, 55)}"` : '(no prompt text)';
        recs.push({ kind: top3pct > 40 ? 'warn' : 'tip',
          title: `Top 3 prompts = ${top3pct.toFixed(0)}% of total spend (${$(top3cost)})`,
          detail: `Most expensive: ${$(p1.cost)} — ${label} in ${p1._sess_display}. A handful of broad requests are driving the bulk of your costs.`
        });
      }
    }

    // 4c. Top-10 average vs overall average — flag if top-10 bar is high
    const allPromptsFlat = [];
    for (const sess of VIEW.sessions) for (const p of sess.prompts) allPromptsFlat.push(p);
    if (allPromptsFlat.length > 10) {
      const avgAll = s.total_cost / allPromptsFlat.length;
      const avgTop10 = top10.reduce((sum,p)=>sum+p.cost,0) / top10.length;
      const mult = avgTop10 / avgAll;
      if (mult >= 5) {
        recs.push({ kind: mult >= 15 ? 'warn' : 'tip',
          title: `Top 10 prompts cost ${mult.toFixed(0)}× your average (${$(avgTop10)} vs ${$(avgAll)})`,
          detail: `A small number of requests are far more expensive than your typical prompt. Adding a plan step before complex multi-file tasks is the highest-leverage change you can make.`
        });
      }
    }

    // 4d. Most expensive single prompt (named card)
    if (p1.cost > 0.5) {
      const nturns = p1.turns.length;
      const label = p1.prompt_text ? `"${trunc(p1.prompt_text, 70)}"` : '(no prompt text)';
      recs.push({ kind: p1.cost > 5 ? 'warn' : 'tip',
        title: `Most expensive prompt: ${$(p1.cost)} — ${nturns} API call${nturns !== 1 ? 's' : ''}`,
        detail: `${label} in ${p1._sess_display}. Deep tool chains benefit from tighter scope upfront: name the files to touch and the approach to use.`
      });
    }

    // 4e. Top-10 project concentration
    const projCounts = {};
    for (const p of top10) projCounts[p._sess_display] = (projCounts[p._sess_display]||0) + 1;
    const topProjEntry = Object.entries(projCounts).sort((a,b)=>b[1]-a[1])[0];
    if (topProjEntry && topProjEntry[1] >= 5) {
      recs.push({ kind:'tip',
        title: `${topProjEntry[1]} of your 10 costliest prompts are in "${topProjEntry[0]}"`,
        detail: `Most expensive work is concentrated in one project. Consider breaking large tasks into focused sessions — it keeps context smaller and cache reuse higher.`
      });
    }
  }

  // 5. Long tool chains
  const longChains = [];
  for (const sess of VIEW.sessions)
    for (const p of sess.prompts)
      if (p.turns.length >= 20) longChains.push(p);
  if (longChains.length >= 3) {
    const chainCost = longChains.reduce((sum, p) => sum + p.cost, 0);
    recs.push({ kind:'tip',
      title: `${longChains.length} prompts triggered 20+ API calls (${$(chainCost)} combined)`,
      detail: `Long tool loops often mean Claude is exploring rather than executing. A brief plan step — "list what you'll change before touching anything" — typically cuts loop depth significantly.`
    });
  }

  // 6. Week-over-week cost trend
  if (VIEW.weeks.length >= 2) {
    const last = VIEW.weeks[VIEW.weeks.length - 1];
    const prev = VIEW.weeks[VIEW.weeks.length - 2];
    const changePct = (last.cost - prev.cost) / prev.cost * 100;
    if (changePct > 25) {
      recs.push({ kind:'warn',
        title: `Cost up ${changePct.toFixed(0)}% week-over-week (${$(prev.cost)} → ${$(last.cost)})`,
        detail: `${last.week} was your most expensive week on record. Check the chart above and expand the projects table to find which sessions drove the spike.`
      });
    } else if (changePct < -25) {
      recs.push({ kind:'good',
        title: `Cost down ${Math.abs(changePct).toFixed(0)}% week-over-week`,
        detail: `${last.week}: ${$(last.cost)} vs ${prev.week}: ${$(prev.cost)}. Whatever you changed is working.`
      });
    }
  }

  return recs;
}

function renderRecs() {
  const recs = computeRecs();
  document.getElementById('recs').innerHTML = recs.map(r => `
    <div class="rec-card ${esc(r.kind)}">
      <div class="rec-badge ${esc(r.kind)}">${r.kind === 'good' ? 'Good' : r.kind === 'warn' ? 'Watch' : 'Tip'}</div>
      <div class="rec-title">${esc(r.title)}</div>
      <div class="rec-detail">${esc(r.detail)}</div>
    </div>`).join('');
}

// ── Boot ──────────────────────────────────────────────────────────────────────
if (!DATA.sessions?.length) {
  document.getElementById('empty-state').style.display = '';
  document.getElementById('main').style.display = 'none';
  VIEW = buildView([]);
} else {
  const dates = DATA.sessions.map(s => s.date).filter(Boolean).sort();
  if (dates.length) {
    document.getElementById('f-from').value = dates[0];
    document.getElementById('f-to').value   = dates[dates.length - 1];
  }
  VIEW = buildView(DATA.sessions);
  renderSummary();
  renderTopPrompts();
  renderProjects();
  renderModels();
  renderChart();
  renderRecs();
}
renderFooter();
renderRates();
</script>
</body>
</html>"""


# ---------------------------------------------------------------------------
# Low-level helpers
# ---------------------------------------------------------------------------

def find_jsonl_files(log_dir: Path) -> list[Path]:
    return list(log_dir.rglob("*.jsonl"))


def parse_line(raw: str) -> dict | None:
    try:
        return json.loads(raw.strip())
    except json.JSONDecodeError:
        return None


def extract_prompt_text(record: dict) -> str | None:
    """Return cleaned user prompt text, or None if this is a synthetic/tool-result turn."""
    if record.get("type") != "user":
        return None
    msg = record.get("message")
    if not isinstance(msg, dict):
        return None
    content = msg.get("content")

    raw_text: str | None = None
    if isinstance(content, str):
        raw_text = content
    elif isinstance(content, list):
        # Collect all text blocks; skip if only tool_result blocks exist
        text_parts = [
            b.get("text", "")
            for b in content
            if isinstance(b, dict) and b.get("type") == "text"
        ]
        if not text_parts:
            return None  # tool-result-only turn
        raw_text = "\n".join(text_parts)

    if not raw_text:
        return None

    # Strip Claude Code hook injections and bracketed system messages
    cleaned = _STRIP_XML.sub("", raw_text)
    cleaned = _STRIP_BRACKETED.sub("", cleaned)
    cleaned = cleaned.strip()

    # Require at least a few chars to avoid treating empty injection-only turns as prompts
    return cleaned if len(cleaned) >= 4 else None


def extract_turn(record: dict) -> dict | None:
    if record.get("type") != "assistant":
        return None
    msg = record.get("message")
    if not isinstance(msg, dict):
        return None
    model = msg.get("model") or record.get("model")
    usage: dict | None = None
    if any(f in msg for f in ("input_tokens", "output_tokens")):
        usage = msg
    elif isinstance(msg.get("usage"), dict):
        usage = msg["usage"]
    elif any(f in record for f in ("input_tokens", "output_tokens")):
        usage = record
    if usage is None:
        return None
    return {
        "model": model,
        "timestamp": record.get("timestamp"),
        "project_path": record.get("cwd", ""),
        "session_id": record.get("sessionId", ""),
        "input": int(usage.get("input_tokens") or 0),
        "output": int(usage.get("output_tokens") or 0),
        "cache_read": int(usage.get("cache_read_input_tokens") or 0),
        "cache_creation": int(usage.get("cache_creation_input_tokens") or 0),
    }


def cost_for_turn(turn: dict) -> tuple[float, bool]:
    rates = PRICING.get(turn.get("model") or "")
    if rates is None:
        return 0.0, True
    cost = (
        turn["input"] * rates["input"]
        + turn["output"] * rates["output"]
        + turn["cache_read"] * rates["cache_read"]
        + turn["cache_creation"] * rates["cache_creation"]
    ) / 1_000_000
    return cost, False


def display_name(path_str: str) -> str:
    parts = Path(path_str).parts
    return "/".join(parts[-2:]) if len(parts) >= 2 else path_str


def iso_week(timestamp: str) -> str:
    try:
        dt = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        iso = dt.isocalendar()
        return f"{iso.year}-W{iso.week:02d}"
    except Exception:
        return "unknown"


def _new_prompt(num: int, text: str | None, timestamp: str | None) -> dict:
    return {
        "prompt_num": num,
        "prompt_text": text,
        "timestamp": timestamp,
        "turns": [],
        "input": 0, "output": 0, "cache_read": 0, "cache_creation": 0,
        "cost": 0.0,
    }


# ---------------------------------------------------------------------------
# Full parse + aggregation
# ---------------------------------------------------------------------------

def parse_all(log_dir: Path) -> dict:
    files = find_jsonl_files(log_dir)
    skipped_lines = 0

    # session_id → session dict (with prompts[])
    sess_map: dict[str, dict] = {}
    # session_id → current open prompt (mutable pointer)
    open_prompt: dict[str, dict | None] = {}

    for fp in files:
        try:
            with open(fp, encoding="utf-8", errors="replace") as fh:
                for raw in fh:
                    record = parse_line(raw)
                    if record is None:
                        skipped_lines += 1
                        continue

                    sid = record.get("sessionId", "")
                    project_path = record.get("cwd", "")
                    ts = record.get("timestamp")

                    # Initialize session on first record that has a session ID
                    if sid and sid not in sess_map:
                        sess_map[sid] = {
                            "session_id": sid,
                            "session_id_short": sid[:8],
                            "project_path": project_path,
                            "display_name": display_name(project_path),
                            "date": (ts or "")[:10],
                            "models": set(),
                            "input": 0, "output": 0,
                            "cache_read": 0, "cache_creation": 0,
                            "cost": 0.0,
                            "prompts": [],
                        }
                        open_prompt[sid] = None

                    sess = sess_map.get(sid)
                    if sess is None:
                        continue

                    # Lazily fill project_path from any record that carries cwd
                    if project_path and not sess["project_path"]:
                        sess["project_path"] = project_path
                        sess["display_name"] = display_name(project_path)

                    # Real user prompt → open a new prompt group
                    prompt_text = extract_prompt_text(record)
                    if prompt_text is not None:
                        p = _new_prompt(len(sess["prompts"]) + 1, prompt_text, ts)
                        sess["prompts"].append(p)
                        open_prompt[sid] = p
                        continue

                    # Assistant turn with usage
                    turn = extract_turn(record)
                    if turn is None:
                        continue

                    cost, unpriced = cost_for_turn(turn)

                    # If we haven't seen a user prompt yet, create an orphan group
                    if open_prompt[sid] is None:
                        p = _new_prompt(len(sess["prompts"]) + 1, None, ts)
                        sess["prompts"].append(p)
                        open_prompt[sid] = p

                    p = open_prompt[sid]
                    p["turns"].append({
                        "turn": len(p["turns"]) + 1,
                        "model": turn["model"],
                        "timestamp": turn["timestamp"],
                        "input": turn["input"],
                        "output": turn["output"],
                        "cache_read": turn["cache_read"],
                        "cache_creation": turn["cache_creation"],
                        "cost": cost,
                        "unpriced": unpriced,
                    })
                    p["input"] += turn["input"]
                    p["output"] += turn["output"]
                    p["cache_read"] += turn["cache_read"]
                    p["cache_creation"] += turn["cache_creation"]
                    p["cost"] += cost

                    if turn["model"]:
                        sess["models"].add(turn["model"])
                    sess["input"] += turn["input"]
                    sess["output"] += turn["output"]
                    sess["cache_read"] += turn["cache_read"]
                    sess["cache_creation"] += turn["cache_creation"]
                    sess["cost"] += cost
                    # Keep date = last active turn (more useful for filtering than session start)
                    if turn["timestamp"]:
                        sess["date"] = turn["timestamp"][:10]

        except OSError:
            skipped_lines += 1

    for s in sess_map.values():
        s["models"] = sorted(s["models"])

    # Flatten all turns for aggregation
    all_turns: list[dict] = []
    for s in sess_map.values():
        for p in s["prompts"]:
            for t in p["turns"]:
                all_turns.append({
                    "model": t["model"],
                    "timestamp": t["timestamp"],
                    "project_path": s["project_path"],
                    "input": t["input"], "output": t["output"],
                    "cache_read": t["cache_read"], "cache_creation": t["cache_creation"],
                    "cost": t["cost"], "unpriced": t["unpriced"],
                })

    # summary
    total_input = sum(t["input"] for t in all_turns)
    total_output = sum(t["output"] for t in all_turns)
    total_cache_read = sum(t["cache_read"] for t in all_turns)
    total_cache_creation = sum(t["cache_creation"] for t in all_turns)
    total_cost = sum(t["cost"] for t in all_turns)
    cache_savings = sum(
        t["cache_read"] * (
            PRICING.get(t["model"] or "", {}).get("input", 0)
            - PRICING.get(t["model"] or "", {}).get("cache_read", 0)
        ) / 1_000_000
        for t in all_turns if not t["unpriced"]
    )
    total_with_savings = total_cost + cache_savings
    cache_savings_pct = (cache_savings / total_with_savings * 100) if total_with_savings > 0 else 0.0

    summary = {
        "total_input": total_input, "total_output": total_output,
        "total_cache_read": total_cache_read, "total_cache_creation": total_cache_creation,
        "total_cost": total_cost, "cache_savings": cache_savings,
        "cache_savings_pct": cache_savings_pct,
    }

    # projects
    proj_map: dict[str, dict] = {}
    for t in all_turns:
        key = t["project_path"]
        if key not in proj_map:
            proj_map[key] = {
                "project_path": key, "display_name": display_name(key),
                "input": 0, "output": 0, "cache_read": 0, "cache_creation": 0, "cost": 0.0,
            }
        p = proj_map[key]
        p["input"] += t["input"]; p["output"] += t["output"]
        p["cache_read"] += t["cache_read"]; p["cache_creation"] += t["cache_creation"]
        p["cost"] += t["cost"]

    dname_counts: dict[str, int] = {}
    for p in proj_map.values():
        dname_counts[p["display_name"]] = dname_counts.get(p["display_name"], 0) + 1
    for p in proj_map.values():
        p["display_name_collision"] = dname_counts[p["display_name"]] > 1
    projects = sorted(proj_map.values(), key=lambda x: -x["cost"])

    # models
    model_map: dict[str, dict] = {}
    for t in all_turns:
        m = t["model"] or "<unknown>"
        if m not in model_map:
            model_map[m] = {
                "model": m, "input": 0, "output": 0, "cache_read": 0,
                "cache_creation": 0, "cost": 0.0, "unpriced": m not in PRICING,
            }
        mm = model_map[m]
        mm["input"] += t["input"]; mm["output"] += t["output"]
        mm["cache_read"] += t["cache_read"]; mm["cache_creation"] += t["cache_creation"]
        mm["cost"] += t["cost"]
    models = sorted(model_map.values(), key=lambda x: -x["cost"])

    # weeks
    week_map: dict[str, dict] = {}
    for t in all_turns:
        wk = iso_week(t["timestamp"] or "")
        if wk not in week_map:
            week_map[wk] = {"week": wk, "input": 0, "output": 0, "cache_read": 0, "cache_creation": 0, "cost": 0.0}
        w = week_map[wk]
        w["input"] += t["input"]; w["output"] += t["output"]
        w["cache_read"] += t["cache_read"]; w["cache_creation"] += t["cache_creation"]
        w["cost"] += t["cost"]
    weeks = sorted(week_map.values(), key=lambda x: x["week"])

    sessions = sorted(sess_map.values(), key=lambda x: -x["cost"])

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "log_dir": str(log_dir),
        "pricing": PRICING,
        "pricing_source": PRICING_DOCS_URL,
        "files_parsed": len(files),
        "skipped_lines": skipped_lines,
        "summary": summary,
        "projects": projects,
        "models": models,
        "weeks": weeks,
        "sessions": sessions,
    }


# ---------------------------------------------------------------------------
# HTML generation
# ---------------------------------------------------------------------------

def generate_html(data: dict, output_path: Path) -> None:
    json_str = json.dumps(data, default=str).replace("</", "<\\/")
    html = HTML_TEMPLATE.replace("__DATA_JSON__", json_str)
    output_path.write_text(html, encoding="utf-8")


# ---------------------------------------------------------------------------
# --inspect (schema discovery)
# ---------------------------------------------------------------------------

def run_inspect(log_dir: Path) -> None:
    files = find_jsonl_files(log_dir)
    if not files:
        sys.exit(f"Error: no .jsonl files found in {log_dir}")
    print(f"\nFound {len(files)} .jsonl file(s) under {log_dir}\n")

    first_file = files[0]
    print(f"Inspecting: {first_file.relative_to(log_dir)}\n")

    line_types: dict[str, int] = {}
    first_record = None
    total_lines = 0
    skipped = 0

    with open(first_file) as f:
        for raw in f:
            total_lines += 1
            record = parse_line(raw)
            if record is None:
                skipped += 1
                continue
            ltype = record.get("type", "<missing>")
            line_types[ltype] = line_types.get(ltype, 0) + 1
            if first_record is None and extract_turn(record) is not None:
                first_record = record

    print(f"Total lines: {total_lines}  |  Malformed/skipped: {skipped}")
    print("\nLine type distribution:")
    for ltype, count in sorted(line_types.items(), key=lambda x: -x[1]):
        print(f"  {ltype!r:30s} {count}")

    if first_record is None:
        print("\n[!] No usage-bearing record found in this file.")
        return

    print("\n" + "=" * 60)
    print("FIRST USAGE-BEARING RECORD (full, pretty-printed):")
    print("=" * 60)
    print(json.dumps(first_record, indent=2, default=str))

    turn = extract_turn(first_record)
    print("\n" + "=" * 60)
    print("NORMALIZED TURN:")
    print("=" * 60)
    print(json.dumps(turn, indent=2))

    cost, unpriced = cost_for_turn(turn)
    print(f"\nCost: ${cost:.6f}  |  Unpriced: {unpriced}")
    print("\n[Inspect complete — exiting.]\n")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="Parse Claude Code token usage logs.")
    parser.add_argument(
        "--log-dir", type=Path, default=DEFAULT_LOG_DIR,
        help=f"Path to Claude projects directory (default: {DEFAULT_LOG_DIR})",
    )
    parser.add_argument("--inspect", action="store_true",
        help="Dump one parsed record and validate schema, then exit.")
    parser.add_argument("--output", type=Path, default=Path("dashboard.html"),
        help="HTML output path (default: ./dashboard.html).")
    parser.add_argument("--json", action="store_true",
        help="Dump aggregated JSON to stdout instead of generating HTML.")
    args = parser.parse_args()

    global PRICING
    pricing, pricing_live = _fetch_pricing_live()
    PRICING = pricing
    if pricing_live:
        print(f"Pricing: fetched live from {PRICING_DOCS_URL}")
    else:
        print(f"Pricing: using hardcoded fallback (could not fetch {PRICING_DOCS_URL})")

    log_dir = args.log_dir.expanduser().resolve()
    if not log_dir.exists():
        sys.exit(f"Error: log directory not found: {log_dir}")
    if not log_dir.is_dir():
        sys.exit(f"Error: not a directory: {log_dir}")

    if args.inspect:
        run_inspect(log_dir)
        return

    data = parse_all(log_dir)

    if args.json:
        print(json.dumps(data, indent=2, default=str))
        return

    generate_html(data, args.output)
    s = data["summary"]
    print(
        f"Generated {args.output}  "
        f"({data['files_parsed']} files · "
        f"${s['total_cost']:.2f} total · "
        f"${s['cache_savings']:.2f} saved · "
        f"{s['cache_savings_pct']:.1f}% cache hit rate)"
    )


if __name__ == "__main__":
    main()
