from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from novel_core.internal_archive_site_acquisition import (
    SiteAcquisitionResult,
    acquire_site_sources,
)
from novel_core.internal_archive_site_adapters import (
    SiteAdapterError,
    identify_site_url,
    resolve_site_targets,
)
from novel_core.internal_archive_source_store import InternalArchiveSourceStore

PUBLIC_IP = "93.184.216.34"


def _store(tmp_path: Path) -> InternalArchiveSourceStore:
    return InternalArchiveSourceStore.initialize(
        tmp_path / "internal-workspace", workspace_id=str(uuid4())
    )


def _counts(store: InternalArchiveSourceStore) -> tuple[int, int, int]:
    with closing(sqlite3.connect(store.database_path)) as connection:
        return tuple(
            int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            for table in ("sources", "source_captures", "raw_artifacts")
        )


@pytest.mark.parametrize(
    ("url", "adapter_id", "seed_kind", "canonical_url"),
    [
        (
            "http://jbbs.livedoor.jp/bbs/read.cgi/otaku/99/12345/l50#top",
            "shitaraba",
            "thread",
            "https://jbbs.shitaraba.net/bbs/read_archive.cgi/otaku/99/12345/",
        ),
        (
            "https://jbbs.shitaraba.net/bbs/storage.cgi/otaku/99/?page=old",
            "shitaraba",
            "board_index",
            "https://jbbs.shitaraba.net/otaku/99/",
        ),
        (
            "https://shaberup.xsrv.jp/bbs/test/read.cgi/wizdom/12345/100-150",
            "shaberup_wizdom",
            "thread",
            "https://shaberup.xsrv.jp/bbs/test/read.cgi/wizdom/12345/",
        ),
        (
            "https://yarufox.sakura.ne.jp/FOX/kako/1234/12345/1234567890.html?view=all",
            "yarufox",
            "thread",
            "https://yarufox.sakura.ne.jp/FOX/kako/1234/12345/1234567890.html",
        ),
        (
            "https://rss.r401.net/yaruo/categories/15204/",
            "r401",
            "aggregator_index",
            "https://rss.r401.net/yaruo/categories/15204",
        ),
        (
            "https://www.yaruobook.jp/?cat=900&utm_source=fixture",
            "yaruobook",
            "aggregator_index",
            "https://www.yaruobook.jp/?cat=900",
        ),
        (
            "https://yaruobook.jp/?p=900001#comments",
            "yaruobook",
            "aggregator_article",
            "https://yaruobook.jp/?p=900001",
        ),
        (
            "http://yarucha.blog.fc2.com/blog-entry-1015.html?ref=fixture",
            "fc2",
            "aggregator_article",
            "http://yarucha.blog.fc2.com/blog-entry-1015.html",
        ),
        (
            "http://yaruyarablog.blog.fc2.com/blog-entry-1.html",
            "fc2_yaruyarablog",
            "aggregator_article",
            "http://yaruyarablog.blog.fc2.com/blog-entry-1.html",
        ),
        (
            "https://yaruonichijou.com/blog-entry-27649.html",
            "fc2_yaruonichijou",
            "aggregator_article",
            "https://yaruonichijou.com/blog-entry-27649.html",
        ),
        (
            "https://web.archive.org/web/20201231235959id_/http://yaruyarablog.com/foo_entry7.html",
            "wordpress_yaruyarablog",
            "aggregator_article",
            "https://web.archive.org/web/20201231235959id_/http://yaruyarablog.com/foo_entry7.html",
        ),
    ],
)
def test_site_url_identity_preserves_supported_roles_and_normalizes_urls(
    url: str, adapter_id: str, seed_kind: str, canonical_url: str
) -> None:
    identified = identify_site_url(url)

    assert identified is not None
    assert identified.adapter_id == adapter_id
    assert identified.seed_kind == seed_kind
    assert identified.canonical_url == canonical_url


