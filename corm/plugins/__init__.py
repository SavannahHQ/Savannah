import datetime
import logging
import re
import subprocess
import requests
import urllib.parse
from importlib import import_module
from time import sleep
from corm.models import Member, MemberWatch, Contact, Conversation, Contribution, Participant, ManagerProfile, Event, EventAttendee, Company, SourceGroup, CompanyDomains, Hyperlink, Source
from corm.connectors import ConnectionManager
from corm.email import EmailMessage
from corm.plugins.exceptions import AuthCheckInconclusive, AuthenticationFailed
from django.conf import settings
from django.contrib import messages
from django.db.models import Q
from django.shortcuts import redirect, render, reverse
from django.utils.html import format_html
from django.contrib.contenttypes.models import ContentType
from notifications.signals import notify
from notifications.models import Notification

# URL_MATCHER = re.compile(r"(?i)\b((?:https?://|www\d{0,3}[.]|[a-z0-9.\-]+[.][a-z]{2,4}/)(?:[^\s\|()<>]+|\(([^\s\|()<>]+|(\([^\s\|()<>]+\)))*\))+(?:\(([^\s\|()<>]+|(\([^\s\|()<>]+\)))*\)|[^\s\|`!()\[\]{};:'\".,<>?«»“”‘’]))")
URL_MATCHER = re.compile(r"(https?://[0-9a-zA-Z.-]+(:[0-9]+)?(/[^\s|()<>'\"]*)?)")

def install_plugins():
    for plugin in settings.CORM_PLUGINS:
        plugin_module, plugin_name = plugin.rsplit(".", maxsplit=1)
        module = import_module(plugin_module)
        plugin_class = getattr(module, plugin_name, None)
        if plugin_class is not None:
            print("Loaded plugin: %s" % plugin)
            ConnectionManager.add_plugin(plugin_module, plugin_class())
        else:
            print("Failed to load plugin: %s" % plugin)

AUTH_KIND_OAUTH = 'oauth'
AUTH_KIND_KEY = 'key'
AUTH_KIND_NONE = 'none'


def auth_check_timeout():
    """Seconds a sign-in check waits for a service before giving up."""
    return getattr(settings, 'AUTH_CHECK_TIMEOUT', 10)


def answer_rejects_sign_in(resp):
    """Whether a service's answer says it no longer accepts the sign-in."""
    return resp.status_code == 401


CHECK_INCONCLUSIVE = 'inconclusive'

logger = logging.getLogger(__name__)


def check_source_auth(source, after_reconnect=False):
    """Check a source's sign-in with its connector and record the outcome on it.

    Returns (outcome, reason): outcome is Source.AUTH_OK, Source.AUTH_FAILING or
    CHECK_INCONCLUSIVE, and reason is fixed text, or None when the sign-in works.
    after_reconnect uses the connector's check for a sign-in that has just been
    given to the source, which may be stricter.
    """
    plugin = source.plugin
    try:
        if plugin is not None and after_reconnect:
            plugin.check_reconnected_auth(source)
        elif plugin is not None:
            plugin.check_auth(source)
    except AuthenticationFailed as e:
        source.record_auth(source.AUTH_FAILING, e.message)
        return source.AUTH_FAILING, e.message
    except AuthCheckInconclusive as e:
        reason = e.reason
    except Exception as e:  # noqa: BLE001 - a check must report back, whatever the connector raised
        logger.warning("Sign-in check for source %s raised %s", source.pk, type(e).__name__)
        reason = "The check could not be completed"
    else:
        source.record_auth(source.AUTH_OK)
        return source.AUTH_OK, None
    # The check could not tell, so the status and its reason stay as they were.
    source.record_auth_checked()
    return CHECK_INCONCLUSIVE, reason


# Reconnecting a source: the sign-ins page records which source is being reconnected
# and sends the manager to the connector's sign-in with ?reconnect=<source id>. When
# that sign-in starts, it records its oauth_state with the pending reconnect. A later
# sign-in for the same connector replaces that state if it carries the same
# ?reconnect, or drops the pending reconnect if it does not. The callback reconnects
# the source only while the session's oauth_state is the one recorded.
RECONNECT_SESSION_KEY = 'source_reconnect'
RECONNECT_LIFETIME = datetime.timedelta(minutes=15)
RECONNECT_PARAMETER = 'reconnect'
# pending_reconnect's answer when this sign-in was started as a reconnect that can no
# longer be finished: it has expired, or the source or its community has changed.
RECONNECT_EXPIRED = object()


