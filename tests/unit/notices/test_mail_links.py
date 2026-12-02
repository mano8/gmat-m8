"""Every link in every mail starts with ``PUBLIC_BASE_URL`` (SR1.1, ADR-0004; review A-1).

Django checks a ``Host`` header's name against ``ALLOWED_HOSTS`` but not its port, so a link
built from the request points wherever ``Host: <allowed name>:<any port>`` says. Each mail the
application can queue is produced here through the code that queues it, from a request whose
``Host`` is an allowed name with a foreign port wherever a request is involved, and every
``http(s)://`` URL of its subject and bodies (text and HTML, sealed ones opened with the test
keys) must start with the public origin; the foreign host must appear nowhere.

The list of mails is checked against the template folders: every mail template of the
project's apps, and every mail template allauth ships, is either produced by a case here or
named in ``NOT_SENT`` with the settings that keep it off (pinned by a test). A new mail
template fails ``test_every_mail_template_is_covered`` until it gets a case.
"""

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import allauth
import pytest
from allauth.account.adapter import get_adapter
from allauth.core import context as allauth_context
from django.conf import settings
from django.test import Client, RequestFactory
from django.test.signals import template_rendered
from django.urls import NoReverseMatch, reverse

from apps.access.roles import Role
from apps.accounts import services as account_services
from apps.accounts.models import User
from apps.accounts.services import MembershipGrant
from apps.material_requests import services as request_services
from apps.material_requests.models import MaterialRequest, MaterialRequestLine
from apps.material_requests.services import LineEdit
from apps.notifications.crypto import unseal
from apps.notifications.models import EmailOutbox, Status
from apps.purchasing import services as purchasing_services
from tests.support import PASSWORD, enroll_totp, password_login, principal_for
from tests.unit.accounts.test_auth_flows import reset_url

pytestmark = pytest.mark.django_db

PUBLIC = "https://public.example"
FOREIGN_HOST = "testserver:4444"
URL = re.compile(r"https?://[^\s\"'<>]+")
NEW_PASSWORD = "A-new-long-passphrase-7731"
REPO = Path(settings.BASE_DIR)
ALLAUTH_TEMPLATES = Path(allauth.__file__).parent / "templates"


@pytest.fixture(autouse=True)
def public_origin(settings: Any) -> None:
    """A public origin no request of these tests can produce by accident."""
    settings.PUBLIC_BASE_URL = f"{PUBLIC}/"


@pytest.fixture
def rendered() -> Iterator[set[str]]:
    """The names of the templates rendered while the test runs."""
    names: set[str] = set()

    def collect(sender: Any, template: Any, **kwargs: Any) -> None:
        names.add(str(template.name))

    template_rendered.connect(collect, dispatch_uid="test_mail_links")
    yield names
    template_rendered.disconnect(dispatch_uid="test_mail_links")


@dataclass
class World:
    """What a case needs: the fixtures it asks for and a client on the foreign host."""

    request: pytest.FixtureRequest

    def __getattr__(self, name: str) -> Any:
        return self.request.getfixturevalue(name)

    @property
    def visitor(self) -> Client:
        return Client(HTTP_HOST=FOREIGN_HOST)


# --- the cases: each produces one kind of mail ------------------------------------------


def _signed_in(world: World) -> tuple[Client, User]:
    user: User = world.make_user("owner@example.org")
    client = world.visitor
    assert password_login(client, user.email).status_code == 302
    return client, user


def reset_requested(world: World) -> None:
    world.make_user("owner@example.org")
    client = world.visitor
    client.post(reverse("account_reset_password"), {"email": "owner@example.org"})


def reset_done(world: World) -> None:
    user: User = world.make_user("owner@example.org")
    client = world.visitor
    keyless = client.get(reset_url(user))["Location"]
    client.post(keyless, {"password1": NEW_PASSWORD, "password2": NEW_PASSWORD})


