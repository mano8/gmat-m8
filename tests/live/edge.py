"""Tools for the edge's live tests (ADR-0034, M13.4): Caddy's pinned image, visitors at chosen
addresses, and what they see.

A visitor is a container of the application image (it has Python) at a fixed address on a
network, which sends one HTTPS request to a Caddy by its address, with whatever headers a test
gives, repeated ones included, and with or without a server name. It checks the certificate
against the test CA and reports the status, the headers, the decoded body and the certificate.
"""

import json
import os
import re
import shutil
import subprocess
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
STACK = ROOT / "docker_compose" / "gmat_m8"
CADDY = STACK / "caddy"

# What compose gives Caddy without the edge keys: the base file, and the production overlay's.
LOCAL = {
    "APP_DOMAIN": "localhost",
    "HTTP_PORT": "8080",
    "HTTPS_PORT": "8443",
    "HTTPS_PORT_SUFFIX": ":8443",
    "ALT_SVC_PORT": "8443",
    "HTTP_PROTOCOLS": "h1 h2",
    "DJANGO_ADMIN_ENABLED": "false",
    "ADMIN_URL_PATH": "admin",
    "ADMIN_ALLOWED_CIDRS": "0.0.0.0/0 ::/0",
}
PRODUCTION = {
    **LOCAL,
    "APP_DOMAIN": "gmat.example.org",
    "ACME_EMAIL": "ops@example.org",
    "HTTPS_PORT_SUFFIX": "",
    "ALT_SVC_PORT": "443",
    "HTTP_PROTOCOLS": "h1 h2 h3",
    "DJANGO_ADMIN_ENABLED": "true",
    "ADMIN_ALLOWED_CIDRS": "203.0.113.0/24",
}

# Runs inside a visitor: one request on a fresh TLS connection, sent as written.
PROBE = r"""
import gzip, hashlib, http.client, json, socket, ssl, sys
args = json.loads(sys.argv[1])
context = ssl.create_default_context(cafile="/ca/ca.pem")
context.check_hostname = False
if not args["verify"]:
    context.verify_mode = ssl.CERT_NONE
connection = socket.create_connection((args["address"], args["port"]), timeout=15)
tls = context.wrap_socket(connection, server_hostname=args["sni"])
certificate = tls.getpeercert() or {}
lines = [f"{args['method']} {args['path']} HTTP/1.1", f"Host: {args['host']}",
         "Connection: close", "Accept-Encoding: gzip"]
lines += [f"{key}: {value}" for key, value in args["headers"]]
body = args["body"].encode()
if body:
    lines.append(f"Content-Length: {len(body)}")
tls.sendall(("\r\n".join(lines) + "\r\n\r\n").encode() + body)
response = http.client.HTTPResponse(tls)
response.begin()
data = response.read()
if response.getheader("Content-Encoding") == "gzip":
    data = gzip.decompress(data)
print(json.dumps({
    "status": response.status,
    "headers": response.getheaders(),
    "body": data.decode("utf-8", "replace"),
    "names": [value for kind, value in certificate.get("subjectAltName", ())],
    "certificate": hashlib.sha256(tls.getpeercert(binary_form=True)).hexdigest(),
}))
"""


@dataclass(frozen=True)
class Answer:
    status: int
    headers: list[tuple[str, str]]
    body: str
    names: list[str]
    certificate: str

    def header(self, name: str) -> str | None:
        values = self.headers_named(name)
        return values[0] if values else None

    def headers_named(self, name: str) -> list[str]:
        return [value for key, value in self.headers if key.lower() == name.lower()]

    def echoed(self) -> dict[str, list[str]]:
        """What the echo upstream received, header names in lower case."""
        received: dict[str, list[str]] = json.loads(self.body)["headers"]
        return received


@dataclass(frozen=True)
class Request:
    """What a visitor sends; ``sni`` None sends no server name (as a browser for an address)."""

    path: str = "/"
    host: str = "localhost"
    headers: Sequence[tuple[str, str]] = ()
    sni: str | None = None
    method: str = "GET"
    body: str = ""
    verify: bool = True


def docker(*args: str, check: bool = True, timeout: float = 120.0) -> str:
    result = subprocess.run(  # noqa: S603 (fixed docker invocation, test input only)
        ["docker", *args],  # noqa: S607 (docker from PATH, as the scripts use it)
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if check and result.returncode != 0:
        raise AssertionError(f"docker {' '.join(args)} failed:\n{result.stdout}\n{result.stderr}")
    return result.stdout


def require_docker() -> None:
    answered = shutil.which("docker") and subprocess.run(
        ["docker", "info"],  # noqa: S607 (docker from PATH, as the scripts use it)
        capture_output=True,
        check=False,
    )
    if answered and answered.returncode == 0:
        return
    if os.environ.get("LIVE_REQUIRED") == "1":
        pytest.fail("docker does not answer")
    pytest.skip("docker does not answer")


def caddy_image() -> str:
    text = (STACK / "docker-compose.yml").read_text(encoding="utf-8")
    found = re.search(r"^  caddy:\n(?:    .*\n)*?    image: (\S+)$", text, re.M)
    assert found, "the compose file names no Caddy image"
    return found[1]


def app_image() -> str:
    """The application image the stack runs (built locally, as compose-smoke does)."""
    image = os.environ.get("LIVE_APP_IMAGE", "gmat-m8:local")
    if not docker("image", "ls", "-q", image).strip():
        if os.environ.get("LIVE_REQUIRED") == "1":
            pytest.fail(f"the application image {image} is not here (LIVE_APP_IMAGE)")
        pytest.skip(f"the application image {image} is not here (LIVE_APP_IMAGE)")
    return image


def unique(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


class Visitor:
    """A container that waits at one address and sends what a test asks."""

    def __init__(self, network: str, address: str | None, ca: Path, image: str) -> None:
        self.name = unique("gmat-edge-visitor")
        placement = ["--network", network] + (["--ip", address] if address else [])
        docker(
            "run", "-d", "--rm", "--name", self.name, *placement,
            "--user", "1000:1000", "--read-only", "--cap-drop", "ALL",
            "-v", f"{ca}:/ca:ro", "--entrypoint", "python", image,
            "-c", "import time; time.sleep(3600)",
        )  # fmt: skip
        self.address = address or self.inspect_address(network)

    def inspect_address(self, network: str) -> str:
        template = f'{{{{(index .NetworkSettings.Networks "{network}").IPAddress}}}}'
        return docker("inspect", "-f", template, self.name).strip()

    def send(self, address: str, request: Request, port: int = 8443) -> Answer:
        arguments = {
            "address": address,
            "port": port,
            "path": request.path,
            "host": request.host,
            "headers": list(request.headers),
            "sni": request.sni,
            "method": request.method,
            "body": request.body,
            "verify": request.verify,
        }
        output = docker("exec", self.name, "python", "-c", PROBE, json.dumps(arguments))
        return Answer(**json.loads(output))

    def connects(self, host: str, port: int) -> bool:
        probe = f"import socket; socket.create_connection(({host!r}, {port}), timeout=3)"
        result = subprocess.run(  # noqa: S603 (fixed docker invocation, test input only)
            ["docker", "exec", self.name, "python", "-c", probe],  # noqa: S607
            capture_output=True,
            check=False,
            timeout=30,
        )
        return result.returncode == 0

    def remove(self) -> None:
        docker("rm", "-f", self.name, check=False)


def access_log(lines: str) -> list[dict[str, Any]]:
    """Caddy's access log entries among its output."""
    entries = []
    for line in lines.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and str(entry.get("logger", "")).startswith("http.log.access"):
            entries.append(entry)
    return entries