def user_manages(user, community):
    if not user.is_authenticated:
        return False
    if user.is_superuser or community.owner_id == user.pk:
        return True
    return community.managers_id is not None and user.groups.filter(pk=community.managers_id).exists()


def start_reconnect(request, source, enable=False):
    """Remember that the next sign-in with this source's connector is for this source."""
    request.session[RECONNECT_SESSION_KEY] = {
        'source': source.pk,
        'community': source.community_id,
        'connector': source.connector,
        'enable': bool(enable),
        'expires': (datetime.datetime.utcnow() + RECONNECT_LIFETIME).timestamp(),
        'state': None,
    }


def reconnect_url(auth_url, source):
    """Where to send a manager to sign in again for this source."""
    return '%s?%s' % (auth_url, urllib.parse.urlencode({RECONNECT_PARAMETER: source.pk}))


def _reconnect_source(request, pending, connector):
    """The source a pending reconnect is for, if it is still current and allowed."""
    if not pending or pending.get('connector') != connector:
        return None
    if pending.get('expires', 0) <= datetime.datetime.utcnow().timestamp():
        return None
    if pending.get('community') != request.session.get('community'):
        return None
    source = Source.objects.filter(pk=pending.get('source'), community_id=pending.get('community'), connector=connector).select_related('community').first()
    if source is None or not user_manages(request.user, source.community):
        return None
    return source


def requested_reconnect(request, connector):
    """The source this request to start a sign-in is reconnecting, or None for an ordinary add."""
    pending = request.session.get(RECONNECT_SESSION_KEY)
    if not pending or str(pending.get('source')) != request.GET.get(RECONNECT_PARAMETER):
        return None
    return _reconnect_source(request, pending, connector)


def bind_reconnect(request, connector):
    """Tie a requested reconnect to the sign-in just started; any other sign-in drops it.

    Call it once the connector has stored the new sign-in's oauth_state.
    """
    pending = request.session.get(RECONNECT_SESSION_KEY)
    if not pending or pending.get('connector') != connector:
        return
    if requested_reconnect(request, connector) is None:
        request.session.pop(RECONNECT_SESSION_KEY, None)
        return
    pending['state'] = request.session.get('oauth_state')
    request.session[RECONNECT_SESSION_KEY] = pending


def pending_reconnect(request, connector):
    """The source this sign-in's callback should reconnect, or None to add as usual.

    RECONNECT_EXPIRED when the sign-in was started as a reconnect that can no longer
    be finished; finish_reconnect then changes and adds nothing.
    """
    pending = request.session.get(RECONNECT_SESSION_KEY)
    if not pending or pending.get('connector') != connector:
        return None
    source = None
    started_as_reconnect = False
    if pending.get('state') and pending.get('state') == request.session.get('oauth_state'):
        started_as_reconnect = True
        source = _reconnect_source(request, pending, connector)
    if source is None:
        request.session.pop(RECONNECT_SESSION_KEY, None)
        if started_as_reconnect:
            return RECONNECT_EXPIRED
    return source


def report_sign_in(request, source, done, account_name=None):
    """Check a source's new sign-in and tell the manager how it went."""
    outcome, reason = check_source_auth(source, after_reconnect=True)
    what = format_html("{} <b>{}</b>", done, source.name)
    if account_name:
        what = format_html("{} as <b>{}</b>", what, account_name)
    if outcome == Source.AUTH_OK:
        messages.success(request, format_html("{}. Its sign-in is working.", what))
    elif outcome == Source.AUTH_FAILING:
        messages.error(request, format_html("{}, but the service still refuses the sign-in: {}", what, reason))
    else:
        messages.warning(request, format_html("{}. Savannah could not check the sign-in just now: {}", what, reason))


