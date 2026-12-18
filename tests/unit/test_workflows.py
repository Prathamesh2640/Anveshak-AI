"""Nothing is published before the owner says go live, and what publishes holds no more than it needs."""

import re
from pathlib import Path
from typing import Any

import yaml

from infra.host import deploy

WORKFLOWS = Path(__file__).parents[2] / ".github" / "workflows"
FILES = {path.name: yaml.safe_load(path.read_text(encoding="utf-8")) for path in WORKFLOWS.glob("*.yml")}
JOBS = {(file, name): job for file, flow in FILES.items() for name, job in flow["jobs"].items()}
# a job that does any of these makes something public
PUBLISHES = ("docker push", "imagetools create", "wrangler pages")


def script(job: dict[str, Any]) -> str:
    return "\n".join(step.get("run", "") for step in job["steps"])


def makes_something_public(job: dict[str, Any]) -> bool:
    return (
        any(command in script(job).replace("wrangler() ", "") for command in PUBLISHES)
        or "write" in (job.get("permissions") or {}).values()
        or "secrets." in yaml.safe_dump(job)
    )


def waits_for_go_live(job: dict[str, Any]) -> bool:
    condition = job.get("if", "")
    return "||" not in condition and "vars.GO_LIVE == 'true'" in (
        part.strip() for part in condition.split("&&")
    )


def test_everything_that_publishes_waits_for_the_owner_to_say_go_live() -> None:
    gated = {key for key, job in JOBS.items() if makes_something_public(job)}
    assert gated == {("ci.yml", "publish"), ("ci.yml", "pages"), ("release.yml", "promote")}
    for key in gated | {key for key in JOBS if key[0] == "release.yml"}:
        assert waits_for_go_live(JOBS[key]), key
    assert waits_for_go_live(JOBS["ci.yml", "public-smoke"])


def test_only_a_push_to_main_publishes_and_only_after_every_check() -> None:
    publish, pages = JOBS["ci.yml", "publish"], JOBS["ci.yml", "pages"]
    for job in (publish, pages):
        assert "github.event_name == 'push'" in job["if"]
    assert FILES["ci.yml"][True]["push"] == {"branches": ["main"]}  # yaml reads the key `on` as true
    checks = {name for (file, name), job in JOBS.items() if file == "ci.yml" and "if" not in job}
    assert {"web", "check", "prod-stack"} <= checks == set(publish["needs"])
    assert set(pages["needs"]) == {"web", "check"}


def test_only_the_two_jobs_that_move_images_may_write_packages() -> None:
    assert all(flow["permissions"] == {"contents": "read"} for flow in FILES.values())
    writers = {key for key, job in JOBS.items() if "write" in (job.get("permissions") or {}).values()}
    assert writers == {("ci.yml", "publish"), ("release.yml", "promote")}
    for key in writers:
        assert JOBS[key]["permissions"] == {"contents": "read", "packages": "write"}, key
        assert JOBS[key]["concurrency"] == {"group": "prod", "cancel-in-progress": False}, key
        assert JOBS[key]["env"]["IMAGE"] == deploy.IMAGE, key  # what the host pulls


def test_no_expression_is_pasted_into_a_script() -> None:
    # a value put there by ${{ }} becomes part of the program; through env: it stays a value
    for key, job in JOBS.items():
        assert "${{" not in script(job), key


def test_every_action_and_tool_image_is_pinned() -> None:
    for key, job in JOBS.items():
        for step in job["steps"]:
            if "uses" in step:
                assert re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", step["uses"]), key
    everything = "".join(path.read_text(encoding="utf-8") for path in WORKFLOWS.glob("*.yml"))
    images = re.findall(r"(?:aquasec/trivy|rhysd/actionlint)\S*", everything)
    assert len(images) == 2 and all(re.search(r"@sha256:[0-9a-f]{64}$", image) for image in images)


def test_the_image_says_which_commit_it_is_and_is_scanned_before_it_is_pushed() -> None:
    run = script(JOBS["ci.yml", "publish"])
    assert '--build-arg APP_TAG="sha-$GITHUB_SHA"' in run  # deploy.py refuses an image without it
    assert run.index('"$TRIVY"') < run.index("docker login") < run.index("docker push")
    assert "--exit-code 1" in run and "--severity HIGH,CRITICAL" in run


def test_a_release_takes_only_a_full_commit_sha() -> None:
    steps = JOBS["release.yml", "promote"]["steps"]
    assert "^[0-9a-f]{40}$" in steps[0]["run"]
    assert JOBS["release.yml", "promote"]["env"]["SHA"] == "${{ inputs.sha }}"
    assert set(FILES["release.yml"][True]) == {"workflow_dispatch"}


def test_a_release_and_a_merge_end_with_the_same_public_check() -> None:
    assert script(JOBS["ci.yml", "public-smoke"]) == script(JOBS["release.yml", "public-smoke"])
    assert "$PUBLIC_URL/healthz" in script(JOBS["release.yml", "public-smoke"])


def test_a_job_that_cannot_read_main_fails_instead_of_passing_for_an_older_run() -> None:
    # the checkout keeps no credentials and the repository may be private; a failure inside `[ $(...) ]` is ignored
    for key in (("ci.yml", "publish"), ("ci.yml", "pages")):
        text = script(JOBS[key])
        assert "ls-remote" not in text, key
        assert re.search(r"^\s*head=\$\(gh api [^|\n]*git/ref/heads/main[^|\n]*\)$", text, re.MULTILINE), key
        assert any(
            "GH_TOKEN" in step.get("env", {}) for step in JOBS[key]["steps"] if "head=" in step.get("run", "")
        ), key


def test_a_new_push_to_a_pull_request_cancels_the_older_run_and_main_is_left_to_finish() -> None:
    assert FILES["ci.yml"]["concurrency"] == {
        "group": "ci-${{ github.ref }}",
        "cancel-in-progress": "${{ github.event_name == 'pull_request' }}",
    }
