"""
Key:     Bash  export FIRECRAWL_API_KEY="fc-..."
Run:     python firecrawl-browser.py --runs 5
NOTE: never name this file firecrawl.py (it would shadow the SDK).
"""
import argparse, base64, csv, json, math, os, re, statistics, time
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from firecrawl import Firecrawl

API_KEY =os.environ.get("FIRECRAWL_API_KEY", "")
OUT = Path("artifacts")
OUT.mkdir(exist_ok=True)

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

BROWSER_EXECUTE_INTERVAL_S = 7.5
_last_browser_execute = 0.0


# ---- helpers ------------------------------------------------------------------

def rx(pattern, text, group=1):
    m = re.search(pattern, text, re.I | re.S)
    return m.group(group).strip() if m else ""


def g(obj, *names, default=None):
    for n in names:
        if isinstance(obj, dict) and n in obj:
            return obj[n]
        if hasattr(obj, n):
            return getattr(obj, n)
    return default


def exe(app, sid, code, language="node"):
    """Run a short snippet in the sandbox. Returns (response or None, error string)."""
    global _last_browser_execute
    wait = BROWSER_EXECUTE_INTERVAL_S - (time.monotonic() - _last_browser_execute)
    if wait > 0:
        time.sleep(wait)
    _last_browser_execute = time.monotonic()
    try:
        return app.browser_execute(sid, code=code, language=language), ""
    except Exception as e:
        return None, str(e)[:200]


def is_rate_limit_error(error):
    return "rate limit" in error.lower() or "rate-limit" in error.lower()


def json_result(resp):
    """Parse the JSON a snippet returned (from `result`, else `stdout`)."""
    for field in ("result", "stdout"):
        v = g(resp, field)
        for _ in range(2):
            if isinstance(v, str):
                try:
                    v = json.loads(v)
                except Exception:
                    break
        if isinstance(v, dict):
            return v
    return None


def run_json(app, sid, code):
    r, err = exe(app, sid, code)
    d = json_result(r) if r is not None else None
    if d is None and not err:
        err = f"no parsable result (stderr={str(g(r, 'stderr', default=''))[:120]!r})"
    return d, err


def result(value_pct=None, verdict="", fp_id="", notes="", error=""):
    return {"value_pct": value_pct, "verdict": verdict, "fp_id": fp_id, "notes": notes, "error": error}


def new_row(run_idx, name):
    return {"run": run_idx, "page": name, "ok": False, "value_pct": "", "verdict": "",
            "fp_id": "", "notes": "", "latency_s": "", "error": ""}


# ---- sandbox snippets (Node + Playwright, `page` is provided) ------------------

def goto_code(url):
    return f"await page.goto({json.dumps(url)}, {{waitUntil: 'domcontentloaded', timeout: 25000}}); 'ok';"


TEXT_CODE = """
const t = await page.evaluate(() => document.body.innerText);
const out = JSON.stringify({text: t.slice(0, 60000)});
console.log(out);
out;
"""

