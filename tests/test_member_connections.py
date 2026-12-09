import datetime

import pytest

from corm.models import Member, MemberConnection

pytestmark = pytest.mark.django_db


def test_an_older_conversation_moves_the_first_connection_back(acme):
    """Importing newest first, then going back, still dates a connection from when it began."""
    community = acme.community
    now = datetime.datetime.utcnow()
    ada = Member.objects.create(community=community, name="Ada", first_seen=now)
    grace = Member.objects.create(community=community, name="Grace", first_seen=now)
    december = datetime.datetime(2026, 12, 8, 10, 0)
    november = datetime.datetime(2026, 11, 10, 10, 0)

    ada.add_connection(grace, december)
    ada.add_connection(grace, november)

    for from_member, to_member in ((ada, grace), (grace, ada)):
        connection = MemberConnection.objects.get(
            from_member=from_member, to_member=to_member
        )
        assert connection.first_connected == november
        assert connection.last_connected == december
