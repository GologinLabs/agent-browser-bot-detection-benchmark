"""
Keys:    bash        export GL_API_TOKEN="your-dev-token"
                     export GL_PROFILE_ID="your-profile-id"
Run:     python gologin-browser.py --runs 5
"""
import argparse, csv, json, math, os, re, statistics, sys, time, urllib.error, urllib.parse, urllib.request
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from playwright.sync_api import sync_playwright

TOKEN = os.environ.get("GL_API_TOKEN", "")
CONNECT_HOST = "cloudbrowser.gologin.com"
STOP_URL = "https://api.gologin.com/browser/{profile_id}/web"
OUT = Path("artifacts_gologin")
LABEL = "GoLogin Cloud Browser"

PAGES = {
    "creepjs": "https://abrahamjuliot.github.io/creepjs/",
    "browserscan": "https://www.browserscan.net/bot-detection",
    "pixelscan": "https://pixelscan.net/bot-check",
    "sannysoft": "https://bot.sannysoft.com/",
    "turnstile": "https://demo.turnstile.workers.dev/",
    "recaptcha_v3": "https://recaptcha-demo.appspot.com/recaptcha-v3-request-scores.php",
}

# chart panel config: (y label, y limits or None, categorical?)
PANELS = {
    "creepjs": ("% headless undetected (higher is better)", (0, 110), False),
    "browserscan": ("% BrowserScan checks marked Normal", (0, 110), False),
    "pixelscan": ("% of four checks clear\n(higher = clearer)", (0, 110), False),
    "sannysoft": ("% checks passed (higher is better)", (0, 110), False),
    "turnstile": ("% of form steps verified", (0, 110), False),
    "recaptcha_v3": ("score (%) (higher is more human)", (0, 110), False),
}

USERNAME, PASSWORD = "benchuser", "BenchPass123!"


# ---- helpers ------------------------------------------------------------------

def rx(pattern, text, group=1):
    m = re.search(pattern, text, re.I | re.S)
    return m.group(group).strip() if m else ""


def result(value_pct=None, verdict="", fp_id="", notes="", error=""):
    return {"value_pct": value_pct, "verdict": verdict, "fp_id": fp_id, "notes": notes, "error": error}


def new_row(run_idx, name):
    return {"run": run_idx, "page": name, "ok": False, "value_pct": "", "verdict": "",
            "fp_id": "", "fp_consistency": "", "notes": "", "latency_s": "", "error": ""}


def body_text(page, limit=60000):
    try:
        return (page.evaluate("() => document.body.innerText") or "")[:limit]
    except Exception:
        return ""


def goto(page, url):
    page.goto(url, wait_until="domcontentloaded", timeout=100000)


def poll_text(page, pattern, timeout_s):
    """Poll the page text until `pattern` matches. Returns (text, error)."""
    end, text = time.time() + timeout_s, ""
    while time.time() < end:
        text = body_text(page)
        if re.search(pattern, text, re.I | re.S):
            return text, ""
        time.sleep(3)
    return text, "result text did not appear before timeout"


# ---- parsers -------------------------------------------------------------------

BS_PAT = r"test results?\W{0,10}(normal|abnormal|robot|human|bot)"
RC_PAT = r'"score"\s*:\s*[\d.]+'

PX_CHECKS = ["Navigator", "Webdriver", "CDP", "User Agent"]


def parse_creepjs(t):
    hl = rx(r"(\d+)%\s*headless", t)
    like = rx(r"(\d+)%\s*like headless", t)
    st = rx(r"(\d+)%\s*stealth", t)
    ts = rx(r"trust\s*score\W{0,15}([\d.]+)", t)
    undetected = 100.0 - float(hl) if hl else None
    return result(undetected,
                  f"headless={hl}% headless_undetected={undetected:.0f}% like_headless={like}% stealth={st}%",
                  rx(r"FP ID\W{0,5}([0-9a-f]{16,64})", t),
                  f"trust_score={ts}" if ts else "no trust score shown on page")


