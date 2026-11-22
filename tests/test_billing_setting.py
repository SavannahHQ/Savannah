import hmac
import importlib.util
import json
import time

import pytest

from django.urls import Resolver404, resolve, reverse

from conftest import run_python

BILLING_INSTALLED = importlib.util.find_spec("djstripe") is not None

# Prints the setting as savannah/settings.py reads it from the environment. Whether
# the billing requirements are installed is a separate matter, tested further down.
PRINT_SETTING = (
    "import importlib.util\n"
    "importlib.util.find_spec = lambda name: True\n"
    "import savannah.settings\n"
    "print(savannah.settings.BILLING_ENABLED)\n"
)
START_DJANGO = "import django\ndjango.setup()\n"


@pytest.mark.parametrize("value", ["false", "FALSE", " false ", "0", "off", "no"])
def test_environment_variable_turns_billing_off(value):
    """The usual spellings of no are understood, whatever their case or padding."""
    result = run_python("-c", PRINT_SETTING, BILLING_ENABLED=value)

    assert result.stdout.strip() == "False"


@pytest.mark.parametrize("value", [None, "", "true", "1", "on", "yes"])
def test_billing_is_on_unless_turned_off(value):
    """Billing is on when the variable is not set, is empty or says yes."""
    result = run_python("-c", PRINT_SETTING, BILLING_ENABLED=value)

    assert result.stdout.strip() == "True"


@pytest.mark.parametrize("value", ["disabled", "none", "f"])
def test_unknown_value_is_refused(value):
    """A value that is neither yes nor no stops Savannah instead of being guessed at."""
    result = run_python("-c", PRINT_SETTING, BILLING_ENABLED=value)

    assert result.returncode != 0
    assert f"BILLING_ENABLED is {value!r}" in result.stderr
    assert "Set it to true or false" in result.stderr


def write_settings_module(directory, assignment):
    """A settings module of the kind a deployment has, with one setting of its own."""
    module = directory / "deployment_settings.py"
    module.write_text(f"from savannah.test_settings import *\n{assignment}\n")
    return {
        "PYTHONPATH": str(directory),
        "DJANGO_SETTINGS_MODULE": "deployment_settings",
    }


def test_settings_module_cannot_turn_billing_on(tmp_path):
    """Assigning the setting where billing is off stops every process at start."""
    environment = write_settings_module(tmp_path, "BILLING_ENABLED = True")

    result = run_python("-c", START_DJANGO, BILLING_ENABLED="false", **environment)

    assert result.returncode != 0
    assert "BILLING_ENABLED is on in the settings" in result.stderr
    assert "billing app is not installed" in result.stderr
    assert "environment variable BILLING_ENABLED" in result.stderr


@pytest.mark.skipif(not BILLING_INSTALLED, reason="needs dj-stripe to turn billing on")
def test_settings_module_cannot_turn_billing_off(tmp_path):
    """Assigning the setting where billing is on stops every process at start."""
    environment = write_settings_module(tmp_path, "BILLING_ENABLED = False")

    result = run_python("-c", START_DJANGO, BILLING_ENABLED="true", **environment)

    assert result.returncode != 0
    assert "BILLING_ENABLED is off in the settings" in result.stderr
    assert "billing app is installed" in result.stderr
    assert "environment variable BILLING_ENABLED" in result.stderr


def test_django_starts_as_configured():
    """With the setting left to the environment, Django starts in either mode."""
    result = run_python("-c", START_DJANGO)

    assert result.returncode == 0, result.stderr


@pytest.mark.billing_on
def test_stripe_webhook_is_routed():
    """Stripe can reach the webhook under /billing/."""
    assert reverse("billing:djstripe:webhook") == "/billing/stripe/webhook/"
    assert resolve("/billing/stripe/webhook/").namespaces == ["billing", "djstripe"]


@pytest.mark.billing_on
@pytest.mark.django_db
def test_webhook_accepts_a_detached_payment_method_without_processing_it(
    client, settings
):
    """billing.callbacks handles Stripe's events: this kind is received and set aside."""
    from djstripe.models import Event, WebhookEventTrigger

    body = json.dumps(
        {
            "id": "evt_test_detached",
            "object": "event",
            "type": "payment_method.detached",
            "livemode": False,
            "data": {"object": {"id": "pm_test_card", "object": "payment_method"}},
        }
    )
    sent = int(time.time())
    signature = hmac.new(
        settings.DJSTRIPE_WEBHOOK_SECRET.encode(), f"{sent}.{body}".encode(), "sha256"
    ).hexdigest()

    response = client.post(
        "/billing/stripe/webhook/",
        body,
        content_type="application/json",
        HTTP_STRIPE_SIGNATURE=f"t={sent},v1={signature}",
    )

    received = WebhookEventTrigger.objects.get()
    assert response.status_code == 200
    assert received.valid
    assert not received.exception
    assert not Event.objects.exists()


@pytest.mark.billing_off
def test_billing_urls_are_not_routed():
    """Nothing answers under /billing/."""
    with pytest.raises(Resolver404):
        resolve("/billing/stripe/webhook/")


def test_settings_explain_missing_billing_requirements():
    """Billing on without dj-stripe stops at once and says what to install or set."""
    hide_billing_packages = (
        "import importlib.util as util\n"
        "find_spec = util.find_spec\n"
        "util.find_spec = lambda name, *args: (\n"
        "    None if name in ('djstripe', 'stripe') else find_spec(name, *args)\n"
        ")\n"
        "import savannah.settings\n"
    )

    result = run_python("-c", hide_billing_packages, BILLING_ENABLED="true")

    assert result.returncode != 0
    assert "ImproperlyConfigured: BILLING_ENABLED is on" in result.stderr
    assert "pip install -r requirements-billing.txt" in result.stderr
    assert "BILLING_ENABLED=false" in result.stderr


@pytest.mark.skipif(BILLING_INSTALLED, reason="dj-stripe is installed")
def test_manage_py_explains_missing_billing_requirements():
    """Without the billing requirements, the default settings say what is wrong."""
    result = run_python("manage.py", "check", BILLING_ENABLED="true")

    assert result.returncode != 0
    assert "pip install -r requirements-billing.txt" in result.stderr
    assert "ModuleNotFoundError" not in result.stderr
