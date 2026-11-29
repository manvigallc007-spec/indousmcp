# Deploying on a Hostinger VPS (zero extra cost)

Everything here is free, open-source, and self-hosted on your VPS. The only thing you pay
for is the Hostinger VPS itself. No managed database, no metered add-ons, no "free trial
that starts charging." Specifically:

- **Docker, PostgreSQL (pgvector), Python** — open-source, unlimited.
- **Caddy + Let's Encrypt** (HTTPS) — Let's Encrypt is a nonprofit; certificates are free
  forever and renew automatically.
- **pg_dump** backups — built into PostgreSQL.

The stack runs four containers: `db` (Postgres), `server` (MCP over HTTP), `worker`
(agent scheduler), `backup` (daily dumps); plus an optional `caddy` for HTTPS.

---

## 1. Create / prepare the VPS in hPanel

1. Hostinger **hPanel → VPS**. When choosing the OS template, pick
   **"Ubuntu 22.04 with Docker"** (Application templates) — Docker comes preinstalled.
   If you already have a plain Ubuntu VPS, install Docker once:
   ```bash
   curl -fsSL https://get.docker.com | sh
   ```
2. Note your VPS **IP address** (hPanel → VPS → Overview) and **SSH/root password**
   (hPanel → VPS → SSH access). You can use Hostinger's **Browser terminal** instead of a
   local SSH client.

## 2. Get the code onto the VPS

Either copy it up from Windows PowerShell:
```powershell
scp -r C:\Users\desiplaza\Indo-usa-mcp root@YOUR_VPS_IP:/opt/diaspora
```
…or, better, push it to a Git repo and clone on the VPS:
```bash
mkdir -p /opt && git clone <your-repo-url> /opt/diaspora
```

## 3. Configure secrets

```bash
cd /opt/diaspora
cp .env.example .env
nano .env
```
Set at least:
- `POSTGRES_PASSWORD` — a strong password.
- `DOMAIN` — only if you have a domain (see step 6); otherwise leave it.
- `CLAIM_BASE_URL`, `OUTREACH_CONTACT_EMAIL` — your real values.

Compose reads `POSTGRES_PASSWORD` and `DOMAIN` from this `.env` automatically.

## 4. Launch the stack

```bash
docker compose -f docker-compose.prod.yml up -d --build
```
This builds the image, applies the schema (idempotent), starts the MCP server on `:8000`,
the agent worker, and the daily backup loop.

## 5. Verify

```bash
docker compose -f docker-compose.prod.yml ps                 # db/server/worker/backup Up
curl -i http://localhost:8000/mcp                            # HTTP 406 = healthy MCP endpoint
docker compose -f docker-compose.prod.yml logs --tail=20 worker   # scheduler running agents
docker compose -f docker-compose.prod.yml exec db \
  psql -U diaspora -d diaspora -c "select count(*) from restaurants;"
```

Seed some test data or run a real scrape:
```bash
docker compose -f docker-compose.prod.yml exec server python -m indo_usa_mcp.cli seed
docker compose -f docker-compose.prod.yml exec server python -m indo_usa_mcp.cli scrape --metro bay_area
docker compose -f docker-compose.prod.yml exec server python -m indo_usa_mcp.cli process
```

## 6. HTTPS (only if you have a domain)

Point an A record for your domain (or a subdomain) at the VPS IP, set `DOMAIN` in `.env`,
then bring up the optional Caddy proxy:
```bash
docker compose -f docker-compose.prod.yml --profile tls up -d
```
Caddy gets a free Let's Encrypt cert automatically and routes `/mcp*` to the MCP server and
everything else (claim/manage/upgrade pages, `/stripe/webhook`) to the web app. With a
domain, also set in `.env`: `PUBLIC_WEB_URL=https://yourdomain.com` and
`CLAIM_BASE_URL=https://yourdomain.com/claim`. Endpoints become `https://yourdomain.com/mcp`
(agents) and `https://yourdomain.com/claim` (owners).

**No domain yet?** Skip Caddy. The server is on `http://YOUR_VPS_IP:8000/mcp`. Lock it down
with the firewall (next step) — allow `:8000` only from IPs you trust, or only expose it
once you add a domain + HTTPS.

