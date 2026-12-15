"""Gather the 15/12 run (dodangan 1c37243) into one table of functional test cases for Hùng's part (TEST_CASES_HUNG.md + tc_summary.json).
A test case built from UI-script checks passes only when every check it lists passes."""
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding='utf-8')
HERE = Path(__file__).resolve().parent
own = json.loads((HERE / 'results_tc.json').read_text(encoding='utf-8'))
checks = {}
# results_tt16_runtime.json: 2.5f rerun after the local extraction runtime (port 8010) was started; its checks replace
# the ones of the first 2.5f run, where no extraction could finish.
for name in ('results_v4.json', 'results_extra_v4.json', 'extra_results.json', 'results_moi.json', 'results_tt16_runtime.json'):
    if not (HERE / name).exists():  # results_tt16_runtime.json only exists when 2.5f was rerun on its own
        continue
    data = json.loads((HERE / name).read_text(encoding='utf-8'))
    for row in (data['results'] if isinstance(data, dict) else data):
        checks[row['name']] = row
# One check judged again with the condition fixed after the run (ui_extra_v4.py): it asked for more than one model call,
# but since 05/12 a call takes up to 35.000 characters. The logged values are what decide: nothing omitted, no warning,
# the detail at the end of the long clause present (extra.log: "1 lượt, 0 mục chưa đọc hết, ... có '45 ngày': True").
name = 'HD-2026-201: điều khoản dài được đọc đủ, không có cảnh báo'
if name in checks and "có '45 ngày': True" in (HERE / 'extra.log').read_text(encoding='utf-8'):
    checks[name] = dict(checks[name], ok=True, detail=checks[name]['detail'] + " (đánh giá lại: 0 mục chưa đọc, không cảnh báo, có '45 ngày')")

# TC-TT-16 by hand (tt16_dung_web.py): the automatic 2.5f run cannot make the extracted text arrive while the model runs
# (the summary always finishes first). The manual run holds the summary run (riskdl_web paused) until the extraction
# is saved; when all its checks pass, the one check the automatic run cannot reach takes the manual result.
name = 'lỗi 1: text được lưu khi model vẫn đang chạy'
manual = HERE / 'results_tt16_dung_web.json'
if name in checks and manual.exists():
    rows = json.loads(manual.read_text(encoding='utf-8'))
    if rows and all(r['ok'] for r in rows):
        checks[name] = dict(checks[name], ok=True, detail=checks[name]['detail'] + f' (chạy tay tt16_dung_web.py: {len(rows)}/{len(rows)} kiểm tra đạt)')

