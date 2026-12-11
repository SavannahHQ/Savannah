import datetime
import logging
import re
import requests
import urllib.parse
from requests_oauthlib import OAuth2Session
from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.shortcuts import redirect, get_object_or_404, reverse, render
from django.urls import path
from django.contrib import messages
from django import forms

from corm.plugins import BasePlugin, PluginImporter, AUTH_KIND_OAUTH, pending_reconnect, finish_reconnect, find_existing_source, offer_existing_source, bind_reconnect, auth_check_timeout
from corm.plugins.exceptions import AuthCheckInconclusive, AuthenticationFailed
from corm.models import *
from frontendv2.views import SavannahView

GITHUB_SELF_URL = 'https://api.github.com/user'
GITHUB_USER_URL = 'https://api.github.com/users/%(username)s'
GITHUB_REPO_URL = 'https://api.github.com/repos/%(owner)s/%(repo)s'
GITHUB_OWNER_ORGS_URL = 'https://api.github.com/user/orgs'
GITHUB_MEMBER_ORGS_URL = 'https://api.github.com/users/%(username)s/orgs'
GITHUB_ISSUES_URL = 'https://api.github.com/repos/%(owner)s/%(repo)s/issues?state=all&since=%(since)s&page=%(page)s'
GITHUB_REPOS_URL = 'https://api.github.com/orgs/%(owner)s/repos?sort=pushed&direction=desc&page=%(page)s'
GITHUB_TIMESTAMP = '%Y-%m-%dT%H:%M:%SZ'

AUTHORIZATION_BASE_URL = 'https://github.com/login/oauth/authorize'
TOKEN_URL = 'https://github.com/login/oauth/access_token'
INSTALLATIONS_URL = 'https://api.github.com/user/installations'

CONNECTOR = 'corm.plugins.github'
# A token this close to expiring is renewed before it is used.
REFRESH_MARGIN = datetime.timedelta(minutes=5)
# Errors in GitHub's answer to a refresh that mean the sign-in is gone and has to be
# made again. GitHub documents bad_refresh_token for a refresh token that is invalid
# or expired. Any other error, such as incorrect_client_credentials, is about
# Savannah's own settings or GitHub's service, and says nothing about the sign-in.
REFUSED_REFRESH_ERRORS = {'bad_refresh_token'}
ERROR_CODE_CHARACTERS = re.compile(r'[^A-Za-z0-9_.-]')

logger = logging.getLogger(__name__)


def token_expiry(token):
    """When an access token from GitHub stops working, or None if it does not expire."""
    try:
        seconds = int(token.get('expires_in'))
    except (TypeError, ValueError):
        return
    return datetime.datetime.utcnow() + datetime.timedelta(seconds=seconds)


def token_fields(token):
    """The sign-in fields to store from GitHub's answer to a sign-in or a refresh."""
    return {
        'auth_secret': token['access_token'],
        'auth_refresh': token.get('refresh_token') or None,
        'auth_expires': token_expiry(token),
    }


def needs_refresh(signed_in):
    """Whether a source's or stored sign-in's token has expired or is about to."""
    return bool(signed_in.auth_refresh and signed_in.auth_expires) and signed_in.auth_expires <= datetime.datetime.utcnow() + REFRESH_MARGIN