# PixelScan: the scan normally starts by itself. Wait for all four sections
# ("<Name> <Status> <N> parameters"); only if they do not appear, click "Start Check"
# and wait again. Then read which page verdict is actually VISIBLE (the hidden
# human/bot states are both present in the page text). Raw string: JS regex backslashes.
PX_SCAN = r"""
const out = {clicked: false, waited: false, text: '', buttons: []};
const ready = () => {
  const t = document.body.innerText;
  const done = (t.match(/\d+\s*parameters/gi) || []).length;
  return done >= 4 && /Navigator/.test(t) && /Webdriver/.test(t) && /CDP/.test(t) && /User Agent/.test(t);
};
await page.waitForTimeout(2500);
// dismiss a cookie/consent overlay if present
for (const label of ['Accept all', 'Accept', 'Agree', 'Got it', 'I agree', 'OK']) {
  try {
    await page.getByRole('button', {name: new RegExp('^' + label, 'i')}).first().click({timeout: 1200});
    break;
  } catch (e) {}
}
// the scan usually starts by itself; give it a short window first
try { await page.waitForFunction(ready, null, {timeout: 15000}); out.waited = true; } catch (e) {}
if (!out.waited) {
  try {
    const btn = page.getByRole('button', {name: /start check/i}).first();
    await btn.waitFor({state: 'visible', timeout: 8000});
    await btn.click({timeout: 5000});
    out.clicked = true;
  } catch (e) {
    try { await page.getByText(/start check/i).first().click({timeout: 5000}); out.clicked = true; } catch (e2) {}
  }
  try { await page.waitForFunction(ready, null, {timeout: 40000}); out.waited = true; } catch (e) {}
}
out.buttons = await page.evaluate(() =>
  [...document.querySelectorAll('button, a, [role=button]')]
    .map(e => e.innerText.trim()).filter(Boolean).slice(0, 40));
await page.waitForTimeout(2000);  // let late results settle
const verdict = await page.evaluate(() => {
  const vis = el => {
    const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none' && s.opacity !== '0';
  };
  const hit = txt => [...document.querySelectorAll('body *')].some(
    e => e.children.length === 0 && e.textContent.toLowerCase().includes(txt) && vis(e));
  if (hit('bot behavior detected')) return 'bot';
  if (hit('definitely a human')) return 'human';
  return '';
});
out.text = (await page.evaluate(() => document.body.innerText)).slice(0, 60000)
  + '\n[[PX_VERDICT:' + verdict + ']]';
const s = JSON.stringify(out);
console.log(s);
s;
"""

SANNY_COUNT = """
const d = await page.evaluate(() => ({
  failed: document.querySelectorAll('td.failed').length,
  passed: document.querySelectorAll('td.passed').length,
  names: [...document.querySelectorAll('td.failed')].map(e => (e.parentElement.firstElementChild || e).innerText.trim()),
  text: document.body.innerText.slice(0, 3000)}));
const out = JSON.stringify(d);
console.log(out);
out;
"""

FILL_CODE = """// FILL
const USER = __USER__, PASS = __PASS__;
const sel = 'input:not([type=hidden]):not([type=checkbox]):not([type=submit]):not([type=button]):not([name="cf-turnstile-response"])';
const fields = await page.$$eval(sel, els => els.map(e => ({name: e.name, type: e.type})));
let user_ok = false, pw_ok = false, err = '';
try { const u = page.locator(sel + ':not([type=password])').first(); await u.fill(USER, {timeout: 8000}); user_ok = (await u.inputValue()) === USER; } catch (e) { err += 'user:' + String(e).slice(0, 80); }
try { const p = page.locator('input[type=password]').first(); await p.fill(PASS, {timeout: 8000}); pw_ok = (await p.inputValue()) === PASS; } catch (e) { err += ' pw:' + String(e).slice(0, 80); }
const out = JSON.stringify({fields, user_ok, pw_ok, err});
console.log(out);
out;
""".replace("__USER__", json.dumps(USERNAME)).replace("__PASS__", json.dumps(PASSWORD))

TOKEN_CODE = """// TOKEN
const tok = await page.evaluate(() => (document.querySelector('input[name="cf-turnstile-response"]') || {}).value || '');
let clicked = false;
if (__CLICK__ && !tok) {
  try { await page.frameLocator('iframe[src*="challenges.cloudflare.com"]').locator('body').click({timeout: 5000}); clicked = true; } catch (e) {}
}
const frames = await page.locator('iframe[src*="challenges.cloudflare.com"]').count();
const out = JSON.stringify({token_len: tok.length, token: tok.slice(0, 30), widget_iframe: frames > 0, clicked});
console.log(out);
out;
"""

PROBE_CODE = """// PROBE
const out = JSON.stringify({url: page.url(), text: (await page.evaluate(() => document.body.innerText)).slice(0, 300)});
console.log(out);
out;
"""

SUBMIT_CODE = """// SUBMIT
let clicked = false;
try { await page.locator('button[type=submit], input[type=submit], button').first().click({timeout: 8000}); clicked = true; } catch (e) {}
await page.waitForTimeout(3000);
const out = JSON.stringify({clicked, url: page.url(), text: (await page.evaluate(() => document.body.innerText)).slice(0, 300)});
console.log(out);
out;
"""


