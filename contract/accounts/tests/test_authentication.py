import json
import unittest
from unittest.mock import patch

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from django.conf import settings
from django.test import TestCase, override_settings

from blockchain.ledger.services.ledger_book_service import LedgerBookError
from contract.contracts.models import Company, Role, User

LEDGER_REGISTER = 'blockchain.ledger.services.ledger_book_service.register_user'
LEDGER_CREDENTIAL = 'blockchain.ledger.services.ledger_book_service.record_credential'


def public_pem():
    return rsa.generate_private_key(public_exponent=65537, key_size=3072).public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()


@override_settings(DEMO_AUTO_LOGIN=False)
class TokenLoginTests(TestCase):
    def setUp(self):
        self.role = Role.objects.create(role_name='MANAGER')
        self.user = User.objects.create_user(username='alice', password='pw12345', email='a@x.com', role=self.role)

    def _post_json(self, payload):
        return self.client.post('/api/token/', json.dumps(payload), content_type='application/json')

    def test_token_login_success_returns_decodable_jwt(self):
        response = self._post_json({'username': 'alice', 'password': 'pw12345'})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        claims = jwt.decode(body['token'], settings.SECRET_KEY, algorithms=['HS256'])
        self.assertEqual(claims['user_id'], self.user.id)
        self.assertEqual(claims['role'], 'MANAGER')
        self.assertEqual(body['user']['username'], 'alice')

    def test_token_login_accepts_form_encoded_body(self):
        response = self.client.post('/api/token/', {'username': 'alice', 'password': 'pw12345'})
        self.assertEqual(response.status_code, 200)
        self.assertIn('token', response.json())

    def test_token_login_user_without_role_gets_default_user_role(self):
        User.objects.create_user(username='norole', password='pw12345')
        response = self._post_json({'username': 'norole', 'password': 'pw12345'})
        self.assertEqual(response.json()['user']['role'], 'USER')

    def test_token_login_wrong_password_returns_401(self):
        response = self._post_json({'username': 'alice', 'password': 'bad'})
        self.assertEqual(response.status_code, 401)

    def test_token_login_unknown_user_returns_401(self):
        self.assertEqual(self._post_json({'username': 'ghost', 'password': 'x'}).status_code, 401)

    def test_token_login_missing_password_returns_400(self):
        self.assertEqual(self._post_json({'username': 'alice'}).status_code, 400)

    def test_token_login_get_method_returns_405(self):
        self.assertEqual(self.client.get('/api/token/').status_code, 405)

    def test_token_login_inactive_user_is_rejected(self):
        self.user.is_active = False
        self.user.save()
        response = self._post_json({'username': 'alice', 'password': 'pw12345'})
        self.assertIn(response.status_code, (400, 401))
        self.assertNotIn('token', response.json())

    def test_token_login_error_status_user_should_be_rejected(self):
        # Policy: accounts whose blockchain certificate failed (status 'ERROR') cannot obtain a JWT
        # until certificate registration is retried and status returns to 'ACTIVE'.
        self.user.status = 'ERROR'
        self.user.save()
        response = self._post_json({'username': 'alice', 'password': 'pw12345'})
        self.assertEqual(response.status_code, 403)
        self.assertNotIn('token', response.json())


@override_settings(DEMO_AUTO_LOGIN=False)
class WebLoginLogoutTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='bob', password='pw12345')

    def test_login_page_renders_for_anonymous(self):
        response = self.client.get('/login/')
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'accounts/login.html')

    def test_login_page_creates_manager_role(self):
        self.client.get('/login/')
        self.assertTrue(Role.objects.filter(role_name='MANAGER').exists())

    def test_login_post_valid_credentials_redirects_and_sets_session(self):
        response = self.client.post('/login/', {'username': 'bob', 'password': 'pw12345', 'next': '/identity/'})
        self.assertRedirects(response, '/identity/', fetch_redirect_response=False)
        self.assertEqual(int(self.client.session['_auth_user_id']), self.user.id)

    def test_login_post_defaults_to_root_without_next(self):
        response = self.client.post('/login/', {'username': 'bob', 'password': 'pw12345'})
        self.assertRedirects(response, '/', fetch_redirect_response=False)

    def test_login_post_wrong_password_shows_error_and_no_session(self):
        response = self.client.post('/login/', {'username': 'bob', 'password': 'nope'})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['error'])
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_login_page_redirects_already_authenticated_user(self):
        self.client.force_login(self.user)
        self.assertRedirects(self.client.get('/login/'), '/', fetch_redirect_response=False)

    def test_logout_clears_session_and_redirects_to_login(self):
        self.client.force_login(self.user)
        response = self.client.get('/logout/')
        self.assertRedirects(response, '/login/', fetch_redirect_response=False)
        self.assertNotIn('_auth_user_id', self.client.session)