def finish_reconnect(request, source, auth_secret, account=None, server=None, account_name=None, auth_refresh=None, auth_expires=None):
    """Give the source being reconnected its new sign-in, then return to the sign-ins page.

    account is the workspace, server or account the new sign-in belongs to, for
    connectors whose source is tied to one. A sign-in for a different one changes
    nothing. account_name is how to name the signed-in account to the manager.
    auth_refresh and auth_expires are the new sign-in's refresh token and expiry,
    for connectors that keep them on the source; None for one that does not expire.
    """
    if source is RECONNECT_EXPIRED:
        messages.error(request, "The reconnect had expired, so Savannah changed and added nothing. Please start it again from this page.")
        return redirect('source_auth', community_id=request.session['community'])
    pending = request.session.pop(RECONNECT_SESSION_KEY, None) or {}
    page = reverse('source_auth', kwargs={'community_id': source.community_id})
    if account is not None and source.auth_id and str(account) != source.auth_id:
        messages.error(request, format_html("You signed in to a different account from the one <b>{}</b> uses, so it was not changed.", source.name))
        return redirect(page)
    source.auth_secret = auth_secret
    source.auth_refresh = auth_refresh
    source.auth_expires = auth_expires
    # The old status was for the old sign-in; the check below records the new one's.
    # A failure of the new sign-in is a new failure, so it alerts again.
    source.auth_status = Source.AUTH_UNKNOWN
    source.auth_error = None
    source.auth_alerted = None
    fields = ['auth_secret', 'auth_refresh', 'auth_expires', 'auth_status', 'auth_error', 'auth_alerted']
    if server and server != source.server:
        source.server = server
        fields.append('server')
    if pending.get('enable') and not source.enabled:
        if source.community.management.can_add_source():
            source.enabled = True
            fields.append('enabled')
        else:
            messages.warning(request, format_html("<b>{}</b> was left disabled because the community has as many sources as its plan allows.", source.name))
    source.save(update_fields=fields)
    report_sign_in(request, source, "Reconnected", account_name)
    return redirect(page)


def find_existing_source(candidate):
    """The community's source for the same account or organisation as candidate, if any.

    Disabled sources count. Which fields identify the account is up to the plugin.
    """
    plugin = ConnectionManager.CONNECTOR_PLUGINS.get(candidate.connector)
    fields = plugin.get_source_identity_fields() if plugin is not None else ('auth_id', 'server')
    sources = Source.objects.filter(community_id=candidate.community_id, connector=candidate.connector)
    if candidate.pk:
        sources = sources.exclude(pk=candidate.pk)
    ignores_case = plugin is not None and plugin.source_identity_ignores_case
    for field in fields:
        value = getattr(candidate, field)
        if field == 'server' and value:
            server = value.rstrip('/')
            sources = sources.filter(Q(server__iexact=server) | Q(server__iexact=server + '/'))
        elif value in (None, ''):
            sources = sources.filter(Q(**{field + '__isnull': True}) | Q(**{field: ''}))
        elif ignores_case:
            sources = sources.filter(**{field + '__iexact': value})
        else:
            sources = sources.filter(**{field: value})
    return sources.order_by('pk').first()


def offer_existing_source(request, view, existing):
    """Instead of adding a source a second time, offer to reconnect the one there is."""
    context = view.context
    context.update({'existing_source': existing, 'existing_kind': existing.auth_kind})
    return render(request, 'savannahv2/source_exists.html', context)


def update_existing_source(request, existing, auth_secret, server=None):
    """A sign-in for an account the community already has a source for updates that source."""
    existing.auth_secret = auth_secret
    fields = ['auth_secret']
    if server and server != existing.server:
        existing.server = server
        fields.append('server')
    existing.save(update_fields=fields)
    messages.info(request, format_html("<b>{}</b> was already connected, so Savannah updated its sign-in instead of adding it again.", existing.name))
    if not existing.enabled:
        messages.info(request, format_html("<b>{}</b> is disabled. Enable it below to start importing from it again.", existing.name))
    report_sign_in(request, existing, "Updated")
    return redirect('sources', community_id=existing.community_id)


class MemberWatchEmail(EmailMessage):
    def __init__(self, watch, convo=None):
        super(MemberWatchEmail, self).__init__(watch.manager, watch.member.community)
        self.subject = "Watched member %s has been active" % watch.member.name
        self.category = "member_watch"
        self.context.update({
            'watch': watch,
            'convo': convo,
        })

        self.text_body = "emails/watched_member_seen.txt"
        self.html_body = "emails/watched_member_seen.html"

