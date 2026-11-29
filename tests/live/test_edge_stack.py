"""The tunnel mode in front of the running stack's Django (ADR-0034, M13.4).

A second Caddy of the stack, started with ``docker compose run`` (the stack's own service: its
image, files, environment and networks), in the pilot's shape: ``EDGE_TLS=files``,
``EDGE_PROXY=cloudflare``, the host's address as ``APP_DOMAIN`` and ``localhost``, which the
stack's Django answers, as ``EDGE_EXTRA_HOST``. A visitor at ``EDGE_TUNNEL_ADDRESS`` on the stack's
``tunnel`` network stands for ``cloudflared``, which CI cannot run for real (H13.6 checks the
real tunnel). What Django believed is read back from ``gmat.security``: a failed sign-in records
the client address that the rate limits, the audit and the session list read too
(``apps.core.http.client_ip``). The stack's own Caddy stays as it is; ``tls/`` holds the test
certificate only while this module runs, and a certificate already there is never replaced.
"""

import http.client
import ipaddress
import json
import re
import shutil
import ssl
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import pytest

from tests.edge_certificates import write_edge_files
from tests.live.conftest import Stack
from tests.live.edge import Answer, Request, Visitor, docker, require_docker, unique

pytestmark = pytest.mark.live

ADDRESS = "192.0.2.10"  # the host's LAN address: APP_DOMAIN
HOST = "localhost"  # EDGE_EXTRA_HOST here: the name the stack's Django answers
CSRF_FIELD = re.compile(r'name="csrfmiddlewaretoken"\s+value="([^"]+)"')


@dataclass
class Tunnel:
    stack: Stack
    caddy: str
    port: int
    published: int
    visitors: dict[str, Visitor]
    addresses: dict[str, str]  # the second Caddy's address on each visitor's network
    connector: str

    def send(self, visitor: str, request: Request) -> Answer:
        if visitor == "host":
            return self.from_the_host(request)
        return self.visitors[visitor].send(self.addresses[visitor], request, port=self.port)

    def from_the_host(self, request: Request) -> Answer:
        """Through the port the second Caddy publishes on the host's loopback."""
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        connection = http.client.HTTPSConnection(HOST, self.published, timeout=15, context=context)
        try:
            connection.putrequest(request.method, request.path, skip_host=True)
            connection.putheader("Host", request.host)
            for key, value in request.headers:
                connection.putheader(key, value)
            body = request.body.encode()
            if body:
                connection.putheader("Content-Length", str(len(body)))
            connection.endheaders(body or None)
            response = connection.getresponse()
            text = response.read().decode("utf-8", "replace")
            return Answer(response.status, response.getheaders(), text, [], "")
        finally:
            connection.close()

    def log(self) -> str:
        return docker("logs", self.caddy)

    def origin(self) -> str:
        return f"https://{HOST}:{self.port}"


def _config(stack: Stack) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(stack.compose("config", "--format", "json").stdout)
    return loaded


def _own_test_files(stack: Stack, source: Path) -> Path:
    """The test certificate in the stack's tls/, which compose mounts; never over a real one."""
    tls = stack.compose_dir / "tls"
    if not tls.is_dir():
        pytest.fail("tls/ is missing: run bash init.sh (M13.3)")
    for name in ("cert.pem", "key.pem"):
        if (tls / name).exists() or (tls / name).is_symlink():
            pytest.fail(f"tls/{name} is there already: these tests never replace it")
    for name in ("cert.pem", "key.pem"):
        shutil.copyfile(source / "tls" / name, tls / name)
    (tls / "cert.pem").chmod(0o644)
    # The containers' uid reads it whatever this account's uid is (a CI runner is not 1000).
    (tls / "key.pem").chmod(0o444)
    return tls


def _visitors(config: dict[str, Any], ca: Path) -> tuple[dict[str, Visitor], str]:
    tunnel = config["networks"]["tunnel"]
    subnet = ipaddress.ip_network(tunnel["ipam"]["config"][0]["subnet"])
    connector = config["services"]["caddy"]["environment"]["EDGE_TUNNEL_ADDRESS"]
    image = config["services"]["web"]["image"]
    visitors = {
        "connector": Visitor(tunnel["name"], connector, ca, image),
        # Inside the subnet, outside the dynamic range Docker gives Caddy its address from.
        "neighbour": Visitor(tunnel["name"], str(subnet.broadcast_address - 4), ca, image),
        "ingress": Visitor(config["networks"]["ingress"]["name"], None, ca, image),
    }
    return visitors, connector


