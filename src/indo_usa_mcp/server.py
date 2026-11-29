"""FastMCP server: the agent-first interface to Namaste America.

Exposes structured search/detail/text-search tools across all 15 registry verticals plus events,
movies and H-1B sponsors, community reviews, grounded festival dates + knowledge-base RAG, and
owner listing submission. Internal growth/ops tools are gated behind MCP_INTERNAL_TOOLS.

Run with: python -m indo_usa_mcp.server   (stdio transport)
"""

from __future__ import annotations

from typing import Any

from mcp.server.fastmcp import FastMCP

from . import festivals, h1b, knowledge, movies, queries, reviews, submissions, verticals
from .apparel import queries as apparel_queries
from .community import queries as community_queries
from .config import settings
from .events import queries as event_queries
from .groceries import queries as grocery_queries
from .pipeline import feedback, outreach
from .professionals import queries as professional_queries
from .salons import queries as salon_queries
from .services import queries as service_queries
from .studios import queries as studio_queries
from .sweets import queries as sweets_queries
from .temples import queries as temple_queries
from .legal import queries as legal_queries
from .education import queries as education_queries
from .realestate import queries as realestate_queries
from .finance import queries as finance_queries

mcp = FastMCP("indo-usa-diaspora", host=settings.mcp_host, port=settings.mcp_port)


@mcp.tool()
def get_indian_restaurants(
    lat: float | None = None,
    lng: float | None = None,
    radius_miles: float = 10.0,
    city: str | None = None,
    state: str | None = None,
    region_tag: str | None = None,
    dietary_tags: list[str] | None = None,
    tag: str | None = None,
    open_now: bool = False,
    featured_only: bool = False,
    limit: int = 25,
    offset: int = 0,
) -> dict[str, Any]:
    """Find Indian restaurants by location and/or filters.

    Provide either a point (`lat`+`lng`, optionally `radius_miles`) or `city`/`state`.
    Optional filters: `region_tag` (e.g. "Gujarati", "South Indian"), `dietary_tags`
    (any of "vegetarian", "vegan", "halal", "jain"), `tag` (a keyword/dish like "biryani",
    "dosa", "catering"), `open_now` (only places open at the current time), `featured_only`.
    Use `offset` (e.g. offset=25 after a limit=25 page) to page further; the response's
    `has_more` says whether another page exists.

    Each record includes a `description`, `tags`, a `confidence_score` (0-1), an `is_featured`
    flag, an `open_now` flag (true/false/null), and `distance_miles` when a point was supplied.
    """
    return queries.get_indian_restaurants(
        lat=lat, lng=lng, radius_miles=radius_miles, city=city, state=state,
        region_tag=region_tag, dietary_tags=dietary_tags, tag=tag, open_now=open_now,
        featured_only=featured_only, limit=limit, offset=offset)


@mcp.tool()
def get_indian_movies_in_theaters(language: str | None = None, limit: int = 40) -> dict[str, Any]:
    """List Indian-language movies currently playing in US theaters (Hindi, Telugu, Tamil,
    Malayalam, Kannada, Punjabi, Bengali, Marathi, Gujarati).

    Optional `language` filters to one (e.g. "Telugu"). Each movie includes `title`, `language`,
    `poster_url`, `overview`, `release_date`, `genres`, and a `ticket_url` — a "find showtimes / buy
    tickets" search link (per-theater showtimes are not available via a free source). Data from TMDB.
    """
    from . import movies
    rows = movies.list_in_theaters(language=language, limit=limit)
    return {"results": rows, "count": len(rows), "languages": movies.languages_in_theaters(),
            "attribution": "Movie data from TMDB (themoviedb.org); not endorsed or certified by TMDB."}


@mcp.tool()
def search_h1b_sponsors(query: str | None = None, state: str | None = None,
                        limit: int = 25) -> dict[str, Any]:
    """Search US employers that sponsor H-1B visas — the visa most Indians-from-India use to work in
    the USA. Filter by employer name (`query`) and/or worksite `state` (2-letter). Ranked by number
    of certified Labor Condition Applications. Each result has `certified` (count), `median_wage`,
    `top_titles`, `top_states`, `top_cities`. Aggregated public figures from U.S. DOL disclosure data.
    """
    from . import h1b
    rows = h1b.search_sponsors(q=query, state=state, limit=limit)
    return {"results": rows, "count": len(rows), "source": "U.S. DOL H-1B LCA disclosure data"}


@mcp.tool()
def get_restaurant_details(restaurant_id: int) -> dict[str, Any]:
    """Fetch the full canonical record for one restaurant, plus its version history."""
    record = queries.get_restaurant_details(restaurant_id)
    if record is None:
        return {"error": "not_found", "restaurant_id": restaurant_id}
    return record


@mcp.tool()
def search_restaurants_by_text(
    query: str,
    city: str | None = None,
    state: str | None = None,
    limit: int = 25,
    offset: int = 0,
) -> dict[str, Any]:
    """Free-text search over restaurant name/cuisine/region, ranked by relevance.

    Optionally constrain to a `city`/`state`. Featured listings are surfaced first. Use `offset`
    to page further (the response's `has_more` says whether another page exists).
    """
    return queries.search_restaurants_by_text(query, city=city, state=state, limit=limit, offset=offset)


# Internal growth/ops tools — these WRITE state (create claims + outreach drafts), so they are
# registered only when settings.mcp_internal_tools is on (see conditional block below). They are NOT
# exposed on the anonymous public MCP endpoint.
def find_unclaimed_restaurants(limit: int = 20, min_confidence: float = 0.5) -> dict[str, Any]:
    """List active, unclaimed restaurants that are eligible for claim outreach.

    Excludes restaurants with an open claim or contacted within the cooldown window.
    Each result is annotated with the chosen outreach `_channel` and a `_requires_human`
    flag (true for chains / featured / high-value targets that a person should handle).
    """
    rows = outreach.find_unclaimed(limit=limit, min_confidence=min_confidence)
    return {"count": len(rows), "results": rows}


