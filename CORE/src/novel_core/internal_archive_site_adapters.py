"""Pure URL classification and bounded link resolution for supported archive sites."""

from __future__ import annotations

import codecs
import re
from dataclasses import dataclass
from datetime import datetime
from email.message import Message
from typing import Literal
from urllib.parse import SplitResult, parse_qs, urljoin, urlsplit, urlunsplit

import httpx
from bs4 import BeautifulSoup, Tag
from charset_normalizer import from_bytes

SeedKind = Literal["aggregator_index", "aggregator_article", "board_index", "thread"]

_SHITARABA_HOSTS = frozenset({"jbbs.shitaraba.net", "jbbs.livedoor.jp"})
_SHITARABA_THREAD = re.compile(
    r"^/bbs/read(?:_archive)?\.cgi/(?P<board>[A-Za-z0-9_-]+/\d+)/"
    r"(?P<thread>\d+)(?:/.*)?$"
)
_SHITARABA_BOARD = re.compile(r"^/(?P<board>[A-Za-z0-9_-]+/\d+)/?$")
_SHITARABA_STORAGE = re.compile(r"^/bbs/storage\.cgi/(?P<board>[A-Za-z0-9_-]+/\d+)/?$")
_R401_INDEX = re.compile(r"^/yaruo/categories/\d+/?$")
_FC2_ARTICLE = re.compile(r"^/blog-entry-(?P<key>\d+)\.html$")
_FC2_YARUYARABLOG_HOST = "yaruyarablog.blog.fc2.com"
_FC2_YARUONICHIJOU_HOST = "yaruonichijou.com"
_YARUOOK_HOSTS = frozenset({"yaruobook.jp", "www.yaruobook.jp"})
_SHABERUP_HOST = "shaberup.xsrv.jp"
_SHABERUP_THREAD = re.compile(
    r"^/bbs/test/read\.cgi/wizdom/(?P<thread>\d+)"
    r"(?:/\d+(?:-\d+)?)?/?$"
)
_YARUFOX_HOST = "yarufox.sakura.ne.jp"
_YARUFOX_THREAD = re.compile(
    r"^/FOX/kako/(?P<prefix4>\d{4})/(?P<prefix5>\d{5})/"
    r"(?P<thread>\d{10})\.html$"
)
_WAYBACK_HOST = "web.archive.org"
_WORDPRESS_HOST = "yaruyarablog.com"
_WAYBACK_CAPTURE = re.compile(
    r"^/web/(?P<timestamp>\d{14})(?P<id_prefix>id_)?/(?P<original>http://[^?#]+)$"
)
_WORDPRESS_ARTICLE = re.compile(r"^/[a-z0-9][a-z0-9_-]*_entry\d+\.html$")
_META_CHARSET = re.compile(
    r"<meta\b[^>]*\bcharset\s*=\s*['\"]?([^'\"\s/>;]+)", re.IGNORECASE
)
_META_CONTENT_CHARSET = re.compile(
    r"<meta\b[^>]*\bcontent\s*=\s*['\"][^'\"]*?charset\s*=\s*"
    r"['\"]?([^'\"\s/>;]+)",
    re.IGNORECASE,
)
_MAX_TARGETS = 500
_DEFAULT_MAX_TARGETS = 100
_NEXT_KINDS: dict[SeedKind, frozenset[SeedKind]] = {
    "aggregator_index": frozenset({"aggregator_article"}),
    "aggregator_article": frozenset({"thread"}),
    "board_index": frozenset({"thread"}),
    "thread": frozenset(),
}


class SiteAdapterError(ValueError):
    """A known site URL or its link-only capture could not be resolved."""

    def __init__(self, error_kind: str, message: str) -> None:
        super().__init__(message)
        self.error_kind = error_kind


@dataclass(frozen=True, slots=True)
class SiteURL:
    adapter_id: str
    canonical_url: str
    seed_kind: SeedKind


@dataclass(frozen=True, slots=True)
class SiteTargetResolution:
    targets: tuple[SiteURL, ...]
    duplicate_count: int
    truncated: bool


