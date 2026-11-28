# Tests run in parallel

CI runs this suite under pytest-xdist in four shards at once (ADR-0025, `docs/adr/0025-ci-test-shards.md`). Every test you write or change keeps these rules; the guard tests named below fail when one is broken, and their message names this ADR.

- **Wall-clock time → `serial`.** A test that depends on timing (a thread's head start, a sleep while another holds locks, a time budget, an elapsed time it asserts) is marked `serial`: in `tests/integration` the whole module (`pytestmark = [pytest.mark.integration, pytest.mark.serial, …]`), elsewhere the test (`@pytest.mark.serial`). Guard: `tests/unit/test_serial_marker.py`. It reads the source (`sleep`, `perf_counter`, `monotonic` of `time`), so a dependency it cannot see is yours to mark.
- **Same ids in every process.** A parametrized value made at import time (`timezone.now()`, `uuid7()`, anything random) gets explicit `ids=`; otherwise the workers collect different tests and the run stops.
- **Nothing shared between workers.** Each worker has its own test database (`test_gmat_gw<n>`); a port, a path or a file outside `tmp_path` is not. The catalogs are compiled before the run, so the i18n fixture never writes a `.mo` file under xdist.
- **Transactional tests run last.** A `transaction=True` test empties every table when it ends, seeded rows included; pytest-django runs those tests after the others, and `--dist load` keeps that order on each worker. Never use `--dist worksteal`, never reorder tests, and never let a test rely on running after a transactional one.
- **Where a new test runs.** A new directory under `tests/` lands in the `unit` shard by itself. To move one into `access-integration`, add its path to that shard's list and to `unit`'s `--ignore` list in `.github/workflows/ci.yaml`; `tests/unit/config/test_workflows.py` fails if only one side changes.
- **Locally:** plain `uv run pytest` runs everything in one process. The command that matches CI is in the root `CLAUDE.md` (Commands).

## Layout of the tests

- Directories `unit`, `access`, `integration`, `live`, `e2e` (its own `tests/e2e/CLAUDE.md`), `rehearsal`.
- `unit/docker/conftest.py` runs the host scripts for real against fake `docker`, `cosign`, `curl`, `getent` and `nsenter`, logging each call with the state of both gates; what the real tools print (`cosign version` 2.x and 3.x, RootlessKit's `/v1/info` and command line with each port driver) is copied in `unit/docker/fixtures/` (M12.3), the source of each in the conftest's docstring; `World.rootless()` (M12.2) makes the fake a rootless daemon: a fake `/proc` and subordinate ids (the copy of `ops/common.sh` is pointed at them), and `backups/` closed to the test account except while the fake `nsenter` runs a command, so a script that reaches it without the helper fails; `rehearsal` (M8.4) runs them against real containers: a throwaway copy of the compose directory, a local registry with vN, vN+1 and broken releases built from the checkout, a stand-in for GitHub's API and a `cosign` on PATH that knows what was "signed" or runs the real one to prove a refusal, a restic REST server pair
- `live` runs against a started stack, except the edge's tests (M13.4, ADR-0034), which need `docker` and the application image (`LIVE_APP_IMAGE`) but no stack: `test_edge_config.py` (`caddy adapt` and `caddy validate` of the pinned image, every combination of modes and what Caddy refuses) and `test_edge_modes.py` (a Caddy per mode in front of an echo upstream, with visitor containers at chosen addresses: the connector's, the tunnel network's others, `edge`, `ingress`, the host); `test_edge_stack.py` starts a second Caddy of the stack in the tunnel mode (`docker compose run`, the test certificate in `tls/` only while it runs, never over one that is there) and reads what Django believed from `gmat.security`; tools in `tests/live/edge.py`; `access` is the acceptance matrix, harness in `tests/access/matrix.py`, and `test_project_receiving_writes.py` (M9.3: real receipts posted as every actor at each project position and organization state, the grant changed between page and submit and before a replay, forged places and fields)
- Shared helpers: `tests/support.py`
- the A/B/C fixture (with the sentinel supplier), people, sentinels, the sentinel purchase order (`build_sentinel_order`: price and other-project quantity) and `client_for` in `tests/org.py`
- purchase orders written with the ORM in `tests/orders.py`
- receipts posted through the service with `receive` in `tests/unit/receiving/conftest.py`
- a parent of each type, upload files and `attach` (the three phases through the services) in `tests/unit/attachments/conftest.py`
- the volume dataset of M7d.4 (`build_volume`, about 270k rows in 30 s, rolled back at the end of the module) in `tests/volume.py`
- `tests/clamd.py`: a fake `clamd` on a unix socket; the real one is in `tests/live`
- the ledger checks: `tests/invariants.py` (an independent re-derivation of R, P, Q, D from the rows, compared with the app's; `violations(ctx)` for I1-I13, C4-C10 and the automatic transitions of §4.9; `Watch` for what needs the state before a step: refusals write nothing, I11, C5 and C10), `tests/ledger_world.py` (four approved requests of three projects bought by A-MAD), the state machine `tests/integration/test_ledger_machine.py` and the checker's own test `tests/integration/test_invariant_checker.py`
- import-file helpers in `tests/imports.py`
- certificates for the edge's `files` mode (a private CA, a site certificate, its key 0400, the tunnel's CA pool) in `tests/edge_certificates.py` (M13.3)
- tokens read back from queued mail in `tests/tokens.py`
- a fake SMTP server in `tests/smtp.py`, outbox helpers in `tests/outbox.py` (`FakeOrders`, `no_dispatch_source` for bare-outbox tests, `make_dispatch`, `start_worker`)
- tests queue mail in the outbox and the worker's mailer is locmem
- Rehearsal: `REHEARSAL_REQUIRED=1 uv run pytest tests/rehearsal -m rehearsal -s` runs `deploy.sh`, `recover.sh`, the drill and the offsite rules against real containers in throwaway projects; about 20 minutes, about 3 GB free at its peak; `REHEARSAL_KEEP=1` leaves them, `REHEARSAL_DIR` chooses where. Skips without `REHEARSAL_REQUIRED=1`. It runs under the root daemon or, with `DOCKER_HOST` set to its socket, a rootless one set up as `vps-setup.md` §4.1 says (M12.5): it tells them apart as the scripts do, and reaches what the containers own (the offsite directory, a dump in `backups/`, its own leftovers) in that daemon's user namespace (`as_daemon`).

## Commands

```bash
LEDGER_MACHINE_EXAMPLES=300 LEDGER_MACHINE_STEPS=50 uv run pytest tests/integration/test_ledger_machine.py   # M8.1: a deeper run of the ledger state machine (CI: 20 examples of up to 30 steps, derandomized)
REHEARSAL_REQUIRED=1 uv run pytest tests/rehearsal -m rehearsal -s   # M8.4: deploy.sh, recover.sh, the drill and the offsite rules against real containers (about 21 min; tests/CLAUDE.md)
```
