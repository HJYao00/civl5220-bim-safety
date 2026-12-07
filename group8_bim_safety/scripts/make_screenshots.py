"""Screenshots of the web app for the report (docs/figures/ui_*.png), taken with Playwright.

    python scripts/make_screenshots.py [--out docs/figures] [--chrome /usr/bin/google-chrome] [--port 0]

Starts ``streamlit run app/streamlit_app.py`` headless on a free local port WITHOUT any LLM API key
(DEEPSEEK_API_KEY, OPENAI_API_KEY, ANTHROPIC_API_KEY and their base-URL / model variables are removed
from the environment; the script refuses to run if the project's ``.env`` defines a key), so the app
uses the offline planner.  It waits for ``/_stcore/health``, then drives an installed Chrome (no
browser download) at a 1440 x 900 viewport, device scale factor 2:

* ``ui_overview.png`` - the app as it opens (sidebar with data source and settings); the sidebar is then
  collapsed with its own button so the other tabs get the full width;
* ``ui_reports.png``, ``ui_evaluation.png``, ``ui_regulations.png`` - one viewport from the tab bar down;
* ``ui_run_inspection.png`` - tab bar to the location-status table and plan, so the whole priority action
  list and the results table are visible (taller than one viewport); ``ui_run_inspection_full.png`` - the
  whole tab;
* ``ui_agent.png`` - the offline answer to AGENT_REQUEST: request, guardrail result and narrative, then
  (after a marked omission of the findings table and ranked list) the expanded tool-call trace;
  ``ui_agent_full.png`` - the whole tab.

Every capture waits until the script run has finished (``data-test-script-state="notRunning"``), no
spinner is shown and images have loaded.  Streamlit's own toolbar is hidden and uniform margins
are cropped.  The server is stopped afterwards (process group killed).  PNG only.
"""
from __future__ import annotations