def request_new_token(refresh_token, source_id):
    """Swap a refresh token for a new access token and refresh token.

    GitHub answers errors with HTTP 200 and an error field. Raises
    AuthenticationFailed when GitHub refuses the refresh token, and
    AuthCheckInconclusive when the answer says nothing either way. Why is logged
    with the source's id and GitHub's error code or the HTTP status, never its
    description or a token.
    """
    try:
        resp = requests.post(
            TOKEN_URL,
            data={
                'client_id': settings.GITHUB_CLIENT_ID,
                'client_secret': settings.GITHUB_CLIENT_SECRET,
                'grant_type': 'refresh_token',
                'refresh_token': refresh_token,
            },
            headers={'Accept': 'application/json'},
            timeout=auth_check_timeout(),
            allow_redirects=False,
        )
    except requests.RequestException as e:
        logger.warning("GitHub could not be reached to renew the sign-in for source %s: %s", source_id, type(e).__name__)
        raise AuthCheckInconclusive("Could not reach the service") from None
    if resp.status_code != 200:
        logger.warning("GitHub would not renew the sign-in for source %s: HTTP %s", source_id, resp.status_code)
        raise AuthCheckInconclusive(f"The service could not renew the sign-in just now (HTTP {resp.status_code})")
    try:
        token = resp.json()
    except ValueError:
        token = None
    if not isinstance(token, dict):
        logger.warning("GitHub would not renew the sign-in for source %s: the answer was not JSON", source_id)
        raise AuthCheckInconclusive("The service could not renew the sign-in just now")
    error = token.get('error')
    if error:
        # Kept to one short line of plain characters.
        logger.warning("GitHub would not renew the sign-in for source %s: %s", source_id, ERROR_CODE_CHARACTERS.sub('?', str(error))[:64])
        if isinstance(error, str) and error in REFUSED_REFRESH_ERRORS:
            raise AuthenticationFailed("The service would not renew the sign-in")
        raise AuthCheckInconclusive("The service could not renew the sign-in just now")
    if not token.get('access_token'):
        logger.warning("GitHub would not renew the sign-in for source %s: the answer had no access token", source_id)
        raise AuthCheckInconclusive("The service could not renew the sign-in just now")
    return token


def refresh_auth(source, refused=False):
    """Give the source a new access token, using its refresh token.

    Call it when the token has expired, or with refused=True when GitHub has just
    refused it. The source is updated in place.

    GitHub's refresh tokens work once, and every source and stored sign-in made from
    the same sign-in shares one, so they are all renewed together. They are locked
    first, and a process that finds the token already renewed by another uses the
    new one instead of renewing it again.
    """
    used_secret = source.auth_secret
    with transaction.atomic():
        shared = Source.objects.filter(pk=source.pk).values_list('auth_refresh', flat=True).first()
        same_sign_in = Q(pk=source.pk)
        if shared:
            same_sign_in |= Q(connector=CONNECTOR, auth_refresh=shared)
        locked = list(Source.objects.select_for_update().filter(same_sign_in).order_by('pk'))
        current = next((row for row in locked if row.pk == source.pk), None)
        if current is None:
            raise AuthCheckInconclusive("The source no longer exists")
        if current.auth_secret != used_secret or (not refused and not needs_refresh(current)):
            # Already renewed, by another process or for another source.
            fields = {
                'auth_secret': current.auth_secret,
                'auth_refresh': current.auth_refresh,
                'auth_expires': current.auth_expires,
            }
        else:
            if not current.auth_refresh:
                raise AuthenticationFailed("Savannah has no renewable sign-in for this source")
            fields = token_fields(request_new_token(current.auth_refresh, source.pk))
            renewed = [row.pk for row in locked if row.auth_refresh == current.auth_refresh]
            Source.objects.filter(pk__in=renewed).update(**fields)
            UserAuthCredentials.objects.filter(connector=CONNECTOR, auth_refresh=current.auth_refresh).update(**fields)
            logger.info("Renewed the GitHub sign-in for source %s", source.pk)
    for name, value in fields.items():
        setattr(source, name, value)

class GithubOrgForm(forms.ModelForm):
    class Meta:
        model = Source
        fields = ['auth_id']
        labels = {
            'auth_id': 'Organization',
        }
        widgets = {
            'auth_id': forms.Select(),
        }
    class Media:
        js = ('js/form_other_field.js',)
    
    def __init__(self, *args, **kwargs):
        super(GithubOrgForm, self).__init__(*args, **kwargs)
        self.fields['auth_id'].required = True
        self.fields['other'] = forms.CharField(label="Github URL", required=False)

