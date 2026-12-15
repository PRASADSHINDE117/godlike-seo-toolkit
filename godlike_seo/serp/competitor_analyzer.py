"""
Competitor Analysis and SERP Benchmark Engine.

Features:
- Discovers top-ranking competitors for a user-specified query
- Crawls and scrapes top competitor landing pages
- Performs head-to-head comparison on 12+ on-page SEO ranking factors
- Computes Competitive Gap Score (0-100)
- Generates tactical recommendations for outranking competitors to reach #1
"""

from __future__ import annotations

from dataclasses import replace
import logging
import re
import time
from typing import List, Optional
from urllib.parse import urlparse, urljoin
from godlike_seo.serp.keyword_analyzer import contains_phrase

import ipaddress
import socket
import urllib3
from types import SimpleNamespace
from bs4 import BeautifulSoup

from godlike_seo.models import (
    CompetitorAnalysis,
    CompetitorMetrics,
    SERPAnalysis,
)
from godlike_seo.serp.serp_scraper import SERPScraper

logger = logging.getLogger(__name__)


def fetch_public(url, headers, ca_bundle):
    """Connect to a checked IP while retaining the original TLS and Host identity."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None:
        raise ValueError("Unsupported competitor URL")
    secure = parsed.scheme == "https"
    port = parsed.port or (443 if secure else 80)
    addresses = [ipaddress.ip_address(a[4][0]) for a in socket.getaddrinfo(
        parsed.hostname, port, type=socket.SOCK_STREAM)]
    if not addresses or any(not a.is_global or a.is_multicast or a.is_reserved for a in addresses):
        raise ValueError("Non-public address blocked")
    ip = str(addresses[0])
    if secure:
        pool = urllib3.HTTPSConnectionPool(ip, port, server_hostname=parsed.hostname,
            assert_hostname=parsed.hostname, cert_reqs="CERT_REQUIRED", ca_certs=ca_bundle)
    else:
        pool = urllib3.HTTPConnectionPool(ip, port)
    target = (parsed.path or "/") + ("?" + parsed.query if parsed.query else "")
    with pool:
        resp = pool.urlopen("GET", target, headers={**headers, "Host": parsed.netloc}, timeout=10,
                            redirect=False, retries=False, preload_content=False)
        try:
            body = resp.read(4_000_001)
            if len(body) > 4_000_000:
                raise ValueError("Competitor response too large")
            return SimpleNamespace(status_code=resp.status, headers=resp.headers, text=body)
        finally:
            resp.close()


class CompetitorAnalyzer:
    """Compares your page against top-ranking SERP competitors to give actionable advice."""

    def __init__(self, scraper: Optional[SERPScraper] = None):
        self.scraper = scraper or SERPScraper()
        self._pages = {}
        self.page_fetches = 0

    @staticmethod
    def _host(url: str) -> str:
        return (urlparse(url).hostname or "").lower().removeprefix("www.")

    def _scrape_page_metrics(self, url: str, target_keyword: str) -> CompetitorMetrics:
        """Fetch a single page and calculate key on-page ranking factors."""
        if url in self._pages:
            metrics, body_text = self._pages[url]
            return self._align(replace(metrics), body_text, target_keyword)
        self.page_fetches += 1
        body_text = ""
        parsed = urlparse(url)
        domain = parsed.netloc

        metrics = CompetitorMetrics(domain=domain, url=url, has_https=parsed.scheme == "https")

        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        }

        try:
            try:
                import certifi
                verify_target = certifi.where()
            except Exception:
                verify_target = True

            t0 = time.perf_counter()
            resp = fetch_public(url, headers, verify_target)
            metrics.response_time_ms = round((time.perf_counter() - t0) * 1000, 1)
            metrics.http_status_code = resp.status_code
            metrics.fetch_status = "fetched" if resp.status_code == 200 else "http_error"

            if resp.status_code == 200:
                if "html" not in resp.headers.get("Content-Type", "text/html").lower():
                    metrics.fetch_status = "non_html"
                    return metrics
                soup = BeautifulSoup(resp.text, "lxml")
                if not soup.get_text(strip=True) or soup.select_one('form[action*="captcha"]'):
                    metrics.fetch_status = "unusable"
                    return metrics

                # Title
                title_tag = soup.find("title")
                metrics.title = title_tag.get_text(strip=True) if title_tag else ""

                # Meta desc
                meta = soup.find("meta", attrs={"name": re.compile(r"^description$", re.I)})
                metrics.meta_description = meta.get("content", "").strip() if meta else ""

                # H1
                h1_tag = soup.find("h1")
                metrics.h1 = h1_tag.get_text(strip=True) if h1_tag else ""

                # Headings count
                headings = soup.find_all(re.compile(r"^h[1-6]$"))
                metrics.heading_count = len(headings)

                # Links
                for a in soup.find_all("a", href=True):
                    href = a["href"]
                    if self._host(urljoin(url, href)) == self._host(url):
                        metrics.total_internal_links += 1
                    else:
                        metrics.total_external_links += 1

                # Images
                metrics.total_images = len(soup.find_all("img"))

                # Schema
                metrics.has_structured_data = bool(soup.find("script", attrs={"type": "application/ld+json"}))

                # OG tags
                metrics.has_og_tags = bool(soup.find("meta", property=re.compile(r"^og:", re.I)))

                # Text content & Word count
                for tag in soup(["script", "style", "noscript", "svg"]):
                    tag.decompose()
                body_text = (soup.body or soup).get_text(separator=" ", strip=True)
                words = re.findall(r"\b\w+\b", body_text.lower())
                metrics.word_count = len(words)

                # Content depth proxy score (0-100)
                depth = min(100.0, (metrics.word_count / 20.0) + (metrics.heading_count * 2.0) + (10 if metrics.has_structured_data else 0))
                metrics.content_depth_score = round(depth, 1)

        except Exception as e:
            metrics.fetch_status = "failed"
            metrics.fetch_error = type(e).__name__
            logger.debug("Competitor fetch failed (%s)", type(e).__name__)

        # Scope cache to this run and recompute all query-dependent fields on hits.
        if len(self._pages) < 100:
            self._pages[url] = (replace(metrics), body_text)
        return self._align(metrics, body_text, target_keyword)

    @staticmethod
    def _align(metrics, body_text, query):
        metrics.keyword_in_title = contains_phrase(metrics.title, query)
        metrics.keyword_in_h1 = contains_phrase(metrics.h1, query)
        metrics.keyword_in_meta = contains_phrase(metrics.meta_description, query)
        words = re.findall(r"\w+", query.casefold())
        if metrics.word_count and words:
            pattern = r"\b" + r"\W+".join(map(re.escape, words)) + r"\b"
            hits = len(re.findall(pattern, body_text.casefold()))
            metrics.keyword_density = round(100 * hits * len(words) / metrics.word_count, 2)
        return metrics

    def analyze_for_keyword(
        self,
        target_keyword: str,
        your_url: str,
        max_competitors: int = 5,
        *, serp_data: Optional[SERPAnalysis] = None,
    ) -> CompetitorAnalysis:
        """Find top search results for the keyword and compare against your URL."""
        logger.info("Scraping SERP for '%s' to benchmark against %s", target_keyword, your_url)
        if serp_data is None:
            serp_data = self.scraper.scrape(target_keyword, num_results=max_competitors + 5)
        elif serp_data.keyword != target_keyword:
            raise ValueError("SERP query mismatch")

        your_domain = self._host(your_url)

        # Determine your ranking position if already in SERP
        your_position = 0
        for item in sorted(serp_data.results, key=lambda r: r.position):
            if self._host(item.url) == your_domain:
                your_position = item.position
                break

        competitors: List[CompetitorMetrics] = []
        seen = {your_domain}
        candidates = []
        for item in sorted(serp_data.results, key=lambda r: r.position):
            host = self._host(item.url)
            parsed = urlparse(item.url)
            if host and host not in seen and parsed.scheme in ("https", "http") and parsed.username is None:
                candidates.append(item)
                seen.add(host)

        gaps: List[str] = []
        recommendations: List[str] = []
        your_metrics = CompetitorMetrics(domain=your_domain, url=your_url, position=your_position)
        if candidates and max_competitors > 0 and serp_data.search_engine != "unavailable":
            your_metrics = self._scrape_page_metrics(your_url, target_keyword)
            your_metrics.position = your_position
            if your_metrics.fetch_status == "fetched":
                for item in candidates[:max_competitors + 2]:
                    comp = self._scrape_page_metrics(item.url, target_keyword)
                    if comp.fetch_status != "fetched":
                        continue
                    comp.position = item.position
                    competitors.append(comp)
                    if len(competitors) >= max_competitors:
                        break

        if not competitors:
            reason = ("Search results unavailable" if not serp_data.results else
                      "No distinct competitors captured" if not candidates else
                      "Target page unavailable" if your_metrics.fetch_status != "fetched" else
                      "No usable competitor pages")
            return CompetitorAnalysis(
                keyword=target_keyword, your_url=your_url, your_position=your_position,
                your_metrics=your_metrics, gaps=[reason],
                recommendations=["Check search and fetch availability before drawing comparisons."],
                parity_status="INCONCLUSIVE", search_engine=serp_data.search_engine,
                search_language=serp_data.search_language, search_country=serp_data.search_country,
                serp_results=serp_data.results, serp_retrieved_at=serp_data.retrieved_at,
            )

        avg_comp_words = sum(c.word_count for c in competitors) / max(1, len(competitors))
        avg_comp_headings = sum(c.heading_count for c in competitors) / max(1, len(competitors))
        schema_count = sum(1 for c in competitors if c.has_structured_data)
        n_comp = len(competitors)

        for attribute, label in (("keyword_in_title", "title"), ("keyword_in_h1", "H1")):
            count = sum(getattr(c, attribute) for c in competitors)
            if count and not getattr(your_metrics, attribute):
                gaps.append(f"{count}/{n_comp} competitors mention '{target_keyword}' in the {label}.")
                recommendations.append(f"Review the {label} for a natural description of this search intent.")

        # 1. Word Count Comparison (Advisory Heuristic)
        if your_metrics.word_count < avg_comp_words * 0.75:
            gap = f"Content Length Observation (Advisory, n={n_comp}): Competitors average {avg_comp_words:.0f} words, while you have {your_metrics.word_count} words."
            gaps.append(gap)
            recommendations.append(
                f"Heuristic Structural Gap Observation (n={n_comp}): Competitor pages average {avg_comp_words:.0f} words vs your {your_metrics.word_count} words. "
                "Note: Word count is not a direct Google ranking factor; review whether competitors answer related sub-topics, FAQs, or intent facets that your page omits."
            )

        # 4. Heading structure
        if your_metrics.heading_count < avg_comp_headings * 0.6:
            gaps.append(f"Content Structure Observation (n={n_comp}): Competitors use {avg_comp_headings:.1f} headings (H1-H6) on average, vs {your_metrics.heading_count} on your page.")
            recommendations.append(
                "Consider breaking your content into organized sub-topics with descriptive H2 and H3 subheadings for scannability."
            )

        # 5. Schema markup
        if not your_metrics.has_structured_data and schema_count >= 2:
            gaps.append(f"Structured Data Gap ({schema_count}/{n_comp} competitors): Top competitors provide Schema.org JSON-LD structured data.")
            recommendations.append(
                "Add JSON-LD Schema (Article, FAQPage, or Product) to qualify for Google rich search results."
            )

        # 6. HTTP Request Latency / Round-Trip Time
        avg_speed = sum(c.response_time_ms for c in competitors) / max(1, len(competitors))
        if your_metrics.response_time_ms > avg_speed * 1.5 and your_metrics.response_time_ms > 1000:
            gaps.append(f"HTTP Latency Gap: Your page round-trip latency is {your_metrics.response_time_ms:.0f}ms vs competitors average {avg_speed:.0f}ms.")
            recommendations.append(
                "Improve server response time (TTFB/RTT) and enable edge caching to improve server latency relative to competitors."
            )

        # Multi-factor Weighted Parity Modeling:
        # 1. Content Depth (30%):
        score_content = min(30.0, (your_metrics.word_count / max(100.0, avg_comp_words)) * 30.0)
        # 2. Keyword Topical Alignment (25%):
        score_kw = (15.0 if your_metrics.keyword_in_title else 0.0) + (10.0 if your_metrics.keyword_in_h1 else 0.0)
        # 3. Structured Data Readiness (20%):
        score_schema = 20.0 if your_metrics.has_structured_data else (10.0 if schema_count == 0 else 0.0)
        # 4. Latency Parity (15%):
        score_speed = 15.0 if your_metrics.response_time_ms <= avg_speed else max(0.0, 15.0 - ((your_metrics.response_time_ms - avg_speed) / 100.0))
        # 5. Technical Baseline (10%):
        score_tech = (5.0 if your_metrics.has_https else 0.0) + (5.0 if your_metrics.has_og_tags else 0.0)

        parity_score = round(min(100.0, max(10.0, score_content + score_kw + score_schema + score_speed + score_tech)), 1)

        parity_status = "HIGH_COMPETITIVE_PARITY" if parity_score >= 80 else ("MODERATE_PARITY" if parity_score >= 60 else "NEEDS_OPTIMIZATION")

        return CompetitorAnalysis(
            keyword=target_keyword,
            your_url=your_url,
            your_position=your_position,
            your_metrics=your_metrics,
            competitors=competitors,
            gaps=gaps,
            recommendations=recommendations,
            competitive_gap_score=parity_score,
            parity_status=parity_status,
            search_engine=serp_data.search_engine,
            search_language=serp_data.search_language,
            search_country=serp_data.search_country,
            serp_results=serp_data.results,
            serp_retrieved_at=serp_data.retrieved_at,
        )
