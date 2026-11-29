"""Who Caddy believes in each edge mode, against Caddy itself (ADR-0034, M13.4).

No stack: the pinned Caddy image runs the repository's Caddyfile and ``caddy/edge/`` files, with
the values compose would give it, in front of an echo upstream answering as ``web:8000`` with the
headers it received, which is what Django's ``request.META`` is built from. Visitors at chosen
addresses stand for the tunnel's connector (``EDGE_TUNNEL_ADDRESS``, which CI cannot run for
real), for another container of the tunnel network, for containers of the other networks, and the
host for a connection through a published port. ``test_edge_stack`` does the same against the
running stack's Django.

Each mode gets its own Caddy: ``tunnel`` (files and cloudflare, the pilot's shape: an address and
the tunnel's name), ``files`` (files alone) and ``default`` (no key at all). A test here fails when
the trust widens: a header believed from anyone but the connector, or one that reaches web.

Needs ``docker`` and the application image (``LIVE_APP_IMAGE``, ``gmat-m8:local`` by default).
"""

import hashlib
import http.client
import json
import shutil
import ssl
import subprocess
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from tests.edge_certificates import write_edge_files
from tests.live.edge import (
    CADDY,
    LOCAL,
    Answer,
    Request,
    Visitor,
    access_log,
    app_image,
    caddy_image,
    docker,
    require_docker,
    unique,
)

pytestmark = pytest.mark.live

# The harness's own networks: as the stack's, internal but for `ingress`, through which Caddy
# publishes a port to the host.
NETWORKS = {"tunnel": "172.30.97", "edge": "172.30.98", "ingress": "172.30.99"}
TRUSTED = f"{NETWORKS['tunnel']}.250"
OTHER = 251
ADDRESS = "192.0.2.10"  # the host's LAN address: the pilot's APP_DOMAIN
EXTRA = "tunnel.gmat.test"  # the tunnel's host name: EDGE_EXTRA_HOST
MODES = {
    "tunnel": {"EDGE_TLS": "files", "EDGE_PROXY": "cloudflare", "APP_DOMAIN": ADDRESS,
               "EDGE_EXTRA_HOST": EXTRA},
    "files": {"EDGE_TLS": "files", "EDGE_PROXY": "none", "APP_DOMAIN": ADDRESS,
              "EDGE_EXTRA_HOST": EXTRA},
    "default": {"EDGE_TLS": "acme", "EDGE_PROXY": "none", "APP_DOMAIN": "localhost",
                "EDGE_EXTRA_HOST": ""},
}  # fmt: skip
OCTET = {"tunnel": 2, "files": 3, "default": 4}
VISITOR = "203.0.113.7"
JWT = "eyJhbGciOiJSUzI1NiJ9.SENTINEL-ACCESS-TOKEN.c2lnbmF0dXJl"
ACCESS_EMAIL = "sentinel-access-person@example.org"

# Answers any method as web:8000 would, with what it received; big enough to be compressed, and
# no-store as Django's signed-in and pre-auth pages are.
ECHO = r"""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
PAD = "<p>" + "edge " * 400 + "</p>"
class Echo(BaseHTTPRequestHandler):
    def answer(self):
        received = {}
        for key, value in self.headers.items():
            received.setdefault(key.lower(), []).append(value)
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        body = json.dumps({"headers": received, "pad": PAD}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store, private")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    do_GET = do_POST = answer
    def log_message(self, *args):
        pass
ThreadingHTTPServer(("0.0.0.0", 8000), Echo).serve_forever()
"""