class BasePlugin:

    def __init__(self):
        pass

    def get_icon_name(self):
        return 'fas fa-cogs'

    def get_auth_url(self):
        return ''

    def get_identity_url(self, contact):
        return None

    def get_company_url(self, group):
        return None
        
    def get_channel_url(self, channel):
        return None
        
    def get_connector(self):
        return self.__class__.__module__

    def get_source_type_name(self):
        return self.__class__.__name__

    def get_import_command_name(self):
        return None

    def get_source_importer(self, source):
        raise NotImplementedError

    def search_channels(self, source, text):
        matching = []
        for channel in self.get_channels(source):
            if text in channel['name']:
                matching.append(channel)
        return matching
                
    def get_channels(self, source):
        return []
        
    def get_channel_add_warning(self, channel):
        return None

    def get_auth_kind(self):
        """How a source signs in to its service: AUTH_KIND_OAUTH, AUTH_KIND_KEY or AUTH_KIND_NONE."""
        return AUTH_KIND_NONE

    def get_source_identity_fields(self):
        """The Source fields that say which account or organisation a source is for."""
        return ('auth_id', 'server')

    # Whether the service treats the account or organisation name in auth_id
    # without regard to case. Opaque ids are matched exactly.
    source_identity_ignores_case = False

    def check_reconnected_auth(self, source):
        """Check a sign-in that has just been given to the source.

        Connectors whose sign-in belongs to a person can check here that it reaches the
        organisation the source is for.
        """
        self.check_auth(source)

    # Whether a check's reason may quote the HTTP status. Connectors whose server the
    # user typed in leave it out.
    auth_check_shows_status = True

    def check_auth(self, source):
        """Make one cheap signed-in request to the service.

        Returns None when the sign-in works, raises AuthenticationFailed when the
        service refuses it, and AuthCheckInconclusive when it cannot tell.
        """
        return

    def rejects_sign_in(self, resp):
        """Whether the service's answer says it no longer accepts the sign-in."""
        return answer_rejects_sign_in(resp)

    def accepts_sign_in(self, resp):
        return 200 <= resp.status_code < 300

    def auth_check_request(self, url, method='GET', headers=None, params=None, data=None):
        """Send the request for check_auth and judge the answer."""
        try:
            resp = requests.request(method, url, headers=headers, params=params, data=data, timeout=auth_check_timeout(), allow_redirects=False)
        except requests.RequestException:
            raise AuthCheckInconclusive("Could not reach the service")
        self.judge_auth_answer(resp)

    def judge_auth_answer(self, resp):
        if self.rejects_sign_in(resp):
            raise AuthenticationFailed(status_code=resp.status_code)
        if self.accepts_sign_in(resp):
            return
        if self.auth_check_shows_status:
            raise AuthCheckInconclusive(f"The service gave an unexpected answer (HTTP {resp.status_code})")
        raise AuthCheckInconclusive("The service gave an unexpected answer")

