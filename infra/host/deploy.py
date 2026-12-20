"""Deploy whatever `prod` points at, and put the last good image back if it does not answer.

Run by anveshak-deploy.timer on the host, as root, with the system Python: standard library only.

State in STATE, each image file being a compose env file with one line, APP_IMAGE=repository@digest:
current (what compose is told to run), last_good (the last image that passed its smoke test), failed (an image
that was tried and refused; it is not tried again until `prod` moves or the file is deleted), lock.
"""

import contextlib
import http.client
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Protocol

REPOSITORY = "prathamesh2640/anveshak"
IMAGE = f"ghcr.io/{REPOSITORY}"
ORIGIN = "http://127.0.0.1:27831"
STATE = Path("/srv/anveshak/state")
ETC = Path("/etc/anveshak")
INFRA = Path(__file__).resolve().parents[1]

SMOKE_SECONDS = 120  # the api loads its models before it listens
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
RELEASE = re.compile(r"sha-[0-9a-f]{40}")
INDEXES = "application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json"
MANIFESTS = "application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json"

Run = Callable[[Sequence[str], float], tuple[int, str]]
Http = Callable[..., tuple[int, Mapping[str, str], bytes]]


class Clock(Protocol):
    def monotonic(self) -> float: ...
    def sleep(self, seconds: float, /) -> None: ...


def run_command(argv: Sequence[str], timeout: float) -> tuple[int, str]:
    done = subprocess.run(argv, check=True, capture_output=True, text=True, timeout=timeout)
    return done.returncode, done.stdout


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """A redirect is an answer, not an instruction: following one would send our headers, secrets included, on."""

    def redirect_request(self, *_: object) -> None:
        return None


_OPENER = urllib.request.build_opener(_NoRedirects)


def http_request(
    method: str, url: str, headers: Mapping[str, str], body: bytes | None = None
) -> tuple[int, Mapping[str, str], bytes]:
    request = urllib.request.Request(url, data=body, method=method, headers=dict(headers))
    try:
        with _OPENER.open(request, timeout=15) as answer:
            return answer.status, {k.lower(): v for k, v in answer.headers.items()}, answer.read(1_000_000)
    except urllib.error.HTTPError as error:
        with error:  # the body says why: the smoke test tells maintenance from a fault by it
            return error.code, {}, error.read(1_000_000)
    except http.client.HTTPException as error:  # not an OSError, unlike every other way a request can break
        raise OSError(type(error).__name__) from None