class SourceAdd(SavannahView):
    def _add_sources_message(self):
        pass

    def as_view(request):
        try:
            cred = UserAuthCredentials.objects.get(user=request.user, connector=CONNECTOR)
        except UserAuthCredentials.DoesNotExist:
            return authenticate(request)
        if needs_refresh(cred):
            # An expired sign-in cannot list the organisations, so sign in again.
            return authenticate(request)
        API_HEADERS =  {
            'Authorization': 'token %s' % cred.auth_secret,
        }

        if not cred.auth_id:
            resp = requests.get(GITHUB_SELF_URL, headers=API_HEADERS)
            if resp.status_code == 200:
                data = resp.json()
                cred.auth_id = data['login']
                cred.save()

        view = SourceAdd(request, community_id=request.session['community'])
        new_source = Source(community=view.community, connector=CONNECTOR, server="https://github.com", auth_id=cred.auth_id, auth_secret=cred.auth_secret, auth_refresh=cred.auth_refresh, auth_expires=cred.auth_expires, icon_name="fab fa-github")

        if request.method == "POST":
            form = GithubOrgForm(data=request.POST, instance=new_source)
            if form.is_valid():
                source = form.save(commit=False)
                if source.auth_id == 'other':
                    github_url = form.cleaned_data['other']
                    if github_url.startswith('https://'):
                        github_url = github_url[8:]
                    url_parts = github_url.split('/')
                    source.auth_id = url_parts[1]
                existing = find_existing_source(source)
                if existing is not None:
                    return offer_existing_source(request, view, existing)
                source.name = source.auth_id
                source.save()
                return redirect('channels', community_id=view.community.id, source_id=source.id)

        org_choices = []
        resp = requests.get(GITHUB_OWNER_ORGS_URL, headers=API_HEADERS)
        if resp.status_code == 200:
            data = resp.json()
            for org in data:
                org_choices.append((org['login'], org['login']))
        else:
            messages.error(request, "Failed to retrieve Github orgs: %s"%  resp.content)
        resp = requests.get(GITHUB_MEMBER_ORGS_URL % {'username': cred.auth_id}, headers=API_HEADERS)
        if resp.status_code == 200:
            data = resp.json()
            for org in data:
                org_choices.append((org['login'], org['login']))
        else:
            messages.error(request, "Failed to retrieve Github orgs: %s"%  resp.content)
        org_choices.append(("other", "other..."))
        form = GithubOrgForm(instance=new_source)
        form.fields['auth_id'].widget.choices = org_choices
        context = view.context
        context.update({
            "source_form": form,
            'source_plugin': 'Github',
            'submit_text': 'Add',
            'submit_class': 'btn btn-success',
        })
        return render(request, "savannahv2/source_add.html", context)

def authenticate(request):
    community = get_object_or_404(Community, id=request.session['community'])
    client_id = settings.GITHUB_CLIENT_ID
    github_auth_scope = [
        'read:org',
        'public_repo',
    ]
    callback_uri = request.build_absolute_uri(reverse('github_callback'))
    client = OAuth2Session(client_id, scope=github_auth_scope, redirect_uri=callback_uri)
    authorization_url, state = client.authorization_url(AUTHORIZATION_BASE_URL)

    # State is used to prevent CSRF, keep this for later.
    request.session['oauth_state'] = state
    bind_reconnect(request, CONNECTOR)
    return redirect(authorization_url)


