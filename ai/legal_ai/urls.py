"""Contract-mode legal_ai routes mounted in the main web, not prototype URLs."""

from django.urls import path
from .views import knowledge_views

urlpatterns = [
    path("api/newidea/ask/", knowledge_views.ask, name="newidea_ask"),
    path("api/newidea/search/", knowledge_views.search_knowledge, name="newidea_knowledge_search"),
    path("api/newidea/jobs/", knowledge_views.search_jobs, name="newidea_search_jobs"),
    path(
        "api/newidea/versions/<int:version_id>/sources/",
        knowledge_views.evidence_sources,
        name="newidea_sources",
    ),
    path(
        "api/newidea/contracts/<int:contract_id>/search/",
        knowledge_views.search_contract,
        name="newidea_search",
    ),
]