def parse_browserscan(t):
    verdict = rx(BS_PAT, t)
    lines = [l.strip() for l in t.splitlines() if l.strip()]
    status = {"normal", "robot", "bot", "abnormal"}
    pairs = {}
    for a, b in zip(lines, lines[1:]):
        if b.lower() in status and a.lower() not in status and not a.lower().startswith("test result"):
            pairs[a] = b
    flagged = [k for k, v in pairs.items() if v.lower() != "normal"]
    total = len(pairs)
    normal = sum(v.lower() == "normal" for v in pairs.values())
    value = 100.0 * normal / total if total else None
    notes = (f"normal_checks={normal}/{total}; flagged={flagged}; "
             f"CDP={pairs.get('CDP', '?')}; DevTool={pairs.get('Dev Tool', '?')}")
    return result(value, verdict, notes=notes)


def parse_pixelscan(t):
    """Each section renders as '<Name> <Status> <N> parameters'. Score = share of sections marked Clear."""
    raw = t or ""
    lines = [l.strip() for l in raw.splitlines() if l.strip()]
    detected = [a for a, b in zip(lines, lines[1:]) if b.lower() == "detected"]
    t = re.sub(r"\s+", " ", raw)
    page_verdict = {"bot": "bot behavior detected", "human": "definitely human"}.get(
        rx(r"\[\[PX_VERDICT:(\w*)\]\]", t), "")
    found = {}
    for name in PX_CHECKS:
        # case-sensitive on the heading so lowercase list items can't match
        m = re.search(name + r"\s*([A-Za-z][A-Za-z ]{2,25}?)\s*(\d+)\s*parameters", t)
        if m:
            found[name] = (m.group(1).strip(), int(m.group(2)))
    clear = sum(s.lower() == "clear" for s, _ in found.values())
    total = len(PX_CHECKS)
    value = 100.0 * clear / total if found else None
    states = ", ".join(
        f"{n}={found[n][0]}({found[n][1]})" if n in found else f"{n}=not observed" for n in PX_CHECKS)
    flagged = [n for n, (s, _) in found.items() if s.lower() != "clear"]
    notes = (f"clear_checks={clear}/{total}; observed_checks={len(found)}/{total}; "
             f"flagged={flagged}; detected_items={detected}; {states}")
    verdict = f"{clear}/{total} clear" + (f"; page: {page_verdict}" if page_verdict else "")
    return result(value, verdict=verdict, notes=notes,
                  error="" if found else "no PixelScan sections found (see artifacts text file)")


def parse_recaptcha(t):
    s = rx(r'"score"\s*:\s*([\d.]+)', t)
    return result(float(s) * 100 if s else None, notes=rx(r'("action"\s*:\s*"[^"]*")', t))


# ---- page runners ----------------------------------------------------------------

PX_READY_JS = r"""() => {
  const t = document.body.innerText;
  const done = (t.match(/\d+\s*parameters/gi) || []).length;
  return done >= 4 && /Navigator/.test(t) && /Webdriver/.test(t) && /CDP/.test(t) && /User Agent/.test(t);
}"""

# Both the human and bot banners exist in the page text; only one is VISIBLE.
PX_VERDICT_JS = r"""() => {
  const vis = el => {
    const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none' && s.opacity !== '0';
  };
  const hit = txt => [...document.querySelectorAll('body *')].some(
    e => e.children.length === 0 && e.textContent.toLowerCase().includes(txt) && vis(e));
  if (hit('bot behavior detected')) return 'bot';
  if (hit('definitely a human')) return 'human';
  return '';
}"""

SANNY_JS = r"""() => ({
  failed: document.querySelectorAll('td.failed').length,
  passed: document.querySelectorAll('td.passed').length,
  names: [...document.querySelectorAll('td.failed')].map(e => (e.parentElement.firstElementChild || e).innerText.trim())
})"""

TOKEN_JS = """() => (document.querySelector('input[name="cf-turnstile-response"]') || {}).value || ''"""

TS_INPUTS = ('input:not([type=hidden]):not([type=checkbox]):not([type=submit]):not([type=button])'
             ':not([name="cf-turnstile-response"])')
