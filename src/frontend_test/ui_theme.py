"""Shared theme shell for the overview and the per-run accordion report.

The layout and class names stay those already designed in html_report.py /
history_store.py (accordion rows, summary tiles, day-row master-detail).
This module only supplies the visual chrome from the 2026-09-22 mockups:
app shell, left nav, top bar. Test Run is the entry point that
opens a day's run history; newest days are listed first.
"""

import html as html_module

# Bright status hues used by charts, dots, and (via CSS vars) badges.
COLOR_HEX = {"good": "#22c55e", "danger": "#ef4444", "warning": "#f97316", "skipped": "#eab308"}
COLOR_BG = {"good": "#166534", "danger": "#991b1b", "warning": "#c2410c", "skipped": "#854d0e"}
COLOR_BORDER = {"good": "#4ade80", "danger": "#f87171", "warning": "#fb923c", "skipped": "#facc15"}


def status_style(color_key: str) -> str:
    """Inline style that follows the active theme (dark or light)."""
    return (
        f"background:var(--status-{color_key}-bg);"
        f"border-color:var(--status-{color_key}-border);"
        f"color:var(--status-{color_key})"
    )


DARK_CSS = """
:root, html[data-theme="dark"] {
  --bg: #070b14;
  --bg-elevated: #0c1220;
  --card: #101828;
  --card-2: #121c2e;
  --border: #1c2740;
  --text: #e8edf5;
  --muted: #8b95a8;
  --good: #22c55e;
  --danger: #ef4444;
  --warning: #f97316;
  --skipped: #eab308;
  --accent: #60a5fa;
  --hover: #162033;
  --active: #1e3a5f;
  --inset: #070b14;
  --status-good: #ffffff;
  --status-danger: #ffffff;
  --status-warning: #ffffff;
  --status-skipped: #1c1917;
  --status-good-bg: #16a34a;
  --status-danger-bg: #ef4444;
  --status-warning-bg: #f97316;
  --status-skipped-bg: #eab308;
  --status-good-border: #4ade80;
  --status-danger-border: #f87171;
  --status-warning-border: #fb923c;
  --status-skipped-border: #facc15;
  --brand: #2563eb;
  --sidebar: 228px;
}
html[data-theme="light"] {
  --bg: #f1f5f9;
  --bg-elevated: #ffffff;
  --card: #ffffff;
  --card-2: #f8fafc;
  --border: #e2e8f0;
  --text: #0f172a;
  --muted: #64748b;
  --good: #16a34a;
  --danger: #dc2626;
  --warning: #ea580c;
  --skipped: #ca8a04;
  --accent: #2563eb;
  --hover: #eef2f7;
  --active: #dbeafe;
  --inset: #f8fafc;
  --status-good: #ffffff;
  --status-danger: #ffffff;
  --status-warning: #ffffff;
  --status-skipped: #1c1917;
  --status-good-bg: #16a34a;
  --status-danger-bg: #dc2626;
  --status-warning-bg: #ea580c;
  --status-skipped-bg: #eab308;
  --status-good-border: #22c55e;
  --status-danger-border: #ef4444;
  --status-warning-border: #f97316;
  --status-skipped-border: #eab308;
  --brand: #2563eb;
}
* { box-sizing: border-box; }
html, body { margin: 0; padding: 0; background: var(--bg); color: var(--text);
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }
a { color: var(--accent); }
.app-shell { display: flex; min-height: 100vh; }
.sidebar {
  width: var(--sidebar); flex-shrink: 0; background: var(--bg-elevated);
  border-right: 1px solid var(--border); padding: 20px 14px; position: sticky; top: 0; height: 100vh;
}
.brand { display: flex; gap: 10px; align-items: center; padding: 4px 8px 20px; }
.brand-mark {
  width: 32px; height: 32px; border-radius: 10px; background: var(--brand);
  display: flex; align-items: center; justify-content: center; font-size: 16px; flex-shrink: 0;
}
.brand-name { font-weight: 700; font-size: 14px; letter-spacing: -0.01em; }
.brand-sub { font-size: 10.5px; color: var(--muted); margin-top: 2px; }
.nav-item {
  display: flex; align-items: center; gap: 10px; padding: 9px 12px; border-radius: 8px;
  color: var(--muted); text-decoration: none; font-size: 13.5px; font-weight: 500; margin-bottom: 4px;
}
.nav-item:hover { background: var(--hover); color: var(--text); }
.nav-item.active { background: var(--active); color: var(--text); }
.nav-icon { width: 16px; text-align: center; opacity: 0.85; }
.main { flex: 1; min-width: 0; padding: 22px 28px 80px; }
.topbar { display: flex; justify-content: space-between; align-items: flex-start; gap: 16px; margin-bottom: 22px; }
.topbar-title { font-size: 20px; font-weight: 700; margin: 0 0 4px; }
.topbar-sub { color: var(--muted); font-size: 12.5px; margin: 0; }
.topbar-right { display: flex; align-items: center; gap: 14px; color: var(--muted); font-size: 12.5px; }
.live-dot { width: 7px; height: 7px; border-radius: 50%; background: var(--good); display: inline-block; margin-right: 6px; box-shadow: 0 0 0 3px color-mix(in srgb, var(--good) 25%, transparent); }
.theme-toggle {
  width: 32px; height: 32px; border-radius: 50%; border: 1px solid var(--border);
  background: transparent; color: var(--text); cursor: pointer; font-size: 14px;
  display: inline-flex; align-items: center; justify-content: center;
}
.theme-toggle:hover { background: var(--hover); }
.theme-toggle-moon { display: none; }
html[data-theme="light"] .theme-toggle-sun { display: none; }
html[data-theme="light"] .theme-toggle-moon { display: inline; }
.pill-chip { border: 1px solid var(--border); background: var(--card); border-radius: 999px; padding: 5px 10px; font-size: 12px; color: var(--muted); }
.view { display: none; }
.view.active { display: block; }
.card { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 16px 18px; }
.card h2, .section-heading { font-size: 14px; font-weight: 700; margin: 0 0 12px; color: var(--text); }
.muted { color: var(--muted); }
.empty-state { color: var(--muted); background: var(--card); border: 1px solid var(--border); border-radius: 8px; padding: 20px; }

/* KPI tiles -- used by both report summary-tiles and overview stats-grid */
.summary-tiles, .stats-grid { display: grid; grid-template-columns: repeat(5, 1fr); gap: 12px; margin: 0 0 18px; }
.summary-tile .tile-label {
  position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0,0,0,0);
}
.summary-tile, .stat-tile {
  background: var(--card); border: 1px solid var(--border); border-radius: 14px;
  padding: 16px 18px 14px; display: flex; flex-direction: column; gap: 8px;
}
.summary-tile { align-items: flex-start; border-width: 1px; box-shadow: none; position: relative; }
.stat-head { display: flex; align-items: center; justify-content: flex-start; gap: 10px; }
.stat-badge {
  width: 22px; height: 22px; border-radius: 50%; flex-shrink: 0;
  display: inline-flex; align-items: center; justify-content: center;
  font-size: 11px; font-weight: 700; border: 1.5px solid;
}
.stat-badge-good { color: var(--status-good); border-color: var(--status-good-border); background: var(--status-good-bg); }
.stat-badge-danger { color: var(--status-danger); border-color: var(--status-danger-border); background: var(--status-danger-bg); }
.stat-badge-warning { color: var(--status-warning); border-color: var(--status-warning-border); background: var(--status-warning-bg); }
.stat-badge-skipped { color: var(--status-skipped); border-color: var(--status-skipped-border); background: var(--status-skipped-bg); }
.stat-badge-rate, .stat-badge-duration { color: var(--accent); border-color: var(--accent); background: color-mix(in srgb, var(--accent) 16%, transparent); }
.tile-icon { font-size: 14px; font-weight: 700; }
.stat-value-row { display: flex; align-items: baseline; gap: 8px; }
.tile-count, .stat-value { font-size: 28px; font-weight: 700; color: var(--text); line-height: 1.1; }
.tile-count-good, .stat-value-good { color: var(--good); }
.tile-count-danger, .stat-value-danger { color: var(--danger); }
.tile-count-skipped, .stat-value-skipped { color: var(--skipped); }
.tile-label, .stat-label { font-size: 13px; font-weight: 500; letter-spacing: 0; color: var(--muted); text-transform: none; }
.stat-label-good { color: var(--good); }
.stat-label-danger { color: var(--danger); }
.stat-label-skipped { color: var(--skipped); }
.tile-pct { font-size: 13px; color: var(--muted); font-weight: 500; }
.stat-delta { font-size: 12px; color: var(--muted); }
.stat-delta.up { color: var(--good); }
.stat-delta.down { color: var(--danger); }
.stat-delta.flat { color: var(--muted); }
.stability-score-card {
  flex-direction: row; align-items: center; gap: 14px;
  border-color: color-mix(in srgb, var(--accent) 50%, var(--border));
  box-shadow: 0 0 0 1px color-mix(in srgb, var(--accent) 16%, transparent);
}
.stability-score-icon { color: var(--accent); display: inline-flex; flex-shrink: 0; }
.stability-score-value { font-size: 28px; font-weight: 700; color: var(--accent); line-height: 1.1; }
.stability-score-label { font-size: 11px; font-weight: 700; letter-spacing: 0.06em; color: var(--accent); margin-top: 4px; }
.stability-score-info { font-weight: 400; opacity: 0.75; }

/* Charts */
.chart-row { display: grid; grid-template-columns: 2fr 1fr; gap: 14px; margin: 0 0 16px; }
.chart-row-3 { display: grid; grid-template-columns: 1.2fr 1fr 1fr; gap: 14px; margin: 0 0 16px; }
.donut-card, .trend-card {
  background: var(--card); border: 1px solid var(--border); border-radius: 12px;
  box-shadow: none; margin: 0;
}
.donut-card { padding: 18px 22px; display: flex; flex-direction: column; align-items: stretch; gap: 12px; }
.donut-body { display: flex; align-items: center; gap: 28px; }
.donut { width: 96px; height: 96px; border-radius: 50%; flex-shrink: 0; display: flex; align-items: center; justify-content: center; }
.chart-legend { display: flex; flex-wrap: wrap; gap: 14px; font-size: 12px; color: var(--muted); }
.donut-hole { width: 64px; height: 64px; border-radius: 50%; background: var(--card); display: flex; flex-direction: column; align-items: center; justify-content: center; }
.donut-score { font-size: 16px; font-weight: 700; }
.donut-score-label { font-size: 9px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.03em; }
.donut-legend { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 8px; font-size: 13.5px; }
.donut-legend li { display: flex; align-items: center; gap: 8px; }
.legend-dot { width: 10px; height: 10px; border-radius: 50%; display: inline-block; }
.legend-pct { color: var(--muted); font-size: 12.5px; }
.trend-card { padding: 14px 16px; display: flex; flex-direction: column; gap: 10px; justify-content: center; }
.trend-label { font-size: 12px; font-weight: 600; color: var(--muted); }
.trend-score-label { font-size: 10px; font-weight: 700; }
.trend-date-label { font-size: 9px; fill: var(--muted); }

/* Filters / search (report) */
.filter-row { display: flex; flex-wrap: wrap; gap: 8px; margin: 0 0 10px; }
.filter-chip {
  border: 1px solid var(--border); background: var(--card); color: var(--text);
  border-radius: 999px; padding: 6px 14px; font-size: 12.5px; font-weight: 600;
  cursor: pointer; opacity: 0.75; transition: opacity .15s;
}
.filter-chip:hover { opacity: 1; }
.filter-chip.active { opacity: 1; box-shadow: 0 0 0 1px var(--accent); }
.filter-chip-count { font-weight: 400; opacity: 0.85; margin-left: 4px; }
.count-pill {
  display: inline-block; margin-left: 4px; padding: 1px 7px; border-radius: 999px;
  font-weight: 700; font-size: 11px; border: 1px solid; opacity: 1;
}
.count-failed {
  color: var(--status-danger); background: var(--status-danger-bg);
  border-color: var(--status-danger-border);
}
.count-skipped {
  color: var(--status-skipped); background: var(--status-skipped-bg);
  border-color: var(--status-skipped-border);
}
.search-row { margin: 0 0 18px; }
#scenario-search {
  width: 100%; padding: 9px 14px; border: 1px solid var(--border); border-radius: 8px;
  font-size: 13.5px; background: var(--card); color: var(--text);
}
#scenario-search::placeholder { color: var(--muted); }

/* Accordion report rows */
.accordion-list { display: flex; flex-direction: column; gap: 10px; }
.accordion-row {
  display: flex; align-items: center; gap: 12px; background: var(--card);
  border: 1px solid var(--border); border-radius: 10px; padding: 12px 16px;
  cursor: pointer; box-shadow: none;
}
.accordion-row:hover { background: var(--hover); }
.accordion-row.expanded { border-bottom-left-radius: 0; border-bottom-right-radius: 0; border-color: var(--border); }
.accordion-row.expanded[data-status="failed"] { border-color: var(--danger); }
.row-status-icon { font-size: 16px; flex-shrink: 0; }
.row-title-block { flex: 1; min-width: 0; display: flex; flex-direction: column; }
.row-name { font-weight: 600; font-size: 14px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.row-meta { color: var(--muted); font-size: 11.5px; }
.row-duration { color: var(--muted); font-size: 12.5px; font-family: ui-monospace, monospace; flex-shrink: 0; }
.row-caret { color: var(--muted); font-size: 11px; flex-shrink: 0; }
.accordion-content {
  display: none; background: var(--inset); border: 1px solid var(--border); border-top: none;
  border-radius: 0 0 10px 10px; padding: 16px 20px; margin-top: -10px;
}
.accordion-content.expanded { display: block; }
.accordion-row.expanded[data-status="failed"] + .accordion-content { border-color: var(--danger); }
.status-badge { font-size: 11px; font-weight: 700; padding: 4px 10px; border-radius: 999px; border: 1px solid; text-transform: uppercase; letter-spacing: 0.03em; flex-shrink: 0; white-space: nowrap; }
.assertion-block h4, .diagnostics-box h4, .artifacts-heading { font-size: 11px; font-weight: 700; letter-spacing: 0.04em; color: var(--muted); margin: 12px 0 6px; }
.category-description { color: var(--muted); font-size: 13.5px; margin: 0 0 14px; }
.datadog-link { font-size: 12px; font-weight: 600; color: #c4b5fd; text-decoration: none; background: #1e1b4b; padding: 6px 12px; border-radius: 999px; align-self: flex-start; }
.datadog-link:hover { text-decoration: underline; }
.datadog-link.disabled { color: var(--muted); background: var(--inset); opacity: 0.6; cursor: not-allowed; pointer-events: none; }
.detail-top { display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 12px; margin: 12px 0; }
.detail-bottom { display: grid; grid-template-columns: minmax(200px, 0.7fr) 1.5fr; gap: 16px; margin: 12px 0; align-items: start; }
.dev-details-block { position: relative; margin: 0 0 14px; }
.dev-details-block h4 { font-size: 11px; font-weight: 700; letter-spacing: 0.04em; color: var(--muted); margin: 0 0 6px; }
.dev-details-block pre { white-space: pre-wrap; word-break: break-all; background: var(--inset); color: var(--text); padding: 10px 12px; border-radius: 6px; border: 1px solid var(--border); font-size: 12.5px; margin: 0; }
.dev-details-copy { position: absolute; top: -4px; right: 0; }
.steps-list { list-style: none; margin: 0; padding: 0; }
.steps-list li { display: flex; align-items: center; gap: 8px; padding: 6px 0; font-size: 13px; border-bottom: 1px solid var(--border); }
.steps-list li:last-child { border-bottom: none; }
.step-ok { color: var(--good); }
.step-fail { color: var(--danger); }
.step-skip { color: var(--skipped); }
.artifact-cards { display: flex; flex-direction: column; gap: 10px; }
.artifact-row { display: grid; gap: 10px; }
.artifact-row-media { grid-template-columns: repeat(4, 1fr); }
.artifact-row-diagnostics { grid-template-columns: repeat(3, 1fr); }
.artifact-card { background: var(--inset); border: 1px solid var(--border); border-radius: 8px; padding: 10px; display: flex; flex-direction: column; gap: 8px; min-height: 88px; }
.artifact-card-count { font-size: 12px; color: var(--text); font-weight: 600; }
.artifact-card-label { font-size: 11px; font-weight: 700; letter-spacing: 0.04em; color: var(--muted); text-transform: uppercase; position: relative; display: inline-flex; align-items: center; gap: 5px; }
.info-icon { display: inline-flex; font-size: 12px; font-weight: 400; text-transform: none; letter-spacing: 0; color: var(--muted); cursor: help; position: relative; }
.info-popover {
  display: none; position: absolute; left: 0; top: 100%; margin-top: 8px; z-index: 30;
  width: 240px; background: var(--card-2); border: 1px solid var(--border); border-radius: 8px;
  padding: 10px 12px; font-size: 11.5px; font-weight: 400; text-transform: none; letter-spacing: 0;
  color: var(--text); text-align: left; box-shadow: 0 10px 28px rgba(0,0,0,0.4);
}
.info-popover strong { display: block; font-size: 10.5px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.04em; color: var(--muted); margin-bottom: 6px; }
.info-popover ul { margin: 0 0 8px; padding-left: 16px; }
.info-popover li { margin: 3px 0; line-height: 1.35; }
.info-popover-hint { display: block; color: var(--muted); font-size: 10.5px; border-top: 1px solid var(--border); padding-top: 6px; }
.info-icon:hover .info-popover, .info-icon:focus .info-popover, .info-icon:focus-within .info-popover { display: block; }
.artifact-card .thumb { width: 100%; height: 90px; }
.diagnostics-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin: 12px 0; }
.diagnostics-box { background: var(--inset); border: 1px solid var(--border); border-radius: 8px; padding: 10px 14px; }
.diagnostics-box h4 { color: #9aa3ad; }
.diagnostics-box ul { list-style: none; margin: 0; padding: 0; font-family: ui-monospace, monospace; font-size: 11.5px; }
.diagnostics-console ul li { color: #ff8a8a; margin: 3px 0; }
.diagnostics-network ul li { color: #ffb454; margin: 3px 0; }
.diagnostics-empty { color: var(--muted); font-size: 11.5px; font-family: ui-monospace, monospace; }
.assertion-block pre { white-space: pre-wrap; background: var(--inset); color: var(--text); padding: 8px; border-radius: 6px; border: 1px solid var(--border); }
.assertion-split { display: grid; grid-template-columns: 90px 1fr; gap: 6px 10px; margin: 0 0 10px; font-size: 13px; }
.assertion-split dt { color: var(--muted); font-weight: 700; }
.assertion-split dd { margin: 0; font-family: ui-monospace, monospace; }
.network-table { width: 100%; border-collapse: collapse; font-size: 12px; margin: 4px 0 0; }
.network-table th { text-align: left; color: var(--muted); font-size: 10px; text-transform: uppercase; letter-spacing: 0.04em; padding: 4px 6px; border-bottom: 1px solid var(--border); }
.network-table td { padding: 5px 6px; border-bottom: 1px solid var(--border); word-break: break-all; }
.thumb-row { display: flex; gap: 10px; margin-top: 8px; align-items: center; flex-wrap: wrap; }
.thumb { width: 160px; height: 120px; object-fit: cover; border: 1px solid var(--border); border-radius: 6px; cursor: pointer; }
.video-thumb { background: var(--inset); display: flex; align-items: center; justify-content: center; color: var(--text); font-size: 22px; }
.artifact-link { font-size: 12px; font-weight: 600; color: var(--muted); text-decoration: none; background: var(--hover); padding: 6px 12px; border-radius: 999px; align-self: center; border: none; font-family: inherit; cursor: pointer; }
.artifact-link:hover { text-decoration: underline; }
.no-evidence { color: var(--warning); background: var(--status-warning-bg); border: 1px solid var(--status-warning-border); border-radius: 6px; padding: 8px 12px; font-size: 12px; }
#lightbox { display: none; position: fixed; inset: 0; background: rgba(0,0,0,0.85); z-index: 1000; align-items: center; justify-content: center; }
#lightbox.open { display: flex; }
#lightbox img, #lightbox video { max-width: 90vw; max-height: 90vh; border-radius: 8px; }
#lightbox-close { position: absolute; top: 20px; right: 28px; color: white; font-size: 28px; cursor: pointer; }
.lightbox-panel { background: var(--card); border-radius: 10px; width: min(720px, 90vw); max-height: 80vh; display: flex; flex-direction: column; overflow: hidden; }
.lightbox-panel-header { display: flex; align-items: center; justify-content: space-between; padding: 14px 18px; border-bottom: 1px solid var(--border); flex-shrink: 0; }
.lightbox-panel-header h4 { margin: 0; font-size: 13px; font-weight: 700; letter-spacing: 0.04em; color: var(--text); }
.lightbox-panel-body { padding: 14px 18px; overflow-y: auto; font-size: 12.5px; color: var(--text); }
.lightbox-panel-body ul { margin: 0; padding-left: 18px; }
.lightbox-panel-body li { margin: 4px 0; word-break: break-word; }
.lightbox-panel-body pre { white-space: pre-wrap; word-break: break-word; margin: 0; }
.lightbox-panel-body table { width: 100%; }

/* Overview master-detail + run cards */
.sort-control { font-size: 13px; color: var(--muted); margin: 0 0 12px; display: flex; align-items: center; gap: 8px; }
.sort-btn { border: 1px solid var(--border); background: var(--card); color: var(--text); border-radius: 6px; padding: 5px 12px; font-size: 12.5px; font-weight: 600; cursor: pointer; opacity: 0.7; }
.sort-btn.active { opacity: 1; background: var(--active); border-color: var(--accent); color: var(--text); }
.master-detail { display: flex; gap: 20px; align-items: flex-start; }
.scenario-list { flex: 0 0 260px; background: var(--card); border: 1px solid var(--border); border-radius: 10px; overflow: hidden; max-height: 640px; overflow-y: auto; }
.day-row { display: flex; flex-direction: column; gap: 4px; padding: 12px 14px; border-bottom: 1px solid var(--border); cursor: pointer; }
.day-row:hover { background: var(--hover); }
.day-row.active { background: var(--active); border-left: 3px solid var(--accent); }
.day-date { font-weight: 600; font-size: 13.5px; }
.day-run-count { color: var(--muted); font-size: 11.5px; }
.score-badge { font-size: 12px; font-weight: 700; padding: 2px 8px; border-radius: 999px; border: 1px solid; align-self: flex-start; }
.scenario-detail { flex: 1; min-width: 0; }
.day-detail-panel { display: none; }
.day-detail-panel.active { display: block; }
.run-card { background: var(--card); border: 1px solid var(--border); border-left: 4px solid; border-radius: 10px; padding: 14px 18px; margin: 10px 0; }
.run-card:hover { border-color: var(--accent); }
.run-card-header { display: flex; justify-content: space-between; align-items: center; }
.run-date { font-weight: 600; font-size: 14px; }
.run-pills { display: flex; gap: 8px; margin: 10px 0; flex-wrap: wrap; }
.pill { font-size: 12px; font-weight: 600; padding: 3px 10px; border-radius: 999px; border: 1px solid; }
.run-links { display: flex; justify-content: space-between; align-items: center; margin-top: 6px; }
.view-link { font-size: 12.5px; font-weight: 600; color: var(--accent); text-decoration: none; }
.view-link:hover { text-decoration: underline; }
.download-link { font-size: 12px; color: var(--muted); text-decoration: none; }
.download-link:hover { text-decoration: underline; }

/* Test Run / day's run tables -- newest first */
.runs-table-wrap { overflow-x: auto; }
.runs-table { width: 100%; border-collapse: collapse; font-size: 13px; }
.runs-table th { text-align: left; color: var(--muted); font-size: 11px; letter-spacing: 0.04em; text-transform: uppercase; font-weight: 600; padding: 8px 10px; border-bottom: 1px solid var(--border); }
.runs-table td { padding: 11px 10px; border-bottom: 1px solid var(--border); vertical-align: middle; }
.runs-table tr:hover td { background: var(--hover); }
.run-id-cell { display: flex; flex-direction: column; gap: 2px; }
.run-id-cell strong { font-weight: 600; }
.status-dot { width: 8px; height: 8px; border-radius: 50%; display: inline-block; margin-right: 8px; }
.view-btn {
  display: inline-flex; align-items: center; gap: 6px; border: 1px solid var(--border);
  background: transparent; color: var(--text); border-radius: 8px; padding: 5px 10px;
  font-size: 12.5px; font-weight: 600; text-decoration: none;
}
.view-btn:hover { background: var(--hover); }
.status-pill { font-size: 11px; font-weight: 700; padding: 3px 8px; border-radius: 999px; border: 1px solid; text-transform: uppercase; }
.insights-list { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 12px; font-size: 13px; }
.insights-list li { display: flex; gap: 8px; align-items: flex-start; }
.suite-table { width: 100%; border-collapse: collapse; font-size: 13px; }
.suite-table th { text-align: left; color: var(--muted); font-size: 11px; text-transform: uppercase; letter-spacing: 0.04em; padding: 6px 8px; border-bottom: 1px solid var(--border); }
.suite-table td { padding: 8px; border-bottom: 1px solid var(--border); }
.fail-bar { height: 6px; background: var(--border); border-radius: 99px; overflow: hidden; }
.fail-bar > span { display: block; height: 100%; background: var(--danger); }
.header-banner { display: none; } /* kept in DOM for older selectors; chrome is the topbar */
.back-to-overview { color: var(--muted); font-size: 13px; text-decoration: none; }
.back-to-overview:hover { color: var(--text); text-decoration: underline; }
.meta { color: var(--muted); margin: 0; font-size: 13px; }
.run-number { font-weight: 500; opacity: 0.85; font-size: 14px; }

/* Report header -- compact bar matching the attached mockup */
.report-topbar {
  display: flex; justify-content: space-between; align-items: center; gap: 16px;
  background: var(--card); border: 1px solid var(--border); border-radius: 16px;
  padding: 14px 20px; margin-bottom: 22px;
}
.report-brand { display: flex; align-items: center; gap: 12px; min-width: 0; }
.report-brand-mark {
  width: 40px; height: 40px; border-radius: 12px; background: var(--brand);
  display: flex; align-items: center; justify-content: center; font-size: 18px; flex-shrink: 0;
}
.report-brand-row { display: flex; align-items: baseline; gap: 10px; }
.report-brand-name { font-size: 16px; font-weight: 700; margin: 0; }
.report-meta { color: var(--muted); font-size: 12.5px; margin: 4px 0 0; }
.report-topbar-right { display: flex; align-items: center; gap: 16px; color: var(--muted); font-size: 13px; flex-shrink: 0; }
.report-history-btn {
  display: inline-flex; align-items: center; gap: 8px; color: var(--muted);
  text-decoration: none; font-size: 13px; font-weight: 500;
}
.report-history-btn:hover { color: var(--text); }
.report-history-icon {
  width: 28px; height: 28px; border-radius: 50%; border: 1px solid var(--border);
  display: inline-flex; align-items: center; justify-content: center; font-size: 13px;
}

tr.is-filtered { display: none !important; }

/* Test Run / overview pagination */
.pager {
  display: flex; align-items: center; justify-content: flex-end; flex-wrap: wrap;
  gap: 6px; padding: 14px 2px 2px; font-size: 12.5px; color: var(--muted);
}
.pager-btn, .pager-num {
  min-width: 28px; height: 28px; padding: 0 8px; border-radius: 6px;
  border: 1px solid var(--border); background: var(--card); color: var(--text);
  cursor: pointer; font-size: 12.5px; font-weight: 600;
}
.pager-btn:hover, .pager-num:hover { background: var(--hover); }
.pager-num.active { background: var(--active); border-color: var(--accent); }
.pager-btn:disabled { opacity: 0.4; cursor: default; }
.pager-meta { margin-left: 8px; }

@media (max-width: 960px) {
  .sidebar { display: none; }
  .summary-tiles, .stats-grid { grid-template-columns: repeat(2, 1fr); }
  .chart-row, .chart-row-3 { grid-template-columns: 1fr; }
  .diagnostics-grid, .detail-top, .detail-bottom { grid-template-columns: 1fr; }
  .artifact-row-media, .artifact-row-diagnostics { grid-template-columns: repeat(2, 1fr); }
  .master-detail { flex-direction: column; }
  .scenario-list { flex: 1 1 auto; max-height: 300px; }
}
"""

