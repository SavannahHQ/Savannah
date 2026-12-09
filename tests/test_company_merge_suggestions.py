import datetime

import pytest
from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.messages import get_messages
from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from notifications.models import Notification

from corm.company_matching import domain_stem, name_keys, normalise_name
from corm.models import (
    Company,
    CompanyDomains,
    Member,
    SuggestCompanyMerge,
    Suggestion,
    Tag,
)
from frontendv2.views.suggestions import CompanyMergeSuggestions

pytestmark = pytest.mark.django_db

# Signing in, the menus and the suggestions themselves.
QUERIES_FOR_THE_PAGE = 23


def company(fixture, name, *domains, website=None, members=0):
    created = Company.objects.create(
        community=fixture.community, name=name, website=website
    )
    for domain in domains:
        CompanyDomains.objects.create(company=created, domain=domain)
    now = datetime.datetime.utcnow()
    for number in range(members):
        Member.objects.create(
            community=fixture.community,
            name=f"{name} person {number}",
            company=created,
            first_seen=now,
            last_seen=now,
        )
    return created


def suggest(fixture):
    call_command("make_suggestions", community_id=fixture.community.id)
    return SuggestCompanyMerge.objects.filter(community=fixture.community)


def messages(response):
    """The messages a response left for the next page, as plain text."""
    return [str(message) for message in get_messages(response.wsgi_request)]


def pairs(suggestions):
    return {
        frozenset((s.source_company.name, s.destination_company.name))
        for s in suggestions
    }


def suggested_between(first, second):
    return SuggestCompanyMerge.objects.filter(
        source_company__in=(first, second), destination_company__in=(first, second)
    )


@pytest.mark.parametrize(
    "name, key",
    [
        ("Acquia", "acquia"),
        ("acquia", "acquia"),
        ("Société Générale", "societegenerale"),
        ("ACME, Inc.", "acme"),
        ("Acme GmbH", "acme"),
        ("Acme S.A.", "acme"),
        ("www.Acquia.com", "acquia"),
        ("example.co.uk", "example"),
        ("Drop-Solid", "dropsolid"),
        ("Acme Holdings Ltd Inc", "acmeholdings"),
        ("Limited Brands", "limitedbrands"),
        ("SAS Institute", "sasinstitute"),
        ("IBM", None),
        ("AB Ltd", None),
        ("Inc", None),
        ("", None),
    ],
)
def test_names_are_normalised(name, key):
    assert normalise_name(name) == key


@pytest.mark.parametrize(
    "name, key",
    [
        ("Node.js", "nodejs"),
        ("NodeJS", "nodejs"),
        ("Node", "node"),
        ("Next.js", "nextjs"),
        ("Vue.ts", "vuets"),
        ("Socket.io", "socketio"),
        ("Otter.ai", "otterai"),
        ("Last.fm", "lastfm"),
        ("Acquia.de", "acquiade"),
        ("Acquia.com", "acquia"),
        ("Initech.org", "initech"),
        ("Initech.net", "initech"),
        ("Initech.co", "initech"),
        ("initech.co.uk", "initech"),
        ("www.Initech.dev", "initech"),
    ],
)
def test_a_dotted_name_is_a_domain_only_with_a_real_top_level_domain(name, key):
    assert normalise_name(name) == key


def test_node_js_is_matched_to_nodejs_but_not_to_node(acme):
    dotted = company(acme, "Node.js")
    joined = company(acme, "NodeJS")
    plain = company(acme, "Node")

    suggest(acme)

    assert suggested_between(dotted, joined).exists()
    assert not suggested_between(dotted, plain).exists()
    assert not suggested_between(joined, plain).exists()


def test_generic_words_are_trimmed_only_while_two_words_remain():
    assert name_keys("Aivie Marketing Automation") == {
        "aiviemarketingautomation",
        "aiviemarketing",
    }
    assert name_keys("Acme Marketing") == {"acmemarketing"}
    assert name_keys("Acme Labs") == {"acmelabs"}


@pytest.mark.parametrize(
    "host, stem",
    [
        ("acquia.com", "acquia"),
        ("www.acquia.com", "acquia"),
        ("example.co.uk", "example"),
        ("acme.github.io", None),
        ("ibm.com", None),
    ],
)
def test_domain_stems(host, stem):
    assert domain_stem(host) == stem


