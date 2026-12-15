"""Replay identical public inputs and provider responses in two isolated interpreters."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from unittest.mock import patch

BASE = "7decf26ed294ee4ce65ae0e55e80959d0cf5562b"
ROOT = Path(__file__).resolve().parents[1]
# Inputs and evaluation labels are separate. The fixture adapter never passes labels to a tool.
SITES = {
    "camp.test": [
        ("", "Trail Shop", "Outdoor supplies"),
        ("/gear", "Camping Gear", "Camp gear for family trips"),
        ("/tents", "Camping Tents", "Backpacking tents for two"),
        ("/cart", "Camp gear tents", "Checkout"),
    ],
    "tools.test": [
        ("", "Web Studio", "Marketing tools"),
        ("/generator", "Free Keyword Generator", "Generate keyword ideas"),
        ("/checker", "Backlink Checker", "Check backlinks"),
    ],
}
CASES = [
    ("camp.test", "camp gear", "/gear",
     ["camp gear checklist", "camp gear for beginners", "campaign gear", "camp gear store near me", "car insurance"]),
    ("camp.test", "tents", "/tents",
     ["2 person tents", "waterproof tents", "tent sale", "contents", "tennis shoes"]),
    ("tools.test", "free keyword generator", "/generator",
     ["free keyword generator online", "free keyword generator for seo", "free password generator",
      "best free keyword generator", "random number generator"]),
]
RELEVANT = {
    "camp gear checklist", "camp gear for beginners", "camp gear store near me",
    "2 person tents", "waterproof tents", "tent sale",
    "free keyword generator online", "free keyword generator for seo", "best free keyword generator",
}
INTENTS = {
    "Informational": ["what is camp gear", "how to pitch a tent in rain", "how to use a keyword generator",
                      "how to repair a tent", "what is search intent", "camping in winter"],
    "Commercial": ["best tents for rain", "best rain gear", "backlink checker vs keyword generator",
                   "camp gear reviews", "compare 2 person tents"],
    "Transactional": ["buy tents", "rent camp gear", "download keyword tool", "tent sale", "cheap rain jackets"],
    "Navigational": ["sign in to keyword tool", "camp store login", "seo dashboard", "official tent portal"],
    "Local": ["tent rentals near me", "camp gear in pune", "local tent store", "tool rental bengaluru"],
}


def replay(version):
    from click.testing import CliRunner
    from godlike_seo.cli import cli
    from godlike_seo.models import SERPAnalysis, SERPResult, CompetitorMetrics
    from godlike_seo.serp.keyword_analyzer import KeywordAnalyzer
    from godlike_seo.serp.competitor_analyzer import CompetitorAnalyzer
    from godlike_seo.serp.serp_scraper import SERPScraper

    analyzer = KeywordAnalyzer()
    misses = [q for label, group in INTENTS.items() for q in group if analyzer.classify_intent(q)[0].value != label]
    runner = CliRunner()
    outputs, rows = [], []

    def invoke(*args):
        result = runner.invoke(cli, args, terminal_width=160, color=False)
        if result.exception:
            raise result.exception
        outputs.append(result.stdout)
        return result.stdout

    for host, seed, expected, suggestions in CASES:
        root = "https://" + host
        pages = [dict(url=root + path, title=title, h1=h1) for path, title, h1 in SITES[host]]
        urls = ["https://first.test/a", "https://first.test/b", "https://down.test/",
                root + expected, "https://second.test/"]
        serp = SERPAnalysis(keyword=seed, results=[SERPResult(i, u, seed, domain=u.split("/")[2])
                                                 for i, u in enumerate(urls, 1)])
        def suggest(q):
            values = suggestions if q == seed else []
            return [(value, i) for i, value in enumerate(values, 1)]

        def fetch(self, url, query):
            self.page_fetches = getattr(self, "page_fetches", 0) + 1
            return CompetitorMetrics(domain=url.split("/")[2], url=url, word_count=240,
                                     fetch_status="failed" if "down.test" in url else "fetched")

        captured = []
        original = CompetitorAnalyzer.analyze_for_keyword

        def compare(self, *args, **kwargs):
            result = original(self, *args, **kwargs)
            captured.append(result)
            return result

        before = len(outputs)
        with patch.object(KeywordAnalyzer, "_get_autocomplete_suggestions", side_effect=suggest) as ac, \
             patch.object(SERPScraper, "scrape", return_value=serp) as search, \
             patch.object(CompetitorAnalyzer, "_scrape_page_metrics", autospec=True, side_effect=fetch) as metrics, \
             patch.object(CompetitorAnalyzer, "analyze_for_keyword", compare):
            if version == "v1":
                invoke("keywords", seed, "--limit", "4")
                invoke("serp", seed, "--compare", root)
                # Read structured equivalents for scoring, outside measured tool calls.
                counts = (ac.call_count, search.call_count, metrics.call_count)
                found = [o.keyword for o in analyzer.expand_keyword(seed, 4)]
            else:
                with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as fp:
                    fp.write(json.dumps(pages).encode())
                try:
                    result = json.loads(invoke("research", root, "--snapshot", fp.name, "--seed", seed,
                                               "--suggestions", "1", "--checks", "1", "--limit", "5"))
                finally:
                    Path(fp.name).unlink()
                counts = (ac.call_count, search.call_count, metrics.call_count)
                found = [o["query"] for o in result["keywords"] if "suggest" in o["sources"] and o["query"] != seed][:4]
        analysis, = captured
        rivals = [m.domain for m in analysis.competitors]
        rows.append(dict(seed=seed, calls=len(outputs)-before, autocomplete=counts[0], serp=counts[1],
                         page_fetches=counts[2], landing=int(analysis.your_url == root + expected),
                         rank=int(analysis.your_position == 4), rivals=int(rivals == ["first.test", "second.test"]),
                         hits=sum(q in RELEVANT for q in found), returned=len(found), found=found))
    # Separate sensitivity check. A strict direct-only budget sacrifices prefix-only ideas.
    sparse = {"tents": [("2 person tents", 1)], "best tents": [("best tents for rain", 1)],
              "how to tents": [("how to store tents", 1)]}
    with patch.object(KeywordAnalyzer, "_get_autocomplete_suggestions",
                      side_effect=lambda q: sparse.get(q, [])) as request:
        extra = {} if version == "v1" else {"max_calls": 1}
        ideas = analyzer.expand_keyword("tents", max_results=4, **extra)
        sensitivity = {"calls": request.call_count, "ideas": [o.keyword for o in ideas]}
    summary = dict(misses=misses, rows=rows, outputs=outputs, sparse=sensitivity)
    if version == "v2":
        from godlike_seo.research import Page, match_page
        with patch.object(KeywordAnalyzer, "_get_autocomplete_suggestions",
                          side_effect=lambda q: sparse.get(q, [])) as request:
            ideas = analyzer.expand_keyword("tents", max_results=4, max_calls=3)
            summary["sparse_three"] = {"calls": request.call_count, "ideas": [o.keyword for o in ideas]}
        summary["placement"] = {}
        for host, seed, path, _ in CASES:
            url = "https://" + host + path
            before = Page(url, "Welcome", "Our catalog", "", ())
            after = Page(url, seed.title() + " | Shop", seed.title(), "", ())
            summary["placement"][seed] = [match_page(seed, [p])[1] for p in (before, after)]
    return summary


def token_counter(path):
    # Byte-level BPE for ASCII CLI text. Rich box drawing is encoded with the same byte alphabet.
    model = json.loads(Path(path).read_text(encoding="utf8"))
    merges = {tuple(pair): i for i, pair in enumerate(model["model"]["merges"])}
    visible = list(range(33,127)) + list(range(161,173)) + list(range(174,256))
    alphabet = {b: chr(b) for b in visible}
    for i, b in enumerate(b for b in range(256) if b not in visible):
        alphabet[b] = chr(256+i)
    pattern = model["pre_tokenizer"]["pretokenizers"][0]["pattern"]["Regex"]
    pattern = pattern.replace(r"\p{L}+", "[a-zA-Z]+").replace(r"|\p{N}|", "|[0-9]|").replace(r"\p{L}", "a-zA-Z").replace(r"\p{N}", "0-9")
    def count(text):
        assert all(c.isascii() or not c.isalnum() for c in text)
        pieces = re.findall(pattern, text)
        assert "".join(pieces) == text
        total = 0
        for piece in pieces:
            seq = [alphabet[b] for b in piece.encode()]
            while len(seq) > 1:
                rank, idx = min((merges.get(pair, float("inf")), i)
                                for i, pair in enumerate(zip(seq, seq[1:])))
                if rank == float("inf"):
                    break
                seq[idx:idx+2] = ["".join(seq[idx:idx+2])]
            total += len(seq)
        return total
    return count


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--tokenizer", help="Kev-4B tokenizer.json (optional)")
    parser.add_argument("--worker", choices=["v1", "v2"])
    args = parser.parse_args()
    if args.worker:
        print(json.dumps(replay(args.worker)))
        return
    count = token_counter(args.tokenizer) if args.tokenizer else None
    archive = subprocess.check_output(["git", "archive", "--format=zip", BASE, "godlike_seo"], cwd=ROOT)
    with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as fp:
        fp.write(archive)
    try:
        for version, source in (("v1", fp.name), ("v2", ROOT)):
            env = dict(os.environ, PYTHONPATH=str(source), PYTHONUTF8="1", COLUMNS="160",
                       TERM="dumb", ENABLE_KEV_4B="0", NO_COLOR="1")
            raw = subprocess.check_output([sys.executable, __file__, "--worker", version], cwd=ROOT, env=env)
            summary = json.loads(raw)
            outputs = summary.pop("outputs")
            summary["bytes"] = sum(len(o.encode()) for o in outputs)
            summary["output_tokens"] = sum(count(o) for o in outputs) if count else None
            summary["intent_total"] = sum(map(len, INTENTS.values()))
            print(version, json.dumps(summary, indent=2))
    finally:
        Path(fp.name).unlink()


if __name__ == "__main__":
    main()
