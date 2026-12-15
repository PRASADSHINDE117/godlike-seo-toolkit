"""Offline regression and integration coverage for research v2."""
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from click.testing import CliRunner
import requests

from godlike_seo.cli import cli
from godlike_seo.decision_engine import KevDecisionEngine
from godlike_seo.models import CompetitorMetrics, HeadingData, PageData, SERPAnalysis, SERPResult
from godlike_seo.research import eligible_pages, match_page, plan, seed_phrases, compare_queries
from godlike_seo.serp.competitor_analyzer import CompetitorAnalyzer
from godlike_seo.serp.keyword_analyzer import KeywordAnalyzer, SearchIntent
from godlike_seo.serp.serp_scraper import SERPScraper

ROOT = "https://outdoor.test"
PAGES = [
    PageData(url=ROOT, status_code=200, title="Trail Shop"),
    PageData(url=ROOT + "/tents", status_code=200, title="Camping Tents | Trail Shop",
             headings=[HeadingData(1, "Two person tents")]),
    PageData(url=ROOT + "/gear", status_code=200, title="Camp Gear"),
]


class ResearchTests(unittest.TestCase):
    def setUp(self):
        self.pages = eligible_pages(PAGES, ROOT)

    def test_intents_and_word_boundaries(self):
        analyzer = KeywordAnalyzer()
        for q, intent in [("what is a tent", SearchIntent.INFORMATIONAL),
                          ("best rain jacket", SearchIntent.COMMERCIAL),
                          ("sign in to shop", SearchIntent.NAVIGATIONAL),
                          ("rent gear in pune", SearchIntent.LOCAL)]:
            self.assertEqual(analyzer.classify_intent(q)[0], intent)
        self.assertEqual(match_page("contents", self.pages), (None, 0))
        self.assertEqual(match_page("waterproof tent", self.pages)[0], ROOT + "/tents")

    def test_autocomplete_budget_and_precision(self):
        analyzer = KeywordAnalyzer()
        with patch.object(analyzer, "_get_autocomplete_suggestions",
                          return_value=[("Tent sale", 2), ("tent  SALE ", 1), ("contents", 1)]) as call:
            result = analyzer.expand_keyword("tents", max_results=1)
            self.assertEqual([o.keyword for o in result], ["tent sale"])
            self.assertEqual(call.call_count, 1)
            analyzer.expand_keyword("", max_calls=4)
            analyzer.expand_keyword("tents", max_calls=0)
            self.assertEqual(call.call_count, 1)

    def test_public_filter(self):
        pages = [PageData(url=ROOT + path, status_code=200, title="Internal") for path in
                 ("/cart", "/login", "/account", "/details?key=hidden", "/admin", "/api/list")]
        pages.extend([PageData(url=ROOT + ".other.test/path", status_code=200),
                      PageData(url=ROOT + "/offers", status_code=200, is_indexable=False),
                      PageData(url=ROOT + "/offers2", status_code=200, canonical_url=ROOT + "/offers")])
        self.assertEqual(eligible_pages(pages, ROOT), [])

    def test_auto_seeds_do_not_transfer_across_sites(self):
        tools = eligible_pages([PageData(url=ROOT + "/tools", status_code=200,
                                        title="Image Compressor | Studio")], ROOT)
        self.assertEqual(list(seed_phrases(tools)), ["image compressor"])
        self.assertIn("camping tents", seed_phrases(self.pages))

    def test_requested_topic_keeps_suggestions_and_deduplicates(self):
        analyzer = KeywordAnalyzer()
        with patch.object(analyzer, "_get_autocomplete_suggestions",
                          return_value=[("2 person tents", 1), ("best camping tents", 2), ("contents", 3)]):
            rows = plan(self.pages, ["tents"], ["tents", "best camping tents", "lawn mowers"],
                        [], analyzer, 1, 3)
        self.assertEqual({r["query"] for r in rows}, {"tents", "2 person tents", "best camping tents"})
        self.assertEqual(rows[0]["sources"], ["agent", "seed"])
        self.assertTrue(all(r["page"] == ROOT + "/tents" for r in rows))

    def test_gsc_demand_does_not_trigger_external_search(self):
        observations = [SimpleNamespace(query="trail tents", impressions=n, page=ROOT, position=9.0) for n in (40, 60)]
        rows = plan(self.pages, [], [], observations, KeywordAnalyzer(), 0, 10)
        row = next(r for r in rows if "gsc" in r["sources"])
        self.assertEqual(row["impressions"], 100)
        self.assertEqual(row["observed_position"], 9.0)
        self.assertNotEqual(row["page"], row["observed_page"])
        with patch.object(SERPScraper, "scrape") as search:
            self.assertEqual(compare_queries([row], "in", "en", 1), (0, 0))
            search.assert_not_called()

    def test_rejected_input_is_not_echoed(self):
        result = CliRunner().invoke(cli, ["research", ROOT + "?token=private-value"])
        self.assertNotEqual(result.exit_code, 0)
        self.assertNotIn("private-value", result.output)

    def test_no_cookie_or_username_in_login_output(self):
        with patch("godlike_seo.cli.AuthManager.perform_login", return_value={"sid": "sensitive-value"}):
            result = CliRunner().invoke(cli, ["test-login", ROOT, "-u", "sensitive-user", "-p", "secret"])
        self.assertEqual(result.exit_code, 0, result.exception)
        self.assertNotIn("sensitive", result.output)

    def test_live_site_path_without_search_providers(self):
        paths = []
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                paths.append(self.path)
                html = {"/robots.txt": "User-agent: *\nDisallow: /restricted",
                        "/": '<title>Shop</title><a href="/tents">Shop tents</a>'
                             '<a href="/cart">Cart</a><a href="/restricted">Other</a>',
                        "/tents": "<title>Camping Tents</title><h1>Backpacking tents</h1>"}
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(html.get(self.path, "").encode())

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                url = "http://127.0.0.1:" + str(server.server_port)
                # Only this loopback test substitutes the connector. Public address checks run separately.
                import aiohttp
                with patch.dict(os.environ, ENABLE_KEV_4B="0"), patch("godlike_seo.crawler.PublicConnector", aiohttp.TCPConnector):
                    result = CliRunner().invoke(cli, ["research", url, "--seed", "tents"])
                self.assertEqual(result.exit_code, 0, result.exception)
                data = json.loads(result.stdout)
                self.assertEqual(data["keywords"][0]["page"], url + "/tents")
                self.assertEqual(sum(data["calls"].values()), 0)
                self.assertCountEqual(paths, ["/", "/robots.txt", "/tents"])
            finally:
                server.shutdown()
                thread.join()