def poll_text(app, sid, pattern, timeout_s):
    """Poll the page text (short executes) until `pattern` matches. Returns (text, error)."""
    end, text, err = time.time() + timeout_s, "", ""
    while time.time() < end:
        d, err = run_json(app, sid, TEXT_CODE)
        if is_rate_limit_error(err):
            return text, err
        if d is not None:
            text = d.get("text", "")
            if re.search(pattern, text, re.I | re.S):
                return text, ""
        time.sleep(3)
    return text, err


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
                  error="" if found else "no PixelScan sections found (see artifacts/pixelscan_run*.txt)")


def parse_recaptcha(t):
    s = rx(r'"score"\s*:\s*([\d.]+)', t)
    return result(float(s) * 100 if s else None, notes=rx(r'("action"\s*:\s*"[^"]*")', t))


# ---- runners -------------------------------------------------------------------

def run_pixelscan(app, sid):
    """Wait for results (clicking 'Start Check' only if needed), then poll as a fallback. Returns (text, error)."""
    d, err = run_json(app, sid, PX_SCAN)
    if is_rate_limit_error(err):
        return "", err
    d = d or {}
    text = d.get("text", "")
    if parse_pixelscan(text)["value_pct"] is not None:
        return text, ""
    note = "" if d.get("clicked") else f"no start button found; buttons on page: {d.get('buttons', [])[:15]}"
    end = time.time() + 30
    while time.time() < end:
        d2, err = run_json(app, sid, TEXT_CODE)
        if is_rate_limit_error(err):
            break
        if d2:
            text = d2.get("text", text)
            if parse_pixelscan(text)["value_pct"] is not None:
                return text, ""
        time.sleep(4)
    return text, note or err


def run_detection_page(app, sid, name, url):
    """Returns (row-data dict, page text)."""
    r, err = exe(app, sid, goto_code(url))
    if r is None:
        return result(error=f"navigation failed: {err}"), ""
    if name == "creepjs":
        text, err = poll_text(app, sid, r"\d+%\s*stealth", 60)
        data = parse_creepjs(text)
    elif name == "browserscan":
        text, err = poll_text(app, sid, BS_PAT, 60)
        data = parse_browserscan(text)
    elif name == "pixelscan":
        text, err = run_pixelscan(app, sid)
        data = parse_pixelscan(text)
    elif name == "recaptcha_v3":
        text, err = poll_text(app, sid, RC_PAT, 45)
        data = parse_recaptcha(text)
    elif name == "sannysoft":
        end, d = time.time() + 40, None
        while time.time() < end:
            d, err = run_json(app, sid, SANNY_COUNT)
            if is_rate_limit_error(err):
                break
            if d and d.get("failed", 0) + d.get("passed", 0) > 0:
                break
            time.sleep(3)
        if not is_rate_limit_error(err):
            time.sleep(5)
            d2, err = run_json(app, sid, SANNY_COUNT)
            if is_rate_limit_error(err):
                return result(error=f"browser execution rate limited: {err}"), ""
            d = d2 or d
        elif d is None:
            return result(error=f"browser execution rate limited: {err}"), ""
        if d is None:
            return result(error=err or "no result"), ""
        failed, passed = d.get("failed", 0), d.get("passed", 0)
        text = d.get("text", "")
        total = failed + passed
        passed_pct = 100.0 * passed / total if total else None
        data = result(passed_pct, f"failed={failed} passed={passed}",
                      notes="; ".join(d.get("names", []))[:300])
    if data["value_pct"] is None:
        data["error"] = data["error"] or err or "page loaded but key result field not found"
    return data, text