def test_the_duplicates_seen_in_real_data_are_suggested(acme):
    company(acme, "acquia")
    company(acme, "Acquia")
    company(acme, "dropsolid")
    company(acme, "Dropsolid")
    company(acme, "linkness")
    company(acme, "Linkness")
    company(acme, "mautic")
    company(acme, "Mautic")
    company(acme, "Mautic")
    company(acme, "Webmecanik")
    company(acme, "Webmecanik")
    company(acme, "Aivie Marketing Automation", "aivie.ch")
    company(acme, "aiviemarketing")

    suggestions = suggest(acme)

    assert pairs(suggestions) == {
        frozenset(("acquia", "Acquia")),
        frozenset(("dropsolid", "Dropsolid")),
        frozenset(("linkness", "Linkness")),
        frozenset(("mautic", "Mautic")),
        frozenset(("Webmecanik",)),
        frozenset(("Aivie Marketing Automation", "aiviemarketing")),
    }
    # The three Mautics are folded into one company, not suggested in a chain.
    mautics = suggestions.filter(source_company__name="Mautic")
    assert mautics.count() == 2
    assert len({s.destination_company_id for s in mautics}) == 1
    aivie = suggestions.get(destination_company__name="Aivie Marketing Automation")
    assert aivie.reason == "Name match: aiviemarketing"


def test_a_shared_domain_is_a_match_whatever_its_case(acme):
    first = company(acme, "Initech", "Initech.com")
    second = company(acme, "Initrode Holdings", "initech.com")

    suggest(acme)
    suggestion = suggested_between(first, second).get()

    assert suggestion.reason == "Domain match: initech.com"


def test_a_public_email_domain_is_never_a_shared_domain(acme):
    assert "gmail.com" in settings.PUBLIC_EMAIL_DOMAINS
    first = company(acme, "Initech", "gmail.com")
    second = company(acme, "Hooli", "GMail.com", website="https://gmail.com")
    third = company(acme, "Gmail")

    suggest(acme)

    assert not suggested_between(first, second).exists()
    assert not suggested_between(second, third).exists()


def test_the_same_website_host_is_a_match(acme):
    first = company(acme, "Initech", website="https://www.initech.com/")
    second = company(acme, "Initrode Holdings", website="http://initech.com")

    suggest(acme)
    suggestion = suggested_between(first, second).get()

    assert suggestion.reason == "Website match: initech.com"


def test_a_website_without_a_scheme_is_a_match(acme):
    first = company(acme, "Initech", website="initech.com")
    second = company(acme, "Initrode", website="https://www.initech.com/")
    third = company(acme, "Hooli", website="www.hooli.com/about")
    fourth = company(acme, "Hooli XYZ", website="http://hooli.com/about/")

    suggest(acme)

    assert suggested_between(first, second).get().reason == (
        "Website match: initech.com"
    )
    assert suggested_between(third, fourth).get().reason == (
        "Website match: hooli.com/about"
    )


@pytest.mark.parametrize(
    "website",
    [
        "N/A",
        "none",
        "-",
        "TBD",
        "javascript:void(0)",
        "mailto:info@initech.com",
        "ftp://initech.com",
    ],
)
def test_a_website_that_is_not_a_web_address_is_not_a_match(acme, website):
    first = company(acme, "Initech", website=website)
    second = company(acme, "Hooli", website=website)

    suggest(acme)

    assert not suggested_between(first, second).exists()


def test_websites_on_a_shared_host_need_the_same_path(acme):
    first = company(acme, "Initech", website="https://github.com/initech")
    second = company(acme, "Hooli", website="https://github.com/hooli")
    third = company(acme, "Initech Open Source", website="https://github.com/initech/")

    suggest(acme)

    assert not suggested_between(first, second).exists()
    assert (
        suggested_between(first, third).get().reason
        == "Website match: github.com/initech"
    )


def test_websites_need_the_whole_path_to_match(acme):
    first = company(acme, "Initech", website="https://example.org/initech/one")
    second = company(acme, "Hooli", website="https://example.org/initech/two")
    third = company(
        acme, "Initech One", website="https://Example.org/initech/one/?ref=x#top"
    )

    suggest(acme)

    assert not suggested_between(first, second).exists()
    assert suggested_between(first, third).get().reason == (
        "Website match: example.org/initech/one"
    )


