import hmac
import re
from pathlib import Path

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """What the application process may know. It never holds an owner or superuser database password."""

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

    public_base_url: str = "http://localhost:8000"  # the only origin a browser may change state from
    jwt_private_key_b64: SecretStr
    jwt_kid: str
    jwt_public_key_previous_b64: str = ""  # set both while rotating the signing key
    jwt_kid_previous: str = ""

    ip_hash_secret: SecretStr = Field(min_length=32)  # address hashes, and the keys of both result caches
    canary_token_seed: SecretStr = Field(min_length=32)  # the weekly marker no model reply may repeat
    turnstile_secret: SecretStr = SecretStr("")  # empty: no bot-check can be offered
    turnstile_hostname: str = ""  # empty: the host of public_base_url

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

    app_tag: str = "dev"  # the release, written into every answer's manifest
    scope_gate_enforce: bool = False  # a model's "no" only counts when true; rules always refuse
    live_web_daily_cap: int = 40  # live lookups a day, for everyone together
    model_dir: Path = Path("models")  # missing files: full-text search only
    max_inflight_searches: int = Field(20, gt=0)  # more at once in this process: busy, retry in 5 s
    worker_metrics_bind: str = "127.0.0.1"
    worker_metrics_port: int = Field(9101, gt=0, lt=65536)
    fetch_user_agent: str = "AnveshakBot/0.1"  # sent with every page we fetch; robots.txt rules match it

    @property
    def cache_secret(self) -> bytes:
        """What the model and semantic caches are keyed with: made from the server's secret, and not it."""
        return hmac.digest(self.ip_hash_secret.get_secret_value().encode(), b"anveshak:caches:v1", "sha256")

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
    def _drills_only_in_dev(self) -> "Settings":
        if self.fault_provider:
            if not re.fullmatch(r"[a-z_]+:(429|500|timeout)", self.fault_provider):
                raise ValueError("fault_provider is <provider>:<429|500|timeout>")
            if self.env != "dev":
                raise ValueError("fault_provider works only with env=dev")
        return self
