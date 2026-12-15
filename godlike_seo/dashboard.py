"""Offline dashboard renderer and explicit Search Console performance reads."""
from __future__ import annotations

from datetime import date, timedelta
from html import escape
import json
from pathlib import Path
from urllib.parse import quote

import click
import requests

from godlike_seo.geo import parse_log, visibility
from godlike_seo.integrations.search_console import GoogleSearchConsoleClient, GSC_API_BASE
from godlike_seo.research import public_url


def performance(site, start, end, scope, dimensions=("date",), search_type="web"):
    if (scope not in ("overall", "generativeAi") or search_type not in ("web", "discover", "webMultimodal")
            or not dimensions or set(dimensions) - {"date", "country", "device", "page"}
            or end < start or (scope == "generativeAi" and start < date(2026, 5, 18))):
        raise ValueError("Unsupported Search Console parameters")
    client = GoogleSearchConsoleClient(enable_demo_mode=False)
    headers = client._get_auth_header()
    if not headers:
        raise click.ClickException("Set GSC_ACCESS_TOKEN for verified performance.")
    url = f"{GSC_API_BASE}/{quote(site, safe='')}/searchAnalytics/query"
    query = dict(startDate=start.isoformat(), endDate=end.isoformat(), scope=scope, type=search_type,
                 dimensions=list(dimensions), rowLimit=25000)
    response = requests.post(url, headers=headers, json=query, timeout=20, allow_redirects=False)
    if response.status_code != 200:
        raise click.ClickException(f"Search Console returned HTTP {response.status_code}. Check property access.")
    return response.json().get("rows", [])


def periods(rows, start, days):
    def period(begin):
        finish = begin + timedelta(days=days)
        records = [r for r in rows if begin <= date.fromisoformat(r["keys"][0]) < finish]
        clicks = sum(int(r["clicks"]) for r in records)
        impressions = sum(int(r["impressions"]) for r in records)
        return [str(begin), str(finish - timedelta(days=1)), len(records),
                clicks if records else None, impressions if records else None,
                round(100 * clicks / impressions, 2) if impressions else None]
    return [period(start), period(start + timedelta(days=days))]


def cell(value):
    return escape(str(value)) if value is not None else '<span class="na">Unavailable</span>'


def table(title, columns, rows):
    heading = "".join(f"<th>{escape(c)}</th>" for c in columns)
    body = "".join("<tr>" + "".join(f"<td>{cell(v)}</td>" for v in row) + "</tr>" for row in rows)
    return f"<section><h2>{escape(title)}</h2><div><table><thead><tr>{heading}</tr></thead><tbody>{body}</tbody></table></div></section>"


