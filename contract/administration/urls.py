from django.urls import path
from contract.administration.views import administration_views as admin_views

urlpatterns = [
    path('admin-dashboard/', admin_views.admin_dashboard, name='admin_dashboard'),
    path('api/admin/stats/', admin_views.api_admin_stats, name='api_admin_stats'),
    path('api/admin/logs/export/', admin_views.api_admin_export_logs, name='api_admin_export_logs'),
    path('api/admin/users/create/', admin_views.api_admin_create_user, name='api_admin_create_user'),
    path('api/admin/users/<int:user_id>/update/', admin_views.api_admin_update_user, name='api_admin_update_user'),
    path('api/admin/users/<int:user_id>/delete/', admin_views.api_admin_delete_user, name='api_admin_delete_user'),
    path('api/admin/users/<int:user_id>/retry/', admin_views.api_admin_retry_user, name='api_admin_retry_user'),
    path('api/admin/config/ocr/', admin_views.api_admin_toggle_ocr, name='api_admin_toggle_ocr'),
    path('api/admin/legal/', admin_views.api_admin_legal_documents, name='api_admin_legal_documents'),
    path('api/admin/legal/create/', admin_views.api_admin_create_legal, name='api_admin_create_legal'),
    path('api/admin/legal/<int:document_id>/update/', admin_views.api_admin_update_legal, name='api_admin_update_legal'),
    path('api/admin/legal/<int:document_id>/delete/', admin_views.api_admin_delete_legal, name='api_admin_delete_legal'),
    path('api/admin/legal/<int:document_id>/switch/', admin_views.api_admin_switch_legal, name='api_admin_switch_legal'),
    path('api/admin/tags/', admin_views.api_admin_tags, name='api_admin_tags'),
    path('api/admin/tags/create/', admin_views.api_admin_create_tag, name='api_admin_create_tag'),
    path('api/admin/tags/<int:tag_id>/update/', admin_views.api_admin_update_tag, name='api_admin_update_tag'),
    path('api/admin/tags/<int:tag_id>/delete/', admin_views.api_admin_delete_tag, name='api_admin_delete_tag'),
]
