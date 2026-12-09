import datetime

import pytest
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.urls import reverse

from corm.models import Community, Company, Member, Tag, UploadedFile

pytestmark = pytest.mark.django_db

MEMBERS_CSV_MAPPING = {
    "Member": "name",
    "Email": "email_address",
    "Company": "company",
    "Role": "",
    "First Seen": "first_seen",
    "Last Seen": "last_seen",
    "Activity Count": "",
    "Tags": "tags",
}


def test_a_members_export_uploads_into_another_community(acme, owner_client):
    """The members.csv a community exports can be uploaded again, gaps and all."""
    Member.objects.create(
        community=acme.community,
        name="Mentioned Once",
        first_seen=datetime.datetime(2026, 11, 20, 9, 0),
    )
    exported = owner_client.get(
        reverse("members_csv", kwargs={"community_id": acme.community.id})
    )
    assert exported.status_code == 200
    rebuilt = Community.objects.create(
        owner=acme.owner, name="Rebuilt", status=Community.ACTIVE
    )
    upload = UploadedFile.objects.create(
        community=rebuilt,
        name="members.csv",
        uploaded_by=acme.owner,
        uploaded_to=ContentFile(exported.content, "members.csv"),
        mapping=MEMBERS_CSV_MAPPING,
        status=UploadedFile.PENDING,
    )

    call_command("process_uploads", upload_id=upload.id)

    upload.refresh_from_db()
    assert upload.status == UploadedFile.COMPLETE, upload.status_msg
    members = Member.objects.filter(community=rebuilt)
    assert members.count() == Member.objects.filter(community=acme.community).count()
    mentioned = members.get(name="Mentioned Once")
    assert mentioned.company is None
    assert mentioned.tags.count() == 0
    assert mentioned.email_address is None
    assert mentioned.first_seen == datetime.datetime(2026, 11, 20, 9, 0)
    assert not Company.objects.filter(community=rebuilt, name="").exists()
    assert not Tag.objects.filter(community=rebuilt, name="").exists()
    ada = members.get(email_address="ada@example.com")
    assert ada.company.name == "Acme Ltd"
    assert list(ada.tags.values_list("name", flat=True)) == ["ambassador"]
