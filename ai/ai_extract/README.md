# ai_extract: trích xuất hợp đồng và hỏi đáp có trích dẫn

Module làm hai việc: đọc một file thành dữ liệu có cấu trúc (PostgreSQL, Neo4j, Qdrant), và cung cấp phần tìm kiếm
cùng lời gọi Qwen để trả lời câu hỏi kèm trích dẫn. Tóm tắt và phân tích rủi ro dùng lại hai phần này.

## Chạy ở đâu

| Tiến trình | Việc |
|---|---|
| `riskdl_web` (Django) | Trang web và API; không tự chạy model |
| `riskdl_ai` (cùng mã nguồn) | Chạy hàng đợi trích xuất, tìm kiếm, gọi Qwen |
| Runtime GPU, cổng 8010 (Windows, `inference_app.py`) | Surya, VietOCR, GLiNER2, Contractner, BGE-M3, reranker |
| Qwen (máy chủ vLLM riêng) | Duyệt thực thể, trả lời câu hỏi, rủi ro |

Runtime GPU nạp mã khi khởi động: sửa code OCR hoặc GLiNER xong phải bật lại nó.

## Luồng trích xuất

```
upload
  -> bulk_service.extract_after_upload        ghi một job vào hàng đợi
  -> bulk_service._run_staged_extract         riskdl_ai lấy job ra chạy
     1. OCR từng trang    LayoutExtractionService.extract_version
          A3ContractPipeline.extract -> layout_extractor.document_records -> PageExtractionSession.process_page
     2. cả tài liệu       layout_service.finish_extraction_batch
          clauses         contract_clause_service      tách điều khoản
          analysis        layout_service.analyze_document
                            thực thể -> trùng tên -> Qwen duyệt -> cấp tiêu đề -> dẫn chiếu
          dense           contract_pipeline_service.LayoutExtractionService.index_dense      vector vào Qdrant
                          layout_service.build_related_passages      đoạn liên quan
          graph           document_graph_service.sync_graph          đồ thị vào Neo4j
          cross_links     layout_service.link_other_documents      nối với tài liệu khác
```

Mỗi bước ở phần 2 chạy cho mọi tài liệu của lô rồi mới sang bước sau, để mỗi model chỉ nạp vào GPU một lần.
Lỗi OCR một trang không làm dừng các trang khác, nhưng lần chạy đó không xuất đồ thị.

### Lần theo luồng trong code

Dưới mỗi lời gọi hàm có ghi chú `# [TÊN LUỒNG số] mô tả hàm`. Tìm `[TRÍCH XUẤT HỢP ĐỒNG` để thấy mọi bước.
Mỗi luồng có tên và số thứ tự riêng, bắt đầu từ 01. Chỗ nhiều luồng cùng đi qua thì mỗi luồng một dòng:

```python
_run_item(job, item, index, contract, finished)
# [TRÍCH XUẤT HỢP ĐỒNG 12] chọn việc theo loại job: trích xuất, rủi ro, tóm tắt
# [PHÂN TÍCH RỦI RO 08] chọn việc theo loại job: trích xuất, rủi ro, tóm tắt
```

## Luồng hỏi đáp

```
câu hỏi
  -> legal_ai/knowledge_search_service.search_knowledge
     tách câu hỏi      plan_retrieval_questions
     tìm ứng viên      từ khoá (BM25) + vector (HybridBackend.dense_knowledge)
     xếp lại           HybridBackend.rerank
     mở rộng           expand_retrieval_context    đoạn cha, dẫn chiếu, quan hệ trong đồ thị
     trả lời           request_qwen("contract_qa")
     kiểm tra          render_cited_claims         bỏ ý không có trích dẫn khớp nguồn
```

`retrieve_hybrid` là bản của luồng này cho một hợp đồng (`legal_ai/contract_search_service.py` gọi nó).

## File nào làm gì (`services/`)

| File | Việc |
|---|---|
| `bulk_service.py` | Hàng đợi job: thêm, chạy, huỷ |
| `contract_pipeline_service.py` | Điều khiển trích xuất một file; chỉ mục Qdrant; tìm kiếm; prompt, gọi Qwen và kiểm tra câu trả lời |
| `layout_extractor.py` | File -> bản ghi theo trang |
| `surya_inference_service.py` | Surya: bố cục và chữ của một trang |
| `ocr_service.py` | Xoay trang, nhận ngôn ngữ, VietOCR |
| `table_lines_service.py` | Dựng lưới ô của bảng |
| `office_parser.py` | Đọc DOCX, XLSX, PPTX |
| `document_structure_service.py` | Cây tiêu đề và các đoạn lá |
| `contract_clause_service.py` | Tách điều khoản |
| `gliner_entity_service.py` | Tìm thực thể và cụm dẫn chiếu |
| `gliner_identity_classifier.py` | Gộp hoặc tách các thực thể trùng tên |
| `entity_review_service.py` | Qwen duyệt thực thể: bỏ từ chung, ghi vai trò |
| `passage_reference_service.py` | Nối đoạn văn với điều khoản hoặc văn bản được nhắc tới |
| `document_graph_service.py` | Dựng node và cạnh, đọc lại đồ thị |
| `layout_service.py` | Thứ tự các bước của một lần chạy, trạng thái, xoá dữ liệu cũ |
| `summary_service.py` | Tóm tắt hợp đồng |
| `inference_service.py` | Các việc của máy GPU: chờ lượt GPU, đọc trang, đọc bảng, tạo vector, xếp hạng |
| `inference_runtime_service.py` | Nạp và giải phóng model, khoá GPU, ghi tiến độ |
| `ai_service_client.py` | `riskdl_web` gọi sang `riskdl_ai`, và phần `riskdl_ai` làm thay |

`repositories/` là nơi duy nhất đọc, ghi PostgreSQL và Neo4j. `views/` chỉ nhận yêu cầu và trả JSON hoặc HTML.
`inference_app.py` khởi động chương trình FastAPI của máy GPU, `inference_schemas.py` khai báo dữ liệu gửi lên các API đó.

## Quy tắc khi sửa

- Gọi hàm trực tiếp, truyền tham số rõ ràng; không cất dữ liệu tạm lên `self`.
- Không thêm regex hay danh sách từ khoá vào bước trích xuất; dùng model và tín hiệu bố cục.
- Không dùng lớp chữ có sẵn trong PDF; mọi trang đều đọc từ ảnh.

Chạy test: `docker exec riskdl_web python manage.py test ai.ai_extract --settings=config.sqlite_test_settings --noinput`