def draft_claim_outreach(limit: int = 20, min_confidence: float = 0.5) -> dict[str, Any]:
    """Generate claim links and personalized outreach drafts for unclaimed restaurants.

    Creates a single-use claim per restaurant and logs a draft message per the platform's
    anti-spam and no-impersonation guardrails. Messages are NOT auto-sent; high-value
    targets are flagged `requires_human`. Returns the drafted items for review/delivery.
    """
    return outreach.run_outreach(limit=limit, min_confidence=min_confidence)


if settings.mcp_internal_tools:
    mcp.tool()(find_unclaimed_restaurants)
    mcp.tool()(draft_claim_outreach)


@mcp.tool()
def submit_correction(listing_id: int, field: str, value: str, reason: str = "",
                      vertical: str = "restaurants") -> dict[str, Any]:
    """Propose a correction to a listing field (agents/users reporting bad data).

    `vertical` is the category key (default 'restaurants'); `listing_id` is the id from that category's
    get_/search_ tools. Correctable restaurant fields: phone, email, website, menu_url, address_full,
    city, state, region_tag, price_range, cuisine_type, festival_specials. The correction is stored and
    applied by the Feedback agent — automatically for unclaimed listings, or routed to a human for
    claimed/featured ones. Identity fields (name, coordinates) are not correctable. Structured field
    corrections currently apply to restaurants; for other categories use submit_review to flag issues
    (or the owner portal). Returns {ok, feedback_id|error}.
    """
    if vertical != "restaurants":
        return {"ok": False, "error": "not_supported", "vertical": vertical,
                "hint": "field corrections are available for restaurants today; "
                        "use submit_review to flag issues on other categories"}
    return feedback.submit_correction(listing_id, field, value, reason=reason, source="agent")


@mcp.tool()
def submit_review(vertical: str, listing_id: int, rating: int, text: str = "",
                  name: str = "") -> dict[str, Any]:
    """Submit a community review (1-5 star rating + optional text) for a listing.

    `vertical` is the category key (restaurants, temples, groceries, professionals, salons, apparel,
    sweets, studios, services, community, legal, education, realestate, finance) and `listing_id` is
    the id returned by that category's get_/search_ tools. Reviews are moderated: clean ones publish
    immediately and spam/abusive ones are held for human review. Returns {'ok', 'id', 'status'}.
    """
    return reviews.submit(vertical, listing_id, rating, body=text, name=name, source="agent")


@mcp.tool()
def get_reviews(vertical: str, listing_id: int, limit: int = 20) -> dict[str, Any]:
    """Published community reviews for a listing (newest first) + its rolled-up community rating.

    The community rating is first-party (visitor-submitted) and is separate from any web-harvested
    `rating` returned by the get_/search_ tools. Each review includes the business owner's public reply
    when they've responded. Returns {'community_rating', 'community_rating_count',
    'reviews': [{rating, title, body, author, created_at, owner_reply, owner_reply_at}]}.
    """
    summary = reviews.rating_summary(vertical, listing_id)
    items = [{"rating": int(r["rating"]), "title": r.get("title"), "body": r.get("body"),
              "author": r.get("author_name") or "Anonymous", "created_at": str(r.get("created_at")),
              "owner_reply": r.get("owner_reply"),
              "owner_reply_at": str(r["owner_reply_at"]) if r.get("owner_reply_at") else None}
             for r in reviews.list_for_listing(vertical, listing_id, limit=limit)]
    return {**summary, "reviews": items}


# --------------------------------------------------------------- temples (Phase 2)
@mcp.tool()
def get_indian_temples(
    lat: float | None = None,
    lng: float | None = None,
    radius_miles: float = 15.0,
    city: str | None = None,
    state: str | None = None,
    religion: str | None = None,
    denomination: str | None = None,
    tag: str | None = None,
    open_now: bool = False,
    limit: int = 25,
    offset: int = 0,
) -> dict[str, Any]:
    """Find Indian-American temples (Hindu/Sikh/Jain places of worship).

    Provide a point (`lat`+`lng`, optional `radius_miles`) or `city`/`state`. Filter by
    `religion` ("hindu", "sikh", "jain"), `denomination` (e.g. "swaminarayan"), `tag`, or
    `open_now`. Records include description, deity, region, tags, hours and `open_now`.
    """
    return temple_queries.get_indian_temples(
        lat=lat, lng=lng, radius_miles=radius_miles, city=city, state=state,
        religion=religion, denomination=denomination, tag=tag, open_now=open_now, limit=limit, offset=offset)


@mcp.tool()
def get_temple_details(temple_id: int) -> dict[str, Any]:
    """Full canonical record for one temple, plus its version history."""
    record = temple_queries.get_temple_details(temple_id)
    if record is None:
        return {"error": "not_found", "temple_id": temple_id}
    return record


@mcp.tool()
def search_temples_by_text(
    query: str, city: str | None = None, state: str | None = None, limit: int = 25,
    offset: int = 0,
) -> dict[str, Any]:
    """Free-text/semantic search over temples (name/deity/denomination/region)."""
    return temple_queries.search_temples_by_text(query, city=city, state=state, limit=limit, offset=offset)


