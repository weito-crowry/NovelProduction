"""Bounded HTTP(S) source acquisition into the independent Archive store."""

from __future__ import annotations

import http.client
import ipaddress
import json
import math
import socket
import ssl
import zlib
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime
from urllib.parse import urljoin

import httpx

from novel_core._internal_archive_source_store_support import DEFAULT_MAX_BYTES
from novel_core.internal_archive_source_store import (
    InternalArchiveSourceStore,
    StoredSource,
)

DEFAULT_HTTP_TIMEOUT_SECONDS = 15.0
DEFAULT_MAX_REDIRECTS = 5
_MAX_RESOLVED_ADDRESSES = 16
_STREAM_CHUNK_BYTES = 64 * 1024
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
AddressResolver = Callable[[str, int], Sequence[str]]


class HTTPAcquisitionError(RuntimeError):
    """A rejected, failed, or incomplete HTTP acquisition."""

    def __init__(self, error_kind: str, message: str) -> None:
        super().__init__(message)
        self.error_kind = error_kind


class _HTTPResponseStream(httpx.SyncByteStream):
    def __init__(
        self, response: http.client.HTTPResponse, connection: http.client.HTTPConnection
    ) -> None:
        self._response = response
        self._connection = connection

    def __iter__(self) -> Iterator[bytes]:
        while chunk := self._response.read(_STREAM_CHUNK_BYTES):
            yield chunk

    def close(self) -> None:
        self._response.close()
        self._connection.close()


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(
        self,
        host: str,
        port: int,
        addresses: Sequence[str],
        timeout: float,
        *,
        tls: bool,
    ) -> None:
        super().__init__(host, port, timeout=timeout)
        self._addresses = addresses
        self._tls = tls

    def connect(self) -> None:
        last_error: OSError | None = None
        for address in self._addresses:
            try:
                sock = socket.create_connection((address, self.port), self.timeout)
            except OSError as error:
                last_error = error
                continue
            if self._tls:
                try:
                    sock = ssl.create_default_context().wrap_socket(
                        sock, server_hostname=self.host
                    )
                except BaseException:
                    sock.close()
                    raise
            self.sock = sock
            return
        if last_error is None:
            raise OSError("no resolved address was available")
        raise last_error


class _PinnedHTTPTransport(httpx.BaseTransport):
    """HTTP/1.1 transport that connects only to addresses already checked."""

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if request.method != "GET":
            raise RuntimeError("the HTTP acquisition transport only supports GET")
        addresses = request.extensions.get("novelproduction_public_addresses")
        if not isinstance(addresses, tuple) or not addresses:
            raise RuntimeError("validated destination addresses are required")
        timeout_options = request.extensions.get("timeout", {})
        connect_timeout = timeout_options.get("connect", DEFAULT_HTTP_TIMEOUT_SECONDS)
        read_timeout = timeout_options.get("read", DEFAULT_HTTP_TIMEOUT_SECONDS)
        timeout = min(
            value for value in (connect_timeout, read_timeout) if value is not None
        )
        host = request.url.host
        port = request.url.port or (443 if request.url.scheme == "https" else 80)
        connection = _PinnedHTTPConnection(
            host, port, addresses, timeout, tls=request.url.scheme == "https"
        )
        target = request.url.raw_path.decode("ascii") or "/"
        headers = {
            name.decode("ascii").lower(): value.decode("latin-1")
            for name, value in request.headers.raw
        }
        headers["connection"] = "close"
        try:
            connection.request("GET", target, headers=headers)
            response = connection.getresponse()
        except BaseException:
            connection.close()
            raise
        response_headers = [(name, value) for name, value in response.getheaders()]
        return httpx.Response(
            response.status,
            headers=response_headers,
            stream=_HTTPResponseStream(response, connection),
            extensions={
                "reason_phrase": (response.reason or "").encode(
                    "ascii", errors="replace"
                )
            },
            request=request,
        )


