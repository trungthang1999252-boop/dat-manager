import os
import sys
import json
import tempfile
import threading
import unittest
from unittest.mock import patch, MagicMock

os.environ["DAT_TESTING"] = "1"

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import database
import phien_service
import totnghiep_service
import image_extractor
import export_excel
import discord_service
import openpyxl


class TestDatabaseHardening(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="dat_test_")
        self.orig_paths = (
            database.DATA_DIR,
            database.BACKUP_DIR,
            database.STUDENTS_FILE,
            database.ROSTER_FILE,
            database.DELETED_FILE,
        )
        database.DATA_DIR = self.tmp_dir
        database.BACKUP_DIR = os.path.join(self.tmp_dir, "backups")
        database.STUDENTS_FILE = os.path.join(self.tmp_dir, "students.json")
        database.ROSTER_FILE = os.path.join(self.tmp_dir, "roster.json")
        database.DELETED_FILE = os.path.join(self.tmp_dir, "deleted_students.json")
        os.makedirs(database.BACKUP_DIR, exist_ok=True)

    def tearDown(self):
        (
            database.DATA_DIR,
            database.BACKUP_DIR,
            database.STUDENTS_FILE,
            database.ROSTER_FILE,
            database.DELETED_FILE,
        ) = self.orig_paths
        import shutil
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_corrupt_students_json_recovers_from_backup(self):
        backup_path = os.path.join(database.BACKUP_DIR, "students_20261128.json")
        with open(backup_path, "w", encoding="utf-8") as f:
            json.dump({"HV001": {"mahv": "HV001", "hoten": "NGUYEN VAN A", "hang": "B"}}, f)
        with open(database.STUDENTS_FILE, "w", encoding="utf-8") as f:
            f.write("{corrupt json...")

        db = database.StudentDatabase()
        self.assertIn("HV001", db.students)
        self.assertEqual(db.students["HV001"]["hoten"], "NGUYEN VAN A")

    def test_delete_student_does_not_wipe_homonymous_student(self):
        db = database.StudentDatabase()
        db.upsert_student({"mahv": "52001-1", "cccd": "052000000001", "hoten": "NGUYỄN VĂN AN", "hang": "B"})
        db.upsert_student({"mahv": "52001-2", "cccd": "052000000002", "hoten": "NGUYỄN VĂN AN", "hang": "B"})

        ok = db.delete_student("52001-1")
        self.assertTrue(ok)
        self.assertIsNone(db.find_student("52001-1"))
        self.assertIsNotNone(db.find_student("52001-2"))
        # Second student can still be updated (not falsely blacklisted by bare name)
        updated = db.upsert_student({"mahv": "52001-2", "cccd": "052000000002", "hoten": "NGUYỄN VĂN AN", "quangduong": 100.0})
        self.assertIsNotNone(updated)

    def test_calculate_progress_hang_change_updates_limits_and_upgrades(self):
        db = database.StudentDatabase()
        st = {
            "mahv": "HV_B01",
            "hoten": "TRAN B",
            "hang": "B.01",
            "quangduong": 710.0,
            "thoigian": 12.0,
            "thoigian_dem": 2.5,
            "thoigian_tudong": 0.0,
            "thoigian_dem_toithieu": 3.0,  # stale limit from old hang B
            "thoigian_tudong_toithieu": 2.0,
            "songay_str": "5/5 ngày",
        }
        res = db.calculate_progress(st)
        self.assertEqual(res["thoigian_tudong_toithieu"], 0.0)
        self.assertTrue(res["thoigian_tudong_dat"])
        self.assertEqual(res["ketqua"], "Đạt")

        # Upgrade course B-CM has days=0
        st_up = {
            "mahv": "HV_UP",
            "hoten": "TRAN C",
            "hang": "B-CM",
            "quangduong": 210.0,
            "thoigian": 5.0,
            "thoigian_dem": 1.0,
            "songay_str": "1/2 ngày",
        }
        res_up = db.calculate_progress(st_up)
        self.assertTrue(res_up["songay_dat"])
        self.assertEqual(res_up["ketqua"], "Đạt")

    def test_whitespace_name_and_chronological_sort(self):
        db = database.StudentDatabase()
        db.students["A"] = db.calculate_progress({"mahv": "A", "hoten": "   ", "updated_at": "31/01/2026 10:00:00"})
        db.students["B"] = db.calculate_progress({"mahv": "B", "hoten": "NGUYEN AN", "updated_at": "02/11/2026 10:00:00"})
        by_name = db.get_all(sort_by="name")
        self.assertEqual(len(by_name), 2)
        by_upd = db.get_all(sort_by="updated")
        self.assertEqual(by_upd[0]["mahv"], "B")

    def test_concurrent_upsert_and_read_no_runtime_error(self):
        db = database.StudentDatabase()
        errors = []

        def writer(idx):
            try:
                for j in range(15):
                    db.upsert_student({"mahv": f"M{idx}_{j}", "hoten": f"HV {idx} {j}", "hang": "B"}, auto_save=False)
            except Exception as e:
                errors.append(e)

        def reader():
            try:
                for _ in range(20):
                    db.get_all()
                    db.get_statistics()
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=writer, args=(i,)) for i in range(4)] + [threading.Thread(target=reader) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])

    def test_import_excel_does_not_overwrite_hoten_with_mahv(self):
        db = database.StudentDatabase()
        xlsx = os.path.join(self.tmp_dir, "roster.xlsx")
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["STT", "Họ và tên", "Mã học viên", "Số CCCD", "Khóa"])
        ws.append([1, "LÊ MINH THẢO", "52001-20260101-000001", "052095002256", "CD_238B"])
        wb.save(xlsx)
        wb.close()

        res = db.import_roster_from_excel(xlsx)
        self.assertTrue(res["success"])
        self.assertEqual(res["count"], 1)
        st = db.get_roster_by_id("052095002256")
        self.assertEqual(st["hoten"], "LÊ MINH THẢO")
        self.assertEqual(st["mahv"], "52001-20260101-000001")


class TestParsersAndExports(unittest.TestCase):
    @staticmethod
    def _insert_vn_text(page, pos, text):
        font_path = r"C:\Windows\Fonts\arial.ttf"
        if os.path.exists(font_path):
            page.insert_text(pos, text, fontname="arialuni", fontfile=font_path, fontsize=10)
        else:
            page.insert_text(pos, text, fontsize=10)

    def test_phien_service_plate_not_confused_with_error_code(self):
        import fitz
        doc = fitz.open()
        page = doc.new_page()
        self._insert_vn_text(page, (50, 50), "Mã học viên: 52001-20260101-000001\nTên học viên: NGUYEN VAN A\nTên khóa học: CD_238B\nSố phiên hợp lệ: 5\nSố phiên lỗi: 0")
        page2 = doc.new_page()
        # Vẽ bảng thống kê để kiểm tra find_tables() không nhận nhầm biển số 77A15036 thành mã lỗi 503
        self._insert_vn_text(page2, (50, 40), "THỐNG KÊ CÁC PHIÊN BỊ LỖI")
        # Draw 2x3 table grid
        x_cols = [50, 150, 280, 420]
        y_rows = [60, 85, 110]
        for y in y_rows:
            page2.draw_line((x_cols[0], y), (x_cols[-1], y))
        for x in x_cols:
            page2.draw_line((x, y_rows[0]), (x, y_rows[-1]))
        self._insert_vn_text(page2, (55, 77), "Mã lỗi")
        self._insert_vn_text(page2, (155, 77), "Biển số")
        self._insert_vn_text(page2, (285, 77), "Trạng thái")
        self._insert_vn_text(page2, (55, 102), "0")
        self._insert_vn_text(page2, (155, 102), "77A15036")
        self._insert_vn_text(page2, (285, 102), "Nhận diện 98.0%")
        pdf_bytes = doc.tobytes()
        doc.close()

        res = phien_service.analyze_phien_pdf(pdf_bytes)
        self.assertTrue(res["success"])
        self.assertEqual(res["khoa"], "CD_238B")
        # Biển số 77A15036 không được nhận nhầm thành mã lỗi 503
        for e in res["error_sessions"]:
            self.assertNotEqual(e["ma_loi"], "503")

    def test_phien_service_detects_real_503_and_permanent_error(self):
        import fitz
        doc = fitz.open()
        p1 = doc.new_page()
        self._insert_vn_text(p1, (50, 50), "Mã học viên: 52001-1\nPhiên #1\nBiển số\n77A15036\nThời gian\n08:00 - 08:30\nQuãng đường\n10.0 km\nTỉ lệ nhận diện\n95.0%\nMã phản hồi TC: 503\nChưa lên TC")
        self._insert_vn_text(p1, (50, 300), "Phiên #2\nBiển số: 81A10322\nThời gian: 09:00 - 09:03\nQuãng đường: 1.0 km\nMã phản hồi TC: B-0015\nY/C CHẠY BÙ\nKhông lên TC")
        pdf_bytes = doc.tobytes()
        doc.close()

        res = phien_service.analyze_phien_pdf(pdf_bytes)
        self.assertTrue(res["success"])
        self.assertEqual(len(res["error_sessions"]), 2)
        self.assertIn("77A15036", res["recoverable_cars"])
        self.assertTrue(res["has_permanent_error"])

    def test_phien_service_ignores_table_ii_above_section_iii_and_spaced_pct(self):
        import fitz

        for same_page_no_err in (True, False):
            doc = fitz.open()
            p1 = doc.new_page(width=595, height=842)
            self._insert_vn_text(p1, (50, 50), "Mã học viên: 52001-20261105-000113\nTên học viên: CHE MINH LOC\n2\nĐã lên TC")
            # Bảng II nằm phía trên tiêu đề Mục III
            x_cols = [50, 110, 260, 380, 540]
            y_rows = [140, 170, 200]
            for y in y_rows:
                p1.draw_line((x_cols[0], y), (x_cols[-1], y))
            for x in x_cols:
                p1.draw_line((x, y_rows[0]), (x, y_rows[-1]))
            self._insert_vn_text(p1, (55, 160), "STT")
            self._insert_vn_text(p1, (115, 160), "Phiên đào tạo")
            self._insert_vn_text(p1, (265, 160), "Biển số")
            self._insert_vn_text(p1, (385, 160), "Trạng thái")
            self._insert_vn_text(p1, (55, 190), "4")
            self._insert_vn_text(p1, (115, 190), "16:47 -18:22(21/12/26)")
            self._insert_vn_text(p1, (265, 190), "77A32212")
            self._insert_vn_text(p1, (385, 190), "Đã lên TC Nhận diện 100 .0%")
            self._insert_vn_text(p1, (50, 260), "III, THỐNG KÊ CÁC PHIÊN BỊ LỖI VÀ NGUYÊN NHÂN LỖI")
            if same_page_no_err:
                self._insert_vn_text(p1, (50, 285), "Không có phiên lỗi")
            else:
                p2 = doc.new_page(width=595, height=842)
                self._insert_vn_text(p2, (50, 60), "Không có phiên lỗi")
            pdf_bytes = doc.tobytes()
            doc.close()

            res = phien_service.analyze_phien_pdf(pdf_bytes)
            self.assertTrue(res["success"])
            self.assertEqual(res["so_phien_loi"], 0)
            self.assertEqual(res["error_sessions"], [])
            self.assertEqual(res["recoverable_cars"], [])
            self.assertFalse(res["has_permanent_error"])
            self.assertEqual(res["so_phien_hople"], 2)

    def test_phien_service_parses_spaced_pct_and_deduplicates_table_iii(self):
        import fitz

        doc = fitz.open()
        p1 = doc.new_page(width=595, height=842)
        self._insert_vn_text(p1, (50, 50), "Mã học viên: 52001-20261012-000052\nSố phiên lỗi: 1")
        self._insert_vn_text(p1, (50, 120), "III, THỐNG KÊ CÁC PHIÊN BỊ LỖI VÀ NGUYÊN NHÂN LỖI")
        x_cols = [50, 140, 280, 390, 540]
        y_rows = [145, 175, 205]
        for y in y_rows:
            p1.draw_line((x_cols[0], y), (x_cols[-1], y))
        for x in x_cols:
            p1.draw_line((x, y_rows[0]), (x, y_rows[-1]))
        self._insert_vn_text(p1, (55, 165), "Mã lỗi")
        self._insert_vn_text(p1, (145, 165), "Phiên đào tạo")
        self._insert_vn_text(p1, (285, 165), "Biển số")
        self._insert_vn_text(p1, (395, 165), "Trạng thái")
        self._insert_vn_text(p1, (145, 195), "13:13 -16:11(18/11/26)")
        self._insert_vn_text(p1, (285, 195), "76A33872(tđ)")
        self._insert_vn_text(p1, (395, 195), "Chưa lên TC Nhận diện 89 .7%")

        p2 = doc.new_page(width=595, height=842)
        self._insert_vn_text(
            p2,
            (50, 50),
            "CHI TIẾT TỪNG PHIÊN & LỘ TRÌNH\nPhiên #1\n18/11/2026 13:13-16:11\nChưa lên TC\nBiển số\n76A33872 (tđ)\nThời gian\n2h58\nQuãng đường\n107.96 km\nTỉ lệ nhận diện\n89.7% (35/39 ảnh)",
        )
        pdf_bytes = doc.tobytes()
        doc.close()

        class _FakeTable:
            bbox = (50.0, 145.0, 540.0, 205.0)

            @staticmethod
            def extract():
                return [
                    ["Mã lỗi", "Phiên đào tạo", "Biển số", "Trạng thái"],
                    ["", "13:13 -16:11(18/11/26)", "76A33872(tđ)", "ChưalênTC\nNhận diện 89 .7%"],
                ]

        def _fake_find_tables(self_page, *args, **kwargs):
            return [_FakeTable()] if self_page.number == 0 else []

        # Tránh phụ thuộc cách arial.ttf tách glyph dấu '.' xuống dòng khi find_tables() trích xuất PDF tự dựng
        with patch.object(phien_service.fitz.Page, "find_tables", _fake_find_tables):
            res = phien_service.analyze_phien_pdf(pdf_bytes)
        self.assertTrue(res["success"])
        self.assertEqual(res["so_phien_loi"], 1)
        self.assertEqual(len(res["error_sessions"]), 1)
        self.assertEqual(res["error_sessions"][0]["ma_loi"], "103")
        self.assertAlmostEqual(res["error_sessions"][0]["nhan_dien_pct"], 89.7)
        self.assertEqual(res["recoverable_cars"], ["76A33872"])

    def test_auto_sync_disabled_blocks_worker_and_queue(self):
        import app as dat_app

        self.assertFalse(dat_app.auto_sync_enabled)

        orig_pid = dat_app._worker_booted_pid
        orig_testing = os.environ.get("DAT_TESTING")
        try:
            dat_app._worker_booted_pid = None
            os.environ.pop("DAT_TESTING", None)
            with patch.object(dat_app.auto_sync_mgr, "start_worker") as m_start, \
                 patch.object(dat_app, "start_self_ping_worker"), \
                 patch.object(dat_app, "start_periodic_cleanup_worker"), \
                 patch.object(dat_app, "start_auto_cloud_sync_worker"), \
                 patch.object(dat_app.threading, "Thread"), \
                 patch.object(dat_app.ds, "_ensure_gateway_session_id", create=True):
                dat_app.ensure_worker_background_services()
                m_start.assert_not_called()
        finally:
            dat_app._worker_booted_pid = orig_pid
            if orig_testing is None:
                os.environ.pop("DAT_TESTING", None)
            else:
                os.environ["DAT_TESTING"] = orig_testing

        tmp_pdf = os.path.join(tempfile.gettempdir(), "test_autosync_disabled.pdf")
        with open(tmp_pdf, "wb") as f:
            f.write(b"%PDF-1.4\n")
        try:
            st = {"mahv": "52001-20261105-000113", "hoten": "TEST", "pdf_url": "https://example.com/a.pdf"}
            fake_analysis = {
                "success": True,
                "so_phien_hople": 1,
                "so_phien_loi": 1,
                "has_permanent_error": False,
                "recoverable_cars": ["77A32212"],
                "permanent_reasons": [],
                "error_sessions": [{"ma_loi": "103", "biensoxe": "77A32212"}],
            }
            with patch.object(dat_app, "fetch_pdf_file", return_value=(tmp_pdf, None)), \
                 patch.object(dat_app.phien_service, "analyze_phien_pdf", return_value=fake_analysis), \
                 patch.object(dat_app.db, "upsert_student", side_effect=lambda obj, auto_save=True: dict(obj)), \
                 patch.object(dat_app.auto_sync_mgr, "add_to_queue") as m_add:
                dat_app.ensure_phien_evaluated(dict(st), auto_save=False)
                m_add.assert_not_called()
        finally:
            if os.path.exists(tmp_pdf):
                os.remove(tmp_pdf)

    def test_totnghiep_none_thoigian_thieu_and_pdf_close(self):
        st = {
            "hoten": "TEST",
            "quangduong": 100.0,
            "target_km": 810.0,
            "quangduong_dat": False,
            "thoigian": 5.0,
            "target_gio": 20.0,
            "thoigian_dat": False,
            "thoigian_thieu": None,
            "thoigian_dem_dat": False,
            "thoigian_tudong_dat": False,
            "songay_dat": False,
        }
        out = totnghiep_service.evaluate_student(st, tempfile.gettempdir())
        self.assertEqual(out["dieukien_totnghiep"], "Không")

        import fitz
        tmp_pdf = os.path.join(tempfile.gettempdir(), "test_lt_close.pdf")
        doc = fitz.open()
        doc.new_page().insert_text((50, 50), "Phân Xe: 77A-241.56\nKhóa: CD_15C1")
        doc.save(tmp_pdf)
        doc.close()
        car = totnghiep_service.extract_car_from_lythuyet_pdf(tmp_pdf)
        self.assertEqual(car, "77A24156")
        os.remove(tmp_pdf)  # Verifies file handle was closed on Windows

    def test_image_extractor_preserves_vietnamese_names(self):
        self.assertEqual(image_extractor.clean_student_name("NGUYỄN VĂN SƠN"), "NGUYỄN VĂN SƠN")
        self.assertEqual(image_extractor.clean_student_name("TRẦN THÁI TRUNG THẮNG"), "TRẦN THÁI TRUNG THẮNG")
        self.assertEqual(image_extractor.clean_student_name("NGUYỄN ĐĂNG KHOA"), "NGUYỄN ĐĂNG KHOA")
        self.assertEqual(image_extractor.clean_student_name("CỘNG HÒA XÃ HỘI"), "")
        self.assertEqual(image_extractor.format_student_name("NGUYỄN VĂN THẮNG"), "NGUYỄN VĂN THẮNG")
        self.assertEqual(image_extractor.format_student_name("PHAMDANGKHOI"), "PHẠM ĐĂNG KHÔI")

    def test_export_excel_formula_injection_and_none_fields(self):
        tmp_xlsx = os.path.join(tempfile.gettempdir(), "test_export_safe.xlsx")
        students = [{
            "mahv": "52001-1",
            "hoten": "=CMD()",
            "khoa": "KHOA_DAI_HON_BA_MUOI_KY_TU_SO_1",
            "quangduong": None,
            "thoigian": "",
            "overall_pct": None,
            "totnghiep_failing": None,
            "note": "- thiếu học phí",
        }, {
            "mahv": "52001-2",
            "hoten": "NGUYEN B",
            "khoa": "KHOA_DAI_HON_BA_MUOI_KY_TU_SO_2",
            "quangduong": 500,
            "thoigian": 10,
            "overall_pct": 50.0,
        }]
        out = export_excel.export_students_to_excel(students, output_path=tmp_xlsx)
        wb = openpyxl.load_workbook(out)
        ws = wb["Tất_Cả_Học_Viên"]
        self.assertEqual(ws["C6"].value, "'=CMD()")
        self.assertEqual(ws["V6"].value, "'- thiếu học phí")
        wb.close()
        os.remove(tmp_xlsx)


