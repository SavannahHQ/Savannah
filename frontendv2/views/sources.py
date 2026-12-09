import operator
from functools import reduce
import datetime
from django.shortcuts import render, get_object_or_404, redirect, reverse
from django.contrib.auth.decorators import login_required
from django.db.models import F, Q, Count, Max, fields
from django.db.models.fields.related import RelatedField
from django.contrib import messages
from django.http import JsonResponse
from django import forms
from django.db import transaction
from django.utils.html import format_html, format_html_join

from corm.models import *
from corm.connectors import ConnectionManager

from frontendv2.views import SavannahView

class Sources(SavannahView):
    def __init__(self, request, community_id, json=False):
        self._is_json = json
        super().__init__(request, community_id)
        self.active_tab = "sources"

    def all_sources(self):
        return Source.objects.filter(community=self.community).exclude(connector='corm.plugins.null').annotate(channel_count=Count('channel', filter=Q(channel__enabled=True), distinct=True), member_count=Count('contact', distinct=True))

    def _add_sources_message(self):
        if self.request.method == "GET":
            if self.community.source_set.all().count() == 0:
                messages.info(self.request, "Add a source for your community activity using the <div class=\"btn btn-success btn-sm\"><i class=\"fas fa-plus\"></i> Add</div> button below.")
            else:
                super()._add_sources_message()
       
    def available_plugins(self):
        return sorted(ConnectionManager.CONNECTOR_PLUGINS.values(), key=lambda x: x.get_source_type_name().lower())

    @login_required
    def as_view(request, community_id):
        view = Sources(request, community_id)
        if request.method == "POST":
            if 'disable_source' in request.POST:
                source = get_object_or_404(Source, id=request.POST.get('disable_source'))
                source.enabled = False
                source.save()
                return redirect('sources', community_id=community_id)
            if 'enable_source' in request.POST:
                if not view.community.management.can_add_source():
                    view.community.management.upgrade_message(request, "You have reach your maximum number of Sources")
                    return redirect('sources', community_id=community_id)
                source = get_object_or_404(Source, id=request.POST.get('enable_source'))
                source.enabled = True
                source.save()
                return redirect('sources', community_id=community_id)
            if 'remove_source' in request.POST:
                source = get_object_or_404(Source, id=request.POST.get('remove_source'))
                context = view.context
                context.update({'object_type':"Source", 'object_name': source.name, 'object_id': source.id})
                contacts_count = source.contact_set.all().count()
                channel_count = source.channel_set.all().count()
                conversation_count = Conversation.objects.filter(channel__source=source).count()
                context['object_dependencies'] = [
                    (contacts_count, pluralize(contacts_count, "identity", "identities")),
                    (channel_count, pluralize(channel_count, "channel")),
                    (conversation_count, pluralize(conversation_count, "conversation")),
                ]
                return render(request, "savannahv2/delete_confirm.html", context)
            elif 'delete_confirm' in request.POST:
                source = get_object_or_404(Source, id=request.POST.get('object_id'))
                source_name = source.name
                source.delete()
                messages.success(request, "Deleted source: <b>%s</b>" % source_name)
                return redirect('sources', community_id=community_id)
        return render(request, "savannahv2/sources.html", view.context)

    @login_required
    def as_json(request, community_id):
        view = Sources(request, community_id, json=True)
        nodes = list()
        links = list()
        member_map = dict()
        connection_counts = dict()
        connected = set()

        contact_filter = Q(contact__member__last_seen__gte=datetime.datetime.now() - datetime.timedelta(days=30))
        sources = Source.objects.filter(community=view.community).exclude(connector="corm.plugins.null").annotate(contact_count=Count('contact', filter=contact_filter, distinct=True))
        source_node_color = "1cc88a"
        for source in sources:
            if source.contact_count > 0:
                link = reverse('channels', kwargs={'community_id':source.community_id, 'source_id':source.id})
                nodes.append({"id":'s%s'%source.id, "name":"%s (%s)" % (source.name, ConnectionManager.display_name(source.connector)), "link":link, "color":source_node_color, "connections":source.contact_count})
            
        contacts = Contact.objects.filter(source__community=view.community, member__last_seen__gte=datetime.datetime.now() - datetime.timedelta(days=30))
        contacts = contacts.annotate(member_name=F('member__name'), member_role=F('member__role'), tag_count=Count('member__tags'))
        contacts = contacts.order_by('-member__last_seen')[:1000]

        for contact in contacts:
            links.append({"source":'s%s'%contact.source_id, "target":'m%s'%contact.member_id})
            connected.add((contact.source_id, contact.member_id))
            member_map[contact.member_id] = contact
            if contact.member_id not in connection_counts:
                connection_counts[contact.member_id] = 1
            else:
                connection_counts[contact.member_id] += 1

        for member_id, contact in member_map.items():
            tag_color = "1f77b4"
            if contact.tag_count > 0:
                tags = Tag.objects.filter(member__id=member_id)
                if len(tags) > 0:
                    tag_color = tags[0].color
            elif contact.member_role == Member.BOT:
                tag_color = "aeaeae"
            elif contact.member_role == Member.STAFF:
                tag_color = "36b9cc"

            link = reverse('member_profile', kwargs={'member_id':member_id})
            nodes.append({"id":'m%s'%member_id, "name":contact.member_name, "link":link, "color":tag_color, "connections":connection_counts.get(member_id, 0)})
                    
        return JsonResponse({"nodes":nodes, "links":links})

