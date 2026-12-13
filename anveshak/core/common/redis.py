from pydantic import SecretStr
from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import ConstantBackoff
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError


def connect(host: str, port: int, password: SecretStr) -> Redis:
    return Redis(
        host=host,
        port=port,
        password=password.get_secret_value() or None,
        decode_responses=True,
        socket_timeout=2,
        socket_connect_timeout=2,
        # the library default retries for many seconds: one retry covers a dropped connection
        retry=Retry(ConstantBackoff(0.05), 1),
        # the client arq allows retries only what is named here; OSError is what a refused connection raises
        retry_on_error=[RedisConnectionError, RedisTimeoutError, OSError],
    )