def _start(stack: Stack, port: int) -> tuple[str, int]:
    name = unique("gmat-edge-caddy")
    stack.compose(
        "run", "-d", "--rm", "--no-deps", "--name", name, "--publish", f"127.0.0.1::{port}",
        "-e", "EDGE_TLS=files", "-e", "EDGE_PROXY=cloudflare", "-e", f"APP_DOMAIN={ADDRESS}",
        "-e", f"EDGE_EXTRA_HOST={HOST}", "caddy",
    )  # fmt: skip
    published = docker("port", name, f"{port}/tcp").splitlines()[0]
    return name, int(published.rsplit(":", 1)[1])


def _address_on(container: str, network: str) -> str:
    template = f'{{{{(index .NetworkSettings.Networks "{network}").IPAddress}}}}'
    return docker("inspect", "-f", template, container).strip()


def _wait(tunnel: Tunnel) -> None:
    for _ in range(60):
        try:
            if tunnel.send("connector", _page("/healthz/")).status == 200:
                return
        except AssertionError:
            pass
        time.sleep(1)
    raise AssertionError(f"the second Caddy never answered:\n{tunnel.log()[-3000:]}")


@pytest.fixture(scope="module")
def tunnel(stack: Stack, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Tunnel]:
    require_docker()
    source = tmp_path_factory.mktemp("edge-stack")
    write_edge_files(source, [ADDRESS, HOST])
    ca = source / "tunnel"
    ca.chmod(0o755)
    (ca / "ca.pem").chmod(0o644)
    config = _config(stack)
    tls = _own_test_files(stack, source)
    port = int(stack.env_value("HTTPS_PORT", "8443"))
    visitors: dict[str, Visitor] = {}
    name = ""
    try:
        visitors, connector = _visitors(config, ca)
        name, published = _start(stack, port)
        networks = {
            "connector": config["networks"]["tunnel"]["name"],
            "neighbour": config["networks"]["tunnel"]["name"],
            "ingress": config["networks"]["ingress"]["name"],
        }
        addresses = {role: _address_on(name, network) for role, network in networks.items()}
        built = Tunnel(stack, name, port, published, visitors, addresses, connector)
        _wait(built)
        stack.reset_rate_limits()
        yield built
    finally:
        stack.reset_rate_limits()
        if name:
            docker("rm", "-f", name, check=False)
        for visitor in visitors.values():
            visitor.remove()
        for file in ("cert.pem", "key.pem"):
            (tls / file).unlink(missing_ok=True)


def _page(path: str, *headers: tuple[str, str]) -> Request:
    """As cloudflared sends it: the tunnel's host name, as the server name too."""
    return Request(path=path, host=HOST, sni=HOST, headers=headers)


def a_visitor() -> str:
    """A documentation address no other test uses: its log line is this test's."""
    return f"198.51.100.{uuid.uuid4().int % 250 + 3}"


def _failed_sign_in(tunnel: Tunnel, visitor: str, *headers: tuple[str, str]) -> None:
    page = tunnel.send(visitor, _page("/accounts/login/", *headers))
    assert page.status == 200, page.body[:300]
    token = CSRF_FIELD.search(page.body)
    cookie = next(v.split(";", 1)[0] for v in page.headers_named("Set-Cookie") if "csrftoken" in v)
    assert token, "the login page carries no CSRF token"
    body = urlencode(
        {"csrfmiddlewaretoken": token[1], "login": f"{uuid.uuid4().hex}@example.org",
         "password": "wrong-password-123"}
    )  # fmt: skip
    form = (
        ("Content-Type", "application/x-www-form-urlencoded"),
        ("Cookie", cookie),
        ("Origin", tunnel.origin()),
        ("Referer", f"{tunnel.origin()}/accounts/login/"),
        *headers,
    )
    request = Request(path="/accounts/login/", host=HOST, headers=form, sni=HOST, method="POST",
                      body=body)  # fmt: skip
    answer = tunnel.send(visitor, request)
    assert answer.status == 200, answer.body[:300]


def _security_events(stack: Stack, event: str) -> list[dict[str, Any]]:
    events = []
    for line in stack.logs("web").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        security = entry.get("security") if isinstance(entry, dict) else None
        if isinstance(security, dict) and security.get("event") == event:
            events.append(security)
    return events


def _recorded(stack: Stack, before: int, seconds: float = 15.0) -> list[str]:
    """The addresses of the failed sign-ins logged after the first ``before`` ones."""
    deadline = time.monotonic() + seconds
    while True:
        found = [str(event.get("ip")) for event in _security_events(stack, "login_failed")]
        if len(found) > before or time.monotonic() > deadline:
            return found[before:]
        time.sleep(1)


