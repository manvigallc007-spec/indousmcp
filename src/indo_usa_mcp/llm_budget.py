"""Daily spending cap for the PAID AI model (Claude, the last resort after free Groq and Gemini).

Every Claude call records its real cost from the token counts Anthropic returns (input + output,
which includes thinking) in `llm_spend`, per local day (SOCIAL_TIMEZONE, default US Central). Before
each call `allow()` checks today's total; once it reaches PAID_LLM_DAILY_CAP_USD (default $5) Claude is
skipped until midnight and the admin is emailed once. The table is shared, so the web server and the
worker count against the same cap. A single call can still finish a few cents over the cap (it is
checked before the call; one call is capped at max_tokens), never more.
"""

from __future__ import annotations

import datetime as dt
import logging
from decimal import Decimal
from zoneinfo import ZoneInfo

from . import db
from .config import settings

_log = logging.getLogger(__name__)

# USD per 1M tokens (input, output) - Anthropic list prices. Unknown models are priced at the most
# expensive tier so the cap errs on the safe side.
PRICES: dict[str, tuple[float, float]] = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-haiku-4-5": (1.00, 5.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-sonnet-5": (2.00, 10.00),
    "claude-sonnet-4-6": (3.00, 15.00),
    "claude-opus-5-5": (4.00, 20.00),
    "claude-opus-5": (5.00, 25.00),
    "claude-opus-4-8": (5.00, 25.00),
    "claude-opus-4-7": (5.00, 25.00),
    "claude-fable-5-2": (8.00, 40.00),
    "claude-fable-5-1": (10.00, 50.00),
}
_UNKNOWN = (10.00, 50.00)


class BudgetExceeded(RuntimeError):
    """Raised instead of calling the paid model. status_code 429 so callers treat it as 'busy'."""
    status_code = 429
    body = {"error": {"message": "daily spending cap for the paid AI model reached"}}


def cap() -> float:
    return float(settings.paid_llm_daily_cap_usd or 0)


def today() -> dt.date:
    try:
        tz = ZoneInfo(settings.social_timezone or "America/Chicago")
    except Exception:
        tz = ZoneInfo("America/Chicago")
    return dt.datetime.now(tz).date()


def cost_of(model: str, input_tokens: int, output_tokens: int) -> float:
    pin, pout = PRICES.get((model or "").strip(), _UNKNOWN)
    return (max(0, input_tokens) * pin + max(0, output_tokens) * pout) / 1_000_000


def spent_today(provider: str = "anthropic") -> float:
    row = db.query_one("SELECT COALESCE(SUM(cost_usd), 0) AS c FROM llm_spend WHERE day = %s AND provider = %s",
                       (today(), provider))
    return float(row["c"]) if row else 0.0


def allow(provider: str = "anthropic") -> bool:
    """True while today's spend is under the cap. A cap of 0 or less means 'no paid calls at all'."""
    limit = cap()
    if limit <= 0:
        return False
    try:
        spent = spent_today(provider)
    except Exception:
        _log.warning("could not read llm_spend; refusing the paid call to stay safe", exc_info=True)
        return False
    if spent >= limit:
        _alert_once(provider, spent, limit)
        return False
    return True


def record(provider: str, model: str, input_tokens: int, output_tokens: int) -> float:
    c = cost_of(model, input_tokens, output_tokens)
    try:
        db.execute(
            "INSERT INTO llm_spend (day, provider, model, calls, input_tokens, output_tokens, cost_usd) "
            "VALUES (%s,%s,%s,1,%s,%s,%s) ON CONFLICT (day, provider, model) DO UPDATE SET "
            "calls = llm_spend.calls + 1, input_tokens = llm_spend.input_tokens + EXCLUDED.input_tokens, "
            "output_tokens = llm_spend.output_tokens + EXCLUDED.output_tokens, "
            "cost_usd = llm_spend.cost_usd + EXCLUDED.cost_usd, updated_at = now()",
            (today(), provider, model, int(input_tokens), int(output_tokens), Decimal(str(round(c, 6)))))
    except Exception:
        _log.warning("could not record paid LLM spend", exc_info=True)
    return c


def _alert_once(provider: str, spent: float, limit: float) -> None:
    """Email the admin the first time the cap is hit each day. Never raises."""
    try:
        # a zero-cost marker row; the primary key makes the INSERT succeed once per day
        row = db.query_one("INSERT INTO llm_spend (day, provider, model, cap_alerted_at) "
                           "VALUES (%s, %s, '__cap_alert__', now()) ON CONFLICT DO NOTHING RETURNING day",
                           (today(), provider))
        if not row:
            return
        from .pipeline import outreach
        to = settings.report_email or settings.outreach_contact_email
        if to:
            outreach.send_email(
                to, f"{settings.platform_name}: paid AI daily cap reached (${limit:.2f})",
                f"Claude (the paid last-resort model) has used ${spent:.2f} today, which reaches the daily cap of "
                f"${limit:.2f}. It is switched off until midnight ({settings.social_timezone}).\n\n"
                "Claude is only used when both free models (Groq and Gemini) fail, so hitting the cap usually "
                "means they are down or out of quota. Check with:\n"
                "  docker compose -f docker-compose.prod.yml exec web python -m indo_usa_mcp.cli llm-check\n\n"
                "To change the cap, set PAID_LLM_DAILY_CAP_USD in .env and run `up -d`.\n")
    except Exception:
        _log.warning("cap alert failed", exc_info=True)


def status(provider: str = "anthropic") -> dict:
    try:
        spent = spent_today(provider)
    except Exception:
        spent = None
    return {"daily_cap_usd": cap(), "spent_today_usd": None if spent is None else round(spent, 4),
            "day": today().isoformat(), "paused_for_today": spent is not None and spent >= cap()}
