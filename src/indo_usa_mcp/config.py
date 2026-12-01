"""Runtime configuration, loaded from environment / .env."""

from __future__ import annotations

from urllib.parse import quote

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Free / OpenAI-compatible LLM presets. Selecting one by name (LLM_PROVIDER=groq) fills in the
# base URL + a sensible default model + tool-calling capability, so enabling a chatbot LLM is
# just LLM_PROVIDER + LLM_API_KEY. Any field can still be overridden explicitly via env.
#  - ollama: self-hosted, truly $0 forever, slow on CPU. Key is ignored ("ollama").
#  - groq:   free tier, ~1s, no credit card. Fast + good quality. Needs a free LLM_API_KEY.
#  - gemini: Google AI Studio free tier, OpenAI-compatible endpoint. Needs a free LLM_API_KEY.
#  - openrouter: one paid key, many models (OpenAI-compatible). `openrouter/auto` lets OpenRouter
#    pick a model that supports the request (tool calls included); set LLM_MODEL to pin one.
#    Poster reading still needs the Gemini backup key (LLM_FALLBACK_API_KEY) or ANTHROPIC_API_KEY.
# NEWER FREE MODELS (opt in without a redeploy — set LLM_MODEL in .env after confirming the exact id
# in your provider dashboard, since ids churn): gemini -> `gemini-3.8-flash` (newer, also multimodal so
# flyer vision keeps working); groq -> its current flagship free model. The preset defaults below stay
# on known-good ids so a bad/renamed id can't break the live chat; LLM_MODEL overrides instantly.
_LLM_PRESETS: dict[str, dict] = {
    "ollama": {"llm_base_url": "http://localhost:11434/v1",
               "llm_model": "gemma2:2b", "llm_use_tools": False},
    "groq": {"llm_base_url": "https://api.groq.com/openai/v1",
             # llama-3.3-70b-versatile was shut down by Groq on 2026-08-16; gpt-oss-120b is its named
             # replacement (free tier, tool calling). Check console.groq.com/docs/deprecations.
             "llm_model": "openai/gpt-oss-120b", "llm_use_tools": True},
    "gemini": {"llm_base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
               # gemini-2.5-flash is closed to new API keys (404 "no longer available to new users").
               "llm_model": "gemini-3.8-flash", "llm_use_tools": False},
    "openrouter": {"llm_base_url": "https://openrouter.ai/api/v1",
                   "llm_model": "openrouter/auto", "llm_use_tools": True},
}


