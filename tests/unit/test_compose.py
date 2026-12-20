"""The production stack is hardened, keeps to itself and runs pinned images; every compose file listens on this
machine only."""

import ipaddress
import re
from pathlib import Path

import yaml

from anveshak.admin.app import allowed_bind
from scripts.gen_env import PROD_FILES

INFRA = Path(__file__).parents[2] / "infra"
FILES = {path.name: yaml.safe_load(path.read_text(encoding="utf-8")) for path in INFRA.glob("compose*.yml")}
PROD = FILES["compose.prod.yml"]
SERVICES = PROD["services"]

# which env file each service is given
ENV_FILES = {
    "postgres": "postgres.env",
    "redis-state": "redis.env",
    "redis-cache": "redis.env",
    "migrate": "migrate.env",
    "api": "api.env",
    "worker": "worker.env",
    "admin": "admin.env",
    "caddy": "caddy.env",
}
APP = {"migrate", "api", "worker", "admin"}


def networks(name: str) -> set[str]:
    return set(SERVICES[name]["networks"])


def members(network: str) -> set[str]:
    return {name for name in SERVICES if network in networks(name)}


def test_every_image_is_pinned_by_digest_or_is_the_app_image_being_deployed() -> None:
    for file, stack in FILES.items():
        for name, service in stack["services"].items():
            if "build" in service:
                continue
            image = service["image"]
            pinned = re.fullmatch(r"\S+@sha256:[0-9a-f]{64}", image)
            assert pinned or image.startswith("${APP_IMAGE:?"), f"{file}: {name}: {image}"
    assert {name for name in SERVICES if SERVICES[name]["image"].startswith("${APP_IMAGE")} == APP


def test_every_published_port_is_on_this_machine_only_and_no_container_takes_the_host() -> None:
    for file, stack in FILES.items():
        for name, service in stack["services"].items():
            assert all(str(port).startswith("127.0.0.1:") for port in service.get("ports", [])), name
            assert "network_mode" not in service and "privileged" not in service, f"{file}: {name}"
            assert not any("docker.sock" in str(volume) for volume in service.get("volumes", [])), name


def test_only_the_front_door_and_the_admin_listener_are_published() -> None:
    published = {name: service["ports"] for name, service in SERVICES.items() if "ports" in service}
    assert published == {"caddy": ["127.0.0.1:27831:8080"], "admin": ["127.0.0.1:8081:8081"]}


def test_every_service_is_locked_down() -> None:
    assert set(SERVICES) == set(ENV_FILES)
    for name, service in SERVICES.items():
        assert service["read_only"] is True, name
        assert service["cap_drop"] == ["ALL"], name
        assert service["security_opt"] == ["no-new-privileges:true"], name
        assert service["user"].partition(":")[0] not in ("", "0", "root"), name
        assert service["mem_limit"], name
        assert service["logging"]["options"].keys() == {"max-size", "max-file"}, name
        assert service["restart"] == ("no" if name == "migrate" else "unless-stopped"), name
    # caddy's binary carries this capability, so it cannot be started without it in the bounding set
    assert {n: s["cap_add"] for n, s in SERVICES.items() if "cap_add" in s} == {"caddy": ["NET_BIND_SERVICE"]}


def test_each_service_reads_its_own_secrets_and_none_is_written_here() -> None:
    for name, service in SERVICES.items():
        assert service["env_file"] == f"${{ANV_ENV_DIR:-/etc/anveshak}}/{ENV_FILES[name]}", name
        assert ENV_FILES[name] in PROD_FILES
        for key in service.get("environment", {}):
            assert not re.search(r"PASSWORD|SECRET|TOKEN|SEED|_KEY|DATA_SOURCE", key), f"{name}: {key}"
    for name in ("redis-state", "redis-cache"):  # read from the env file when the container starts
        assert '--requirepass "$${REDIS_PASSWORD:?}"' in SERVICES[name]["command"][-1], name


def test_the_networks_keep_the_stores_and_the_admin_listener_apart() -> None:
    assert all(service["networks"] for service in SERVICES.values())  # nothing lands on a default network
    assert PROD["networks"]["data"]["internal"] is True
    for name in ("postgres", "redis-state", "redis-cache", "migrate"):
        assert networks(name) == {"data"}, name
    assert members("egress") == {"api", "worker"}
    assert members("edge") == {"api", "caddy"}
    assert members("admin") == {"admin"}
    assert SERVICES["admin"]["networks"]["admin"]["ipv4_address"] == "172.31.1.10"
    assert allowed_bind("172.31.1.10")


def test_every_subnet_is_inside_the_range_the_host_firewall_covers() -> None:
    setup = (INFRA / "host" / "setup.sh").read_text(encoding="utf-8")
    (covered,) = re.findall(r"^containers=(\S+)$", setup, re.MULTILINE)
    subnets = [
        ipaddress.IPv4Network(network["ipam"]["config"][0]["subnet"]) for network in PROD["networks"].values()
    ]

    assert all(subnet.subnet_of(ipaddress.IPv4Network(covered)) for subnet in subnets)
    assert not any(a.overlaps(b) for i, a in enumerate(subnets) for b in subnets[i + 1 :])


def test_only_the_api_has_the_image_healthcheck() -> None:
    # the image asks 127.0.0.1:8000, which only the api serves
    assert "healthcheck" not in SERVICES["api"]
    assert SERVICES["migrate"]["healthcheck"] == {"disable": True}


def test_every_service_up_waits_for_has_a_healthcheck_of_its_own() -> None:
    # `up --wait` refuses a container whose healthcheck is switched off, so the stack never comes up
    assert SERVICES["worker"]["healthcheck"]["test"] == [
        "CMD",
        "arq",
        "--check",
        "anveshak.workers.main.WorkerSettings",
    ]
    assert "ADMIN_BIND" in SERVICES["admin"]["healthcheck"]["test"][-1]


def test_the_drills_worker_has_a_healthcheck_so_that_up_wait_takes_it() -> None:
    check = FILES["compose.obs.yml"]["services"]["worker"]["healthcheck"]
    assert check["test"] == SERVICES["worker"]["healthcheck"]["test"]


def test_postgres_never_runs_the_test_database_script() -> None:
    assert SERVICES["postgres"]["volumes"] == [
        "pgdata:/var/lib/postgresql/data",
        "./postgres/init/00-init.sh:/docker-entrypoint-initdb.d/00-init.sh:ro",
    ]


def test_migrate_runs_only_when_it_is_asked_for() -> None:
    assert SERVICES["migrate"]["profiles"] == ["migrate"]
    assert [name for name in SERVICES if "profiles" in SERVICES[name]] == ["migrate"]
