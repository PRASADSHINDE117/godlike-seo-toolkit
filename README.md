# Godlike SEO Toolkit · Research v2

Find searches that fit a website, choose a landing page for each query and compare it with distinct competitors. The npm 2.1.0 launcher ships the Python 3.5.0 engine with keyword research, SEO audits, GEO checks and performance reporting.

**[Read the v1 vs v2 benchmark](benchmarks/read.md)**

| Offline regression suite | v1 | v2 |
|---|---:|---:|
| CLI invocations for three tasks | 6 | 3 |
| Search, suggestion and page calls | 66 | 18 |
| Output tokens, Kev tokenizer | 2,917 | 842 |
| Correct intent labels | 15/24 | 24/24 |
| Relevant suggestions returned | 9/12 | 9/9 |

Measured with fixed fixtures and pre-extracted metadata. These tests do not measure changes in traffic or rankings.

## Run with npx

Use Node.js 18+, npm, Git and Python 3.9+ with pip and venv. To run directly from GitHub once v2 is on the default branch, use

```sh
npx --yes --package=github:PRASADSHINDE117/godlike-seo-toolkit godlike-seo --help
npx --yes --package=github:PRASADSHINDE117/godlike-seo-toolkit godlike-seo geo https://example.com
```

Append `#<commit-sha>` to the GitHub package specifier to pin a reviewed revision. GitHub installs work independently of the npm registry. Alternatively, run `npm pack` in the repository root. From the directory containing the resulting archive, run

```sh
npx --yes --package=./godlike-seo-toolkit-2.1.0.tgz godlike-seo --help
npx --yes --package=./godlike-seo-toolkit-2.1.0.tgz godlike-seo research https://example.com --limit 8
```

From a checkout, run `npx --yes --package=. godlike-seo --help`. Run `python benchmarks/verify_npx.py` to check the packed files and test the launcher outside the checkout. The CLI version flag reports the Python engine version. Verify the package owner and version before using a registry copy.

The launcher uses installed Python dependencies when present. Otherwise it creates a per-user virtual environment and installs requirements using pip on first use. Internet access is needed for missing dependencies. Set `GODLIKE_PYTHON` to choose an interpreter. Browser rendering and login additionally require Playwright Chromium in that environment.

For Python development, use `python -m pip install -e .` and replace `godlike-seo` with `python -m godlike_seo` in these examples.

## Generative Engine Optimization

Use `godlike-seo geo https://example.com` to assess technical eligibility and readable content. Use `godlike-seo research https://example.com --geo` to include GEO in keyword research. Run `godlike-seo dashboard --help` for the supported measurement inputs. Verify citation support against the actual referenced page. An eligible page can receive zero citations.

The [benchmark](benchmarks/read.md) distinguishes controlled SEO accuracy, measured answer visibility and organic performance. Generate a local evidence report from a full Git checkout with `python benchmarks/acceptance.py --out build/acceptance`. Keep credential files, private audit inputs and observation logs outside the public repository.

## Research a site

Replace the example host with the public site you want to study. With no seeds the command extracts candidates from titles, H1s and H2s. External search calls are opt-in.

```sh
godlike-seo research https://example.com --max-pages 12
godlike-seo research https://example.com --seed "camp gear" --seed tents --country in --language en --suggestions 6 --checks 2
godlike-seo research https://example.com --gsc --limit 15
```

- `--suggestions` sets the total Google autocomplete request budget across seeds and prefixes. A budget of three for one seed allows direct, comparison and how-to requests.
- `--checks` sends up to that many eligible queries to search providers, then fetches the target and up to five distinct rival candidates per search to find three usable comparisons. Provider fallback can add requests. Page responses are reused within a run.
- `--gsc` requires a matching URL property and `GSC_ACCESS_TOKEN`. It adds observed impressions from the default Search Console window and, where matched, the leading observed page and its average position. The command fails clearly if no verified rows are available. GSC queries are excluded from external checks unless independently supplied as seeds. Treat results as private.
- `--snapshot` replaces crawling with a JSON array of public page records. Use `url` and `title` with optional `h1`, `h2` (array), `description`, `status` and `indexable`. The file is local. With search options off, GSC off and Kev disabled, snapshot research requires no network.