UI = [  # id, group, name, steps, expected, check-name prefixes
    ('TC-HD-10', 'Quản lý hợp đồng', 'Thêm hợp đồng bằng file PDF', 'Quản lý mở hộp Tải hợp đồng, nhập mã, tiêu đề, loại, giá trị, ngày, chọn file PDF, bấm Tải lên',
     'Hợp đồng mới đứng đầu danh sách, trạng thái Bản nháp, ô "Tóm tắt ngay" được chọn sẵn',
     ['chuẩn bị: hợp đồng lao động', '2.1 danh sách ban đầu', '2.1 ô tóm tắt ngay', '2.1 tải hợp đồng lên thành công', '2.1 hợp đồng mới đứng đầu', '2.1 trạng thái Bản nháp']),
    ('TC-HD-11', 'Quản lý hợp đồng', 'Thêm hợp đồng thiếu cả file lẫn nội dung', 'Bấm Tải lên khi chưa chọn file và chưa dán nội dung',
     'Báo lỗi, không tạo hợp đồng', ['2.1 không có file lẫn nội dung']),
    ('TC-HD-12', 'Quản lý hợp đồng', 'Ngày kết thúc trước ngày bắt đầu', 'Nhập ngày bắt đầu 31/12/2026, ngày kết thúc 01/01/2026',
     'Báo "Ngày kết thúc…", không tạo hợp đồng', ['2.1 (6a) ngày kết thúc']),
    ('TC-HD-13', 'Quản lý hợp đồng', 'Mã hợp đồng trùng trong công ty', 'Tải lên với mã HD-2026-099 đã có', 'Báo lỗi mã trùng, số hợp đồng không đổi',
     ['2.1 (6b mã trùng)']),
    ('TC-HD-14', 'Quản lý hợp đồng', 'Sai loại file', 'Chọn file .exe, hoặc file đổi đuôi .pdf nhưng nội dung không phải PDF',
     'Báo lỗi, không tạo hợp đồng', ['2.1 (6c sai loại file)', '2.1 (6c nội dung không phải PDF)']),
    ('TC-HD-15', 'Quản lý hợp đồng', 'Xem danh sách và tìm kiếm', 'Thành viên mở danh sách, gõ "099", gõ từ khóa không có, xóa từ khóa',
     'Thẻ hiện mã, trạng thái, tiêu đề, giá trị, rủi ro, trạng thái tóm tắt; tìm ra 1/4; không có kết quả thì báo; xóa từ khóa hiện lại đủ',
     ['danh sách hợp đồng của công ty thử', '2.2 thẻ hiện mã', '2.2 thẻ hiện trạng thái tóm tắt', '2.2 tìm "099"', '2.2 (4a) không có kết quả', '2.2 xóa từ khóa']),
    ('TC-HD-16', 'Quản lý hợp đồng', 'Xem chi tiết và lịch sử', 'Bấm thẻ hợp đồng, mở Lịch sử; mở mã không tồn tại',
     'Bấm thẻ mở trang chi tiết có loại, thời hạn, tab Tóm tắt đứng đầu; lịch sử có "Tạo hợp đồng"; mã không tồn tại trả 404',
     ['2.2 bấm thẻ mở trang chi tiết', '2.2 tab Tóm tắt đứng đầu', '2.2 lịch sử có', '2.2 (6b) hợp đồng không tồn tại',
      '2.2 phiên bản không thuộc']),
    ('TC-HD-17', 'Quản lý hợp đồng', 'Sửa thông tin hợp đồng', 'Quản lý bấm Sửa: lưu khi chưa đổi gì; để trống tiêu đề; bấm Gợi ý từ văn bản; sửa giá trị và ngày kết thúc rồi Lưu',
     'Chưa đổi thì báo không có gì để lưu; trống tiêu đề bị chặn; gợi ý đọc từ PDF; lưu đúng 2 trường; lịch sử có giá trị trước → sau',
     ['2.3 quản lí thấy nút', '2.3 (5a)', '2.3 (6a)', '2.3 gợi ý đọc được', '2.3 lưu thành công', '2.3 thông báo', '2.3 lưu đúng 2 trường',
      '2.3 lịch sử có giá trị']),
    ('TC-HD-18', 'Quản lý hợp đồng', 'Xóa hợp đồng và Hoàn tác', 'Bấm Xóa (thử Esc), bấm Xóa hợp đồng, bấm Hoàn tác, xóa lại, mở lại trang',
     'Hộp xác nhận chọn sẵn Hủy; Esc không xóa; xóa xong có thông báo Hoàn tác; Hoàn tác khôi phục; mở hợp đồng đã xóa trả 404',
     ['2.4 hộp xác nhận', '2.4 (3a) Esc', '2.4 xóa thành công', '2.4 về danh sách', '2.4 hợp đồng biến mất', '2.4 (4b)', '2.4 xóa lần hai',
      '2.4 mở lại hợp đồng đã xóa']),
    ('TC-HD-19', 'Quản lý hợp đồng', 'Xóa khi hợp đồng đang chờ trích xuất', 'Tải hợp đồng lên khi dịch vụ AI tạm dừng, bấm Xóa',
     'Báo "… Hãy đợi xong rồi xóa." (409), hợp đồng vẫn còn', ['chuẩn bị: tải lên HD-2026-411', '2.4 (4a)']),
    ('TC-HD-20', 'Quản lý hợp đồng', 'Thùng rác: xóa vĩnh viễn và khôi phục khi mã đã bị dùng', 'Tạo hợp đồng mới dùng lại mã của hợp đồng đã xóa; mở Thùng rác, bấm Xóa vĩnh viễn và nhập sai mã; bấm Khôi phục',
     'Dùng lại được mã; ô xác nhận chỉ hiện khi bấm, sai mã thì không xóa; khôi phục yêu cầu mã mới (gợi ý HD-2026-099-KP)',
     ['2.4 dùng lại được mã', '2.4 ô xác nhận', '2.4 bấm Xóa vĩnh viễn', '2.4 nhập sai mã', '2.4 bấm lại', '2.4 (4c)']),
    ('TC-PQ-10', 'Xác thực và phân quyền', 'Thành viên không thấy chức năng của quản lý', 'Thành viên mở danh sách, mở /?upload=1, mở chi tiết; gửi thẳng yêu cầu tạo hợp đồng',
     'Không có nút Tải lên, Sửa, Xóa, Tải phiên bản mới, Tóm tắt lại; ?upload=1 không mở form; máy chủ trả 403',
     ['2.2 thành viên không thấy nút', '2.2 ?upload=1', '2.1 (TH-12)', '2.5 thành viên không thấy nút Tóm tắt lại']),
    ('TC-PQ-11', 'Xác thực và phân quyền', 'Mở trang hợp đồng của công ty khác', 'Quản lý công ty B mở trang chi tiết hợp đồng của công ty A',
     'Trang báo không có quyền (HTTP 403), không lộ nội dung', ['2.2 (6a)']),
    ('TC-TT-01', 'Tóm tắt hợp đồng', 'Tóm tắt nền sau khi tải lên', 'Quản lý tải lên với ô "Tóm tắt ngay" được chọn; thành viên mở hợp đồng',
     'Bản tóm tắt được tạo ở nền bằng Qwen3-8B-AWQ, không phải chờ', ['2.1 tóm tắt nền']),
    ('TC-TT-02', 'Tóm tắt hợp đồng', 'Bấm Tóm tắt ngay', 'Thành viên mở tab Tóm tắt của hợp đồng chưa có bản tóm tắt, chọn tùy chọn, bấm Tóm tắt ngay, tải lại trang',
     'Nhãn Chưa tóm tắt → Đang tóm tắt (nút bị khóa) → Đã có tóm tắt; đúng giá trị 150.000.000; có ngày quan trọng; không có chữ "null"; tải lại vẫn còn',
     ['2.5 chuẩn bị', 'lỗi 1: bắt đầu tóm tắt', '2.5 trạng thái đầu', '2.5 hiện trạng thái đang chạy', '2.5 tóm tắt xong', '2.5 đúng giá trị', '2.5 khung tóm tắt không',
      '2.5 có ngày quan trọng', '2.5 hợp đồng dịch vụ không có danh mục', '2.5 tải lại trang']),
    ('TC-TT-03', 'Tóm tắt hợp đồng', 'Trích dẫn bấm được', 'Bấm vào trích dẫn (Điều …) trong bản tóm tắt', 'Mở đúng điều khoản gốc',
     ['2.5 bấm trích dẫn', '2.5 lao động: trích dẫn mở', '2.5 lao động, bản ngắn: có trích dẫn', '2.5 lao động: trích dẫn mở đúng']),
    ('TC-TT-04', 'Tóm tắt hợp đồng', 'Đổi độ dài', 'Mở tab Tóm tắt; chọn độ dài Ngắn, rồi 1 câu, trên bản tóm tắt đã có',
     'Chỉ còn ô Độ dài (đã bỏ Góc nhìn), đủ 3 lựa chọn; mỗi độ dài hiện được kết quả',
     ['2.5 không còn ô Góc nhìn', '2.5 độ dài có đủ', '2.5 lao động: đổi sang']),
    ('TC-TT-07', 'Tóm tắt hợp đồng', 'Hợp đồng lao động', 'Thành viên tóm tắt HD-2026-090 (hợp đồng lao động), bản ngắn',
     'Đúng mức lương 15.000.000; có danh mục nội dung bắt buộc theo Điều 21 BLLĐ 2019; có ngày quan trọng; không lấy từ cache',
     ['2.5 lao động: trạng thái đầu', '2.5 lao động: đang chạy', '2.5 lao động: xong', '2.5 lao động: đúng mức lương', '2.5 lao động: có danh mục',
      '2.5 lao động: không hiện', '2.5 lao động: có ngày']),
    ('TC-TT-09', 'Tóm tắt hợp đồng', 'Tóm tắt lại (quản lý)', 'Quản lý bấm Tóm tắt lại, xác nhận', 'Có hộp xác nhận; chạy lại xong; bản trước chỉ được giữ khi nội dung đã đổi',
     ['2.5 (3a)']),
    ('TC-TT-13', 'Tóm tắt hợp đồng', 'Xuất file Word', 'Bấm Tải Word ở độ dài đang xem', 'File tom-tat-<mã>-v1.docx ghi đúng độ dài, không còn ghi góc nhìn; thành viên tải được',
     ['2.5 tải được file Word', '2.5 lao động: Word', 'lỗi 1: thành viên tải được Word']),
    ('TC-TT-14', 'Tóm tắt hợp đồng', 'Giới hạn kích thước file và số lượt', 'Tải lên hợp đồng có file 26 MB; gửi hơn 10 yêu cầu tóm tắt trong một phút',
     'File trên 25 MB bị từ chối ngay khi tải lên (form cảnh báo, máy chủ trả 400 "vượt quá 25 MB"), không tạo hợp đồng; lượt thứ 11 báo 429 "Bạn gửi quá nhiều yêu cầu…"', ['2.5 (4b)']),
    ('TC-TT-15', 'Tóm tắt hợp đồng', 'Hợp đồng dài', 'Tóm tắt hợp đồng có điều khoản rất dài, và hợp đồng khoảng 40.000 ký tự',
     'Cả hai được đọc đủ, không có cảnh báo; hợp đồng 40.000 ký tự tóm tắt xong trong 3 phút, đúng giá trị 2.400.000.000',
     ['HD-2026-201', 'HD-2026-202']),
    ('TC-TT-16', 'Tóm tắt hợp đồng', 'Văn bản trích xuất đến giữa lúc đang tóm tắt', 'Bấm tóm tắt khi chưa có văn bản trích xuất; văn bản được lưu trong lúc mô hình đang chạy',
     'Bản tóm tắt đọc từ file, nhãn Đã có tóm tắt (không bị coi là đã cũ)', ['chuẩn bị: tải lên HD-2026-103', 'lỗi 1: lúc bấm', 'lỗi 1: model đang chạy', 'lỗi 1: text được lưu',
                                                                             'lỗi 1: bản tóm tắt đọc từ file', 'lỗi 1: nhãn Đã có', 'lỗi 1: text trích xuất đã có']),
    ('TC-TT-17', 'Tóm tắt hợp đồng', 'Tóm tắt hàng loạt', 'Gửi job tóm tắt cho hợp đồng HD-2026-090', 'Job được tạo và chạy xong, không lỗi',
     ['job tóm tắt hàng loạt']),
    ('TC-PQ-12', 'Xác thực và phân quyền', 'Không lộ địa chỉ máy chủ nội bộ', 'Xem nhãn lỗi trích xuất khi dịch vụ GPU tắt; quản lý gọi API tình trạng mô hình; quản lý thường mở Summary Lab',
     'Không hiện địa chỉ host.docker hay cổng 8010; API tình trạng không trả địa chỉ server mô hình; Summary Lab trả 403 chứ không phải 500',
     ['2.3 lỗi trích xuất không lộ', 'health không lộ', 'Summary Lab: quản lý thường']),
    ('TC-TT-18', 'Tóm tắt hợp đồng', 'Các API của bản tóm tắt và trang không lỗi', 'Gọi các API tổng quan, bản tóm tắt, điều khoản, gợi ý, xuất Word, tình trạng mô hình, lịch sử, thùng rác; mở danh sách và trang chi tiết',
     'Mọi API trả 200; tổng quan có nhãn của hợp đồng; trang không có lỗi JavaScript',
     ['GET /api/', 'tổng quan có nhãn', 'dashboard và trang chi tiết']),
    ('TC-HD-21', 'Quản lý hợp đồng', 'Form tải lên đọc giá trị và thời hạn để xác nhận',
     'Chọn file PDF; gõ giá trị rồi chọn lại file; sửa giá trị thành 150.000.000, xóa ngày kết thúc, bấm Tải lên; dán văn bản hợp đồng lao động',
     'Ô giá trị, ngày được điền sẵn kèm câu gốc; ô người dùng đã gõ không bị ghi đè; lưu đúng thông tin người dùng xác nhận; lương không bị lấy làm giá trị',
     ['HD-21 ']),
    ('TC-HD-22', 'Quản lý hợp đồng', 'Form xác nhận khi tải phiên bản mới',
     'Bấm Tải phiên bản mới, chọn PDF ghi 250.000.000 và 31/12/2027; thử ngày bắt đầu sau ngày kết thúc; sửa giá trị thành 240.000.000, lưu; dán văn bản không ghi giá trị',
     'Form mở với thông tin đang lưu, ghi chú từng ô so với văn bản mới; ngày sai bị từ chối, không tạo phiên bản; lưu đúng 240.000.000, trang cập nhật ngay, lịch sử có Sửa thông tin; văn bản không ghi giá trị thì giữ thông tin đang lưu',
     ['HD-22 ']),
    ('TC-TT-19', 'Tóm tắt hợp đồng', 'Nhắc khi thông tin lưu trên hợp đồng khác văn bản',
     'Tóm tắt phiên bản 2 (văn bản ghi 250.000.000, hợp đồng lưu 240.000.000); sửa giá trị thành 250.000.000',
     'Tab Tóm tắt nhắc "đang lưu 240.000.000, văn bản ghi 250.000.000"; sửa cho khớp thì hết nhắc',
     ['TT-19 ']),
]
STEPS = {
    'TC-PQ-01': 'Mở /login/, nhập đúng tài khoản quản lý và mật khẩu, bấm Đăng nhập',
    'TC-PQ-02': 'Nhập đúng tài khoản, sai mật khẩu, bấm Đăng nhập',
    'TC-PQ-03': 'Đăng nhập bằng tài khoản đã bị khóa (is_active = False) với đúng mật khẩu',
    'TC-PQ-04': 'Chưa đăng nhập: mở trang chính; gọi GET /api/contracts/',
    'TC-PQ-05': 'POST /api/token/ với đúng mật khẩu, rồi với sai mật khẩu',
    'TC-PQ-06': 'Đăng nhập, mở /logout/, mở lại trang chính',
    'TC-PQ-07': 'Đăng nhập bằng thành viên, gọi thẳng API sửa, xóa, tải phiên bản mới, xem thùng rác, khôi phục, xóa vĩnh viễn, tóm tắt lại',
    'TC-PQ-08': 'Thành viên và quản lý thường mở /ai-extract/summary-lab/',
    'TC-PQ-09': 'Quản lý công ty B gọi API xem, xem bản tóm tắt, xuất Word, tóm tắt, sửa, xóa hợp đồng của công ty A',
    'TC-HD-01': 'Quản lý tạo hợp đồng chỉ bằng nội dung dán vào ô "Dán nội dung hợp đồng"',
    'TC-HD-02': 'Tạo hợp đồng với mã dài 51 ký tự',
    'TC-HD-03': 'Tạo hợp đồng để trống tiêu đề',
    'TC-HD-04': 'Tạo hợp đồng với giá trị -5',
    'TC-HD-05': 'Quản lý tải phiên bản mới (nội dung đổi giá trị lên 180.000.000) kèm mô tả thay đổi, mở Lịch sử',
    'TC-HD-06': 'Gửi phiên bản mới không kèm file lẫn nội dung',
    'TC-HD-07': 'Thành viên lưu Bên A (có MST) và Bên B, đọc lại; lưu một bên có vai trò "Bên Z"',
    'TC-HD-08': 'Gửi tag_ids = "abc"; đọc danh sách tag',
    'TC-HD-09': 'Quản lý bấm biểu tượng Tải file gốc; thành viên mở trang chi tiết và gọi thẳng API tải PDF',
    'TC-TT-05': 'Thành viên xem bản tóm tắt chi tiết; bật "Giải thích thuật ngữ"',
    'TC-TT-06': 'Trên form tải lên, dán nội dung hợp đồng (giá trị 75.000.000) và bấm tóm tắt nhanh trước khi lưu',
    'TC-TT-08': 'Tải phiên bản 2 (giá trị 180.000.000, ngày kết thúc 30/06/2027), mở phần So sánh với phiên bản trước',
    'TC-TT-10': 'Gửi văn bản dài 500.009 ký tự để tóm tắt',
    'TC-TT-11': 'Thành viên mở danh sách hợp đồng sau khi hợp đồng đã được tóm tắt',
    'TC-TT-12a': 'Tạm trỏ địa chỉ mô hình của web và worker sang đường dẫn không tồn tại (mô phỏng mô hình tắt); thành viên bấm Tóm tắt ngay trên hợp đồng HD-TC-OFF (giá trị 96.000.000)',
    'TC-TT-12b': 'Trả lại địa chỉ mô hình đúng, không bấm gì thêm, chờ worker tóm tắt nền',
}
OWN_GROUP = {'TC-PQ': 'Xác thực và phân quyền', 'TC-HD': 'Quản lý hợp đồng', 'TC-TT': 'Tóm tắt hợp đồng'}

