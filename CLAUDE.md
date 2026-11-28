# gmat-m8

Materials app for any company, or group of companies with branches, that buys for its projects and worksites: technicians request materials for worksites, managers approve, purchasing orders from suppliers, goods are received at a warehouse or on site and handed over. Modular Django monolith (Django 6.1 + HTMX + PostgreSQL 18), Docker Compose on one VPS.

## These instructions

This file holds the rules that hold everywhere; it is read at the start of every session and every sub-agent, so it stays small. The detail lives next to the code, in a `CLAUDE.md` per directory:

| File | What it holds |
| --- | --- |
| `apps/<app>/CLAUDE.md`, one per app of the Layout | the app's modules, services, selectors, URLs, screens and commands, and the full text of the rules it implements |
| `templates/CLAUDE.md` | the component library and the template rules, the style guide |
| `tests/CLAUDE.md` | how tests run in parallel (ADR-0025), the shared helpers, the rehearsal and the deeper ledger run |
| `tests/e2e/CLAUDE.md` | the browser layer: one-time setup, variables, drivers, flows |
| `docker_compose/CLAUDE.md` | the stack, its containers, backups, deploys and restores, the host commands |
| `docker/CLAUDE.md` | the images (their rules are in `docker_compose/CLAUDE.md`) |

- **Read the `CLAUDE.md` of every directory you change before changing it.** Claude Code adds one by itself only when its file tools open a file of that directory; a file read through the shell (`cat`, `grep`), a sub-agent that never opens one there, or another tool leaves it out.
- A rule summarised here names the file that holds its full text: the summary binds, the full text says how.
- A detail of one directory goes in its file, never here; keep each file current in the PR that changes what it describes. `tests/unit/config/test_instructions.py` keeps this map true.

## Source of truth

- **Plans:** markdown files in `.plans/todo/`; there can be several. Work from the plan the maintainer names; "plan §n" in this file means a section of that plan. Plans are local and git-ignored (missing in clones, CI and cloud sessions). If the named plan is missing, or none is named and the choice is unclear, stop and ask; never work from memory of a plan. Before a phase, read the plan's working rules, the phase's step cards and the sections they list.
- **Decisions:** the plan's decisions and answered questions; committed ones live in `docs/adr/` (from M1.1 on), and an ADR wins over any plan. **Keep them true (ADR-0026):** each ADR names the files it governs (`- **Governs:**`); a change that alters, extends or contradicts a recorded decision updates or supersedes its ADR in the same PR, a new decision gets a new ADR, and every PR touching a governed file names each such ADR in its `## ADRs` section ("updated" or "checked, still holds because …"). `python scripts/check_adr_alignment.py which <path>` lists them; the edit hook and the `adr-alignment` check enforce it. For a question still open, use its working assumption and say so in the PR. Do not invent business rules.
- Keep these instructions current when commands, layout or rules change, each in the file *These instructions* gives it.

## Git, PRs, releases

