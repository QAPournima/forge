"""Static parts of the QualityHub report page: styles, filter script, labels."""

# The header mark: navy badge, white ring, teal check. Same mark as the QualityHub logo.
LOGO = (
    '<svg class="logo" viewBox="0 0 64 64" role="img" aria-label="QualityHub">'
    '<rect width="64" height="64" rx="16" fill="#0B1F33"/>'
    '<circle cx="32" cy="32" r="16" fill="none" stroke="#ffffff" stroke-width="5"/>'
    '<path d="M22.5 33.5 29 40.2 42.5 25" fill="none" stroke="#2EE6A6" stroke-width="5" '
    'stroke-linecap="round" stroke-linejoin="round"/>'
    "</svg>"
)

STYLE = """
:root{
  --bg:#f1f5f9;--card:#ffffff;--card-2:#f8fafc;--border:#dbe3ee;
  --text:#0f172a;--muted:#64748b;--good:#16a34a;--danger:#dc2626;--skipped:#ca8a04;
  --accent:#2563eb;--brand:#2563eb;--info:#7c3aed;
  --good-bg:rgba(22,163,74,.10);--danger-bg:rgba(220,38,38,.10);--skipped-bg:rgba(202,138,4,.12);
  --info-bg:rgba(124,58,237,.10);--muted-bg:rgba(100,116,139,.12);
  color-scheme:light;
}
@media (prefers-color-scheme:dark){
  :root:not([data-theme="light"]){
    --bg:#070b14;--card:#101828;--card-2:#121c2e;--border:#1c2740;
    --text:#e8edf5;--muted:#8b95a8;--good:#22c55e;--danger:#ef4444;--skipped:#eab308;
    --accent:#60a5fa;--info:#a78bfa;
    --good-bg:rgba(34,197,94,.12);--danger-bg:rgba(239,68,68,.12);--skipped-bg:rgba(234,179,8,.12);
    --info-bg:rgba(167,139,250,.14);--muted-bg:rgba(139,149,168,.14);
    color-scheme:dark;
  }
}
:root[data-theme="dark"]{
  --bg:#070b14;--card:#101828;--card-2:#121c2e;--border:#1c2740;
  --text:#e8edf5;--muted:#8b95a8;--good:#22c55e;--danger:#ef4444;--skipped:#eab308;
  --accent:#60a5fa;--info:#a78bfa;
  --good-bg:rgba(34,197,94,.12);--danger-bg:rgba(239,68,68,.12);--skipped-bg:rgba(234,179,8,.12);
  --info-bg:rgba(167,139,250,.14);--muted-bg:rgba(139,149,168,.14);
  color-scheme:dark;
}
*{box-sizing:border-box}
html,body{margin:0}
body{background:var(--bg);color:var(--text);font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;-webkit-text-size-adjust:100%}
.wrap{max-width:1180px;margin:0 auto;padding:20px max(16px,env(safe-area-inset-right)) 48px max(16px,env(safe-area-inset-left))}
code,pre{font:12.5px/1.45 ui-monospace,SFMono-Regular,Menlo,monospace}
pre{background:var(--card-2);border:1px solid var(--border);border-radius:8px;padding:10px 12px;white-space:pre-wrap;overflow-wrap:anywhere;margin:0 0 12px}
a{color:var(--accent)}
.report-topbar{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:12px;padding-bottom:16px;border-bottom:1px solid var(--border)}
.report-brand{display:flex;align-items:center;gap:10px;font-weight:700;font-size:15px}
.report-brand .logo{width:28px;height:28px;display:block;flex:none}
.run-number{color:var(--muted);font-weight:500;font-size:13px}
.status-badge{display:inline-flex;align-items:center;gap:6px;font-weight:600;font-size:12px;padding:4px 10px;border-radius:999px;white-space:nowrap}
h1{font-size:22px;margin:20px 0 4px}
.subtitle{color:var(--muted);margin:0 0 16px}
.score-bar{display:flex;height:10px;border-radius:999px;overflow:hidden;background:var(--border);margin:0 0 16px}
.score-bar .pass{background:var(--good)}.score-bar .fail{background:var(--danger)}.score-bar .skip{background:var(--skipped)}
.report-meta{background:var(--card);border:1px solid var(--border);border-radius:10px;padding:12px 16px;margin:0 0 16px}
.report-meta p{margin:2px 0}
.report-meta a{margin-right:12px}
.summary-tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:10px;margin-bottom:16px}
.summary-tile{background:var(--card);border:1px solid var(--border);border-radius:10px;padding:12px 14px}
.summary-tile .n{font-size:26px;font-weight:700;font-variant-numeric:tabular-nums;line-height:1.1}
.summary-tile .l{color:var(--muted);font-size:12px}
.verdict,.notes{background:var(--card);border:1px solid var(--border);border-radius:10px;padding:14px 16px;margin-bottom:20px}
.verdict{border-left:4px solid var(--accent)}
.verdict.v-pass{border-left-color:var(--good)}
.verdict.v-fail{border-left-color:var(--danger)}
dl.report-meta{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:8px 20px;padding:14px 16px}
dl.report-meta div{min-width:0}
dl.report-meta dt{color:var(--muted);font-size:11.5px;text-transform:uppercase;letter-spacing:.04em}
dl.report-meta dd{margin:2px 0 0;overflow-wrap:anywhere}
dl.report-meta dd a{margin-right:0}
dl.report-meta code{background:var(--card-2);border:1px solid var(--border);border-radius:4px;padding:0 4px}
.verdict h2,.notes h2{font-size:15px;margin:0 0 6px}
.verdict p{margin:0}
.verdict ul,.notes ul{margin:6px 0 0;padding-left:18px}
.filters{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 12px}
.filter-chip{border:1px solid var(--border);background:var(--card);color:var(--text);border-radius:999px;padding:5px 12px;font:inherit;font-size:12.5px;cursor:pointer}
.filter-chip[aria-pressed="true"]{background:var(--accent);border-color:var(--accent);color:#fff}
.group-title{font-size:13px;text-transform:uppercase;letter-spacing:.05em;color:var(--muted);margin:22px 0 8px}
details.accordion-row{background:var(--card);border:1px solid var(--border);border-radius:10px;margin-bottom:8px;overflow:hidden}
details.accordion-row>summary{list-style:none;cursor:pointer;display:grid;grid-template-columns:auto 1fr auto auto;align-items:center;gap:10px;padding:11px 14px}
details.accordion-row>summary::-webkit-details-marker{display:none}
details.accordion-row[open]>summary{border-bottom:1px solid var(--border);background:var(--card-2)}
.row-status-icon{width:22px;height:22px;border-radius:50%;display:grid;place-items:center;font-size:12px;font-weight:700}
.row-name{font-weight:600;min-width:0;overflow-wrap:anywhere}
.row-meta{display:block;color:var(--muted);font-weight:400;font-size:12.5px}
.row-duration{color:var(--muted);font-size:12.5px;font-variant-numeric:tabular-nums}
.manual-tag{display:inline-block;font-size:11px;font-weight:600;padding:1px 7px;border-radius:4px;margin-right:6px;background:var(--info-bg);color:var(--info)}
.s-pass{color:var(--good);background:var(--good-bg)}
.s-fail{color:var(--danger);background:var(--danger-bg)}
.s-skip,.s-pending{color:var(--skipped);background:var(--skipped-bg)}
.s-progress{color:var(--info);background:var(--info-bg)}
.s-notrun{color:var(--muted);background:var(--muted-bg)}
.row-body{padding:14px 16px 16px}
.row-body h4{margin:0 0 4px;font-size:11.5px;text-transform:uppercase;letter-spacing:.04em;color:var(--muted)}
.category-description{color:var(--muted);margin:0 0 12px}
.assertion-block{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:10px;margin-bottom:12px}
.assertion-block>div{background:var(--card-2);border:1px solid var(--border);border-radius:8px;padding:10px 12px;min-width:0;overflow-wrap:anywhere}
.assertion-block p{margin:0}
.artifact-cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:10px}
.artifact-card{background:var(--card-2);border:1px solid var(--border);border-radius:8px;overflow:hidden;margin:0}
.artifact-card img,.artifact-card video{display:block;width:100%;height:auto;max-height:340px;object-fit:contain;background:#000}
.artifact-card figcaption{font-size:12px;color:var(--muted);padding:6px 10px}
.artifact-card.link{display:grid;place-items:center;padding:16px;min-height:80px;text-align:center}
.footer{color:var(--muted);font-size:12px;margin-top:24px}
@media (max-width:560px){
  details.accordion-row>summary{grid-template-columns:auto 1fr auto}
  .row-duration{display:none}
}
"""

SCRIPT = """
document.querySelectorAll('.filter-chip').forEach(function(b){
  b.addEventListener('click',function(){
    var f=b.dataset.f;
    document.querySelectorAll('.filter-chip').forEach(function(x){x.setAttribute('aria-pressed',x===b?'true':'false')});
    document.querySelectorAll('details.accordion-row').forEach(function(d){d.hidden=!(f==='all'||d.dataset.s===f)});
  });
});
"""

# status key -> (badge text, icon, css class)
STATUS = {
    "pass": ("Passed", "✓", "s-pass"),
    "fail": ("Failed", "✕", "s-fail"),
    "skip": ("Skipped", "–", "s-skip"),
    "pending": ("Pending", "…", "s-pending"),
    "in-progress": ("In progress", "◐", "s-progress"),
    "not-run": ("Not run", "–", "s-notrun"),
}

CLASSIFICATION = {
    "product-bug": "Product bug",
    "test-bug": "Test bug",
    "requirement-gap": "Requirement gap",
    "risk": "Risk",
    "none": "No issue",
}