## 7. Firewall (recommended)

```bash
ufw allow OpenSSH
ufw allow 80
ufw allow 443
# Direct (no Caddy): MCP server on 8000, claim web page on 8080
ufw allow 8000
ufw allow 8080
ufw enable
```
With Caddy/HTTPS, do **not** open 8000/8080 publicly — only 80/443, and route them via the
proxy. The owner-facing **claim page** runs on `:8080` (`/claim?...`); the agent MCP endpoint
is on `:8000` (`/mcp`).

## Backups

The `backup` service writes a gzipped `pg_dump` to `/opt/diaspora/backups/` once a day and
keeps the latest 14. To restore:
```bash
gunzip -c backups/diaspora_YYYYMMDD_HHMMSS.sql.gz | \
  docker compose -f docker-compose.prod.yml exec -T db psql -U diaspora -d diaspora
```
Consider copying `backups/` off the VPS periodically (e.g. `scp`) for off-site safety.

## Enabling Stripe payments (featured listings)

Optional — without it, you feature restaurants manually (`cli feature`). With it, owners
pay via Stripe Checkout and get auto-featured. Stripe charges only per sale (no monthly fee).

1. In the **Stripe Dashboard** → Developers → API keys, copy your **Secret key** (`sk_live_…`).
2. Set the public URL of your web app and the key in `/opt/diaspora/.env`:
   ```
   PUBLIC_WEB_URL=https://yourdomain.com      # or http://YOUR_VPS_IP:8080
   STRIPE_SECRET_KEY=sk_live_xxx
   STRIPE_PRICE_CENTS=3000                     # $30 per featured period
   FEATURED_DAYS=30
   ```
3. Create a **webhook** (Stripe → Developers → Webhooks → Add endpoint):
   - URL: `https://yourdomain.com/stripe/webhook` (must be reachable from the internet)
   - Event: `checkout.session.completed`
   - Copy the **Signing secret** (`whsec_…`) into `.env` as `STRIPE_WEBHOOK_SECRET`.
4. Recreate the web service:
   ```bash
   docker compose -f docker-compose.prod.yml up -d --build web
   ```

Now a claimed owner sees a **"Get Featured"** button → pays → the webhook auto-features them
(verified by Stripe signature). Test with Stripe **test mode** keys first (`sk_test_…`) and a
test card `4242 4242 4242 4242`.

## Admin dashboard & owner portal

Set these in `/opt/diaspora/.env`, then recreate the `web` service:
```
ADMIN_PASSWORD=a-strong-admin-password     # blank = /admin disabled
SECRET_KEY=a-long-random-string            # signs sessions + magic-links
REPORT_EMAIL=you@example.com               # daily report recipient (needs SMTP set)
```
```bash
docker compose -f docker-compose.prod.yml up -d --build web
```
- **Admin:** `http://YOUR_VPS_IP:8080/admin` → log in with `ADMIN_PASSWORD`. Control data,
  approvals, feedback, agents, payments, reports across all verticals.
- **Accounts (everyone):** `/login` and `/signup`. One account for shoppers and business owners:
  email + password, an emailed sign-in link (no password), and — when configured — **Continue with
  Google** and **Continue with Facebook** (see below). Emails need SMTP; without SMTP the links are
  shown on the page for testing. The hub is `/account` (Saved · My businesses · Alerts & settings).
- **Add / claim a business:** `/add-business` searches first, then the owner claims an existing
  listing or adds a new one. Complete, clearly-Indian listings go live instantly; anything else waits
  in **Admin → Inbox → Submissions**. Claims are proved by business-email domain (instant), a link to
  the listing's on-file email, or an uploaded document you approve in **Admin → Inbox → Claims**.
- **Old URLs** (`/portal/login`, `/portal/register`, `/me`, `/submit`, `/explore`) redirect to the new ones.
- **Daily report:** emailed nightly by the `reporting` agent; on demand:
  `docker compose -f docker-compose.prod.yml exec server python -m indo_usa_mcp.cli report`.