def identify_site_url(value: str) -> SiteURL | None:
    """Return the supported site's canonical URL and existing B1 seed kind."""
    parsed_pair = _parse_http_url(value)
    if parsed_pair is None:
        return None
    original, normalized = parsed_pair
    host = normalized.hostname
    if host is None:
        return None
    host = host.lower()
    scheme = normalized.scheme.lower()
    path = normalized.path
    query = normalized.query

    if host in _SHITARABA_HOSTS:
        thread_match = _SHITARABA_THREAD.fullmatch(path)
        if thread_match is not None:
            board = thread_match.group("board")
            thread = thread_match.group("thread")
            canonical_path = f"/bbs/read_archive.cgi/{board}/{thread}/"
            canonical = (
                _compose_url(scheme, normalized.netloc, canonical_path)
                if _has_non_default_port(normalized)
                else f"https://jbbs.shitaraba.net{canonical_path}"
            )
            return SiteURL("shitaraba", canonical, "thread")
        board_match = _SHITARABA_BOARD.fullmatch(path) or _SHITARABA_STORAGE.fullmatch(
            path
        )
        if board_match is not None:
            board = board_match.group("board")
            canonical_path = f"/{board}/"
            canonical = (
                _compose_url(scheme, normalized.netloc, canonical_path)
                if _has_non_default_port(normalized)
                else f"https://jbbs.shitaraba.net{canonical_path}"
            )
            return SiteURL("shitaraba", canonical, "board_index")

    if host == _SHABERUP_HOST:
        match = _SHABERUP_THREAD.fullmatch(path)
        if match is not None:
            thread = match.group("thread")
            canonical_path = f"/bbs/test/read.cgi/wizdom/{thread}/"
            canonical = (
                _compose_url(scheme, normalized.netloc, canonical_path)
                if _has_non_default_port(normalized)
                else f"https://{_SHABERUP_HOST}{canonical_path}"
            )
            return SiteURL("shaberup_wizdom", canonical, "thread")

    if host == _YARUFOX_HOST:
        match = _YARUFOX_THREAD.fullmatch(path)
        if (
            match is not None
            and match.group("prefix4") == match.group("thread")[:4]
            and match.group("prefix5") == match.group("thread")[:5]
        ):
            canonical = (
                _compose_url(scheme, normalized.netloc, path)
                if _has_non_default_port(normalized)
                else f"https://{_YARUFOX_HOST}{path}"
            )
            return SiteURL("yarufox", canonical, "thread")

    if host == "rss.r401.net" and _R401_INDEX.fullmatch(path) is not None:
        canonical_path = path.rstrip("/")
        return SiteURL(
            "r401",
            _compose_url(scheme, normalized.netloc, canonical_path),
            "aggregator_index",
        )

    if host in _YARUOOK_HOSTS:
        query_values = parse_qs(query)
        post_id = _numeric_query_value(query_values, "p")
        if post_id is not None:
            return SiteURL(
                "yaruobook",
                _compose_url(scheme, normalized.netloc, "/", "p=" + post_id),
                "aggregator_article",
            )
        category_id = _numeric_query_value(query_values, "cat")
        if category_id is not None:
            return SiteURL(
                "yaruobook",
                _compose_url(scheme, normalized.netloc, "/", "cat=" + category_id),
                "aggregator_index",
            )

    article_match = _FC2_ARTICLE.fullmatch(path)
    if article_match is not None and host == _FC2_YARUYARABLOG_HOST:
        canonical = _compose_url(
            scheme, normalized.netloc, f"/blog-entry-{article_match.group('key')}.html"
        )
        return SiteURL("fc2_yaruyarablog", canonical, "aggregator_article")
    if article_match is not None and host == _FC2_YARUONICHIJOU_HOST:
        canonical = _compose_url(
            scheme, normalized.netloc, f"/blog-entry-{article_match.group('key')}.html"
        )
        return SiteURL("fc2_yaruonichijou", canonical, "aggregator_article")
    if article_match is not None and host == "yarucha.blog.fc2.com":
        canonical = _compose_url(
            scheme, normalized.netloc, f"/blog-entry-{article_match.group('key')}.html"
        )
        return SiteURL("fc2", canonical, "aggregator_article")

    if host == _WAYBACK_HOST:
        wayback = _wayback_article_url(original, normalized)
        if wayback is not None:
            return SiteURL("wordpress_yaruyarablog", wayback, "aggregator_article")
    return None


