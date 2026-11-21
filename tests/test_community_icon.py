import io

import pytest
from PIL import Image

from django.core.files.base import ContentFile

from corm.models import ManagerProfile

pytestmark = pytest.mark.django_db


def test_uploaded_logo_is_served_as_a_small_icon(acme, settings):
    """A logo of any shape becomes the community's 32x32 icon instead of the default one."""
    logo = io.BytesIO()
    Image.new("RGB", (200, 120), "navy").save(logo, "PNG")

    acme.community.logo.save("logo.png", ContentFile(logo.getvalue()))

    assert acme.community.icon_path.startswith(settings.MEDIA_URL)
    with Image.open(acme.community.icon.path) as icon:
        assert icon.size == (32, 32)


def test_uploaded_avatar_is_served_as_a_small_icon(acme, settings):
    """A manager's avatar becomes their 32x32 icon instead of the default one."""
    avatar = io.BytesIO()
    Image.new("RGB", (300, 300), "teal").save(avatar, "PNG")
    manager = ManagerProfile.objects.create(user=acme.owner, community=acme.community)

    manager.avatar.save("avatar.png", ContentFile(avatar.getvalue()))

    assert manager.icon_path.startswith(settings.MEDIA_URL)
    with Image.open(manager.icon.path) as icon:
        assert icon.size == (32, 32)
