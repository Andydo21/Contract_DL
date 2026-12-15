# Test case chức năng – phần Quản lý hợp đồng, Tóm tắt hợp đồng, Xác thực và phân quyền

Chạy ngày 08/12/2026 trên commit nghiệm thu c66600a bằng Docker, PostgreSQL và mô hình Qwen3-8B-AWQ thật trên Kaggle; trình duyệt Edge điều khiển bằng Playwright, không giả lập API. Tài khoản thử thuộc các công ty "UI Test" tạo riêng. Xem README.md.

| Nhóm | Số test case | Đạt |
|---|---|---|
| Xác thực và phân quyền | 12 | 12 |
| Quản lý hợp đồng | 20 | 20 |
| Tóm tắt hợp đồng | 19 | 18 |
| Tổng | 51 | 50 |

## Xác thực và phân quyền

| Mã | Tên test case | Các bước | Kết quả mong đợi | Kết quả thực tế | Trạng thái |
|---|---|---|---|---|---|
| TC-PQ-01 | Đăng nhập đúng tài khoản và mật khẩu | Mở /login/, nhập đúng tài khoản quản lý và mật khẩu, bấm Đăng nhập | Vào trang Danh sách hợp đồng | http://127.0.0.1:8000/ | PASS |
| TC-PQ-02 | Đăng nhập sai mật khẩu | Nhập đúng tài khoản, sai mật khẩu, bấm Đăng nhập | Ở lại trang đăng nhập, báo "Tài khoản hoặc mật khẩu không chính xác" | http://127.0.0.1:8000/login/ / True | PASS |
| TC-PQ-03 | Tài khoản bị khóa (is_active = False) không đăng nhập được | Đăng nhập bằng tài khoản đã bị khóa (is_active = False) với đúng mật khẩu | Ở lại trang đăng nhập, không tạo phiên | http://127.0.0.1:8000/login/ | PASS |
| TC-PQ-04 | Chưa đăng nhập: mở trang và gọi API | Chưa đăng nhập: mở trang chính; gọi GET /api/contracts/ | Trang chuyển về /login/; API trả 401 hoặc 403 | http://127.0.0.1:8000/login/?next=/ / API 401 | PASS |
| TC-PQ-05 | Lấy token API (đúng và sai mật khẩu) | POST /api/token/ với đúng mật khẩu, rồi với sai mật khẩu | Đúng: 200 kèm access token; sai: 401, không có token | đúng 200 ['token', 'user'], sai 401 {'error': 'Invalid credentials.'} | PASS |
| TC-PQ-06 | Đăng xuất | Đăng nhập, mở /logout/, mở lại trang chính | Phiên bị hủy; mở lại trang chính thì về /login/ | http://127.0.0.1:8000/login/?next=/ | PASS |
| TC-PQ-07 | Thành viên gọi thẳng API của quản lý | Đăng nhập bằng thành viên, gọi thẳng API sửa, xóa, tải phiên bản mới, xem thùng rác, khôi phục, xóa vĩnh viễn, tóm tắt lại | Sửa, xóa, tải phiên bản mới, thùng rác, khôi phục, xóa vĩnh viễn, tóm tắt lại: đều 403; hợp đồng không đổi | sửa thông tin 403, xóa 403, tải phiên bản mới 403, xem thùng rác 403, khôi phục 403, xóa vĩnh viễn 403, tóm tắt lại (force) 403 | PASS |
| TC-PQ-08 | Trang Summary Lab chỉ cho quản trị viên | Thành viên và quản lý thường mở /ai-extract/summary-lab/ | Thành viên và quản lý thường nhận 403 | thành viên 403, quản lý 403 | PASS |
| TC-PQ-09 | Quản lý công ty khác truy cập hợp đồng | Quản lý công ty B gọi API xem, xem bản tóm tắt, xuất Word, tóm tắt, sửa, xóa hợp đồng của công ty A | Mọi thao tác trả 403 hoặc 404, không lộ dữ liệu | xem 403, xem bản tóm tắt 404, xuất Word 404, tóm tắt 404, sửa 403, xóa 403 | PASS |
| TC-PQ-10 | Thành viên không thấy chức năng của quản lý | Thành viên mở danh sách, mở /?upload=1, mở chi tiết; gửi thẳng yêu cầu tạo hợp đồng | Không có nút Tải lên, Sửa, Xóa, Tải phiên bản mới, Tóm tắt lại; ?upload=1 không mở form; máy chủ trả 403 | 6/6 kiểm tra đạt | PASS |
| TC-PQ-11 | Mở trang hợp đồng của công ty khác | Quản lý công ty B mở trang chi tiết hợp đồng của công ty A | Trang báo không có quyền (HTTP 403), không lộ nội dung | 2/2 kiểm tra đạt | PASS |
| TC-PQ-12 | Không lộ địa chỉ máy chủ nội bộ | Xem nhãn lỗi trích xuất khi dịch vụ GPU tắt; quản lý gọi API tình trạng mô hình; quản lý thường mở Summary Lab | Không hiện địa chỉ host.docker hay cổng 8010; API tình trạng không trả địa chỉ server mô hình; Summary Lab trả 403 chứ không phải 500 | 3/3 kiểm tra đạt | PASS |

