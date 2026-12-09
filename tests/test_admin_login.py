import pytest

from django.contrib.auth.models import User
from django.contrib.sites.models import Site

pytestmark = pytest.mark.django_db


@pytest.fixture
def no_site_for_this_host():
    """Site 1 only, under a host name other than the one the requests use."""
    Site.objects.exclude(pk=1).delete()
    Site.objects.update_or_create(pk=1, defaults={"domain": "example.com", "name": "example.com"})
    assert not Site.objects.filter(domain="testserver").exists()


def test_admin_login_page_opens(client, no_site_for_this_host):
    """The admin login page opens without a site being configured for the host name."""
    response = client.get("/admin/login/?next=/admin/")

    assert response.status_code == 200
    assert b'name="password"' in response.content


def test_admin_login_page_rejects_a_wrong_password(client, no_site_for_this_host):
    """A wrong password shows the admin login page again with an error."""
    User.objects.create_superuser("root", "root@example.com", "admin-password-1")

    response = client.post(
        "/admin/login/?next=/admin/",
        {"username": "root", "password": "wrong", "next": "/admin/"},
    )

    assert response.status_code == 200
    assert b"errornote" in response.content
    assert not response.wsgi_request.user.is_authenticated


def test_admin_signs_in(client):
    """Smoke test: a superuser signs in through the admin login page and reaches the admin."""
    User.objects.create_superuser("root", "root@example.com", "admin-password-1")

    response = client.post(
        "/admin/login/?next=/admin/",
        {"username": "root", "password": "admin-password-1", "next": "/admin/"},
        follow=True,
    )

    assert response.status_code == 200
    assert response.redirect_chain[-1][0] == "/admin/"
    assert response.wsgi_request.user.is_staff