@login_required
def add_source(request, community_id, connector):
    community = get_object_or_404(Community, id=community_id)
    if not community.management.can_add_source():
        community.management.upgrade_message(request, "You have reach your maximum number of Sources")
        return redirect('sources', community_id=community.id)

    plugin = ConnectionManager.CONNECTOR_PLUGINS[connector]
    plugin_add_view = plugin.get_add_view()
    return plugin_add_view(request)

class Channels(SavannahView):
    # Messages about added channels name them when there are no more than this.
    NAMED_IN_MESSAGES = 5
    # The most channels one Add selected or Add all tracks at a time.
    MAX_CHANNELS_PER_ADD = 200
    # The most channels one Remove selected or Remove all removes at a time.
    MAX_CHANNELS_PER_REMOVE = 200
    # The removal confirmation page names the channels when there are no more than this.
    NAMED_ON_CONFIRM = 10

    def __init__(self, request, community_id, source_id):
        super().__init__(request, community_id)
        self.source = get_object_or_404(Source, id=source_id, community=self.community)
        self.active_tab = "sources"
        self.available_channels = []
        self.search_channels = None

    def _add_sources_message(self):
        pass

    def all_channels(self):
        return Channel.objects.filter(source=self.source).annotate(activity_count=Count('activity', distinct=True)).order_by('name')

    def _get_source_channels(self, request):
        channels = []
        if not settings.DEBUG and 'source_channels_cache' in request.session:
            if int(request.session.get('source_channels_source')) == self.source.id and request.session.get('source_channels_expiration') >= datetime.datetime.timestamp(datetime.datetime.utcnow()):
                cached_channels = request.session.get('source_channels_cache')
                if len(cached_channels) > 0:
                    return cached_channels            
        if self.source.connector in ConnectionManager.CONNECTOR_PLUGINS:
            plugin  = ConnectionManager.CONNECTOR_PLUGINS[self.source.connector]
            try:
                if request.session.get('source_channels_search') is not None:
                    channels = plugin.search_channels(self.source, request.session.get('source_channels_search'))
                else:
                    channels = plugin.get_channels(self.source)
                request.session['source_channels_search'] = None
                request.session['source_channels_cache'] = channels
                request.session['source_channels_source'] = self.source.id
                request.session['source_channels_expiration'] = datetime.datetime.timestamp(datetime.datetime.utcnow() + datetime.timedelta(minutes=10))
            except Exception as e:
                messages.warning(self.request, "Unable to list available channels: %s" % e)
        return channels

    def fetch_available_channels(self, request):
        tracked_channel_ids = [channel.origin_id for channel in Channel.objects.filter(source=self.source)]
        channels = []
        for channel in self._get_source_channels(request):
            if channel['id'] not in tracked_channel_ids:
                channels.append(channel)
        self.available_channels = sorted(channels, key=lambda c: c['count'], reverse=True)

    def search_available_channels(self, request, text):
        tracked_channel_ids = [channel.origin_id for channel in Channel.objects.filter(source=self.source)]
        channels = []
        plugin = ConnectionManager.CONNECTOR_PLUGINS[self.source.connector]
        try:
            for channel in plugin.search_channels(self.source, text):
                if channel['id'] not in tracked_channel_ids:
                    channels.append(channel)
            request.session['source_channels_search'] = text
            request.session['source_channels_cache'] = channels
            request.session['source_channels_source'] = self.source.id
            request.session['source_channels_expiration'] = datetime.datetime.timestamp(datetime.datetime.utcnow() + datetime.timedelta(minutes=10))
        except Exception as e:
            messages.warning(self.request, "Unable to list available channels: %s" % e)
        self.available_channels = sorted(channels, key=lambda c: c['count'], reverse=True)

    def available_private_count(self):
        return sum(1 for channel in self.available_channels if channel.get('is_private', False))

    def available_public_count(self):
        return len(self.available_channels) - self.available_private_count()

    def track_selected_channels(self, request, origin_ids):
        """Track the channels with the given ids, from the provider's channel list."""
        plugin = ConnectionManager.CONNECTOR_PLUGINS.get(self.source.connector)
        if plugin is not None:
            self.track_channels(plugin, self._get_source_channels(request), origin_ids)

    def track_all_channels(self, request, search=None):
        """Track every channel the provider lists, or that matches the search, except private ones."""
        plugin = ConnectionManager.CONNECTOR_PLUGINS.get(self.source.connector)
        if plugin is None:
            return
        if search:
            try:
                source_channels = plugin.search_channels(self.source, search)
            except Exception as e:
                messages.warning(self.request, "Unable to list available channels: %s" % e)
                return
        else:
            source_channels = self._get_source_channels(request)
        self.track_channels(plugin, source_channels)

    def track_channels(self, plugin, source_channels, origin_ids=None):
        """Track channels from the provider's list: those with the given ids, or all of them.

        Only channels in source_channels are ever added, so an id the provider does not
        list is ignored. Channels already tracked are skipped. Adding all of them leaves
        out private channels, which have to be chosen one by one. At most
        MAX_CHANNELS_PER_ADD channels are added at a time.
        """
        wanted = None if origin_ids is None else {str(origin_id) for origin_id in origin_ids}
        name_length = Channel._meta.get_field('name').max_length
        origin_id_length = Channel._meta.get_field('origin_id').max_length

        with transaction.atomic():
            # Adds to the same source wait for each other, so none is tracked twice.
            Source.objects.select_for_update().filter(pk=self.source.pk).exists()
            skipped = set(Channel.objects.filter(source=self.source).values_list('origin_id', flat=True))
            chosen = []
            left_out = []
            for channel in source_channels:
                origin_id = str(channel['id'])
                if origin_id in skipped or len(origin_id) > origin_id_length:
                    continue
                if wanted is not None and origin_id not in wanted:
                    continue
                skipped.add(origin_id)
                if wanted is None and channel.get('is_private', False):
                    left_out.append(channel)
                else:
                    chosen.append(channel)

            capped = len(chosen) > self.MAX_CHANNELS_PER_ADD
            chosen = chosen[:self.MAX_CHANNELS_PER_ADD]
            added = Channel.objects.bulk_create([
                Channel(source=self.source, origin_id=str(channel['id']), name=str(channel['name'])[:name_length])
                for channel in chosen
            ])

        private = [c for c, channel in zip(added, chosen) if channel.get('is_private', False)]
        warnings = []
        for c in added:
            msg = plugin.get_channel_add_warning(c)
            if msg and msg not in warnings:
                warnings.append(msg)

        self._report_tracked_channels(added, private, warnings)
        if capped:
            messages.info(self.request, format_html("Added the first {} - add again for the rest.", self.MAX_CHANNELS_PER_ADD))
        if left_out:
            self._report_private_left_out([channel['name'] for channel in left_out])

    def _report_tracked_channels(self, added, private, warnings):
        if not added:
            messages.info(self.request, "No new channels were added.")
            return

        if len(added) == 1:
            messages.success(self.request, format_html("<b>{}</b> has been added to your community tracker, and will appear in the next import", added[0].name))
        elif len(added) <= self.NAMED_IN_MESSAGES:
            messages.success(self.request, format_html("{} channels have been added to your community tracker, and will appear in the next import: {}", len(added), self._channel_names(c.name for c in added)))
        else:
            messages.success(self.request, format_html("{} channels have been added to your community tracker, and will appear in the next import.", len(added)))

        if len(private) == 1:
            messages.warning(self.request, format_html("<h5><b>WARNING!</b></h5><b>{}</b> is a private channel, but imported conversations will be visible to all of your managers in Savannah.<br/><br/>Delete this channel if it may contain sensitive information you don't want other managers to see.", private[0].name))
        elif private:
            messages.warning(self.request, format_html("<h5><b>WARNING!</b></h5>{} are private channels, but imported conversations will be visible to all of your managers in Savannah.<br/><br/>Delete any of these channels that may contain sensitive information you don't want other managers to see.", self._channel_names(c.name for c in private)))

        for msg in warnings:
            messages.warning(self.request, msg)

    def _report_private_left_out(self, names):
        if len(names) == 1:
            messages.info(self.request, format_html("<b>{}</b> is a private channel and was not added - select it individually to add it.", names[0]))
        elif len(names) <= self.NAMED_IN_MESSAGES:
            messages.info(self.request, format_html("{} private channels were not added - select them individually to add them: {}", len(names), self._channel_names(names)))
        else:
            messages.info(self.request, format_html("{} private channels were not added - select them individually to add them.", len(names)))

    def _channel_names(self, names):
        return format_html_join(", ", "<b>{}</b>", ((name,) for name in names))

    def _channels_to_remove(self, ids):
        """The source's tracked channels with the given ids, or all of them when ids is None.

        Ids that are not tracked channels of this source are ignored. Returns at most
        MAX_CHANNELS_PER_REMOVE channels, and whether there were more.
        """
        if ids is None:
            channels = Channel.objects.filter(source=self.source)
        else:
            ids = [int(channel_id) for channel_id in ids if channel_id.isascii() and channel_id.isdecimal() and len(channel_id) <= 18]
            channels = Channel.objects.filter(source=self.source, id__in=ids)
        channels = list(channels.order_by('name', 'id')[:self.MAX_CHANNELS_PER_REMOVE + 1])
        return channels[:self.MAX_CHANNELS_PER_REMOVE], len(channels) > self.MAX_CHANNELS_PER_REMOVE

    def confirm_remove_channels(self, request, ids=None):
        """The page that asks before removing channels, or None when there is nothing to remove."""
        channels, more = self._channels_to_remove(ids)
        if not channels:
            messages.info(self.request, "No channels were removed.")
            return None
        conversation_count = Conversation.objects.filter(channel__in=channels).count()
        contribution_count = Contribution.objects.filter(channel__in=channels).count()
        event_count = Event.objects.filter(channel__in=channels).count()
        activity_count = Activity.objects.filter(channel__in=channels).count()
        context = self.context
        context.update({
            'remove_channels': channels,
            'remove_named': len(channels) <= self.NAMED_ON_CONFIRM,
            'remove_more': more,
            'remove_cap': self.MAX_CHANNELS_PER_REMOVE,
            'remove_dependencies': [
                (count, pluralize(count, name, plural))
                for count, name, plural in (
                    (conversation_count, "conversation", "conversations"),
                    (contribution_count, "contribution", "contributions"),
                    (event_count, "event", "events"),
                    (activity_count, "activity", "activities"),
                )
                if count
            ],
        })
        return render(request, "savannahv2/channels_remove_confirm.html", context)

    def remove_channels(self, ids):
        """Remove the source's tracked channels with the given ids, along with their data."""
        with transaction.atomic():
            channels, more = self._channels_to_remove(ids)
            names = [channel.name for channel in channels]
            Channel.objects.filter(source=self.source, id__in=[channel.id for channel in channels]).delete()

        if not names:
            messages.info(self.request, "No channels were removed.")
        elif len(names) == 1:
            messages.success(self.request, format_html("Removed <b>{}</b>", names[0]))
        elif len(names) <= self.NAMED_IN_MESSAGES:
            messages.success(self.request, format_html("Removed {} channels: {}", len(names), self._channel_names(names)))
        else:
            messages.success(self.request, format_html("Removed {} channels.", len(names)))
        if more:
            messages.info(self.request, format_html("Removed the first {} - remove again for the rest.", self.MAX_CHANNELS_PER_REMOVE))

    @login_required
    def as_view(request, community_id, source_id):
        view = Channels(request, community_id, source_id)

        if request.method == 'POST':
            if 'remove_selected' in request.POST or 'remove_all' in request.POST:
                ids = None if 'remove_all' in request.POST else request.POST.getlist('remove_channel_ids')
                confirm_page = view.confirm_remove_channels(request, ids)
                if confirm_page is not None:
                    return confirm_page
                return redirect('channels', community_id=community_id, source_id=source_id)
            if 'remove_confirm' in request.POST:
                view.remove_channels(request.POST.getlist('channel_ids'))
                return redirect('channels', community_id=community_id, source_id=source_id)
            if 'track_all' in request.POST:
                view.track_all_channels(request, request.POST.get('search_channels', '').strip())
                return redirect('channels', community_id=community_id, source_id=source_id)
            if 'track_selected' in request.POST:
                view.track_selected_channels(request, request.POST.getlist('track_channel_ids'))
                return redirect('channels', community_id=community_id, source_id=source_id)
            if 'track_channel_id' in request.POST:
                view.track_selected_channels(request, [request.POST.get('track_channel_id')])
                return redirect('channels', community_id=community_id, source_id=source_id)
            if 'disable_channel' in request.POST:
                channel = get_object_or_404(Channel, id=request.POST.get('disable_channel'))
                channel.enabled = False
                channel.save()
                return redirect('channels', community_id=community_id, source_id=source_id)
            if 'enable_channel' in request.POST:
                channel = get_object_or_404(Channel, id=request.POST.get('enable_channel'))
                channel.enabled = True
                channel.save()
                return redirect('channels', community_id=community_id, source_id=source_id)
            if 'remove_channel' in request.POST:
                channel = get_object_or_404(Channel, id=request.POST.get('remove_channel'))
                context = view.context
                context.update({'object_type':"Channel", 'object_name': channel.name, 'object_id': channel.id})
                conversation_count = channel.conversation_set.all().count()
                context['object_dependencies'] = [
                    (conversation_count, pluralize(conversation_count, "conversation")),
                ]
                return render(request, "savannahv2/delete_confirm.html", context)
            elif 'delete_confirm' in request.POST:
                channel = get_object_or_404(Channel, id=request.POST.get('object_id'))
                channel_name = channel.name
                channel.delete()
                messages.success(request, "Deleted channel: <b>%s</b>" % channel_name)

                return redirect('channels', community_id=community_id, source_id=source_id)

        if 'search_channels' in request.GET:
            if request.GET.get('search_channels', '') == '':
                request.session['source_channels_search'] = None
                view.search_channels = None
            else:
                view.search_available_channels(request, request.GET.get('search_channels'))
                view.search_channels = request.GET.get('search_channels')
        elif 'source_channels_search' in request.session and request.session['source_channels_search'] is not None and int(request.session.get('source_channels_source')) == source_id and request.session.get('source_channels_expiration') >= datetime.datetime.timestamp(datetime.datetime.utcnow()):
            view.search_available_channels(request, request.session.get('source_channels_search'))
            view.search_channels = request.session.get('source_channels_search')
        else:
            view.fetch_available_channels(request)
        return render(request, "savannahv2/channels.html", view.context)

