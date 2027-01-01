import hmac
import re
from pathlib import Path

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Cloudflare's published test secret: it calls every token solved
_ALWAYS_PASSES = "1x0000000000000000000000000000000AA"


class CoreSettings(BaseSettings):
    """What every process that does the work may know: the worker, seed and status load exactly this. No
    session key, no address-hash secret, no bot-check or origin secret, no owner or superuser password."""

    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
        hide_input_in_errors=True,  # a missing setting must not print the secrets beside it
    )

    env: str = "prod"  # `dev` on a developer's machine; anything else is held to production's rules
    log_level: str = "INFO"

    db_host: str = "127.0.0.1"
    db_port: int = 5432
    db_name: str = "anveshak"
    anv_app_password: SecretStr

    redis_state_host: str = "127.0.0.1"
    redis_state_port: int = 6379
    redis_cache_host: str = "127.0.0.1"
    redis_cache_port: int = 6380
    redis_password: SecretStr = SecretStr("")

    canary_token_seed: SecretStr = Field(min_length=32)  # the weekly marker no model reply may repeat

    # provider keys: empty until the owner creates them; sent in headers only
    groq_api_key: SecretStr = SecretStr("")
    gemini_api_key: SecretStr = SecretStr("")
    tavily_api_key: SecretStr = SecretStr("")
    exa_api_key: SecretStr = SecretStr("")
    openrouter_api_key: SecretStr = SecretStr("")  # an account with no credit: only :free models can answer
    cf_account_id: str = ""  # Workers AI: goes into the URL, so plain characters only
    cf_ai_token: SecretStr = SecretStr("")
    llama_url: str = ""  # a local llama.cpp server, http or https; empty: no local model
    fault_provider: str = ""  # `groq:500`: that provider's calls fail, to rehearse a fall back; dev only

    model_dir: Path = Path("models")  # missing files: full-text search only
    worker_metrics_bind: str = "127.0.0.1"
    worker_metrics_port: int = Field(9101, gt=0, lt=65536)
    fetch_user_agent: str = "AnveshakBot/0.1"  # sent with every page we fetch; robots.txt rules match it

    @field_validator("cf_account_id")
    @classmethod
    def _plain_account(cls, value: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9_-]*", value):
            raise ValueError("cf_account_id holds letters, digits, - and _ only")
        return value

    @field_validator("llama_url")
    @classmethod
    def _http_only(cls, value: str) -> str:
        if value and not re.match(r"https?://[^/\s]", value):
            raise ValueError("llama_url must start with http:// or https://")
        return value

    @model_validator(mode="after")
    def _drills_only_in_dev(self) -> "CoreSettings":
        if self.fault_provider:
            if not re.fullmatch(r"[a-z_]+:(429|500|timeout)", self.fault_provider):
                raise ValueError("fault_provider is <provider>:<429|500|timeout>")
            if self.env != "dev":
                raise ValueError("fault_provider works only with env=dev")
        return self


class Settings(CoreSettings):
    """The api's: the above, and what only the process that answers the public may hold."""

    public_base_url: str = "http://localhost:8000"  # the only origin a browser may change state from
    jwt_private_key_b64: SecretStr
    jwt_kid: str
    jwt_public_key_previous_b64: str = ""  # set both while rotating the signing key
    jwt_kid_previous: str = ""

    ip_hash_secret: SecretStr = Field(min_length=32)  # address hashes, and the keys of both result caches
    turnstile_secret: SecretStr = SecretStr("")  # empty: no bot-check can be offered
    turnstile_hostname: str = ""  # empty: the host of public_base_url
    origin_auth_secret: SecretStr = SecretStr("")  # what the proxy in front of us sends with every request
    enforce_origin_auth: bool = False  # off only in development, where nothing is in front

    app_tag: str = "dev"  # the release, written into every answer's manifest
    scope_gate_enforce: bool = False  # true: a model is asked too, and its "no" counts; rules always refuse
    live_web_daily_cap: int = 40  # live lookups a day, for everyone together
    max_inflight_searches: int = Field(20, gt=0)  # more at once in this process: busy, retry in 5 s

    @property
    def cache_secret(self) -> bytes:
        """What the model and semantic caches are keyed with: made from the server's secret, and not it."""
        return hmac.digest(self.ip_hash_secret.get_secret_value().encode(), b"anveshak:caches:v1", "sha256")

    @model_validator(mode="after")
    def _safe_to_serve(self) -> "Settings":
        """A message names the setting and never its value."""
        if self.enforce_origin_auth and len(self.origin_auth_secret.get_secret_value().encode()) < 32:
            raise ValueError("ORIGIN_AUTH_SECRET must be at least 32 bytes")
        if self.env == "dev":
            return self
        if not self.enforce_origin_auth:
            raise ValueError("ENFORCE_ORIGIN_AUTH must be true unless ENV=dev")
        if not self.public_base_url.startswith("https://"):
            raise ValueError("PUBLIC_BASE_URL must start with https:// unless ENV=dev")
        if self.turnstile_secret.get_secret_value() == _ALWAYS_PASSES:
            raise ValueError("TURNSTILE_SECRET is Cloudflare's test secret, which lets every bot through")
        return self
