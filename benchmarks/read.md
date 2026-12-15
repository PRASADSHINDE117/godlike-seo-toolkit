# SEO research v1 vs v2

**15 December 2026 · Offline replay · 3 research tasks · 24 intent labels**

One v2 research command replaced two CLI commands per task. With one autocomplete call per seed, v2 retained all nine labeled suggestions in the main fixture. In a separate sparse fixture, that same budget missed two useful phrases. Three calls recovered both.

## Results

| Metric across the three tasks | v1 | v2 | Change |
|---|---:|---:|---:|
| Agent CLI invocations | 6 | 3 | −50% |
| Autocomplete lookups | 45 | 3 | −93.3% |
| Search result lookups | 6 | 3 | −50% |
| Target and rival page fetch attempts | 15 | 12 | −20% |
| Combined provider and page calls | 66 | 18 | −72.7% |
| CLI stdout in UTF-8 bytes | 22,769 | 2,907 | −87.2% |
| CLI stdout in Kev tokenizer tokens | 2,917 | 842 | −71.1% |
| Intent labels correct, rules only | 15/24 | 24/24 | +37.5 percentage points |
| Relevant autocomplete suggestions / suggestions returned | 9/12 | 9/9 | 75% to 100% |
| Relevant autocomplete suggestions recovered | 9/9 | 9/9 | Unchanged |
| Correct landing page from a site root | 0/3 | 3/3 | +3 |
| Correct observed host rank | 3/3 | 3/3 | Unchanged |
| Correct set of distinct, fetched rival hosts | 0/3 | 3/3 | +3 |

These are regression fixtures used during development. They are small, English-language and deliberately include known failure cases. They measure tool behavior. They cannot establish higher search rankings, organic traffic, conversion gains or accuracy on an unseen site.

## Which queries survived

| Seed | Selected v2 path | Accepted suggestions in v2 | Extra v1 result rejected by v2 |
|---|---|---|---|
| camp gear | /gear | camp gear checklist, camp gear for beginners, camp gear store near me | campaign gear |
| tents | /tents | tent sale, waterproof tents, 2 person tents | contents |
| free keyword generator | /generator | best free keyword generator, free keyword generator online, free keyword generator for seo | free password generator |

The exact query words must be present in suggestions after simple plural normalization. This reduces unrelated matches and can exclude synonyms. The first v2 attempt let unrelated page titles displace suggestions in the five-row output. Only 2/9 survived. Giving explicit seeds and their expansions precedence recovered 9/9.

The old intent rules treated substrings such as the end of “what ” and “rain ” as geographic evidence. Nine errors included “what is camp gear”, “best rain gear”, “tent sale” and “sign in to keyword tool”. The new rules use word boundaries, explicit local phrases and question patterns. Neither run called a language model.

## What a larger budget buys

The sparse fixture serves one direct suggestion for tents, one under the best prefix, and one under the how-to prefix. This separate experiment is excluded from the totals above.

| Expansion | Lookups | Relevant ideas found |
|---|---:|---:|
| v1 default | 15 | 3/3 |
| v2, one call | 1 | 1/3 |
| v2, three calls | 3 | 3/3 |

Start with one lookup per explicit seed. Increase the budget when you need comparisons or questions. No single budget guarantees coverage.

## On-page experiment

This separate v2 check holds the URL fixed and replaces a generic title and H1 with the seed phrase. The before and after values measure the placement formula on a 0–100 scale. Exact placement contributes 32 title points, 28 H1 points and a 10-point phrase bonus. The change is expected by construction.

| Query | Path | Generic title and H1 | Descriptive title and H1 |
|---|---|---:|---:|
| camp gear | /gear | 4.2 | 74.2 |
| tents | /tents | 12.0 | 82.0 |
| free keyword generator | /generator | 2.8 | 72.8 |

Use the score to identify weak matches for review. Keep titles natural. To measure actual visibility, compare query and page impressions, clicks, CTR and average position in Search Console over two complete equal-length windows before and after a deployed change. Match country and device, record the rollout date and account for seasonality.

## Public search spot checks

