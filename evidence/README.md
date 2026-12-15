# Bằng chứng số liệu chương 5

Chép ngày 03/12/2026 từ thư mục tạm của phiên rút gọn báo cáo (scratchpad\w100, uitest_merge, merge2), để không mất khi thư mục tạm bị dọn.

| Thư mục | Nội dung | Dùng cho |
|---|---|---|
| 2026-12-02_test_tu_dong/ | `pg_counts.txt` (kết quả từng gói trên PostgreSQL), `pg_counts.ps1` (lệnh đã chạy), `test_postgres.txt` (log đầy đủ), `test_blockchain_service.txt`, `test_workflow_service.txt`, `test_container.txt`, `test_counts.json` (lần chạy SQLite cùng ngày) | Bảng 5.2, 5.2.1, 5.4 |
| 2026-12-02_playwright/ | `run.log` (dòng "TỔNG 85/85 đạt", "TỔNG bổ sung 23/23 đạt"), `results_v4.json`, `results_extra_v4.json`, script `ui_e2e_v4.py` | 5.2.2, 5.4 |
| 2026-12-03_test_tu_dong/ | `counts.txt` (kết quả từng gói, lệnh chạy), `sqlite_full.txt` (log đầy đủ, 1.392 test), `sqlite_test.py` (settings SQLite trong bộ nhớ). Commit b834e8b, bản đã gộp thật | Bảng 5.2 nhóm thứ nhất, 5.2.1, 5.4 (bản v5) |
| 2026-12-03_playwright/ | `run.log` ("TỔNG 81/85 đạt"), `run_extra.log` ("TỔNG bổ sung 23/23 đạt"), `run_kiem_tra_rieng.log` ("TỔNG 16/16 đạt"), các file results_*.json, script `extra_checks.py`. Mô hình Qwen3-8B-AWQ thật, commit b834e8b | 5.2.2, 5.4 (bản v5) |
| 2026-12-04_test_tu_dong/ | `pg_group1.txt` (kết quả từng gói nhóm thứ nhất trên PostgreSQL, commit 5bb17da), `pg_group1.ps1`, `workflow_pg.txt` (workflow_service chạy riêng, không gắn shared: 72 OK) | Bảng 5.2 nhóm thứ nhất, 5.2.1, 5.4 (bản v7) |
| 2026-12-04_test_case_hung/ | `TEST_CASES_HUNG.md` (51 test case đã chạy, 51/51 đạt; báo cáo chỉ dùng 39 ca TC-HD và TC-TT của Hùng, vì 12 ca TC-PQ về xác thực và phân quyền thuộc phần của An từ 04/12), results, log, script Playwright. Mô hình Qwen3-8B-AWQ thật | 5.2.2, Bảng 5.3, 5.4, 6.1 (bản v7) |
| 2026-11-14_test_case_chuc_nang/ | `TEST_CASES.md` bản trên nhánh newStructure (có TC-AN-03b) | Bảng 5.3, 5.2.2 |
| 2026-12-10_tom_tat_hdld_dai/ | 8 hợp đồng lao động dài tóm tắt bằng một lượt gọi (v21) và bốn nhóm mục (v22): thời gian, giá trị hợp đồng, các bên; bộ 9 mẫu 76/76 và bộ dẫn chiếu 30/31 chạy lại; kiểm thử trình duyệt 15/15 và hủy tóm tắt (`ui/`). Code chưa commit lúc đo; Claude chạy, Hùng chưa chạy lại. Xem README trong thư mục | 4.3.2, 5.2.2 (bản v12) |

Bản tích hợp đã chạy: nhánh cục bộ `merge/noocr-newstructure-a1ce532` (NoOCR 7d5ee8c + newStructure a1ce532). Không chép `seed.py` và `ui_an.py` vì có mật khẩu của tài khoản thử nghiệm.

Từ bản v5 (03/12/2026), nhóm thứ nhất của Bảng 5.2 và lần chạy giao diện lấy theo commit b834e8b của nhánh NoOCR(LayoutM+SuryaTable) (gộp newStructure ở a7c457f, sửa ở d1dd622 và b834e8b). Không chép seed.json vì có mật khẩu của tài khoản thử nghiệm.