from django.http import JsonResponse
@login_required
def tag_channel(request, community_id, source_id):
    source = get_object_or_404(Source, id=source_id)
    if request.method == "POST":
        try:
            channel_id = request.POST.get('channel_id')
            channel = Channel.objects.get(source_id=source_id, id=channel_id)
            tag_id = request.POST.get('tag_select')
            if tag_id == '':
                channel.tag = None
            else:
                tag = Tag.objects.get(community_id=community_id, id=tag_id)
                channel.tag = tag
            channel.save()
            return JsonResponse({'success': True, 'errors':None})
        except Exception as e:
            return JsonResponse({'success':False, 'errors':str(e)})
    return JsonResponse({'success':False, 'errors':'Only POST method supported'})
    
class FileUploadForm(forms.ModelForm):
    class Meta:
        model = UploadedFile
        fields = ['name', 'uploaded_to', 'source', 'import_tag']

    def __init__(self, *args, **kwargs):
        super(FileUploadForm, self).__init__(*args, **kwargs)
        self.fields['other'] = forms.CharField(label="Source Name", required=False)

    def limit_to(self, community):
        self.fields['source'].widget.choices = [(source.id, "%s (%s)" % (source.name, source.connector_name)) for source in Source.objects.filter(community=community)]
        self.fields['source'].widget.choices.insert(0, ('', '-----'))
        self.fields['source'].widget.choices.append(("other", "New Source..."))

        self.fields['import_tag'].widget.choices = [(tag.id, tag.name) for tag in Tag.objects.filter(community=community)]
        self.fields['import_tag'].widget.choices.insert(0, ('', '-----'))


