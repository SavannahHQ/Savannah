from django.apps import AppConfig, apps
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

class CormConfig(AppConfig):
    name = 'corm'
    verbose_name = "Community Resource Manager"

    def ready(self):
        # savannah/settings.py builds INSTALLED_APPS from the BILLING_ENABLED
        # environment variable. A settings module that imports it and then assigns
        # BILLING_ENABLED would change the setting without changing the apps, so the
        # rest of the code asks whether the billing app is installed and a
        # disagreement stops every process here.
        if settings.BILLING_ENABLED != apps.is_installed('billing'):
            raise ImproperlyConfigured(
                "BILLING_ENABLED is %s in the settings, but the billing app is %s. "
                "Turn billing on or off with the environment variable BILLING_ENABLED, "
                "not by assigning BILLING_ENABLED in a settings module." % (
                    "on" if settings.BILLING_ENABLED else "off",
                    "installed" if apps.is_installed('billing') else "not installed",
                )
            )

        from corm.plugins import install_plugins
        install_plugins()
