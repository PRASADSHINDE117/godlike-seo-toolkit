"""Static GEO evidence and independently recorded assistant visibility."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import date
import json
from pathlib import Path
import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup
import click

from godlike_seo.serp.keyword_analyzer import terms

POLICIES = ("OAI-SearchBot", "PerplexityBot", "Googlebot", "Bingbot", "GPTBot", "Google-Extended")
ENGINES = ("chatgpt", "perplexity", "gemini", "google_ai_overviews", "google_ai_mode", "copilot")
ACTIONS = {
    "topic": "Use a descriptive title and a primary heading that name the same subject.",
    "answer": "Give a concise, self-contained answer near the start of the main content.",
    "structure": "Group details under descriptive headings or use a list or comparison table.",
    "attribution": "Identify the responsible author or publisher with a byline or author metadata.",
    "date": "Show a genuine publication or revision date in machine-readable form.",
    "sources": "Link relevant claims to independent primary evidence when available.",
}


def host(url):
    parsed = urlsplit(url)
    if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None
            or re.search(r"[\s\\]", parsed.netloc)):
        raise ValueError("Invalid HTTP URL")
    return parsed.hostname.casefold().removeprefix("www.").rstrip(".")


def valid_date(value):
    try:
        return date.fromisoformat(value.strip()[:10]) <= date.today()
    except (TypeError, ValueError, AttributeError):
        return False


def content_signals(html, url):
    """Inspect content without copying source text or third-party URLs into results."""
    soup = BeautifulSoup(html, "lxml")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    author = any(tag.get("content", "").strip() for tag in soup.select('meta[name="author" i]'))
    dated = any(valid_date(t.get("content")) for t in soup.select(
        'meta[property="article:published_time"],meta[property="article:modified_time"]'))
    for el in soup.select("script,style,noscript,template,nav,footer,aside,form,[hidden],[aria-hidden=true],[data-nosnippet]"):
        el.decompose()
    body = soup.find("main") or soup.find("article") or soup.body or soup
    h1 = body.find("h1")
    heading = h1.get_text(" ", strip=True) if h1 else ""
    subject = (set(terms(heading)) & set(terms(title))) - {"a", "an", "and", "of", "for", "the", "to", "in"}
    paragraphs = [p.get_text(" ", strip=True) for p in body.select("p")[:3]]
    answer = any(12 <= len(terms(p)) <= 85 and set(terms(p)) & set(terms(heading or title))
                 and re.search(r"[.!?。！？]", p) for p in paragraphs)
    structure = any(len(terms(el.get_text(" ", strip=True))) >= 2 for el in body.select("h2,h3"))
    structure |= any(len(el.select("li")) >= 2 for el in body.select("ul,ol"))
    structure |= any(el.select_one("th") and el.select_one("td") for el in body.select("table"))
    author |= any(el.get_text(strip=True) for el in body.select('[rel~="author"],[itemprop="author"],.byline'))
    dated |= any(valid_date(el.get("datetime")) for el in body.select("time[datetime]"))
    sources = set()
    for link in body.select("p a[href],li a[href],cite a[href],blockquote a[href]"):
        try:
            domain = host(urljoin(url, link["href"]))
        except ValueError:
            continue
        if domain != host(url) and not domain.endswith("." + host(url)) and link.get_text(strip=True):
            sources.add(domain)
    return dict(topic=bool(subject), answer=answer, structure=structure, attribution=author,
                date=dated, sources=bool(sources))


def audit_pages(pages, root, parser=None, sitemap=None):
    from godlike_seo.research import public_url
    rows = []
    gaps = Counter()
    seen = set()
    for p in pages:
        url = p.final_url or p.url
        if (not public_url(url) or host(url) != host(root) or url in seen or p.is_auth_gate
                or p.page_type.value != "public_content" or not p.has_html or p.status_code != 200):
            continue
        seen.add(url)
        flags = []
        if not p.is_indexable or p.robots_txt_status == "DISALLOWED":
            flags.append("not_indexable")
        if p.canonical_url and p.canonical_url.rstrip("/") != url.rstrip("/"):
            flags.append("alternate_canonical")
        if p.is_snippet_blocked:
            flags.append("snippet_restricted")
        policies = {}
        same_origin = urlsplit(url)[:2] == urlsplit(root)[:2]
        for agent in POLICIES:
            if parser is None or not same_origin:
                policies[agent] = "unknown"
            else:
                policies[agent] = "allowed" if parser.can_fetch(agent, url) else "disallowed"
        row = dict(url=url, flags=flags, robots=policies, score=None)
        if not p.html_raw.strip():
            flags.append("missing_html")
        elif "not_indexable" not in flags and "alternate_canonical" not in flags:
            signals = content_signals(p.html_raw, url)
            missing = [k for k, ok in signals.items() if not ok]
            gaps.update(missing)
            row.update(score=round(100 * sum(signals.values()) / len(signals), 1), missing=missing)
        checks = []

        def check(rule, status, evidence):
            checks.append(dict(rule_id="GEO-" + rule.upper(), rule_version="1.0", status=status, evidence=evidence))

        for name, policy in policies.items():
            status = {"allowed": "PASS", "disallowed": "FAIL", "unknown": "INCONCLUSIVE"}[policy]
            if name in ("GPTBot", "Google-Extended") and policy == "disallowed":
                status = "NOT_APPLICABLE"
            check(name, status, "robots.txt policy: " + policy)
        check("index", "FAIL" if "not_indexable" in flags else "INCONCLUSIVE" if "missing_html" in flags else "PASS",
              p.indexability_reason if "missing_html" not in flags else "Metadata-only snapshot")
        check("snippets", "FAIL" if p.is_snippet_blocked else "INCONCLUSIVE" if "missing_html" in flags else "PASS", p.snippet_blocking_reason or "No full snippet block detected")
        check("canonical", "FAIL" if "alternate_canonical" in flags or p.canonical_state.value in ("multiple","invalid")
              else "PASS" if p.canonical_url else "INCONCLUSIVE", p.canonical_state.value)
        check("sitemap", "SKIPPED" if sitemap is None else "PASS" if sitemap else "INCONCLUSIVE",
              "Discovery not requested" if sitemap is None else f"{len(sitemap)} sitemap URLs found")
        check("edge", "INCONCLUSIVE", "A toolkit response does not verify crawler-specific CDN or firewall access")
        if p.rendered_dom is not None and p.raw_source_html is not None:
            source = content_signals(p.raw_source_html, url)
            rendered = content_signals(p.rendered_dom, url)
            differences = [k for k in source if source[k] != rendered[k]]
            if p.raw_title != p.title or p.raw_h1_tags != p.h1_tags:
                differences.append("headings_or_title")
            check("render", "FAIL" if differences else "PASS", "Changed signals: " + (", ".join(differences) or "none"))
        else:
            check("render", "SKIPPED", "No paired source and rendered DOM")
        if row["score"] is not None:
            for name, passed in signals.items():
                check(name, "PASS" if passed else "FAIL", f"{name} pattern " + ("found" if passed else "absent"))
        else:
            for name in ACTIONS:
                check(name, "INCONCLUSIVE" if "missing_html" in flags else "NOT_APPLICABLE", ", ".join(flags))
        row["checks"] = checks
        rows.append(row)
    rows.sort(key=lambda r: r["url"])
    scores = [r["score"] for r in rows if r["score"] is not None]
    coverage = Counter(c["status"] for row in rows for c in row["checks"])
    return dict(pages=rows, scored=len(scores), coverage=coverage,
                mean_score=round(sum(scores) / len(scores), 1) if scores and len(scores) == len(rows) and len(rows) == len(pages) else None,
                actions=[dict(signal=k, pages=n, action=ACTIONS[k]) for k, n in sorted(
                    gaps.items(), key=lambda item: (-item[1], item[0]))])


@dataclass(frozen=True)
class Observation:
    cited: bool
    mentioned: bool
    recommended: bool
    total_links: int
    target_links: int
    first_rank: int | None
    supported: int
    reviewed: int
    correct: bool | None
    consistent: bool | None
    competitors: tuple[str, ...] | None


CONTROL = ("location", "language", "account_state", "search_mode", "model")


def parse_log(records, site):
    """Pair only runs with matching conditions. Never retain prompts or answer text in output."""
    if not isinstance(records, list) or not records:
        raise ValueError("Require a nonempty array")
    output = {}
    for row in records:
        engine = row["engine"]
        if row.get("target") and host(row["target"]) != host(site):
            continue
        if engine not in ENGINES or not all(isinstance(row[k], str) and row[k].strip()
                                             for k in ("id", *CONTROL)):
            raise ValueError("Invalid engine or run metadata")
        date.fromisoformat(row["date"])
        key = (engine, row["id"], row.get("repeat", 1), *(row[k] for k in CONTROL))
        if key in output:
            raise ValueError("Duplicate observation")
        if row["status"] == "unavailable":
            output[key] = None
            continue
        if (row["status"] != "answered" or not isinstance(row["citations"], list)
                or type(row["mentioned"]) is not bool or type(row["recommended"]) is not bool):
            raise ValueError("Incomplete observation")
        for field in ("facts_correct", "brand_consistent"):
            if row.get(field) is not None and type(row[field]) is not bool:
                raise ValueError("Invalid review label")
        competitors = row.get("competitors")
        if competitors is not None and (not isinstance(competitors, list) or
                                         not all(isinstance(c, str) and c for c in competitors)):
            raise ValueError("Invalid competitors")
        links = {}
        for link in row["citations"]:
            href = link if isinstance(link, str) else link["url"]
            supported = None if isinstance(link, str) else link.get("supported")
            if supported is not None and type(supported) is not bool:
                raise ValueError("Invalid citation label")
            u = urlsplit(href)
            cleaned = (host(href), u.path.rstrip("/"), u.query)
            if cleaned not in links or links[cleaned] is None:
                links[cleaned] = supported
        targets = [(i, value) for i, (url, value) in enumerate(links.items(), 1) if url[0] == host(site)]
        output[key] = Observation(bool(targets), row["mentioned"], row["recommended"], len(links),
                                  len(targets), targets[0][0] if targets else None,
                                  sum(v is True for _, v in targets), sum(v is not None for _, v in targets),
                                  row.get("facts_correct"), row.get("brand_consistent"),
                                  tuple(competitors) if competitors is not None else None)
    if not output:
        raise ValueError("No matching targets")
    return output


def rates(items):
    available = [entry for entry in items if entry is not None]
    total = len(available)
    result = dict(answered=total, unavailable=len(items)-total)

    def ratio(name, numerator, denominator):
        result[name] = numerator
        result[name + "_n"] = denominator
        result[name + "_pct"] = round(100 * numerator / denominator, 1) if denominator else None

    for metric in ("cited", "mentioned", "recommended"):
        ratio(metric, sum(getattr(entry, metric) for entry in available), total)
    ratio("citation_share", sum(e.target_links for e in available), sum(e.total_links for e in available))
    ratio("citation_accuracy", sum(e.supported for e in available), sum(e.reviewed for e in available))
    ratio("first_citation", sum(e.first_rank == 1 for e in available), result["cited"])
    for key, attribute in (("factual_accuracy", "correct"), ("consistency", "consistent")):
        labels = [getattr(e, attribute) for e in available if getattr(e, attribute) is not None]
        ratio(key, sum(labels), len(labels))
    rivals = [e for e in available if e.competitors is not None]
    ratio("competitor_visible", sum(bool(e.competitors) for e in rivals), len(rivals))
    return result


def visibility(current, baseline=None):
    results = {}
    for engine in ("all", *ENGINES):
        keys = {k for k in current if engine == "all" or k[0] == engine}
        if not keys:
            continue
        summary = rates([current[k] for k in keys])
        if baseline is not None:
            paired = [k for k in keys if current[k] is not None and baseline.get(k) is not None]
            before = rates([baseline[k] for k in paired])
            after = rates([current[k] for k in paired])
            deltas = {name + "_pp": round(100 * (after[name]-before[name]) / len(paired), 1)
                      if paired else None for name in ("cited", "mentioned", "recommended")}
            summary["paired"] = dict(n=len(paired), before=before, after=after, change=deltas)
        results[engine] = summary
    return results


@click.command()
@click.argument("url")
@click.option("--max-pages", type=click.IntRange(1, 100), default=12, show_default=True)
@click.option("--snapshot", type=click.Path(exists=True, dir_okay=False, path_type=Path),
              help="Local JSON page array with html fields for static checks.")
@click.option("--observations", type=click.Path(exists=True, dir_okay=False, path_type=Path),
              help="Analyze a local answer log instead of crawling.")
@click.option("--baseline", type=click.Path(exists=True, dir_okay=False, path_type=Path),
              help="Pair observations by engine and prompt ID with this earlier log.")
def geo(url, max_pages, snapshot, observations, baseline):
    """Check public content for GEO or measure citations from local answer logs."""
    from godlike_seo.research import emit, public_url, load_pages
    if not public_url(url):
        raise click.ClickException("Use a public site URL without credentials or query parameters.")
    if (baseline and not observations) or (snapshot and observations):
        raise click.UsageError("Use --baseline with --observations. Use --snapshot separately.")
    if observations:
        def read(path):
            return parse_log(json.loads(path.read_text(encoding="utf-8-sig")), url)
        try:
            summary = visibility(read(observations), read(baseline) if baseline else None)
        except (AttributeError, OSError, TypeError, ValueError, KeyError) as exc:
            raise click.ClickException("Invalid answer log. Check unique IDs, engines, statuses, labels and URLs.") from exc
        emit({"visibility": summary})
        return
    try:
        pages, parser, sitemap = load_pages(url, snapshot, max_pages, sitemap=True)
        result = audit_pages(pages, url, parser, sitemap)
    except (AttributeError, OSError, TypeError, ValueError, KeyError) as exc:
        raise click.ClickException("Invalid GEO page input. Check the snapshot and HTML fields.") from exc
    if not result["pages"]:
        raise click.ClickException("No readable public HTML pages found. Check site access and robots rules.")
    emit({"geo": result})
