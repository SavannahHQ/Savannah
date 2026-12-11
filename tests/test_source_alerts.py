import pytest
from django.contrib.auth.models import User
from django.core import mail
from django.core.management import CommandError, call_command
from django.urls import reverse
from notifications.models import Notification
from test_source_auth import CONNECTOR_CHECKS, connected_source, json_answer

from corm.models import Community, ManagerProfile, Source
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
    assert message.subject == 'Savannah can no longer sign in for "Acme on GitHub"'
    assert (
        f"Savannah can no longer sign in to {github.connector_name} for the source "
        '"Acme on GitHub" in the Acme community, so its imports have stopped.'
    ) in message.body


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


# The scheduled check, which like the importers works on active communities


@pytest.fixture(autouse=True)
def active(acme):
    Community.objects.filter(pk=acme.community.pk).update(status=Community.ACTIVE)


def run_check(*args):
    call_command("check_source_auth", "--pause", "0", *args)


def test_the_scheduled_check_leaves_communities_that_are_not_active(acme, github, web):
    Community.objects.filter(pk=acme.community.pk).update(status=Community.SUSPENDED)

    run_check()

    assert web.requests == []


def test_the_scheduled_check_checks_each_signed_in_source_and_alerts(acme, github, web):
    refuse(web)

    run_check()

    github.refresh_from_db()
    assert github.auth_status == Source.AUTH_FAILING
    assert recipients() == ["olivia@example.com"]
    # Acme's own API source has no sign-in, so it made no request.
    assert len(web.requests) == 1


def test_the_scheduled_check_skips_sources_without_a_sign_in(acme, web):
    Source.objects.create(
        community=acme.community,
        connector="corm.plugins.rss",
        name="News",
        server="https://feeds.example.com/feed.xml",
    )

    run_check()

    assert web.requests == []


def test_the_scheduled_check_skips_disabled_sources(acme, github, web):
    Source.objects.filter(pk=github.pk).update(enabled=False)

    run_check()

    assert web.requests == []


def test_the_scheduled_check_can_be_limited_to_one_source(acme, github, web):
    other = connected_source(acme.community, "corm.plugins.gitlab", web)
    refuse(web)

    run_check("--source", str(github.pk))

    other.refresh_from_db()
    assert other.auth_checked is None
    github.refresh_from_db()
    assert github.auth_status == Source.AUTH_FAILING


def test_the_scheduled_check_can_be_limited_to_one_community(acme, globex, github, web):
    other = connected_source(globex.community, "corm.plugins.gitlab", web)
    refuse(web)

    run_check("--community", str(acme.community.pk))

    other.refresh_from_db()
    assert other.auth_checked is None


def test_a_dry_run_checks_nothing(acme, github, web, capsys):
    run_check("--dry-run")

    assert web.requests == []
    github.refresh_from_db()
    assert github.auth_checked is None
    assert github.name in capsys.readouterr().out


def test_a_failing_source_is_not_an_error(acme, github, web):
    refuse(web)

    run_check()  # does not raise


def test_an_unexpected_error_fails_the_command(acme, github, web, monkeypatch):
    def broken(source):
        raise RuntimeError("database went away")

    monkeypatch.setattr(
        "corm.management.commands.check_source_auth.check_source_auth", broken
    )

    with pytest.raises(CommandError):
        run_check()


# Further cases


def test_a_reconnect_that_cannot_be_checked_lets_the_next_failure_alert(
    owner_client, acme, github, web
):
    from test_source_reconnect import expect_new_sign_in, sign_in_again, start_reconnect

    refuse(web)
    check_source_auth(github)
    mail.outbox.clear()
    expect_new_sign_in("corm.plugins.github", web)
    web.responses[("GET", "https://api.github.com/users/acme")] = json_answer(
        {"message": "Server error"}, status=502
    )
    sign_in_again(owner_client, start_reconnect(owner_client, github))
    github.refresh_from_db()
    assert github.auth_status == Source.AUTH_UNKNOWN
    refuse(web)

    check_source_auth(github)

    assert recipients() == ["olivia@example.com"]


def test_a_sign_in_that_works_again_before_the_alert_is_claimed_is_not_alerted(
    acme, github, web
):
    failing = Source.objects.get(pk=github.pk)
    failing.auth_status = Source.AUTH_FAILING
    failing.save(update_fields=["auth_status"])
    # Another process records that the sign-in works, before this one claims the alert.
    Source.objects.get(pk=github.pk).record_auth(Source.AUTH_OK)

    failing._alert_failing_sign_in()

    assert mail.outbox == []
    github.refresh_from_db()
    assert github.auth_alerted is None


