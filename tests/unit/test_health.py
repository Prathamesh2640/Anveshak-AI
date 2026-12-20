"""The health check says which release is running; the deploy's smoke test and the image rely on it."""

from pathlib import Path

from anveshak.api.app import create_app
from tests.conftest import client_for

DOCKERFILE = (Path(__file__).parents[2] / "infra" / "docker" / "Dockerfile").read_text(encoding="utf-8")


async def test_healthz_names_the_running_release(settings):
    app = create_app(settings.model_copy(update={"app_tag": "sha-" + "a" * 40}))

    async with client_for(app) as client:
        response = await client.get("/healthz")

    assert response.json() == {"status": "ok", "release": "sha-" + "a" * 40}


def test_the_image_carries_its_release_and_checks_its_own_health():
    lines = DOCKERFILE.splitlines()

    assert "ARG APP_TAG=dev" in lines and "ENV APP_TAG=$APP_TAG" in lines
    [check] = [line for line in lines if line.lstrip().startswith("CMD") and "/healthz" in line]
    assert "urllib.request" in check and any(line.startswith("HEALTHCHECK") for line in lines)


def test_the_image_carries_its_licence_and_notice() -> None:
    root = Path(__file__).parents[2]
    allowed = (root / ".dockerignore").read_text(encoding="utf-8").splitlines()
    assert "COPY LICENSE NOTICE ./" in DOCKERFILE.splitlines()
    assert {"!LICENSE", "!NOTICE"} <= set(allowed)
