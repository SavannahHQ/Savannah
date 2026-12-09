import pytest

from django.contrib.auth.models import User
from django.contrib.sites.models import Site

pytestmark = pytest.mark.django_db


@pytest.fixture
def no_site_for_this_host(db):
    """The site table as migrate leaves it: example.com only, nothing for the host in use."""
    assert not Site.objects.filter(domain="testserver").exists()


def test_admin_login_page_opens(client, no_site_for_this_host):
    """The admin login page opens without a site being configured for the host name."""
    response = client.get("/admin/login/?next=/admin/")

    assert response.status_code == 200
    assert b'name="password"' in response.content


def test_admin_login_page_shows_a_wrong_password(client, no_site_for_this_host):
    """A wrong password shows the admin login page again with an error."""
    User.objects.create_superuser("root", "root@example.com", "admin-password-1")

    response = client.post(
        "/admin/login/?next=/admin/",
        {"username": "root", "password": "wrong", "next": "/admin/"},
    )

    assert response.status_code == 200
    assert b"errornote" in response.content


def test_admin_signs_in(client, no_site_for_this_host):
    User.objects.create_superuser("root", "root@example.com", "admin-password-1")

    response = client.post(
        "/admin/login/?next=/admin/",
        {"username": "root", "password": "admin-password-1", "next": "/admin/"},
    )

    assert response.status_code == 302
    assert client.get("/admin/").status_code == 200
