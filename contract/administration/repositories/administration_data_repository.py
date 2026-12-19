"""Database operations for administration workflows."""
from django.db import transaction
from django.db.models import Count

from contract.contracts.models import User, Company, Contract, AuditLog, Role, Tag

def count_user_for_admin_stats():
    return User.objects.count()


def count_company_for_admin_stats():
    return Company.objects.count()


def count_contract_for_admin_stats():
    return Contract.objects.count()


def count_audit_log_for_admin_stats():
    return AuditLog.objects.count()


def order_by_audit_log_for_admin_stats():
    return AuditLog.objects.select_related('user', 'contract').order_by('-created_at')


def order_by_user_for_admin_stats():
    from contract.accounts.repositories.identity_data_repository import with_first_signature
    return with_first_signature(User.objects.select_related('company', 'role').all().order_by('-id'))


def get_user_for_admin_delete_user(user_id):
    return User.objects.get(id=user_id)


def delete_user_for_admin_delete_user(user):
    with transaction.atomic():
        user.signing_credentials.filter(contractledgeroperation__isnull=True).delete()  # a key that never signed proves nothing
        return user.delete()


def waiting_keys_for_admin_retry_user(user):
    return list(user.signing_credentials.filter(status='PENDING').values_list('pk', flat=True))


def save_user_for_admin_retry_user(user):
    return user.save()


def create_audit_log_for_admin_toggle_ocr(metadata, skip_ocr, user):
    return AuditLog.objects.create(user=user, action=f'Changed system OCR configuration: SKIP_OCR={skip_ocr}', ip_address=metadata.get('REMOTE_ADDR'))


def create_audit_log_for_admin_switch_legal(metadata, document, user):
    return AuditLog.objects.create(user=user, contract=document.contract, ip_address=metadata.get('REMOTE_ADDR'),
                                   action=f'Legal text {document.number}: status set to "{document.status}"')


def username_exists(username):
    return User.objects.filter(username=username).exists()


def company_exists(company_id):
    return Company.objects.filter(pk=company_id).exists()


def role_exists(role_id):
    return Role.objects.filter(pk=role_id).exists()


def list_tags():
    return list(Tag.objects.annotate(contract_count=Count('contracts')).order_by('tag_name'))


def get_tag(tag_id):
    return Tag.objects.filter(pk=tag_id).first()


def tag_name_exists(name, exclude_id=None):
    qs = Tag.objects.filter(tag_name__iexact=name)
    if exclude_id is not None:
        qs = qs.exclude(pk=exclude_id)
    return qs.exists()


def create_tag(name):
    return Tag.objects.create(tag_name=name)


def update_tag(tag, name):
    tag.tag_name = name
    tag.save(update_fields=['tag_name'])
    return tag


def delete_tag(tag):
    tag.delete()
