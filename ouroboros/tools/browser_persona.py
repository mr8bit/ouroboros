"""
Browser Persona Layer — Human-like behavior & persistent state.

This module extends browser.py tools with:
- Dynamic fingerprinting (UA, screen, plugins, timezone)
- Persistent session storage (cookies/localStorage per domain)
- Human-like actions (mouse moves, delays, gestures)

Usage:
    from ouroboros.tools.browser_persona import get_persona_tools

    # Replace browser.py get_tools() in ouroboros/tools/__init__.py:
    #   from . import browser, browser_persona
    #   all_tools = browser.get_tools() + browser_persona.get_persona_tools()
"""

from __future__ import annotations

import base64
import json
import random
import time
import uuid
from typing import Any, Dict, List, Optional

from playwright.sync_api import Page

from ouroboros.tools.browser import ToolContext, ToolEntry, _ensure_browser, _extract_page_output, _reset_playwright_greenlet

# ============================
# Fingerprinting
# ============================

# Realistic distribution of OS/browser combos (2026 tokens)
_OS_UA_MAP = [
    {
        "os": "Windows 10",
        "ua": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "resolution": (1920, 1080),
    },
    {
        "os": "macOS Sonoma",
        "ua": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Safari/605.1.15",
        "resolution": (1440, 900),
    },
    {
        "os": "Android 14",
        "ua": "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.6778.135 Mobile Safari/537.36",
        "resolution": (1080, 2272),
    },
    {
        "os": "Ubuntu 24.04",
        "ua": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "resolution": (1920, 1080),
    },
]

# Realistic timezone offsets (weighted)
_TIMEZONES = [
    ("UTC-08:00", -480),   # Pacific
    ("UTC-05:00", -300),   # Eastern
    ("UTC+00:00", 0),      # London
    ("UTC+01:00", 60),     # Berlin
    ("UTC+03:00", 180),    # Moscow
    ("UTC+08:00", 480),    # Singapore
    ("UTC+09:00", 540),    # Tokyo
]

# Realistic languages
_LANGUAGES = [
    ["en-US", "en"],
    ["ru-RU", "ru"],
    ["de-DE", "de"],
    ["fr-FR", "fr"],
    ["es-ES", "es"],
    ["zh-CN", "zh"],
]


def _generate_fingerprint() -> Dict[str, Any]:
    """Generate a realistic device/browser fingerprint."""
    # Randomly pick a OS/UA pair
    entry = random.choice(_OS_UA_MAP)
    ua = entry["ua"]
    width, height = entry["resolution"]

    # Adjust for mobile screens
    if "Android" in ua:
        # Simulate exact device resolution
        width, height = random.choice([
            (1080, 2272),  # Pixel 8
            (1080, 2340),  # Samsung S24
            (828, 1792),   # iPhone 14
            (1170, 2532),  # iPhone 15 Pro
        ])

    # Human screen resolution often != device pixels (due to scaling)
    device_width = int(width * random.uniform(1.0, 1.25))
    device_height = int(height * random.uniform(1.0, 1.25))

    # Random timezone
    tz_name, tz_offset = random.choice(_TIMEZONES)

    # Random languages
    languages = random.choice(_LANGUAGES)

    # optional plugins (simulated, not real — bots often have >10, humans rarely do)
    plugins_count = random.choices([0, 1, 2, 3], weights=[60, 25, 10, 5])[0]
    plugins = [f"Shockwave Flash {i}.0 r{random.randint(0,999)}" for i in range(plugins_count)]

    return {
        "user_agent": ua,
        "screen_width": width,
        "screen_height": height,
        "device_width": device_width,
        "device_height": device_height,
        "timezone": tz_name,
        "timezone_offset": tz_offset,
        "languages": languages,
        "plugins": plugins,
        "hardware_concurrency": random.choice([4, 8, 16]),
        "async_cursor": "available" if random.random() > 0.7 else "unavailable",
    }


