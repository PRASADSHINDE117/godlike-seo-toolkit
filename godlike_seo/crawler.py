"""
Production-grade Async SEO Crawler Engine 2.0.

Features:
- Deterministic RFC 3986 URL normalization via godlike_seo.utils.url_normalizer
- Case-insensitive & regex-based viewport, canonical, and meta tag extraction with raw evidence
- Multi-worker async crawling with aiohttp and BeautifulSoup4 (lxml)
- Robots.txt compliance and XML sitemap discovery
- Full link graph construction with anchor text and placement classification
- Full redirect hop recording and loop detection
- Content hashing (excluding script/style) for duplicate detection
- Real-time progress callbacks for CLI and web interfaces
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import logging
import re
import ssl
import time
import urllib.robotparser
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from urllib.parse import urljoin, urlparse
import xml.etree.ElementTree as ET

import aiohttp
from bs4 import BeautifulSoup

try:
    import tldextract
    _extract_domain = tldextract.TLDExtract(suffix_list_urls=(), cache_dir=None)
except ImportError:
    _extract_domain = None

try:
    from fake_useragent import UserAgent
    _ua = UserAgent()
except Exception:
    _ua = None

from godlike_seo.models import (
    CanonicalState,
    CrawlResult,
    CrawlStatus,
    HeadingData,
    HreflangTag,
    ImageData,
    IndexabilityEvidence,
    IndexabilityStatus,
    LinkData,
    OpenGraphData,
    PageData,
    PageType,
    RedirectHop,
    StructuredDataItem,
    TwitterCardData,
)
from godlike_seo.analyzers.page_classifier import PageClassifier
from godlike_seo.auth import AuthConfig, AuthManager
from godlike_seo.utils.url_normalizer import normalize_url, are_urls_equivalent

logger = logging.getLogger(__name__)

GODLIKE_USER_AGENT = "GodlikeSEO/3.1 (+https://github.com/PRASADSHINDE117/godlike-seo-toolkit; bot@godlike-seo.dev)"

DEFAULT_USER_AGENTS = [
    GODLIKE_USER_AGENT,
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:125.0) Gecko/20100101 Firefox/125.0",
]


@dataclass
class CrawlerConfig:
    """Crawler runtime configuration."""
    max_depth: int = 3
    max_pages: int = 200
    concurrency: int = 10
    rate_limit_delay: float = 0.05
    timeout_seconds: int = 15
    render_js: bool = False
    respect_robots_txt: bool = True
    parse_sitemap: bool = True
    user_agent: Optional[str] = None
    proxy: Optional[str] = None
    verify_ssl: bool = True  # P0: Certificate verification enabled by default
    environment: Optional[str] = None  # 'production', 'staging', 'development', 'unknown'
    public_only: bool = False
    enforce_public_network: bool = False


class PublicConnector(aiohttp.TCPConnector):
    """Validate the actual addresses the connector uses, including redirects and literal IPs."""
    async def _resolve_host(self, host, port, *args, **kwargs):
        addresses = await super()._resolve_host(host, port, *args, **kwargs)
        for item in addresses:
            address = ipaddress.ip_address(item["host"])
            if not address.is_global or address.is_multicast or address.is_reserved:
                raise ValueError("Non-public address blocked")
        return addresses


def check_scope(root, url):
    origin, destination = urlparse(root), urlparse(url)
    if (destination.scheme not in {"http", "https"} or destination.username is not None
            or (origin.scheme == "https" and destination.scheme != "https")
            or (origin.hostname or "").removeprefix("www.") != (destination.hostname or "").removeprefix("www.")
            or (destination.port or (443 if destination.scheme == "https" else 80))
            != (origin.port or (443 if destination.scheme == "https" else 80))):
        raise ValueError("Off-site, insecure or invalid crawl target")


class SEOCrawler:
    """Godlike SEO Crawler Engine 3.1."""

    def __init__(
        self,
        config: Optional[CrawlerConfig] = None,
        auth_config: Optional[AuthConfig] = None,
        progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> None:
        self.config = config or CrawlerConfig()
        self.auth_config = auth_config
        self.progress_callback = progress_callback
        self._user_agent: str = self.config.user_agent or GODLIKE_USER_AGENT

        self._auth_cookies: Dict[str, str] = {}
        self._auth_headers: Dict[str, str] = {}
        self._visited_urls: Set[str] = set()
        self._sitemap_urls: Set[str] = set()
        self._queue: asyncio.Queue[Tuple[str, int]] = asyncio.Queue()
        self._crawled_pages: List[PageData] = []
        self._link_graph: Dict[str, List[Tuple[str, str]]] = {}
        self._robots_parser: Optional[urllib.robotparser.RobotFileParser] = None
        self._target_domain: str = ""
        self._root_url: str = ""
        self._start_time: float = 0.0
        self._robots_sitemaps: List[str] = []
        self._crawl_lock = asyncio.Lock()
        self._host_lock = asyncio.Lock()
        self._last_host_request_time: float = 0.0
        self._reserved_pages: int = 0
        self._pw_playwright = None
        self._pw_browser = None
        self._pw_context = None

    def _get_user_agent(self) -> str:
        """Return a stable, consistent User-Agent across all audit requests and robots checks."""
        return self._user_agent

    def _is_same_domain(self, url: str) -> bool:
        """Check if URL belongs to the target domain."""
        parsed = urlparse(url)
        if not parsed.netloc:
            return True
        if self.config.public_only:
            return parsed.netloc.lower().removeprefix("www.") == self._target_domain.lower().removeprefix("www.")
        if _extract_domain:
            ext_target = _extract_domain(self._target_domain)
            ext_url = _extract_domain(parsed.netloc)
            return (ext_target.domain, ext_target.suffix) == (ext_url.domain, ext_url.suffix)
        target_host = self._target_domain.lower().split(":")[0].removeprefix("www.")
        url_host = parsed.netloc.lower().split(":")[0].removeprefix("www.")
        return target_host == url_host or url_host.endswith("." + target_host)

    def _is_crawlable_url(self, url: str) -> bool:
        """Filter out non-HTML files, mailto, tel, javascript, etc."""
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            return False

        if self.config.public_only:
            if (parsed.query or parsed.username is not None
                    or parsed.netloc.lower().removeprefix("www.") != self._target_domain.lower().removeprefix("www.")
                    or PageClassifier.classify(url)["page_type"].value != "public_content"):
                return False

        path = parsed.path.lower()
        # Cloudflare and CDN security/email obfuscation helpers are not site content
        if "/cdn-cgi/" in path or path.startswith("/cdn-cgi"):
            return False

        skip_extensions = (
            ".pdf", ".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".ico",
            ".mp4", ".mp3", ".avi", ".mov", ".zip", ".tar", ".gz", ".exe",
            ".dmg", ".css", ".js", ".json", ".xml", ".txt", ".woff", ".woff2", ".ttf"
        )
        if any(path.endswith(ext) for ext in skip_extensions):
            return False

        if self.config.respect_robots_txt and self._robots_parser:
            try:
                if not self._robots_parser.can_fetch(self._get_user_agent(), url):
                    return False
            except Exception:
                pass

        return True

    async def _fetch_robots_txt(self, session: aiohttp.ClientSession, base_url: str) -> None:
        """Fetch and parse robots.txt for the domain and extract sitemaps."""
        parsed = urlparse(base_url)
        robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
        self._robots_sitemaps = []
        try:
            async with session.get(robots_url, timeout=self.config.timeout_seconds) as resp:
                if resp.status == 200:
                    text = await resp.text()
                    parser = urllib.robotparser.RobotFileParser()
                    parser.parse(text.splitlines())
                    self._robots_parser = parser
                    # Parse sitemap directives declared in robots.txt
                    for line in text.splitlines():
                        clean_line = line.strip()
                        if clean_line.lower().startswith("sitemap:"):
                            parts = clean_line.split(":", 1)
                            if len(parts) > 1:
                                sm = parts[1].strip()
                                if sm.startswith(("http://", "https://")) and sm not in self._robots_sitemaps:
                                    self._robots_sitemaps.append(sm)
                    logger.info("Parsed robots.txt from %s (Discovered %d sitemaps)", robots_url, len(self._robots_sitemaps))
        except Exception as e:
            logger.debug("Could not fetch robots.txt: %s", e)

    async def _discover_sitemaps(self, session: aiohttp.ClientSession, base_url: str) -> List[str]:
        """Discover and parse XML sitemaps, prioritizing sitemaps declared in robots.txt."""
        parsed = urlparse(base_url)
        sitemap_candidates = list(self._robots_sitemaps) + [
            f"{parsed.scheme}://{parsed.netloc}/sitemap.xml",
            f"{parsed.scheme}://{parsed.netloc}/sitemap_index.xml",
            f"{parsed.scheme}://{parsed.netloc}/sitemap/sitemap.xml",
        ]
        # Deduplicate while preserving order
        sitemap_candidates = list(dict.fromkeys(sitemap_candidates))

        discovered_urls: Set[str] = set()

        visited_maps = set()
        async def parse_sitemap_xml(sitemap_url: str):
            if sitemap_url in visited_maps or len(visited_maps) >= 20:
                return
            visited_maps.add(sitemap_url)
            try:
                if self.config.public_only or self.config.enforce_public_network:
                    check_scope(base_url, sitemap_url)
                async with session.get(sitemap_url, timeout=self.config.timeout_seconds) as resp:
                    if resp.status == 200:
                        content = await resp.read()
                        try:
                            root = ET.fromstring(content)
                            for elem in root.iter():
                                if "}" in elem.tag:
                                    elem.tag = elem.tag.split("}", 1)[1]

                            for sub in root.findall(".//sitemap/loc"):
                                if sub.text:
                                    await parse_sitemap_xml(sub.text.strip())

                            for u in root.findall(".//url/loc"):
                                if u.text:
                                    norm = normalize_url(u.text.strip())
                                    discovered_urls.add(norm)
                        except Exception as parse_err:
                            logger.debug("Failed parsing XML from %s: %s", sitemap_url, parse_err)
            except Exception as e:
                logger.debug("Error fetching sitemap %s: %s", sitemap_url, e)

        for candidate in sitemap_candidates:
            await parse_sitemap_xml(candidate)
            if discovered_urls:
                break

        return list(discovered_urls)

    def _determine_link_location(self, a_tag: Any) -> str:
        for parent in a_tag.parents:
            tag_name = getattr(parent, "name", "")
            classes = " ".join(parent.get("class", []) if isinstance(parent.get("class"), list) else [parent.get("class", "")])
            parent_id = parent.get("id", "")
            combined = f"{tag_name} {classes} {parent_id}".lower()

            if "nav" in combined or "menu" in combined:
                return "nav"
            if "header" in combined:
                return "header"
            if "footer" in combined:
                return "footer"
            if "sidebar" in combined or "aside" in combined:
                return "sidebar"

        return "body"

    def _extract_page_data(
        self,
        url: str,
        final_url: str,
        status_code: int,
        headers: Dict[str, str],
        html: str,
        response_time_ms: float,
        redirect_chain: List[RedirectHop],
        depth: int,
        rendered_dom: Optional[str] = None,
        render_status: str = "static_http",
        raw_source_html: Optional[str] = None,
    ) -> Tuple[PageData, List[str]]:
        """Extract rich SEO data and raw DOM evidence."""
        try:
            soup = BeautifulSoup(html, "lxml")
        except Exception:
            soup = BeautifulSoup(html, "html.parser")

        # Title
        title_tags = soup.find_all("title")
        title = title_tags[0].get_text(strip=True) if title_tags else ""
        title_count = len(title_tags)

        # Meta descriptions
        meta_desc = ""
        meta_desc_tags = soup.find_all("meta", attrs={"name": re.compile(r"^description$", re.I)})
        meta_description_count = len(meta_desc_tags)
        all_meta_descriptions = [(t.get("content") or "").strip() for t in meta_desc_tags]
        if meta_desc_tags:
            meta_desc = (meta_desc_tags[0].get("content") or "").strip()

        # Meta robots and structured directives
        meta_robots = ", ".join(t.get("content", "").strip()
                                for t in soup.find_all("meta", attrs={"name": re.compile(r"^robots$", re.I)}))
        if "none" in re.split(r"[,\s]+", meta_robots.lower()):
            meta_robots += ", noindex, nofollow"

        x_robots = headers.get("x-robots-tag", "").strip()
        combined_robots = f"{meta_robots}, {x_robots}".lower()

        robots_directives: Dict[str, Any] = {
            "noindex": "noindex" in combined_robots,
            "nofollow": "nofollow" in combined_robots,
            "noarchive": "noarchive" in combined_robots,
            "nosnippet": "nosnippet" in combined_robots,
            "max_snippet": None,
            "max_image_preview": None,
            "max_video_preview": None,
        }

        ms_match = re.search(r"max-snippet:\s*(-?\d+)", combined_robots)
        if ms_match:
            try:
                robots_directives["max_snippet"] = int(ms_match.group(1))
            except ValueError:
                pass

        mip_match = re.search(r"max-image-preview:\s*([a-z]+)", combined_robots)
        if mip_match:
            robots_directives["max_image_preview"] = mip_match.group(1)

        mvp_match = re.search(r"max-video-preview:\s*(-?\d+)", combined_robots)
        if mvp_match:
            try:
                robots_directives["max_video_preview"] = int(mvp_match.group(1))
            except ValueError:
                pass

        is_snippet_blocked = False
        snippet_blocking_reason = None
        if robots_directives["nosnippet"]:
            is_snippet_blocked = True
            snippet_blocking_reason = "nosnippet directive present in meta robots or X-Robots-Tag"
        elif robots_directives["max_snippet"] == 0:
            is_snippet_blocked = True
            snippet_blocking_reason = "max-snippet:0 directive completely blocks preview snippets"
        elif robots_directives["max_snippet"] == -1:
            snippet_blocking_reason = "Unrestricted snippet length allowed (max-snippet:-1)"
        elif robots_directives["max_snippet"] is not None and robots_directives["max_snippet"] > 0:
            snippet_blocking_reason = f"Snippet constrained to maximum {robots_directives['max_snippet']} characters"

        # Comprehensive Canonical Directive Extraction & Taxonomy (P0 Fix)
        canonical_tags = soup.find_all("link", attrs={"rel": re.compile(r"^canonical$", re.I)})
        canonical_url = None
        canonical_raw_snippet = None
        canonical_state = CanonicalState.MISSING
        is_self_canonical = False

        if len(canonical_tags) > 1:
            canonical_state = CanonicalState.MULTIPLE
            canonical_url = normalize_url(urljoin(final_url, (canonical_tags[0].get("href") or "").strip()))
            canonical_raw_snippet = "; ".join(str(t)[:100] for t in canonical_tags[:2])
            is_self_canonical = False
        elif len(canonical_tags) == 1:
            raw_href = (canonical_tags[0].get("href") or "").strip()
            canonical_raw_snippet = str(canonical_tags[0])[:200]
            if not raw_href:
                canonical_state = CanonicalState.INVALID
            elif not raw_href.startswith(("http://", "https://", "/")):
                canonical_state = CanonicalState.INVALID
                canonical_url = raw_href
            elif not raw_href.startswith(("http://", "https://")):
                canonical_url = normalize_url(urljoin(final_url, raw_href))
                if are_urls_equivalent(canonical_url, final_url):
                    canonical_state = CanonicalState.RELATIVE
                    is_self_canonical = True
                else:
                    canonical_state = CanonicalState.CROSS_URL
                    is_self_canonical = False
            else:
                canonical_url = normalize_url(raw_href)
                if are_urls_equivalent(canonical_url, final_url):
                    canonical_state = CanonicalState.SELF_REFERENCING
                    is_self_canonical = True
                else:
                    canonical_state = CanonicalState.CROSS_URL
                    is_self_canonical = False
        elif "link" in headers and 'rel="canonical"' in headers["link"]:
            match = re.search(r'<([^>]+)>;\s*rel="canonical"', headers["link"], re.I)
            if match:
                raw_href = match.group(1).strip()
                canonical_url = normalize_url(urljoin(final_url, raw_href))
                canonical_raw_snippet = headers["link"][:200]
                if are_urls_equivalent(canonical_url, final_url):
                    canonical_state = CanonicalState.SELF_REFERENCING
                    is_self_canonical = True
                else:
                    canonical_state = CanonicalState.CROSS_URL
                    is_self_canonical = False
        else:
            canonical_state = CanonicalState.MISSING
            canonical_url = None
            is_self_canonical = False

        # Robust Viewport Meta Extraction
        viewport_meta = None
        viewport_raw_snippet = None
        has_viewport = False

        # 1. BeautifulSoup case-insensitive attribute search
        viewport_tag = soup.find("meta", attrs={"name": re.compile(r"^viewport$", re.I)})
        if viewport_tag:
            viewport_meta = viewport_tag.get("content", "").strip()
            viewport_raw_snippet = str(viewport_tag)
            has_viewport = True
        else:
            # 2. Raw HTML regex fallback
            raw_match = re.search(r'<meta[^>]+name=["\']viewport["\'][^>]*>', html, re.I)
            if not raw_match:
                raw_match = re.search(r'<meta[^>]+content=["\'][^"\']*width=device-width[^"\']*["\'][^>]*>', html, re.I)
            if raw_match:
                viewport_raw_snippet = raw_match.group(0)
                content_m = re.search(r'content=["\']([^"\']+)["\']', viewport_raw_snippet, re.I)
                viewport_meta = content_m.group(1) if content_m else "width=device-width, initial-scale=1.0"
                has_viewport = True

        # Language
        html_tag = soup.find("html")
        lang = html_tag.get("lang") if html_tag else None
        if not lang and "content-language" in headers:
            lang = headers["content-language"]

        # Headings
        headings: List[HeadingData] = []
        for level in range(1, 7):
            for h in soup.find_all(f"h{level}"):
                text = h.get_text(strip=True)
                dom_snippet = str(h)[:150]
                headings.append(HeadingData(level=level, text=text, dom_snippet=dom_snippet))
        source_h1_tags = [h.text for h in headings if h.level == 1]
        rendered_h1_tags = []
        if rendered_dom:
            try:
                r_soup = BeautifulSoup(rendered_dom, "lxml")
                rendered_h1_tags = [h.get_text(strip=True) for h in r_soup.find_all("h1")]
            except Exception:
                rendered_h1_tags = source_h1_tags[:]
        else:
            rendered_h1_tags = source_h1_tags[:]

        # Structured Data (Extracted BEFORE any DOM modifications)
        structured_data: List[StructuredDataItem] = []
        for script in soup.find_all("script", attrs={"type": re.compile(r"application/ld\+json", re.I)}):
            raw_json = (script.string or script.get_text() or "").strip()
            # Clean HTML comments or CDATA wrapping
            if raw_json.startswith("<!--"):
                raw_json = raw_json[4:]
            if raw_json.endswith("-->"):
                raw_json = raw_json[:-3]
            if raw_json.startswith("<![CDATA["):
                raw_json = raw_json[9:]
            if raw_json.endswith("]]>"):
                raw_json = raw_json[:-3]
            raw_json = raw_json.strip()

            if not raw_json:
                continue

            try:
                import json
                parsed_data = json.loads(raw_json)

                def add_item(d: Dict[str, Any]):
                    stype = str(d.get("@type", "Thing"))
                    structured_data.append(StructuredDataItem(
                        format="json-ld",
                        type=stype,
                        data=d,
                        raw=raw_json[:300],
                        is_valid=True,
                    ))

                if isinstance(parsed_data, dict):
                    if "@graph" in parsed_data and isinstance(parsed_data["@graph"], list):
                        for g_item in parsed_data["@graph"]:
                            if isinstance(g_item, dict):
                                add_item(g_item)
                    else:
                        add_item(parsed_data)
                elif isinstance(parsed_data, list):
                    for item in parsed_data:
                        if isinstance(item, dict):
                            add_item(item)
            except Exception as jerr:
                structured_data.append(StructuredDataItem(
                    format="json-ld",
                    raw=raw_json[:300],
                    is_valid=False,
                    error_message=str(jerr),
                ))

        # Assets: JS Files (Extracted before DOM decomposition)
        js_files = [normalize_url(urljoin(final_url, s["src"])) for s in soup.find_all("script", src=True) if s.get("src")]

        # Assets: CSS Files
        css_files = [normalize_url(urljoin(final_url, link["href"])) for link in soup.find_all("link", rel=re.compile(r"^stylesheet$", re.I)) if link.get("href")]

        # OpenGraph
        og_dict: Dict[str, str] = {}
        for og in soup.find_all("meta"):
            prop = (og.get("property") or og.get("name") or "").lower()
            cont = og.get("content", "")
            if prop.startswith("og:") and cont:
                og_dict[prop] = cont

        open_graph = OpenGraphData(
            og_title=og_dict.get("og:title"),
            og_description=og_dict.get("og:description"),
            og_image=og_dict.get("og:image"),
            og_url=og_dict.get("og:url"),
            og_type=og_dict.get("og:type"),
            og_site_name=og_dict.get("og:site_name"),
            og_locale=og_dict.get("og:locale"),
            raw_tags=og_dict,
        )

        # Twitter Card
        tw_dict: Dict[str, str] = {}
        for tw in soup.find_all("meta", attrs={"name": re.compile(r"^twitter:", re.I)}):
            name = tw.get("name", "").lower()
            cont = tw.get("content", "")
            if name and cont:
                tw_dict[name] = cont

        twitter_card = TwitterCardData(
            card_type=tw_dict.get("twitter:card"),
            title=tw_dict.get("twitter:title"),
            description=tw_dict.get("twitter:description"),
            image=tw_dict.get("twitter:image"),
            site=tw_dict.get("twitter:site"),
            creator=tw_dict.get("twitter:creator"),
            raw_tags=tw_dict,
        )

        # Hreflang
        hreflang_tags: List[HreflangTag] = []
        for hl in soup.find_all("link", attrs={"rel": re.compile(r"^alternate$", re.I), "hreflang": True}):
            lang_code = hl.get("hreflang", "").strip()
            href_val = hl.get("href", "").strip()
            if lang_code and href_val:
                hreflang_tags.append(HreflangTag(
                    language=lang_code,
                    url=normalize_url(urljoin(final_url, href_val)),
                ))

        # Images (with decorative / spacer / Next.js intrinsic placeholder detection)
        images: List[ImageData] = []
        for img in soup.find_all("img"):
            src = img.get("src", "").strip()
            if not src:
                src = img.get("data-src", "").strip()
            if not src:
                continue

            full_src = urljoin(final_url, src)
            alt = img.get("alt")
            width_val = None
            height_val = None
            try:
                if img.get("width"):
                    width_val = int(re.sub(r"\D", "", str(img.get("width"))))
                if img.get("height"):
                    height_val = int(re.sub(r"\D", "", str(img.get("height"))))
            except Exception:
                pass

            loading = img.get("loading", "")
            srcset = img.get("srcset", "")
            role = (img.get("role") or "").lower()
            aria_hidden = (img.get("aria-hidden") or "").lower() == "true"

            is_decorative = False
            src_lower = src.lower()
            if (
                src.startswith("data:image/gif;base64,R0lGODlhAQAB")
                or "spacer.gif" in src_lower
                or "pixel.gif" in src_lower
                or "blank.gif" in src_lower
                or "clear.gif" in src_lower
                or (width_val == 1 and height_val == 1)
                or role in ("presentation", "none")
                or aria_hidden
            ):
                is_decorative = True

            dom_snippet = str(img)[:150]
            images.append(ImageData(
                src=full_src,
                alt=alt,
                width=width_val,
                height=height_val,
                loading=loading,
                srcset=srcset,
                is_decorative=is_decorative,
                dom_snippet=dom_snippet,
            ))

        # Links & Link Graph
        internal_links: List[LinkData] = []
        external_links: List[LinkData] = []
        discovered_urls: List[str] = []

        for a in soup.find_all("a", href=True):
            raw_href = a["href"].strip()
            if not raw_href or raw_href.startswith(("#", "javascript:", "mailto:", "tel:")):
                continue

            full_url = urljoin(final_url, raw_href)
            normalized = normalize_url(full_url)
            anchor = a.get_text(strip=True)
            rel_list = a.get("rel", [])
            if isinstance(rel_list, str):
                rel_list = rel_list.split()

            is_nofollow = "nofollow" in rel_list
            is_ugc = "ugc" in rel_list
            is_sponsored = "sponsored" in rel_list
            location = self._determine_link_location(a)

            link_obj = LinkData(
                href=normalized,
                raw_url=raw_href,
                anchor_text=anchor,
                is_internal=self._is_same_domain(normalized),
                is_nofollow=is_nofollow,
                is_ugc=is_ugc,
                is_sponsored=is_sponsored,
                rel_attributes=rel_list,
                location=location,
                dom_snippet=str(a)[:120],
            )

            if link_obj.is_internal:
                internal_links.append(link_obj)
                discovered_urls.append(normalized)
                self._link_graph.setdefault(final_url, []).append((normalized, anchor))
            else:
                external_links.append(link_obj)

        # Body Text & Metrics (Non-destructive extraction)
        body_tag = soup.find("body") or soup
        text_elements = [
            s.strip() for s in body_tag.find_all(string=True)
            if s.parent and s.parent.name not in ("script", "style", "noscript", "svg") and s.strip()
        ]
        text_content = " ".join(text_elements)
        words = re.findall(r"\b\w+\b", text_content)
        word_count = len(words)
        content_hash = hashlib.md5(text_content.encode("utf-8", errors="ignore")).hexdigest()

        # Raw vs Rendered metadata extraction
        raw_soup = None
        if raw_source_html:
            try:
                raw_soup = BeautifulSoup(raw_source_html, "lxml")
            except Exception:
                raw_soup = BeautifulSoup(raw_source_html, "html.parser")
        else:
            raw_soup = soup

        raw_title_tag = raw_soup.find("title")
        raw_title = raw_title_tag.get_text(strip=True) if raw_title_tag else ""
        raw_desc_tag = raw_soup.find("meta", attrs={"name": re.compile(r"^description$", re.I)})
        raw_meta_desc = (raw_desc_tag.get("content") or "").strip() if raw_desc_tag else ""
        raw_can_tag = raw_soup.find("link", attrs={"rel": re.compile(r"^canonical$", re.I)})
        raw_canonical = (raw_can_tag.get("href") or "").strip() if raw_can_tag else None
        raw_h1_tags = [h.get_text(strip=True) for h in raw_soup.find_all("h1")]
        raw_sd_count = len(raw_soup.find_all("script", attrs={"type": re.compile(r"application/ld\+json", re.I)}))

        rendered_title = ""
        rendered_meta_desc = ""
        rendered_canonical = None
        rendered_h1s: List[str] = []
        rendered_sd_count = 0
        if rendered_dom:
            try:
                rendered_soup = BeautifulSoup(rendered_dom, "lxml")
            except Exception:
                rendered_soup = BeautifulSoup(rendered_dom, "html.parser")
            r_title_tag = rendered_soup.find("title")
            rendered_title = r_title_tag.get_text(strip=True) if r_title_tag else ""
            r_desc_tag = rendered_soup.find("meta", attrs={"name": re.compile(r"^description$", re.I)})
            rendered_meta_desc = (r_desc_tag.get("content") or "").strip() if r_desc_tag else ""
            r_can_tag = rendered_soup.find("link", attrs={"rel": re.compile(r"^canonical$", re.I)})
            rendered_canonical = (r_can_tag.get("href") or "").strip() if r_can_tag else None
            rendered_h1s = [h.get_text(strip=True) for h in rendered_soup.find_all("h1")]
            rendered_sd_count = len(rendered_soup.find_all("script", attrs={"type": re.compile(r"application/ld\+json", re.I)}))

        # Check robots.txt access per URL
        robots_txt_status = "ALLOWED"
        if self.config.respect_robots_txt and self._robots_parser:
            try:
                if not self._robots_parser.can_fetch(self._get_user_agent(), url):
                    robots_txt_status = "DISALLOWED"
            except Exception:
                robots_txt_status = "UNCHECKED"
        elif not self.config.respect_robots_txt:
            robots_txt_status = "UNCHECKED"

        # Comprehensive Indexability Determination & Evidence (Requirement 1)
        x_robots = headers.get("x-robots-tag", "").strip()
        noindex_in_meta = "noindex" in meta_robots.lower()
        noindex_in_header = "noindex" in x_robots.lower()
        noindex_detected = noindex_in_meta or noindex_in_header
        noindex_source = "both" if (noindex_in_meta and noindex_in_header) else ("meta_robots" if noindex_in_meta else ("x_robots_tag" if noindex_in_header else None))

        reasons = []
        is_indexable = True

        if status_code >= 500:
            is_indexable = False
            idx_status = IndexabilityStatus.SERVER_ERROR
            proven_summary = f"Crawler proves: HTTP {status_code} Server Error. Search engines cannot index unserved content."
            reasons.append(f"Blocked by HTTP {status_code} Error")
        elif status_code >= 400:
            is_indexable = False
            idx_status = IndexabilityStatus.CLIENT_ERROR
            proven_summary = f"Crawler proves: HTTP {status_code} Client Error. Search engines omit broken URLs from results."
            reasons.append(f"Blocked by HTTP {status_code} Error")
        elif status_code in (301, 302, 303, 307, 308) or redirect_chain:
            is_indexable = False
            idx_status = IndexabilityStatus.REDIRECT
            proven_summary = f"Crawler proves: HTTP {status_code} Redirect to {final_url}. Indexing signals consolidate to target."
            reasons.append(f"Redirects to {final_url}")
        elif robots_txt_status == "DISALLOWED":
            is_indexable = False
            idx_status = IndexabilityStatus.BLOCKED_BY_ROBOTS
            if noindex_detected:
                proven_summary = (
                    "Crawler proves: Disallowed in robots.txt AND specifies noindex. "
                    "Warning: Googlebot cannot crawl this URL to see the noindex tag; "
                    "the URL may still appear in Google search results based on backlinks without snippet text."
                )
                reasons.append("Disallowed by robots.txt (blocks Googlebot from seeing noindex tag; URL may still index via backlinks)")
            else:
                proven_summary = (
                    "Crawler proves: Disallowed by robots.txt. Search engines are blocked from crawling content, "
                    "but the URL may still be indexed if linked from external pages."
                )
                reasons.append("Blocked by robots.txt (may still be indexed via external link signals)")
        elif noindex_detected:
            is_indexable = False
            idx_status = IndexabilityStatus.BLOCKED_BY_NOINDEX
            proven_summary = f"Crawler proves: Explicitly blocked by 'noindex' directive via {noindex_source}. Search engines honor this directive."
            reasons.append(f"Blocked by noindex in {noindex_source}")
        elif canonical_state == CanonicalState.CROSS_URL and canonical_url:
            is_indexable = False
            idx_status = IndexabilityStatus.CANONICALIZED_AWAY
            proven_summary = f"Crawler proves: Declares cross-URL canonical pointing to '{canonical_url}' (strong indexing signal)."
            reasons.append(f"Canonical points to: '{canonical_url}'")
        else:
            idx_status = IndexabilityStatus.INDEXABLE_CANDIDATE
            proven_summary = "Crawler proves: HTTP 200 OK, robots.txt allowed, no noindex directives, and valid canonical. Candidate for search indexation (actual live index status requires Google Search Console verification)."

        if canonical_state == CanonicalState.MULTIPLE:
            reasons.append("Conflicting multiple canonical tags")
        elif canonical_state == CanonicalState.INVALID:
            reasons.append("Invalid or malformed canonical URL")

        if is_indexable and not reasons:
            if canonical_state == CanonicalState.SELF_REFERENCING:
                indexability_reason = "Indexable candidate (200 OK, robots.txt allowed, explicit self-referencing canonical)"
            elif canonical_state == CanonicalState.RELATIVE:
                indexability_reason = "Indexable candidate (200 OK, robots.txt allowed, relative self-canonical)"
            else:
                indexability_reason = "Indexable candidate (200 OK, robots.txt allowed, no canonical declared - Google defaults to URL)"
        else:
            indexability_reason = "; ".join(reasons) if reasons else "Non-indexable"

        idx_evidence = IndexabilityEvidence(
            status=idx_status,
            http_status_code=status_code,
            robots_txt_access=robots_txt_status,
            noindex_detected=noindex_detected,
            noindex_source=noindex_source,
            canonical_target=canonical_url,
            canonical_state=canonical_state,
            redirect_target=final_url if redirect_chain else None,
            proven_summary=proven_summary,
        )

        norm_final = normalize_url(final_url)

        # Classify Page Intent & Workflow (Godlike 3.0)
        classification = PageClassifier.classify(
            url=norm_final,
            status_code=status_code,
            html=html,
            headers=headers,
        )

        page_data = PageData(
            url=normalize_url(url),
            final_url=norm_final,
            status_code=status_code,
            content_type=headers.get("content-type", ""),
            content_length=int(headers.get("content-length", len(html))),
            response_time_ms=response_time_ms,
            response_time=response_time_ms / 1000.0,
            http_headers=headers,
            headers=headers,
            redirect_chain=redirect_chain,
            crawl_depth=depth,
            has_html=True,
            html_raw=html,
            raw_title=raw_title,
            rendered_title=rendered_title,
            raw_meta_description=raw_meta_desc,
            rendered_meta_description=rendered_meta_desc,
            raw_canonical=raw_canonical,
            rendered_canonical=rendered_canonical,
            raw_h1_tags=raw_h1_tags,
            raw_structured_data_count=raw_sd_count,
            rendered_structured_data_count=rendered_sd_count,
            robots_txt_status=robots_txt_status,
            indexability_evidence=idx_evidence,
            page_type=classification["page_type"],
            is_auth_gate=classification["is_auth_gate"],
            page_type_reason=classification["reason"],
            title=title,
            title_count=title_count,
            meta_description=meta_desc,
            meta_description_count=meta_description_count,
            all_meta_descriptions=all_meta_descriptions,
            meta_robots=meta_robots,
            robots_directives=robots_directives,
            is_snippet_blocked=is_snippet_blocked,
            snippet_blocking_reason=snippet_blocking_reason,
            canonical_url=canonical_url,
            canonical_raw_snippet=canonical_raw_snippet,
            canonical_state=canonical_state,
            viewport_meta=viewport_meta,
            viewport_raw_snippet=viewport_raw_snippet,
            has_viewport=has_viewport,
            language=lang,
            headings=headings,
            source_h1_tags=source_h1_tags,
            rendered_h1_tags=rendered_h1_tags,
            word_count=word_count,
            text_content=text_content,
            content_hash=content_hash,
            internal_links=internal_links,
            external_links=external_links,
            internal_outlinks_count=len(internal_links),
            external_outlinks_count=len(external_links),
            images=images,
            css_files=css_files,
            js_files=js_files,
            structured_data=structured_data,
            open_graph=open_graph,
            og_tags=og_dict,
            twitter_card=twitter_card,
            twitter_tags=tw_dict,
            hreflang_tags=hreflang_tags,
            is_indexable=is_indexable,
            indexability_reason=indexability_reason,
            x_robots_tag=x_robots,
            is_self_canonical=is_self_canonical,
            rendered_dom=rendered_dom,
            raw_source_html=raw_source_html,
            render_status=render_status,
            found_in_sitemap=(norm_final in self._sitemap_urls),
        )

        return page_data, discovered_urls

    async def _init_playwright(self) -> None:
        """Initialize reusable Playwright browser and context for JS rendering."""
        try:
            from playwright.async_api import async_playwright
            self._pw_playwright = await async_playwright().start()
            self._pw_browser = await self._pw_playwright.chromium.launch(headless=True)
            self._pw_context = await self._pw_browser.new_context(
                user_agent=self._get_user_agent(),
                ignore_https_errors=not self.config.verify_ssl,
            )
            if self._auth_cookies:
                pw_cookies = [{"name": k, "value": v, "url": self._root_url} for k, v in self._auth_cookies.items()]
                try:
                    await self._pw_context.add_cookies(pw_cookies)
                except Exception:
                    pass
        except Exception as e:
            logger.warning("Could not initialize Playwright: %s", e)
            self._pw_playwright = None
            self._pw_browser = None
            self._pw_context = None

    async def _close_playwright(self) -> None:
        """Cleanly tear down Playwright instances."""
        try:
            if self._pw_context:
                await self._pw_context.close()
            if self._pw_browser:
                await self._pw_browser.close()
            if self._pw_playwright:
                await self._pw_playwright.stop()
        except Exception as e:
            logger.debug("Error closing Playwright: %s", e)
        finally:
            self._pw_context = None
            self._pw_browser = None
            self._pw_playwright = None

    async def _render_page_playwright(self, url: str) -> Optional[Tuple[str, str]]:
        """Render page using the shared Playwright context for dynamic/client-rendered content."""
        if not self._pw_context:
            return None
        page = None
        try:
            page = await self._pw_context.new_page()
            await page.goto(url, wait_until="domcontentloaded", timeout=20000)
            await asyncio.sleep(0.8)
            rendered_html = await page.content()
            final_url = page.url
            return rendered_html, final_url
        except Exception as e:
            logger.debug("Playwright rendering skipped/failed for %s: %s", url, e)
            return None
        finally:
            if page:
                try:
                    await page.close()
                except Exception:
                    pass

    async def _crawl_url_http(
        self,
        session: aiohttp.ClientSession,
        url: str,
        depth: int,
    ) -> Optional[Tuple[PageData, List[str]]]:
        headers = {
            "User-Agent": self._get_user_agent(),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        same_origin = urlparse(url)[:2] == urlparse(self._root_url)[:2]
        if self._auth_headers and same_origin:
            headers.update(self._auth_headers)

        max_retries = 2
        for attempt in range(max_retries + 1):
            redirect_chain: List[RedirectHop] = []
            t0 = time.perf_counter()

            try:
                async with session.get(
                    url,
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=self.config.timeout_seconds),
                    proxy=self.config.proxy,
                    ssl=self.config.verify_ssl,
                    cookies=(self._auth_cookies or None) if same_origin else None,
                    allow_redirects=not bool(self._auth_headers or self._auth_cookies),
                ) as resp:
                    if resp.status in (429, 503) and attempt < max_retries:
                        retry_after_hdr = resp.headers.get("retry-after")
                        backoff = 1.0 * (2 ** attempt)
                        if retry_after_hdr and retry_after_hdr.isdigit():
                            backoff = min(float(retry_after_hdr), 10.0)
                        logger.warning("HTTP %d for %s. Retrying in %.1fs (attempt %d/%d)", resp.status, url, backoff, attempt + 1, max_retries)
                        await asyncio.sleep(backoff)
                        continue

                    elapsed_ms = (time.perf_counter() - t0) * 1000.0

                    for hist in resp.history:
                        redirect_chain.append(RedirectHop(url=normalize_url(str(hist.url)), status_code=hist.status))

                    final_url = normalize_url(str(resp.url))
                    resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                    content_type = resp_headers.get("content-type", "")

                    if "text/html" not in content_type and "application/xhtml" not in content_type:
                        classification = PageClassifier.classify(url=final_url, status_code=resp.status, headers=resp_headers)
                        x_robots = resp_headers.get("x-robots-tag", "").strip()
                        is_indexable = resp.status < 400 and "noindex" not in x_robots.lower()
                        indexability_reason = f"Non-HTML Content ({content_type})" if is_indexable else f"Blocked by HTTP {resp.status} status"
                        page = PageData(
                            url=normalize_url(url),
                            final_url=final_url,
                            status_code=resp.status,
                            content_type=content_type,
                            content_length=int(resp_headers.get("content-length", 0)),
                            response_time_ms=elapsed_ms,
                            http_headers=resp_headers,
                            headers=resp_headers,
                            redirect_chain=redirect_chain,
                            crawl_depth=depth,
                            has_html=False,
                            page_type=classification["page_type"],
                            is_auth_gate=classification["is_auth_gate"],
                            page_type_reason=classification["reason"],
                            is_indexable=is_indexable,
                            indexability_reason=indexability_reason,
                            x_robots_tag=x_robots,
                        )
                        return page, []

                    html = await resp.text(errors="replace")
                    raw_source_html = html

                    render_status = "static_http"
                    rendered_dom = None
                    if self.config.render_js and resp.status == 200:
                        pw_result = await self._render_page_playwright(url)
                        if pw_result:
                            rendered_dom, pw_final = pw_result
                            html = rendered_dom
                            if pw_final:
                                final_url = pw_final
                            render_status = "rendered_playwright"

                    return self._extract_page_data(
                        url=url,
                        final_url=final_url,
                        status_code=resp.status,
                        headers=resp_headers,
                        html=html,
                        response_time_ms=elapsed_ms,
                        redirect_chain=redirect_chain,
                        depth=depth,
                        rendered_dom=rendered_dom,
                        render_status=render_status,
                        raw_source_html=raw_source_html,
                    )

            except asyncio.TimeoutError:
                if attempt < max_retries:
                    await asyncio.sleep(1.0)
                    continue
                return PageData(url=normalize_url(url), status_code=0, error="Request timed out", crawl_depth=depth, has_html=False, page_type=PageType.ERROR, is_indexable=False, indexability_reason="Request timed out"), []
            except Exception as e:
                if attempt < max_retries and "Cannot connect" in str(e):
                    await asyncio.sleep(1.0)
                    continue
                return PageData(url=normalize_url(url), status_code=0, error=str(e), crawl_depth=depth, has_html=False, page_type=PageType.ERROR, is_indexable=False, indexability_reason=f"Connection Error: {e}"), []
        return None

    async def crawl(self, start_url: str) -> CrawlResult:
        """Run the comprehensive crawl against the given root URL."""
        self._start_time = time.perf_counter()
        self._root_url = normalize_url(start_url)
        parsed = urlparse(self._root_url)
        self._target_domain = parsed.netloc

        result = CrawlResult(
            start_url=self._root_url,
            domain=self._target_domain,
            environment=self.config.environment,
            sitemaps_attempted=self.config.parse_sitemap,
            robots_attempted=self.config.respect_robots_txt,
            started_at=datetime.now(timezone.utc).isoformat(),
        )

        # Automated Login via Playwright if credentials provided
        if self.auth_config:
            auth_manager = AuthManager(self.auth_config)
            self._auth_cookies = await auth_manager.perform_login()
            if self.auth_config.headers:
                self._auth_headers = self.auth_config.headers

        connector_type = PublicConnector if self.config.enforce_public_network else aiohttp.TCPConnector
        traces = []
        if self.config.public_only or self.config.enforce_public_network:
            async def guard_redirect(session, trace_ctx, params):
                target = params.response.headers.get("Location") or params.response.headers.get("URI")
                if target:
                    check_scope(self._root_url, urljoin(str(params.url), target))
            trace = aiohttp.TraceConfig()
            trace.on_request_redirect.append(guard_redirect)
            traces.append(trace)

        # P0: Cross-platform TLS verification enabled by default
        if self.config.verify_ssl:
            try:
                import certifi
                ssl_ctx = ssl.create_default_context(cafile=certifi.where())
            except Exception:
                ssl_ctx = ssl.create_default_context()
            connector = connector_type(ssl=ssl_ctx, limit=self.config.concurrency)
        else:
            connector = connector_type(ssl=False, limit=self.config.concurrency)
        if self.config.render_js:
            await self._init_playwright()

        try:
            async with aiohttp.ClientSession(connector=connector, trace_configs=traces) as session:
                if self.config.respect_robots_txt:
                    await self._fetch_robots_txt(session, self._root_url)
                    result.robots_available = self._robots_parser is not None

                if self.config.parse_sitemap:
                    sitemap_list = await self._discover_sitemaps(session, self._root_url)
                    self._sitemap_urls = set(sitemap_list)
                    result.sitemap_urls = sitemap_list

                if self.config.public_only and not self._is_crawlable_url(self._root_url):
                    return result
                await self._queue.put((self._root_url, 0))
                self._visited_urls.add(self._root_url)

                semaphore = asyncio.Semaphore(self.config.concurrency)

                async def worker():
                    while True:
                        try:
                            url, depth = await self._queue.get()
                        except asyncio.CancelledError:
                            break

                        # Atomic reservation of crawl page slot
                        async with self._crawl_lock:
                            if len(self._crawled_pages) + self._reserved_pages >= self.config.max_pages:
                                self._queue.task_done()
                                continue
                            self._reserved_pages += 1

                        try:
                            async with semaphore:
                                if self.config.rate_limit_delay > 0:
                                    async with self._host_lock:
                                        now = time.perf_counter()
                                        time_since_last = now - self._last_host_request_time
                                        if time_since_last < self.config.rate_limit_delay:
                                            await asyncio.sleep(self.config.rate_limit_delay - time_since_last)
                                        self._last_host_request_time = time.perf_counter()

                                crawl_res = await self._crawl_url_http(session, url, depth)

                                if crawl_res:
                                    page_data, newly_discovered = crawl_res
                                    async with self._crawl_lock:
                                        self._crawled_pages.append(page_data)

                                    if self.progress_callback:
                                        self.progress_callback({
                                            "status": "crawling",
                                            "url": url,
                                            "status_code": page_data.status_code,
                                            "total_crawled": len(self._crawled_pages),
                                            "queue_size": self._queue.qsize(),
                                        })

                                    if depth < self.config.max_depth:
                                        for next_url in newly_discovered:
                                            norm_next = normalize_url(next_url)
                                            async with self._crawl_lock:
                                                can_add = (
                                                    norm_next not in self._visited_urls
                                                    and len(self._visited_urls) < self.config.max_pages * 2
                                                    and self._is_same_domain(norm_next)
                                                    and self._is_crawlable_url(norm_next)
                                                )
                                                if can_add:
                                                    self._visited_urls.add(norm_next)
                                                    await self._queue.put((norm_next, depth + 1))
                        finally:
                            async with self._crawl_lock:
                                self._reserved_pages -= 1
                            self._queue.task_done()

                tasks = [asyncio.create_task(worker()) for _ in range(self.config.concurrency)]

                async def monitor_max_pages():
                    while True:
                        async with self._crawl_lock:
                            if len(self._crawled_pages) >= self.config.max_pages:
                                return
                        await asyncio.sleep(0.1)

                join_task = asyncio.create_task(self._queue.join())
                max_task = asyncio.create_task(monitor_max_pages())

                done, pending = await asyncio.wait(
                    [join_task, max_task],
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for p in pending:
                    p.cancel()

                # Drain remaining items in queue if max_pages reached
                while not self._queue.empty():
                    try:
                        self._queue.get_nowait()
                        self._queue.task_done()
                    except (asyncio.QueueEmpty, ValueError):
                        break

                for t in tasks:
                    t.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            if self.config.render_js:
                await self._close_playwright()

        # Context-Aware Orphan Analysis (Godlike 3.0):
        # Only evaluate verified PUBLIC_CONTENT pages that are indexable HTML 200 OK
        # Application workflows (auth, account, create-listing, cart) and redirects are strictly excluded
        all_inbound_targets = {target for targets in self._link_graph.values() for target, _ in targets}

        orphaned = []

        for sm_url in self._sitemap_urls:
            norm_sm = normalize_url(sm_url)
            sm_class = PageClassifier.classify(norm_sm)
            if (
                sm_class["page_type"] == PageType.PUBLIC_CONTENT
                and not sm_class["is_auth_gate"]
                and not are_urls_equivalent(norm_sm, self._root_url)
                and norm_sm not in all_inbound_targets
            ):
                orphaned.append(sm_url)

        for page in self._crawled_pages:
            if (
                page.status_code == 200
                and page.is_indexable
                and page.has_html
                and page.page_type == PageType.PUBLIC_CONTENT
                and not page.is_auth_gate
            ):
                norm = normalize_url(page.final_url or page.url)
                if (
                    not are_urls_equivalent(norm, self._root_url)
                    and norm not in all_inbound_targets
                ):
                    page.is_orphaned = True
                    if norm not in orphaned and page.url not in orphaned:
                        orphaned.append(page.url)

        duration = time.perf_counter() - self._start_time
        result.pages = self._crawled_pages
        result.tls_verified = self.config.verify_ssl and any(
            p.status_code > 0 and (p.final_url or p.url).startswith("https://") for p in result.pages)
        result.total_pages = len(self._crawled_pages)
        result.crawl_duration_seconds = round(duration, 2)
        result.link_graph = self._link_graph
        result.orphaned_pages = orphaned
        result.finished_at = datetime.now(timezone.utc).isoformat()
        result.total_internal_links = sum(len(p.internal_links) for p in self._crawled_pages)
        result.total_external_links = sum(len(p.external_links) for p in self._crawled_pages)
        result.total_images = sum(len(p.images) for p in self._crawled_pages)
        # URLs left outside the queue by the page or depth cap still affect coverage.
        discovered = set(self._visited_urls)
        for page in result.pages:
            for link in page.internal_links:
                candidate = normalize_url(link.href)
                if candidate and self._is_same_domain(candidate) and self._is_crawlable_url(candidate):
                    discovered.add(candidate)
        result.pages_discovered_count = len(discovered)
        result.crawl_coverage_pct = round(
            (len(self._crawled_pages) / max(1, len(discovered))) * 100.0, 1
        )
        result.robots_sitemaps = list(self._robots_sitemaps)

        logger.info("Crawl 2.0 finished: %d pages, %d orphaned", result.total_pages, len(orphaned))
        return result
