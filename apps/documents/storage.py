"""Storage port for document bytes. A document remembers the backend that holds it, so switching
DOCUMENT_STORAGE_BACKEND never orphans old files.

`local`: files under MEDIA_ROOT/documents, named by a random id (never by the client's file name).
`google_drive`: files in one Drive folder, through the Drive v3 REST API over plain HTTPS. Auth is
a service account (RS256 JWT bearer grant) or an OAuth refresh token.
`s3`: objects in one bucket of any S3-compatible service (AWS_* settings), over plain HTTPS.
Blank configuration answers 503 DOCUMENT_STORAGE_NOT_CONFIGURED. Tests replace `BACKENDS` entries
with fakes / mock `http`.
"""

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from django.conf import settings

from apps.kernel.errors import ApiError

DRIVE_FILES = "https://www.googleapis.com/drive/v3/files"
DRIVE_UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
TOKEN_URL = "https://oauth2.googleapis.com/token"
DRIVE_SCOPE = "https://www.googleapis.com/auth/drive"
_DRIVE_ID = re.compile(r"^[A-Za-z0-9_-]{10,128}$")
_S3_REF = re.compile(r"^documents/[0-9a-f]{32}\.bin$")
_LOCAL_REF = re.compile(r"^[0-9a-f]{2}/[0-9a-f]{32}\.bin$")


class StorageError(Exception):
    """The backend failed (network, quota, permissions, missing file)."""


class DocumentStorage(Protocol):
    code: str

    def put(self, key: str, data: bytes) -> str:
        """Store `data` under the random hex `key`; return the opaque reference to keep."""

    def get(self, ref: str) -> bytes: ...

    def delete(self, ref: str) -> None: ...


def not_configured(detail: str = "") -> ApiError:
    return ApiError(
        "DOCUMENT_STORAGE_NOT_CONFIGURED",
        503,
        detail or "The document storage backend is not configured.",
    )


class LocalStorage:
    code = "local"

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def _path(self, ref: str) -> Path:
        if not _LOCAL_REF.match(ref):
            raise StorageError("invalid storage reference")
        return self.root / ref

    def put(self, key: str, data: bytes) -> str:
        ref = f"{key[:2]}/{key}.bin"
        path = self._path(ref)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            os.replace(tmp, path)
        except OSError as exc:
            raise StorageError(f"local write failed: {exc.__class__.__name__}") from None
        return ref

    def get(self, ref: str) -> bytes:
        try:
            return self._path(ref).read_bytes()
        except OSError:
            raise StorageError("file not found") from None

    def delete(self, ref: str) -> None:
        try:
            self._path(ref).unlink(missing_ok=True)
        except OSError:
            raise StorageError("local delete failed") from None


Http = Callable[[str, str, dict, bytes | None, int], tuple[int, bytes]]


def urllib_http(method: str, url: str, headers: dict, body: bytes | None, timeout: int):
    """(status, body) over HTTPS. Only googleapis and AWS_ENDPOINT_URL_S3 URLs are built here."""
    if not url.startswith("https://"):
        raise StorageError("refusing a non-HTTPS URL")
    request = urllib.request.Request(url, data=body, headers=headers, method=method)  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except (urllib.error.URLError, TimeoutError, OSError):
        raise StorageError("could not reach the storage service") from None


_TOKENS: dict[str, tuple[str, float]] = {}
_TOKEN_LOCK = threading.Lock()