def test_profiles_on_a_shared_platform_are_not_matched(acme):
    first = company(acme, "Initech", website="https://www.linkedin.com/company/initech")
    second = company(acme, "Hooli", website="https://linkedin.com/company/hooli/")

    suggest(acme)

    assert not suggested_between(first, second).exists()


def test_a_shared_platform_on_its_own_is_not_a_website_match(acme):
    first = company(acme, "Initech", website="https://github.com")
    second = company(acme, "Hooli", website="https://github.com/")
    platform = company(acme, "GitHub")

    suggest(acme)

    assert not suggested_between(first, second).exists()
    assert not suggested_between(first, platform).exists()
    assert not suggested_between(second, platform).exists()


def test_a_shared_platform_domain_gives_no_stem(acme):
    owner = company(acme, "Initech", "github.com")
    platform = company(acme, "GitHub")

    suggest(acme)

    assert not suggested_between(owner, platform).exists()


def test_a_country_subdomain_of_a_shared_platform_is_the_platform(acme):
    first = company(acme, "Initech", website="https://uk.linkedin.com/company/initech")
    second = company(
        acme, "Initrode", website="https://www.linkedin.com/company/initech"
    )
    bare = company(acme, "Hooli", website="https://uk.linkedin.com")
    mobile = company(acme, "Hooli XYZ", website="https://m.linkedin.com/")

    suggest(acme)

    assert suggested_between(first, second).get().reason == (
        "Website match: linkedin.com/company/initech"
    )
    assert not suggested_between(bare, mobile).exists()


def test_a_company_s_own_subdomain_of_a_shared_platform_is_its_website(acme):
    first = company(acme, "Initech", website="https://initech.medium.com")
    second = company(acme, "Initrode", website="https://initech.medium.com/")

    suggest(acme)

    assert suggested_between(first, second).get().reason == (
        "Website match: initech.medium.com"
    )


def test_a_newly_listed_shared_platform_on_its_own_is_not_a_match(acme):
    first = company(acme, "Initech", website="https://meetup.com")
    second = company(acme, "Hooli", website="https://www.meetup.com/")
    platform = company(acme, "Meetup")

    suggest(acme)

    assert not suggested_between(first, second).exists()
    assert not suggested_between(first, platform).exists()
    assert not suggested_between(second, platform).exists()


@pytest.mark.parametrize(
    "website",
    [
        "https://linkedin.com/company",
        "https://linkedin.com/company/",
        "https://linkedin.com/in/",
        "https://facebook.com/pages",
        "https://meetup.com/groups/",
    ],
)
def test_a_shared_platform_needs_more_than_a_fixed_prefix(acme, website):
    first = company(acme, "Initech", website=website)
    second = company(acme, "Hooli", website=website)

    suggest(acme)

    assert not suggested_between(first, second).exists()


def test_a_handle_on_a_shared_platform_is_a_match(acme):
    first = company(acme, "Initech", website="https://medium.com/@initech")
    second = company(acme, "Initrode", website="https://medium.com/@initech/")

    suggest(acme)

    assert suggested_between(first, second).exists()


def test_a_name_that_is_another_company_s_domain_stem_is_a_match(acme):
    named = company(acme, "Hooli")
    owner = company(acme, "Hooli XYZ", "hooli.com")

    suggest(acme)
    suggestion = suggested_between(named, owner).get()

    assert suggestion.reason == "Name match: Hooli (hooli.com)"


def test_a_website_with_a_path_still_gives_its_host_s_stem(acme):
    named = company(acme, "Hooli")
    owner = company(acme, "Hooli XYZ", website="https://www.hooli.com/about/")

    suggest(acme)
    suggestion = suggested_between(named, owner).get()

    assert suggestion.reason == "Name match: Hooli (hooli.com)"


def test_a_name_is_not_matched_to_part_of_a_domain_stem(acme):
    stem_owner = company(acme, "Aivie", "aivie.ch")
    longer = company(acme, "aiviemarketing")

    suggest(acme)

    assert not suggested_between(stem_owner, longer).exists()


def test_a_hosted_website_gives_no_stem(acme):
    github = company(acme, "Github")
    hosted = company(acme, "Initech", website="https://initech.github.io")

    suggest(acme)

    assert not suggested_between(github, hosted).exists()