TS_IFRAME = 'iframe[src*="challenges.cloudflare.com"]'


def run_pixelscan(page):
    """The scan normally starts by itself. Wait for the four sections; click 'Start Check' only if needed."""
    page.wait_for_timeout(2500)
    for label in ["Accept all", "Accept", "Agree", "Got it", "I agree", "OK"]:
        try:
            page.get_by_role("button", name=re.compile("^" + label, re.I)).first.click(timeout=1200)
            break
        except Exception:
            pass
    waited = False
    try:
        page.wait_for_function(PX_READY_JS, timeout=15000)
        waited = True
    except Exception:
        pass
    clicked = False
    if not waited:
        try:
            btn = page.get_by_role("button", name=re.compile("start check", re.I)).first
            btn.wait_for(state="visible", timeout=8000)
            btn.click(timeout=5000)
            clicked = True
        except Exception:
            try:
                page.get_by_text(re.compile("start check", re.I)).first.click(timeout=5000)
                clicked = True
            except Exception:
                pass
        try:
            page.wait_for_function(PX_READY_JS, timeout=40000)
        except Exception:
            pass
    page.wait_for_timeout(2000)  # let late results settle
    try:
        verdict = page.evaluate(PX_VERDICT_JS)
    except Exception:
        verdict = ""
    text = body_text(page) + f"\n[[PX_VERDICT:{verdict}]]"
    err = ""
    if parse_pixelscan(text)["value_pct"] is None:
        try:
            buttons = page.evaluate(
                "() => [...document.querySelectorAll('button, a, [role=button]')]"
                ".map(e => e.innerText.trim()).filter(Boolean).slice(0, 15)")
        except Exception:
            buttons = []
        err = f"results did not render (clicked_start={clicked}); buttons on page: {buttons}"
    return text, err


def run_sannysoft(page):
    end, d = time.time() + 40, None
    while time.time() < end:
        d = page.evaluate(SANNY_JS)
        if d["failed"] + d["passed"] > 0:
            break
        time.sleep(3)
    time.sleep(5)  # let late checks finish, then recount
    d = page.evaluate(SANNY_JS) or d
    failed, passed = d["failed"], d["passed"]
    total = failed + passed
    passed_pct = 100.0 * passed / total if total else None
    data = result(passed_pct, f"failed={failed} passed={passed}",
                  notes="; ".join(d.get("names", []))[:300])
    return data, body_text(page, 3000)


def run_detection_page(page, name, url):
    """Returns (row-data dict, page text)."""
    try:
        goto(page, url)
    except Exception as e:
        return result(error=f"navigation failed: {str(e)[:150]}"), ""
    err = ""
    if name == "creepjs":
        text, err = poll_text(page, r"\d+%\s*stealth", 60)
        data = parse_creepjs(text)
    elif name == "browserscan":
        text, err = poll_text(page, BS_PAT, 60)
        data = parse_browserscan(text)
    elif name == "pixelscan":
        text, err = run_pixelscan(page)
        data = parse_pixelscan(text)
    elif name == "recaptcha_v3":
        text, err = poll_text(page, RC_PAT, 45)
        data = parse_recaptcha(text)
    elif name == "sannysoft":
        data, text = run_sannysoft(page)
    else:
        return result(error=f"unknown page {name}"), ""
    if data["value_pct"] is None:
        data["error"] = data["error"] or err or "page loaded but key result field not found"
    return data, text