def test_alerts_do_not_use_up_the_owners_daily_emails(acme, github, web, settings):
    from corm.email import remaining_emails_allowed

    settings.ALLOWED_EMAILS_PER_DAY = 5
    refuse(web)

    check_source_auth(github)

    assert recipients() == ["olivia@example.com"]
    assert remaining_emails_allowed(acme.owner) == 5


def test_a_source_name_cannot_add_lines_or_recipients_to_the_email(acme, github, web):
    Source.objects.filter(pk=github.pk).update(name="Acme\r\nBcc: x@example.com")
    github.refresh_from_db()
    refuse(web)

    check_source_auth(github)

    (message,) = mail.outbox
    assert "\n" not in message.subject and "\r" not in message.subject
    assert message.recipients() == ["olivia@example.com"]
    assert message.bcc == []
    assert message.message().get("Bcc") is None


def test_a_source_name_is_escaped_in_the_html_email(acme, github, web):
    Source.objects.filter(pk=github.pk).update(name="<script>alert(1)</script>")
    github.refresh_from_db()
    refuse(web)

    check_source_auth(github)

    (message,) = mail.outbox
    html = message.alternatives[0][0]
    assert "<script>" not in html
    assert "&lt;script&gt;" in html


def test_an_alert_that_fails_does_not_change_how_an_import_stops(
    acme, web, monkeypatch
):
    from test_source_auth import github_source

    from corm.plugins.github import GithubImporter

    def broken(source):
        raise RuntimeError("mail server went away")

    monkeypatch.setattr("corm.email.alert_managers_of_failing_sign_in", broken)
    source = github_source(acme.community, "one")
    web.responses[("GET", "https://api.github.com/repos/acme/one/issues")] = (
        json_answer({"message": "Bad credentials"}, status=401)
    )

    from corm.plugins import AuthenticationFailed

    with pytest.raises(AuthenticationFailed):
        GithubImporter(source).run()

    source.refresh_from_db()
    assert source.auth_status == Source.AUTH_FAILING
    assert source.auth_alerted is not None


def test_a_manager_whose_account_is_inactive_is_not_emailed(acme, manager, github, web):
    User.objects.filter(pk=manager.pk).update(is_active=False)
    refuse(web)

    check_source_auth(github)

    assert recipients() == ["olivia@example.com"]


@pytest.mark.parametrize("pause", ["-1", "inf", "nan", "soon"])
def test_the_check_command_refuses_a_pause_that_is_not_a_number_of_seconds(acme, pause):
    with pytest.raises(CommandError):
        call_command("check_source_auth", "--pause", pause)


def test_the_check_command_prints_a_source_name_on_one_line(acme, github, web, capsys):
    Source.objects.filter(pk=github.pk).update(name="Acme\r\n\tfaked: working")
    refuse(web)

    run_check()

    out = capsys.readouterr().out
    assert "Acme faked: working (" in out
    assert "\r" not in out
    assert len([line for line in out.splitlines() if line]) == 1


def notified_usernames():
    notified = Notification.objects.filter(verb="can no longer sign in to import into")
    return sorted(n.recipient.username for n in notified)


def test_a_manager_who_turned_emails_off_is_still_shown_the_alert(
    acme, manager, github, web
):
    """send_notifications is the "Send emails" setting: it does not hide the bell."""
    ManagerProfile.objects.create(
        user=manager, community=acme.community, send_notifications=False
    )
    refuse(web)

    check_source_auth(github)

    assert notified_usernames() == ["maria", "olivia"]
    assert recipients() == ["olivia@example.com"]


def test_a_manager_whose_account_is_inactive_is_not_shown_the_alert(
    acme, manager, github, web
):
    User.objects.filter(pk=manager.pk).update(is_active=False)
    refuse(web)

    check_source_auth(github)

    assert notified_usernames() == ["olivia"]


def test_with_every_manager_off_email_the_alert_is_still_shown(
    acme, manager, github, web
):
    for user in (acme.owner, manager):
        ManagerProfile.objects.update_or_create(
            user=user,
            community=acme.community,
            defaults={"send_notifications": False},
        )
    refuse(web)

    check_source_auth(github)

    assert notified_usernames() == ["maria", "olivia"]
    assert mail.outbox == []
    github.refresh_from_db()
    assert github.auth_status == Source.AUTH_FAILING


def test_an_inactive_owner_without_a_managers_group_is_not_shown_the_alert(
    acme, github, web
):
    Community.objects.filter(pk=acme.community.pk).update(managers=None)
    User.objects.filter(pk=acme.owner.pk).update(is_active=False)
    github.refresh_from_db()
    refuse(web)

    check_source_auth(github)

    assert notified_usernames() == []
    assert mail.outbox == []