def test_one_name_containing_another_is_not_a_match(acme):
    # The acme fixture already has "Acme Ltd".
    labs = company(acme, "Acme Labs")
    marketing = company(acme, "Acme Marketing")

    suggest(acme)

    assert not SuggestCompanyMerge.objects.filter(source_company=labs).exists()
    assert not SuggestCompanyMerge.objects.filter(destination_company=labs).exists()
    assert not SuggestCompanyMerge.objects.filter(source_company=marketing).exists()
    assert not SuggestCompanyMerge.objects.filter(
        destination_company=marketing
    ).exists()


def test_a_legal_suffix_is_only_dropped_from_the_end_of_a_name(acme):
    limited = company(acme, "Limited Brands")
    brands = company(acme, "Brands")
    sas = company(acme, "SAS Institute")
    institute = company(acme, "Institute")

    suggest(acme)

    assert not suggested_between(limited, brands).exists()
    assert not suggested_between(sas, institute).exists()


def test_short_names_are_never_matched(acme):
    first = company(acme, "Bit Ltd")
    second = company(acme, "Bit GmbH")
    third = company(acme, "BT")
    fourth = company(acme, "B.T.")

    suggest(acme)

    assert not suggested_between(first, second).exists()
    assert not suggested_between(third, fourth).exists()


def test_different_names_are_not_matched(acme):
    company(acme, "Apex")
    company(acme, "Apix")
    company(acme, "Vertex Systems")
    company(acme, "Vortex Systems")

    assert not suggest(acme).exists()


def test_the_company_with_more_members_is_kept(acme):
    older = company(acme, "Initech", "initech.com", "initech.org", members=1)
    newer = company(acme, "initech", members=2)

    suggest(acme)
    suggestion = suggested_between(older, newer).get()

    assert suggestion.destination_company == newer
    assert suggestion.source_company == older


def test_a_staff_company_is_kept_ahead_of_one_with_more_members(acme):
    staff = company(acme, "Initech", members=1)
    staff.is_staff = True
    staff.save()
    tagged = company(acme, "initech", members=3)
    tagged.tag = Tag.objects.create(
        community=acme.community, name="initech", color="ff0000"
    )
    tagged.save()
    bigger = company(acme, "INITECH", members=5)

    suggest(acme)

    assert suggested_between(staff, tagged).get().destination_company == staff
    assert suggested_between(staff, bigger).get().destination_company == staff


def test_a_tagged_company_is_kept_ahead_of_one_with_more_members(acme):
    tagged = company(acme, "Initech", members=1)
    tagged.tag = Tag.objects.create(
        community=acme.community, name="initech", color="ff0000"
    )
    tagged.save()
    bigger = company(acme, "initech", members=3)

    suggest(acme)

    assert suggested_between(tagged, bigger).get().destination_company == tagged


def test_accepting_keeps_the_merged_company_s_staff_flag_and_tag(acme):
    kept = company(acme, "Initech", members=1)
    merged = company(acme, "initech", members=1)
    merged.is_staff = True
    merged.tag = Tag.objects.create(
        community=acme.community, name="initech", color="ff0000"
    )
    merged.save()
    suggestion = SuggestCompanyMerge.objects.create(
        community=acme.community, source_company=merged, destination_company=kept
    )

    kept_member = kept.member_set.get()

    suggestion.accept(acme.owner)

    kept.refresh_from_db()
    assert kept.is_staff
    assert kept.tag == merged.tag
    assert merged.tag in kept_member.tags.all()


def merge_suggestion(fixture, source, destination):
    return SuggestCompanyMerge.objects.create(
        community=fixture.community,
        source_company=source,
        destination_company=destination,
    )


def test_merging_in_a_staff_company_makes_members_staff_unless_set_by_hand(acme):
    kept = company(acme, "Initech", members=3)
    automatic, by_hand, bot = kept.member_set.order_by("id")
    by_hand.auto_update_role = False
    by_hand.save()
    bot.role = Member.BOT
    bot.save()
    merged = company(acme, "initech", members=1)
    moved = merged.member_set.get()
    merged.is_staff = True
    merged.save()

    merge_suggestion(acme, merged, kept).accept(acme.owner)

    roles = dict(Member.objects.filter(company=kept).values_list("id", "role"))
    assert roles == {
        automatic.id: Member.STAFF,
        by_hand.id: Member.COMMUNITY,
        bot.id: Member.BOT,
        moved.id: Member.STAFF,
    }