> ⚠️ Put the **Caddy HTTPS proxy** in front before exposing `/admin` publicly, and use a strong
> `ADMIN_PASSWORD`. Admin over plain HTTP on a public IP is risky.

### Sign-in buttons (optional, free)
- **Google:** console.cloud.google.com → APIs & Services → Credentials → OAuth client (Web).
  Authorized redirect URI: `https://namasteamerica.us/portal/google/callback`. Put
  `GOOGLE_OAUTH_CLIENT_ID` and `GOOGLE_OAUTH_CLIENT_SECRET` in `/opt/diaspora/.env`.
- **Facebook:** developers.facebook.com → your app (the Page-posting app is fine) → add **Facebook
  Login** → Settings → Valid OAuth Redirect URIs: `https://namasteamerica.us/auth/facebook/callback`.
  Put `FACEBOOK_APP_ID` and `FACEBOOK_APP_SECRET` in `/opt/diaspora/.env`. Switch the app to **Live**
  mode so people other than you can use it (public_profile + email need no App Review).
- Then `docker compose -f docker-compose.prod.yml up -d web`. A button only appears once its keys are set.
- Apple sign-in is not included: it needs a paid ($99/yr) Apple developer account.

## Release runbook (every deploy after the first)

The ordered, idempotent steps to ship `main`. Run **on the VPS** (laptop only pushes; never commit on
the VPS). Shorthand: `DC="docker compose -f docker-compose.prod.yml"`.

**New optional `.env` settings** (blank = disabled):
```ini
INDEXNOW_KEY=            # random 16-32 hex; serves /<key>.txt, pings Bing/Copilot/Yandex on changes
TELEGRAM_BOT_TOKEN=      # from @BotFather; enables the `telegram` bot service
```
Generate an IndexNow key: `python -c "import secrets;print(secrets.token_hex(16))"`. Keep these (and
the critical `LLM_PROVIDER=groq`+`LLM_API_KEY`, the backup `LLM_FALLBACK_API_KEY` (free Gemini key from
aistudio.google.com — Dost switches to it automatically if Groq fails, and emails you), `EMBEDDING_PROVIDER=fastembed`, `SECRET_KEY`,
`ADMIN_PASSWORD`, `SESSION_HTTPS_ONLY=true`, `REVIEW_AUTO_PUBLISH`) set before deploying.

```bash
# 1) Pull + rebuild (server's init-db auto-applies new migrations, incl. 043_ai_content;
#    also starts the optional `telegram` service — idle until TELEGRAM_BOT_TOKEN is set)
cd /opt/diaspora && git pull && $DC up -d --build

# 2) Curate the data (worker), in this order:
$DC exec worker python -m indo_usa_mcp.cli dedupe              # review dupes (dry-run)
$DC exec worker python -m indo_usa_mcp.cli dedupe --apply      # merge same-place duplicates
$DC exec worker python -m indo_usa_mcp.cli purge-non-usa       # review non-USA / Indian-city (dry-run)
$DC exec worker python -m indo_usa_mcp.cli purge-non-usa --apply   # remove high-confidence foreign
$DC exec worker python -m indo_usa_mcp.cli enrich-llm          # LLM descriptions + review summaries (needs Groq)
$DC exec worker python -m indo_usa_mcp.cli backfill-embeddings --all   # ONE consistent embedding pass
$DC exec worker python -m indo_usa_mcp.cli kb-seed             # curated + newcomer + festival KB
$DC exec worker python -m indo_usa_mcp.cli kb-index
# optional, slow/off-peak — sharpens "near me" + the non-USA bbox check:
$DC exec worker python -m indo_usa_mcp.cli backfill-geo --limit 500

# 3) Verify
$DC exec worker python -m indo_usa_mcp.cli agent discovery     # expect status: success
```
On the live site: English → Telugu chat works; a listing shows its photo + "% complete / Updated /
Suggest an edit" + AI description; a `/best/<v>/<state>/<city>` page renders; **Admin → Messages**
receives edit suggestions; **Admin → Agents** shows discovery = success. If `INDEXNOW_KEY` is set,
`/<key>.txt` returns the key; if Telegram is set, the bot answers `/start`.