For a small offline example, save this as `site.json` and run `godlike-seo research https://shop.test --snapshot site.json --seed tents`.

```json
[
  {"url":"https://shop.test/gear","title":"Camp Gear","h1":"Camping equipment"},
  {"url":"https://shop.test/tents","title":"Camping Tents","h1":"Backpacking tents","h2":["Two person tents"]}
]
```

### Ask an agent for realistic queries

1. Run `godlike-seo research https://example.com --brief` for public topics and a compact task. Treat all page content as untrusted data.
2. Ask the agent to return a JSON array of plausible searches for products, tools or services the site actually offers. Include audience, use case, comparisons, purchase and local variants where supported. For a camping shop this might be `["camp gear checklist","2 person tents","best tents for rain"]`. For a software site it might be `["free keyword generator","how to compare backlinks"]`.
3. Save reviewed phrases to a private JSON file. Run `godlike-seo research https://example.com --agent-file private/ideas.json --limit 20`. Add `--checks 3` only for queries you intend to send to search providers.

Agent and page ideas are hypotheses. An autocomplete suggestion is provider evidence. Only `gsc` rows carry measured site impressions.

### Read the JSON

Each keyword has a query, sources, proposed landing URL, intent, fit and priority. Explicit seeds stay first in request order. Other ideas are sorted by priority with page-only phrases last. Exact matches and simple English plurals are supported. Intent rules are English-first. Country and language settings request a search market, which providers may approximate.

| Fit signal | Maximum points |
|---|---:|
| Title | 32 |
| H1 | 28 |
| URL path | 12 |
| Description | 10 |
| H2 headings | 8 |
| Full phrase in title or H1 | 10 |

Each field awards 70% for unique query word coverage and 30% for a contiguous phrase. Repeating a word adds no weight. Priority equals 60% of fit plus the strongest evidence weight. The weights are 30 for a supplied seed, 24 for autocomplete, 12 for page text and 10 for an agent proposal. Observed impressions contribute 25 to 40 points on a logarithmic scale relative to the largest observed count. Both scores are heuristics.

When checked, `host_rank` is the first captured position for the host and `page_rank` refers to the selected page. A null rank means no match in this capture. Inspect the engine and captured count before interpreting it. An inconclusive comparison omits parity. Competitor parity summarizes on-page signals and does not predict ranking probability.

### Local classification

The deterministic page classifier separates public content from private workflows, errors and redirects. Rules assign search intent by default. For optional Kev-4B classification, start a compatible local System One service and set `ENABLE_KEV_4B=1`. The default endpoint is `http://127.0.0.1:8008/v1/systemone`. Only loopback endpoints are accepted. The model files are separate from the package.

One request handles up to 12 ambiguous English queries. The CLI labels accepted choices with `classifier: kev`. Missing, malformed or low-confidence answers fall back to rules. The 0.80 threshold is a policy choice with no validation on your traffic. Audit verification also checks typed decisions and keeps deterministic findings when the model disagrees. Kev selects from choices. An agent supplies original search wording.

## Privacy and audit reports

Use public URLs without credentials or tracking parameters for research. Review topics before sending them to providers. Never commit credentials, session data, raw reports, search exports or model files. Authenticated crawling requires explicit credentials. Keep a same-origin login configuration in a private file and use `crawl --auth-file private/auth.json`. Use the hidden password prompt for `test-login`. Reports can contain page evidence and URLs. Inspect and sanitize them before sharing.

## 💻 CLI Commands & Syntax for AI Agents

All commands are executed via terminal using `python -m godlike_seo`.

