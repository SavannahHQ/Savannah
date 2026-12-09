import importlib
import re

import pytest

from django.apps import apps
from django.contrib.auth.models import User
from django.contrib.sites.models import Site
from django.db import connection

from frontendv2.models import PublicDashboard

pytestmark = pytest.mark.django_db

current_site_migration = importlib.import_module("frontendv2.migrations.0009_current_site")


@pytest.fixture
def no_site_for_this_host():
    """Site 1 only, under a host name other than the one the requests use."""
    Site.objects.exclude(pk=1).delete()
    Site.objects.update_or_create(pk=1, defaults={"domain": "example.com", "name": "example.com"})
    assert not Site.objects.filter(domain="testserver").exists()


def add_current_site():
    with connection.schema_editor() as schema_editor:
        current_site_migration.add_current_site(apps, schema_editor)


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


def test_admin_view_on_site_links_to_the_dashboard_on_this_host(client, acme, no_site_for_this_host):
    """The admin's "View on site" link for a public dashboard is its path on this host."""
    admin_user = User.objects.create_superuser("root", "root@example.com", "admin-password-1")
    dashboard = PublicDashboard.objects.create(
        community=acme.community, page=PublicDashboard.OVERVIEW, created_by=admin_user
    )
    client.force_login(admin_user)

    response = client.get(f"/admin/frontendv2/publicdashboard/{dashboard.pk}/change/")

    assert response.status_code == 200
    link = re.search(rb'<a href="([^"]*)" class="viewsitelink"', response.content)
    assert link is not None
    assert link.group(1).decode() == dashboard.get_absolute_url()
    assert link.group(1).startswith(b"/public/")
    assert b"example.com" not in response.content


def test_migration_adds_the_current_site_to_a_table_without_it(client):
    """A site table restored without site 1 gets it back, and the admin login page opens."""
    Site.objects.all().delete()
    Site.objects.create(pk=2, domain="savannahcrm.com", name="Savannah CRM")

    add_current_site()

    response = client.get("/admin/login/?next=/admin/")
    assert response.status_code == 200
    assert Site.objects.get(pk=1).domain == "testserver"
    # The id sequence has moved past the ids in use, so new sites can be added.
    Site.objects.create(domain="another.example.org", name="Another")


def test_migration_uses_another_host_name_when_the_settings_one_is_taken(settings):
    """Site domains are unique, so a host name another site has is not used again."""
    settings.SITE_DOMAIN = "savannahcrm.com"
    settings.SITE_ROOT = "https://savannahcrm.com"
    Site.objects.all().delete()
    Site.objects.create(pk=2, domain="savannahcrm.com", name="Savannah CRM")

    add_current_site()

    assert Site.objects.get(pk=1).domain == "example.com"


def test_migration_leaves_an_existing_current_site_alone():
    Site.objects.update_or_create(pk=1, defaults={"domain": "crm.example.org", "name": "CRM"})

    add_current_site()

    assert Site.objects.get(pk=1).domain == "crm.example.org"