# ------------------------------------------------------------- groceries (Phase 2)
@mcp.tool()
def get_indian_groceries(
    lat: float | None = None,
    lng: float | None = None,
    radius_miles: float = 15.0,
    city: str | None = None,
    state: str | None = None,
    region_tag: str | None = None,
    tag: str | None = None,
    open_now: bool = False,
    limit: int = 25,
    offset: int = 0,
) -> dict[str, Any]:
    """Find Indian grocery stores (desi groceries / supermarkets).

    Provide a point (`lat`+`lng`, optional `radius_miles`) or `city`/`state`. Optional
    `region_tag` (e.g. "Gujarati"), `tag` (e.g. "spices", "halal"), `open_now`. Records
    include description, store type, tags, hours, region and `open_now`.
    """
    return grocery_queries.get_indian_groceries(
        lat=lat, lng=lng, radius_miles=radius_miles, city=city, state=state,
        region_tag=region_tag, tag=tag, open_now=open_now, limit=limit, offset=offset)


@mcp.tool()
def get_grocery_details(grocery_id: int) -> dict[str, Any]:
    """Full canonical record for one grocery store, plus its version history."""
    record = grocery_queries.get_grocery_details(grocery_id)
    if record is None:
        return {"error": "not_found", "grocery_id": grocery_id}
    return record


@mcp.tool()
def search_groceries_by_text(
    query: str, city: str | None = None, state: str | None = None, limit: int = 25,
    offset: int = 0,
) -> dict[str, Any]:
    """Free-text/semantic search over Indian grocery stores (name/region/store type)."""
    return grocery_queries.search_groceries_by_text(query, city=city, state=state, limit=limit, offset=offset)


# -------------------------------------------------------- professionals (Phase 2)
@mcp.tool()
def get_indian_professionals(
    lat: float | None = None,
    lng: float | None = None,
    radius_miles: float = 15.0,
    city: str | None = None,
    state: str | None = None,
    profession_type: str | None = None,
    speciality: str | None = None,
    tag: str | None = None,
    open_now: bool = False,
    limit: int = 25,
    offset: int = 0,
) -> dict[str, Any]:
    """Find Indian-American healthcare professionals (doctors, dentists, clinics, pharmacies).

    Provide a point (`lat`+`lng`, optional `radius_miles`) or `city`/`state`. Filter by
    `profession_type` ("doctors", "dentist", "clinic", "pharmacy"), `speciality` (e.g.
    "pediatrics", "cardiology", "ayurveda"), `tag`, or `open_now`. Note: these are matched
    from public data via an Indian-name signal, so a `confidence_score` is included.
    """
    return professional_queries.get_indian_professionals(
        lat=lat, lng=lng, radius_miles=radius_miles, city=city, state=state,
        profession_type=profession_type, speciality=speciality, tag=tag, open_now=open_now,
        limit=limit, offset=offset)


@mcp.tool()
def get_professional_details(professional_id: int) -> dict[str, Any]:
    """Full canonical record for one professional/practice, plus its version history."""
    record = professional_queries.get_professional_details(professional_id)
    if record is None:
        return {"error": "not_found", "professional_id": professional_id}
    return record


@mcp.tool()
def search_professionals_by_text(
    query: str, city: str | None = None, state: str | None = None, limit: int = 25,
    offset: int = 0,
) -> dict[str, Any]:
    """Free-text/semantic search over Indian-American healthcare professionals."""
    return professional_queries.search_professionals_by_text(query, city=city, state=state, limit=limit, offset=offset)


# --------------------------------------------------------------- salons (Phase 2)
@mcp.tool()
def get_indian_salons(
    lat: float | None = None,
    lng: float | None = None,
    radius_miles: float = 15.0,
    city: str | None = None,
    state: str | None = None,
    tag: str | None = None,
    open_now: bool = False,
    limit: int = 25,
    offset: int = 0,
) -> dict[str, Any]:
    """Find Indian beauty salons (threading, henna/mehndi, hair, bridal).

    Provide a point (`lat`+`lng`, optional `radius_miles`) or `city`/`state`. Filter by
    `tag` (e.g. "threading", "henna", "bridal") or `open_now`. Records include description,
    services (tags), hours and an `open_now` flag.
    """
    return salon_queries.get_indian_salons(
        lat=lat, lng=lng, radius_miles=radius_miles, city=city, state=state,
        tag=tag, open_now=open_now, limit=limit, offset=offset)


@mcp.tool()
def get_salon_details(salon_id: int) -> dict[str, Any]:
    """Full canonical record for one salon, plus its version history."""
    record = salon_queries.get_salon_details(salon_id)
    if record is None:
        return {"error": "not_found", "salon_id": salon_id}
    return record


@mcp.tool()
def search_salons_by_text(
    query: str, city: str | None = None, state: str | None = None, limit: int = 25,
    offset: int = 0,
) -> dict[str, Any]:
    """Free-text/semantic search over Indian beauty salons."""
    return salon_queries.search_salons_by_text(query, city=city, state=state, limit=limit, offset=offset)


# --------------------------------------------------------------- events (Phase 2)
@mcp.tool()
def get_indian_events(
    lat: float | None = None,
    lng: float | None = None,
    radius_miles: float = 25.0,
    city: str | None = None,
    state: str | None = None,
    category: str | None = None,
    tag: str | None = None,
    include_past: bool = False,
    limit: int = 25,
    offset: int = 0,
) -> dict[str, Any]:
    """Find upcoming Indian-American community events (festivals, garba, concerts, puja).

    Provide a point (`lat`+`lng`, optional `radius_miles`) or `city`/`state`. Filter by
    `category` ("festival", "garba", "concert", "puja", …) or `tag` ("diwali", "holi", …).
    Returns UPCOMING events by default (soonest first); set `include_past=true` for history.
    Each event has `start_at`/`end_at`, venue, category and a description. Use `offset` to page
    (the response's `has_more` says whether another page exists).
    """
    return event_queries.get_indian_events(
        lat=lat, lng=lng, radius_miles=radius_miles, city=city, state=state,
        category=category, tag=tag, include_past=include_past, limit=limit, offset=offset)


