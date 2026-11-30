# The edge: a Cloudflare tunnel, a LAN address, a certificate from files

For a server that has no public address, or that people also reach on the local network. The site is then reached through Cloudflare Tunnel with Cloudflare Access in front, by the host's LAN address, or both, and Caddy serves a certificate you provide instead of one from Let's Encrypt.

A VPS with a public name needs none of this: leave every `EDGE_*` key at its default and follow [vps-setup.md](vps-setup.md) alone. Every setting here is off by default.

- The design: [ADR-0034](../adr/0034-edge-modes-opt-in.md).
- The risks and what limits them: [security.md](../security.md), *The edge*, (a) to (g).
- The exception you accept with the tunnel: X16. Cloudflare terminates the visitors' TLS and sees passwords, codes, token links and session cookies in plaintext.

Cloudflare moves its dashboard's menus from time to time: the field names below are what to look for.

Commands run as described in [the runbooks' conventions](README.md#conventions): as `deploy`, in `~/gmat-m8/docker_compose/gmat_m8`, with `dc` for `docker compose -f docker-compose.yml -f docker-compose.production.yml`. The examples use `gmat.example.org` for the tunnel's host name and `192.168.1.20` for the host's LAN address.

## Which setup

| You want | `.env` | Certificate |
| --- | --- | --- |
| The LAN only | `EDGE_TLS=files`, `APP_DOMAIN=192.168.1.20` | from a private CA ([below](#a-private-ca)) |
| The tunnel only | `EDGE_TLS=files`, `APP_DOMAIN=gmat.example.org`, `EDGE_PROXY=cloudflare`, `COMPOSE_PROFILES=tunnel` | a Cloudflare Origin CA certificate or a private CA's |
| The tunnel and the LAN | `EDGE_TLS=files`, `APP_DOMAIN=192.168.1.20`, `EDGE_EXTRA_HOST=gmat.example.org`, `EDGE_PROXY=cloudflare`, `COMPOSE_PROFILES=tunnel` | a private CA's, naming both. A Cloudflare Origin CA certificate cannot name an IP address |

Put the LAN address in `APP_DOMAIN` when there is one. A browser that opens an IP address sends no server name, and Caddy gives such a client the certificate of `APP_DOMAIN` (`default_sni`). It also redirects plain HTTP to HTTPS for `APP_DOMAIN` only; on the tunnel's name, Cloudflare does that ([zone settings](#1-the-zone-settings)).

## The order of work

Follow it from top to bottom. The tunnel's name must never answer without Access, and nobody must get a link that Access would refuse.

1. [The zone settings](#1-the-zone-settings).
2. [The Access application](#2-the-access-application), with yourself in its policy.
3. [The certificate](#3-the-certificate).
4. [The tunnel and its token](#4-the-tunnel-and-its-token).
5. [The public hostname](#5-the-public-hostname), protected by Access.
6. [The host's files and settings](#6-the-hosts-files-and-settings): `.env`, then `app.env`, then `bash init.sh`.
7. [Deploy](#7-deploy).
8. [The checks](#8-the-checks-after-the-deploy): the visitor's address from each place, and the host the links in email use.

Only then invite people, each one added to Access first ([People and Access](#people-and-access)).

For the LAN only, skip steps 1, 2, 4 and 5, and the parts of 6 and 8 that name the tunnel.

## Who administers Cloudflare

The maintainer alone, as for the VPS.

- The Cloudflare account has a second factor: a security key, or an authenticator app.
- Nobody else is a member of the account. Whoever can edit the zone, the tunnel or Access can let anyone in, or read what passes (X16).
- Being an administrator of the application gives no right in Cloudflare, and the reverse.
- The application's administrators ask the maintainer to add or remove a person in Access ([People and Access](#people-and-access)).

## 1. The zone settings

In the Cloudflare dashboard, for the zone that holds the tunnel's name. Some features rewrite or replace the pages Caddy sends. Caddy asks Cloudflare not to rewrite them (`Cache-Control: no-transform`), and the features that rewrite a page honour that. A challenge or a cache rule does not, so they stay off too ([security.md](../security.md), *The edge* (d)).

**Off:**

| Setting | Where (dashboard names change; search for it) | Why |
| --- | --- | --- |
| Rocket Loader | Speed → Optimization | rewrites every script tag |
| Email Address Obfuscation | Security → Settings (Scrape Shield) | injects a script into pages that show an address |
| Bot Fight Mode | Security → Bots | its challenges replace pages and break htmx requests |
| Zaraz | Zaraz | injects scripts |
| Web Analytics, automatic setup | Analytics & Logs → Web Analytics | injects its beacon |
| Any cache rule or page rule that caches HTML, sets an Edge TTL, or overrides the origin's `Cache-Control` | Caching → Cache Rules; Rules → Page Rules | Cloudflare ignores `Vary: Cookie`: a cached page of one person would be served to another |
| HSTS | SSL/TLS → Edge Certificates | the application sends its own ([HSTS](#hsts)) |
| Pseudo IPv4 | Network | it hashes the whole IPv6 address, which helps no limit |

**On:**

| Setting | Why |
| --- | --- |
| Always Use HTTPS (SSL/TLS → Edge Certificates) | The connector always reaches Caddy over HTTPS, and Caddy tells Django the request was secure. A visitor who typed `http://` would get the page over plain HTTP between them and Cloudflare unless Cloudflare redirects |
| Minimum TLS version 1.2 (SSL/TLS → Edge Certificates) | the same floor as Caddy's |

Per-address limits through Cloudflare. IPv6 visitors arrive over IPv6 even at a host without it. A per-address limit then counts one address of the /64 a visitor holds. The per-account limits still bound guessing, and grouping a /64 is backlog B17.

## 2. The Access application

Zero Trust → Access → Applications → **Add an application** → **Self-hosted**:

1. **Application domain:** the tunnel's name, `gmat.example.org`, with **no path**. Every path is covered, the token links (`/invite/`, `/accounts/password/reset/key/`, `/account/email-change/`) included.
2. **Identity:** the one-time PIN by email is enough. The code goes to the address the person types, so put each person in with the address of their application account.
3. **Session duration:** 24 hours is a reasonable default. The application's own sessions and second factor still apply behind it.
4. **Policy:** one policy, action **Allow**, rule *Include → Emails*, listing each person by address. Add yourself now, before anything else: your own first link (`bootstrap_admin`) will go through Access too.
5. **Never a Bypass or Service Auth policy**, on any path. A bypass would put the token links on the internet as they are on a VPS, with nothing to stop a stolen one. It would also make the connector's own check ([step 5](#5-the-public-hostname)) refuse them.
6. Save, then copy two values for step 5:
   - the **Application Audience (AUD) tag**, on the application's overview;
   - the **team name**: the `<team>` of the team domain `<team>.cloudflareaccess.com`, in Zero Trust's settings.

What Access is not. It protects the tunnel's name only. The LAN address and the host's loopback never meet it, and it is no authorization layer of the application.

## 3. The certificate

Caddy serves `tls/cert.pem` and `tls/key.pem` in `files` mode. The certificate names `APP_DOMAIN` and, when set, `EDGE_EXTRA_HOST`. `ops/checks.py edge` refuses one that does not, or that has expired, and warns 30 days before it expires.

The connector checks that certificate too, against `tunnel/ca.pem`: always set that file, whichever certificate you use. `cloudflared` trusts Cloudflare's Origin CA roots by default today, but its source marks them for removal.

### A private CA

For the LAN, and for the tunnel and the LAN together.

A CA that a device trusts is trusted for every name that device visits, unless the CA's certificate constrains the names. Whoever holds its key could then intercept that device's traffic anywhere. So:

- **constrain it** to the installation's names and the LAN address (`nameConstraints`). `mkcert` cannot; `openssl` (below) or `step` can;
- **keep its key off the host**, on the maintainer's machine, with a copy in the offline storage of [vps-setup.md §7](vps-setup.md#7-keep-the-keys-somewhere-else). The host gets the CA's certificate, the site's certificate and the site's key, never the CA's key.

On the maintainer's machine, in a directory only you can read:

```bash
umask 077
# The CA: five years, constrained to the tunnel's name (and its subdomains) and the one LAN address.
openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out ca.key
openssl req -x509 -new -key ca.key -sha256 -days 1825 -subj "/CN=gmat-m8 site CA" \
  -addext "basicConstraints=critical,CA:TRUE,pathlen:0" \
  -addext "keyUsage=critical,keyCertSign,cRLSign" \
  -addext "nameConstraints=critical,permitted;DNS:gmat.example.org,permitted;IP:192.168.1.20/255.255.255.255" \
  -out ca.pem

# The site's certificate: one year, naming both.
openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out key.pem
openssl req -new -key key.pem -subj "/CN=gmat.example.org" -out site.csr
cat > site.ext <<'EOF'
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature
extendedKeyUsage=serverAuth
subjectAltName=DNS:gmat.example.org,IP:192.168.1.20
EOF
openssl x509 -req -in site.csr -CA ca.pem -CAkey ca.key -CAcreateserial -days 365 -sha256 \
  -extfile site.ext -out cert.pem
openssl verify -CAfile ca.pem cert.pem                                      # cert.pem: OK
```

For the LAN only, drop `DNS:gmat.example.org` from both. For the tunnel only, drop the `IP:` entries.

Check that the constraint holds: a certificate the CA signs for any other name must fail with `permitted subtree violation`.

```bash
openssl req -new -key key.pem -subj "/CN=bank.example.com" -out other.csr
printf 'subjectAltName=DNS:bank.example.com\nextendedKeyUsage=serverAuth\n' > other.ext
openssl x509 -req -in other.csr -CA ca.pem -CAkey ca.key -days 1 -extfile other.ext -out other.pem
openssl verify -CAfile ca.pem other.pem     # error 47 ... permitted subtree violation
rm other.*
```

Keep the validity at one year or less. Apple's devices refuse a server certificate valid for more than 825 days, even from a CA you installed.

**Which devices trust the CA.** Every device that opens the LAN address: the phones, tablets and laptops used on site. The host itself does not need it: `deploy.sh` checks the site with the certificate of `tls/cert.pem` alone ([Deploy](#7-deploy)). Install `ca.pem` (never `ca.key`) on each:

- **Android:** Settings → Security → Encryption & credentials → Install a certificate → CA certificate.
- **iPhone and iPad:** open the file to install its profile, then Settings → General → About → Certificate Trust Settings, and turn on full trust for it.
- **Windows:** `certmgr.msc` → Trusted Root Certification Authorities → Import.
- **macOS:** Keychain Access → System → import, then *Always Trust* for SSL.
- **Firefox** may keep its own store (always on Linux): if it still warns, Settings → Privacy & Security → Certificates → View Certificates → Authorities → Import, trusted for websites.

A device that only uses the tunnel's name needs nothing: Cloudflare serves it a public certificate. Keep a list of the devices you installed it on: it is the list to clean when the CA is replaced or a device is lost.

### A Cloudflare Origin CA certificate

For the tunnel only, with no LAN address. SSL/TLS → Origin Server → **Create Certificate**, for the tunnel's name only, with the key generated by Cloudflare. Save the certificate as `cert.pem` and the key as `key.pem` (the dashboard shows the key once). Save Cloudflare's Origin CA root of the same key type (RSA or ECC), published in Cloudflare's documentation (*Origin CA certificates*, *Cloudflare Origin CA root certificate*), as `ca.pem`.

No device needs to trust it: only the connector sees it.

## 4. The tunnel and its token

Zero Trust → Networks → Tunnels → **Create a tunnel** → **Cloudflared**, named after the installation. Choose the Docker environment; ignore the command it shows except for the token, the long `eyJ…` string after `--token`.

The token is as sensitive as the TLS key: whoever holds it can run another connector for the same tunnel, and Cloudflare sends visitors to the nearest one ([security.md](../security.md), *The edge* (g)). It goes in one place only, the file `tunnel/token` on the host ([step 6](#6-the-hosts-files-and-settings)). Never `--token`, which the process list shows, and never an environment value, which `docker compose config` and `docker inspect` print. Do not paste it in a chat, a ticket or a note.

Do not install a connector anywhere else: the stack runs it, as the `cloudflared` service.

## 5. The public hostname

In the tunnel → **Public Hostname** → **Add a public hostname**:

| Field | Value | Why |
| --- | --- | --- |
| Subdomain, Domain | the tunnel's name, `gmat.example.org` | the same as `EDGE_EXTRA_HOST` (or `APP_DOMAIN` for the tunnel only) |
| Path | empty | every path, as Access |
| Service | `HTTPS`, `caddy:8443` | Caddy on the `tunnel` network, the only one the connector shares with it. Never `localhost`, `host.docker.internal` or a published port |
| Additional settings → TLS → **Origin Server Name** | the tunnel's name, `gmat.example.org` | the name the connector expects in Caddy's certificate; without it, it expects `caddy` and refuses |
| TLS → **CA Pool** | `/etc/gmat/tunnel/ca.pem` | the path inside the connector's container, where `tunnel/ca.pem` is mounted |
| TLS → **No TLS Verify** | **off**, always | on, anyone on the path could stand in for Caddy |
| TLS → TLS Timeout | leave the default (10 s) | |
| HTTP Settings → **HTTP Host Header** | **empty** | the connector then sends the visitor's host, which Caddy's site and Django's `ALLOWED_HOSTS` know |
| Access → **Protect with Access** | **on**, with the team name and the AUD tag of [step 2](#2-the-access-application) | the connector checks Access's token on every request itself, and refuses a request that skipped Access |

Give the tunnel nothing else: no other public hostname, and **no private network route** (CIDR or hostname routes for WARP). A WARP client routed through the tunnel would reach Caddy from the connector's address, so Caddy would believe whatever `CF-Connecting-IP` it sent, and it would not pass through this Access application.

Save. The tunnel shows *Inactive* until the stack starts its connector ([step 7](#7-deploy)): nothing answers on the name before then.

## 6. The host's files and settings

`bash init.sh` creates `tls/` and `tunnel/`, `deploy`'s and mode 0755. Their content is never committed.

**The files.** From the maintainer's machine, with `key.pem` at mode 0600 so that the copy is too:

```bash
scp cert.pem key.pem deploy@<vps>:gmat-m8/docker_compose/gmat_m8/tls/
scp ca.pem deploy@<vps>:gmat-m8/docker_compose/gmat_m8/tunnel/
```

For the LAN only, `tunnel/` stays empty. On the host, write the token without putting it in the shell's history: paste it, press Enter, then Ctrl-D.

```bash
(umask 077 && cat > tunnel/token)
```

**`.env`**, the keys of [Which setup](#which-setup) (the [vps-setup.md table](vps-setup.md#env-compose-level) lists them all):

```bash
EDGE_TLS=files
APP_DOMAIN=192.168.1.20
EDGE_EXTRA_HOST=gmat.example.org
EDGE_PROXY=cloudflare
COMPOSE_PROFILES=tunnel
```

Leave `EDGE_TUNNEL_SUBNET`, `EDGE_TUNNEL_RANGE` and `EDGE_TUNNEL_ADDRESS` at their defaults unless `172.30.90.0/24` clashes with a network of the host or the LAN. They place the connector at one fixed address on a network only it and Caddy join, and Caddy believes the visitor's address from that address alone. `ACME_EMAIL` does not matter in `files` mode.

**`app.env`:**

| Key | Value | Why |
| --- | --- | --- |
| `DJANGO_ALLOWED_HOSTS` | `gmat.example.org,192.168.1.20` | every name Caddy answers; the check refuses one missing |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | `https://gmat.example.org,https://192.168.1.20` | **the first entry is the host of every link in email** (`PUBLIC_BASE_URL`). Put the tunnel's first if people open their mail away from the site: a link to the LAN address works only on the LAN. Add the port when browsers use one other than 443 (`https://192.168.1.20:8443`) |

A link to the tunnel's name goes through Access, also for someone on the LAN: everyone who gets mail from the application is in the Access policy.

**Then:**

```bash
bash init.sh
```

It gives `tls/key.pem` and `tunnel/token` to the containers' uid with mode 0400 (under a root daemon it prints the `sudo chown` to run), then checks the edge settings and prints what it found. Read it:

```text
init.sh: edge: EDGE_TLS=files, EDGE_PROXY=cloudflare, the site answers 192.168.1.20, gmat.example.org
init.sh: edge: Caddy believes CF-Connecting-IP from 172.30.90.250 alone
init.sh: tls/cert.pem names 192.168.1.20, gmat.example.org, valid until …
init.sh: the links in email use https://gmat.example.org (the first DJANGO_CSRF_TRUSTED_ORIGINS entry)
```

Any `WARNING:` line needs an answer before you deploy: a certificate close to expiry, a CA pool that does not start with the certificate's issuer, a host of the email links that Caddy does not answer. A refusal names the key to fix. Run `bash init.sh` again after each change.

## 7. Deploy

```bash
./deploy.sh X.Y.Z        # the version running, or the next one
```

At step 1 `deploy.sh` checks the same settings and refuses a key or token that is not the containers' uid's with mode 0400. At step 3 it lets Caddy validate its configuration with your files, before the gates. A key that does not match its certificate, or a file Caddy cannot read, stops the deploy there with the site open. At step 4 it starts Caddy, then the connector.

From step 4 on, `deploy.sh` checks the site from the host, as a visitor would. With `EDGE_TLS=files` that check trusts the certificate of `tls/cert.pem` and nothing else, not the host's CAs: the host does not need the private CA or Cloudflare's Origin CA, and Caddy must serve that very file. A Caddy still serving a certificate from before `tls/cert.pem` changed stops the deploy at step 4, behind the gates, and the message says so ([Renewal](#renewal-and-rotation)).

The tunnel turns *Healthy* in the dashboard within a minute. If it does not, `dc logs cloudflared` says why ([When it does not work](#when-it-does-not-work)).

## 8. The checks after the deploy

Do them after the first deploy, after a change to the zone, Access or the public hostname, and after a release whose notes name Caddy or the edge.

**The visitor's address from each place.** Caddy's access log records, for each request, the address it believes (`client_ip`) and the connection's peer (`remote_ip`):

```bash
dc logs --no-log-prefix --since 5m caddy | python3 -c '
import json, sys
for line in sys.stdin:
    try:
        r = json.loads(line)["request"]
    except (ValueError, KeyError, TypeError):
        continue
    print(r["remote_ip"], r["client_ip"], r["host"], r["uri"])'
```

1. **From the LAN**, on a device that trusts the CA: open `https://192.168.1.20/`. No certificate warning. Sign in, and open `/account/sessions/`: the session shows the device's LAN address.
2. **A forged header from the LAN:**

   ```bash
   curl -s -o /dev/null --cacert ca.pem -H 'CF-Connecting-IP: 203.0.113.9' https://192.168.1.20/accounts/login/
   ```

   In the log, that request's `client_ip` is the machine's LAN address, never `203.0.113.9`.
3. **Through the tunnel**, from a phone on mobile data, not on the LAN: open `https://gmat.example.org/`. Access asks for the email and the code first, then the application's sign-in. The session list shows the phone's public address, never `172.30.90.250` (the connector) or a `172.x` or `10.x` address. Caddy's log shows `remote_ip` `172.30.90.250` and `client_ip` the phone's.
4. **Access before everything**, from a machine without an Access session:

   ```bash
   curl -sI https://gmat.example.org/accounts/login/ | grep -i '^location'
   curl -sI https://gmat.example.org/invite/x/ | grep -i '^location'
   ```

   Both go to `https://<team>.cloudflareaccess.com/…`, never to the application.

**A signed-in page through the tunnel.** In the browser of check 3, open the developer tools → Network, reload the home page, and read the document's response headers:

- `cf-cache-status: DYNAMIC`: Cloudflare kept nothing. Any other value (`HIT`, `MISS`, `EXPIRED`) means a cache rule applies to the host: remove it ([zone settings](#1-the-zone-settings)).
- `cache-control` holds `no-store`, `private` and `no-transform`.

Then view the page's source and search for `cdn-cgi`: nothing. A `/cdn-cgi/…` script means a zone feature rewrites pages despite `no-transform`: find it in the table of step 1 and turn it off. Copy no cookie into a command to do this: they are credentials.

**The host in an email link.** Ask for a password reset for your own account, from the sign-in page. The link in the mail starts with the host `init.sh` printed. Open it through the tunnel: Access first, then the reset page, and the address bar no longer shows the token.

**Neither Access's token nor the person's email in Caddy's logs:**

```bash
dc logs caddy | grep -ciE 'cf-access-(jwt-assertion|authenticated-user-email)'   # 0
```

## People and Access

The application's invitations, resets and email changes all send links to the host of the first `DJANGO_CSRF_TRUSTED_ORIGINS` entry, so they meet Access when that is the tunnel's name. [user-admin.md](user-admin.md) applies as it is, with these rules:

- **Inviting someone:** add their address to the Access policy **before** the invitation is sent. Access refuses anyone not in it, and the invitation's 72 hours run anyway.
- **Changing an email address:** add the new address to the policy before starting the change. Keep **both** in it until the change applies or is cancelled: the old address's cancel link must still open. Remove the old one afterwards.
- **Offboarding:** offboard in the application first, then remove the address from the policy. Access is not what ends their access; the application is.
- **Monthly:** compare the policy's list with the application's people. An address in Access that has no active account is removed.

A link opened before signing in to Access carries its token in the URL of Access's login page, in the browser's history and in Cloudflare's logs (X16). It is still single use, short-lived, and leaves the address bar at its first use. Send links only through the application, never by chat.

## HSTS

The application's own switches decide, on the tunnel's name as on a VPS (exception X3, [vps-setup.md](vps-setup.md#turning-on-hsts)): Cloudflare passes Django's header to the browser.

- Leave Cloudflare's own HSTS setting **off**. It would add a header that the application's switches do not control, and with *Include subdomains* it would bind every name of the zone.
- Turn on the application's switches one at a time, as in vps-setup.md, after the tunnel's name has served HTTPS for some days. `DJANGO_HSTS_INCLUDE_SUBDOMAINS` binds the subdomains of the tunnel's name only. Skip `DJANGO_HSTS_PRELOAD`: the preload list takes registrable domains, not one name below them.
- Browsers ignore HSTS on an IP address. On the LAN, Caddy's redirect from `http://192.168.1.20/` is what sends people to HTTPS, so people use the `https://` address, or a bookmark of it.
- When the switches you intend are on, update X3 in `docs/security.md`.

## Renewal and rotation

Put the dates in the calendar ([runbooks/README.md](README.md#calendar)). `bash init.sh` and every deploy warn 30 days before the site's certificate expires.

**The site's certificate**, every year with a private CA (Origin CA certificates last up to 15 years). On the maintainer's machine, issue a new `cert.pem` and `key.pem` with the commands of [A private CA](#a-private-ca), skipping the CA. On the host, the old key belongs to the containers' uid, so remove it before copying the new one; the running Caddy keeps the old pair in memory meanwhile:

```bash
rm -f tls/key.pem                       # deploy owns tls/, so it may remove the file
# scp cert.pem key.pem from the maintainer's machine, as in step 6
bash init.sh                            # gives the key to the containers, checks names and dates
dc run --rm --no-deps -T -e XDG_DATA_HOME=/tmp/data -e XDG_CONFIG_HOME=/tmp/config \
  caddy caddy validate --config /etc/caddy/Caddyfile     # "Valid configuration"; otherwise stop here
dc restart caddy                        # a few seconds without the site
```

Running `./deploy.sh` again with the same version does not do this: it recreates Caddy only when its settings change, and Caddy reads the files only when it starts. A deploy after a new `cert.pem` without that restart stops at step 4, behind the gates (`Caddy answers, but not with the certificate of tls/cert.pem`): run the last two commands above, then `./deploy.sh X.Y.Z --resume`. Check the new date in a browser.

**The CA**, before its five years run out, or at once if its key may have leaked: make a new CA and a new site certificate, install the new `ca.pem` on every device of your list and in `tunnel/ca.pem`, renew as above, then remove the old CA from the devices. Remove the CA from a device that is lost or leaves the site.

**The tunnel's token**, after any suspected compromise of the host or the token ([incident.md](incident.md), *Rotate*), and when someone who saw it leaves:

1. In the tunnel → **Rotate token**, with **Also disconnect existing replicas** on: a connector started with the old token is dropped and cannot come back.
2. On the host:

   ```bash
   rm -f tunnel/token
   (umask 077 && cat > tunnel/token)      # paste the new token, Enter, Ctrl-D
   bash init.sh
   dc up -d --no-deps --force-recreate cloudflared
   ```

   A deploy recreates the connector too, so the next `./deploy.sh` would also read the new file.

3. The tunnel shows one connector again, *Healthy*. Check 3 of [step 8](#8-the-checks-after-the-deploy) passes.

**Exception X16** is reviewed by 2027-02-26, and again before v1.0.0.

## Turning a mode off

1. Set the keys back to their defaults: `EDGE_PROXY=none`, an empty `COMPOSE_PROFILES`, `EDGE_TLS=acme` for a public name, an empty `EDGE_EXTRA_HOST`.
2. Fix `DJANGO_ALLOWED_HOSTS` and `DJANGO_CSRF_TRUSTED_ORIGINS`.
3. Run `bash init.sh`, then `./deploy.sh` with the version running. A changed setting recreates Caddy. Outside the tunnel mode, the deploy also removes the connector, behind the gates: left running, it would go on sending the tunnel's visitors to a Caddy that no longer believes it, all with one address.
4. Delete the public hostname in Cloudflare (or the whole tunnel) and the Access application.

## When it does not work

| What you see | Cause and fix |
| --- | --- |
| `init.sh` or `deploy.sh` refuses an `EDGE_*` key | the message names the key and what it takes. Only the spellings of [Which setup](#which-setup) exist |
| `deploy.sh` step 1: `tls/key.pem is uid … mode …` | the key is not the containers' uid's with mode 0400: run `bash init.sh` (rootless), or the `sudo chown` it prints (root daemon) |
| `deploy.sh` step 3: `Caddy refuses this installation's settings or files` | the last lines say which. Often a key that is not the certificate's, or a certificate in DER instead of PEM |
| `deploy.sh` step 4: `/healthz/ answers 000` and `Caddy answers, but not with the certificate of tls/cert.pem` | `tls/cert.pem` changed after Caddy started, and Caddy still serves the one it read then. The gates are on: validate and restart Caddy as in [Renewal](#renewal-and-rotation), then `./deploy.sh X.Y.Z --resume` |
| After the upgrade to v0.4.0 the site does not answer on the port a compose overlay of your own publishes | Caddy listens on 8080 and 8443 inside its container since v0.4.0: map the overlay's ports to those (`443:8443`), or remove them and let the production overlay publish (`PUBLISHED_HTTP_PORT`, `PUBLISHED_HTTPS_PORT`) |
| `dc logs cloudflared`: `x509: certificate is valid for …, not caddy` | the public hostname's Origin Server Name is empty or wrong |
| `dc logs cloudflared`: `certificate signed by unknown authority` | `tunnel/ca.pem` does not hold the CA that signed `tls/cert.pem`, or the CA Pool path is not `/etc/gmat/tunnel/ca.pem` |
| `dc logs cloudflared`: an error about the token, or the tunnel stays *Inactive* | `tunnel/token` is not the current token (rotated?), or holds something else: write it again |
| A Cloudflare error page 502 or 1033 | the connector is down or cannot reach Caddy: `dc ps cloudflared caddy`, then the logs above |
| Django's *Bad Request (400)* on one name | that name is missing from `DJANGO_ALLOWED_HOSTS` (the check would have said so: run `bash init.sh`) |
| *CSRF verification failed* (403) on the LAN when signing in | the origin the browser uses, port included, is missing from `DJANGO_CSRF_TRUSTED_ORIGINS` |
| A certificate warning on a LAN device | that device does not trust the CA yet, or the certificate does not name the address typed |
| Every visitor of the tunnel shows `172.30.90.250` | the connector's address and Caddy's trust disagree, which the settings do not allow: run `bash init.sh` and redeploy, then [the checks](#8-the-checks-after-the-deploy). Until it is fixed, sign-in limits count everyone through the tunnel as one |
