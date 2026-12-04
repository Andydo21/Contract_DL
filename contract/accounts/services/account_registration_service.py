from contract.accounts.repositories import account_registration_repository as workflow_repository
'Account registration policy and persistence, independent of session handling.'
from django.core.exceptions import ValidationError

def register_account(method, form):
    """A self-registered account is ready at once, except a manager: that one cannot log in until a manager of the company
    or an administrator activates it (the staff page), which also issues its certificate."""
    error = None
    if method == 'POST':
        username = form.get('username')
        email = form.get('email')
        password = form.get('password')
        company_id = form.get('company_id')
        role_id = form.get('role_id')
        if not username or not email or (not password) or (not company_id) or (not role_id):
            error = 'Vui lòng điền đầy đủ các trường thông tin.'
        elif workflow_repository.exists_user_for_register_account(username):
            error = 'Tên đăng nhập đã tồn tại.'
        elif workflow_repository.email_already_registered(email):
            error = 'Email đã được sử dụng.'
        else:
            try:
                from contract.contracts.models import User
                User.username_validator(username)  # the name is shown on the managers' pages
                company = workflow_repository.get_company_for_register_account(company_id)
                role = workflow_repository.get_role_for_register_account(role_id)
                waits = role.role_name.upper() == 'MANAGER'
                user = workflow_repository.create_user_user_for_register_account(company, email, password, role, username, waits)
                if not waits:
                    from blockchain.ledger.services.ledger_book_service import register_user as issue_certificate, LedgerBookError
                    try:
                        issue_certificate(user, company, role)
                    except LedgerBookError:  # the staff page offers to try again; the account works meanwhile
                        workflow_repository.ledger_failed_for_register_account(user)
                return (user, None)
            except ValidationError:
                error = 'Tên đăng nhập chỉ gồm chữ, số và các ký tự @ . + - _'
            except Exception as e:
                error = f'Lỗi đăng ký: {str(e)}'
    return (None, error)

def ensure_manager_role():
    return workflow_repository.get_or_create_role_for_ensure_manager_role()

def registration_context(error=None):
    return dict(companies=workflow_repository.order_by_company_for_registration_context(), roles=workflow_repository.order_by_role_for_registration_context(), error=error)