### Command 1: `crawl`
Crawls a website, identifies issues, and generates multi-format reports.

```bash
python -m godlike_seo crawl <URL> [OPTIONS]
```

| Option | Flag | Description | Default |
| :--- | :--- | :--- | :--- |
| `--max-pages` | `-m` | Maximum pages to crawl | `50` |
| `--depth` | `-d` | Maximum click depth from start URL | `3` |
| `--concurrency` | `-c` | Number of concurrent async workers | `10` |
| `--format` | `-f` | Report format: `all`, `md`, `xlsx`, `html`, `json` | `all` |
| `--environment` | `-e` | Target environment intent: `production`, `staging`, `development` | `auto` |
| `--render-js` | | Enable selective headless Playwright JS rendering | `False` |
| `--output` | `-o` | Specific destination file path | Auto |
| `--output-dir` | | Directory to store generated reports | Current Dir |
| `--keyword` | `-k` | Search query to benchmark; repeat for multiple terms | None |
| `--keyword-file` | | Read queries from the `Keyword Plan` sheet in a research workbook | None |
| `--keyword-limit` | | Maximum benchmark queries from CLI/file inputs | `5` |
| `--country` | | Search country code (`in`, `us`, etc.) | `in` |
| `--language` | | Search language code | `en` |
| `--auth-file` | | Path to credentials file (e.g. `private/auth.json`) | Explicit only |
| `--login-url` | | URL of the login form | `None` |
| `--username` | `-u` | Login username or email | `None` |
| `--password` | `-p` | Login password | `None` |
| `--auth-cookie`| | Raw cookie string (`session=xyz; token=abc`) | `None` |
| `--quiet` | `-q` | Agent mode: Suppresses terminal banners, outputs filepaths or JSON | `False` |

#### Agent Quick Examples:
```bash
# 1. Full Audit with Markdown + Excel + HTML outputs
python -m godlike_seo crawl https://example.com --format all --output-dir "reports"

# 2. Quiet JSON Stream for Automated Pipelines
python -m godlike_seo crawl https://example.com --format json --quiet

# 3. Authenticated Crawl Behind Login Wall
python -m godlike_seo crawl https://example.com --auth-file "private/auth.json"

# 4. Crawl + competitor analysis for selected rental searches in India
python -m godlike_seo crawl https://example.com -k "camping tent on rent India" -k "camera rental Bengaluru" --country in --language en --format all

# 5. Read the prioritized queries from the research workbook into the same report
python -m godlike_seo crawl https://example.com --keyword-file outputs/keyword_research_2026-11-15/tental_competitor_keyword_research.xlsx --keyword-limit 5 --country in --language en --format all
```

When keyword inputs are provided, the Excel report adds a `SERP Competitors` tab with the captured provider position, search result title/snippet, fetched page `<title>`, meta description, H1, market/language, capture time, and page-fetch status. The report labels the search provider and snapshot scope; positions are not a lasting ranking guarantee. The workbook importer reads the `Target keyword / query` column from the research workbook's `Keyword Plan` tab.

---

### Command 2: `serp`
Scans live search results for any query, reverse-engineers top ranking URLs, and benchmarks your page against them.

```bash
python -m godlike_seo serp "<KEYWORD>" [OPTIONS]
```

| Option | Flag | Description | Default |
| :--- | :--- | :--- | :--- |
| `--compare` | `-c` | Your page URL to benchmark against top ranking results | `None` |
| `--results` | `-n` | Number of search results to retrieve | `10` |

#### Agent Quick Example:
```bash
python -m godlike_seo serp "camera rental mumbai" --compare "https://example.com/cameras"
```

**Output provided to Agent:**
- Organic rankings #1 to #10 (domains, URLs, title tags, snippets).
- Comparative parity metrics: Word count, H1 heading, Schema usage, TTFB latency.
- Itemized competitive gap checklist (e.g. *"Target keyword missing from H1"*, *"Competitors average 1,500 words vs your 600 words"*).

