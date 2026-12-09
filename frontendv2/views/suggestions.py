import operator
from functools import reduce
import datetime
from django.shortcuts import render, get_object_or_404, redirect
from django.http import Http404
from django.contrib.auth.decorators import login_required
from django.db.models import F, Q, Count, Max, IntegerField, OuterRef, Subquery
from django.db.models.functions import Coalesce
from django.utils.functional import cached_property
from django.contrib import messages

from corm.models import *
from corm.connectors import ConnectionManager
from frontendv2.views import SavannahView
from frontendv2.views.tags import random_tag_color

class MemberMergeSuggestions(SavannahView):
    def __init__(self, request, community_id):
        super().__init__(request, community_id)
        self.active_tab = "members"
    
    @property
    def all_suggestions(self):
        suggestions = SuggestMemberMerge.objects.filter(community=self.community, status__isnull=True).select_related('source_member').select_related('destination_member').order_by("-created_at")
        return suggestions

    @login_required
    def as_view(request, community_id):
        view = MemberMergeSuggestions(request, community_id)

        if request.method == 'POST':
            if 'reject' in request.POST:
                suggestion_id = request.POST.get('reject')
                suggestion = SuggestMemberMerge.objects.get(id=suggestion_id)
                suggestion.reject(request.user)
                messages.info(request, "Suggested rejected, you won't see it again")
            elif 'accept' in request.POST:
                success_count = 0
                selected = request.POST.getlist('selected')
                for suggestion_id in selected:
                    try:
                        suggestion = SuggestMemberMerge.objects.get(id=suggestion_id)
                        suggestion.accept(request.user)
                        success_count += 1
                    except:
                        pass
                if len(selected) > 0:
                    messages.success(request, "<b>%s</b> %s been merged" % (success_count, pluralize(len(selected), "Member has", "Members have")))
                else:
                    messages.warning(request, "You haven't selected any merge suggestions")

            return redirect('member_merge_suggestions', community_id=community_id)
        return render(request, 'savannahv2/member_merge_suggestions.html', view.context)

class ContributionSuggestions(SavannahView):
    def __init__(self, request, community_id):
        super().__init__(request, community_id)
        self.active_tab = "contributions"
    
    @property
    def all_suggestions(self):
        suggestions = SuggestConversationAsContribution.objects.filter(community=self.community, status__isnull=True).order_by("-conversation__timestamp")
        suggestions = suggestions.select_related('conversation', 'activity', 'source')
        return suggestions

    @login_required
    def as_view(request, community_id):
        view = ContributionSuggestions(request, community_id)

        if request.method == 'POST':
            if 'reject' in request.POST:
                suggestion_id = request.POST.get('reject')
                suggestion = SuggestConversationAsContribution.objects.get(id=suggestion_id)
                suggestion.reject(request.user)
                messages.info(request, "Suggested rejected, you won't see it again")
            elif 'accept' in request.POST:
                success_count = 0
                selected = request.POST.getlist('selected')
                for suggestion_id in selected:
                    try:
                        suggestion = SuggestConversationAsContribution.objects.get(id=suggestion_id)
                        suggestion.accept(request.user)
                        success_count += 1
                    except:
                        pass
                if len(selected) > 0:
                    messages.success(request, "<b>%s</b> %s been added" % (success_count, pluralize(len(selected), "Contribution has", "Contributions have")))
                else:
                    messages.warning(request, "You haven't selected any contribution suggestions")

            return redirect('conversation_as_contribution_suggestions', community_id=community_id)
        return render(request, 'savannahv2/conversation_as_contribution_suggestions.html', view.context)

class CompanyCreationSuggestions(SavannahView):
    def __init__(self, request, community_id):
        super().__init__(request, community_id)
        self.active_tab = "companies"
    
    @property
    def all_suggestions(self):
        suggestions = SuggestCompanyCreation.objects.filter(community=self.community, status__isnull=True).order_by("-created_at")
        return suggestions

    @login_required
    def as_view(request, community_id):
        view = CompanyCreationSuggestions(request, community_id)

        if request.method == 'POST':
            if 'reject' in request.POST:
                suggestion_id = request.POST.get('reject')
                suggestion = SuggestCompanyCreation.objects.get(id=suggestion_id)
                suggestion.reject(request.user)
                messages.info(request, "Suggested rejected, you won't see it again")
            elif 'accept' in request.POST:
                success_count = 0
                selected = request.POST.getlist('selected')
                for suggestion_id in selected:
                    try:
                        suggestion = SuggestCompanyCreation.objects.get(id=suggestion_id)
                        suggestion.accept(request.user)
                        success_count += 1
                    except:
                        pass
                if len(selected) > 0:
                    messages.success(request, "<b>%s</b> %s been created" % (success_count, pluralize(len(selected), "Company has", "Companies have")))
                else:
                    messages.warning(request, "You haven't selected any company suggestions")

            return redirect('company_suggestions', community_id=community_id)
        return render(request, 'savannahv2/company_suggestions.html', view.context)

def _member_count(company_field):
    """The number of members of the company in company_field, as a subquery."""
    members = Member.objects.filter(company=OuterRef(company_field)).order_by().values('company')
    return Coalesce(Subquery(members.annotate(count=Count('id')).values('count'), output_field=IntegerField()), 0)


