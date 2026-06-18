from unittest.mock import patch

import pytest
from pydantic import ValidationError

BASE_ENV = {"S3_ACCESS_KEY": "testkey", "S3_SECRET_KEY": "testsecret"}


def load(**overrides):
    from s3_storage_client import S3Config

    env = {**BASE_ENV, **overrides}
    with patch.dict("os.environ", env, clear=True):
        return S3Config()


# --- happy paths ---


def test_required_fields_parse():
    cfg = load()
    assert cfg.access_key == "testkey"
    assert cfg.secret_key == "testsecret"


def test_defaults():
    cfg = load()
    assert cfg.endpoint == "http://localhost:9000"
    assert cfg.bucket_name == "cloud-syncer"
    assert cfg.verify_tls is True
    assert cfg.ca_bundle is None
    assert cfg.retries == 3


def test_endpoint_bare_host_gets_http_prepended():
    cfg = load(S3_ENDPOINT="localhost:9000")
    assert cfg.endpoint == "http://localhost:9000"


def test_endpoint_with_http_scheme_unchanged():
    cfg = load(S3_ENDPOINT="http://minio.internal:9000")
    assert cfg.endpoint == "http://minio.internal:9000"


def test_endpoint_with_https_scheme_unchanged():
    cfg = load(S3_ENDPOINT="https://s3.amazonaws.com")
    assert cfg.endpoint == "https://s3.amazonaws.com"


def test_verify_tls_false():
    cfg = load(S3_VERIFY_TLS="false")
    assert cfg.verify_tls is False


def test_ca_bundle_set():
    cfg = load(S3_CA_BUNDLE="/etc/ssl/ca.pem")
    assert cfg.ca_bundle == "/etc/ssl/ca.pem"


def test_resolved_verify_defaults_to_true():
    cfg = load()
    assert cfg.resolved_verify is True


def test_resolved_verify_false_when_verify_tls_false():
    cfg = load(S3_VERIFY_TLS="false")
    assert cfg.resolved_verify is False


def test_resolved_verify_returns_ca_bundle_path():
    cfg = load(S3_CA_BUNDLE="/etc/ssl/ca.pem")
    assert cfg.resolved_verify == "/etc/ssl/ca.pem"


def test_ca_bundle_takes_priority_over_verify_tls_false():
    cfg = load(S3_CA_BUNDLE="/etc/ssl/ca.pem", S3_VERIFY_TLS="false")
    assert cfg.resolved_verify == "/etc/ssl/ca.pem"


def test_custom_retries():
    cfg = load(S3_RETRIES="5")
    assert cfg.retries == 5


def test_custom_bucket_name():
    cfg = load(S3_BUCKET_NAME="my-bucket")
    assert cfg.bucket_name == "my-bucket"


# --- unhappy paths ---


def test_missing_access_key_raises():
    from s3_storage_client import S3Config

    with patch.dict("os.environ", {"S3_SECRET_KEY": "secret"}, clear=True):
        with pytest.raises(ValidationError):
            S3Config()


def test_missing_secret_key_raises():
    from s3_storage_client import S3Config

    with patch.dict("os.environ", {"S3_ACCESS_KEY": "key"}, clear=True):
        with pytest.raises(ValidationError):
            S3Config()


def test_missing_both_required_raises():
    from s3_storage_client import S3Config

    with patch.dict("os.environ", {}, clear=True):
        with pytest.raises(ValidationError):
            S3Config()
