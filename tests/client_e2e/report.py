"""自包含 HTML 测试报告生成：无外部依赖、可离线打开、支持筛选与证据展开。"""
from __future__ import annotations

import html
import json
import time
from pathlib import Path
from typing import Any, Iterable

from support import REPORTS, CaseResult

STATUS_ORDER = ["PASS", "FAIL", "WARN", "INFO", "SKIP", "ERROR"]
STATUS_LABEL = {
    "PASS": "通过",
    "FAIL": "失败",
    "WARN": "警告",
    "INFO": "信息",
    "SKIP": "跳过",
    "ERROR": "执行错误",
}
SEVERITY_ORDER = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
TARGET_LABEL = {"isolated": "隔离实例", "live": "在线实例", "prod": "隔离实例（prod）"}

CATEGORY_ORDER = [
    "在线演示服务",
    "服务与契约",
    "文档接入",
    "身份与权限",
    "文档与索引管理",
    "检索问答质量",
    "会话管理",
    "审计",
    "异常与健壮性",
    "性能与并发",
    "安全",
    "安全（prod 通道）",
    "持久化",
    "评测接口",
]

FEATURE_LABEL = {
    "F-01": "文档接入",
    "F-02": "切片",
    "F-03": "索引",
    "F-04": "混合检索",
    "F-05": "检索质量",
    "F-06": "引用生成",
    "F-07": "会话",
    "F-08": "拒答",
    "F-09": "语料管理",
    "F-10": "权限",
    "F-11": "审计",
    "F-12": "评测",
    "NF-02": "性能",
    "NF-07": "契约/可用性",
    "T0-3": "身份与生产通道",
    "T0-4": "API 面",
}

