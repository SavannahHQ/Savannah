import pytest

from django.urls import reverse

from corm.models import Community

from test_pages import COMMUNITY_PAGES

pytestmark = pytest.mark.django_db

# Downloads, data for charts and form fragments: served without the page around them.
FRAGMENTS = {
    "companies_csv",
    "company_tag_form",
    "connections_json",
    "contributors_csv",
    "event_tag_form",
    "events_csv",
    "member_lookup",
    "members_csv",
    "members_json",
    "projects_json",
}
FULL_PAGES = [name for name in COMMUNITY_PAGES if name not in FRAGMENTS]
SUBSCRIPTION_PAGES = ["community_settings", "managers"]
# The statuses a community only leaves through billing.
WAITING_FOR_BILLING = [Community.SETUP, Community.SUSPENDED, Community.DEACTIVE]


@pytest.mark.billing_off
class TestPagesWithBillingOff:
    @pytest.mark.parametrize("name", COMMUNITY_PAGES)
    def test_page_has_no_billing_menu_or_subscription_card(
        self, owner_client, acme, name
    ):
        """No page of a community offers its owner anything to do with billing."""
        response = owner_client.get(
            reverse(name, kwargs={"community_id": acme.community.pk})
        )

        page = response.content.decode()
        assert response.status_code == 200
        assert "/billing/" not in page
        assert "Billing" not in page
        assert "Subscription" not in page

    @pytest.mark.parametrize("status", WAITING_FOR_BILLING)
    def test_inactive_community_says_how_to_activate_it(
        self, owner_client, acme, status
    ):
        """A community that billing left inactive points at the admin, not at billing."""
        Community.objects.filter(pk=acme.community.pk).update(status=status)

        response = owner_client.get(
            reverse("dashboard", kwargs={"community_id": acme.community.pk})
        )

        page = response.content.decode()
        assert response.status_code == 200
        assert "Savannah is not importing data for this community" in page
        assert "change the status to Active in the admin" in page
        assert "/billing/" not in page


@pytest.mark.billing_on
class TestPagesWithBillingOn:
    @pytest.mark.parametrize("name", FULL_PAGES)
    def test_page_has_billing_menu_for_the_owner(self, owner_client, acme, name):
        """Every page of a community links its owner to the billing account."""
        response = owner_client.get(
            reverse(name, kwargs={"community_id": acme.community.pk})
        )

        assert (
            reverse(
                "billing:manage_account", kwargs={"community_id": acme.community.pk}
            )
            in response.content.decode()
        )

    @pytest.mark.parametrize("name", SUBSCRIPTION_PAGES)
    def test_page_has_subscription_card(self, globex_client, globex, name):
        """A community without a subscription is offered the sign-up."""
        response = globex_client.get(
            reverse(name, kwargs={"community_id": globex.community.pk})
        )

        page = response.content.decode()
        assert "Subscription" in page
        assert (
            reverse("billing:signup_org", kwargs={"community_id": globex.community.pk})
            in page
        )

    @pytest.mark.parametrize(
        "status,link",
        [
            (Community.SETUP, "billing:signup_org"),
            (Community.SUSPENDED, "billing:manage_account"),
            (Community.DEACTIVE, "billing:signup_subscribe"),
        ],
    )
    def test_inactive_community_links_to_billing(
        self, owner_client, acme, status, link
    ):
        """A community that is not active tells its owner where to subscribe or pay."""
        Community.objects.filter(pk=acme.community.pk).update(status=status)

        response = owner_client.get(
            reverse("dashboard", kwargs={"community_id": acme.community.pk})
        )

        page = response.content.decode()
        assert reverse(link, kwargs={"community_id": acme.community.pk}) in page
        assert "Savannah is not importing data for this community" not in page