def test_members_merged_into_a_tagged_company_get_its_tag(acme):
    kept = company(acme, "Initech", members=1)
    kept.tag = Tag.objects.create(community=acme.community, name="kept", color="00ff00")
    kept.save()
    merged = company(acme, "initech", members=2)
    moved = list(merged.member_set.all())

    merge_suggestion(acme, merged, kept).accept(acme.owner)

    for member in moved:
        assert kept.tag in member.tags.all()


def test_a_merge_that_fails_changes_nothing(acme, monkeypatch):
    kept = company(acme, "Initech", members=1)
    kept_member = kept.member_set.get()
    merged = company(acme, "initech", members=1)
    merged.is_staff = True
    merged.tag = Tag.objects.create(
        community=acme.community, name="merged", color="ff0000"
    )
    merged.save()
    suggestion = merge_suggestion(acme, merged, kept)

    def fail(self, other):
        raise RuntimeError("merge failed")

    monkeypatch.setattr(Company, "merge_with", fail)
    with pytest.raises(RuntimeError):
        suggestion.accept(acme.owner)

    kept.refresh_from_db()
    kept_member.refresh_from_db()
    assert not kept.is_staff
    assert kept.tag is None
    assert kept_member.role == Member.COMMUNITY
    assert not kept_member.tags.filter(id=merged.tag_id).exists()
    assert Company.objects.filter(id=merged.id).exists()


def test_accepting_keeps_the_kept_company_s_own_tag(acme):
    kept = company(acme, "Initech")
    kept.tag = Tag.objects.create(community=acme.community, name="kept", color="00ff00")
    kept.save()
    merged = company(acme, "initech")
    merged.tag = Tag.objects.create(
        community=acme.community, name="merged", color="ff0000"
    )
    merged.save()
    suggestion = SuggestCompanyMerge.objects.create(
        community=acme.community, source_company=merged, destination_company=kept
    )

    suggestion.accept(acme.owner)

    kept.refresh_from_db()
    assert kept.tag.name == "kept"
    assert not kept.is_staff


def test_with_as_many_members_the_company_with_more_domains_is_kept(acme):
    older = company(acme, "Initech", members=1)
    newer = company(acme, "initech", "initech.com", members=1)

    suggest(acme)
    suggestion = suggested_between(older, newer).get()

    assert suggestion.destination_company == newer


def test_with_nothing_else_between_them_the_older_company_is_kept(acme):
    older = company(acme, "initech", "initech.com")
    newer = company(acme, "Initech", "initech.org")

    suggest(acme)
    suggestion = suggested_between(older, newer).get()

    assert suggestion.destination_company == older


def test_a_rejected_pair_is_not_suggested_again(acme):
    first = company(acme, "Initech", members=2)
    second = company(acme, "initech")
    suggest(acme)
    suggestion = suggested_between(first, second).get()
    suggestion.reject(acme.owner)

    suggest(acme)

    assert suggested_between(first, second).get().status == Suggestion.REJECTED


def test_a_pair_is_not_suggested_again_in_the_other_direction(acme):
    first = company(acme, "Initech", members=2)
    second = company(acme, "initech")
    SuggestCompanyMerge.objects.create(
        community=acme.community,
        source_company=first,
        destination_company=second,
        status=Suggestion.REJECTED,
    )

    suggest(acme)

    assert suggested_between(first, second).count() == 1


def test_a_pending_pair_is_not_suggested_twice(acme):
    first = company(acme, "Initech")
    second = company(acme, "initech")

    suggest(acme)
    suggest(acme)

    assert suggested_between(first, second).count() == 1


def test_managers_are_told_about_new_suggestions(acme):
    company(acme, "Initech")
    company(acme, "initech")

    suggest(acme)

    notification = Notification.objects.get(
        recipient=acme.owner, verb="has 1 new company merge suggestion"
    )
    assert notification.data["link"] == reverse(
        "company_merge_suggestions", kwargs={"community_id": acme.community.id}
    )


def test_accepting_moves_members_and_domains_into_the_kept_company(acme):
    kept = company(acme, "Initech", "initech.com", members=2)
    merged = company(acme, "initech", "initech.org", members=1)
    suggest(acme)
    suggestion = suggested_between(kept, merged).get()

    suggestion.accept(acme.owner)

    assert not Company.objects.filter(id=merged.id).exists()
    assert not SuggestCompanyMerge.objects.filter(id=suggestion.id).exists()
    assert kept.member_set.count() == 3
    assert set(kept.domains.values_list("domain", flat=True)) == {
        "initech.com",
        "initech.org",
    }