CSS = """
:root{
  --bg:#f3f6fb; --card:#ffffff; --ink:#172033; --muted:#65748b; --line:#e1e7f0;
  --navy:#0e1730; --navy2:#182a52; --gold:#d8a63f; --gold2:#f0c96a;
  --pass:#1f9d61; --pass-bg:#e8f7ef; --fail:#cf3f3f; --fail-bg:#fdecec;
  --warn:#c0841a; --warn-bg:#fdf4e2; --info:#2f7ec4; --info-bg:#eaf3fc;
  --skip:#718096; --skip-bg:#eef1f5; --error:#8b3fb0; --error-bg:#f4ebfa;
}
*{box-sizing:border-box}
html{scroll-behavior:smooth}
body{margin:0;background:var(--bg);color:var(--ink);font-family:"Segoe UI","Microsoft YaHei","PingFang SC",system-ui,-apple-system,sans-serif;font-size:14px;line-height:1.6}
a{color:#245aa8;text-decoration:none}
a:hover{text-decoration:underline}
.hero{background:linear-gradient(135deg,var(--navy),var(--navy2) 60%,#24406f);color:#fff;padding:42px 24px 34px;position:relative;overflow:hidden}
.hero:after{content:"";position:absolute;right:-120px;top:-140px;width:420px;height:420px;border:2px solid rgba(216,166,63,.45);border-radius:50%;box-shadow:0 0 0 34px rgba(216,166,63,.06),0 0 0 80px rgba(216,166,63,.04)}
.hero-inner{max-width:1180px;margin:0 auto;position:relative;z-index:1}
.eyebrow{font-size:12px;letter-spacing:.22em;text-transform:uppercase;color:var(--gold2);font-weight:600}
.hero h1{margin:10px 0 8px;font-size:31px;letter-spacing:.02em;font-weight:700}
.hero p{margin:0;color:#c9d4e8;max-width:850px}
.hero .meta{margin-top:18px;display:flex;flex-wrap:wrap;gap:10px}
.hero .meta span{background:rgba(255,255,255,.09);border:1px solid rgba(255,255,255,.16);padding:5px 11px;border-radius:20px;font-size:12px;color:#e8eef9}
main{max-width:1180px;margin:0 auto;padding:26px 18px 60px}
section{margin-top:26px}
.section-head{display:flex;align-items:baseline;gap:10px;margin-bottom:12px}
.section-head h2{font-size:20px;margin:0;letter-spacing:.01em}
.section-head .hint{color:var(--muted);font-size:12px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;box-shadow:0 3px 14px rgba(15,23,48,.05)}
.pad{padding:20px}
.grid{display:grid;gap:14px}
.grid.metrics{grid-template-columns:repeat(auto-fit,minmax(150px,1fr))}
.metric{padding:16px 18px;border-radius:14px;background:var(--card);border:1px solid var(--line);box-shadow:0 3px 14px rgba(15,23,48,.05)}
.metric .k{font-size:12px;color:var(--muted);letter-spacing:.04em}
.metric .v{font-size:27px;font-weight:700;margin-top:2px}
.metric .s{font-size:12px;color:var(--muted)}
.metric.pass .v{color:var(--pass)} .metric.fail .v{color:var(--fail)}
.metric.warn .v{color:var(--warn)} .metric.error .v{color:var(--error)}
.metric.skip .v{color:var(--skip)}
.summary-text{padding:18px 20px;border-left:4px solid var(--gold);background:#fffdf5;border-radius:0 12px 12px 0;border-top:1px solid var(--line);border-right:1px solid var(--line);border-bottom:1px solid var(--line)}
.summary-text h3{margin:0 0 6px;font-size:16px}
.summary-text p{margin:4px 0;color:#33415c}
.summary-text ul{margin:8px 0 0 18px;padding:0;color:#33415c}
.overview{display:grid;grid-template-columns:270px 1fr;gap:18px;align-items:stretch}
@media(max-width:820px){.overview{grid-template-columns:1fr}}
.donut-wrap{display:flex;flex-direction:column;align-items:center;justify-content:center;padding:18px}
.donut{width:190px;height:190px;border-radius:50%;position:relative;display:flex;align-items:center;justify-content:center;box-shadow:inset 0 0 0 1px rgba(15,23,48,.05)}
.donut:after{content:"";position:absolute;inset:26px;background:var(--card);border-radius:50%;box-shadow:0 0 0 1px var(--line)}
.donut .center{position:relative;z-index:1;text-align:center}
.donut .center b{display:block;font-size:31px;line-height:1.1}
.donut .center small{color:var(--muted);font-size:12px}
.legend{display:flex;flex-wrap:wrap;gap:10px 14px;justify-content:center;margin-top:14px;font-size:12px;color:var(--muted)}
.legend i{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:5px}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{text-align:left;padding:9px 10px;border-bottom:1px solid var(--line);vertical-align:middle}
th{font-size:12px;color:var(--muted);font-weight:600;letter-spacing:.03em;background:#f8fafd}
tr:last-child td{border-bottom:none}
.bar{height:8px;background:#edf1f7;border-radius:8px;overflow:hidden;min-width:90px}
.bar span{display:block;height:100%;border-radius:8px;background:var(--pass)}
.bar.mixed span{background:linear-gradient(90deg,var(--pass) 0 70%,var(--warn) 70% 100%)}
.num{font-variant-numeric:tabular-nums;white-space:nowrap}
.badge{display:inline-block;padding:2px 8px;border-radius:20px;font-size:11px;font-weight:700;letter-spacing:.03em;white-space:nowrap}
.status-PASS{background:var(--pass-bg);color:var(--pass)}
.status-FAIL{background:var(--fail-bg);color:var(--fail)}
.status-WARN{background:var(--warn-bg);color:var(--warn)}
.status-INFO{background:var(--info-bg);color:var(--info)}
.status-SKIP{background:var(--skip-bg);color:var(--skip)}
.status-ERROR{background:var(--error-bg);color:var(--error)}
.sev{display:inline-block;padding:2px 7px;border:1px solid var(--line);border-radius:6px;font-size:11px;color:var(--muted);background:#fff;white-space:nowrap}
.sev.P0{border-color:#f0b4b4;background:#fdecec;color:#a52a2a;font-weight:700}
.sev.P1{border-color:#f2cfa6;background:#fdf2e3;color:#9a5b0c;font-weight:700}
.sev.P2{border-color:#eedda8;background:#fbf6e4;color:#7d6414}
.findings{display:grid;gap:12px}
.finding{padding:16px 18px;border-radius:12px;background:#fff;border:1px solid var(--line);border-left:5px solid var(--warn)}
.finding.fail{border-left-color:var(--fail)} .finding.warn{border-left-color:var(--warn)} .finding.error{border-left-color:var(--error)}
.finding .top{display:flex;align-items:center;gap:9px;flex-wrap:wrap}
.finding h3{margin:0;font-size:15px;flex:1;min-width:220px}
.finding p{margin:7px 0 0;color:#3c4a63}
.finding .rec{margin-top:8px;background:#f7f9fd;border:1px dashed #d7dfec;border-radius:8px;padding:8px 10px;color:#3c4a63;font-size:13px}
.finding .rec b{color:#245aa8}
.toolbar{display:flex;flex-wrap:wrap;gap:9px;align-items:center;margin-bottom:12px}
.chip{border:1px solid var(--line);background:#fff;color:#35425a;border-radius:20px;padding:5px 12px;font-size:12px;cursor:pointer}
.chip:hover{border-color:#b9c7dd}
.chip.active{background:var(--navy);border-color:var(--navy);color:#fff}
.toolbar input[type=search],.toolbar select{border:1px solid var(--line);background:#fff;border-radius:9px;padding:7px 10px;font-size:13px;color:var(--ink);outline:none}
.toolbar input[type=search]{min-width:250px}
.toolbar .spacer{flex:1}
.toolbar .count{color:var(--muted);font-size:12px}
.case{background:#fff;border:1px solid var(--line);border-radius:12px;padding:15px 17px;margin-bottom:11px;box-shadow:0 2px 8px rgba(15,23,48,.035);border-left:5px solid var(--skip)}
.case[data-status=PASS]{border-left-color:var(--pass)} .case[data-status=FAIL]{border-left-color:var(--fail)}
.case[data-status=WARN]{border-left-color:var(--warn)} .case[data-status=INFO]{border-left-color:var(--info)}
.case[data-status=SKIP]{border-left-color:var(--skip)} .case[data-status=ERROR]{border-left-color:var(--error)}
.case.hidden{display:none}
.case-head{display:flex;align-items:center;gap:9px;flex-wrap:wrap}
.case-head h3{margin:0;font-size:15px;flex:1;min-width:230px}
.cid{font-family:Consolas,"Courier New",monospace;font-size:12px;color:#5c6b84;background:#f3f6fb;border:1px solid var(--line);padding:1px 7px;border-radius:6px}
.meta-line{color:var(--muted);font-size:12px;margin-top:5px;display:flex;gap:14px;flex-wrap:wrap}
.compare{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-top:11px}
@media(max-width:780px){.compare{grid-template-columns:1fr}}
.compare h4{margin:0 0 4px;font-size:12px;color:var(--muted);letter-spacing:.05em}
.compare p{margin:0;background:#f8fafd;border:1px solid #e8eef7;border-radius:8px;padding:9px 11px;min-height:42px}
.case .rec{margin:10px 0 0;font-size:13px;color:#3c4a63;background:#f7f9fd;border:1px dashed #d7dfec;border-radius:8px;padding:8px 10px}
.case .rec b{color:#245aa8}
details{margin-top:10px;border-top:1px dashed var(--line);padding-top:8px}
summary{cursor:pointer;color:#245aa8;font-size:13px;user-select:none}
.evidence{margin-top:8px;display:grid;gap:8px}
.ev-label{font-size:11px;color:var(--muted);letter-spacing:.04em;margin-bottom:2px}
pre{margin:0;background:#0f172a;color:#dbe5f5;border-radius:8px;padding:11px 12px;font-size:12px;line-height:1.55;overflow:auto;max-height:340px;white-space:pre-wrap;word-break:break-word;font-family:Consolas,"Courier New",monospace}
.matrix{overflow:auto}
.matrix td:first-child{white-space:nowrap;font-weight:600}
.empty{padding:26px;text-align:center;color:var(--muted)}
.limits ul{margin:8px 0 0 18px;padding:0;color:#3c4a63}
.limits li{margin:4px 0}
.env-table td:first-child{width:190px;color:var(--muted)}
.footer{max-width:1180px;margin:0 auto;padding:18px;color:var(--muted);font-size:12px;text-align:center}
.print-only{display:none}
@media print{
  body{background:#fff;font-size:12px}
  .hero{padding:20px;background:#fff;color:#000;border-bottom:2px solid #000}
  .hero:after{display:none}.hero p,.hero .meta span{color:#333}
  .toolbar,.expand-all{display:none!important}
  .case.hidden{display:block!important}
  details{display:block} details>summary{display:none} details>.evidence{display:grid!important}
  .card,.case,.metric{box-shadow:none;break-inside:avoid}
  a{color:#000;text-decoration:none}
}
"""