def callback(request):
    client_id = settings.GITHUB_CLIENT_ID
    client_secret = settings.GITHUB_CLIENT_SECRET
    callback_uri = request.build_absolute_uri(reverse('github_callback'))
    client = OAuth2Session(client_id, state=request.session['oauth_state'], redirect_uri=callback_uri)
    community = get_object_or_404(Community, id=request.session['community'])

    try:
        token = client.fetch_token(TOKEN_URL, code=request.GET.get('code', None), client_secret=client_secret)
        # An app with token expiration on also sends a refresh token and expires_in.
        fields = token_fields(token)
        cred, created = UserAuthCredentials.objects.update_or_create(user=request.user, connector=CONNECTOR, server="https://github.com", defaults=fields)
        reconnecting = pending_reconnect(request, CONNECTOR)
        if reconnecting is not None:
            return finish_reconnect(request, reconnecting, token['access_token'], auth_refresh=fields['auth_refresh'], auth_expires=fields['auth_expires'])

        return redirect('github_add')

    except Exception as e:
        messages.add_message(request, messages.ERROR, 'Unable to connect Github: %s' % e)
        return redirect(reverse('sources', kwargs={'community_id':community.id}))

urlpatterns = [
    path('add', SourceAdd.as_view, name='github_add'),
    path('auth', authenticate, name='github_auth'),
    path('callback', callback, name='github_callback'),
]

class GithubPlugin(BasePlugin):

    def get_add_view(self):
        return SourceAdd.as_view

    def get_identity_url(self, contact):
        return "https://github.com/%s" % contact.detail

    def get_company_url(self, group):
        if group.origin_id[0] == '@':
            return "https://github.com/%s" % group.origin_id[1:]
        else:
            return None

    def get_channel_url(self, channel):
        return channel.origin_id

    def get_icon_name(self):
        return 'fab fa-github'

    def get_auth_url(self):
        return reverse('github_auth')

    def get_source_type_name(self):
        return "Github"

    def get_import_command_name(self):
        return "github"


    def get_source_importer(self, source):
        return GithubImporter(source)

    def get_auth_kind(self):
        return AUTH_KIND_OAUTH

    def check_auth(self, source):
        if needs_refresh(source):
            refresh_auth(source)
        try:
            self.auth_check_request(GITHUB_SELF_URL, headers={'Authorization': f'token {source.auth_secret}'})
        except AuthenticationFailed:
            if not source.auth_refresh:
                raise
            refresh_auth(source, refused=True)
            self.auth_check_request(GITHUB_SELF_URL, headers={'Authorization': f'token {source.auth_secret}'})

    # GitHub organisation names ignore case.
    source_identity_ignores_case = True

    def check_reconnected_auth(self, source):
        # Reading one of the repositories the source tracks shows that the new sign-in
        # can reach what the source imports, which a personal sign-in may not. With no
        # repositories tracked yet, it only shows that the sign-in works and the
        # organisation exists.
        headers = {'Authorization': f'token {source.auth_secret}'}
        for channel in source.channel_set.order_by('id')[:1]:
            parts = urllib.parse.urlsplit(channel.origin_id).path.strip('/').split('/')
            if len(parts) >= 2:
                owner, repo = (urllib.parse.quote(part, safe='') for part in parts[:2])
                self.auth_check_request(GITHUB_REPO_URL % {'owner': owner, 'repo': repo}, headers=headers)
                return
        owner = urllib.parse.quote(source.auth_id or '', safe='')
        self.auth_check_request(GITHUB_USER_URL % {'username': owner}, headers=headers)

    def get_channels(self, source):
        channels = []
        page = 0
        has_more = True
        if needs_refresh(source):
            refresh_auth(source)
        headers = {'Authorization': 'token %s' % source.auth_secret}
        while has_more:
            page += 1
            has_more = False
            resp = requests.get(GITHUB_REPOS_URL % {'owner': source.auth_id, 'page': page}, headers=headers)   
            if resp.status_code == 200:
                data = resp.json()
                for repo in data:
                    has_more = True
                    channels.append({
                        'id': repo.get('html_url'),
                        'name': repo.get('name'),
                        'topic': repo.get('description'),
                        'count': repo.get('updated_at'),
                        'is_private': repo.get('private'),
                        'is_archived': repo.get('archived'),
                    })
            else:
                print("Request failed: %s" % resp.content)
                data = resp.json()
                raise RuntimeError(data.get('message'))
        return channels

