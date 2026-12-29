from __future__ import annotations

import gzip
import hashlib
import json
import sqlite3
import zlib
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from novel_core.internal_archive_http_acquisition import (
    HTTPAcquisitionError,
    acquire_http_url,
)
from novel_core.internal_archive_source_store import (
    DEFAULT_MAX_BYTES,
    InternalArchiveSourceStore,
    SourcePayloadTooLargeError,
    StoredSource,
)

PUBLIC_IP = "93.184.216.34"
Handler = Callable[[httpx.Request], httpx.Response]


def _store(
    tmp_path: Path, *, max_bytes: int = DEFAULT_MAX_BYTES
) -> InternalArchiveSourceStore:
    return InternalArchiveSourceStore.initialize(
        tmp_path / "internal-workspace", workspace_id=str(uuid4()), max_bytes=max_bytes
    )


def _counts(store: InternalArchiveSourceStore) -> tuple[int, int, int]:
    with closing(sqlite3.connect(store.database_path)) as connection:
        return tuple(
            int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            for table in ("sources", "source_captures", "raw_artifacts")
        )


def _acquire(
    store: InternalArchiveSourceStore,
    url: str,
    handler: Handler,
    *,
    addresses: tuple[str, ...] = (PUBLIC_IP,),
    max_redirects: int = 5,
) -> StoredSource:
    return acquire_http_url(
        url,
        store,
        transport=httpx.MockTransport(handler),
        address_resolver=lambda _host, _port: addresses,
        max_redirects=max_redirects,
    )


def test_success_records_url_provenance_and_capture_metadata(tmp_path: Path) -> None:
    store = _store(tmp_path)
    body = b"<html>raw response bytes</html>"
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            headers={
                "content-type": "text/html; charset=utf-8",
                "content-length": str(len(body)),
            },
            stream=httpx.ByteStream(body),
            request=request,
        )

    result = _acquire(store, "https://source.test/chapter#section", handler)

    assert seen[0].method == "GET"
    assert str(seen[0].url) == "https://source.test/chapter"
    assert seen[0].extensions["timeout"]["connect"] == 15.0
    assert result.source.source_key == "https://source.test/chapter"
    assert json.loads(result.source.provenance_json) == {
        "acquisition": "http",
        "requested_url": "https://source.test/chapter",
    }
    assert result.capture.source_kind == "http"
    assert result.capture.requested_url == "https://source.test/chapter"
    assert result.capture.final_url == "https://source.test/chapter"
    assert result.capture.http_status == 200
    assert result.capture.content_type == "text/html; charset=utf-8"
    assert result.capture.started_at <= result.capture.finished_at
    assert result.capture.artifact.sha256 == hashlib.sha256(body).hexdigest()
    assert store.read_raw(result.capture.artifact.sha256) == body


def test_same_url_and_body_reuses_capture_and_changed_body_adds_capture(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    bodies = iter((b"first body", b"first body", b"changed body"))
    content_types = iter(("text/plain", "application/octet-stream", "text/html"))

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": next(content_types)},
            stream=httpx.ByteStream(next(bodies)),
            request=request,
        )

    first = _acquire(store, "https://source.test/chapter", handler)
    repeated = _acquire(store, "https://source.test/chapter", handler)
    changed = _acquire(store, "https://source.test/chapter", handler)

    assert (
        first.source.source_id == repeated.source.source_id == changed.source.source_id
    )
    assert first.capture.capture_id == repeated.capture.capture_id
    assert repeated.reused is True
    assert repeated.capture.content_type == "text/plain"
    assert changed.capture.capture_id != first.capture.capture_id
    assert changed.capture.content_type == "text/html"
    assert store.read_raw(first.capture.artifact.sha256) == b"first body"
    assert store.read_raw(changed.capture.artifact.sha256) == b"changed body"
    assert _counts(store) == (1, 2, 2)