def password_changed(world: World) -> None:
    client, _ = _signed_in(world)
    client.post(
        reverse("account_change_password"),
        {"oldpassword": PASSWORD, "password1": NEW_PASSWORD, "password2": NEW_PASSWORD},
    )


def _mfa_notice(prefix: str) -> Callable[[World], None]:
    """allauth's MFA flows each tell the owner through ``send_notification_mail(prefix, user)``
    in the request's context; the notice is produced through that call, from a request on the
    foreign host (registering a passkey takes a browser)."""

    def produce(world: World) -> None:
        user: User = world.make_user("owner@example.org")
        request = RequestFactory().post("/", HTTP_HOST=FOREIGN_HOST, REMOTE_ADDR="127.0.0.1")
        request.user = user
        with allauth_context.request_context(request):
            get_adapter(request).send_notification_mail(prefix, user)

    return produce


def mfa_reset(world: World) -> None:
    user: User = world.make_user("owner@example.org")
    enroll_totp(user)
    account_services.reset_user_mfa(
        principal_for(world.people.group_admin), user.pk, reason="Lost", identity_checked=True
    )


def _invite(world: World, email: str) -> Any:
    return account_services.create_invitation(
        principal_for(world.people.group_admin),
        email=email,
        memberships=[MembershipGrant(role=Role.TECHNICIAN, branch_id=world.org.a_mad.pk)],
        full_name="Invited Person",
    )


def invitation_new_account(world: World) -> None:
    _invite(world, "new@example.org")


def invitation_existing_account(world: World) -> None:
    _invite(world, world.people.nobody.email)


def invitation_rehire(world: World) -> None:
    _invite(world, world.people.deactivated.email)


def invitation_resent(world: World) -> None:
    invitation = _invite(world, "new@example.org")
    account_services.resend_invitation(principal_for(world.people.group_admin), invitation.pk)


def email_change(world: World) -> None:
    account_services.request_email_change(
        principal_for(world.people.group_admin),
        world.people.tech_mad.pk,
        new_email="moved@example.org",
    )


def _submitted(world: World, **extra: Any) -> MaterialRequest:
    draft = world.make_request(MaterialRequest.Status.DRAFT)
    return request_services.submit(principal_for(world.people.tech_mad), draft.pk, **extra)


def request_submitted(world: World) -> None:
    _submitted(world)


def request_assigned(world: World) -> None:
    _submitted(world, reviewer_id=world.people.engineer.pk)


def request_decided(world: World) -> None:
    request = _submitted(world)
    request_services.approve_all(principal_for(world.people.mm_mad), request.pk)


def request_edited(world: World) -> None:
    request = _submitted(world)
    line = MaterialRequestLine.objects.filter(request=request).first()
    assert line is not None
    request_services.edit_line(
        principal_for(world.people.engineer),
        line.pk,
        LineEdit("Stock", {"requested_qty": Decimal(12)}),
    )


def request_handed_over(world: World) -> None:
    line = world.make_line("10", sourcing=MaterialRequestLine.Sourcing.STOCK)
    world.hand_over((line, "4"))


def order_dispatched(world: World) -> None:
    world.settings.PO_DISPATCH = "on"
    world.buy((world.make_line("10"), "10"))


def order_cancelled(world: World) -> None:
    world.settings.PO_DISPATCH = "on"
    order = world.buy((world.make_line("10"), "10"))
    EmailOutbox.objects.filter(source_po=order).update(status=Status.SENT)  # the supplier has it
    purchasing_services.cancel(world.mm, order.pk, reason="Not needed")


@dataclass(frozen=True)
class Mail:
    produce: Callable[[World], None]
    templates: frozenset[str]


def _allauth(prefix: str) -> frozenset[str]:
    return frozenset({f"{prefix}_subject.txt", f"{prefix}_message.txt"})


def _pair(name: str) -> frozenset[str]:
    return frozenset({f"{name}.txt", f"{name}.html"})


