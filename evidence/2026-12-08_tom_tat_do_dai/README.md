# Thời gian tóm tắt và độ dài tối đa (08/12/2026)

Gọi thẳng `ai.ai_summary.services.summary_service.summarize(text, None, force=True)` trên commit c66600a, không dùng cache, với Qwen3-8B-AWQ thật trên Kaggle (max_model_len 32768) qua ngrok. Cấu hình như hệ thống: SUMMARY_CHUNK_CHARS 35.000, 4 lượt song song, SUMMARY_LLM_TIMEOUT 180 giây, SUMMARY_MAX_TOKENS 1.500. Hợp đồng do `run_len.py` sinh: hợp đồng dịch vụ CNTT, mỗi điều có số tiền, ngày, mức phạt riêng. Trước mỗi lần đo, script chờ máy chủ vLLM không còn yêu cầu đang chạy hoặc đang chờ (đọc /metrics). Do công cụ AI hỗ trợ lập trình chạy theo yêu cầu của Hùng; Hùng chưa chạy lại để xác nhận.

## Thời gian (report_timing.json, mỗi độ dài 3 lần)

| Ký tự | Lượt | Trung bình (min–max) |
|---|---|---|
| 5.676 | 1 | 33,3 s (32,8–34,0) |
| 10.140 | 1 | 69,7 s (69,7–69,8) |
| 20.570 | 1 | 77,7 s (77,4–78,2) |
| 35.470 | 2 | 143,2 s (142,7–144,2) |
| 40.683 | 2 | 159,2 s (156,9–163,3) |
| 50.370 / 60.041 / 80.233 | – | lỗi ReadTimeout ở 180 s |

## Độ dài lớn hơn

- `report_base.json` (không chờ máy chủ rảnh): 40.683 ký tự đạt sau 169,7 s; 60.041, 80.233, 100.536, 130.616, 190.026 ký tự đều lỗi ReadTimeout.
- `report_t600.json` (SUMMARY_LLM_TIMEOUT=600, chỉ để thử): 50.370 và 80.233 ký tự vẫn lỗi vì mô hình viết hết 1.500 token mà chưa xong JSON (304 s, 435 s); 130.616 ký tự lỗi HTTP 503 từ máy chủ sau 605 s. Tăng thời gian chờ không đủ để tóm tắt được hợp đồng dài.

Quyết định 09/12/2026 (Hùng): không sửa cách chia lượt; hệ thống tóm tắt ổn định với hợp đồng đến khoảng 40.000 ký tự.
