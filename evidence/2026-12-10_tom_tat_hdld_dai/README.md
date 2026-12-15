# Tóm tắt 8 hợp đồng lao động dài: giá trị hợp đồng và thời gian (10/12/2026)

**Ai chạy:** công cụ AI hỗ trợ lập trình chạy theo yêu cầu của Hùng. Hùng chưa chạy lại để xác nhận.

**Máy chủ mô hình:** Qwen3-8B-AWQ, vLLM 0.32.0 trên Colab, 1 GPU T4, qua ngrok. Đây là bản dự phòng cho Kaggle, theo `ai/ai_summary/tools/colab_notebook.ipynb`. Mọi lần chạy dưới đây dùng cùng máy chủ này.

**Dữ liệu:** 8 hợp đồng lao động tự soạn, mã TEST-HDLD-01..08. File gốc nằm trong `Hop_dong_lao_dong_dai/` (4 DOCX, 4 PDF), dài 16.667–17.604 ký tự sau khi đọc file.

**Cách chạy:** script `run_summaries.py` gọi `SummarizeService().summarize_version(version, force=True)` với góc nhìn mặc định. Mỗi hợp đồng chạy một lần. Thời gian tính cả bước đọc file và lưu kết quả.

**Code:** nhánh `feature/ui-tach-danh-sach`, các thay đổi ngày 10/12 chưa commit lúc đo. Commit chứa chúng: [MISSING: commit, Hùng điền sau khi commit].

## Ba phiên bản đã đo

| Phiên bản | Cách hỏi mô hình | File |
|---|---|---|
| v21 (trước khi sửa) | Một lượt gọi cho mọi mục | `batch_v21.log` (chỉ còn log thời gian; file kết quả bị ghi đè) |
| v22, lần 1 | Ba nhóm mục song song; lược đồ theo loại hợp đồng (lao động không có mục giá trị) | `batch_v22.log`, `results_v22.json` |
| v22, bản cuối | Bốn nhóm mục song song; mỗi trường chuỗi một câu ngắn (prompt) và tối đa 400 ký tự (lược đồ); câu trả lời bị cắt trong một chuỗi khoảng trắng được đóng lại và dùng | `batch_final.log`, `results_final.json` |

## Thời gian (giây)

| Hợp đồng | v21 | v22, lần 1 | v22, bản cuối |
|---|---|---|---|
| TEST-HDLD-01 (DOCX, 17.463 ký tự) | 97,3 | 84,8 | 75,6 |
| TEST-HDLD-02 (DOCX, 17.060) | 88,8 | 93,1 | 75,8 |
| TEST-HDLD-03 (DOCX, 16.931) | 74,8 | 79,0 | 69,4 |
| TEST-HDLD-04 (DOCX, 17.604) | 115,7 | 82,7 | 71,9 |
| TEST-HDLD-05 (PDF, 16.707) | 90,8 | 81,6 | 95,9 (*) |
| TEST-HDLD-06 (PDF, 16.667) | 107,8 | 82,3 | 70,1 |
| TEST-HDLD-07 (PDF, 17.420) | 92,6 | lỗi sau 491,5 (**) | 72,9 |
| TEST-HDLD-08 (PDF, 17.184) | 106,4 | 94,2 | 72,2 |
| **Trung bình** | **96,8** (8/8) | 85,4 (7/8 thành công) | **75,5** (8/8) |

(*) Mô hình chỉ viết khoảng trắng cho đến hết giới hạn token sau khi xong mục cuối của nhóm thông tin chung. Câu trả lời được đóng lại và dùng; dòng "summary model wrote only whitespace…" trong `batch_final.log`.

(**) Mô hình lặp mãi hai câu ở mục bảo hiểm cho đến hết 3.500 token; code khi đó còn gửi lại yêu cầu một lần nên mất gấp đôi. `diag_groups.py` cho thấy nhóm nào lặp.

## Kết quả của bản cuối (`results_final.json`)

- 8/8 hợp đồng có bản tóm tắt.
- Không bản nào có dòng "Giá trị hợp đồng".
- Mỗi bản nêu đúng 2 bên.
- Đủ các dòng Công việc, Lương, Thời hạn, Hiệu lực, Thời giờ làm việc, Bảo hiểm.
- 0 giá trị bị loại vì không khớp văn bản gốc.

Sau lần chạy này có thêm một bước xử lý sau khi mô hình trả lời: với hợp đồng lao động, mục phụ cấp, thưởng, trợ cấp bị xếp vào thanh toán được chuyển sang quyền lợi. Bước này không gọi mô hình nên không đổi thời gian.

## Ba nhóm so với bốn nhóm (`groups_3_vs_4.log`)