class TestDiscordAndFlask(unittest.TestCase):
    def test_discord_parsers_and_timeouts(self):
        svc = discord_service.DiscordDATService(token="fake_token")
        embed = {
            "fields": [
                {"name": "Họ tên", "value": "**NGUYỄN VĂN A**"},
                {"name": "Khoá học", "value": "`CD_238B`"},
                {"name": "Kết quả", "value": "Chưa Đạt"},
            ]
        }
        parsed = svc.parse_embed_data(embed)
        self.assertEqual(parsed["hoten"], "NGUYỄN VĂN A")
        self.assertEqual(parsed["khoa"], "CD_238B")
        self.assertEqual(parsed["ketqua"], "Chưa Đạt")

        # Verify timeout returns success: False instead of false-positive True
        ok_resp = MagicMock(status_code=204, text="")
        empty_poll = MagicMock(status_code=200)
        empty_poll.json.return_value = []
        with patch.object(svc, "send_interaction", return_value=ok_resp), \
             patch.object(svc.session, "get", return_value=empty_poll):
            r_sync = svc.sync_course("CD_238B", timeout_sec=0.1)
            self.assertFalse(r_sync["success"])
            r_dk = svc.send_daykhoa("CD_238B", "77A24156", timeout_sec=0.1)
            self.assertFalse(r_dk["success"])
            r_db = svc.send_dongbo("52001-1", "77A24156", timeout_sec=0.1)
            self.assertFalse(r_db["success"])
            r_cab = svc.upload_cabin("52001-1", b"fakeimg", timeout_sec=0.1)
            self.assertFalse(r_cab["success"])

    def test_sync_course_ignores_pending_and_detects_error_text(self):
        import time as _time
        svc = discord_service.DiscordDATService(token="fake_token_12345678901234567890")
        ok_resp = MagicMock(status_code=204, text="")
        base_id = int((_time.time() + 10.0) * 1000 - 1420070400000) << 22
        svc.latest_msg_id = str(base_id - 1000)
        svc._latest_msg_ts = _time.time()

        # 1) Pending message ignored, final success message accepted
        poll_pending_then_ok = [
            MagicMock(status_code=200, json=lambda: [
                {
                    "id": str(base_id + 1),
                    "author": {"id": discord_service.APP_ID, "username": "NLTB_Bot"},
                    "interaction": {"name": "capnhatkhoa"},
                    "content": "⏳ Đang cập nhật khóa CD_113B.01...",
                    "embeds": [],
                }
            ]),
            MagicMock(status_code=200, json=lambda: [
                {
                    "id": str(base_id + 2),
                    "author": {"id": discord_service.APP_ID, "username": "NLTB_Bot"},
                    "interaction": {"name": "capnhatkhoa"},
                    "content": "✅ Cập nhật khóa CD_113B.01 thành công",
                    "embeds": [],
                }
            ]),
        ]
        with patch.object(svc, "send_interaction", return_value=ok_resp), \
             patch.object(svc.session, "get", side_effect=poll_pending_then_ok):
            r_ok = svc.sync_course("CD_113B.01", timeout_sec=2.0)
            self.assertTrue(r_ok["success"])
            self.assertIn("thành công", r_ok["message"].lower())

        # 2) Error text containing 'cập nhật khóa' must NOT be treated as success
        svc.latest_msg_id = str(base_id + 2)
        poll_err = MagicMock(status_code=200)
        poll_err.json.return_value = [
            {
                "id": str(base_id + 3),
                "author": {"id": discord_service.APP_ID, "username": "NLTB_Bot"},
                "interaction": {"name": "capnhatkhoa"},
                "content": "Lỗi cập nhật khóa CD_113B.01: Không tìm thấy dữ liệu",
                "embeds": [],
            }
        ]
        with patch.object(svc, "send_interaction", return_value=ok_resp), \
             patch.object(svc.session, "get", return_value=poll_err):
            r_err = svc.sync_course("CD_113B.01", timeout_sec=1.0)
            self.assertFalse(r_err["success"])
            self.assertIn("Không tìm thấy dữ liệu", r_err["error"])

    def test_http_request_wall_timeout_unblocks_and_resets_session(self):
        import time as _time
        import requests
        svc = discord_service.DiscordDATService(token="fake_token_12345678901234567890")
        sess = svc._get_thread_session()
        def _hang(*args, **kwargs):
            _time.sleep(2.0)
            return MagicMock(status_code=200)
        with patch.object(sess, "request", side_effect=_hang):
            t0 = _time.time()
            with self.assertRaises(requests.exceptions.Timeout):
                svc._http_request("GET", "https://discord.com/api/v9/users/@me", wall_timeout=0.15)
            self.assertLess(_time.time() - t0, 0.8)
            self.assertIsNone(getattr(svc._thread_local, "session", None))

    def test_http_request_retries_on_remote_disconnected_with_fresh_session(self):
        import http.client
        import requests
        svc = discord_service.DiscordDATService(token="fake_token_12345678901234567890")
        sess1 = MagicMock()
        sess1.request.side_effect = requests.exceptions.ConnectionError(
            ("Connection aborted.", http.client.RemoteDisconnected("Remote end closed connection without response"))
        )
        sess2 = MagicMock()
        ok_resp = MagicMock(status_code=204)
        sess2.request.return_value = ok_resp

        sessions = [sess1, sess2]
        def _fake_get_sess():
            cur = getattr(svc._thread_local, "session", None)
            if cur is None:
                cur = sessions.pop(0)
                svc._thread_local.session = cur
            return cur

        with patch.object(svc, "_get_thread_session", side_effect=_fake_get_sess):
            resp = svc._http_request("POST", "https://discord.com/api/v9/interactions", wall_timeout=2.0)
            self.assertIs(resp, ok_resp)
            self.assertEqual(sess1.request.call_count, 1)
            self.assertEqual(sess2.request.call_count, 1)
            sess1.close.assert_called_once()

    def test_thread_session_refreshes_after_idle_and_formats_send_error(self):
        import time as _time
        import http.client
        import requests
        svc = discord_service.DiscordDATService(token="fake_token_12345678901234567890")
        sess_old = svc._get_thread_session()
        svc._thread_local.last_used_ts = _time.time() - 30.0
        sess_new = svc._get_thread_session()
        self.assertIsNot(sess_old, sess_new)

        conn_err = requests.exceptions.ConnectionError(
            ("Connection aborted.", http.client.RemoteDisconnected("Remote end closed connection without response"))
        )
        self.assertIn("tạm thời bị ngắt", svc._format_send_error(conn_err))
        self.assertIn("timeout", svc._format_send_error(requests.exceptions.Timeout("timed out")).lower())

    def test_query_student_force_does_not_hang_behind_stale_inflight(self):
        import time as _time
        svc = discord_service.DiscordDATService(token="fake_token_12345678901234567890")
        stale_ev = threading.Event()
        svc._in_flight_queries["dat:hv_stale"] = (stale_ev, [None], _time.time() - 5.0)
        with patch.object(svc, "_do_query_student", return_value={"success": True, "data": [{"mahv": "HV_STALE"}]}):
            t0 = _time.time()
            res = svc.query_student("HV_STALE", command="dat", timeout_sec=5, force=True)
            self.assertLess(_time.time() - t0, 0.5)
            self.assertTrue(res["success"])
        self.assertFalse(svc.session.trust_env)
        self.assertFalse(svc._get_thread_session().trust_env)

    def test_flask_daykhoa_no_unbound_local_error(self):
        import app as dat_app
        client = dat_app.app.test_client()
        resp = client.get("/api/ping")
        self.assertEqual(resp.status_code, 200)

        resp_dk = client.post("/api/query", json={"query": "KHONG_TON_TAI_99999", "type": "daykhoa"})
        self.assertEqual(resp_dk.status_code, 200)
        payload = resp_dk.get_json()
        self.assertFalse(payload["success"])

    def test_keep_warm_working_hours_vn_window(self):
        from datetime import datetime, timezone
        import app as dat_app

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("KEEP_WARM_ENABLED", None)
            os.environ.pop("KEEP_WARM_START_HOUR", None)
            os.environ.pop("KEEP_WARM_END_HOUR", None)
            # 05:59 VN = 22:59 UTC hôm trước -> False
            self.assertFalse(dat_app._is_keep_warm_window(datetime(2026, 12, 20, 22, 59, tzinfo=timezone.utc)))
            # 06:00 VN = 23:00 UTC hôm trước -> True
            self.assertTrue(dat_app._is_keep_warm_window(datetime(2026, 12, 20, 23, 0, tzinfo=timezone.utc)))
            # 14:30 VN = 07:30 UTC -> True
            self.assertTrue(dat_app._is_keep_warm_window(datetime(2026, 12, 21, 7, 30, tzinfo=timezone.utc)))
            # 21:59 VN = 14:59 UTC -> True
            self.assertTrue(dat_app._is_keep_warm_window(datetime(2026, 12, 21, 14, 59, tzinfo=timezone.utc)))
            # 22:00 VN = 15:00 UTC -> False
            self.assertFalse(dat_app._is_keep_warm_window(datetime(2026, 12, 21, 15, 0, tzinfo=timezone.utc)))
            # 02:00 VN = 19:00 UTC hôm trước -> False
            self.assertFalse(dat_app._is_keep_warm_window(datetime(2026, 12, 20, 19, 0, tzinfo=timezone.utc)))

        # KEEP_WARM_ENABLED=0 -> False kể cả lúc 10:00 VN (03:00 UTC)
        with patch.dict(os.environ, {"KEEP_WARM_ENABLED": "0"}):
            self.assertFalse(dat_app._is_keep_warm_window(datetime(2026, 12, 21, 3, 0, tzinfo=timezone.utc)))

        # Tùy chỉnh 07:00 - 18:00 VN
        with patch.dict(os.environ, {"KEEP_WARM_START_HOUR": "7", "KEEP_WARM_END_HOUR": "18"}):
            # 06:59 VN = 23:59 UTC hôm trước -> False
            self.assertFalse(dat_app._is_keep_warm_window(datetime(2026, 12, 20, 23, 59, tzinfo=timezone.utc)))
            # 07:00 VN = 00:00 UTC -> True
            self.assertTrue(dat_app._is_keep_warm_window(datetime(2026, 12, 21, 0, 0, tzinfo=timezone.utc)))
            # 18:00 VN = 11:00 UTC -> False
            self.assertFalse(dat_app._is_keep_warm_window(datetime(2026, 12, 21, 11, 0, tzinfo=timezone.utc)))

    def test_hf_space_cloud_relay_and_iframe_headers(self):
        import app as dat_app
        import discord_service

        with patch.dict(os.environ, {"SPACE_ID": "user/dat-manager-pro"}, clear=False):
            os.environ.pop("RENDER", None)
            os.environ.pop("RENDER_EXTERNAL_URL", None)
            os.environ.pop("DISCORD_API_BASE", None)
            svc = discord_service.DiscordDATService(token="t")
            self.assertTrue(svc._is_cloud)
            self.assertEqual(svc._get_custom_api_base(), svc.DEFAULT_CLOUD_DISCORD_API_BASE)

            client = dat_app.app.test_client()
            resp = client.get("/api/ping")
            self.assertEqual(resp.status_code, 200)
            csp = resp.headers.get("Content-Security-Policy", "")
            self.assertIn("https://huggingface.co", csp)
            self.assertNotEqual(resp.headers.get("X-Frame-Options"), "SAMEORIGIN")

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SPACE_ID", None)
            os.environ.pop("SPACE_HOST", None)
            client = dat_app.app.test_client()
            resp = client.get("/api/ping")
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.headers.get("X-Frame-Options"), "SAMEORIGIN")

    def test_job_manager_and_health_and_pin_auth(self):
        import time as _time
        import base64
        import app as dat_app
        import job_manager

        jm = job_manager.JobManager()
        def sample_task(progress):
            progress(done=1, total=2, current="HV1", message="Step 1")
            return {"success": True, "message": "Done all"}
        jid = jm.start_job("test", sample_task, total=2)
        for _ in range(30):
            j = jm.get_job(jid)
            if j and j["status"] == "completed":
                break
            _time.sleep(0.05)
        self.assertEqual(jm.get_job(jid)["status"], "completed")

        client = dat_app.app.test_client()
        with patch.object(dat_app.ds, "is_connected", return_value=True):
            h = client.get("/api/health")
            self.assertEqual(h.status_code, 200)
            hd = h.get_json()
            self.assertEqual(hd["status"], "ok")
            self.assertIn("over_1mb_blob_mode", hd)
            self.assertIn("cloud_sync", hd)
            self.assertIn("discord_gateway", hd)

            # Test async /api/sync_course returns job_id immediately
            with patch.object(dat_app.ds, "sync_course", return_value={"success": True, "message": "OK"}):
                rs = client.post("/api/sync_course", json={"courses": ["CD_238B"], "async": True})
                self.assertEqual(rs.status_code, 200)
                rsd = rs.get_json()
                self.assertTrue(rsd["async"])
                self.assertTrue(rsd["job_id"])
                for _ in range(30):
                    jr = client.get(f"/api/jobs/{rsd['job_id']}").get_json()
                    if jr["job"]["status"] == "completed":
                        break
                    _time.sleep(0.05)
                self.assertEqual(jr["job"]["status"], "completed")

        # Test optional APP_ACCESS_PIN protection
        with patch.dict(os.environ, {"APP_ACCESS_PIN": "9876"}):
            st0 = client.get("/api/auth/status").get_json()
            self.assertTrue(st0["pin_enabled"])
            self.assertFalse(st0["authenticated"])
            denied = client.get("/api/students")
            self.assertEqual(denied.status_code, 401)
            bad = client.post("/api/auth/login", json={"pin": "0000"})
            self.assertEqual(bad.status_code, 401)
            ok = client.post("/api/auth/login", json={"pin": "9876"})
            self.assertEqual(ok.status_code, 200)
            allowed = client.get("/api/ping")
            self.assertEqual(allowed.status_code, 200)
            client.post("/api/auth/logout")

        # Test >1MB GitHub Contents API empty content -> Git Blobs API fallback
        b64_payload = base64.b64encode(json.dumps({"HV1": {"hoten": "A"}}).encode("utf-8")).decode("ascii")
        resp_contents = MagicMock(status_code=200)
        resp_contents.json.return_value = {"content": "", "sha": "abc123"}
        resp_blob = MagicMock(status_code=200)
        resp_blob.json.return_value = {"content": b64_payload}
        with patch.object(dat_app.requests, "get", side_effect=[resp_contents, resp_blob]):
            fetched = dat_app._fetch_github_json("data/students.json", {})
            self.assertEqual(fetched, {"HV1": {"hoten": "A"}})

    def test_teacher_sync_and_sync_service_and_13row_pdf(self):
        import io
        import fitz
        from PIL import Image
        import teacher_sync_service
        import sync_service

        # 1. Course filtering & hang detection
        self.assertTrue(teacher_sync_service.is_course_allowed("CD_238B")[0])
        self.assertFalse(teacher_sync_service.is_course_allowed("CD_236B")[0])
        self.assertTrue(teacher_sync_service.is_course_allowed("CD_110B.01")[0])
        self.assertFalse(teacher_sync_service.is_course_allowed("CD_108B.01")[0])
        self.assertTrue(teacher_sync_service.is_course_allowed("CD_14C1")[0])
        self.assertFalse(teacher_sync_service.is_course_allowed("CD_13C1")[0])
        self.assertFalse(teacher_sync_service.is_course_allowed("CD_130C")[0])
        self.assertFalse(teacher_sync_service.is_course_allowed("CD_05CE")[0])

        self.assertEqual(teacher_sync_service.detect_hang_from_course("B LÊN CM"), "B-CM")
        self.assertEqual(teacher_sync_service.detect_hang_from_course("C LÊN D"), "C-D")
        self.assertEqual(teacher_sync_service.detect_hang_from_course("C LÊN E"), "C-E")
        self.assertEqual(teacher_sync_service.detect_hang_from_course("CD_110B.01"), "B.01")
        self.assertEqual(teacher_sync_service.detect_hang_from_course("CD_15C1"), "C1")

        # 2. parse_course_students banner above header + phone not grabbed as CCCD
        fake_rows = [
            ["DANH SÁCH GV PHỤ TRÁCH", "", "", "", ""],
            ["STT", "Họ và tên", "GV", "SĐT", "Ngày sinh", "Mã HV"],
            ["1", "LÊ VĂN TEST", "Trần Thái Trung Thắng", "912345678", "01/01/2000", "52001-20260101-000099"],
        ]
        with patch.object(teacher_sync_service, "fetch_csv", return_value=fake_rows):
            parsed_st = teacher_sync_service.parse_course_students({"course": "CD_238B", "sheet_id": "s1"}, "Trần Thái Trung Thắng")
            self.assertEqual(len(parsed_st), 1)
            self.assertEqual(parsed_st[0]["hoten"], "LÊ VĂN TEST")
            self.assertEqual(parsed_st[0]["cccd"], "")  # 9-digit phone 912345678 not falsely grabbed as CCCD
            self.assertEqual(parsed_st[0]["mahv"], "52001-20260101-000099")

        # 3. sync_service recovers stuck 'syncing' task on load + clean_plate
        self.assertEqual(sync_service.clean_plate("77A-241.56 (TĐ)"), "77A24156")
        tmp_q = os.path.join(tempfile.gettempdir(), "test_sync_q.json")
        orig_q = sync_service.QUEUE_FILE
        sync_service.QUEUE_FILE = tmp_q
        try:
            with open(tmp_q, "w", encoding="utf-8") as f:
                json.dump({"T1": {"task_id": "T1", "mahv": "52001-1", "biensoxe": "77A24156", "status": "syncing"}}, f)
            mgr = sync_service.AutoSyncManager()
            self.assertEqual(mgr.queue["T1"]["status"], "pending")
        finally:
            sync_service.QUEUE_FILE = orig_q
            if os.path.exists(tmp_q):
                os.remove(tmp_q)

        # 4. totnghiep_service 13-row synthetic PDF (12 green checks + 1 exempt red X on hinh_cabin)
        buf = io.BytesIO()
        Image.new("RGB", (12, 12), (0, 200, 0)).save(buf, format="PNG")
        img_bytes = buf.getvalue()
        tmp_pdf = os.path.join(tempfile.gettempdir(), "test_13rows.pdf")
        doc = fitz.open()
        page = doc.new_page(width=595, height=842)
        for idx, (key, name, y_pos, is_ex) in enumerate(totnghiep_service.ROW_DEFINITIONS):
            x0 = 350 if key == "hinh_cabin" else 280
            page.insert_image(fitz.Rect(x0, y_pos, x0 + 14, y_pos + 14), stream=img_bytes)
        doc.save(tmp_pdf)
        doc.close()
        try:
            ev = totnghiep_service.evaluate_pdf_file(tmp_pdf)
            self.assertTrue(ev["is_dat"])
            self.assertEqual(ev["ketqua_totnghiep"], "Đạt")
            self.assertEqual(ev["details"]["hinh_cabin"]["status"], "FAIL")
            self.assertTrue(ev["details"]["hinh_cabin"]["exempt"])
        finally:
            os.remove(tmp_pdf)

    def test_optimization_sse_payload_sync_and_guards(self):
        import time as _time
        import fitz
        import app as dat_app

        # 1. SSE /api/events must stream immediately and skip gzip even with Accept-Encoding: gzip
        client = dat_app.app.test_client()
        dat_app.broadcast_live_event("ping_test", {"ok": True})
        sse_resp = client.get("/api/events", headers={"Accept-Encoding": "gzip"}, buffered=False)
        self.assertEqual(sse_resp.status_code, 200)
        self.assertIn("text/event-stream", sse_resp.headers.get("Content-Type", ""))
        self.assertNotIn("gzip", sse_resp.headers.get("Content-Encoding", ""))
        first_chunk = next(sse_resp.response)
        self.assertIn(b"keepalive", first_chunk)
        sse_resp.close()

        # 2. /api/students omits heavy totnghiep_details by default, honors include_details=1 & limit=1
        with dat_app.db._lock:
            orig_st = dict(dat_app.db.students)
            orig_r = dict(dat_app.db.roster)
            orig_del = set(dat_app.db.deleted_keys)
        try:
            with patch.object(dat_app.db, "_save"), \
                 patch.object(dat_app.db, "_save_roster"), \
                 patch.object(dat_app.db, "_save_deleted_keys"):
                dat_app.db.upsert_student({"mahv": "52001-T1", "hoten": "TEST ONE", "hang": "B"}, auto_save=False)
                dat_app.db.upsert_student({"mahv": "52001-T2", "hoten": "TEST TWO", "hang": "B"}, auto_save=False)

                r_slim = client.get("/api/students?limit=1")
                self.assertEqual(r_slim.status_code, 200)
                d_slim = r_slim.get_json()
                self.assertEqual(len(d_slim["students"]), 1)
                self.assertNotIn("totnghiep_details", d_slim["students"][0])

                r_full = client.get("/api/students?include_details=1")
                d_full = r_full.get_json()
                self.assertIn("totnghiep_details", d_full["students"][0])

                # 3. purge_deleted_records cleans both students & roster
                with dat_app.db._lock:
                    dat_app.db.deleted_keys.add("52001-t1")
                    purged = dat_app.db.purge_deleted_records(auto_save=False)
                self.assertGreaterEqual(purged, 1)
                self.assertIsNone(dat_app.db.find_student("52001-T1"))
        finally:
            with dat_app.db._lock:
                dat_app.db.students = orig_st
                dat_app.db.roster = orig_r
                dat_app.db.deleted_keys = orig_del

        # 4. totnghiep_service.evaluate_pdf_file returns xe_phan in single pass
        tmp_pdf = os.path.join(tempfile.gettempdir(), "test_single_pass_car.pdf")
        doc = fitz.open()
        doc.new_page().insert_text((50, 50), "Phân Xe: 81A-782.93")
        doc.save(tmp_pdf)
        doc.close()
        try:
            ev_car = totnghiep_service.evaluate_pdf_file(tmp_pdf)
            self.assertEqual(ev_car["xe_phan"], "81A78293")
        finally:
            os.remove(tmp_pdf)

        # 5. _advance_poll_cursor advances only when page is full
        svc = discord_service.DiscordDATService(token="fake_token_12345678901234567890")
        self.assertEqual(svc._advance_poll_cursor([{"id": "100"}, {"id": "200"}], "50", 10), "50")
        self.assertEqual(svc._advance_poll_cursor([{"id": str(i)} for i in range(100, 110)], "50", 10), "109")

        # 6. daykhoa Case 3 (/api/daykhoa) returns cleanly without NameError
        with dat_app.db._lock:
            orig_st2 = dict(dat_app.db.students)
        try:
            with dat_app.db._lock:
                dat_app.db.students["52001-DK3"] = {
                    "mahv": "52001-DK3", "hoten": "DK CASE3", "khoa": "CD_TEST_DK3",
                    "hang": "B", "totnghiep_has_pdf": True, "lythuyet_dat": True,
                    "lythuyet_status": "Đạt", "xe_phan": "77A12345"
                }
            with patch.object(dat_app.ds, "send_daykhoa", return_value={"success": True, "message": "OK"}), \
                 patch.object(dat_app.db, "_save"), \
                 patch.object(dat_app.db, "_save_roster"):
                dk_resp = client.post("/api/daykhoa", json={"courses": ["CD_TEST_DK3"]})
                self.assertEqual(dk_resp.status_code, 200)
                dk_json = dk_resp.get_json()
                self.assertTrue(dk_json["success"])
                self.assertEqual(dk_json["car_count"], 1)
        finally:
            with dat_app.db._lock:
                dat_app.db.students = orig_st2

        # 7. _merge_remote_into_local purges remotely deleted students and keeps newer local records
        with dat_app.db._lock:
            orig_st3 = dict(dat_app.db.students)
            orig_r3 = dict(dat_app.db.roster)
            orig_del3 = set(dat_app.db.deleted_keys)
        try:
            with dat_app.db._lock:
                dat_app.db.students = {
                    "52001-DEL": {"mahv": "52001-DEL", "hoten": "DA XOA", "hang": "B", "updated_at": "01/12/2026 10:00:00"},
                    "52001-NEW": {"mahv": "52001-NEW", "hoten": "LOCAL MOI", "hang": "B", "quangduong": 500.0, "updated_at": "04/12/2026 07:00:00"},
                }
                dat_app.db.roster = {"52001-DEL": {"mahv": "52001-DEL", "hoten": "DA XOA"}}
                dat_app.db.deleted_keys = set()

            def _fake_gh_json(path, hdrs):
                if "deleted_students" in path:
                    return ["52001-del"]
                if "roster" in path:
                    return {"52001-NEW": {"mahv": "52001-NEW", "hoten": "LOCAL MOI", "khoa": "CD_1"}}
                if "students" in path:
                    return {
                        "52001-DEL": {"mahv": "52001-DEL", "hoten": "DA XOA"},
                        "52001-NEW": {"mahv": "52001-NEW", "hoten": "LOCAL MOI", "quangduong": 100.0, "updated_at": "01/12/2026 10:00:00"},
                        "52001-ADD": {"mahv": "52001-ADD", "hoten": "MOI TU CLOUD", "hang": "B", "updated_at": "03/12/2026 12:00:00"},
                    }
                return None

            with patch.object(dat_app, "_fetch_github_json", side_effect=_fake_gh_json), \
                 patch.object(dat_app.db, "_save"), \
                 patch.object(dat_app.db, "_save_roster"), \
                 patch.object(dat_app.db, "_save_deleted_keys"):
                dat_app._merge_remote_into_local({})

            self.assertIsNone(dat_app.db.find_student("52001-DEL"))
            self.assertNotIn("52001-DEL", dat_app.db.roster)
            self.assertIsNotNone(dat_app.db.find_student("52001-ADD"))
            self.assertEqual(dat_app.db.find_student("52001-NEW")["quangduong"], 500.0)
        finally:
            with dat_app.db._lock:
                dat_app.db.students = orig_st3
                dat_app.db.roster = orig_r3
                dat_app.db.deleted_keys = orig_del3

        # 8. Discord 429 handling: B1 429 skips B2 when retry_after > 4s, and send_interaction retries short global 429
        svc429 = discord_service.DiscordDATService(token="fake_token_12345678901234567890")
        resp_429_long = MagicMock(status_code=429, text='{"message":"exceeding global rate limits","retry_after":12.0}')
        resp_429_long.json.return_value = {"retry_after": 12.0, "global": True}
        with patch.object(svc429, "_http_request", return_value=resp_429_long), \
             patch.object(svc429, "send_interaction") as mock_send:
            res_long = svc429._do_query_student("52001-1", command="dat", timeout_sec=5, force=True)
            self.assertFalse(res_long["success"])
            self.assertIn("429", res_long["error"])
            mock_send.assert_not_called()
            self.assertGreater(svc429._rate_limit_until, _time.time())

        svc429_short = discord_service.DiscordDATService(token="fake_token_12345678901234567890")
        resp_429_short = MagicMock(status_code=429, text='{"global":true,"retry_after":0.05}')
        resp_429_short.json.return_value = {"retry_after": 0.05, "global": True}
        resp_204 = MagicMock(status_code=204, text="")
        with patch.object(svc429_short, "_http_request", side_effect=[resp_429_short, resp_204]):
            r_retry = svc429_short.send_interaction({"type": 2})
            self.assertEqual(r_retry.status_code, 204)

        # 9. Discord 429 Cloudflare HTML fallback, X-RateLimit header pacing, and GET single-flight coalescing
        svc_cf = discord_service.DiscordDATService(token="fake_token_12345678901234567890")
        resp_html_429 = MagicMock(status_code=429, text="<html>Error 1015 Rate Limited</html>", headers={"Retry-After": "0.12"})
        resp_html_429.json.side_effect = ValueError("not json")
        ra_cf = svc_cf._record_429(resp_html_429, bucket="messages")
        self.assertAlmostEqual(ra_cf, 0.12, places=2)
        self.assertGreater(svc_cf._rl_global_until, _time.time())

        # Proactive X-RateLimit-Remaining=0 sets bucket cooldown without 429
        svc_hdr = discord_service.DiscordDATService(token="fake_token_12345678901234567890")
        resp_hdr_ok = MagicMock(status_code=200, headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset-After": "0.25"})
        svc_hdr._observe_rate_limit_headers(resp_hdr_ok, bucket="messages")
        self.assertGreater(svc_hdr._get_bucket_cooldown("messages"), 0.1)
        self.assertEqual(svc_hdr._get_bucket_cooldown("interactions"), 0.0)

        # 5 concurrent callers share exactly 1 HTTP GET via single-flight coalescing + cache
        svc_coal = discord_service.DiscordDATService(token="fake_token_12345678901234567890")
        call_count = {"n": 0}
        def _fake_get_msgs(method, url, **kwargs):
            call_count["n"] += 1
            _time.sleep(0.08)
            r = MagicMock(status_code=200, headers={})
            r.json.return_value = [{"id": "999999999999999999", "content": "ok"}]
            return r

        results_coal = []
        def _worker_coal():
            results_coal.append(svc_coal._fetch_channel_messages(limit=10, max_cache_age=2.0))

        with patch.object(svc_coal, "_http_request", side_effect=_fake_get_msgs):
            threads = [threading.Thread(target=_worker_coal) for _ in range(5)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=3.0)
        self.assertEqual(call_count["n"], 1)
        self.assertEqual(len(results_coal), 5)
        self.assertTrue(all(st == 200 and len(msgs) == 1 for st, msgs, _ in results_coal))

        # Adaptive wait budget: with timeout_sec=20, a 6s 429 (simulated via patched sleep) succeeds without error
        svc_6s = discord_service.DiscordDATService(token="fake_token_12345678901234567890")
        resp_429_6s = MagicMock(status_code=429, text='{"retry_after":6.0,"global":true}', headers={})
        resp_429_6s.json.return_value = {"retry_after": 6.0, "global": True}
        resp_204_ok = MagicMock(status_code=204, text="", headers={})
        with patch.object(discord_service.time, "sleep") as mock_sleep, \
             patch.object(svc_6s, "_http_request", side_effect=[resp_429_6s, resp_204_ok]):
            r_6s = svc_6s.send_interaction({"type": 2}, max_retry_wait=15.0)
            self.assertEqual(r_6s.status_code, 204)
            self.assertTrue(any(c.args and c.args[0] >= 6.0 for c in mock_sleep.call_args_list))

        # 10. Custom DISCORD_API_BASE relay rewrite & automatic multi-host rotation on 429
        svc_relay = discord_service.DiscordDATService(token="fake_token_12345678901234567890")
        with patch.dict(os.environ, {"DISCORD_API_BASE": "https://my-relay.workers.dev/"}):
            self.assertEqual(
                svc_relay._rewrite_discord_url("https://discord.com/api/v9/interactions"),
                "https://my-relay.workers.dev/api/v9/interactions",
            )
        with patch.dict(os.environ, {"DISCORD_API_BASE": ""}, clear=False):
            self.assertEqual(svc_relay._get_active_api_base(), "https://discord.com/api/v9")
            r_cf_429 = MagicMock(status_code=429, text="<html>Error 1015</html>", headers={})
            r_cf_429.json.side_effect = ValueError("html")
            svc_relay._record_429(r_cf_429, bucket="interactions")
            self.assertEqual(svc_relay._get_active_api_base(), "https://canary.discord.com/api/v9")
            self.assertEqual(svc_relay._last_429_detail["type"], "cloudflare_html_429")
            svc_relay._record_429(r_cf_429, bucket="interactions")
            self.assertEqual(svc_relay._get_active_api_base(), "https://ptb.discord.com/api/v9")
            # On Render Cloud without custom env, defaults automatically to Cloudflare Worker Relay
            svc_relay._is_cloud = True
            self.assertEqual(svc_relay._get_active_api_base(), "https://discord-api-relay.trungthang1999252.workers.dev/api/v9")


class TestCommercialUpgrades(unittest.TestCase):
    def setUp(self):
        import database
        import app as dat_app

        self.tmp_dir = tempfile.mkdtemp(prefix="dat_comm_test_")
        self.backup_dir = os.path.join(self.tmp_dir, "backups")
        os.makedirs(self.backup_dir, exist_ok=True)

        self.orig_db = dat_app.db
        self.patches = [
            patch.object(database, "DATA_DIR", self.tmp_dir),
            patch.object(database, "BACKUP_DIR", self.backup_dir),
            patch.object(database, "STUDENTS_FILE", os.path.join(self.tmp_dir, "students.json")),
            patch.object(database, "ROSTER_FILE", os.path.join(self.tmp_dir, "roster.json")),
            patch.object(database, "DELETED_FILE", os.path.join(self.tmp_dir, "deleted_students.json")),
            patch.object(database, "CONFIG_FILE", os.path.join(self.tmp_dir, "config.json")),
            patch.object(database, "SETTINGS_FILE", os.path.join(self.tmp_dir, "settings.json")),
            patch.object(database, "AUDIT_LOG_FILE", os.path.join(self.tmp_dir, "audit_log.json")),
        ]
        for p in self.patches:
            p.start()
        self.test_db = database.StudentDatabase()
        dat_app.db = self.test_db
        with dat_app._pin_rate_lock:
            dat_app._pin_login_attempts.clear()

        self.client = dat_app.app.test_client()

    def tearDown(self):
        import shutil
        import app as dat_app
        dat_app.db = self.orig_db
        for p in reversed(self.patches):
            p.stop()
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_white_label_settings_and_excel_org_name(self):
        import openpyxl
        import export_excel

        r0 = self.client.get("/api/settings")
        self.assertEqual(r0.status_code, 200)
        self.assertTrue(r0.get_json()["success"])

        r1 = self.client.post("/api/settings", json={
            "app_name": "TRUNG TÂM LÁI XE ABC PRO",
            "org_name": "TRUNG TÂM ĐÀO TẠO LÁI XE ABC",
            "org_short_name": "TT Lái Xe ABC",
            "brand_accent": "emerald",
            "org_hotline": "0909123456",
        })
        self.assertEqual(r1.status_code, 200)
        saved = r1.get_json()["settings"]
        self.assertEqual(saved["brand_accent"], "emerald")
        self.assertEqual(saved["org_name"], "TRUNG TÂM ĐÀO TẠO LÁI XE ABC")

        # Invalid accent falls back safely
        r_bad = self.client.post("/api/settings", json={"brand_accent": "invalid_color"})
        self.assertEqual(r_bad.status_code, 200)
        self.assertEqual(r_bad.get_json()["settings"]["brand_accent"], "blue")

        out_xlsx = os.path.join(self.tmp_dir, "wl_export.xlsx")
        export_excel.export_students_to_excel(
            [{"mahv": "52001-01", "hoten": "Nguyễn Văn Test", "khoa": "K01", "hang": "B", "quangduong": 100.0}],
            output_path=out_xlsx,
            org_name=saved["org_name"],
        )
        wb = openpyxl.load_workbook(out_xlsx)
        self.assertEqual(wb["Tất_Cả_Học_Viên"]["A1"].value, "TRUNG TÂM ĐÀO TẠO LÁI XE ABC")
        wb.close()

    def test_pbkdf2_pin_hashing_rate_limit_and_security_headers(self):
        import database
        import app as dat_app

        with patch.dict(os.environ, {"APP_ACCESS_PIN": ""}):
            r_set = self.client.post("/api/auth/set_pin", json={"pin": "2580"})
            self.assertEqual(r_set.status_code, 200)
            self.assertTrue(r_set.get_json()["pin_enabled"])

            with open(database.CONFIG_FILE, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            self.assertTrue(str(cfg.get("app_pin", "")).startswith("pbkdf2_sha256$"))
            self.assertNotEqual(cfg.get("app_pin"), "2580")

            # Verify security headers on normal response
            self.assertEqual(r_set.headers.get("X-Content-Type-Options"), "nosniff")
            self.assertEqual(r_set.headers.get("X-Frame-Options"), "SAMEORIGIN")
            self.assertEqual(r_set.headers.get("Referrer-Policy"), "strict-origin-when-cross-origin")

            self.client.post("/api/auth/logout")
            with dat_app._pin_rate_lock:
                dat_app._pin_login_attempts.clear()

            # Wrong attempts -> 401 x8, then 429 on 9th
            for _ in range(8):
                bad = self.client.post("/api/auth/login", json={"pin": "0000"})
                self.assertEqual(bad.status_code, 401)
            blocked = self.client.post("/api/auth/login", json={"pin": "2580"})
            self.assertEqual(blocked.status_code, 429)

            with dat_app._pin_rate_lock:
                dat_app._pin_login_attempts.clear()
            ok = self.client.post("/api/auth/login", json={"pin": "2580"})
            self.assertEqual(ok.status_code, 200)
            self.assertTrue(ok.get_json()["authenticated"])

    def test_etag_boot_id_and_backup_manager_and_path_traversal(self):
        import io
        self.test_db.upsert_student({
            "mahv": "52001-2026-001", "hoten": "Trần Văn A", "khoa": "K10", "hang": "B",
            "quangduong": 500.0, "thoigian": 12.0, "thoigian_dem": 1.0, "songay_dat": True,
        })
        r1 = self.client.get("/api/stats")
        self.assertEqual(r1.status_code, 200)
        etag1 = r1.headers.get("ETag")
        self.assertIn(self.test_db.boot_id, etag1)
        r_304 = self.client.get("/api/stats", headers={"If-None-Match": etag1})
        self.assertEqual(r_304.status_code, 304)

        # Simulate server restart -> new boot_id invalidates old ETag
        self.test_db.boot_id = "newboot9"
        r_fresh = self.client.get("/api/stats", headers={"If-None-Match": etag1})
        self.assertEqual(r_fresh.status_code, 200)

        # Reject invalid JSON upload
        bad_up = self.client.post(
            "/api/backup/upload",
            data={"file": (io.BytesIO(b'{"foo": "bar"}'), "bad.json")},
            content_type="multipart/form-data",
        )
        self.assertEqual(bad_up.status_code, 400)

        # Download bundle v4 and restore it
        r_bundle = self.client.get("/api/backup/download?bundle=1")
        self.assertEqual(r_bundle.status_code, 200)
        bundle_bytes = r_bundle.data
        bundle_json = json.loads(bundle_bytes.decode("utf-8"))
        self.assertEqual(bundle_json["format"], "dat_manager_bundle_v4")

        self.test_db.clear_all()
        self.assertEqual(len(self.test_db.students), 0)

        ok_up = self.client.post(
            "/api/backup/upload",
            data={"file": (io.BytesIO(bundle_bytes), "bundle.json")},
            content_type="multipart/form-data",
        )
        self.assertEqual(ok_up.status_code, 200)
        self.assertEqual(ok_up.get_json()["restored"], 1)
        self.assertTrue(any(fn.startswith("pre_restore_") for fn in os.listdir(self.backup_dir)))

        # List local backups & path traversal protection
        r_list = self.client.get("/api/backups/list")
        self.assertEqual(r_list.status_code, 200)
        b_files = [b["filename"] for b in r_list.get_json()["backups"]]
        self.assertTrue(any(fn.startswith("students_") or fn.startswith("pre_restore_") for fn in b_files))

        trav = self.client.post("/api/backups/restore_local", json={"filename": "../config.json"})
        self.assertEqual(trav.status_code, 400)

        target_fn = next(fn for fn in b_files if fn.startswith("pre_restore_") or fn.startswith("students_"))
        rest_ok = self.client.post("/api/backups/restore_local", json={"filename": target_fn})
        self.assertEqual(rest_ok.status_code, 200)
        self.assertTrue(rest_ok.get_json()["success"])

    def test_crm_care_audit_analytics_and_ui_assets(self):
        import app as dat_app

        self.test_db.upsert_student({
            "mahv": "52001-2026-099", "hoten": "Lê Thị B", "cccd": "052199000099",
            "khoa": "CD_240", "hang": "B", "quangduong": 750.0, "thoigian": 18.0,
            "thoigian_dem": 2.0, "thoigian_tudong": 2.0, "songay_dat": True,
        })
        r_care = self.client.get("/api/student/52001-2026-099/care")
        self.assertEqual(r_care.status_code, 200)
        care0 = r_care.get_json()["care"]
        self.assertIn("60.0 km", care0["reminder"]["text"])

        r_upd = self.client.post("/api/student/52001-2026-099/care", json={
            "phone": "0912 345 678",
            "tags": ["Ưu tiên thi", "Cần chạy đêm"],
            "note": "Hẹn thứ 7 chạy bù",
            "add_log": {"type": "zalo", "content": "Đã gửi nhắc 60km"},
        })
        self.assertEqual(r_upd.status_code, 200)
        care1 = r_upd.get_json()["care"]
        self.assertEqual(care1["phone"], "0912345678")
        self.assertEqual(len(care1["care_logs"]), 1)
        log_id = care1["care_logs"][0]["id"]

        r_del_log = self.client.delete(f"/api/student/52001-2026-099/care/{log_id}")
        self.assertEqual(r_del_log.status_code, 200)
        self.assertEqual(len(r_del_log.get_json()["care"]["care_logs"]), 0)

        r_analytics = self.client.get("/api/analytics")
        self.assertEqual(r_analytics.status_code, 200)
        an = r_analytics.get_json()["analytics"]
        self.assertEqual(an["overview"]["total"], 1)
        self.assertEqual(len(an["by_course"]), 1)
        self.assertIn("almost_done", an["alerts"])
        self.assertEqual(len(an["alerts"]["almost_done"]), 1)

        r_audit = self.client.get("/api/audit_logs?limit=20")
        self.assertEqual(r_audit.status_code, 200)
        self.assertTrue(any(l["action"] == "student_care" for l in r_audit.get_json()["logs"]))

        with patch.object(dat_app.ds, "is_connected", return_value=False):
            r_home = self.client.get("/")
        self.assertEqual(r_home.status_code, 200)
        html = r_home.get_data(as_text=True)
        self.assertIn("DAT MANAGER PRO", html)
        self.assertNotIn("commercial_pro.css", html)
        self.assertNotIn("commercial_pro.js", html)


class TestPdfViewerApi(unittest.TestCase):
    def setUp(self):
        import database
        import app as dat_app
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz

        self.tmp_dir = tempfile.mkdtemp(prefix="dat_pdf_test_")
        self.backup_dir = os.path.join(self.tmp_dir, "backups")
        self.downloads_dir = os.path.join(self.tmp_dir, "downloads")
        os.makedirs(self.backup_dir, exist_ok=True)
        os.makedirs(self.downloads_dir, exist_ok=True)

        self.sample_pdf_path = os.path.join(self.downloads_dir, "sample_lt.pdf")
        doc = fitz.open()
        try:
            p1 = doc.new_page(width=595, height=842)
            p1.insert_text((72, 72), "Trang 1 Bao cao Ly Thuyet")
            p2 = doc.new_page(width=595, height=842)
            p2.insert_text((72, 72), "Trang 2 Chi tiet")
            doc.save(self.sample_pdf_path)
        finally:
            doc.close()

        self.orig_db = dat_app.db
        self.patches = [
            patch.object(database, "DATA_DIR", self.tmp_dir),
            patch.object(database, "BACKUP_DIR", self.backup_dir),
            patch.object(database, "STUDENTS_FILE", os.path.join(self.tmp_dir, "students.json")),
            patch.object(database, "ROSTER_FILE", os.path.join(self.tmp_dir, "roster.json")),
            patch.object(database, "DELETED_FILE", os.path.join(self.tmp_dir, "deleted_students.json")),
            patch.object(database, "CONFIG_FILE", os.path.join(self.tmp_dir, "config.json")),
            patch.object(database, "SETTINGS_FILE", os.path.join(self.tmp_dir, "settings.json")),
            patch.object(database, "AUDIT_LOG_FILE", os.path.join(self.tmp_dir, "audit_log.json")),
            patch.object(database, "DOWNLOADS_DIR", self.downloads_dir),
            patch.object(dat_app, "DOWNLOADS_DIR", self.downloads_dir),
        ]
        for p in self.patches:
            p.start()

        self.test_db = database.StudentDatabase()
        self.test_db.upsert_student({
            "mahv": "HV_PDF_1",
            "hoten": "PHẠM NGỌC LIN",
            "cccd": "051202000905",
            "khoa": "CD_16C1",
            "hang": "B",
            "lythuyet_pdf_url": "https://cdn.example.com/lt.pdf",
            "lythuyet_pdf_filename": "sample_lt.pdf",
        })
        dat_app.db = self.test_db
        self.client = dat_app.app.test_client()
        with self.client.session_transaction() as sess:
            sess["dat_authed"] = True

    def tearDown(self):
        import shutil
        import app as dat_app
        dat_app.db = self.orig_db
        for p in reversed(self.patches):
            p.stop()
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_pdf_pages_and_page_image_endpoints(self):
        import app as dat_app

        with patch.object(dat_app, "fetch_pdf_file", return_value=(self.sample_pdf_path, None)):
            r_pages = self.client.get("/api/pdf_pages/lythuyet/HV_PDF_1")
            self.assertEqual(r_pages.status_code, 200)
            payload = r_pages.get_json()
            self.assertTrue(payload["success"])
            self.assertEqual(payload["page_count"], 2)

            r_img = self.client.get("/api/pdf_page_image/lythuyet/HV_PDF_1/0")
            self.assertEqual(r_img.status_code, 200)
            self.assertEqual(r_img.mimetype, "image/png")
            self.assertTrue(r_img.data.startswith(b"\x89PNG\r\n\x1a\n"))

            r_oob = self.client.get("/api/pdf_page_image/lythuyet/HV_PDF_1/5")
            self.assertEqual(r_oob.status_code, 404)

        r_bad_kind = self.client.get("/api/pdf_pages/invalid/HV_PDF_1")
        self.assertEqual(r_bad_kind.status_code, 400)

        r_missing = self.client.get("/api/pdf_pages/phien/MISSING_ID")
        self.assertEqual(r_missing.status_code, 404)

    def test_lythuyet_plate_extraction_daykhoa_isolation_and_pdf_sync(self):
        import app as dat_app
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz

        # 1. Regex edge cases in extract_car_from_lythuyet_pdf
        pdf_blank = os.path.join(self.downloads_dir, "lt_blank.pdf")
        doc = fitz.open()
        doc.new_page().insert_text((50, 50), "Phân Xe:\nTên đào tạo\nPHÁP LUẬT TT14")
        doc.save(pdf_blank)
        doc.close()
        self.assertIsNone(totnghiep_service.extract_car_from_lythuyet_pdf(pdf_blank))

        pdf_unassigned = os.path.join(self.downloads_dir, "lt_unassigned.pdf")
        doc = fitz.open()
        doc.new_page().insert_text((50, 50), "Phân Xe: Chưa phân xe\nTên đào tạo")
        doc.save(pdf_unassigned)
        doc.close()
        self.assertIsNone(totnghiep_service.extract_car_from_lythuyet_pdf(pdf_unassigned))

        pdf_fmt = os.path.join(self.downloads_dir, "lt_fmt.pdf")
        doc = fitz.open()
        doc.new_page().insert_text((50, 50), "Phân Xe: 77A-241.56 (TĐ)\nTên đào tạo")
        doc.save(pdf_fmt)
        doc.close()
        self.assertEqual(totnghiep_service.extract_car_from_lythuyet_pdf(pdf_fmt), "77A24156")

        pdf_nextline = os.path.join(self.downloads_dir, "lt_nextline.pdf")
        doc = fitz.open()
        doc.new_page().insert_text((50, 50), "Phân Xe:\n81A-782.93\nTên đào tạo")
        doc.save(pdf_nextline)
        doc.close()
        self.assertEqual(totnghiep_service.extract_car_from_lythuyet_pdf(pdf_nextline), "81A78293")

        # 2. evaluate_student overwrites wrong xe_phan from PDF, and clears /daykhoa-contaminated xe_phan
        pdf_real = os.path.join(self.downloads_dir, "HV_LT_REAL_lythuyet.pdf")
        doc = fitz.open()
        doc.new_page().insert_text((50, 50), "Họ và tên: TEST REAL\nPhân Xe: 81A78293\nTên đào tạo")
        doc.save(pdf_real)
        doc.close()

        st_real = {
            "mahv": "HV_LT_REAL",
            "hoten": "TEST REAL",
            "khoa": "CD_TEST_LT",
            "hang": "C1",
            "lythuyet_pdf_url": "https://cdn.example.com/real.pdf",
            "lythuyet_pdf_filename": "HV_LT_REAL_lythuyet.pdf",
            "xe_phan": "77A36508",  # stale wrong plate
        }
        ev_real = totnghiep_service.evaluate_student(st_real, self.downloads_dir)
        self.assertEqual(ev_real["xe_phan"], "81A78293")
        self.assertEqual(ev_real["xe_phan_source"], "lythuyet_pdf")

        # PDF with no car clears stale xe_phan
        st_nocar = {
            "mahv": "HV_LT_NOCAR",
            "hoten": "TEST NOCAR",
            "hang": "B",
            "lythuyet_pdf_url": "https://cdn.example.com/blank.pdf",
            "lythuyet_pdf_filename": "lt_blank.pdf",
            "xe_phan": "77A21593",
        }
        ev_nocar = totnghiep_service.evaluate_student(st_nocar, self.downloads_dir)
        self.assertEqual(ev_nocar["xe_phan"], "")
        self.assertEqual(ev_nocar["xe_phan_source"], "lythuyet_pdf")

        # Unverified remote record cannot overwrite verified PDF plate via upsert_student (even without local PDF)
        with patch.object(dat_app.db, "_save"), patch.object(dat_app.db, "_save_roster"):
            dat_app.db.upsert_student({
                "mahv": "HV_CLOUD_SAFE",
                "hoten": "CLOUD SAFE",
                "khoa": "CD_TEST_LT",
                "hang": "C1",
                "lythuyet_pdf_url": "https://cdn.example.com/cloud.pdf",
                "totnghiep_has_pdf": True,
                "lythuyet_status": "Đạt",
                "xe_phan": "81A78293",
                "xe_phan_source": "lythuyet_pdf",
            }, auto_save=False)
            dat_app.db.upsert_student({
                "mahv": "HV_CLOUD_SAFE",
                "hoten": "CLOUD SAFE",
                "khoa": "CD_TEST_LT",
                "hang": "C1",
                "lythuyet_pdf_url": "https://cdn.example.com/cloud.pdf",
                "totnghiep_has_pdf": False,
                "xe_phan": "77A21593",
                "updated_at": "31/12/2026 23:59:59",
            }, auto_save=False)
            self.assertEqual(dat_app.db.find_student("HV_CLOUD_SAFE")["xe_phan"], "81A78293")
            self.assertEqual(dat_app.db.find_student("HV_CLOUD_SAFE")["xe_phan_source"], "lythuyet_pdf")

        # Contaminated /daykhoa record without PDF evaluation gets cleaned
        st_dk_dirty = {
            "mahv": "HV_DK_DIRTY",
            "hoten": "DIRTY DK",
            "khoa": "CD_TEST_LT",
            "hang": "B",
            "lythuyet_pdf_url": "https://cdn.example.com/missing.pdf",
            "totnghiep_has_pdf": False,
            "lythuyet_status": "Đang tải",
            "xe_phan": "77A21593",
            "last_daykhoa_res": {"success": True, "message": "Đã đẩy khóa CD_TEST_LT xuống xe 77A21593 thành công!"},
        }
        ev_dirty = totnghiep_service.evaluate_student(st_dk_dirty, self.downloads_dir)
        self.assertEqual(ev_dirty["xe_phan"], "")

        # 3. /api/daykhoa Case 2 must NOT overwrite xe_phan
        with dat_app.db._lock:
            dat_app.db.students["HV_LT_REAL"] = dict(ev_real)
            dat_app.db.students["HV_NO_PDF"] = {
                "mahv": "HV_NO_PDF",
                "hoten": "NO PDF",
                "khoa": "CD_TEST_LT",
                "hang": "C1",
            }
        with patch.object(dat_app.ds, "send_daykhoa", return_value={"success": True, "message": "OK"}), \
             patch.object(dat_app.db, "_save"):
            r_dk2 = self.client.post("/api/daykhoa", json={"courses": ["CD_TEST_LT"], "biensoxe": "77A24156"})
            self.assertEqual(r_dk2.status_code, 200)
            self.assertTrue(r_dk2.get_json()["success"])
            self.assertEqual(dat_app.db.find_student("HV_LT_REAL")["xe_phan"], "81A78293")
            self.assertEqual(dat_app.db.find_student("HV_LT_REAL")["last_daykhoa_car"], "77A24156")
            self.assertEqual(dat_app.db.find_student("HV_NO_PDF").get("xe_phan", ""), "")
            self.assertEqual(dat_app.db.find_student("HV_NO_PDF")["last_daykhoa_car"], "77A24156")

        # 4. /api/pdf_pages/lythuyet/<key> syncs xe_phan when PDF hadn't been evaluated yet
        with dat_app.db._lock:
            dat_app.db.students["HV_VIEW_SYNC"] = {
                "mahv": "HV_VIEW_SYNC",
                "hoten": "VIEW SYNC",
                "khoa": "CD_TEST_LT",
                "hang": "C1",
                "lythuyet_pdf_url": "https://cdn.example.com/fmt.pdf",
                "lythuyet_pdf_filename": "lt_fmt.pdf",
                "totnghiep_has_pdf": False,
                "xe_phan": "99Z99999",
            }
        with patch.object(dat_app, "fetch_pdf_file", return_value=(pdf_fmt, None)), \
             patch.object(dat_app.db, "_save"):
            r_vp = self.client.get("/api/pdf_pages/lythuyet/HV_VIEW_SYNC")
            self.assertEqual(r_vp.status_code, 200)
            synced = dat_app.db.find_student("HV_VIEW_SYNC")
            self.assertEqual(synced["xe_phan"], "77A24156")
            self.assertEqual(synced["xe_phan_source"], "lythuyet_pdf")
            self.assertTrue(synced["totnghiep_has_pdf"])

        # 5. UI guard check in templates/index.html
        tpl_path = os.path.join(ROOT_DIR, "templates", "index.html")
        with open(tpl_path, "r", encoding="utf-8") as f:
            tpl_html = f.read()
        self.assertIn("isVerifiedLtPlate", tpl_html)
        self.assertIn("Biển số xe trong file lý thuyết", tpl_html)

        # 6. Auto-refresh cached lythuyet PDF when attachment URL changes (ignoring signature query drift)
        import shutil
        pdf_v1 = os.path.join(self.downloads_dir, "lt_v1.pdf")
        doc = fitz.open()
        doc.new_page().insert_text((50, 50), "Họ và tên: URL DRIFT\nPhân Xe: 77A36508\nTên đào tạo")
        doc.save(pdf_v1)
        doc.close()

        pdf_v2 = os.path.join(self.downloads_dir, "lt_v2.pdf")
        doc = fitz.open()
        doc.new_page().insert_text((50, 50), "Họ và tên: URL DRIFT\nPhân Xe: 81A78293\nTên đào tạo")
        doc.save(pdf_v2)
        doc.close()

        drift_path = os.path.join(self.downloads_dir, "HV_URL_DRIFT_lythuyet.pdf")
        shutil.copyfile(pdf_v1, drift_path)

        st_drift = {
            "mahv": "HV_URL_DRIFT",
            "hoten": "URL DRIFT",
            "khoa": "CD_TEST_LT",
            "hang": "C1",
            "lythuyet_pdf_url": "https://cdn.example.com/att1/lt.pdf?ex=111",
            "lythuyet_pdf_filename": "HV_URL_DRIFT_lythuyet.pdf",
        }
        with patch.object(dat_app.db, "_save"), patch.object(dat_app.db, "_save_roster"):
            st_drift = dat_app.ensure_lythuyet_evaluated(st_drift, force_download=False, auto_save=False)
            self.assertEqual(st_drift["xe_phan"], "77A36508")
            self.assertEqual(st_drift["lythuyet_evaluated_url"], "https://cdn.example.com/att1/lt.pdf")

            # Signature-only query change must NOT re-download
            st_drift["lythuyet_pdf_url"] = "https://cdn.example.com/att1/lt.pdf?ex=222"
            with patch.object(dat_app, "fetch_pdf_file") as mock_fetch_sig:
                st_drift = dat_app.ensure_lythuyet_evaluated(st_drift, force_download=False, auto_save=False)
                mock_fetch_sig.assert_not_called()

            # Attachment URL change must trigger force_download=True and update xe_phan + lythuyet_evaluated_url
            st_drift["lythuyet_pdf_url"] = "https://cdn.example.com/att2/lt.pdf?ex=333"
            def _fake_fetch(pdf_url, fname, student_key=None, url_field=None, force_download=False):
                self.assertTrue(force_download)
                shutil.copyfile(pdf_v2, drift_path)
                return drift_path, None

            with patch.object(dat_app, "fetch_pdf_file", side_effect=_fake_fetch):
                st_drift = dat_app.ensure_lythuyet_evaluated(st_drift, force_download=False, auto_save=False)
            self.assertEqual(st_drift["xe_phan"], "81A78293")
            self.assertEqual(st_drift["lythuyet_evaluated_url"], "https://cdn.example.com/att2/lt.pdf")

    def test_daykhoa_command_schema_reply_parsing_and_cloud_cache(self):
        import time
        import app as dat_app
        import discord_service

        # 1. Cold DiscordDATService must resolve daykhoa to CMD_DAYKHOA_ID / CMD_DAYKHOA_VER (not CMD_DAT_ID)
        svc = discord_service.DiscordDATService(token="fake_token_12345678901234567890")
        svc._command_registry = {}
        with patch.object(svc, "refresh_command_index", return_value=False):
            cmd_id, cmd_ver = svc.get_command_info("daykhoa")
        self.assertEqual(cmd_id, discord_service.CMD_DAYKHOA_ID)
        self.assertEqual(cmd_ver, discord_service.CMD_DAYKHOA_VER)
        self.assertNotEqual(cmd_id, discord_service.CMD_DAT_ID)

        # 2a. send_daykhoa sends daykhoa schema, skips unrelated /dat and pending ⏳, matches ✅ reply
        captured_payloads = []
        ok_resp = MagicMock(status_code=204, text="")
        poll_resp_ok = MagicMock(status_code=200)
        poll_resp_ok.json.return_value = [
            {
                "id": "1001",
                "author": {"id": discord_service.APP_ID, "username": "NLTB_Bot"},
                "interaction": {"name": "dat"},
                "content": "🔎 Đang xem 1 học viên của khóa CD_16C1…",
            },
            {
                "id": "1002",
                "author": {"id": discord_service.APP_ID, "username": "NLTB_Bot"},
                "interaction": {"name": "daykhoa"},
                "content": "⏳ Đang đẩy khóa CD_16C1 xuống xe 78A27162…",
            },
            {
                "id": "1003",
                "author": {"id": discord_service.APP_ID, "username": "NLTB_Bot"},
                "interaction": {"name": "daykhoa"},
                "content": "✅ Đẩy khóa **CD_16C1** xuống xe **78A27162**: **5/6** học viên đã xuống.",
            },
        ]
        svc.latest_msg_id = "1000"
        svc._latest_msg_ts = time.time()

        def _capture_send(payload, **kwargs):
            captured_payloads.append(payload)
            return ok_resp

        with patch.object(svc, "_ensure_gateway_session_id", return_value=None):
            with patch.object(svc, "send_interaction", side_effect=_capture_send), \
                 patch.object(svc, "_http_request", return_value=poll_resp_ok):
                res_ok = svc.send_daykhoa("CD_16C1", "78A-271.62", timeout_sec=2.0)

            self.assertTrue(res_ok["success"])
            self.assertIn("5/6", res_ok["message"])
            self.assertEqual(captured_payloads[0]["data"]["id"], discord_service.CMD_DAYKHOA_ID)
            self.assertEqual(captured_payloads[0]["data"]["version"], discord_service.CMD_DAYKHOA_VER)

            # 2b. Recognizes "chưa có học viên nào đủ điều điện" and ❌ as failure
            poll_resp_typo = MagicMock(status_code=200)
            poll_resp_typo.json.return_value = [
                {
                    "id": "1004",
                    "author": {"id": discord_service.APP_ID, "username": "NLTB_Bot"},
                    "interaction": {"name": "daykhoa"},
                    "content": "File dữ liệu thông tin khoá CD_240B chưa có học viên nào đủ điều điện để chạy DAT cho xe 77A00403",
                }
            ]
            with patch.object(svc, "send_interaction", return_value=ok_resp), \
                 patch.object(svc, "_http_request", return_value=poll_resp_typo):
                res_typo = svc.send_daykhoa("CD_240B", "77A00403", timeout_sec=2.0)
            self.assertFalse(res_typo["success"])
            self.assertIn("chưa có học viên nào đủ điều điện", res_typo["error"])

            poll_resp_x = MagicMock(status_code=200)
            poll_resp_x.json.return_value = [
                {
                    "id": "1005",
                    "author": {"id": discord_service.APP_ID, "username": "NLTB_Bot"},
                    "interaction": {"name": "daykhoa"},
                    "content": "❌ Không tìm thấy xe 77A99999 trong hệ thống.",
                }
            ]
            with patch.object(svc, "send_interaction", return_value=ok_resp), \
                 patch.object(svc, "_http_request", return_value=poll_resp_x):
                res_x = svc.send_daykhoa("CD_16C1", "77A99999", timeout_sec=2.0)
            self.assertFalse(res_x["success"])
            self.assertIn("Không tìm thấy xe", res_x["error"])

            # 2c. HTTP 400 triggers refresh_command_index + single retry with refreshed version
            svc._command_registry = {"daykhoa": {"id": discord_service.CMD_DAYKHOA_ID, "version": "stale_ver"}}
            svc._last_cmd_refresh = time.time()
            bad_400 = MagicMock(status_code=400, text='{"code": 10063, "message": "Unknown application command"}')
            poll_resp_retry = MagicMock(status_code=200)
            poll_resp_retry.json.return_value = [
                {
                    "id": "1006",
                    "author": {"id": discord_service.APP_ID, "username": "NLTB_Bot"},
                    "interaction": {"name": "daykhoa"},
                    "content": "✅ Đẩy khóa **CD_16C1** xuống xe **77C21923**: **6/6** học viên đã xuống.",
                }
            ]
            retry_payloads = []

            def _fake_refresh():
                svc._command_registry["daykhoa"] = {
                    "id": discord_service.CMD_DAYKHOA_ID,
                    "version": discord_service.CMD_DAYKHOA_VER,
                }
                svc._last_cmd_refresh = time.time()
                return True

            def _capture_retry_send(payload, **kwargs):
                retry_payloads.append(payload)
                return bad_400 if len(retry_payloads) == 1 else ok_resp

            with patch.object(svc, "refresh_command_index", side_effect=_fake_refresh) as mock_ref, \
                 patch.object(svc, "send_interaction", side_effect=_capture_retry_send) as mock_send, \
                 patch.object(svc, "_http_request", return_value=poll_resp_retry):
                res_retry = svc.send_daykhoa("CD_16C1", "77C21923", timeout_sec=2.0)
            self.assertTrue(res_retry["success"])
            mock_ref.assert_called_once()
            self.assertEqual(mock_send.call_count, 2)
            self.assertEqual(retry_payloads[0]["data"]["version"], "stale_ver")
            self.assertEqual(retry_payloads[1]["data"]["version"], discord_service.CMD_DAYKHOA_VER)

        # 3 & 4. Cloud cache preview skips PDF download & /api/daykhoa Case 2/3 propagate real errors
        with dat_app.db._lock:
            dat_app.db.students["HV_CLOUD_CACHE"] = {
                "mahv": "HV_CLOUD_CACHE",
                "hoten": "CLOUD CACHE",
                "khoa": "CD_CLOUD_DK",
                "hang": "C1",
                "totnghiep_has_pdf": True,
                "lythuyet_status": "Đạt",
                "lythuyet_dat": True,
                "xe_phan": "78A27162",
                "xe_phan_source": "lythuyet_pdf",
                "lythuyet_pdf_url": "https://cdn.example.com/att9/lt.pdf?ex=123",
                "lythuyet_evaluated_url": "https://cdn.example.com/att9/lt.pdf",
                "lythuyet_pdf_filename": "MISSING_ON_EPHEMERAL_DISK_lythuyet.pdf",
            }

        with patch.object(dat_app, "fetch_pdf_file", side_effect=AssertionError("Không được tải lại PDF khi cache hợp lệ!")):
            r_prev = self.client.get("/api/daykhoa/preview?courses=CD_CLOUD_DK")
        self.assertEqual(r_prev.status_code, 200)
        prev_json = r_prev.get_json()
        self.assertTrue(prev_json["success"])
        self.assertEqual(prev_json["passed_count"], 1)
        self.assertEqual(prev_json["unique_cars"], ["78A27162"])

        with patch.object(dat_app.ds, "send_daykhoa", return_value={"success": False, "error": "Chưa có học viên nào đủ điều kiện"}), \
             patch.object(dat_app.db, "_save"), \
             patch.object(dat_app, "fetch_pdf_file", side_effect=AssertionError("Không được tải lại PDF khi cache hợp lệ!")):
            r_c2 = self.client.post("/api/daykhoa", json={"courses": ["CD_CLOUD_DK"], "biensoxe": "78A27162"})
            self.assertEqual(r_c2.status_code, 200)
            j_c2 = r_c2.get_json()
            self.assertFalse(j_c2["success"])
            self.assertIn("Chưa có học viên nào đủ điều kiện", j_c2["error"])

            saved_after_c2 = dat_app.db.find_student("HV_CLOUD_CACHE")
            self.assertTrue(saved_after_c2["totnghiep_has_pdf"])
            self.assertTrue(saved_after_c2["lythuyet_dat"])
            self.assertEqual(saved_after_c2["lythuyet_status"], "Đạt")
            self.assertEqual(saved_after_c2["xe_phan"], "78A27162")

            r_c3 = self.client.post("/api/daykhoa", json={"courses": ["CD_CLOUD_DK"]})
            self.assertEqual(r_c3.status_code, 200)
            j_c3 = r_c3.get_json()
            self.assertFalse(j_c3["success"])
            self.assertIn("Chưa có học viên nào đủ điều kiện", j_c3["error"])

    def test_cloud_sync_403_suspended_sets_circuit_breaker_and_no_retry_storm(self):
        import time as _time
        import app as dat_app

        orig_paused = dat_app._cloud_sync_paused_until
        orig_streak = dat_app._cloud_sync_fail_streak
        orig_status = dict(dat_app._last_cloud_sync_status)
        orig_hash = dat_app._last_synced_data_hash
        orig_sha = dat_app._last_synced_commit_sha

        class _Fake403Resp:
            status_code = 403
            text = '{"message":"Sorry. Your account was suspended"}'

            @staticmethod
            def json():
                return {"message": "Sorry. Your account was suspended"}

        try:
            dat_app._cloud_sync_paused_until = 0.0
            dat_app._cloud_sync_fail_streak = 0
            dat_app._last_synced_data_hash = None
            with patch.object(dat_app, "_gh_request", return_value=_Fake403Resp()) as m_gh, \
                 patch.object(dat_app, "_is_github_sync_enabled", return_value=True):
                ok = dat_app.restore_database_from_github(max_retries=3)
                self.assertFalse(ok)
                # Phải dừng ngay sau lần đầu gặp 403, không retry 3 lần lúc khởi động
                self.assertEqual(m_gh.call_count, 1)
                self.assertGreater(dat_app._cloud_sync_paused_until, _time.time() + 3000)

                res = dat_app.sync_database_to_github()
                self.assertFalse(res["success"])
                self.assertTrue(res.get("auth_error"))
                self.assertEqual(res.get("status_code"), 403)
                self.assertIn("403", res.get("error", ""))
        finally:
            dat_app._cloud_sync_paused_until = orig_paused
            dat_app._cloud_sync_fail_streak = orig_streak
            dat_app._last_cloud_sync_status = orig_status
            dat_app._last_synced_data_hash = orig_hash
            dat_app._last_synced_commit_sha = orig_sha

    def test_cloud_boot_skips_sync_discord_token_validation_and_lazy_image_extractor(self):
        import importlib.util
        import discord_service

        root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        spec = importlib.util.spec_from_file_location("gunicorn_conf", os.path.join(root_dir, "gunicorn.conf.py"))
        gconf = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gconf)

        with patch.dict(os.environ, {"RENDER": "1", "DISCORD_TOKEN": "fake_cloud_token_1234567890123456"}, clear=False), \
             patch.object(discord_service, "is_valid_discord_token", side_effect=AssertionError("Không được gọi HTTP validate lúc boot trên Cloud")):
            tok = discord_service.auto_detect_discord_token()
            self.assertEqual(tok, "fake_cloud_token_1234567890123456")

        self.assertEqual(gconf.workers, 1)
        self.assertLess(gconf.timeout, 100)
        self.assertLessEqual(gconf.threads, 16)
        procfile_txt = open(os.path.join(root_dir, "Procfile"), encoding="utf-8").read()
        self.assertIn("-c gunicorn.conf.py", procfile_txt)
        self.assertNotIn("--max-requests", procfile_txt)

    def test_index_html_etag_and_precompressed_gzip(self):
        import app as dat_app
        client = dat_app.app.test_client()
        # Reset cache counters cleanly for deterministic verification
        with dat_app._index_cache_lock:
            dat_app._index_render_cache.clear()
        with dat_app._perf_lock:
            dat_app._perf_counters["index_cache_hits"] = 0
            dat_app._perf_counters["index_cache_misses"] = 0

        r1 = client.get("/", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.headers.get("Content-Encoding"), "gzip")
        self.assertTrue(r1.headers.get("ETag"))
        self.assertIn("app;dur=", r1.headers.get("Server-Timing", ""))
        self.assertEqual(r1.headers.get("Cache-Control"), "no-cache")
        etag = r1.headers.get("ETag")

        # Second request hits pre-compressed cache and returns 304 when ETag matches
        r2 = client.get("/", headers={"Accept-Encoding": "gzip", "If-None-Match": etag})
        self.assertEqual(r2.status_code, 304)

        # Third request without If-None-Match serves cached gzip directly
        r3 = client.get("/", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(r3.status_code, 200)
        self.assertEqual(r3.headers.get("Content-Encoding"), "gzip")

        # /api/health reports perf telemetry
        rh = client.get("/api/health")
        self.assertEqual(rh.status_code, 200)
        hdata = rh.get_json()
        self.assertIn("perf", hdata)
        self.assertGreaterEqual(hdata["perf"]["index_cache_hits"], 2)
        self.assertGreaterEqual(hdata["perf"]["samples"], 1)

        # /api/roster supports ETag 304
        rr1 = client.get("/api/roster")
        self.assertEqual(rr1.status_code, 200)
        r_etag = rr1.headers.get("ETag")
        self.assertTrue(r_etag)
        rr2 = client.get("/api/roster", headers={"If-None-Match": r_etag})
        self.assertEqual(rr2.status_code, 304)

    def test_export_excel_executive_multisheet(self):
        import openpyxl
        students = [
            {
                "mahv": "HV001", "hoten": "Nguyễn Văn Đạt", "khoa": "CD_15B", "hang": "B",
                "quangduong": 820.0, "thoigian": 21.0, "thoigian_dem": 3.5, "thoigian_tudong": 2.5,
                "quangduong_dat": True, "thoigian_dat": True, "songay_dat": True, "songay_str": "Đủ (5/5)",
                "overall_pct": 100.0, "ketqua": "Đạt", "dieukien_totnghiep": "Đạt",
                "cabin_web_synced": True, "cabin_dat": True, "caotoc_applies": True, "caotoc_dat": True,
            },
            {
                "mahv": "HV002", "hoten": "Trần Thị Nguy Cấp", "khoa": "CD_15B", "hang": "B",
                "quangduong": 200.0, "thoigian": 5.0, "thoigian_dem": 0.0, "thoigian_tudong": 0.0,
                "quangduong_dat": False, "thoigian_dat": False, "songay_dat": False, "songay_str": "2/5",
                "overall_pct": 25.0, "ketqua": "Chưa Đạt", "dieukien_totnghiep": "Không",
                "totnghiep_failing": ["Pháp luật", "KTLX", "Cabin", "Cao tốc"],
                "cabin_web_synced": True, "cabin_dat": False, "caotoc_applies": True, "caotoc_dat": False,
            },
            {
                "mahv": "HV003", "hoten": "Lê Văn Sắp Đạt", "khoa": "CD_16C1", "hang": "C1",
                "quangduong": 800.0, "thoigian": 23.0, "thoigian_dem": 2.5, "thoigian_tudong": 2.5,
                "quangduong_dat": False, "thoigian_dat": False, "songay_dat": True, "songay_str": "Đủ (5/5)",
                "overall_pct": 95.0, "ketqua": "Chưa Đạt", "dieukien_totnghiep": "Đạt",
                "cabin_web_synced": True, "cabin_dat": True, "caotoc_applies": True, "caotoc_dat": True,
            },
        ]
        tmp_xlsx = os.path.join(self.tmp_dir, "exec_report.xlsx")
        out = export_excel.export_students_to_excel(students, output_path=tmp_xlsx, org_name="TRUNG TÂM TEST")
        wb = openpyxl.load_workbook(out)
        try:
            self.assertEqual(wb.sheetnames[0], "Thống_Kê_Tóm_Tắt")
            self.assertEqual(wb.sheetnames[1], "Cảnh_Báo_Cần_Xử_Lý")
            self.assertIn("Tất_Cả_Học_Viên", wb.sheetnames)
            self.assertIn("CD_15B", wb.sheetnames)
            self.assertIn("CD_16C1", wb.sheetnames)

            ws_sum = wb["Thống_Kê_Tóm_Tắt"]
            self.assertEqual(ws_sum["B11"].value, "TỔNG CỘNG")
            self.assertEqual(len(ws_sum._charts), 1)

            ws_all = wb["Tất_Cả_Học_Viên"]
            self.assertEqual(ws_all.freeze_panes, "D6")
            self.assertTrue(ws_all.auto_filter.ref.startswith("A5:V"))

            ws_alert = wb["Cảnh_Báo_Cần_Xử_Lý"]
            self.assertEqual(ws_alert["B6"].value, "🔴 Nguy cấp")
            self.assertEqual(ws_alert["D6"].value, "Trần Thị Nguy Cấp")
            self.assertEqual(ws_alert["B7"].value, "🟡 Sắp đạt")
            self.assertEqual(ws_alert["D7"].value, "Lê Văn Sắp Đạt")
            self.assertIsNone(ws_alert["D8"].value)
        finally:
            wb.close()

    def test_command_palette_markup_present(self):
        import gzip
        import app as dat_app
        client = dat_app.app.test_client()
        r = client.get("/", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(r.status_code, 200)
        html = gzip.decompress(r.data).decode("utf-8") if r.headers.get("Content-Encoding") == "gzip" else r.data.decode("utf-8")
        self.assertIn('id="command-palette-modal"', html)
        self.assertIn('openCommandPalette()', html)
        self.assertIn('id="cmdk-input"', html)

    def test_dat_update_allows_decrease_and_guards_stale_or_nondat(self):
        import app as dat_app
        orig_paths = (
            database.DATA_DIR,
            database.BACKUP_DIR,
            database.STUDENTS_FILE,
            database.ROSTER_FILE,
            database.DELETED_FILE,
        )
        database.DATA_DIR = self.tmp_dir
        database.BACKUP_DIR = os.path.join(self.tmp_dir, "backups")
        database.STUDENTS_FILE = os.path.join(self.tmp_dir, "students.json")
        database.ROSTER_FILE = os.path.join(self.tmp_dir, "roster.json")
        database.DELETED_FILE = os.path.join(self.tmp_dir, "deleted_students.json")
        os.makedirs(database.BACKUP_DIR, exist_ok=True)
        try:
            db = database.StudentDatabase()
            # Seed student with higher DAT values from an older Discord message + LT & Cabin data
            db.upsert_student({
                "mahv": "52001-20261007-000023",
                "cccd": "052203001768",
                "hoten": "ĐẶNG THÀNH DUY",
                "hang": "C1",
                "khoa": "CD_14C1",
                "is_dat_embed": True,
                "msg_id": "1585610426270355589",
                "msg_time": "2026-12-24T10:49:44.840000+00:00",
                "quangduong": 828.2,
                "thoigian": 24.09,
                "thoigian_dem": 3.0,
                "thoigian_tudong": 4.0,
                "songay_str": "5/5 ngày",
                "songay_dat": True,
                "lich_trinh_ngay": [
                    {"ngay": "13/11/2026", "km": 177.9, "gio": 3.78, "phien": 2},
                    {"ngay": "14/11/2026", "km": 284.0, "gio": 7.28, "phien": 4},
                    {"ngay": "15/11/2026", "km": 139.1, "gio": 4.93, "phien": 2},
                    {"ngay": "20/12/2026", "km": 100.4, "gio": 3.82, "phien": 1},
                    {"ngay": "21/12/2026", "km": 126.8, "gio": 4.28, "phien": 2},
                ],
                "note": "Ghi chú riêng",
                "lythuyet_status": "Đạt",
                "lythuyet_dat": True,
                "lythuyet_pdf_url": "https://cdn.example/lt.pdf",
                "totnghiep_has_pdf": True,
                "xe_phan": "77A-12345",
                "xe_phan_source": "lythuyet_pdf",
                "cabin_web_synced": True,
                "cabin_hours": 3.0,
                "cabin_dat": True,
            })

            # 1. Newer /dat embed with LOWER real values (session rejected) MUST overwrite DAT fields,
            # while keeping LT, xe_phan, cabin, and note intact
            updated = db.upsert_student({
                "mahv": "52001-20261007-000023",
                "cccd": "052203001768",
                "hoten": "ĐẶNG THÀNH DUY",
                "hang": "C1",
                "khoa": "CD_14C1",
                "is_dat_embed": True,
                "msg_id": "1589999999999999999",
                "msg_time": "2026-12-30T11:42:00.000000+00:00",
                "quangduong": 605.74,
                "thoigian": 16.25,
                "thoigian_dem": 3.0,
                "thoigian_tudong": 4.0,
                "songay_str": "4/5 ngày",
                "songay_dat": False,
                "lich_trinh_ngay": [
                    {"ngay": "13/11/2026", "km": 177.9, "gio": 3.78, "phien": 2},
                    {"ngay": "14/11/2026", "km": 152.1, "gio": 3.35, "phien": 3},
                    {"ngay": "15/11/2026", "km": 48.6, "gio": 1.02, "phien": 1},
                    {"ngay": "20/12/2026", "km": 227.14, "gio": 8.10, "phien": 3},
                ],
                "note": "",
                "lythuyet_status": "",
                "cabin_web_synced": False,
                "cabin_hours": 0.0,
                "cabin_dat": False,
            })
            self.assertEqual(updated["quangduong"], 605.74)
            self.assertEqual(updated["thoigian"], 16.25)
            self.assertEqual(updated["songay_str"], "4/5 ngày")
            self.assertFalse(updated["songay_dat"])
            self.assertEqual(len(updated["lich_trinh_ngay"]), 4)
            self.assertEqual(updated["ketqua"], "Chưa Đạt")
            self.assertEqual(updated["dat_msg_id"], "1589999999999999999")
            # Protected non-DAT fields must remain intact
            self.assertEqual(updated["note"], "Ghi chú riêng")
            self.assertEqual(updated["xe_phan"], "77A-12345")
            self.assertEqual(updated["xe_phan_source"], "lythuyet_pdf")
            self.assertEqual(updated["lythuyet_pdf_url"], "https://cdn.example/lt.pdf")
            self.assertTrue(updated["cabin_web_synced"])
            self.assertEqual(updated["cabin_hours"], 3.0)
            self.assertTrue(updated["cabin_dat"])

            # 2. Stale older /dat embed (msg_id < dat_msg_id) MUST NOT overwrite newer DAT values
            after_stale = db.upsert_student({
                "mahv": "52001-20261007-000023",
                "cccd": "052203001768",
                "hoten": "ĐẶNG THÀNH DUY",
                "is_dat_embed": True,
                "msg_id": "1585610426270355589",
                "quangduong": 828.2,
                "thoigian": 24.09,
                "songay_str": "5/5 ngày",
                "songay_dat": True,
            })
            self.assertEqual(after_stale["quangduong"], 605.74)
            self.assertEqual(after_stale["thoigian"], 16.25)
            self.assertEqual(after_stale["dat_msg_id"], "1589999999999999999")

            # 3. Non-DAT payload (/lythuyet or /phien with zeros/empty) MUST NOT wipe existing DAT values
            after_nondat = db.upsert_student({
                "mahv": "52001-20261007-000023",
                "hoten": "ĐẶNG THÀNH DUY",
                "quangduong": 0.0,
                "thoigian": 0.0,
                "songay_str": "",
                "songay_dat": False,
                "lich_trinh_ngay": [],
                "pdf_url": "https://cdn.example/phien.pdf",
            })
            self.assertEqual(after_nondat["quangduong"], 605.74)
            self.assertEqual(after_nondat["thoigian"], 16.25)
            self.assertEqual(after_nondat["songay_str"], "4/5 ngày")
            self.assertEqual(len(after_nondat["lich_trinh_ngay"]), 4)
            self.assertEqual(after_nondat["pdf_url"], "https://cdn.example/phien.pdf")

            # 4. handle_live_discord_student updates real lower DAT values & preserves DAT on /phien
            with patch.object(dat_app, "db", db), \
                 patch.object(dat_app, "broadcast_live_event"):
                dat_app.handle_live_discord_student({
                    "mahv": "52001-20261007-000023",
                    "cccd": "052203001768",
                    "hoten": "ĐẶNG THÀNH DUY",
                    "is_dat_embed": True,
                    "msg_id": "1590000000000000001",
                    "quangduong": 590.5,
                    "thoigian": 15.5,
                    "thoigian_dem": 2.0,
                    "thoigian_tudong": 2.0,
                    "songay_str": "5/5 ngày",
                    "songay_dat": True,
                    "lich_trinh_ngay": [
                        {"ngay": "13/11/2026", "km": 177.9, "gio": 3.78, "phien": 2},
                        {"ngay": "14/11/2026", "km": 152.1, "gio": 3.35, "phien": 3},
                        {"ngay": "15/11/2026", "km": 48.6, "gio": 1.02, "phien": 1},
                        {"ngay": "20/12/2026", "km": 100.4, "gio": 3.82, "phien": 1},
                        {"ngay": "21/12/2026", "km": 111.5, "gio": 3.53, "phien": 2},
                    ],
                    "interaction_username": "tranthang0234",
                }, "dat")
                live_st = db.find_student("52001-20261007-000023")
                self.assertEqual(live_st["quangduong"], 590.5)
                self.assertEqual(live_st["thoigian"], 15.5)
                self.assertEqual(live_st["ketqua"], "Chưa Đạt")

                # Live /phien must NOT overwrite DAT fields
                dat_app.handle_live_discord_student({
                    "mahv": "52001-20261007-000023",
                    "hoten": "ĐẶNG THÀNH DUY",
                    "is_phien_embed": True,
                    "msg_id": "1590000000000000002",
                    "quangduong": 0.0,
                    "thoigian": 0.0,
                    "pdf_url": "https://cdn.example/phien2.pdf",
                    "interaction_username": "tranthang0234",
                }, "phien")
                after_phien = db.find_student("52001-20261007-000023")
                self.assertEqual(after_phien["quangduong"], 590.5)
                self.assertEqual(after_phien["thoigian"], 15.5)
                self.assertEqual(after_phien["pdf_url"], "https://cdn.example/phien2.pdf")

            # 5. _should_merge_remote_student & _merge_remote_into_local respect dat_msg_id over higher stale km
            local_new_lower = {
                "mahv": "52001-20261007-000023",
                "hoten": "ĐẶNG THÀNH DUY",
                "is_dat_embed": True,
                "dat_msg_id": "1590000000000000001",
                "quangduong": 605.74,
                "thoigian": 16.25,
                "updated_at": "30/12/2026 18:45:00",
            }
            remote_old_higher = {
                "mahv": "52001-20261007-000023",
                "hoten": "ĐẶNG THÀNH DUY",
                "is_dat_embed": True,
                "dat_msg_id": "1585610426270355589",
                "quangduong": 828.2,
                "thoigian": 24.09,
                "updated_at": "24/12/2026 18:00:00",
            }
            self.assertFalse(dat_app._should_merge_remote_student(local_new_lower, remote_old_higher))
            self.assertTrue(dat_app._should_merge_remote_student(remote_old_higher, local_new_lower))

            with patch.object(dat_app, "db", db):
                def _fake_gh(path, hdrs):
                    if "deleted_students" in path:
                        return []
                    if "roster" in path:
                        return {}
                    if "students" in path:
                        return {
                            "52001-20261007-000023": {
                                "mahv": "52001-20261007-000023",
                                "cccd": "052203001768",
                                "hoten": "ĐẶNG THÀNH DUY",
                                "hang": "C1",
                                "is_dat_embed": True,
                                "dat_msg_id": "1595000000000000000",
                                "quangduong": 605.74,
                                "thoigian": 16.25,
                                "updated_at": "30/12/2026 19:00:00",
                            }
                        }
                    return None

                # Seed local back to older higher snapshot, then merge newer lower remote snapshot
                db.upsert_student({
                    "mahv": "52001-20261007-000023",
                    "cccd": "052203001768",
                    "hoten": "ĐẶNG THÀNH DUY",
                    "hang": "C1",
                    "is_dat_embed": True,
                    "msg_id": "1585610426270355589",
                    "dat_msg_id": "1585610426270355589",
                    "quangduong": 828.2,
                    "thoigian": 24.09,
                    "_force_dat_overwrite": True,
                })
                with patch.object(dat_app, "_fetch_github_json", side_effect=_fake_gh):
                    dat_app._merge_remote_into_local({})
                merged_st = db.find_student("52001-20261007-000023")
                self.assertEqual(merged_st["quangduong"], 605.74)
                self.assertEqual(merged_st["thoigian"], 16.25)
                self.assertEqual(merged_st["dat_msg_id"], "1595000000000000000")
        finally:
            (
                database.DATA_DIR,
                database.BACKUP_DIR,
                database.STUDENTS_FILE,
                database.ROSTER_FILE,
                database.DELETED_FILE,
            ) = orig_paths


if __name__ == "__main__":
    unittest.main(verbosity=2)
