# crest proxy: host check, memory + disk cache, upstream errors (no network, httpx.MockTransport)

import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

import main as main_module
from domain.crests import crest_cache_key, is_allowed_crest_url
from services.crest_cache import CrestCache, CrestNotAllowed, CrestUpstreamError, get_crest_cache

PL = "https://crests.football-data.org/PL.png"
PNG = b"\x89PNG\r\n\x1a\nfake"


def png_transport(calls: list):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, content=PNG, headers={"content-type": "image/png"})
    return httpx.MockTransport(handler)


@pytest.mark.parametrize("url", [
    PL,
    "https://crests.football-data.org/57.svg",
    "https://crests.football-data.org:443/PL.png",
])
def test_football_data_crests_are_allowed(url):
    assert is_allowed_crest_url(url)


@pytest.mark.parametrize("url", [
    PL + "?v=1",
    PL + "?",
    PL + "#top",
    PL + "#",
    PL + " ",
    PL + "\n",
])
def test_address_with_extras_after_the_file_name_is_refused(tmp_path, url):
    calls = []
    cache = CrestCache(tmp_path, transport=png_transport(calls))
    with pytest.raises(CrestNotAllowed):
        cache.get(url)
    assert calls == []
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("url", [
    "",
    None,
    "http://crests.football-data.org/PL.png",          # no plain http
    "https://evil.example.com/PL.png",
    "https://crests.football-data.org.evil.com/PL.png",
    "https://user@crests.football-data.org/PL.png",
    "https://crests.football-data.org:8080/PL.png",
    "https://crests.football-data.org/",
    "https://crests.football-data.org",
    "file:///etc/passwd",
    "https://crests.football-data.org/" + "a" * 400 + ".png",
])
def test_other_urls_are_refused(url):
    assert not is_allowed_crest_url(url)


@pytest.mark.parametrize("path", [
    "/57.png", "/EUR.svg", "/cape_verde.svg", "/ivory-coast.svg", "/c111.png", "/flags/pl.v2.png",
])
def test_plain_file_paths_are_allowed(path):
    assert is_allowed_crest_url("https://crests.football-data.org" + path)


def test_every_crest_address_in_the_provider_fixtures_is_allowed():
    fixtures = Path(__file__).parent / "fixtures"
    found = set()
    for path in fixtures.rglob("*.json"):
        found.update(re.findall(r'https://crests\.football-data\.org[^"]*', path.read_text()))
    assert len(found) > 50
    assert [url for url in sorted(found) if not is_allowed_crest_url(url)] == []


@pytest.mark.parametrize("path", [
    "//PL.png", "/a//PL.png", "/./PL.png", "/x/../PL.png", "/..", "/.", "/.PL.png", "/PL..png", "/PL.png.",
    "/%50L.png", "/PL.pn%67", "/%2e/PL.png", "/x/%2e%2e/PL.png", "/PL.png%3Fv=1",
    "/PL.png;x=1", "/PL.png/", "/x\\PL.png", "/PL,1.png", "/PL+1.png",
    "/\x7fPL.png", "/\x01", "/PL\x00.png", "/PL\u00a0.png", "/P\u0141.png",
])
def test_only_a_plain_file_path_is_taken(tmp_path, path):
    calls = []
    cache = CrestCache(tmp_path, transport=png_transport(calls))
    with pytest.raises(CrestNotAllowed):
        cache.get("https://crests.football-data.org" + path)
    assert calls == []
    assert list(tmp_path.iterdir()) == []


def test_the_canonical_address_is_what_gets_fetched(tmp_path, monkeypatch):
    asked = []
    real_get = httpx.Client.get

    def get(client, url, **kwargs):
        asked.append(url)
        return real_get(client, url, **kwargs)

    monkeypatch.setattr(httpx.Client, "get", get)
    CrestCache(tmp_path, transport=png_transport([])).get("HTTPS://:@CRESTS.football-data.org:443/PL.png")
    assert asked == [PL]


def test_cache_files_appear_complete_or_not_at_all(tmp_path, monkeypatch):
    renamed = {}
    real_replace = os.replace

    def replace(source, target):
        renamed[Path(target).suffix] = (Path(source).read_bytes(), Path(target).exists())
        real_replace(source, target)

    monkeypatch.setattr(os, "replace", replace)
    CrestCache(tmp_path, transport=png_transport([])).get(PL)
    assert renamed == {".type": (b"image/png", False), ".img": (PNG, False)}
    assert sorted(path.suffix for path in tmp_path.iterdir()) == [".img", ".type"]


def test_no_type_file_is_left_when_the_image_cannot_be_written(tmp_path, monkeypatch):
    real_replace = os.replace

    def replace(source, target):
        if Path(target).suffix == ".img":
            raise OSError("disk full")
        real_replace(source, target)

    monkeypatch.setattr(os, "replace", replace)
    assert CrestCache(tmp_path, transport=png_transport([])).get(PL) == (PNG, "image/png")
    assert list(tmp_path.iterdir()) == []


