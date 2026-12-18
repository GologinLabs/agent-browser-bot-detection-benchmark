# Agent Browser Anti-Bot Benchmark

This repository contains a repeatable investigation of browser automation and agent-browser providers against a small set of public bot-detection and challenge pages.

The goal was to compare how each remote browser behaves when exposed to the same Playwright-driven checks. The benchmark measures visible browser fingerprints and challenge interactions; it does **not** attempt to bypass human-verification controls or solve CAPTCHA challenges.

- **Author:** [John Fawole](https://github.com/johnfawole) wrote the scripts and ran the tests in December 2026.
- **Article:** the results are discussed in [Top Agent Browsers for AI Agents in 2026 (Tested on Bot-Detection Pages)](https://gologin.com/blog/top-agent-browsers/) on the Gologin blog.
- **Disclosure:** Gologin publishes this repository and is one of the tested providers.
- **License:** MIT, see [LICENSE](LICENSE).

API keys are read from environment variables (for example `BROWSERBASE_API_KEY`, `GL_API_TOKEN`). No keys are stored in this repository.

## Investigation scope

Ten providers were tested:

| Provider | Script | Stored result |
|---|---|---|
| Anchor Browser | [`anchor/anchor-browser.py`](anchor/anchor-browser.py) | [`anchor/anchor_results.csv`](anchor/anchor_results.csv) |
| Bright Data | [`brightdata/brightdata-browser.py`](brightdata/brightdata-browser.py) | [`brightdata/brightdata_results.csv`](brightdata/brightdata_results.csv) |
| Browserbase | [`browserbase/browserbase.py`](browserbase/browserbase.py) | [`browserbase/browserbase_results.csv`](browserbase/browserbase_results.csv) |
| Browserless | [`browserless/browserless-browser.py`](browserless/browserless-browser.py) | [`browserless/browserless_results.csv`](browserless/browserless_results.csv) |
| Browser Use | [`browseruse/browseruse-browser.py`](browseruse/browseruse-browser.py) | [`browseruse/browseruse_results.csv`](browseruse/browseruse_results.csv) |
| Cloudflare Browser Rendering | [`cloudflare/cloudflare.py`](cloudflare/cloudflare.py) | [`cloudflare/cloudflare_results.csv`](cloudflare/cloudflare_results.csv) |
| Firecrawl | [`firecrawl/firecrawl-browser.py`](firecrawl/firecrawl-browser.py) | [`firecrawl/results.csv`](firecrawl/results.csv) |
| GoLogin | [`gologin/gologin-browser.py`](gologin/gologin-browser.py) | [`gologin/gologin_results.csv`](gologin/gologin_results.csv) |
| Hyperbrowser | [`hyperbrowser/hyperbrowser.py`](hyperbrowser/hyperbrowser.py) | [`hyperbrowser/hyperbrowser_results.csv`](hyperbrowser/hyperbrowser_results.csv) |
| Notte | [`notte/notte-browser.py`](notte/notte-browser.py) | [`notte/notte_results.csv`](notte/notte_results.csv) |

## Target URLs

Every script defines the same six targets:

| Key | Target | What is measured |
|---|---|---|
| `creepjs` | https://abrahamjuliot.github.io/creepjs/ | CreepJS headless, like-headless, and stealth percentages; optional fingerprint ID |
| `browserscan` | https://www.browserscan.net/bot-detection | BrowserScan checks reported as `Normal`, including WebDriver and CDP indicators |
| `pixelscan` | https://pixelscan.net/bot-check | Navigator, WebDriver, CDP, and User Agent; percentage of sections marked `Clear` |
| `sannysoft` | https://bot.sannysoft.com/ | Sannysoft passed versus failed browser-consistency checks |
| `turnstile` | https://demo.turnstile.workers.dev/ | Demonstration form behavior and Cloudflare Turnstile status |
| `recaptcha_v3` | https://recaptcha-demo.appspot.com/recaptcha-v3-request-scores.php | Google reCAPTCHA v3 returned score, converted to a percentage |

The target order and the user/password used in the Turnstile form interaction are consistent across the scripts.

## Benchmark method

1. Start a provider-specific browser session.
2. Connect Playwright to it with Chromium CDP, an SDK session, or the provider API.
3. Open a fresh page for each target.
4. Wait for target-specific results to render or poll the page body.
5. Dismiss common consent dialogs where applicable.
6. Parse the visible page text or DOM.
7. Record the run, target, success state, parsed percentage, verdict, fingerprint ID where exposed, notes, latency, and errors.
8. Persist partial CSV output after each run and generate a PNG chart.

The standard run count was five for the investigated datasets. Cloudflare has four recorded runs. The scripts default to two runs if invoked without `--runs`; it is therefore important to pass `--runs 5` to reproduce the main dataset.

All providers create a separate session per run in the normal configuration. Session settings can be changed through provider-specific JSON, proxy, profile, region, or endpoint arguments.

## Scoring

Scores are intentionally target-specific and should not be combined into one universal ranking:

- **CreepJS:** percentage of headless undetection, calculated as `100 - CreepJS reported headless percentage`. Higher is preferable.
- **BrowserScan:** checks marked `Normal` divided by all parsed checks. Higher is preferable.
- **PixelScan:** sections marked `Clear` out of Navigator, WebDriver, CDP, and User Agent. Higher is preferable.
- **Sannysoft:** DOM checks marked passed divided by total failed and passed checks. Higher is preferable.
- **Turnstile:** verified steps out of three: username field, password field, and successful Turnstile token. The recorded runs do not attempt to solve or bypass a challenge.
- **reCAPTCHA v3:** returned score multiplied by 100. This is reported as an observational score, not proof of human or bot status.

## Recorded results

The following values are arithmetic means of the `value_pct` field for usable rows in each CSV. Runs with no usable value are omitted from the mean.

| Provider | Runs / target rows | CreepJS headless undetected | BrowserScan normal | PixelScan clear | Sannysoft passed | Turnstile steps | reCAPTCHA v3 |
|---|---:|---:|---:|---:|---:|---:|---:|
| Anchor | 5 / 30 | 100% | 100% | 50% | 86.2% | 66.7% | 90% |
| Bright Data | 5 / 30 | N/A | 100% | N/A | N/A | N/A | N/A |
| Browserbase | 5 / 30 | 100% | 100% | 75% | 100% | 66.7% | 90% |
| Browserless | 5 / 30 | 0% | 94.1% | 50% | 83.9% | 66.7% | 90% |
| Browser Use | 5 / 30 | 100% | 100% | 100% | 100% | 66.7% | 90% |
| Cloudflare | 4 / 24 | 0% | 94.1% | 50% | 83.9% | 66.7% | 10% |
| Firecrawl | 5 / 30 | 67% | 94.1% | 75% | 90.3% | 66.7% | 90% |
| GoLogin | 5 / 30 | 100% (5 usable) | 100% | 100% | 100% | 66.7% | 90% |
| Hyperbrowser | 5 / 30 | 100% | 100% | 75% | 96.8% | 66.7% | 90% |
| Notte | 5 / 30 | 100% | 100% | 100% | 100% | 66.7% | 90% |

### Provider ranking

The aggregate ranks providers by the arithmetic mean of every usable or failed result across all six targets. CreepJS is expressed as headless undetection (`100 - reported headless percentage`). A navigation failure or missing result is counted as 0. This is a recorded-dataset comparison, not a claim of permanent browser quality.

| Rank | Provider | Aggregate |
|---:|---|---:|
| 1 | Browser Use | 92.78% |
| 2 | GoLogin | 92.78% |
| 3 | Notte | 92.78% |
| 4 | Hyperbrowser | 88.07% |
| 5 | Browserbase | 87.50% |
| 6 | Anchor | 82.15% |
| 7 | Firecrawl | 80.52% |
| 8 | Browserless | 64.12% |
| 9 | Cloudflare | 50.78% |
| 10 | Bright Data | 13.33% |

## Repository layout

Each provider directory contains:

- `*_browser.py` or `*_browser.py`-equivalent provider integration
- `*_results.csv`, or `results.csv` for Firecrawl
- `*_chart.png`, or `botcheck_chart.png` for Firecrawl
- `artifacts_*` text and optional screenshot output

Generated screenshots are included only where the investigation enabled `--screenshots`; most artifacts are text captures used to explain parsed values and failures.

## Local setup

Python 3.12 was used by the available bytecode artifacts.

Install the shared dependencies:

```powershell
python -m pip install playwright matplotlib
python -m playwright install chromium
```

The remote browser integrations connect to their provider rather than requiring a local Playwright browser for normal use.

## Re-running a benchmark

Run a script from its provider directory so relative result and artifact paths are created there.

```powershell
cd browserbase
python browserbase.py --runs 5 --screenshots

cd ..\browseruse
python browseruse-browser.py --runs 5 --screenshots

cd ..\brightdata
python brightdata-browser.py --runs 5 --screenshots
```

Useful shared options:

```text
--runs N             Number of independent sessions/runs
--pages PAGE [...]   Subset: creepjs browserscan pixelscan sannysoft turnstile recaptcha_v3
--screenshots        Save full-page screenshots
--turnstile-url URL  Replace the default Turnstile target
```

Provider-specific examples:

- Browserless: `--stealth`, `--endpoint`, `--timeout`
- Browser Use: `--rest`, `--proxy-country`, `--endpoint`
- Browserbase, Anchor, Hyperbrowser, and Notte: provider JSON through `--create-body` or `--session-args`
- GoLogin: `--profile-id`
- Bright Data: `--username-suffix`
- Cloudflare: `--delay`