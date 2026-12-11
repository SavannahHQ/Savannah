import html.parser

import pytest
from django.contrib.auth.models import User
from django.urls import reverse

from corm.models import Source, UserAuthCredentials

pytestmark = pytest.mark.django_db

TOKEN = "test-admin-access-token"  # nosec B105
REFRESH = "test-admin-refresh-token"  # nosec B105
SPENT = "test-spent-token"  # nosec B105
API_KEY = "test-admin-api-key"  # nosec B105


class FormValues(html.parser.HTMLParser):
    """The values a browser would send back from the page's change form."""

    def __init__(self):
        super().__init__()
        self.values = {}
        self._select = None
        self._textarea = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        name = attrs.get("name")
        if tag == "input" and name:
            kind = attrs.get("type", "text")
            if kind in ("submit", "button", "file"):
                return
            if kind in ("checkbox", "radio") and "checked" not in attrs:
                return
            default = "on" if kind in ("checkbox", "radio") else ""
            self.values[name] = attrs.get("value") or default
        elif tag == "select" and name:
            self._select = name
            self.values.setdefault(name, "")
        elif tag == "option" and self._select and "selected" in attrs:
            self.values[self._select] = attrs.get("value", "")
        elif tag == "textarea" and name:
            self._textarea = name
            self.values[name] = ""

    def handle_endtag(self, tag):
        if tag == "select":
            self._select = None
        elif tag == "textarea":
            self._textarea = None

    def handle_data(self, data):
        if self._textarea:
            self.values[self._textarea] += data


@pytest.fixture
def admin_client(client):
    admin = User.objects.create_superuser("root", "root@example.com", "pw-for-tests")
    client.force_login(admin)
    return client


def saved_again(client, url, **changes):
    page = client.get(url)
    assert page.status_code == 200
    form = FormValues()
    form.feed(page.content.decode())
    values = {**form.values, **changes, "_save": "Save"}
    return page, client.post(url, values)


def test_the_source_admin_form_leaves_the_sign_in_alone(admin_client, acme):
    source = Source.objects.create(
        community=acme.community,
        connector="corm.plugins.github",
        name="GitHub",
        server="https://github.com",
        auth_id="acme",
        auth_secret=TOKEN,
        auth_refresh=REFRESH,
        api_key=API_KEY,
    )
    url = reverse("admin:corm_source_change", args=[source.pk])

    page, saved = saved_again(
        admin_client,
        url,
        auth_secret=SPENT,
        auth_refresh=SPENT,
        api_key=SPENT,
        name="GitHub 2",
    )

    assert TOKEN not in page.content.decode()
    assert REFRESH not in page.content.decode()
    assert API_KEY not in page.content.decode()
    assert "API key set" in page.content.decode()
    assert saved.status_code == 302, saved.context["adminform"].form.errors
    source.refresh_from_db()
    assert source.name == "GitHub 2"
    assert source.auth_secret == TOKEN
    assert source.auth_refresh == REFRESH
    assert source.api_key == API_KEY


def test_the_stored_sign_in_admin_form_leaves_the_tokens_alone(admin_client, acme):
    credentials = UserAuthCredentials.objects.create(
        user=acme.owner,
        connector="corm.plugins.github",
        server="https://github.com",
        auth_id="olivia",
        auth_secret=TOKEN,
        auth_refresh=REFRESH,
    )
    url = reverse("admin:corm_userauthcredentials_change", args=[credentials.pk])

    page, saved = saved_again(
        admin_client, url, auth_secret=SPENT, auth_refresh=SPENT, auth_id="olivia2"
    )

    assert TOKEN not in page.content.decode()
    assert REFRESH not in page.content.decode()
    assert saved.status_code == 302
    credentials.refresh_from_db()
    assert credentials.auth_id == "olivia2"
    assert credentials.auth_secret == TOKEN
    assert credentials.auth_refresh == REFRESH
