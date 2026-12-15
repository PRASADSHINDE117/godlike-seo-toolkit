"""Reproducible, offline acceptance evaluation. Only private holdout input is optional."""
import argparse
import hashlib
import json
import math
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

from bs4 import BeautifulSoup
from click.testing import CliRunner
from openpyxl import load_workbook

from compare import BASE, ROOT


def document(title="Trail equipment guide", body="<h1>Trail equipment</h1>", meta=""):
    return f"<html><head><title>{title}</title>{meta}</head><body><main>{body}</main></body></html>"


def cases():
    routes = ["/category/tents", "/product/pack", "/guides/account-security", "/cart", "/login", "/api/list"]
    for index, route in enumerate(routes):
        public = index < 3
        for h1 in (0, 1, 2):
            for canonical in ("self", "missing", "invalid", "duplicate"):
                url = "https://suite.test" + route
                tag = f'<link rel="canonical" href="{url}">'
                meta = {"self": tag, "missing": "", "invalid": '<link rel="canonical" href="mailto:owner">',
                        "duplicate": tag + '<link rel="canonical" href="/other">'}[canonical]
                yield dict(id=f"matrix-{index}-{h1}-{canonical}", environment="production",
                           pages=[dict(url=url, html=document(body="<h1>Equipment</h1>"*h1, meta=meta))],
                           labels={"MISSING_H1_TAG": public and h1 == 0, "MULTIPLE_H1_TAGS": public and h1 == 2,
                                   "MISSING_CANONICAL_TAG": public and canonical == "missing",
                                   "INVALID_CANONICAL": public and canonical == "invalid",
                                   "CONFLICTING_CANONICAL_TAGS": public and canonical == "duplicate"})
    yield dict(id="example-domain", environment="production",
               pages=[dict(url="https://example.com/", html=document("Example Domain",
               '<h1>Example Domain</h1><p>This domain illustrates examples in documentation and can be used without permission.</p>'
               '<a href="https://iana.org/domains/example">Learn more</a>'))],
               labels={"VERY_THIN_CONTENT": False, "MISSING_H1_TAG": False})
    for path, invalid in (("undefined", True), ("null", True), ("NaN", True), ("nullify", False),
                          ("camp+gear", False), ("camp%20gear", False), ("पुणे", False)):
        yield dict(id="sharepal-"+path, environment="production",
                   pages=[dict(url="https://sharepal.test/location/"+path, html=document())],
                   labels={"MALFORMED_LOCATION_URL": invalid})
    yield dict(id="sharepal-category", environment="production",
               pages=[dict(url=f"https://sharepal.test/category?city={city}",
                           html=document(body=f"<h1>Tents in {city}</h1>")) for city in ("pune", "delhi")],
               labels={"DUPLICATE_TITLE_TAG": True, "MISSING_CANONICAL_WITH_QUERY": True})
    for environment in ("production", "staging", "development"):
        for kind in ("meta", "header", "both", "clear"):
            for private in (False, True):
                records = []
                for slug in (["cart", "account/orders"] if private else ["tents", "tools"]):
                    meta = '<meta name="robots" content="noindex">' if kind in ("meta", "both") else ""
                    records.append(dict(url="https://tental.test/" + slug, html=document(slug, meta=meta),
                                        x_robots_tag="noindex" if kind in ("header", "both") else ""))
                yield dict(id=f"tental-{environment}-{kind}-{private}", pages=records, environment=environment,
                           labels={"SITEWIDE_INDEXATION_BLOCK": environment == "production" and not private and kind != "clear"})
    for state in ("nosnippet", "max-snippet:0", "max-snippet:-1", "index,follow"):
        yield dict(id="snippet-"+state, environment="production",
                   pages=[dict(url="https://tental.test/article", html=document(meta=f'<meta name="robots" content="{state}">'))],
                   labels={"SEARCH_SNIPPET_BLOCKED": state in ("nosnippet", "max-snippet:0")})


