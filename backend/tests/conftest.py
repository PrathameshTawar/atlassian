from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from app.config import Settings
from app.main import create_app


@pytest.fixture(scope="session")
def rsa_keypair() -> tuple[Any, dict[str, Any]]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private_key.public_key()))
    public_jwk["kid"] = "test-forge-key-1"
    public_jwk["use"] = "sig"
    public_jwk["alg"] = "RS256"
    jwks = {"keys": [public_jwk]}
    return private_key, jwks


def sign_fit_token(
    private_key: Any,
    *,
    app_ari: str = "ari:cloud:ecosystem::app/test-app-id",
    issuer: str = "forge/invocation-token",
    principal: str = "regular-user",
    exp_offset: int = 300,
    nbf_offset: int = 0,
    kid: str = "test-forge-key-1",
    algorithm: str = "RS256",
) -> str:
    now = int(time.time())
    payload = {
        "iss": issuer,
        "aud": app_ari,
        "sub": principal,
        "principal": principal,
        "iat": now,
        "nbf": now + nbf_offset,
        "exp": now + exp_offset,
        "app": {
            "id": app_ari,
            "apiBaseUrl": "https://api.atlassian.com",
            "installationId": "test-cloud-id",
            "environmentId": "dev",
        },
        "context": {
            "cloudId": "test-cloud-id",
            "accountId": principal,
        },
    }
    return jwt.encode(payload, private_key, algorithm=algorithm, headers={"kid": kid})


@pytest.fixture()
def app_factory(tmp_path: Path, rsa_keypair: tuple[Any, dict[str, Any]]):
    _, jwks = rsa_keypair
    created_apps: list[Any] = []

    async def _jwks_fetcher() -> dict[str, Any]:
        return jwks

    def _factory(**overrides: Any):
        db_file = overrides.pop("sqlite_db_path", str(tmp_path / "test_release_gate.db"))
        gemini_client = overrides.pop("gemini_client", None)
        provider = overrides.pop("provider", None)
        settings = Settings(
            app_env=overrides.pop("app_env", "local"),
            provider_mode=overrides.pop("provider_mode", "fixture"),
            llm_mode=overrides.pop("llm_mode", "mock"),
            forge_app_id=overrides.pop("forge_app_id", "test-app-id"),
            sqlite_db_path=db_file,
            fixtures_path=str(Path(__file__).resolve().parents[1] / "fixtures" / "demo_scenarios.json"),
            **overrides,
        )
        app = create_app(
            settings=settings,
            jwks_fetcher=_jwks_fetcher,
            provider=provider,
            gemini_client=gemini_client,
        )
        created_apps.append(app)
        return app

    yield _factory

    for app in created_apps:
        app.state.store.close()


def make_async_client(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    )


@pytest.fixture()
async def client(app_factory) -> AsyncIterator[httpx.AsyncClient]:
    app = app_factory()
    async with make_async_client(app) as ac:
        yield ac
