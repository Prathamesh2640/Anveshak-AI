from pydantic import SecretStr
from redis.asyncio import Redis


def connect(host: str, port: int, password: SecretStr) -> Redis:
    return Redis(
        host=host,
        port=port,
        password=password.get_secret_value() or None,
        decode_responses=True,
        socket_timeout=2,
        socket_connect_timeout=2,
    )
