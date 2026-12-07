from contract.accounts.repositories import account_registration_repository as workflow_repository
'Account registration policy and persistence, independent of session handling.'
import logging

from django.core.exceptions import PermissionDenied, ValidationError

logger = logging.getLogger(__name__)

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
                register_signing_key(user, form.get('public_key_pem'), None if waits else password)
                return (user, None)
            except ValidationError:
                error = 'Tên đăng nhập chỉ gồm chữ, số và các ký tự @ . + - _'
            except Exception as e:
                error = f'Lỗi đăng ký: {str(e)}'
    return (None, error)

def register_signing_key(user, public_key_pem, password):
    """The public half of the key pair the sign-up page made in the browser. Without the password (an account that waits for
    approval) the key waits too. A refused key does not undo the account: its owner can make another on the key page."""
    from blockchain.ledger.services import ledger_operations_service, ledger_service
    if not public_key_pem or not ledger_service.allowed(user, 'ledger.sign'):
        return
    try:
        ledger_operations_service.credentials(user, 'POST', {'public_key_pem': public_key_pem, 'password': password})
    except (ValueError, PermissionDenied) as error:
        logger.warning('Sign-up: signing key of user %s not registered: %s', user.pk, error)

def ensure_manager_role():
    return workflow_repository.get_or_create_role_for_ensure_manager_role()

def registration_context(error=None):
    from blockchain.ledger.services.ledger_service import allowed
    from contract.contracts.models import User
    roles = workflow_repository.order_by_role_for_registration_context()
    return dict(companies=workflow_repository.order_by_company_for_registration_context(), roles=roles, error=error,
                signing_roles=[role.pk for role in roles if allowed(User(role=role), 'ledger.sign')])
