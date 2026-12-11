from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import httpx
import jwt
from fastapi import HTTPException, Request, status
from jwt import PyJWKSet

from app.config import Settings

ALLOWED_FIT_ALGORITHMS = ["RS256", "RS384", "RS512", "ES256"]
FIT_ISSUER = "forge/invocation-token"

JWKSFetcher = Callable[[], Awaitable[dict[str, Any]]]


@dataclass(frozen=True)
class FITContext:
    """Verified Forge Invocation Token context extracted from request headers."""

    subject: str | None
    principal_account_id: str | None
    cloud_id: str | None
    api_base_url: str
    environment_id: str | None
    user_oauth_token: str | None
    claims: dict[str, Any]


class FITVerifier:
    """Cryptographically verifies Atlassian Forge Invocation Tokens (FIT) via JWKS."""

    def __init__(
        self,
        settings: Settings,
        jwks_fetcher: JWKSFetcher | None = None,
    ) -> None:
        self._settings = settings
        self._jwks_fetcher = jwks_fetcher
        self._cached_jwks: PyJWKSet | None = None
        self._cached_at: float = 0.0

    async def _get_jwks(self, force_refresh: bool = False) -> PyJWKSet:
        now = time.monotonic()
        if (
            not force_refresh
            and self._cached_jwks is not None
            and (now - self._cached_at) < self._settings.jwks_cache_ttl_seconds
        ):
            return self._cached_jwks

        if self._jwks_fetcher is not None:
            try:
                jwks_data = await self._jwks_fetcher()
            except Exception as exc:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Unable to fetch Forge JWKS signing keys.",
                ) from exc
        else:
            try:
                async with httpx.AsyncClient(timeout=self._settings.atlassian_timeout_seconds) as client:
                    resp = await client.get(self._settings.forge_jwks_url)
                    resp.raise_for_status()
                    jwks_data = resp.json()
            except (httpx.HTTPError, ValueError) as exc:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Unable to reach Forge JWKS signing key endpoint.",
                ) from exc

        self._cached_jwks = PyJWKSet.from_dict(jwks_data)
        self._cached_at = now
        return self._cached_jwks

    async def verify_token(self, authorization_header: str | None) -> dict[str, Any]:
        """Verify FIT Bearer JWT and return validated claims."""
        if not authorization_header or not authorization_header.startswith("Bearer "):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing or invalid Bearer Forge Invocation Token.",
            )

        token = authorization_header[len("Bearer ") :].strip()
        if not token:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Empty Forge Invocation Token.",
            )

        try:
            unverified_header = jwt.get_unverified_header(token)
        except jwt.DecodeError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Malformed Forge Invocation Token header.",
            ) from exc

        alg = unverified_header.get("alg")
        if alg not in ALLOWED_FIT_ALGORITHMS:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Disallowed Forge Invocation Token signing algorithm.",
            )

        kid = unverified_header.get("kid")
        if not kid:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Forge Invocation Token missing key identifier (kid).",
            )

        jwks = await self._get_jwks()
        signing_key = next((k for k in jwks.keys if k.key_id == kid), None)
        if signing_key is None:
            # Key rotation fallback: refresh JWKS once
            jwks = await self._get_jwks(force_refresh=True)
            signing_key = next((k for k in jwks.keys if k.key_id == kid), None)

        if signing_key is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Unknown Forge Invocation Token signing key.",
            )

        try:
            claims = jwt.decode(
                token,
                key=signing_key.key,
                algorithms=ALLOWED_FIT_ALGORITHMS,
                audience=self._settings.forge_app_ari,
                issuer=FIT_ISSUER,
                leeway=self._settings.fit_clock_skew_seconds,
                options={
                    "require": ["exp", "iss", "aud"],
                    "verify_exp": True,
                    "verify_nbf": True,
                    "verify_iat": True,
                },
            )
        except (jwt.ExpiredSignatureError, jwt.ImmatureSignatureError) as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Forge Invocation Token expired or not yet valid.",
            ) from exc
        except (
            jwt.InvalidSignatureError,
            jwt.InvalidAudienceError,
            jwt.InvalidIssuerError,
            jwt.InvalidAlgorithmError,
            jwt.InvalidKeyError,
        ) as exc:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Forge Invocation Token verification failed.",
            ) from exc
        except jwt.InvalidTokenError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid Forge Invocation Token.",
            ) from exc

        return claims

    async def verify_request(self, request: Request) -> FITContext:
        """Verify request FIT header and extract user-scoped Forge Remote context."""
        claims = await self.verify_token(request.headers.get("authorization"))
        app_claim = claims.get("app") if isinstance(claims.get("app"), dict) else {}
        context_claim = claims.get("context") if isinstance(claims.get("context"), dict) else {}

        api_base_url = str(
            app_claim.get("apiBaseUrl")
            or app_claim.get("apiBaseURL")
            or "https://api.atlassian.com"
        ).rstrip("/")
        cloud_id = (
            context_claim.get("cloudId")
            or app_claim.get("installationId")
            or app_claim.get("cloudId")
        )
        environment_id = app_claim.get("environmentId")
        principal_account_id = claims.get("principal") or context_claim.get("accountId")

        # User-scoped OAuth token forwarded by Forge Remote when appUserToken is enabled.
        # Never fall back to x-forge-oauth-system for reading user-restricted data.
        user_oauth_token = request.headers.get("x-forge-oauth-user")

        return FITContext(
            subject=claims.get("sub"),
            principal_account_id=str(principal_account_id) if principal_account_id else None,
            cloud_id=str(cloud_id) if cloud_id else None,
            api_base_url=api_base_url,
            environment_id=str(environment_id) if environment_id else None,
            user_oauth_token=user_oauth_token,
            claims=claims,
        )