class PluginImporter:

    def __init__(self, source):
        self.source = source
        self.community = source.community
        self.verbosity = 0
        self.debug = False
        self._first_import = False
        self._full_import = False
        self._member_cache = dict()
        self._link_cache = dict()
        self.API_HEADERS = dict()
        self.TIMESTAMP_FORMAT = '%Y-%m-%dT%H:%M:%SZ'
        self.TAGGED_USER_MATCHER = re.compile(r'\@([a-zA-Z0-9]+)')
        self.API_BACKOFF_ATTEMPTS = getattr(settings, 'API_BACKOFF_ATTEMPTS', 5)
        self.API_BACKOFF_SECONDS = getattr(settings, 'API_BACKOFF_SECONDS', 10)
        self._auth_failure = None

    @property
    def plugin(self):
        try:
            return ConnectionManager.CONNECTOR_PLUGINS[self.source.connector]
        except:
            return None

    def get_full_import(self):
        return self._full_import or self._first_import

    def set_full_import(self, val=None):
        self._full_import = val
    full_import = property(get_full_import, set_full_import)

    def get_first_import(self):
        return self._first_import

    def set_first_import(self, val=None):
        self._first_import = val
    first_import = property(get_first_import, set_first_import)

    def make_member(self, origin_id, detail, tstamp=None, channel=None, email_address=None, avatar_url=None, name=None, speaker=False, replace_first_seen=False):
        save_member = False
        if origin_id in self._member_cache:
            member = self._member_cache[origin_id]
        else:
            if name is None:
                name = detail
            contact_matches = Contact.objects.filter(origin_id=origin_id, source=self.source)
            if contact_matches.count() == 0:
                first_seen = tstamp
                if first_seen is None:
                    first_seen = datetime.datetime.utcnow()
                last_seen = None
                if speaker and tstamp:
                    last_seen = tstamp
                member = Member.objects.create(community=self.community, name=name, email_address=email_address, avatar_url=avatar_url, first_seen=first_seen, last_seen=last_seen)
                contact = Contact.objects.create(origin_id=origin_id, source=self.source, member=member, detail=detail, name=name, email_address=email_address, avatar_url=avatar_url)
                self.update_identity(contact)
            else:
                matched_contact = contact_matches[0]
                if detail:
                    matched_contact.detail = detail
                if name and not matched_contact.name or matched_contact.name == matched_contact.detail:
                    matched_contact.name = name
                if email_address and not matched_contact.email_address:
                    matched_contact.email_address = email_address
                if avatar_url and not matched_contact.avatar_url:
                    matched_contact.avatar_url = avatar_url
                matched_contact.save()
                member = matched_contact.member

                if member.name == matched_contact.detail and matched_contact.name is not None:
                    member.name = matched_contact.name
                    save_member = True
                if member.email_address is None:
                    member.email_address = matched_contact.email_address
                    save_member = True
                if member.avatar_url is None:
                    member.avatar_url = matched_contact.avatar_url
                    save_member = True
                self.update_identity(matched_contact)

            self._member_cache[origin_id] = member
        if member.first_seen == replace_first_seen and tstamp is not None:
            member.first_seen = tstamp
            save_member = True

        if speaker and tstamp is not None:
            if member.first_seen is None or tstamp < member.first_seen:
                member.first_seen = tstamp
                save_member = True
            if member.last_seen is None or tstamp > member.last_seen:
                member.last_seen = tstamp
                save_member = True
        if save_member:
            member.save()

        return member

    def make_hyperlink(self, link):
        if link in self._link_cache:
            return self._link_cache[link]
        else:
            url = urllib.parse.urlparse(link)
            if not url.hostname or not url.scheme:
                raise RuntimeError("Failed to parse link: %s" % link)

            # Clean hostname
            host = url.hostname
            host_parts = host.split('.')
            if len(host_parts) > 2:
                try:
                    int(host_parts[-3])
                    pass # host is an IP
                except:
                    try:
                        int(host_parts[-3][0])
                        # 3-rd level subdomain starts with a number and is likely generated
                        host = '.'.join(host_parts[-2:])
                    except:
                        pass
            if host[:4] == 'www.':
                host = host[4:] # Ignore www subdomains
            # Determine content type
            ctype = None
            if url.path is not None and url.path != '':
                ext = url.path.split('.')[-1].lower()
                if ext in ['html', 'htm']:
                    ctype = 'Webpage'
                elif ext in ['png', 'jpg', 'jpeg', 'gif', 'svg'] or host in ['i.imgur.com', 'media.giphy.com', 'i.reddit.com']:
                    ctype = 'Image'
                elif ext in ['zip', 'tar', 'gz', 'xz']:
                    ctype = 'Archive'
                elif ext in ['pdf', 'doc', 'docx', 'xls', 'xlsx', 'ppt', 'pptx']:
                    ctype = 'Document'
                elif ext in ['py', 'rs', 'go', 'cpp', 'php', 'rb', 'js', 'ts']:
                    ctype = 'Code'
                elif ext in ['py', 'rs', 'go', 'cpp', 'php', 'rb', 'js', 'ts']:
                    ctype = 'Code'
                elif host in ['youtube.com', 'youtu.be', 'vimeo.com', 'twitch.com', 'v.reddit.com']:
                    ctype = 'Video'
                else:
                    ctype = 'Webpage'
            hl, created = Hyperlink.objects.get_or_create(
                community=self.community,
                url=link,
                defaults={
                    'host':host,
                    'path':url.path or '/',
                    'content_type': ctype,
                }
            )

            if len(self._link_cache) > 1000:
                self._link_cache.clear()
                
            self._link_cache[link] = hl
            return hl

    def make_conversation(self, origin_id, channel, speaker, content=None, tstamp=None, location=None, thread=None, contribution=None, dedup=False):
        if dedup:
            try:
                return Conversation.objects.filter(origin_id=origin_id, channel__source__community=self.community)[0]
            except:
                pass

        try:
            convo, created = Conversation.objects.update_or_create(origin_id=origin_id, community=self.community, source=self.source, defaults={'channel': channel, 'timestamp':tstamp, 'location':location, 'thread_start':thread, 'contribution':contribution})
        except Conversation.MultipleObjectsReturned:
            convo = Conversation.objects.filter(origin_id=origin_id, community=self.community, source=self.source).order_by('id').first()
            convo.channel = channel
            convo.timestamp = tstamp
            convo.location = location
            convo.thread_start = thread
            convo.contribution = contribution
            created = False

        if content is not None and (convo.content is None or len(convo.content) < len(content)):
            convo.content = content
        if tstamp is not None and speaker is not None and (speaker.last_seen is None or  speaker.last_seen < tstamp):
            speaker.last_seen = tstamp
            speaker.save()
        if speaker is not None:
            convo.speaker = speaker
        convo.save()
        convo.update_activity()

        if content is not None:
            tagged_users = self.get_tagged_users(content)
            for tagged in tagged_users:
                self.add_participants(convo, tagged_users)

            for link in self.get_links(content):
                try:
                    hl = self.make_hyperlink(link)
                    convo.links.add(hl)
                except:
                    pass # Keep going even if capturing the hyperlink fails

        if speaker and tstamp is not None:
            for watch in MemberWatch.objects.filter(member=speaker, start__lte=tstamp):
                if watch.last_seen is None or tstamp > watch.last_seen:
                    watch.last_seen = tstamp
                    watch.last_channel = channel
                    watch.save()
                has_recent_notification = Notification.objects.filter(recipient=watch.manager, actor_object_id=speaker.id, actor_content_type=ContentType.objects.get_for_model(speaker), verb="has been active in", timestamp__gte=tstamp - datetime.timedelta(hours=1)).count()
                if not has_recent_notification:
                    notify.send(speaker, 
                        recipient=watch.manager, 
                        verb="has been active in",
                        target=speaker.community,
                        level='error',
                        timestamp=tstamp,
                        icon_name="fas fa-eye",
                        link=reverse('member_activity', kwargs={'member_id':speaker.id}),
                        source=self.source.id,
                    )
                    try:
                        profile = ManagerProfile.objects.get(user=watch.manager, community=self.source.community)
                    except ManagerProfile.DoesNotExist:
                        continue
                    except Exception as e:
                        print(e)
                        continue

                    if profile and profile.send_notifications == True:
                        email = MemberWatchEmail(watch, convo)
                        email.send(profile.email)
        return convo

    def add_participants(self, conversation, members, make_connections=True):
        for member in members:
            try:
                participant, created = Participant.objects.get_or_create(
                    community=self.community, 
                    conversation=conversation,
                    member=member,
                    defaults={
                        'initiator': conversation.speaker,
                        'timestamp':conversation.timestamp,
                    }
                )
                if created and make_connections:
                    for to_member in members:
                        if member.id != to_member.id:
                            member.add_connection(to_member, conversation.timestamp)
            except Exception as e:
                print(e)
                pass

    def make_participant(self, conversation, member):
        try:
            participant, created = Participant.objects.get_or_create(
                community=self.community, 
                conversation=conversation,
                member=member,
                defaults={
                    'initiator': conversation.speaker,
                    'timestamp':conversation.timestamp,
                }
            )
            if created:
                if conversation.speaker.id != member.id:
                    member.add_connection(conversation.speaker, conversation.timestamp)
        except:
            pass

    def make_event(self, origin_id, channel, title, description, start, end, location=None, dedup=False):
        if dedup:
            try:
                return Event.objects.filter(origin_id=origin_id, community=self.community)[0]
            except:
                pass
        event, created = Event.objects.update_or_create(origin_id=origin_id, community=self.community, source=self.source, channel=channel, defaults={'title':title, 'description':description, 'start_timestamp':start, 'end_timestamp':end, 'location':location})
        return event

    def make_company(self, name, origin_id=None, domain=None, website=None, logo=None, dedup=False):
        company = None
        if origin_id:
            try:
                group = SourceGroup.objects.get(source=self.source, origin_id=origin_id)
                company = group.company
            except:
                pass # No matching group found, so we'll create it later
        if domain:
            try:
                cd = CompanyDomains.objects.get(company__community=self.source.community, domain=domain)
                company = cd.company
            except:
                pass # No matching domain found, so we'll create it later
        if not company:
            company, created = Company.objects.get_or_create(community=self.source.community, name=name, defaults={'website':website, 'icon_url':logo})
        if origin_id:
            SourceGroup.objects.get_or_create(source=self.source, origin_id=origin_id, defaults={'company':company, 'name':name})
        if domain:
            CompanyDomains.objects.get_or_create(company=company, domain=domain)

        return company

    def add_event_attendees(self, event, members, make_connections=False, role=EventAttendee.GUEST):
        for member in members:
            attendee = self.add_event_attendee(event, member, role)
            
            if make_connections:
                for to_member in members:
                    if member.id != to_member.id:
                        member.add_connection(to_member, event.start_timestamp)


    def add_event_attendee(self, event, member, role=EventAttendee.GUEST):
        try:
            attendee, created = EventAttendee.objects.get_or_create(
                community=self.community, 
                event=event,
                member=member,
                defaults={
                    'role': role,
                    'timestamp': event.start_timestamp
                }
            )
            attendee.update_activity()
            tstamp = event.start_timestamp
            save_member = False
            if tstamp is not None:
                if member.first_seen is None or tstamp < member.first_seen:
                    member.first_seen = tstamp
                    save_member = True
                if member.last_seen is None or tstamp > member.last_seen:
                    member.last_seen = tstamp
                    save_member = True
            if save_member:
                member.save()

            return attendee
        except:
            pass

    def api_request(self, url, headers={}, params={}, retries=None, timeout=None):
        if self.verbosity or settings.DEBUG:
            print("API Call: %s" % url)
        if retries is None:
            retries = self.API_BACKOFF_ATTEMPTS
        backoff_time = 0
        resp = requests.get(url, headers=headers, params=params, timeout=timeout)
        if resp.status_code == 503:
            raise RuntimeError("Remote service not available")
        while resp.status_code == 429 and retries > 0:
            retries -= 1
            if settings.DEBUG:
                print("API backoff, %s retries remaining" % retries)
            backoff_time += self.API_BACKOFF_SECONDS
            sleep(backoff_time)
            resp = requests.get(url, headers=headers, timeout=timeout)
        self.check_sign_in(resp)
        return resp

    def rejects_sign_in(self, resp):
        plugin = self.plugin
        if plugin is None:
            return answer_rejects_sign_in(resp)
        return plugin.rejects_sign_in(resp)

    def check_sign_in(self, resp):
        """Raise AuthenticationFailed if the service refused the source's sign-in.

        The failure is also remembered, so run() stops even when connector code
        catches the exception and carries on.
        """
        if self.rejects_sign_in(resp):
            self._auth_failure = AuthenticationFailed(status_code=resp.status_code)
            raise self._auth_failure

    def api_call(self, path, retries=None, timeout=None):
        if len(self.source.server) > 0 and self.source.server[-1] == '/' and path[0] == '/':
            path = path[1:]
        return self.api_request(self.source.server+path, headers=self.API_HEADERS, retries=retries, timeout=timeout)

    def strftime(self, dtime):
        return dtime.strftime(self.TIMESTAMP_FORMAT)

    def strptime(self, dtimestamp):
        tstamp = datetime.datetime.strptime(dtimestamp, self.TIMESTAMP_FORMAT)
        if not settings.USE_TZ:
            tstamp = tstamp.replace(tzinfo=None)
        return tstamp

    def get_user_tags(self, content):
        return set(self.TAGGED_USER_MATCHER.findall(content))

    def get_tagged_users(self, content):
        return []

    def get_links(self, content):
        return [x[0] for x in URL_MATCHER.findall(content)]

    def get_channels(self):
        channels = self.source.channel_set.filter(origin_id__isnull=False, source__auth_secret__isnull=False).order_by('last_import')
        return channels

    def pre_import(self, new_only=False, channels=None):
        pass
    
    def post_import(self, new_only=False, channels=None):
        pass
    
    def raise_auth_failure(self):
        """Raise the sign-in refusal seen since run() started, even if connector code caught it."""
        if self._auth_failure is not None:
            raise self._auth_failure

    def _stop_for_auth_failure(self, failure):
        self.source.record_auth(self.source.AUTH_FAILING, failure.message)
        if self.verbosity:
            print(f"Stopped importing {self.source.name}: {failure.message}")
        raise failure

    def run(self, new_only=False, channels=None):
        failures = list()
        imported = 0
        self._auth_failure = None
        try:
            self.update_source()
            self.raise_auth_failure()
        except AuthenticationFailed as e:
            self._stop_for_auth_failure(e)
        if channels is None:
            channels = self.get_channels()
            channels = channels.filter(enabled=True)
        if new_only:
            channels = channels.filter(first_import__isnull=True)
        if channels.count() == 0:
            raise Exception("No channels to import")

        try:
            self.pre_import(new_only, channels)
            self.raise_auth_failure()
        except AuthenticationFailed as e:
            self._stop_for_auth_failure(e)
        for channel in channels:
            if self.verbosity >= 2:
                print("Importing channel: %s" % channel.name)
            full_import = self.full_import
            first_import = self.first_import
            imported_dates = (channel.first_import, channel.last_import, channel.oldest_import)
            try:
                if channel.first_import is None:
                    channel.first_import = datetime.datetime.utcnow()
                    first_import = True
                    channel.save()

                if channel.last_import and not self.full_import:
                    from_date = channel.last_import
                else:
                    from_date = datetime.datetime.utcnow() - datetime.timedelta(days=settings.MAX_IMPORT_HISTORY_DAYS)
                    # Because we're going a full import, set the last_imported to now to avoid the next run
                    # also trying to do a full import if this one hasn't finished yet.
                    full_import = True
                    channel.last_import = datetime.datetime.utcnow()
                    channel.save()
                if self.verbosity >= 2:
                    print("From %s since %s" % (channel.name, from_date))

                self.import_channel(channel, from_date, full_import)
                self.raise_auth_failure()

                if self.verbosity > 2:
                    print("Completed import of %s" % channel.name)
                if first_import:
                    recipients = self.source.community.managers or self.source.community.owner
                    notify.send(channel, 
                        recipient=recipients, 
                        verb="has been imported into",
                        target=self.community,
                        level='success',
                        icon_name="fas fa-file-import",
                        link=reverse('channels', kwargs={'source_id':self.source.id, 'community_id':self.source.community.id})
                    )
                if channel.oldest_import is None or from_date < channel.oldest_import:
                    channel.oldest_import = from_date
                channel.last_import = datetime.datetime.utcnow()
                channel.import_failed_attempts = 0
                channel.import_failed_message = None
                channel.save()
                imported += 1
            except Exception as e:
                auth_failure = e if isinstance(e, AuthenticationFailed) else self._auth_failure
                if auth_failure is not None:
                    # The sign-in was refused, so nothing was imported from this channel
                    # and the rest would fail the same way: put its dates back and stop.
                    channel.first_import, channel.last_import, channel.oldest_import = imported_dates
                    channel.save(update_fields=['first_import', 'last_import', 'oldest_import'])
                    self._stop_for_auth_failure(auth_failure)
                if isinstance(e, AuthCheckInconclusive):
                    # The sign-in could not be renewed just now. Nothing was imported
                    # from this channel and the rest would stop the same way, so put
                    # its dates back and stop, for the next run to try again.
                    channel.first_import, channel.last_import, channel.oldest_import = imported_dates
                    channel.save(update_fields=['first_import', 'last_import', 'oldest_import'])
                    raise
                if first_import:
                    channel.first_import = None
                    channel.oldest_import = None
                channel.import_failed_attempts += 1
                channel.import_failed_message = str(e)
                if channel.import_failed_attempts >= settings.MAX_CHANNEL_IMPORT_FAILURES:
                    channel.enabled = False
                    recipients = self.source.community.managers or self.source.community.owner
                    notify.send(channel, 
                        recipient=recipients, 
                        verb="failed to import into",
                        target=self.community,
                        level='error',
                        icon_name="fas fa-file-import",
                        link=reverse('channels', kwargs={'source_id':self.source.id, 'community_id':self.source.community.id}),
                        error=str(e)
                    )
                channel.save()
                failures.append(channel.name)
                if self.verbosity:
                    print("Failed to import %s: %s" %(channel.name, e))
                if self.debug:
                    # Drop into PDB to debug the import exception
                    import pdb; pdb.post_mortem()
            if self.full_import:
                sleep(5)

        self.post_import(new_only, channels)

        self.source.last_import = datetime.datetime.utcnow()
        if self.source.first_import is None:
            self.source.first_import = self.source.last_import
        if len(failures) > 0:
            self.source.import_failed_attempts += 1
            if self.source.import_failed_attempts >= settings.MAX_SOURCE_IMPORT_FAILURES:
                self.source.enabled = False
            if len(failures) == 1:
                self.source.import_failed_message = "Failed to import channel: %s" % failures[0]
            else:
                self.source.import_failed_message = "Failed to import %s channels" % len(failures)
        else:
            self.source.import_failed_attempts = 0
            self.source.import_failed_message = None

        # Only the import fields: a sign-in status recorded meanwhile stays as it is.
        self.source.save(update_fields=['last_import', 'first_import', 'enabled', 'import_failed_attempts', 'import_failed_message'])
        if imported > 0:
            self.source.record_auth(self.source.AUTH_OK)

    def import_channel(self, channel):
        raise NotImplementedError

    def update_identity(self, identity):
        pass

    def update_source(self):
        pass