# every api answer carries the basic security headers, images and api docs keep working

import pytest
from fastapi.testclient import TestClient

import main as main_module
from services.crest_cache import get_crest_cache

client = TestClient(main_module.app)

EXPECTED = {
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "strict-origin-when-cross-origin",
}


def assert_headers_once(resp):
    for name, value in EXPECTED.items():
        assert resp.headers.get_list(name) == [value], name


@pytest.mark.parametrize("method, path, status", [
    ("GET", "/health/live", 200),
    ("GET", "/auth/me", 401),
    ("GET", "/no-such-route", 404),
    ("POST", "/auth/login", 422),
    ("GET", "/openapi.json", 200),
    ("GET", "/docs", 200),
    ("GET", "/redoc", 200),
])
def test_answers_carry_the_headers(method, path, status):
    resp = client.request(method, path)
    assert resp.status_code == status
    assert_headers_once(resp)


def test_preflight_carries_the_headers_and_still_allows_the_front():
    resp = client.options(
        "/auth/login",
        headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "POST"},
    )
    assert resp.status_code == 200
    assert resp.headers["access-control-allow-origin"] == "http://localhost:5173"
    assert_headers_once(resp)


def test_an_unexpected_error_carries_the_headers_too():
    class BrokenCache:
        def get(self, url):
            raise RuntimeError("something of ours broke")

    main_module.app.dependency_overrides[get_crest_cache] = BrokenCache
    params = {"url": "https://crests.football-data.org/57.svg"}
    try:
        resp = TestClient(main_module.app, raise_server_exceptions=False).get("/img/crest", params=params)
        # the error still reaches the server, so it is logged
        with pytest.raises(RuntimeError):
            client.get("/img/crest", params=params)
    finally:
        main_module.app.dependency_overrides.pop(get_crest_cache)

    assert resp.status_code == 500
    assert resp.text == "Internal Server Error"
    assert_headers_once(resp)


def test_image_keeps_its_own_headers():
    class SvgCache:
        def get(self, url):
            return b"<svg/>", "image/svg+xml"

    main_module.app.dependency_overrides[get_crest_cache] = SvgCache
    try:
        resp = client.get("/img/crest", params={"url": "https://crests.football-data.org/57.svg"})
    finally:
        main_module.app.dependency_overrides.pop(get_crest_cache)

    assert resp.status_code == 200
    assert resp.content == b"<svg/>"
    assert resp.headers["content-type"] == "image/svg+xml"
    assert "sandbox" in resp.headers["content-security-policy"]
    assert_headers_once(resp)
