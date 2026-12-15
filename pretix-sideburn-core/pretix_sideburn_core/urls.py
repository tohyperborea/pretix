from django.urls import re_path

from .allowlist import (
    AllowlistAddView, AllowlistDeleteView, AllowlistListView, allowlist_customer_select2,
)
from .denylist import (
    DenylistAddView, DenylistDeleteView, DenylistListView, DenylistUpdateView,
    denylist_customer_select2,
)
from .directed_groups_admin import (
    CategoryAddView, CategoryDeleteView, CategoryRenameView,
    DirectedGroupApprovalsView, DirectedGroupBulkDecisionView,
    DirectedGroupCategoryDetailView, DirectedGroupCreateView,
    DirectedGroupDeleteView, DirectedGroupDetailView, DirectedGroupListView,
    DirectedGroupSetLeaderView, DirectedGroupSlotActionView,
    DirectedGroupUpdateView, dgm_customer_select2,
)
from .directed_groups_assignee import (
    DirectedGroupAssigneeClaimView, DirectedGroupAssigneeListView,
)
from .directed_groups_leader import (
    DirectedGroupLeaderListView, DirectedGroupLeaderSlotActionView,
)
from .membership_discounts import (
    MembershipDiscountCreateView, MembershipDiscountDeleteView,
    MembershipDiscountListView, MembershipDiscountUpdateView,
)
from .views import DeleteSelectedEntriesView

event_patterns = [
    re_path(
        r"^directed-groups/$",
        DirectedGroupLeaderListView.as_view(),
        name="directed_groups.leader",
    ),
    re_path(
        r"^directed-groups/my-assignments/$",
        DirectedGroupAssigneeListView.as_view(),
        name="directed_groups.assignee",
    ),
    re_path(
        r"^directed-groups/my-assignments/slots/(?P<slot_pk>\d+)/claim/$",
        DirectedGroupAssigneeClaimView.as_view(),
        name="directed_groups.assignee.claim",
    ),
    re_path(
        r"^directed-groups/(?P<group_pk>\d+)/slots/(?P<slot_pk>\d+)/"
        r"(?P<action>retry|resend|clear)/$",
        DirectedGroupLeaderSlotActionView.as_view(),
        name="directed_groups.leader.slot",
    ),
]