def assess(samples, *, private=False):
    from godlike_seo.crawler import SEOCrawler
    from godlike_seo.analyzers.issue_detector import SEOIssueDetector
    from urllib.parse import urlsplit
    crawler = SEOCrawler()
    rows = []
    ids = set()
    for sample in samples:
        if sample["id"] in ids or not sample["labels"] or not sample["pages"]:
            raise ValueError("Missing labels, pages or duplicate ID")
        ids.add(sample["id"])
        pages = []
        for record in sample["pages"]:
            url = record["url"]
            crawler._target_domain = urlsplit(url).netloc
            page, _ = crawler._extract_page_data(url, url, record.get("status", 200),
                {"content-type": "text/html", "x-robots-tag": record.get("x_robots_tag", "")},
                record["html"], 0, [], 0)
            pages.append(page)
        issues = SEOIssueDetector(environment=sample["environment"]).analyze(pages)
        critical = [i.issue_id for i in issues if i.severity.value == "critical"]
        for rule, expected in sample["labels"].items():
            if type(expected) is not bool:
                raise ValueError("Labels must be booleans")
            findings = [i for i in issues if i.issue_id == rule]
            evidence = [i.evidence for i in findings if i.evidence and i.evidence != "Evaluated against document tree and response headers."]
            status = "FAIL" if evidence else "INCONCLUSIVE" if findings or any(p.status_code == 0 for p in pages) else "PASS"
            digest = hashlib.sha256(json.dumps(sample, sort_keys=True).encode()).hexdigest()
            rows.append(dict(id=digest if private else sample["id"], digest=digest, rule=rule, expected=expected,
                             page_type=pages[0].page_type.value, status=status, environment=sample["environment"],
                             critical=critical, evidence=[] if private else evidence))
    return rows


def interval(x, n):
    if not n:
        return dict(hits=x, n=n, pct=None, ci95=None)
    p, z = x/n, 1.96
    mean = (p+z*z/(2*n))/(1+z*z/n)
    margin = z*math.sqrt(p*(1-p)/n+z*z/(4*n*n))/(1+z*z/n)
    return dict(hits=x, n=n, pct=round(100*p, 2), ci95=[round(100*max(0, mean-margin), 2),
                                                      round(100*min(1, mean+margin), 2)])


def stats(rows):
    tp = sum(r["expected"] and r["status"] == "FAIL" for r in rows)
    fp = sum(not r["expected"] and r["status"] == "FAIL" for r in rows)
    positives = sum(r["expected"] for r in rows)
    missing = sum(r["status"] not in ("PASS", "FAIL") for r in rows)
    return dict(n=len(rows), precision=interval(tp, tp+fp), recall=interval(tp, positives),
                fpr=interval(fp, len(rows)-positives), abstention=interval(missing, len(rows)))


def breakdown(rows):
    result = {"all": stats(rows)}
    for field in ("rule", "page_type"):
        for key in sorted({r[field] for r in rows}):
            result[key] = stats([r for r in rows if r[field] == key])
    return result


