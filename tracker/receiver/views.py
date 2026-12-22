"""The ingest endpoint: the contract's checks in its order, then one write (contract README).

Logs one fixed line per request: status, code, key id, the key's app, latency and a request ID
made here. It never logs or returns a submitted value, a field name, a header value, a validator
message or a database error's text.
"""

import json
import logging
import re
import time
import uuid
from dataclasses import dataclass

from django.conf import settings
from django.http import HttpRequest, HttpResponse
from django.views.decorators.csrf import csrf_exempt

from errors.keys import is_well_formed
from receiver import keys_lookup, services, store
from receiver.contract import InvalidJson
from receiver.keys_lookup import KeyInfo

logger = logging.getLogger("receiver.requests")

CONTENT_LENGTH = re.compile(r"\A[0-9]{1,10}\Z")
UTF8_CHARSET = ["charset=utf-8"]
METHOD = "POST"
# Not in the contract (it defines only the ingest URL): the plainest code it has.
OFF_CONTRACT_CODE = "bad_request"


@dataclass(frozen=True)
class Answer:
    status: int
    code: str | None
    key: KeyInfo | None = None
    retry_after: int | None = None


def _status(code: str | None) -> int:
    """The status for a code, as protocol.json lists it."""
    for response in services.get_contract().protocol["responses"]:
        if response["code"] == code:
            return response["status"]
    raise KeyError("not a contract code")


def _fail(code: str | None, key: KeyInfo | None = None, retry_after: int | None = None) -> Answer:
    return Answer(_status(code), code, key, retry_after)


@csrf_exempt
def receive(request: HttpRequest) -> HttpResponse:
    started = time.perf_counter()
    request_id = str(uuid.uuid4())
    try:
        answer = _answer(request, request_id)
    except Exception as error:  # noqa: BLE001 - the class is logged; the text may hold values
        logger.error("unexpected error (%s) request_id=%s", type(error).__name__, request_id)
        answer = _fail("unavailable")
    key = answer.key
    logger.info("report status=%d code=%s key_id=%s app=%s latency_ms=%d request_id=%s", answer.status,
                answer.code or "-", key.key_id if key else "-", key.app if key else "-",
                (time.perf_counter() - started) * 1000, request_id)
    return _response(answer, request_id)


def _answer(request: HttpRequest, request_id: str) -> Answer:
    if request.method != METHOD:
        return Answer(405, OFF_CONTRACT_CODE)
    contract = services.get_contract()
    key = _check_key(request, contract.protocol["key_header"], request_id)
    if isinstance(key, Answer):
        return key
    decision = services.get_limiter().take(key.key_id)
    if not decision.allowed:
        return _fail("rate_limited", key, decision.retry_after)
    body = _read_checked_body(request, contract.max_body_bytes, contract.protocol["content_type"])
    if isinstance(body, str):
        return _fail(body, key)
    try:
        report = contract.parse(body)
    except InvalidJson:
        return _fail("invalid_json", key)
    if not contract.is_valid(report):
        return _counted("invalid_report", key, request_id)
    if (report["app"], report["environment"]) != (key.app, key.environment):
        return _counted("app_mismatch", key, request_id)
    scrubbed, changed = contract.scrub(report)
    try:
        store.write(key, scrubbed, contract.fingerprint(scrubbed), changed)
    except store.Unavailable as error:
        logger.warning("database unavailable (%s) request_id=%s", error, request_id)
        return _fail("unavailable", key)
    return _fail(None, key)


def _check_key(request: HttpRequest, header: str, request_id: str) -> KeyInfo | Answer:
    """Checks 1 and 2. A missing or malformed key never reaches the database."""
    text = request.headers.get(header)
    if text is None or not is_well_formed(text):
        return _fail("unauthorized")
    try:
        key = keys_lookup.find(text, services.get_key_cache(), secret=settings.KEY_HASH_SECRET)
    except store.Unavailable as error:
        # Never 401 for a key that couldn't be looked up: the catcher would pause for 5 minutes.
        logger.warning("database unavailable (%s) request_id=%s", error, request_id)
        return _fail("unavailable")
    return key if key is not None else _fail("unauthorized")


def _read_checked_body(request: HttpRequest, limit: int, content_type: str) -> bytes | str:
    """Checks 4 and 5, then the body. Returns the body, or the failing code.

    Nothing reads the body until its size is accepted.
    """
    length = request.META.get("CONTENT_LENGTH") or ""
    if "HTTP_TRANSFER_ENCODING" in request.META or not CONTENT_LENGTH.fullmatch(length):
        return "bad_request"
    if int(length) > limit:
        return "report_too_large"
    if "HTTP_CONTENT_ENCODING" in request.META or not _is_json_in_utf8(request, content_type):
        return "bad_request"
    body = _read_exactly(request, int(length))
    return "bad_request" if body is None else body


def _is_json_in_utf8(request: HttpRequest, content_type: str) -> bool:
    parts = [part.strip().lower() for part in request.META.get("CONTENT_TYPE", "").split(";")]
    return parts[0] == content_type and parts[1:] in ([], UTF8_CHARSET)


def _read_exactly(request: HttpRequest, length: int) -> bytes | None:
    """The first `length` bytes, or None if the body ends sooner."""
    chunks: list[bytes] = []
    remaining = length
    while remaining:
        chunk = request.read(remaining)
        if not chunk:
            return None
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _counted(code: str, key: KeyInfo, request_id: str) -> Answer:
    """A 400 that adds to the key's app's counter. A failed update is logged; the answer stands."""
    try:
        store.add_to_counter(key.app_id, code)
    except store.Unavailable as error:
        logger.warning("counter update failed (%s) request_id=%s", error, request_id)
    return _fail(code, key)


def _response(answer: Answer, request_id: str) -> HttpResponse:
    envelope = {"success": answer.code is None, "data": None, "error": answer.code}
    response = HttpResponse(json.dumps(envelope), status=answer.status, content_type="application/json")
    response["X-Request-ID"] = request_id
    if answer.retry_after is not None:
        response["Retry-After"] = str(answer.retry_after)
    if answer.status == 405:
        response["Allow"] = METHOD
    return response


def not_found(request: HttpRequest, exception: Exception) -> HttpResponse:
    return _response(Answer(404, OFF_CONTRACT_CODE), str(uuid.uuid4()))


def server_error(request: HttpRequest) -> HttpResponse:
    return _response(_fail("unavailable"), str(uuid.uuid4()))