NAV_ITEMS = (
    ("overview", "⌂", "Overview"),
    ("test-runs", "☰", "Test Run"),
    ("test-suites", "▦", "Test Suites"),
)


def sidebar_html(active: str, overview_href: str) -> str:
    """active is one of NAV_ITEMS ids. overview_href is the path to overview.html
    from the page being rendered ('.' on the overview itself, '../overview.html'
    from a per-run report)."""
    items = []
    for nav_id, icon, label in NAV_ITEMS:
        href = overview_href if nav_id == "overview" else f"{overview_href}#{nav_id}"
        cls = "nav-item active" if nav_id == active else "nav-item"
        items.append(
            f'<a class="{cls}" href="{html_module.escape(href)}" data-nav="{nav_id}">'
            f'<span class="nav-icon">{icon}</span>{html_module.escape(label)}</a>'
        )
    return (
        '<aside class="sidebar"><div class="brand"><div class="brand-mark">◎</div>'
        '<div><div class="brand-name">Messaging Canary Frontend</div>'
        '<div class="brand-sub">Automated E2E Test Monitoring</div></div></div>'
        f'<nav>{"".join(items)}</nav></aside>'
    )


def theme_toggle_html() -> str:
    return (
        '<button type="button" class="theme-toggle" onclick="toggleTheme()" '
        'title="Toggle light mode" aria-label="Toggle light mode">'
        '<span class="theme-toggle-sun">☀</span><span class="theme-toggle-moon">☾</span>'
        "</button>"
    )