def run_turnstile(page, url):
    notes, verified = [], {"fields": False, "captcha": False, "submit": False}
    try:
        goto(page, url)
    except Exception as e:
        return result(error=f"navigation failed: {str(e)[:150]}"), ""
    time.sleep(3)

    fields = page.eval_on_selector_all(TS_INPUTS, "els => els.map(e => ({name: e.name, type: e.type}))")
    user_ok = pw_ok = False
    err = ""
    try:
        u = page.locator(TS_INPUTS + ":not([type=password])").first
        u.fill(USERNAME, timeout=8000)
        user_ok = u.input_value() == USERNAME
    except Exception as e:
        err += "user:" + str(e)[:80]
    try:
        p = page.locator("input[type=password]").first
        p.fill(PASSWORD, timeout=8000)
        pw_ok = p.input_value() == PASSWORD
    except Exception as e:
        err += " pw:" + str(e)[:80]
    verified["fields"] = user_ok and pw_ok
    notes.append(f"inputs={[(f['name'], f['type']) for f in fields]} user_ok={user_ok} pw_ok={pw_ok} {err}".strip())

    tok, clicked_once, t0 = "", False, time.time()
    while time.time() - t0 < 30:
        tok = page.evaluate(TOKEN_JS)
        if tok:
            break
        if (time.time() - t0) > 8 and not clicked_once:
            try:
                page.frame_locator(TS_IFRAME).locator("body").click(timeout=5000)
                clicked_once = True
            except Exception:
                pass
        time.sleep(3)
    verified["captcha"] = len(tok) > 0
    widget = page.locator(TS_IFRAME).count() > 0
    notes.append(f"token={tok[:30]!r} widget_iframe={widget} needed_click={clicked_once}")

    before_url, before_text = page.url, body_text(page, 300)
    submit_clicked = False
    try:
        page.locator("button[type=submit], input[type=submit], button").first.click(timeout=8000)
        submit_clicked = True
    except Exception:
        pass
    page.wait_for_timeout(3000)
    after_url, after_text = page.url, body_text(page, 300)
    verified["submit"] = submit_clicked and (after_url != before_url or after_text != before_text)
    notes.append(f"after_url={after_url} after_text={after_text[:100]!r}")

    completion_pct = 100.0 * sum(verified.values()) / len(verified)
    data = result(completion_pct, " ".join(f"{k}={'Y' if v else 'N'}" for k, v in verified.items()),
                  notes=" | ".join(notes)[:900])
    return data, data["notes"]


def save_screenshot(page, name, run_idx):
    try:
        page.screenshot(path=str(OUT / f"{name}_run{run_idx}.png"), full_page=True)
    except Exception:
        pass


def make_session_opener(profile_id):
    """Returns open_session() -> (cdp_url, stop_fn)."""
    def open_session():
        q = "token=" + urllib.parse.quote(TOKEN, safe="")
        if profile_id:
            q += "&profile=" + urllib.parse.quote(profile_id, safe="")
        https_url = f"https://{CONNECT_HOST}/connect?{q}"
        wss_url = f"wss://{CONNECT_HOST}/connect?{q}"

        # preflight, as GoLogin's own example does: start the browser, surface a readable error
        try:
            with urllib.request.urlopen(urllib.request.Request(https_url), timeout=60):
                pass
        except urllib.error.HTTPError as e:
            reason = e.headers.get("X-Error-Reason") or e.reason
            raise RuntimeError(f"Failed to start cloud browser (HTTP {e.code}): {reason}")
        except Exception:
            pass  # non-HTTP preflight problems will show up again at connect time

        def stop():
            if not profile_id:
                return  # no known profile id: nothing to stop through the API
            req = urllib.request.Request(
                STOP_URL.format(profile_id=urllib.parse.quote(profile_id, safe="")),
                method="DELETE", headers={"Authorization": f"Bearer {TOKEN}"})
            try:
                with urllib.request.urlopen(req, timeout=60):
                    pass
            except urllib.error.HTTPError as e:
                raise RuntimeError(f"DELETE profile web session -> HTTP {e.code}: {e.read().decode()[:200]}")
        return wss_url, stop
    return open_session


