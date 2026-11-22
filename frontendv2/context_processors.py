from django.apps import apps
from django.conf import settings
from . import colors as savannah_colors

def fonts(request):
    """
    Return a lazy 'messages' context variable as well as
    'DEFAULT_MESSAGE_LEVELS'.
    """
    return {
        "FONTAWESOME_KIT_URL": getattr(settings, 'FONTAWESOME_KIT_URL', 'https://kit.fontawesome.com/a160749d77.js'),

    }

def colors(request):
    """
    Adds Savannah color classes
    """

    return {'colors': savannah_colors}

def billing(request):
    """
    Tells templates whether they may link to the billing pages, and whether to
    offer this user a new community: without billing or the demo, that takes the
    permission to add one
    """
    billing_enabled = apps.is_installed('billing')
    return {
        'BILLING_ENABLED': billing_enabled,
        'CAN_ADD_COMMUNITY': billing_enabled or settings.IS_DEMO or request.user.has_perm('corm.add_community'),
    }
