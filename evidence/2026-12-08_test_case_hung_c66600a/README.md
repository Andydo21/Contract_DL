# Chạy lại 39 test case của Quản lý hợp đồng và Tóm tắt hợp đồng trên commit c66600a (08/12/2026)

Bộ test case và script giống đợt 04/12 (`evidence/2026-12-04_test_case_hung/`). Lần này chạy trên commit nghiệm thu c66600a, bằng Docker trên máy của Hùng: PostgreSQL thật, Qwen3-8B-AWQ thật trên Kaggle (max_model_len 32768), Edge điều khiển bằng Playwright, không giả lập API. Tài khoản thử thuộc các công ty "UI Test" tạo riêng, đã khóa sau khi chạy; file mật khẩu đã xóa. Do công cụ AI hỗ trợ lập trình chạy theo yêu cầu của Hùng; Hùng chưa chạy lại để xác nhận.

| Nhóm | Số test case | Đạt |
|---|---|---|
| Quản lý hợp đồng | 20 | 20 |
| Tóm tắt hợp đồng | 19 | 18 |
| Tổng | 39 | 38 |

(12 ca Xác thực và phân quyền cũng chạy, 12/12 đạt, nhưng thuộc phần của An.)

## TC-TT-15 sửa lại (09/12/2026)

Theo quyết định của Hùng sau khi đo độ dài (evidence/2026-12-08_tom_tat_do_dai/), hợp đồng 190.000 ký tự của TC-TT-15 được thay bằng hợp đồng khoảng 40.000 ký tự, giới hạn tóm tắt trong 3 phút trên Kaggle. Ca này không chạy lại trên trình duyệt: kết quả lấy từ lần chạy giao diện ngày 08/12 (hợp đồng có điều khoản dài) và 4 lần gọi pipeline với hợp đồng 40.683 ký tự (đạt cả 4, lâu nhất 170 giây). `ghi_tc_tt15.py` ghi lại dòng này vào bảng. Phần dưới mô tả lần chạy ban đầu.

## Hai ca không đạt (lần chạy ban đầu)

**TC-TT-15 Hợp đồng dài** – lỗi thật của phần tóm tắt.
- HD-2026-202 (khoảng 190.000 ký tự): từ commit aeec61f mỗi lượt gửi tối đa 35.000 ký tự, và 4 lượt được gửi cùng lúc lên một máy chủ mô hình. Mỗi lượt chạy quá 180 giây (SUMMARY_LLM_TIMEOUT) nên bị `ReadTimeout`; sau 324 giây bản tóm tắt báo lỗi. Màn hình còn báo sai nguyên nhân ("chưa kết nối được"). Đợt đo 05/12 chỉ dùng hợp đồng đến khoảng 40.000 ký tự (tối đa 2 lượt) nên chưa thấy.
- HD-2026-201 (điều khoản dài): đọc đủ, không cảnh báo, nhưng nay chỉ 1 lượt; kiểm tra cũ đòi "nhiều hơn 1 lượt" (theo cách chia 9.000 ký tự) nên trượt. Đây là kỳ vọng cũ của test case, không phải lỗi.

**TC-TT-16 Văn bản trích xuất đến giữa lúc đang tóm tắt** – do môi trường. Trích xuất (phần của An) không chạy được trên máy này: thiếu GPU runtime (GLiNER, Surya), các lần trích xuất lỗi `RuntimeError` ở bước whole_document_entities, nên không có văn bản trích xuất nào được lưu. Ca này cần môi trường chạy được trích xuất.

## Khác với đợt 04/12

- TC-TT-12a (mô hình tắt): Kaggle đang bật, nên mô hình tắt được mô phỏng bằng cách tạm trỏ SUMMARY_LLM_URL của web và worker sang một đường dẫn không tồn tại trên cùng máy chủ (trả 404), rồi trả lại địa chỉ đúng cho TC-TT-12b. Thông báo lỗi nay là "summary model request failed: HTTP 404", không còn lộ địa chỉ máy chủ.
- Kịch bản giao diện chạy hai lần. Lần 1 (thư mục `lan1/`, đã xóa ngày 15/12/2026 vì không dùng cho số liệu nào) chung công ty với các ca API nên các kiểm tra đếm "3 hợp đồng / 4 hợp đồng" của TC-HD-10 và TC-HD-15 trượt (công ty có thêm HD-TC-OFF…). Lần 2 chạy trong công ty thử mới chỉ có HD-2026-095 và HD-2026-081 như đợt 04/12: 84/85, chỉ còn kiểm tra của TC-TT-16 trượt.
- Fabric không bật (thiếu image chaincode); 39 ca không dùng Fabric.
- Trước khi chạy đã sao lưu cơ sở dữ liệu và áp dụng hai migration mới của c66600a (ai_extract 0015, contracts 0024, chỉ thêm cột).

## File

`TEST_CASES_HUNG.md`, `tc_summary.json` (bảng test case), `results_*.json`, `e2e.log` (lần 2), `extra.log`, `checks.log`, các script `tc_*.py`, `ui_*.py`, `extra_checks.py`, `build_tc.py`. Địa chỉ máy chủ mô hình đã che.
