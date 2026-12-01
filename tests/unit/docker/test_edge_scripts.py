"""The edge in the host scripts (ADR-0034, M13.3), against fakes: what ``deploy.sh`` checks before
anything changes, Caddy validating its configuration before the gates, the tunnel's connector
started with Caddy behind them, and what ``init.sh`` prepares. The settings themselves are
``test_edge_checks``; the same scripts against real containers are ``tests/rehearsal``.
"""

import os
import stat
import subprocess
from pathlib import Path

import pytest

from tests.edge_certificates import write_edge_files
from tests.unit.docker.conftest import DOCKERD_PID, World
from tests.unit.docker.test_deploy_scripts import VERSION, failed_deploy, in_order, position
from tests.unit.docker.test_host_preflight import refused_before_anything

TUNNEL = "tunnel.gmat.test"
VALIDATE = "run --rm --no-deps -T -e XDG_DATA_HOME=/tmp/data -e XDG_CONFIG_HOME=/tmp/config"


def mode(path: Path) -> int:
    return stat.S_IMODE(path.lstat().st_mode)


def files_mode(world: World) -> None:
    write_edge_files(world.stack, ["gmat.test"])
    world.set_env(EDGE_TLS="files")


def tunnel_mode(world: World) -> None:
    write_edge_files(world.stack, ["gmat.test", TUNNEL])
    token = world.stack / "tunnel" / "token"
    token.write_text("a-tunnel-token\n", encoding="utf-8")
    token.chmod(0o400)
    world.set_env(
        EDGE_TLS="files", EDGE_PROXY="cloudflare", EDGE_EXTRA_HOST=TUNNEL, COMPOSE_PROFILES="tunnel"
    )
    world.set_env("app.env", DJANGO_ALLOWED_HOSTS=f"gmat.test,{TUNNEL}")


def serves(world: World, certificate: bytes) -> None:
    """Caddy serves this certificate: the fake curl gets an answer only by trusting it."""
    (world.fake / "served_certificate").write_bytes(certificate)


def no_waiting(world: World) -> None:
    """The check from outside gives up at its first answer, so a refusal comes at once."""
    common = world.stack / "ops" / "common.sh"
    common.write_text(common.read_text().replace("MIN_TRIES=5", "MIN_TRIES=1"))
    deploy = world.stack / "deploy.sh"
    deploy.write_text(
        deploy.read_text().replace(
            "wait_public_status 503 /healthz/ 120", "wait_public_status 503 /healthz/ 0"
        )
    )


@pytest.fixture
def ready(world: World) -> World:
    world.previously_deployed()
    world.release(VERSION)
    return world


class TestTheDefaultMode:
    def test_starts_no_connector_and_removes_one_left_from_the_tunnel(self, ready: World) -> None:
        """A connector of the mode before would keep sending the tunnel's visitors to a Caddy
        that no longer believes it: removed behind the gates, with Caddy."""
        result = ready.run("deploy.sh", VERSION)
        assert result.returncode == 0, result.stderr
        log = ready.docker_log()
        assert not [line for line in log if "cloudflared" in line and "rm --stop" not in line]
        in_order(log, "up -d --no-deps caddy", "rm --stop --force cloudflared", "stop web worker")
        assert log[position(log, "rm --stop --force cloudflared")].startswith("MW ")
        assert "edge: EDGE_TLS=acme, EDGE_PROXY=none, the site answers gmat.test" in result.stderr
        assert "the links in email use https://gmat.test" in result.stderr

    def test_caddy_validates_its_configuration_before_the_gates(self, ready: World) -> None:
        """With its storage on its tmpfs: the running Caddy keeps its volumes as they are."""
        ready.run("deploy.sh", VERSION)
        log = ready.docker_log()
        validate = position(log, f"{VALIDATE} caddy caddy validate --config /etc/caddy/Caddyfile")
        assert log[validate].startswith("-- ")
        in_order(log, "pull --quiet caddy db clamd freshclam", "caddy validate", "web migrate-plan")

    def test_the_check_from_outside_trusts_the_host_s_cas(self, ready: World) -> None:
        """A certificate from ACME: the host's trust store, with no pin and no --insecure."""
        result = ready.run("deploy.sh", VERSION)
        assert result.returncode == 0, result.stderr
        probes = ready.public_probes()
        assert probes, "the gates were checked from outside"
        assert not [probe for probe in probes if "--cacert" in probe or "--insecure" in probe]

    def test_a_certificate_the_host_does_not_trust_is_explained(self, ready: World) -> None:
        serves(ready, b"a certificate from no CA the host knows")
        no_waiting(ready)
        result = ready.run("deploy.sh", VERSION)
        assert result.returncode != 0
        assert "/healthz/ answers 000, expected 503" in result.stderr
        assert (
            "Caddy answers, but with a certificate this host does not trust for gmat.test"
            in result.stderr
        )

    def test_a_configuration_caddy_refuses_leaves_the_site_open(self, ready: World) -> None:
        ready.fail_on("caddy validate")
        result = ready.run("deploy.sh", VERSION)
        assert result.returncode != 0
        assert "Caddy refuses this installation's settings or files" in result.stderr
        assert ready.gates() == (False, False)
        assert "Stopped at step 3, before the gates" in result.stderr