def run_once(pw, open_session, run_idx, rows, shots):
    cdp_url, stop = open_session()
    browser = None
    try:
        browser = pw.chromium.connect_over_cdp(cdp_url)
        # use the browser's existing context/page if there is one
        context = browser.contexts[0] if browser.contexts else browser.new_context()
        page = context.pages[0] if context.pages else context.new_page()
        for name, url in PAGES.items():
            row, t0, text = new_row(run_idx, name), time.time(), ""
            try:
                data, text = run_turnstile(page, url) if name == "turnstile" else run_detection_page(page, name, url)
                row.update(data)
                row["ok"] = data["value_pct"] is not None
                if shots or not row["ok"]:
                    save_screenshot(page, name, run_idx)
            except Exception as e:
                row["error"] = str(e)[:200]
            row["latency_s"] = round(time.time() - t0, 1)
            try:
                (OUT / f"{name}_run{run_idx}.txt").write_text(text or "", encoding="utf-8")
            except Exception:
                pass
            rows.append(row)
            verdict = f" verdict={row['verdict']!r}" if row["verdict"] else ""
            vp = f"{row['value_pct']:.1f}" if isinstance(row["value_pct"], (int, float)) else row["value_pct"]
            print(f"run{run_idx} {name:13} ok={row['ok']} value={vp}%{verdict} "
                  f"fp={str(row['fp_id'])[:12]} {row['notes'][:100]}", flush=True)
            if not row["ok"]:
                print(f"   !! NOT PARSED: {row['error']}")
                for l in [l.strip() for l in (text or "").splitlines() if l.strip()][:25]:
                    print("   |", l[:120])
    finally:
        try:
            if browser is not None:
                browser.close()
        except Exception:
            pass
        try:
            stop()  # stop the profile's cloud session (needs a known profile id)
        except Exception as e:
            print(f"   !! could not stop the GoLogin cloud session: {str(e)[:200]}", flush=True)


def record_fp_consistency(rows, profile_id):
    """Compare observed CreepJS IDs with the first ID for an explicitly reused profile."""
    if not profile_id:
        return

    baseline = None
    for row in rows:
        if row["page"] != "creepjs" or not row["fp_id"]:
            continue
        if baseline is None:
            baseline = row["fp_id"]
            row["fp_consistency"] = "baseline"
        else:
            row["fp_consistency"] = "same" if row["fp_id"] == baseline else "changed"


# ---- reporting -----------------------------------------------------------------

def write_csv(rows, path):
    if not rows:
        return
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


def summarize(rows, profile_id):
    print("\n=== SUMMARY ===")
    for name in PAGES:
        rs = [r for r in rows if r["page"] == name]
        ok = [r for r in rs if r["ok"]]
        line = f"{name:13} parsed {len(ok)}/{len(rs)}"
        vals = [r["value_pct"] for r in ok]
        if vals:
            formatted = [f"{v:.1f}".rstrip("0").rstrip(".") + "%" for v in vals]
            median = f"{statistics.median(vals):.1f}".rstrip("0").rstrip(".")
            line += f"  values={formatted} median={median}%"
        v = sorted({r["verdict"] for r in ok if r["verdict"]})
        if v:
            line += f"  verdicts={v[:3]}"
        fps = {r["fp_id"] for r in ok if r["fp_id"]}
        if fps:
            line += f"  distinct_fp_ids={len(fps)}"
        if not ok and rs and rs[0]["error"]:
            line += f"  ({rs[0]['error']})"
        print(line)

    if not profile_id:
        print("Fingerprint consistency: not measured (no profile id was supplied).")
        return

    fp_rows = [r for r in rows if r["page"] == "creepjs" and r["fp_id"]]
    comparisons = [r for r in fp_rows if r["fp_consistency"] != "baseline"]
    if not comparisons:
        status = "baseline recorded; no subsequent fingerprint ID available to compare"
        if not fp_rows:
            status = "not measured (no CreepJS fingerprint ID was available)"
        print(f"Fingerprint consistency for the selected profile: {status}.")
        return

    same = sum(r["fp_consistency"] == "same" for r in comparisons)
    changed = sum(r["fp_consistency"] == "changed" for r in comparisons)
    print(f"Fingerprint consistency for the selected profile: same as first observed "
          f"in {same}/{len(comparisons)} subsequent runs; changed in {changed}.")


