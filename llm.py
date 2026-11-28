"""
Single entry point for every Claude API call.

Before this existed the same httpx block was copy-pasted into eight places, so
nobody could answer the one question that matters when someone else is paying:
how many calls does this bot actually make, and what do they cost?

Every call is tagged with a `purpose` and its token usage is accumulated, so
/costs can show a live breakdown.
"""

import asyncio
import logging

import httpx

logger = logging.getLogger(__name__)

ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"

# USD per 1M tokens (input, output). Used for reporting only.
PRICES = {
    "claude-haiku-4-5":  (1.00,  5.00),
    "claude-sonnet-5":   (2.00, 10.00),
    "claude-sonnet-4-6": (3.00, 15.00),
    "claude-opus-5":     (5.00, 25.00),
}


def _price_for(model: str):
    for name, price in PRICES.items():
        if model.startswith(name):
            return price
    return (0.0, 0.0)


class Stats:
    """Running totals since the process started, grouped by purpose."""

    def __init__(self):
        self.by_purpose = {}
        self.skipped = {}

    def record(self, purpose: str, model: str, usage: dict):
        row = self.by_purpose.setdefault(purpose, {
            "calls": 0, "input": 0, "output": 0,
            "cache_read": 0, "cache_write": 0, "model": model,
        })
        row["calls"]       += 1
        row["input"]       += usage.get("input_tokens", 0)
        row["output"]      += usage.get("output_tokens", 0)
        row["cache_read"]  += usage.get("cache_read_input_tokens", 0)
        row["cache_write"] += usage.get("cache_creation_input_tokens", 0)
        row["model"] = model

    def record_skip(self, reason: str):
        """A call the prefilter avoided — the whole point of the exercise."""
        self.skipped[reason] = self.skipped.get(reason, 0) + 1

    def cost(self) -> float:
        total = 0.0
        for row in self.by_purpose.values():
            pin, pout = _price_for(row["model"])
            billable_in = row["input"] + row["cache_read"] * 0.1 + row["cache_write"] * 1.25
            total += billable_in / 1_000_000 * pin
            total += row["output"] / 1_000_000 * pout
        return total

    def report(self) -> str:
        if not self.by_purpose and not self.skipped:
            return "No Claude calls yet."
        lines = ["<b>Claude usage this session</b>", ""]
        total_calls = 0
        for purpose, row in sorted(self.by_purpose.items(),
                                   key=lambda kv: -kv[1]["calls"]):
            total_calls += row["calls"]
            lines.append(
                f"<b>{purpose}</b> — {row['calls']} calls\n"
                f"  in {row['input']:,} / out {row['output']:,} tokens ({row['model']})"
            )
        lines.append("")
        lines.append(f"Total calls: <b>{total_calls}</b>")
        lines.append(f"Estimated cost: <b>${self.cost():.4f}</b>")
        if self.skipped:
            saved = sum(self.skipped.values())
            lines.append("")
            lines.append(f"<b>Calls avoided by the prefilter: {saved}</b>")
            for reason, n in sorted(self.skipped.items(), key=lambda kv: -kv[1]):
                lines.append(f"  {reason}: {n}")
            if total_calls + saved:
                pct = saved / (total_calls + saved) * 100
                lines.append(f"  → {pct:.0f}% of candidate messages never hit the API")
        return "\n".join(lines)


STATS = Stats()


async def call_claude(
    api_key: str,
    model: str,
    *,
    messages: list,
    max_tokens: int,
    system=None,
    tools=None,
    purpose: str = "other",
    timeout: float = 30.0,
    retries: int = 2,
) -> dict:
    """
    POST to the Messages API and return the parsed response.

    Retries on rate limits and server errors; those are transient and a silent
    failure here means the bot just goes mute in the chat.
    """
    payload = {"model": model, "max_tokens": max_tokens, "messages": messages}
    if system:
        payload["system"] = system
    if tools:
        payload["tools"] = tools

    headers = {
        "x-api-key":         api_key,
        "anthropic-version": ANTHROPIC_VERSION,
        "content-type":      "application/json",
    }

    last_error = None
    for attempt in range(retries + 1):
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(ANTHROPIC_URL, json=payload, headers=headers)

            if resp.status_code == 429 or resp.status_code >= 500:
                last_error = f"HTTP {resp.status_code}"
                if attempt < retries:
                    delay = 2 ** attempt
                    logger.warning(f"Claude {last_error} [{purpose}] — retrying in {delay}s")
                    await asyncio.sleep(delay)
                    continue

            resp.raise_for_status()
            data = resp.json()
            STATS.record(purpose, model, data.get("usage", {}))
            if data.get("stop_reason") == "max_tokens":
                logger.warning(f"Claude reply truncated at max_tokens [{purpose}]")
            return data

        except httpx.HTTPStatusError as e:
            body = e.response.text[:200] if e.response is not None else ""
            logger.error(f"Claude HTTP {e.response.status_code} [{purpose}]: {body}")
            raise
        except (httpx.RequestError, asyncio.TimeoutError) as e:
            last_error = f"{type(e).__name__}: {e}"
            if attempt < retries:
                delay = 2 ** attempt
                logger.warning(f"Claude network error [{purpose}] — retrying in {delay}s")
                await asyncio.sleep(delay)
                continue
            logger.error(f"Claude unreachable [{purpose}]: {last_error}")
            raise

    raise RuntimeError(f"Claude call failed [{purpose}]: {last_error}")


def text_of(data: dict) -> str:
    """Concatenate the text blocks of a response, ignoring thinking/tool blocks."""
    return "".join(
        b.get("text", "") for b in data.get("content", []) if b.get("type") == "text"
    ).strip()
