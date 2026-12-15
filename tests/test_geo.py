"""Local tests for eligibility, observed AI answer evaluation, and dashboard accuracy."""
import asyncio
from datetime import date
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
from urllib.robotparser import RobotFileParser

import aiohttp
from click.testing import CliRunner

from godlike_seo.cli import cli
from godlike_seo.crawler import SEOCrawler, PublicConnector, check_scope
from godlike_seo.dashboard import performance, periods, render
from godlike_seo.geo import ENGINES, audit_pages, parse_log, visibility
from godlike_seo.models import PageData
from godlike_seo.serp.competitor_analyzer import fetch_public

ROOT = "https://shop.test/"
HTML = """<title>Camping tents</title><main><h1>Camping tents</h1>
<p>For camping tents compare peak height, usable floor area and ventilation before you pick a size.</p>
<h2>How to choose</h2><span class="byline">Editor</span><time datetime="2025-02-03">Feb</time>
<p><a href="https://method.test/data">External evidence</a></p></main>"""


def answer(identifier="1", **extra):
    row = dict(id=identifier, engine="chatgpt", location="Mumbai", language="en", account_state="signed_out",
               search_mode="web", model="unknown", date="2026-11-02", status="answered", mentioned=False,
               recommended=False, citations=[])
    return {**row, **extra}


