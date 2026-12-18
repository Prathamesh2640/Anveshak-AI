"""Needs the development services: .\\scripts\\dev.ps1 up"""

from anveshak.api.app import create_app
from anveshak.core.common.config import Settings

from ..conftest import client_for


async def test_alive_and_ready_with_all_services():
    async with client_for(create_app(Settings())) as client:
        health = (await client.get("/healthz")).json()
        assert health == {"status": "ok", "release": Settings().app_tag}

        ready = await client.get("/readyz")

    assert ready.status_code == 200
    assert ready.json() == {"status": "ready"}


async def test_not_ready_names_the_failed_service(dead_port):
    async with client_for(create_app(Settings(redis_cache_port=dead_port))) as client:
        response = await client.get("/readyz")

    assert response.status_code == 503
    error = response.json()["error"]
    assert error["code"] == "upstream_unavailable"
    assert error["details"] == {"failed": ["redis-cache"]}


async def test_metrics_record_request_durations_and_stay_out_of_the_schema():
    async with client_for(create_app(Settings())) as client:
        await client.get("/healthz")
        metrics = (await client.get("/metrics")).text
        schema = (await client.get("/openapi.json")).json()

    assert 'anv_request_duration_seconds_count{route="/healthz",status="200"}' in metrics
    assert "/metrics" not in schema["paths"]


async def test_the_tests_have_their_own_database(maint):
    assert Settings().db_name.endswith("_test")
    assert await maint.fetchval("SELECT current_database()") == Settings().db_name