- **One phase = one branch = one PR** (M1, M2, …). Branch: `git switch --no-track -c m<phase>-<slug> origin/main` (e.g. `m2-org-access`). Human steps (`H*`) are skipped. Commit per step with Conventional Commits + step id: `feat(access): resolve dependent branch scope [M2.3]`. Never `--no-verify`.
- **Release ordering (plan §0.2):** a step that publishes or releases (M1.7 `docker-publish.yaml`) never shares a PR with the code it builds. Open and merge the preceding PR first (M1: PR 1 = M1.1–M1.6 on `m1-foundation`), then cut `m1-release` from the updated `origin/main` for M1.7 in its own PR. Nothing is tagged, released or published before both are merged and H1.8 is done.
- Agents use the configured owner account (`gh`/git): commit, `git push -u origin <branch>`, open the PR with `gh pr create --repo mano8/gmat-m8 --head <branch> --draft`, answer reviews.
- **Never:** merge or approve a PR; push to `main` or force-push; create tags or GitHub Releases (`v*` tags publish images); run `gh workflow run` or `docker-publish`; deploy or touch production data; change repo settings, rulesets, secrets or tokens. GitHub will not stop the owner account, so these rules and `.claude/settings.json` are the guard.
- **No attribution:** no `Co-Authored-By` lines, no "Generated with" footers and no AI tool or model names in commits, PR titles, descriptions or comments.
- When a step's job is done (implemented with tests, committed, pushed, local gates green), tick its box in the plan's TODO list and note anything only the phase PR can settle. Mark the PR ready only when CI is green and every step's review gate (R1/R2/R3, see the plan's review legend) has run and been addressed. Then append `· PR #n` to each of the phase's step lines. The human merges the PR at the end of the phase.
- **Merge method: merge commit, never squash or rebase** (Dependabot PRs too). `main` keeps every step commit (`git log --first-parent main` gives one line per PR) and `git branch --merged origin/main` stays reliable for cleaning up branches. Branches merged before this rule were squashed: git cannot tell they are merged, so check the PR before deleting one.
- Never stage `.plans/` or `.dev_docs/` (the maintainer's local notes, git-ignored) or use `git add -f`. Never commit secrets or real env files (`.env`, `*.env`, backups, keys); only `*.example` templates.
- Workflows: never `pull_request_target` or `workflow_run`, never a PR check that needs a secret (`coverage-upload` is the one job that reads repository secrets, `CODECOV_TOKEN` and `CODACY_PROJECT_TOKEN`: not required, runs none of the project's code, skips a service it has no token for), never `on.paths` on a required workflow (scope job + always-running gate job, plan §8.4). Flag any `.github/workflows/` change for explicit review.

## Architecture invariants

**Layers.** Views read via `selectors.py` and write via `services.py`, never models directly. Services never import views, forms or the request; they take a **principal** (`SessionPrincipal`, `TokenPrincipal` one operation, `SystemPrincipal` worker without business capability, `OperatorPrincipal` for commands with `--operator <email>`) and check capabilities themselves. Only allowlisted modules construct non-session principals.

**Access** (`apps/access`, plan §3):

- Scoped models only via `visible_to(ctx, capability)` or selectors; no bare `Model.objects` in views, forms, template tags; form choice querysets come from selectors.
- Capabilities from `ROLE_CAPABILITIES`, never mixed across memberships: `ctx.scope_for(capability)`.
- Roles: `GROUP_ADMIN`, `MATERIAL_MANAGER`, `ENGINEER` (privileged, branch-level; above every role but `GROUP_ADMIN`, with every material-manager capability; ADR-0014), `WAREHOUSE_OPERATOR`, `TECHNICIAN`, `SITE_MANAGER`, `PARTNER_REQUESTER`. Self-decisions: `SELF_DECIDING_ROLES` decide their own requests through a grant of that role on the request, with session MFA (`authorize_self_decision`); other reviewers only where the procurement branch sets `allow_self_approval`. Full text: `apps/access/CLAUDE.md`.
- Out of scope → **404**; in scope without capability → **403**; unsupported method → **405**.
- Validity is half-open (`valid_from ≤ now < valid_until`, database clock); inactive companies/branches drop out of every scope.
- Never authorize with `is_superuser` (platform operators only); group admins never modify staff/superusers.
- Scope-defining changes (company/branch `is_active`, `managed_by`, project branches/status) lock `AccessState` `FOR UPDATE`, and changes to a user's authority lock that `User` `FOR NO KEY UPDATE`, before `authorize_in_txn`; memberships and assignments are revoked, never deleted. Full text: `apps/access/CLAUDE.md`.
- Views check with `require()` / `@require_capability` / `@mutating` (POST only) or the matching mixins; `{% can %}` only hides UI. Privileged roles need session MFA after `privilege_elevated_at` on every page and in `authorize_in_txn`.
- Every URL **and method** gets rows in `tests/access/test_acceptance_matrix.py`, including redaction and revoked-access cases.
- Project receiving (Q44, ADR-0028): every business role receives at the worksite of a project in its scope; site managers, technicians and partners reach receipts only through their project (`Reach.SITE`), never a branch, warehouse or order; warehouse receiving and `receipt.void` stay with the order's branch. Full text and screens: `apps/receiving/CLAUDE.md`.
- Master data (catalog, units, suppliers) is installation-wide (`InstallationQuerySet`): a grant reaches all of it or none; `supplier.view` only for group admins, material managers, engineers and warehouse operators (the others see a supplier's display name in their receiving projection, ADR-0028). Deactivated, never deleted; a material's `reference` is fixed; units are managed by `org.manage` (ADR-0030). Imports and `seed_demo` call the screens' services as an `OperatorPrincipal`; a file with any error writes nothing. Full text: `apps/catalog/CLAUDE.md`.

**Quantities** (plan §4.5, I1–I12):

- `Decimal(12,3)` quantities, `Decimal(14,4)` prices, never float. Received, pending, draft-reserved, delivered, committed, awaiting-handover, to-purchase and outstanding are **derived**, never stored.
- Transition eligibility uses state-independent predicates only (plan §4.9).
- Pending is a waterfall over open allocations in attribution order, capped by what the line can still receive; draft allocations reserve demand.
- committed = max(D, R) + P + Q ≤ approved. Any change to an input (incl. priority/needed-by) reconciles the whole component: discover, lock L2–L5, verify, apply, fixpoint. Cuts target effective pending. Issuing a draft revalidates.
- Worksite receipts attribute by allocation ceiling; every attribution is capped by A − R (and A − D on site); excess is surplus. R ≤ A and D ≤ A always.
- `allocation.qty` grows only via authorized allocate/increase (rule C5), shrinks only via audited trims ≥ attributed. Receipts split into `ReceiptAttribution` rows.
- Closures record `closed_short_source` (`LINE`/`REQUEST`); request reopen clears only `REQUEST`.
- Composite FK `(material_id, unit_id) → Material(id, unit_id)`; never change a referenced material's unit.

**Writes** (plan §4.7–4.8). Each mutating service, in order: `transaction.atomic()` + `lock_timeout` → `authorize_in_txn(principal, …)` (full check every time, never skipped on unchanged generations) → `IdempotencyRecord` (signed key, 24 h, bound to actor + operation + payload hash; replay re-authorizes; same key + other payload → 409) → locks in canonical order (request headers → request lines → PO headers → their outbox rows → PO lines → receipts → handovers → `StorageQuota` → `DocumentSequence`; header before children; discover → lock → verify) → recompute aggregates → validate invariants and C1–C10 → write → reconcile → `audit.record` + `events.publish`. Retry deadlocks only through the shared wrapper.

- Editing by state: plan §4.4 as amended by ADR-0014. A requester changes material/unit/quantity only in `DRAFT`; `request.edit` holders edit lines in `SUBMITTED` and `APPROVED` within the ledger floors, as revisions against the immutable as-submitted copy (M7b.3); back to `DRAFT` clears decisions. Issued POs change only via audited amendments; snapshots never rewritten.
- Posted receipts/handovers are immutable: void (with reason) and re-enter; a void can reopen documents. `DIRECT_RECEIPT` handovers are voided only through their receipt.
- State changes only via services checked against `ALLOWED_TRANSITIONS`; no FSM library.

**Identifiers.** UUIDv7 primary keys; users see `DocumentSequence` numbers. Audit table is append-only (trigger), and so are a request's as-submitted copies and line revisions (`material_requests.0004`). Apps are `material_requests` and `handovers`.

## Security

- **Browser:** the display preferences are one `__Host-ui` cookie written only by `/ui/preferences/` (no script writes a cookie; allowlisted values, never reflected, never an input to authorization; ADR-0027); strict CSP (no inline script/style/handlers); htmx via `<meta name="htmx-config">` with `historyCacheSize: 0`, CSRF in `hx-headers` on `<body>`; authenticated responses `Cache-Control: no-store, private`; pre-auth pages also `no-store`; a URL that carries a token is `Referrer-Policy: no-referrer` and redirects to a token-less URL (pages with a form stay `same-origin`: `no-referrer` makes browsers send `Origin: null` on POST, which CSRF refuses).
- **Banned** outside the `scripts/check_access_rules.py` allowlist: `|safe`, `mark_safe`, `csrf_exempt` (only the upload entry point), `.raw()`, `.extra()`. Mutating views are POST-only; GET/HEAD never call a service. The script also parses the code for the plan §3.6 guardrails: scoped managers in views/forms/template tags, `is_superuser` outside `apps/access`, a public service that writes without reaching `authorize_in_txn` (a helper that writes for an authorized caller is private, `_name`), a service reached from a non-POST-only view, a plain `ModelAdmin`, token/system/operator principals outside `CONSTRUCTOR_MODULES`, SMTP or `send_mail` outside the outbox worker. Only GET, HEAD and POST reach a view (`AllowedMethodsMiddleware`, 405 otherwise).
- **Admin (ADR-0030):** optional (`DJANGO_ADMIN_ENABLED`, off by default in production) and read-only for every model (`ReadOnlyModelAdmin`, no write path, inline, action or delete; checks `gmat.E005`, `gmat.E024`); administration happens in the app's screens; `createsuperuser` and `changepassword` are disabled. Full text: `apps/core/CLAUDE.md`.
- **People (ADR-0029):** a person is shown by name (`user|person`), never by address; another person's address only to group administrators on the `/org/` people screens and to a managing reviewer for the requester (`user|person_contact`); `tests/access/test_people_addresses.py` reads every URL as each other actor. Full text: `apps/accounts/CLAUDE.md`.
- **Exposure:** prices only with `price.view`; partners never see prices, supplier contact details or others' requests; site managers, technicians and partners get only the receiving projection of their projects (plan §3.4, ADR-0028: the expected-deliveries fields, the supplier's display name, the project's own share; never the whole order, a price, another project's quantity or a handover they cannot view).
- **Sessions:** absolute 12 h privileged / 14 d others, idle 30 min / 2 h, all from env (`apps.accounts.sessions`); a request a page sends by itself must not count as activity (`@session_passive`, on any new poll); anyone signed in lists and ends their own sessions (`OWN_ACCOUNT` in `authorize_in_txn`: no role's capability; session MFA if privileged).
- **HSTS:** opt-in in production, one env switch each (`DJANGO_HSTS_SECONDS`, `_INCLUDE_SUBDOMAINS`, `_PRELOAD`), never automatic; `web` warns at startup while one is off, a deploy check never fails on it (X3).
- **Auth:** django-allauth ≥ 65.20.1 (CI floor), the admin's login too; `__Host-` cookies; reset never logs in, no login-by-code; tokens single use, re-validated under the user-row lock; a changed password or second factor tells its owner; "MFA required" = this session passed MFA; MFA secrets encrypted; rate limits answer 429 when full. Full text: `apps/accounts/CLAUDE.md`.
- **Accounts:** offboarding revokes the user's pending tokens and those they initiated; a token is 32 random bytes, stored hashed, compared in constant time, and never changes an active account's credentials; the first admin only via `manage bootstrap_admin`. Full text: `apps/accounts/CLAUDE.md`.
- **Logging:** no secrets, tokens, passwords or needless personal data; token URLs, query strings, `Referer`, `HX-Current-URL` and Caddy's response `Location` redacted at every layer (sentinel test); security events go to `gmat.security` (`apps.accounts.security_log`: account ids, never an address typed); every line of a request names the signed-in account (`user`). A deviation from a rule is an entry of the exception register in `docs/security.md` (owner, review date ≤ 90 days), accepted in a PR.
- **Attachments** (plan §5, ADR-0015): every operation checked against the parent; admission before the body is read; every file scanned by `clamd` before anything else (no verdict = not stored, 503); images decoded only in the isolated decoder, WebP out; files served only through the authorised download; physical deletion only by the worker's purge. Full text: `apps/attachments/CLAUDE.md`.
- **Email:** never SMTP in a request: business code queues in `EmailOutbox` inside its transaction (`apps.notifications.outbox`) and only the worker sends; recipients stored as user ids, eligibility re-checked at the claim; a flash says *queued*, never *sent*; `AMBIGUOUS` dispatches never auto-resent; security mail sealed with `OUTBOX_ENCRYPTION_KEYS`, wiped after send or expiry; cancelling an order cancels its unsent dispatches in the same transaction; a restore quarantines everything unsettled until a human releases it. `PO_DISPATCH` is `off` (the default), `manual` or `on`, anything else refuses to start. Business notices (ADR-0031, ADR-0032) are filtered per person and channel; security mail and supplier dispatches never are. Full text: `apps/notifications/CLAUDE.md`; the dispatch modes in `apps/purchasing/CLAUDE.md`.
- **Other:** explicit timeout on every outbound call; production settings fail closed and `manage.py check --deploy` has zero warnings.
- **Containers:** non-root, read-only root filesystem, no capability, Caddy included (uid 1000; the one-shot `caddy-perms` is the only root, to give it its volumes, ADR-0034); only Caddy publishes ports; the database is never published and each client has its own network; what parses uploads (`clamd`, `decoder`) has no network and no secret (ADR-0015); the production host runs Docker rootless, nobody in the `docker` group, and the host reaches the containers' files under `backups/` only through the namespace helper (ADR-0033). Full text: `docker_compose/CLAUDE.md`.
- **Edge (ADR-0034, M13):** every edge mode is opt-in and off by default (`EDGE_TLS`, `EDGE_EXTRA_HOST`, `EDGE_PROXY`); a value outside the allowlist stops Caddy, never falls back; Caddy believes no forwarded header except `CF-Connecting-IP` from the `cloudflared` service's one fixed address (never a range, the host's loopback or `X-Forwarded-For`) and writes the `X-Forwarded-For` Django reads; every path of the tunnel's name stays behind Access, no bypass; Cloudflare terminating TLS is exception X16. Full text: `docker_compose/CLAUDE.md`; the operator's side in `docs/runbooks/edge.md`.
- **Backups:** append-only offsite credentials on the VPS, pruning only from the maintainer's machine; dumps exclude sessions and cache; restore drills offline. Full text: `docker_compose/CLAUDE.md`.
- **Deploys and restores:** nothing runs without its signature checked; the VPS holds no token (ADR-0017); after any restore `post-restore-reconcile` runs before the gates open, and what could hand over an account waits for a human (ADR-0016). A new audit action that takes away access or a credential needs a handler in `apps.recovery.replay.HANDLERS`, and a new family of them in `ops/failed-state.sql`. Full text: `docker_compose/CLAUDE.md`.
- **Supply chain:** deps via `pyproject.toml` + `uv.lock`; images and Actions pinned by digest/SHA; Trivy without `--ignore-unfixed`; exceptions in `.trivyignore.yaml` with statement and ≤ 90-day expiry, human-approved.

## Stack

Python 3.14 · Django 6.1 (6.2 LTS = B1) · PostgreSQL 18 + psycopg 3 · htmx **2.x** vendored + django-htmx · Tailwind v4 standalone CLI · Chart.js 4 (UMD, vendored, loaded only on pages that draw a chart), Inter and a Lucide icon subset, all vendored under `static/vendor/` (ADR-0027) · django-allauth (account + mfa + usersessions) · Gunicorn `gthread`, WhiteNoise, Caddy · ClamAV (`clamd` + `freshclam`, x86-64 only, ADR-0015) · Docker Compose, uv; axe-core in the optional `e2e` group only (the accessibility gate, nothing shipped). No Redis, Celery, JS framework, Node tooling or API layer without an approved plan change.

## Commands

Keep current. The Python commands exist since M1.1, the Docker ones since M1.5, the `e2e` one since M8.2.

```bash
uv sync
uv run ruff format . && uv run ruff check .
uv run mypy .
uv run djlint --check templates apps
uv run --with lizard lizard -C 10 -a 8 -w apps config scripts tests   # Codacy's limits: no output for what you wrote or changed
uv run python scripts/check_access_rules.py
uv run python scripts/check_security_floors.py   # uv.lock vs. security floors
uv run python scripts/check_trivyignore.py       # .trivyignore.yaml entries valid and unexpired
uv run python scripts/check_contrast.py          # M8b.1: the design tokens keep WCAG 2.2 AA in both themes (`--table` prints every pair)
uv run python scripts/check_adr_alignment.py check   # ADR records: Governs lines match files, numbering, index (ADR-0026); `which <path>` lists the ADRs that govern a file
python scripts/verify_release.py --repo mano8/gmat-m8 --sha <sha> [--tag vX.Y.Z]   # M1.7 release gate, read-only (needs `gh`); rehearses docker-publish's checks without a tag
python scripts/release_tools.py notes --version X.Y.Z   # CHANGELOG section a release would use (also: manifest, scan-targets, scan-issue)
uv run python manage.py makemigrations --check --dry-run
uv run pytest            # needs PostgreSQL 18; DB_* env, defaults in config/settings/test.py
uv run pytest --cov --cov-report=json:coverage.json && uv run python scripts/check_coverage_gates.py
uv run pytest -n auto -m "not serial" --cov --cov-report= --cov-fail-under=0 && uv run pytest -m serial --cov --cov-append --cov-report=json:coverage.json && uv run python scripts/check_coverage_gates.py   # the same in two passes, as CI does: all but `serial` across the cores (pytest-xdist), then `serial` alone; compile the catalogs first (`manage.py compilemessages`)
uv run python scripts/check_migrations_reversible.py   # scratch database only: migrates to zero and back
E2E_REQUIRED=1 uv run pytest tests/e2e -m e2e   # M8.2: Playwright (Chromium) against a FRESH compose stack (`docker compose down --volumes` first); one-time setup, variables and layout in tests/e2e/CLAUDE.md
uv run python manage.py import_catalog|import_suppliers|import_projects <file.csv|xlsx> --operator <email> [--dry-run]   # M3.3; templates in docs/import-templates/
uv run python manage.py seed_demo --operator <email> [--password …]   # M3.4: dev/test settings only; the A/B/C organization, people, projects, ~200 materials, 5 suppliers
uv run python manage.py styleguide [--theme light|dark]   # M8b.1: every component in each variant to build/styleguide/index.html (dev/test settings only; build the CSS first, templates/CLAUDE.md)

# Compose stack (M1.5); docker_compose/gmat_m8/README.md has the rest. Production runs it on a rootless daemon, nobody in the `docker` group (ADR-0033, docs/runbooks/vps-setup.md §4)
cd docker_compose/gmat_m8 && bash init.sh
docker compose up -d --build --wait                  # https://localhost:8443; .env's COMPOSE_FILE adds Mailpit (local mail sink)
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build
docker compose run --rm web manage bootstrap_admin --email you@example.com --full-name "Your Name" --company-code A   # first GROUP_ADMIN (named, ADR-0029); prints a one-time link
docker compose -f docker-compose.yml -f docker-compose.dev.yml run --rm web manage seed_demo   # arrives with M3
LIVE_REQUIRED=1 uv run pytest -m live               # smoke tests against the running stack (CADDY_READ_BODY_TIMEOUT=5s in .env)
docker build -f docker/app/Dockerfile --target runtime -t gmat-m8:local .   # images alone
```

More commands where they are used: the operator ones in `apps/accounts/CLAUDE.md` (`reset_mfa`, `reencrypt_mfa`) and `apps/recovery/CLAUDE.md` (`outbox_quarantine`, `confirm_account`); the rehearsal and the deeper ledger run in `tests/CLAUDE.md`; the host ones (the worker's pause flag, `deploy.sh`, `recover.sh`, `offsite_prune.py`) in `docker_compose/CLAUDE.md`.

## Layout

`config/` (settings `base`/`dev`/`test`/`prod`/`build`, `env.py` fail-closed helpers (`env_choice` since M14.4), `logging.py` redaction, urls/wsgi/asgi). Settings load only through `config/env.py` helpers; `prod` refuses to start on a missing or placeholder value. Test DB defaults are seeded in `config/settings/test.py` (pytest-django imports settings before any conftest). Mail is configured with Django 6.1's `MAILERS`, not `EMAIL_BACKEND`; absolute links in email use `PUBLIC_BASE_URL` (production: the first `DJANGO_CSRF_TRUSTED_ORIGINS` entry).

`apps/<app>/`, each with its own `CLAUDE.md` (its modules, services, selectors, URLs and screens; read it before changing the app):

- `core`: the shared base: `BaseModel`, locking (L0-L9, `LockOrder`, `run_in_transaction`), idempotency, `sequences`, `events`, `forms`, `responses` and `dialogs` (the dialog contract), `listing` (lists, sections and cursors), `preferences` (the `__Host-ui` cookie), `navigation` (the menu), `stats`, `tabular`/`imports`, `seed_demo`, the read-only admin base, `migration_ops` (composite FKs).
- `access`: roles and capabilities (`ROLE_CAPABILITIES`), `AccessContext`, scopes (`visible_to`, `InstallationQuerySet`), principals (`CONSTRUCTOR_MODULES`), `authorize_in_txn`, `policy`, the view mixins and `{% can %}`.
- `accounts`: users, invitations, email changes, allauth and MFA adapters, sessions (lifetime, idle, one's own), `security_log`, `bootstrap_admin`, `reset_mfa`, `reencrypt_mfa`.
- `audit`: the append-only `AuditEvent`, `recorder.record()` and the viewer under `/audit/`.
- `organizations`: companies, joint ventures, branches, memberships, and the administration screens under `/org/` (people, structure, the deactivation previews).
- `projects`: projects, assignments, their screens under `/projects/`, `import_projects`, the change of procurement branch.
- `locations`: warehouses and worksites (`/org/warehouses/`, `/org/worksites/`).
- `catalog`: categories, units of measure, materials, search and the picker, `import_catalog`.
- `suppliers`: suppliers, their screens, `import_suppliers`.
- `material_requests`: requests and lines, the as-submitted copies and revisions, review and reviewer assignment, the ledger (A/R/P/Q/D), closures, the screens under `/requests/`.
- `purchasing`: purchase orders, lines and allocations, the waterfall and components, supplier dispatch, the worklist and order screens under `/purchasing/`.
- `receiving`: goods receipts and their attribution, the screens under `/receiving/`.
- `handovers`: handovers from a warehouse and direct ones, the screens under `/handovers/`.
- `attachments`: uploads (admission, scan, decode), quota, download, removal and purge.
- `recovery`: what runs after a restore (`post_restore_reconcile`, `confirm_account`, `outbox_quarantine`).
- `exports`: the CSV exports under `/exports/`.
- `notifications`: the email outbox and its worker, business notices by channel (email, in the application), the settings screens, the bell and `/notifications/`.
- `dashboards`: the home and administration boards, their panels, charts and tiles.

`templates/` (layouts, the component library, the allauth and form overrides; `templates/CLAUDE.md`) · `locale/` (es, en, fr; `.mo` compiled in the image build) · `static/` (`src/app.css` Tailwind entry: the OKLCH design tokens for both themes, `@utility` component classes, the Inter `@font-face`s (M8b.1, ADR-0027); `js/` (`app.js`: dialogs, menus, theme, polls; `charts.js`: Chart.js from token colours, loaded only on a page with a chart); `vendor/` htmx, Chart.js, Inter and the Lucide subset, each with its record in `README.md` and a sha256 test; built CSS in `dist/` is git-ignored) · `docker/{app,backup,postgres}` (image sources, entrypoint, backup scripts, DB role bootstrap; the container rules in `docker_compose/CLAUDE.md`) · `docker_compose/` (the stack, its overlays and the host scripts `deploy.sh`, `recover.sh`, `restore-drill.sh`; the offsite servers; `docker_compose/CLAUDE.md`) · `scripts/` (CI guards, `check_contrast.py` (M8b.1: the token contrast gate), `vendor_icons.py` (the Lucide subset), `check_access_rules.py` with its rules in `access_rules_parsed.py` on `access_rules_ast.py`; `verify_release.py` and `release_tools.py` for the release pipeline; `offsite_prune.py`, the maintainer's prune) · `.github/` (workflows `ci` (its `coverage-upload` job sends the report to Codecov and Codacy), `compose-smoke`, `docker-publish` (tag push publishes; dispatch builds only), `image-scan` (nightly); Dependabot; workflow changes need maintainer review) · `tests/` (`tests/CLAUDE.md`, `tests/e2e/CLAUDE.md`) · `docs/adr/` (decisions) · `docs/security.md` (threat model, exception register, security baseline) · `docs/security-review.md` (review passes: method, findings, ASVS checklist; M8.3) · `docs/runbooks/` (M8.5: VPS setup, deploy and rollback, backup and restore, drill log, user admin, email, incident, vulnerability exceptions; `edge.md` (M13.5): the tunnel, Access and the LAN; keep them in line with `deploy.sh`, `recover.sh`, `restore-drill.sh` and the `manage` commands they cite) · `docs/release.md` · `docs/rootless-host.md` (M12: the rootless host's checked facts, which daemon, the file-access list under `backups/` and `flags/`, the helper's operations) · community files at the root (`CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `SECURITY.md`, `ACCESSIBILITY.md`; keep them in line with these rules) and issue forms in `.github/ISSUE_TEMPLATE/`.

Every view that calls a service is POST-only on its own URL; its GET page lives on another URL (`check_access_rules.py`).

## Testing

- PostgreSQL only, never SQLite. Markers: default, `integration`, `live`, `e2e`, `rehearsal`, `serial`; `--strict-markers`.
- CI runs the tests in four parallel shards behind the required `test` gate (ADR-0025). Before writing or changing a test, follow `tests/CLAUDE.md`: `serial` for anything that depends on wall-clock time, fixed `ids=` for values made at import time, nothing shared between workers, `--dist load` only.
- Coverage ≥ 90 % overall; 100 % for `apps/access`, every `services.py` and `selectors.py` (or such a package). CI sends `coverage.xml` to Codecov and Codacy after a green `test`; `source_pkgs` keeps its paths relative to the repository's root.
- Each service: allowed, denied and revoked roles, invariants, integrity rules, transitions; concurrency-sensitive ones add a threaded test in `tests/integration/`.
- A service that changes a ledger input (plan §4.5) becomes an operation of the state machine (`tests/integration/test_ledger_machine.py`, also in its tour); a new invariant or integrity rule gets a check in `tests/invariants.py` and a case in `test_invariant_checker.py` showing the check notices it broken.
- Use the shared A/B/C fixture (plan §8.1, `tests/org.py`: fixtures `org`, `people`, `member`; `Sentinel`) with its sentinels; leak assertions are per projection (plan §8.2). A step that adds a supplier, price or quantity model seeds its sentinels there.
- A new screen with a flow worth proving in a browser gets an e2e test (`tests/e2e/CLAUDE.md`), and a new list or role screen goes in `test_phone_layout`.
- A new URL needs its row in `ROUTES` (`tests/access/test_acceptance_matrix.py`): GET, HEAD and POST for every actor of `tests/access/matrix.py`, one `Route` per object position, and the sentinels its responses may show.

## Conventions

- **Lists:** every list view pages through `apps.core.listing` (`paginate` + `render_list`; page size, sort and page live in the URL only; the API, sections and cursors in `apps/core/CLAUDE.md`). Bounded document lists are the exceptions (plan Q43): lines of a request, order, receipt or handover, the attachments panel, dashboard panels, the catalog picker. A list view that bypasses it needs a reason in the PR. A page with several lists gives each section a `ListScope` (plan Q41). **Every list reads only what it shows:** the database pages it (`LIMIT`), never Python after loading the whole set. A list whose rows are worked out from the ledger is read from a cursor instead (`cursor_page`, plan Q40): a page costs the page, not the backlog; its order and filters are SQL-able (a derived quantity can drop rows, never order them); First / Previous / Next, no total, and counts built the same way stop at "99+" (`head`). **Budget (M7d.4):** every list answers in at most 300 ms of server time on `tests/volume.py`'s dataset and costs the same number of queries at 10 and at 100 rows (`tests/integration/test_list_volume.py`, best of 5; a new list or panel gets a `Screen` there). A list whose every row is a heavy card caps its sizes with `ListScope(max_per_page=…)`.
- **Dialogs (M8b.3, ADR-0027):** an action form opens in `templates/components/dialog.html`, a native `<dialog>` (a bottom sheet on a phone): *inline* for a small form on a bounded page, *lazy* for a larger form or a row of a paged list; it posts with htmx, answers 422 with its errors (`Dialog`) and redirects with `go`; a dialog never opens another. The contract in full: `apps/core/CLAUDE.md`.
- **README:** written for someone arriving at the repository: what the application does, who uses it, how to try it. It is for any company, not one trade. Never the plan, its phases or internal ids (`M8`, `Q23`, `X3`); those belong in `CHANGELOG.md`, the ADRs and `docs/security.md`.
- English code, comments and commits; UI strings via gettext; default language `es`, also `en`, `fr`.
- **Function size (Codacy, lizard):** every function or method you write or change has a cyclomatic complexity of at most **10** and at most **8 parameters** (`self`/`cls` and keyword-only ones count). Split branches into small helpers or a lookup table, and group related arguments in a frozen dataclass (as `HeaderAmendment`, `LineAmendment`). Nested functions count on their own. Check with the lizard command above before pushing; none is over the limit in `apps`, `config` or `scripts`, and an existing one in `tests` is fixed when it is next changed.
- **File size (Codacy):** a file of `apps`, `config` or `scripts` stays under **500** lines of code (lizard's NLOC). Split a larger one into a package whose `__init__` keeps the docstring and re-exports the public names (`apps/accounts/services/`, `apps/purchasing/selectors/`): a submodule is named unlike anything it exports, and imports its siblings absolutely, which is what the access rules follow. A test patches a helper in the module that calls it.
- Tests never compare a string translated at import time with one rendered during the test: the active language is per thread and requests change it. Translate inside the test (`gettext_lazy`, or `translation.override`).
- **UI rules (M8b, ADR-0027):** every page starts with `components/page_header.html`; no `style` attribute, inline script or handler (`test_template_rules`); a new action form opens in a dialog (the contract above), never a page of its own unless it needs one to work without JavaScript; chart data travels as escaped JSON in the canvas's `data-chart` attribute, not `json_script` (htmx removes `<script>` from swapped fragments, ADR-0027); every chart has its data table beside it; a menu or sheet that is a popover closes when the keyboard leaves it (`app.js`); a new screen passes `test_accessibility` (axe: no serious or critical finding, both schemes, 360 px) and keeps the keyboard walk true (`ACCESSIBILITY.md`, `test_keyboard`); an `aria-label` goes only on an element whose role allows it (a disabled pagination link is `role="link"`); a `<dl>` holds only `<div>`s of `dt`/`dd`. A component parameter is never named after a variable Django puts in the context (`block`, `forloop`, `request`, `user`, `perms`, `messages`, `csrf_token`; `test_template_rules`): a button is as wide as its label unless its include passes `full_width=True`.
- Mobile-first templates (check at 360 px): unprefixed classes are the phone layout, wider screens only add (min-width and container queries), no `max-*` variant shapes a layout; colours are only tokens from `static/src/app.css` (an edit to a token runs `scripts/check_contrast.py`); every view follows `docs/design/` (ADR-0027); page template + `{% partialdef %}` partials; shared pieces are includes under `templates/components/`. After editing templates rebuild the CSS (dev compose runs Tailwind in watch mode), and after adding strings run `makemessages -l es -l en -l fr` and `compilemessages`.
- Migrations expand/contract and reversible (or flagged in PR and release notes); CI checks.
- Windows dev machine, LF endings; `docker/` and `docker_compose/` scripts are bash for Linux.
- Reference repo for CI/compose/tests: `E:\Dev\fa-workspace\fa-auth-m8` (read only).
