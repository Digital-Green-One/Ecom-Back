import json
from datetime import UTC, datetime

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from apps.documents import storage
from apps.kernel.errors import ApiError


def test_local_roundtrip_and_traversal_guard(tmp_path):
    s = storage.LocalStorage(tmp_path)
    ref = s.put(storage.new_key(), b"hello")
    assert s.get(ref) == b"hello"
    assert oct((tmp_path / ref).stat().st_mode & 0o777) == "0o600"
    s.delete(ref)
    s.delete(ref)  # idempotent
    with pytest.raises(storage.StorageError):
        s.get(ref)
    for bad in ("../../etc/passwd", "aa/../../x.bin", "/etc/passwd", "zz/zz.bin"):
        with pytest.raises(storage.StorageError):
            s.get(bad)


def test_blank_google_drive_config_is_503(settings):
    settings.DOCUMENT_STORAGE_BACKEND = "google_drive"
    with pytest.raises(ApiError) as exc:
        storage.get_storage()
    assert (exc.value.code, exc.value.status) == ("DOCUMENT_STORAGE_NOT_CONFIGURED", 503)
    settings.DOCUMENT_GDRIVE_FOLDER_ID = "folder_1234567890"
    with pytest.raises(ApiError) as exc:  # folder alone is not enough: no credentials
        storage.get_storage()
    assert exc.value.code == "DOCUMENT_STORAGE_NOT_CONFIGURED"
    assert storage.backend_configured("google_drive") is False
    settings.DOCUMENT_STORAGE_BACKEND = "nonsense"
    with pytest.raises(ApiError):
        storage.get_storage()


class FakeGoogle:
    """Records calls and answers like the Google endpoints."""

    def __init__(self):
        self.calls = []
        self.files = {}

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append((method, url, headers, body))
        if url == storage.TOKEN_URL:
            return 200, json.dumps({"access_token": "tok-1", "expires_in": 3600}).encode()
        assert headers["Authorization"] == "Bearer tok-1"
        if method == "POST" and url.startswith(storage.DRIVE_UPLOAD):
            ref = f"file{len(self.files):012d}"
            self.files[ref] = body
            return 200, json.dumps({"id": ref}).encode()
        ref = url.split("/files/")[1].split("?")[0]
        if method == "GET":
            return (200, self.files[ref]) if ref in self.files else (404, b"{}")
        if method == "DELETE":
            self.files.pop(ref, None)
            return 204, b""
        raise AssertionError(url)


@pytest.fixture(autouse=True)
def _fresh_tokens():
    storage._TOKENS.clear()


def test_drive_oauth_refresh_token_flow(settings):
    settings.DOCUMENT_GDRIVE_FOLDER_ID = "folder_1234567890"
    settings.DOCUMENT_GDRIVE_CLIENT_ID = "cid"
    settings.DOCUMENT_GDRIVE_CLIENT_SECRET = "csecret"
    settings.DOCUMENT_GDRIVE_REFRESH_TOKEN = "rtoken"
    http = FakeGoogle()
    drive = storage.GoogleDriveStorage.from_settings(http)
    ref = drive.put("ab" * 16, b"PDFDATA")
    body = http.calls[1][3]
    assert b'"parents": ["folder_1234567890"]' in body and b"PDFDATA" in body
    assert b"invoice" not in body  # only the random key is sent as a file name
    token_call = http.calls[0]
    assert b"grant_type=refresh_token" in token_call[3] and b"rtoken" in token_call[3]
    assert drive.get(ref) == http.files[ref]
    drive.delete(ref)
    drive.put("cd" * 16, b"x")
    assert sum(1 for c in http.calls if c[1] == storage.TOKEN_URL) == 1  # token cached
    with pytest.raises(storage.StorageError):
        drive.get("short")


def test_drive_service_account_signs_a_jwt(settings, tmp_path):
    import jwt

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    path = tmp_path / "sa.json"
    path.write_text(
        json.dumps({"client_email": "svc@proj.iam.gserviceaccount.com", "private_key": pem})
    )
    settings.DOCUMENT_GDRIVE_FOLDER_ID = "folder_1234567890"
    settings.DOCUMENT_GDRIVE_SERVICE_ACCOUNT_JSON = str(path)  # a file path works too
    http = FakeGoogle()
    drive = storage.GoogleDriveStorage.from_settings(http)
    drive.put("ab" * 16, b"data")
    from urllib.parse import parse_qs

    form = parse_qs(http.calls[0][3].decode())
    assert form["grant_type"] == ["urn:ietf:params:oauth:grant-type:jwt-bearer"]
    claims = jwt.decode(
        form["assertion"][0], key.public_key(), algorithms=["RS256"], audience=storage.TOKEN_URL
    )
    assert claims["iss"] == "svc@proj.iam.gserviceaccount.com"
    assert claims["scope"] == storage.DRIVE_SCOPE


