"""
Jira Cloud (https://www.atlassian.com/software/jira) source plugin.

Authenticates with an Atlassian account's email address and an API token, sent with
HTTP Basic authentication to the site's REST API (version 3). Each Jira project is a
Channel. Issues completed in a project (status category Done, with a resolution date)
are recorded as "Issue Completed" Contributions by their assignee.

Settings, all optional:

  JIRA_IMPORT_HISTORY_DAYS  how far back a full import reaches, in days
                            (default: MAX_IMPORT_HISTORY_DAYS)
  JIRA_PAGE_SIZE            issues asked for per search request (default: 100)
  JIRA_REQUEST_TIMEOUT      seconds to wait for Jira to answer (default: 30)
"""
import datetime
import re
from time import sleep
from urllib.parse import quote, urlsplit

import requests
from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.shortcuts import redirect, render, reverse
from django.urls import path
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables

from corm.plugins import BasePlugin, PluginImporter
from corm.models import Source, Contribution, ContributionType
from frontendv2.views import SavannahView

JIRA_CLOUD_DOMAIN = '.atlassian.net'
JIRA_MYSELF_PATH = '/rest/api/3/myself'
JIRA_PROJECTS_PATH = '/rest/api/3/project/search'
JIRA_SEARCH_PATH = '/rest/api/3/search/jql'
JIRA_ISSUE_PATH = '/rest/api/3/issue/%s'
JIRA_BROWSE_PATH = '/browse/%s'
JIRA_PROFILE_PATH = '/jira/people/%s'
JIRA_PROJECT_PAGE_SIZE = 50
# A search is never followed for more pages than this, whatever Jira answers.
JIRA_MAX_SEARCH_PAGES = 10000
JIRA_ISSUE_FIELDS = 'summary,assignee,reporter,resolutiondate,status'
# JQL dates are read in the time zone of the account the token belongs to, which may be
# anything, so each import overlaps the previous one by this much. Contributions are
# updated in place, so issues seen twice are not counted twice.
JIRA_IMPORT_OVERLAP = datetime.timedelta(days=1)
JIRA_MAX_RETRY_AFTER = 60

CONTRIBUTION_TYPE_NAME = 'Issue Completed'
SITE_LABEL = re.compile(r'[a-z0-9]([a-z0-9-]*[a-z0-9])?')


class JiraAPIError(Exception):
    pass


def setting(name, default):
    return getattr(settings, name, default)


def normalise_site(value):
    """Turn what was typed into the base address of a Jira Cloud site, or raise ValidationError.

    "mautic", "mautic.atlassian.net" and "https://mautic.atlassian.net/jira/" all become
    "https://mautic.atlassian.net". Only https addresses on atlassian.net are accepted.
    """
    invalid = ValidationError('Enter a Jira Cloud site, such as https://your-site.atlassian.net')
    value = (value or '').strip()
    if not value or not value.isascii() or any(character.isspace() or not character.isprintable() for character in value):
        raise invalid
    if '://' not in value:
        value = 'https://' + value
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise invalid from None
    host = (parts.hostname or '').lower()
    if '.' not in host:
        host += JIRA_CLOUD_DOMAIN
    if parts.scheme != 'https' or parts.username or parts.password or port not in (None, 443):
        raise invalid
    if not host.endswith(JIRA_CLOUD_DOMAIN):
        raise invalid
    if not SITE_LABEL.fullmatch(host[:-len(JIRA_CLOUD_DOMAIN)]):
        raise invalid
    return 'https://%s' % host


def retry_after(response, fallback):
    try:
        seconds = int(response.headers.get('Retry-After', ''))
    except ValueError:
        return fallback
    return max(0, min(seconds, JIRA_MAX_RETRY_AFTER))


@sensitive_variables('token')
def jira_get(server, email, token, api_path, params=None, retries=None, timeout=None, verbose=False):
    """GET a Jira REST resource as JSON, waiting and retrying when Jira limits the rate.

    Raises JiraAPIError with a short description; neither the credentials nor what Jira
    answered are part of it.
    """
    if retries is None:
        retries = setting('API_BACKOFF_ATTEMPTS', 5)
    if timeout is None:
        timeout = setting('JIRA_REQUEST_TIMEOUT', 30)
    backoff_seconds = setting('API_BACKOFF_SECONDS', 10)
    url = server.rstrip('/') + api_path
    if verbose or settings.DEBUG:
        print("API Call: %s" % url)

    @sensitive_variables('token', 'auth', 'kwargs')
    def get():
        try:
            return requests.get(
                url,
                params=params,
                auth=(email, token),
                headers={'Accept': 'application/json'},
                timeout=timeout,
                allow_redirects=False,
            )
        except requests.RequestException as error:
            raise JiraAPIError('Could not reach Jira (%s)' % error.__class__.__name__) from None

    response = get()
    backoff_time = 0
    while response.status_code == 429 and retries > 0:
        retries -= 1
        backoff_time += backoff_seconds
        if settings.DEBUG:
            print("API backoff, %s retries remaining" % retries)
        sleep(retry_after(response, backoff_time))
        response = get()

    if response.status_code in (401, 403):
        raise JiraAPIError('Jira did not accept the email address and API token (HTTP %s)' % response.status_code)
    if response.status_code != 200:
        raise JiraAPIError('Jira answered with HTTP %s' % response.status_code)
    try:
        return response.json()
    except ValueError:
        raise JiraAPIError('Jira sent an answer that is not JSON') from None


