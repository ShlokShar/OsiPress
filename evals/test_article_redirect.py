from unittest.mock import patch

import requests

from cron.util.article import fetch_safe_article


def test_persian_redirect_uses_requests_decoding():
    redirect = requests.Response()
    redirect.status_code = 301
    redirect._content_consumed = True
    redirect.headers['Location'] = 'https://example.com/بخش'.encode('utf-8').decode('latin-1')
    result = requests.Response()
    result.status_code = 200
    result._content = b'article body'
    result._content_consumed = True
    urls = []

    def get(session, url, **kwargs):
        urls.append(url)
        return redirect if len(urls) == 1 else result

    with patch('cron.util.article.is_safe_article_url', return_value=True), patch.object(requests.Session, 'get', get):
        assert fetch_safe_article('https://example.com/start') == b'article body'
    assert urls == ['https://example.com/start', 'https://example.com/بخش']