Đo bằng `timing_calls.py`, thêm một mã ngẫu nhiên vào prompt để máy chủ không dùng lại phần prompt đã đọc ở lần trước.

| Hợp đồng | Ba nhóm | Bốn nhóm |
|---|---|---|
| TEST-HDLD-07 | 83,7 s | 76,2 s |
| TEST-HDLD-04 | 89,8 s | 71,8 s |

Thời gian một lần chạy gần bằng thời gian của nhóm dài nhất. Với ba nhóm, nhóm phạt, chấm dứt và điểm cần lưu ý viết 683–776 token. Với bốn nhóm, nhóm dài nhất viết khoảng 430–490 token.

## Chất lượng trên các bộ cũ, chạy lại với code cuối

Chạy sau khi khởi động lại container, cùng máy chủ Colab. Script là bản chép của `evidence/2026-12-05_tom_tat_goi_35000/run_cmp.py` và `run_xref.py`, chỉ đổi đường dẫn để chạy trong container: `run_cmp_app.py`, `run_xref_app.py`.

| Bộ | 05/12/2026 (một lượt gọi, Kaggle) | 10/12/2026 (bốn nhóm, Colab) | File |
|---|---|---|---|
| 9 hợp đồng mẫu (`eval_cases.json`) | 76/76 | 76/76 | `golden_9_final.log`, `golden_9_final.json` |
| 2 hợp đồng có điều khoản dẫn chiếu nhau | 28/31 | 30/31 | `xref_final.log`, `xref_final.json` |

Ở bộ dẫn chiếu, hợp đồng nhà xưởng đạt 15/15 (lần 05/12 trượt "01/04/2026" hoặc "10/03/2026" và "theo quý"). Hợp đồng camera đạt 15/16: lần này trượt "24 tháng", còn lần 05/12 trượt "tạm ứng / hoàn trả".

Số giá trị bị loại vì không khớp nguồn ở bộ 9 mẫu tăng từ 13 lên 25. Phần lớn là mục chấm dứt được điền bằng điều khoản không nói về chấm dứt, hoặc mục rủi ro lặp lại điều đã liệt kê ở nhóm khác: mỗi nhóm không thấy câu trả lời của nhóm khác. Bước kiểm chứng đã loại hết các mục này nên bản tóm tắt hiển thị không có chúng. Lần chạy đầu với bốn nhóm, trước khi thêm bước chuyển phụ cấp, đạt 75/76: ca `lao_dong` xếp phụ cấp ăn trưa vào thanh toán.

Thời gian ở bảng trên không so sánh được giữa hai cột vì máy chủ khác nhau (Kaggle 2 GPU T4, Colab 1 GPU T4).

## Kiểm thử chức năng trên trình duyệt (`ui/`)

Playwright với Edge, tài khoản thử `ui_quanli` trong công ty "UI Test"; mật khẩu lấy từ biến môi trường `UI_PW`, không lưu ở đây.

- **`ui_check_summary.py`:** đạt 15/15 kiểm tra trên TEST-HDLD-05 (hợp đồng lao động) và HD-2026-081 (hợp đồng mua bán). Các kiểm tra:
  - nhãn "Đang tóm tắt… Ns" và nút Hủy tóm tắt khi đang chạy;
  - nhãn "Đã có tóm tắt" khi xong;
  - hợp đồng lao động không có dòng giá trị, có Lương, Công việc, Bảo hiểm, đúng 2 bên;
  - hợp đồng mua bán có giá trị và không có các mục lao động;
  - nhãn tiếng Việt trong danh sách giá trị bị loại;
  - file Word tải được và không có giá trị hợp đồng ở hợp đồng lao động;
  - không có lỗi JavaScript.
- **`cancel_ui.py`:** chạy trên TEST-HDLD-06 (giao diện tiếng Việt) và TEST-HDLD-07 (tiếng Anh). Bấm "Tóm tắt lại", sau 4 giây bấm "Hủy tóm tắt". Kết quả ở cả hai lần:
  - máy chủ ghi trạng thái `cancelled`;
  - bản tóm tắt trước vẫn hiển thị, kèm thông báo đã hủy;
  - nút chạy bật lại;
  - không có lỗi JavaScript.
- **Kết quả chi tiết:** `ui_final.log`, ảnh `*.png`, file Word `*.docx`.

Lần chạy này phát hiện câu tiếng Anh "1 values have low confidence"; đã sửa trong `frontend/common/js/i18n_en.js` sau lần chạy.

## Đã thử nhưng không giữ

- **Gửi trước một yêu cầu 1 token** để máy chủ đọc hợp đồng một lần: riêng yêu cầu đó mất 24,7 s, tổng thời gian dài hơn.
- **JSON viết trên một dòng:** mất nội dung hoặc lặp (thử trên TEST-HDLD-04 và 08).