# --- whom Django believes ----------------------------------------------------------------------


def test_django_takes_the_visitor_from_the_connector(tunnel: Tunnel) -> None:
    claimed = a_visitor()
    before = len(_security_events(tunnel.stack, "login_failed"))
    _failed_sign_in(tunnel, "connector", ("CF-Connecting-IP", claimed))
    assert _recorded(tunnel.stack, before) == [claimed]


@pytest.mark.parametrize("visitor", ["neighbour", "ingress"])
def test_nobody_else_names_a_visitor_to_django(tunnel: Tunnel, visitor: str) -> None:
    """Another container of the tunnel network and one of Caddy's way in: Django records the
    peer, whatever it claims, in either header."""
    claimed = a_visitor()
    before = len(_security_events(tunnel.stack, "login_failed"))
    claims = (("CF-Connecting-IP", claimed), ("X-Forwarded-For", claimed))
    _failed_sign_in(tunnel, visitor, *claims)
    assert _recorded(tunnel.stack, before) == [tunnel.visitors[visitor].address]


def test_a_connection_from_the_host_names_no_visitor(tunnel: Tunnel) -> None:
    """Through the published port: no process of the host is the connector, whatever it claims
    (under a rootless daemon it arrives as 10.0.2.2, under a root one as a gateway)."""
    claimed = a_visitor()
    before = len(_security_events(tunnel.stack, "login_failed"))
    _failed_sign_in(tunnel, "host", ("CF-Connecting-IP", claimed), ("X-Forwarded-For", claimed))
    recorded = _recorded(tunnel.stack, before)
    assert len(recorded) == 1 and recorded != [claimed], recorded
    assert ipaddress.ip_address(recorded[0]).is_private


# --- what the logs keep --------------------------------------------------------------------------


def test_token_links_on_the_extra_host_stay_redacted(tunnel: Tunnel) -> None:
    """The filters match paths, not hosts: the tunnel's name is redacted like the main one."""
    sentinel = f"SENTINEL{uuid.uuid4().hex}"
    link = f"{sentinel}{'x' * (43 - len(sentinel))}"
    for path in (
        f"/accounts/password/reset/key/Mg-{sentinel}/?token={sentinel}",
        f"/invite/{link}/",
        f"/account/email-change/{link}/?token={sentinel}",
    ):
        tunnel.send("connector", _page(path, ("CF-Connecting-IP", a_visitor())))
    time.sleep(1)
    caddy = tunnel.log().replace("\\/", "/")
    assert "/accounts/password/reset/key/REDACTED" in caddy
    assert "/invite/REDACTED" in caddy
    assert sentinel not in caddy
    assert sentinel not in tunnel.stack.logs("web")


def test_access_s_token_and_email_stay_out_of_every_log(tunnel: Tunnel) -> None:
    jwt = f"eyJhbGciOiJSUzI1NiJ9.SENTINEL{uuid.uuid4().hex}.c2ln"
    email = f"sentinel-{uuid.uuid4().hex}@example.org"
    answer = tunnel.send(
        "connector",
        _page(
            "/accounts/login/",
            ("Cf-Access-Jwt-Assertion", jwt),
            ("Cf-Access-Authenticated-User-Email", email),
        ),
    )
    assert answer.status == 200
    time.sleep(1)
    for sentinel in (jwt, email):
        assert sentinel not in tunnel.log()
        assert sentinel not in tunnel.stack.logs("web")


# --- what Cloudflare may do with a page ---------------------------------------------------------


def test_a_page_forbids_rewriting_and_is_still_compressed(tunnel: Tunnel) -> None:
    answer = tunnel.send("connector", _page("/accounts/login/", ("CF-Connecting-IP", a_visitor())))
    assert answer.status == 200
    control = answer.headers_named("Cache-Control")
    assert "no-transform" in control
    assert any("no-store" in value for value in control), control
    assert answer.header("Content-Encoding") == "gzip"


# --- the tunnel network ---------------------------------------------------------------------------


def test_the_tunnel_network_reaches_caddy_and_nothing_else(tunnel: Tunnel) -> None:
    """Where cloudflared runs: Caddy, and neither web, the database nor the other services."""
    connector = tunnel.visitors["connector"]
    assert connector.connects("caddy", tunnel.port)
    for service, port in (("web", 8000), ("db", 5432), ("decoder", 8000), ("mailpit", 1025)):
        assert not connector.connects(service, port), service
