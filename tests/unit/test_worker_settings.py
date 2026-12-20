"""The queue holds JSON, never pickle, and what arq logs goes through our redaction."""

import ast
import io
import json
import logging
import logging.config
from pathlib import Path

import pytest
from arq.jobs import deserialize_job, deserialize_result, serialize_job, serialize_result
from arq.logs import default_log_config
from arq.worker import get_kwargs

from anveshak.core.common.logging import setup_logging

PACKAGE = Path(__file__).parents[2] / "anveshak"
PICKLE = b"\x80"  # the opcode every pickle of protocol 2 and later starts with
MAIL = "someone.else+news@mail.example.co.in"


@pytest.fixture
def worker(monkeypatch):
    """The module reads the worker's settings as it is imported: these stand in where there is no .env."""
    monkeypatch.setenv("ANV_APP_PASSWORD", "unit-test-only")
    monkeypatch.setenv("CANARY_TOKEN_SEED", "unit-test-only-canary-token-seed!")
    from anveshak.workers import main

    return main


def test_a_job_is_stored_as_json_and_read_back(worker):
    configured = get_kwargs(worker.WorkerSettings)  # what arq itself is given
    args = ("https://one.example/feed", "blog")

    stored = serialize_job("ingest_feed", args, {}, None, 1000, serializer=configured["job_serializer"])
    job = deserialize_job(stored, deserializer=configured["job_deserializer"])

    assert not stored.startswith(PICKLE) and json.loads(stored)["f"] == "ingest_feed"
    assert (job.function, tuple(job.args), job.kwargs) == ("ingest_feed", args, {})


def test_a_failed_job_keeps_what_went_wrong(worker, caplog):
    """arq stores the exception itself as the result, which JSON cannot hold as it is."""
    stored = serialize_result(
        "ingest_feed", ("u", "blog"), {}, 3, 1000, False, TimeoutError("too slow"), 1001, 1002, "job:x",
        "arq:queue", "job", serializer=worker.WorkerSettings.job_serializer,
    )  # fmt: skip

    result = deserialize_result(stored, deserializer=worker.WorkerSettings.job_deserializer)

    assert result.success is False and result.result == "TimeoutError('too slow')"
    assert not caplog.records  # arq warns, and drops the result, when it cannot serialize one


def test_every_pool_on_the_queue_reads_and_writes_the_same_json():
    pair = {"job_serializer": "to_json", "job_deserializer": "json.loads"}
    calls = []
    for path in PACKAGE.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and ast.unparse(node.func).endswith("create_pool"):
                given = {word.arg: ast.unparse(word.value) for word in node.keywords}
                calls.append((path.name, {name: given.get(name) for name in pair}))

    assert calls and all(given == pair for _, given in calls), calls


@pytest.fixture
def arq_logging():
    """The `arq` logger as the worker's command line leaves it, and as it was once the test is over."""
    logger = logging.getLogger("arq")
    before = logger.handlers, logger.level, logger.propagate
    yield lambda: logging.config.dictConfig(default_log_config(verbose=False))
    logger.handlers, logger.level, logger.propagate = before


@pytest.mark.parametrize("address", [MAIL, MAIL.replace("@", "%40")])
def test_an_arq_record_reaches_only_our_handler_and_comes_out_redacted(arq_logging, capsys, address):
    arq_logging()  # arq's command line does this first; the worker's startup then sets ours up
    ours = io.StringIO()
    setup_logging("INFO", ours)

    logging.getLogger("arq.worker").info(
        "%6.2fs → %s(%s)%s", 0.1, "job:ingest_feed", f"'https://x.example/?u={address}', 'blog'", ""
    )

    said = json.loads(ours.getvalue())["event"]
    assert address not in said and "[redacted]" in said and "ingest_feed" in said
    assert capsys.readouterr().err == "" and not logging.getLogger("arq").handlers


@pytest.mark.parametrize(
    "text", ["https://medium.example/@someone/post", "https://unpkg.example/pkg@1.2.3/x.js", "a @ b"]
)
def test_what_only_looks_like_an_address_is_left_alone(text):
    ours = io.StringIO()
    setup_logging("INFO", ours)

    logging.getLogger("anveshak").warning("%s", text)

    assert json.loads(ours.getvalue())["event"] == text


def test_the_worker_writes_its_health_key_often_enough_for_the_healthcheck(worker):
    # arq's default is once an hour: a worker dead for that long would still look alive
    assert worker.WorkerSettings.health_check_interval <= 60
