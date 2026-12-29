from django.urls import path
from django.views.generic import RedirectView

from . import views
from .assistant import views as assistant_views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("export/", views.export_data, name="export_data"),
    path("assistant/", assistant_views.assistant, name="assistant"),
    path("records/contacts/bulk/", views.contact_bulk_action, name="contact_bulk_action"),
    path("records/companies/bulk/", views.company_bulk_action, name="company_bulk_action"),
    path("records/deals/bulk/", views.deal_bulk_action, name="deal_bulk_action"),
    path("records/tasks/bulk/", views.task_bulk_action, name="task_bulk_action"),
    path("records/funding/bulk/", views.funding_bulk_action, name="funding_bulk_action"),
    path("records/contacts/<int:pk>/fields/<str:field_name>/", views.contact_inline_field, name="contact_inline_field"),
    path("records/funding/<int:pk>/fields/<str:field_name>/", views.funding_inline_field, name="funding_inline_field"),
    path("records/<str:resource>/", views.resource_list, name="resource_list"),
    path("records/<str:resource>/new/", views.resource_form, name="resource_create"),
    path("records/<str:resource>/<int:pk>/", views.resource_detail, name="resource_detail"),
    path("records/<str:resource>/<int:pk>/edit/", views.resource_form, name="resource_edit"),
    path("records/<str:resource>/<int:pk>/note/", views.add_note, name="add_note"),
    path("tasks/<int:pk>/toggle/", views.toggle_task, name="toggle_task"),
    path("funding/<int:pk>/toggle/", views.toggle_funding, name="toggle_funding"),
    path("funding/<int:pk>/status/", views.funding_status, name="funding_status"),
    path("documents/", views.document_list, name="document_list"),
    path("documents/new/", views.document_form, name="document_create"),
    path("documents/<int:pk>/", views.document_detail, name="document_detail"),
    path("documents/<int:pk>/edit/", views.document_form, name="document_edit"),
    path("documents/<int:pk>/pdf/", views.document_pdf, name="document_pdf"),
    path("attachments/", views.attachment_list, name="attachment_list"),
    path("attachments/new/", views.attachment_create, name="attachment_create"),
    path("attachments/<int:pk>/download/", views.attachment_download, name="attachment_download"),
    path("email/", views.outlook_inbox, name="outlook_inbox"),
    path("email/inbox/", views.email_inbox_table, name="email_inbox_table"),
    path("outlook/", RedirectView.as_view(pattern_name="outlook_inbox", permanent=True, query_string=True)),
    path("email/config/", views.outlook_connect, name="email_config"),
    path("outlook/connect/", views.outlook_connect, name="outlook_connect"),
    path("outlook/disconnect/", views.outlook_disconnect, name="outlook_disconnect"),
    path("outlook/message/", views.outlook_message, name="outlook_message"),
    path("outlook/message/link/", views.outlook_link_message, name="outlook_link_message"),
    path("outlook/compose/", views.email_compose, name="email_compose"),
    path("outlook/compose/multiple/", views.email_compose_multiple, name="email_compose_multiple"),
]