@mcp.tool()
def get_event_details(event_id: int) -> dict[str, Any]:
    """Full canonical record for one event, plus its version history."""
    record = event_queries.get_event_details(event_id)
    if record is None:
        return {"error": "not_found", "event_id": event_id}
    return record


@mcp.tool()
def search_events_by_text(
    query: str, city: str | None = None, state: str | None = None, limit: int = 25, offset: int = 0,
) -> dict[str, Any]:
    """Free-text/semantic search over Indian-American events (incl. past, for history). `offset` pages."""
    return event_queries.search_events_by_text(query, city=city, state=state, limit=limit, offset=offset)


# --------------------------------------------------------------- community posters
@mcp.tool()
def search_community_posts(
    query: str = "", city: str | None = None, state: str | None = None, kind: str | None = None,
    category: str | None = None, limit: int = 10,
) -> dict[str, Any]:
    """Search LIVE community posters people posted in the last few days: events, classes, business
    promotions and community notices (rooms for rent, jobs, lost & found). Matches English and the
    poster's original language (Hindi, Telugu, Tamil, Gujarati, ...).

    `kind`: event | class | promo | notice. `category`: festival, garba, music, puja, dance, workshop,
    kids, sports, networking, promotion, notice. Each result has title, dates, place, phone, the
    poster image and a public `url` to cite. Event and class posters ALSO appear in get_indian_events.
    """
    from . import posters
    rows = posters.search(query, city=city, state=state, kind=kind, category=category, limit=limit)
    return {"count": len(rows), "results": [posters.public_dict(r) for r in rows]}


@mcp.tool()
def get_community_post(post_id: int) -> dict[str, Any]:
    """One community poster by id (from search_community_posts), including its original-language text."""
    from . import posters
    p = posters.find(post_id)
    if not p:
        return {"error": "not_found", "post_id": post_id}
    out = posters.public_dict(p)
    out["text_original"] = p.get("text_orig")
    return out


# --------------------------------------------------------------- apparel & jewelry
@mcp.tool()
def get_indian_apparel(
    lat: float | None = None, lng: float | None = None, radius_miles: float = 15.0,
    city: str | None = None, state: str | None = None, tag: str | None = None,
    open_now: bool = False, limit: int = 25,
    offset: int = 0,
) -> dict[str, Any]:
    """Find Indian apparel & jewelry stores (sarees, lehengas, ethnic wear, gold jewelers).

    Provide a point (`lat`+`lng`, optional `radius_miles`) or `city`/`state`. Filter by `tag`
    (e.g. "saree", "bridal", "gold", "jewelry", "tailoring") or `open_now`.
    """
    return apparel_queries.get_indian_apparel(
        lat=lat, lng=lng, radius_miles=radius_miles, city=city, state=state,
        tag=tag, open_now=open_now, limit=limit, offset=offset)


@mcp.tool()
def get_apparel_details(apparel_id: int) -> dict[str, Any]:
    """Full canonical record for one apparel/jewelry store, plus its version history."""
    record = apparel_queries.get_apparel_details(apparel_id)
    if record is None:
        return {"error": "not_found", "apparel_id": apparel_id}
    return record


@mcp.tool()
def search_apparel_by_text(
    query: str, city: str | None = None, state: str | None = None, limit: int = 25,
    offset: int = 0,
) -> dict[str, Any]:
    """Free-text/semantic search over Indian apparel & jewelry stores."""
    return apparel_queries.search_apparel_by_text(query, city=city, state=state, limit=limit, offset=offset)


# --------------------------------------------------------------- sweets & bakeries
@mcp.tool()
def get_indian_sweets(
    lat: float | None = None, lng: float | None = None, radius_miles: float = 15.0,
    city: str | None = None, state: str | None = None, tag: str | None = None,
    open_now: bool = False, limit: int = 25,
    offset: int = 0,
) -> dict[str, Any]:
    """Find Indian sweets shops (mithai) & bakeries.

    Provide a point (`lat`+`lng`, optional `radius_miles`) or `city`/`state`. Filter by `tag`
    (e.g. "mithai", "jalebi", "bakery", "eggless") or `open_now`.
    """
    return sweets_queries.get_indian_sweets(
        lat=lat, lng=lng, radius_miles=radius_miles, city=city, state=state,
        tag=tag, open_now=open_now, limit=limit, offset=offset)


@mcp.tool()
def get_sweets_details(sweets_id: int) -> dict[str, Any]:
    """Full canonical record for one sweets shop / bakery, plus its version history."""
    record = sweets_queries.get_sweets_details(sweets_id)
    if record is None:
        return {"error": "not_found", "sweets_id": sweets_id}
    return record


@mcp.tool()
def search_sweets_by_text(
    query: str, city: str | None = None, state: str | None = None, limit: int = 25,
    offset: int = 0,
) -> dict[str, Any]:
    """Free-text/semantic search over Indian sweets shops & bakeries."""
    return sweets_queries.search_sweets_by_text(query, city=city, state=state, limit=limit, offset=offset)


# --------------------------------------------------------------- yoga & dance studios
@mcp.tool()
def get_indian_studios(
    lat: float | None = None, lng: float | None = None, radius_miles: float = 15.0,
    city: str | None = None, state: str | None = None, tag: str | None = None,
    open_now: bool = False, limit: int = 25,
    offset: int = 0,
) -> dict[str, Any]:
    """Find Indian yoga & cultural studios (yoga, classical dance, music, language classes).

    Provide a point (`lat`+`lng`, optional `radius_miles`) or `city`/`state`. Filter by `tag`
    (e.g. "yoga", "bharatanatyam", "kathak", "tabla", "carnatic") or `open_now`.
    """
    return studio_queries.get_indian_studios(
        lat=lat, lng=lng, radius_miles=radius_miles, city=city, state=state,
        tag=tag, open_now=open_now, limit=limit, offset=offset)