@pytest.mark.parametrize(
    "url",
    [
        "file:///private/source.html",
        "https://outside.example/blog-entry-1015.html",
        "https://yaruyarablog.blog.fc2.com/blog-category-14.html",
        "https://yarufox.sakura.ne.jp/FOX/kako/9999/12345/1234567890.html",
        "https://yaruobook.jp/?p=1&p=2",
        "https://user:pass@yaruobook.jp/?cat=1",
        "https://web.archive.org/web/20200230000000/http://yaruyarablog.com/foo_entry7.html",
    ],
)
def test_unknown_or_invalid_site_urls_are_not_classified(url: str) -> None:
    assert identify_site_url(url) is None


def test_site_url_rules_keep_non_default_ports_for_b3_to_validate() -> None:
    identified = identify_site_url("https://rss.r401.net:8443/yaruo/categories/15204")

    assert identified is not None
    assert identified.seed_kind == "aggregator_index"
    assert identified.canonical_url == (
        "https://rss.r401.net:8443/yaruo/categories/15204"
    )


def test_yaruobook_index_keeps_card_order_and_deduplicates_canonical_urls() -> None:
    html = b"""<html><body>
      <nav><a href="?p=900099">sidebar item</a></nav>
      <div id="main">
        <a href="?p=900001"><article class="entry-card">first</article></a>
        <a href="/?p=900002"><article class="entry-card">second</article></a>
        <a href="?p=900001&utm_source=fixture">
          <article class="entry-card">duplicate</article>
        </a>
      </div>
    </body></html>"""

    result = resolve_site_targets(
        "https://yaruobook.jp/?cat=900",
        html,
        base_url="https://www.yaruobook.jp/archive/?cat=900",
    )

    assert [item.canonical_url for item in result.targets] == [
        "https://www.yaruobook.jp/?p=900001",
        "https://www.yaruobook.jp/?p=900002",
    ]
    assert [item.seed_kind for item in result.targets] == [
        "aggregator_article",
        "aggregator_article",
    ]
    assert result.duplicate_count == 1
    assert result.truncated is False


def test_r401_index_accepts_only_supported_article_urls_in_item_order() -> None:
    html = b"""<html><body>
      <div class="item item-cat"><a href="http://yarucha.blog.fc2.com/blog-entry-0.html">category</a></div>
      <div class="item item-grid"><div class="item-name">
        <a href="http://yaruyarablog.blog.fc2.com/blog-entry-1.html">one</a>
      </div></div>
      <div class="item">
        <a href="https://mirror.example/story/2">unsupported mirror</a>
      </div>
      <div class="item"><a href="http://yaruyarablog.blog.fc2.com/blog-entry-1.html">duplicate</a></div>
      <a href="http://yaruyarablog.blog.fc2.com/blog-entry-9.html">outside item</a>
    </body></html>"""

    result = resolve_site_targets(
        "https://rss.r401.net/yaruo/categories/15204",
        html,
        base_url="https://rss.r401.net/yaruo/categories/15204",
    )

    assert [item.canonical_url for item in result.targets] == [
        "http://yaruyarablog.blog.fc2.com/blog-entry-1.html"
    ]
    assert result.duplicate_count == 1
    assert result.truncated is False


def test_shitaraba_board_resolves_relative_thread_links_and_deduplicates_ranges() -> (
    None
):
    html = b"""<html><body><table>
      <tr><td><a href="/bbs/read.cgi/otaku/99/12345/l50">first</a>
      <a href="/bbs/read_archive.cgi/otaku/99/12345/">same thread</a></td></tr>
      <tr><td><a href="https://jbbs.livedoor.jp/bbs/read.cgi/otaku/99/54321/20">second</a></td></tr>
    </table></body></html>"""

    result = resolve_site_targets(
        "https://jbbs.shitaraba.net/otaku/99/",
        html,
        base_url="https://jbbs.shitaraba.net/otaku/99/",
    )

    assert [item.canonical_url for item in result.targets] == [
        "https://jbbs.shitaraba.net/bbs/read_archive.cgi/otaku/99/12345/",
        "https://jbbs.shitaraba.net/bbs/read_archive.cgi/otaku/99/54321/",
    ]
    assert [item.seed_kind for item in result.targets] == ["thread", "thread"]
    assert result.duplicate_count == 1


