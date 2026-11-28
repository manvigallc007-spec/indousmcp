"""Public pages must not mention or link to the operator's other apps (caterbid.co, biryanihub.co).
Each page template used to render a "From our family of apps" bar; it was removed on request. caterbid
is still an internal DATA source (the importer) -- that's fine, it just must never surface publicly."""

import re

from starlette.testclient import TestClient

from indo_usa_mcp.web import app

_client = TestClient(app)
_SIBLINGS = re.compile(r"caterbid|biryani\s?hub", re.I)


def test_public_pages_do_not_mention_sibling_apps():
    # One path per independent page shell: chat/home, landing (/browse), pages (/about), public (/submit)
    for path in ("/", "/chat", "/browse", "/explore", "/faq", "/about", "/for-business", "/submit",
                 "/deals", "/movies", "/llms.txt"):
        r = _client.get(path)
        assert r.status_code == 200, path
        assert not _SIBLINGS.search(r.text), f"{path} mentions a sibling app"
