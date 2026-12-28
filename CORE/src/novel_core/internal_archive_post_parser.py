"""Parse B1 raw captures with the AAArchive site adapter contract."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import replace

from novel_core._internal_archive_post_parse_models import (
    PostCaptureNotFoundError,
    PostParseFailedError,
    PostParseRunResult,
    PostParseStoreOwnershipError,
    UnsupportedPostFormatError,
)
from novel_core.internal_archive_parsing.adapters.base import SiteAdapter
from novel_core.internal_archive_parsing.adapters.fc2 import FC2ArticleAdapter
from novel_core.internal_archive_parsing.adapters.fc2_yaruonichijou import (
    FC2YaruonichijouAdapter,
)
from novel_core.internal_archive_parsing.adapters.fc2_yaruyarablog import (
    FC2YaruyarablogAdapter,
)
from novel_core.internal_archive_parsing.adapters.shaberup_wizdom import (
    ShaberupWizdomAdapter,
)
from novel_core.internal_archive_parsing.adapters.shitaraba import ShitarabaAdapter
from novel_core.internal_archive_parsing.adapters.wordpress_yaruyarablog import (
    WordPressYaruyarablogAdapter,
)
from novel_core.internal_archive_parsing.adapters.yarufox import YarufoxAdapter
from novel_core.internal_archive_parsing.adapters.yaruobook import YaruobookAdapter
from novel_core.internal_archive_parsing.decoder import (
    HTMLDecodeError,
    content_type_charset,
    decode_html_detailed,
    decoder_revision,
)
from novel_core.internal_archive_parsing.models import AdapterContext, Diagnostic
from novel_core.internal_archive_post_parse_store import InternalArchivePostParseStore
from novel_core.internal_archive_site_adapters import identify_site_url
from novel_core.internal_archive_source_store import InternalArchiveSourceStore

_SITE_TO_PARSER_ID = {
    "fc2": "fc2_yarucha",
}
_SUPPORTED_SEED_KINDS = {"thread", "aggregator_article"}


def default_post_adapters() -> tuple[SiteAdapter, ...]:
    """Return AAArchive's existing post-producing adapters and their revisions."""
    return (
        ShitarabaAdapter(),
        ShaberupWizdomAdapter(),
        YarufoxAdapter(),
        FC2ArticleAdapter(),
        FC2YaruyarablogAdapter(),
        FC2YaruonichijouAdapter(),
        WordPressYaruyarablogAdapter(),
        YaruobookAdapter(),
    )


class InternalArchivePostParser:
    """Read and parse one capture, then persist an immutable versioned result."""

    def __init__(
        self,
        source_store: InternalArchiveSourceStore,
        parse_store: InternalArchivePostParseStore,
        *,
        adapters: Iterable[SiteAdapter] | None = None,
    ) -> None:
        if source_store.workspace_id != parse_store.workspace_id:
            raise PostParseStoreOwnershipError(
                "source and parse stores must belong to the same internal workspace"
            )
        selected_adapters = tuple(
            default_post_adapters() if adapters is None else adapters
        )
        self._adapters = {adapter.adapter_id: adapter for adapter in selected_adapters}
        if len(self._adapters) != len(selected_adapters):
            raise ValueError("post parser adapter IDs must be unique")
        self.source_store = source_store
        self.parse_store = parse_store

    def parse_capture(
        self, capture_id: int, *, encoding_override: str | None = None
    ) -> PostParseRunResult:
        capture_record = self.source_store.get_capture(capture_id)
        if capture_record is None:
            raise PostCaptureNotFoundError("the requested capture ID was not found")
        source = capture_record.source
        capture = capture_record.capture
        source_url = capture.final_url or capture.requested_url or source.source_key
        site_url = identify_site_url(source_url)
        if site_url is None:
            raise UnsupportedPostFormatError(
                "capture URL is not a supported AAArchive post page"
            )
        if source.seed_kind not in _SUPPORTED_SEED_KINDS:
            raise UnsupportedPostFormatError(
                f"post parsing does not support seed kind: {source.seed_kind}"
            )
        if site_url.seed_kind != source.seed_kind:
            raise UnsupportedPostFormatError(
                "capture seed kind does not match its supported source URL"
            )

        parser_id = _SITE_TO_PARSER_ID.get(site_url.adapter_id, site_url.adapter_id)
        adapter = self._adapters.get(parser_id)
        page_kind = (
            adapter.page_kind_for_url(source_url) if adapter is not None else None
        )
        if adapter is None or page_kind is None or page_kind != source.seed_kind:
            raise UnsupportedPostFormatError(
                f"no post parser supports {site_url.adapter_id}/{source.seed_kind}"
            )

        raw = self.source_store.read_raw(capture.artifact.sha256)
        charset_hint = content_type_charset(capture.content_type)
        try:
            decoded = decode_html_detailed(
                raw,
                charset_hint=charset_hint,
                encoding_override=encoding_override,
            )
        except HTMLDecodeError as error:
            diagnostic = Diagnostic(
                "html_decode_failed",
                "error",
                "The saved HTML could not be decoded without data loss.",
            )
            raise PostParseFailedError(str(error), (diagnostic,)) from error

        requested_url = capture.requested_url or source_url
        context = AdapterContext(
            requested_url,
            capture.final_url,
            decoded.text,
            decoded.encoding,
            decoded.source,
        )
        try:
            page = adapter.parse(context, page_kind)
        except Exception as error:
            raise PostParseFailedError(
                "the site parser failed for this capture"
            ) from error
        if page.status not in {"succeeded", "partial"}:
            raise PostParseFailedError(
                "the site parser did not produce a successful page", page.diagnostics
            )
        if decoded.warnings:
            decode_diagnostics = tuple(
                Diagnostic(warning, "warning", f"HTML decoder reported {warning}.")
                for warning in decoded.warnings
            )
            page = replace(
                page,
                status="partial" if page.status == "succeeded" else page.status,
                diagnostics=decode_diagnostics + page.diagnostics,
            )

        settings = {
            "workspace_id": self.source_store.workspace_id,
            "source_id": source.source_id,
            "capture_id": capture.capture_id,
            "raw_sha256": capture.artifact.sha256,
            "seed_kind": source.seed_kind,
            "source_url": source_url,
            "requested_url": capture.requested_url,
            "final_url": capture.final_url,
            "site_adapter_id": site_url.adapter_id,
            "parser_id": adapter.adapter_id,
            "parser_version": adapter.revision,
            "page_kind": page_kind,
            "content_type": capture.content_type,
            "charset_hint": charset_hint,
            "encoding_override": encoding_override,
            "decoder_revision": decoder_revision(),
        }
        settings_json = json.dumps(
            settings, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        run_id = hashlib.sha256(settings_json.encode("utf-8")).hexdigest()
        return self.parse_store.save_result(
            run_id=run_id,
            capture_id=capture.capture_id,
            raw_sha256=capture.artifact.sha256,
            seed_kind=source.seed_kind,
            source_url=source_url,
            requested_url=capture.requested_url,
            final_url=capture.final_url,
            parser_id=adapter.adapter_id,
            parser_version=adapter.revision,
            settings_json=settings_json,
            encoding=decoded.encoding,
            encoding_source=decoded.source,
            page=page,
        )