def source_get(source, api_path, params=None, **kwargs):
    return jira_get(source.server, source.auth_id, source.auth_secret, api_path, params, **kwargs)


class JiraForm(forms.ModelForm):
    class Meta:
        model = Source
        fields = ['name', 'server', 'auth_id', 'auth_secret']
        labels = {
            'name': 'Source name',
            'server': 'Jira Cloud site',
            'auth_id': 'Atlassian account email',
            'auth_secret': 'Atlassian API token',
        }
        help_texts = {
            'name': 'Optional. Defaults to the site address.',
            'server': 'For example https://your-site.atlassian.net',
            'auth_id': 'The email address of the Atlassian account the API token belongs to.',
            'auth_secret': 'Create one at id.atlassian.com > Security > API tokens. Savannah can read whatever this account can read.',
        }
        widgets = {
            'auth_secret': forms.PasswordInput(),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['name'].required = False
        for name in ('server', 'auth_id', 'auth_secret'):
            self.fields[name].required = True

    def clean_server(self):
        return normalise_site(self.cleaned_data.get('server'))

    def clean_auth_id(self):
        email = self.cleaned_data['auth_id'].strip()
        validate_email(email)
        return email

    def clean_auth_secret(self):
        return self.cleaned_data['auth_secret'].strip()


class SourceAdd(SavannahView):
    def _add_sources_message(self):
        pass

    @sensitive_post_parameters('auth_secret')
    @login_required
    def as_view(request):
        view = SourceAdd(request, community_id=request.session.get('community'))
        if not view.community.management.can_add_source():
            messages.warning(request, "You have reach your maximum number of Sources. Upgrade your plan to add more.")
            return redirect('sources', community_id=view.community.id)
        new_source = Source(community=view.community, connector="corm.plugins.jira", icon_name="fab fa-jira")
        if request.method == "POST":
            form = JiraForm(data=request.POST, instance=new_source)
            if form.is_valid():
                source = form.save(commit=False)
                try:
                    source_get(source, JIRA_MYSELF_PATH, retries=0, timeout=10)
                except JiraAPIError as error:
                    form.add_error('auth_secret', 'Unable to connect to Jira: %s' % error)
                else:
                    if not source.name:
                        source.name = urlsplit(source.server).hostname
                    source.save()
                    messages.success(request, 'Your Jira site has been connected! Pick which projects you want to track from the list below.')
                    return redirect('channels', community_id=view.community.id, source_id=source.id)
        else:
            form = JiraForm(instance=new_source)
        context = view.context
        context.update({
            'source_form': form,
            'source_plugin': 'Jira',
            'submit_text': 'Add',
            'submit_class': 'btn btn-success',
        })
        return render(request, 'savannahv2/source_add.html', context)


urlpatterns = [
    path('auth', SourceAdd.as_view, name='jira_auth'),
]


class JiraPlugin(BasePlugin):

    def get_add_view(self):
        return SourceAdd.as_view

    def get_identity_url(self, contact):
        if contact.source.server and contact.origin_id:
            return contact.source.server + JIRA_PROFILE_PATH % quote(contact.origin_id, safe='')
        return None

    def get_icon_name(self):
        return 'fab fa-jira'

    def get_auth_url(self):
        return reverse('jira_auth')

    def get_source_type_name(self):
        return "Jira"

    def get_import_command_name(self):
        return "jira"

    def get_source_importer(self, source):
        return JiraImporter(source)

    def get_channels(self, source):
        channels = []
        start_at = 0
        while True:
            data = source_get(source, JIRA_PROJECTS_PATH, {
                'startAt': start_at,
                'maxResults': JIRA_PROJECT_PAGE_SIZE,
                'orderBy': 'name',
                'expand': 'description',
            }, retries=0, timeout=10)
            projects = data.get('values') or []
            for project in projects:
                channels.append({
                    'id': str(project['id']),
                    'name': '%s (%s)' % (project.get('name', ''), project.get('key', '')),
                    'topic': project.get('description') or '',
                    'count': '',
                    'is_private': bool(project.get('isPrivate', False)),
                    'is_archived': bool(project.get('archived', False)),
                })
            if data.get('isLast', True) or not projects:
                break
            start_at += len(projects)
        return channels


class JiraImporter(PluginImporter):

    def __init__(self, source):
        super().__init__(source)
        self.COMPLETED_CONTRIBUTION, _ = ContributionType.objects.get_or_create(
            community=source.community,
            source=source,
            name=CONTRIBUTION_TYPE_NAME,
        )

    def get(self, api_path, params=None):
        return source_get(self.source, api_path, params, retries=self.API_BACKOFF_ATTEMPTS, verbose=bool(self.verbosity))

    def strptime(self, resolved_at):
        """Jira gives times like 2026-11-02T10:00:00.000+0100; store them as UTC."""
        try:
            tstamp = datetime.datetime.strptime(resolved_at, '%Y-%m-%dT%H:%M:%S.%f%z')
        except ValueError:
            tstamp = datetime.datetime.strptime(resolved_at, '%Y-%m-%dT%H:%M:%S%z')
        tstamp = tstamp.astimezone(datetime.timezone.utc)
        if not settings.USE_TZ:
            tstamp = tstamp.replace(tzinfo=None)
        return tstamp

    def make_jira_member(self, user, channel, tstamp):
        """The Member for a Jira user, or None for nobody and for apps such as Automation."""
        if not user or not user.get('accountId') or user.get('accountType', 'atlassian') != 'atlassian':
            return None
        return self.make_member(
            user['accountId'],
            detail=user.get('displayName') or user['accountId'],
            tstamp=tstamp,
            channel=channel,
            email_address=user.get('emailAddress') or None,
            avatar_url=(user.get('avatarUrls') or {}).get('48x48'),
            name=user.get('displayName'),
            speaker=True,
        )

    def import_channel(self, channel, from_date, full_import=False):
        if full_import and setting('JIRA_IMPORT_HISTORY_DAYS', None):
            from_date = datetime.datetime.utcnow() - datetime.timedelta(days=int(settings.JIRA_IMPORT_HISTORY_DAYS))
        since = (from_date - JIRA_IMPORT_OVERLAP).strftime('%Y-%m-%d %H:%M')
        jql = 'project = %s AND statusCategory = Done AND resolved >= "%s" ORDER BY resolved ASC' % (
            int(channel.origin_id), since,
        )
        params = {
            'jql': jql,
            'fields': JIRA_ISSUE_FIELDS,
            'maxResults': setting('JIRA_PAGE_SIZE', 100),
        }
        seen_tokens = set()
        for _page in range(JIRA_MAX_SEARCH_PAGES):
            data = self.get(JIRA_SEARCH_PATH, params)
            issues = data.get('issues') or []
            for issue in issues:
                self.import_issue(channel, issue)
            token = data.get('nextPageToken')
            if data.get('isLast') or not issues or not token or token in seen_tokens:
                break
            seen_tokens.add(token)
            params = dict(params, nextPageToken=token)

    def import_issue(self, channel, issue):
        fields = issue.get('fields') or {}
        key = issue.get('key')
        if not key or not issue.get('id') or not fields.get('resolutiondate'):
            return
        try:
            completed_at = self.strptime(fields['resolutiondate'])
        except (TypeError, ValueError):
            if self.verbosity:
                print("Skipping %s: its resolution date could not be read" % key)
            return
        # Credit goes to whoever the issue is assigned to when it is completed. The
        # reporter asked for the work rather than did it, so an unassigned issue is skipped.
        assignee = self.make_jira_member(fields.get('assignee'), channel, completed_at)
        if assignee is None:
            return
        server = self.source.server.rstrip('/')
        title = '%s: %s' % (key, (fields.get('summary') or '').replace("\x00", "\N{REPLACEMENT CHARACTER}"))
        contribution, _ = Contribution.objects.update_or_create(
            origin_id=server + JIRA_ISSUE_PATH % quote(str(issue['id']), safe=''),
            community=self.community,
            source=self.source,
            defaults={
                'contribution_type': self.COMPLETED_CONTRIBUTION,
                'channel': channel,
                'author': assignee,
                'timestamp': completed_at,
                'title': title[:255],
                'location': server + JIRA_BROWSE_PATH % quote(key, safe=''),
            },
        )
        if channel.tag:
            contribution.tags.add(channel.tag)
        contribution.update_activity()
