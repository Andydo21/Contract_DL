"""GLiNER reads clause numbers and parties, GLiNER2 links roles; only clauses and parties reach the database."""

from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase

from ai.ai_extract.models import Clause, ExtractedEntity
from ai.ai_extract.services.contract_clause_service import (
    CLAUSE_LABEL,
    SCHEMA,
    build_clauses,
    clause_starts,
    find_clause_numbers,
    infer_contract_clauses,
    prepare_contract_clauses,
    source_text,
)
from ai.ai_extract.services.document_graph_service import projection
from contract.contracts.models import Company, Contract, ContractVersion

TEXT = (
    "BÊN A: CÔNG TY MINH ANH. BÊN B: CÔNG TY HÒA BÌNH. "
    "Điều 1. Đối tượng. Bên B bán thép theo Điều 3 của hợp đồng này. "
    "Điều 2. Thanh toán. Bên A trả trong 30 ngày. "
    "Điều 3. Giao hàng. Bên B giao trước tháng 12."
)


def number(digit, occurrence=0):
    position = -1
    for _ in range(occurrence + 1):
        position = TEXT.index("Điều " + digit, position + 1)
    start = position + len("Điều ")
    return dict(label=CLAUSE_LABEL, text=digit, start=start, end=start + 1, confidence=0.99)


def party(role, name, confidence=0.99):
    start = TEXT.index(name)
    return dict(role=role, name=name, start=start, end=start + len(name), confidence=confidence)


def heading_lines(*lines):
    """Each line opens with a span; an inline "theo X" line puts X mid-line, as a citation."""
    text = "\n".join(lines)
    spans, cursor = [], 0
    for line in lines:
        label = line.removeprefix("theo ")
        spans.append(dict(text=label, start=cursor + len(line) - len(label)))
        cursor += len(line) + 1
    return spans, text


SPANS = dict(
    schema=SCHEMA,
    starts=[number("1"), number("3"), number("2"), number("3", 1)],
    parties=[party("A", "CÔNG TY MINH ANH"), party("B", "CÔNG TY HÒA BÌNH")],
)