class ImportMappingForm(forms.Form):

    def __init__(self, instance, data=None, choices=[]):
        super().__init__(data=data)
        self.instance = instance
        self.choice_list = [('', '-----')] + [(n, n.replace('_', ' ').title()) for n in choices]

        for c in self.instance.columns:
            self.fields[c] = forms.ChoiceField(label=c, choices=self.choice_list, required=False, initial=self.instance.mapping.get(c, ''))

class ImportList(SavannahView):
    def __init__(self, request, community_id):
        super().__init__(request, community_id)
        self.active_tab = "sources"

    def all_uploads(self):
        return UploadedFile.objects.filter(community_id=self.community.id).order_by('-uploaded_at')

    def as_view(request, community_id):
        view = ImportList(request, community_id)
        return render(request, 'savannahv2/imports_list.html', view.context)

class ImportInfo(SavannahView):
    def __init__(self, request, community_id, upload_id):
        super().__init__(request, community_id)
        self.active_tab = "sources"
        self.upload_id = upload_id

    @property
    def file(self):
        return UploadedFile.objects.get(id=self.upload_id)

    def as_view(request, community_id, upload_id):
        view = ImportInfo(request, community_id, upload_id)
        return render(request, 'savannahv2/import_info.html', view.context)

class ImportUpload(SavannahView):
    def __init__(self, request, community_id):
        super().__init__(request, community_id)
        self.active_tab = "sources"

    def form(self):
        upload_form = FileUploadForm(instance=self.upload)
        upload_form.limit_to(self.community)
        return upload_form
    def as_view(request, community_id):
        view = ImportUpload(request, community_id)
        view.upload = UploadedFile(community=view.community, uploaded_by=request.user, status=UploadedFile.UPLOADED)
        if 'event' in request.GET:
            try:
                view.upload.event = get_object_or_404(Event, community=view.community, id=request.GET.get('event'))
            except Exception as e:
                # print(e)
                messages.error(request, "Unknown event, you can proceed with the import but members will not be added as Attendees")
        if request.method == 'POST':
            form_data = dict(request.POST.items())
            if form_data.get('source') == 'other':
                form_data['source'] = ''
            form = FileUploadForm(data=form_data, files=request.FILES, instance=view.upload)
            form.limit_to(view.community)
            if form.is_valid():
                view.upload = form.save(commit=False)
                if 'event' in request.POST:
                    try:
                        view.upload.event = get_object_or_404(Event, community=view.community, id=request.POST.get('event'))
                    except Exception as e:
                        print(e)
                        messages.error(request, "Unknown event, you can proceed with the import but members will not be added as Attendees")
                if request.POST.get('source') == 'other':
                    view.upload.source = Source.objects.create(community=view.community, name=form.cleaned_data['other'], connector='corm.plugins.null', icon_name='fas fa-file-arrow-up')
                view.upload.save()
                messages.success(request, "File uploaded!")            
                return redirect('import_map', community_id=community_id, upload_id=view.upload.id)
            else:
                view.form = form
                messages.error(request, "Upload failed")
        return render(request, 'savannahv2/import_upload.html', view.context)