@pytest.fixture
def pending(acme):
    kept = company(acme, "Initech", "initech.com", members=2)
    merged = company(acme, "initech", "initech.org", members=1)
    suggest(acme)
    return suggested_between(kept, merged).get()


def page(fixture):
    return reverse(
        "company_merge_suggestions", kwargs={"community_id": fixture.community.id}
    )


def unchanged(suggestion):
    suggestion.refresh_from_db()
    return (
        suggestion.status is None
        and Company.objects.filter(id=suggestion.source_company_id).exists()
    )


def test_managers_see_both_sides_of_each_suggestion(acme, pending, client):
    manager = User.objects.create_user("mia", "mia@example.com", "pw")
    manager.groups.add(acme.community.managers)
    client.force_login(manager)

    response = client.get(page(acme))

    assert response.status_code == 200
    content = response.content.decode()
    for side, members, domain in (
        (pending.source_company, "1 member", "initech.org"),
        (pending.destination_company, "2 members", "initech.com"),
    ):
        assert reverse("company_profile", kwargs={"company_id": side.id}) in content
        assert members in content
        assert domain in content
    assert pending.reason in content


def make_suggestions(fixture, count):
    for number in range(count):
        SuggestCompanyMerge.objects.create(
            community=fixture.community,
            source_company=company(
                fixture, f"Initech {number}", f"initech{number}.org", members=1
            ),
            destination_company=company(fixture, f"Initech {number} Group", members=2),
            reason=f"Suggestion {number}",
        )


@pytest.mark.parametrize("count", [1, 10])
def test_the_page_takes_the_same_queries_however_many_suggestions(
    acme, owner_client, django_assert_max_num_queries, count
):
    make_suggestions(acme, count)

    with django_assert_max_num_queries(QUERIES_FOR_THE_PAGE):
        response = owner_client.get(page(acme))

    assert response.content.decode().count('name="selected"') == count


def test_the_page_shows_only_the_newest_suggestions(acme, owner_client, monkeypatch):
    monkeypatch.setattr(CompanyMergeSuggestions, "MAX_SHOWN", 2)
    make_suggestions(acme, 3)

    content = owner_client.get(page(acme)).content.decode()

    assert content.count('name="selected"') == 2
    assert "Suggestion 2" in content and "Suggestion 0" not in content
    assert "Showing the newest <b>2</b> of <b>3</b> suggestions" in content


def test_a_get_never_changes_anything(acme, pending, owner_client):
    response = owner_client.get(
        page(acme), {"accept": "1", "selected": pending.id, "reject": pending.id}
    )

    assert response.status_code == 200
    assert unchanged(pending)


def test_signed_out_visitors_are_sent_to_sign_in(acme, pending, client):
    response = client.post(page(acme), {"reject": pending.id})

    assert response.status_code == 302
    assert reverse("login") in response["Location"]
    assert unchanged(pending)


def test_a_post_without_a_csrf_token_is_refused(acme, pending):
    client = Client(enforce_csrf_checks=True)
    client.force_login(acme.owner)

    response = client.post(page(acme), {"accept": "1", "selected": pending.id})

    assert response.status_code == 403
    assert unchanged(pending)


def test_rejecting_a_suggestion(acme, pending, owner_client):
    response = owner_client.post(page(acme), {"reject": pending.id})

    pending.refresh_from_db()
    assert pending.status == Suggestion.REJECTED
    assert pending.actioned_by == acme.owner
    assert messages(response) == ["Suggestion rejected, you won't see it again"]


def test_accepting_selected_suggestions(acme, pending, owner_client):
    kept = pending.destination_company
    response = owner_client.post(page(acme), {"accept": "1", "selected": [pending.id]})

    assert not Company.objects.filter(id=pending.source_company_id).exists()
    assert kept.member_set.count() == 3
    assert messages(response) == ["<b>1</b> Company has been merged"]