MAILS: dict[str, Mail] = {
    "password reset link": Mail(reset_requested, _allauth("account/email/password_reset_key")),
    "password reset notice": Mail(reset_done, _allauth("account/email/password_reset")),
    "password changed": Mail(password_changed, _allauth("account/email/password_changed")),
    **{
        f"mfa {name}": Mail(_mfa_notice(f"mfa/email/{name}"), _allauth(f"mfa/email/{name}"))
        for name in (
            "totp_activated",
            "totp_deactivated",
            "recovery_codes_generated",
            "webauthn_added",
            "webauthn_removed",
        )
    },
    "mfa reset by an administrator": Mail(
        mfa_reset, frozenset({"accounts/email/mfa_reset_notice.txt"})
    ),
    "invitation, new account": Mail(
        invitation_new_account, frozenset({"accounts/email/invitation.txt"})
    ),
    "invitation, active account": Mail(
        invitation_existing_account, frozenset({"accounts/email/invitation.txt"})
    ),
    "invitation, re-hire": Mail(invitation_rehire, frozenset({"accounts/email/invitation.txt"})),
    "invitation, resent": Mail(invitation_resent, frozenset({"accounts/email/invitation.txt"})),
    "email change": Mail(
        email_change,
        frozenset(
            {"accounts/email/email_change_confirm.txt", "accounts/email/email_change_notice.txt"}
        ),
    ),
    "request submitted": Mail(request_submitted, _pair("notifications/email/request_submitted")),
    "request assigned": Mail(request_assigned, _pair("notifications/email/request_assigned")),
    "request decided": Mail(request_decided, _pair("notifications/email/request_decided")),
    "request edited": Mail(request_edited, _pair("notifications/email/request_edited")),
    "request handed over": Mail(
        request_handed_over, _pair("notifications/email/request_handed_over")
    ),
    "purchase order": Mail(order_dispatched, _pair("purchasing/email/order")),
    "purchase order cancelled": Mail(order_cancelled, _pair("purchasing/email/cancellation")),
}


@dataclass(frozen=True)
class NotSent:
    """An allauth mail this configuration never sends, and what keeps it off."""

    settings: dict[str, object] = field(default_factory=dict)
    closed_urls: tuple[str, ...] = ()


_SIGNUP_CLOSED = ("account_signup",)
_EMAIL_VIEWS_CLOSED = ("account_email", "account_confirm_email")

NOT_SENT: dict[str, NotSent] = {
    "account/email/account_already_exists": NotSent(
        {"ACCOUNT_EMAIL_VERIFICATION": "none"}, _SIGNUP_CLOSED
    ),
    "account/email/unknown_account": NotSent({"ACCOUNT_EMAIL_UNKNOWN_ACCOUNTS": False}),
    "account/email/email_confirmation": NotSent(
        {"ACCOUNT_EMAIL_VERIFICATION": "none"}, _EMAIL_VIEWS_CLOSED
    ),
    "account/email/email_confirmation_signup": NotSent(
        {"ACCOUNT_EMAIL_VERIFICATION": "none"}, _SIGNUP_CLOSED
    ),
    "account/email/email_confirm": NotSent(
        {"ACCOUNT_EMAIL_VERIFICATION": "none"}, _EMAIL_VIEWS_CLOSED
    ),
    "account/email/email_changed": NotSent({"ACCOUNT_CHANGE_EMAIL": False}, _EMAIL_VIEWS_CLOSED),
    "account/email/email_deleted": NotSent({"ACCOUNT_MAX_EMAIL_ADDRESSES": 1}, _EMAIL_VIEWS_CLOSED),
    "account/email/login_code": NotSent({"ACCOUNT_LOGIN_BY_CODE_ENABLED": False}),
    "account/email/password_reset_code": NotSent({"ACCOUNT_PASSWORD_RESET_BY_CODE_ENABLED": False}),
    "account/email/password_set": NotSent(closed_urls=("account_set_password",)),
}