def exports(out):
    from godlike_seo.cli import cli
    from godlike_seo.models import CrawlResult, PageData
    records = []
    for label, count, discovered in [("empty", 0, 0), ("partial", 1, 2), ("complete", 2, 2)]:
        path = out / label
        pages = [PageData(url=f"https://audit.test/{i}", title=f"Equipment guide {i}", status_code=200)
                 for i in range(count)]
        crawl = CrawlResult(start_url="https://audit.test/", domain="audit.test", pages=pages,
                            pages_discovered_count=discovered, crawl_coverage_pct=100*count/max(1, discovered))
        with patch("godlike_seo.cli.SEOCrawler.crawl", return_value=crawl):
            result = CliRunner().invoke(cli, ["crawl", crawl.start_url, "--quiet", "--format", "all", "--output-dir", str(path)])
            if result.exception:
                raise result.exception
        def read(ext):
            return next(path.glob("*."+ext)).read_text(encoding="utf8")
        payload = json.loads(read("json"))
        shared = payload["shared_metrics"]
        soup = BeautifulSoup(read("html"), "lxml")
        html = {tr.th.text: tr.td.text for tr in soup.select("#audit-coverage tr")}
        markdown = dict(line.strip("|").strip().split(" | ") for line in read("md").split("## Audit coverage")[-1].splitlines()
                        if " | " in line and "Metric" not in line)
        workbook = load_workbook(next(path.glob("*.xlsx")), read_only=True, data_only=True)
        excel = dict(workbook["Audit coverage"].iter_rows(min_row=2, values_only=True))
        xlsx_rules = {r[0]: (r[6], r[3]) for r in workbook["Check Ledger"].iter_rows(min_row=2, values_only=True)}
        html_rules = {}
        for tr in soup.select("tr"):
            columns = tr.select("td")
            if len(columns) == 5 and columns[0].code and columns[0].small:
                html_rules[columns[0].code.text] = (columns[0].small.text[1:], columns[3].get_text(strip=True))
        md_rules = {key: (version, status) for key, version, status in
                    re.findall(r"^\| .([A-Z]+-\d+). v([0-9.]+) \| [^|]+\| [^|]+\| .([A-Z_]+). \|", read("md"), re.M)}
        ledger = {item["rule_id"]: (item["rule_version"], item["status"]) for item in payload["check_ledger"]}
        for key in sorted(set(ledger) | set(html_rules) | set(md_rules) | set(xlsx_rules)):
            values = [mapping.get(key) for mapping in (ledger, html_rules, md_rules, xlsx_rules)]
            records.append(dict(case=label, metric=key, json=values[0], html=values[1], md=values[2],
                                xlsx=values[3], agree=all(values) and len(set(values)) == 1))
        workbook.close()
        for key, value in shared.items():
            def equal(actual):
                return str(actual) == str(value) or (isinstance(value, (int,float)) and actual is not None and float(actual) == value)
            records.append(dict(case=label, metric=key, json=value, html=html.get(key), md=markdown.get(key),
                                xlsx=excel.get(key), agree=all(equal(t.get(key)) for t in (markdown, html, excel))))
    return records


