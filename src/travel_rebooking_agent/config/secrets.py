"""Secure secret injection backed by Google Cloud Secret Manager with local env fallback."""

from __future__ import annotations

import os
from typing import Protocol

from travel_rebooking_agent.config.settings import Settings

# Substrings used to detect template values copied verbatim from `.env.example`
# so the app never sends dummy credentials to Gemini or Google Cloud APIs.
_PLACEHOLDER_MARKERS = (
    "placeholder",
    "your-",
    "changeme",
    "replace-me",
    "example",
    "dummy",
)


class SecretClientProtocol(Protocol):
    """Protocol matching Google Cloud Secret Manager's access_secret_version API."""

    def access_secret_version(self, request: dict[str, str]) -> object: ...


def is_placeholder_secret(value: str | None) -> bool:
    """Return True if a secret value is empty or looks like an unfilled template placeholder."""
    if not value or not value.strip():
        return True
    normalized = value.strip().lower()
    return any(marker in normalized for marker in _PLACEHOLDER_MARKERS)


class SecretProvider:
    """Loads credentials securely without hardcoding keys in code or config files.

    In cloud deployments (`USE_SECRET_MANAGER=true`), fetches secrets from Google Cloud
    Secret Manager using Workload Identity / ADC. For local development, falls back to
    environment variables populated from a gitignored `.env` file.
    """

    def __init__(
        self,
        settings: Settings,
        secret_manager_client: SecretClientProtocol | None = None,
    ) -> None:
        self._settings = settings
        self._client = secret_manager_client

    def _get_gcp_client(self) -> SecretClientProtocol:
        if self._client is not None:
            return self._client
        from google.cloud import secretmanager  # type: ignore[import-untyped]

        self._client = secretmanager.SecretManagerServiceClient()
        return self._client

    def fetch_secret(
        self,
        *,
        secret_name: str,
        env_var_fallback: str,
        version: str = "latest",
        allow_placeholder: bool = False,
    ) -> str | None:
        """Retrieve a secret from Secret Manager or local environment fallback.

        Args:
            secret_name: Secret ID registered in Google Cloud Secret Manager.
            env_var_fallback: Local environment variable name used when Secret Manager is disabled.
            version: Secret version identifier (default: ``"latest"``).
            allow_placeholder: If False, returns None when only a template placeholder is present.

        Returns:
            The resolved secret string, or None if unavailable or still a placeholder.
        """
        secret_value: str | None = None

        if self._settings.use_secret_manager:
            if not self._settings.gcp_project_id or is_placeholder_secret(self._settings.gcp_project_id):
                raise ValueError("USE_SECRET_MANAGER=true requires a valid non-placeholder GCP_PROJECT_ID.")
            resource_name = (
                f"projects/{self._settings.gcp_project_id}/secrets/{secret_name}/versions/{version}"
            )
            client = self._get_gcp_client()
            response = client.access_secret_version(request={"name": resource_name})
            payload_data = getattr(getattr(response, "payload", None), "data", b"")
            secret_value = (
                payload_data.decode("utf-8").strip()
                if isinstance(payload_data, (bytes, bytearray))
                else str(payload_data).strip()
            )
        else:
            raw_env = os.getenv(env_var_fallback)
            secret_value = raw_env.strip() if raw_env else None

        if not allow_placeholder and is_placeholder_secret(secret_value):
            return None
        return secret_value

    def get_gemini_api_key(self, *, require_valid: bool = False) -> str | None:
        """Resolve the Gemini API key safely via Secret Manager or `GOOGLE_API_KEY`."""
        key = self.fetch_secret(
            secret_name=self._settings.gemini_api_key_secret_name,
            env_var_fallback="GOOGLE_API_KEY",
            allow_placeholder=False,
        )
        if require_valid and key is None and not self._settings.use_vertexai:
            raise RuntimeError(
                "No valid GOOGLE_API_KEY configured. Copy `.env.example` to `.env` and supply a "
                "real key, or enable Secret Manager / Vertex AI ADC."
            )
        return key

    def configure_genai_environment(self) -> bool:
        """Populate `GOOGLE_API_KEY` in-process from Secret Manager if enabled.

        Returns:
            True if a real API key or Vertex AI mode is active; False if running offline/placeholder.
        """
        if self._settings.use_vertexai:
            os.environ["GOOGLE_GENAI_USE_VERTEXAI"] = "true"
            return not is_placeholder_secret(self._settings.gcp_project_id)

        api_key = self.get_gemini_api_key(require_valid=False)
        if api_key:
            os.environ["GOOGLE_API_KEY"] = api_key
            return True
        return False
