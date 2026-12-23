"""The execution order of a workflow: a step linked behind an unfinished step cannot be signed,
links cannot form a cycle, and removing the link frees the step."""
from django.test import TestCase

from .models import StepDependency, Workflow, WorkflowStep
from .services import WorkflowService


class StepOrderTests(TestCase):
    def setUp(self):
        self.workflow = Workflow.objects.create(version_id=7, workflow_name='Duyệt', status='PENDING')
        self.first = WorkflowStep.objects.create(workflow=self.workflow, step_name='Rà soát', step_order=1)
        self.second = WorkflowStep.objects.create(workflow=self.workflow, step_name='Phê duyệt', step_order=2)
        self.service = WorkflowService()

    def can_sign(self, name):
        return next(s['can_sign'] for s in self.service.get_workflow_detail_dict(self.workflow.pk)['steps'] if s['step_name'] == name)

    def test_a_linked_step_waits_and_unlinking_frees_it(self):
        third = WorkflowStep.objects.create(workflow=self.workflow, step_name='Tài chính', step_order=3, status='PENDING')
        WorkflowStep.objects.filter(pk=self.first.pk).update(status='APPROVED')
        WorkflowStep.objects.filter(pk=self.second.pk).update(status='PENDING')
        dep = self.service.add_dependency(self.workflow.pk, self.second.pk, third.pk)
        self.assertFalse(self.can_sign('Tài chính'))
        self.service.delete_dependency(dep.pk)
        self.assertFalse(StepDependency.objects.exists())
        self.assertTrue(self.can_sign('Tài chính'))

    def test_links_cannot_form_a_cycle_or_point_at_themselves(self):
        self.service.add_dependency(self.workflow.pk, self.first.pk, self.second.pk)
        with self.assertRaises(ValueError):
            self.service.add_dependency(self.workflow.pk, self.second.pk, self.first.pk)
        with self.assertRaises(ValueError):
            self.service.add_dependency(self.workflow.pk, self.first.pk, self.first.pk)

    def test_a_longer_cycle_is_refused_too(self):
        third = WorkflowStep.objects.create(workflow=self.workflow, step_name='Ký', step_order=3)
        self.service.add_dependency(self.workflow.pk, self.first.pk, self.second.pk)
        self.service.add_dependency(self.workflow.pk, self.second.pk, third.pk)
        with self.assertRaises(ValueError):
            self.service.add_dependency(self.workflow.pk, third.pk, self.first.pk)
        self.assertEqual(StepDependency.objects.count(), 2)

    def test_an_unknown_user_or_company_lists_no_workflow(self):
        from types import SimpleNamespace
        self.assertEqual(self.service.list_workflows_for_user(None), [])
        nobody = SimpleNamespace(is_authenticated=True, is_superuser=False, company_id=None)
        self.assertEqual(self.service.list_workflows_for_user(nobody), [])

    def test_a_superuser_with_a_company_lists_only_that_company(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        admin = SimpleNamespace(is_authenticated=True, is_superuser=True, company_id=1)
        with patch.object(self.service.repo, 'get_workflows_by_company', return_value=['own']) as own:
            self.assertEqual(self.service.list_workflows_for_user(admin), ['own'])
        own.assert_called_once_with(1)
        admin.company_id = None
        self.assertEqual(list(self.service.list_workflows_for_user(admin)), [self.workflow])
