"""Read the staff master API. No sample data, proxy, redirect or global cache."""

import http.client
import ipaddress
import json
import math
from pathlib import Path
import re
import ssl
import time
import unicodedata
from urllib.parse import urlencode, urlsplit
from uuid import UUID

from flask import current_app, has_request_context, request

MAX_BODY = 1024 * 1024
MAX_EMPLOYEES = 5000
MAX_PAGES = 50
PER_PAGE = 100
SERVICE_BUDGET = 12.0


class StaffServiceError(RuntimeError):
    """Only a non-sensitive, stable message may cross the application boundary."""

    def __init__(self):
        super().__init__("Staff service unavailable. Try again later.")


def canonical_staff_uuid(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = UUID(value)
    except (ValueError, AttributeError):
        return None
    return value if str(parsed) == value and parsed.int != 0 else None


def _configuration():
    try:
        base = str(current_app.config.get("STAFF_API_URL", "")).rstrip("/")
        parts = urlsplit(base)
        if (
            parts.scheme not in ("http", "https")
            or not parts.hostname
            or parts.username
            or parts.password
            or parts.query
            or parts.fragment
            or "\\" in base
            or any(ord(c) < 33 for c in base)
        ):
            raise ValueError
        if parts.scheme == "http":
            try:
                local = ipaddress.ip_address(parts.hostname).is_loopback
            except ValueError:
                local = parts.hostname.lower() == "localhost"
            if not local:
                raise ValueError
        port = parts.port
        timeout = float(current_app.config.get("STAFF_API_TIMEOUT", 3))
        if not math.isfinite(timeout) or not 0.05 <= timeout <= 10:
            raise ValueError
        token = current_app.config.get("STAFF_API_TOKEN")
        if not token:
            token_file = current_app.config.get("STAFF_API_TOKEN_FILE") or str(
                Path(current_app.instance_path) / "staff-api-token"
            )
            with Path(token_file).open("rb") as handle:
                raw = handle.read(513)
            if len(raw) > 512:
                raise ValueError
            token = raw.decode("ascii")
        token = str(token).strip()
        if not re.fullmatch(r"staff_[A-Za-z0-9_-]{32,180}", token):
            raise ValueError
        prefix = parts.path.rstrip("/")
        if prefix and (".." in prefix.split("/") or "%" in prefix):
            raise ValueError
        return parts.scheme, parts.hostname, port, prefix, token, timeout
    except (ValueError, TypeError, OSError, UnicodeError):
        raise StaffServiceError() from None


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _request_json(suffix, *, page=None, allow_missing=False, deadline=None):
    scheme, host, port, prefix, token, timeout = _configuration()
    deadline = deadline or time.monotonic() + SERVICE_BUDGET
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise StaffServiceError()
    connection = response = None
    try:
        options = {"timeout": min(timeout, remaining)}
        if scheme == "https":
            options["context"] = ssl.create_default_context()
        connection_type = (
            http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
        )
        connection = connection_type(host, port, **options)
        target = prefix + "/api/v1/staff" + suffix
        if page is not None:
            target += "?" + urlencode({"page": page, "per_page": PER_PAGE})
        connection.request(
            "GET",
            target,
            headers={
                "Authorization": "Bearer " + token,
                "Accept": "application/json",
                "Accept-Encoding": "identity",
            },
        )
        response = connection.getresponse()
        if allow_missing and response.status == 404:
            return None
        if response.status != 200:
            raise ValueError
        if (
            response.getheader("Content-Type", "").split(";", 1)[0].strip().lower()
            != "application/json"
        ):
            raise ValueError
        if response.getheader("Content-Encoding", "identity").strip().lower() not in (
            "",
            "identity",
        ):
            raise ValueError
        length = response.getheader("Content-Length")
        if length is not None and (not length.isdigit() or int(length) > MAX_BODY):
            raise ValueError
        chunks, size = [], 0
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ValueError
            if connection.sock is not None:
                connection.sock.settimeout(min(timeout, remaining))
            chunk = response.read1(min(65536, MAX_BODY + 1 - size))
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
            if size > MAX_BODY:
                raise ValueError
        body = b"".join(chunks)
        if length is not None and len(body) != int(length):
            raise ValueError
        value = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_object)
        if not isinstance(value, dict):
            raise ValueError
        return value
    except (ValueError, TypeError, OSError, UnicodeError, http.client.HTTPException):
        raise StaffServiceError() from None
    finally:
        if response is not None:
            response.close()
        if connection is not None:
            connection.close()