def test_different_urls_with_same_body_share_content_addressed_raw(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    body = b"shared response bytes"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=httpx.ByteStream(body), request=request)

    first = _acquire(store, "https://source.test/one", handler)
    second = _acquire(store, "https://source.test/two", handler)

    assert first.source.source_id != second.source.source_id
    assert first.capture.artifact.sha256 == second.capture.artifact.sha256
    assert _counts(store) == (2, 2, 1)


def test_redirect_is_followed_as_get_and_final_url_is_recorded(tmp_path: Path) -> None:
    store = _store(tmp_path)
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if request.url.path == "/start":
            return httpx.Response(302, headers={"location": "/final"}, request=request)
        return httpx.Response(
            200, stream=httpx.ByteStream(b"redirected"), request=request
        )

    result = _acquire(store, "https://source.test/start", handler)

    assert seen == ["https://source.test/start", "https://source.test/final"]
    assert result.capture.requested_url == "https://source.test/start"
    assert result.capture.final_url == "https://source.test/final"
    assert store.read_raw(result.capture.artifact.sha256) == b"redirected"


@pytest.mark.parametrize(
    ("url", "error_kind"),
    [
        ("file:///private/source", "invalid_url"),
        ("https://user:pass@source.test/chapter", "credentials_in_url"),
    ],
)
def test_non_http_and_credential_urls_are_rejected_before_transport(
    tmp_path: Path, url: str, error_kind: str
) -> None:
    store = _store(tmp_path)
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, request=request)

    with pytest.raises(HTTPAcquisitionError) as error:
        _acquire(store, url, handler)

    assert error.value.error_kind == error_kind
    assert calls == 0
    assert _counts(store) == (0, 0, 0)


@pytest.mark.parametrize("address", ["127.0.0.1", "10.0.0.1", "169.254.1.1", "::1"])
def test_non_public_destinations_are_rejected_before_transport(
    tmp_path: Path, address: str
) -> None:
    store = _store(tmp_path)
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, request=request)

    with pytest.raises(HTTPAcquisitionError, match="non-public"):
        _acquire(store, "http://source.test/chapter", handler, addresses=(address,))

    assert calls == 0
    assert _counts(store) == (0, 0, 0)


