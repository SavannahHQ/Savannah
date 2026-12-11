import pytest

from corm.email import remaining_emails_allowed
from corm.models import EmailRecord

pytestmark = pytest.mark.django_db


def test_a_sender_who_has_sent_nothing_may_send_the_daily_allowance(acme, settings):
    settings.ALLOWED_EMAILS_PER_DAY = 5

    assert remaining_emails_allowed(acme.owner) == 5


def test_each_email_sent_today_counts_against_the_allowance(acme, settings):
    settings.ALLOWED_EMAILS_PER_DAY = 5
    for number in range(2):
        EmailRecord.objects.create(
            sender=acme.owner,
            email="someone@example.com",
            category="test",
            subject=f"Message {number}",
            body="Hello",
            ok=True,
        )

    assert remaining_emails_allowed(acme.owner) == 3


def test_a_sender_who_has_used_the_allowance_may_send_no_more(acme, settings):
    settings.ALLOWED_EMAILS_PER_DAY = 1
    EmailRecord.objects.create(
        sender=acme.owner,
        email="someone@example.com",
        category="test",
        subject="Message",
        body="Hello",
        ok=True,
    )

    assert remaining_emails_allowed(acme.owner) == 0