def resolve_site_targets(
    page_url: str,
    html: bytes,
    *,
    base_url: str,
    content_type: str | None = None,
    max_targets: int = _DEFAULT_MAX_TARGETS,
) -> SiteTargetResolution:
    """Extract supported next-step hrefs in document order from a bounded HTML page."""
    if not isinstance(html, bytes):
        raise SiteAdapterError("invalid_html", "HTML capture must be bytes")
    if (
        not isinstance(max_targets, int)
        or isinstance(max_targets, bool)
        or not 0 <= max_targets <= _MAX_TARGETS
    ):
        raise ValueError(f"max_targets must be between 0 and {_MAX_TARGETS}")
    page = identify_site_url(page_url)
    base = identify_site_url(base_url)
    if page is None:
        raise SiteAdapterError(
            "unsupported_page_url", "Page URL is not a supported site URL"
        )
    if base is None:
        raise SiteAdapterError(
            "unsupported_base_url", "Base URL is not a supported site URL"
        )
    if page.adapter_id != base.adapter_id or page.seed_kind != base.seed_kind:
        raise SiteAdapterError(
            "page_scope_mismatch", "Final URL does not match the supported page scope"
        )
    if not _NEXT_KINDS[page.seed_kind]:
        return SiteTargetResolution((), 0, False)

    try:
        text = _decode_html(html, content_type)
    except (LookupError, UnicodeDecodeError, OSError, ValueError) as error:
        raise SiteAdapterError(
            "html_decode_failed", "HTML could not be decoded without data loss"
        ) from error
    soup = BeautifulSoup(text, "html.parser")
    effective_base = _effective_base(soup, base_url)
    targets: list[SiteURL] = []
    seen: set[str] = set()
    duplicate_count = 0
    truncated = False
    for href in _candidate_hrefs(page, soup):
        resolved = _resolve_href(effective_base, href)
        if resolved is None:
            continue
        target = identify_site_url(resolved)
        if target is None or target.seed_kind not in _NEXT_KINDS[page.seed_kind]:
            continue
        if target.canonical_url in seen:
            duplicate_count += 1
            continue
        seen.add(target.canonical_url)
        if len(targets) >= max_targets:
            truncated = True
            continue
        targets.append(target)
    return SiteTargetResolution(tuple(targets), duplicate_count, truncated)


def _parse_http_url(value: str) -> tuple[SplitResult, SplitResult] | None:
    if not isinstance(value, str) or not value or value != value.strip():
        return None
    try:
        original = urlsplit(value)
        parsed = httpx.URL(value)
    except httpx.InvalidURL, TypeError, ValueError:
        return None
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not parsed.host:
        return None
    if parsed.username or parsed.password:
        return None
    normalized = urlsplit(str(parsed.copy_with(fragment=None)))
    return original, normalized


def _compose_url(scheme: str, authority: str, path: str, query: str = "") -> str:
    return str(httpx.URL(urlunsplit((scheme, authority, path or "/", query, ""))))


def _has_non_default_port(parts: SplitResult) -> bool:
    port = parts.port
    default_port = 80 if parts.scheme == "http" else 443
    return port is not None and port != default_port


def _numeric_query_value(query: dict[str, list[str]], key: str) -> str | None:
    values = query.get(key, [])
    if len(values) != 1 or not values[0].isdecimal():
        return None
    return values[0]