class ClauseBoundaryTests(SimpleTestCase):
    def test_inline_reference_does_not_start_a_clause(self):
        self.assertEqual(
            [span["text"] for span in clause_starts(SPANS["starts"], TEXT)], ["1", "2", "3"]
        )

    def test_a_heading_beats_an_earlier_citation_of_the_same_number(self):
        text = "Điều 1. Hàng\nGiao theo Điều 2 của hợp đồng.\nĐiều 2. Giá\nĐiều 3. Giao"
        spans = [
            dict(text=t, start=text.index(t, offset))
            for t, offset in (("Điều 1", 0), ("Điều 2", 0), ("Điều 2", 30), ("Điều 3", 0))
        ]
        self.assertEqual(
            [s["start"] for s in clause_starts(spans, text)],
            [0, text.index("Điều 2. Giá"), text.index("Điều 3")],
        )

    def test_clause_runs_until_the_next_detected_clause(self):
        result = build_clauses(TEXT, [], SPANS)
        self.assertEqual(
            [c["title"] for c in result["clauses"]],
            ["Thông tin các bên", "Điều 1. Đối tượng", "Điều 2. Thanh toán", "Điều 3. Giao hàng"],
        )
        self.assertIn("theo Điều 3", result["clauses"][1]["content"])
        self.assertTrue(result["clauses"][2]["content"].startswith("Điều 2."))
        self.assertTrue(result["clauses"][2]["content"].endswith("30 ngày."))
        self.assertEqual(result["clauses"][0]["clause_type"], "preamble")

    def test_tax_codes_and_amounts_do_not_extend_the_clause_sequence(self):
        spans, text = heading_lines("0101234567", "Điều 1", "Điều 2", "Điều 3", "24 tháng", "12/2026")
        self.assertEqual(
            [s["text"] for s in clause_starts(spans, text)], ["Điều 1", "Điều 2", "Điều 3"]
        )

    def test_one_heading_the_model_missed_does_not_split_the_sequence(self):
        spans, text = heading_lines("Article 1", "Article 2", "Article 4", "Article 5")
        self.assertEqual(len(clause_starts(spans, text)), 4)

    def test_clause_numbers_are_read_in_other_languages_and_numeral_systems(self):
        for headings in (
            ["Article 1", "Article 2", "Article 3"],
            ["ARTICLE I", "ARTICLE II", "ARTICLE IV"],
            ["第一条", "第二条", "第十二条"][:2],
            ["第1条", "第2条", "第3条"],
            ["제1조", "제2조", "제3조"],
            ["Статья 1", "Статья 2", "Статья 3"],
            ["§ 1", "§ 2", "§ 3"],
            ["Cláusula 1", "Cláusula 2", "Cláusula 3"],
        ):
            with self.subTest(headings=headings):
                spans, text = heading_lines(headings[0], "theo " + headings[-1], *headings[1:])
                self.assertEqual([s["text"] for s in clause_starts(spans, text)], headings)

    def test_han_tens_keep_their_value(self):
        spans = [
            dict(text=text, start=index)
            for index, text in enumerate(["第十条", "第十一条", "第十二条", "第二十条"])
        ]
        self.assertEqual(
            [s["text"] for s in clause_starts(spans, TEXT)], ["第十条", "第十一条", "第十二条"]
        )

    def test_document_without_clauses_is_not_split(self):
        for starts in ([], [number("1")]):
            with self.subTest(starts=len(starts)):
                result = build_clauses(TEXT, [], dict(starts=starts, parties=SPANS["parties"]))
                self.assertEqual(result["status"], "no_clauses")
                self.assertEqual(result["clauses"], [])

    def test_a_contract_is_split_even_when_its_parties_are_misread(self):
        for parties in ([], [party("B", "CÔNG TY HÒA BÌNH")]):
            with self.subTest(parties=len(parties)):
                result = build_clauses(TEXT, [], dict(SPANS, parties=parties))
                self.assertEqual(
                    (result["status"], len(result["parties"])), ("complete", len(parties))
                )
                self.assertTrue(result["clauses"])

    def test_a_law_keeps_its_articles_and_no_parties(self):
        result = build_clauses(TEXT, [], SPANS, is_contract=False)
        self.assertEqual((result["status"], result["parties"]), ("complete", []))

    def test_unresolved_role_keeps_the_party_name(self):
        result = build_clauses(
            TEXT,
            [],
            dict(SPANS, parties=[party(None, "CÔNG TY MINH ANH"), party("B", "CÔNG TY HÒA BÌNH")]),
        )
        self.assertEqual(result["status"], "complete")
        self.assertEqual(
            [(p["role"], p["name"]) for p in result["parties"]],
            [(None, "CÔNG TY MINH ANH"), ("B", "CÔNG TY HÒA BÌNH")],
        )

    def test_each_source_block_is_read_separately_with_document_offsets(self):
        seen = []

        def inference(texts, labels, **options):
            if labels != [CLAUSE_LABEL]:
                return [[]]
            seen.extend(texts)
            return [[dict(text="Điều 1", start=0, end=6, score=0.9)] for _ in texts]

        text = "mã số thuế 0101\nĐiều 1. Giá"
        result = infer_contract_clauses(
            text, [[0, 15], [16, len(text)]], network=SimpleNamespace(inference=inference)
        )
        self.assertEqual(seen, ["mã số thuế 0101", "Điều 1. Giá"])
        self.assertEqual([s["start"] for s in result["starts"]], [0, 16])

    def test_page_furniture_is_not_clause_text(self):
        text, sources = source_text(
            dict(
                leaves=[
                    dict(chunk_id="h", text="Trang 1", layout_type="page_header"),
                    dict(chunk_id="f", text="2 Ghi các căn cứ liên quan", layout_type="footnote"),
                    dict(chunk_id="x", text="Ẩn", retrieval_excluded=True),
                    dict(chunk_id="a", text="Điều 1. A"),
                    dict(chunk_id="b", text="Điều 2. B"),
                ]
            )
        )
        self.assertEqual(text, "Điều 1. A\nĐiều 2. B")
        self.assertEqual([s[2] for s in sources], ["a", "b"])

    def test_long_block_is_read_in_windows_with_document_offsets(self):
        windows = []

        def inference(texts, labels, **options):
            windows.extend(texts)
            return [
                [
                    dict(
                        text="Điều 9",
                        start=text.find("Điều 9"),
                        end=text.find("Điều 9") + 6,
                        score=0.99,
                    )
                ]
                if "Điều 9" in text
                else []
                for text in texts
            ]

        long_text = "từ " * 200 + "Điều 9. " + "từ " * 200
        starts = find_clause_numbers(
            long_text, [[0, len(long_text)]], SimpleNamespace(inference=inference)
        )
        self.assertEqual([s["start"] for s in starts], [long_text.index("Điều 9")])
        self.assertGreater(len(windows), 2)

    def test_ocr_diacritic_drop_keeps_clause_sequence_and_skips_table_units(self):
        text = "Điều 1. A\nNội dung 1\nDiều 2. B\nNội dung 2"
        spans = [
            dict(label="clause number", text="Điều 1", start=0, end=6, confidence=0.9),
            dict(label="clause number", text="Diều 2", start=text.index("Diều 2"), end=text.index("Diều 2") + 6, confidence=0.8),
        ]
        self.assertEqual([s["text"] for s in clause_starts(spans, text)], ["Điều 1", "Diều 2"])

        seen_units = []
        tree = dict(
            source_fingerprint="fp",
            leaves=[
                dict(chunk_id="a", layout_type="title", text="Điều 1. A"),
                dict(chunk_id="t", layout_type="table", text="Đợt 1\t25%\nĐợt 2\t45%"),
                dict(chunk_id="b", layout_type="title", text="Diều 2. B"),
            ],
        )
        def fake_requester(doc_text, units):
            seen_units.extend(units)
            return dict(starts=[], parties=[])
        with patch("ai.ai_extract.repositories.extraction_repository.is_legal_document", return_value=False):
            prepare_contract_clauses(tree, SimpleNamespace(pk=1), requester=fake_requester)
        self.assertEqual(len(seen_units), 2)
        self.assertNotIn("Đợt 1", "\n".join(text_part for a, b in seen_units for text_part in [source_text(tree)[0][a:b]]))

    def test_surya_title_and_worded_heading_beat_bare_list_and_wrapped_mention(self):
        text = "Điều 4. Nghĩa vụ\n5. Hoàn trả thiết bị.\nĐiều 5 của Hợp đồng này.\nĐiều 5. Phạt vi phạm\nĐiều 6. Tranh chấp"
        d4 = text.index("Điều 4")
        bare5 = text.index("5. Hoàn trả")
        wrap5 = text.index("Điều 5 của")
        real5 = text.index("Điều 5. Phạt")
        d6 = text.index("Điều 6")
        spans = [
            dict(label="clause number", text="Điều 4", start=d4, end=d4 + 6, confidence=0.8),
            dict(label="clause number", text="5", start=bare5, end=bare5 + 1, confidence=1.0),
            dict(label="clause number", text="Điều 5", start=wrap5, end=wrap5 + 6, confidence=0.8),
            dict(label="clause number", text="Điều 5", start=real5, end=real5 + 6, confidence=0.6),
            dict(label="clause number", text="Điều 6", start=d6, end=d6 + 6, confidence=0.8),
        ]
        chosen = clause_starts(spans, text, title_ranges=((d4, d4 + 16), (real5, real5 + 20), (d6, d6 + 18)))
        self.assertEqual([s["start"] for s in chosen], [d4, real5, d6])


