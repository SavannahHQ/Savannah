"""savannah/settings.py takes its configuration from environment variables."""

import datetime
import json

import pytest

from django.core.exceptions import ImproperlyConfigured

from conftest import run_python
from corm.models import Channel, Source
from corm.plugins.rss import RssImporter
from savannah.env import env_addresses, env_bool, env_int, env_list, env_str

# Every variable the settings read, so that each test starts from none of them being
# set, whatever the environment the suite runs in has.
VARIABLES = (
    "DJANGO_DEBUG", "DJANGO_SECRET_KEY", "DJANGO_ALLOWED_HOSTS",
    "DJANGO_CSRF_TRUSTED_ORIGINS", "SITE_ROOT", "SITE_DOMAIN", "SITE_NAME",
    "SYSTEM_USER", "FONTAWESOME_KIT_URL", "MAX_IMPORT_HISTORY_DAYS",
    "DATABASE_HOST", "DATABASE_PORT", "DATABASE_NAME", "DATABASE_USER",
    "DATABASE_PASSWORD", "DATABASE_CONN_MAX_AGE", "STATIC_ROOT", "MEDIA_ROOT",
    "EMAIL_BACKEND", "EMAIL_HOST", "EMAIL_PORT", "EMAIL_HOST_USER",
    "EMAIL_HOST_PASSWORD", "EMAIL_USE_TLS", "EMAIL_USE_SSL", "DEFAULT_FROM_EMAIL",
    "SERVER_EMAIL", "ADMINS", "SECURE_HSTS_SECONDS", "SECURE_HSTS_INCLUDE_SUBDOMAINS",
    "SECURE_HSTS_PRELOAD", "SECURE_SSL_REDIRECT", "LOG_LEVEL", "SLACK_CLIENT_ID",
    "DISCORD_CLIENT_ID", "STACKEXCHANGE_CLIENT_KEY", "GOOGLE_ANALYTICS_ID",
    "STRIPE_LIVE_MODE", "REDDIT_USER_AGENT", "SAVANAH_NEWSLETTER",
)
MISSING = "<not set>"

PRINT_SETTINGS = (
    "import json, sys\n"
    "import savannah.settings as settings\n"
    "print(json.dumps({name: getattr(settings, name, %r) for name in sys.argv[1:]}))\n"
    % MISSING
)


def load_settings(*names, **environment):
    """Import savannah/settings.py in a new process with only the given variables set."""
    environment = {
        # Billing is not what is tested here, and leaving it off means dj-stripe
        # does not have to be installed.
        "BILLING_ENABLED": "false",
        **{name: None for name in VARIABLES},
        **environment,
    }
    return run_python("-c", PRINT_SETTINGS, *names, **environment)


def read_settings(*names, **environment):
    result = load_settings(*names, **environment)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


PRODUCTION = {
    "DJANGO_DEBUG": "false",
    "DJANGO_SECRET_KEY": "a-long-random-value-for-the-tests",
    "DJANGO_ALLOWED_HOSTS": "savannah.example.org",
}


# The helpers


def test_env_str_strips_and_treats_empty_as_not_set(monkeypatch):
    monkeypatch.setenv("SAVANNAH_TEST_VALUE", "  value  ")
    assert env_str("SAVANNAH_TEST_VALUE") == "value"

    monkeypatch.setenv("SAVANNAH_TEST_VALUE", "   ")
    assert env_str("SAVANNAH_TEST_VALUE", "default") == "default"

    monkeypatch.delenv("SAVANNAH_TEST_VALUE")
    assert env_str("SAVANNAH_TEST_VALUE") is None


@pytest.mark.parametrize("value", ["1", "true", "TRUE", " Yes ", "on"])
def test_env_bool_understands_yes(monkeypatch, value):
    monkeypatch.setenv("SAVANNAH_TEST_VALUE", value)
    assert env_bool("SAVANNAH_TEST_VALUE", False) is True


@pytest.mark.parametrize("value", ["0", "false", "False", " no ", "OFF"])
def test_env_bool_understands_no(monkeypatch, value):
    monkeypatch.setenv("SAVANNAH_TEST_VALUE", value)
    assert env_bool("SAVANNAH_TEST_VALUE", True) is False


