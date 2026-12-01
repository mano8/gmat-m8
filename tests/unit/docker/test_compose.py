"""Static checks of the compose stack's worker and mail setup (plan §7.2, §5).

The running stack is exercised by ``tests/live``; these keep the files honest without
Docker: the worker's networks and hardening, where the SMTP password goes, the local-only
Mailpit, and the overlays.
"""

import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.unit.docker.conftest import World

ROOT = Path(__file__).resolve().parents[3]
STACK = ROOT / "docker_compose" / "gmat_m8"
ENTRYPOINT = ROOT / "docker" / "app" / "entrypoint.sh"


class _ComposeLoader(yaml.SafeLoader):
    """Reads compose's merge tags (``!reset``, ``!override``) as plain values."""


_ComposeLoader.add_multi_constructor(
    "!",
    lambda loader, suffix, node: (
        loader.construct_sequence(node)
        if isinstance(node, yaml.SequenceNode)
        else loader.construct_mapping(node)
        if isinstance(node, yaml.MappingNode)
        else loader.construct_scalar(node)
    ),
)


def _short_volumes(service: dict[str, Any]) -> list[str]:
    """A service's mounts written as strings; the long form (a dict) is read where it matters."""
    return [volume for volume in service.get("volumes", []) if isinstance(volume, str)]


def compose(name: str, directory: Path = STACK) -> dict[str, Any]:
    text = (directory / name).read_text(encoding="utf-8")
    loaded: dict[str, Any] = yaml.load(text, _ComposeLoader)  # noqa: S506 (SafeLoader subclass)
    return loaded


@pytest.fixture(scope="module")
def base() -> dict[str, Any]:
    return compose("docker-compose.yml")


def test_the_worker_shares_no_network_with_web(base: dict[str, Any]) -> None:
    services = base["services"]
    assert services["worker"]["networks"] == ["db_worker", "egress"]
    assert not set(services["worker"]["networks"]) & set(services["web"]["networks"])
    assert base["networks"]["db_worker"]["internal"] is True


def test_the_worker_is_hardened_like_web(base: dict[str, Any]) -> None:
    worker = base["services"]["worker"]
    for key in ("read_only", "cap_drop", "security_opt", "user", "tmpfs", "restart"):
        assert worker[key] == base["services"]["web"][key], key
    assert "ports" not in worker and "expose" not in worker
    assert worker["volumes"] == ["./flags:/srv/flags:ro", "media:/srv/media"]
    assert worker["healthcheck"]["test"][-1] == "worker-healthcheck"
    # An in-flight send may use its whole 60 s deadline before the container stops.
    assert worker["stop_grace_period"] == "75s"


def test_the_media_volume_is_private_to_web_worker_and_backup(base: dict[str, Any]) -> None:
    """Attachments (M6.4): web stores, the worker purges, the backup only reads; Caddy, which
    serves files, never sees the volume, so nothing bypasses the authorised download."""
    services = base["services"]
    mounts = {
        name: [volume for volume in _short_volumes(service) if volume.startswith("media:")]
        for name, service in services.items()
    }
    assert mounts == {
        "caddy-perms": [],
        "caddy": [],
        "cloudflared": [],
        "migrate": [],
        "web": ["media:/srv/media"],
        "worker": ["media:/srv/media"],
        "db": [],
        "backup": ["media:/srv/media:ro"],
        "decoder": [],
        "clamd": [],
        "freshclam": [],
    }
    assert services["backup"]["environment"]["MEDIA_DIR"] == "/srv/media/files"
    assert "media" in base["volumes"]


def test_one_service_seeds_a_new_media_volume(base: dict[str, Any]) -> None:
    """Created together, two containers race to copy /srv/media into it, and one fails to start."""
    services = base["services"]
    for name in ("worker", "backup"):
        assert services[name]["depends_on"]["web"]["condition"] == "service_started", name
    assert not {"worker", "backup"} & set(services["web"]["depends_on"])


def test_the_database_runs_without_root_or_a_capability(base: dict[str, Any]) -> None:
    """Its entrypoint then never calls gosu, and nothing here could change a file's owner. So it
    reads its role script as uid 70, whatever the checkout's umask was."""
    db = base["services"]["db"]
    assert db["user"] == "70:70"
    assert db["cap_drop"] == ["ALL"]
    assert "cap_add" not in db
    assert "/run/postgresql:uid=70,gid=70" in db["tmpfs"]
    assert "../../docker/postgres/initdb:/docker-entrypoint-initdb.d:ro" in db["volumes"]
    init = (STACK / "init.sh").read_text(encoding="utf-8")
    assert "chmod -R a+rX ../../docker/postgres/initdb" in init