def editorial():
    from godlike_seo.geo import content_signals
    rows = []
    for subject, sentence in (
        ("Camping tents", "For two hikers, compare packed weight, usable floor space and ventilation before choosing camping tents."),
        ("Keyword research", "Start keyword research with customer questions, then compare search intent against the pages you already publish."),
        ("Online courses", "Compare online courses by their prerequisites, assessed projects and access to instructor feedback."),
        ("PDF compression", "PDF compression can shrink large images, so check text readability before sharing a smaller copy."),
        ("Office chairs", "When comparing office chairs, look for adjustable seat depth, back support and a suitable height range."),
        ("Store software", "Choose store software by comparing payment fees, inventory controls and support for your preferred channels.")):
        body = f"<h1>{subject}</h1>"
        baseline = document(subject, body)
        revised = document(subject, body + f'<p>{sentence}</p><h2>Selection criteria</h2><p><a href="https://reference.test/evidence">Method</a></p>'
                           '<span class="byline">Research team</span><time datetime="2025-03-14">March 2025</time>')
        x, y = [content_signals(html, "https://site.test/") for html in (baseline, revised)]
        rows.append(dict(topic=subject, before=round(100*sum(x.values())/len(x),1),
                         after=round(100*sum(y.values())/len(y),1), closed=sum(y.values())-sum(x.values()),
                         before_signals=x, after_signals=y))
    return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--out", type=Path, default=ROOT/"build"/"acceptance")
    parser.add_argument("--holdout", type=Path, help="Independent human-labelled private fixture array")
    args = parser.parse_args()
    # Use the optional dependency fallback in both versions to avoid downloading suffix lists.
    sys.modules["tldextract"] = None
    if args.worker:
        print(json.dumps(assess(cases())))
        return
    sys.path.insert(0, str(ROOT))
    from godlike_seo.dashboard import render
    from godlike_seo import __version__
    os.environ["ENABLE_KEV_4B"] = "0"
    folder = args.out
    folder.mkdir(parents=True, exist_ok=True)
    archive = subprocess.check_output(["git", "archive", "--format=zip", BASE, "godlike_seo"], cwd=ROOT)
    with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as fp:
        fp.write(archive)
    try:
        old = json.loads(subprocess.check_output([sys.executable, __file__, "--worker"], cwd=ROOT,
                           env=dict(os.environ, PYTHONUTF8="1", PYTHONPATH=fp.name)))
    finally:
        Path(fp.name).unlink()
    current = assess(cases())
    held = []
    if args.holdout:
        samples = json.loads(args.holdout.read_text(encoding="utf-8-sig"))
        known = {r["url"] for case in cases() for r in case["pages"]}
        if any(r["url"] in known for case in samples for r in case["pages"]):
            raise ValueError("Holdout overlaps development pages")
        held = assess(samples, private=True)
    report_rows = exports(folder)
    gates = []
    def gate(name, value, target, passed):
        gates.append(dict(name=name, value=value, target=target, status="INCONCLUSIVE" if passed is None else "PASS" if passed else "FAIL"))
    checks = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-q"],
                            cwd=ROOT, capture_output=True, env=dict(os.environ, PYTHONUTF8="1"))
    log = checks.stderr.decode("utf8", errors="replace")
    match = re.search(r"Ran (\d+) tests", log)
    gate("Regression tests", int(match.group(1)) if match else 0, "All pass",
         bool(match and int(match.group(1)) and checks.returncode == 0 and "skipped=" not in log))
    good = sum(r["status"] == ("FAIL" if r["expected"] else "PASS") for r in current)
    gate("Deterministic labels", f"{good}/{len(current)}", "100%", good == len(current))
    prec = stats(held)["precision"]
    gate("Human holdout precision", prec["pct"], ">=95%", 100*prec["hits"] >= 95*prec["n"] if prec["n"] else None)
    critical = [r for r in current if r["rule"] == "SITEWIDE_INDEXATION_BLOCK" and r["expected"]]
    hits = sum(r["rule"] in r["critical"] for r in critical)
    gate("Critical blocker recall", f"{hits}/{len(critical)}", "100%", hits == len(critical) and hits > 0)
    false = {r["id"] for r in current if r["critical"] and (r["environment"] != "production" or r["page_type"] != "public_content")}
    gate("Critical false alarms", len(false), "0", not false)
    agree = sum(r["agree"] for r in report_rows)
    gate("Four-export parity", f"{agree}/{len(report_rows)}", "100%", bool(report_rows) and agree == len(report_rows))
    critical_population = {r["id"] for r in current if r["environment"] != "production" or r["page_type"] != "public_content"}
    verification = assess(json.loads((ROOT/"benchmarks"/"validation.json").read_text(encoding="utf8")))
    good = sum(r["status"] == ("FAIL" if r["expected"] else "PASS") for r in verification)
    gate("Separate synthetic evaluation", f"{good}/{len(verification)}", "100%", good == len(verification))
    data = dict(version=__version__, base=BASE, gates=gates, groups=breakdown(current), baseline=breakdown(old),
                held_out=breakdown(held), validation=breakdown(verification), content=editorial(),
                critical_controls=len(critical_population), exports=report_rows, cases=len(list(cases())),
                ready=all(g["status"] == "PASS" for g in gates))
    for name, rows in [("baseline", old), ("current", current), ("validation", verification), ("holdout", held), ("summary", data)]:
        (folder/(name+".json")).write_text(json.dumps(rows, indent=2, sort_keys=True)+"\n", encoding="utf8")
    (folder/"dashboard.html").write_text(render("Offline regression suite · "+__version__, benchmark=data), encoding="utf8")
    print(json.dumps([gates, data["cases"], stats(old), stats(current)], indent=2))
    if any(g["status"] == "FAIL" for g in gates):
        sys.exit(1)


if __name__ == "__main__":
    main()
