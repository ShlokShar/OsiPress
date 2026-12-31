import re
from urllib.parse import (
    parse_qsl,
    urlencode,
    urlsplit,
    urlunsplit,
)


TRACKING_QUERY_PARAMETERS = {
    "fbclid",
    "gclid",
    "mc_cid",
    "mc_eid",
}


def normalize_item_guid(guid: str, link: str = "") -> str:
    value = guid if guid and guid.strip() else (link or "").strip()
    if not value:
        raise ValueError("Feed item has no GUID or link")
    if urlsplit(value.strip()).scheme.lower() in {"http", "https"}:
        return normalize_article_url(value.strip())
    return value


def normalize_article_url(url: str) -> str:
    """Return a stable URL key without fragments or common tracking data."""

    parsed = urlsplit((url or "").strip())
    scheme = parsed.scheme.lower()
    hostname = (parsed.hostname or "").lower()

    if scheme not in {"http", "https"} or not hostname:
        raise ValueError("Article URL must be an absolute HTTP(S) URL")
    if parsed.username or parsed.password:
        raise ValueError("Article URL must not include credentials")

    try:
        port = parsed.port
    except ValueError as exception:
        raise ValueError("Article URL has an invalid port") from exception

    default_port = (scheme == "http" and port == 80) or (
        scheme == "https" and port == 443
    )
    netloc = hostname if port is None or default_port else f"{hostname}:{port}"

    path = parsed.path or "/"
    if path != "/":
        path = path.rstrip("/")

    if hostname in {"haaretz.co.il", "www.haaretz.co.il"}:
        article_id = re.search(r"(?:^|/)([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$", path, re.IGNORECASE)
        if article_id:
            return f"https://www.haaretz.co.il/article/{article_id.group(1).lower()}"
    if hostname in {"kayhan.ir", "www.kayhan.ir"}:
        article_id = re.match(r"^/fa/news/(\d+)(?:/|$)", path)
        if article_id:
            return f"https://kayhan.ir/fa/news/{article_id.group(1)}"

    query = urlencode(
        [
            (key, value)
            for key, value in parse_qsl(parsed.query, keep_blank_values=True)
            if not key.lower().startswith("utm_")
            and key.lower() not in TRACKING_QUERY_PARAMETERS
        ],
        doseq=True,
    )

    return urlunsplit((scheme, netloc, path, query, ""))