class CompetitorTests(unittest.TestCase):
    def test_no_results_skips_page_fetch(self):
        analyzer = CompetitorAnalyzer()
        with patch.object(analyzer, "_scrape_page_metrics") as fetch:
            result = analyzer.analyze_for_keyword("tents", ROOT, serp_data=SERPAnalysis("tents", search_engine="unavailable"))
        fetch.assert_not_called()
        self.assertEqual(result.parity_status, "INCONCLUSIVE")

    def test_serp_reuse_and_failed_host(self):
        scraper = Mock()
        scraper.scrape.return_value = SERPAnalysis("tents", results=[
            SERPResult(1, "https://bad.test/a", "Failed"),
            SERPResult(2, "https://www.bad.test/b", "Duplicate host"),
            SERPResult(3, ROOT + "/other", "Site"),
        ])
        analyzer = CompetitorAnalyzer(scraper)
        def fetch(url, query):
            return CompetitorMetrics(domain=url, fetch_status="fetched" if url == ROOT else "http_error")
        with patch.object(analyzer, "_scrape_page_metrics", side_effect=fetch) as call:
            result = analyzer.analyze_for_keyword("tents", ROOT, serp_data=scraper.scrape.return_value)
        scraper.scrape.assert_not_called()
        self.assertEqual(call.call_count, 2)
        self.assertEqual(result.your_position, 3)
        self.assertEqual(result.competitors, [])
        self.assertEqual(len(result.serp_results), 3)
        self.assertEqual(result.parity_status, "INCONCLUSIVE")

    def test_cache_recomputes_keyword_placement(self):
        analyzer = CompetitorAnalyzer()
        response = SimpleNamespace(status_code=200, text="<title>Camping Tent</title><body>Camping tent</body>",
                                   headers={"Content-Type": "text/html"})
        with patch("godlike_seo.serp.competitor_analyzer.fetch_public", return_value=response) as get:
            one = analyzer._scrape_page_metrics(ROOT, "tent")
            two = analyzer._scrape_page_metrics(ROOT, "camp")
        self.assertTrue(one.keyword_in_title)
        self.assertFalse(two.keyword_in_title)
        self.assertEqual(two.keyword_density, 0)
        self.assertEqual(get.call_count, 1)

    def test_google_wrapper_and_limit(self):
        html = "".join(f'<div class="g"><a href="/url?q=https%3A%2F%2Fshop.test%2F{i}"><h3>Shop</h3></a></div>'
                       for i in range(13))
        results, _ = SERPScraper()._parse_google_results(html, "camp gear")
        self.assertEqual(len(results), 10)
        self.assertEqual(results[0].url, "https://shop.test/0")


class ModelTests(unittest.TestCase):
    def test_typed_batch_filters_invalid_responses(self):
        engine = KevDecisionEngine(enabled=True)
        response = Mock(status_code=200)
        response.json.return_value = {"choices": {
            "q0": {"choice": "Commercial", "confidence": 0.91},
            "q1": {"choice": "Commercial", "confidence": 0.1},
            "q2": {"choice": "unknown", "confidence": 0.99},
            "q3": {"choice": "Local", "confidence": float("nan")},
        }}
        with patch("requests.Session.post", return_value=response) as post:
            labels = engine.classify_queries(["tents", "gear", "radios", "chargers", "bikes"])
        self.assertEqual(labels, {"tents": "Commercial"})
        self.assertEqual(post.call_count, 1)
        self.assertFalse(post.call_args.kwargs["allow_redirects"])

    def test_model_offline_or_nonlocal(self):
        with patch("requests.Session.post", side_effect=requests.Timeout) as post:
            for engine in [KevDecisionEngine(enabled=False),
                           KevDecisionEngine(enabled=True, endpoint_url="https://remote.test/")]:
                self.assertEqual(engine.classify_queries(["camp gear"]), {})
            post.assert_not_called()
            engine = KevDecisionEngine(enabled=True)
            for _ in range(2):
                self.assertEqual(engine.classify_queries(["camp gear"]), {})
            self.assertEqual(post.call_count, 1)


if __name__ == "__main__":
    unittest.main()
