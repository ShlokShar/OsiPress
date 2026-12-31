import unittest

from cron.util.url import normalize_article_url
from cron.util.url import normalize_item_guid


def test_item_guid_preserves_opaque_identifiers():
    assert normalize_item_guid(' urn:example:Item?ref=1#part ') == ' urn:example:Item?ref=1#part '


def test_item_guid_normalizes_urls_and_falls_back_to_link():
    assert normalize_item_guid('', 'HTTPS://Example.COM/news?id=12&utm_source=feed#top') == 'https://example.com/news?id=12'


def test_haaretz_section_urls_and_guids_share_an_article_key():
    article_id = '000001a2-61a4-dae2-a9af-6deee3290000'
    first = f'https://www.haaretz.co.il/news/politi/{article_id}?utm_source=rss'
    second = f'https://haaretz.co.il/news/elections/{article_id}#top'
    key = f'https://www.haaretz.co.il/article/{article_id}'
    assert normalize_article_url(first) == key
    assert normalize_item_guid(second) == key
    assert normalize_article_url(f'https://example.com/news/{article_id}') != key


def test_kayhan_urls_with_different_slugs_share_an_article_key():
    first = 'https://kayhan.ir/fa/news/344299/تسلیم‌طلبان'
    second = 'https://www.kayhan.ir/fa/news/344299/تسلیم-طلبان?utm_source=rss'
    assert normalize_article_url(first) == 'https://kayhan.ir/fa/news/344299'
    assert normalize_item_guid(second) == normalize_article_url(first)
    assert normalize_article_url('https://kayhan.ir/fa/news/344300/other') != normalize_article_url(first)


class ArticleURLNormalizationTests(unittest.TestCase):
    def test_removes_tracking_and_fragment(self):
        self.assertEqual(
            normalize_article_url(
                "HTTPS://Example.COM/story/?id=7&utm_source=rss&"
                "fbclid=abc#section"
            ),
            "https://example.com/story?id=7",
        )

    def test_preserves_meaningful_query_order(self):
        self.assertEqual(
            normalize_article_url(
                "https://example.com/story?edition=he&page=2"
            ),
            "https://example.com/story?edition=he&page=2",
        )

    def test_removes_default_port(self):
        self.assertEqual(
            normalize_article_url("https://EXAMPLE.com:443/story/"),
            "https://example.com/story",
        )

    def test_rejects_invalid_urls(self):
        invalid_urls = [
            "",
            "example.com/story",
            "file:///tmp/story",
            "https://user@x.com/a",
        ]
        for url in invalid_urls:
            with self.subTest(url=url), self.assertRaises(ValueError):
                normalize_article_url(url)


if __name__ == "__main__":
    unittest.main()
