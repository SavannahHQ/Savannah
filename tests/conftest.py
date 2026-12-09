import datetime
import http.server
import io
import json
import os
import subprocess  # nosec B404
import sys
import threading
import types

import pytest
import requests
from urllib3.response import HTTPResponse

from django.apps import apps
from django.conf import settings
from django.contrib.auth.models import User
from django.core.files.base import ContentFile
from django.core.management import call_command

from corm.models import (
    Channel,
    Community,
    Company,
    Contact,
    Contribution,
    ContributionType,
    Conversation,
    Event,
    EventAttendee,
    Gift,
    GiftType,
    Member,
    Note,
    Opportunity,
    Participant,
    Project,
    Report,
    Source,
    Tag,
    Task,
    UploadedFile,
    WebHook,
)

PASSWORD = "correct-horse-battery-staple"  # nosec B105


def pytest_collection_modifyitems(items):
    """Skip the tests marked for the billing mode this run is not in."""
    billing = apps.is_installed("billing")
    skipped = "billing_off" if billing else "billing_on"
    for item in items:
        if skipped in item.keywords:
            item.add_marker(
                pytest.mark.skip(
                    reason=f"BILLING_ENABLED is {'on' if billing else 'off'}"
                )
            )


def create_community(*, owner, name, api_key):
    """A community that has been imported into for a month, the way a tenant's data looks."""
    now = datetime.datetime.utcnow()
    last_month = now - datetime.timedelta(days=30)

    community = Community.objects.create(
        owner=owner, name=name, status=Community.ACTIVE
    )
    community.bootstrap()
    tag = Tag.objects.create(community=community, name="ambassador", color="1f77b4")
    company = Company.objects.create(
        community=community, name=f"{name} Ltd", website="https://example.com"
    )
    source = Source.objects.create(
        community=community,
        connector="corm.plugins.api",
        name=f"{name} forum",
        icon_name="fas fa-cogs",
        api_key=api_key,
        first_import=last_month,
        last_import=now,
    )
    channel = Channel.objects.create(
        source=source,
        name="general",
        origin_id="general",
        first_import=last_month,
        last_import=now,
    )

    members = []
    for handle in ("ada", "grace", "linus"):
        member = Member.objects.create(
            community=community,
            name=f"{handle.title()} of {name}",
            email_address=f"{handle}@example.com",
            company=company,
            first_seen=last_month,
            last_seen=now,
        )
        member.tags.add(tag)
        Contact.objects.create(
            member=member,
            source=source,
            origin_id=f"{handle}-of-{name.lower()}",
            detail=handle,
            email_address=f"{handle}@example.com",
        )
        members.append(member)
    ada, grace, linus = members

    conversation = Conversation.objects.create(
        community=community,
        source=source,
        channel=channel,
        origin_id="thread-1",
        speaker=ada,
        content=f"How do I get started with {name}?",
        timestamp=now - datetime.timedelta(days=3),
        location="https://example.com/thread-1",
    )
    conversation.tags.add(tag)
    reply = Conversation.objects.create(
        community=community,
        source=source,
        channel=channel,
        origin_id="thread-1-reply",
        speaker=grace,
        content="Welcome! Start with the documentation.",
        timestamp=now - datetime.timedelta(days=2),
        thread_start=conversation,
    )
    for spoken in (conversation, reply):
        for listener in (ada, grace):
            Participant.objects.create(
                community=community,
                conversation=spoken,
                initiator=spoken.speaker,
                member=listener,
                timestamp=spoken.timestamp,
            )
        spoken.update_activity()

    contribution_type = ContributionType.objects.create(
        community=community, source=source, name="Pull Request"
    )
    contribution = Contribution.objects.create(
        community=community,
        source=source,
        channel=channel,
        contribution_type=contribution_type,
        origin_id="pr-1",
        title=f"Fix the {name} installer",
        author=linus,
        timestamp=now - datetime.timedelta(days=1),
    )
    contribution.update_activity()

    event = Event.objects.create(
        community=community,
        source=source,
        channel=channel,
        origin_id="meetup-1",
        title=f"{name} meetup",
        start_timestamp=now - datetime.timedelta(days=7),
        end_timestamp=now - datetime.timedelta(days=7) + datetime.timedelta(hours=2),
    )
    attendance = EventAttendee.objects.create(
        community=community, event=event, member=grace, timestamp=event.start_timestamp
    )
    attendance.update_activity()

    project = Project.objects.create(community=community, name=f"{name} docs", tag=tag)
    project.channels.add(channel)
    task = Task.objects.create(
        community=community,
        project=project,
        owner=owner,
        name=f"Thank Linus for the {name} fix",
        due=now + datetime.timedelta(days=7),
    )
    task.stakeholders.add(linus)
    Note.objects.create(
        member=ada, author=owner, content=f"Met Ada at the {name} meetup."
    )
    gift_type = GiftType.objects.create(
        community=community, name="Sticker pack", contents="Stickers"
    )
    gift = Gift.objects.create(
        community=community,
        member=linus,
        gift_type=gift_type,
        sent_date=now,
        reason="First fix",
    )
    opportunity = Opportunity.objects.create(
        community=community,
        member=grace,
        name=f"{name} conference talk",
        description="Speak about onboarding.",
        contribution_type=contribution_type,
        deadline=now + datetime.timedelta(days=30),
        created_by=owner,
    )
    webhook = WebHook.objects.create(
        community=community,
        user=owner,
        event="Member",
        target="https://example.com/hook",
    )
    upload = UploadedFile.objects.create(
        community=community,
        source=source,
        name="attendees.csv",
        uploaded_by=owner,
        uploaded_to=ContentFile(
            f"Name,Email\nAda of {name},ada@example.com\n".encode(), "attendees.csv"
        ),
    )

    call_command("level_check", community_id=community.id)
    call_command("make_reports", community_id=community.id)
    report = Report.objects.get(community=community, report_type=Report.GROWTH)

    return types.SimpleNamespace(
        community=community,
        owner=owner,
        password=PASSWORD,
        tag=tag,
        company=company,
        source=source,
        channel=channel,
        member=ada,
        contributor=linus,
        event=event,
        project=project,
        task=task,
        gift_type=gift_type,
        gift=gift,
        opportunity=opportunity,
        webhook=webhook,
        upload=upload,
        report=report,
    )