def test_a_batch_skips_a_suggestion_an_earlier_merge_removed(acme, owner_client):
    first = company(acme, "Initech", members=1)
    second = company(acme, "Initrode", members=2)
    third = company(acme, "Intertrode", members=3)
    second_into_third = SuggestCompanyMerge.objects.create(
        community=acme.community, source_company=second, destination_company=third
    )
    first_into_second = SuggestCompanyMerge.objects.create(
        community=acme.community, source_company=first, destination_company=second
    )

    response = owner_client.post(
        page(acme),
        {"accept": "1", "selected": [second_into_third.id, first_into_second.id]},
    )

    assert response["Location"] == page(acme)
    assert not Company.objects.filter(id=second.id).exists()
    assert third.member_set.count() == 5
    assert Company.objects.filter(id=first.id).exists()
    assert not SuggestCompanyMerge.objects.filter(id=first_into_second.id).exists()
    assert messages(response) == ["<b>1</b> Company has been merged"]


@pytest.mark.parametrize("malformed", ["abc", str(2**31), str(2**63)])
def test_a_batch_with_a_malformed_id_changes_nothing(
    acme, pending, owner_client, malformed
):
    response = owner_client.post(
        page(acme), {"accept": "1", "selected": [pending.id, malformed]}
    )

    assert response.status_code == 404
    assert unchanged(pending)


def test_a_rejected_suggestion_cannot_be_accepted(acme, pending, owner_client):
    pending.reject(acme.owner)

    response = owner_client.post(page(acme), {"accept": "1", "selected": [pending.id]})

    assert response["Location"] == page(acme)
    assert messages(response) == [
        "Those suggestions have already been accepted or rejected"
    ]
    pending.refresh_from_db()
    assert pending.status == Suggestion.REJECTED
    assert Company.objects.filter(id=pending.source_company_id).exists()


def test_accepting_the_same_batch_twice_says_it_was_dealt_with(
    acme, pending, owner_client
):
    form = {"accept": "1", "selected": [pending.id]}
    owner_client.post(page(acme), form)

    response = owner_client.post(page(acme), form)

    assert response["Location"] == page(acme)
    # The last message is the one about the second submission.
    assert messages(response)[-1] == (
        "Those suggestions have already been accepted or rejected"
    )
    assert pending.destination_company.member_set.count() == 3


def test_rejecting_a_suggestion_twice_says_it_was_dealt_with(
    acme, pending, owner_client
):
    owner_client.post(page(acme), {"reject": pending.id})

    response = owner_client.post(page(acme), {"reject": pending.id})

    assert response["Location"] == page(acme)
    assert messages(response)[-1] == (
        "That suggestion has already been accepted or rejected"
    )
    pending.refresh_from_db()
    assert pending.status == Suggestion.REJECTED


def test_rejecting_a_malformed_id_is_not_found(acme, pending, owner_client):
    for malformed in ("abc", "", "-1", "0", str(2**31), str(2**63)):
        assert owner_client.post(page(acme), {"reject": malformed}).status_code == 404
    assert unchanged(pending)


def test_accepting_an_id_with_no_suggestion_says_it_was_dealt_with(
    acme, pending, owner_client
):
    missing = SuggestCompanyMerge.objects.order_by("-id").first().id + 1000

    response = owner_client.post(page(acme), {"accept": "1", "selected": [missing]})

    assert response["Location"] == page(acme)
    assert messages(response) == [
        "Those suggestions have already been accepted or rejected"
    ]
    assert unchanged(pending)


def test_rejecting_an_id_with_no_suggestion_says_it_was_dealt_with(
    acme, pending, owner_client
):
    missing = SuggestCompanyMerge.objects.order_by("-id").first().id + 1000

    response = owner_client.post(page(acme), {"reject": missing})

    assert response["Location"] == page(acme)
    assert messages(response) == [
        "That suggestion has already been accepted or rejected"
    ]
    assert unchanged(pending)


def test_accepting_nothing_says_so(acme, pending, owner_client):
    response = owner_client.post(page(acme), {"accept": "1"})

    assert messages(response) == ["You haven't selected any merge suggestions"]
    assert unchanged(pending)


def test_the_companies_page_counts_merge_suggestions(acme, owner_client):
    companies = reverse("companies", kwargs={"community_id": acme.community.id})
    assert page(acme) not in owner_client.get(companies).content.decode()

    company(acme, "Initech")
    company(acme, "initech")
    suggest(acme)

    content = owner_client.get(companies).content.decode()
    assert "You have <b>1</b>" in content
    assert f'<a href="{page(acme)}">company merge suggestion</a>' in content


def test_nothing_is_suggested_with_company_suggestions_turned_off(acme):
    acme.community.suggest_company = False
    acme.community.save()
    company(acme, "Initech")
    company(acme, "initech")

    assert not suggest(acme).exists()