def test_article_thread_targets_are_link_only_and_respect_existing_content_scope() -> (
    None
):
    html = b"""<html><body><div class="entry">
      <a href="https://jbbs.shitaraba.net/bbs/read.cgi/otaku/99/11111/">
        source thread
      </a>
      <div class="entry_text"><div class="aa">
        <a href="https://jbbs.shitaraba.net/bbs/read.cgi/otaku/99/22222/">
          quoted link
        </a>
      </div></div>
      <div class="page_navi"><a href="https://jbbs.shitaraba.net/bbs/read.cgi/otaku/99/33333/">nav</a></div>
    </div></body></html>"""

    result = resolve_site_targets(
        "http://yaruyarablog.blog.fc2.com/blog-entry-1.html",
        html,
        base_url="http://yaruyarablog.blog.fc2.com/blog-entry-1.html",
    )

    assert [item.canonical_url for item in result.targets] == [
        "https://jbbs.shitaraba.net/bbs/read_archive.cgi/otaku/99/11111/"
    ]
    assert result.targets[0].seed_kind == "thread"


def test_yaruobook_article_excludes_author_response_and_unrelated_navigation() -> None:
    html = b"""<html><body><div id="main"><article>
      <h1 class="entry-title">fixture</h1><div class="entry-content">
        <a href="https://jbbs.shitaraba.net/bbs/read.cgi/otaku/99/11111/40">thread</a>
        <dd class="author-res">
          <a href="https://jbbs.shitaraba.net/bbs/read.cgi/otaku/99/22222/">
            author response
          </a>
        </dd>
      </div></article></div>
      <a href="https://jbbs.shitaraba.net/bbs/read.cgi/otaku/99/33333/">outside</a>
    </body></html>"""

    result = resolve_site_targets(
        "https://yaruobook.jp/?p=900001",
        html,
        base_url="https://yaruobook.jp/?p=900001",
    )

    assert [item.canonical_url for item in result.targets] == [
        "https://jbbs.shitaraba.net/bbs/read_archive.cgi/otaku/99/11111/"
    ]


def test_fc2_and_thread_link_resolution_stays_with_supported_page_roles() -> None:
    fc2_html = b"""<html><body><div class="ently_outline"><div class="ently_text">
      <a href="https://jbbs.shitaraba.net/bbs/read.cgi/otaku/99/11111/">
        original thread
      </a>
    </div></div></body></html>"""
    fc2_result = resolve_site_targets(
        "https://yaruonichijou.com/blog-entry-27649.html",
        fc2_html,
        base_url="https://yaruonichijou.com/blog-entry-27649.html",
    )
    terminal_result = resolve_site_targets(
        "https://yarufox.sakura.ne.jp/FOX/kako/1234/12345/1234567890.html",
        b"<html><body><a href='/FOX/'>board index</a></body></html>",
        base_url="https://yarufox.sakura.ne.jp/FOX/kako/1234/12345/1234567890.html",
    )

    assert [item.canonical_url for item in fc2_result.targets] == [
        "https://jbbs.shitaraba.net/bbs/read_archive.cgi/otaku/99/11111/"
    ]
    assert terminal_result.targets == ()


def test_wayback_wordpress_extracts_only_thread_links_from_article_body() -> None:
    page_url = (
        "https://web.archive.org/web/20201231235959/"
        "http://yaruyarablog.com/foo_entry7.html"
    )
    html = b"""<html><body><article><div class="aa">
      <a href="https://jbbs.shitaraba.net/bbs/read.cgi/otaku/99/11111/">thread</a>
      <div class="comment"><a href="https://jbbs.shitaraba.net/bbs/read.cgi/otaku/99/22222/">comment</a></div>
    </div></article></body></html>"""

    result = resolve_site_targets(page_url, html, base_url=page_url)

    assert [item.canonical_url for item in result.targets] == [
        "https://jbbs.shitaraba.net/bbs/read_archive.cgi/otaku/99/11111/"
    ]