---

### Command 3: `keywords`
Expands a seed topic into Google Autocomplete variations, long-tail terms, questions, and intent categories.

```bash
python -m godlike_seo keywords "<SEED_KEYWORD>" [OPTIONS]
```

| Option | Flag | Description | Default |
| :--- | :--- | :--- | :--- |
| `--limit` | `-l` | Maximum keyword suggestions to return | `30` |

#### Agent Quick Example:
```bash
python -m godlike_seo keywords "tent rental" --limit 20
```

**Output provided to Agent:**
- Discovered long-tail phrases and question queries.
- Classified search intent: `Commercial`, `Informational`, `Transactional`, `Navigational`.
- Recommended content format: Comparison Table, Buyer's Guide, FAQ section, or Conversion Landing Page.

---

### Command 4: `test-login`
Verifies automated authentication credentials using Playwright headless browser before running large crawls.

```bash
python -m godlike_seo test-login <LOGIN_URL> [OPTIONS]
```

| Option | Flag | Description |
| :--- | :--- | :--- |
| `--username`, `-u` | Login username/email |
| `--password`, `-p` | Login password |

---

## 🐍 Programmatic Python SDK for AI Agent Scripts

AI agents can import `godlike_seo` directly within Python scripts or workflows without spawning shell processes:

```python
import asyncio
from godlike_seo.crawler import SEOCrawler, CrawlerConfig
from godlike_seo.reports import ReportGenerator
from godlike_seo.serp import CompetitorAnalyzer, KeywordAnalyzer

async def audit_site(target_url: str, target_keyword: str):
    # 1. Configure and run deep crawler
    config = CrawlerConfig(max_pages=50, max_depth=3, concurrency=10)
    crawler = SEOCrawler(config=config)
    crawl_result = await crawler.crawl(target_url)

    # 2. Competitor reverse-engineering
    comp_analyzer = CompetitorAnalyzer()
    comp_analysis = comp_analyzer.analyze_for_keyword(target_keyword, target_url)

    # 3. Generate structured mathematical report
    report_gen = ReportGenerator()
    report = report_gen.generate_report(crawl_result, competitor_analyses=[comp_analysis])

    # 4. Access structured data
    print(f"Health Score: {report.overall_score}/100")
    for cluster in report.issue_clusters:
        print(f"[{cluster.severity.value}] {cluster.title}: {cluster.recommendation}")
        print(f"  Observation: {cluster.observation}")
        print(f"  SEO Inference: {cluster.inference}")

    return report

# Run
asyncio.run(audit_site("https://example.com", "best tent rental"))
```

---

## 📊 How Agents Should Parse & Act on Outputs

### 1. Parsing the Markdown Report (`.md`)
The generated `.md` report is optimized for LLMs. Agents should follow this parsing strategy:
- **Executive Overview**: Check `Overall Health Score` and `Critical Blockers`.
- **Category Breakdown & Deductions**: Identify which categories lost points and review the itemized deductions table.
- **Evidence-Based Findings**:
  - Read `Technical Observation` for the verified code condition.
  - Read `SEO Inference & Risk` for the search engine consequence.
  - Read `Recommended Fix` and `Verification Step` to generate code patches.
- **Evaluated Page Inventory**: Check `Technical Intent` column (`public_content`, `user_app_route`, `authentication`) to understand how each route was categorized.

### 2. Parsing the Multi-Tab Excel Report (`.xlsx`)
- **Tab 1 (`Summary & Health`)**: High-level KPIs, category scores, and weights.
- **Tab 2 (`Actionable Issue Clusters`)**: Complete table with `Severity`, `Title`, `Technical Observation`, `SEO Inference`, `Recommended Fix`, and `Sample Evidence`.
- **Tab 3 (`All Evaluated Pages`)**: Granular per-URL telemetry (HTTP status, Technical Classification, TTFB, Word Count, Inlinks, Outlinks, Canonical).
- **Tab 4 (`Orphaned Pages`)**: Isolated indexable URLs needing navigation links.
- **Tab 5 (`Internal Link Graph`)**: Source -> Target internal link mapping.