def test_the_smtp_password_reaches_the_worker_only(base: dict[str, Any]) -> None:
    for name, service in base["services"].items():
        environment = service.get("environment", {})
        assert ("EMAIL_HOST_PASSWORD" in environment) == (name == "worker"), name
    for template in ("app.env.example", "app.env.production.example"):
        assert "EMAIL_HOST_PASSWORD" not in (STACK / template).read_text(encoding="utf-8")


def test_mailpit_is_a_local_sink_only(base: dict[str, Any]) -> None:
    assert "mailpit" not in base["services"]  # not in the production image set
    for name in ("docker-compose.local-mail.yml", "docker-compose.dev.yml"):
        mailpit = compose(name)["services"]["mailpit"]
        assert mailpit["networks"] == ["egress"], name
        assert mailpit["read_only"] is True and mailpit["user"] == "1000:1000", name
        assert mailpit["cap_drop"] == ["ALL"], name
        assert re.search(r"@sha256:[0-9a-f]{64}$", mailpit["image"]), name
    assert "ports" not in compose("docker-compose.local-mail.yml")["services"]["mailpit"]
    assert compose("docker-compose.dev.yml")["services"]["mailpit"]["ports"] == [
        "127.0.0.1:8025:8025"
    ]
    env = (STACK / ".env.example").read_text(encoding="utf-8")
    assert "COMPOSE_FILE=docker-compose.yml:docker-compose.local-mail.yml" in env
    assert "COMPOSE_PATH_SEPARATOR=:" in env
    assert "mailpit" not in compose("docker-compose.production.yml")["services"]


def test_production_publishes_80_and_443_or_the_ports_a_host_redirects_them_to() -> None:
    """ADR-0033 point 3, M12.5: .env names the host ports only on a rootless host that redirects
    80 and 443. Caddy listens on 8080 and 8443 either way (ADR-0034 point 10, M13.2), and links
    and Alt-Svc name 443; the fake ``docker compose config`` of ``conftest.py`` publishes the
    same."""
    caddy = compose("docker-compose.production.yml")["services"]["caddy"]
    assert caddy["ports"] == [
        "${PUBLISHED_HTTP_PORT:-80}:8080",
        "${PUBLISHED_HTTPS_PORT:-443}:8443/tcp",
        "${PUBLISHED_HTTPS_PORT:-443}:8443/udp",
    ]
    assert {
        key: caddy["environment"][key]
        for key in ("HTTP_PORT", "HTTPS_PORT", "HTTPS_PORT_SUFFIX", "ALT_SVC_PORT")
    } == {"HTTP_PORT": "8080", "HTTPS_PORT": "8443", "HTTPS_PORT_SUFFIX": "", "ALT_SVC_PORT": "443"}
    env = (STACK / ".env.example").read_text(encoding="utf-8")
    assert "\nPUBLISHED_HTTP_PORT=\nPUBLISHED_HTTPS_PORT=\n" in env


def test_alt_svc_names_the_port_visitors_reach() -> None:
    """Caddy advertises HTTP/3 on the port it listens on (measured on 2.11.9: ``h3=":8443"``);
    the site replaces it, which adds no header where HTTP/3 is off. Locally both ports are one."""
    caddyfile = (STACK / "caddy" / "Caddyfile").read_text(encoding="utf-8")
    assert 'header Alt-Svc `h3=":{$HTTPS_PORT:8443}"` `h3=":{$ALT_SVC_PORT:8443}"`' in caddyfile
    caddy = compose("docker-compose.yml")["services"]["caddy"]
    assert caddy["environment"]["ALT_SVC_PORT"] == caddy["environment"]["HTTPS_PORT"]
    overlay = compose("docker-compose.rehearsal.yml", ROOT / "tests" / "rehearsal")
    rehearsal = overlay["services"]["caddy"]["environment"]
    assert rehearsal["ALT_SVC_PORT"] == rehearsal["HTTPS_PORT"]


def test_caddy_runs_as_uid_1000_without_a_capability(base: dict[str, Any]) -> None:
    """ADR-0034 point 10 (M13.2): its volumes come from the one-shot, which must have finished."""
    caddy = base["services"]["caddy"]
    assert caddy["user"] == "1000:1000"
    assert caddy["cap_drop"] == ["ALL"]
    assert "cap_add" not in caddy
    assert caddy["read_only"] is True
    assert caddy["depends_on"]["caddy-perms"] == {"condition": "service_completed_successfully"}
    assert {"caddy_data:/data", "caddy_config:/config"} <= set(_short_volumes(caddy))


