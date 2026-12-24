
import ipaddress
import socket
from urllib.parse import urljoin, urlparse

import requests
import trafilatura


MAX_REDIRECTS = 5
MAX_ARTICLE_BYTES = 5 * 1024 * 1024
REQUEST_TIMEOUT = (5, 20)
REQUEST_HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "he-IL,he;q=0.9,en;q=0.8",
}

def is_safe_article_url(url: str) -> bool:
    """
    Checks whether an article URL uses HTTP(S) and resolves only to public IP
    addresses.

    :param url: the article URL to validate
    :return: True if the URL resolves to a public host, otherwise False
    """

    try:
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return False

        addresses = socket.getaddrinfo(parsed.hostname, parsed.port)
        if not addresses:
            return False

        for address in addresses:
            ip = ipaddress.ip_address(address[4][0])
            if not ip.is_global:
                return False
    except (OSError, TypeError, ValueError):
        return False

    return True


def fetch_safe_article(url: str) -> bytes:
    """
    Fetches an article while validating every redirect and enforcing the
    response size and redirect limits.

    :param url: the article URL to fetch
    :return: the raw article response content
    :raises ValueError: if the URL or redirect chain fails a safety limit
    :raises requests.RequestException: if the HTTP request fails
    """

    current_url = url
    with requests.Session() as session:
        for _ in range(MAX_REDIRECTS + 1):
            if not is_safe_article_url(current_url):
                raise ValueError(
                    "Article URL must resolve to a public HTTP(S) host"
                )

            response = session.get(
                current_url,
                allow_redirects=False,
                headers=REQUEST_HEADERS,
                stream=True,
                timeout=REQUEST_TIMEOUT,
            )

            if response.is_redirect or response.is_permanent_redirect:
                location = session.get_redirect_target(response)
                response.close()
                if not location:
                    raise ValueError("Article redirect has no destination")
                current_url = urljoin(current_url, location)
                continue

            response.raise_for_status()
            content = bytearray()
            for chunk in response.iter_content(chunk_size=64 * 1024):
                content.extend(chunk)
                if len(content) > MAX_ARTICLE_BYTES:
                    raise ValueError("Article response exceeds size limit")
            return bytes(content)

    raise ValueError("Article exceeded redirect limit")


def get_article_content(url: str) -> str:
    """
    derives only the article content, ignores navigation bars, footers,
    miscellaneous information in the page.

    :param url: the url of the article
    :return: the content of the article
    """
    full_article = fetch_safe_article(url)
    text = trafilatura.extract(full_article)

    # TODO: if the text is too small (indicates improper content extraction)
    #  then pass the entire response text into the summarizer.

    return text if text else "empty article."