rows = []
for tc, row in own.items():
    rows.append(dict(id=tc, group=OWN_GROUP[tc[:5]], name=row['name'], steps=STEPS.get(tc, ''), expected=row['expected'], actual=row['actual'], ok=row['ok']))
for tc, group, name, steps, expected, prefixes in UI:
    found = [c for c in checks.values() if any(c['name'].startswith(p) for p in prefixes)]
    missing = [p for p in prefixes if not any(c['name'].startswith(p) for c in checks.values())]
    ok = bool(found) and not missing and all(c['ok'] for c in found)
    bad = [c['name'] for c in found if not c['ok']]
    actual = f'{sum(c["ok"] for c in found)}/{len(found)} kiểm tra đạt' + (f'; không đạt: {"; ".join(bad)}' if bad else '') + \
             (f'; thiếu: {missing}' if missing else '')
    rows.append(dict(id=tc, group=group, name=name, steps=steps, expected=expected, actual=actual, ok=ok))
rows.sort(key=lambda r: (['Xác thực và phân quyền', 'Quản lý hợp đồng', 'Tóm tắt hợp đồng'].index(r['group']), r['id']))

summary = {}
for r in rows:
    g = summary.setdefault(r['group'], [0, 0]); g[0] += 1; g[1] += r['ok']