def test_private_redirect_target_is_rejected_before_second_request(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(
            302, headers={"location": "http://private.test/secret"}, request=request
        )

    def resolver(host: str, _port: int) -> tuple[str, ...]:
        return ("10.1.2.3",) if host == "private.test" else (PUBLIC_IP,)

    with pytest.raises(HTTPAcquisitionError, match="non-public"):
        acquire_http_url(
            "https://source.test/start",
            store,
            transport=httpx.MockTransport(handler),
            address_resolver=resolver,
        )

    assert seen == ["https://source.test/start"]
    assert _counts(store) == (0, 0, 0)


@pytest.mark.parametrize(
    "location", ["ftp://source.test/file", "http://user:pass@source.test/file"]
)
def test_redirect_to_invalid_scheme_or_credentials_is_rejected(
    tmp_path: Path, location: str
) -> None:
    store = _store(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": location}, request=request)

    with pytest.raises(HTTPAcquisitionError):
        _acquire(store, "https://source.test/start", handler)

    assert _counts(store) == (0, 0, 0)


def test_redirect_limit_is_checked_before_requesting_another_target(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(
            302,
            headers={"location": f"/hop-{len(seen) + 1}"},
            request=request,
        )

    with pytest.raises(HTTPAcquisitionError) as error:
        _acquire(store, "https://source.test/start", handler, max_redirects=1)

    assert error.value.error_kind == "redirect_limit_exceeded"
    assert len(seen) == 2
    assert _counts(store) == (0, 0, 0)


@pytest.mark.parametrize("status", [404, 503])
def test_non_success_status_does_not_store_a_capture_or_raw(
    tmp_path: Path, status: int
) -> None:
    store = _store(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, content=b"error response", request=request)

    with pytest.raises(HTTPAcquisitionError) as error:
        _acquire(store, "https://source.test/chapter", handler)

    assert error.value.error_kind == "http_status"
    assert _counts(store) == (0, 0, 0)
    assert list(store.raw_root.iterdir()) == []


def test_timeout_does_not_store_a_capture_or_raw(tmp_path: Path) -> None:
    store = _store(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("simulated timeout", request=request)

    with pytest.raises(HTTPAcquisitionError) as error:
        _acquire(store, "https://source.test/chapter", handler)

    assert error.value.error_kind == "http_timeout"
    assert _counts(store) == (0, 0, 0)


def test_content_length_rejects_oversize_before_stream_read(tmp_path: Path) -> None:
    store = _store(tmp_path, max_bytes=5)

    class TrackedStream(httpx.SyncByteStream):
        read_started = False

        def __iter__(self) -> Iterator[bytes]:
            self.read_started = True
            yield b"123456"

    stream = TrackedStream()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, headers={"content-length": "6"}, stream=stream, request=request
        )

    with pytest.raises(HTTPAcquisitionError) as error:
        _acquire(store, "https://source.test/large", handler)

    assert error.value.error_kind == "response_too_large"
    assert stream.read_started is False
    assert _counts(store) == (0, 0, 0)


def test_short_eof_with_content_length_is_rejected_before_store_write(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-length": "10"},
            stream=httpx.ByteStream(b"short"),
            request=request,
        )

    with pytest.raises(HTTPAcquisitionError) as error:
        _acquire(store, "https://source.test/incomplete", handler)

    assert error.value.error_kind == "content_length_mismatch"
    assert _counts(store) == (0, 0, 0)
    assert list(store.raw_root.iterdir()) == []


@pytest.mark.parametrize("encoding", ["gzip", "deflate"])
def test_truncated_compressed_wire_body_is_rejected_before_store_write(
    tmp_path: Path, encoding: str
) -> None:
    store = _store(tmp_path)
    body = b"complete compressed response"
    complete = gzip.compress(body) if encoding == "gzip" else zlib.compress(body)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={
                "content-encoding": encoding,
                "content-length": str(len(complete)),
            },
            stream=httpx.ByteStream(complete[:-2]),
            request=request,
        )

    with pytest.raises(HTTPAcquisitionError) as error:
        _acquire(store, "https://source.test/incomplete-gzip", handler)

    assert error.value.error_kind == "content_length_mismatch"
    assert _counts(store) == (0, 0, 0)
    assert list(store.raw_root.iterdir()) == []


def test_http_limit_never_exceeds_32_mib(tmp_path: Path) -> None:
    store = _store(tmp_path, max_bytes=DEFAULT_MAX_BYTES + 10)

    class TrackedStream(httpx.SyncByteStream):
        read_started = False

        def __iter__(self) -> Iterator[bytes]:
            self.read_started = True
            yield b""

    stream = TrackedStream()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-length": str(DEFAULT_MAX_BYTES + 1)},
            stream=stream,
            request=request,
        )

    with pytest.raises(HTTPAcquisitionError) as error:
        _acquire(store, "https://source.test/large", handler)

    assert error.value.error_kind == "response_too_large"
    assert stream.read_started is False
    assert _counts(store) == (0, 0, 0)


def test_stream_oversize_is_stopped_without_store_write(tmp_path: Path) -> None:
    store = _store(tmp_path, max_bytes=5)

    class OversizeStream(httpx.SyncByteStream):
        def __iter__(self) -> Iterator[bytes]:
            yield b"123"
            yield b"456"
            raise AssertionError("the stream should stop at limit plus one")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=OversizeStream(), request=request)

    with pytest.raises(HTTPAcquisitionError) as error:
        _acquire(store, "https://source.test/large", handler)

    assert error.value.error_kind == "response_too_large"
    assert _counts(store) == (0, 0, 0)


def test_decompressed_body_is_also_limited(tmp_path: Path) -> None:
    store = _store(tmp_path, max_bytes=32)
    compressed = gzip.compress(b"x" * 128)
    assert len(compressed) < store.max_bytes

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={
                "content-encoding": "gzip",
                "content-length": str(len(compressed)),
            },
            stream=httpx.ByteStream(compressed),
            request=request,
        )

    with pytest.raises(HTTPAcquisitionError) as error:
        _acquire(store, "https://source.test/compressed", handler)

    assert error.value.error_kind == "response_too_large"
    assert _counts(store) == (0, 0, 0)


