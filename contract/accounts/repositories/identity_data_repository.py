"""Database operations for identity workflows."""
from contract.contracts.models import Company, Contract, User, Role

def find_company_by_tax_code(tax_code):
    return Company.objects.filter(tax_code=tax_code).first()


def find_company_by_name(name):
    return Company.objects.filter(company_name=name).first()


def create_company_for_register_company(name, tax_code):
    return Company.objects.create(company_name=name, tax_code=tax_code, status='ACTIVE')


def save_company_for_register_company(company):
    return company.save()


def get_company_for_register_user(company_id):
    return Company.objects.get(id=company_id)


def get_role_for_register_user(role_id):
    return Role.objects.get(id=role_id)


def first_user_for_register_user(username):
    return User.objects.filter(username=username).first()


def save_user_for_register_user(user):
    return user.save()


def order_by_company_for_companies_list():
    return Company.objects.all().order_by('company_name', '-id')


def order_by_user_for_users_list():
    return User.objects.all().select_related('company', 'role').order_by('-id')


def get_or_create_role_for_roles_list():
    return Role.objects.get_or_create(role_name='MANAGER')


def order_by_role_for_roles_list():
    return Role.objects.all().order_by('role_name')


def create_registered_user(username, email, password, company, role):
    return User.objects.create_user(username=username, email=email, password=password,
        company=company, role=role, status='ACTIVE')


def find_company_by_id(company_id):
    return Company.objects.filter(pk=company_id).first()


def tax_code_taken_by_other(company_id, tax_code):
    return Company.objects.exclude(pk=company_id).filter(tax_code=tax_code).exists()


def company_has_members_or_contracts(company):
    return User.objects.filter(company=company).exists() or Contract.objects.filter(company=company).exists()