def test_a_failed_rewrite_keeps_the_entry_that_is_complete(tmp_path, monkeypatch):
    cache = CrestCache(tmp_path, transport=png_transport([]))
    cache.get(PL)

    def replace(source, target):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", replace)
    assert cache._write_disk(crest_cache_key(PL), (PNG, "image/png")) == 0
    assert sorted(path.suffix for path in tmp_path.iterdir()) == [".img", ".type"]


def test_entry_without_a_content_type_is_fetched_again(tmp_path):
    (tmp_path / f"{crest_cache_key(PL)}.img").write_bytes(PNG)
    (tmp_path / f"{crest_cache_key(PL)}.type").write_text("")
    calls = []
    cache = CrestCache(tmp_path, transport=png_transport(calls))
    assert cache.get(PL) == (PNG, "image/png")
    assert calls == [PL]


def test_second_get_comes_from_memory(tmp_path):
    calls = []
    cache = CrestCache(tmp_path, transport=png_transport(calls))
    assert cache.get(PL) == (PNG, "image/png")
    assert cache.get(PL) == (PNG, "image/png")
    assert len(calls) == 1


def test_new_process_reads_the_disk_instead_of_upstream(tmp_path):
    first = CrestCache(tmp_path, transport=png_transport([]))
    first.get(PL)

    calls = []
    second = CrestCache(tmp_path, transport=png_transport(calls))
    assert second.get(PL) == (PNG, "image/png")
    assert calls == []


def test_memory_keeps_only_the_newest_items(tmp_path):
    calls = []
    cache = CrestCache(tmp_path / "x", max_items=2, transport=png_transport(calls))
    for code in ("A", "B", "C"):
        cache.get(f"https://crests.football-data.org/{code}.png")
    assert len(cache._memory) == 2
    # A fell out of memory, but the disk still has it
    cache.get("https://crests.football-data.org/A.png")
    assert len(calls) == 3


def test_spellings_of_one_address_share_one_entry(tmp_path):
    calls = []
    cache = CrestCache(tmp_path, transport=png_transport(calls))
    for url in (PL, "https://CRESTS.football-data.org/PL.png", "HTTPS://crests.football-data.org:443/PL.png"):
        assert cache.get(url) == (PNG, "image/png")
    assert calls == [PL]
    assert len(list(tmp_path.glob("*.img"))) == 1


def _disk_bytes(folder) -> int:
    return sum(path.stat().st_size for path in folder.iterdir())


def _url(name) -> str:
    return f"https://crests.football-data.org/{name}.png"


def _stored(folder) -> set[str]:
    return {path.stem for path in folder.glob("*.img")}


ENTRY = len(PNG) + len("image/png")


def test_disk_cache_stays_under_its_size_limit_and_drops_the_oldest(tmp_path):
    cache = CrestCache(tmp_path, transport=png_transport([]), max_disk_bytes=3 * ENTRY)
    for n in range(6):
        cache.get(_url(n))
        assert _disk_bytes(tmp_path) <= 3 * ENTRY
    # over the limit it goes down a bit further than the limit, the newest stay
    assert _stored(tmp_path) == {crest_cache_key(_url(n)) for n in (4, 5)}


def test_disk_cache_keeps_a_limited_number_of_entries(tmp_path):
    cache = CrestCache(tmp_path, transport=png_transport([]), max_disk_entries=10)
    for n in range(11):
        cache.get(_url(n))
    assert _stored(tmp_path) == {crest_cache_key(_url(n)) for n in range(2, 11)}
    assert len(list(tmp_path.iterdir())) == 18


def test_disk_limit_covers_files_of_an_earlier_process(tmp_path):
    first = CrestCache(tmp_path, transport=png_transport([]))
    for age, n in zip((300, 200, 100), range(3)):
        first.get(_url(n))
        stamp = time.time() - age  # the file system clock is too coarse to order quick writes
        for path in tmp_path.glob(f"{crest_cache_key(_url(n))}.*"):
            os.utime(path, (stamp, stamp))
    old_part = tmp_path / f"{crest_cache_key(_url(9))}.abc.part"
    old_part.write_bytes(b"x" * 1000)
    os.utime(old_part, (time.time() - 3600,) * 2)

    second = CrestCache(tmp_path, transport=png_transport([]), max_disk_bytes=3 * ENTRY)
    second.get(_url(3))
    assert _stored(tmp_path) == {crest_cache_key(_url(n)) for n in (2, 3)}
    assert not old_part.exists()


def test_the_folder_is_listed_once_not_on_every_write(tmp_path, monkeypatch):
    listed = []
    for owner, name in ((os, "scandir"), (Path, "iterdir")):
        real = getattr(owner, name)

        def spy(*args, _real=real):
            listed.append(1)
            return _real(*args)

        monkeypatch.setattr(owner, name, spy)
    cache = CrestCache(tmp_path, transport=png_transport([]))
    for n in range(5):
        cache.get(_url(n))
    assert len(listed) == 1