# --- the checks ------------------------------------------------------------------------


def _texts(row: EmailOutbox) -> list[str]:
    if row.sensitive:
        return [row.subject, unseal(row.body), unseal(row.html_body)]
    return [row.subject, row.body, row.html_body]


def _foreign_links(rows: list[EmailOutbox]) -> list[str]:
    found = []
    for row in rows:
        for text in _texts(row):
            found += [url for url in URL.findall(text) if not url.startswith(f"{PUBLIC}/")]
            if FOREIGN_HOST in text:
                found.append(f"{FOREIGN_HOST} in {row.subject!r}")
    return found


@pytest.mark.parametrize("name", list(MAILS), ids=list(MAILS))
def test_every_link_in_the_mail_is_on_the_public_origin(
    name: str, request: pytest.FixtureRequest, rendered: set[str]
) -> None:
    mail = MAILS[name]
    mail.produce(World(request))
    rows = list(EmailOutbox.objects.order_by("created_at", "id"))
    assert rows, f"{name}: nothing was queued"
    assert mail.templates <= rendered, f"{name}: {sorted(mail.templates - rendered)} not rendered"
    assert _foreign_links(rows) == []


@pytest.mark.parametrize(
    "name", ["password reset link", "invitation, new account", "request submitted"]
)
def test_a_mail_that_carries_a_link_has_one_on_the_public_origin(
    name: str, request: pytest.FixtureRequest
) -> None:
    """The check above passes on a mail without links: those that carry one still do."""
    MAILS[name].produce(World(request))
    links = [
        url
        for row in EmailOutbox.objects.all()
        for text in _texts(row)
        for url in URL.findall(text)
    ]
    assert links
    assert all(url.startswith(f"{PUBLIC}/") for url in links)


def _project_mail_templates() -> set[str]:
    found = set()
    for path in REPO.glob("apps/*/templates/**/email/*"):
        found.add(str(path.relative_to(path.parents[2])))
    for path in REPO.glob("templates/**/email/*"):
        found.add(str(path.relative_to(REPO / "templates")))
    return found


def _allauth_mail_prefixes() -> set[str]:
    return {
        str(path.relative_to(ALLAUTH_TEMPLATES)).removesuffix("_message.txt")
        for path in ALLAUTH_TEMPLATES.glob("*/email/*_message.txt")
        if not path.name.startswith("base_")  # what the mails extend, not a mail
    }


def test_every_mail_template_is_covered() -> None:
    covered = set().union(*(mail.templates for mail in MAILS.values()))
    missing_project = _project_mail_templates() - covered
    assert missing_project == set(), "a mail template without a case in MAILS"
    sent_prefixes = {
        name.removesuffix("_message.txt") for name in covered if name.endswith("_message.txt")
    }
    socialaccount = {prefix for prefix in _allauth_mail_prefixes() if "socialaccount" in prefix}
    unaccounted = _allauth_mail_prefixes() - sent_prefixes - set(NOT_SENT) - socialaccount
    assert unaccounted == set(), "an allauth mail neither produced here nor in NOT_SENT"


def test_allauth_s_other_link_builders_are_not_installed() -> None:
    """``headless`` (frontend URLs), ``socialaccount`` and ``idp`` build links from the request
    too (``build_absolute_uri``); none of them is installed."""
    installed = set(settings.INSTALLED_APPS)
    assert not {app for app in installed if app.startswith("allauth.")} - {
        "allauth.account",
        "allauth.mfa",
        "allauth.usersessions",
    }


@pytest.mark.parametrize("prefix", list(NOT_SENT), ids=list(NOT_SENT))
def test_what_keeps_an_unsent_allauth_mail_off(prefix: str) -> None:
    off = NOT_SENT[prefix]
    for setting, value in off.settings.items():
        assert getattr(settings, setting) == value, setting
    for url_name in off.closed_urls:
        with pytest.raises(NoReverseMatch):
            reverse(url_name)
