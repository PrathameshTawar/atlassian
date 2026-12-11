from __future__ import annotations

import json

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from app.config import Settings
from tests.conftest import make_async_client, sign_fit_token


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


async def test_jwks_key_rotation_and_jwks_upstream_outage(app_factory, rsa_keypair) -> None:
    _, initial_jwks = rsa_keypair
    rotated_priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    rotated_jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(rotated_priv.public_key()))
    rotated_jwk["kid"] = "rotated-key-2"
    rotated_jwk["use"] = "sig"
    rotated_jwk["alg"] = "RS256"

    state = {"jwks": initial_jwks, "fail": False}

    async def _dynamic_jwks() -> dict:
        if state["fail"]:
            raise RuntimeError("JWKS CDN unreachable")
        return state["jwks"]

    app = app_factory()
    app.state.verifier._jwks_fetcher = _dynamic_jwks

    rotated_token = sign_fit_token(rotated_priv, kid="rotated-key-2")

    # Warm initial JWKS, then publish rotated key -> unknown kid triggers force_refresh=True and succeeds
    async with make_async_client(app) as c:
        await app.state.verifier._get_jwks(force_refresh=True)
        state["jwks"] = {"keys": [initial_jwks["keys"][0], rotated_jwk]}

        ok_resp = await c.post(
            "/api/v1/evaluate",
            headers={"Authorization": f"Bearer {rotated_token}"},
            json={"issue_key": "REL-102"},
        )
        assert ok_resp.status_code == 200
        assert ok_resp.json()["verdict"] == "GO"

        # Simulated JWKS outage on next key lookup fails cleanly with 503
        state["fail"] = True
        missing_kid_token = sign_fit_token(rotated_priv, kid="unseen-kid-3")
        down_resp = await c.post(
            "/api/v1/evaluate",
            headers={"Authorization": f"Bearer {missing_kid_token}"},
            json={"issue_key": "REL-102"},
        )
        assert down_resp.status_code == 503
