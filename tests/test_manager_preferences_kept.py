import pytest
from django.urls import reverse

from corm.models import ManagerProfile

pytestmark = pytest.mark.django_db


def test_a_manager_who_turned_emails_off_keeps_them_off_after_opening_a_page(
    owner_client, acme
):
    ManagerProfile.objects.create(
        user=acme.owner, community=acme.community, send_notifications=False
    )

    owner_client.get(reverse("dashboard", kwargs={"community_id": acme.community.pk}))

    profile = ManagerProfile.objects.get(user=acme.owner, community=acme.community)
    assert profile.send_notifications is False
    assert profile.last_seen is not None


def test_a_manager_opening_a_page_for_the_first_time_gets_emails(owner_client, acme):
    owner_client.get(reverse("dashboard", kwargs={"community_id": acme.community.pk}))

    profile = ManagerProfile.objects.get(user=acme.owner, community=acme.community)
    assert profile.send_notifications is True
