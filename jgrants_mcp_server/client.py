"""Small synchronous client for the public JGrants API.

This module deliberately has no MCP or document-conversion dependencies.  It
returns the API envelope unchanged so callers can handle v1 and v2 explicitly.
"""

from __future__ import annotations

import json
import math
import re
import threading
import time
import zlib
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Iterator

import httpx

API_ROOT = "https://api.jgrants-portal.go.jp/exp"
MAX_RESPONSE_BYTES = 64 * 1024 * 1024
MAX_RETRY_AFTER_SECONDS = 5.0
_MIN_RETRY_DELAY_SECONDS = 0.2
_RETRY_STATUSES = frozenset({429, 502, 503, 504})
_SORT_FIELDS = frozenset(
    {"created_date", "acceptance_start_datetime", "acceptance_end_datetime"}
)
_SUBSIDY_ID = re.compile(r"[A-Za-z0-9_-]{1,18}\Z")
_SURROGATES = re.compile(r"[\ud800-\udfff]")
_MAX_JSON_DEPTH = 128
_DECODE_CHUNK_BYTES = 64 * 1024


class JGrantsError(Exception):
    """A stable, safe error contract for the CLI and other callers."""

    def __init__(
        self,
        code: str,
        message: str,
        exit_code: int = 3,
        status_code: int | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.exit_code = exit_code
        self.status_code = status_code
        self.retryable = retryable

    def as_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
        }
        if self.status_code is not None:
            result["status_code"] = self.status_code
        return result


def _invalid(message: str) -> JGrantsError:
    return JGrantsError("INVALID_ARGUMENT", message, exit_code=2)


def _reject_json_constant(value: str) -> None:
    # Python's default decoder otherwise accepts NaN and Infinity as JSON.
    raise ValueError("Non-finite JSON number")


def _finite_json_float(value: str) -> float:
    # parse_constant does not see finite-looking literals such as 1e400.
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Non-finite JSON number")
    return number


def _validate_json_tree(value: Any) -> None:
    """Reject values that cannot safely survive copying and UTF-8 JSON output."""
    # An iterator stack uses space proportional to depth, not the number of
    # search results. Never recursively traverse an untrusted JSON tree.
    stack = [(iter((value,)), 0)]
    while stack:
        items, depth = stack[-1]
        try:
            item = next(items)
        except StopIteration:
            stack.pop()
            continue
        if isinstance(item, (dict, list)):
            if depth >= _MAX_JSON_DEPTH:
                raise ValueError("Excessive JSON nesting")
            if isinstance(item, dict):
                if any(_SURROGATES.search(key) for key in item):
                    raise ValueError("Invalid Unicode in JSON")
                children = iter(item.values())
            else:
                children = iter(item)
            stack.append((children, depth + 1))
        elif isinstance(item, str) and _SURROGATES.search(item):
            raise ValueError("Invalid Unicode in JSON")


def _response_too_large() -> JGrantsError:
    return JGrantsError(
        "RESPONSE_TOO_LARGE", "JGrants API response exceeds the 64 MiB limit."
    )


def _invalid_encoding() -> JGrantsError:
    return JGrantsError(
        "INVALID_RESPONSE", "JGrants API returned an invalid response encoding."
    )


def _response_chunks(response: httpx.Response) -> Iterator[bytes]:
    """Decode raw HTTP bytes with bounded allocations and complete streams.

    HTTPX's iter_bytes() decompresses before yielding a chunk, so checking a
    yielded chunk's size cannot bound the decompressor's allocation.
    """
    encodings = [
        value.strip().lower()
        for value in response.headers.get("Content-Encoding", "").split(",")
        if value.strip().lower() not in {"", "identity"}
    ]
    if len(encodings) > 1 or any(
        value not in {"gzip", "x-gzip", "deflate"} for value in encodings
    ):
        raise _invalid_encoding()
    # Custom transports may supply an already-read response. Its public content
    # property contains decoded bytes; normal network responses remain streams.
    if response.is_stream_consumed:
        content = response.content
        if len(content) > MAX_RESPONSE_BYTES:
            raise _response_too_large()
        yield content
        return

    encoding = encodings[0] if encodings else "identity"
    decoder = (
        zlib.decompressobj(zlib.MAX_WBITS | 16)
        if encoding in {"gzip", "x-gzip"} else None
    )
    prefix = bytearray()
    wire_size = decoded_size = 0
    for chunk in response.iter_raw():
        wire_size += len(chunk)
        if wire_size > MAX_RESPONSE_BYTES:
            raise _response_too_large()
        if encoding == "identity":
            yield chunk
            continue
        if not chunk:
            continue
        if decoder is None:
            # HTTP "deflate" uses a zlib wrapper, but accept the raw DEFLATE
            # variant supported by HTTPX too. Two bytes identify the wrapper
            # even when the header arrives in separate network chunks.
            needed = 2 - len(prefix)
            prefix.extend(chunk[:needed])
            chunk = chunk[needed:]
            if len(prefix) < 2:
                continue
            wrapped = (
                prefix[0] & 0x0F == 8
                and prefix[0] >> 4 <= 7
                and int.from_bytes(prefix) % 31 == 0
            )
            decoder = zlib.decompressobj(zlib.MAX_WBITS if wrapped else -zlib.MAX_WBITS)
            chunk = bytes(prefix) + chunk
        elif decoder.eof:
            if encoding == "deflate":
                raise _invalid_encoding()
            # A gzip representation may contain multiple consecutive members.
            decoder = zlib.decompressobj(zlib.MAX_WBITS | 16)
        while True:
            maximum = min(_DECODE_CHUNK_BYTES, MAX_RESPONSE_BYTES - decoded_size + 1)
            try:
                decoded = decoder.decompress(chunk, maximum)
            except zlib.error:
                raise _invalid_encoding() from None
            decoded_size += len(decoded)
            if decoded_size > MAX_RESPONSE_BYTES:
                raise _response_too_large()
            if decoded:
                yield decoded
            if decoder.eof:
                chunk = decoder.unused_data
                if not chunk:
                    break
                if encoding == "deflate":
                    raise _invalid_encoding()
                decoder = zlib.decompressobj(zlib.MAX_WBITS | 16)
            else:
                chunk = decoder.unconsumed_tail
                if not chunk and len(decoded) < maximum:
                    break
    if encoding != "identity" and (decoder is None or not decoder.eof):
        raise _invalid_encoding()