class TestRefusedBeforeAnything:
    @pytest.mark.parametrize(
        ("settings", "reason"),
        [
            ({"EDGE_TLS": "ACME"}, "EDGE_TLS: 'ACME' is not one of acme, files"),
            ({"EDGE_PROXY": "cloudflare*"}, "EDGE_PROXY: 'cloudflare*' is not one of"),
            ({"EDGE_TUNNEL_ADDRESS": "0.0.0.0/0"}, "EDGE_TUNNEL_ADDRESS: '0.0.0.0/0'"),
            ({"EDGE_EXTRA_HOST": TUNNEL}, f"DJANGO_ALLOWED_HOSTS in app.env lacks {TUNNEL}"),
            ({"COMPOSE_PROFILES": "tunnel"}, "COMPOSE_PROFILES holds 'tunnel' if and only if"),
            ({"EDGE_TLS": "files"}, "tls/cert.pem is missing"),
        ],
    )  # fmt: skip
    def test_a_setting_deploy_would_trip_on(
        self, ready: World, settings: dict[str, str], reason: str
    ) -> None:
        ready.set_env(**settings)
        assert reason in refused_before_anything(ready).stderr

    def test_a_key_the_containers_cannot_read(self, ready: World) -> None:
        files_mode(ready)
        (ready.stack / "tls" / "key.pem").chmod(0o440)
        result = refused_before_anything(ready)
        uid, gid = os.getuid(), os.getgid()
        assert (
            f"tls/key.pem is uid {uid} mode 440 as the root daemon's containers see it, not uid "
            f"{uid} mode 400: sudo chown {uid}:{gid} tls/key.pem && sudo chmod 0400 tls/key.pem"
        ) in result.stderr

    def test_a_key_that_is_a_link(self, ready: World) -> None:
        files_mode(ready)
        key = ready.stack / "tls" / "key.pem"
        key.rename(ready.stack / "key.pem")
        key.symlink_to(ready.stack / "key.pem")
        result = refused_before_anything(ready)
        assert "tls/key.pem is missing or not a plain file" in result.stderr

    def test_a_token_the_containers_cannot_read(self, ready: World) -> None:
        tunnel_mode(ready)
        (ready.stack / "tunnel" / "token").chmod(0o644)
        assert "tunnel/token is uid" in refused_before_anything(ready).stderr

    def test_under_a_rootless_daemon_the_owner_is_read_in_its_namespace(self, ready: World) -> None:
        files_mode(ready)
        (ready.stack / "tls" / "key.pem").chmod(0o600)
        ready.rootless()
        result = refused_before_anything(ready)
        assert "as the rootless daemon's containers see it" in result.stderr
        assert "mode 400: run bash init.sh" in result.stderr
        prefix = f"-U --preserve-credentials -t {DOCKERD_PID} -- "
        stat_key = f"{prefix}/usr/bin/stat -c %u %a -- {ready.stack}/tls/key.pem"
        assert stat_key in ready.nsenter_log()


class TestTheEdgeDirectories:
    @pytest.mark.parametrize("name", ["tls", "tunnel"])
    def test_one_missing_is_refused_before_anything(self, ready: World, name: str) -> None:
        """Docker creates neither (create_host_path: false): an upgrade that skipped init.sh would
        otherwise stop at Caddy's validation with Docker's own message."""
        if name == "tunnel":
            tunnel_mode(ready)
        (ready.stack / name).rename(ready.stack / f"{name}.aside")
        result = refused_before_anything(ready)
        assert f"{name}/ is missing or not a directory: run bash init.sh" in result.stderr

    def test_the_connector_s_is_not_needed_without_the_tunnel(self, ready: World) -> None:
        (ready.stack / "tunnel").rmdir()
        result = ready.run("deploy.sh", VERSION)
        assert result.returncode == 0, result.stderr