def run_python(*arguments, **environment):
    """Run Python the way an administrator would: in a process of its own.

    The given environment variables are set on top of the suite's. One given as None
    is not set at all.
    """
    environment = {
        **os.environ,
        "DJANGO_SETTINGS_MODULE": "savannah.test_settings",
        **environment,
    }
    return subprocess.run(  # nosec B603
        [sys.executable, *arguments],
        cwd=settings.BASE_DIR,
        env={name: value for name, value in environment.items() if value is not None},
        check=False,
        capture_output=True,
        text=True,
        timeout=600,
    )


@pytest.fixture(autouse=True)
def media_root(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)


@pytest.fixture
def remote_service(monkeypatch, tmp_path):
    """A stand-in for a third-party web service, listening on this machine only.

    Fill `responses` with `(method, path): (content_type, body)`; every request that
    arrives is appended to `requests`. Code under test talks to it over real HTTP, so
    the HTTP libraries the application depends on are exercised and nothing leaves
    the machine.
    """
    # Whatever proxy or AWS profile the developer has configured must not come into it.
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    no_profile = tmp_path / "aws-profile"
    no_profile.touch()
    monkeypatch.setenv("AWS_CONFIG_FILE", str(no_profile))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(no_profile))
    # oauthlib only talks to a token endpoint over plain HTTP when told it may.
    monkeypatch.setenv("OAUTHLIB_INSECURE_TRANSPORT", "1")

    class Handler(http.server.BaseHTTPRequestHandler):
        def respond(self):
            length = int(self.headers.get("Content-Length", 0))
            path = self.path.partition("?")[0]
            service.requests.append(
                types.SimpleNamespace(
                    method=self.command,
                    path=path,
                    headers=self.headers,
                    body=self.rfile.read(length),
                )
            )
            response = service.responses.get((self.command, path))
            content_type, body = response or ("text/plain", b"")
            self.send_response(200 if response else 404)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        do_GET = do_HEAD = do_POST = do_PUT = respond

        def log_message(self, format, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    service = types.SimpleNamespace(
        url=f"http://127.0.0.1:{server.server_address[1]}", responses={}, requests=[]
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield service
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.fixture
def web(monkeypatch):
    """Answers the HTTP requests sent with requests, so none of them reaches the network.

    Fill `responses` with `(method, url): (content_type, body)`, the URL without its
    query string; every request sent is appended to `requests`. Any other request
    raises, and fails the test even if the code under test catches the error.
    Everything above the transport adapter runs as it would for real.
    """
    service = types.SimpleNamespace(responses={}, requests=[], unexpected=[])

    def send(adapter, request, **kwargs):
        service.requests.append(request)
        try:
            content_type, body = service.responses[
                (request.method, request.url.partition("?")[0])
            ]
        except KeyError:
            service.unexpected.append(f"{request.method} {request.url}")
            raise AssertionError(
                f"Unexpected request: {request.method} {request.url}"
            ) from None
        raw = HTTPResponse(
            body=io.BytesIO(body),
            headers={"Content-Type": content_type, "Content-Length": str(len(body))},
            status=200,
            preload_content=False,
        )
        return adapter.build_response(request, raw)

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    yield service
    assert not service.unexpected, f"Unexpected requests: {service.unexpected}"


@pytest.fixture
def paged_web(monkeypatch):
    """Like `web`, for APIs that page or refuse: each URL (without its query string)
    gives the replies in `replies[url]` in turn, then repeats the last one. A reply is
    (status, headers, body), and the body is sent as JSON."""
    service = types.SimpleNamespace(replies={}, requests=[])

    def send(adapter, request, **kwargs):
        url = request.url.partition("?")[0]
        service.requests.append(request.url)
        replies = service.replies.get(url)
        if not replies:
            raise AssertionError(f"Unexpected request: {request.method} {request.url}")
        status, headers, body = replies.pop(0) if len(replies) > 1 else replies[0]
        body = json.dumps(body).encode()
        raw = HTTPResponse(
            body=io.BytesIO(body),
            headers={"Content-Type": "application/json", **headers},
            status=status,
            preload_content=False,
        )
        return adapter.build_response(request, raw)

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    return service


@pytest.fixture
def acme(db):
    """A tenant with no plan limits.

    With billing on it is a demonstration community. With billing off it is active,
    like every other community, and has no limits because no community has any.
    """
    owner = User.objects.create_user("olivia", "olivia@example.com", PASSWORD)
    tenant = create_community(owner=owner, name="Acme", api_key="acme-api-token")
    if apps.is_installed("billing"):
        tenant.community.status = Community.DEMO
        tenant.community.save(update_fields=("status",))
    return tenant


@pytest.fixture
def globex(db):
    """A second tenant, whose owner has no rights over Acme."""
    owner = User.objects.create_user("gordon", "gordon@example.com", PASSWORD)
    return create_community(owner=owner, name="Globex", api_key="globex-api-token")


@pytest.fixture
def owner_client(client, acme):
    client.force_login(acme.owner)
    return client


@pytest.fixture
def globex_client(client, globex):
    client.force_login(globex.owner)
    return client
