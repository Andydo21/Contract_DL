# Kích thước gói của bản tóm tắt: 9.000 → 35.000 ký tự (05/12/2026)

Qwen3-8B-AWQ thật trên Kaggle (máy chủ tóm tắt, max_model_len 32768), gọi thẳng pipeline `ai.ai_summary.services.summary_service.summarize(..., force=True)`, không dùng cache.

## Bộ 9 hợp đồng mẫu (ai/ai_summary/tools/eval_cases.json, 76 kiểm tra)

| SUMMARY_CHUNK_CHARS | Hai mẫu dài (~40.000 ký tự) | Kết quả | File |
|---|---|---|---|
| 9.000 (cũ) | 5 gói | 76/76 | report_c9000.json |
| 30.000 | 2 gói | 76/76 | report_c30000.json |
| 35.000 (mới) | 2 gói | 76/76 | report_c35000.json |
| 45.000 | 1 gói | 74/76 (2 ca trượt là kiểm tra "chia ≥ 2 gói", nội dung đạt hết) | report_c45000.json |

## Hai hợp đồng có tham chiếu chéo (xref_cases.py, ~12.000 ký tự, mỗi điều khoản khác nhau)

| SUMMARY_CHUNK_CHARS | Gói | Lần 1 | Lần 2 | Giá trị bị loại vì không khớp nguồn |
|---|---|---|---|---|
| 9.000 | 2 | 25/31 | 25/31 | 11 và 14 |
| 35.000 | 1 | 28/31 | 28/31 | 1 và 1 |

Với 9.000: mất thời hạn bảo hành 24 tháng; mục Phạt vi phạm của hợp đồng thuê lẫn điều khoản sửa chữa, khấu trừ đặt cọc; mục Chấm dứt lẫn điều khoản bảo mật và thiếu ý mất tiền đặt cọc.
Lỗi chung của cả hai mức: "Hiệu lực" lấy ngày bàn giao 01/04/2026 thay vì ngày ký 10/03/2026; kiểm tra "theo quý" sai do văn bản ghi "mỗi quý"; mục Chấm dứt của hợp đồng camera không nêu việc hoàn trả tạm ứng.

Lệnh: `SUMMARY_CHUNK_CHARS=<n> python run_cmp.py <nhãn>` và `python run_xref.py <nhãn>` (đọc .env của repo lúc chạy, không lưu địa chỉ máy chủ).