@mcp.tool()
def get_studio_details(studio_id: int) -> dict[str, Any]:
    """Full canonical record for one studio, plus its version history."""
    record = studio_queries.get_studio_details(studio_id)
    if record is None:
        return {"error": "not_found", "studio_id": studio_id}
    return record


@mcp.tool()
def search_studios_by_text(
    query: str, city: str | None = None, state: str | None = None, limit: int = 25,
    offset: int = 0,
) -> dict[str, Any]:
    """Free-text/semantic search over Indian yoga/dance/music studios."""
    return studio_queries.search_studios_by_text(query, city=city, state=state, limit=limit, offset=offset)


# --------------------------------------------------------------- community services
@mcp.tool()
def get_indian_services(
    lat: float | None = None, lng: float | None = None, radius_miles: float = 15.0,
    city: str | None = None, state: str | None = None, tag: str | None = None,
    open_now: bool = False, limit: int = 25,
    offset: int = 0,
) -> dict[str, Any]:
    """Find Indian community services (money transfer/remittance, banks, immigration/visa,
    travel agents, tax/insurance).

    Provide a point (`lat`+`lng`, optional `radius_miles`) or `city`/`state`. Filter by `tag`
    (e.g. "money-transfer", "immigration", "travel", "tax") or `open_now`.
    """
    return service_queries.get_indian_services(
        lat=lat, lng=lng, radius_miles=radius_miles, city=city, state=state,
        tag=tag, open_now=open_now, limit=limit, offset=offset)


@mcp.tool()
def get_service_details(service_id: int) -> dict[str, Any]:
    """Full canonical record for one service business, plus its version history."""
    record = service_queries.get_service_details(service_id)
    if record is None:
        return {"error": "not_found", "service_id": service_id}
    return record


@mcp.tool()
def search_services_by_text(
    query: str, city: str | None = None, state: str | None = None, limit: int = 25,
    offset: int = 0,
) -> dict[str, Any]:
    """Free-text/semantic search over Indian community services."""
    return service_queries.search_services_by_text(query, city=city, state=state, limit=limit, offset=offset)


# --------------------------------------------------------------- community orgs
@mcp.tool()
def get_indian_community(
    lat: float | None = None, lng: float | None = None, radius_miles: float = 25.0,
    city: str | None = None, state: str | None = None, tag: str | None = None,
    open_now: bool = False, limit: int = 25,
    offset: int = 0,
) -> dict[str, Any]:
    """Find Indian community organizations & cultural associations (regional samaj/sangam,
    cultural centers, Indo-American associations).

    Provide a point (`lat`+`lng`) or `city`/`state`. Filter by `tag` (e.g. a region like
    "telugu", "gujarati", or "association"/"cultural_center").
    """
    return community_queries.get_indian_community(
        lat=lat, lng=lng, radius_miles=radius_miles, city=city, state=state,
        tag=tag, open_now=open_now, limit=limit, offset=offset)


@mcp.tool()
def get_community_details(community_id: int) -> dict[str, Any]:
    """Full canonical record for one community organization, plus its version history."""
    record = community_queries.get_community_details(community_id)
    if record is None:
        return {"error": "not_found", "community_id": community_id}
    return record


@mcp.tool()
def search_community_by_text(
    query: str, city: str | None = None, state: str | None = None, limit: int = 25,
    offset: int = 0,
) -> dict[str, Any]:
    """Free-text/semantic search over Indian community organizations & associations."""
    return community_queries.search_community_by_text(query, city=city, state=state, limit=limit, offset=offset)


# --------------------------------------------------------------- immigration & legal
@mcp.tool()
def get_indian_legal(
    lat: float | None = None, lng: float | None = None, radius_miles: float = 25.0,
    city: str | None = None, state: str | None = None, tag: str | None = None,
    open_now: bool = False, limit: int = 25,
    offset: int = 0,
) -> dict[str, Any]:
    """Find Indian-American immigration attorneys & law firms.

    Provide a point (`lat`+`lng`, optional `radius_miles`) or `city`/`state`. Filter by `tag`
    (e.g. "immigration").
    """
    return legal_queries.get_indian_legal(
        lat=lat, lng=lng, radius_miles=radius_miles, city=city, state=state,
        tag=tag, open_now=open_now, limit=limit, offset=offset)


@mcp.tool()
def get_legal_details(legal_id: int) -> dict[str, Any]:
    """Full canonical record for one immigration/legal listing, plus its version history."""
    record = legal_queries.get_legal_details(legal_id)
    if record is None:
        return {"error": "not_found", "legal_id": legal_id}
    return record


@mcp.tool()
def search_legal_by_text(
    query: str, city: str | None = None, state: str | None = None, limit: int = 25,
    offset: int = 0,
) -> dict[str, Any]:
    """Free-text/semantic search over Indian-American immigration attorneys & law firms."""
    return legal_queries.search_legal_by_text(query, city=city, state=state, limit=limit, offset=offset)


# --------------------------------------------------------------- education & tutoring
@mcp.tool()
def get_indian_education(
    lat: float | None = None, lng: float | None = None, radius_miles: float = 25.0,
    city: str | None = None, state: str | None = None, tag: str | None = None,
    open_now: bool = False, limit: int = 25,
    offset: int = 0,
) -> dict[str, Any]:
    """Find Indian-American education & tutoring (heritage/language schools, Bal Vihar, coaching).

    Provide a point (`lat`+`lng`, optional `radius_miles`) or `city`/`state`. Filter by `tag`
    (e.g. "language_school", "heritage", "tutoring").
    """
    return education_queries.get_indian_education(
        lat=lat, lng=lng, radius_miles=radius_miles, city=city, state=state,
        tag=tag, open_now=open_now, limit=limit, offset=offset)