class TestFilesMode:
    def test_a_key_given_to_the_containers_deploys(self, ready: World) -> None:
        files_mode(ready)
        result = ready.run("deploy.sh", VERSION)
        assert result.returncode == 0, result.stderr
        assert "tls/cert.pem names gmat.test, valid until " in result.stderr
        log = ready.docker_log()
        assert not [line for line in log if "cloudflared" in line and "rm --stop" not in line]

    def test_the_check_from_outside_trusts_the_file_s_certificate_alone(self, ready: World) -> None:
        """Not the host's CAs, nor their directory, which Debian's curl reads beside --cacert:
        the host need not trust a private or Origin CA, and Caddy must serve that very file."""
        files_mode(ready)
        serves(ready, (ready.stack / "tls" / "cert.pem").read_bytes())
        result = ready.run("deploy.sh", VERSION)
        assert result.returncode == 0, result.stderr
        probes = ready.public_probes()
        assert probes, "the gates were checked from outside"
        assert all(probe.endswith(" --cacert tls/cert.pem --capath /dev/null") for probe in probes)

    def test_a_caddy_serving_another_certificate_stops_behind_the_gates(self, ready: World) -> None:
        """A certificate replaced in tls/ that Caddy has not read yet: it reads it as it starts."""
        files_mode(ready)
        serves(ready, b"the certificate Caddy read before tls/cert.pem changed")
        no_waiting(ready)
        result = ready.run("deploy.sh", VERSION)
        assert result.returncode != 0
        assert "/healthz/ answers 000, expected 503" in result.stderr
        assert "Caddy answers, but not with the certificate of tls/cert.pem" in result.stderr
        assert "docker compose restart caddy" in result.stderr
        assert ready.gates() == (True, True)


class TestTheTunnelMode:
    def test_the_connector_follows_caddy_behind_the_gates(self, ready: World) -> None:
        tunnel_mode(ready)
        result = ready.run("deploy.sh", VERSION)
        assert result.returncode == 0, result.stderr
        log = ready.docker_log()
        in_order(
            log,
            "pull --quiet caddy db clamd freshclam",
            "pull --quiet cloudflared",
            "caddy validate",
            "run --rm --no-deps -T caddy-perms",
            "up -d --no-deps caddy",
            "up -d --no-deps --force-recreate cloudflared",
            "stop web worker",
        )
        assert not log[position(log, "pull --quiet cloudflared")].startswith("MW ")
        assert log[position(log, "up -d --no-deps --force-recreate cloudflared")].startswith("MW ")
        assert not [line for line in log if "rm --stop --force cloudflared" in line]
        assert "Caddy believes CF-Connecting-IP from 172.30.90.250 alone" in result.stderr

    def test_a_connector_that_does_not_start_keeps_the_gates_on(self, ready: World) -> None:
        tunnel_mode(ready)
        result = failed_deploy(ready, "up -d --no-deps --force-recreate cloudflared")
        assert "the tunnel's connector (cloudflared) did not start" in result.stderr
        assert ready.gates() == (True, True)
        assert ready.state("STEP") == "4"

    def test_a_connector_that_cannot_be_pulled_leaves_the_site_open(self, ready: World) -> None:
        tunnel_mode(ready)
        ready.fail_on("pull --quiet cloudflared")
        result = ready.run("deploy.sh", VERSION)
        assert result.returncode != 0
        assert "the tunnel's connector could not be pulled" in result.stderr
        assert ready.gates() == (False, False)

    def test_recover_starts_it_with_a_caddy_that_was_down(self, ready: World) -> None:
        tunnel_mode(ready)
        failed_deploy(ready, "backup run --wait")
        ready.fail_on("ps --status running -q caddy")
        result = ready.run("recover.sh", "rollback")
        assert result.returncode == 0, result.stderr
        log = ready.docker_log()
        connector = "up -d --no-deps --force-recreate cloudflared"
        in_order(log, "up -d --no-deps caddy", connector, "stop web worker")
        assert log[position(log, connector)].startswith("MW ")

    def test_recover_starts_it_with_a_caddy_that_was_up(self, ready: World) -> None:
        """A connector that crashed comes back behind the gates, or the tunnel's visitors would
        get Cloudflare's error instead of the gate's page for the whole recovery."""
        tunnel_mode(ready)
        failed_deploy(ready, "backup run --wait")
        result = ready.run("recover.sh", "rollback")
        assert result.returncode == 0, result.stderr
        log = ready.docker_log()
        assert not [line for line in log if "caddy-perms" in line], "Caddy was up: left as it is"
        assert log[position(log, "up -d --no-deps --force-recreate cloudflared")].startswith("MW ")

    def test_a_connector_that_cannot_be_removed_keeps_the_gates_on(self, ready: World) -> None:
        result = failed_deploy(ready, "rm --stop --force cloudflared")
        assert "of the mode before could not be removed" in result.stderr
        assert ready.gates() == (True, True)