def test_caddy_perms_only_gives_caddy_its_volumes(base: dict[str, Any]) -> None:
    """Root for one chown, no network, Caddy's own pinned image. DAC_READ_SEARCH because Caddy's
    0700 directories are closed to a root without it (measured: the second run failed)."""
    services = base["services"]
    perms = services["caddy-perms"]
    assert perms["image"] == services["caddy"]["image"]
    assert perms["user"] == "0:0"
    assert perms["cap_drop"] == ["ALL"]
    assert perms["cap_add"] == ["CHOWN", "DAC_READ_SEARCH"]
    assert perms["network_mode"] == "none"
    assert "networks" not in perms and "ports" not in perms
    assert perms["read_only"] is True
    assert perms["security_opt"] == ["no-new-privileges:true"]
    assert perms["restart"] == "no"
    assert perms["command"] == ["chown", "-R", "1000:1000", "/data", "/config"]
    assert perms["volumes"] == ["caddy_data:/data", "caddy_config:/config"]
    assert "environment" not in perms and "env_file" not in perms


def _runs_as_root(user: str | None) -> bool:
    return user is None or user.split(":", 1)[0] in {"0", "root"}


@pytest.mark.parametrize(
    "name",
    [
        "docker-compose.yml",
        "docker-compose.production.yml",
        "docker-compose.dev.yml",
        "docker-compose.local-mail.yml",
        "docker-compose.restore-drill.yml",
    ],
)
def test_no_long_running_service_runs_as_root_or_holds_a_capability(name: str) -> None:
    """M13.2's "Done when": only the one-shot runs as root and holds a capability. An overlay
    that sets neither key keeps the base file's."""
    base_services = compose("docker-compose.yml")["services"]
    for service, overlay in compose(name)["services"].items():
        merged = {**base_services.get(service, {}), **overlay}
        if service == "caddy-perms":
            assert merged["restart"] == "no"
            continue
        assert not _runs_as_root(merged.get("user")), (name, service)
        assert "cap_add" not in merged, (name, service)
        assert merged.get("cap_drop") == ["ALL"], (name, service)


def test_init_lets_caddy_read_its_files() -> None:
    """Under a rootless daemon Caddy's uid 1000 is shifted: it reads caddy/ by its "other" bits."""
    init = (STACK / "init.sh").read_text(encoding="utf-8")
    assert "chmod -R a+rX ../../docker/postgres/initdb caddy" in init


def test_production_runs_the_worker_from_the_signed_digest() -> None:
    worker = compose("docker-compose.production.yml")["services"]["worker"]
    assert worker["image"] == "ghcr.io/mano8/gmat-m8@${APP_DIGEST:?set APP_DIGEST in .env}"


SOCKET_SERVICES = ("decoder", "clamd")


@pytest.mark.parametrize("name", SOCKET_SERVICES)
def test_what_parses_uploads_has_no_way_to_anything(base: dict[str, Any], name: str) -> None:
    """M8.3, X7 and X11: no network, no media, no database, no application secret."""
    service = base["services"][name]
    assert service["network_mode"] == "none"
    assert "networks" not in service
    assert "env_file" not in service
    assert service["read_only"] is True
    assert service["cap_drop"] == ["ALL"]
    assert service["security_opt"] == ["no-new-privileges:true"]
    assert not any(volume.startswith("media:") for volume in service["volumes"])
    assert not set(service.get("environment", {})) - {"ATTACHMENT_DECODER_SOCKET"}


def test_the_decoder_runs_under_its_own_uid(base: dict[str, Any]) -> None:
    services = base["services"]
    assert services["decoder"]["user"] == "1001:1001"
    assert services["web"]["user"] == "1000:1000"
    assert "uid=1001" in services["decoder"]["tmpfs"][0]
    assert "uid=1001" in base["volumes"]["decoder_socket"]["driver_opts"]["o"]


@pytest.mark.parametrize(
    ("volume", "service", "path"),
    [
        ("clamd_socket", "clamd", "/run/gmat/clamd"),
        ("decoder_socket", "decoder", "/run/gmat/decoder"),
    ],
)
def test_each_socket_is_shared_only_with_web_which_cannot_replace_it(
    base: dict[str, Any], volume: str, service: str, path: str
) -> None:
    users = {
        name: mount
        for name, definition in base["services"].items()
        for mount in definition.get("volumes", [])
        if str(mount).startswith(f"{volume}:")
    }
    assert users == {service: f"{volume}:{path}", "web": f"{volume}:{path}:ro"}