@mcp.tool()
def get_education_details(education_id: int) -> dict[str, Any]:
    """Full canonical record for one education/tutoring listing, plus its version history."""
    record = education_queries.get_education_details(education_id)
    if record is None:
        return {"error": "not_found", "education_id": education_id}
    return record


@mcp.tool()
def search_education_by_text(
    query: str, city: str | None = None, state: str | None = None, limit: int = 25,
    offset: int = 0,
) -> dict[str, Any]:
    """Free-text/semantic search over Indian-American education & tutoring."""
    return education_queries.search_education_by_text(query, city=city, state=state, limit=limit, offset=offset)


# --------------------------------------------------------------- real estate
@mcp.tool()
def get_indian_realestate(
    lat: float | None = None, lng: float | None = None, radius_miles: float = 25.0,
    city: str | None = None, state: str | None = None, tag: str | None = None,
    open_now: bool = False, limit: int = 25,
    offset: int = 0,
) -> dict[str, Any]:
    """Find Indian-American realtors & real-estate agencies.

    Provide a point (`lat`+`lng`, optional `radius_miles`) or `city`/`state`. Filter by `tag`
    (e.g. "agency", "mortgage").
    """
    return realestate_queries.get_indian_realestate(
        lat=lat, lng=lng, radius_miles=radius_miles, city=city, state=state,
        tag=tag, open_now=open_now, limit=limit, offset=offset)


@mcp.tool()
def get_realestate_details(realestate_id: int) -> dict[str, Any]:
    """Full canonical record for one real-estate listing, plus its version history."""
    record = realestate_queries.get_realestate_details(realestate_id)
    if record is None:
        return {"error": "not_found", "realestate_id": realestate_id}
    return record


@mcp.tool()
def search_realestate_by_text(
    query: str, city: str | None = None, state: str | None = None, limit: int = 25,
    offset: int = 0,
) -> dict[str, Any]:
    """Free-text/semantic search over Indian-American realtors & real-estate agencies."""
    return realestate_queries.search_realestate_by_text(query, city=city, state=state, limit=limit, offset=offset)


# --------------------------------------------------------------- finance & tax
@mcp.tool()
def get_indian_finance(
    lat: float | None = None, lng: float | None = None, radius_miles: float = 25.0,
    city: str | None = None, state: str | None = None, tag: str | None = None,
    open_now: bool = False, limit: int = 25,
    offset: int = 0,
) -> dict[str, Any]:
    """Find Indian-American CPAs, tax preparers & financial advisors.

    Provide a point (`lat`+`lng`, optional `radius_miles`) or `city`/`state`. Filter by `tag`
    (e.g. "cpa", "tax", "financial_advisor").
    """
    return finance_queries.get_indian_finance(
        lat=lat, lng=lng, radius_miles=radius_miles, city=city, state=state,
        tag=tag, open_now=open_now, limit=limit, offset=offset)


@mcp.tool()
def get_finance_details(finance_id: int) -> dict[str, Any]:
    """Full canonical record for one finance/tax listing, plus its version history."""
    record = finance_queries.get_finance_details(finance_id)
    if record is None:
        return {"error": "not_found", "finance_id": finance_id}
    return record


@mcp.tool()
def search_finance_by_text(
    query: str, city: str | None = None, state: str | None = None, limit: int = 25,
    offset: int = 0,
) -> dict[str, Any]:
    """Free-text/semantic search over Indian-American CPAs, tax preparers & financial advisors."""
    return finance_queries.search_finance_by_text(query, city=city, state=state, limit=limit, offset=offset)


@mcp.tool()
def search_all(
    query: str, city: str | None = None, state: str | None = None,
    lat: float | None = None, lng: float | None = None, limit: int = 20, offset: int = 0,
) -> dict[str, Any]:
    """Search across ALL Indian-American verticals at once — restaurants, temples, groceries,
    healthcare professionals, beauty salons, events, apparel & jewelry, sweets & bakeries,
    yoga/dance studios, and community services.

    Use for broad queries like "Indian things near me in Edison NJ" or "vegetarian South
    Indian". Results are ranked by relevance: an exact name match ranks first, then by
    keyword/semantic similarity, proximity (pass `lat`+`lng`) and freshness. Each result is
    tagged with its `vertical`. Optionally constrain by `city`/`state`.
    """
    return verticals.search_all(query, city=city, state=state, lat=lat, lng=lng, limit=limit,
                                offset=offset)


# --------------------------------------------------- festivals, knowledge base, submission, details
@mcp.tool()
def get_festival_dates(query: str = "", limit: int = 6) -> dict[str, Any]:
    """Upcoming Indian & South-Asian festival dates for planning in the USA.

    With no `query`, returns the next `limit` festivals soonest-first. With a `query` (e.g. "Diwali",
    "when is holi"), returns the single soonest matching festival. Each item has name, date (ISO),
    days_until, emoji and a greeting. IMPORTANT: many Hindu/Sikh/Jain/Muslim festivals follow lunar
    calendars, so these dates are best-effort — always tell the user to confirm the exact date with
    their local temple, gurdwara, mosque or a panchang. Returns {'results': [...], 'note': ...}.
    """
    note = ("Dates for lunar festivals are approximate — confirm locally "
            "(temple / gurdwara / mosque / panchang).")

    def _fmt(e: dict) -> dict:
        return {"name": e["name"], "date": e["date"].isoformat(), "days_until": e["days_until"],
                "emoji": e.get("emoji"), "greeting": e.get("greeting")}

    q = (query or "").strip()
    if q:
        hit = festivals.find(q)
        return {"results": [_fmt(hit)] if hit else [], "note": note}
    return {"results": [_fmt(e) for e in festivals.upcoming(limit)], "note": note}


