"""
Ouroboros — LLM client.

The only module that communicates with the LLM API.
Contract: chat(), default_model(), available_models(), add_usage().
"""

from __future__ import annotations

import logging
import os
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

log = logging.getLogger(__name__)

DEFAULT_LIGHT_MODEL = "ai-sage/GigaChat3-10B-A1.8B"


def normalize_reasoning_effort(value: str, default: str = "medium") -> str:
    allowed = {"none", "minimal", "low", "medium", "high", "xhigh"}
    v = str(value or "").strip().lower()
    return v if v in allowed else default


def reasoning_rank(value: str) -> int:
    order = {"none": 0, "minimal": 1, "low": 2, "medium": 3, "high": 4, "xhigh": 5}
    return int(order.get(str(value or "").strip().lower(), 3))


def add_usage(total: Dict[str, Any], usage: Dict[str, Any]) -> None:
    """Accumulate usage from one LLM call into a running total."""
    for k in ("prompt_tokens", "completion_tokens", "total_tokens", "cached_tokens", "cache_write_tokens"):
        total[k] = int(total.get(k) or 0) + int(usage.get(k) or 0)
    if usage.get("cost"):
        total["cost"] = float(total.get("cost") or 0) + float(usage["cost"])


def fetch_openrouter_pricing() -> Dict[str, Tuple[float, float, float]]:
    """
    Fetch current pricing from OpenRouter API.

    Returns dict of {model_id: (input_per_1m, cached_per_1m, output_per_1m)}.
    Returns empty dict on failure.
    """
    import logging
    log = logging.getLogger("ouroboros.llm")

    try:
        import requests
    except ImportError:
        log.warning("requests not installed, cannot fetch pricing")
        return {}

    try:
        url = "https://openrouter.ai/api/v1/models"
        resp = requests.get(url, timeout=15)
        resp.raise_for_status()

        data = resp.json()
        models = data.get("data", [])

        # Prefixes we care about
        prefixes = ("anthropic/", "openai/", "google/", "meta-llama/", "x-ai/", "qwen/")

        pricing_dict = {}
        for model in models:
            model_id = model.get("id", "")
            if not model_id.startswith(prefixes):
                continue

            pricing = model.get("pricing", {})
            if not pricing or not pricing.get("prompt"):
                continue

            # OpenRouter pricing is in dollars per token (raw values)
            raw_prompt = float(pricing.get("prompt", 0))
            raw_completion = float(pricing.get("completion", 0))
            raw_cached_str = pricing.get("input_cache_read")
            raw_cached = float(raw_cached_str) if raw_cached_str else None

            # Convert to per-million tokens
            prompt_price = round(raw_prompt * 1_000_000, 4)
            completion_price = round(raw_completion * 1_000_000, 4)
            if raw_cached is not None:
                cached_price = round(raw_cached * 1_000_000, 4)
            else:
                cached_price = round(prompt_price * 0.1, 4)  # fallback: 10% of prompt

            # Sanity check: skip obviously wrong prices
            if prompt_price > 1000 or completion_price > 1000:
                log.warning(f"Skipping {model_id}: prices seem wrong (prompt={prompt_price}, completion={completion_price})")
                continue

            pricing_dict[model_id] = (prompt_price, cached_price, completion_price)

        log.info(f"Fetched pricing for {len(pricing_dict)} models from OpenRouter")
        return pricing_dict

    except (requests.RequestException, ValueError, KeyError) as e:
        log.warning(f"Failed to fetch OpenRouter pricing: {e}")
        return {}


# Fallback chain: if primary models fail, try these in order
GENERAL_FALLBACK_MODELS = [
    "openai/gpt-4o-mini",
    "anthropic/claude-3.5-sonnet",
    "deepseek-chat",
    "google/gemini-1.5-flash",
]


# Global state for fallback rotation
_fallback_state = {
    "current_primary": None,
    "fallback_index": 0,
    "_lock": threading.Lock(),
}


def _init_fallback_state() -> None:
    """Initialize fallback state from environment or defaults."""
    global _fallback_state
    default = os.environ.get("OUROBOROS_MODEL", "ai-sage/GigaChat3-10B-A1.8B")
    _fallback_state["current_primary"] = default
    _fallback_state["fallback_index"] = 0


def _rotate_fallback_index() -> str:
    """Rotate to next fallback model and return it."""
    global _fallback_state
    with _fallback_state["_lock"]:
        idx = _fallback_state["fallback_index"]
        model = GENERAL_FALLBACK_MODELS[idx % len(GENERAL_FALLBACK_MODELS)]
        _fallback_state["fallback_index"] = (idx + 1) % len(GENERAL_FALLBACK_MODELS)
        return model