Separate web searches on 15 December 2026 surfaced [a camping category](https://www.decathlon.in/c/camping-25832) for “camp gear”, [a tent category](https://www.decathlon.in/c/tents-and-shelters-25833) and [a rental listing](https://www.lumo.rentals/bazaar/camping-outdoor/tents) for “tents”, and [a tool page](https://openseo.so/keyword-generator) for “free keyword generator”. These illustrate distinct landing intents. They were checked outside the CLI and were excluded from scoring. They provide no traffic estimates or stable positions.

## Reproduce

From a Git checkout containing the baseline commit, with the Python dependencies installed, run

```sh
python benchmarks/compare.py
python benchmarks/compare.py --tokenizer /path/to/kev-4b/tokenizer.json
python -m unittest discover -s tests -q
```

The first command skips token counting. The second uses the supplied Kev-4B tokenizer JSON locally. No model weights or login are required. The test machine used Python 3.12.10 and Node 22.14.0. The baseline is Git commit `7decf26ed294ee4ce65ae0e55e80959d0cf5562b` (Python 3.3.2). The v2 workflow ships with Python 3.4.0 and the npm 2.0.0 launcher.

The harness imports a Git archive of v1 and the working tree in separate Python processes. Both receive fixed autocomplete and search responses and simulated page fetches. Each search includes a duplicate host, a failed host, the target at position four and a second usable rival. Each task starts with a fresh CLI context.

- v1 runs `keywords --limit 4` and `serp --compare ROOT`. It always compares the supplied URL. Giving it a manually selected landing page would remove that disadvantage.
- v2 runs `research ROOT --snapshot FILE --seed QUERY --suggestions 1 --checks 1 --limit 5`. It consumes pre-extracted page metadata. Neither side pays for a site crawl in this replay. Live crawls and provider fallback requests cost extra.
- Counts are logical calls at the CLI, autocomplete, search and page-fetch boundaries. The extra v1 SDK read used to score untruncated suggestions is excluded. The two commands produce different detail levels. v1 emits human-readable tables with snippets, while v2 emits compact JSON with selected fields.
- Token counts cover stdout only at 160 columns, no color, with the local Kev byte-level BPE merges and split pattern for this fixture alphabet. No prompts, model inference, billing or user data are included. Rendering can vary by dependency version.
- Kev was disabled during scoring. Separate mocked tests cover typed responses, invalid labels, confidence thresholds, timeouts and rejection of remote endpoints. Live Kev classification accuracy remains unmeasured.

## SEO detection and GEO acceptance run

The 15 December 2026 run compares commit `7decf26` with the local v2 engine. The controlled corpus includes reconstructions of Example Domain, SharePal and Tental. These fixtures make no claim about those websites today.

| Metric across 109 cases | v1 | v2 |
| --- | ---: | ---: |
| Correct labeled decisions | 386/399 (96.74%) | 399/399 (100%) |
| Finding precision | 52/56 (92.86%) | 61/61 (100%) |
| Finding recall | 52/61 (85.25%) | 61/61 (100%) |
| False-positive rate | 4/338 (1.18%) | 0/338 |
| Missed findings | 9 | 0 |
| Abstentions on labeled decisions | 0/399 | 0/399 |

The 399 decisions cover selected labeled checks. A valid result for one check says nothing about the checks that were unavailable. The 95% Wilson interval for 61/61 is 94.08% to 100%. Pages within a site may be correlated. Treat intervals as descriptive. The summary JSON includes breakdowns by rule and page type.

| Release criterion | Observed | Status |
| --- | --- | --- |
| Deterministic labeled regressions | 399/399 | PASS |
| Seeded critical blocker recall | 3/3, 95% interval 43.85% to 100% | PASS |
| Critical false alarms on staging or private controls | 0 across 56 controls | PASS |
| Shared fields across JSON, XLSX, HTML and Markdown | 147/147 | PASS |
| At least 95% precision on independent human-labeled real audits | No real audit set supplied | INCONCLUSIVE |

**Release readiness remains unverified.** A separate synthetic validation set covered 12 pages and 14/14 correct labeled decisions. Only independently labeled real audits can satisfy the human review gate. Export comparisons include 38 versioned rule outcomes and 11 metrics per scenario across empty, partial and complete runs.

### GEO and performance evidence

The structural exercise uses controlled content. The prompt suite covers 120 prompts, ten industries, four intent classes and six platforms. Two repeats yield 1,440 scheduled observations. No live assistant responses, verified citations, attributed visits, Search Console or Bing traffic, commercial competitor exports or billed model traces were supplied. Those measurements remain unavailable. Tool output tokens do not establish actual charges or ranking improvements.

### Reproduce from a full checkout

Run with the Python requirements installed and the baseline commit available in Git history.

```sh
python benchmarks/acceptance.py --out build/acceptance
python benchmarks/acceptance.py --out build/repeat
python benchmarks/verify_npx.py
```

Compare the two summary JSON files and open `build/acceptance/dashboard.html`. Keep raw audit directories and account data private. The package check uses a fresh npm cache, a local snapshot and a temporary directory outside the checkout.

