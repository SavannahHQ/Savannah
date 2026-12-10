import pytest
from django.urls import reverse

pytestmark = pytest.mark.django_db


def test_an_owner_can_tag_one_of_their_channels(owner_client, acme):
    url = reverse(
        "channel_tag_form",
        kwargs={"community_id": acme.community.pk, "source_id": acme.source.pk},
    )

    response = owner_client.post(
        url, {"channel_id": acme.channel.pk, "tag_select": acme.tag.pk}
    )

    assert response.status_code == 200
    assert response.json() == {"success": True, "errors": None}
    acme.channel.refresh_from_db()
    assert acme.channel.tag == acme.tag
