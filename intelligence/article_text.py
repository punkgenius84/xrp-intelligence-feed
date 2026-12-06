"""Fetch full article text for the items the AI is about to analyze.

Most feeds hand the analyst only a headline and a one-line summary, which is why
write-ups used to be thin. Before analysis, each selected item whose summary is short
gets its page fetched and the main article text extracted (stdlib only, no new
dependencies). Google News links are skipped: they are encoded redirects, not articles.
A failed fetch never blocks analysis; the item keeps its original summary.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
import os
import re
from urllib.parse import urlsplit

from discovery.http import BoundedHttpClient, DiscoveryHttpError

MAX_BODY_CHARS = 8_000
MIN_USEFUL_CHARS = 300
SHORT_SUMMARY_CHARS = 1_500
SKIP_HOSTS = {"news.google.com"}
_SKIP_TAGS = {"script", "style", "noscript", "nav", "header", "footer", "aside", "form", "svg", "button"}
_TEXT_TAGS = {"p", "h2", "h3", "li", "blockquote"}


class _ArticleParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.skip_depth = 0
        self.main_depth = 0
        self.text_depth = 0
        self.buffer: list[str] = []
        self.main_blocks: list[str] = []
        self.all_blocks: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP_TAGS:
            self.skip_depth += 1
        elif tag in {"article", "main"}:
            self.main_depth += 1
        elif tag in _TEXT_TAGS and not self.skip_depth:
            if self.text_depth == 0:
                self.buffer = []
            self.text_depth += 1

    def handle_endtag(self, tag):
        if tag in _SKIP_TAGS and self.skip_depth:
            self.skip_depth -= 1
        elif tag in {"article", "main"} and self.main_depth:
            self.main_depth -= 1
        elif tag in _TEXT_TAGS and self.text_depth:
            self.text_depth -= 1
            if self.text_depth == 0:
                block = " ".join("".join(self.buffer).split())
                if len(block) >= 40:
                    self.all_blocks.append(block)
                    if self.main_depth:
                        self.main_blocks.append(block)

    def handle_data(self, data):
        if self.text_depth and not self.skip_depth:
            self.buffer.append(data)


def extract_article_text(html: str) -> str:
    parser = _ArticleParser()
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # malformed markup: use whatever was collected
        pass
    blocks = parser.main_blocks if sum(map(len, parser.main_blocks)) >= MIN_USEFUL_CHARS else parser.all_blocks
    seen: set[str] = set()
    unique = []
    for block in blocks:
        if block not in seen:
            seen.add(block)
            unique.append(block)
    text = "\n".join(unique)
    return text[:MAX_BODY_CHARS]


def extract_focus_passages(html: str, terms: list[str], *, max_chars: int = MAX_BODY_CHARS) -> str:
    """Paragraphs that mention any focus term, plus their neighbours, in document order.

    A 10-Q can be hundreds of pages; the one XRP paragraph matters, not page one.
    """
    parser = _ArticleParser()
    try:
        parser.feed(html)
        parser.close()
    except Exception:
        pass
    blocks = parser.all_blocks
    patterns = [re.compile(r"(?<![\w])" + re.escape(term) + r"(?![\w])", re.IGNORECASE) for term in terms if term]
    keep: set[int] = set()
    for index, block in enumerate(blocks):
        if any(pattern.search(block) for pattern in patterns):
            keep.update({index - 1, index, index + 1})
    picked = [blocks[i] for i in sorted(keep) if 0 <= i < len(blocks)]
    text = "\n".join(dict.fromkeys(picked))
    return text[:max_chars]


def _decode(content: bytes, content_type: str) -> str:
    match = re.search(r"charset=([\w-]+)", content_type or "", re.IGNORECASE)
    for encoding in ([match.group(1)] if match else []) + ["utf-8"]:
        try:
            return content.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return content.decode("utf-8", errors="replace")


def _needs_body(item) -> bool:
    url = str(getattr(item, "url", "") or "")
    host = (urlsplit(url).hostname or "").casefold()
    return (
        url.startswith("https://")
        and host not in SKIP_HOSTS
        and len(str(getattr(item, "summary", "") or "")) < SHORT_SUMMARY_CHARS
    )


def attach_article_text(items, *, client: BoundedHttpClient | None = None, workers: int = 6,
                        log=print) -> int:
    """Append extracted article text to each eligible item's summary. Returns count enriched."""
    targets = [item for item in items if _needs_body(item)]
    if not targets:
        return 0
    http = client or BoundedHttpClient(
        user_agent="XRPIntelligenceFeed/0.5 (+article reader for analysis)",
        timeout=(5.0, 15.0), max_bytes=1_500_000, max_attempts=2,
    )
    # SEC fair-access rules want a contact address (set via the SEC_CONTACT_EMAIL
    # repository variable), and filings are big documents.
    contact = os.environ.get("SEC_CONTACT_EMAIL", "").strip() or "contact-unset"
    sec_http = client or BoundedHttpClient(
        user_agent=f"XRPIntelligenceFeed/0.5 {contact}",
        timeout=(5.0, 30.0), max_bytes=12_000_000, max_attempts=2,
    )

    def fetch(item):
        host = (urlsplit(item.url).hostname or "").casefold()
        focus = list((getattr(item, "source_native_metadata", None) or {}).get("focus_terms") or [])
        try:
            response = (sec_http if host.endswith("sec.gov") else http).get(item.url)
        except DiscoveryHttpError:
            return item, ""
        if response.status_code != 200:
            return item, ""
        content_type = response.headers.get("content-type", "") or response.headers.get("Content-Type", "")
        if content_type and "html" not in content_type.casefold():
            return item, ""
        page = _decode(response.content, content_type)
        if focus:
            return item, extract_focus_passages(page, focus) or extract_article_text(page)
        return item, extract_article_text(page)

    enriched = 0
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(targets)))) as pool:
        for item, body in pool.map(fetch, targets):
            if len(body) < MIN_USEFUL_CHARS:
                continue
            original = str(item.summary or "").strip()
            item.summary = (original + "\n\n" if original else "") + "ARTICLE TEXT:\n" + body
            enriched += 1
    log(f"Article text: attached full text to {enriched}/{len(targets)} eligible item(s) "
        f"({len(items) - len(targets)} skipped: Google News link or already long)")
    return enriched