def _wayback_article_url(original: SplitResult, normalized: SplitResult) -> str | None:
    if (
        original.query
        or original.fragment
        or original.port is not None
        or normalized.query
    ):
        return None
    capture = _WAYBACK_CAPTURE.fullmatch(normalized.path)
    if capture is None:
        return None
    timestamp = capture.group("timestamp")
    try:
        datetime.strptime(timestamp, "%Y%m%d%H%M%S")
    except ValueError:
        return None
    try:
        article = urlsplit(capture.group("original"))
        article_port = article.port
    except ValueError:
        return None
    if (
        article.scheme != "http"
        or article.hostname is None
        or article.hostname.lower() != _WORDPRESS_HOST
        or article.username is not None
        or article.password is not None
        or article_port not in {None, 80}
        or article.query
        or article.fragment
        or _WORDPRESS_ARTICLE.fullmatch(article.path) is None
    ):
        return None
    return _compose_url(normalized.scheme, normalized.netloc, normalized.path)


def _effective_base(soup: BeautifulSoup, base_url: str) -> str:
    base_tag = soup.find("base", href=True)
    href = base_tag.get("href") if isinstance(base_tag, Tag) else None
    if not isinstance(href, str) or not href.strip():
        return base_url
    resolved = _resolve_http_url(base_url, href)
    return base_url if resolved is None else resolved


def _resolve_http_url(base_url: str, href: str) -> str | None:
    try:
        candidate = urljoin(base_url, href.strip())
    except TypeError, ValueError:
        return None
    parsed_pair = _parse_http_url(candidate)
    if parsed_pair is None:
        return None
    return str(httpx.URL(candidate).copy_with(fragment=None))


def _resolve_href(base_url: str, href: str) -> str | None:
    if not href.strip() or href.lstrip().startswith("#"):
        return None
    return _resolve_http_url(base_url, href)


def _candidate_hrefs(page: SiteURL, soup: BeautifulSoup) -> tuple[str, ...]:
    anchors: list[Tag] = []
    if page.adapter_id == "r401" and page.seed_kind == "aggregator_index":
        for card in soup.select(".item"):
            classes = card.get("class")
            if isinstance(classes, list) and "item-cat" in classes:
                continue
            anchor = card.select_one(".item-name a[href]")
            if not isinstance(anchor, Tag):
                anchor = card.find("a", href=True)
            if isinstance(anchor, Tag):
                anchors.append(anchor)
    elif page.adapter_id == "yaruobook" and page.seed_kind == "aggregator_index":
        main = soup.select_one("#main")
        if isinstance(main, Tag):
            for card in main.select("article.entry-card"):
                anchor = card.find_parent("a", href=True)
                if isinstance(anchor, Tag):
                    anchors.append(anchor)
    elif page.adapter_id == "shitaraba" and page.seed_kind == "board_index":
        anchors.extend(
            anchor
            for anchor in soup.find_all("a", href=True)
            if isinstance(anchor, Tag)
        )
    elif page.seed_kind == "aggregator_article":
        anchors.extend(_article_thread_anchors(page, soup))
    return tuple(
        href for anchor in anchors if isinstance((href := anchor.get("href")), str)
    )


def _article_thread_anchors(page: SiteURL, soup: BeautifulSoup) -> tuple[Tag, ...]:
    if page.adapter_id == "fc2":
        return ()
    if page.adapter_id == "yaruobook":
        main = soup.select_one("#main")
        if not isinstance(main, Tag):
            return ()
        article = next(
            (
                item
                for item in main.select("article")
                if isinstance(item.select_one("h1.entry-title"), Tag)
                and isinstance(item.select_one(".entry-content"), Tag)
            ),
            None,
        )
        if not isinstance(article, Tag):
            return ()
        return tuple(
            anchor
            for anchor in article.select("a[href]")
            if anchor.find_parent("dd", class_="author-res") is None
        )
    if page.adapter_id == "fc2_yaruyarablog":
        entries = tuple(
            entry
            for entry in soup.select(".entry")
            if isinstance(entry.select_one(".entry_text .aa"), Tag)
        )
        if len(entries) != 1:
            return ()
        entry = entries[0]
        content_root = entry.select_one(".entry_text .aa")
        if not isinstance(content_root, Tag):
            return ()
        return tuple(
            anchor
            for anchor in entry.select("a[href]")
            if content_root not in anchor.parents and not _inside_link_group(anchor)
        )
    if page.adapter_id == "fc2_yaruonichijou":
        outline = soup.select_one(".ently_outline")
        if not isinstance(outline, Tag):
            return ()
        content_root = outline.select_one(".ently_text")
        if not isinstance(content_root, Tag):
            return ()
        return tuple(
            anchor for anchor in outline.select("a[href]") if isinstance(anchor, Tag)
        )
    if page.adapter_id == "wordpress_yaruyarablog":
        captures: list[Tag] = []
        for article in soup.find_all("article"):
            roots = [
                item for item in article.select(".aa, #aa") if isinstance(item, Tag)
            ]
            if not roots:
                legacy = article.find(id="single_body")
                if isinstance(legacy, Tag):
                    roots = [legacy]
            captures.extend(roots)
        if len(captures) != 1:
            return ()
        return tuple(
            anchor
            for anchor in captures[0].select("a[href]")
            if not _inside_wordpress_exclusion(anchor)
        )
    return ()


