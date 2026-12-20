"""The host's shell scripts, run in bash with docker, age, rclone and curl replaced by stubs that log their calls.

The real backup and restore, against Postgres, age and rclone, is the `backup-roundtrip` job in CI.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
HOST = ROOT / "infra" / "host"

STUBS = {
    "docker": """
case "$1 $*" in
  ps*) echo pg1 ;;
  *pg_dump*) echo PLAINTEXT; exit "${PG_DUMP_EXIT:-0}" ;;
  *pg_restore*) cat > /dev/null; exit "${PG_RESTORE_EXIT:-0}" ;;
esac
""",
    "age": """
if [ "$1" = -d ]; then echo PLAINTEXT; exit "${AGE_EXIT:-0}"; fi
cat > /dev/null
while [ "$1" != -o ]; do shift; done
echo ENCRYPTED > "$2"
""",
    "rclone": """
case "$1" in
  lsf) echo anveshak-20261217T033000Z.dump.age; echo anveshak-20261218T033000Z.dump.age ;;
  copyto) for last; do :; done; echo ENCRYPTED > "$last" ;;
esac
""",
    "curl": """
cat > "$STUB_LOG.stdin"
""",
    "id": """
echo "${STUB_UID:-0}"
""",
    "iptables": """
[ "$1" != -C ] || [ -n "$STUB_RULES_EXIST" ]
""",
    "apt-get": "",
    "systemctl": "",
    "install": "",
    "cp": "",
    "runuser": "",
}


def bash() -> str:
    if sys.platform != "win32":
        return "bash"
    git = shutil.which("git")  # Git for Windows carries the bash; System32's bash.exe is WSL's
    for folder in Path(git).parents if git else ():
        if (folder / "usr" / "bin" / "bash.exe").exists():
            return str(folder / "usr" / "bin" / "bash.exe")
    pytest.skip("no bash on this machine")


class Box:
    def __init__(self, tmp: Path) -> None:
        stubs = tmp / "stubs"
        stubs.mkdir()
        for name, body in STUBS.items():
            path = stubs / name
            path.write_text(f'#!/bin/sh\necho "{name} $*" >> "$STUB_LOG"{body}', newline="\n")
            path.chmod(0o755)
        self.log = tmp / "calls"
        self.log.touch()
        self.backups = tmp / "backups"
        self.backups.mkdir()
        key = tmp / "age.key"
        key.write_text("stand-in")
        self.env = {
            "STUBS": stubs.as_posix(),
            "STUB_LOG": self.log.as_posix(),
            "BACKUP_DIR": self.backups.as_posix(),
            "BACKUP_AGE_PUBLIC_KEY": "age1" + "q" * 58,
            "BACKUP_RCLONE_REMOTE": "drive:anveshak",
            "AGE_KEY_FILE": key.as_posix(),
        }

    def run(self, script: str, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        inherited = {
            k: v for k, v in os.environ.items() if not k.startswith(("BACKUP_", "TELEGRAM_", "AGE_"))
        }
        return subprocess.run(
            [
                bash(),
                "-c",
                'PATH="$(cd "$STUBS" && pwd):/usr/bin:/bin" exec bash "$@"',
                "_",
                str((HOST / script).as_posix()),
                *args,
            ],
            env={**inherited, **self.env, **env},
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
            stdin=subprocess.DEVNULL,
        )

    @property
    def calls(self) -> list[str]:
        return self.log.read_text().splitlines()

    def first(self, part: str) -> int:
        return next(i for i, call in enumerate(self.calls) if part in call)


@pytest.fixture
def box(tmp_path: Path) -> Box:
    return Box(tmp_path)


# backup.sh


@pytest.mark.parametrize("key", ["", "AGE-SECRET-KEY-1QQQ", "age1abc; rm -rf /"])
def test_backup_without_a_public_key_stops_before_dumping(box: Box, key: str) -> None:
    assert box.run("backup.sh", BACKUP_AGE_PUBLIC_KEY=key).returncode != 0
    assert not any(call.startswith(("docker", "age", "rclone")) for call in box.calls)


def test_backup_without_a_remote_stops_before_dumping(box: Box) -> None:
    assert box.run("backup.sh", BACKUP_RCLONE_REMOTE="").returncode != 0
    assert not any(call.startswith(("docker", "age", "rclone")) for call in box.calls)


def test_the_dump_only_ever_reaches_the_disk_encrypted(box: Box) -> None:
    done = box.run("backup.sh")
    assert done.returncode == 0, done.stderr
    (written,) = box.backups.iterdir()
    assert written.name.startswith("anveshak-") and written.name.endswith(".dump.age")
    assert written.read_text() == "ENCRYPTED\n"
    assert any("pg_dump -U postgres -Fc anveshak" in call for call in box.calls)


def test_backup_copies_off_the_machine_and_deletes_only_its_own_old_files(box: Box) -> None:
    assert box.run("backup.sh").returncode == 0
    copy, delete = [call for call in box.calls if call.startswith("rclone")]
    assert copy.startswith("rclone copy ") and copy.endswith(".dump.age drive:anveshak")
    assert delete.startswith("rclone delete ") and delete.endswith(" drive:anveshak")
    # Drive's trash would keep a "deleted" backup for another 30 days, past what the privacy page says.
    assert " --drive-use-trash=false " in delete
    assert (
        "--min-age 30d" in delete and "--include anveshak-*.dump.age" in delete and "--max-depth 1" in delete
    )


def test_local_copies_are_kept_for_a_week(box: Box) -> None:
    old, recent, other = (
        box.backups / n for n in ("anveshak-a.dump.age", "anveshak-b.dump.age", "notes.txt")
    )
    for path, days in ((old, 9), (recent, 3), (other, 400)):
        path.write_text("x")
        then = path.stat().st_mtime - days * 86400
        os.utime(path, (then, then))
    assert box.run("backup.sh").returncode == 0
    assert not old.exists() and recent.exists() and other.exists()


def test_a_dump_that_breaks_off_leaves_no_file_uploads_nothing_and_alerts(box: Box) -> None:
    token = "123456:bot-token-value"
    done = box.run("backup.sh", PG_DUMP_EXIT="1", TELEGRAM_BOT_TOKEN=token, TELEGRAM_CHAT_ID="42")
    assert done.returncode != 0
    assert list(box.backups.iterdir()) == []
    assert not any(call.startswith("rclone") for call in box.calls)
    alert = box.calls[box.first("curl ")]
    assert "backup failed" in alert
    # the token is in the URL, so it must reach curl on stdin: arguments are visible in `ps`
    assert token not in "\n".join(box.calls) + done.stdout + done.stderr
    assert token in Path(f"{box.log}.stdin").read_text()


# restore.sh


@pytest.mark.parametrize(
    "args",
    [
        ["anveshak"],
        ["--drop-sessions", "anveshak"],
        ["postgres", "--replace-live"],
        ["template1", "--replace-live"],
        ["x; DROP DATABASE anveshak", "--replace-live"],
        ['x"y'],
        ["Anveshak"],
        ["one", "two"],
        ["--force", "copy"],
        [""],
        [],
    ],
)
def test_restore_refuses_before_touching_anything(box: Box, args: list[str]) -> None:
    assert box.run("restore.sh", *args).returncode != 0
    assert box.calls == []


def test_restore_names_the_flag_that_replacing_the_live_database_needs(box: Box) -> None:
    assert "--replace-live" in box.run("restore.sh", "anveshak").stderr


def test_a_live_database_under_another_name_is_protected_too(box: Box) -> None:
    assert box.run("restore.sh", "prod_main", BACKUP_DB="prod_main").returncode != 0
    assert box.calls == []


@pytest.mark.parametrize("path", ["", "/nowhere/age.key"])
def test_restore_without_the_private_key_touches_nothing(box: Box, path: str) -> None:
    assert box.run("restore.sh", "anveshak_restore", AGE_KEY_FILE=path).returncode != 0
    assert box.calls == []


def test_a_backup_that_does_not_decrypt_drops_and_creates_nothing(box: Box) -> None:
    assert box.run("restore.sh", "anveshak", "--replace-live", AGE_EXIT="1").returncode != 0
    assert not any("DATABASE" in call for call in box.calls)


def test_a_restore_that_fails_halfway_leaves_the_target_as_it_was(box: Box) -> None:
    assert box.run("restore.sh", "anveshak", "--replace-live", PG_RESTORE_EXIT="1").returncode != 0
    assert not any("DROP DATABASE IF EXISTS anveshak WITH" in call for call in box.calls)
    assert not any("RENAME" in call for call in box.calls)
    assert any("DROP DATABASE IF EXISTS anveshak_incoming" in call for call in box.calls)


def test_the_target_is_replaced_only_after_the_newest_backup_is_fully_restored(box: Box) -> None:
    done = box.run("restore.sh", "anveshak_restore")
    assert done.returncode == 0, done.stderr
    assert "20261218T033000Z" in box.calls[box.first("rclone copyto")]
    order = [
        box.first("CREATE DATABASE anveshak_restore_incoming"),
        box.first("pg_restore"),
        box.first("DROP DATABASE IF EXISTS anveshak_restore WITH (FORCE)"),
        box.first("ALTER DATABASE anveshak_restore_incoming RENAME TO anveshak_restore"),
    ]
    assert order == sorted(order)
    assert not any("TRUNCATE" in call for call in box.calls)
    assert " s" in done.stdout


def test_sessions_are_dropped_before_the_copy_becomes_the_target(box: Box) -> None:
    assert box.run("restore.sh", "--drop-sessions", "anveshak", "--replace-live").returncode == 0
    truncate = box.first("TRUNCATE principals CASCADE")
    assert "anveshak_incoming" in box.calls[truncate]
    assert truncate < box.first("RENAME TO anveshak")


# setup.sh


def test_a_dry_run_prints_every_step_and_changes_nothing(box: Box) -> None:
    done = box.run("setup.sh", "--dry-run", STUB_UID="1000")
    assert done.returncode == 0, done.stderr
    for step in (
        "systemd",
        "Docker",
        "age rclone",
        "tailscale",
        "/srv/anveshak/models",
        "/srv/anveshak/backups",
        "/srv/anveshak/state",
        "/etc/anveshak",
        "/opt/anveshak",
        "ANVESHAK",
        "169.254.0.0/16",
        "gen_env.py --prod",
        "public key",
        "/etc/systemd/system",
        "scripts.models fetch",
    ):
        assert step in done.stdout, step
    changing = ("apt-get", "iptables", "systemctl", "install", "cp", "runuser", "curl")
    assert not [call for call in box.calls if call.split()[0] in changing]


@pytest.mark.parametrize("args", [["--dryrun"], ["--dry-run", "extra"], ["prod"], [""]])
def test_setup_does_nothing_with_an_argument_it_does_not_know(box: Box, args: list[str]) -> None:
    assert box.run("setup.sh", *args).returncode != 0
    assert box.calls == []


@pytest.mark.parametrize("args", [[], ["--firewall"]])
def test_setup_needs_root(box: Box, args: list[str]) -> None:
    assert box.run("setup.sh", *args, STUB_UID="1000").returncode != 0
    assert box.calls == ["id -u"]


def test_containers_are_kept_off_the_home_network(box: Box) -> None:
    done = box.run("setup.sh", "--firewall")
    assert done.returncode == 0, done.stderr
    rules = [call for call in box.calls if call.startswith("iptables -A ANVESHAK ")]
    ours = "iptables -A ANVESHAK -s 172.31.0.0/16"
    nets = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "100.64.0.0/10"]
    drops = [f"{ours} -d {net} -j DROP" for net in nets]
    assert rules[-5:] == drops
    assert rules[:-5] == [
        f"{ours} -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN",
        f"{ours} -o br-+ -d 172.31.0.0/16 -j RETURN",
        f"{ours} -p udp --dport 53 -j RETURN",
        f"{ours} -p tcp --dport 53 -j RETURN",
    ]
    assert "iptables -I DOCKER-USER -j ANVESHAK" in box.calls


def test_containers_are_kept_off_the_hosts_own_addresses(box: Box) -> None:
    # traffic to the bridge gateway, eth0 or the tailnet address is not forwarded: DOCKER-USER never sees it
    done = box.run("setup.sh", "--firewall")
    assert done.returncode == 0, done.stderr
    assert [call for call in box.calls if "ANVESHAK-IN" in call and " -L " not in call] == [
        "iptables -F ANVESHAK-IN",
        "iptables -A ANVESHAK-IN -p udp --dport 53 -j RETURN",
        "iptables -A ANVESHAK-IN -p tcp --dport 53 -j RETURN",
        "iptables -A ANVESHAK-IN -m conntrack --ctstate NEW -j DROP",
        "iptables -C INPUT -s 172.31.0.0/16 -j ANVESHAK-IN",
        "iptables -I INPUT -s 172.31.0.0/16 -j ANVESHAK-IN",
    ]


def test_running_the_firewall_again_adds_no_second_jump(box: Box) -> None:
    done = box.run("setup.sh", "--firewall", STUB_RULES_EXIST="1")
    assert done.returncode == 0, done.stderr
    assert not [call for call in box.calls if call.startswith(("iptables -I", "iptables -N"))]


def test_the_deploy_and_backup_units_are_not_enabled_by_setup() -> None:
    text = (HOST / "setup.sh").read_text(encoding="utf-8")
    code = [line for line in text.splitlines() if not line.lstrip().startswith(("#", "echo"))]
    turning_on = [line.strip() for line in code if "systemctl enable" in line or "systemctl start" in line]
    assert turning_on == ["run systemctl enable --now anveshak-firewall.service"]


def test_the_firewall_unit_is_enabled_as_soon_as_systemd_knows_it(box: Box) -> None:
    done = box.run("setup.sh", "--dry-run", STUB_UID="1000")
    assert done.returncode == 0, done.stderr
    reload_ = done.stdout.index("+ systemctl daemon-reload")
    assert reload_ < done.stdout.index("+ systemctl enable --now anveshak-firewall.service")


def test_nothing_is_deployed_while_the_firewall_is_not_up() -> None:
    unit = (HOST / "systemd" / "anveshak-deploy.service").read_text().splitlines()
    for key in ("Requires=", "After="):
        (line,) = [line for line in unit if line.startswith(key)]
        assert "anveshak-firewall.service" in line.removeprefix(key).split()


def test_the_firewall_is_put_back_after_a_restart() -> None:
    unit = (HOST / "systemd" / "anveshak-firewall.service").read_text()
    assert "ExecStart=/bin/bash /opt/anveshak/infra/host/setup.sh --firewall" in unit
    assert "After=docker.service" in unit


# the laptop's dev script


def dev_block(name: str) -> str:
    text = (ROOT / "scripts" / "dev.ps1").read_text(encoding="utf-8")
    start = text.index(f"    '{name}' {{")
    return text[start : text.index("\n    }", start)]


def test_down_leaves_wsl_running_while_production_containers_do() -> None:
    down = dev_block("down")
    check = down.index("label=com.docker.compose.project=anveshak'")
    assert check < down.index("--terminate")
    assert "$LASTEXITCODE -ne 0" in down  # if it cannot tell, it does not terminate


def test_keepalive_registers_a_logon_task() -> None:
    block = dev_block("keepalive")
    assert "Register-ScheduledTask" in block and "-AtLogOn" in block and "sleep infinity" in block


# units and lint


def test_the_backup_runs_daily_and_catches_up_after_the_machine_was_off() -> None:
    timer = (HOST / "systemd" / "anveshak-backup.timer").read_text()
    assert "OnCalendar=*-*-* 03:30" in timer and "Persistent=true" in timer
    service = (HOST / "systemd" / "anveshak-backup.service").read_text()
    assert "ExecStart=/bin/bash /opt/anveshak/infra/host/backup.sh" in service


def test_ci_backs_up_and_restores_for_real() -> None:
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    job = ci[ci.index("backup-roundtrip:") :]
    for expected in (
        "age-keygen",
        ":local:",
        "infra/host/backup.sh",
        "infra/host/restore.sh anveshak_restore",
    ):
        assert expected in job


@pytest.mark.skipif(not shutil.which("shellcheck"), reason="shellcheck is not installed here; CI has it")
def test_shellcheck() -> None:
    scripts = sorted(str(path) for path in HOST.glob("*.sh"))
    done = subprocess.run(
        ["shellcheck", "--severity=warning", *scripts],
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stdout
