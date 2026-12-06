from types import SimpleNamespace

from discovery.http import DiscoveryHttpError, HttpResponse
from intelligence.article_text import attach_article_text, extract_article_text

PAGE = """<html><head><script>var x = 'ignore me';</script></head><body>
<header><nav><p>Home About Contact Subscribe to our newsletter today please</p></nav></header>
<article>
  <h1>Yapi Kredi and Ripple partner</h1>
  <p>Yapı Kredi, one of Türkiye's largest private banks, has selected Ripple Custody to power institutional digital asset safekeeping.</p>
  <p>The bank plans to offer custody to corporate clients first, with support for multiple networks including the XRP Ledger.</p>
  <p>Ripple said the deployment follows its acquisition of Metaco and expands its footprint in the region considerably.</p>
</article>
<footer><p>Copyright 2026 Ripple Labs Inc. All rights reserved worldwide forever.</p></footer>
</body></html>"""


def test_extracts_article_paragraphs_and_drops_nav_footer_scripts():
    text = extract_article_text(PAGE)
    assert "selected Ripple Custody" in text
    assert "XRP Ledger" in text
    assert "newsletter" not in text and "Copyright" not in text and "ignore me" not in text


class FakeClient:
    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    def get(self, url):
        self.calls.append(url)
        page = self.pages.get(url)
        if page is None:
            raise DiscoveryHttpError("boom", kind="timeout")
        return HttpResponse(200, {"content-type": "text/html; charset=utf-8"}, page.encode(), url)


def item(url, summary="Short summary."):
    return SimpleNamespace(url=url, summary=summary)


def test_attaches_text_skips_google_news_and_survives_failures():
    ok = item("https://ripple.com/press/yapi")
    google = item("https://news.google.com/rss/articles/CBMi123")
    broken = item("https://example.com/down")
    long_one = item("https://example.com/long", summary="x" * 2000)
    client = FakeClient({"https://ripple.com/press/yapi": PAGE})
    count = attach_article_text([ok, google, broken, long_one], client=client, log=lambda _: None)
    assert count == 1
    assert ok.summary.startswith("Short summary.\n\nARTICLE TEXT:\n")
    assert "selected Ripple Custody" in ok.summary
    assert google.summary == "Short summary." and broken.summary == "Short summary."
    assert "https://news.google.com/rss/articles/CBMi123" not in client.calls
    assert "https://example.com/long" not in client.calls


def test_focus_passages_pull_the_xrp_paragraph_out_of_a_long_filing():
    from intelligence.article_text import extract_focus_passages
    filler = "".join(f"<p>Routine disclosure paragraph number {i} about interest rate risk and loan loss reserves.</p>" for i in range(400))
    html = (f"<html><body>{filler}<p>Liquidity discussion before the key passage continues here at length.</p>"
            "<p>During the quarter the Company began settling certain cross-border payments using XRP through Ripple Payments.</p>"
            f"<p>Management will evaluate expanding this program in 2027 subject to regulatory approval.</p>{filler}</body></html>")
    text = extract_focus_passages(html, ["XRP"])
    assert "settling certain cross-border payments using XRP" in text
    assert "Management will evaluate expanding" in text  # neighbour kept for context
    assert "number 3 about" not in text