@contextlib.contextmanager
def locked(path: Path) -> Iterator[bool]:
    """True while this process alone holds `path`; False at once if another does. The OS frees it on a crash."""
    with path.open("a") as handle:
        try:
            if sys.platform == "win32":  # only so the tests run on the development machine
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            if sys.platform == "win32":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def read_env(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    pairs = (line.partition("=") for line in path.read_text().splitlines() if "=" in line)
    return {key.strip(): value.strip().strip("\"'") for key, _, value in pairs}


def write_image(path: Path, image: str) -> None:
    partial = path.with_name(path.name + ".partial")
    partial.write_text(f"APP_IMAGE={image}\n")
    os.replace(partial, path)


def resolve(http: Http) -> tuple[str | None, int]:
    """The digest `prod` points at (None if no answer we can use) and the registry's last status (0 if none)."""
    status = 0
    try:
        query = f"service=ghcr.io&scope=repository:{REPOSITORY}:pull"
        status, _, body = http("GET", f"https://ghcr.io/token?{query}", {})
        token = json.loads(body)["token"] if status == 200 else None
        if not isinstance(token, str) or not token.isascii() or not token.isprintable():
            return None, status
        headers = {"Authorization": f"Bearer {token}", "Accept": f"{INDEXES}, {MANIFESTS}"}
        status, found, _ = http("HEAD", f"https://ghcr.io/v2/{REPOSITORY}/manifests/prod", headers)
    except (OSError, ValueError, TypeError, KeyError):
        return None, status
    digest = found.get("docker-content-digest", "")
    return (digest if status == 200 and DIGEST.fullmatch(digest) else None), status


class Deploy:
    def __init__(self, run: Run, http: Http, clock: Clock, state: Path, etc: Path) -> None:
        self.run, self.http, self.clock, self.state = run, http, clock, state
        self.secret = read_env(etc / "caddy.env").get("ORIGIN_AUTH_SECRET", "")
        obs = read_env(etc / "obs.env")
        self.bot, self.chat = obs.get("TELEGRAM_BOT_TOKEN", ""), obs.get("TELEGRAM_CHAT_ID", "")

    def alert(self, text: str) -> bool:
        """True if Telegram took it."""
        # Only fixed words and digests are ever put in `text`: no command output, no exception messages.
        print(text, flush=True)
        if not (self.bot and self.chat):
            return False
        body = json.dumps({"chat_id": self.chat, "text": f"anveshak deploy: {text}"}).encode()
        url = f"https://api.telegram.org/bot{self.bot}/sendMessage"
        try:
            status = self.http("POST", url, {"Content-Type": "application/json"}, body)[0]
        except Exception as error:  # noqa: BLE001 - its message can hold the URL, and the URL the token
            print(f"the alert was not sent: {type(error).__name__}", flush=True)
            return False
        if status != 200:
            print(f"the alert was not sent: HTTP {status}", flush=True)
        return status == 200

    def docker(self, step: str, argv: Sequence[str], timeout: float) -> str | None:
        """The command's output, or None if it failed. Its own messages are not repeated: they can quote the env."""
        try:
            return self.run(["docker", *argv], timeout)[1]
        except (OSError, subprocess.SubprocessError) as error:
            print(f"{step} failed: {type(error).__name__}", flush=True)
            return None

    def compose(self, step: str, env_file: Path, *argv: str) -> bool:
        # The app stack only. compose.obs.yml is the drill's: merged here it would give the api its dev settings.
        files = ["-f", str(INFRA / "compose.prod.yml")]
        return (
            self.docker(step, ["compose", "-p", "anveshak", *files, "--env-file", str(env_file), *argv], 300)
            is not None
        )

    def release_of(self, image: str) -> str | None:
        env = self.docker(
            "inspect",
            ["image", "inspect", "--format", "{{range .Config.Env}}{{println .}}{{end}}", image],
            30,
        )
        for line in (env or "").splitlines():
            name, _, value = line.partition("=")
            if name == "APP_TAG" and RELEASE.fullmatch(value):
                return value
        return None

    def answers(self, path: str) -> tuple[int, bytes]:
        try:
            status, _, body = self.http("GET", ORIGIN + path, {"X-Origin-Auth": self.secret})
        except OSError:
            return 0, b""
        return status, body

    def serves_the_api(self) -> bool:
        """An API route answers, or says the owner has the site in maintenance: that is no fault of the image."""
        status, body = self.answers("/v1/trust")
        if status != 503:
            return status == 200
        try:
            return bool(json.loads(body)["error"]["code"] == "maintenance")
        except (ValueError, TypeError, KeyError):
            return False

    def smoke(self, release: str | None) -> bool:
        """Ready, running the expected commit, and serving an API route. No model is called."""
        deadline = self.clock.monotonic() + SMOKE_SECONDS
        while True:
            status, health = self.answers("/healthz")
            try:
                running = json.loads(health)["release"] if status == 200 else None
            except (ValueError, TypeError, KeyError):
                running = None
            expected = release is not None and running == release
            if expected and self.answers("/readyz")[0] == 200 and self.serves_the_api():
                return True
            if self.clock.monotonic() >= deadline:
                return False
            self.clock.sleep(2)

    def start(self, image: str, release: str | None) -> bool:
        write_image(self.state / "current", image)
        return self.compose("up", self.state / "current", "up", "-d") and self.smoke(release)

    def deploy(self) -> int:
        if not self.secret:
            print("ORIGIN_AUTH_SECRET is not set in caddy.env", flush=True)
            return 1
        digest, status = resolve(self.http)
        refused = self.state / "refused"  # marks a refusal already reported (the timer runs every 5 min)
        if digest is None:
            if status not in (401, 403, 404) or refused.exists():
                print("the registry gave no usable digest for prod; nothing changed", flush=True)
            elif self.alert(
                f"the registry refuses the prod image (HTTP {status}); is the package published and public?"
            ):
                refused.touch()
            return 1
        refused.unlink(missing_ok=True)
        image = f"{IMAGE}@{digest}"
        last_good = read_env(self.state / "last_good").get("APP_IMAGE")
        if image in (last_good, read_env(self.state / "failed").get("APP_IMAGE")):
            return 0

        name = digest[:19]
        if self.docker("pull", ["pull", "--quiet", image], 600) is None:
            return 1  # nothing was changed, and a download that broke off is worth trying again
        release = self.release_of(image)
        if release is None:
            write_image(self.state / "failed", image)
            self.alert(f"{name} does not say which commit it was built from (APP_TAG); not started")
            return 1
        write_image(self.state / "candidate", image)
        if not self.compose("migrate", self.state / "candidate", "run", "--rm", "migrate"):
            write_image(self.state / "failed", image)
            self.alert(
                f"migrating for {name} ({release}) failed; not started, the running version is unchanged"
            )
            return 1

        if self.start(image, release):
            write_image(self.state / "last_good", image)
            print(f"deployed {name} ({release})", flush=True)
            return 0

        write_image(self.state / "failed", image)
        if last_good is None:
            self.alert(
                f"down: {name} ({release}) failed its smoke test and there is no earlier image to go back to"
            )
            return 1
        old = last_good.partition("@")[2][:19]
        if self.start(last_good, self.release_of(last_good)):
            self.alert(f"{name} ({release}) failed its smoke test; rolled back to {old}")
        else:
            self.alert(f"down: {name} ({release}) failed its smoke test, and so did the rollback to {old}")
        return 1


def main(
    run: Run = run_command,
    http: Http = http_request,
    clock: Clock = time,
    state_dir: Path = STATE,
    env_dir: Path = ETC,
) -> int:
    with locked(state_dir / "lock") as mine:
        if not mine:
            print("another deploy is running", flush=True)
            return 0
        # ponytail: images that were replaced stay on disk; add `docker image prune` when the disk says so.
        return Deploy(run, http, clock, state_dir, env_dir).deploy()


if __name__ == "__main__":
    sys.exit(main())
