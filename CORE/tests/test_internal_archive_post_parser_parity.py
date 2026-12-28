"""Site-fixture parity checks for the ported AAArchive post adapters."""

from pathlib import Path

import pytest
from _internal_archive_post_parse_support import create_capture, create_parser

_FIXTURES = Path(__file__).parent / "fixtures" / "internal_archive"


@pytest.mark.parametrize(
    (
        "url",
        "seed_kind",
        "fixture_name",
        "expected_status",
        "numbers",
        "first_datetime",
        "first_body",
        "first_name",
        "first_trip",
        "first_email",
        "first_uid",
    ),
    (
        (
            "https://shaberup.xsrv.jp/bbs/test/read.cgi/wizdom/1595499793/",
            "thread",
            "shaberup_wizdom_thread.html",
            "partial",
            [1, 2],
            "2020/07/23(木) 19:23:13",
            "　AA① & text\n\t◆quoted\u00a0 ",
            "あさねこ",
            "◆tC1gMIWp2k",
            "sage",
            "EoLRp9X/",
        ),
        (
            "https://yarufox.sakura.ne.jp/FOX/kako/1577/15775/1577544220.html",
            "thread",
            "yarufox_thread.html",
            "succeeded",
            [1000, 1001],
            "2025/01/02(木) 03:04:05",
            " 　AA & line\n　次の行 \t末尾 >>1001",
            None,
            "◆TESTtrip",
            None,
            "test001",
        ),
        (
            "https://yaruobook.jp/?p=900001&utm_source=fixture",
            "aggregator_article",
            "yaruobook_article.html",
            "partial",
            [711, 713],
            "2030/01/02(火) 03:04:05",
            " 　AA\u00a0line\n　次の行\t末尾 ",
            "名無し",
            "◆FAKE-TRIP",
            None,
            "FakeUid",
        ),
        (
            "http://yaruyarablog.blog.fc2.com/blog-entry-1.html",
            "aggregator_article",
            "fc2_yaruyarablog_article.html",
            "succeeded",
            [1, 7],
            "2011/11/09(水) 00:04:23",
            "\n┌─────┐\n│AA\u00a0 body │\n└─────┘\n　",
            "michi",
            "◆kg6sb/Aqw6",
            None,
            "CauoKgzs",
        ),
        (
            "https://yaruonichijou.com/blog-entry-42.html",
            "aggregator_article",
            "fc2_yaruonichijou_article.html",
            "succeeded",
            [40, 44],
            "2025/01/02(木) 12:13:14",
            "\n  ┌──┐\n　AA\u00a0 text\ntail　>>40",
            "匿名A",
            "◆Abc123",
            None,
            "xyz123",
        ),
        (
            "https://web.archive.org/web/20120806204554id_/"
            "http://yaruyarablog.com:80/nagaregaiden_entry1.html",
            "aggregator_article",
            "wordpress_yaruyarablog_entry1.html",
            "succeeded",
            [2, 54, 53],
            "2012/07/28(土) 02:46:09",
            "　┌──┐\u00a0\n　│ AA │\n　└──┘\n次の行　",
            "作者A",
            "◆TRIP",
            None,
            "ABC123",
        ),
    ),
)
def test_existing_aaarchive_fixtures_keep_site_specific_post_observations(
    tmp_path: Path,
    url: str,
    seed_kind: str,
    fixture_name: str,
    expected_status: str,
    numbers: list[int],
    first_datetime: str,
    first_body: str,
    first_name: str | None,
    first_trip: str | None,
    first_email: str | None,
    first_uid: str | None,
) -> None:
    source_store, _, parser = create_parser(tmp_path / "workspace")
    capture = create_capture(
        source_store,
        url=url,
        seed_kind=seed_kind,
        content=(_FIXTURES / fixture_name).read_bytes(),
        content_type=None,
    )

    result = parser.parse_capture(capture.capture.capture_id)

    assert result.page.status == expected_status
    assert [post.original_number for post in result.page.posts] == numbers
    assert [post.ordinal for post in result.page.posts] == list(
        range(1, len(numbers) + 1)
    )
    assert result.page.posts[0].datetime_raw == first_datetime
    assert result.page.posts[0].body == first_body
    assert result.page.posts[0].name == first_name
    assert result.page.posts[0].trip == first_trip
    assert result.page.posts[0].email == first_email
    assert result.page.posts[0].uid == first_uid
    if fixture_name == "yaruobook_article.html":
        assert result.page.posts[1].body_missing is True
        assert any(
            item.code == "listed_post_body_missing" for item in result.page.diagnostics
        )
    if fixture_name == "shaberup_wizdom_thread.html":
        warning = result.page.diagnostics[0]
        assert (warning.code, warning.severity) == (
            "meta_charset_decode_failed",
            "warning",
        )


def test_shitaraba_parser_retains_duplicate_numbers_and_aa_whitespace(
    tmp_path: Path,
) -> None:
    url = "https://jbbs.shitaraba.net/bbs/read_archive.cgi/otaku/12368/1405436444/"
    html = """<html><title>Test thread</title><dl>
      <dt>4 名前：◆tripA ：2024/01/02 03:04:05 ID:uid1</dt>
      <dd> 　AA&nbsp;one<br> tail　</dd>
      <dt>4 名前：名無しさん ：2024/01/02 03:05:05 ID:uid2</dt>
      <dd>duplicate</dd>
      <dt>番号なし 名前：名無しさん</dt>
    </dl></html>"""
    source_store, _, parser = create_parser(tmp_path / "workspace")
    capture = create_capture(
        source_store,
        url=url,
        seed_kind="thread",
        content=html.encode("utf-8"),
    )

    result = parser.parse_capture(capture.capture.capture_id)

    assert result.page.status == "partial"
    assert [post.ordinal for post in result.page.posts] == [1, 2, 3]
    assert [post.original_number for post in result.page.posts] == [4, 4, None]
    assert result.page.posts[0].trip == "◆tripA"
    assert result.page.posts[0].datetime_raw == "2024/01/02 03:04:05"
    assert result.page.posts[0].uid == "uid1"
    assert result.page.posts[1].name == "名無しさん"
    assert result.page.posts[0].body == " 　AA\u00a0one\n tail　"
    assert result.page.posts[2].body == ""
    assert result.page.posts[2].body_missing is True
    assert {item.code for item in result.page.diagnostics} >= {
        "duplicate_post_number",
        "post_number_unknown",
        "post_body_missing",
    }
    assert result.record.status == "partial"


def test_fc2_yarucha_article_keeps_original_post_number_and_body(
    tmp_path: Path,
) -> None:
    url = "https://yarucha.blog.fc2.com/blog-entry-9.html"
    html = """<html><head><meta property="og:title" content="Yarucha fixture"></head>
    <body><div class="aa"><dl>
      <dt>12 名前：作者 ：2024/03/04 05:06:07 ID:sample</dt>
      <dd> 　AA &amp; line<br>次の行　</dd>
    </dl></div></body></html>"""
    source_store, _, parser = create_parser(tmp_path / "workspace")
    capture = create_capture(
        source_store,
        url=url,
        seed_kind="aggregator_article",
        content=html.encode("utf-8"),
    )

    result = parser.parse_capture(capture.capture.capture_id)

    assert result.record.parser_id == "fc2_yarucha"
    assert result.record.parser_version == "2"
    assert result.page.status == "succeeded"
    assert result.page.article is not None
    assert result.page.article.article_key == "9"
    assert result.page.posts[0].original_number == 12
    assert result.page.posts[0].name == "作者"
    assert result.page.posts[0].body == " 　AA & line\n次の行　"