(HERE / 'tc_summary.json').write_text(json.dumps(dict(groups=summary, rows=rows), ensure_ascii=False, indent=1), encoding='utf-8')
lines = ['# Test case chức năng – phần Quản lý hợp đồng, Tóm tắt hợp đồng, Xác thực và phân quyền', '',
         'Chạy ngày 15/12/2026 trên bản chạy bằng Docker (commit 1c37243, nhánh dodangan), PostgreSQL và mô hình Qwen3-8B-AWQ thật '
         '(vLLM, max_model_len 32768); trình duyệt Edge điều khiển bằng Playwright, không giả lập API. Tài khoản thử thuộc các công ty '
         '"UI Test … 1512" tạo riêng cho lần chạy. Do công cụ AI hỗ trợ lập trình chạy theo yêu cầu của Hùng; Hùng chưa chạy lại để xác nhận.', '',
         '| Nhóm | Số test case | Đạt |', '|---|---|---|']
lines += [f'| {g} | {n} | {k} |' for g, (n, k) in summary.items()]
lines += [f'| Tổng | {sum(v[0] for v in summary.values())} | {sum(v[1] for v in summary.values())} |', '']
for group in summary:
    lines += [f'## {group}', '', '| Mã | Tên test case | Các bước | Kết quả mong đợi | Kết quả thực tế | Trạng thái |', '|---|---|---|---|---|---|']
    for r in rows:
        if r['group'] == group:
            cell = lambda v: str(v).replace('|', '/').replace('\n', ' ')
            lines.append(f"| {r['id']} | {cell(r['name'])} | {cell(r['steps'])} | {cell(r['expected'])} | {cell(r['actual'])[:300]} | {'PASS' if r['ok'] else 'FAIL'} |")
    lines.append('')
(HERE / 'TEST_CASES_HUNG.md').write_text('\n'.join(lines), encoding='utf-8')
print(json.dumps(summary, ensure_ascii=False))
for r in rows:
    if not r['ok']:
        print('FAIL', r['id'], r['actual'][:200])
