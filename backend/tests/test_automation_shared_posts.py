"""Shared links remain local, canonical, unique and scoped to their workspace."""
from concurrent.futures import ThreadPoolExecutor
import pytest

from test_template_catalog import app

URL = "/automations/shared-posts"
LINK = "https://x.com/reader/status/12345"
OFFICE = {"Workspace": "office"}


def test_same_post_from_two_devices_survives_restart_and_dismissal(app, fresh_db, restart):
    aliases = [LINK + "?t=tracking", "https://mobile.twitter.com/i/web/status/12345#metadata"]
    def send(link):
        with app.application.test_client() as client:
            return client.post(URL, json={"url": link, "topic": "Books"}).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(send, aliases)) == [200, 201]
    page = app.get(URL).json
    item, = page["items"]
    assert page["count"] == 1 and item["url"] == "https://x.com/i/web/status/12345"
    assert app.get(URL + "/digest").json == {
        "included": 1, "total": 1, "groups": [{"topic": "Books", "links": [item["url"]]}]}
    assert app.get(URL, headers=OFFICE).json["count"] == 0
    assert app.post(URL + "/12345/dismiss", headers=OFFICE).status_code == 404
    assert app.post(URL, headers=OFFICE, json={"url": LINK}).status_code == 201
    assert app.post(URL + "/12345/dismiss").json["dismissed"]
    restart(fresh_db)
    repeat = app.post(URL, json={"url": LINK, "topic": "Another topic"}).json
    assert not repeat["created"] and repeat["item"]["dismissed"] and repeat["item"]["topic"] == "Books"
    assert app.get(URL + "?state=dismissed").json["count"] == 1
    assert app.get(URL + "/digest").json["included"] == 0
    assert app.get(URL, headers=OFFICE).json["count"] == 1


@pytest.mark.parametrize("url", ["http://x.com/u/status/3", "//x.com/u/status/3",
    "https://example.org/u/status/3", "https://x.com.evil.test/u/status/3", "https://x.com@invalid.test/u/status/3",
    "https://x.com/user", "https://x.com/u/status/0003", "https://x.com/u/status/2/../../more", None])
def test_rejects_unrecognized_links(app, url):
    assert app.post(URL, json={"url": url}).status_code == 400
    assert app.get(URL).json["count"] == 0


def test_digest_bound_pagination_and_filter_validation(app):
    for index in range(25):
        assert app.post(URL, json={"url": LINK + str(index), "topic": "Books" if index % 2 else ""}).status_code == 201
    digest = app.get(URL + "/digest").json
    assert digest["included"] == 20 and digest["total"] == 25
    assert sorted(len(g["links"]) for g in digest["groups"]) == [10, 10]
    assert len(app.get(URL + "?limit=10&offset=20").json["items"]) == 5
    assert app.get(URL + "?state=other").status_code == 400
    assert app.post(URL, json={"url": LINK, "topic": "x" * 81}).status_code == 400