def test_the_sockets_are_where_production_settings_look() -> None:
    settings = (ROOT / "config" / "settings" / "prod.py").read_text(encoding="utf-8")
    assert '"/run/gmat/clamd/clamd.sock"' in settings
    assert '"/run/gmat/decoder/decoder.sock"' in settings
    clamd = (STACK / "clamav" / "clamd.conf").read_text(encoding="utf-8")
    assert "LocalSocket /run/gmat/clamd/clamd.sock" in clamd
    assert "\nTCPSocket" not in clamd


def test_only_freshclam_reaches_out_and_it_sees_no_file(base: dict[str, Any]) -> None:
    freshclam = base["services"]["freshclam"]
    assert freshclam["networks"] == ["updates"]
    assert "internal" not in base["networks"]["updates"]
    assert set(freshclam["volumes"]) == {
        "./clamav/freshclam.conf:/etc/gmat/freshclam.conf:ro",
        "clamav_db:/var/lib/clamav",
    }
    assert "clamav_db:/var/lib/clamav:ro" in base["services"]["clamd"]["volumes"]
    users = [
        name
        for name, definition in base["services"].items()
        if "updates" in definition.get("networks", [])
    ]
    assert users == ["freshclam"]


def test_each_image_of_the_scanner_is_on_its_service(base: dict[str, Any]) -> None:
    """Dependabot reads ``services.*.image``; an anchor's would quietly stay behind."""
    clamd, freshclam = base["services"]["clamd"], base["services"]["freshclam"]
    assert clamd["image"] == freshclam["image"]
    assert re.fullmatch(r"clamav/clamav:[\d.]+@sha256:[0-9a-f]{64}", clamd["image"])
    text = (STACK / "docker-compose.yml").read_text(encoding="utf-8")
    assert text.count(clamd["image"]) == 2


def test_what_cannot_be_scanned_is_refused() -> None:
    clamd = (STACK / "clamav" / "clamd.conf").read_text(encoding="utf-8").splitlines()
    assert "AlertExceedsMax yes" in clamd
    assert "AlertEncryptedDoc yes" in clamd
    assert "MaxFileSize 16M" in clamd  # above an attachment's 10 MiB


def test_production_runs_the_decoder_from_the_signed_digest() -> None:
    decoder = compose("docker-compose.production.yml")["services"]["decoder"]
    assert decoder["image"].startswith("ghcr.io/mano8/gmat-m8@${APP_DIGEST")


def test_the_restore_drills_networks_are_all_internal(base: dict[str, Any]) -> None:
    drill = compose("docker-compose.restore-drill.yml")
    assert set(drill["networks"]) == set(base["networks"])
    assert all(network["internal"] is True for network in drill["networks"].values())


def test_the_base_files_open_allowlist_never_reaches_production() -> None:
    """M8.3, X10; ADR-0030: production needs no list while the admin is off, and an empty one
    lets nobody in (``deploy.sh`` refuses it while the admin is on)."""
    caddy = compose("docker-compose.production.yml")["services"]["caddy"]
    assert caddy["environment"]["ADMIN_ALLOWED_CIDRS"] == "${ADMIN_ALLOWED_CIDRS:-}"


def test_caddy_and_web_read_one_admin_switch(base: dict[str, Any]) -> None:
    """ADR-0030: off unless .env turns it on, set by compose so app.env cannot split them."""
    for name in ("caddy", "web"):
        environment = base["services"][name]["environment"]
        assert environment["DJANGO_ADMIN_ENABLED"] == "${DJANGO_ADMIN_ENABLED:-false}", name
    for template in ("app.env.example", "app.env.production.example"):
        assert "DJANGO_ADMIN_ENABLED" not in (STACK / template).read_text(encoding="utf-8")
    assert "\nDJANGO_ADMIN_ENABLED=false\n" in (STACK / ".env.example").read_text(encoding="utf-8")


def test_caddy_gates_the_admin_only_while_it_is_on() -> None:
    """Only the words that turn it off skip the gate; without a list nobody gets in."""
    caddyfile = (STACK / "caddy" / "Caddyfile").read_text(encoding="utf-8")
    assert (
        'not expression `"{$DJANGO_ADMIN_ENABLED}" in ["", "0", "false", "no", "off"]`' in caddyfile
    )
    assert "@blocked not remote_ip {$ADMIN_ALLOWED_CIDRS:127.0.0.1/32 ::1/128}" in caddyfile


