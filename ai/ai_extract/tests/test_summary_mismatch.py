"""The note in the Tóm tắt tab when the contract's saved value or dates differ from what its document states."""
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from django.test import SimpleTestCase

from ai.ai_extract.services.summary_service import stored_vs_document

RESULT = dict(structured=dict(value='180.000.000 đồng'),
              key_dates=[dict(kind='start', date='2026-01-01', computed=False), dict(kind='end', date='2027-06-30', computed=False)])
VERSIONS = [dict(id=1, number=1), dict(id=2, number=2)]


def contract(value=None, start=None, end=None):
    return SimpleNamespace(contract_value=value, start_date=start, end_date=end)


class StoredVsDocumentTests(SimpleTestCase):
    latest = SimpleNamespace(version_number=2)

    def test_a_value_and_an_end_typed_by_hand_are_shown_beside_the_document(self):
        found = stored_vs_document(contract(Decimal('150000000.00'), date(2026, 1, 1), date(2026, 12, 31)),
                                   self.latest, RESULT, VERSIONS)
        self.assertEqual(found, [
            dict(field='contract_value', label='Giá trị (đ)', stored='150.000.000', document='180.000.000'),
            dict(field='end_date', label='Ngày kết thúc', stored='31/12/2026', document='30/06/2027')])

    def test_the_same_values_or_an_empty_side_are_not_a_difference(self):
        same = contract(Decimal('180000000.00'), date(2026, 1, 1), date(2027, 6, 30))
        self.assertEqual(stored_vs_document(same, self.latest, RESULT, VERSIONS), [])
        self.assertEqual(stored_vs_document(contract(), self.latest, RESULT, VERSIONS), [])  # nothing saved yet
        silent = dict(structured=dict(value=''), key_dates=[])  # the document states neither
        self.assertEqual(stored_vs_document(contract(Decimal('5'), date(2026, 1, 1)), self.latest, silent, VERSIONS), [])

    def test_an_older_version_is_not_compared_with_the_contract_of_today(self):
        older = SimpleNamespace(version_number=1)
        self.assertEqual(stored_vs_document(contract(Decimal('150000000.00')), older, RESULT, VERSIONS), [])

    def test_an_end_date_worked_out_from_a_duration_says_so(self):
        computed = dict(structured={}, key_dates=[dict(kind='end', date='2027-06-30', computed=True)])
        found = stored_vs_document(contract(end=date(2026, 12, 31)), self.latest, computed, VERSIONS)
        self.assertEqual(found[0]['document'], '30/06/2027 (tính từ thời hạn)')
