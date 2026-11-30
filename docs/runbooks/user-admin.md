# User administration

Everyday account work, and the rare cases: a lost phone, a leaver, a lost or rotated encryption key. The screens are for group administrators (capability `org.manage`); the commands are for the maintainer on the VPS.

Commands that start with `dc` use the production compose invocation:

```bash
cd ~/gmat-m8/docker_compose/gmat_m8
alias dc='docker compose -f docker-compose.yml -f docker-compose.production.yml'
# a management command:   dc run --rm --no-deps web manage <command> ...
```

Every `--operator EMAIL` below is an existing, active account that holds the capability the command needs (`org.manage` for most). The command runs **as that person** and the audit trail names them. Use your own account, never a shared one.

## The first administrator

Done once, after the first deploy. No account exists yet, so the command prints a one-time setup link in your terminal (valid 72 hours, shown only there):

```bash
dc run --rm web manage bootstrap_admin --email you@example.org --full-name "Your Name" --company-code A --company-name "Company A" --superuser
```

- `--superuser` also makes the account a **platform operator**. The recovery tooling (`recover.sh`, `post-restore-reconcile`) needs one, because it reconciles as a platform operator. Create at least one and keep it. The command refuses once an active administrator (or, with `--superuser`, an active platform operator) exists.
- Open the link in a browser, set a password (12 characters at least), and the first sign-in enrolls MFA. Do it straight away and store the recovery codes offline.
- If the link is lost before use, run the command again: it replaces the link.
- `createsuperuser` and `changepassword` are disabled on purpose.
- Everything a group administrator manages has a screen in the app (the *Administration* menu). The Django admin is off in production unless `DJANGO_ADMIN_ENABLED` turns it on ([vps-setup.md](vps-setup.md)); even then it only shows records, read-only, to a group administrator or platform operator with an MFA-verified session and an address in `ADMIN_ALLOWED_CIDRS`.

Everyone else is invited from the app.

## Setting up the organization

Group administrators set everything up under **Administration** in the menu; nothing needs the Django admin. Every change is audited, and none deletes anything: companies, branches, warehouses and units are deactivated, and reactivated if needed. Each screen asks for a session that passed MFA.