def test_charset_header_decodes_shift_jis_links_without_changing_raw_capture() -> None:
    html = """<html><body><div id="main">
      <a href="?p=900001"><article class="entry-card">架空の記事</article></a>
    </div></body></html>""".encode("cp932")

    result = resolve_site_targets(
        "https://yaruobook.jp/?cat=900",
        html,
        base_url="https://yaruobook.jp/?cat=900",
        content_type="text/html; charset=shift_jis",
    )

    assert [item.canonical_url for item in result.targets] == [
        "https://yaruobook.jp/?p=900001"
    ]


def test_target_limit_is_explicit_and_page_scope_mismatch_is_rejected() -> None:
    html = b"""<html><body><div id="main">
      <a href="?p=1"><article class="entry-card">one</article></a>
      <a href="?p=2"><article class="entry-card">two</article></a>
    </div></body></html>"""
    limited = resolve_site_targets(
        "https://yaruobook.jp/?cat=9",
        html,
        base_url="https://yaruobook.jp/?cat=9",
        max_targets=1,
    )

    assert [item.canonical_url for item in limited.targets] == [
        "https://yaruobook.jp/?p=1"
    ]
    assert limited.truncated is True
    with pytest.raises(SiteAdapterError, match="scope"):
        resolve_site_targets(
            "https://yaruobook.jp/?cat=9",
            html,
            base_url="https://rss.r401.net/yaruo/categories/9",
        )