urlpatterns = [
    re_path(
        r"^control/event/(?P<organizer>[^/]+)/(?P<event>[^/]+)/sideburn-core/membership-discounts/$",
        MembershipDiscountListView.as_view(),
        name="membership_discounts",
    ),
    re_path(
        r"^control/event/(?P<organizer>[^/]+)/(?P<event>[^/]+)/sideburn-core/membership-discounts/add/$",
        MembershipDiscountCreateView.as_view(),
        name="membership_discounts.add",
    ),
    re_path(
        r"^control/event/(?P<organizer>[^/]+)/(?P<event>[^/]+)/sideburn-core/membership-discounts/(?P<pk>\d+)/edit/$",
        MembershipDiscountUpdateView.as_view(),
        name="membership_discounts.edit",
    ),
    re_path(
        r"^control/event/(?P<organizer>[^/]+)/(?P<event>[^/]+)/sideburn-core/membership-discounts/(?P<pk>\d+)/delete/$",
        MembershipDiscountDeleteView.as_view(),
        name="membership_discounts.delete",
    ),
    re_path(
        r"^control/event/(?P<organizer>[^/]+)/(?P<event>[^/]+)/sideburn-core/waitinglist/delete-selected/$",
        DeleteSelectedEntriesView.as_view(),
        name="delete_selected_entries",
    ),
    re_path(
        r"^control/event/(?P<organizer>[^/]+)/(?P<event>[^/]+)/sideburn-core/directed-groups/$",
        DirectedGroupListView.as_view(),
        name="directed_groups",
    ),
    re_path(
        r"^control/event/(?P<organizer>[^/]+)/(?P<event>[^/]+)/sideburn-core/directed-groups/approvals/$",
        DirectedGroupApprovalsView.as_view(),
        name="directed_groups.approvals",
    ),
    re_path(
        r"^control/event/(?P<organizer>[^/]+)/(?P<event>[^/]+)/sideburn-core/directed-groups/approvals/bulk/$",
        DirectedGroupBulkDecisionView.as_view(),
        name="directed_groups.approvals.bulk",
    ),
    re_path(
        r"^control/event/(?P<organizer>[^/]+)/(?P<event>[^/]+)/sideburn-core/directed-groups/categories/add/$",
        CategoryAddView.as_view(),
        name="directed_groups.categories.add",
    ),
    re_path(
        r"^control/event/(?P<organizer>[^/]+)/(?P<event>[^/]+)/sideburn-core/directed-groups/categories/(?P<pk>\d+)/$",
        DirectedGroupCategoryDetailView.as_view(),
        name="directed_groups.category",
    ),
    re_path(
        r"^control/event/(?P<organizer>[^/]+)/(?P<event>[^/]+)/sideburn-core/directed-groups/categories/(?P<pk>\d+)/edit/$",
        CategoryRenameView.as_view(),
        name="directed_groups.categories.edit",
    ),
    re_path(
        r"^control/event/(?P<organizer>[^/]+)/(?P<event>[^/]+)/sideburn-core/directed-groups/categories/(?P<pk>\d+)/delete/$",
        CategoryDeleteView.as_view(),
        name="directed_groups.categories.delete",
    ),
    re_path(
        r"^control/event/(?P<organizer>[^/]+)/(?P<event>[^/]+)/sideburn-core/directed-groups/customers/select2/$",
        dgm_customer_select2,
        name="directed_groups.customers.select2",
    ),
    re_path(
        r"^control/event/(?P<organizer>[^/]+)/(?P<event>[^/]+)/sideburn-core/directed-groups/add/$",
        DirectedGroupCreateView.as_view(),
        name="directed_groups.add",
    ),
    re_path(
        r"^control/event/(?P<organizer>[^/]+)/(?P<event>[^/]+)/sideburn-core/directed-groups/(?P<pk>\d+)/$",
        DirectedGroupDetailView.as_view(),
        name="directed_groups.detail",
    ),
    re_path(
        r"^control/event/(?P<organizer>[^/]+)/(?P<event>[^/]+)/sideburn-core/directed-groups/(?P<pk>\d+)/edit/$",
        DirectedGroupUpdateView.as_view(),
        name="directed_groups.edit",
    ),
    re_path(
        r"^control/event/(?P<organizer>[^/]+)/(?P<event>[^/]+)/sideburn-core/directed-groups/(?P<pk>\d+)/set-leader/$",
        DirectedGroupSetLeaderView.as_view(),
        name="directed_groups.set_leader",
    ),
    re_path(
        r"^control/event/(?P<organizer>[^/]+)/(?P<event>[^/]+)/sideburn-core/directed-groups/(?P<pk>\d+)/delete/$",
        DirectedGroupDeleteView.as_view(),
        name="directed_groups.delete",
    ),
    re_path(
        r"^control/event/(?P<organizer>[^/]+)/(?P<event>[^/]+)/sideburn-core/directed-groups/(?P<pk>\d+)/slots/(?P<slot_pk>\d+)/(?P<action>approve|reject|retry|resend|clear|edit)/$",
        DirectedGroupSlotActionView.as_view(),
        name="directed_groups.slot_action",
    ),
    re_path(
        r"^control/event/(?P<organizer>[^/]+)/(?P<event>[^/]+)/sideburn-core/directed-groups/(?P<pk>\d+)/submit/$",
        DirectedGroupSlotActionView.as_view(),
        name="directed_groups.submit",
        kwargs={"action": "submit"},
    ),
    re_path(
        r"^control/event/(?P<organizer>[^/]+)/(?P<event>[^/]+)/sideburn-core/directed-groups/(?P<pk>\d+)/submit-customer/$",
        DirectedGroupSlotActionView.as_view(),
        name="directed_groups.submit_customer",
        kwargs={"action": "submit_customer"},
    ),
    re_path(
        r"^control/organizer/(?P<organizer>[^/]+)/sideburn-core/allowlist/$",
        AllowlistListView.as_view(),
        name="allowlist",
    ),
    re_path(
        r"^control/organizer/(?P<organizer>[^/]+)/sideburn-core/allowlist/add/$",
        AllowlistAddView.as_view(),
        name="allowlist.add",
    ),
    re_path(
        r"^control/organizer/(?P<organizer>[^/]+)/sideburn-core/allowlist/customers/select2/$",
        allowlist_customer_select2,
        name="allowlist.customers.select2",
    ),
    re_path(
        r"^control/organizer/(?P<organizer>[^/]+)/sideburn-core/allowlist/(?P<pk>\d+)/delete/$",
        AllowlistDeleteView.as_view(),
        name="allowlist.delete",
    ),
    re_path(
        r"^control/organizer/(?P<organizer>[^/]+)/sideburn-core/denylist/$",
        DenylistListView.as_view(),
        name="denylist",
    ),
    re_path(
        r"^control/organizer/(?P<organizer>[^/]+)/sideburn-core/denylist/add/$",
        DenylistAddView.as_view(),
        name="denylist.add",
    ),
    re_path(
        r"^control/organizer/(?P<organizer>[^/]+)/sideburn-core/denylist/customers/select2/$",
        denylist_customer_select2,
        name="denylist.customers.select2",
    ),
    re_path(
        r"^control/organizer/(?P<organizer>[^/]+)/sideburn-core/denylist/(?P<pk>\d+)/edit/$",
        DenylistUpdateView.as_view(),
        name="denylist.edit",
    ),
    re_path(
        r"^control/organizer/(?P<organizer>[^/]+)/sideburn-core/denylist/(?P<pk>\d+)/delete/$",
        DenylistDeleteView.as_view(),
        name="denylist.delete",
    ),
]