JS = """
(function(){
  const cards = Array.from(document.querySelectorAll('.case'));
  const chips = Array.from(document.querySelectorAll('.chip[data-status]'));
  const cat = document.getElementById('category-filter');
  const search = document.getElementById('search-box');
  const counter = document.getElementById('visible-count');
  let status = 'ALL';
  function apply(){
    const q = (search.value || '').trim().toLowerCase();
    let visible = 0;
    cards.forEach(function(card){
      const okStatus = status === 'ALL' || card.dataset.status === status;
      const okCat = !cat.value || card.dataset.category === cat.value;
      const okText = !q || (card.dataset.search || '').indexOf(q) >= 0;
      const show = okStatus && okCat && okText;
      card.classList.toggle('hidden', !show);
      if(show) visible++;
    });
    counter.textContent = '显示 ' + visible + ' / ' + cards.length + ' 个用例';
  }
  chips.forEach(function(chip){
    chip.addEventListener('click', function(){
      status = chip.dataset.status;
      chips.forEach(function(c){ c.classList.toggle('active', c === chip); });
      apply();
    });
  });
  if(cat) cat.addEventListener('change', apply);
  if(search) search.addEventListener('input', apply);
  document.querySelectorAll('.expand-all').forEach(function(btn){
    btn.addEventListener('click', function(){
      const open = btn.dataset.open !== '1';
      btn.dataset.open = open ? '1' : '0';
      document.querySelectorAll('.case details').forEach(function(d){ d.open = open; });
      btn.textContent = open ? '收起全部证据' : '展开全部证据';
    });
  });
  apply();
})();
"""