@override_settings(DEMO_AUTO_LOGIN=False)
class SignupTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(company_name='Acme', tax_code='111')
        self.role = Role.objects.create(role_name='STAFF')
        self.form = {'username': 'newbie', 'email': 'n@x.com', 'password': 'pw12345',
                     'company_id': self.company.id, 'role_id': self.role.id}

    def test_signup_page_renders_companies_and_roles(self):
        response = self.client.get('/signup/')
        self.assertEqual(response.status_code, 200)
        self.assertIn(self.company, list(response.context['companies']))
        self.assertIn(self.role, list(response.context['roles']))

    @patch(LEDGER_REGISTER, return_value={'serial_number': 'S1'})
    def test_signup_is_ready_at_once(self, ledger):
        self.assertRedirects(self.client.post('/signup/', self.form), '/', fetch_redirect_response=False)
        user = User.objects.get(username='newbie')
        self.assertEqual((user.status, user.is_active, user.company), ('ACTIVE', True, self.company))
        self.assertIn('_auth_user_id', self.client.session)
        ledger.assert_called_once()

    @patch(LEDGER_REGISTER, side_effect=LedgerBookError('down'))
    def test_signup_works_while_the_blockchain_service_is_down(self, ledger):
        self.assertRedirects(self.client.post('/signup/', self.form), '/', fetch_redirect_response=False)
        user = User.objects.get(username='newbie')
        self.assertEqual((user.status, user.is_active), ('ERROR', True))

    @patch(LEDGER_REGISTER, return_value={'serial_number': 'S1'})
    def test_a_self_registered_manager_waits_for_approval(self, ledger):
        manager_role, _ = Role.objects.get_or_create(role_name='MANAGER')
        self.assertContains(self.client.post('/signup/', {**self.form, 'role_id': manager_role.id}), 'duyệt')
        user = User.objects.get(username='newbie')
        self.assertEqual((user.status, user.is_active), ('PENDING', False))
        self.assertNotIn('_auth_user_id', self.client.session)
        self.assertFalse(self.client.login(username='newbie', password='pw12345'))
        ledger.assert_not_called()
        other = Company.objects.create(company_name='Other', tax_code='222')
        for name, company, status in (('outsider', other, 404), ('boss', self.company, 200)):
            self.client.force_login(User.objects.create_user(name, password='x', company=company, role=manager_role))
            self.assertEqual(self.client.post(f'/api/admin/users/{user.pk}/retry/', '{}', content_type='application/json').status_code, status)
        self.client.logout()
        self.assertTrue(self.client.login(username='newbie', password='pw12345'))

    @patch(LEDGER_CREDENTIAL)
    @patch(LEDGER_REGISTER, return_value={'serial_number': 'S1'})
    def test_signup_registers_the_key_made_in_the_browser(self, ledger, filed):
        signer = Role.objects.create(role_name='SIGNER')
        page = self.client.get('/signup/')
        self.assertEqual((signer.pk in page.context['signing_roles'], self.role.pk in page.context['signing_roles']), (True, False))
        self.client.post('/signup/', {**self.form, 'role_id': signer.pk, 'public_key_pem': public_pem()})
        key = User.objects.get(username='newbie').signing_credentials.get()
        self.assertEqual(key.status, 'ACTIVE')
        filed.assert_called_once()

    @patch(LEDGER_CREDENTIAL)
    @patch(LEDGER_REGISTER, return_value={'serial_number': 'S1'})
    def test_a_refused_key_does_not_undo_the_account(self, ledger, filed):
        signer = Role.objects.create(role_name='SIGNER')
        response = self.client.post('/signup/', {**self.form, 'role_id': signer.pk, 'public_key_pem': 'not a key'})
        self.assertRedirects(response, '/', fetch_redirect_response=False)
        self.assertFalse(User.objects.get(username='newbie').signing_credentials.exists())

    @patch(LEDGER_CREDENTIAL)
    @patch(LEDGER_REGISTER, return_value={'serial_number': 'S1'})
    def test_the_key_of_a_waiting_manager_is_approved_with_the_account_or_goes_with_it(self, ledger, filed):
        manager_role, _ = Role.objects.get_or_create(role_name='MANAGER')
        boss = User.objects.create_user('boss', password='x', company=self.company, role=manager_role)
        for name, action in (('newbie', 'retry'), ('refused', 'delete')):
            self.client.logout()
            self.client.post('/signup/', {**self.form, 'username': name, 'email': name + '@x.com', 'role_id': manager_role.pk, 'public_key_pem': public_pem()})
            user = User.objects.get(username=name)
            self.assertEqual(user.signing_credentials.get().status, 'PENDING')
            filed.assert_not_called()
            self.client.force_login(boss)
            response = self.client.post(f'/api/admin/users/{user.pk}/{action}/', '{}', content_type='application/json')
            self.assertEqual(response.status_code, 200, response.content)
            if action == 'retry':
                key = user.signing_credentials.get()
                self.assertEqual((key.status, key.approved_by), ('ACTIVE', boss))
                filed.reset_mock()
        self.assertFalse(User.objects.filter(username='refused').exists())

    def test_signup_refuses_markup_in_the_username(self):
        self.assertTrue(self.client.post('/signup/', {**self.form, 'username': '<img src=x>'}).context['error'])
        self.assertFalse(User.objects.filter(company=self.company).exists())

    @patch(LEDGER_REGISTER, return_value={})
    def test_signup_duplicate_username_is_rejected(self, ledger):
        User.objects.create_user(username='newbie', password='x', email='other@x.com')
        response = self.client.post('/signup/', self.form)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['error'])
        self.assertEqual(User.objects.filter(username='newbie').count(), 1)
        ledger.assert_not_called()

    @patch(LEDGER_REGISTER, return_value={})
    def test_signup_duplicate_email_is_rejected(self, ledger):
        User.objects.create_user(username='someone', password='x', email='n@x.com')
        response = self.client.post('/signup/', self.form)
        self.assertTrue(response.context['error'])
        self.assertFalse(User.objects.filter(username='newbie').exists())

    @patch(LEDGER_REGISTER, return_value={})
    def test_signup_missing_fields_is_rejected(self, ledger):
        del self.form['email']
        response = self.client.post('/signup/', self.form)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['error'])
        self.assertFalse(User.objects.filter(username='newbie').exists())

    @patch(LEDGER_REGISTER, return_value={})
    def test_signup_unknown_company_reports_error(self, ledger):
        self.form['company_id'] = 99999
        response = self.client.post('/signup/', self.form)
        self.assertTrue(response.context['error'])
        self.assertFalse(User.objects.filter(username='newbie').exists())