def _text(record, key, limit):
    value = record.get(key)
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > limit
        or not value.isprintable()
    ):
        raise StaffServiceError()
    return value.strip()


def _employee(record):
    if not isinstance(record, dict) or not canonical_staff_uuid(record.get("id")):
        raise StaffServiceError()
    return {
        "id": record["id"],
        "staff_id": _text(record, "staff_id", 50),
        "name": _text(record, "full_name", 150),
        "department": _text(record, "department", 100),
        "position": _text(record, "position", 100),
        "status": _text(record, "status", 100),
        "status_code": _text(record, "status_code", 100),
    }


class StaffDirectory:
    """One read-only view of staff. The fetch function may be replaced in tests."""

    def __init__(self, fetch):
        self._fetch = fetch
        self._snapshot = None
        self._details = {}

    def all(self):
        """Read a consistent paginated snapshot once for this directory object."""
        if self._snapshot is not None:
            return [row.copy() for row in self._snapshot]
        result, seen, codes, expected = [], set(), set(), None
        deadline = time.monotonic() + SERVICE_BUDGET
        for page in range(1, MAX_PAGES + 1):
            envelope = self._fetch("", page=page, deadline=deadline)
            data, meta = envelope.get("data"), envelope.get("pagination")
            if not isinstance(data, list) or not isinstance(meta, dict):
                raise StaffServiceError()
            if any(type(meta.get(k)) is not int for k in ("page", "pages", "total", "per_page")):
                raise StaffServiceError()
            total, pages, size = meta["total"], meta["pages"], meta["per_page"]
            if (
                meta["page"] != page
                or size != PER_PAGE
                or not 0 <= total <= MAX_EMPLOYEES
                or not 1 <= pages <= MAX_PAGES
                or pages != max(1, math.ceil(total / size))
            ):
                raise StaffServiceError()
            signature = (total, pages, size)
            if expected is not None and signature != expected:
                raise StaffServiceError()
            expected = signature
            if len(data) != min(size, max(0, total - (page - 1) * size)):
                raise StaffServiceError()
            for raw in data:
                employee = _employee(raw)
                code = unicodedata.normalize("NFKC", employee["staff_id"]).casefold()
                if employee["id"] in seen or code in codes:
                    raise StaffServiceError()
                seen.add(employee["id"])
                codes.add(code)
                result.append(employee)
            if page == pages:
                self._snapshot = result
                self._details.update({row["id"]: row for row in result})
                return [row.copy() for row in result]
        raise StaffServiceError()

    def get(self, staff_uuid):
        if not canonical_staff_uuid(staff_uuid):
            return None
        details = self._details
        if staff_uuid in details:
            row = details[staff_uuid]
            return row.copy() if row else None
        if self._snapshot is not None:
            return None
        envelope = self._fetch("/" + staff_uuid, allow_missing=True)
        row = _employee(envelope.get("data")) if envelope is not None else None
        if row and row["id"] != staff_uuid:
            raise StaffServiceError()
        details[staff_uuid] = row
        return row.copy() if row else None

    def search(self, keyword="", department="", status=""):
        def normalized(value):
            return unicodedata.normalize("NFKC", str(value or "")).strip().casefold()

        keyword, department, status = (
            normalized(keyword)[:150],
            normalized(department),
            normalized(status),
        )
        return [
            row
            for row in self.all()
            if (
                not keyword
                or keyword in normalized(row["name"])
                or keyword in normalized(row["staff_id"])
            )
            and (not department or department == normalized(row["department"]))
            and (
                not status or status in (normalized(row["status"]), normalized(row["status_code"]))
            )
        ]

    def statistics(self):
        rows = self.all()
        return {
            "total_employees": len(rows),
            "active_employees": sum(row["status_code"] == "active" for row in rows),
            "departments": sorted({row["department"] for row in rows}),
        }


def staff_directory() -> StaffDirectory:
    """Scope snapshots to one request, even when an app context is reused."""
    if not has_request_context():
        return StaffDirectory(_request_json)
    if "contracts.staff_directory" not in request.environ:
        request.environ["contracts.staff_directory"] = StaffDirectory(_request_json)
    return request.environ["contracts.staff_directory"]
