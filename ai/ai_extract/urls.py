from django.urls import path
from . import views
from .views import layout_views

urlpatterns = [
    path("bulk/", layout_views.api_start_bulk, name="bulk_start"),
    path("bulk/status/", layout_views.api_bulk_status, name="bulk_latest"),
    path("bulk/<str:job_id>/cancel/", layout_views.api_cancel_bulk, name="bulk_cancel"),
    path("bulk/<str:job_id>/", layout_views.api_bulk_status, name="bulk_status"),
    path(
        "contracts/<int:contract_id>/extraction-status/",
        layout_views.api_extraction_status,
        name="extraction_status",
    ),
    path(
        "contracts/<int:contract_id>/extraction/cancel/",
        layout_views.api_cancel_extraction,
        name="extraction_cancel",
    ),
    # ── Summarize ──────────────────────────────────────────────────────────
    # POST  /api/ai/contracts/<id>/summarize/   → run summarize & save
    path(
        "contracts/<int:contract_id>/summarize/",
        views.api_summarize_contract,
        name="ai_summarize_contract",
    ),
    # POST  /api/ai/contracts/<id>/summary/cancel/ → stop a queued or running summary
    path(
        "contracts/<int:contract_id>/summary/cancel/",
        views.api_cancel_summary,
        name="ai_cancel_summary",
    ),
    # GET   /api/ai/contracts/<id>/summary/     → retrieve saved summary
    path(
        "contracts/<int:contract_id>/summary/",
        views.api_get_summary,
        name="ai_get_summary",
    ),
    path("summaries/overview/", views.api_summary_overview, name="ai_summary_overview"),
    path(
        "contracts/<int:contract_id>/summary/changes/",
        views.api_summary_changes,
        name="ai_summary_changes",
    ),
    path(
        "contracts/<int:contract_id>/summary/sections/",
        views.api_summary_sections,
        name="ai_summary_sections",
    ),
    path(
        "contracts/<int:contract_id>/summary/export/",
        views.api_summary_export,
        name="ai_summary_export",
    ),
    path(
        "contracts/<int:contract_id>/summary/suggest/",
        views.api_summary_suggest,
        name="ai_summary_suggest",
    ),
    # ── Summary Lab (test screen at /ai-extract/summary-lab/) ───────────────
    path("summary-lab/health/", views.api_summary_lab_health, name="ai_summary_lab_health"),
    path("summary-lab/text/", views.api_summary_lab_text, name="ai_summary_lab_text"),
    path("summary-lab/read/", views.api_summary_lab_read, name="ai_summary_lab_read"),
    path("summary-lab/file/", views.api_summary_lab_file, name="ai_summary_lab_file"),
    path("summary-lab/compare/", views.api_summary_lab_compare, name="ai_summary_lab_compare"),
    path(
        "summary-lab/contracts/<int:contract_id>/",
        views.api_summary_lab_contract,
        name="ai_summary_lab_contract",
    ),
]