@dataclass
class Harness:
    directory: Path
    image: str
    networks: dict[str, str] = field(default_factory=dict)
    containers: list[str] = field(default_factory=list)
    visitors: dict[str, Visitor] = field(default_factory=dict)
    ports: dict[str, int] = field(default_factory=dict)
    certificate: str = ""

    def caddy(self, mode: str) -> str:
        return f"{self.directory.name}-caddy-{mode}"

    def address(self, mode: str, network: str = "tunnel") -> str:
        return f"{NETWORKS[network]}.{OCTET[mode]}"

    def send(self, visitor: str, mode: str, request: Request) -> Answer:
        network = "tunnel" if visitor in {"connector", "neighbour"} else visitor
        return self.visitors[visitor].send(self.address(mode, network), request)

    def log(self, mode: str) -> str:
        """Everything Caddy wrote: its logs (stdout) and what it said before they were set up."""
        result = subprocess.run(  # noqa: S603 (fixed docker invocation, test input only)
            ["docker", "logs", self.caddy(mode)],  # noqa: S607 (docker from PATH)
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        return result.stdout + result.stderr


def _caddy_environment(mode: str) -> list[str]:
    values = {**LOCAL, "ADMIN_ALLOWED_CIDRS": "", "EDGE_TUNNEL_ADDRESS": TRUSTED, **MODES[mode]}
    return [part for key, value in values.items() for part in ("-e", f"{key}={value}")]


def _start_caddy(harness: Harness, mode: str) -> None:
    name = harness.caddy(mode)
    mounts = {
        CADDY / "Caddyfile": "/etc/caddy/Caddyfile",
        CADDY / "edge": "/etc/caddy/edge",
        CADDY / "maintenance": "/srv/maintenance",
        harness.directory / "flags": "/srv/flags",
        harness.directory / "tls": "/etc/caddy/tls",
    }
    volumes = [
        part for source, target in mounts.items() for part in ("-v", f"{source}:{target}:ro")
    ]
    docker(
        "run", "-d", "--name", name, "--user", "1000:1000", "--read-only", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges:true", "--tmpfs", "/tmp",  # noqa: S108 (the container's)
        "--tmpfs", "/data:uid=1000,gid=1000", "--tmpfs", "/config:uid=1000,gid=1000",
        "--network", harness.networks["ingress"], "--ip", harness.address(mode, "ingress"),
        "-p", "127.0.0.1::8443", *_caddy_environment(mode), *volumes, caddy_image(),
    )  # fmt: skip
    harness.containers.append(name)
    for network in ("tunnel", "edge"):
        docker("network", "connect", "--ip", harness.address(mode, network),
               harness.networks[network], name)  # fmt: skip
    published = docker("port", name, "8443/tcp").splitlines()[0]
    harness.ports[mode] = int(published.rsplit(":", 1)[1])


def _prepare(directory: Path) -> str:
    write_edge_files(directory, [ADDRESS, EXTRA])
    (directory / "flags").mkdir()
    # The containers' uid reads them whatever this account's uid is (a CI runner is not 1000).
    for path in (directory, directory / "flags", directory / "tls", directory / "tunnel"):
        path.chmod(0o755)
    for path in (directory / "tls" / "cert.pem", directory / "tunnel" / "ca.pem"):
        path.chmod(0o644)
    (directory / "tls" / "key.pem").chmod(0o444)
    pem = (directory / "tls" / "cert.pem").read_text(encoding="utf-8")
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest()


def _networks(harness: Harness) -> None:
    for kind, prefix in NETWORKS.items():
        name = f"{harness.directory.name}-{kind}"
        internal = [] if kind == "ingress" else ["--internal"]
        docker("network", "create", *internal, "--subnet", f"{prefix}.0/24", name)
        harness.networks[kind] = name


def _upstream(harness: Harness) -> None:
    name = f"{harness.directory.name}-web"
    docker(
        "run", "-d", "--name", name, "--network", harness.networks["edge"],
        "--ip", f"{NETWORKS['edge']}.10", "--network-alias", "web",
        "--user", "1000:1000", "--read-only", "--cap-drop", "ALL",
        "--entrypoint", "python", harness.image, "-c", ECHO,
    )  # fmt: skip
    harness.containers.append(name)


def _visitors(harness: Harness) -> None:
    ca = harness.directory / "tunnel"
    places = {
        "connector": ("tunnel", TRUSTED),
        "neighbour": ("tunnel", f"{NETWORKS['tunnel']}.{OTHER}"),
        "edge": ("edge", f"{NETWORKS['edge']}.{OTHER}"),
        "ingress": ("ingress", f"{NETWORKS['ingress']}.{OTHER}"),
    }
    for role, (network, address) in places.items():
        harness.visitors[role] = Visitor(harness.networks[network], address, ca, harness.image)


def _teardown(harness: Harness) -> None:
    for visitor in harness.visitors.values():
        visitor.remove()
    for name in harness.containers:
        docker("rm", "-f", name, check=False)
    for name in harness.networks.values():
        docker("network", "rm", name, check=False)


def _wait_until_served(harness: Harness) -> None:
    for mode in MODES:
        request = to_the_site(mode)
        last = ""
        for _ in range(30):
            try:
                if harness.send("ingress", mode, request).status == 200:
                    break
            except AssertionError as error:  # not listening yet: the probe failed
                last = str(error)[-800:]
            time.sleep(1)
        else:
            raise AssertionError(f"Caddy in mode {mode} never answered: {last}")


@pytest.fixture(scope="module")
def harness(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Harness]:
    require_docker()
    directory = tmp_path_factory.mktemp("edge") / unique("gmat-edge")
    directory.mkdir()
    built = Harness(directory=directory, image=app_image())
    built.certificate = _prepare(directory)
    try:
        _networks(built)
        _upstream(built)
        for mode in MODES:
            _start_caddy(built, mode)
        _visitors(built)
        _wait_until_served(built)
        yield built
    finally:
        _teardown(built)
        shutil.rmtree(directory, ignore_errors=True)


def to_the_site(mode: str, *headers: tuple[str, str]) -> Request:
    """A request to the mode's APP_DOMAIN: an address gets no server name (files mode's default_sni
    answers it), a name sends its own; Caddy's internal CA is not the test CA."""
    host = MODES[mode]["APP_DOMAIN"]
    files = MODES[mode]["EDGE_TLS"] == "files"
    return Request(host=host, sni=None if host == ADDRESS else host, headers=headers, verify=files)


def through_the_tunnel(*headers: tuple[str, str], path: str = "/") -> Request:
    """As cloudflared sends it: the tunnel's name as the server name and the host."""
    return Request(path=path, host=EXTRA, sni=EXTRA, headers=headers)


def forwarded_for(answer: Answer) -> list[str]:
    assert answer.status == 200, answer.body[:500]
    return answer.echoed().get("x-forwarded-for", [])


# --- the connector, and only it, names the visitor ---------------------------------------------


@pytest.mark.parametrize(
    ("headers", "visitor"),
    [
        ([("CF-Connecting-IP", VISITOR)], VISITOR),
        ([("CF-Connecting-IP", VISITOR), ("CF-Connecting-IP", "198.51.100.9")], VISITOR),
        ([("CF-Connecting-IP", f"not-an-address, {VISITOR}")], VISITOR),
        ([("CF-Connecting-IP", "2001:db8::5")], "2001:db8::5"),
        ([("CF-Connecting-IP", "[2001:db8::7]:4321")], "2001:db8::7"),
        ([("CF-Connecting-IP", "not-an-address")], TRUSTED),
        ([("X-Forwarded-For", "198.51.100.1"), ("CF-Connecting-IP", VISITOR)], VISITOR),
        ([("X-Forwarded-For", "198.51.100.1")], TRUSTED),
    ],
    ids=["one", "two headers", "a list", "IPv6", "IPv6 and a port", "not an address",
         "a client's X-Forwarded-For too", "X-Forwarded-For alone"],
)  # fmt: skip
def test_the_connector_names_the_visitor(
    harness: Harness, headers: list[tuple[str, str]], visitor: str
) -> None:
    """Measured in M13.1: the left-most valid address among every value, a port removed; a value
    that is not an address leaves the connector's own. A client's X-Forwarded-For never counts."""
    answer = harness.send("connector", "tunnel", through_the_tunnel(*headers))
    assert forwarded_for(answer) == [visitor]


@pytest.mark.parametrize("visitor", ["neighbour", "edge", "ingress"])
@pytest.mark.parametrize("mode", ["tunnel", "files", "default"])
def test_nobody_else_is_believed(harness: Harness, visitor: str, mode: str) -> None:
    """Another container of the tunnel network, one of web's network and one of Caddy's way in:
    in every mode their own address is the visitor, whatever they claim."""
    request = to_the_site(mode, ("CF-Connecting-IP", VISITOR), ("X-Forwarded-For", VISITOR))
    answer = harness.send(visitor, mode, request)
    assert forwarded_for(answer) == [harness.visitors[visitor].address]


@pytest.mark.parametrize("mode", ["files", "default"])
def test_without_the_tunnel_mode_the_connectors_address_is_nobody_special(
    harness: Harness, mode: str
) -> None:
    request = to_the_site(mode, ("CF-Connecting-IP", VISITOR))
    assert forwarded_for(harness.send("connector", mode, request)) == [TRUSTED]


@pytest.mark.parametrize("mode", list(MODES))
def test_a_connection_from_the_host_is_never_believed(harness: Harness, mode: str) -> None:
    """Through the published port: under a rootless daemon that is 10.0.2.2, every local process
    (ADR-0034, rejected alternative); under a root daemon the network's gateway."""
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    # A name is sent as the server name: Caddy's own CA answers only that (no default_sni).
    host = "127.0.0.1" if MODES[mode]["APP_DOMAIN"] == ADDRESS else MODES[mode]["APP_DOMAIN"]
    connection = http.client.HTTPSConnection(host, harness.ports[mode], timeout=15, context=context)
    try:
        connection.request(
            "GET",
            "/",
            headers={"Host": MODES[mode]["APP_DOMAIN"], "CF-Connecting-IP": VISITOR},
        )
        response = connection.getresponse()
        received = json.loads(response.read())["headers"]
    finally:
        connection.close()
    assert received["x-forwarded-for"] != [VISITOR]
    assert "cf-connecting-ip" not in received


# --- what web receives -------------------------------------------------------------------------


@pytest.mark.parametrize("visitor", ["connector", "neighbour", "ingress"])
@pytest.mark.parametrize("mode", list(MODES))
def test_cf_connecting_ip_never_reaches_web(harness: Harness, visitor: str, mode: str) -> None:
    request = to_the_site(mode, ("CF-Connecting-IP", VISITOR))
    assert "cf-connecting-ip" not in harness.send(visitor, mode, request).echoed()


def test_the_connectors_scheme_and_host_are_not_taken(harness: Harness) -> None:
    """From a proxy it believes, Caddy would keep them (measured in M13.3); Django reads the
    scheme to decide whether the request is secure."""
    request = through_the_tunnel(
        ("CF-Connecting-IP", VISITOR),
        ("X-Forwarded-Proto", "http"),
        ("X-Forwarded-Host", "evil.example"),
    )
    received = harness.send("connector", "tunnel", request).echoed()
    assert received["x-forwarded-proto"] == ["https"]
    assert "x-forwarded-host" not in received


def test_without_the_tunnel_caddys_own_scheme_and_host_go_on(harness: Harness) -> None:
    request = to_the_site("default", ("X-Forwarded-Proto", "http"), ("X-Forwarded-Host", "evil"))
    received = harness.send("connector", "default", request).echoed()
    assert received["x-forwarded-proto"] == ["https"]
    assert received["x-forwarded-host"] == ["localhost"]


def test_access_s_token_and_email_reach_web_and_never_caddys_log(harness: Harness) -> None:
    request = through_the_tunnel(
        ("CF-Connecting-IP", VISITOR),
        ("Cf-Access-Jwt-Assertion", JWT),
        ("Cf-Access-Authenticated-User-Email", ACCESS_EMAIL),
    )
    echoed = harness.send("connector", "tunnel", request).echoed()
    assert echoed["cf-access-jwt-assertion"] == [JWT]
    assert echoed["cf-access-authenticated-user-email"] == [ACCESS_EMAIL]
    log = harness.log("tunnel")
    assert access_log(log), "Caddy logged no request"
    assert "SENTINEL-ACCESS-TOKEN" not in log
    assert ACCESS_EMAIL not in log


def test_caddys_log_names_the_visitor_it_believed(harness: Harness) -> None:
    marker = unique("/whom")
    claim = ("CF-Connecting-IP", VISITOR)
    harness.send("connector", "tunnel", through_the_tunnel(claim, path=marker))
    harness.send("neighbour", "tunnel", through_the_tunnel(claim, path=marker))
    entries = [
        entry["request"]
        for entry in access_log(harness.log("tunnel"))
        if entry["request"]["uri"].startswith(marker)
    ]
    seen = {(entry["remote_ip"], entry["client_ip"]) for entry in entries}
    neighbour = harness.visitors["neighbour"].address
    assert seen == {(TRUSTED, VISITOR), (neighbour, neighbour)}


# --- what Cloudflare may do with a page --------------------------------------------------------


def test_the_tunnel_mode_forbids_rewriting_and_still_compresses(harness: Harness) -> None:
    answer = harness.send("connector", "tunnel", through_the_tunnel(("CF-Connecting-IP", VISITOR)))
    assert answer.headers_named("Cache-Control") == ["no-store, private", "no-transform"]
    assert answer.header("Content-Encoding") == "gzip"


@pytest.mark.parametrize("mode", ["files", "default"])
def test_other_modes_leave_the_pages_as_they_were(harness: Harness, mode: str) -> None:
    answer = harness.send("ingress", mode, to_the_site(mode))
    assert answer.headers_named("Cache-Control") == ["no-store, private"]
    assert answer.header("Content-Encoding") == "gzip"


# --- the certificate from files ----------------------------------------------------------------


@pytest.mark.parametrize("mode", ["tunnel", "files"])
@pytest.mark.parametrize("sni", [None, EXTRA], ids=["no server name", "the extra host"])
def test_the_files_certificate_is_served(harness: Harness, mode: str, sni: str | None) -> None:
    """A browser on an address sends no server name: default_sni gives it the file's certificate
    (verified against the test CA), as the tunnel's name does."""
    answer = harness.send("ingress", mode, Request(host=sni or ADDRESS, sni=sni))
    assert answer.certificate == harness.certificate
    assert set(answer.names) == {ADDRESS, EXTRA}


@pytest.mark.parametrize("mode", ["tunnel", "files"])
def test_files_mode_never_asks_acme(harness: Harness, mode: str) -> None:
    lowered = harness.log(mode).lower()
    for trace in ("acme", "obtaining certificate", "certificate obtained", "trying to solve"):
        assert trace not in lowered, trace


def test_another_name_gets_no_certificate(harness: Harness) -> None:
    with pytest.raises(AssertionError, match="alert"):
        harness.send("ingress", "files", Request(host="other.example.org", sni="other.example.org"))
