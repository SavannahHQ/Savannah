import datetime
import re
import requests
from requests_oauthlib import OAuth2Session
from django.conf import settings
from django.shortcuts import redirect, get_object_or_404, reverse, render
from django.urls import path
from django.contrib import messages
from django import forms

from corm.plugins import BasePlugin, PluginImporter, AUTH_KIND_OAUTH, answer_rejects_sign_in, pending_reconnect, finish_reconnect, find_existing_source, offer_existing_source, bind_reconnect
from corm.models import *
from frontendv2.views import SavannahView

FACEBOOK_API_VERSION = 'v17.0'
FACEBOOK_API_ROOT = 'https://graph.facebook.com/%s' % FACEBOOK_API_VERSION
FACEBOOK_SELF_URL = FACEBOOK_API_ROOT + '/me?fields=id,name,groups{name,administrator,member_count}'
FACEBOOK_ME_URL = FACEBOOK_API_ROOT + '/me'
FACEBOOK_GROUP_FEED = FACEBOOK_API_ROOT + '/%s/feed?fields=message,created_time,updated_time,from,source,link,type,comments'
FACEBOOK_PROFILE_URL = FACEBOOK_API_ROOT + '/%s?fields=name,link,picture'
FACEBOOK_GROUP_EVENTS = FACEBOOK_API_ROOT + '/%s/events?fields=name,description,owner,start_time,end_time,is_draft,is_canceled'
FACEBOOK_TIMESTAMP = '%Y-%m-%dT%H:%M:%S%z'

AUTHORIZATION_BASE_URL = 'https://www.facebook.com/%s/dialog/oauth' % FACEBOOK_API_VERSION
TOKEN_URL = 'https://graph.facebook.com/%s/oauth/access_token' % FACEBOOK_API_VERSION

# Graph API error codes for an access token that is no longer valid.
FACEBOOK_INVALID_TOKEN_CODES = (102, 190)


def facebook_rejects_sign_in(resp):
    """Facebook answers an expired or revoked token with error code 190, usually as a 400."""
    if answer_rejects_sign_in(resp):
        return True
    if resp.status_code not in (400, 403):
        return False
    try:
        data = resp.json()
    except ValueError:
        return False
    error = data.get('error') if isinstance(data, dict) else None
    return isinstance(error, dict) and error.get('code') in FACEBOOK_INVALID_TOKEN_CODES


class FacebookOrgForm(forms.ModelForm):
    class Meta:
        model = Source
        fields = ['auth_id']
        labels = {
            'auth_id': 'Group',
        }
        widgets = {
            'auth_id': forms.Select(),
        }
    # class Media:
        # js = ('js/form_other_field.js',)
    
    def __init__(self, *args, **kwargs):
        super(FacebookOrgForm, self).__init__(*args, **kwargs)
        self.fields['auth_id'].required = True
        #self.fields['other'] = forms.CharField(label="Facebook URL", required=False)

class SourceAdd(SavannahView):
    def _add_sources_message(self):
        pass

    def as_view(request):
        try:
            cred = UserAuthCredentials.objects.get(user=request.user, connector="corm.plugins.facebook")
        except UserAuthCredentials.DoesNotExist:
            return authenticate(request)
        API_HEADERS =  {
            'Authorization': 'token %s' % cred.auth_secret,
        }

        if not cred.auth_id:
            resp = requests.get(FACEBOOK_SELF_URL, headers=API_HEADERS)
            if resp.status_code == 200:
                data = resp.json()
                cred.auth_id = data['login']
                cred.save()

        view = SourceAdd(request, community_id=request.session['community'])
        new_source = Source(community=view.community, connector="corm.plugins.facebook", server="https://facebook.com", auth_id=cred.auth_id, auth_secret=cred.auth_secret, icon_name="fab fa-facebook")

        group_choices = []
        group_names = {}
        resp = requests.get(FACEBOOK_SELF_URL, headers=API_HEADERS, params={'access_token': cred.auth_secret})
        if resp.status_code == 200:
            data = resp.json()
            for grp in data['groups']['data']:
                if grp['administrator']:
                    group_choices.append((grp['id'], grp['name']))
                    group_names[grp['id']] = grp['name']
        else:
            messages.error(request, "Failed to retrieve Facebook groups: %s"%  resp.content)

        if request.method == "POST":
            form = FacebookOrgForm(data=request.POST, instance=new_source)
            if form.is_valid():
                source = form.save(commit=False)
                existing = find_existing_source(source)
                if existing is not None:
                    return offer_existing_source(request, view, existing)
                source.name = group_names[source.auth_id]
                source.save()
                Channel.objects.get_or_create(source=source, origin_id=source.auth_id, name=source.name)
                messages.success(request, "Your Facebook group <b>%s</b>has been added." %  source.name)
                return redirect('sources', community_id=view.community.id)

        # org_choices.append(("other", "other..."))
        form = FacebookOrgForm(instance=new_source)
        form.fields['auth_id'].widget.choices = group_choices
        context = view.context
        context.update({
            "source_form": form,
            'source_plugin': 'Facebook',
            'submit_text': 'Add',
            'submit_class': 'btn btn-success',
        })
        return render(request, "savannahv2/source_add.html", context)

