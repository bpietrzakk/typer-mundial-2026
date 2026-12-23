# rules for the crest image proxy (GET /img/crest), pure: no I/O
# only football-data crests are proxied, anything else would make us an open proxy

import hashlib
import re
from urllib.parse import urlsplit

ALLOWED_CREST_HOST = "crests.football-data.org"
MAX_CREST_URL_LENGTH = 300
# one or more names of letters, digits, _ and -, single dots between their parts.
# every real crest address looks like this, e.g. /57.png or /cape_verde.svg
_PLAIN_PATH = re.compile(r"(?:/[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*)+")


def canonical_crest_url(url: str | None) -> str | None:
    # the one spelling we fetch and cache, None when the address is not allowed.
    # https only, exact host, no login part, no custom port
    if not url or len(url) > MAX_CREST_URL_LENGTH:
        return None
    # printable ascii without blanks, no query, no fragment (empty ones neither)
    if "?" in url or "#" in url or not all("!" <= char <= "~" for char in url):
        return None
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme != "https" or parts.hostname != ALLOWED_CREST_HOST:
        return None
    if parts.username or parts.password or port not in (None, 443):
        return None
    # a crest is always a plain file, so one picture has one path
    if not _PLAIN_PATH.fullmatch(parts.path):
        return None
    # upper case in the scheme or host and an explicit :443 are the same file
    return f"https://{ALLOWED_CREST_HOST}{parts.path}"


def is_allowed_crest_url(url: str | None) -> bool:
    return canonical_crest_url(url) is not None


def crest_cache_key(url: str) -> str:
    # stable file name for the disk cache
    return hashlib.sha256(url.encode()).hexdigest()