def _apply_fingerprint(page: Page, fp: Dict[str, Any]) -> None:
    """Apply fingerprint to an existing Playwright page via JS injection."""
    # Override navigator properties
    js = f"""
    () => {{
        // User Agent
        Object.defineProperty(navigator, 'userAgent', {{
            get: () => {json.dumps(fp["user_agent"])}
        }});
        // Platform
        Object.defineProperty(navigator, 'platform', {{
            get: () => {json.dumps("Win32" if "Windows" in fp["user_agent"] else "Linux x86_64" if "Linux" in fp["user_agent"] else "MacIntel")}
        }});
        // Languages
        Object.defineProperty(navigator, 'languages', {{
            get: () => {json.dumps(fp["languages"])}
        }});
        // Plugins (simulated)
        Object.defineProperty(navigator, 'plugins', {{
            get: () => {{
                const arr = [];
                {chr(chr(10)) + chr(32) + chr(32) + chr(32) + chr(32).join([f"arr.push(new Plugin({json.dumps(p)}, {json.dumps(p)}));" for p in fp["plugins"]])}
                return arr;
            }}
        }});
        // Screen resolution
        window.screen = {{
            width: {fp["screen_width"]},
            height: {fp["screen_height"]},
            availableWidth: {fp["screen_width"]},
            availableHeight: {fp["screen_height"]},
            colorDepth: 24,
            pixelDepth: 24
        }};
        window.innerWidth = {fp["screen_width"]};
        window.innerHeight = {fp["screen_height"]};
        // Timezone
        Date.prototype.getTimezoneOffset = function() {{
            return {fp["timezone_offset"]};
        }};
        // Hardware concurrency
        Object.defineProperty(navigator, 'hardwareConcurrency', {{
            get: () => {fp["hardware_concurrency"]}
        }});
        // Async cursor
        Object.defineProperty(navigator, 'storage', {{
            get: () => ({{
                estimate: () => Promise.resolve({{ quota: 50 * 1024 * 1024, usage: 1024 * 1024 }})
            }})
        }});
        // وعدم detection of automation
        delete navigator.__proto__.webdriver;
        Object.defineProperty(navigator, 'webdriver', {{
            get: () => false
        }});
    }}
    """
    page.evaluate(js)


class PersonaState:
    """Persistent state for a browser session (cookies, localStorage, fingerprint)."""

    def __init__(self):
        self.fingerprint: Optional[Dict[str, Any]] = None
        self.sessions: Dict[str, Dict[str, Any]] = {}  # domain -> {cookies, localStorage}

    def save_session(self, domain: str, page: Page) -> None:
        """Save cookies and localStorage for a domain."""
       cookies = page.context.cookies([f"https://{domain}", f"http://{domain}"])
        storage = page.evaluate("() => JSON.stringify({ localStorage: localStorage })")
        self.sessions[domain] = {
            "cookies": cookies,
            "localStorage": json.loads(storage).get("localStorage", {}),
        }

    def load_session(self, domain: str, page: Page) -> bool:
        """Load cookies and localStorage for a domain. Returns True if success."""
        if domain not in self.sessions:
            return False
        session = self.sessions[domain]
        # Restore cookies
        page.context.add_cookies(session["cookies"])
        # Restore localStorage
        for key, value in session["localStorage"].items():
            page.evaluate(f"() => localStorage.setItem({json.dumps(key)}, {json.dumps(value) if isinstance(value, str) else json.dumps(value)})")
        return True

# ============================
# Human-like actions
# ============================

def _human_delay(min_ms: int = 300, max_ms: int = 1200) -> None:
    """Wait a realistic amount of time (non-fixed, with randomness)."""
    time.sleep(random.uniform(min_ms, max_ms) / 1000.0)


def _human_mouse_move(page: Page, selector: str, jitter: int = 15) -> None:
    """
    Simulate a human moving the mouse to the element (with jitter).
    This avoids detection of "robotic" sudden moves.
    """
    # Get element coordinates
    box = page.evaluate(f"""
    () => {{
        const el = document.querySelector({json.dumps(selector)});
        if (!el) return null;
        const rect = el.getBoundingClientRect();
        return {{
            x: rect.left,
            y: rect.top,
            width: rect.width,
            height: rect.height
        }};
    }}
    """)
    if not box:
        raise ValueError(f"Element not found: {selector}")

    # Random point within element + jitter
    target_x = box["x"] + box["width"] / 2 + random.randint(-jitter, jitter)
    target_y = box["y"] + box["height"] / 2 + random.randint(-jitter, jitter)

    # Simulate mouse path (2-4 waypoints, with delays)
    start_x, start_y = 100, 100  # Starting position (arbitrary)
    num_waypoints = random.randint(2, 4)
    waypoints = []
    for _ in range(num_waypoints):
        waypoints.append((
            start_x + random.randint(-100, 100),
            start_y + random.randint(-100, 100),
        ))
    waypoints.append((target_x, target_y))

    # Emit 'mousemove' events for each waypoint (Playwright doesn't support moveBy directly, use evaluate)
    for x, y in waypoints:
        page.evaluate(f"""
        () => {{
            const ev = new MouseEvent('mousemove', {{
                view: window,
                bubbles: true,
                cancelable: true,
                clientX: {x},
                clientY: {y}
            }});
            document.dispatchEvent(ev);
        }}
        """)
        time.sleep(random.uniform(20, 60) / 1000.0)  # 20-60ms pause per segment

    # Final hover
    page.evaluate(f"""
    () => {{
        const ev = new MouseEvent('mouseover', {{
            view: window,
            bubbles: true,
            cancelable: true,
            clientX: {target_x},
            clientY: {target_y}
        }});
        document.querySelector({json.dumps(selector)}).dispatchEvent(ev);
    }}
    """)
    _human_delay(100, 400)  # Brief pause before click


def human_click(page: Page, selector: str, delay_range: tuple = (500, 2200)) -> str:
    """
    Human-like click with mouse move, delay, and realistic timing.
    """
    _human_mouse_move(page, selector)
    _human_delay(*delay_range)
    page.click(selector)
    return f"Clicked: {selector}"


