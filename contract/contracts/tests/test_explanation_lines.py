from django.test import SimpleTestCase

from contract.contracts.services.contract_service import explanation_lines


class ExplanationLinesTests(SimpleTestCase):
    def test_each_part_starts_a_line(self):
        stored = ('Lãi 28%/năm vượt mức 20%/năm. Trích điều khoản: “4.1. lãi 28%/năm”. '
                  'Căn cứ pháp lý: Điều 468. Lãi suất — Bộ luật Dân sự. Trích luật: “không được vượt quá 20%/năm”.')
        self.assertEqual(explanation_lines(stored).split('\n'), [
            'Lãi 28%/năm vượt mức 20%/năm.', 'Trích điều khoản: “4.1. lãi 28%/năm”.',
            'Căn cứ pháp lý: Điều 468. Lãi suất — Bộ luật Dân sự.', 'Trích luật: “không được vượt quá 20%/năm”.'])

    def test_plain_text_is_unchanged(self):
        self.assertEqual(explanation_lines('Không có căn cứ.'), 'Không có căn cứ.')