def test_drive_errors_become_storage_errors(settings):
    settings.DOCUMENT_GDRIVE_FOLDER_ID = "folder_1234567890"
    settings.DOCUMENT_GDRIVE_CLIENT_ID = settings.DOCUMENT_GDRIVE_CLIENT_SECRET = "x"
    settings.DOCUMENT_GDRIVE_REFRESH_TOKEN = "x"

    def denied(method, url, headers, body, timeout):
        return 401, b'{"error": "invalid_grant"}'

    drive = storage.GoogleDriveStorage.from_settings(denied)
    with pytest.raises(storage.StorageError):
        drive.put("ab" * 16, b"x")
    settings.DOCUMENT_GDRIVE_SERVICE_ACCOUNT_JSON = "{not json"
    with pytest.raises(ApiError):
        storage.GoogleDriveStorage.from_settings()


S3_ENV = {
    "AWS_ENDPOINT_URL_S3": "https://s3.example.com/",
    "AWS_STORAGE_BUCKET_NAME": "shop",
    "AWS_REGION": "ap-southeast-1",
    "AWS_ACCESS_KEY_ID": "AKIDEXAMPLE",
    "AWS_SECRET_ACCESS_KEY": "secret/key+1",
}


@pytest.fixture
def s3_env(settings):
    for name, value in S3_ENV.items():
        setattr(settings, name, value)
    return settings


class FakeS3:
    def __init__(self, status=None):
        self.calls, self.objects, self.status = [], {}, status

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append((method, url, headers))
        if self.status:
            return self.status, b"<Error/>"
        if method == "PUT":
            self.objects[url] = body
            return 200, b""
        if method == "DELETE":
            self.objects.pop(url, None)
            return 204, b""
        return (200, self.objects[url]) if url in self.objects else (404, b"")


def test_s3_roundtrip_uses_path_style_urls_and_random_names(s3_env):
    http = FakeS3()
    s3 = storage.S3Storage.from_settings(http)
    ref = s3.put("ab" * 16, b"PDFDATA")
    assert ref == f"documents/{'ab' * 16}.bin"
    assert http.calls[0][1] == f"https://s3.example.com/shop/{ref}"
    assert s3.get(ref) == b"PDFDATA"
    s3.delete(ref)
    s3.delete(ref)  # idempotent
    with pytest.raises(storage.StorageError):
        s3.get(ref)
    assert not any("secret/key+1" in str(call) for call in http.calls)
    sent = len(http.calls)
    for bad in ("../other/x.bin", "documents/../x.bin", "documents/x.bin?acl", "/etc/passwd"):
        with pytest.raises(storage.StorageError):
            s3.get(bad)
    assert len(http.calls) == sent  # a bad reference never reaches the network


@pytest.mark.parametrize(
    ("method", "body", "signature"),  # expected values produced by botocore's S3SigV4Auth
    [
        ("PUT", b"PDFDATA", "dcaa23a4a715b9f5e231409079fd033f0accb55b800e1fd67c45ca653958c979"),
        ("GET", b"", "6a9a0d04f05ecd055119a2a0ee145c8bb31e55695e5a66db5592c60a2d52dcfc"),
        ("DELETE", b"", "9efb404e18b023db7d04847d3b1dd26a82827f19a357d039ed22b9131a0aac14"),
    ],
)
def test_s3_signature_matches_botocore(s3_env, method, body, signature):
    s3 = storage.S3Storage.from_settings(FakeS3())
    url = f"{s3.bucket_url}/documents/{'ab' * 16}.bin"
    headers = s3._signed_headers(method, url, body, datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC))
    assert headers["Authorization"].endswith(f"Signature={signature}")


@pytest.mark.parametrize("name", S3_ENV)
def test_s3_names_the_missing_setting(s3_env, name):
    setattr(s3_env, name, "")
    with pytest.raises(ApiError) as exc:
        storage.get_storage("s3")
    assert exc.value.code == "DOCUMENT_STORAGE_NOT_CONFIGURED" and name in exc.value.detail


def test_s3_refuses_plain_http_and_maps_errors(s3_env):
    s3 = storage.S3Storage.from_settings(FakeS3(status=403))
    ref = f"documents/{'ab' * 16}.bin"
    for call in (lambda: s3.put("ab" * 16, b"x"), lambda: s3.get(ref), lambda: s3.delete(ref)):
        with pytest.raises(storage.StorageError, match="403"):
            call()
    s3_env.AWS_ENDPOINT_URL_S3 = "http://s3.example.com"
    assert storage.backend_configured("s3") is False