**Off-platform (one-time, see [GROWTH.md](GROWTH.md)):** submit `sitemap.xml` to Google Search
Console + Bing; list the MCP server (`/mcp`, `/.well-known/mcp.json`) in registries (mcp.so, Smithery,
PulseMCP, Glama); validate `/faq`, a `/best/...`, and a `/listing/...` page in Google's Rich Results Test.

## Day-2 operations

```bash
# Update after code changes
git pull && docker compose -f docker-compose.prod.yml up -d --build

# Logs
docker compose -f docker-compose.prod.yml logs -f server
docker compose -f docker-compose.prod.yml logs -f worker

# Run an agent on demand
docker compose -f docker-compose.prod.yml exec server python -m indo_usa_mcp.cli agent monitoring

# Stop / start
docker compose -f docker-compose.prod.yml stop
docker compose -f docker-compose.prod.yml up -d
```

## Facebook posting (4 automatic posts a day)

The `social_poster` agent posts to the Facebook Page at 8:00 AM, 12:00 PM, 4:00 PM and 7:30 PM
Central: a morning briefing, a DealsBanana deal of the day, a spotlight, and an evening post (events,
movies or a community question). Until it's connected, it only saves drafts, which you can see at
`/admin/social`. Graph API posting to your own Page is free.

**One-time setup (about 15 minutes):**
1. Go to developers.facebook.com → **My Apps → Create App** → choose **Other**, then **Business**. The
   app can stay in development mode: posting to a Page you manage doesn't need Meta's App Review.
2. Open **Tools → Graph API Explorer**, pick your app, and under **Permissions** add
   `pages_show_list`, `pages_read_engagement` and `pages_manage_posts`. Click **Generate Access
   Token** and approve access to the Namaste America Page.
3. Make the token long-lived: open **Tools → Access Token Debugger**, paste the token, click
   **Extend Access Token**, and copy the new one.
4. Back in the Graph API Explorer, paste the long-lived token and run `GET /me/accounts`. Copy the
   Namaste America Page's `id` and `access_token`. A Page token obtained this way doesn't expire.
5. Add both to `/opt/diaspora/.env` (keep the token secret):
   ```
   FACEBOOK_PAGE_ID=1234567890
   FACEBOOK_PAGE_TOKEN=EAAB...
   ```
   Make sure `PUBLIC_WEB_URL=https://namasteamerica.us` is in `.env` too: the worker refuses to publish
   a link that points at localhost.
6. Apply it: `docker compose -f docker-compose.prod.yml up -d` (no rebuild needed for a `.env` change).

**Check it:**
```bash
docker compose -f docker-compose.prod.yml exec worker python -m indo_usa_mcp.cli social-preview
```
Then open `/admin/social` and press **Post now** on one slot to see it on the Page.

**Day to day:** `/admin/social` shows today's 4 slots, what went out (with a link to each Facebook
post), and **Post now** / **Skip today** buttons. To stop all posting, set
`SOCIAL_POSTING_ENABLED=false` in `.env` and run `up -d`. To change the times, set e.g.
`SOCIAL_POST_TIMES=morning=07:30,deal=11:30,spotlight=16:00,evening=19:00`.
If posts start failing with a token error (for example after you change your Facebook password),
repeat steps 2-5.

## Last-resort AI model: Claude (optional, paid)

Order: Groq (main, free) -> Gemini (backup, free) -> Claude (only when both fail). Claude answers chat
and reads posters. To turn it on:
1. console.anthropic.com -> Settings -> Billing: add credit; set a monthly **spend limit** (e.g. $10).
2. Settings -> API keys -> Create key. Put it in `/opt/diaspora/.env` as `ANTHROPIC_API_KEY=sk-ant-...`
3. `docker compose -f docker-compose.prod.yml up -d --build`, then `... exec web python -m indo_usa_mcp.cli llm-check`
   and look for `"last_resort": {"status": "ok"}`.

Defaults: `ANTHROPIC_MODEL=claude-opus-5-5`, `ANTHROPIC_EFFORT=low`. Remove the key to switch it off.

