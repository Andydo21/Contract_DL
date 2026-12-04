"""Limits around the summary endpoints (size, force, per-minute budget), the export that never re-runs, the summary
worker hand-off and the cached fingerprints of the contract list."""
import json
from types import SimpleNamespace
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase, override_settings

from ai.ai_extract.models import ContractSummary
from ai.ai_extract.repositories import ContractSummaryRepository
from ai.ai_extract.services import summary_service
from ai.ai_extract.tests import test_summary_lab as lab
from ai.ai_extract.tests.test_summary_lab import POST, SUMMARY, reply
from contract.contracts.models import ContractContext


@override_settings(ROOT_URLCONF='contract.contracts.tests.integration_urls', MEDIA_URL='media/', AI_SUMMARY_AUTO=False,
                   AI_SUMMARY_WORKER=False, AI_SUMMARY_RATE_PER_MINUTE=0)
class SummaryLimitTests(TestCase):
    add_file = lab.SummaryLabTests.add_file  # the same fixtures, without running SummaryLabTests' own tests again

    def setUp(self):
        lab.SummaryLabTests.setUp(self)
        cache.clear()
        self.addCleanup(cache.clear)

    def summarize(self, **body):
        return self.client.post(f'/api/ai/contracts/{self.contract.pk}/summarize/', json.dumps(body), content_type='application/json')

    @patch(POST)
    def test_only_a_manager_may_force_a_rerun(self, post):
        post.return_value = reply(SUMMARY)
        self.add_file(self.new_version, 'hd.pdf', b'%PDF-1.7 x')
        self.user.role = None
        self.user.save(update_fields=['role'])
        response = self.summarize(force=True)
        self.assertEqual(response.status_code, 403)
        post.assert_not_called()
        self.assertEqual(self.summarize().status_code, 200, 'a first summary without force is open to every reader')

    @patch(POST)
    def test_one_account_has_a_per_minute_budget_of_model_calls(self, post):
        post.return_value = reply(SUMMARY)
        self.add_file(self.new_version, 'hd.pdf', b'%PDF-1.7 x')
        with override_settings(AI_SUMMARY_RATE_PER_MINUTE=2):
            self.assertEqual(self.summarize(force=True).status_code, 200)
            self.assertEqual(self.summarize(force=True).status_code, 200)
            refused = self.summarize(force=True)
            self.assertEqual(refused.status_code, 429)
            self.assertIn('quá nhiều yêu cầu', refused.json()['error'])
            calls = post.call_count
            self.client.force_login(self.manager)  # the budget is per account
            self.assertEqual(self.summarize(force=True).status_code, 200)
        self.assertGreater(post.call_count, calls)

    def test_oversized_input_is_refused_before_any_work(self):
        with override_settings(AI_SUMMARY_MAX_TEXT_CHARS=10, ROOT_URLCONF='config.urls'):
            response = self.client.post('/api/ai/summary/summarize/', json.dumps({'text': 'x' * 11}), content_type='application/json')
            self.assertEqual(response.status_code, 413)
            lab = self.client.post('/api/ai/summary-lab/text/', json.dumps({'text': 'x' * 11}), content_type='application/json')
            self.assertEqual(lab.status_code, 413)

    @patch(POST)
    def test_a_stored_contract_over_the_limits_is_refused_before_the_model_and_the_run(self, post):
        record = self.add_file(self.new_version, 'hd.txt', b'x' * 2048)
        with override_settings(AI_SUMMARY_MAX_UPLOAD_MB=0):
            response = self.summarize()
        self.assertEqual(response.status_code, 413)
        self.assertIn('vượt quá', response.json()['error'])
        record.delete()
        ContractContext.objects.create(version=self.new_version, context_type='raw_text', content='x' * 11)
        with override_settings(AI_SUMMARY_MAX_TEXT_CHARS=10):
            response = self.summarize()
            self.assertEqual(response.status_code, 413)
            self.assertIn('dài quá 10 ký tự', response.json()['error'])
        post.assert_not_called()
        self.assertIsNone(summary_service.get_status(self.new_version.pk), 'a refused request leaves no run behind')
        with override_settings(AI_SUMMARY_MAX_TEXT_CHARS=11):
            post.return_value = reply(SUMMARY)
            self.assertEqual(self.summarize().status_code, 200, 'exactly at the limit is accepted')

    def saved(self):
        return self.client.get(f'/api/ai/contracts/{self.contract.pk}/summary/').json()

    def overview_state(self):
        return self.client.get('/api/ai/summaries/overview/').json()['contracts'][str(self.contract.pk)]['state']

    @patch(POST)
    def test_text_extracted_from_the_same_file_during_the_run_does_not_make_the_summary_old(self, post):
        self.add_file(self.new_version, 'hd.docx', b'PK file')

        def extraction_finishes_meanwhile(*args, **kwargs):
            if not ContractContext.objects.filter(version=self.new_version).exists():
                ContractContext.objects.create(version=self.new_version, context_type='raw_text', source='plan-a:page:1',
                                               content='Điều 1. Giá trị 100.000 đồng')
            return reply(SUMMARY)

        post.side_effect = extraction_finishes_meanwhile
        view = dict(length='short', explain_terms=True)
        self.assertEqual(self.summarize(**view).status_code, 200)
        data = self.saved()
        self.assertTrue(data['has_text'])
        self.assertFalse(data['stale'], 'the document did not change, only its extracted text arrived')
        self.assertEqual(self.overview_state(), 'done')
        # Another view and its Word export still come from the analysis of that file, not from a new one of the text.
        response = self.client.get(f'/api/ai/contracts/{self.contract.pk}/summary/export/?length=short&explain_terms=true')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(post.call_args.kwargs['files']['file'], ('hd.docx', b'PK file'))

    @patch(POST)
    def test_a_lost_file_falls_back_to_its_extracted_text_as_a_new_run(self, post):
        record = self.add_file(self.new_version, 'hd.docx', b'PK file')
        ContractContext.objects.create(version=self.new_version, context_type='raw_text', source='plan-a:page:1', content='Điều 1. Giá trị')
        ContractSummary.objects.create(version=self.new_version, summary='Bản từ file', run_status='done',
                                       source_fingerprint=f'file:{record.pk}')
        post.return_value = reply(dict(SUMMARY, summary='Bản từ text'))
        with patch.object(ContractSummaryRepository, 'latest_file',
                          return_value=SimpleNamespace(id=record.pk, file_path='/media/mat.docx', file_name='mat.docx')):
            export = self.client.get(f'/api/ai/contracts/{self.contract.pk}/summary/export/?length=short')
            self.assertEqual(export.status_code, 409, 'an export never starts a run')
            post.assert_not_called()
            response = self.summarize(length='short')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(post.call_args_list[0].kwargs['files']['file'][1], 'Điều 1. Giá trị'.encode())
        stored = ContractSummary.objects.get(version=self.new_version)
        self.assertEqual((stored.summary, stored.source_fingerprint.startswith('file:')), ('Bản từ text', False))

    def test_the_word_file_lists_what_the_model_did_not_read(self):
        import io
        import docx
        ContractSummary.objects.create(version=self.new_version, summary='Bản tóm tắt', result=dict(
            omitted=[dict(id='S3', label='Điều 3', partial=False), dict(id='S7', label='Điều 7', partial=True)]))
        content = self.client.get(f'/api/ai/contracts/{self.contract.pk}/summary/export/').content
        text = '\n'.join(p.text for p in docx.Document(io.BytesIO(content)).paragraphs)
        self.assertIn('AI chưa đọc hết', text)
        self.assertIn('Điều 3, Điều 7 (một phần)', text)

    def test_a_summary_is_old_once_its_file_is_replaced_or_other_text_is_added(self):
        first = self.add_file(self.new_version, 'hd.pdf', b'%PDF-1.7 one')
        ContractSummary.objects.create(version=self.new_version, summary='Bản cũ', run_status='done',
                                       source_fingerprint=f'file:{first.pk}')
        self.assertFalse(self.saved()['stale'])
        ContractContext.objects.create(version=self.new_version, context_type='raw_text', source='manual', content='Điều 1. Văn bản khác')
        self.assertTrue(self.saved()['stale'], 'text that was not extracted from the file')
        ContractContext.objects.all().delete()
        cache.clear()
        self.add_file(self.new_version, 'hd-moi.pdf', b'%PDF-1.7 two')
        self.assertTrue(self.saved()['stale'], 'another file, and no text in the database')
        self.assertEqual(self.overview_state(), 'stale')

    @patch('ai.ai_extract.services.summary_service.model_info', return_value={'analysis_version': ''})
    @patch(POST)
    def test_the_worker_leaves_a_summary_of_the_file_alone_when_its_text_arrives(self, post, _info):
        post.return_value = reply(SUMMARY)
        record = self.add_file(self.new_version, 'hd.pdf', b'%PDF-1.7 one')
        ContractSummary.objects.create(version=self.new_version, summary='Đã có', run_status='done',
                                       source_fingerprint=f'file:{record.pk}')
        page = ContractContext.objects.create(version=self.new_version, context_type='raw_text', source='plan-a:page:1',
                                              content='Điều 1. Giá trị 100.000 đồng')
        with override_settings(AI_SUMMARY_AUTO=True):
            self.assertEqual(summary_service.retry_failed_runs(), 0, 'the page shows this summary as current')
            post.assert_not_called()
            page.source = 'manual'
            page.save(update_fields=['source'])
            self.assertEqual(summary_service.retry_failed_runs(), 1, 'other text does make it out of date')

    @patch('ai.ai_extract.services.summary_service.model_info', return_value={'analysis_version': ''})
    @patch(POST)
    def test_the_worker_tries_text_over_the_limit_once_and_again_when_it_changes(self, post, _info):
        post.return_value = reply(SUMMARY)
        # Both a version never summarized and one whose last attempt was for other text.
        for attempted in (None, 'older text'):
            with self.subTest(attempted=attempted):
                ContractSummary.objects.all().delete()
                ContractContext.objects.all().delete()
                if attempted:
                    ContractSummary.objects.create(version=self.new_version, summary='Bản cũ', run_status='done',
                                                   source_fingerprint=attempted, attempted_fingerprint=attempted)
                page = ContractContext.objects.create(version=self.new_version, context_type='raw_text', content='x' * 11)
                post.reset_mock()
                with override_settings(AI_SUMMARY_AUTO=True, AI_SUMMARY_MAX_TEXT_CHARS=10):
                    self.assertEqual(summary_service.retry_failed_runs(), 0)
                    self.assertEqual(summary_service.get_status(self.new_version.pk)['state'], 'failed')
                    self.assertEqual(ContractSummaryRepository.versions_needing_summary(), {}, 'the same text would be refused again')
                    post.assert_not_called()
                    page.content = 'x' * 10
                    page.save(update_fields=['content'])
                    self.assertEqual(summary_service.retry_failed_runs(), 1, 'shorter text is summarized')

    def test_the_health_check_shows_the_model_address_to_administrators_only(self):
        self.client.logout()
        with override_settings(ROOT_URLCONF='config.urls'), patch('ai.ai_summary.services.llm_service.is_connected', return_value=True):
            self.assertNotIn('llm_url', self.client.get('/api/ai/summary/health/').json())

    @patch(POST)
    def test_exporting_another_view_of_an_outdated_summary_does_not_run_the_model(self, post):
        ContractContext.objects.create(version=self.new_version, context_type='raw_text', content='Điều 1. Văn bản mới')
        ContractSummary.objects.create(version=self.new_version, summary='Bản cũ', source_fingerprint='older text')
        response = self.client.get(f'/api/ai/contracts/{self.contract.pk}/summary/export/?perspective=employee')
        self.assertEqual(response.status_code, 409)
        post.assert_not_called()
        self.assertEqual(self.client.get(f'/api/ai/contracts/{self.contract.pk}/summary/export/').status_code, 200,
                         'the stored default view is still exported as it is')

    def test_with_a_summary_worker_the_web_process_only_queues_the_run(self):
        with override_settings(AI_SUMMARY_WORKER=True), patch.object(summary_service.threading, 'Thread') as thread, \
                self.captureOnCommitCallbacks(execute=True):
            summary_service.schedule_auto_summary(self.new_version, True)
        thread.assert_not_called()
        self.assertEqual(summary_service.get_status(self.new_version.pk)['state'], 'queued')
        from django.utils import timezone
        self.assertIn(self.new_version.pk, ContractSummaryRepository.retryable_version_ids(timezone.now()),
                      'the worker picks up a fresh queued run, not only lost ones')

    def test_the_contract_list_fingerprints_are_cached_until_the_text_changes(self):
        ContractContext.objects.create(version=self.new_version, context_type='raw_text', content='Trang 1')
        with patch.object(ContractSummaryRepository, 'text_fingerprints', wraps=ContractSummaryRepository.text_fingerprints) as hashed:
            first = ContractSummaryRepository.cached_text_fingerprints([self.new_version.pk])
            self.assertEqual(ContractSummaryRepository.cached_text_fingerprints([self.new_version.pk]), first)
            self.assertEqual(hashed.call_count, 1)
            ContractContext.objects.create(version=self.new_version, context_type='raw_text', content='Trang 2')
            self.assertNotEqual(ContractSummaryRepository.cached_text_fingerprints([self.new_version.pk]), first)
            self.assertEqual(hashed.call_count, 2)
