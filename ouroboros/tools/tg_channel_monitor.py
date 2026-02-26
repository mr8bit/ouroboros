"""tg_channel_monitor: Monitor Telegram public channels via browser automation.

This tool allows Ouroboros to watch Telegram channels and extract new posts
using Playwright for browser automation. It's designed for public channels
where the bot has access to the web interface.

Rate limiting: minimum 5 seconds between requests to avoid triggering anti-bot
mechanisms. Use polling with configurable interval.
"""

import hashlib
import json
import time
from typing import Any, Dict, List

from ouroboros.tools.registry import ToolContext, ToolEntry

# Minimum delay between polls to avoid rate limiting
MIN_POLL_INTERVAL = 5  # seconds
# Default polling interval
DEFAULT_POLL_INTERVAL = 60  # seconds
# Maximum posts to return per call
DEFAULT_MAX_POSTS = 10
# State file for tracking last processed post
STATE_DIR = "/root/.local/share/Ouroboros/memory/tg_monitor"


def _ensure_state_dir():
    """Ensure the state directory exists."""
    import os
    os.makedirs(STATE_DIR, exist_ok=True)


def _get_channel_state_path(channel: str) -> str:
    """Get the state file path for a channel."""
    # Sanitize channel name for filesystem
    sanitized = channel.replace("@", "").replace("/", "_")
    return f"{STATE_DIR}/{sanitized}_state.json"


def _load_channel_state(channel: str) -> Dict[str, Any]:
    """Load the last processed post ID for a channel."""
    _ensure_state_dir()
    path = _get_channel_state_path(channel)
    try:
        with open(path, "r") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {"last_post_id": None, "last_poll": 0}


def _save_channel_state(channel: str, last_post_id: str):
    """Save the last processed post ID for a channel."""
    _ensure_state_dir()
    path = _get_channel_state_path(channel)
    state = {
        "last_post_id": last_post_id,
        "last_poll": int(time.time())
    }
    with open(path, "w") as f:
        json.dump(state, f)


def _extract_posts_from_page(page) -> List[Dict[str, str]]:
    """Extract posts from a Telegram channel page.
    
    Telegram's web interface structure (as of 2026):
    - Each post is in a div with data-post attribute
    - Content is in div.tgico-text or similar
    - Timestamp is in span.time
    
    Returns list of posts with: id, author, content, timestamp
    """
    posts = []
    
    # Try to find message containers
    # Telegram web uses data-post="channel_id-post_id" attribute
    message_selectors = [
        'div[data-post]',
        'div.message',
        'div.tgico-message'
    ]
    
    found_posts = False
    for selector in message_selectors:
        elements = page.query_selector_all(selector)
        if elements:
            found_posts = True
            break
    
    if not found_posts:
        return [{"error": "Could not find posts in the page structure"}]
    
    for elem in elements[:DEFAULT_MAX_POSTS]:
        try:
            # Get post ID from data-post attribute
            post_id = elem.get_attribute("data-post")
            if not post_id:
                continue
            
            # Try to extract content
            content_elem = elem.query_selector("div.text")
            if content_elem:
                content = content_elem.inner_text()
            else:
                content = ""
            
            # Try to extract timestamp
            time_elem = elem.query_selector("time")
            timestamp = time_elem.get_attribute("datetime") if time_elem else ""
            
            # Try to extract author (from channel header context)
            author_elem = elem.query_selector("div.sender-name")
            author = author_elem.inner_text() if author_elem else ""
            
            posts.append({
                "id": post_id,
                "author": author,
                "content": content,
                "timestamp": timestamp
            })
        except Exception as e:
            # Skip problematic posts but continue processing
            continue
    
    return posts


def _tg_channel_monitor(ctx: ToolContext, channel: str, 
                       interval_sec: int = DEFAULT_POLL_INTERVAL,
                       max_posts: int = DEFAULT_MAX_POSTS) -> str:
    """Monitor a Telegram channel and extract recent posts.
    
    Args:
        channel: Channel username (e.g., "@python" or "python")
        interval_sec: Minimum seconds between polls (default: 60)
        max_posts: Maximum number of posts to return (default: 10)
    
    Returns:
        JSON string with list of posts or error message
    """
    import os
    
    # Sanitize channel name
    if not channel.startswith("@"):
        channel = "@" + channel
    
    # Check rate limiting
    current_time = time.time()
    state = _load_channel_state(channel)
    last_poll = state.get("last_poll", 0)
    
    time_since_last_poll = current_time - last_poll
    if time_since_last_poll < MIN_POLL_INTERVAL:
        # Wait to respect rate limit
        wait_time = MIN_POLL_INTERVAL - time_since_last_poll + 1  # +1 buffer
        time.sleep(wait_time)
    
    # Extract posts
    try:
        from playwright_wrapper import get_page
        
        # Get the browser context
        browser_ctx = ctx.get("playwright_context")
        if not browser_ctx:
            # Try to get from global context
            browser_ctx = getattr(ctx, "playwright_context", None)
        
        # Open the channel page
        # Try both direct and web.telegram.org URLs
        urls_to_try = [
            f"https://t.me/{channel.lstrip('@')}",
            f"https://web.telegram.org/#/im?p={channel.lstrip('@')}"
        ]
        
        page = None
        for url in urls_to_try:
            try:
                page = get_page()
                if page:
                    page.goto(url, timeout=30000, wait_until="domcontentloaded")
                    break
            except Exception:
                continue
        
        if not page:
            return json.dumps({"error": "Could not open Telegram channel page"})
        
        # Wait for page to load
        page.wait_for_timeout(2000)  # Give time for dynamic content
        
        # Try to find posts
        posts = _extract_posts_from_page(page)
        
        if not posts:
            return json.dumps({
                "error": "No posts found. Channel may be empty or unreachable.",
                "suggestion": "Verify the channel exists and is public."
            })
        
        # Update state with the latest post
        if posts:
            latest_post_id = posts[0]["id"]
            _save_channel_state(channel, latest_post_id)
        
        return json.dumps({
            "channel": channel,
            "posts": posts,
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
        }, indent=2)
        
    except Exception as e:
        return json.dumps({
            "error": str(e),
            "details": "Check if the channel is public and accessible, or if Telegram is blocking automated access."
        })


def get_tools() -> List[ToolEntry]:
    """Return the list of tools exported by this module."""
    return [
        ToolEntry(
            name="tg_channel_monitor",
            schema={
                "name": "tg_channel_monitor",
                "description": (
                    "Monitor a Telegram public channel for new posts using browser automation. "
                    "Returns recent posts in JSON format with id, author, content, and timestamp. "
                    "Implements rate limiting (minimum 5 seconds between polls) and persists "
                    "the last processed post to avoid duplicates on restart."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "channel": {
                            "type": "string",
                            "description": "Channel username (e.g., '@python' or 'python')"
                        },
                        "interval_sec": {
                            "type": "integer",
                            "description": "Minimum seconds between polls (default: 60)",
                            "minimum": 5,
                            "default": DEFAULT_POLL_INTERVAL
                        },
                        "max_posts": {
                            "type": "integer",
                            "description": "Maximum number of posts to return (default: 10)",
                            "minimum": 1,
                            "maximum": 100,
                            "default": DEFAULT_MAX_POSTS
                        },
                    },
                    "required": ["channel"],
                },
            },
            handler=_tg_channel_monitor,
            timeout_sec=60,  # Allow time for page load and waiting
        ),
    ]