def test_acquire_site_sources_uses_b3_redirects_order_and_idempotent_raw_store(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    index_html = b"""<html><body><div id="main">
      <a href="/?p=900001"><article class="entry-card">first</article></a>
      <a href="/?p=900001&utm_source=fixture">
        <article class="entry-card">duplicate</article>
      </a>
    </div></body></html>"""
    article_html = b"""<html><body><div id="main"><article>
      <h1 class="entry-title">fixture</h1><div class="entry-content">
        <a href="https://jbbs.shitaraba.net/bbs/read.cgi/otaku/99/12345/40">thread</a>
      </div></article></div></body></html>"""
    thread_html = b"<html><title>raw thread bytes</title></html>"
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        seen.append(url)
        if (
            request.url.host == "yaruobook.jp"
            and request.url.params.get("cat") == "900"
        ):
            return httpx.Response(
                200,
                headers={"content-type": "text/html; charset=utf-8"},
                stream=httpx.ByteStream(index_html),
                request=request,
            )
        if (
            request.url.host == "yaruobook.jp"
            and request.url.params.get("p") == "900001"
        ):
            return httpx.Response(
                302,
                headers={"location": "https://www.yaruobook.jp/?p=900001"},
                request=request,
            )
        if request.url.host == "www.yaruobook.jp":
            return httpx.Response(
                200,
                headers={"content-type": "text/html; charset=utf-8"},
                stream=httpx.ByteStream(article_html),
                request=request,
            )
        if request.url.host == "jbbs.shitaraba.net":
            return httpx.Response(
                200,
                headers={"content-type": "text/html"},
                stream=httpx.ByteStream(thread_html),
                request=request,
            )
        return httpx.Response(404, request=request)

    def run() -> SiteAcquisitionResult:
        return acquire_site_sources(
            ["https://yaruobook.jp/?cat=900"],
            store,
            transport_factory=lambda: httpx.MockTransport(handler),
            address_resolver=lambda _host, _port: (PUBLIC_IP,),
        )

    first = run()
    second = run()

    assert first.status == "succeeded"
    assert [item.seed_kind for item in first.items] == [
        "aggregator_index",
        "aggregator_article",
        "thread",
    ]
    assert [item.depth for item in first.items] == [0, 1, 2]
    assert [item.stored.capture.final_url for item in first.items if item.stored] == [
        "https://yaruobook.jp/?cat=900",
        "https://www.yaruobook.jp/?p=900001",
        "https://jbbs.shitaraba.net/bbs/read_archive.cgi/otaku/99/12345/",
    ]
    assert first.duplicate_count == 1
    assert [item.stored.reused for item in second.items if item.stored] == [
        True,
        True,
        True,
    ]
    assert seen.count("https://yaruobook.jp/?p=900001") == 2
    thread_capture = first.items[-1].stored
    assert thread_capture is not None
    assert store.read_raw(thread_capture.capture.artifact.sha256) == thread_html
    assert _counts(store) == (3, 3, 3)


def test_site_acquisition_keeps_successful_captures_when_one_target_fails(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    index_html = b"""<html><body>
      <div class="item"><div class="item-name"><a href="http://yaruyarablog.blog.fc2.com/blog-entry-1.html">one</a></div></div>
      <div class="item"><div class="item-name"><a href="http://yaruyarablog.blog.fc2.com/blog-entry-2.html">two</a></div></div>
    </body></html>"""
    article_html = b"""<html><body><div class="entry">
      <a href="https://jbbs.shitaraba.net/bbs/read.cgi/otaku/99/11111/">thread</a>
      <div class="entry_text"><div class="aa">post body</div></div>
    </div></body></html>"""
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if request.url.host == "rss.r401.net":
            return httpx.Response(
                200, stream=httpx.ByteStream(index_html), request=request
            )
        if request.url.path.endswith("blog-entry-1.html"):
            return httpx.Response(
                200, stream=httpx.ByteStream(article_html), request=request
            )
        if request.url.path.endswith("blog-entry-2.html"):
            return httpx.Response(
                503, content=b"failure body not stored", request=request
            )
        if request.url.host == "jbbs.shitaraba.net":
            return httpx.Response(
                200, stream=httpx.ByteStream(b"thread raw"), request=request
            )
        return httpx.Response(404, request=request)

    result = acquire_site_sources(
        ["https://rss.r401.net/yaruo/categories/15204"],
        store,
        transport_factory=lambda: httpx.MockTransport(handler),
        address_resolver=lambda _host, _port: (PUBLIC_IP,),
    )

    assert result.status == "partial"
    assert [item.depth for item in result.items] == [0, 1, 1, 2]
    assert result.items[2].acquisition_error_kind == "http_status"
    assert result.items[2].stored is None
    assert [item.stored.source.seed_kind for item in result.items if item.stored] == [
        "aggregator_index",
        "aggregator_article",
        "thread",
    ]
    assert "http://yaruyarablog.blog.fc2.com/blog-entry-2.html" in seen
    assert _counts(store) == (3, 3, 3)


def test_unknown_explicit_url_is_reported_without_network_access(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    requests = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        return httpx.Response(200, request=request)

    result = acquire_site_sources(
        ["https://outside.example/source"],
        store,
        transport_factory=lambda: httpx.MockTransport(handler),
        address_resolver=lambda _host, _port: (PUBLIC_IP,),
    )

    assert result.status == "failed"
    assert result.items[0].acquisition_error_kind == "invalid_or_unsupported_url"
    assert requests == 0
    assert _counts(store) == (0, 0, 0)


def test_mixed_seed_results_keep_the_explicit_input_order(tmp_path: Path) -> None:
    store = _store(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            stream=httpx.ByteStream(b"<html><body>article</body></html>"),
            request=request,
        )

    result = acquire_site_sources(
        [
            "https://outside.example/source",
            "https://yaruobook.jp/?p=900001",
        ],
        store,
        transport_factory=lambda: httpx.MockTransport(handler),
        address_resolver=lambda _host, _port: (PUBLIC_IP,),
    )

    assert result.status == "partial"
    assert [item.url for item in result.items] == [
        "https://outside.example/source",
        "https://yaruobook.jp/?p=900001",
    ]
    assert result.items[0].acquisition_error_kind == "invalid_or_unsupported_url"
    assert result.items[1].stored is not None