class GoogleDriveStorage:
    code = "google_drive"

    def __init__(self, folder_id: str, credentials: dict, http: Http = urllib_http) -> None:
        self.folder_id = folder_id
        self.credentials = credentials  # {"service_account": {...}} or {"oauth": {...}}
        self.http = http
        self.timeout = settings.DOCUMENT_HTTP_TIMEOUT_SECONDS

    @classmethod
    def from_settings(cls, http: Http = urllib_http) -> "GoogleDriveStorage":
        folder = settings.DOCUMENT_GDRIVE_FOLDER_ID.strip()
        if not _DRIVE_ID.match(folder):
            raise not_configured("DOCUMENT_GDRIVE_FOLDER_ID is not set.")
        raw = settings.DOCUMENT_GDRIVE_SERVICE_ACCOUNT_JSON.strip()
        if raw:
            if not raw.startswith("{"):
                try:
                    raw = Path(raw).read_text()
                except OSError:
                    raise not_configured("The service account file cannot be read.") from None
            try:
                info = json.loads(raw)
            except ValueError:
                raise not_configured("The service account JSON is not valid.") from None
            if not (info.get("client_email") and info.get("private_key")):
                raise not_configured("The service account JSON lacks client_email/private_key.")
            return cls(folder, {"service_account": info}, http)
        oauth = {
            "client_id": settings.DOCUMENT_GDRIVE_CLIENT_ID,
            "client_secret": settings.DOCUMENT_GDRIVE_CLIENT_SECRET,
            "refresh_token": settings.DOCUMENT_GDRIVE_REFRESH_TOKEN,
        }
        if not all(oauth.values()):
            raise not_configured("No Google Drive credentials are set.")
        return cls(folder, {"oauth": oauth}, http)

    # -- auth ----------------------------------------------------------------------------------

    def _fingerprint(self) -> str:
        who = (
            self.credentials.get("service_account", {}).get("client_email")
            or (self.credentials["oauth"]["client_id"])
        )
        return f"{self.folder_id}:{who}"

    def _form_post(self, fields: dict) -> dict:
        body = urllib.parse.urlencode(fields).encode()
        status, raw = self.http(
            "POST",
            TOKEN_URL,
            {"Content-Type": "application/x-www-form-urlencoded"},
            body,
            self.timeout,
        )
        try:
            data = json.loads(raw)
        except ValueError:
            data = {}
        if status != 200 or "access_token" not in data:
            raise StorageError("Google rejected the credentials")
        return data

    def _fetch_token(self) -> tuple[str, int]:
        if "service_account" in self.credentials:
            import jwt  # noqa: PLC0415 - PyJWT, a dependency of simplejwt

            info = self.credentials["service_account"]
            now = int(time.time())
            assertion = jwt.encode(
                {
                    "iss": info["client_email"],
                    "scope": DRIVE_SCOPE,
                    "aud": TOKEN_URL,
                    "iat": now,
                    "exp": now + 3600,
                },
                info["private_key"],
                algorithm="RS256",
            )
            data = self._form_post(
                {
                    "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                    "assertion": assertion,
                }
            )
        else:
            oauth = self.credentials["oauth"]
            data = self._form_post({"grant_type": "refresh_token", **oauth})
        return data["access_token"], int(data.get("expires_in", 3600))

    def _token(self) -> str:
        key = self._fingerprint()
        with _TOKEN_LOCK:
            cached = _TOKENS.get(key)
            if cached and cached[1] > time.time() + 60:
                return cached[0]
        try:
            token, ttl = self._fetch_token()
        except StorageError:
            raise
        except Exception:
            raise StorageError("could not sign in to Google") from None
        with _TOKEN_LOCK:
            _TOKENS[key] = (token, time.time() + ttl)
        return token

    def _call(self, method: str, url: str, headers=None, body: bytes | None = None):
        auth = {"Authorization": f"Bearer {self._token()}", **(headers or {})}
        return self.http(method, url, auth, body, self.timeout)

    # -- port ----------------------------------------------------------------------------------

    def put(self, key: str, data: bytes) -> str:
        boundary = secrets.token_hex(16)
        meta = json.dumps({"name": f"{key}.bin", "parents": [self.folder_id]})
        body = (
            (
                f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{meta}\r\n"
                f"--{boundary}\r\nContent-Type: application/octet-stream\r\n\r\n"
            ).encode()
            + data
            + f"\r\n--{boundary}--".encode()
        )
        status, raw = self._call(
            "POST",
            f"{DRIVE_UPLOAD}?uploadType=multipart&supportsAllDrives=true&fields=id",
            {"Content-Type": f"multipart/related; boundary={boundary}"},
            body,
        )
        try:
            ref = json.loads(raw).get("id", "")
        except ValueError:
            ref = ""
        if status not in (200, 201) or not _DRIVE_ID.match(ref):
            raise StorageError(f"Google Drive upload failed ({status})")
        return ref

    def get(self, ref: str) -> bytes:
        if not _DRIVE_ID.match(ref):
            raise StorageError("invalid storage reference")
        status, raw = self._call("GET", f"{DRIVE_FILES}/{ref}?alt=media&supportsAllDrives=true")
        if status != 200:
            raise StorageError(f"Google Drive download failed ({status})")
        return raw

    def delete(self, ref: str) -> None:
        if not _DRIVE_ID.match(ref):
            raise StorageError("invalid storage reference")
        status, _ = self._call("DELETE", f"{DRIVE_FILES}/{ref}?supportsAllDrives=true")
        if status not in (200, 204, 404):
            raise StorageError(f"Google Drive delete failed ({status})")