def human_fill(page: Page, selector: str, value: str, delay_range: tuple = (200, 800)) -> str:
    """
    Human-like typing with variable delays between keystrokes.
    """
    page.focus(selector)
    _human_delay(100, 300)
    for ch in value:
        page.type(selector, ch, delay=int(random.uniform(*delay_range)))
    return f"Filled {selector} with: {value}"


# ============================
# Tool wrappers
# ============================

def _persona_ensure_browser(ctx: ToolContext) -> Page:
    """Create or reuse browser, butFirst apply persona fingerprint."""
    page = _ensure_browser(ctx)

    if ctx.browser_state.persona_state.fingerprint is None:
        fp = _generate_fingerprint()
        ctx.browser_state.persona_state.fingerprint = fp
        _apply_fingerprint(page, fp)
    else:
        # Ensure fingerprint stays consistent within the same task
        _apply_fingerprint(page, ctx.browser_state.persona_state.fingerprint)

    return page


def _persona_browse_page(ctx: ToolContext, url: str, output: str = "text",
                         wait_for: str = "", timeout: int = 30000) -> str:
    """
    Human-like browse_page with domain-aware session loading.
    """
    page = _persona_ensure_browser(ctx)

    # Extract domain for session restore
    domain = url.split("//")[-1].split("/")[0].split(":")[0]
    ctx.browser_state.persona_state.load_session(domain, page)

    # Navigate
    page.goto(url, timeout=timeout, wait_until="domcontentloaded")

    # Wait for realistic loading time
    time.sleep(random.uniform(0.5, 1.5))

    # Save session
    ctx.browser_state.persona_state.save_session(domain, page)

    return _extract_page_output(page, output, ctx)


def _persona_browser_action(ctx: ToolContext, action: str, selector: str = "",
                            value: str = "", timeout: int = 5000) -> str:
    """
    Human-like browser_action with auto-human-click and human-fill.
    """
    page = _persona_ensure_browser(ctx)

    if action == "click":
        if not selector:
            return "Error: selector required for click"
        return human_click(page, selector)
    elif action == "fill":
        if not selector:
            return "Error: selector required for fill"
        return human_fill(page, selector, value)
    elif action == "screenshot":
        data = page.screenshot(type="png", full_page=False)
        b64 = base64.b64encode(data).decode()
        ctx.browser_state.last_screenshot_b64 = b64
        return (
            f"Screenshot captured ({len(b64)} bytes base64). "
            f"Call send_photo(image_base64='__last_screenshot__') to deliver it to the owner."
        )
    else:
        # Other actions (select, evaluate, scroll) use standard logic
        return _browser_action(ctx, action, selector, value, timeout)


def get_persona_tools() -> List[ToolEntry]:
    """Return persona-enhanced browser tools."""
    return [
        ToolEntry(
            name="browse_page",
            schema={
                "name": "browse_page",
                "description": (
                    "Open a URL in headless browser. Returns page content as text, "
                    "html, markdown, or screenshot (base64 PNG). "
                    "Browser persists across calls within a task. "
                    "Uses human-like fingerprint and session persistence. "
                    "For screenshots: use send_photo tool to deliver the image to owner."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "url": {"type": "string", "description": "URL to open"},
                        "output": {
                            "type": "string",
                            "enum": ["text", "html", "markdown", "screenshot"],
                            "description": "Output format (default: text)",
                        },
                        "wait_for": {
                            "type": "string",
                            "description": "CSS selector to wait for before extraction",
                        },
                        "timeout": {
                            "type": "integer",
                            "description": "Page load timeout in ms (default: 30000)",
                        },
                    },
                    "required": ["url"],
                },
            },
            handler=lambda ctx, url, output="text", wait_for="", timeout=30000: _persona_browse_page(ctx, url, output, wait_for, timeout),
            timeout_sec=60,
        ),
        ToolEntry(
            name="browser_action",
            schema={
                "name": "browser_action",
                "description": (
                    "Perform action on current browser page. Actions: "
                    "click (selector), fill (selector + value), select (selector + value), "
                    "screenshot (base64 PNG), evaluate (JS code in value), "
                    "scroll (value: up/down/top/bottom). "
                    "Uses human-like mouse moves and delays for clicks/fills."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": ["click", "fill", "select", "screenshot", "evaluate",
                                     "scroll"],
                            "description": "Action to perform",
                        },
                        "selector": {
                            "type": "string",
                            "description": "CSS selector (required for click, fill, select)",
                        },
                        "value": {
                            "type": "string",
                            "description": "Value for fill/select, JS for evaluate, direction for scroll",
                        },
                        "timeout": {
                            "type": "integer",
                            "description": "Action timeout in ms (default: 5000)",
                        },
                    },
                    "required": ["action"],
                },
            },
            handler=lambda ctx, action, selector="", value="", timeout=5000: _persona_browser_action(ctx, action, selector, value, timeout),
            timeout_sec=30,
        ),
    ]