1. **Companies** → *New company*: a code (fixed, document numbers are built from it), the legal name, the kind. Its head-office branch is made with it. A joint venture lists its member companies and their shares on its own page (*Add a member*, *Change the share*).
2. **Branches** → *New branch* (or from the company's page): code (fixed), name, and optionally a **managing branch**: people who work for the managing branch also reach this branch, its projects and its documents (one level only). *Allow self-approval* lets requesters decide their own requests bought by the branch; group administrators, material managers and engineers already decide their own with a second factor, either way.
3. **Warehouses** → *New warehouse* (or from the branch's page): name and address. Choose the branch's **default warehouse** on its page. A worksite comes with its project and is renamed, deactivated or reactivated from the project's page.
4. **Units of measure** → *New unit*: code, name and decimals. Once a material, a request line or an order line uses a unit its code is fixed and its decimals can only be raised. *Deactivate* opens a confirmation that lists what still uses the unit: it is refused while an active material or a request or order in progress uses it, so deactivate those materials first and let the documents finish. An inactive unit is no longer offered for new materials, free-text request lines or `import_catalog`; what has it keeps it, and a material whose unit is inactive comes back only with its unit: its page says so, and *Reactivate with its unit* there brings both back at once.
5. Then **invite people** (below) and create projects.

**Deactivating a company or a branch, or changing a branch's managing branch**, is the change with the widest reach, so its dialog first shows what it does: which branches stop granting access or leave a managing branch's scope, how many roles and project shares change what they reach, who will no longer reach any branch or project (by name, with a link to their page), and the open orders or requests that make the service refuse the deactivation until they are finished. Read it, then confirm. If somebody else changed the organization meanwhile, the confirmation is refused and the dialog asks you to reload, so the figures you read are the ones that apply. Nobody's account or role is removed: reactivating restores the access, and people can be offboarded separately.

## Inviting a person

Behind a Cloudflare tunnel with Access in front, the maintainer adds the person's address to the Access policy **before** you send the invitation, or the link will not open ([edge.md](edge.md#people-and-access)).

People → **Invite someone** (`/org/invitations/new/`). Choose the email, the person's full name (required: the application shows people by name, never by address), the role and where it applies. Rules the screen enforces:

- An invitation lives **72 hours**. The person opens the link, sets a password, and for a privileged role (`GROUP_ADMIN`, `MATERIAL_MANAGER`, `ENGINEER`) enrolls MFA at the first sign-in. The link works once.
- A group administrator cannot invite or change a staff or superuser account.
- An existing active person accepts an invitation only while signed in as themselves, and their credentials are never changed by it. A person who was offboarded can be re-hired only by an invitation created after the offboarding.
- Email is sent by the worker, not the page. The invitation shows a delivery badge: *queued*, *sent*, *delayed* (still queued or sending after 10 minutes), or failed. **"Sent" means the relay accepted it**, not that the person read it.

If it does not arrive:

1. *Queued* for long, or *delayed*: the worker is paused, outbound mail is off, or the relay is down. See [email.md](email.md#when-mail-is-not-leaving).
2. *Sent* but nothing in the inbox: ask the person to check their spam folder and the address, then **Resend** on the invitations list (a new link; the old one stops working), or **Revoke** and invite again with the right address.
3. A link that says it is invalid: expired (72 hours), already used or revoked. Invite again.

Never paste a link into a chat or ticket: it is a credential. If you must give one by phone, resend a fresh invitation afterwards.

## Changing a person's role or scope

People → the person: **grant** a membership, set its validity dates, or **revoke** it. Memberships are revoked, never deleted, and the history stays. Changes apply on the person's next request. A person's capabilities are never mixed across memberships: each applies only in its own scope. Giving a privileged role requires the person to pass MFA again before using it.

On your own page you can change only your **employer**. Your roles and your email address are changed by another administrator: nobody grants or revokes their own roles (the last administrator could lock everyone out), and a stolen session must not be able to redirect your password resets.

## Offboarding

When someone leaves: People → the person → **Offboard**. In one transaction it deactivates the account, ends all its sessions, revokes every membership and project assignment, revokes its pending invitations and email changes **and those it issued**, and wipes unsent security email addressed to it. The account and its history stay (users are deactivated, never deleted, for the audit trail).

- You cannot offboard yourself, so keep at least two administrators: if one of them leaves, the other offboards them.
- Do it the day the person leaves, before the exit meeting if the circumstances need it.
- A staff or superuser account can be offboarded only by a superuser.
- To bring someone back, invite them again after the offboarding (see above).

## Changing an email address

A group administrator starts it from the person's page (**Change email**). Behind a Cloudflare tunnel, both addresses stay in the Access policy until the change applies or is cancelled ([edge.md](edge.md#people-and-access)). It is deliberately slow:

1. The **new** address gets a confirmation link (24 hours, single use).
2. The **old** address gets a cancel link, valid until the change applies. This is how a hijacked change is stopped.
3. Once the new address confirms, there is a 24-hour cooling-off. The worker's hourly housekeeping then applies it, only if the account is still active, the initiator still has authority, and the address is still free. Applying ends all of the person's sessions.

Revoke a pending change from the same page. A person who cannot receive on the old address anymore is not a reason to skip the cooling-off; if urgent, offboard and re-invite on the new address instead.

## Password resets

The person uses **Forgot password** on the sign-in page. A reset never signs them in: it ends on the sign-in page, which says the password changed, and the link lives one hour. Inactive accounts get no reset mail. There is nothing for an administrator to do. A password is never set by hand on a shell: `manage changepassword` is disabled and says so, because it writes no audit event a later restore could replay. If the person cannot receive mail on their address anymore, offboard and re-invite instead.

## Lost second factor

Check the person's identity **out of band** (call a number you already had, not one they give you now; or ask a colleague who knows them). Then:

- If they have another authenticator or a recovery code, they sign in with it and manage factors themselves. A privileged account cannot remove its last factor.
- Otherwise reset them from the app: People → the person → **Reset the second factor** (shown only when the person has one). Give the reason and tick that you checked their identity outside the application; both are kept in the audit trail, never a detail of how you checked. You need a session that passed MFA. You cannot reset your own factors: another administrator does.

  It removes every second factor of the account, recovery codes included, ends its sessions and tells the owner by email (without the reason or who did it). The audit trail (`user.mfa_reset`) and the security log (`mfa_reset_by_admin`, with your account id) name you. At the next sign-in the account enrolls a new factor where its roles need one. Tell them to keep the new recovery codes offline.
- **A staff or superuser account**, or when no administrator can sign in: the command line, run by a superuser operator for a staff account:

  ```bash
  dc run --rm --no-deps web manage reset_mfa --operator you@example.org --email person@example.org --reason "lost phone, identity checked by phone with branch manager" --identity-checked
  ```

  It does the same as the screen. `--identity-checked` is required and says you checked the person's identity outside the application.

## A person's name

People → the person → **Change the name**. The application shows people by name everywhere (an older account without one shows "—"), so correct a misspelt name or name an older account here. You may correct your own. Each change is audited (`user.renamed`, the old and the new name). A staff or superuser account's name is not changed from the app.

## Which business notifications are sent

The application tells people about requests: a request to review, a request assigned to someone, an approval, a rejection, a reviewer's edits and goods handed over or received on site. It tells them on two channels: **by email** and **in the application** (the bell in the header, with the number of unread notifications, and the list it opens). Both are on for everyone until someone decides, so nothing changes by itself. Group administrators set what is sent on two levels; each person may choose for themselves, and **the person's own choice wins**, in both directions:

1. **Everyone.** Administration → **Notifications** lists the six notifications with who receives each, when, and on each channel whether it is sent and how many people have a setting of their own. **Change** opens a dialog with a value per channel and says what it changes. A message already queued and not yet sent follows the change; one the worker has already claimed still leaves.
2. **One person.** People → the person → **Notifications** shows each notification on each channel, whether the person receives it and why: the person turned the channel off, the person chose themselves (and whether that overrides what you set), set for this person, or the setting for everyone. **Change: Email** and **Change: In the application** set each one to *follow the setting for everyone*, *always* or *never* on that channel. Use *never* for a group administrator flooded by *A request to review*: you may set your own. The person is not told. A staff or superuser account's settings are not changed from the app.
3. **The person's own choice.** On **My notifications** (their own menu) each person turns a channel off (**1. Where you are told**: nothing of any notification reaches them there) and chooses, per notification and channel, *send it to me*, *do not send it to me* or *as the administrators set it* (**2. What you are told**). Their choice comes before both of your levels: their *send it to me* beats your *never* or an *off* for everyone, their *do not send it to me* beats your *always*. *As the administrators set it* gives them your settings back. You see their choices on their page, never their notifications.

Whatever is set, a notification reaches only someone who may still see its request; an in-app notification whose request a person can no longer see disappears from their list and count. Never optional, whatever is set: security email (invitations, email changes, password and second-factor notices, resets) and supplier purchase orders, which are email only. Every change is audited (`notification.default_changed`, `notification.person_changed`, `notification.own_changed`, with the setting before and after) and the audit viewer shows who made it; reading one's own notifications is not. A setting is business data: a restore brings back what the backup holds, and nothing needs confirming afterwards.

In-app notifications are deleted by the worker: 30 days after they were read, after 90 days unread, beyond a person's 200 newest, and those of someone offboarded after 30 days (`IN_APP_READ_RETENTION`, `IN_APP_UNREAD_RETENTION`, `IN_APP_MAX_PER_PERSON` in `app.env` change these).

## Sessions, inactivity and notices

- **Inactivity.** A session ends after 30 minutes idle on a privileged account and 2 hours on the others, on top of the 12-hour and 14-day limits. Change them in `app.env` (`DJANGO_PRIVILEGED_SESSION_IDLE_SECONDS`, `DJANGO_SESSION_IDLE_SECONDS`, at least 300). A status poll on a page left open does not count as activity. A person who complains of being signed out often: that is this; look at the security log's `session_ended` lines, which give the reason (`idle`, `lifetime`, `epoch`).
- **Their own sessions.** Everyone has **Sessions** in the menu: where they are signed in, from which address and browser, with a button to end one or all the others. Ask a person who lost a phone or suspects something to start there and change their password (**Password**, in the same menu). You cannot see or end someone else's from it; offboarding or an MFA reset ends all of a person's sessions.
- **Notices.** A password changed or reset, a second factor added or removed, and new recovery codes each send the owner an email with the address and browser it came from. They go through the outbox like all account mail. A person who did not do it should tell you straight away: treat it as an **Account** incident ([incident.md](incident.md)).

## Accounts a restore suspended

After a restore without a preserved failed database, every privileged account is suspended until confirmed. After any restore, so is an account whose address changed or whose second factor was removed since the snapshot, shown as `old -> new (email change)` or `(totp removal)`:

```bash
dc run --rm --no-deps web manage confirm_account --operator you@example.org --list
dc run --rm --no-deps web manage confirm_account --operator you@example.org --email person@example.org [--credentials-changed] [--email-change accept|reject] [--factor-removal accept|reject]
```

For a listed change, check with the person by a channel other than the account's email. Then `--email-change accept` moves the account and `reject` keeps the restored address; `--factor-removal accept` removes the factors and `reject` keeps them. The command refuses to confirm the account until each listed change is answered.

Ask each person whether their password or authenticator changed since the snapshot. If it did, or you are not sure, use `--credentials-changed`: the account gets an unusable password and loses its authenticators, and the person resets through a fresh invitation. See [backup-restore.md](backup-restore.md#after-any-restore).

## Encryption keys: MFA and outbox

Two Fernet key lists in `app.env`, both newest first, and **different from each other** (the app refuses equal keys):

| Setting | Protects | Used by |
| --- | --- | --- |
| `MFA_ENCRYPTION_KEYS` | every stored TOTP secret and recovery-code seed | `web` (sign-in, MFA screens) |
| `OUTBOX_ENCRYPTION_KEYS` | the bodies of security email (reset links, invitations) for at most an hour | `web` (writing) and the worker (reading) |

Generate a key with `openssl rand -base64 32 | tr '+/' '-_'`. The first key in a list encrypts; **every** key in it decrypts.

### Applying a change to a list

Edit `app.env` (mode 0600), then recreate the two services that read it, outside working hours (about 15 seconds of interruption):

```bash
dc up -d --no-deps --force-recreate web worker
dc ps          # healthy
```

Keep a copy of the new `app.env` offline, **before** the restart.

### Rotating the outbox key (routine, or after a suspected leak)

Sealed bodies live one hour at most.

1. Put the new key in front: `OUTBOX_ENCRYPTION_KEYS=<new>,<old>`. Recreate `web` and `worker`.
2. Wait **at least 90 minutes**: every body sealed with the old key is gone by then.
3. Remove the old key: `OUTBOX_ENCRYPTION_KEYS=<new>`. Recreate again.

### Rotating the MFA key

1. Put the new key in front: `MFA_ENCRYPTION_KEYS=<new>,<old>`, recreate `web` and `worker`. New enrollments use the new key; existing ones still open with the old one. Save the new list offline first.
2. Move everything to the new key:

   ```bash
   dc run --rm --no-deps web manage reencrypt_mfa --operator you@example.org
   ```

   It prints how many secrets moved. It is safe to repeat, and a second run must say `0 moved`: a sign-in in progress during the first run may have written an old value back. If it lists accounts that no listed key opens, keep every old key, find the missing one or `reset_mfa` those accounts.
3. Remove the old key: `MFA_ENCRYPTION_KEYS=<new>`, recreate `web` and `worker`. Sign in with a second factor to check.
4. **Keep the old key offline for 90 days.** Backups taken before step 2 hold secrets under it, and a restore of one needs it listed again: put it back behind the new key, restore, and run `reencrypt_mfa` once more.

If the old key may have **leaked**, moving secrets to a new key is not enough: an attacker with the old key and a copy of the database can still read them, and they are the same secrets. Rotate as above, then `reset_mfa` every account that had a factor, starting with your own operator account from a second, verified session, so that everyone enrolls a new secret.

### Losing a key

- **`MFA_ENCRYPTION_KEYS` lost** (no copy anywhere): every stored secret is unreadable and each user fails MFA with an error. Generate a new key, set it, recreate the services, then `reset_mfa` for every account that had a factor, starting with your own operator account (the command line does not need MFA). Everyone enrolls again.
- **`OUTBOX_ENCRYPTION_KEYS` lost**: messages sealed with it end `FAILED` ("the body cannot be decrypted with any key"). Set a new key, recreate the services, and re-send the invitations and email changes people were waiting for from the People screens. Nothing else is lost; business notifications are not sealed.
- The key in `app.env` and its offline copy must always be the same. Check after each change: compare the lists, never print them in a shared terminal.

## Quick reference

| Task | Where |
| --- | --- |
| Companies, joint ventures, branches | Administration → Companies, Branches |
| Warehouses, a branch's default | Administration → Warehouses; the branch's page |
| Units of measure | Administration → Units of measure |
| Invite, resend, revoke | People → Invitations |
| Roles and scope | People → the person |
| Leaver | People → the person → Offboard |
| New address | People → the person → Change email |
| Lost phone | People → the person → Reset the second factor (a staff account: `manage reset_mfa`) |
| A person's name | People → the person → Change the name |
| Which business notifications are sent | Administration → Notifications (everyone); People → the person → Notifications (one person); each person's My notifications (their own choice, which wins) |
| Retiring an MFA key | `manage reencrypt_mfa` |
| A person's own sessions | Sessions, in their own menu |
| After a restore | `manage confirm_account` |
| First administrator | `manage bootstrap_admin` |
| Bulk master data | `manage import_catalog`, `manage import_suppliers` or `manage import_projects`, each with `FILE --operator EMAIL [--dry-run]`; templates in `docs/import-templates/` |
