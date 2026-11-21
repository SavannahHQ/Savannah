import io

import pytest
from PIL import Image

from django.core.files.base import ContentFile

pytestmark = pytest.mark.django_db


def test_uploaded_logo_is_served_as_a_small_icon(acme, settings):
    """A logo of any shape becomes the community's 32x32 icon instead of the default one."""
    logo = io.BytesIO()
    Image.new("RGB", (200, 120), "navy").save(logo, "PNG")

    acme.community.logo.save("logo.png", ContentFile(logo.getvalue()))

    assert acme.community.icon_path.startswith(settings.MEDIA_URL)
    with Image.open(acme.community.icon.path) as icon:
        assert icon.size == (32, 32)