def test_interrupted_stream_does_not_create_partial_success_state(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)

    class InterruptedStream(httpx.SyncByteStream):
        def __init__(self, request: httpx.Request) -> None:
            self.request = request

        def __iter__(self) -> Iterator[bytes]:
            yield b"partial"
            raise httpx.ReadError("simulated disconnect", request=self.request)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=InterruptedStream(request), request=request)

    with pytest.raises(HTTPAcquisitionError) as error:
        _acquire(store, "https://source.test/interrupted", handler)

    assert error.value.error_kind == "http_transport_error"
    assert _counts(store) == (0, 0, 0)
    assert list(store.raw_root.iterdir()) == []


def test_b1_capture_transaction_rolls_back_raw_source_and_metadata(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    with closing(sqlite3.connect(store.database_path)) as connection:
        with connection:
            connection.execute(
                """CREATE TRIGGER reject_http_capture
                   BEFORE INSERT ON source_captures
                   BEGIN SELECT RAISE(ABORT, 'simulated HTTP capture failure'); END"""
            )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, stream=httpx.ByteStream(b"complete response"), request=request
        )

    with pytest.raises(sqlite3.IntegrityError, match="simulated HTTP capture failure"):
        _acquire(store, "https://source.test/chapter", handler)

    assert _counts(store) == (0, 0, 0)
    assert list(store.raw_root.iterdir()) == []


def test_v1_store_migrates_and_preserves_existing_local_file_capture(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    original = store.store_source_bytes(
        "local-file:chapter.txt", b"existing local file", import_name="chapter.txt"
    )
    with closing(sqlite3.connect(store.database_path)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("ALTER TABLE source_captures RENAME TO source_captures_v2")
        connection.execute(
            """CREATE TABLE source_captures (
                   capture_id INTEGER PRIMARY KEY,
                   source_id TEXT NOT NULL REFERENCES sources(source_id),
                   source_kind TEXT NOT NULL CHECK (source_kind = 'local_file'),
                   import_name TEXT,
                   started_at TEXT NOT NULL,
                   finished_at TEXT NOT NULL,
                   artifact_sha256 TEXT NOT NULL REFERENCES raw_artifacts(sha256),
                   UNIQUE (source_id, artifact_sha256)
               )"""
        )
        connection.execute(
            """INSERT INTO source_captures (
                   capture_id, source_id, source_kind, import_name, started_at,
                   finished_at, artifact_sha256
               ) SELECT capture_id, source_id, source_kind, import_name,
                        started_at, finished_at, artifact_sha256
                   FROM source_captures_v2"""
        )
        connection.execute("DROP TABLE source_captures_v2")
        connection.execute("ALTER TABLE sources DROP COLUMN owner_project_uuid")
        connection.execute("PRAGMA user_version = 1")
        connection.commit()

    migrated = InternalArchiveSourceStore.open(store.root)
    repeated = migrated.store_source_bytes(
        "local-file:chapter.txt", b"existing local file", import_name="chapter.txt"
    )

    assert repeated.source.source_id == original.source.source_id
    assert repeated.capture.capture_id == original.capture.capture_id
    assert repeated.capture.source_kind == "local_file"
    assert repeated.reused is True
    assert migrated.read_raw(original.capture.artifact.sha256) == b"existing local file"
    assert _counts(migrated) == (1, 1, 1)


def test_store_specific_limit_is_used_when_lower_than_http_limit(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path, max_bytes=3)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=httpx.ByteStream(b"four"), request=request)

    with pytest.raises(HTTPAcquisitionError, match="size limit"):
        _acquire(store, "https://source.test/chapter", handler)

    assert _counts(store) == (0, 0, 0)
    with pytest.raises(SourcePayloadTooLargeError):
        store.store_source_bytes("local-file:large", b"four")
