"""Contract-mode legal_ai routes mounted in the main web, not prototype URLs."""

from django.urls import path
from .views import knowledge_views

urlpatterns = [
    path("api/legal-ai/ask/", knowledge_views.ask, name="legal_ai_ask"),
    path("api/legal-ai/search/", knowledge_views.search_knowledge, name="legal_ai_knowledge_search"),
    path("api/legal-ai/jobs/", knowledge_views.search_jobs, name="legal_ai_search_jobs"),
    path(
        "api/legal-ai/versions/<int:version_id>/sources/",
        knowledge_views.evidence_sources,
        name="legal_ai_sources",
    ),
    path(
        "api/legal-ai/contracts/<int:contract_id>/search/",
        knowledge_views.search_contract,
        name="legal_ai_search",
    ),
]