def make_chart(rows, path):
    n = len(PAGES)
    cols = min(3, n)
    nrows = math.ceil(n / cols)
    fig, axes = plt.subplots(nrows, cols, figsize=(4.4 * cols + 0.5, 3.8 * nrows + 0.8), squeeze=False)
    flat = list(axes.flat)
    for ax in flat[n:]:
        ax.axis("off")
    for ax, name in zip(flat, PAGES):
        ylabel, ylim, categorical = PANELS[name]
        rs = sorted((r for r in rows if r["page"] == name), key=lambda r: r["run"])
        top = ylim[1] if ylim else max([r["value_pct"] for r in rs if r["ok"]] + [1]) * 1.1
        for i, r in enumerate(rs):
            if r["ok"]:
                value = r["value_pct"]
                if value == 0:
                    ax.scatter(i, 0, color="#4f46e5", s=48, zorder=3, clip_on=False)
                else:
                    ax.bar(i, value, color="#4f46e5")
                if categorical:
                    label = f"{value:.0f}% {r['verdict']}"
                else:
                    label = f"{value:.1f}".rstrip("0").rstrip(".") + "%"
                label_y = top * 0.15 if value == 0 else value + top * 0.02
                ax.text(i, label_y, label, ha="center", va="bottom", fontsize=8)
            else:
                ax.bar(i, top * 0.04, color="#c7c7c7", hatch="//")
                ax.text(i, top * 0.07, "no data", ha="center", va="bottom", fontsize=8, color="#666")
        ax.set_xticks(range(len(rs)))
        ax.set_xticklabels([f"run {r['run'] + 1}" for r in rs], fontsize=8)
        ax.set_ylabel(ylabel, fontsize=8)
        ax.set_ylim(0, top)
        ax.set_title(f"{name}  ({sum(1 for r in rs if r['ok'])}/{len(rs)} parsed)", fontsize=10)
    fig.suptitle(f"{LABEL} vs. bot-detection pages", fontsize=13)
    fig.text(0.01, 0.01, "Blue dot = valid 0%; grey hatched bar = no usable result. "
             "BrowserScan = checks marked Normal / total; "
             "PixelScan = clear checks / 4 (Navigator, Webdriver, CDP, User Agent); "
             "Sannysoft = passed checks / total; "
             "Turnstile = verified steps / 3.", fontsize=7)
    plt.tight_layout(rect=(0, 0.03, 1, 0.95))
    fig.savefig(path, dpi=160)
    print("wrote", path)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=2)
    ap.add_argument("--pages", nargs="*", help="subset of: " + ", ".join(PAGES))
    ap.add_argument("--screenshots", action="store_true", help="save a full-page PNG per page per run")
    ap.add_argument("--turnstile-url", help="override the Turnstile form page")
    ap.add_argument("--profile-id", default=os.environ.get("GL_PROFILE_ID", ""),
                    help="GoLogin profile to run (default: GL_PROFILE_ID; omitted = GoLogin makes a new profile per session)")
    a = ap.parse_args()

    if not TOKEN:
        sys.exit("Set GL_API_TOKEN first (bash: export GL_API_TOKEN=\"your-dev-token\")")
    if a.turnstile_url:
        PAGES["turnstile"] = a.turnstile_url
    if a.pages:
        PAGES = {k: v for k, v in PAGES.items() if k in a.pages}
    if not a.profile_id:
        print("note: no profile id given, so GoLogin creates a new profile for every session and this script "
              "cannot stop them through the API (it relies on the disconnect). Consider --profile-id.\n", flush=True)

    OUT.mkdir(exist_ok=True)
    csv_path, chart_path = "gologin_results.csv", "gologin_chart.png"
    open_session = make_session_opener(a.profile_id)

    rows = []
    try:
        with sync_playwright() as pw:
            for i in range(a.runs):
                try:
                    run_once(pw, open_session, i, rows, a.screenshots)
                except Exception as e:
                    print(f"run {i} aborted: {str(e)[:300]}", flush=True)
                record_fp_consistency(rows, a.profile_id)
                write_csv(rows, csv_path)  # partial results are on disk after every run
    finally:
        write_csv(rows, csv_path)
        if rows:
            summarize(rows, a.profile_id)
            make_chart(rows, chart_path)
        else:
            print("no rows collected, nothing to save")