## Quản lý hợp đồng

| Mã | Tên test case | Các bước | Kết quả mong đợi | Kết quả thực tế | Trạng thái |
|---|---|---|---|---|---|
| TC-HD-01 | Thêm hợp đồng bằng nội dung dán vào (không có file) | Quản lý tạo hợp đồng chỉ bằng nội dung dán vào ô "Dán nội dung hợp đồng" | Tạo hợp đồng Nháp, phiên bản 1; nội dung được lưu thành file .txt | HTTP 200 / phiên bản: [{"id": 105, "version_number": 1, "change_summary": "Initial version", "created_at": "2026-12-08T13:21:16.539283+00:00", "file_hash": "680f828c50d917e8778a424a8 | PASS |
| TC-HD-02 | Mã hợp đồng dài 51 ký tự | Tạo hợp đồng với mã dài 51 ký tự | Báo lỗi 400, không tạo hợp đồng | 400 {'error': 'contract_code dài quá 50 ký tự.'} | PASS |
| TC-HD-03 | Thiếu tiêu đề | Tạo hợp đồng để trống tiêu đề | Báo lỗi 400, không tạo hợp đồng | 400 {'error': 'Cần nhập mã hợp đồng và tiêu đề.'} | PASS |
| TC-HD-04 | Giá trị hợp đồng âm | Tạo hợp đồng với giá trị -5 | Báo lỗi 400, không tạo hợp đồng | 400 {'error': 'Giá trị hợp đồng phải là số không âm.'} | PASS |
| TC-HD-05 | Cập nhật hợp đồng bằng phiên bản mới | Quản lý tải phiên bản mới (nội dung đổi giá trị lên 180.000.000) kèm mô tả thay đổi, mở Lịch sử | Tạo phiên bản 2 kèm mô tả thay đổi; lịch sử có dòng tải phiên bản mới | HTTP 200 / 2 phiên bản / lịch sử: {"history": [{"at": "2026-12-08T13:21:17.391553+00:00", "user": "ui_quanli", "label": "Thêm phiên bản", "detail": "v2", "changes": []}, {"at": "2026-12-08T13:21:16.545512+00:00", "user": "ui_quanli",  | PASS |
| TC-HD-06 | Phiên bản mới không có file lẫn nội dung | Gửi phiên bản mới không kèm file lẫn nội dung | Báo lỗi 400, không tạo phiên bản | 400 {'error': 'Either a file or text content is required for the new version.'} | PASS |
| TC-HD-07 | Thành viên sửa các bên của hợp đồng | Thành viên lưu Bên A (có MST) và Bên B, đọc lại; lưu một bên có vai trò "Bên Z" | Lưu được Bên A, Bên B; vai trò không hợp lệ bị từ chối 400 | lưu 200, đọc lại 2 bên, vai trò sai 400 | PASS |
| TC-HD-08 | Gắn tag với dữ liệu sai kiểu | Gửi tag_ids = "abc"; đọc danh sách tag | Báo lỗi 400; danh sách tag vẫn đọc được | 400 {'error': 'tag_ids phải là danh sách số.'} / GET tags 200 | PASS |
| TC-HD-09 | Tải tệp hợp đồng về (chỉ quản lý) | Quản lý bấm Download PDF; thành viên mở trang chi tiết và gọi thẳng API tải PDF | Quản lý tải được PDF; thành viên không thấy nút Download PDF, gọi thẳng API nhận 403 | quản lý 200 application/pdf; thành viên API 403, số nút 0 | PASS |
| TC-HD-10 | Thêm hợp đồng bằng file PDF | Quản lý mở hộp Tải hợp đồng, nhập mã, tiêu đề, loại, giá trị, ngày, chọn file PDF, bấm Tải lên | Hợp đồng mới đứng đầu danh sách, trạng thái Bản nháp, ô "Tóm tắt ngay" được chọn sẵn | 6/6 kiểm tra đạt | PASS |
| TC-HD-11 | Thêm hợp đồng thiếu cả file lẫn nội dung | Bấm Tải lên khi chưa chọn file và chưa dán nội dung | Báo lỗi, không tạo hợp đồng | 1/1 kiểm tra đạt | PASS |
| TC-HD-12 | Ngày kết thúc trước ngày bắt đầu | Nhập ngày bắt đầu 31/12/2026, ngày kết thúc 01/01/2026 | Báo "Ngày kết thúc…", không tạo hợp đồng | 1/1 kiểm tra đạt | PASS |
| TC-HD-13 | Mã hợp đồng trùng trong công ty | Tải lên với mã HD-2026-099 đã có | Báo lỗi mã trùng, số hợp đồng không đổi | 1/1 kiểm tra đạt | PASS |
| TC-HD-14 | Sai loại file | Chọn file .exe, hoặc file đổi đuôi .pdf nhưng nội dung không phải PDF | Báo lỗi, không tạo hợp đồng | 2/2 kiểm tra đạt | PASS |
| TC-HD-15 | Xem danh sách và tìm kiếm | Thành viên mở danh sách, gõ "099", gõ từ khóa không có, xóa từ khóa | Thẻ hiện mã, trạng thái, tiêu đề, giá trị, rủi ro, trạng thái tóm tắt; tìm ra 1/4; không có kết quả thì báo; xóa từ khóa hiện lại đủ | 6/6 kiểm tra đạt | PASS |
| TC-HD-16 | Xem chi tiết và lịch sử | Bấm thẻ, bấm Mở trang đầy đủ, mở tab Lịch sử; mở mã không tồn tại | Khung chi tiết có loại, thời hạn; trang đầy đủ có tab Tóm tắt đứng đầu; lịch sử có "Tạo hợp đồng"; mã không tồn tại trả 404 | 6/6 kiểm tra đạt | PASS |
| TC-HD-17 | Sửa thông tin hợp đồng | Quản lý bấm Sửa: lưu khi chưa đổi gì; để trống tiêu đề; bấm Gợi ý từ văn bản; sửa giá trị và ngày kết thúc rồi Lưu | Chưa đổi thì báo không có gì để lưu; trống tiêu đề bị chặn; gợi ý đọc từ PDF; lưu đúng 2 trường; lịch sử có giá trị trước → sau | 8/8 kiểm tra đạt | PASS |
| TC-HD-18 | Xóa hợp đồng và Hoàn tác | Bấm Xóa (thử Esc), bấm Xóa hợp đồng, bấm Hoàn tác, xóa lại, mở lại trang | Hộp xác nhận chọn sẵn Hủy; Esc không xóa; xóa xong có thông báo Hoàn tác; Hoàn tác khôi phục; mở hợp đồng đã xóa trả 404 | 8/8 kiểm tra đạt | PASS |
| TC-HD-19 | Xóa khi hợp đồng đang chờ trích xuất | Tải hợp đồng lên khi dịch vụ AI tạm dừng, bấm Xóa | Báo "… Hãy đợi xong rồi xóa." (409), hợp đồng vẫn còn | 3/3 kiểm tra đạt | PASS |
| TC-HD-20 | Thùng rác: xóa vĩnh viễn và khôi phục khi mã đã bị dùng | Tạo hợp đồng mới dùng lại mã của hợp đồng đã xóa; mở Thùng rác, bấm Xóa vĩnh viễn và nhập sai mã; bấm Khôi phục | Dùng lại được mã; ô xác nhận chỉ hiện khi bấm, sai mã thì không xóa; khôi phục yêu cầu mã mới (gợi ý HD-2026-099-KP) | 7/7 kiểm tra đạt | PASS |

## Tóm tắt hợp đồng

| Mã | Tên test case | Các bước | Kết quả mong đợi | Kết quả thực tế | Trạng thái |
|---|---|---|---|---|---|
| TC-TT-01 | Tóm tắt nền sau khi tải lên | Quản lý tải lên với ô "Tóm tắt ngay" được chọn; thành viên mở hợp đồng | Bản tóm tắt được tạo ở nền bằng Qwen3-8B-AWQ, không phải chờ | 1/1 kiểm tra đạt | PASS |
| TC-TT-02 | Bấm Tóm tắt ngay | Thành viên mở tab Tóm tắt của hợp đồng chưa có bản tóm tắt, chọn tùy chọn, bấm Tóm tắt ngay, tải lại trang | Nhãn Chưa tóm tắt → Đang tóm tắt (nút bị khóa) → Đã có tóm tắt; đúng giá trị 150.000.000; có ngày quan trọng; không có chữ "null"; tải lại vẫn còn | 10/10 kiểm tra đạt | PASS |
| TC-TT-03 | Trích dẫn bấm được | Bấm vào trích dẫn (Điều …) trong bản tóm tắt | Mở đúng điều khoản gốc | 4/4 kiểm tra đạt | PASS |
| TC-TT-04 | Đổi góc nhìn và độ dài | Chọn độ dài (Chi tiết / Ngắn / 1 câu) và góc nhìn (chung, người lao động, HR) | Đủ 3 độ dài; mỗi góc nhìn hiện được kết quả mà không gọi lại mô hình | 3/3 kiểm tra đạt | PASS |
| TC-TT-05 | Bật giải thích thuật ngữ | Thành viên xem bản tóm tắt góc nhìn chung, chi tiết; bật "Giải thích thuật ngữ" | Bản tóm tắt có thêm phần giải thích thuật ngữ (ví dụ phạt vi phạm, bất khả kháng); không bật thì không có | không bật 519 ký tự, bật 601 ký tự / ')\n  • trong vòng 15 ngày kể từ ngày nhận hóa đơn (Điều 4)\nPhạt vi phạm (nghĩa là: khoản tiền bên vi phạm phải trả theo mức đã thỏa thuận trong hợp đồng) / bồi thường:\n  • phạt 8% giá trị phần nghĩa vụ bị vi phạm (Điều 5)' | PASS |
| TC-TT-06 | Tóm tắt nhanh trên form tải lên (chưa lưu) | Trên form tải lên, dán nội dung hợp đồng (giá trị 75.000.000) và bấm tóm tắt nhanh trước khi lưu | Trả bản tóm tắt có giá trị 75.000.000; không tạo hợp đồng nào | HTTP 200 / số hợp đồng 5 → 5 | PASS |
| TC-TT-07 | Hợp đồng lao động | Thành viên tóm tắt HD-2026-090 (hợp đồng lao động), góc nhìn người lao động, ngắn | Đúng mức lương 15.000.000; có danh mục nội dung bắt buộc theo Điều 21 BLLĐ 2019; có ngày quan trọng; không lấy từ cache | 7/7 kiểm tra đạt | PASS |
| TC-TT-08 | So sánh hai phiên bản | Tải phiên bản 2 (giá trị 180.000.000, ngày kết thúc 30/06/2027), mở phần So sánh với phiên bản trước | Chỉ nêu phần thay đổi: giá trị 150.000.000 → 180.000.000, ngày kết thúc 31/12/2026 → 30/06/2027 | HTTP 200 / {"previous_number": 1, "changes": [{"field": "value", "kind": "modified", "old": "150.000.000 đồng", "new": "180.000.000 đồng", "note": "tăng từ 150.000.000 đồng lên 180.000.000 đồng (+30.000.000)"}, {"field": "term", "kind": "modified", "old": "từ ngày 01/01/ | PASS |
| TC-TT-09 | Tóm tắt lại (quản lý) | Quản lý bấm Tóm tắt lại, xác nhận | Có hộp xác nhận; chạy lại xong; bản trước chỉ được giữ khi nội dung đã đổi | 5/5 kiểm tra đạt | PASS |
| TC-TT-10 | Văn bản dài quá 500.000 ký tự | Gửi văn bản dài 500.009 ký tự để tóm tắt | Báo lỗi 413 "Văn bản dài quá 500.000 ký tự", không gọi mô hình | 413 {'error': 'Văn bản dài quá 500.000 ký tự.'} | PASS |
| TC-TT-11 | Nhãn tóm tắt trên danh sách hợp đồng | Thành viên mở danh sách hợp đồng sau khi hợp đồng đã được tóm tắt | Thẻ hợp đồng hiện trạng thái tóm tắt (Đã tóm tắt) | {"state": "done", "has_summary": true, "gaps": 0, "end_date": "2026-12-31", "days_left": 23} / thẻ: HD-TC-OFF · BẢN NHÁP · Hợp đồng tóm tắt khi mô hình tắt · — · Chưa phân tích rủi ro | PASS |
| TC-TT-12a | Mô hình tắt: báo lỗi, lưu bản xem trước, không lưu bản tóm tắt | Tắt notebook Kaggle; thành viên bấm Tóm tắt ngay trên hợp đồng HD-TC-OFF (giá trị 96.000.000) | Báo lỗi; trạng thái lỗi; có bản xem trước (giá trị, các bên, ngày); chưa có bản tóm tắt | HTTP 502 {"error": "ai_summary: summary model request failed: HTTP 404"} / state=failed / xem trước có 96.000.000: True / tab: 'Tóm tắt lỗi\nTóm tắt hợp đồng\nv1\nTóm tắt lỗi\n\nChưa có text trong database nên đọc trực tiếp từ contract_HD-TC-OFF_nT86eNE.txt.\n\nGóc nhìn chung\nNgười lao động\nHR ' | PASS |
| TC-TT-12b | Mô hình bật lại: worker tự chạy lại bản bị lỗi | Bật lại notebook Kaggle, không bấm gì thêm, chờ worker tóm tắt nền | Không cần bấm lại; trong vài phút bản tóm tắt chuyển sang Đã có tóm tắt, đúng giá trị 96.000.000 | 0s / model=Qwen/Qwen3-8B-AWQ / có 96.000.000: True | PASS |
| TC-TT-13 | Xuất file Word | Bấm Tải Word ở góc nhìn đang xem | File tom-tat-<mã>-v1.docx đúng góc nhìn và độ dài; thành viên tải được | 3/3 kiểm tra đạt | PASS |
| TC-TT-14 | Giới hạn kích thước file và số lượt | Tóm tắt hợp đồng có file 26 MB; gửi hơn 10 yêu cầu tóm tắt trong một phút | File trên 25 MB báo 413, không tạo lượt chạy; lượt thứ 11 báo 429 "Bạn gửi quá nhiều yêu cầu…" | 3/3 kiểm tra đạt | PASS |
| TC-TT-15 | Hợp đồng dài | Tóm tắt hợp đồng có điều khoản rất dài, và hợp đồng khoảng 40.000 ký tự | Cả hai được đọc đủ, không có cảnh báo; hợp đồng 40.000 ký tự tóm tắt xong trong 3 phút | Điều khoản dài: tóm tắt xong, 1 lượt, omitted=[], file Word không cảnh báo (trình duyệt, 08/12); hợp đồng 40.683 ký tự: 4/4 lần xong, không bỏ sót mục nào, lâu nhất 170 s (gọi pipeline, evidence/2026-12-08_tom_tat_do_dai/) | PASS |
| TC-TT-16 | Văn bản trích xuất đến giữa lúc đang tóm tắt | Bấm tóm tắt khi chưa có văn bản trích xuất; văn bản được lưu trong lúc mô hình đang chạy | Bản tóm tắt đọc từ file, nhãn Đã có tóm tắt (không bị coi là đã cũ) | 4/7 kiểm tra đạt; không đạt: lỗi 1: text trích xuất đã có mà bản tóm tắt không bị coi là cũ; lỗi 1: text được lưu khi model vẫn đang chạy; lỗi 1: nhãn Đã có tóm tắt, không phải Text đã đổi | FAIL |
| TC-TT-17 | Tóm tắt hàng loạt | Gửi job tóm tắt cho hợp đồng HD-2026-090 | Job được tạo và chạy xong, không lỗi | 3/3 kiểm tra đạt | PASS |
| TC-TT-18 | Các API của bản tóm tắt và trang không lỗi | Gọi các API tổng quan, bản tóm tắt, điều khoản, gợi ý, xuất Word, tình trạng mô hình, lịch sử, thùng rác; mở danh sách và trang chi tiết | Mọi API trả 200; tổng quan có nhãn của hợp đồng; trang không có lỗi JavaScript | 10/10 kiểm tra đạt | PASS |
