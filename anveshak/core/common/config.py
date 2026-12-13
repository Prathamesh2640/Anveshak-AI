from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """What the application process may know. It never holds an owner or superuser database password."""

    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
        hide_input_in_errors=True,  # a missing setting must not print the secrets beside it
    )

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

    # provider keys: empty until the owner creates them; sent in headers only
    groq_api_key: SecretStr = SecretStr("")
    gemini_api_key: SecretStr = SecretStr("")
    tavily_api_key: SecretStr = SecretStr("")
    exa_api_key: SecretStr = SecretStr("")

    app_tag: str = "dev"  # the release, written into every answer's manifest
    scope_gate_enforce: bool = False  # a model's "no" only counts when true; rules always refuse
    live_web_daily_cap: int = 40  # live lookups a day, for everyone together
    model_dir: Path = Path("models")  # missing files: full-text search only
    fetch_user_agent: str = "AnveshakBot/0.1"  # sent with every page we fetch; robots.txt rules match it