def acquire_http_url(
    url: str,
    store: InternalArchiveSourceStore,
    *,
    timeout_seconds: float = DEFAULT_HTTP_TIMEOUT_SECONDS,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
    seed_kind: str = "unknown",
    owner_project_uuid: str | None = None,
    transport: httpx.BaseTransport | None = None,
    address_resolver: AddressResolver | None = None,
) -> StoredSource:
    """GET one explicit public HTTP(S) URL and atomically store its response."""
    if (
        not isinstance(timeout_seconds, (int, float))
        or isinstance(timeout_seconds, bool)
        or not math.isfinite(timeout_seconds)
        or timeout_seconds <= 0
    ):
        raise ValueError("timeout_seconds must be finite and positive")
    if (
        not isinstance(max_redirects, int)
        or isinstance(max_redirects, bool)
        or not 0 <= max_redirects <= 10
    ):
        raise ValueError("max_redirects must be between 0 and 10")
    requested_url = _normalize_http_url(url)
    resolver = (
        _resolve_public_addresses if address_resolver is None else address_resolver
    )
    selected_transport = _PinnedHTTPTransport() if transport is None else transport
    limit = min(store.max_bytes, DEFAULT_MAX_BYTES)
    started_at = datetime.now(UTC).isoformat(timespec="seconds")
    current_url = requested_url
    visited = {requested_url}
    redirect_count = 0

    try:
        while True:
            current = httpx.URL(current_url)
            port = current.port or (443 if current.scheme == "https" else 80)
            addresses = _validated_addresses(resolver, current.host, port)
            request = httpx.Request(
                "GET",
                current_url,
                headers={
                    "Accept-Encoding": "gzip, deflate",
                    "Connection": "close",
                },
                extensions={
                    "novelproduction_public_addresses": addresses,
                    "timeout": {
                        "connect": timeout_seconds,
                        "read": timeout_seconds,
                        "write": timeout_seconds,
                        "pool": timeout_seconds,
                    },
                },
            )
            response = selected_transport.handle_request(request)
            try:
                if response.status_code in _REDIRECT_STATUSES:
                    location = response.headers.get("location")
                    if location is None:
                        raise HTTPAcquisitionError(
                            "redirect_without_location",
                            "HTTP redirect did not include a Location header",
                        )
                    if redirect_count >= max_redirects:
                        raise HTTPAcquisitionError(
                            "redirect_limit_exceeded",
                            "HTTP redirect limit was exceeded",
                        )
                    next_url = _normalize_http_url(urljoin(current_url, location))
                    if next_url in visited:
                        raise HTTPAcquisitionError(
                            "redirect_loop", "HTTP redirect loop was detected"
                        )
                    visited.add(next_url)
                    current_url = next_url
                    redirect_count += 1
                    continue
                if not 200 <= response.status_code < 300:
                    raise HTTPAcquisitionError(
                        "http_status",
                        f"HTTP request returned status {response.status_code}",
                    )
                content = _read_bounded_body(response, limit)
                status_code = response.status_code
                content_type = response.headers.get("content-type")
                final_url = _normalize_http_url(str(response.url))
                finished_at = datetime.now(UTC).isoformat(timespec="seconds")
                break
            finally:
                response.close()
    except HTTPAcquisitionError:
        raise
    except (httpx.TimeoutException, TimeoutError) as error:
        raise HTTPAcquisitionError("http_timeout", "HTTP request timed out") from error
    except (httpx.RequestError, http.client.HTTPException, OSError) as error:
        raise HTTPAcquisitionError(
            "http_transport_error", "HTTP request or response stream failed"
        ) from error
    finally:
        selected_transport.close()

    provenance_json = json.dumps(
        {"acquisition": "http", "requested_url": requested_url},
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    return store.store_source_bytes(
        requested_url,
        content,
        seed_kind=seed_kind,
        provenance_json=provenance_json,
        owner_project_uuid=owner_project_uuid,
        started_at=started_at,
        finished_at=finished_at,
        source_kind="http",
        requested_url=requested_url,
        final_url=final_url,
        http_status=status_code,
        content_type=content_type,
    )


def _normalize_http_url(value: str) -> str:
    try:
        parsed = httpx.URL(value)
    except (httpx.InvalidURL, TypeError, ValueError) as error:
        raise HTTPAcquisitionError("invalid_url", "URL is invalid") from error
    if parsed.scheme not in {"http", "https"} or not parsed.host:
        raise HTTPAcquisitionError("invalid_url", "URL must use HTTP or HTTPS")
    if parsed.username or parsed.password:
        raise HTTPAcquisitionError(
            "credentials_in_url", "URL credentials are not allowed"
        )
    return str(parsed.copy_with(fragment=None))


def _resolve_public_addresses(host: str, port: int) -> tuple[str, ...]:
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        try:
            records = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as error:
            raise HTTPAcquisitionError(
                "dns_resolution_failed", "URL host could not be resolved"
            ) from error
        addresses = tuple(dict.fromkeys(str(record[4][0]) for record in records))
    else:
        addresses = (str(literal),)
    return _validate_public_address_values(addresses)


def _validated_addresses(
    resolver: AddressResolver, host: str, port: int
) -> tuple[str, ...]:
    try:
        addresses = tuple(resolver(host, port))
    except HTTPAcquisitionError:
        raise
    except OSError as error:
        raise HTTPAcquisitionError(
            "dns_resolution_failed", "URL host could not be resolved"
        ) from error
    return _validate_public_address_values(addresses)


def _validate_public_address_values(addresses: Sequence[str]) -> tuple[str, ...]:
    unique = tuple(dict.fromkeys(addresses))
    if not unique or len(unique) > _MAX_RESOLVED_ADDRESSES:
        raise HTTPAcquisitionError(
            "destination_not_public", "URL host has no acceptable public addresses"
        )
    for value in unique:
        try:
            address = ipaddress.ip_address(value)
        except ValueError as error:
            raise HTTPAcquisitionError(
                "destination_not_public", "URL host resolved to an invalid address"
            ) from error
        if (
            isinstance(address, ipaddress.IPv6Address)
            and address.ipv4_mapped is not None
        ):
            address = address.ipv4_mapped
        if not address.is_global:
            raise HTTPAcquisitionError(
                "destination_not_public", "URL host resolved to a non-public address"
            )
    return unique


def _read_bounded_body(response: httpx.Response, limit: int) -> bytes:
    content_length = response.headers.get("content-length")
    declared_length: int | None = None
    if content_length is not None:
        if not content_length.isascii() or not content_length.isdecimal():
            raise HTTPAcquisitionError(
                "invalid_content_length", "HTTP Content-Length is invalid"
            )
        try:
            declared_length = int(content_length)
        except ValueError as error:
            raise HTTPAcquisitionError(
                "invalid_content_length", "HTTP Content-Length is invalid"
            ) from error
        if declared_length > limit:
            raise HTTPAcquisitionError(
                "response_too_large", "HTTP response exceeds the size limit"
            )
    encoding = response.headers.get("content-encoding", "identity").strip().lower()
    if encoding == "identity":
        decoder = None
    elif encoding == "gzip":
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
    elif encoding == "deflate":
        decoder = zlib.decompressobj()
    else:
        raise HTTPAcquisitionError(
            "unsupported_content_encoding", "HTTP content encoding is unsupported"
        )

    output = bytearray()
    wire_size = 0
    chunk_size = max(1, min(_STREAM_CHUNK_BYTES, limit + 1))
    try:
        for chunk in response.iter_raw(chunk_size=chunk_size):
            wire_size += len(chunk)
            if wire_size > limit:
                raise HTTPAcquisitionError(
                    "response_too_large", "HTTP response exceeds the size limit"
                )
            pending = chunk
            while pending:
                if decoder is None:
                    decoded = pending
                    pending = b""
                else:
                    decoded = decoder.decompress(pending, limit - len(output) + 1)
                    next_pending = decoder.unconsumed_tail
                    if decoder.unused_data:
                        raise HTTPAcquisitionError(
                            "invalid_content_encoding",
                            "HTTP response has trailing encoded data",
                        )
                    if (
                        next_pending
                        and len(next_pending) >= len(pending)
                        and not decoded
                    ):
                        raise HTTPAcquisitionError(
                            "invalid_content_encoding",
                            "HTTP response decoder made no progress",
                        )
                    pending = next_pending
                if len(decoded) > limit - len(output):
                    raise HTTPAcquisitionError(
                        "response_too_large", "HTTP response exceeds the size limit"
                    )
                output.extend(decoded)
        if declared_length is not None and wire_size != declared_length:
            raise HTTPAcquisitionError(
                "content_length_mismatch",
                "HTTP response length does not match Content-Length",
            )
        if decoder is not None and not decoder.eof:
            raise HTTPAcquisitionError(
                "invalid_content_encoding", "HTTP response encoding is incomplete"
            )
    except zlib.error as error:
        raise HTTPAcquisitionError(
            "invalid_content_encoding", "HTTP response encoding is invalid"
        ) from error
    return bytes(output)