def run_turnstile(app, sid, url):
    notes, verified = [], {"fields": False, "captcha": False, "submit": False}
    r, err = exe(app, sid, goto_code(url))
    if r is None:
        return result(error=f"navigation failed: {err}"), ""
    time.sleep(3)
    fill, err = run_json(app, sid, FILL_CODE)
    if fill is None:
        return result(error=f"fill step failed: {err}"), ""
    verified["fields"] = bool(fill["user_ok"] and fill["pw_ok"])
    notes.append(f"inputs={[(f['name'], f['type']) for f in fill['fields']]} user_ok={fill['user_ok']} "
                 f"pw_ok={fill['pw_ok']} {fill['err']}".strip())

    tok, clicked_once, t0 = None, False, time.time()
    while time.time() - t0 < 30:
        want_click = (time.time() - t0) > 8 and not clicked_once
        tok, err = run_json(app, sid, TOKEN_CODE.replace("__CLICK__", "true" if want_click else "false"))
        if is_rate_limit_error(err):
            return result(error=f"browser execution rate limited: {err}"), ""
        if tok:
            clicked_once = clicked_once or tok.get("clicked", False)
            if tok["token_len"] > 0:
                break
        time.sleep(3)
    if tok:
        verified["captcha"] = tok["token_len"] > 0
        notes.append(f"token={tok['token']!r} widget_iframe={tok['widget_iframe']} "
                     f"needed_click={clicked_once}")

    before, err = run_json(app, sid, PROBE_CODE)
    if is_rate_limit_error(err):
        return result(error=f"browser execution rate limited: {err}"), ""
    sub, err = run_json(app, sid, SUBMIT_CODE)
    if is_rate_limit_error(err):
        return result(error=f"browser execution rate limited: {err}"), ""
    if sub is not None and before is not None:
        verified["submit"] = bool(sub["clicked"]) and (sub["url"] != before["url"] or sub["text"] != before["text"])
        notes.append(f"after_url={sub['url']} after_text={sub['text'][:100]!r}")
    completion_pct = 100.0 * sum(verified.values()) / len(verified)
    data = result(completion_pct, " ".join(f"{k}={'Y' if v else 'N'}" for k, v in verified.items()),
                  notes=" | ".join(notes)[:900])
    return data, data["notes"]


def save_screenshot(app, sid, name, run_idx):
    r, _ = exe(app, sid, "(await page.screenshot({fullPage: true})).toString('base64')")
    b64 = g(r, "result") if r is not None else None
    if isinstance(b64, str) and len(b64) > 100:
        try:
            (OUT / f"{name}_run{run_idx}.png").write_bytes(base64.b64decode(b64.strip('"')))
        except Exception:
            pass


def run_once(app, run_idx, rows, shots):
    session = app.browser(ttl=900, activity_ttl=300)
    sid = session.id
    try:
        for name, url in PAGES.items():
            row, t0, text = new_row(run_idx, name), time.time(), ""
            try:
                data, text = run_turnstile(app, sid, url) if name == "turnstile" else run_detection_page(app, sid, name, url)
                row.update(data)
                row["ok"] = data["value_pct"] is not None
                if shots or not row["ok"]:
                    save_screenshot(app, sid, name, run_idx)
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
            app.delete_browser(sid)
        except Exception:
            pass


# ---- reporting -----------------------------------------------------------------

def summarize(rows):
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


def make_chart(rows, path="botcheck_chart.png"):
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
                ax.text(i, label_y, label,
                        ha="center", va="bottom", fontsize=8)
            else:
                ax.bar(i, top * 0.04, color="#c7c7c7", hatch="//")
                ax.text(i, top * 0.07, "no data", ha="center", va="bottom", fontsize=8, color="#666")
        ax.set_xticks(range(len(rs)))
        ax.set_xticklabels([f"run {r['run'] + 1}" for r in rs], fontsize=8)
        ax.set_ylabel(ylabel, fontsize=8)
        ax.set_ylim(0, top)
        ax.set_title(f"{name}  ({sum(1 for r in rs if r['ok'])}/{len(rs)} parsed)", fontsize=10)
    fig.suptitle("Firecrawl Browser Sandbox (agent browser) vs. bot-detection pages", fontsize=13)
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
    a = ap.parse_args()
    if a.turnstile_url:
        PAGES["turnstile"] = a.turnstile_url
    if a.pages:
        PAGES = {k: v for k, v in PAGES.items() if k in a.pages}
    app = Firecrawl(api_key=API_KEY)
    rows = []
    for i in range(a.runs):
        run_once(app, i, rows, a.screenshots)
    with open("results.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    summarize(rows)
    make_chart(rows)