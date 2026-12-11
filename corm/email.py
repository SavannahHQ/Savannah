import datetime
from django.contrib.auth.models import User
from django.conf import settings
from django.utils.crypto import get_random_string
from django.template.loader import get_template, render_to_string
from django.core.mail import send_mail
from django.shortcuts import get_object_or_404

from corm.models import Community, Member, EmailRecord

class EmailMessage(object):
    def __init__(self, sender, community=None):
        self.sender = sender
        self.community = community
        self.category = None
        self.subject = None
        self.text_body = None
        self.html_body = None
        self.member = None
        self.context = {
            "community": self.community,
            "sender": self.sender,
            "SITE_ROOT": getattr(settings, 'SITE_ROOT', ''),
            "SITE_NAME": getattr(settings, 'SITE_NAME', ''),
        }

    def send(self, to):
        if not isinstance(to, list):
            to = [to]
        if self.sender is None or self.category is None or self.subject is None or self.text_body is None or self.html_body is None:
            raise NotImplementedError

        for email in to:
            if isinstance(email, tuple) and len(email) > 1:
                email = email[1]
            send_message(
                self.sender,
                self.category,
                email,
                self.subject,
                self.render_text(self.text_body),
                self.render_text(self.html_body),
                self.member
            )

    def render_text(self, template):
        return render_to_string(template, self.context)

def one_line(text):
    """text with control characters and runs of whitespace made single spaces."""
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())


# Emails Savannah sends on its own account, which do not count against the daily
# allowance of the user they are recorded as sent by.
UNCOUNTED_CATEGORIES = ("source_sign_in_failing",)


def remaining_emails_allowed(user):
    recently_sent = EmailRecord.objects.filter(
        sender=user,
        when__gte=datetime.datetime.now() - datetime.timedelta(hours=24),
    ).exclude(category__in=UNCOUNTED_CATEGORIES).count()
    if recently_sent < settings.ALLOWED_EMAILS_PER_DAY:
        return settings.ALLOWED_EMAILS_PER_DAY - recently_sent
    else:
        return 0

def send_message(sender, category, to, subject, text_body, html_body, member=None):
    email_from = getattr(
        settings, "DEFAULT_FROM_EMAIL", "noreply@savannahhq.com"
    )

    success = send_mail(
        from_email=email_from,
        html_message=html_body,
        message=text_body,
        recipient_list=[to],
        subject=subject,
        fail_silently=True,
    )

    EmailRecord.objects.create(
        sender=sender,
        member=member,
        email=to,
        category=category,
        subject=subject,
        body=text_body,
        ok=success,
    )


class SourceSignInFailingEmail(EmailMessage):
    """Tells a manager that a source can no longer sign in to its service."""

    def __init__(self, source):
        super().__init__(source.community.owner, source.community)
        # One line, whatever the source is called.
        self.subject = 'Savannah can no longer sign in for "%s"' % one_line(source.name)
        self.category = "source_sign_in_failing"
        self.context.update({"source": source})
        self.text_body = "emails/source_sign_in_failing.txt"
        self.html_body = "emails/source_sign_in_failing.html"


def active_managers(community):
    """The community's active managers, or its owner when it has no managers group.

    Empty when the owner's account is inactive too.
    """
    if community.managers is not None:
        return list(community.managers.user_set.filter(is_active=True).order_by("pk"))
    if community.owner.is_active:
        return [community.owner]
    return []


def source_alert_recipients(community):
    """The community's active managers who have not turned emails off.

    A list of (user, profile) pairs, where profile is the user's ManagerProfile for the
    community, or None when they have no profile yet.
    """
    from corm.models import ManagerProfile

    if community.managers is not None:
        users = community.managers.user_set.filter(is_active=True)
    else:
        users = User.objects.filter(pk=community.owner_id, is_active=True)
    profiles = {profile.user_id: profile for profile in ManagerProfile.objects.filter(community=community)}
    recipients = []
    for user in users.order_by("pk"):
        profile = profiles.get(user.pk)
        if profile is not None and not profile.send_notifications:
            continue
        recipients.append((user, profile))
    return recipients


def source_alert_addresses(community):
    """Where to email each of the community's managers who has not turned emails off."""
    addresses = []
    for user, profile in source_alert_recipients(community):
        address = profile.email if profile is not None else user.email
        if address and address not in addresses:
            addresses.append(address)
    return addresses


def alert_managers_of_failing_sign_in(source):
    """Email the managers, and show them in Savannah, that a source can no longer sign in.

    Only the source's name, its service, the fixed reason and a link are sent.
    """
    from django.shortcuts import reverse
    from notifications.signals import notify

    community = source.community
    link = reverse("source_auth", kwargs={"community_id": community.pk})
    # Every active manager sees it in Savannah: send_notifications is the "Send emails"
    # setting, which only the email below honours.
    users = active_managers(community)
    if users:
        notify.send(
            source,
            recipient=users,
            verb="can no longer sign in to import into",
            target=community,
            level="error",
            icon_name="fas fa-key",
            link=link,
        )
    addresses = source_alert_addresses(community)
    if addresses:
        SourceSignInFailingEmail(source).send(addresses)