class S3Storage:
    code = "s3"

    def __init__(self, bucket_url: str, region: str, key_id: str, secret: str, http: Http) -> None:
        self.bucket_url = bucket_url
        self.region = region
        self.key_id = key_id
        self.secret = secret
        self.http = http
        self.timeout = settings.DOCUMENT_HTTP_TIMEOUT_SECONDS

    @classmethod
    def from_settings(cls, http: Http = urllib_http) -> "S3Storage":
        names = (
            "AWS_ENDPOINT_URL_S3",
            "AWS_STORAGE_BUCKET_NAME",
            "AWS_REGION",
            "AWS_ACCESS_KEY_ID",
            "AWS_SECRET_ACCESS_KEY",
        )
        values = [getattr(settings, name).strip() for name in names]
        missing = [name for name, value in zip(names, values, strict=True) if not value]
        if missing:
            raise not_configured(f"{', '.join(missing)} is not set.")
        endpoint, bucket, region, key_id, secret = values
        if not endpoint.startswith("https://"):
            raise not_configured("AWS_ENDPOINT_URL_S3 must start with https://.")
        # Path-style (host/bucket/key): the only form every S3-compatible service accepts.
        bucket_url = f"{endpoint.rstrip('/')}/{urllib.parse.quote(bucket, safe='')}"
        return cls(bucket_url, region, key_id, secret, http)

    def _signed_headers(self, method: str, url: str, body: bytes, now: datetime) -> dict:
        """AWS Signature Version 4 for a URL without a query string."""
        parts = urllib.parse.urlsplit(url)
        stamp = now.strftime("%Y%m%dT%H%M%SZ")
        digest = hashlib.sha256(body).hexdigest()
        headers = {"host": parts.netloc, "x-amz-content-sha256": digest, "x-amz-date": stamp}
        names = ";".join(headers)
        lines = "".join(f"{name}:{value}\n" for name, value in headers.items())
        canonical = f"{method}\n{parts.path}\n\n{lines}\n{names}\n{digest}"
        scope = f"{stamp[:8]}/{self.region}/s3/aws4_request"
        to_sign = (
            f"AWS4-HMAC-SHA256\n{stamp}\n{scope}\n{hashlib.sha256(canonical.encode()).hexdigest()}"
        )
        key = f"AWS4{self.secret}".encode()
        for part in (*scope.split("/"), to_sign):
            key = hmac.new(key, part.encode(), hashlib.sha256).digest()
        headers["Authorization"] = (
            f"AWS4-HMAC-SHA256 Credential={self.key_id}/{scope},"
            f"SignedHeaders={names},Signature={key.hex()}"
        )
        return headers

    def _call(self, method: str, ref: str, body: bytes | None = None) -> tuple[int, bytes]:
        if not _S3_REF.match(ref):
            raise StorageError("invalid storage reference")
        url = f"{self.bucket_url}/{ref}"
        headers = self._signed_headers(method, url, body or b"", datetime.now(UTC))
        if body is not None:
            headers["Content-Type"] = "application/octet-stream"
        return self.http(method, url, headers, body, self.timeout)

    def put(self, key: str, data: bytes) -> str:
        ref = f"documents/{key}.bin"
        status, _ = self._call("PUT", ref, data)
        if status != 200:
            raise StorageError(f"S3 upload failed ({status})")
        return ref

    def get(self, ref: str) -> bytes:
        status, raw = self._call("GET", ref)
        if status != 200:
            raise StorageError(f"S3 download failed ({status})")
        return raw

    def delete(self, ref: str) -> None:
        status, _ = self._call("DELETE", ref)
        if status not in (200, 204, 404):
            raise StorageError(f"S3 delete failed ({status})")


def _local() -> DocumentStorage:
    return LocalStorage(Path(settings.MEDIA_ROOT) / "documents")


BACKENDS: dict[str, Callable[[], DocumentStorage]] = {
    "local": _local,
    "google_drive": GoogleDriveStorage.from_settings,
    "s3": S3Storage.from_settings,
}


def get_storage(code: str | None = None) -> DocumentStorage:
    """The backend `code` (default: DOCUMENT_STORAGE_BACKEND); 503 when unknown or unconfigured."""
    code = code or settings.DOCUMENT_STORAGE_BACKEND
    factory = BACKENDS.get(code)
    if factory is None:
        raise not_configured(f"Unknown storage backend {code!r}.")
    return factory()


def backend_configured(code: str) -> bool:
    try:
        get_storage(code)
    except ApiError:
        return False
    return True


def new_key() -> str:
    return secrets.token_hex(16)
