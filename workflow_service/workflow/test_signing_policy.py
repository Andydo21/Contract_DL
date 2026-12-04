from django.test import TestCase
from .models import Workflow, WorkflowStep
from .services import WorkflowService
from .repositories import WorkflowRepository


class SigningPolicyTests(TestCase):
    def setUp(self):
        self.workflow = Workflow.objects.create(version_id=1, workflow_name='Demo', status='IN_PROGRESS')
        self.service = WorkflowService()

    def test_new_signing_step_is_marked_explicitly(self):
        step = WorkflowRepository.create_step(self.workflow, 1, 'Contract Signing')
        self.assertTrue(step.requires_signature)

    def test_signing_step_cannot_be_deleted(self):
        step = WorkflowStep.objects.create(workflow=self.workflow, step_order=1, step_name='Sign', status='PENDING', requires_signature=True)
        with self.assertRaises(ValueError): self.service.delete_step(step.pk)
        self.assertTrue(WorkflowStep.objects.filter(pk=step.pk).exists())
