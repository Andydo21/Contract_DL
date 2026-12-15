# Test case chức năng phần của Hùng trên bản cuối (15/12/2026)

- **Bản được kiểm:** nhánh dodangan, commit 1c37243 cùng bản sửa form phiên bản mới (`frontend/contracts/js/contract_detail.js`, `?v=2.17.0`). Bản sửa được commit cùng thư mục này.
- **Người chạy:** Claude chạy theo yêu cầu của Hùng. Hùng chưa chạy lại để xác nhận.

## Môi trường

- Docker trên máy của Hùng: riskdl_web, riskdl_summary_worker, riskdl_ai, PostgreSQL thật.
- Mô hình Qwen3-8B-AWQ thật qua vLLM. Địa chỉ máy chủ không ghi ở đây.
- Runtime trích xuất trên máy (cổng 8010, `start-a3-inference.ps1`, mô hình gliner2-multi-v1) bật suốt lần chạy, nên trích xuất chạy thật.
- Trình duyệt Edge điều khiển bằng Playwright. Không giả lập API.
- Đã sao lưu cơ sở dữ liệu trước khi chạy: `runtime/db_backup/truoc_e2e_20261215.dump` (không đưa lên git).
- Tài khoản thử (ui_quanli, ui_thanhvien, ui_quanli_b, ui_tc_khoa):
  - mỗi lần chạy, tài khoản được chuyển vào các công ty "UI Test …" tạo mới, với mật khẩu ngẫu nhiên;
  - chạy xong thì trả về công ty cũ (`truoc_seed.json`), đặt mật khẩu ngẫu nhiên không ai biết và khóa lại;
  - seed.json đã xóa;
  - quanli01 không bị đụng tới.

## Kết quả (TEST_CASES_HUNG.md, tc_summary.json)

| Nhóm | Số test case | Đạt |
|---|---|---|
| Xác thực và phân quyền | 12 | 12 |
| Quản lý hợp đồng | 22 | 22 |
| Tóm tắt hợp đồng | 20 | 20 |
| Tổng | 54 | 54 |

| Phần | Script | Lần chạy | Đạt |
|---|---|---|---|
| Các ca API không cần mô hình | `tc_phase_a.py` | chạy đầy đủ (`chay_tat_ca.sh`) | 18/18 |
| Mô hình tắt (TC-TT-12a) | `tc_offline.py` + `doi_url_mo_hinh.py` | chạy đầy đủ | đạt |
| Các ca cần mô hình | `tc_online.py` | chạy đầy đủ | 6/6 |
| Giao diện chính | `ui_e2e_v4.py` | chạy lại (`chay_lai_ui.sh`) | 85/85 kiểm tra |
| Giao diện bổ sung | `ui_extra_v4.py` | chạy đầy đủ | 22/23 kiểm tra; kiểm tra còn lại do TC-TT-16 chạy tay |
| Ca mới: form xác nhận, dòng nhắc lệch | `tc_moi.py` | chạy đầy đủ | 18/18 kiểm tra |
| Kiểm tra API | `extra_checks.py` | chạy đầy đủ | 16/16 |
| TC-TT-16 chạy tay | `tt16_dung_web.py` (`chay_tt16_dung_web.sh`) | riêng | 8/8 kiểm tra |

- Log của lần chạy đầy đủ nằm trong `chay_day_du/`, được 50/54 test case. Bốn ca không đạt là do script hoặc tình huống không tạo được, xem mục dưới.
- Unit test trên cùng bản: `unit_test.log`, gồm ai.ai_summary, contract.contracts, ai.ai_extract.
  - Kết quả: 1.089 ca; 1 ca không đạt đã biết (mong đợi gemini, nhận qwen); 3 lỗi ở `ai/ai_extract/tests/test_page_pipeline.py` vì `infer_relations` đã bị xóa ở 82f5d4e (phần của An).
  - Hai gói của Hùng chạy riêng: contract.contracts 118/118 (`unit_contract.contracts.log`); ai.ai_summary 110 ca, 109 đạt, 1 bỏ qua vì image chưa cài Tesseract (`unit_ai.ai_summary.log`).

## Lỗi tìm thấy và đã sửa: TC-HD-22

- **Lỗi:** máy chủ từ chối phiên bản mới (ví dụ ngày kết thúc trước ngày bắt đầu) thì form đóng lại. Mở lại form thì file vẫn đang chọn, nhưng ba ô giá trị và thời hạn trở về thông tin đang lưu, và văn bản không được đọc lại. Bấm lưu luôn thì mất giá trị vừa sửa.
- **Bằng chứng trước khi sửa:** `truoc_sua_loi_hd22/moi_truoc_sua.log`, 17/18.
- **Cách sửa:**
  - bị từ chối thì form tự mở lại, giữ đúng những gì người dùng để lại;
  - tải lên thành công thì xóa sạch form;
  - mỗi lần mở form, file hoặc văn bản còn trong form được đọc lại.

## Sửa script trong lần chạy (không sửa kết quả)