# Default SELECT for the caterbid import — maps the caterbid "Caterer" table (Prisma schema, so
# identifiers are CamelCase + quoted) to our restaurant fields. cuisines is a JSONB array, flattened
# to a comma list. Only active caterers. Override via CATERBID_QUERY if needed; expected aliases:
# source_id, name, address_full, city, state, phone, email, website, cuisine_type, lat, lng.
_CATERBID_DEFAULT_QUERY = """
SELECT id AS source_id,
       "businessName" AS name,
       NULLIF(concat_ws(', ', "streetAddress", city, state), '') AS address_full,
       city, state,
       COALESCE(NULLIF(phone, ''), "importedPhone") AS phone,
       email, website,
       CASE WHEN jsonb_typeof("cuisines") = 'array'
            THEN (SELECT string_agg(elem, ', ') FROM jsonb_array_elements_text("cuisines") AS elem)
            ELSE NULL END AS cuisine_type,
       lat, lng
FROM "Caterer"
WHERE active = true
""".strip()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Either set DATABASE_URL directly, or leave it blank and provide the POSTGRES_* parts
    # below — the parts are URL-encoded, so passwords may contain @ : / # etc. safely.
    database_url: str = ""
    postgres_user: str = "diaspora"
    postgres_password: str = "diaspora"
    postgres_host: str = "localhost"
    postgres_port: int = 5433  # dev default (docker maps 5433->5432); prod sets 5432
    postgres_db: str = "diaspora"

    @property
    def effective_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        user = quote(self.postgres_user, safe="")
        pw = quote(self.postgres_password, safe="")
        return (f"postgresql://{user}:{pw}@{self.postgres_host}:"
                f"{self.postgres_port}/{self.postgres_db}")

    # Pipeline behaviour
    auto_approve_low_risk: bool = True
    auto_approve_min_confidence: float = 0.6

    # Events: public iCalendar (.ics) feed URLs the event agent ingests (comma-separated).
    event_ical_feeds: str = ""

    # Scraper politeness
    overpass_url: str = "https://overpass-api.de/api/interpreter"
    scraper_user_agent: str = "indo-usa-diaspora-mcp/0.1"
    # NPPES (free CMS NPI registry) API base. NOTE the host is npiregistry.cms.HHS.gov — the
    # cms.gov variant does NOT resolve. Configurable so a future move is an env change, not code.
    nppes_api_url: str = "https://npiregistry.cms.hhs.gov/api/"
    # Optional free Socrata app token (higher SODA API rate limits). The open-data API works
    # without one; set it only if you register for higher throughput. Token via env only.
    socrata_app_token: str = ""
    # Optional free US Census API key (https://api.census.gov/data/key_signup.html). Low-volume
    # demographics pulls work without one; set it to be safe under rate limits.
    census_api_key: str = ""
    scraper_timeout_seconds: int = 180

    # caterbid.co import — the operator's OWN restaurant directory, on the same VPS. We read its
    # Postgres directly over the shared docker network (NO website scraping — it's our data). Blank
    # = disabled. All rows land in `restaurants`, tagged 'catering' (every caterbid business caters),
    # South-Asian cuisines kept. If caterbid's schema differs from the default query, set
    # CATERBID_QUERY to a SELECT that aliases columns to our names:
    #   source_id, name, address_full, city, state, phone, email, website, cuisine_type, lat, lng
    caterbid_database_url: str = ""
    caterbid_query: str = ""   # blank -> _CATERBID_DEFAULT_QUERY (so compose can pass an empty default)
    caterbid_site_url: str = "https://caterbid.co"

    @property
    def effective_caterbid_query(self) -> str:
        return self.caterbid_query.strip() or _CATERBID_DEFAULT_QUERY

    # H-1B intelligence from the free DOL OFLC LCA disclosure data (public domain). Blank = disabled.
    # Point this at the current fiscal-year file from dol.gov (URL or local path). The annual file is
    # large — prefer a single quarter, or convert to .csv first (the .csv reader streams in constant
    # memory; .xlsx needs openpyxl + more RAM). dol_h1b_fiscal_year just labels the output.
    dol_h1b_disclosure_url: str = ""
    dol_h1b_fiscal_year: str = ""

    # IRS Exempt-Org Business Master File (free nonprofit CSVs) -> Indian temples & community orgs.
    # Blank irs_eo_urls = the 4 standard IRS files. The IrsEoAgent stays DORMANT until irs_eo_enabled;
    # `cli irs-import` runs it manually anytime (streams ~200MB total, keeps only clearly-Indian orgs).
    irs_eo_urls: str = ""
    irs_eo_enabled: bool = False

    # Public claim web page (owner-facing)
    web_host: str = "0.0.0.0"
    web_port: int = 8080

    # Admin dashboard + sessions/magic-links. Blank admin_password disables /admin.
    admin_username: str = "admin"
    admin_password: str = ""
    secret_key: str = "dev-insecure-change-me"   # signs session cookies + magic-links
    # Mark session cookies Secure (HTTPS-only). Flip True once the site is served over TLS (Caddy).
    session_https_only: bool = False
    report_email: str = ""                       # daily report recipient (defaults to contact)
    magic_link_ttl_minutes: int = 30
    # Google Analytics 4 measurement ID, e.g. G-XXXXXXXXXX. Blank = no tracking. NOT a secret —
    # it's public in the page source; injected into every public page's <head> when set.
    google_analytics_id: str = ""
    # Let the SubmissionReviewAgent auto-publish obviously-good, complete, clearly-Indian business
    # submissions (ambiguous ones still wait for a human). Set false to require manual approval for all.
    auto_approve_submissions: bool = True
    # Let the ContactReplyAgent auto-SEND replies to clearly-routine, non-sensitive messages (a copy
    # is stored + emailed to you). Needs SMTP + an LLM; sensitive topics always wait for approval.
    auto_reply_routine: bool = True
    # Community reviews (visitor 1-5 star ratings + optional text on a listing). Moderated: a clean
    # review is auto-published; spam/abusive/off-topic ones are held ('pending') and escalated to
    # Admin -> Reviews. Flip review_auto_publish=False to hold ALL reviews for manual approval. The
    # rolled-up community score lives in separate columns and never clobbers the web-harvested rating.
    # Reuses the same captcha + per-IP rate-limit that protect the contact/submission forms.
    reviews_enabled: bool = True
    review_auto_publish: bool = True

    # Admin -> Photos. An owner who has had a photo approved and has never had one rejected skips
    # the queue on later uploads; the first photo from anyone unknown is always reviewed. Flip
    # photo_auto_publish=False to hold EVERY photo for manual approval.
    photo_auto_publish: bool = True
    review_min_chars: int = 0          # 0 = a star-only rating (no text) is allowed
    review_max_chars: int = 2000
    reviews_per_ip_per_day: int = 8    # across all listings (abuse guard)
    # Ask-the-community Q&A. Clean questions/answers auto-publish (same screen as reviews); flagged wait.
    # Dost posts an instant AI answer when the LLM is active. Set QA_ENABLED=false to hide the feature.
    qa_enabled: bool = True
    # Latest India/NRI news headlines on the homepage portal + /news, aggregated from the free Google
    # News RSS feeds (no API key). Headlines link out to the source; we never republish full articles.
    # Set NEWS_ENABLED=false to hide the feature and stop the fetch agent.
    news_enabled: bool = True
    # In-house articles: short AI-written roundups of recent India/NRI headlines (grounded + cited),
    # so readers stay on-site instead of linking straight out. Needs the LLM active (ArticlesAgent
    # generates them). Set ARTICLES_ENABLED=false to hide the feature.
    articles_enabled: bool = True
    # Google sign-in for the business-owner portal (optional; magic-link still works without it).
    # Create an OAuth 2.0 Web client at console.cloud.google.com -> APIs & Services -> Credentials.
    # Authorized redirect URI = <PUBLIC_WEB_URL>/portal/google/callback. Secrets via env only.
    google_oauth_client_id: str = ""
    google_oauth_client_secret: str = ""

    @property
    def google_oauth_enabled(self) -> bool:
        return bool(self.google_oauth_client_id and self.google_oauth_client_secret)

    # "Continue with Facebook" (optional, free). Create an app at developers.facebook.com, add the
    # Facebook Login product, and register <PUBLIC_WEB_URL>/auth/facebook/callback as a Valid OAuth
    # Redirect URI. The app secret is a SECRET (.env only). Blank = the button is not shown.
    facebook_app_id: str = ""
    facebook_app_secret: str = ""

    @property
    def facebook_login_enabled(self) -> bool:
        return bool(self.facebook_app_id and self.facebook_app_secret)

    # Captcha for the business-registration form. By default a free, self-contained signed math
    # challenge is used (no account, no external call). Optionally set Cloudflare Turnstile keys
    # (free at dash.cloudflare.com -> Turnstile) for a stronger widget; blank = use the math captcha.
    turnstile_site_key: str = ""
    turnstile_secret_key: str = ""

    @property
    def turnstile_enabled(self) -> bool:
        return bool(self.turnstile_site_key and self.turnstile_secret_key)
    # Public base URL of the web app (for Stripe redirect URLs), e.g. https://yourdomain.com
    public_web_url: str = "http://localhost:8080"

    @field_validator("public_web_url")
    @classmethod
    def _absolute_url(cls, v: str) -> str:
        """Guarantee an absolute URL with a scheme so og:image / og:url / canonical never become
        relative (which breaks social previews site-wide). A bare host gets https:// prepended; a
        non-local http:// host is warned about but left as-is (don't crash)."""
        v = (v or "").strip().rstrip("/")
        if not v:
            return v
        if "://" not in v:
            v = "https://" + v
        if v.startswith("http://") and "localhost" not in v and "127.0.0.1" not in v:
            import warnings
            warnings.warn(f"public_web_url is http:// on a non-local host ({v}); use https:// in prod.",
                          stacklevel=2)
        return v
    # IndexNow: instantly notify Bing/Copilot/Yandex when listings change (free, no account). Set
    # INDEXNOW_KEY to a random 16-32 char hex string; we serve it at /{key}.txt and ping on updates.
    # Blank = disabled (all IndexNow calls are no-ops). NOT a secret — the key file is public.
    indexnow_key: str = ""
    # Telegram bot front-end for Dost (the diaspora's highest-virality channel). Create a bot with
    # @BotFather, put the token in TELEGRAM_BOT_TOKEN, and run `python -m indo_usa_mcp.telegram_bot`
    # (or the `telegram` compose service). Blank = disabled. This IS a secret — keep it in .env only.
    telegram_bot_token: str = ""
    # The Movie Database (TMDB) API key — powers the "Indian movies in US theaters" vertical (free,
    # non-commercial; get one at themoviedb.org -> Settings -> API). Blank = the movies agent idles.
    tmdb_api_key: str = ""
    # DealsBanana's public coupon feed (JSON Feed 1.1, keyless, meant for agents to poll) — live coupons
    # at Indian food businesses, imported hourly by the `dealsbanana` agent and shown with owner offers
    # (/deals, homepage, listing pages, get_offers). Normally
    # https://dealsbanana.com/api/v1/feeds/coupons.json . Blank = the agent idles.
    dealsbanana_feed_url: str = ""
    # Automated social posts (social.py, `social_poster` agent): 4 a day to the Facebook Page.
    # FACEBOOK_PAGE_TOKEN is a SECRET (.env only). Blank page id/token = posts are recorded as drafts
    # (previewable at /admin/social) and nothing is published. SOCIAL_POSTING_ENABLED=false = off switch.
    facebook_page_id: str = ""
    facebook_page_token: str = ""
    facebook_graph_version: str = "v21.0"
    social_posting_enabled: bool = True
    social_timezone: str = "America/Chicago"
    social_post_times: str = "morning=08:00,deal=12:00,spotlight=16:00,evening=19:30"

    # Payments (Stripe) — optional. Blank secret key = payments disabled (manual featuring).
    stripe_secret_key: str = ""
    stripe_webhook_secret: str = ""
    stripe_price_cents: int = 3000      # $30.00 for a featured listing (30-day base / fallback)
    stripe_currency: str = "usd"
    featured_days: int = 30
    # Multi-duration pricing as an explicit "days:cents" CSV (a non-linear bulk discount is just the
    # numbers you put here). Falls back to the single stripe_price_cents if unset/misparsed.
    featured_pricing: str = "30:3000,90:7500,365:24000"
    # Sell Featured placement? Kept OFF until a city+vertical has provable traffic — Stripe
    # plumbing stays intact, but the "Get Featured" buttons + /upgrade are hidden meanwhile.
    featured_sales_enabled: bool = False

    @property
    def payments_enabled(self) -> bool:
        return bool(self.stripe_secret_key)

    @property
    def featured_pricing_table(self) -> dict[int, int]:
        """{days: price_cents}, parsed defensively — a bad env value can never break checkout."""
        table: dict[int, int] = {}
        for part in (self.featured_pricing or "").split(","):
            if ":" not in part:
                continue
            d, c = part.split(":", 1)
            try:
                table[int(d.strip())] = int(c.strip())
            except ValueError:
                continue
        return table or {self.featured_days: self.stripe_price_cents}

    # Claiming a listing is FREE (drives adoption + the verified-owner badge). Flip on only
    # if/when you decide to charge for claims — the paid checkout itself is not built yet.
    paid_claim_enabled: bool = False

    @property
    def featured_for_sale(self) -> bool:
        return bool(self.stripe_secret_key and self.featured_sales_enabled)

    # Human chatbot front-end (/chat). Pluggable LLM via the OpenAI-compatible chat API.
    #   llm_provider = "search"           -> no LLM, templated semantic-search replies (default, $0)
    #   llm_provider = "ollama"|"groq"|"gemini"|"openrouter" -> a preset (see _LLM_PRESETS): just
    #                                        add LLM_API_KEY
    #   llm_provider = "llm"              -> fully custom: set llm_base_url + llm_model yourself
    # The API key NEVER lives in code — set LLM_API_KEY via .env / environment only.
    #   Quick start (free, fast): LLM_PROVIDER=groq + LLM_API_KEY=<your free Groq key>.
    #   Zero-cost-forever: LLM_PROVIDER=ollama (self-hosted; slower on CPU, key ignored).
    chat_enabled: bool = True
    llm_provider: str = "search"
    llm_base_url: str = "http://localhost:11434/v1"
    llm_api_key: str = "ollama"
    llm_model: str = "llama3.1"
    # True = function/tool-calling (needs a tool-capable model). False = grounded RAG: search
    # first, then one LLM call to phrase the answer — works with Gemma & any small model, and
    # is faster on a no-GPU VPS. A preset sets a sensible default; override here if needed.
    llm_use_tools: bool = True
    llm_timeout_s: int = 60
    # Extra models to try for poster reading if the vision model stays busy or fails, comma-separated,
    # same provider/key as the Gemini endpoint (e.g. a "-lite" model). Blank = just retry the main one.
    llm_vision_alt_models: str = ""
    # Poster reading time limits: one AI call, and the whole read (all retries/models together). The
    # person always gets an answer within vision_total_timeout_s instead of an endless spinner.
    vision_call_timeout_s: int = 40
    vision_total_timeout_s: int = 75
    # LAST-RESORT model: Anthropic Claude, used only when the main AND the backup model both fail
    # (chat, streaming and poster reading). PAID: blank ANTHROPIC_API_KEY = off. The key is a secret
    # (.env only). ANTHROPIC_EFFORT = low | medium | high (low keeps it fast and cheap).
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-opus-5-5"
    anthropic_effort: str = "low"
    # Daily spending cap (USD) for the paid model. Once today's Claude cost reaches it, Claude is
    # skipped until midnight (SOCIAL_TIMEZONE) and the admin is emailed. 0 = never use the paid model.
    paid_llm_daily_cap_usd: float = 5.0
    # Automatic BACKUP LLM. If the main provider fails (model retired, key revoked, outage, rate
    # limit), the same request is retried here, and the admin is emailed about the main one.
    # Blank key = no backup. Default backup is Google Gemini's free tier (key: aistudio.google.com).
    #   LLM_FALLBACK_API_KEY=<free Gemini key>         (LLM_FALLBACK_PROVIDER defaults to gemini)
    llm_fallback_provider: str = "gemini"
    llm_fallback_api_key: str = ""
    llm_fallback_model: str = ""          # blank = the provider preset's model
    llm_fallback_base_url: str = ""       # blank = the provider preset's URL

    @property
    def _fallback_preset(self) -> dict:
        return _LLM_PRESETS.get(self.llm_fallback_provider.strip().lower(), {})

    @property
    def effective_fallback_base_url(self) -> str:
        return (self.llm_fallback_base_url or "").strip() or self._fallback_preset.get("llm_base_url", "")

    @property
    def effective_fallback_model(self) -> str:
        return (self.llm_fallback_model or "").strip() or self._fallback_preset.get("llm_model", "")

    @property
    def llm_fallback_enabled(self) -> bool:
        return bool((self.llm_fallback_api_key or "").strip() and self.effective_fallback_base_url
                    and self.effective_fallback_model)

    @property
    def _llm_preset(self) -> dict:
        return _LLM_PRESETS.get(self.llm_provider.strip().lower(), {})

    @property
    def llm_enabled(self) -> bool:
        """Any non-'search' provider means a real LLM should be used."""
        return self.llm_provider.strip().lower() != "search"

    def _llm_resolved_str(self, field: str) -> str:
        """For a preset provider: an explicit, NON-EMPTY env value wins; otherwise the preset's
        value. (Blank is treated as 'use the preset' — compose can inject empty defaults.)
        For 'search'/'llm' there's no preset, so the explicit field is used as-is."""
        preset = self._llm_preset
        if preset:
            explicit = getattr(self, field)
            if field in self.model_fields_set and explicit:
                return explicit
            return preset[field]
        return getattr(self, field)

    @property
    def effective_llm_base_url(self) -> str:
        return self._llm_resolved_str("llm_base_url")

    @property
    def effective_llm_model(self) -> str:
        return self._llm_resolved_str("llm_model")

    @property
    def effective_llm_use_tools(self) -> bool:
        # A preset knows the right mode for its model (Groq tool-calls; Gemma/Gemini grounded).
        preset = self._llm_preset
        return bool(preset["llm_use_tools"]) if preset else self.llm_use_tools

    # Flyer upload (image -> LLM-vision extraction -> reviewed listing/event). Local disk storage only
    # (zero-budget, self-hosted — see the ./backups bind-mount for the same pattern). Vision requires
    # the 'gemini' preset: it's the only one of the 3 free LLM presets that's vision-capable out of the
    # box (Groq's default model + Ollama's gemma2:2b are text-only). Blank/other provider = the upload
    # UI simply doesn't show, same "blank = disabled" idiom as Stripe/TMDB/Telegram below.
    upload_dir: str = "uploads"
    max_upload_mb: int = 10

    # Web push (free browser notifications for the Today digest). Generate a VAPID keypair once with
    # `python -m indo_usa_mcp.cli vapid-keys` and put the two values in .env: VAPID_PUBLIC_KEY (shared
    # with the browser) and VAPID_PRIVATE_KEY (base64 of the PEM, kept secret). Blank = disabled (the
    # enable-notifications button hides and no push is sent) — same idiom as the other integrations.
    vapid_public_key: str = ""
    vapid_private_key: str = ""
    vapid_subject: str = "mailto:admin@namasteamerica.us"   # contact the push service can reach

    @property
    def web_push_enabled(self) -> bool:
        return bool(self.vapid_public_key and self.vapid_private_key)

    @property
    def vision_main_ok(self) -> bool:
        """The main LLM can read images (only the gemini preset among the free ones)."""
        return self.llm_provider.strip().lower() == "gemini" and bool(self.llm_api_key)

    @property
    def vision_backup_ok(self) -> bool:
        """The backup LLM is Gemini (the free fallback) — it reads posters even when the main
        provider is Groq, which has had no vision model since July 2026."""
        return self.llm_fallback_enabled and self.llm_fallback_provider.strip().lower() == "gemini"

    @property
    def flyer_uploads_enabled(self) -> bool:
        return self.vision_main_ok or self.vision_backup_ok or bool(self.anthropic_api_key.strip())

    # Community posters (posters.py): drop a poster in (web /post, Dost chat, the Gmail inbox or
    # WhatsApp) -> read by Gemini vision -> published for at most POSTS_MAX_DAYS, extendable by the
    # same again. POSTS_AUTO_PUBLISH=false holds every poster for Admin -> Posters (kill switch).
    posts_enabled: bool = True
    posts_auto_publish: bool = True
    posts_max_days: int = 7
    posts_daily_limit: int = 5            # new posters per account per day (admin can raise per account)
    posts_live_limit: int = 10            # live at once per account
    posts_min_relevance: float = 0.5
    # Comma-separated account emails whose posters skip the "first poster" review (e.g. your own).
    posts_trusted_emails: str = ""      # below this "Indian-community related" score -> review
    posts_fb_autopost: bool = True        # share each newly-live poster on the Facebook Page
    posts_fb_daily_cap: int = 10
    # Gmail inbox people can email posters to. Use a dedicated Gmail account with 2-step verification
    # and an APP PASSWORD (Google account -> Security -> App passwords). Blank = inbox channel off.
    poster_inbox_address: str = ""
    poster_inbox_app_password: str = ""
    poster_inbox_imap_host: str = "imap.gmail.com"

    @property
    def poster_inbox_enabled(self) -> bool:
        return bool(self.poster_inbox_address.strip() and self.poster_inbox_app_password.strip())

    # WhatsApp Cloud API (Meta). Customer-initiated conversations are free; we only ever reply inside
    # the 24-hour window. All four are SECRETS (.env only). Blank = WhatsApp channel off.
    whatsapp_token: str = ""
    whatsapp_phone_id: str = ""
    whatsapp_verify_token: str = ""
    whatsapp_app_secret: str = ""
    whatsapp_display_number: str = ""     # shown to users, e.g. +1 555 010 2030

    @property
    def whatsapp_enabled(self) -> bool:
        return bool(self.whatsapp_token.strip() and self.whatsapp_phone_id.strip()
                    and self.whatsapp_app_secret.strip())
    chat_rate_per_min: int = 20            # per-IP request cap on the chat API (abuse guard)
    api_rate_per_min: int = 60             # per-IP request cap on the public read-only JSON API

    # Agent metering (future monetization — points 12 & 15). DORMANT by default: every MCP/API call
    # is already logged per-client, so usage is COUNTABLE now (see metering.py + the admin Traffic
    # view). Flip this on later to ENFORCE a per-agent monthly quota (charge for retrieval beyond
    # it). Off = zero behavior change (within_quota() always returns True).
    agent_metering_enabled: bool = False
    agent_free_monthly_quota: int = 1000   # calls/agent/month before metering would gate
    # When the directory has no answer but the question is relevant to Indian-American life in
    # the USA, fetch a general-info answer from free, key-less web sources (Wikipedia + DuckDuckGo)
    # and have the LLM phrase it. Answers are labelled "general info, not from our directory".
    web_fallback_enabled: bool = True
    # When the browser won't share GPS, approximate the visitor's area from their IP (free,
    # no-key, city-level) so the chatbot can still show nearest-first results. Falls back to
    # asking for a city if this is off or fails. Set False to disable the IP lookup entirely.
    geoip_enabled: bool = True

    # Text-to-speech for the chatbot's spoken replies.
    #   "browser" -> the device's free on-device Web Speech API (default, $0). Hindi/Telugu voice
    #                quality depends on what the visitor's OS ships; we pick the best one available.
    # PROVISION ONLY: set this to a paid native-voice provider later (e.g. "google" / "azure" /
    # "elevenlabs") for natural Hindi/Telugu narration. The chat page reads this value, so wiring a
    # server-side /chat/tts route is a pure addition — no UI rework. Keys live in env only, never code.
    tts_provider: str = "browser"
    # Speech-to-text for phones without in-browser recognition (iPhone/Safari, Firefox): the page records
    # a short clip and Groq's free Whisper turns it into text (English, Hindi, Telugu ...). Uses
    # STT_GROQ_API_KEY, else the main LLM key when LLM_PROVIDER=groq. Blank -> keyboard-mic tip only.
    stt_groq_api_key: str = ""
    stt_model: str = "whisper-large-v3-turbo"
    stt_max_seconds: int = 20

    @property
    def stt_key(self) -> str:
        if self.stt_groq_api_key:
            return self.stt_groq_api_key
        if "groq.com" in (self.llm_base_url or "") and self.llm_api_key not in ("", "ollama"):
            return self.llm_api_key
        return ""

    @property
    def stt_enabled(self) -> bool:
        return bool(self.stt_key)

    # MCP server transport
    # "stdio" for local clients (Claude Desktop), "streamable-http" for a hosted service.
    mcp_transport: str = "stdio"
    mcp_host: str = "0.0.0.0"
    mcp_port: int = 8000
    # Expose internal growth/ops MCP tools (find_unclaimed_restaurants, draft_claim_outreach) that
    # CREATE claims / outreach drafts. OFF by default so the anonymous public MCP endpoint can't be
    # driven to write state; enable via MCP_INTERNAL_TOOLS=1 only on a trusted/local ops server.
    mcp_internal_tools: bool = False

    # Embeddings (semantic search)
    # Provider: "hashing" (zero-dep default), "fastembed" (real semantic, ONNX, no torch,
    # ~130MB model, recommended), "sentence_transformers" (heavier), "none".
    embedding_provider: str = "hashing"
    embedding_model: str = "all-MiniLM-L6-v2"          # sentence_transformers only
    fastembed_model: str = "BAAI/bge-small-en-v1.5"    # fastembed (384-dim, matches column)
    embedding_dim: int = 384                            # must match the embedding vector(N) columns

    # Branding. Real brand: Namaste America (namasteamerica.us). Dost is the chatbot's name.
    platform_name: str = "Namaste America"      # directory/platform brand shown across pages
    assistant_name: str = "Dost"                # the chatbot's name
    # One source for the friendly meaning, surfaced in chat copy + meta so non-Hindi speakers get it.
    assistant_meaning: str = "“Dost” means “friend” in Hindi & Urdu"
    assistant_tagline: str = "your friend for finding Indian America"
    platform_tagline: str = "Your guide to Indian America"

    # Outreach & claiming
    claim_base_url: str = "https://yourdomain.com/claim"
    outreach_contact_email: str = "manvigallc007@gmail.com"
    # Don't re-contact the same restaurant within this many days (anti-spam).
    outreach_cooldown_days: int = 21
    # CAN-SPAM requires a valid physical postal address in every commercial email.
    # Auto-send stays OFF until this is set (see `outreach_compliant`).
    outreach_postal_address: str = ""
    # Slow ramp: max messages auto-sent per day across the whole platform.
    outreach_daily_send_cap: int = 15

    @property
    def outreach_compliant(self) -> bool:
        """Auto-send is allowed only when delivery AND CAN-SPAM prerequisites are met:
        SMTP configured + a physical postal address present. Otherwise outreach stays
        draft-only (messages are prepared for human review but never sent)."""
        return bool(self.email_enabled and self.outreach_postal_address.strip())

    # Email delivery (optional). Leave smtp_host blank to keep outreach in draft-only mode.
    # Works with free providers (e.g. Gmail SMTP + an app password): no cost.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""           # defaults to outreach_contact_email if blank
    smtp_use_tls: bool = True

    @property
    def email_enabled(self) -> bool:
        return bool(self.smtp_host and self.smtp_user and self.smtp_password)


settings = Settings()