def authenticate(request):
    community = get_object_or_404(Community, id=request.session['community'])
    client_id = settings.FACEBOOK_CLIENT_ID
    facebook_auth_scope = [
        'groups_access_member_info',
        'public_profile',
    ]
    callback_uri = request.build_absolute_uri(reverse('facebook_callback'))
    client = OAuth2Session(client_id, scope=facebook_auth_scope, redirect_uri=callback_uri)
    authorization_url, state = client.authorization_url(AUTHORIZATION_BASE_URL)

    # State is used to prevent CSRF, keep this for later.
    request.session['oauth_state'] = state
    bind_reconnect(request, "corm.plugins.facebook")
    return redirect(authorization_url)


def callback(request):
    client_id = settings.FACEBOOK_CLIENT_ID
    client_secret = settings.FACEBOOK_CLIENT_SECRET
    callback_uri = request.build_absolute_uri(reverse('facebook_callback'))
    client = OAuth2Session(client_id, state=request.session['oauth_state'], redirect_uri=callback_uri)
    community = get_object_or_404(Community, id=request.session['community'])

    try:
        token = client.fetch_token(TOKEN_URL, code=request.GET.get('code', None), client_secret=client_secret)
        cred, created = UserAuthCredentials.objects.update_or_create(user=request.user, connector="corm.plugins.facebook", server="https://facebook.com", defaults={"auth_secret": token['access_token']})
        reconnecting = pending_reconnect(request, "corm.plugins.facebook")
        if reconnecting is not None:
            return finish_reconnect(request, reconnecting, token['access_token'])

        return redirect('facebook_add')

    except Exception as e:
        messages.add_message(request, messages.ERROR, 'Unable to connect Facebook: %s' % e)
        return redirect(reverse('sources', kwargs={'community_id':community.id}))

urlpatterns = [
    path('add', SourceAdd.as_view, name='facebook_add'),
    path('auth', authenticate, name='facebook_auth'),
    path('callback', callback, name='facebook_callback'),
]

class FacebookPlugin(BasePlugin):

    def get_add_view(self):
        return SourceAdd.as_view

    def get_identity_url(self, contact):
        return "https://www.facebook.com/photo/?fbid=%s" % contact.origin_id

    def get_company_url(self, group):
        if group.origin_id[0] == '@':
            return "https://facebook.com/%s" % group.origin_id[1:]
        else:
            return None

    def get_channel_url(self, channel):
        return "https://www.facebook.com/groups/%s" % channel.origin_id

    def get_icon_name(self):
        return 'fab fa-facebook'

    def get_auth_url(self):
        return reverse('facebook_auth')

    def get_source_type_name(self):
        return "Facebook"

    def get_import_command_name(self):
        return "facebook"


    def get_source_importer(self, source):
        return FacebookImporter(source)

    def get_auth_kind(self):
        return AUTH_KIND_OAUTH

    def rejects_sign_in(self, resp):
        return facebook_rejects_sign_in(resp)

    def check_auth(self, source):
        self.auth_check_request(FACEBOOK_ME_URL, headers={'Authorization': f'Bearer {source.auth_secret}'}, params={'fields': 'id'})

    def get_channels(self, source):
        channels = [
            {'id': source.auth_id, 'name': source.name, 'topic': 'Members, discussions and events', 'count':10},
            # {'id': 'discussions', 'name': 'Discussions', 'topic': 'Posts and comments', 'count':9},
            # {'id': 'events', 'name': 'Events', 'topic': 'Events and attendees', 'count':8},
        ]

        return channels