- **2.3 Sửa thông tin:** script chờ nhãn trích xuất cuối cùng tối đa 60 giây. Khi runtime trích xuất bật, trích xuất chạy thật nên lâu hơn. Ngoài ra, job trích xuất của hợp đồng trong 2.3 bị lỗi `WorkflowBusyError` (xem mục Ghi cho An), nên nhãn dừng ở "Chưa trích xuất.". Script nay chờ tới 7 phút và nhận cả nhãn này, vì kiểm tra của 2.3 chỉ cần một nhãn đã dừng.
- **"lỗi 1: text trích xuất đã có":** chờ tới 7 phút cho văn bản trích xuất.
- **2.5 (4b) giới hạn 10 lượt/phút:** giới hạn đếm theo phút đồng hồ. 14 lượt có thể rơi vào hai phút, phút nào cũng chưa quá 10. Script nay gửi tới 22 lượt.
- **Kiểm tra "mô hình thật, không cache" ở 2.5f:** script tìm chữ "cache", mà giao diện ghi "bộ nhớ đệm". Nay tìm cả hai. Lần chạy đầy đủ không có kết quả nào lấy từ bộ nhớ đệm.
- Lần chạy giao diện chính trước khi sửa phần chờ của 2.3 được 77/78 (`ui_lan_truoc/`).

## TC-TT-16: văn bản trích xuất đến giữa lúc đang tóm tắt

- **Không tạo được tự động.** Bản tóm tắt luôn xong trước văn bản trích xuất:
  - hợp đồng ngắn: tóm tắt xong khi chưa có văn bản (51,8 giây trong `chay_day_du/extra.log`);
  - thử với hợp đồng 40.000 ký tự: trích xuất cũng lâu hơn (215 giây so với 28,5 giây tóm tắt).
- **Chạy tay** (`tt16_dung_web.py`), giữ lượt tóm tắt lại:
  1. Tạm dừng riskdl_ai rồi tải hợp đồng lên.
  2. Thành viên bấm tóm tắt; lượt chạy chuyển sang "running".
  3. Tạm dừng riskdl_web, giữ lượt đang chờ mô hình.
  4. Cho riskdl_ai chạy. Trích xuất xong và lưu văn bản sau 53 giây.
  5. Cho riskdl_web chạy tiếp.
- **Kết quả:** 8/8 kiểm tra.
  - Lượt bị giữ trả về bình thường.
  - Bản tóm tắt đọc từ file, mô hình chạy thật.
  - Nhãn "Đã có tóm tắt", không bị coi là cũ.
- `build_tc.py` lấy kết quả này cho đúng một kiểm tra mà lần chạy tự động không tới được. Ghi chú nằm trong code.

## TC-TT-15: hợp đồng khoảng 40.000 ký tự

- Lần chạy đầy đủ: 179 giây tính từ lúc bấm, 2 lượt gọi mô hình, không mục nào chưa đọc, đúng giá trị 2.400.000.000.
- Một lần chạy trước trong ngày, chưa sửa form, mất 200 giây. Mốc 3 phút sát giới hạn, phụ thuộc tải máy chủ mô hình.

## Ghi cho An (phần trích xuất, không sửa ở đây)

- Hai hợp đồng tải lên liền nhau: job của hợp đồng sau bị đánh lỗi `WorkflowBusyError: AI Extract is processing extraction…`, không chờ tới lượt.
- Job lỗi trước khi tạo lượt chạy thì trang chi tiết vẫn ghi "Chưa trích xuất.", không báo lỗi.
- Job phân tích rủi ro sau trích xuất báo "Qwen chưa phân tích được hợp đồng" ở các hợp đồng thử.
- Lỗi HTTP 400 ở `/api/contracts/<id>/workflow/status/` trong log là của phần quy trình duyệt.

## Thay đổi kịch bản so với đợt 08/12, để theo kịp code

- **Bỏ góc nhìn tóm tắt:**
  - TC-TT-04 thành "Đổi độ dài";
  - các kịch bản dùng độ dài thay cho góc nhìn;
  - file Word được kiểm tra có ghi "bản ngắn" và không còn chữ "góc nhìn".
- **Form tải lên đọc giá trị và thời hạn:** script chờ bước đọc xong rồi mới gửi.
- **Trang chi tiết mới:**
  - bấm thẻ mở thẳng trang chi tiết;
  - nút tải file gốc là biểu tượng;
  - khung tài liệu ẩn mặc định.
- **File trên 25 MB:** bị từ chối ngay lúc tải lên (400), không tạo hợp đồng (TC-TT-14).
- **TC-TT-15:** dùng hợp đồng khoảng 40.000 ký tự thay cho 190.000.
- **Thêm TC-HD-21, TC-HD-22, TC-TT-19** cho form xác nhận và dòng nhắc lệch giá trị.
- **Ảnh Hình 4.46 của báo cáo:** `chup_h446.py` chụp tab Tóm tắt của HD-2026-090 sau lần chạy giao diện chính. Ảnh nằm ở `shots_v4/h446.png`. Script có chọn bản ngắn và giải thích thuật ngữ, nhưng ảnh lưu vẫn ở bản chi tiết, nên chú thích trong báo cáo ghi "bản chi tiết, phần đầu".
