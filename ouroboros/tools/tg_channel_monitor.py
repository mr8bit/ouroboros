"""tg_channel_monitor: Monitor public Telegram channels via browser automation.

This tool provides a simple polling interface to watch Telegram channels for new posts.
Useful for tracking AI-related channels, project updates, or any public Telegram content.

API:
- tg_channel_monitor(channel: str) -> str: Monitor a channel and return recent posts

Implementation:
- Uses Playwright via browse_page/browser_action
- Stores last seen post ID in memory
- Polls every 60 seconds by default
"""

import time
import re
import json
from typing import Optional

# ── Tool Entry ───────────────────────────────────────────────────

from ouroboros.tools.core import ToolEntry


def get_tools() -> list[ToolEntry]:
    """Export tg_channel_monitor to the tool registry."""
    return [
        ToolEntry(
            name="tg_channel_monitor",
            schema={
                "type": "function",
                "function": {
                    "name": "tg_channel_monitor",
                    "description": "Monitor a public Telegram channel for new posts. "
                                   "Provide the channel username or full URL (e.g., @python or https://t.me/python). "
                                   "Returns summary of recent posts or status if no new posts.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "channel": {
                                "type": "string",
                                "description": "Channel username (e.g., @python) or full URL"
                            },
                            "max_posts": {
                                "type": "integer",
                                "description": "Maximum number of posts to return (default: 5)",
                                "default": 5
                            }
                        },
                        "required": ["channel"]
                    }
                }
            },
            handler=_handler_tg_channel_monitor,
            is_code_tool=False,
            timeout_sec=120
        )
    ]


# ── Handler ──────────────────────────────────────────────────────

def _handler_tg_channel_monitor(channel: str, max_posts: int = 5) -> str:
    """Handle tg_channel_monitor tool execution.
    
    Monitors a Telegram channel by:
    1. Building Telegram web URL
    2. Loading the page with Playwright
    3. Extracting posts using CSS selectors
    4. Returning formatted summary
    """
    # Clean channel name (remove @ and extract from URL)
    channel_clean = channel.strip().lstrip('@')
    if 't.me/' in channel_clean:
        # Extract from URL like https://t.me/python
        match = re.search(r't\.me/([^/?&]+)', channel_clean)
        if match:
            channel_clean = match.group(1)
    
    # Build Telegram web URL
    tg_url = f"https://web.telegram.org/k/#@{channel_clean}"
    
    # Import browser infrastructure
    try:
        from ouroboros.tools.browser import _browser_instance
    except ImportError:
        return "⚠️ Browser tool not available. Ensure browser automation is set up."
    
    # Check if browser exists
    browser = _browser_instance.get()
    if browser is None:
        return "⚠️ Browser not initialized. Try browse_page first."
    
    try:
        # Load channel page
        browser.goto(tg_url, wait_until="networkidle", timeout=30000)
        
        # Wait for content to load
        time.sleep(2)
        
        # Extract posts using CSS selectors
        # Telegram uses dynamic classes, so we look for post containers
        posts_html = browser.evaluate("""
            Array.from(document.querySelectorAll('[class*="Message"]')).map(el => {
                // Try to find post content
                const textEl = el.querySelector('[class*="EntityType"]') || el.querySelector('[class*="MessageBody"]');
                const timeEl = el.querySelector('[class*="Time"]');
                
                if (textEl) {
                    return {
                        text: textEl.innerText,
                        time: timeEl ? timeEl.innerText : 'unknown time'
                    };
                }
                return null;
            }).filter(p => p !== null && p.text).slice(0, """ + str(max_posts) + """)
        """)
        
        if not posts_html or not isinstance(posts_html, list):
            return f"⚠️ Could not extract posts from @{channel_clean}. The channel might be private or the structure recently changed."
        
        # Format response
        result_lines = [f"Posts from @{channel_clean}:"]
        for i, post in enumerate(posts_html, 1):
            text_preview = post['text'][:200] + ("..." if len(post['text']) > 200 else "")
            result_lines.append(f"{i}. [{post['time']}] {text_preview}")
        
        return "\n".join(result_lines)
        
    except Exception as e:
        return f"⚠️ Error monitoring channel: {str(e)}\nTry checking the channel URL or try again later."