class GEOTests(unittest.TestCase):
    def test_search_and_training_are_independent(self):
        parser = RobotFileParser()
        parser.parse("User-agent: GPTBot\nDisallow: /\n\nUser-agent: OAI-SearchBot\nAllow: /".splitlines())
        result = audit_pages([PageData(ROOT, status_code=200, html_raw=HTML)], ROOT, parser)
        page = result["pages"][0]
        self.assertEqual(page["robots"]["GPTBot"], "disallowed")
        self.assertEqual(page["robots"]["OAI-SearchBot"], "allowed")
        self.assertEqual(page["missing"], [])
        self.assertTrue(result["coverage"]["INCONCLUSIVE"])
        self.assertNotIn("External evidence", json.dumps(result))
        self.assertTrue(all(c["rule_version"] and c["evidence"] for c in page["checks"]))

    def test_private_and_noncanonical_excluded(self):
        result = audit_pages([PageData(ROOT+"cart", status_code=200, html_raw=HTML),
                              PageData(ROOT, status_code=200, html_raw=HTML, canonical_url=ROOT+"elsewhere")], ROOT)
        self.assertIsNone(result["mean_score"])
        self.assertEqual(result["scored"], 0)
        self.assertEqual(len(result["pages"]), 1)

    def test_no_metadata_only_pass(self):
        result = audit_pages([PageData(ROOT, status_code=200)], ROOT)
        self.assertIsNone(result["mean_score"])
        self.assertEqual(result["coverage"].get("PASS", 0), 0)

    def test_hidden_and_navigation_are_not_sources(self):
        html = '<title>Tools</title><main><h1>Tools</h1><nav><p><a href="https://other.test">X</a></p></nav>' \
               '<div hidden><h2>Helpful explanation</h2></div></main>'
        row = audit_pages([PageData(ROOT, status_code=200, html_raw=html)], ROOT)["pages"][0]
        self.assertIn("sources", row["missing"])
        self.assertIn("structure", row["missing"])

    def test_snapshot_html_source_rendered_and_keyword_reuse(self):
        with tempfile.NamedTemporaryFile(delete=False, suffix=".json") as f:
            f.write(json.dumps([dict(url=ROOT, html="<title>App</title>", rendered_html=HTML)]).encode())
        try:
            with patch("godlike_seo.research.SEOCrawler.crawl") as crawl:
                result = CliRunner().invoke(cli, ["research", ROOT, "--snapshot", f.name, "--geo"])
            self.assertEqual(result.exit_code, 0, result.exception)
            crawl.assert_not_called()
            data = json.loads(result.stdout)
            self.assertIn("camping tents", [k["query"] for k in data["keywords"]])
            checks = data["geo"]["pages"][0]["checks"]
            self.assertEqual(next(c["status"] for c in checks if c["rule_id"] == "GEO-RENDER"), "FAIL")
        finally:
            Path(f.name).unlink()

    def test_mentions_are_not_citations_and_unknown_is_not_zero(self):
        rows = [answer(mentioned=True), answer("2", status="unavailable"), answer("3",
                citations=[ROOT+".x", "https://www.shop.test/.x", "https://shop.test.other.test/"])]
        report = visibility(parse_log(rows, ROOT))["all"]
        self.assertEqual(report["answered"], 2)
        self.assertEqual(report["unavailable"], 1)
        self.assertEqual(report["cited"], 1)
        self.assertEqual(report["mentioned"], 1)
        self.assertEqual(report["citation_share_pct"], 50)
        self.assertIsNone(report["citation_accuracy_pct"])
        self.assertIsNone(report["factual_accuracy_pct"])

    def test_reviewed_metrics_and_prominence(self):
        row = answer(citations=["https://other.test/", dict(url=ROOT, supported=True),
                                dict(url=ROOT+"tents", supported=False)], competitors=["Other"],
                     facts_correct=False, brand_consistent=True, recommended=True)
        result = visibility(parse_log([row], ROOT))["all"]
        self.assertEqual(result["first_citation_pct"], 0)
        self.assertEqual(result["citation_accuracy_pct"], 50)
        self.assertEqual(result["competitor_visible_pct"], 100)
        self.assertEqual(result["consistency_pct"], 100)
        self.assertEqual(result["factual_accuracy_pct"], 0)

    def test_controls_and_repeats(self):
        previous = parse_log([answer(), answer(repeat=2), answer("2", model="a")], ROOT)
        current = parse_log([answer(citations=[ROOT]), answer(repeat=2, status="unavailable"), answer("2", model="b")], ROOT)
        paired = visibility(current, previous)["all"]["paired"]
        self.assertEqual(paired["n"], 1)
        self.assertEqual(paired["change"]["cited_pp"], 100)

    def test_six_platforms_unavailable(self):
        data = parse_log([answer(engine=name, status="unavailable") for name in ENGINES], ROOT)
        self.assertEqual(len(data), 6)
        self.assertIsNone(visibility(data)["all"]["mentioned_pct"])

    def test_duplicate_or_incomplete_rows(self):
        for rows in ([answer(), answer()], [answer(mentioned="true")], [answer(citations=["local"])],
                     [answer(engine="other")], [answer(target="https://unrelated.test/")]):
            with self.assertRaises(ValueError):
                parse_log(rows, ROOT)

    def test_gsc_scopes_no_query_or_demo(self):
        response = Mock(status_code=200)
        response.json.return_value = {}
        day = date(2026, 6, 1)
        with patch.dict("os.environ", GSC_ACCESS_TOKEN="local-placeholder"), patch("requests.post", return_value=response) as call:
            self.assertEqual(performance(ROOT, day, day, "generativeAi"), [])
            self.assertEqual(call.call_args.kwargs["json"]["scope"], "generativeAi")
            self.assertFalse(call.call_args.kwargs["allow_redirects"])
            for start, dims in [(date(2026, 4, 1), ["date"]), (day, ["query"])]:
                with self.assertRaises(ValueError):
                    performance(ROOT, start, day, "generativeAi", dims)
            self.assertEqual(call.call_count, 1)

    def test_dashboard_weighted_ctr_and_null(self):
        result = periods([dict(keys=["2026-06-01"], clicks=1, impressions=10),
                          dict(keys=["2026-06-02"], clicks=1, impressions=90)], date(2026, 6, 1), 2)
        self.assertEqual(result[0][-1], 2)
        self.assertIsNone(result[1][-1])
        self.assertNotIn("<script>", render("<script>", ai=result))

    def test_redirect_scope_and_tls(self):
        for endpoint in ("http://shop.test/", "https://127.0.0.1/", "https://else.test/", "https://name@shop.test/"):
            with self.assertRaises(ValueError):
                check_scope(ROOT, endpoint)
        check_scope(ROOT, ROOT+"tents")
        self.assertTrue(SEOCrawler().config.verify_ssl)

    def test_connector_blocks_resolved_private_addresses(self):
        async def run():
            connector = PublicConnector()
            try:
                for ip in ("127.0.0.1", "169.254.169.254", "::1", "10.1.1.1"):
                    with self.assertRaises(ValueError):
                        await connector._resolve_host(ip, 443)
            finally:
                await connector.close()
        asyncio.run(run())

    def test_no_competitor_redirect_or_insecure_tls(self):
        with patch("socket.getaddrinfo", return_value=[(None, None, None, None, ("127.0.0.1", 80))]):
            with self.assertRaises(ValueError):
                fetch_public(ROOT, {}, "test.pem")
        with patch("socket.getaddrinfo", return_value=[(None, None, None, None, ("1.1.1.1", 443))]), \
                patch("urllib3.HTTPSConnectionPool") as pool:
            pool.return_value.urlopen.return_value.read.return_value = b""
            fetch_public(ROOT, {}, "test.pem")
            self.assertEqual(pool.call_args.kwargs["cert_reqs"], "CERT_REQUIRED")
            self.assertFalse(pool.return_value.urlopen.call_args.kwargs["redirect"])

    def test_retry_and_redirect_evidence(self):
        async def run():
            crawler = SEOCrawler()
            crawler._root_url = ROOT
            session = Mock()
            busy = SimpleNamespace(status=503, headers={})
            good = SimpleNamespace(url=ROOT+"done", status=200, headers={"content-type": "text/html"},
                                   history=[SimpleNamespace(status=301, url=ROOT)], text=AsyncMock(return_value=HTML))
            session.get.return_value.__aexit__ = AsyncMock(return_value=False)
            session.get.return_value.__aenter__ = AsyncMock(side_effect=[busy, good])
            with patch("asyncio.sleep", new=AsyncMock()) as wait:
                result = await crawler._crawl_url_http(session, ROOT, 0)
            self.assertEqual(session.get.call_count, 2)
            self.assertEqual(wait.await_count, 1)
            self.assertEqual(result[0].redirect_chain[0].status_code, 301)
        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
