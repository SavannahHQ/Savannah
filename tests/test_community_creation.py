import pytest

from django.conf import settings as django_settings
from django.contrib.auth.models import Permission, User
from django.core import mail
from django.core.management import call_command
from django.urls import reverse

from corm.models import Community, Project, Report

from conftest import PASSWORD

pytestmark = pytest.mark.django_db


def test_demonstration_site_starts_a_demonstration(owner_client, settings):
    """On a demonstration site adding a community starts a demonstration, in either mode."""
    settings.IS_DEMO = True

    response = owner_client.get(reverse("add-community"))

    assert response.status_code == 302
    assert response.url == reverse("demo:new")


@pytest.mark.billing_on
class TestNewCommunityWithBillingOn:
    def test_new_community_starts_with_the_billing_signup(self, owner_client):
        """Adding a community leads to the sign-up that ends in a subscription."""
        response = owner_client.get(reverse("add-community"))

        assert response.status_code == 302
        assert response.url == reverse("billing:signup")

    def test_community_menu_offers_a_new_community(self, owner_client, acme):
        """Any signed-in user can start a community, so the menu offers it to them."""
        response = owner_client.get(
            reverse("dashboard", kwargs={"community_id": acme.community.pk})
        )

        assert f'href="{reverse("add-community")}"' in response.content.decode()

    def test_createcommunity_leaves_the_community_in_setup(self, acme):
        """A community made on the command line waits for a subscription."""
        call_command("createcommunity", "Initech", owner_id=acme.owner.pk)

        assert Community.objects.get(name="Initech").status == Community.SETUP


@pytest.mark.billing_off
class TestNewCommunityWithBillingOff:
    @pytest.fixture
    def creator_client(self, client):
        user = User.objects.create_user(
            "sam", "sam@example.com", PASSWORD, is_staff=True
        )
        user.user_permissions.add(Permission.objects.get(codename="add_community"))
        client.force_login(user)
        return client

    @pytest.fixture
    def newcomer_client(self, client):
        user = User.objects.create_user("nina", "nina@example.com", PASSWORD)
        client.force_login(user)
        return client

    def test_form_is_shown(self, creator_client):
        """Adding a community starts with a form, not with a subscription."""
        response = creator_client.get(reverse("add-community"))

        assert response.status_code == 200
        assert "Start Your Community!" in response.content.decode()

    def test_form_asks_visitors_to_log_in(self, client):
        """Somebody who is not logged in is sent to the login page."""
        response = client.get(reverse("add-community"))

        assert response.status_code == 302
        assert response.url.startswith(django_settings.LOGIN_URL)

    def test_form_creates_an_active_community(self, creator_client, settings):
        """The new community is usable at once: active, set up, and its owner manages it."""
        settings.ADMINS = [("Site admin", "admin@example.com")]

        response = creator_client.post(reverse("add-community"), {"name": "Initech"})

        community = Community.objects.get(name="Initech")
        assert response.status_code == 302
        assert response.url == reverse(
            "dashboard", kwargs={"community_id": community.pk}
        )
        assert community.status == Community.ACTIVE
        assert community.owner.username == "sam"
        assert community.managers.user_set.filter(username="sam").exists()
        assert Project.objects.filter(
            community=community, default_project=True
        ).exists()
        assert creator_client.get(response.url).status_code == 200
        assert [message.to for message in mail.outbox] == [["admin@example.com"]]

    def test_scheduled_commands_process_the_new_community(self, creator_client):
        """A command run for all communities includes one that was just created."""
        creator_client.post(reverse("add-community"), {"name": "Initech"})

        call_command("make_reports")

        assert Report.objects.filter(community__name="Initech").exists()

    @pytest.mark.parametrize("line_break", ["\n", "\r", "\x85", "\u2028", "\u2029"])
    def test_name_has_to_be_a_single_line(self, creator_client, settings, line_break):
        """A name with a line break is sent back to be corrected and nothing is created."""
        settings.ADMINS = [("Site admin", "admin@example.com")]

        response = creator_client.post(
            reverse("add-community"), {"name": f"Initech{line_break}Second line"}
        )

        assert response.status_code == 200
        assert "Please enter the name on a single line." in response.content.decode()
        assert not Community.objects.filter(name__startswith="Initech").exists()
        assert mail.outbox == []

    @pytest.mark.parametrize(
        "account,permitted,status",
        [
            ({"is_superuser": True}, False, 200),
            ({"is_staff": True}, True, 200),
            ({"is_staff": True}, False, 403),
            ({}, True, 200),
        ],
    )
    def test_form_is_for_those_who_may_add_a_community(
        self, client, account, permitted, status
    ):
        """What counts is the permission to add a community, as in the admin."""
        user = User.objects.create_user("pat", "pat@example.com", PASSWORD, **account)
        if permitted:
            user.user_permissions.add(Permission.objects.get(codename="add_community"))
        client.force_login(user)

        response = client.get(reverse("add-community"))

        assert response.status_code == status

    @pytest.mark.parametrize("method", ["get", "post"])
    def test_others_are_referred_to_an_administrator(self, newcomer_client, method):
        """Anybody else is told who creates communities, and none is created."""
        response = getattr(newcomer_client, method)(
            reverse("add-community"), {"name": "Initech"}
        )

        page = response.content.decode()
        assert response.status_code == 403
        assert "new communities are created by its administrators" in page
        assert "<form" not in page
        assert not Community.objects.filter(name="Initech").exists()

    def test_home_refers_others_to_an_administrator(self, newcomer_client):
        """Somebody without a community is not offered one they could not create."""
        response = newcomer_client.get(reverse("home"))

        page = response.content.decode()
        assert response.status_code == 200
        assert "new communities are created by its administrators" in page
        assert f'href="{reverse("add-community")}"' not in page

    def test_home_offers_a_new_community_to_who_may_add_one(self, creator_client):
        """Somebody who may add a community and has none is offered to create one."""
        response = creator_client.get(reverse("home"))

        assert f'href="{reverse("add-community")}"' in response.content.decode()

    def test_home_offers_a_demonstration_to_everybody(self, newcomer_client, settings):
        """On a demonstration site anybody can start one."""
        settings.IS_DEMO = True

        response = newcomer_client.get(reverse("home"))

        assert f'href="{reverse("add-community")}"' in response.content.decode()

    def test_community_menu_follows_the_permission(self, owner_client, acme):
        """The menu has "New Community" for as long as the user may add one."""
        dashboard = reverse("dashboard", kwargs={"community_id": acme.community.pk})
        link = f'href="{reverse("add-community")}"'
        permission = Permission.objects.get(codename="add_community")

        assert link not in owner_client.get(dashboard).content.decode()

        acme.owner.user_permissions.add(permission)
        assert link in owner_client.get(dashboard).content.decode()

        acme.owner.user_permissions.remove(permission)
        assert link not in owner_client.get(dashboard).content.decode()

    def test_createcommunity_creates_an_active_community(self, acme):
        """A community made on the command line is usable at once as well."""
        call_command("createcommunity", "Initech", owner_id=acme.owner.pk)

        community = Community.objects.get(name="Initech")
        assert community.status == Community.ACTIVE
        assert Project.objects.filter(
            community=community, default_project=True
        ).exists()
        assert community.managers.user_set.filter(pk=acme.owner.pk).exists()