class ImportMap(SavannahView):
    def __init__(self, request, community_id, upload_id):
        super().__init__(request, community_id)
        self.upload = get_object_or_404(UploadedFile, id=upload_id)
        self.active_tab = "sources"
        self.target_fields = ['name', 'first_name', 'last_name', 'origin_id', 'first_seen', 'last_seen', 'email_address', 'phone_number', 'mailing_address', 'avatar_url', 'company', 'tags', 'note']

    def form(self):
        mapping_form = ImportMappingForm(instance=self.upload, choices=self.target_fields)
        return mapping_form

    def as_view(request, community_id, upload_id):
        view = ImportMap(request, community_id, upload_id)
        if view.upload.status == UploadedFile.PROCESSING:
            messages.warning(request, "Cannot change field mapping because this import has already started")
            return redirect('import_info', community_id=view.community.id, upload_id=view.upload.id)
        if view.upload.status == UploadedFile.COMPLETE or view.upload.status == UploadedFile.FAILED:
            messages.warning(request, "Cannot change field mapping because this import has already finished")
            return redirect('import_info', community_id=view.community.id, upload_id=view.upload.id)
        if view.upload.status == UploadedFile.CANCELED:
            messages.warning(request, "Cannot change field mapping because this import has been canceled")
            return redirect('import_info', community_id=view.community.id, upload_id=view.upload.id)

        if request.method == 'POST':
            form = ImportMappingForm(data=request.POST, instance=view.upload, choices=view.target_fields)
            if form.is_valid():
                view.upload.mapping = dict()
                for src, dst in form.cleaned_data.items():
                    view.upload.mapping[src] = dst
                # view.upload.save()
                if view.upload.source and not 'origin_id' in form.cleaned_data.values():
                    messages.error(request, "You must map a field to Origin ID when importing to a Source")
                    return render(request, 'savannahv2/import_map.html', view.context)
                if not view.upload.source and 'origin_id' in form.cleaned_data.values():
                    messages.error(request, "You cannot map a field to Origin ID because you haven't assigned a Source")
                    return render(request, 'savannahv2/import_map.html', view.context)
                view.upload.status = UploadedFile.PENDING
                view.upload.save()
                messages.success(request, "Your upload will begin shortly")            
                return redirect('import_info', community_id=community_id, upload_id=view.upload.id)
            else:
                view.form = form
                messages.error(request, "Mapping failed")
        return render(request, 'savannahv2/import_map.html', view.context)

class ImportCancel(SavannahView):
    def __init__(self, request, community_id, upload_id):
        super().__init__(request, community_id)
        self.upload = get_object_or_404(UploadedFile, id=upload_id)

    def as_view(request, community_id, upload_id):
        view = ImportCancel(request, community_id, upload_id)
        if view.upload.status == UploadedFile.COMPLETE or view.upload.status == UploadedFile.FAILED:
            messages.warning(request, "Cannot cancel an import that is already finished")
            return redirect('import_info', community_id=view.community.id, upload_id=view.upload.id)

        if request.method == 'POST':
            if 'cancel_import' in request.POST:
                context = view.context
                context.update({'action_name':'Cancel', 'object_type':"Import", 'object_name': view.upload.name, 'object_id': view.upload.id})
                return render(request, "savannahv2/delete_confirm.html", context)
            elif 'delete_confirm' in request.POST:
                view.upload.status = UploadedFile.CANCELED
                view.upload.save()
                messages.success(request, "Canceled import: <b>%s</b>" % view.upload.name)

                return redirect('import_list', community_id=community_id)
        return redirect('import_list', community_id=community_id)
