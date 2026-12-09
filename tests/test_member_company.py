import datetime

from corm.models import Company, Member


def new_member(acme, name="kim", role=Member.COMMUNITY):
    now = datetime.datetime.utcnow()
    return Member.objects.create(
        community=acme.community, name=name, role=role, first_seen=now, last_seen=now
    )


def staff_company(acme):
    company = acme.company
    company.is_staff = True
    company.tag = acme.tag
    company.save()
    return company


def test_joining_a_staff_company_makes_a_member_staff_and_tags_them(acme):
    member = new_member(acme)

    member.set_company(staff_company(acme))

    member.refresh_from_db()
    assert member.role == Member.STAFF
    assert acme.tag in member.tags.all()


def test_leaving_a_staff_company_removes_its_tag_and_staff_role(acme):
    member = new_member(acme)
    member.set_company(staff_company(acme))

    member.set_company(None)

    member.refresh_from_db()
    assert member.company is None
    assert member.role == Member.COMMUNITY
    assert acme.tag not in member.tags.all()


def test_removing_the_company_of_a_member_without_one_changes_nothing(acme):
    member = new_member(acme)

    member.set_company(None)

    member.refresh_from_db()
    assert member.company is None
    assert member.role == Member.COMMUNITY


def test_a_company_without_a_tag_can_be_joined_and_left(acme):
    company = Company.objects.create(community=acme.community, name="Initech")
    member = new_member(acme)

    member.set_company(company)
    member.refresh_from_db()
    assert member.company == company
    assert not member.tags.exists()

    member.set_company(None)
    member.refresh_from_db()
    assert member.company is None


def test_leaving_a_staff_company_leaves_a_bot_as_a_bot(acme):
    member = new_member(acme, role=Member.BOT)
    member.set_company(staff_company(acme))

    member.set_company(None)

    member.refresh_from_db()
    assert member.role == Member.BOT


def test_leaving_a_company_that_is_not_staff_keeps_a_staff_role(acme):
    company = Company.objects.create(community=acme.community, name="Initech")
    member = new_member(acme, role=Member.STAFF)
    member.set_company(company)

    member.set_company(None)

    member.refresh_from_db()
    assert member.role == Member.STAFF
