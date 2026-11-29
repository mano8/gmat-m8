"""Caddy's own reading of the edge modes (ADR-0034, M13.3, M13.4), with the pinned image, no stack.

Without the edge keys, Caddy's configuration is what it was before they existed, apart from what
every mode adds: the two ``header_up`` lines of each proxy and the Access token in the log
filters. "Before" is the same Caddyfile with every edge construct taken out, so this keeps holding
as the Caddyfile changes; a mode file that adds anything by default fails it.

Needs ``docker`` (it runs ``caddy adapt`` in a container without a network). Skips without it,
unless ``LIVE_REQUIRED=1``.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.edge_certificates import write_edge_files
from tests.live.edge import LOCAL, PRODUCTION, STACK, caddy_image, require_docker

pytestmark = pytest.mark.live

DEFAULTS = {"EDGE_TLS": "acme", "EDGE_PROXY": "none", "EDGE_EXTRA_HOST": ""}
EDGE_LINE = re.compile(
    r"^\s*(import (edge/|edge-|web-forwarded)\S*"
    r"|request>headers>Cf-Access-(Jwt-Assertion|Authenticated-User-Email) delete)$"
)
# What Cloudflare Access adds to each request it lets through: its token and the person's email.
ACCESS_HEADERS = (
    "request>headers>Cf-Access-Jwt-Assertion",
    "request>headers>Cf-Access-Authenticated-User-Email",
)
COMMENT = re.compile(r"^\s*#")


@pytest.fixture(scope="module")
def docker() -> str:
    require_docker()
    found = shutil.which("docker")
    assert found
    return found


def adapt(docker: str, directory: Path, environment: dict[str, str]) -> dict[str, Any]:
    variables = [part for key, value in environment.items() for part in ("-e", f"{key}={value}")]
    result = subprocess.run(  # noqa: S603 (fixed docker invocation, test input only)
        [docker, "run", "--rm", "--network", "none", *variables,
         "-v", f"{directory}:/etc/caddy:ro", caddy_image(),
         "caddy", "adapt", "--config", "/etc/caddy/Caddyfile"],
        capture_output=True, text=True, timeout=120, check=False,
    )  # fmt: skip
    assert result.returncode == 0, result.stderr
    config: dict[str, Any] = json.loads(result.stdout)
    return config


def without_edge(caddyfile: str) -> str:
    """The Caddyfile as it would be had the edge modes never existed."""
    text = re.sub(r"^\(web-forwarded\) \{\n.*?^\}\n", "", caddyfile, flags=re.M | re.S)
    text = text.replace(" {$EDGE_EXTRA_HOST} {", " {")
    # Comments change nothing Caddy reads; without them, what is left names the edge nowhere.
    lines = text.splitlines(keepends=True)
    return "".join(line for line in lines if not EDGE_LINE.match(line) and not COMMENT.match(line))


def _each_dict(node: Any) -> list[dict[str, Any]]:
    if isinstance(node, dict):
        return [node, *(found for value in node.values() for found in _each_dict(value))]
    if isinstance(node, list):
        return [found for value in node for found in _each_dict(value)]
    return []


def drop_every_modes_additions(config: dict[str, Any]) -> int:
    """Takes out what every mode adds, asserting each is as written; returns how many."""
    removed = 0
    for node in _each_dict(config):
        if node.get("handler") == "reverse_proxy":
            request = node["headers"]["request"]
            assert request["set"].pop("X-Forwarded-For") == ["{http.vars.client_ip}"]
            assert request.pop("delete") == ["Cf-Connecting-Ip"]
            removed += 1
        fields = node.get("fields")
        if isinstance(fields, dict) and ACCESS_HEADERS[0] in fields:
            for header in ACCESS_HEADERS:
                assert fields.pop(header) == {"filter": "delete"}
            removed += 1
    return removed


@pytest.mark.parametrize("environment", [LOCAL, PRODUCTION], ids=["local", "production"])
def test_without_the_keys_caddy_reads_what_it_read_before(
    docker: str, tmp_path: Path, environment: dict[str, str]
) -> None:
    before = tmp_path / "before"
    before.mkdir()
    (before / "Caddyfile").write_text(
        without_edge((STACK / "caddy" / "Caddyfile").read_text(encoding="utf-8")),
        encoding="utf-8",
    )
    stripped = (before / "Caddyfile").read_text(encoding="utf-8")
    assert "import edge" not in stripped and "{$EDGE_" not in stripped
    assert "web-forwarded" not in stripped and "Cf-" not in stripped
    now = adapt(docker, STACK / "caddy", {**environment, **DEFAULTS})
    # Two proxies and two log filters: anything else that differs fails the comparison.
    assert drop_every_modes_additions(now) == 4
    assert now == adapt(docker, before, environment)


# --- caddy validate: every combination of modes, and what Caddy itself refuses (M13.4) ----------

TRUSTED = "172.30.90.250"
EXTRA = "tunnel.gmat.test"


@pytest.fixture(scope="module")
def certificate(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """tls/ for files mode, readable by the containers' uid whatever this account's is."""
    directory = tmp_path_factory.mktemp("edge-validate")
    write_edge_files(directory, ["localhost", EXTRA])
    (directory / "tls").chmod(0o755)
    (directory / "tls" / "cert.pem").chmod(0o644)
    (directory / "tls" / "key.pem").chmod(0o444)
    return directory / "tls"


def validate(docker: str, tls: Path, values: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """``caddy validate`` provisions the configuration as Caddy would start it, without running it:
    a CIDR, a certificate and its key are read and checked."""
    environment = {**LOCAL, "EDGE_TUNNEL_ADDRESS": TRUSTED, **DEFAULTS, **values}
    variables = [part for key, value in environment.items() for part in ("-e", f"{key}={value}")]
    return subprocess.run(  # noqa: S603 (fixed docker invocation, test input only)
        [docker, "run", "--rm", "--network", "none", "--user", "1000:1000", "--read-only",
         "--tmpfs", "/data:uid=1000,gid=1000", "--tmpfs", "/config:uid=1000,gid=1000", *variables,
         "-v", f"{STACK / 'caddy' / 'Caddyfile'}:/etc/caddy/Caddyfile:ro",
         "-v", f"{STACK / 'caddy' / 'edge'}:/etc/caddy/edge:ro",
         "-v", f"{tls}:/etc/caddy/tls:ro", caddy_image(),
         "caddy", "validate", "--config", "/etc/caddy/Caddyfile"],
        capture_output=True, text=True, timeout=120, check=False,
    )  # fmt: skip


@pytest.mark.parametrize("extra", ["", EXTRA], ids=["one host", "an extra host"])
@pytest.mark.parametrize("proxy", ["none", "cloudflare"])
@pytest.mark.parametrize("mode", ["acme", "files"])
def test_every_combination_of_modes_is_valid(
    docker: str, certificate: Path, mode: str, proxy: str, extra: str
) -> None:
    """Caddy accepts all four; ops/checks.py edge refuses the tunnel without files before it."""
    values = {"EDGE_TLS": mode, "EDGE_PROXY": proxy, "EDGE_EXTRA_HOST": extra}
    result = validate(docker, certificate, values)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    "values",
    [
        {"EDGE_TLS": ""},
        {"EDGE_TLS": "ACME"},
        {"EDGE_TLS": "acme files"},
        {"EDGE_TLS": "zzz*"},
        {"EDGE_TLS": "*"},
        {"EDGE_TLS": "[af]*"},
        {"EDGE_PROXY": ""},
        {"EDGE_PROXY": "None"},
        {"EDGE_PROXY": "zzz*"},
        {"EDGE_PROXY": "*"},
        {"EDGE_PROXY": "[nc]*"},
    ],
    ids=["tls empty", "tls case", "tls two words", "tls glob of no file", "tls glob of two",
         "tls bracket glob", "proxy empty", "proxy case", "proxy glob of no file",
         "proxy glob of two", "proxy bracket glob"],
)  # fmt: skip
def test_a_mode_outside_the_allowlist_never_starts(
    docker: str, certificate: Path, values: dict[str, str]
) -> None:
    """A missing file is an error; a glob of no file leaves the snippets undefined; a glob of two
    defines them twice (ADR-0034 point 2). Never a silent fallback."""
    result = validate(docker, certificate, {"EDGE_TLS": "files", **values})
    assert result.returncode != 0, result.stdout + result.stderr
    # Caddy's own refusal, while it reads the Caddyfile (a missing file, undefined or redeclared
    # snippets, a glob it does not take), not a container that failed to start.
    assert "adapting config using caddyfile" in result.stdout + result.stderr


@pytest.mark.parametrize(
    "address",
    [
        "",
        "0.0.0.0/0",
        "172.30.90.0/24",
        "private_ranges",
        f"0.0.0.0/0 {TRUSTED}",
        f"private_ranges {TRUSTED}",
        f"{TRUSTED} 172.30.90.251",
        f"{TRUSTED},172.30.90.251",
        f" {TRUSTED}",
    ],
    ids=["empty", "everyone", "a subnet", "a keyword", "everyone then the address",
         "a keyword then the address", "two addresses", "a comma list", "a space before"],
)  # fmt: skip
def test_the_tunnel_trusts_one_address_or_never_starts(
    docker: str, certificate: Path, address: str
) -> None:
    """The quoted value and its literal /32 (measured in M13.3: unquoted, a list that ends in the
    address passed and trusted everyone)."""
    values = {"EDGE_TLS": "files", "EDGE_PROXY": "cloudflare", "EDGE_TUNNEL_ADDRESS": address}
    result = validate(docker, certificate, values)
    assert result.returncode != 0, result.stdout + result.stderr
    assert "parsing CIDR expression" in result.stdout + result.stderr