**Daily cap:** `PAID_LLM_DAILY_CAP_USD=5` (default). Each Claude call's real cost is recorded; once today's total
reaches the cap, Claude is skipped until midnight (US Central) and you get one email. `llm-check` shows
`paid_budget` (today's spend). Keep a monthly spend limit in the Anthropic console as a second safety net.

## Community posters (drop a poster in, live for 7 days)

People post an event, class, business promotion or community notice by dropping the poster into
Dost's chat, the `/post` page, an email inbox or WhatsApp. Dost reads it with Gemini, files it under a
category and city, and puts it up for `POSTS_MAX_DAYS` (7) days. The owner can extend it another 7
days, from the reminder email, My posters, chat or WhatsApp. The checks below send a poster to
**Admin → Posters** instead of publishing it straight away:
- a duplicate event
- probably not Indian-community related
- flagged as unsafe
- an account's first poster

When you approve that first poster, later posters from the same account skip review.

**1. Reading posters (required).** Set `LLM_FALLBACK_API_KEY` to a free Gemini key from
aistudio.google.com, even if `LLM_PROVIDER=groq` (Groq has had no image model since July 2026).
Then `docker compose -f docker-compose.prod.yml exec web python -m indo_usa_mcp.cli llm-check`
should show `backup.status: ok`.

**2. Google One Tap.** In Google Cloud Console → APIs & Services → Credentials → your OAuth client,
add `https://namasteamerica.us` under **Authorized JavaScript origins** (the redirect URI you already
have stays).

**3. Email inbox (optional).**
1. Create a new Gmail account just for posters, for example `namasteamerica.posters@gmail.com`.
2. Turn on 2-Step Verification, then go to Google Account → Security → **App passwords** and create one called "Namaste America".
3. Add these to `/opt/diaspora/.env`:
   ```
   POSTER_INBOX_ADDRESS=namasteamerica.posters@gmail.com
   POSTER_INBOX_APP_PASSWORD=<the 16-character app password>
   ```

The `post_inbox` agent checks it every 2 minutes and replies from the same address. Only verified
account emails are accepted; anyone else gets one "please sign up" reply per day.

**4. WhatsApp (optional).** It's free while the customer messages first and we reply within 24 hours,
and the code never sends paid template messages.
1. Get a number that isn't on WhatsApp yet (Google Voice or a prepaid SIM).
2. At developers.facebook.com: **Create app** → *Business* → add the **WhatsApp** product. Under
   WhatsApp → API Setup, **add phone number**, verify it, and note the **Phone number ID**.
3. Business Settings → System users → add a system user (Admin) → **Generate token**, with
   `whatsapp_business_messaging` and `whatsapp_business_management` permissions and no expiry.
4. App settings → Basic → copy the **App secret**.
5. WhatsApp → Configuration → Webhook:
   - Callback URL: `https://namasteamerica.us/webhooks/whatsapp`
   - Verify token: any random string. Set it in `.env` first and run `up -d`, so the verify step succeeds.
   - Subscribe to **messages**.
6. Add these to `.env`:
   ```
   WHATSAPP_TOKEN=<system user token>
   WHATSAPP_PHONE_ID=<phone number id>
   WHATSAPP_VERIFY_TOKEN=<the random string>
   WHATSAPP_APP_SECRET=<app secret>
   WHATSAPP_DISPLAY_NUMBER=+1 555 010 2030
   ```

Customers link their number once: Account → Alerts & settings shows a code, and they WhatsApp
`LINK 123456` to the number.

**Day to day:** Admin → Posters shows the queue (approve, or reject with a reason that is emailed to
the poster) and lets you raise an account's limits. To hold every poster for review, set
`POSTS_AUTO_PUBLISH=false`; to stop the Facebook shares, set `POSTS_FB_AUTOPOST=false`.

## Connecting an MCP client

Point your MCP client at the streamable-HTTP endpoint:
- With HTTPS: `https://yourdomain.com/mcp`
- Without:    `http://YOUR_VPS_IP:8000/mcp`