def test_init_adds_the_admin_switch_to_an_existing_env(world: World) -> None:
    """An installation from before ADR-0030 gets the key, off, on its next init.sh."""
    for name in (".env", "app.env"):
        (world.stack / name).unlink()
    first = world.run("init.sh")
    assert first.returncode == 0, first.stderr
    env = world.stack / ".env"
    kept = [line for line in env.read_text().splitlines() if not line.startswith("DJANGO_ADMIN_")]
    env.write_text("\n".join(kept) + "\n")
    result = world.run("init.sh")
    assert result.returncode == 0, result.stderr
    assert "added to .env: DJANGO_ADMIN_ENABLED" in result.stdout
    assert env.read_text().splitlines()[-1] == "DJANGO_ADMIN_ENABLED=false"


def test_init_never_adds_back_the_compose_keys_a_server_deleted(world: World) -> None:
    """A new .env loads Mailpit for a local stack; a server's .env deletes both keys
    (vps-setup.md), and a later init.sh, run at every upgrade, leaves them deleted."""
    for name in (".env", "app.env"):
        (world.stack / name).unlink()
    first = world.run("init.sh")
    assert first.returncode == 0, first.stderr
    env = world.stack / ".env"
    lines = env.read_text().splitlines()
    assert "COMPOSE_FILE=docker-compose.yml:docker-compose.local-mail.yml" in lines
    assert "COMPOSE_PATH_SEPARATOR=:" in lines
    kept = [line for line in lines if not line.startswith(("COMPOSE_FILE=", "COMPOSE_PATH_"))]
    kept.remove(next(line for line in kept if line.startswith("DJANGO_ADMIN_ENABLED=")))
    env.write_text("\n".join(kept) + "\n")
    result = world.run("init.sh")
    assert result.returncode == 0, result.stderr
    assert "added to .env: DJANGO_ADMIN_ENABLED\n" in result.stdout, "other keys still come back"
    after = env.read_text().splitlines()
    assert not [line for line in after if line.startswith(("COMPOSE_FILE=", "COMPOSE_PATH_"))]
    assert "COMPOSE_PROFILES=" in after, "the edge's profile key is not one of them"


def test_the_restore_drill_never_sends() -> None:
    drill = compose("docker-compose.restore-drill.yml")
    assert drill["services"]["worker"]["environment"]["OUTBOUND_EMAIL"] == "off"
    assert all(network["internal"] for network in drill["networks"].values())


def test_templates_generate_an_outbox_key_and_point_at_mailpit() -> None:
    local = (STACK / "app.env.example").read_text(encoding="utf-8")
    assert "OUTBOX_ENCRYPTION_KEYS=__GENERATE_FERNET__" in local
    assert "EMAIL_HOST=mailpit" in local
    assert "OUTBOUND_EMAIL=on" in local


def _healthcheck_script() -> str:
    text = ENTRYPOINT.read_text(encoding="utf-8")
    match = re.search(r"worker-healthcheck\)\n.*?<<'PY'\n(.*?)\nPY\n", text, re.DOTALL)
    assert match, "the worker-healthcheck command embeds its script"
    return match.group(1)


@pytest.mark.parametrize(("age", "healthy"), [(5, True), (119, True), (121, False), (None, False)])
def test_the_worker_healthcheck_reads_the_heartbeat(
    tmp_path: Path, age: float | None, healthy: bool
) -> None:
    heartbeat = tmp_path / "heartbeat"
    if age is not None:
        heartbeat.write_text(json.dumps({"state": "paused", "at": time.time() - age}))
    result = subprocess.run(  # noqa: S603 (the interpreter running the tests)
        [sys.executable, "-c", _healthcheck_script()],
        env={"WORKER_HEARTBEAT_FILE": str(heartbeat)},
        check=False,
    )
    assert (result.returncode == 0) is healthy


@pytest.mark.parametrize(
    ("state", "expected", "healthy"),
    [
        ("paused", "paused", True),
        ("running", "paused", False),
        ("running", "running,outbound-off", True),
        ("outbound-off", "running,outbound-off", True),
        ("paused", "running,outbound-off", False),
        ("paused", "", True),
    ],
)
def test_a_deploy_can_ask_the_heartbeat_for_a_state(
    tmp_path: Path, state: str, expected: str, healthy: bool
) -> None:
    heartbeat = tmp_path / "heartbeat"
    heartbeat.write_text(json.dumps({"state": state, "at": time.time()}))
    result = subprocess.run(  # noqa: S603 (the interpreter running the tests)
        [sys.executable, "-c", _healthcheck_script()],
        env={"WORKER_HEARTBEAT_FILE": str(heartbeat), "WORKER_EXPECT_STATE": expected},
        check=False,
    )
    assert (result.returncode == 0) is healthy