class FacebookImporter(PluginImporter):

    def __init__(self, source):
        super().__init__(source)
        self.API_PARAMS =  {
            'access_token': source.auth_secret,
        }
        self.TIMESTAMP_FORMAT = FACEBOOK_TIMESTAMP

        support, created = ContributionType.objects.get_or_create(
            community=source.community,
            source_id=source.id,
            name="Support",
        )
        feedback, created = ContributionType.objects.get_or_create(
            community=source.community,
            source_id=source.id,
            name="Feedback",
        )

    def api_call(self, path):
        return self.api_request(path, headers=self.API_PARAMS, params={'access_token': self.source.auth_secret})

    def update_identity(self, identity):
        resp = self.api_call(FACEBOOK_PROFILE_URL % identity.origin_id)
        if resp.status_code == 200:
            data = resp.json()
            identity.name = data['name']            
            identity.avatar_url = data['picture']['data']['url']
            identity.save()

            if identity.member.name == identity.detail and identity.name is not None:
                identity.member.name = identity.name
                identity.member.save()
            if identity.member.avatar_url is None:
                identity.member.avatar_url = identity.avatar_url
                identity.member.save()
        else:
            print("Failed to lookup identity info: %s" % resp.content)

    def import_channel(self, channel, from_date, full_import=False):
        source = channel.source
        community = source.community

        self.import_discussions(channel, from_date, full_import)
        self.import_events(channel, from_date, full_import)

    def import_discussions(self, channel, from_date, full_import):
        has_more = True
        next_page = FACEBOOK_GROUP_FEED % channel.origin_id
        if not full_import:
            next_page += '&since='+self.strftime(from_date)
        while (has_more):
            has_more = False

            resp = self.api_call(next_page)
            if resp.status_code == 200:
                data = resp.json()
                for post in data['data']:
                    if post.get('type', None) == 'status':
                        self.import_post(channel, post)


                if 'paging' in data and 'next' in data['paging']:
                    next_page = data['paging']['next']
                    has_more = True
            else:
                print("%s: %s" % (resp.status_code, resp.content))
                error = resp.json()["error"]
                raise RuntimeError("%s: %s" % (error['type'], error['message']))
                
        # raise RuntimeError("Not implemented")
    def import_post(self, channel, post):
        tstamp = self.strptime(post['created_time'])
        msg = post['message']
        speaker_name = post['from']['name']
        speaker_id = post['from']['id']
        group_id, post_id = post['id'].split('_')
        fb_link = 'https://www.facebook.com/groups/%s/posts/%s/' % (group_id, post_id)
        speaker = self.make_member(speaker_id, speaker_name, tstamp=tstamp, channel=channel, name=speaker_name, speaker=True, replace_first_seen=True)
        convo = self.make_conversation(post_id, channel=channel, speaker=speaker, content=msg, tstamp=tstamp, location=fb_link, thread=None)
        print("%s: %s" % (speaker_name, msg))
        if 'comments' in post:
            for comment in post['comments']['data']:
                self.import_comment(channel, comment, thread=convo)

    def import_comment(self, channel, comment, thread):
        tstamp = self.strptime(comment['created_time'])
        msg = comment['message']
        speaker_name = comment['from']['name']
        speaker_id = comment['from']['id']
        comment_id = comment['id']
        fb_link = thread.location + '?comment_id=' + comment_id
        speaker = self.make_member(speaker_id, speaker_name, tstamp=tstamp, channel=channel, name=speaker_name, speaker=True, replace_first_seen=True)
        convo = self.make_conversation(comment_id, channel=channel, speaker=speaker, content=msg, tstamp=tstamp, location=fb_link, thread=thread)
        print("|- %s: %s" % (speaker_name, msg))

    def import_events(self, channel, from_date, full_import):
        cursor = ''
        has_more = True
        next_page = FACEBOOK_GROUP_EVENTS % channel.origin_id
        if not full_import:
            next_page += '&since='+self.strftime(from_date)
        while (has_more):
            has_more = False

            resp = self.api_call(next_page + '&after=' + cursor)
            if resp.status_code == 200:
                data = resp.json()
                for event in data['data']:
                    if event['is_draft'] or event['is_canceled']:
                        continue
                    start_time = self.strptime(event['start_time'])
                    if 'end_time' in event:
                        end_time = self.strptime(event['end_time'])
                    else:
                        end_time = start_time + datetime.timedelta(hours=1)
                    name = event['name']
                    description = event['description']
                    event_id = event['id']
                    fb_link = 'https://www.facebook.com/events/%s/' % event_id
                    self.make_event(event_id, channel, title=name, description=description, start=start_time, end=end_time, location=fb_link)


                if 'paging' in data and 'cursors' in data['paging'] and data['paging']['cursors']['after'] != cursor and data['paging']['cursors']['after'] != data['paging']['cursors']['before']:
                    cursor = data['paging']['cursors']['after']
                    has_more = True
            else:
                print("%s: %s" % (resp.status_code, resp.content))
                error = resp.json()["error"]
                raise RuntimeError("%s: %s" % (error['type'], error['message']))
 