def test_a_slow_tidy_up_does_not_hold_other_requests(tmp_path, monkeypatch):
    tidying, carry_on = threading.Event(), threading.Event()
    real_unlink = Path.unlink

    def slow_unlink(path, *args, **kwargs):
        if path.suffix == ".img":
            tidying.set()
            carry_on.wait(10)
        return real_unlink(path, *args, **kwargs)

    cache = CrestCache(tmp_path, transport=png_transport([]), max_disk_bytes=2 * ENTRY)
    cache.get(_url(0))
    cache.get(_url(1))
    monkeypatch.setattr(Path, "unlink", slow_unlink)

    with ThreadPoolExecutor(2) as pool:
        over_the_limit = pool.submit(cache.get, _url(2))
        try:
            assert tidying.wait(5)
            assert pool.submit(cache.get, _url(3)).result(timeout=5) == (PNG, "image/png")
        finally:
            carry_on.set()
        over_the_limit.result(timeout=5)
    # what arrived during the tidy up is counted too
    assert _disk_bytes(tmp_path) <= 2 * ENTRY


def test_many_requests_at_once_leave_the_folder_within_its_limits(tmp_path):
    cache = CrestCache(tmp_path, transport=png_transport([]), max_disk_entries=20)
    with ThreadPoolExecutor(16) as pool:
        answers = list(pool.map(cache.get, [_url(n % 90) for n in range(400)]))
    assert answers == [(PNG, "image/png")] * 400
    assert len(_stored(tmp_path)) <= 20
    assert list(tmp_path.glob("*.part")) == []


def test_disk_limit_leaves_other_files_in_the_folder_alone(tmp_path):
    other = tmp_path / "notes.txt"
    other.write_bytes(b"x" * 1000)
    cache = CrestCache(tmp_path, transport=png_transport([]), max_disk_bytes=1)
    cache.get(PL)
    cache.get("https://crests.football-data.org/57.png")
    assert other.read_bytes() == b"x" * 1000
    # the entry just written is kept even when it alone is over the limit
    assert [p.stem for p in tmp_path.glob("*.img")] == [crest_cache_key("https://crests.football-data.org/57.png")]


def test_refused_url_never_hits_upstream(tmp_path):
    calls = []
    cache = CrestCache(tmp_path, transport=png_transport(calls))
    with pytest.raises(CrestNotAllowed):
        cache.get("https://evil.example.com/x.png")
    assert calls == []


@pytest.mark.parametrize("response", [
    httpx.Response(404, content=b"nope", headers={"content-type": "text/plain"}),
    httpx.Response(500),
    httpx.Response(200, content=b"<html>", headers={"content-type": "text/html"}),
    httpx.Response(302, headers={"location": "https://evil.example.com/x.png"}),
])
def test_bad_upstream_answer_is_an_error_and_is_not_cached(tmp_path, response):
    cache = CrestCache(tmp_path, transport=httpx.MockTransport(lambda req: response))
    with pytest.raises(CrestUpstreamError):
        cache.get(PL)
    assert list(tmp_path.iterdir()) == []


def test_timeout_is_an_upstream_error(tmp_path):
    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)
    cache = CrestCache(tmp_path, transport=httpx.MockTransport(handler))
    with pytest.raises(CrestUpstreamError):
        cache.get(PL)


# ---------- endpoint ----------

@pytest.fixture
def client_with(tmp_path):
    def make(transport):
        cache = CrestCache(tmp_path, transport=transport)
        main_module.app.dependency_overrides[get_crest_cache] = lambda: cache
        return TestClient(main_module.app)
    yield make
    main_module.app.dependency_overrides.pop(get_crest_cache, None)


def test_endpoint_returns_the_image_with_long_cache(client_with):
    client = client_with(png_transport([]))
    resp = client.get("/img/crest", params={"url": PL})
    assert resp.status_code == 200
    assert resp.content == PNG
    assert resp.headers["content-type"] == "image/png"
    assert resp.headers["cache-control"] == "public, max-age=604800, immutable"


def test_endpoint_answers_head_with_the_same_headers(client_with):
    client = client_with(png_transport([]))
    resp = client.head("/img/crest", params={"url": PL})
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/png"
    assert resp.content == b""


def test_endpoint_refuses_other_hosts_with_400(client_with):
    calls = []
    client = client_with(png_transport(calls))
    resp = client.get("/img/crest", params={"url": "https://evil.example.com/x.png"})
    assert resp.status_code == 400
    assert resp.json()["detail"] == "Niedozwolony adres obrazka"
    assert calls == []


def test_endpoint_refuses_control_characters_with_400(client_with):
    calls = []
    client = client_with(png_transport(calls))
    resp = client.get("/img/crest", params={"url": "https://crests.football-data.org/\x7fPL.png"})
    assert resp.status_code == 400
    assert calls == []


def test_endpoint_returns_502_when_upstream_fails(client_with):
    client = client_with(httpx.MockTransport(lambda req: httpx.Response(503)))
    resp = client.get("/img/crest", params={"url": PL})
    assert resp.status_code == 502
    assert "cache-control" not in resp.headers or "immutable" not in resp.headers["cache-control"]