class TestInit:
    def run_init(self, world: World) -> subprocess.CompletedProcess[str]:
        result = world.run("init.sh")
        assert result.returncode == 0, result.stderr
        return result

    def test_prepares_the_directories_and_checks_the_settings(self, world: World) -> None:
        (world.stack / "tls").rmdir()  # a checkout from before the edge modes
        (world.stack / "tunnel").chmod(0o700)
        result = self.run_init(world)
        for name in ("tls", "tunnel"):
            assert mode(world.stack / name) == 0o755, name
        assert "init.sh: edge: EDGE_TLS=acme, EDGE_PROXY=none" in result.stdout
        assert "init.sh: the links in email use https://gmat.test" in result.stdout

    def test_refuses_a_setting_after_writing_the_env_files(self, world: World) -> None:
        (world.stack / ".env").unlink()
        (world.stack / "app.env").unlink()
        (world.stack / ".env.example").write_text(
            (world.stack / ".env.example").read_text(encoding="utf-8") + "EDGE_PROXY=Cloudflare\n",
            encoding="utf-8",
        )
        result = world.run("init.sh")
        assert result.returncode == 1
        assert "init.sh: EDGE_PROXY: 'Cloudflare' is not one of none, cloudflare" in result.stderr
        assert (world.stack / ".env").exists() and (world.stack / "app.env").exists()

    def test_opens_the_certificates_to_the_containers(self, world: World) -> None:
        write_edge_files(world.stack, ["gmat.test"])
        for name in ("tls/cert.pem", "tunnel/ca.pem"):
            (world.stack / name).chmod(0o600)
        self.run_init(world)
        for name in ("tls/cert.pem", "tunnel/ca.pem"):
            assert mode(world.stack / name) == 0o644, name

    def test_closes_a_key_that_is_the_containers_already(self, world: World) -> None:
        """Under a root daemon, when this account's uid is the containers'."""
        write_edge_files(world.stack, ["gmat.test"])
        (world.stack / "tls" / "key.pem").chmod(0o640)
        self.run_init(world)
        assert mode(world.stack / "tls" / "key.pem") == 0o400

    def test_says_how_to_give_a_key_away_under_a_root_daemon(self, world: World) -> None:
        write_edge_files(world.stack, ["gmat.test"])
        (world.stack / "tls" / "key.pem").chmod(0o600)
        world.point_at(CONTAINER_UID=4321, CONTAINER_GID=4321)
        result = self.run_init(world)
        assert (
            "the containers read it as uid 4321, so give it to them: sudo chown 4321:4321 "
            "tls/key.pem && sudo chmod 0400 tls/key.pem"
        ) in result.stderr
        assert mode(world.stack / "tls" / "key.pem") == 0o600

    def test_gives_the_secrets_to_the_containers_under_a_rootless_daemon(
        self, world: World
    ) -> None:
        tunnel_mode(world)
        for name in ("tls/key.pem", "tunnel/token"):
            (world.stack / name).chmod(0o600)
        world.rootless()
        self.run_init(world)
        prefix = f"-U --preserve-credentials -t {DOCKERD_PID} -- "
        owner = f"{os.getuid()}:{os.getgid()}"
        for name in ("tls/key.pem", "tunnel/token"):
            path = f"{world.stack}/{name}"
            assert f"{prefix}/usr/bin/chown --no-dereference {owner} -- {path}" in (
                world.nsenter_log()
            )
            assert f"{prefix}/usr/bin/chmod 0400 -- {path}" in world.nsenter_log()
            assert mode(world.stack / name) == 0o400, name

    @pytest.mark.parametrize("name", ["tls", "tunnel"])
    def test_a_directory_that_is_a_link_is_refused(self, world: World, name: str) -> None:
        (world.stack / "elsewhere").mkdir()
        (world.stack / name).rmdir()
        (world.stack / name).symlink_to(world.stack / "elsewhere")
        result = world.run("init.sh")
        assert result.returncode != 0
        assert f"{name}/ is a symbolic link" in result.stderr

    def test_a_secret_that_is_a_link_is_never_given_away(self, world: World) -> None:
        write_edge_files(world.stack, ["gmat.test"])
        key = world.stack / "tls" / "key.pem"
        key.rename(world.stack / "key.pem")
        key.symlink_to(world.stack / "key.pem")
        world.rootless()
        result = world.run("init.sh")
        assert result.returncode != 0
        assert "tls/key.pem is a symbolic link, which the helper never follows" in result.stderr
        assert not [line for line in world.nsenter_log() if "key.pem" in line]