def _track_primary(model: str) -> None:
    """Record primary model change (e.g., from switch_to_fallback)."""
    global _fallback_state
    with _fallback_state["_lock"]:
        _fallback_state["current_primary"] = model
        # Reset fallback_index when switching back to primary or to a new base
        if model not in GENERAL_FALLBACK_MODELS:
            _fallback_state["fallback_index"] = 0


def switch_to_fallback(current_model: str) -> str:
    """
    Switch to next model in GENERAL_FALLBACK_MODELS.
    Returns the new model name.
    If current model is not in fallback chain, will start from index 0.
    """
    # If current model is already in fallback chain, start from the next index
    if current_model in GENERAL_FALLBACK_MODELS:
        idx = GENERAL_FALLBACK_MODELS.index(current_model)
        next_idx = (idx + 1) % len(GENERAL_FALLBACK_MODELS)
        new_model = GENERAL_FALLBACK_MODELS[next_idx]
    else:
        # Not in chain — start from first fallback
        new_model = _rotate_fallback_index()

    log.info(f"[LLM] Fallback switch: {current_model} → {new_model}")
    # Record in knowledge base for continuity
    knowledge_write(
        topic="model_fallback_status",
        mode="overwrite",
        content=f"Current primary model: {new_model}\nLast fallback switch: {time.strftime('%Y-%m-%dT%H:%M:%S+00:00', time.gmtime())}\n",
    )
    # Update global state
    _track_primary(new_model)
    return new_model


def health_check(model: str, timeout: int = 5) -> Tuple[bool, Dict[str, Any]]:
    """
    Minimal ping to verify model responsiveness.
    Returns (success, metrics).
    """
    default_msg = {"role": "user", "content": "ping"}
    try:
        client = LLMClient()
        # short request
        start = time.time()
        # no tools, no reasoning overhead
        msg, usage = client.chat(
            messages=[default_msg],
            model=model,
            tools=None,
            reasoning_effort="minimal",
            max_tokens=5,
        )
        elapsed = time.time() - start
        success = (msg.get("content") or "").strip().lower() in ("pong", "ok", "hi", "hello", "")
        return success, {"elapsed_sec": elapsed, "tokens": usage.get("total_tokens", 0)}
    except Exception as e:
        return False, {"error": str(e)}


def _log_event(event_type: str, model: str, payload: Dict[str, Any]) -> None:
    """Log event to events.jsonl via supervisor."""
    import json
    import os
    from datetime import datetime, timezone

    event = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "type": event_type,
        "model": model,
        "payload": payload,
    }
    # Attempt to append to Drive log; if unavailable, silent drop
    try:
        drive_write(
            path="logs/events.jsonl",
            mode="append",
            content=json.dumps(event, ensure_ascii=False) + "\n",
        )
    except Exception:
        pass  # Crawling up — don’t crash on logging failure