def topbar_right_html(generated_at: str, extra: str = "") -> str:
    return (
        '<div class="topbar-right">'
        f'<span><span class="live-dot"></span>Live</span>'
        f'<span>Last updated: {html_module.escape(generated_at)}</span>'
        f'<span class="pill-chip">Last 15 days</span>'
        f"{extra}{theme_toggle_html()}</div>"
    )


def app_document(title: str, body_main: str, sidebar: str, extra_js: str = "") -> str:
    return f"""<!doctype html>
<html data-theme="dark"><head><meta charset="utf-8"><title>{title}</title>
<style>{DARK_CSS}</style>
<script>
(function() {{
  try {{
    const stored = localStorage.getItem('canary-theme');
    if (stored === 'light' || stored === 'dark') {{
      document.documentElement.setAttribute('data-theme', stored);
    }} else if (window.matchMedia && matchMedia('(prefers-color-scheme: light)').matches) {{
      document.documentElement.setAttribute('data-theme', 'light');
    }}
  }} catch (e) {{}}
}})();
</script>
</head>
<body>
<div class="app-shell">
{sidebar}
<main class="main">
{body_main}
</main>
</div>
<script>
function showView(id) {{
  document.querySelectorAll('.view').forEach(v => v.classList.toggle('active', v.id === 'view-' + id));
  document.querySelectorAll('.nav-item').forEach(n => n.classList.toggle('active', n.dataset.nav === id));
}}
function applyHash() {{
  const id = (location.hash || '#overview').replace('#','');
  if (document.getElementById('view-' + id)) showView(id);
}}
function toggleTheme() {{
  const next = document.documentElement.getAttribute('data-theme') === 'light' ? 'dark' : 'light';
  document.documentElement.setAttribute('data-theme', next);
  try {{ localStorage.setItem('canary-theme', next); }} catch (e) {{}}
}}
function initPagers() {{
  document.querySelectorAll('.pager').forEach(pager => {{
    const table = document.getElementById(pager.getAttribute('data-table'));
    if (!table) return;
    const pageSize = parseInt(pager.getAttribute('data-page-size') || '10', 10);
    const visibleRows = () => Array.from(table.querySelectorAll('tbody tr')).filter(r => !r.classList.contains('is-filtered'));
    const render = () => {{
      const rows = visibleRows();
      let page = parseInt(pager.dataset.page || '1', 10);
      const pageCount = Math.max(1, Math.ceil(rows.length / pageSize) || 1);
      if (page > pageCount) page = pageCount;
      if (page < 1) page = 1;
      pager.dataset.page = String(page);
      Array.from(table.querySelectorAll('tbody tr')).forEach(row => {{
        if (row.classList.contains('is-filtered')) row.style.display = 'none';
      }});
      rows.forEach((row, i) => {{
        row.style.display = (i >= (page - 1) * pageSize && i < page * pageSize) ? '' : 'none';
      }});
      const nums = pager.querySelector('.pager-numbers');
      if (nums) {{
        nums.innerHTML = '';
        for (let i = 1; i <= pageCount; i++) {{
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'pager-num' + (i === page ? ' active' : '');
          btn.textContent = String(i);
          btn.onclick = () => {{ pager.dataset.page = String(i); render(); }};
          nums.appendChild(btn);
        }}
      }}
      const meta = pager.querySelector('.pager-meta');
      if (meta) meta.textContent = 'Page ' + page + ' of ' + pageCount;
      const prev = pager.querySelector('[data-dir="-1"]');
      const next = pager.querySelector('[data-dir="1"]');
      if (prev) prev.disabled = page <= 1;
      if (next) next.disabled = page >= pageCount;
    }};
    if (!pager.dataset.bound) {{
      pager.dataset.bound = '1';
      pager.dataset.page = pager.dataset.page || '1';
      pager.querySelectorAll('.pager-btn').forEach(btn => {{
        btn.addEventListener('click', () => {{
          const rows = visibleRows();
          const pageCount = Math.max(1, Math.ceil(rows.length / pageSize) || 1);
          let page = parseInt(pager.dataset.page || '1', 10);
          page = Math.min(pageCount, Math.max(1, page + parseInt(btn.getAttribute('data-dir'), 10)));
          pager.dataset.page = String(page);
          render();
        }});
      }});
    }}
    render();
  }});
}}
function sortRuns(direction) {{
  document.querySelectorAll('.runs-table').forEach(table => {{
    const tbody = table.tBodies[0];
    if (!tbody) return;
    const rows = Array.from(tbody.querySelectorAll('tr[data-added]'));
    if (!rows.length) return;
    rows.sort((a, b) => {{
      const cmp = a.dataset.added.localeCompare(b.dataset.added);
      return direction === 'asc' ? cmp : -cmp;
    }});
    rows.forEach(r => tbody.appendChild(r));
  }});
  const desc = document.getElementById('sort-desc-btn');
  const asc = document.getElementById('sort-asc-btn');
  if (desc) desc.classList.toggle('active', direction === 'desc');
  if (asc) asc.classList.toggle('active', direction === 'asc');
  initPagers();
}}
window.addEventListener('hashchange', applyHash);
applyHash();
initPagers();
{extra_js}
</script>
</body></html>"""