@mcp.tool()
def search_knowledge(query: str, vertical: str | None = None, limit: int = 6) -> dict[str, Any]:
    """Grounded answers from the Namaste America knowledge base — culture, festivals, visa/H-1B, tax,
    banking, and newcomer/settling-in guides for Indians from India living in the USA.

    Returns the top matching passages, each with the source document's title + url so you can cite it.
    Optionally scope to a `vertical`. Use this for factual "how/what/when" questions rather than the
    listing-search tools. Returns {'count', 'results': [{text, title, url, source_type, vertical}]}.
    """
    rows = knowledge.search(query, vertical=vertical, limit=limit)
    results = [{"text": r.get("text"), "title": r.get("title"), "url": r.get("url"),
                "source_type": r.get("source_type"), "vertical": r.get("vertical")} for r in rows]
    return {"count": len(results), "results": results}


@mcp.tool()
def submit_listing(vertical: str, name: str, city: str = "", state: str = "",
                   address_full: str = "", phone: str = "", website: str = "",
                   contact_email: str = "") -> dict[str, Any]:
    """Submit a new Indian-American business/listing for REVIEW — it does NOT go live automatically.

    `vertical` is the category key (restaurants, temples, groceries, professionals, salons, apparel,
    sweets, studios, services, community, legal, education, realestate, finance — not events, which are
    agent-managed). The submission enters a human moderation queue and is published only after an admin
    approves it. `name` is required; provide as much else as you can. Returns {'ok', 'id'} or
    {'ok': False, 'error': 'bad_vertical'|'name_required'}.
    """
    payload = {k: v for k, v in {"name": name, "city": city, "state": state,
                                 "address_full": address_full, "phone": phone,
                                 "website": website}.items() if v}
    return submissions.submit(vertical, payload, contact_email=contact_email or None)


@mcp.tool()
def get_movie_details(movie_id: int) -> dict[str, Any]:
    """Full details for one Indian movie (the id from get_indian_movies_in_theaters).

    Returns the movie record (title, language, overview, release_date, genres, poster_url, ...) or
    {'error': 'not_found'}. Movie data from TMDB; this product uses the TMDB API but is not endorsed or
    certified by TMDB.
    """
    rec = movies.get_movie(movie_id)
    return rec or {"error": "not_found", "movie_id": movie_id}


@mcp.tool()
def get_h1b_sponsor_details(sponsor_id: int) -> dict[str, Any]:
    """Full details for one H-1B sponsor (the id from search_h1b_sponsors).

    Returns the sponsor record (employer, certified counts, wages, top titles/states/cities, ...) or
    {'error': 'not_found'}. Aggregated from U.S. Department of Labor LCA disclosure data.
    """
    rec = h1b.get_sponsor(sponsor_id)
    return rec or {"error": "not_found", "sponsor_id": sponsor_id}


# --------------------------------------------------- community Q&A + today (agent-first surface)
@mcp.tool()
def search_community_questions(query: str, limit: int = 8) -> dict[str, Any]:
    """Search the Namaste America community Q&A — real questions Indians in the USA ask and answer
    ("Telugu-speaking pediatrician in Plano?", "best sweets for Diwali in Edison?").

    Returns published questions matching the query, most-answered first, each with a `slug` you can pass
    to get_community_answers. A grounded, community-sourced complement to the listings + knowledge base.
    Returns {'count', 'results': [{slug, title, city, state, vertical, answer_count}]}.
    """
    from . import qa
    rows = qa.search_questions(query, limit=limit)
    return {"count": len(rows), "results": rows}


@mcp.tool()
def get_community_answers(slug: str) -> dict[str, Any]:
    """A community question + its published answers (Dost's AI answer first, then community answers by
    upvotes). `slug` comes from search_community_questions. Returns the question with an `answers` list,
    or {'error': 'not_found'}.
    """
    from . import qa
    q = qa.get_question((slug or "").strip())
    if not q:
        return {"error": "not_found", "slug": slug}
    return {"slug": q["slug"], "title": q["title"], "body": q.get("body"),
            "city": q.get("city"), "state": q.get("state"),
            "answers": [{"body": a["body"], "by": "Dost (AI)" if a["is_ai"] else "community",
                         "upvotes": int(a.get("upvotes") or 0)} for a in q["answers"]]}


@mcp.tool()
def get_today_highlights(city: str = "", state: str = "", languages: str = "") -> dict[str, Any]:
    """What's happening in Indian America today, optionally for a city + languages — the upcoming
    festival (+ approximate tithi), soonest events nearby, Indian movies in theaters, places newly added
    in the city, a culture/immigration nugget, and trending community questions.

    `languages` is a comma-separated list (e.g. "Telugu,Hindi"). Great for a daily briefing. Returns the
    assembled feed; date fields are ISO. Lunar festival/tithi dates are approximate — tell users to
    confirm locally.
    """
    from . import today
    langs = [s.strip() for s in (languages or "").split(",") if s.strip()]
    feed = today.assemble(city=(city or "").strip() or None, state=(state or "").strip() or None,
                          languages=langs)
    for e in feed.get("events") or []:            # datetimes -> ISO strings for JSON transport
        if e.get("start_at") is not None:
            e["start_at"] = str(e["start_at"])
    for p in feed.get("new_places") or []:
        if p.get("created_at") is not None:
            p["created_at"] = str(p["created_at"])
    # Keep the readable highlights; drop internal shapes not useful to an agent.
    return {k: feed.get(k) for k in ("date", "city", "festival", "tithi", "events", "movies",
                                     "new_places", "popular", "help_answer", "nugget", "questions")}


