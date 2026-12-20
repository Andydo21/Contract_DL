from django.urls import path
from blockchain.views import book_views, public_views

urlpatterns = [
    # The ledger book: the contract web files here what Fabric confirmed (service token, see book_views).
    path('book/operations/', book_views.record_operation, name='book_operation'),
    path('book/verifications/', book_views.record_verification, name='book_verification'),
    path('book/credentials/', book_views.record_credential, name='book_credential'),
    path('book/users/', book_views.register_user, name='book_user'),
    path('ca/root.pem', public_views.ca_root_pem, name='ca_root_pem'),
    path('ca/crl.pem', public_views.ca_crl_pem, name='ca_crl_pem'),
    path('health/', public_views.health_check, name='health_check'),
]
