"""Simple in-process scheduler (blueprint's 'scheduler + worker').

Runs due agents on their interval in a loop. Intended to run as a single long-lived
process on the VPS (alongside, or instead of, OS cron). Defaults come from each agent's
``default_interval_s`` but can be overridden per agent.

    python -m indo_usa_mcp.agents.scheduler            # run forever
    python -m indo_usa_mcp.agents.scheduler --once     # one due-check pass, then exit
"""

from __future__ import annotations

import argparse
import time

from .. import db
from .registry import AGENTS
from .runner import run_agent

# Sensible default cadence (seconds). Cleaner runs often; scrapers/outreach daily.
DEFAULT_SCHEDULE = {name: agent.default_interval_s for name, agent in AGENTS.items()}

# Order matters within a tick: scrape -> clean -> curate -> enrich/vectorize -> monitor.
_RUN_ORDER = [
    "scraper", "socrata_scraper", "cleaner", "enrichment", "feedback", "approval_assistant",
    "temple_scraper", "temple_cleaner",
    "grocery_scraper", "grocery_cleaner",
    "professional_scraper", "nppes_scraper", "professional_cleaner",
    "salon_scraper", "salon_cleaner",
    "apparel_scraper", "apparel_cleaner",
    "sweets_scraper", "sweets_cleaner",
    "studio_scraper", "studio_cleaner",
    "service_scraper", "service_cleaner",
    "community_scraper", "community_cleaner",
    "legal_scraper", "legal_cleaner",
    "education_scraper", "education_cleaner",
    "realestate_scraper", "realestate_cleaner",
    "finance_scraper", "finance_cleaner",
    "event_feed_discovery", "event_scraper", "event_cleaner",
    "web_enrichment", "osm_verify", "curation", "geo_backfill", "llm_enrichment", "embedding_backfill",
    "featured_expiry", "link_check", "recommendation", "lifecycle", "learning", "knowledge_indexer",
    "demographics", "h1b", "movies", "dealsbanana", "social_poster", "news", "articles", "telegram_digest", "consumer_digest", "notification",
    "intelligence", "contact_reply", "submission_review", "post_inbox", "post_lifecycle", "business_mail",
    "review_moderation", "review_aggregator", "irs_eo",
    "discovery", "outreach", "reporting", "monitoring", "submission",
]

# How often the loop wakes to check what's due.
TICK_SECONDS = 60


def run_loop(once: bool = False, schedule: dict[str, int] | None = None) -> None:
    schedule = schedule or DEFAULT_SCHEDULE
    last_run: dict[str, float] = {}

    # Don't race ahead of whichever process applies migrations.
    db.wait_for_schema()

    while True:
        now = time.monotonic()
        for name in _RUN_ORDER:
            if name not in schedule:
                continue
            interval = schedule[name]
            if name not in last_run or (now - last_run[name]) >= interval:
                print(f"[scheduler] running agent '{name}'")
                outcome = run_agent(name)
                print(f"[scheduler]   -> {outcome['status']} ({outcome['duration_ms']}ms)")
                last_run[name] = now
        if once:
            return
        time.sleep(TICK_SECONDS)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Diaspora agent scheduler")
    p.add_argument("--once", action="store_true", help="Run all due agents once, then exit")
    args = p.parse_args(argv)
    run_loop(once=args.once)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