class CompanyMergeSuggestions(SavannahView):
    # The page lists only the newest suggestions, so it stays quick to load.
    MAX_SHOWN = 100

    def __init__(self, request, community_id):
        super().__init__(request, community_id)
        self.active_tab = "companies"

    @property
    def pending_suggestions(self):
        return SuggestCompanyMerge.objects.filter(community=self.community, status__isnull=True)

    @cached_property
    def suggestion_count(self):
        return self.pending_suggestions.count()

    @cached_property
    def all_suggestions(self):
        """The newest MAX_SHOWN pending suggestions, with each side's member count."""
        suggestions = self.pending_suggestions.select_related('source_company', 'destination_company')
        suggestions = suggestions.prefetch_related('source_company__domains', 'destination_company__domains')
        suggestions = suggestions.annotate(
            source_member_count=_member_count('source_company'),
            destination_member_count=_member_count('destination_company'),
        )
        return list(suggestions.order_by("-created_at", "-id")[:self.MAX_SHOWN])

    def pending_suggestion(self, suggestion_id):
        """A pending suggestion of this community, or 404."""
        try:
            suggestion_id = int(suggestion_id)
        except (TypeError, ValueError):
            raise Http404("No such suggestion")
        return get_object_or_404(SuggestCompanyMerge, id=suggestion_id, community=self.community, status__isnull=True)

    @login_required
    def as_view(request, community_id):
        view = CompanyMergeSuggestions(request, community_id)

        if request.method == 'POST':
            if 'reject' in request.POST:
                suggestion = view.pending_suggestion(request.POST.get('reject'))
                suggestion.reject(request.user)
                messages.info(request, "Suggestion rejected, you won't see it again")
            elif 'accept' in request.POST:
                # Check every selected suggestion before merging anything.
                selected = [view.pending_suggestion(suggestion_id).id for suggestion_id in request.POST.getlist('selected')]
                success_count = 0
                for suggestion_id in selected:
                    # An earlier merge in this batch may have removed this suggestion with its company.
                    suggestion = SuggestCompanyMerge.objects.filter(id=suggestion_id, community=view.community, status__isnull=True).select_related('source_company', 'destination_company').first()
                    if suggestion is None:
                        continue
                    suggestion.accept(request.user)
                    success_count += 1
                if len(selected) > 0:
                    messages.success(request, "<b>%s</b> %s been merged" % (success_count, pluralize(success_count, "Company has", "Companies have")))
                else:
                    messages.warning(request, "You haven't selected any merge suggestions")

            return redirect('company_merge_suggestions', community_id=community_id)
        return render(request, 'savannahv2/company_merge_suggestions.html', view.context)

class TagSuggestions(SavannahView):
    def __init__(self, request, community_id):
        super().__init__(request, community_id)
        self.active_tab = "tags"
    
    @property
    def all_suggestions(self):
        suggestions = SuggestTag.objects.filter(community=self.community, status__isnull=True).order_by("-created_at", "-score")
        return suggestions

    @login_required
    def as_view(request, community_id):
        view = TagSuggestions(request, community_id)

        if request.method == 'POST':
            if 'reject' in request.POST:
                suggestion_id = request.POST.get('reject')
                suggestion = SuggestTag.objects.get(id=suggestion_id)
                suggestion.reject(request.user)
                messages.info(request, "Suggestion rejected, you won't see it again")
            elif 'accept' in request.POST:
                success_count = 0
                selected = request.POST.getlist('selected')
                for suggestion_id in selected:
                    try:
                        suggestion = SuggestTag.objects.get(id=suggestion_id)
                        suggestion.accept(request.user, random_tag_color(view.community))
                        success_count += 1
                    except Exception as e:
                        pass
                if len(selected) > 0:
                    if success_count > 0:
                        messages.success(request, "<b>%s</b> %s been added" % (success_count, pluralize(len(selected), "Tag has", "Tags have")))
                    else:
                        messages.error(request, "Unable to create tags")
                else:
                    messages.warning(request, "You haven't selected any tag suggestions")

            return redirect('tag_suggestions', community_id=community_id)
        return render(request, 'savannahv2/tag_suggestions.html', view.context)


class TaskSuggestions(SavannahView):
    def __init__(self, request, community_id):
        super().__init__(request, community_id)
        self.active_tab = "projects"
    
    @property
    def all_suggestions(self):
        suggestions = SuggestTask.objects.filter(community=self.community, status__isnull=True).order_by("-created_at")
        return suggestions

    @login_required
    def as_view(request, community_id):
        view = TaskSuggestions(request, community_id)

        if request.method == 'POST':
            if 'reject' in request.POST:
                suggestion_id = request.POST.get('reject')
                suggestion = SuggestTask.objects.get(id=suggestion_id)
                suggestion.reject(request.user)
                messages.info(request, "Suggestion rejected, you won't see it again")
            elif 'accept' in request.POST:
                success_count = 0
                selected = request.POST.getlist('selected')
                for suggestion_id in selected:
                    try:
                        suggestion = SuggestTask.objects.get(id=suggestion_id)
                        suggestion.accept(request.user)
                        success_count += 1
                    except Exception as e:
                        print(e)
                        pass
                if len(selected) > 0:
                    messages.success(request, "<b>%s</b> %s been added" % (success_count, pluralize(len(selected), "Task has", "Task have")))
                else:
                    messages.warning(request, "You haven't selected any task suggestions")

            return redirect('task_suggestions', community_id=community_id)
        return render(request, 'savannahv2/task_suggestions.html', view.context)