def render(site, *, benchmark=None, ai=None, overall=None, answers=None, referrals=None, bing=None):
    sections = []
    if benchmark:
        sections.append(table("Release criteria", ["Measure", "Result", "Target", "Status"],
                              [[r[k] for k in ("name", "value", "target", "status")] for r in benchmark["gates"]]))
        sections.append(table("SEO detection · controlled fixtures",
                              ["Group", "Cases", "Precision %", "Recall %", "False positives %", "Abstention %"],
                              [[k, r["n"], *[r[m]["pct"] for m in ("precision", "recall", "fpr", "abstention")]]
                               for k, r in benchmark["groups"].items()]))
        sections.append(table("GEO editorial checks · paired fixtures",
                              ["Topic", "Before / 100", "After / 100", "Gap reduction"],
                              [[r[k] for k in ("topic", "before", "after", "closed")] for r in benchmark["content"]]))
    if answers:
        columns = ["answered", "unavailable", "mentioned_pct", "cited_pct", "recommended_pct",
                   "citation_share_pct", "citation_accuracy_pct", "first_citation_pct",
                   "factual_accuracy_pct", "consistency_pct", "competitor_visible_pct"]
        sections.append(table("GEO visibility · observed answers", ["Platform", "Answers", "Unavailable",
            "Mention %", "Citation %", "Recommendation %", "Citation share %", "Citation accuracy %",
            "Cited first %", "Facts correct %", "Consistent %", "Rival visible %"],
            [[k, *[r[c] for c in columns]] for k, r in answers.items()]))
        if "paired" in answers["all"]:
            sections.append(table("Matched visibility change", ["Platform", "Pairs", "Citation change (pp)",
                "Mention change (pp)", "Recommendation change (pp)"], [[k, r["paired"]["n"],
                *r["paired"]["change"].values()] for k, r in answers.items()]))
    else:
        sections.append("<section><h2>GEO visibility</h2><p>No recorded assistant answers. Visibility is unmeasured.</p></section>")
    if overall is not None or ai is not None:
        sections.append(table("Google Search Console · web", ["Scope", "Start", "End", "Days returned",
            "Clicks", "Impressions", "CTR %"], [[name, *row] for name, data in
            (("Overall", overall), ("Generative AI", ai)) for row in data or []]))
        sections.append("<p>Overall includes generative AI. Compare coverage before comparing periods.</p>")
    else:
        sections.append("<section><h2>SEO performance</h2><p>No verified Search Console data supplied.</p></section>")
    if bing:
        sections.append(table("Bing AI Performance · imported totals", ["Period", "Citations", "Cited pages", "Grounding queries"],
                              [[r["period"], r["citations"], r["pages"], r["queries"]] for r in bing]))
    if referrals:
        sections.append(table("AI referral traffic · imported analytics", ["Platform", "Period", "Visits"],
                              [[r["platform"], r["period"], r["visits"]] for r in referrals]))
    return """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Godlike · Search and AI visibility</title><style>
*{box-sizing:border-box}body{font:15px/1.5 system-ui;color:#182c39;background:#f3f6f6;margin:0}
main{max-width:1220px;margin:auto;padding:4vw}header,section{padding:22px 28px;border-radius:14px;margin:16px 0}
header{color:white;background:#133246;border-left:8px solid #35c4aa}h1{font-size:clamp(22px,4vw,36px);margin:6px 0}
header small{color:#9ef2df;letter-spacing:.14em}section{background:white;border:1px solid #d9e5e5}
h2{font-size:19px;margin:0 0 14px}div{overflow:auto}table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}
th,td{padding:11px;text-align:right;border-bottom:1px solid #e1e7e8;white-space:nowrap}th{color:#286258;background:#edf8f5}
th:first-child,td:first-child{text-align:left}tbody tr:hover{background:#f2fbfa}.na,p{color:#526776}
</style><main><header><small>GODLIKE / MEASUREMENT</small><h1>Search and AI visibility</h1>""" + escape(site) + \
        "</header>" + "".join(sections) + "<p>Editorial scores describe page features. Only observed answers contribute to visibility.</p></main></html>"


FILE = click.Path(exists=True, dir_okay=False, path_type=Path)


@click.command()
@click.argument("url")
@click.option("--observations", type=FILE)
@click.option("--baseline", type=FILE)
@click.option("--referrals", type=FILE)
@click.option("--bing", type=FILE)
@click.option("--benchmark", type=FILE)
@click.option("--gsc", is_flag=True, help="Request overall and generative AI performance for two adjacent periods.")
@click.option("--days", type=click.IntRange(1, 90), default=28)
@click.option("--end", type=click.DateTime(formats=["%Y-%m-%d"]))
@click.option("--output", type=click.Path(dir_okay=False, path_type=Path), required=True)
def dashboard(url, observations, baseline, referrals, bing, benchmark, gsc, days, end, output):
    """Build a local, self-contained performance and visibility dashboard."""
    def read(path):
        return json.loads(path.read_text(encoding="utf-8-sig")) if path else None

    if not public_url(url) or (baseline and not observations) or output.suffix.lower() != ".html":
        raise click.UsageError("Provide a public URL, an HTML output, and observations for any baseline.")
    try:
        answers = visibility(parse_log(read(observations), url),
                             parse_log(read(baseline), url) if baseline else None) if observations else None
        overall = ai = None
        if gsc:
            finish = end.date() if end else date.today() - timedelta(days=3)
            start = finish - timedelta(days=2*days-1)
            if start < date(2026, 5, 18):
                raise click.ClickException("Both Google AI windows must start on or after 2026-05-18.")
            overall = periods(performance(url, start, finish, "overall"), start, days)
            ai = periods(performance(url, start, finish, "generativeAi"), start, days)
        html = render(url, benchmark=read(benchmark), ai=ai, overall=overall, answers=answers,
                      bing=read(bing), referrals=read(referrals))
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(html, encoding="utf-8")
    except (ValueError, TypeError, AttributeError, KeyError, OSError, requests.RequestException) as exc:
        raise click.ClickException("Cannot build dashboard. Check data files, available dates and access.") from exc
    click.echo(str(output))