@mcp.tool()
def get_offers(city: str = "", state: str = "", vertical: str = "", limit: int = 20) -> dict[str, Any]:
    """Live offers & announcements posted by Indian-American business owners (e.g. "20% off thalis this
    week", "new weekend Garba class"), optionally filtered by city/state/vertical.

    Returns current, non-expired owner posts with the listing they belong to, PLUS live claimable
    coupons at Indian food businesses from DealsBanana (source='dealsbanana'). Great for "any deals near
    me this week" / "free biryani coupons in Dallas". Returns {'count', 'results': [{title, body, kind,
    source, url, vertical, listing_id, name, city, state, created_at, expires_at}]}; DealsBanana items
    also carry is_free, price_usd (cost to claim), original_value_usd, remaining, coupon_type.

    DealsBanana coupons are claimed and redeemed on dealsbanana.com: always give the user the item's
    `url` (its DealsBanana claim page) and credit "via DealsBanana". listing_id may be null for them.
    """
    from . import owner_content
    rows = owner_content.live_offers(city=(city or "").strip() or None,
                                     state=(state or "").strip() or None,
                                     vertical=(vertical or "").strip() or None, limit=limit)
    return {"count": len(rows), "results": rows}


@mcp.tool()
def ask_community_question(question: str, member_email: str, city: str = "",
                           vertical: str = "") -> dict[str, Any]:
    """Ask the Namaste America community a question on behalf of a signed-in member. `member_email` must
    be the authenticated member's email (not free text) — it attributes the question and guards against
    spam. Questions are moderated: clean ones publish immediately, others are held for review.

    Returns {'ok', 'id', 'slug', 'status'} or {'ok': False, 'error'}.
    """
    from . import qa
    if not (member_email or "").strip():
        return {"ok": False, "error": "member_email_required"}
    return qa.create_question((question or "").strip(), asker_email=member_email.strip().lower(),
                              city=(city or "").strip() or None, vertical=(vertical or "").strip() or None)


@mcp.tool()
def save_place(member_email: str, vertical: str, listing_id: int) -> dict[str, Any]:
    """Save a listing to a signed-in member's list. `member_email` must be the authenticated member's
    email. `vertical` + `listing_id` come from the get_/search_ tools. Returns {'ok', 'name'} or
    {'ok': False, 'error'}.
    """
    from . import accounts
    if not (member_email or "").strip():
        return {"ok": False, "error": "member_email_required"}
    return accounts.save_place(member_email.strip().lower(), vertical, listing_id)


@mcp.tool()
def unsave_place(member_email: str, vertical: str, listing_id: int) -> dict[str, Any]:
    """Remove a listing from a member's saved list. `member_email` must be the authenticated member's
    email. Returns {'ok': True}.
    """
    from . import accounts
    if not (member_email or "").strip():
        return {"ok": False, "error": "member_email_required"}
    accounts.unsave_place(member_email.strip().lower(), vertical, listing_id)
    return {"ok": True}


@mcp.tool()
def list_saved_places(member_email: str, limit: int = 100) -> dict[str, Any]:
    """A member's saved places (each joined to its live listing). `member_email` must be the
    authenticated member's email. Returns {'count', 'results': [{vertical, id, name, city, state}]}.
    """
    from . import accounts
    if not (member_email or "").strip():
        return {"count": 0, "results": [], "error": "member_email_required"}
    rows = accounts.list_saved(member_email.strip().lower(), limit=limit)
    return {"count": len(rows), "results": [{k: (str(v) if k == "saved_at" else v)
                                             for k, v in r.items()} for r in rows]}


@mcp.tool()
def follow_city(member_email: str, city: str) -> dict[str, Any]:
    """Follow a city so the member is notified of new events there (e.g. "Plano, TX"). `member_email`
    must be the authenticated member's email. Returns {'ok'} or {'ok': False, 'error'}.
    """
    from . import accounts
    if not (member_email or "").strip():
        return {"ok": False, "error": "member_email_required"}
    return accounts.follow(member_email.strip().lower(), "city", (city or "").strip())


@mcp.tool()
def list_follows(member_email: str) -> dict[str, Any]:
    """What a member follows (cities + categories). `member_email` must be the authenticated member's
    email. Returns {'count', 'results': [{kind, value}]}.
    """
    from . import accounts
    if not (member_email or "").strip():
        return {"count": 0, "results": [], "error": "member_email_required"}
    rows = accounts.list_follows(member_email.strip().lower())
    return {"count": len(rows), "results": [{"kind": r["kind"], "value": r["value"]} for r in rows]}


# ---------------------------------------------------- agent traffic analytics
def _client_name() -> str | None:
    """Best-effort MCP client/agent identity (name/version) for the current call."""
    try:
        from mcp.server.lowlevel.server import request_ctx
        ci = request_ctx.get().session.client_params.clientInfo
        return f"{ci.name}/{ci.version}" if ci and ci.name else None
    except Exception:
        return None


def _record(tool: str, kwargs: dict, result) -> None:
    try:
        from . import analytics
        count = result.get("count") if isinstance(result, dict) else None
        analytics.log_call(tool, kwargs, count, _client_name())
        analytics.log_impressions(tool, result)
    except Exception:
        pass  # analytics must never break a tool response


def _install_tracking() -> None:
    """Wrap every registered tool's fn to log the call (tool, args, count, client)."""
    import functools

    for name, tool in mcp._tool_manager._tools.items():
        orig = tool.fn
        if getattr(tool, "is_async", False):
            @functools.wraps(orig)
            async def w(*a, _orig=orig, _name=name, **k):
                res = await _orig(*a, **k)
                _record(_name, k, res)
                return res
        else:
            @functools.wraps(orig)
            def w(*a, _orig=orig, _name=name, **k):
                res = _orig(*a, **k)
                _record(_name, k, res)
                return res
        tool.fn = w


_install_tracking()


def main() -> None:
    # stdio for local clients; streamable-http for a hosted service (see deploy/).
    if settings.mcp_transport == "stdio":
        mcp.run()
    else:
        mcp.run(transport=settings.mcp_transport)


if __name__ == "__main__":
    main()