class GithubImporter(PluginImporter):

    def __init__(self, source):
        super().__init__(source)
        self.API_HEADERS =  {
            'Authorization': 'token %s' % source.auth_secret,
        }
        self.TIMESTAMP_FORMAT = GITHUB_TIMESTAMP
        self.PR_CONTRIBUTION, created = ContributionType.objects.get_or_create(community=source.community, source=source, name="Pull Request")
        feedback, created = ContributionType.objects.get_or_create(
            community=source.community,
            source_id=source.id,
            name="Feedback",
        )
        self._renewed_after_refusal = False

    def renew_sign_in(self, refused=False):
        try:
            refresh_auth(self.source, refused=refused)
        except AuthenticationFailed as e:
            # Remembered, so run() stops even if connector code carries on.
            self._auth_failure = e
            raise
        self.API_HEADERS['Authorization'] = f'token {self.source.auth_secret}'

    def update_source(self):
        # Before any channel, so a renewal that cannot finish just now stops the run
        # once, without counting as a failed import.
        if needs_refresh(self.source):
            self.renew_sign_in()

    def api_call(self, path):
        # For a token that expires part way through, and for update_member_info,
        # which does not call update_source.
        if needs_refresh(self.source):
            self.renew_sign_in()
        earlier_failure = self._auth_failure
        try:
            return self.api_request(path, headers=self.API_HEADERS)
        except AuthenticationFailed:
            # A refused token is renewed once per import, and the request sent again.
            if not self.source.auth_refresh or self._renewed_after_refusal:
                raise
        self._renewed_after_refusal = True
        self._auth_failure = earlier_failure
        self.renew_sign_in(refused=True)
        return self.api_request(path, headers=self.API_HEADERS)

    def update_identity(self, identity):
        resp = self.api_call(GITHUB_USER_URL%{'username':identity.detail})
        if resp.status_code == 200:
            data = resp.json()
            identity.name = data['name']            
            identity.email_address = data['email']
            identity.avatar_url = data['avatar_url']
            identity.save()

            if identity.member.name == identity.detail and identity.name is not None:
                identity.member.name = identity.name
            if identity.member.email_address is None:
                identity.member.email_address = identity.email_address

            if identity.member.company is None and identity.member.auto_update_company and data.get("company") is not None:
                origin_id = data.get("company").split(" @")[0].strip()
                try:
                    group = SourceGroup.objects.get(origin_id=origin_id, source=self.source)
                    identity.member.company = group.company
                except:
                    company_name = origin_id.replace('@', '')
                    company = Company.objects.create(community=self.source.community, name=company_name)
                    SourceGroup.objects.create(origin_id=origin_id, company=company, source=self.source, name=company_name)
                    identity.member.company = company
            identity.member.save()
        else:
            print("Failed to lookup identity info: %s" % resp.content)

    def import_channel(self, channel, from_date, full_import=False):
      source = channel.source
      community = source.community
      github_path = channel.origin_id.split('/')

      owner = github_path[3]
      repo = github_path[4]

      tag_matcher = re.compile(r'\@([a-zA-Z0-9]+)')
      found_members = dict()

      from_date_str = from_date.strftime(GITHUB_TIMESTAMP)
      issues_page = 1
      while (issues_page):
        repo_issues_url = GITHUB_ISSUES_URL % {'owner': owner, 'repo': repo, 'since': from_date_str, 'page': issues_page}
            
        resp = self.api_call(repo_issues_url)
        if resp.status_code == 200:
            issues = resp.json()
            for issue in issues:

                participants = set()
                conversations = set()
                tstamp = datetime.datetime.strptime(issue['created_at'], GITHUB_TIMESTAMP)
                github_convo_link = issue['url']
                if self.verbosity >= 3:
                    print("Found issue: %s" % github_convo_link)

                # Add Member
                github_user_id = 'github.com/%s' % issue['user']['login']
                member = self.make_member(github_user_id, channel=channel, detail=issue['user']['login'], tstamp=tstamp, name=issue['user']['login'], speaker=True)

                # If there are comments it's a Conversation
                if issue.get('comments', 0) >= 0:
                    issue_body = issue['body']
                    if issue_body is not None:
                        issue_body = issue_body.replace("\x00", "\uFFFD")
                    convo = self.make_conversation(origin_id=github_convo_link, channel=channel, speaker=member, content=issue_body, tstamp=tstamp, location=issue['html_url'])
                    conversations.add(convo)
                    # Pull Requests are Contributions
                    if 'pull_request' in issue:
                        contrib, created = Contribution.objects.update_or_create(origin_id=github_convo_link, community=community, source=source, defaults={'contribution_type':self.PR_CONTRIBUTION, 'channel':channel, 'author':member, 'timestamp':tstamp, 'title':issue['title'][:255], 'location':issue['html_url']})
                        contrib.update_activity(convo.activity)
                        # Not all comments should get the channel tag, but all PRs should
                        if channel.tag:
                            contrib.tags.add(channel.tag)
                            convo.tags.add(channel.tag)
                        convo.contribution = contrib
                        convo.save()


                    participants.add(member)

                    comment_resp = self.api_call(issue['comments_url'])
                    if comment_resp.status_code == 200:
                        comments = comment_resp.json()
                        for comment in comments:
                            comment_tstamp = datetime.datetime.strptime(comment['created_at'], GITHUB_TIMESTAMP)
                            comment_user_id = 'github.com/%s' % comment['user']['login']
                            comment_member = self.make_member(comment_user_id, channel=channel, detail=comment['user']['login'], tstamp=comment_tstamp, name=comment['user']['login'], speaker=True)
                            comment_body = comment['body']
                            if comment_body is not None:
                                comment_body = comment_body.replace("\x00", "\uFFFD")
                            comment_convo = self.make_conversation(origin_id=comment['url'], channel=channel, speaker=comment_member, content=comment_body, tstamp=comment_tstamp, location=comment['html_url'], thread=convo)
                            participants.add(comment_member)
                            conversations.add(comment_convo)
                            tagged = set(tag_matcher.findall(comment['body']))
                            if tagged:
                                for tagged_user in tagged:
                                    if tagged_user in found_members:
                                        participants.add(found_members[tagged_user])
                                    else:
                                        try:
                                            tagged_user_id = "github.com/%s" % tagged_user
                                            tagged_contact = Contact.objects.get(origin_id=tagged_user_id, source=source)
                                            participants.add(tagged_contact.member)
                                        except:
                                            pass#print("    Failed to find Contact for %s" % tagged_user)
                    else:
                        if self.verbosity >= 1:
                            print("Error fetching comments for %s, API returned %s" % (github_convo_link, comment_resp.status_code))
                else:
                    if self.verbosity >= 2:
                        print("No comments found on %s" % github_convo_link)

                try:
                    tagged = set(tag_matcher.findall(issue['body']))
                    if tagged:
                        for tagged_user in tagged:
                            tagged_user_id = 'github.com/%s' % tagged_user
                            if tagged_user_id in self._member_cache:
                                participants.add(self._member_cache[tagged_user_id])
                            else:
                                try:
                                    tagged_contact = Contact.objects.get(origin_id=tagged_user_id, source=source)
                                    participants.add(tagged_contact.member)
                                except:
                                    pass#print("    Failed to find Contact for %s" % tagged_user)
                except:
                    pass

                # Add everybody involved as a participant in every conversation
                for convo in conversations:
                    self.add_participants(convo, participants)
        else:
            raise RuntimeError("Error reading issues from Github, API returned %s" % resp.status_code)

        # If there are more pages of issues, continue on to the next apge
        if 'link' in resp.headers and 'rel="next"' in resp.headers['link']:
            issues_page+= 1
        else:
            break