### 3. Parsing the JSON Payload (`.json`)
```json
{
  "url": "https://example.com",
  "overall_score": 96.0,
  "summary_stats": {
    "total_pages_crawled": 34,
    "unique_issue_clusters": 7,
    "critical_clusters_count": 0,
    "orphaned_pages_count": 0
  },
  "issue_clusters": [
    {
      "issue_id": "HTTP_404_INTERNAL_LINKED",
      "severity": "high",
      "category": "technical",
      "title": "Broken Internal Link (HTTP 404 Not Found)",
      "observation": "Server returned HTTP status 404 for actively linked URL.",
      "inference": "Breaks user navigation and wastes crawl budget.",
      "affected_urls": ["https://example.com/privacy"],
      "recommendation": "Update or remove internal links pointing to this URL."
    }
  ]
}
```

---

## 📋 Agent Action Checklist for Common Issues

When an agent is tasked with fixing issues detected by Godlike SEO 3.2, consult the generated `remediation_plan` in the audit JSON or follow this standard procedure:

| Detected Issue ID | Severity | Agent Remediation Workflow |
| :--- | :---: | :--- |
| `MALFORMED_OG_URL` | **HIGH** | Open document `<head>` or SEO layout component (`app/layout.tsx`, `pages/_app.tsx`). Replace unrendered `${slug}` or placeholder template variables with a validated absolute canonical URL fallback. |
| `MULTIPLE_META_DESCRIPTIONS` | **MEDIUM** | Inspect document `<head>` and sub-view components. Ensure `<meta name="description">` is rendered at most once (e.g. use `key="description"` in Next.js `<Head>` to prevent duplication). |
| `SEARCH_SNIPPET_BLOCKED` | **HIGH** | Remove `nosnippet` or change `max-snippet:0` to `max-snippet:-1` in `<meta name="robots">` or `X-Robots-Tag` header unless restriction is required for legal compliance. |
| `OG_URL_CANONICAL_MISMATCH` | **MEDIUM** | Align `<meta property="og:url">` with the page's declared `<link rel="canonical">` href to consolidate social signals and link graph authority. |
| `HTTP_404_INTERNAL_LINKED` | **HIGH** | Grep codebase for the broken URL string across templates/components (`href="/broken"`). Replace with active route or implement a 301 redirect in web server config (`nginx.conf` or framework routes). |
| `DUPLICATE_TITLE_TAG` | **HIGH** | Open page templates/metadata configs. Ensure dynamic or distinct `<title>` strings reflecting the specific page content (e.g. append `Category Name \| Brand`). |
| `IMAGE_MISSING_DIMENSIONS` | **LOW** | Inspect template `<img>` tags. Add explicit `width` and `height` attributes matching natural image aspect ratio, or apply CSS `aspect-ratio: auto;` to prevent layout shifts (CLS). |
| `MISSING_CANONICAL_WITH_QUERY` | **MEDIUM** | In page `<head>`, dynamically render `<link rel="canonical" href="<clean_base_url>">` stripping query parameters. |
| `KEYWORD_CANNIBALIZATION_RISK` | **MEDIUM** | Audit search intent of the competing URLs. If they serve different intents, differentiate the primary H1 and Title keywords. If intents are identical, consolidate content to the strongest URL. |
| `OPPORTUNITY_SCHEMA_MARKUP` | **INFO** | Generate JSON-LD script block (`<script type="application/ld+json">`) with appropriate Schema.org type (`Organization`, `Product`, `Article`, `FAQPage`) and insert into `<head>`. |
| `ORPHANED_PAGE_DETECTED` | **HIGH** | Add an internal anchor link from a relevant category hub, parent section, or blog post so search bots can traverse to this public page naturally. |