import argparse
import io
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional, Sequence

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app" / "streamlit_app.py"
DEFAULT_OUT = ROOT / "docs" / "figures"
DEFAULT_CHROME = "/usr/bin/google-chrome"
VIEWPORT = {"width": 1440, "height": 900}
SCALE = 2
AGENT_REQUEST = "Which corridors are blocked and what should we do first?"
KEY_VARS = ("DEEPSEEK_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "DASHSCOPE_API_KEY")
TABS = {"overview": "Overview", "run": "Run inspection", "agent": "AI agent", "regulations": "Regulations",
        "reports": "Reports", "evaluation": "Evaluation"}
# Streamlit chrome that is not part of the app (toolbar, running indicator, top decoration)
HIDE_CSS = """
header[data-testid="stHeader"], [data-testid="stToolbar"], [data-testid="stDecoration"],
[data-testid="stStatusWidget"], [data-testid="stAppDeployButton"], [data-testid="stMainMenu"] {display: none !important}
*, *::before, *::after {caret-color: transparent !important; transition: none !important; animation: none !important}
"""


# ----------------------------------------------------------------------------- server
def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def keyless_env() -> Dict[str, str]:
    """The current environment without any LLM key / endpoint variable; refuses a project .env with keys."""
    if str(ROOT / "src") not in sys.path:
        sys.path.insert(0, str(ROOT / "src"))
    from bimsafe import config

    found = [k for k, v in config.env_file_values(config.ENV_FILE).items() if v and k.endswith("_API_KEY")]
    if found:
        raise SystemExit(f"{config.ENV_FILE} defines {', '.join(found)}: move it away first so the screenshots show "
                         "the keyless (offline planner) app.")
    env = {k: v for k, v in os.environ.items()
           if k not in KEY_VARS and not k.startswith(("DEEPSEEK_", "OPENAI_", "ANTHROPIC_", "DASHSCOPE_"))}
    env.update(STREAMLIT_BROWSER_GATHER_USAGE_STATS="false", PYTHONUNBUFFERED="1", NO_PROXY="127.0.0.1,localhost",
               no_proxy="127.0.0.1,localhost")
    return env


def start_server(port: int, log_path: Path) -> subprocess.Popen:
    cmd = [sys.executable, "-m", "streamlit", "run", str(APP), "--server.headless", "true", "--server.port", str(port),
           "--server.address", "127.0.0.1", "--browser.gatherUsageStats", "false", "--server.fileWatcherType", "none",
           "--theme.base", "light"]
    log = open(log_path, "w", encoding="utf-8")
    return subprocess.Popen(cmd, cwd=ROOT, env=keyless_env(), stdout=log, stderr=subprocess.STDOUT,
                            start_new_session=True)


def wait_health(port: int, proc: subprocess.Popen, timeout: float = 90.0) -> None:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    url = f"http://127.0.0.1:{port}/_stcore/health"
    t0 = time.time()
    while time.time() - t0 < timeout:
        if proc.poll() is not None:
            raise RuntimeError(f"streamlit exited with code {proc.returncode}")
        try:
            with opener.open(url, timeout=2) as r:
                if r.status == 200 and r.read().strip() == b"ok":
                    return
        except OSError:
            pass
        time.sleep(0.5)
    raise TimeoutError(f"{url} not healthy after {timeout:.0f} s")


def stop_server(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            proc.wait(timeout=10)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait(timeout=5)


# ----------------------------------------------------------------------------- page helpers
def wait_idle(page, timeout: float = 120.0, settle: float = 0.8) -> None:
    """Until the script run has finished, no spinner / skeleton is shown and every image has loaded."""
    page.wait_for_selector('[data-testid="stApp"][data-test-script-state="notRunning"]', timeout=timeout * 1000)
    page.wait_for_function(
        """() => !document.querySelector('[data-testid="stSpinner"], [data-testid="stSkeleton"]')
               && Array.from(document.images).every(i => i.complete && i.naturalWidth > 0)""",
        timeout=timeout * 1000)
    page.wait_for_timeout(settle * 1000)
    page.wait_for_selector('[data-testid="stApp"][data-test-script-state="notRunning"]', timeout=timeout * 1000)


def open_tab(page, name: str) -> None:
    page.get_by_role("tab", name=name, exact=True).click()
    page.wait_for_function(
        """(n) => Array.from(document.querySelectorAll('[role="tab"]'))
               .some(t => t.textContent.trim() === n && t.getAttribute('aria-selected') === 'true')""",
        arg=name)
    wait_idle(page)
    scroll_to(page, 0)


def scroll_to(page, y: float) -> None:
    """Scroll the main Streamlit container (and the window) to y CSS px."""
    page.evaluate("""(y) => {
        for (const el of document.querySelectorAll('[data-testid="stMain"], [data-testid="stAppViewContainer"], section.main'))
            el.scrollTop = y;
        window.scrollTo(0, y);
    }""", y)
    page.wait_for_timeout(300)


def scroller_offset(page, selector_js: str) -> float:
    """Top of an element relative to the scrolled main container (CSS px)."""
    return page.evaluate(f"""() => {{
        const el = {selector_js};
        if (!el) return -1;
        const main = document.querySelector('[data-testid="stMain"]') || document.scrollingElement;
        return el.getBoundingClientRect().top + main.scrollTop - main.getBoundingClientRect().top;
    }}""")


def heading_js(text: str) -> str:
    return (f"Array.from(document.querySelectorAll('h1,h2,h3,h4')).find(h => h.offsetParent !== null "
            f"&& h.textContent.trim().startsWith({text!r}))")


def check_page(page) -> List[str]:
    """Problems visible on the page: exceptions, error boxes, spinners."""
    return page.evaluate("""() => {
        const out = [];
        for (const e of document.querySelectorAll('[data-testid="stException"]')) if (e.offsetParent) out.push('exception: ' + e.innerText.slice(0, 200));
        for (const e of document.querySelectorAll('[data-testid="stAlertContentError"]')) if (e.offsetParent) out.push('error: ' + e.innerText.slice(0, 200));
        if (document.querySelector('[data-testid="stSpinner"]')) out.push('spinner visible');
        return out;
    }""")


def full_page_height(page) -> int:
    """Height of the main scroll container's content (Streamlit scrolls inside stMain, not the window)."""
    return int(page.evaluate("""() => {
        const main = document.querySelector('[data-testid="stMain"]');
        return Math.max(main ? main.scrollHeight : 0, document.documentElement.scrollHeight);
    }"""))


# ----------------------------------------------------------------------------- image post-processing
def crop_margins(png: bytes, tol: int = 6, pad: int = 32, sides: str = "rb") -> bytes:
    """Crop uniform background margins (colour of the corner pixel) on the given sides (l, t, r, b)."""
    from PIL import Image, ImageChops

    im = Image.open(io.BytesIO(png)).convert("RGB")
    w, h = im.size
    bg = Image.new("RGB", im.size, im.getpixel((w - 1, h - 1)))
    diff = ImageChops.difference(im, bg).convert("L").point(lambda v: 255 if v > tol else 0)
    box = diff.getbbox()
    if box:
        l, t, r, b = box
        l = max(0, l - pad) if "l" in sides else 0
        t = max(0, t - pad) if "t" in sides else 0
        r = min(w, r + pad) if "r" in sides else w
        b = min(h, b + pad) if "b" in sides else h
        im = im.crop((l, t, r, b))
    out = io.BytesIO()
    im.save(out, format="PNG", optimize=True)
    return out.getvalue()


def save_png(data: bytes, path: Path, **crop) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(crop_margins(data, **crop))
    return path


# ----------------------------------------------------------------------------- captures
TABS_JS = "document.querySelector('[data-testid=\"stTabs\"]')"
TRACE_JS = ("Array.from(document.querySelectorAll('[data-testid=\"stExpander\"]'))"
            ".find(e => e.offsetParent !== null && e.innerText.includes('Tool-call trace'))")
FINDINGS_JS = ("Array.from(document.querySelectorAll('p strong, strong'))"
               ".find(e => e.offsetParent !== null && e.textContent.trim().startsWith('Findings (from tool results)'))")


def shot_viewport(page) -> bytes:
    """One viewport; an element cut by the lower edge that starts in the bottom quarter (e.g. a lone
    heading) is cropped away instead of being shown half."""
    page.mouse.move(VIEWPORT["width"] - 5, 5)        # no hover effects (heading anchors, buttons)
    data = page.screenshot(full_page=False, animations="disabled")
    cut = page.evaluate("""() => {
        const H = window.innerHeight;
        const panel = Array.from(document.querySelectorAll('[role="tabpanel"]')).find(p => p.offsetParent !== null);
        const block = panel && panel.querySelector('[data-testid="stVerticalBlock"]');
        if (!block) return H;
        for (const ch of block.children) {
            const r = ch.getBoundingClientRect();
            if (r.height === 0 || r.bottom <= H) continue;
            return r.top >= 0.75 * H && r.top < H ? r.top - 6 : H;
        }
        return H;
    }""")
    return to_png(clip_rows(data, 0, cut)) if cut < VIEWPORT["height"] else data


def shot_full(page, measure: Optional[Dict[str, str]] = None):
    """Whole page (Streamlit scrolls inside a container, so the viewport is grown to the content height)
    and the [top, bottom] CSS-px boxes of the ``measure`` elements in that capture."""
    scroll_to(page, 0)
    page.mouse.move(VIEWPORT["width"] - 5, 5)
    h = full_page_height(page)
    page.set_viewport_size({"width": VIEWPORT["width"], "height": max(VIEWPORT["height"], h + 40)})
    wait_idle(page, settle=1.0)
    boxes = {}
    for k, js in (measure or {}).items():
        boxes[k] = page.evaluate(f"() => {{ const e = {js}; if (!e) return null; "
                                 "const r = e.getBoundingClientRect(); return [r.top, r.bottom]; }")
    data = page.screenshot(full_page=True, animations="disabled")
    page.set_viewport_size(VIEWPORT)
    wait_idle(page, settle=0.5)
    return data, boxes


def clip_rows(png: bytes, y0: float, y1: float):
    """Rows y0..y1 (CSS px) of a capture as a PIL image."""
    from PIL import Image

    im = Image.open(io.BytesIO(png)).convert("RGB")
    return im.crop((0, max(0, int(y0 * SCALE)), im.width, min(im.height, int(y1 * SCALE))))


def to_png(im) -> bytes:
    out = io.BytesIO()
    im.save(out, format="PNG")
    return out.getvalue()


def omission_band(width: int, text: str):
    """A light band that marks where part of a long page was left out of a composite screenshot."""
    from matplotlib import font_manager
    from PIL import Image, ImageDraw, ImageFont

    h = 30 * SCALE
    band = Image.new("RGB", (width, h), (238, 241, 245))
    d = ImageDraw.Draw(band)
    font = ImageFont.truetype(font_manager.findfont("DejaVu Sans"), 13 * SCALE)
    tw = d.textlength(text, font=font)
    d.text(((width - tw) / 2, h / 2), text, fill=(97, 97, 97), font=font, anchor="lm")
    for y in (0, h - 1):
        d.line([(0, y), (width, y)], fill=(189, 189, 189), width=SCALE)
    return band


def content_columns(im, tol: int = 6, pad: int = 32):
    """Left and right pixel bounds of the non-background content of an image (corner pixel = background)."""
    from PIL import Image, ImageChops

    bg = Image.new("RGB", im.size, im.getpixel((im.width - 1, im.height - 1)))
    box = ImageChops.difference(im, bg).convert("L").point(lambda v: 255 if v > tol else 0).getbbox()
    return (max(0, box[0] - pad), min(im.width, box[2] + pad)) if box else (0, im.width)


def stack(*images):
    from PIL import Image

    w = max(i.width for i in images)
    out = Image.new("RGB", (w, sum(i.height for i in images)), (255, 255, 255))
    y = 0
    for i in images:
        out.paste(i, (0, y))
        y += i.height
    return out


def collapse_sidebar(page) -> bool:
    """Collapse the sidebar with its own button (more room for the tab content); True if collapsed."""
    btn = page.locator('[data-testid="stSidebarCollapseButton"] button')
    if btn.count():
        page.hover('[data-testid="stSidebar"]')
        btn.first.click(force=True)
        wait_idle(page)
    return page.evaluate("() => { const s = document.querySelector('[data-testid=\"stSidebar\"]'); "
                         "return !s || s.getBoundingClientRect().width < 5; }")


def scroll_to_tabs(page) -> None:
    scroll_to(page, max(0.0, scroller_offset(page, TABS_JS) - 6))


def capture_all(page, out: Path) -> List[Path]:
    written: List[Path] = []
    problems: Dict[str, List[str]] = {}

    def done(name: str, data: bytes, sides: str = "lrb") -> None:
        problems[name] = check_page(page)
        written.append(save_png(data, out / name, sides=sides))

    # Overview: the whole app as it opens (sidebar with data source and settings)
    open_tab(page, TABS["overview"])
    done("ui_overview.png", shot_viewport(page), sides="rb")
    if not collapse_sidebar(page):
        print("WARNING sidebar could not be collapsed")

    # Run inspection: tab bar to the location-status table and plan (taller than one viewport: the
    # 12-row priority action list and the results table do not fit 900 px), then the whole tab
    open_tab(page, TABS["run"])
    full, box = shot_full(page, {"tabs": TABS_JS, "next": heading_js("All findings")})
    if box["tabs"] and box["next"]:
        done("ui_run_inspection.png", to_png(clip_rows(full, box["tabs"][0] - 6, box["next"][0] - 6)))
    else:
        scroll_to_tabs(page)
        done("ui_run_inspection.png", shot_viewport(page))
    done("ui_run_inspection_full.png", full)

    # AI agent (offline planner: no key in the environment)
    open_tab(page, TABS["agent"])
    box = page.get_by_role("textbox", name="Request", exact=True)
    box.fill(AGENT_REQUEST)
    box.press("Control+Enter")
    wait_idle(page)
    page.get_by_role("button", name="Ask the agent").click()
    wait_idle(page)
    page.mouse.move(VIEWPORT["width"] - 5, 5)       # no hover / focus ring on the button in the capture
    page.evaluate("() => document.activeElement && document.activeElement.blur()")
    page.wait_for_selector("text=Tool-call trace", timeout=60_000)
    exp = page.locator('[data-testid="stExpander"]', has_text="Tool-call trace").first
    if exp.locator("details").count() and exp.locator("details").get_attribute("open") is None:
        exp.locator("summary").click()
        wait_idle(page)
    full, box = shot_full(page, {"tabs": TABS_JS, "findings": FINDINGS_JS, "trace": TRACE_JS})
    done("ui_agent_full.png", full)
    if all(box.values()):
        top = clip_rows(full, box["tabs"][0] - 6, box["findings"][0] - 10)
        trace = clip_rows(full, box["trace"][0] - 12, box["trace"][1] + 14)
        (l1, r1), (l2, r2) = content_columns(top), content_columns(trace)
        l, r = min(l1, l2), max(r1, r2)
        top, trace = top.crop((l, 0, r, top.height)), trace.crop((l, 0, r, trace.height))
        band = omission_band(r - l, "\u22ef  answer continues: findings table and ranked action list "
                                    "(omitted here)  \u22ef")
        done("ui_agent.png", to_png(stack(top, band, trace)), sides="b")
    else:
        print(f"WARNING agent layout not found ({box}); ui_agent.png is the plain viewport")
        scroll_to_tabs(page)
        done("ui_agent.png", shot_viewport(page))

    for key, name in (("reports", "ui_reports.png"), ("evaluation", "ui_evaluation.png"),
                      ("regulations", "ui_regulations.png")):
        open_tab(page, TABS[key])
        scroll_to_tabs(page)
        done(name, shot_viewport(page))
    for name, p in problems.items():
        if p:
            print(f"WARNING {name}: {'; '.join(p)}")
    return written


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--chrome", default=DEFAULT_CHROME, help="installed Chrome / Chromium executable")
    ap.add_argument("--port", type=int, default=0, help="0 = a free port")
    a = ap.parse_args(argv)
    if not Path(a.chrome).is_file():
        print(f"Chrome not found at {a.chrome}")
        return 2
    from playwright.sync_api import sync_playwright

    port = a.port or free_port()
    log = Path(tempfile.gettempdir()) / f"bimsafe_streamlit_{port}.log"
    proc = start_server(port, log)
    t0 = time.perf_counter()
    try:
        wait_health(port, proc)
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=a.chrome, headless=True,
                                        args=["--no-proxy-server", "--disable-gpu", "--hide-scrollbars",
                                              "--font-render-hinting=none"])
            ctx = browser.new_context(viewport=VIEWPORT, device_scale_factor=SCALE, locale="en-GB",
                                      timezone_id="Asia/Hong_Kong", color_scheme="light")
            page = ctx.new_page()
            page.goto(f"http://127.0.0.1:{port}/", wait_until="domcontentloaded")
            page.wait_for_selector('[role="tab"]', timeout=120_000)
            page.add_style_tag(content=HIDE_CSS)
            wait_idle(page, settle=1.5)
            files = capture_all(page, a.out)
            browser.close()
    finally:
        stop_server(proc)
    for f in files:
        print(f"wrote {f.relative_to(ROOT) if f.is_relative_to(ROOT) else f}")
    print(f"{len(files)} screenshots in {time.perf_counter() - t0:.0f} s (server log: {log})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
