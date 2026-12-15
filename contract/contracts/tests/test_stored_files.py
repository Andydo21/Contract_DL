"""A file whose name has Vietnamese letters is stored under a percent-encoded URL; every reader must still find it."""
import hashlib
import tempfile
from pathlib import Path

from django.test import TestCase, override_settings

from ai.ai_extract.models import Clause, LayoutExtractionRun
from contract.contracts.models import Company, Contract, ContractFile, ContractVersion, User
from contract.contracts.repositories.contract_file_repository import ContractFileRepository
from blockchain.ledger.services import ledger_service
from contract.contracts.services.contract_operations_service import _remove_stored_files
from contract.contracts.services.contract_service import ContractService, _store_document
from contract.contracts.services.document_download_service import download_file
from contract.core.services.stored_file_service import document_text, physical_path


class Upload:
    def __init__(self, name, data):
        self.name, self.data = name, data

    def read(self):
        return self.data


class VietnameseFileNameTests(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        settings = override_settings(MEDIA_ROOT=temp.name, MEDIA_URL='/media/')
        settings.enable()
        self.addCleanup(settings.disable)
        company = Company.objects.create(company_name='A', tax_code='A')
        self.user = type('U', (), dict(is_authenticated=True, is_superuser=True, company_id=company.pk))()
        contract = Contract.objects.create(company=company, contract_code='HD-01', title='Hợp đồng mua bán')
        self.version = ContractVersion.objects.create(contract=contract, version_number=1)
        self.raw = b'%PDF-1.7 original bytes'
        url = _store_document(Upload('Hợp đồng mua bán.pdf', self.raw), None, 'unused.txt')['url']
        self.file = ContractFileRepository.create_file_record(self.version, url)

    def test_the_url_is_percent_encoded_but_the_name_stays_readable(self):
        self.assertIn('%', self.file.file_path)
        self.assertEqual(self.file.file_name, 'Hợp đồng mua bán.pdf')
        self.assertTrue(physical_path(self.file.file_path).is_file())

    def test_signing_reads_the_original_file(self):
        self.assertEqual(ledger_service.snapshot(self.version)['document_hash'], hashlib.sha256(self.raw).hexdigest())

    def test_download_returns_the_uploaded_file_under_its_name(self):
        response = download_file(self.file.pk, self.user, 'application/json')
        self.assertEqual(response.payload, self.raw)
        self.assertIn("filename*=utf-8''H%E1%BB%A3p%20%C4%91%E1%BB%93ng%20mua%20b%C3%A1n.pdf",
                      response.headers['Content-Disposition'])

    def test_deleting_removes_the_file_from_disk(self):
        path = physical_path(self.file.file_path)
        self.assertEqual(_remove_stored_files([self.file.file_path], []), 1)
        self.assertFalse(path.exists())

    def test_a_pasted_text_is_read_back_as_text(self):
        url = _store_document(None, 'Điều 1. Nội dung', 'contract_HD-01.txt')['url']
        stored = ContractFile.objects.create(version=self.version, file_path=url, file_name=Path(url).name)
        self.assertEqual(document_text(stored), 'Điều 1. Nội dung')

    def test_a_path_outside_the_media_folder_is_refused(self):
        self.assertIsNone(physical_path('/media/../../etc/passwd'))


class DocumentPagesTests(TestCase):
    """The reader on the contract page: page images, and where on them each clause was extracted from."""

    def setUp(self):
        import fitz
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.media = Path(temp.name)
        settings = override_settings(MEDIA_ROOT=temp.name, MEDIA_URL='/media/', DEMO_AUTO_LOGIN=False)
        settings.enable()
        self.addCleanup(settings.disable)
        self.company = Company.objects.create(company_name='A', tax_code='A')
        self.contract = Contract.objects.create(company=self.company, contract_code='HD-01', title='Hợp đồng')
        self.version = ContractVersion.objects.create(contract=self.contract, version_number=1)
        with fitz.open() as pdf:
            pdf.new_page(width=300, height=400)
            pdf.new_page(width=400, height=300)
            data = pdf.tobytes()
        ContractFileRepository.create_file_record(self.version, _store_document(Upload('a.pdf', data), None, 'unused.txt')['url'])
        self.url = f'/api/contracts/{self.contract.pk}/pages/'
        self.client.force_login(User.objects.create_user('member', password='x', company=self.company))

    def test_pages_of_the_pdf_before_extraction_and_of_the_extraction_after(self):
        self.assertEqual([(p['number'], p['width'], p['height']) for p in self.client.get(self.url).json()['pages']], [(1, 300, 400), (2, 400, 300)])
        image = self.client.get(self.url + '2/')
        self.assertEqual((image['Content-Type'], image.content[:4]), ('image/png', bytes([0x89]) + b'PNG'))
        self.assertEqual(self.client.get(self.url + '3/').status_code, 404)
        run = LayoutExtractionRun.objects.create(version=self.version, status='COMPLETED')
        (self.media / 'p1.png').write_bytes(b'extracted')
        run.pages.create(page_number=1, width=30, height=40, image_path='p1.png')
        self.assertEqual(self.client.get(self.url).json()['pages'], [{'number': 1, 'width': 30, 'height': 40}])
        self.assertEqual(self.client.get(self.url + '1/').content, b'extracted')

    def test_another_company_and_visitors_see_no_page(self):
        other = Company.objects.create(company_name='B', tax_code='B')
        self.client.force_login(User.objects.create_user('outsider', password='x', company=other))
        self.assertEqual([self.client.get(self.url + p).status_code for p in ('', '1/')], [403, 403])
        self.client.logout()
        self.assertEqual([self.client.get(self.url + p).status_code for p in ('', '1/')], [401, 401])

    def test_clauses_with_the_same_title_keep_their_own_place(self):
        run = LayoutExtractionRun.objects.create(version=self.version, status='COMPLETED')
        clauses = []
        for number in (1, 2):
            block = run.pages.create(page_number=number).blocks.create(block_order=0, bbox=[10, 20, 30, 40 + number])
            clauses.append(dict(title='1. Chung', source_pages=[number], source_ids=[f'block:{block.pk}:1:0', f'block:{block.pk}:2:0']))
            Clause.objects.create(version=self.version, clause_title='1. Chung', clause_content='x')
        Clause.objects.create(version=self.version, clause_title='Thêm tay', clause_content='x')
        run.structure = {'contract_clauses': {'clauses': clauses}}
        run.save()
        details = ContractService().get_contract_details(self.contract.pk)
        self.assertEqual([c['regions'] for c in details['clauses']], [[[1, 10, 20, 30, 41]], [[2, 10, 20, 30, 42]], []])


class ClauseLinksTests(TestCase):
    def test_references_point_to_the_named_clause_and_shared_entities_link_both_ways(self):
        from contract.contracts.repositories.contract_data_repository import clause_links

        clauses = [dict(title='Điều 1', source_ids=['a']), dict(title='Điều 8', source_ids=['h8', 'b'])]
        graph = dict(
            source_relations=[
                dict(kind='references', from_id='a', to_id='h8', from_quote='Điều 8', link_method='identifier'),
                dict(kind='references', from_id='b', to_id='a', from_quote='điều trên', link_method='described_similarity'),
            ],
            entities=[dict(source_id='a', name='Luật Nhà ở'), dict(source_id='b', name='Luật\nNhà ở')])
        first, eighth = clause_links(clauses, graph)
        self.assertEqual({(l['kind'], l['target_title'], l['quote']) for l in first},
                         {('reference', 'Điều 8', 'Điều 8'), ('entity', 'Điều 8', 'Luật Nhà ở')})
        self.assertIn(('reference_uncertain', 'Điều 1', 'điều trên'), {(l['kind'], l['target_title'], l['quote']) for l in eighth})

    def test_a_stand_in_links_the_clauses_of_the_name_it_refers_to(self):
        from contract.contracts.repositories.contract_data_repository import clause_links

        clauses = [dict(title='Điều 1', source_ids=['a']), dict(title='Điều 6', source_ids=['b'])]
        graph = dict(entities=[dict(source_id='a', name='PHAN VĂN Y', canonical_key='c1'),
                               dict(source_id='b', name='Bên Bán', canonical_key='c2', refers_to_key='c1')])
        self.assertEqual([(l['kind'], l['target_title'], l['quote']) for l in clause_links(clauses, graph)[1]],
                         [('entity', 'Điều 1', 'Bên Bán')])

    def test_only_names_link_clauses(self):
        from contract.contracts.repositories.contract_data_repository import clause_links
        from ai.ai_extract.services.contract_clause_service import mark_common_names

        clauses = [dict(title=f'Điều {n}', source_ids=[s]) for n, s in enumerate('abcd', 1)]
        rows = [
            dict(name='50%', label='tỉ lệ phần trăm'),
            dict(name='thông báo', label='tên giấy tờ'),
            dict(name='Việt Nam', label='tên địa danh'),
            dict(name='Chứng thư bảo lãnh', label='tên giấy tờ'),
            dict(name='Giá Mua', label='thuật ngữ định nghĩa'),
            dict(name='Luật Nhà ở', label='tên luật hoặc nghị định'),
            dict(name='0123456789', label='mã số hoặc liên lạc', reviewed=True),
        ]
        everywhere = [dict(name='Hợp Đồng', label='tên hợp đồng'), dict(name='Bên Mua', label=None)]
        graph = dict(entities=[dict(r, source_id=s) for r in rows for s in 'ab'] + [dict(r, source_id=s) for r in everywhere for s in 'abc'])
        mark_common_names(dict(knowledge_graph=graph, contract_clauses=dict(clauses=clauses)))
        # Unreviewed values and places and names in 3 of 4 clauses are skipped; the rest link, a generic word and a
        # value the LLM kept too.
        self.assertEqual(
            {l['quote'] for l in clause_links(clauses, graph)[0]},
            {'thông báo', 'Chứng thư bảo lãnh', 'Giá Mua', 'Luật Nhà ở', '0123456789'},
        )