class ClausePersistenceTests(TestCase):
    def setUp(self):
        company = (
            Company.objects.create(company_name="Tenant", tax_code="T1")
            if hasattr(Company, "tax_code")
            else Company.objects.create(company_name="Tenant")
        )
        self.contract = Contract.objects.create(title="Sale", contract_code="C-1", company=company)
        self.version = ContractVersion.objects.create(contract=self.contract, version_number=1)
        self.tree = dict(
            source_fingerprint="fp",
            leaves=[dict(chunk_id="a", text=TEXT)],
            nodes=[dict(id="root", kind="document", title="Sale")],
        )

    def prepare(self):
        with patch("ai.ai_extract.repositories.layout_repository.ensure_write_connection"):
            return prepare_contract_clauses(
                self.tree, self.version, requester=lambda text, units: SPANS
            )

    def test_clauses_reach_the_database_and_entities_are_the_gliner_ones_of_each_clause(self):
        from ai.ai_extract.repositories.extraction_repository import replace_clause_entities

        self.prepare()
        self.assertEqual(Clause.objects.filter(version=self.version).count(), 4)
        # The party names the clause step read are kept; a GLiNER rerun replaces only the other entities.
        parties = [("PARTY_A", "CÔNG TY MINH ANH"), ("PARTY_B", "CÔNG TY HÒA BÌNH")]
        self.assertEqual(
            sorted(ExtractedEntity.objects.values_list("entity_type", "entity_value")), parties
        )
        clauses = self.tree["contract_clauses"]["clauses"]
        # All clauses here come from one block, so the name decides which of them it belongs to.
        entities = [
            dict(
                name="30 ngày",
                identity_name_key="30 ngày",
                entity_type="ENTITY",
                confidence=0.8,
                source_ids=["a"],
            )
        ]
        self.assertEqual(replace_clause_entities(self.version, clauses, entities), 1)
        self.assertEqual(replace_clause_entities(self.version, clauses, entities), 1)
        self.assertEqual(
            sorted(
                ExtractedEntity.objects.filter(entity_type__startswith="PARTY").values_list(
                    "entity_type", "entity_value"
                )
            ),
            parties,
        )
        [row] = ExtractedEntity.objects.filter(entity_type="ENTITY")
        self.assertEqual(
            (row.clause.clause_title, row.entity_type, row.entity_value),
            ("Điều 2. Thanh toán", "ENTITY", "30 ngày"),
        )
        # A value that links nothing is listed only when the model review kept it.
        value = dict(entities[0], label="ngày tháng", common_name=True)
        self.assertEqual(replace_clause_entities(self.version, clauses, [value]), 0)
        self.assertEqual(replace_clause_entities(self.version, clauses, [dict(value, reviewed=True)]), 1)

    def test_one_name_in_two_spellings_is_listed_once_with_all_its_roles(self):
        from ai.ai_extract.repositories.extraction_repository import replace_clause_entities

        self.prepare()
        clauses = self.tree["contract_clauses"]["clauses"]
        entities = [
            dict(name=name, role=role, identity_name_key="bên a", confidence=0.9, source_ids=["a"])
            for name, role in (("BÊN A", "Bên mua"), ("Bên A", "Người trả tiền"))
        ]
        self.assertEqual(replace_clause_entities(self.version, clauses, entities), 2)
        rows = ExtractedEntity.objects.filter(normalized_value="bên a")
        self.assertEqual(
            {(r.entity_value, r.role) for r in rows}, {("BÊN A", "Bên mua / Người trả tiền")}
        )

    def test_contract_api_exposes_parties_and_clause_type_for_the_frontend(self):
        from contract.contracts.services.contract_service import ContractService

        self.prepare()
        details = ContractService().get_contract_details(
            self.contract.pk, version_id=self.version.pk
        )
        # Parties are the ones the user enters; the names the clause step read are not shown as parties.
        self.assertEqual(details["parties"], [])
        self.assertEqual(details["clauses"][0]["clause_type"], "preamble")

    def test_contract_api_shows_the_parties_the_user_entered(self):
        from contract.contracts.services.contract_service import ContractService
        from contract.contracts.models import ContractParty

        self.prepare()
        ContractParty.objects.create(
            contract=self.contract,
            party_type="Bên A",
            party_name="CÔNG TY MINH ANH",
            tax_code="0101",
        )
        details = ContractService().get_contract_details(
            self.contract.pk, version_id=self.version.pk
        )
        self.assertEqual(
            [(p["label"], p["name"], p["tax_code"]) for p in details["parties"]],
            [("Bên A", "CÔNG TY MINH ANH", "0101")],
        )

    def test_each_clause_links_to_its_original_pages(self):
        from contract.contracts.services.contract_service import ContractService
        from ai.ai_extract.models import LayoutExtractionRun

        first, second = (
            TEXT[: TEXT.index("Điều 3. Giao")].strip(),
            TEXT[TEXT.index("Điều 3. Giao") :],
        )
        self.tree["leaves"] = [
            dict(chunk_id="a", text=first, page_number=1),
            dict(chunk_id="b", text=second, page_number=2),
        ]
        spans = dict(SPANS, starts=[dict(s) for s in SPANS["starts"]])
        with patch("ai.ai_extract.repositories.layout_repository.ensure_write_connection"):
            prepare_contract_clauses(self.tree, self.version, requester=lambda text, units: spans)
        LayoutExtractionRun.objects.create(
            version=self.version, status="COMPLETED", structure=self.tree
        )
        details = ContractService().get_contract_details(
            self.contract.pk, version_id=self.version.pk
        )
        self.assertEqual(
            {c["title"]: c["source_pages"] for c in details["clauses"]},
            {
                "Thông tin các bên": [1],
                "Điều 1. Đối tượng": [1],
                "Điều 2. Thanh toán": [1],
                "Điều 3. Giao hàng": [2],
            },
        )

    def test_rerun_replaces_instead_of_duplicating(self):
        self.prepare()
        self.prepare()
        self.assertEqual(Clause.objects.filter(version=self.version).count(), 4)
        self.assertEqual(ExtractedEntity.objects.count(), 2)

    def test_no_clause_result_keeps_existing_rows(self):
        self.prepare()
        with patch("ai.ai_extract.repositories.layout_repository.ensure_write_connection"):
            result = prepare_contract_clauses(
                self.tree, self.version, requester=lambda text, units: dict(starts=[], parties=[])
            )
        self.assertEqual(result["status"], "no_clauses")
        self.assertEqual(Clause.objects.filter(version=self.version).count(), 4)

    def test_clauses_and_parties_are_projected_to_neo4j_with_evidence(self):
        self.prepare()
        run = SimpleNamespace(pk=9, version_id=self.version.pk, version=self.version)
        _, nodes, edges = projection(run, self.tree, include_review=False)
        self.assertEqual(sum(n.get("category") == "contract_clause" for n in nodes), 4)
        self.assertEqual(
            {n["name"] for n in nodes if n.get("is_party")},
            {"CÔNG TY MINH ANH", "CÔNG TY HÒA BÌNH"},
        )
        kinds = [e["type"] for e in edges]
        self.assertEqual(kinds.count("HAS_CLAUSE"), 4)
        self.assertEqual(kinds.count("NAMES_PARTY"), 2)
        self.assertEqual(kinds.count("HAS_EVIDENCE"), 4)

    def projected_entities(self, *names, refers=None):
        self.prepare()
        self.tree["knowledge_graph"] = dict(
            entities=[
                dict(
                    key=f"k{i}",
                    name=name,
                    source_ids=[],
                    entity_type="ENTITY",
                    canonical_key=f"c{i}",
                    **({"refers_to": refers[name]} if name in (refers or {}) else {}),
                )
                for i, name in enumerate(names)
            ]
        )
        run = SimpleNamespace(pk=9, version_id=self.version.pk, version=self.version)
        return [
            n
            for n in projection(run, self.tree, include_review=False)[1]
            if n.get("category") == "entity"
        ]

    def test_party_name_and_the_stand_ins_the_review_points_at_it_share_one_node(self):
        role = next(p for p in self.prepare_parties() if p["name"] == "CÔNG TY MINH ANH")["role"]
        stand_ins = {f"Bên {role}": "Công ty Minh Anh", "BÊN " + role: "CÔNG TY MINH ANH"}
        nodes = self.projected_entities("công ty minh anh", *stand_ins, "Tòa án", refers=stand_ins)
        party = next(n for n in nodes if n["name"] == "CÔNG TY MINH ANH")
        self.assertEqual(
            (party["is_party"], party["occurrence_count"], party["role"]), (True, 3, role)
        )
        self.assertEqual(
            sorted(n["name"] for n in nodes),
            sorted(["CÔNG TY MINH ANH", "CÔNG TY HÒA BÌNH", "Tòa án"]),
        )

    def test_party_the_entity_step_missed_still_gets_a_node(self):
        self.assertEqual(
            sum(n.get("is_party", False) for n in self.projected_entities("Tòa án")), 2
        )

    def prepare_parties(self):
        self.prepare()
        return self.tree["contract_clauses"]["parties"]

    def projected_with_blocks(self, leaves, spans):
        self.tree["leaves"] = leaves
        with patch("ai.ai_extract.repositories.layout_repository.ensure_write_connection"):
            prepare_contract_clauses(self.tree, self.version, requester=lambda text, units: spans)
        run = SimpleNamespace(pk=9, version_id=self.version.pk, version=self.version)
        return projection(run, self.tree, include_review=False)

    def test_block_contains_every_clause_it_holds_and_order_stays_on_the_clause_nodes(self):
        box = dict(bbox=[10, 10, 500, 500], page_number=1, source_chunk_id="block:7")
        scope, nodes, edges = self.projected_with_blocks(
            [dict(chunk_id="a", text=TEXT, **box)], SPANS
        )
        block = scope["key"] + ":layout-block:1:block:7"
        self.assertEqual(
            sum(
                e["type"] == "CONTAINS" and e["from_key"] == block and ":clause:" in e["to_key"]
                for e in edges
            ),
            4,
        )
        self.assertEqual(
            sorted(n["ordinal"] for n in nodes if n.get("category") == "contract_clause"),
            [0, 1, 2, 3],
        )
        self.assertNotIn("NEXT_CLAUSE", {e["type"] for e in edges})

    def test_stale_clauses_are_not_projected(self):
        self.prepare()
        self.tree["contract_clauses"]["source_fingerprint"] = "old"
        run = SimpleNamespace(pk=9, version_id=self.version.pk, version=self.version)
        _, nodes, _ = projection(run, self.tree, include_review=False)
        self.assertFalse(any(n.get("category") == "contract_clause" for n in nodes))


class MarkCommonNamesTests(SimpleTestCase):
    def test_a_reviewed_place_never_links_clauses_but_a_reviewed_value_does(self):
        from ai.ai_extract.services.contract_clause_service import mark_common_names

        clauses = [dict(source_ids=[f"s{i}"]) for i in range(4)]
        entities = [
            dict(name=name, label=label, source_id=source, reviewed=True)
            for name, label in (("Việt Nam", "tên địa danh"), ("1,000,000 USD", "số tiền"))
            for source in ("s0", "s1")
        ]
        mark_common_names(dict(knowledge_graph=dict(entities=entities), contract_clauses=dict(clauses=clauses)))
        self.assertEqual([e["common_name"] for e in entities], [True, True, False, False])