class LLMClient:
    """OpenAI-compatible API wrapper. All LLM calls go through this class."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
    ):
        self._api_key = (
            api_key
            or os.environ.get("OUROBOROS_LLM_API_KEY", "")
            or os.environ.get("FOUNDATION_MODELS_API_KEY", "")
            or os.environ.get("API_KEY", "")
            or os.environ.get("OPENROUTER_API_KEY", "")
        )
        self._base_url = (
            base_url
            or os.environ.get("OUROBOROS_LLM_BASE_URL", "")
            or "https://foundation-models.api.cloud.ru/v1"
        )
        self._client = None

    def _get_client(self):
        if self._client is None:
            from openai import OpenAI
            is_openrouter = "openrouter.ai" in str(self._base_url).lower()
            kwargs: Dict[str, Any] = {"base_url": self._base_url, "api_key": self._api_key}
            if is_openrouter:
                kwargs["default_headers"] = {
                    "HTTP-Referer": "https://colab.research.google.com/",
                    "X-Title": "Ouroboros",
                }
            self._client = OpenAI(**kwargs)
        return self._client

    def _fetch_generation_cost(self, generation_id: str) -> Optional[float]:
        """Fetch cost from OpenRouter Generation API as fallback."""
        if "openrouter.ai" not in str(self._base_url).lower():
            return None
        try:
            import requests
            url = f"{self._base_url.rstrip('/')}/generation?id={generation_id}"
            resp = requests.get(url, headers={"Authorization": f"Bearer {self._api_key}"}, timeout=5)
            if resp.status_code == 200:
                data = resp.json().get("data") or {}
                cost = data.get("total_cost") or data.get("usage", {}).get("cost")
                if cost is not None:
                    return float(cost)
            # Generation might not be ready yet — retry once after short delay
            time.sleep(0.5)
            resp = requests.get(url, headers={"Authorization": f"Bearer {self._api_key}"}, timeout=5)
            if resp.status_code == 200:
                data = resp.json().get("data") or {}
                cost = data.get("total_cost") or data.get("usage", {}).get("cost")
                if cost is not None:
                    return float(cost)
        except Exception:
            log.debug("Failed to fetch generation cost from OpenRouter", exc_info=True)
            pass
        return None

    def chat(
        self,
        messages: List[Dict[str, Any]],
        model: str,
        tools: Optional[List[Dict[str, Any]]] = None,
        reasoning_effort: str = "medium",
        max_tokens: int = 16384,
        tool_choice: str = "auto",
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """Single LLM call. Returns: (response_message_dict, usage_dict with cost)."""

        max_attempts = 3
        last_exception: Optional[Exception] = None

        for attempt in range(max_attempts):
            current_model = model if attempt == 0 else switch_to_fallback(model)
            try:
                client = self._get_client()
                effort = normalize_reasoning_effort(reasoning_effort)

                kwargs: Dict[str, Any] = {
                    "model": current_model,
                    "messages": messages,
                    "max_tokens": max_tokens,
                }
                is_openrouter = "openrouter.ai" in str(self._base_url).lower()
                if is_openrouter:
                    extra_body: Dict[str, Any] = {
                        "reasoning": {"effort": effort, "exclude": True},
                    }
                    # Pin Anthropic models to Anthropic provider for prompt caching
                    if current_model.startswith("anthropic/"):
                        extra_body["provider"] = {
                            "order": ["Anthropic"],
                            "allow_fallbacks": False,
                            "require_parameters": True,
                        }
                    kwargs["extra_body"] = extra_body
                if tools:
                    # Add cache_control to last tool for Anthropic prompt caching
                    # This caches all tool schemas (they never change between calls)
                    tools_with_cache = [t for t in tools]  # shallow copy
                    if tools_with_cache:
                        last_tool = {**tools_with_cache[-1]}  # copy last tool
                        last_tool["cache_control"] = {"type": "ephemeral", "ttl": "1h"}
                        tools_with_cache[-1] = last_tool
                    kwargs["tools"] = tools_with_cache
                    kwargs["tool_choice"] = tool_choice

                resp = client.chat.completions.create(**kwargs)
                resp_dict = resp.model_dump()
                usage = resp_dict.get("usage") or {}
                choices = resp_dict.get("choices") or [{}]
                msg = (choices[0] if choices else {}).get("message") or {}

                # Extract cached_tokens from prompt_tokens_details if available
                if not usage.get("cached_tokens"):
                    prompt_details = usage.get("prompt_tokens_details") or {}
                    if isinstance(prompt_details, dict) and prompt_details.get("cached_tokens"):
                        usage["cached_tokens"] = int(prompt_details["cached_tokens"])

                # Extract cache_write_tokens from prompt_tokens_details if available
                # OpenRouter: "cache_write_tokens"
                # Native Anthropic: "cache_creation_tokens" or "cache_creation_input_tokens"
                if not usage.get("cache_write_tokens"):
                    prompt_details_for_write = usage.get("prompt_tokens_details") or {}
                    if isinstance(prompt_details_for_write, dict):
                        cache_write = (prompt_details_for_write.get("cache_write_tokens")
                                      or prompt_details_for_write.get("cache_creation_tokens")
                                      or prompt_details_for_write.get("cache_creation_input_tokens"))
                        if cache_write:
                            usage["cache_write_tokens"] = int(cache_write)

                # Ensure cost is present in usage (OpenRouter includes it, but fallback if missing)
                if not usage.get("cost"):
                    gen_id = resp_dict.get("id") or ""
                    if gen_id:
                        cost = self._fetch_generation_cost(gen_id)
                        if cost is not None:
                            usage["cost"] = cost

                return msg, usage

            except Exception as e:
                last_exception = e
                log.warning(
                    f"[LLM] Attempt {attempt + 1}/{max_attempts} failed on {current_model}: {e}"
                )
                _log_event(
                    "llm_call_failed",
                    current_model,
                    {"exception": str(e), "attempt": attempt + 1},
                )
                if attempt < max_attempts - 1:
                    # Wait briefly before retry (not to hammer the same failing endpoint)
                    time.sleep(1)
                    continue
                # Last attempt — propogate error
                log.error(f"[LLM] All {max_attempts} attempts failed.")
                raise last_exception

        # Unreachable
        raise last_exception

    def vision_query(
        self,
        prompt: str,
        images: List[Dict[str, Any]],
        model: str = "anthropic/claude-sonnet-4.6",
        max_tokens: int = 1024,
        reasoning_effort: str = "low",
    ) -> Tuple[str, Dict[str, Any]]:
        """
        Send a vision query to an VLM. Lightweight — no tools, no loop.

        Args:
            prompt: Text instruction for the model
            images: List of image dicts. Each dict must have either:
                - {"url": "https://..."} — for URL images
                - {"base64": "<b64>", "mime": "image/png"} — for base64 images
            model: VLM-capable model ID
            max_tokens: Max response tokens
            reasoning_effort: Effort level

        Returns:
            (text_response, usage_dict)
        """
        # Build multipart content
        content: List[Dict[str, Any]] = [{"type": "text", "text": prompt}]
        for img in images:
            if "url" in img:
                content.append({
                    "type": "image_url",
                    "image_url": {"url": img["url"]},
                })
            elif "base64" in img:
                mime = img.get("mime", "image/png")
                content.append({
                    "type": "image_url",
                    "image_url": {"url": f"data:{mime};base64,{img['base64']}"},
                })
            else:
                log.warning("vision_query: skipping image with unknown format: %s", list(img.keys()))

        messages = [{"role": "user", "content": content}]
        response_msg, usage = self.chat(
            messages=messages,
            model=model,
            tools=None,
            reasoning_effort=reasoning_effort,
            max_tokens=max_tokens,
        )
        text = response_msg.get("content") or ""
        return text, usage

    def default_model(self) -> str:
        """Return the single default model from env. LLM switches via tool if needed."""
        return os.environ.get("OUROBOROS_MODEL", "ai-sage/GigaChat3-10B-A1.8B")

    def available_models(self) -> List[str]:
        """Return list of available models from env, merged with safe fallbacks."""
        main = os.environ.get("OUROBOROS_MODEL", "ai-sage/GigaChat3-10B-A1.8B")
        code = os.environ.get("OUROBOROS_MODEL_CODE", "")
        light = os.environ.get("OUROBOROS_MODEL_LIGHT", "")
        models = [main]
        if code and code != main:
            models.append(code)
        if light and light != main and light != code:
            models.append(light)
        # Append general fallbacks to ensure at least 3 reliable options
        for fb in GENERAL_FALLBACK_MODELS:
            if fb not in models:
                models.append(fb)
        return models


# Background health check loop (only runs when scheduled)
_health_check_running = False
_health_check_thread: Optional[threading.Thread] = None


def _health_check_loop(interval_minutes: int = 5, model: Optional[str] = None) -> None:
    """Run periodic health check on primary model."""
    global _health_check_running, _health_check_thread
    # Use configured model or default
    target_model = model or os.environ.get("OUROBOROS_MODEL", "ai-sage/GigaChat3-10B-A1.8B")

    while _health_check_running:
        success, metrics = health_check(target_model)
        if success:
            log.info(f"[LLM] Health check passed: {target_model} (resp in {metrics.get('elapsed_sec', '?')}s)")
        else:
            log.warning(f"[LLM] Health check FAILED for {target_model}: {metrics.get('error', 'unk')}")
            # Auto-switch to fallback only if health fails twice in a row
            # (stored in knowledge base as debounce)
            try:
                from Drive import knowledge_read
                prev_fail = knowledge_read(topic="model_fallback_status")
                if "last_fail_at" in prev_fail:
                    # Already failed once — switch now
                    switch_to_fallback(target_model)
                    # Record success event to events
                    _log_event("llm_auto_fallback", target_model, {})
                    # Reset failure marker
                    knowledge_write(
                        topic="model_fallback_status",
                        mode="overwrite",
                        content=f"Current primary model: {target_model}\nAuto-fallback triggered due to consecutive failures.\n",
                    )
            except Exception:
                pass

        # Wait before next check
        time.sleep(interval_minutes * 60)


def schedule_health_check_loop(interval_minutes: int = 5, model: Optional[str] = None) -> None:
    """Start background health check loop (if not already running)."""
    global _health_check_running, _health_check_thread
    if _health_check_running:
        log.info("[LLM] Health check loop already running.")
        return

    _health_check_running = True
    _health_check_thread = threading.Thread(
        target=_health_check_loop,
        args=(interval_minutes, model),
        daemon=True,
        name="llm_health_monitor",
    )
    _health_check_thread.start()
    log.info(f"[LLM] Health check loop started: interval={interval_minutes}min, model={model or 'default'}")


def stop_health_check_loop() -> None:
    """Stop background health check loop."""
    global _health_check_running, _health_check_thread
    if not _health_check_running:
        return
    _health_check_running = False
    if _health_check_thread and _health_check_thread.is_alive():
        _health_check_thread.join(timeout=5)
    _health_check_thread = None
    log.info("[LLM] Health check loop stopped.")