def esc(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _pct(part: int, total: int) -> float:
    return (part / total * 100.0) if total else 0.0


def _fmt_ms(ms: float) -> str:
    if ms >= 1000:
        return f"{ms / 1000:.2f} s"
    return f"{ms:.0f} ms"


def _counts(results: list[CaseResult]) -> dict[str, int]:
    counts = {status: 0 for status in STATUS_ORDER}
    for result in results:
        counts[result.status] = counts.get(result.status, 0) + 1
    return counts


def _severity_key(result: CaseResult) -> tuple[int, int, str]:
    return (
        SEVERITY_ORDER.get(result.severity, 9),
        0 if result.status in ("FAIL", "ERROR") else 1,
        result.cid,
    )


def _findings(results: list[CaseResult]) -> list[CaseResult]:
    items = [r for r in results if r.status in ("FAIL", "ERROR", "WARN")]
    return sorted(items, key=_severity_key)


def _feature_stats(results: list[CaseResult]) -> dict[str, dict[str, int]]:
    stats: dict[str, dict[str, int]] = {}
    for result in results:
        for feature in str(result.feature or "").replace("、", "/").split("/"):
            key = feature.strip()
            if not key:
                continue
            bucket = stats.setdefault(key, {"total": 0, "PASS": 0, "FAIL": 0, "WARN": 0, "ERROR": 0, "OTHER": 0})
            bucket["total"] += 1
            if result.status in bucket:
                bucket[result.status] += 1
            else:
                bucket["OTHER"] += 1
    return stats


def _category_stats(results: list[CaseResult]) -> list[tuple[str, dict[str, int]]]:
    stats: dict[str, dict[str, int]] = {}
    for result in results:
        bucket = stats.setdefault(result.category, {s: 0 for s in STATUS_ORDER})
        bucket[result.status] = bucket.get(result.status, 0) + 1
        bucket["total"] = bucket.get("total", 0) + 1
    ordered: list[tuple[str, dict[str, int]]] = []
    for name in CATEGORY_ORDER:
        if name in stats:
            ordered.append((name, stats.pop(name)))
    ordered.extend(sorted(stats.items()))
    return ordered


def _donut_style(counts: dict[str, int], total: int) -> str:
    segments = [
        ("PASS", counts["PASS"], "var(--pass)"),
        ("FAIL", counts["FAIL"] + counts["ERROR"], "var(--fail)"),
        ("WARN", counts["WARN"], "var(--warn)"),
    ]
    stops: list[str] = []
    cursor = 0.0
    for _, value, color in segments:
        if value <= 0:
            continue
        start = cursor
        cursor += _pct(value, total)
        stops.append(f"{color} {start:.2f}% {cursor:.2f}%")
    if cursor < 100:
        stops.append(f"#dfe6f1 {cursor:.2f}% 100%")
    return "background: conic-gradient(" + ",".join(stops) + ");"


# ---------------------------------------------------------------------------
# 各区块渲染
# ---------------------------------------------------------------------------


def _metrics(counts: dict[str, int], total: int, elapsed_s: float) -> str:
    rate = _pct(counts["PASS"], total)
    cards = [
        ("用例总数", total, f"耗时 {elapsed_s:.1f} s", ""),
        ("通过", counts["PASS"], f"通过率 {rate:.1f}%", "pass"),
        ("失败", counts["FAIL"], "断言未满足", "fail"),
        ("警告", counts["WARN"], "风险/待确认", "warn"),
        ("执行错误", counts["ERROR"], "用例自身异常", "error"),
        ("跳过", counts["SKIP"], "条件不满足", "skip"),
    ]
    html_parts = []
    for label, value, sub, cls in cards:
        html_parts.append(
            f'<div class="metric {cls}"><div class="k">{esc(label)}</div>'
            f'<div class="v">{value}</div><div class="s">{esc(sub)}</div></div>'
        )
    return '<div class="grid metrics">' + "".join(html_parts) + "</div>"


def _summary_text(results: list[CaseResult], counts: dict[str, int], total: int) -> str:
    rate = _pct(counts["PASS"], total)
    findings = _findings(results)
    severe = [f for f in findings if f.status in ("FAIL", "ERROR") and f.severity in ("P0", "P1")]
    live_used = any(r.target == "live" and r.status != "SKIP" for r in results)
    lines = [
        f"本次测试共执行 <b>{total}</b> 个客户端用例，覆盖 <b>{len(_category_stats(results))}</b> 个测试类别、"
        f"<b>{len(_feature_stats(results))}</b> 个功能点；通过 <b>{counts['PASS']}</b> 个"
        f"（通过率 <b>{rate:.1f}%</b>），失败 <b>{counts['FAIL']}</b> 个，警告 <b>{counts['WARN']}</b> 个，"
        f"执行错误 <b>{counts['ERROR']}</b> 个，跳过 <b>{counts['SKIP']}</b> 个。",
        "在线实例与隔离实例均纳入测试。" if live_used else "在线实例未参与本次执行，结论基于隔离实例（同代码/同依赖）。",
    ]
    html_parts = [f"<p>{line}</p>" for line in lines]
    if severe:
        items = "".join(
            f"<li><b>{esc(f.cid)}</b>（{esc(f.severity)}）{esc(f.title)}：{esc(f.actual[:180])}</li>"
            for f in severe[:8]
        )
        html_parts.append(f"<p><b>P0/P1 级失败/错误 {len(severe)} 项：</b></p><ul>{items}</ul>")
    elif counts["FAIL"] or counts["ERROR"]:
        html_parts.append("<p>未发现 P0/P1 级失败；其余失败项详见“问题与风险”。</p>")
    else:
        html_parts.append("<p>未发现失败用例；警告项为加固建议或环境相关观察。</p>")
    return '<div class="summary-text"><h3>执行摘要</h3>' + "".join(html_parts) + "</div>"


def _environment_section(env: dict[str, Any], elapsed_s: float, setup_notes: list[str]) -> str:
    rows = [
        ("Python", env.get("python", "")),
        ("运行平台", env.get("platform", "")),
        ("项目目录", env.get("cwd", "")),
        ("在线实例", env.get("live_base", "")),
        ("隔离实例", env.get("isolated_base", "")),
        ("隔离数据库", env.get("db_path", "")),
        ("服务端日志", env.get("server_log", "")),
        ("在线版本", env.get("live_version", "")),
        ("隔离版本", env.get("iso_version", "")),
        ("开始时间", env.get("started_at", "")),
        ("总耗时", f"{elapsed_s:.1f} s"),
    ]
    body = "".join(
        f"<tr><td>{esc(k)}</td><td><code>{esc(v)}</code></td></tr>" for k, v in rows if v not in (None, "")
    )
    notes = "".join(f"<li>{esc(n)}</li>" for n in setup_notes) if setup_notes else "<li>无</li>"
    method = """
    <ul class="limits">
      <li><b>纯客户端黑盒：</b>全部断言只基于 HTTP 请求/响应；不读取服务端内部状态，证据可在用例中逐条复核。</li>
      <li><b>隔离实例：</b>变更类用例运行在独立端口与独立 SQLite（data/e2e/finrag-e2e.db）上，部署参数与演示实例一致（Ollama qwen2.5-8k，embedding/rerank 关闭），不污染演示数据。</li>
      <li><b>在线实例：</b>仅执行健康检查、OpenAPI、文档/统计读取与 1 次问答契约验证；问答会产生正常审计记录，不修改语料。</li>
      <li><b>确定性语料：</b>txt/md/csv/html/docx/xlsx 为构造的固定事实文档；PDF 使用项目金融测试语料中的真实监管文件。</li>
      <li><b>权限矩阵：</b>admin、analyst（alice，public）、dept=risk（bob，public/internal/sensitive）、auditor、disabled、anonymous。</li>
      <li><b>断言口径：</b>关键事实按原文精确比对（代码/费率/数值/日期），并核对引用 doc_id、标题与摘录；语义质量以契约和来源一致性为准。</li>
    </ul>
    """
    return f"""
    <section id="environment">
      <div class="section-head"><h2>环境与测试方法</h2><span class="hint">可复现的客户端黑盒测试</span></div>
      <div class="card pad">
        <table class="env-table">{body}</table>
        <h3 style="font-size:15px;margin:18px 0 4px">测试方法</h3>
        {method}
        <h3 style="font-size:15px;margin:14px 0 4px">初始化记录</h3>
        <ul class="limits">{notes}</ul>
      </div>
    </section>
    """


def _overview_section(results: list[CaseResult], counts: dict[str, int], total: int) -> str:
    donut = _donut_style(counts, total)
    rate = _pct(counts["PASS"], total)
    legend = (
        f'<span><i style="background:var(--pass)"></i>通过 {counts["PASS"]}</span>'
        f'<span><i style="background:var(--fail)"></i>失败/错误 {counts["FAIL"] + counts["ERROR"]}</span>'
        f'<span><i style="background:var(--warn)"></i>警告 {counts["WARN"]}</span>'
        f'<span><i style="background:#dfe6f1"></i>信息/跳过 {counts["INFO"] + counts["SKIP"]}</span>'
    )
    cat_rows = []
    for name, bucket in _category_stats(results):
        cat_total = bucket.get("total", 0)
        cat_rate = _pct(bucket.get("PASS", 0), cat_total)
        cat_rows.append(
            "<tr>"
            f"<td>{esc(name)}</td>"
            f'<td class="num">{cat_total}</td>'
            f'<td class="num" style="color:var(--pass)">{bucket.get("PASS", 0)}</td>'
            f'<td class="num" style="color:var(--fail)">{bucket.get("FAIL", 0) + bucket.get("ERROR", 0)}</td>'
            f'<td class="num" style="color:var(--warn)">{bucket.get("WARN", 0)}</td>'
            f'<td class="num" style="color:var(--skip)">{bucket.get("SKIP", 0)}</td>'
            f'<td><div class="bar"><span style="width:{cat_rate:.1f}%"></span></div></td>'
            f'<td class="num">{cat_rate:.1f}%</td>'
            "</tr>"
        )
    return f"""
    <section id="overview">
      <div class="section-head"><h2>结果总览</h2><span class="hint">{total} 个用例 · {len(cat_rows)} 个类别</span></div>
      <div class="overview">
        <div class="card donut-wrap">
          <div class="donut" style="{donut}"><div class="center"><b>{rate:.1f}%</b><small>通过率</small></div></div>
          <div class="legend">{legend}</div>
        </div>
        <div class="card pad" style="overflow:auto">
          <table>
            <thead><tr><th>类别</th><th>用例</th><th>通过</th><th>失败/错误</th><th>警告</th><th>跳过</th><th>通过率</th><th></th></tr></thead>
            <tbody>{''.join(cat_rows)}</tbody>
          </table>
        </div>
      </div>
    </section>
    """


def _findings_section(results: list[CaseResult]) -> str:
    findings = _findings(results)
    if not findings:
        body = '<div class="empty">未发现失败、错误或警告项。</div>'
    else:
        blocks = []
        for f in findings:
            cls = "fail" if f.status in ("FAIL", "ERROR") else "warn"
            rec = f.recommendation or "请结合用例证据确认影响面，并参考同类通过用例的预期行为。"
            blocks.append(
                f'<article class="finding {cls}">'
                f'<div class="top"><span class="badge status-{esc(f.status)}">{esc(STATUS_LABEL.get(f.status, f.status))}</span>'
                f'<span class="cid">{esc(f.cid)}</span><span class="sev {esc(f.severity)}">{esc(f.severity)}</span>'
                f'<h3>{esc(f.title)}</h3><a href="#case-{esc(f.cid)}">查看证据</a></div>'
                f'<p><b>实际：</b>{esc(f.actual)}</p>'
                f'<div class="rec"><b>建议：</b>{esc(rec)}</div>'
                f"</article>"
            )
        body = '<div class="findings">' + "".join(blocks) + "</div>"
    fail_count = sum(1 for f in findings if f.status in ("FAIL", "ERROR"))
    return f"""
    <section id="findings">
      <div class="section-head"><h2>问题与风险</h2><span class="hint">失败/错误 {fail_count} 项 · 警告 {len(findings) - fail_count} 项</span></div>
      {body}
    </section>
    """


def _feature_order(key: str) -> tuple[int, int, str]:
    if key.startswith("F-"):
        try:
            return (0, int(key.split("-")[1]), key)
        except ValueError:
            return (0, 999, key)
    if key.startswith("NF-"):
        try:
            return (1, int(key.split("-")[1]), key)
        except ValueError:
            return (1, 999, key)
    return (2, 999, key)


def _coverage_section(results: list[CaseResult]) -> str:
    stats = _feature_stats(results)
    rows = []
    for key in sorted(stats, key=_feature_order):
        bucket = stats[key]
        total = bucket["total"]
        rate = _pct(bucket["PASS"], total)
        other = bucket["OTHER"]
        label = FEATURE_LABEL.get(key, "")
        rows.append(
            "<tr>"
            f"<td>{esc(key)}</td><td>{esc(label)}</td>"
            f'<td class="num">{total}</td>'
            f'<td class="num" style="color:var(--pass)">{bucket["PASS"]}</td>'
            f'<td class="num" style="color:var(--fail)">{bucket["FAIL"] + bucket["ERROR"]}</td>'
            f'<td class="num" style="color:var(--warn)">{bucket["WARN"] + other}</td>'
            f'<td><div class="bar"><span style="width:{rate:.1f}%"></span></div></td>'
            f'<td class="num">{rate:.1f}%</td>'
            "</tr>"
        )
    return f"""
    <section id="coverage">
      <div class="section-head"><h2>功能覆盖矩阵</h2><span class="hint">按用例声明的功能点聚合</span></div>
      <div class="card pad" style="overflow:auto">
        <table>
          <thead><tr><th>功能点</th><th>说明</th><th>用例</th><th>通过</th><th>失败/错误</th><th>警告/其他</th><th>通过率</th><th></th></tr></thead>
          <tbody>{''.join(rows)}</tbody>
        </table>
      </div>
    </section>
    """


def _category_options(results: list[CaseResult]) -> str:
    options = ['<option value="">全部类别</option>']
    for name, _ in _category_stats(results):
        options.append(f'<option value="{esc(name)}">{esc(name)}</option>')
    return "".join(options)


def _status_chips(results: list[CaseResult], counts: dict[str, int], total: int) -> str:
    chips = [f'<button class="chip active" data-status="ALL">全部 {total}</button>']
    for status in STATUS_ORDER:
        if counts.get(status, 0) == 0:
            continue
        chips.append(
            f'<button class="chip" data-status="{esc(status)}">{esc(STATUS_LABEL[status])} {counts[status]}</button>'
        )
    return "".join(chips)


def _evidence_html(evidence: dict[str, Any]) -> str:
    if not evidence:
        return '<div class="empty">无附加证据</div>'
    blocks = []
    for label, value in evidence.items():
        blocks.append(
            f'<div><div class="ev-label">{esc(label)}</div><pre>{esc(value)}</pre></div>'
        )
    return '<div class="evidence">' + "".join(blocks) + "</div>"


def _case_html(result: CaseResult) -> str:
    search = " ".join(
        [
            result.cid,
            result.title,
            result.category,
            result.expected,
            result.actual,
            result.recommendation,
            result.feature,
            result.target,
        ]
    ).lower()
    rec = (
        f'<p class="rec"><b>建议：</b>{esc(result.recommendation)}</p>'
        if result.recommendation
        else ""
    )
    ev_count = len(result.evidence or {})
    return f"""
    <article class="case" id="case-{esc(result.cid)}" data-status="{esc(result.status)}"
             data-category="{esc(result.category)}" data-search="{esc(search)}">
      <div class="case-head">
        <span class="badge status-{esc(result.status)}">{esc(STATUS_LABEL.get(result.status, result.status))}</span>
        <span class="cid">{esc(result.cid)}</span>
        <h3>{esc(result.title)}</h3>
        <span class="sev {esc(result.severity)}">{esc(result.severity)}</span>
      </div>
      <div class="meta-line">
        <span>分类：{esc(result.category)}</span>
        <span>目标：{esc(TARGET_LABEL.get(result.target, result.target))}</span>
        <span>功能：{esc(result.feature or "—")}</span>
        <span>耗时：{esc(_fmt_ms(result.duration_ms))}</span>
      </div>
      <div class="compare">
        <div><h4>期望结果</h4><p>{esc(result.expected)}</p></div>
        <div><h4>实际结果</h4><p>{esc(result.actual)}</p></div>
      </div>
      {rec}
      <details>
        <summary>请求/响应证据（{ev_count} 项）</summary>
        {_evidence_html(result.evidence or {})}
      </details>
    </article>
    """


def _cases_section(results: list[CaseResult], counts: dict[str, int], total: int) -> str:
    ordered = sorted(
        results,
        key=lambda r: (
            CATEGORY_ORDER.index(r.category) if r.category in CATEGORY_ORDER else 99,
            r.cid,
        ),
    )
    cards = "".join(_case_html(r) for r in ordered)
    return f"""
    <section id="cases">
      <div class="section-head"><h2>用例明细</h2><span class="hint">支持按状态、类别与关键字筛选</span></div>
      <div class="toolbar">
        {_status_chips(results, counts, total)}
        <select id="category-filter">{_category_options(results)}</select>
        <input id="search-box" type="search" placeholder="搜索用例编号、标题、期望、实际…">
        <span class="spacer"></span>
        <button class="chip expand-all" data-open="0">展开全部证据</button>
        <span class="count" id="visible-count">显示 {total} / {total} 个用例</span>
      </div>
      <div id="case-list">{cards}</div>
    </section>
    """


def _limits_section() -> str:
    return """
    <section id="limitations">
      <div class="section-head"><h2>测试局限</h2><span class="hint">解读报告时请结合以下边界</span></div>
      <div class="card pad limits">
        <ul>
          <li><b>生成非确定性：</b>LLM 输出存在随机性，本报告是单次运行快照；关键事实采用强断言，语义表述不作逐字比对。</li>
          <li><b>检索配置：</b>与当前演示部署一致，embedding 与 rerank 关闭；未覆盖向量召回、RRF 融合权重与重排质量。</li>
          <li><b>规模与故障：</b>单机单实例，小规模并发（2 路写入 / 3 路问答）；未做长时间压测、故障注入、断网与超时演练。</li>
          <li><b>身份体系：</b>阶段一使用 X-FinRAG-User 请求头占位，未接 SSO；安全结论仅针对当前本地/隧道部署形态。</li>
          <li><b>覆盖边界：</b>未测试 Streamlit UI、浏览器端行为、文件上传 multipart（API 仅接受服务端路径）与运维脚本。</li>
          <li><b>性质：</b>本报告为功能与质量验证，不等同于正式渗透测试或合规审计。</li>
        </ul>
      </div>
    </section>
    """


def _appendix_section(server_log_tail: str, report_name: str) -> str:
    log_block = (
        f'<div><div class="ev-label">服务端日志尾部</div><pre>{esc(server_log_tail)}</pre></div>'
        if server_log_tail
        else '<div class="empty">未提供服务端日志</div>'
    )
    return f"""
    <section id="appendix">
      <div class="section-head"><h2>附录</h2><span class="hint">复现方式与产物</span></div>
      <div class="card pad">
        <p><b>复现命令：</b></p>
        <pre>python tests/client_e2e/run.py</pre>
        <p><b>可选参数：</b> <code>--no-live</code>（跳过在线实例）、<code>--live-base URL</code>（受控外部在线实例；必须 loopback 且非 8010，缺省自管隔离实例 127.0.0.1:18010）。</p>
        <p><b>产物：</b>本报告 <code>{esc(report_name)}</code>；隔离数据库 <code>data/e2e/finrag-e2e.db</code>；在线通道副本 <code>data/e2e/finrag-e2e-live.db</code>；测试语料 <code>data/e2e/fixtures/</code>；服务端日志 <code>data/e2e/api*.log</code>。</p>
        {log_block}
      </div>
    </section>
    """


# ---------------------------------------------------------------------------
# 页面装配与输出
# ---------------------------------------------------------------------------


def render_html(
    results: list[CaseResult],
    env: dict[str, Any],
    elapsed_s: float,
    *,
    setup_notes: list[str] | None = None,
    server_log_tail: str = "",
) -> str:
    counts = _counts(results)
    total = len(results)
    generated = time.strftime("%Y-%m-%d %H:%M:%S")
    rate = _pct(counts["PASS"], total)
    mode = "在线 + 隔离" if env.get("live_base") and env.get("live_base") != "(disabled)" else "仅隔离实例"
    report_name = f"e2e-report-{time.strftime('%Y%m%d-%H%M%S')}.html"
    body = "".join(
        [
            _summary_text(results, counts, total),
            '<section id="metrics" style="margin-top:14px">' + _metrics(counts, total, elapsed_s) + "</section>",
            _environment_section(env, elapsed_s, setup_notes or []),
            _overview_section(results, counts, total),
            _findings_section(results),
            _coverage_section(results),
            _cases_section(results, counts, total),
            _limits_section(),
            _appendix_section(server_log_tail, report_name),
        ]
    )
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>FinRAG-Saturn 客户端黑盒测试报告</title>
<style>{CSS}</style>
</head>
<body>
<header class="hero">
  <div class="hero-inner">
    <div class="eyebrow">FinRAG-Saturn · Client E2E Report</div>
    <h1>企业级金融 RAG 服务客户端黑盒测试报告</h1>
    <p>以纯 HTTP 客户端视角验证问答、检索、引用、拒答、文档接入、权限、会话、审计、性能与安全边界；所有变更类用例均在隔离实例执行。</p>
    <div class="meta">
      <span>生成时间 {esc(generated)}</span>
      <span>模式 {esc(mode)}</span>
      <span>用例 {total}</span>
      <span>通过率 {rate:.1f}%</span>
      <span>模型 {esc(env.get('chat_model', 'qwen2.5-8k'))}</span>
    </div>
  </div>
</header>
<main>
{body}
</main>
<footer class="footer">FinRAG-Saturn · 客户端黑盒测试 · 报告为单次运行快照，证据来自实际 HTTP 请求/响应。</footer>
<script>{JS}</script>
</body>
</html>
"""


def write_reports(
    results: list[CaseResult],
    env: dict[str, Any],
    elapsed_s: float,
    *,
    setup_notes: list[str] | None = None,
    server_log_tail: str = "",
) -> dict[str, Path]:
    REPORTS.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    html_path = REPORTS / f"e2e-report-{stamp}.html"
    latest_path = REPORTS / "e2e-report-latest.html"
    json_path = REPORTS / f"e2e-report-{stamp}.json"
    payload = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "elapsed_s": round(elapsed_s, 1),
        "environment": env,
        "setup_notes": setup_notes or [],
        "counts": _counts(results),
        "results": [r.to_dict() for r in results],
    }
    html_text = render_html(
        results,
        env,
        elapsed_s,
        setup_notes=setup_notes,
        server_log_tail=server_log_tail,
    )
    html_path.write_text(html_text, encoding="utf-8")
    latest_path.write_text(html_text, encoding="utf-8")
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"html": html_path, "latest": latest_path, "json": json_path}