@pytest.mark.parametrize("value", [None, ""])
def test_env_bool_default(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("SAVANNAH_TEST_VALUE", raising=False)
    else:
        monkeypatch.setenv("SAVANNAH_TEST_VALUE", value)
    assert env_bool("SAVANNAH_TEST_VALUE", True) is True
    assert env_bool("SAVANNAH_TEST_VALUE", False) is False


def test_env_bool_refuses_other_values(monkeypatch):
    monkeypatch.setenv("SAVANNAH_TEST_VALUE", "maybe")
    with pytest.raises(ImproperlyConfigured, match="SAVANNAH_TEST_VALUE is 'maybe'"):
        env_bool("SAVANNAH_TEST_VALUE", True)


def test_env_int(monkeypatch):
    monkeypatch.delenv("SAVANNAH_TEST_VALUE", raising=False)
    assert env_int("SAVANNAH_TEST_VALUE", 180) == 180

    monkeypatch.setenv("SAVANNAH_TEST_VALUE", " 45 ")
    assert env_int("SAVANNAH_TEST_VALUE", 180) == 45

    monkeypatch.setenv("SAVANNAH_TEST_VALUE", "45 days")
    with pytest.raises(ImproperlyConfigured, match="Set it to a whole number"):
        env_int("SAVANNAH_TEST_VALUE", 180)


def test_env_list(monkeypatch):
    monkeypatch.delenv("SAVANNAH_TEST_VALUE", raising=False)
    assert env_list("SAVANNAH_TEST_VALUE") == []
    assert env_list("SAVANNAH_TEST_VALUE", ["localhost"]) == ["localhost"]

    monkeypatch.setenv("SAVANNAH_TEST_VALUE", " a.example.org, ,b.example.org ,")
    assert env_list("SAVANNAH_TEST_VALUE") == ["a.example.org", "b.example.org"]


def test_env_addresses(monkeypatch):
    monkeypatch.delenv("SAVANNAH_TEST_VALUE", raising=False)
    assert env_addresses("SAVANNAH_TEST_VALUE") == []

    monkeypatch.setenv(
        "SAVANNAH_TEST_VALUE",
        '"Lovelace, Ada" <ada@example.org>, Grace Hopper <grace@example.org>, alan@example.org',
    )
    assert env_addresses("SAVANNAH_TEST_VALUE") == [
        ("Lovelace, Ada", "ada@example.org"),
        ("Grace Hopper", "grace@example.org"),
        ("", "alan@example.org"),
    ]

    monkeypatch.setenv("SAVANNAH_TEST_VALUE", "Ada Lovelace")
    with pytest.raises(ImproperlyConfigured, match="email addresses separated by commas"):
        env_addresses("SAVANNAH_TEST_VALUE")


# The settings


def test_without_variables_the_development_defaults_stay():
    values = read_settings(
        "DEBUG", "ALLOWED_HOSTS", "SITE_ROOT", "SITE_DOMAIN", "SITE_NAME", "SYSTEM_USER",
        "MAX_IMPORT_HISTORY_DAYS", "DATABASES", "STATIC_ROOT", "MEDIA_ROOT",
        "EMAIL_BACKEND", "EMAIL_HOST", "EMAIL_PORT", "DEFAULT_FROM_EMAIL", "SERVER_EMAIL",
        "ADMINS", "SECURE_PROXY_SSL_HEADER", "SESSION_COOKIE_SECURE", "LOGGING",
        "SLACK_CLIENT_ID", "DISCORD_CLIENT_ID", "SALESFORCE_PACKAGE_URL",
        "SAVANAH_NEWSLETTER", "REDDIT_USER_AGENT", "GOOGLE_ANALYTICS_ID", "SECRET_KEY",
    )

    assert values["DEBUG"] is True
    assert values["SECRET_KEY"]
    assert values["ALLOWED_HOSTS"] == []
    assert values["SITE_ROOT"] == "https://savannahcrm.com"
    assert values["SITE_DOMAIN"] == "savannahcrm.com"
    assert values["SITE_NAME"] == "Savannah CRM"
    assert values["SYSTEM_USER"] == "admin"
    assert values["MAX_IMPORT_HISTORY_DAYS"] == 180
    assert values["DATABASES"]["default"]["ENGINE"] == "django.db.backends.sqlite3"
    assert values["STATIC_ROOT"] == "./static/"
    assert values["MEDIA_ROOT"] == "./media/"
    # Django's own defaults for these apply.
    assert values["EMAIL_BACKEND"] == MISSING
    assert values["SERVER_EMAIL"] == MISSING
    assert values["EMAIL_HOST"] == "localhost"
    assert values["EMAIL_PORT"] == 25
    assert values["DEFAULT_FROM_EMAIL"] == "SavannahHQ <noreply@savannahhq.com>"
    assert values["ADMINS"] == []
    # Nothing of production is switched on.
    assert values["SECURE_PROXY_SSL_HEADER"] == MISSING
    assert values["SESSION_COOKIE_SECURE"] == MISSING
    assert values["LOGGING"] == MISSING
    # A connector that is not configured has None for its settings.
    assert values["SLACK_CLIENT_ID"] is None
    assert values["DISCORD_CLIENT_ID"] is None
    assert values["SALESFORCE_PACKAGE_URL"] is None
    assert values["SAVANAH_NEWSLETTER"] is None
    assert values["REDDIT_USER_AGENT"] == "web:com.savannahcrm:1.1 (by /u/mhall119)"
    # Looked up with a default of its own, so it is left out.
    assert values["GOOGLE_ANALYTICS_ID"] == MISSING


def test_production_needs_a_secret_key():
    """With debug off Savannah refuses to start on the key published in the repository."""
    environment = {**PRODUCTION, "DJANGO_SECRET_KEY": None}

    result = load_settings("SECRET_KEY", **environment)

    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
    assert "DJANGO_SECRET_KEY is not set" in result.stderr


def test_an_empty_secret_key_is_not_a_secret_key():
    result = load_settings("SECRET_KEY", **{**PRODUCTION, "DJANGO_SECRET_KEY": "  "})

    assert result.returncode != 0
    assert "DJANGO_SECRET_KEY is not set" in result.stderr


def test_production_settings():
    values = read_settings(
        "DEBUG", "SECRET_KEY", "ALLOWED_HOSTS", "SECURE_PROXY_SSL_HEADER",
        "SESSION_COOKIE_SECURE", "CSRF_COOKIE_SECURE", "SECURE_HSTS_SECONDS",
        "SECURE_SSL_REDIRECT", "LOGGING",
        **PRODUCTION,
    )

    assert values["DEBUG"] is False
    assert values["SECRET_KEY"] == "a-long-random-value-for-the-tests"
    assert values["ALLOWED_HOSTS"] == ["savannah.example.org"]
    assert values["SECURE_PROXY_SSL_HEADER"] == ["HTTP_X_FORWARDED_PROTO", "https"]
    assert values["SESSION_COOKIE_SECURE"] is True
    assert values["CSRF_COOKIE_SECURE"] is True
    # HSTS is opt-in.
    assert values["SECURE_HSTS_SECONDS"] == 0
    assert values["SECURE_SSL_REDIRECT"] is False
    assert values["LOGGING"]["handlers"]["stdout"]["stream"] == "ext://sys.stdout"
    assert values["LOGGING"]["root"]["level"] == "INFO"


# What a connector's sign-in page does to make the address the provider sends the
# user back to, for a request that reached the proxy over HTTPS (or did not).
BUILD_CALLBACK_URL = (
    "import sys\n"
    "import django\n"
    "django.setup()\n"
    "from django.test import RequestFactory\n"
    "from django.urls import reverse\n"
    "headers = {'HTTP_HOST': 'savannah.example.org'}\n"
    "if sys.argv[1] == 'https':\n"
    "    headers['HTTP_X_FORWARDED_PROTO'] = 'https'\n"
    "request = RequestFactory().get('/discord/auth', **headers)\n"
    "print(request.build_absolute_uri(reverse('discord_callback')))\n"
)


@pytest.mark.parametrize("scheme", ["https", "http"])
def test_behind_the_proxy_callback_urls_have_the_scheme_the_proxy_received(scheme):
    """OAuth return addresses come out as https when the proxy was reached over https."""
    environment = {
        **{name: None for name in VARIABLES},
        **PRODUCTION,
        "DJANGO_SETTINGS_MODULE": "savannah.settings",
        "BILLING_ENABLED": "false",
    }

    result = run_python("-c", BUILD_CALLBACK_URL, scheme, **environment)

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().endswith(
        f"{scheme}://savannah.example.org/discord/callback"
    )


def test_production_options():
    values = read_settings(
        "SECURE_HSTS_SECONDS", "SECURE_HSTS_INCLUDE_SUBDOMAINS", "LOGGING",
        **PRODUCTION,
        SECURE_HSTS_SECONDS="3600",
        SECURE_HSTS_INCLUDE_SUBDOMAINS="true",
        LOG_LEVEL="warning",
    )

    assert values["SECURE_HSTS_SECONDS"] == 3600
    assert values["SECURE_HSTS_INCLUDE_SUBDOMAINS"] is True
    assert values["LOGGING"]["root"]["level"] == "WARNING"


def test_an_unknown_log_level_is_refused():
    result = load_settings("LOGGING", **PRODUCTION, LOG_LEVEL="loud")

    assert result.returncode != 0
    assert "LOG_LEVEL is 'loud'" in result.stderr


def test_site_and_hosts():
    values = read_settings(
        "SITE_ROOT", "SITE_DOMAIN", "SITE_NAME", "SYSTEM_USER", "ALLOWED_HOSTS",
        "CSRF_TRUSTED_ORIGINS",
        SITE_ROOT="https://savannah.example.org",
        SITE_DOMAIN="savannah.example.org",
        SITE_NAME="Example community",
        SYSTEM_USER="savannah",
        DJANGO_ALLOWED_HOSTS="savannah.example.org, localhost",
        DJANGO_CSRF_TRUSTED_ORIGINS="https://forms.example.org,.example.net",
    )

    assert values["SITE_ROOT"] == "https://savannah.example.org"
    assert values["SITE_DOMAIN"] == "savannah.example.org"
    assert values["SITE_NAME"] == "Example community"
    assert values["SYSTEM_USER"] == "savannah"
    assert values["ALLOWED_HOSTS"] == ["savannah.example.org", "localhost"]
    # Django 3.2 compares host names, without the scheme.
    assert values["CSRF_TRUSTED_ORIGINS"] == ["forms.example.org", ".example.net"]


def test_database():
    values = read_settings(
        "DATABASES",
        DATABASE_HOST="postgres.internal",
        DATABASE_PORT="6543",
        DATABASE_NAME="crm",
        DATABASE_USER="crm_user",
        DATABASE_PASSWORD="crm-password",
        DATABASE_CONN_MAX_AGE="60",
    )

    assert values["DATABASES"]["default"] == {
        "ENGINE": "django.db.backends.postgresql",
        "HOST": "postgres.internal",
        "PORT": "6543",
        "NAME": "crm",
        "USER": "crm_user",
        "PASSWORD": "crm-password",
        "CONN_MAX_AGE": 60,
    }


def test_email():
    values = read_settings(
        "EMAIL_HOST", "EMAIL_PORT", "EMAIL_HOST_USER", "EMAIL_HOST_PASSWORD",
        "EMAIL_USE_TLS", "EMAIL_USE_SSL", "DEFAULT_FROM_EMAIL", "SERVER_EMAIL", "ADMINS",
        EMAIL_HOST="smtp.example.org",
        EMAIL_PORT="587",
        EMAIL_HOST_USER="savannah",
        EMAIL_HOST_PASSWORD="smtp-password",
        EMAIL_USE_TLS="true",
        DEFAULT_FROM_EMAIL="Savannah <savannah@example.org>",
        SERVER_EMAIL="errors@example.org",
        ADMINS="Ada Lovelace <ada@example.org>",
    )

    assert values == {
        "EMAIL_HOST": "smtp.example.org",
        "EMAIL_PORT": 587,
        "EMAIL_HOST_USER": "savannah",
        "EMAIL_HOST_PASSWORD": "smtp-password",
        "EMAIL_USE_TLS": True,
        "EMAIL_USE_SSL": False,
        "DEFAULT_FROM_EMAIL": "Savannah <savannah@example.org>",
        "SERVER_EMAIL": "errors@example.org",
        "ADMINS": [["Ada Lovelace", "ada@example.org"]],
    }


def test_email_cannot_use_tls_and_ssl_together():
    result = load_settings("EMAIL_USE_TLS", EMAIL_USE_TLS="true", EMAIL_USE_SSL="true")

    assert result.returncode != 0
    assert "EMAIL_USE_TLS and EMAIL_USE_SSL are both true" in result.stderr


def test_storage_paths():
    values = read_settings(
        "STATIC_ROOT", "MEDIA_ROOT", STATIC_ROOT="/srv/static", MEDIA_ROOT="/srv/media"
    )

    assert values == {"STATIC_ROOT": "/srv/static", "MEDIA_ROOT": "/srv/media"}


def test_connector_settings_have_the_variables_names():
    values = read_settings(
        "SLACK_CLIENT_ID", "DISCORD_CLIENT_ID", "STACKEXCHANGE_CLIENT_KEY",
        "GOOGLE_ANALYTICS_ID", "STRIPE_LIVE_MODE", "REDDIT_USER_AGENT",
        SLACK_CLIENT_ID="slack-id",
        DISCORD_CLIENT_ID="discord-id",
        STACKEXCHANGE_CLIENT_KEY="stackexchange-key",
        GOOGLE_ANALYTICS_ID="G-EXAMPLE",
        STRIPE_LIVE_MODE="false",
        REDDIT_USER_AGENT="web:org.example.savannah:1.0 (by /u/example)",
    )

    assert values == {
        "SLACK_CLIENT_ID": "slack-id",
        "DISCORD_CLIENT_ID": "discord-id",
        "STACKEXCHANGE_CLIENT_KEY": "stackexchange-key",
        "GOOGLE_ANALYTICS_ID": "G-EXAMPLE",
        "STRIPE_LIVE_MODE": False,
        "REDDIT_USER_AGENT": "web:org.example.savannah:1.0 (by /u/example)",
    }


def test_import_history_days():
    values = read_settings("MAX_IMPORT_HISTORY_DAYS", MAX_IMPORT_HISTORY_DAYS="45")

    assert values["MAX_IMPORT_HISTORY_DAYS"] == 45


def test_import_history_days_must_be_a_number():
    result = load_settings("MAX_IMPORT_HISTORY_DAYS", MAX_IMPORT_HISTORY_DAYS="forty")

    assert result.returncode != 0
    assert "MAX_IMPORT_HISTORY_DAYS is 'forty'" in result.stderr


@pytest.mark.django_db
def test_first_import_goes_back_max_import_history_days(acme, settings, monkeypatch):
    """A channel's first import asks the connector for MAX_IMPORT_HISTORY_DAYS of history."""
    settings.MAX_IMPORT_HISTORY_DAYS = 45
    source = Source.objects.create(
        community=acme.community,
        connector="corm.plugins.rss",
        name="Blog",
        server="https://blog.example.com/feed.xml",
    )
    channel = Channel.objects.create(
        source=source, name="Blog", origin_id="https://blog.example.com/feed.xml"
    )
    requested = []
    monkeypatch.setattr(
        RssImporter,
        "import_channel",
        lambda importer, channel, from_date, full_import: requested.append(from_date),
    )

    before = datetime.datetime.utcnow()
    RssImporter(source).run()
    after = datetime.datetime.utcnow()

    assert len(requested) == 1
    days = datetime.timedelta(days=45)
    assert before - days <= requested[0] <= after - days