class JGrantsClient:
    """Make bounded, read-only requests without starting a local server.

    ``retries`` counts additional attempts, not the initial request.  A
    Retry-After above five seconds stops automatic retries rather than making
    an earlier request than the API requested.  The caller can retry later.
    """

    def __init__(
        self,
        base_url: str = API_ROOT,
        timeout: float = 30,
        retries: int = 2,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not isinstance(base_url, str) or _SURROGATES.search(base_url):
            raise _invalid("base_url must be an HTTP or HTTPS URL.")
        try:
            url = httpx.URL(base_url)
        except (httpx.InvalidURL, TypeError, ValueError):
            raise _invalid("base_url must be an HTTP or HTTPS URL.") from None
        if (
            url.scheme not in {"http", "https"}
            or not url.host
            or url.username
            or url.password
            or url.query
            or url.fragment
        ):
            raise _invalid(
                "base_url must have an HTTP(S) host and no credentials, query, or fragment."
            )
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            raise _invalid("timeout must be a positive finite number.")
        try:
            timeout = float(timeout)
        except OverflowError:
            raise _invalid("timeout is outside the supported timer range.") from None
        if not math.isfinite(timeout) or timeout <= 0:
            raise _invalid("timeout must be a positive finite number.")
        if timeout > threading.TIMEOUT_MAX:
            raise _invalid("timeout is outside the supported timer range.")
        if isinstance(retries, bool) or not isinstance(retries, int) or not 0 <= retries <= 5:
            raise _invalid("retries must be an integer between 0 and 5.")

        self.base_url = str(url).rstrip("/")
        self.retries = retries
        try:
            self._http = httpx.Client(
                base_url=self.base_url + "/",
                timeout=timeout,
                transport=transport,
                follow_redirects=False,
                headers={
                    "Accept": "application/json",
                    "Accept-Encoding": "gzip, deflate",
                    "User-Agent": "jgrants-cli/0.2.0",
                },
            )
        except ImportError:
            raise JGrantsError(
                "MISSING_DEPENDENCY",
                "Proxy support requires httpx[socks]. Reinstall jgrants-cli with its dependencies.",
                exit_code=5,
            ) from None
        except (ValueError, OSError):
            raise _invalid(
                "Could not initialize HTTP configuration. Check proxy and TLS certificate settings."
            ) from None

    def __enter__(self) -> JGrantsClient:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    def search(
        self,
        keyword: str,
        *,
        acceptance: int = 1,
        sort: str = "acceptance_end_datetime",
        order: str = "ASC",
        target_area_search: str | None = None,
        industry: str | None = None,
        use_purpose: str | None = None,
        target_number_of_employees: str | None = None,
        institution_name: str | None = None,
    ) -> dict[str, Any]:
        """Search using the four required API query parameters."""
        if not isinstance(keyword, str) or not 2 <= len(keyword.strip()) <= 255:
            raise _invalid("keyword must contain between 2 and 255 characters.")
        if _SURROGATES.search(keyword):
            raise _invalid("keyword must contain valid Unicode characters.")
        if isinstance(acceptance, bool) or not isinstance(acceptance, int) or acceptance not in (0, 1):
            raise _invalid("acceptance must be 0 or 1.")
        if not isinstance(sort, str) or sort not in _SORT_FIELDS:
            raise _invalid(
                "sort must be created_date, acceptance_start_datetime, or acceptance_end_datetime."
            )
        if not isinstance(order, str) or order.upper() not in {"ASC", "DESC"}:
            raise _invalid("order must be ASC or DESC.")

        params: dict[str, str] = {
            "keyword": keyword.strip(),
            "acceptance": str(acceptance),
            "sort": sort,
            "order": order.upper(),
        }
        for name, value in {
            "target_area_search": target_area_search,
            "industry": industry,
            "use_purpose": use_purpose,
            "target_number_of_employees": target_number_of_employees,
            "institution_name": institution_name,
        }.items():
            if value is not None:
                if not isinstance(value, str) or not value.strip():
                    raise _invalid(f"{name} must be a non-empty string when supplied.")
                if _SURROGATES.search(value):
                    raise _invalid(f"{name} must contain valid Unicode characters.")
                params[name] = value.strip()
        return self._get("v1/public/subsidies", params=params)

    def detail(self, subsidy_id: str, *, version: int = 2) -> dict[str, Any]:
        """Fetch exactly the requested version; never silently fall back."""
        if not isinstance(subsidy_id, str) or _SUBSIDY_ID.fullmatch(subsidy_id) is None:
            raise _invalid(
                "subsidy_id must be 1 to 18 ASCII letters, digits, underscores, or hyphens."
            )
        if isinstance(version, bool) or not isinstance(version, int) or version not in (1, 2):
            raise _invalid("version must be 1 or 2.")
        return self._get(f"v{version}/public/subsidies/id/{subsidy_id}")

    @staticmethod
    def _retry_delay(attempt: int, retry_after: str | None = None) -> float | None:
        if retry_after:
            try:
                seconds = float(retry_after)
            except ValueError:
                try:
                    deadline = parsedate_to_datetime(retry_after)
                    if deadline.tzinfo is None:
                        deadline = deadline.replace(tzinfo=timezone.utc)
                    seconds = (deadline - datetime.now(timezone.utc)).total_seconds()
                except (TypeError, ValueError, OverflowError):
                    seconds = float("nan")
            if math.isfinite(seconds):
                if seconds > MAX_RETRY_AFTER_SECONDS:
                    return None
                return max(_MIN_RETRY_DELAY_SECONDS, seconds)
        return min(0.5 * (2**attempt), MAX_RETRY_AFTER_SECONDS)

    def _get(
        self, path: str, params: dict[str, str] | None = None
    ) -> dict[str, Any]:
        for attempt in range(self.retries + 1):
            delay: float | None = None
            try:
                with self._http.stream("GET", path, params=params) as response:
                    if not 200 <= response.status_code < 300:
                        error = JGrantsError(
                            "HTTP_ERROR",
                            f"JGrants API returned HTTP {response.status_code}.",
                            status_code=response.status_code,
                            retryable=response.status_code in _RETRY_STATUSES,
                        )
                        if error.retryable and attempt < self.retries:
                            delay = self._retry_delay(
                                attempt, response.headers.get("Retry-After")
                            )
                        if delay is None:
                            raise error
                    else:
                        return self._read_envelope(response)
            except httpx.TimeoutException:
                error = JGrantsError(
                    "TIMEOUT", "JGrants API request timed out.", retryable=True
                )
                if attempt >= self.retries:
                    raise error from None
                delay = self._retry_delay(attempt)
            except (httpx.NetworkError, httpx.RemoteProtocolError):
                error = JGrantsError(
                    "NETWORK_ERROR", "Could not connect to the JGrants API.", retryable=True
                )
                if attempt >= self.retries:
                    raise error from None
                delay = self._retry_delay(attempt)
            except httpx.DecodingError:
                raise JGrantsError(
                    "INVALID_RESPONSE", "JGrants API returned an invalid response encoding."
                ) from None
            except httpx.RequestError:
                raise JGrantsError(
                    "NETWORK_ERROR", "JGrants API request failed."
                ) from None
            if delay is not None:
                time.sleep(delay)
        # Every attempt either returns, raises, or retries.  Keep an explicit
        # safe error if this invariant changes during future maintenance.
        raise JGrantsError("NETWORK_ERROR", "JGrants API request failed.")

    @staticmethod
    def _read_envelope(response: httpx.Response) -> dict[str, Any]:
        length_header = response.headers.get("Content-Length", "")
        try:
            declared_length = int(length_header)
        except ValueError:
            declared_length = 0
        if declared_length > MAX_RESPONSE_BYTES:
            raise _response_too_large()
        body = bytearray()
        for chunk in _response_chunks(response):
            if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                raise _response_too_large()
            body.extend(chunk)
        try:
            envelope = json.loads(
                body, parse_constant=_reject_json_constant, parse_float=_finite_json_float
            )
            _validate_json_tree(envelope)
        except (ValueError, UnicodeError, RecursionError):
            raise JGrantsError(
                "INVALID_RESPONSE", "JGrants API returned invalid JSON."
            ) from None
        if (
            not isinstance(envelope, dict)
            or not isinstance(envelope.get("result"), list)
            or any(not isinstance(item, dict) for item in envelope["result"])
            or envelope.get("error")
        ):
            raise JGrantsError(
                "INVALID_RESPONSE", "JGrants API response must contain a result array of objects."
            )
        return envelope