def _inside_link_group(anchor: Tag) -> bool:
    link_groups = {"page_navi", "relate_dl", "entry_navi"}
    for parent in anchor.parents:
        if not isinstance(parent, Tag):
            continue
        classes = parent.get("class")
        if isinstance(classes, str):
            class_values = {classes}
        elif isinstance(classes, list):
            class_values = {str(value) for value in classes}
        else:
            class_values = set()
        if link_groups.intersection(class_values):
            return True
    return False


def _inside_wordpress_exclusion(anchor: Tag) -> bool:
    excluded_ids = {
        "comment",
        "comments",
        "comment-list",
        "comment-form",
        "respond",
        "wm-ipp",
        "wm-ipp-base",
        "wayback-toolbar",
    }
    excluded_classes = {
        "nav",
        "singlenavi",
        "sns",
        "ads-single-bottom",
        "comment",
        "comments",
        "comment-list",
        "comment-form",
        "wayback-toolbar",
    }
    for parent in anchor.parents:
        if not isinstance(parent, Tag):
            continue
        parent_id = parent.get("id")
        classes = parent.get("class")
        if isinstance(classes, str):
            class_values = {classes}
        elif isinstance(classes, list):
            class_values = {str(value) for value in classes}
        else:
            class_values = set()
        if (
            parent.name == "nav"
            or (isinstance(parent_id, str) and parent_id in excluded_ids)
            or bool(excluded_classes.intersection(class_values))
        ):
            return True
    return False


def _decode_html(content: bytes, content_type: str | None) -> str:
    candidates: list[str] = []
    if content.startswith(codecs.BOM_UTF32_LE) or content.startswith(
        codecs.BOM_UTF32_BE
    ):
        candidates.append("utf-32")
    elif content.startswith(codecs.BOM_UTF8):
        candidates.append("utf-8-sig")
    elif content.startswith(codecs.BOM_UTF16_LE) or content.startswith(
        codecs.BOM_UTF16_BE
    ):
        candidates.append("utf-16")
    if content_type:
        message = Message()
        message["content-type"] = content_type
        charset = message.get_content_charset()
        if charset:
            candidates.append(charset)
    sample = content[:8192].decode("ascii", errors="ignore")
    match = _META_CHARSET.search(sample) or _META_CONTENT_CHARSET.search(sample)
    if match is not None:
        candidates.append(match.group(1))

    seen: set[str] = set()
    for label in (*candidates, "utf-8"):
        try:
            canonical = codecs.lookup(label).name
        except LookupError:
            continue
        variants = (canonical, "cp932") if canonical == "shift_jis" else (canonical,)
        for variant in variants:
            if variant in seen:
                continue
            seen.add(variant)
            try:
                return content.decode(variant, errors="strict")
            except LookupError, UnicodeDecodeError:
                continue

    detected = from_bytes(content).best()
    if detected is not None and detected.encoding:
        try:
            return content.decode(
                codecs.lookup(detected.encoding).name, errors="strict"
            )
        except LookupError, UnicodeDecodeError:
            pass
    raise UnicodeDecodeError(
        "html", content, 0, len(content), "no lossless HTML encoding"
    )
