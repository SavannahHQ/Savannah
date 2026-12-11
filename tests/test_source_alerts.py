import pytest
from django.contrib.auth.models import User
from django.core import mail
from django.urls import reverse
from notifications.models import Notification
from test_source_auth import CONNECTOR_CHECKS, connected_source, json_answer

from corm.models import ManagerProfile, Source
from corm.plugins import check_source_auth

pytestmark = pytest.mark.django_db

GITHUB = CONNECTOR_CHECKS["corm.plugins.github"]
RECOGNISABLE_TOKEN = "test-token-that-must-never-be-emailed"  # nosec B105


@pytest.fixture
def manager(acme):
    """A second manager of Acme, besides its owner."""
    user = User.objects.create_user("maria", "maria@example.com", "unused-password")
    user.groups.add(acme.community.managers)
    return user


@pytest.fixture
def github(acme, web):
    source = connected_source(acme.community, "corm.plugins.github", web)
    Source.objects.filter(pk=source.pk).update(auth_status=Source.AUTH_OK)
    source.refresh_from_db()
    return source


def refuse(web):
    web.responses[GITHUB["request"]] = GITHUB["rejected"]


def accept(web):
    web.responses[GITHUB["request"]] = GITHUB["working"]


def cannot_tell(web):
    web.responses[GITHUB["request"]] = json_answer(
        {"message": "Server error"}, status=502
    )


def recipients():
    return sorted(address for message in mail.outbox for address in message.to)


def test_a_sign_in_that_starts_failing_emails_each_manager_once(
    acme, globex, manager, github, web
):
    refuse(web)

    check_source_auth(github)

    assert recipients() == ["maria@example.com", "olivia@example.com"]
    assert globex.owner.email not in recipients()


def test_a_sign_in_that_stays_failing_sends_nothing_more(acme, manager, github, web):
    refuse(web)
    check_source_auth(github)
    mail.outbox.clear()

    check_source_auth(github)

    assert mail.outbox == []


def test_a_sign_in_that_recovers_and_fails_again_alerts_again(
    acme, manager, github, web
):
    refuse(web)
    check_source_auth(github)
    accept(web)
    check_source_auth(github)
    mail.outbox.clear()
    refuse(web)

    check_source_auth(github)

    assert recipients() == ["maria@example.com", "olivia@example.com"]


def test_a_sign_in_never_checked_before_alerts_when_it_fails(acme, github, web):
    Source.objects.filter(pk=github.pk).update(auth_status=Source.AUTH_UNKNOWN)
    github.refresh_from_db()
    refuse(web)

    check_source_auth(github)

    assert recipients() == ["olivia@example.com"]


@pytest.mark.parametrize(
    "status", [Source.AUTH_OK, Source.AUTH_UNKNOWN, Source.AUTH_FAILING]
)
def test_a_check_that_cannot_tell_never_alerts(acme, github, web, status):
    Source.objects.filter(pk=github.pk).update(auth_status=status)
    github.refresh_from_db()
    cannot_tell(web)

    check_source_auth(github)

    assert mail.outbox == []


def test_a_manager_who_turned_emails_off_is_not_emailed(acme, manager, github, web):
    ManagerProfile.objects.create(
        user=manager, community=acme.community, send_notifications=False
    )
    refuse(web)

    check_source_auth(github)

    assert recipients() == ["olivia@example.com"]


def test_a_manager_with_a_preferred_address_is_emailed_there(acme, github, web):
    ManagerProfile.objects.create(
        user=acme.owner, community=acme.community, contact_email="o@example.org"
    )
    refuse(web)

    check_source_auth(github)

    assert recipients() == ["o@example.org"]


def test_a_disabled_source_does_not_alert(acme, github, web):
    Source.objects.filter(pk=github.pk).update(enabled=False)
    github.refresh_from_db()
    refuse(web)

    check_source_auth(github)

    assert mail.outbox == []


def test_the_alert_says_what_failed_and_where_to_fix_it_and_nothing_else(
    acme, github, web
):
    Source.objects.filter(pk=github.pk).update(
        name="Acme on GitHub", auth_secret=RECOGNISABLE_TOKEN
    )
    github.refresh_from_db()
    refuse(web)

    check_source_auth(github)

    (message,) = mail.outbox
    sign_ins = reverse("source_auth", kwargs={"community_id": acme.community.pk})
    bodies = [message.subject, message.body] + [
        content for content, _ in message.alternatives
    ]
    for text in bodies:
        assert RECOGNISABLE_TOKEN not in text
        assert "Bad credentials" not in text
        assert "Authorization" not in text
    for text in bodies[1:]:
        assert "Acme on GitHub" in text
        assert github.connector_name in text
        assert "The service refused the sign-in (HTTP 401)" in text
        assert sign_ins in text
    assert "Acme on GitHub" in message.subject


def test_the_alert_also_shows_in_savannah(acme, manager, github, web):
    refuse(web)

    check_source_auth(github)

    notified = Notification.objects.filter(verb="can no longer sign in to import into")
    assert sorted(n.recipient.username for n in notified) == ["maria", "olivia"]
    link = reverse("source_auth", kwargs={"community_id": acme.community.pk})
    assert all(n.data["link"] == link for n in notified)


def test_two_processes_recording_the_same_failure_send_one_alert(acme, github, web):
    first = Source.objects.get(pk=github.pk)
    second = Source.objects.get(pk=github.pk)

    first.record_auth(Source.AUTH_FAILING, "The service refused the sign-in (HTTP 401)")
    second.record_auth(
        Source.AUTH_FAILING, "The service refused the sign-in (HTTP 401)"
    )

    assert recipients() == ["olivia@example.com"]


def test_check_now_alerts_too(owner_client, acme, github, web):
    refuse(web)

    owner_client.post(
        reverse("source_auth", kwargs={"community_id": acme.community.pk}),
        {"check_source": github.pk},
    )

    assert recipients() == ["olivia@example.com"]
