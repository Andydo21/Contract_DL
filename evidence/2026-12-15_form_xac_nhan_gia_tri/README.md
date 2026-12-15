# Form tải lên: đọc giá trị và thời hạn rồi để người dùng xác nhận (15/12/2026)

Code chưa commit, chạy trên Docker (riskdl_web, PostgreSQL). Claude chạy; sinh viên chưa chạy lại.

## Thay đổi
- Form tải hợp đồng có lại ba ô: giá trị, ngày bắt đầu, ngày kết thúc. Chọn file hoặc dán văn bản xong, hệ thống đọc bằng quy tắc (không gọi mô hình), điền sẵn vào các ô và hiện câu gốc ("Đọc từ: …") hoặc "Không thấy trong văn bản".
- Ô người dùng đã gõ không bị ghi đè khi chọn file khác; ô do máy điền thì được điền lại.
- Form gửi `fields_checked=1`: server lưu đúng giá trị người dùng xác nhận, ô để trống thì để trống. Client khác (API) vẫn được đọc từ văn bản như trước.
- Hợp đồng lao động không lấy lương làm giá trị hợp đồng (từ 14/12).
- Tải phiên bản mới chưa đổi: vẫn tự cập nhật giá trị và thời hạn văn bản mới ghi.

## Kết quả
- Unit test trên PostgreSQL: `ai.ai_summary contract.contracts ai.ai_extract.tests.test_summary_job test_summary_lab test_summary_limits`: 310 ca, 1 trượt (ca đã biết 'qwen' != 'gemini', trượt cả ở c66600a), 1 bỏ qua.
- Trình duyệt (Playwright + Edge, tài khoản thử trong công ty "Công ty A (cũ 14/12)", mật khẩu ngẫu nhiên đã xóa, tài khoản đã khóa): `thu_form_xac_nhan.py` 10/10 kiểm tra đạt. Ảnh: `1_pdf_dien_san.png`, `2_dan_van_ban_lao_dong.png`, `3_tieng_anh.png`.

## Dòng nhắc khi thông tin lưu trên hợp đồng lệch với văn bản (thêm cùng ngày)
- Tab Tóm tắt của phiên bản mới nhất so giá trị, ngày bắt đầu, ngày kết thúc lưu trên hợp đồng với những gì bản tóm tắt đọc từ văn bản (giá trị đã qua kiểm chứng, ngày ở mục Ngày quan trọng). Khác nhau thì hiện "Thông tin lưu trên hợp đồng khác với văn bản" kèm hai giá trị; chỉ nhắc, không tự sửa. Một bên trống thì không tính là lệch. Bản tóm tắt cũ ("Văn bản đã đổi") và phiên bản cũ không so.
- Unit test `ai.ai_extract.tests.test_summary_mismatch`: 4/4. Cả bộ (thêm test này): 314 ca, 1 trượt đã biết ('qwen' != 'gemini'), 1 bỏ qua.
- Trình duyệt `thu_dong_nhac.py` trên HD-2026-099 của "Công ty A (cũ 14/12)": 6/6 (không lệch thì không nhắc; sửa tay 150.000.000 và 31/12/2026 thì nhắc cả hai; tiếng Anh; sửa lại cho khớp thì hết nhắc; không lỗi JavaScript). Ảnh `4_dong_nhac_lech.png`. Hợp đồng đã được sửa về 180.000.000 / 30/06/2027 sau khi thử.

## Form xác nhận khi tải phiên bản mới (thêm cùng ngày)
- Màn chi tiết, nút "Tải phiên bản mới": khung "Giá trị và thời hạn" điền sẵn thông tin đang lưu trên hợp đồng. Chọn file hoặc dán văn bản thì đọc bằng quy tắc và ghi chú từng ô: "Khớp với văn bản mới.", "Văn bản mới ghi: X (đang lưu: Y). Đọc từ: “…”" hoặc "Văn bản mới không ghi; đang giữ thông tin lưu trên hợp đồng." Máy chủ lưu đúng những gì người quản lý xác nhận (fields_checked=1), từ chối ngày kết thúc trước ngày bắt đầu trước khi tạo phiên bản, và ghi lịch sử "Sửa thông tin" (xác nhận khi tải vN) chỉ khi có thay đổi.
- Sau khi tải, trang cập nhật giá trị, thời hạn và dữ liệu cho hộp thoại Sửa/form phiên bản kế tiếp mà không cần tải lại (lần chạy đầu 6/8 vì phần này chưa có; đã sửa trong contract_detail.js).
- Unit test (thêm 3 ca phiên bản mới trong test_contract_crud): cả bộ 317 ca, 1 trượt đã biết ('qwen' != 'gemini'), 1 bỏ qua.
- Trình duyệt `thu_phien_ban_moi.py` trên HD-2026-099 của "Công ty A (cũ 14/12)": 9/9 (form mở với 180.000.000 / 30/06/2027; PDF mới đọc ra 250.000.000 và 31/12/2027; người dùng sửa thành 240.000.000 rồi lưu; trang hiện 240.000.000 và 31/12/2027 ngay; lịch sử có dòng Sửa thông tin; dán văn bản không ghi giá trị thì giữ thông tin đang lưu; không lỗi JavaScript). Ảnh `5_phien_ban_moi.png`. Sau lần chạy, hợp đồng ở v3 với 240.000.000 / 01/01/2026 – 31/12/2027. Tài khoản thử đã khóa, seed.json đã xóa.

## Bỏ tùy chọn góc nhìn của bản tóm tắt (thêm cùng ngày)
- Tab Tóm tắt và trang Summary Lab không còn ô "Góc nhìn" (Chung / Người lao động / HR / quản lý). Bản tóm tắt chỉ còn cách trình bày chung trước đây; vẫn chọn được độ dài và giải thích thuật ngữ. Máy chủ không còn nhận tham số `perspective` (client cũ gửi lên thì bị bỏ qua); file Word không còn ghi góc nhìn.
- Unit test (đã sửa các ca dùng góc nhìn sang dùng độ dài): cả bộ 317 ca, 1 trượt đã biết ('qwen' != 'gemini'), 1 bỏ qua.
- Trình duyệt `thu_bo_goc_nhin.py` trên HD-2026-099 phiên bản 1 của "Công ty A (cũ 14/12)": 6/6 (chỉ còn ô Độ dài; bản đã lưu vẫn hiện; đổi sang "Ngắn" dựng lại từ phân tích đã có, không gửi góc nhìn, không lưu đè; không lỗi JavaScript). Ảnh `6_bo_goc_nhin.png`. Tài khoản thử đã khóa lại, seed.json đã xóa.
