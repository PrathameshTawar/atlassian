from __future__ import annotations

import httpx
import jwt
import pytest

from app.config import Settings
from tests.conftest import sign_fit_token


async def test_health_endpoint_ok(client: httpx.AsyncClient) -> None:
    resp = await client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["provider_mode"] == "fixture"
    assert body["llm_mode"] == "mock"
    assert "gemini_api_key" not in body


async def test_unsigned_request_returns_401(client: httpx.AsyncClient) -> None:
    resp = await client.post("/api/v1/evaluate", json={"issue_key": "REL-102"})
    assert resp.status_code == 401


async def test_expired_fit_returns_401(client: httpx.AsyncClient, rsa_keypair) -> None:
    private_key, _ = rsa_keypair
    expired = sign_fit_token(private_key, exp_offset=-60)
    resp = await client.post(
        "/api/v1/evaluate",
        headers={"Authorization": f"Bearer {expired}"},
        json={"issue_key": "REL-102"},
    )
    assert resp.status_code == 401


async def test_clock_skew_within_leeway_succeeds(client: httpx.AsyncClient, rsa_keypair) -> None:
    private_key, _ = rsa_keypair
    skewed = sign_fit_token(private_key, nbf_offset=3)
    resp = await client.post(
        "/api/v1/evaluate",
        headers={"Authorization": f"Bearer {skewed}"},
        json={"issue_key": "REL-102"},
    )
    assert resp.status_code == 200
    assert resp.json()["verdict"] == "GO"


async def test_tampered_fit_payload_returns_403(client: httpx.AsyncClient, rsa_keypair) -> None:
    private_key, _ = rsa_keypair
    valid = sign_fit_token(private_key)
    header, payload, signature = valid.split(".")
    mid = len(payload) // 2
    flipped_char = "B" if payload[mid] != "B" else "C"
    tampered_payload = payload[:mid] + flipped_char + payload[mid + 1 :]
    tampered = f"{header}.{tampered_payload}.{signature}"
    resp = await client.post(
        "/api/v1/evaluate",
        headers={"Authorization": f"Bearer {tampered}"},
        json={"issue_key": "REL-102"},
    )
    assert resp.status_code == 403


async def test_wrong_audience_returns_403(client: httpx.AsyncClient, rsa_keypair) -> None:
    private_key, _ = rsa_keypair
    wrong_aud = sign_fit_token(private_key, app_ari="ari:cloud:ecosystem::app/other-app")
    resp = await client.post(
        "/api/v1/evaluate",
        headers={"Authorization": f"Bearer {wrong_aud}"},
        json={"issue_key": "REL-102"},
    )
    assert resp.status_code == 403


async def test_wrong_issuer_returns_403(client: httpx.AsyncClient, rsa_keypair) -> None:
    private_key, _ = rsa_keypair
    wrong_iss = sign_fit_token(private_key, issuer="https://evil.example")
    resp = await client.post(
        "/api/v1/evaluate",
        headers={"Authorization": f"Bearer {wrong_iss}"},
        json={"issue_key": "REL-102"},
    )
    assert resp.status_code == 403


async def test_disallowed_hs256_algorithm_returns_403(client: httpx.AsyncClient) -> None:
    forged = jwt.encode(
        {"iss": "forge/invocation-token", "aud": "ari:cloud:ecosystem::app/test-app-id", "exp": 9999999999},
        "secret",
        algorithm="HS256",
        headers={"kid": "test-forge-key-1"},
    )
    resp = await client.post(
        "/api/v1/evaluate",
        headers={"Authorization": f"Bearer {forged}"},
        json={"issue_key": "REL-102"},
    )
    assert resp.status_code == 403


def test_production_startup_validates_required_env() -> None:
    bad_settings = Settings(app_env="production", forge_app_id="00000000-0000-0000-0000-000000000000")
    with pytest.raises(ValueError, match="FORGE_APP_ID"):
        bad_settings.validate_startup()

    bad_gemini = Settings(
        app_env="production",
        forge_app_id="11111111-2222-3333-4444-555555555555",
        llm_mode="gemini",
        gemini_api_key="",
    )
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        bad_gemini.validate_startup()
