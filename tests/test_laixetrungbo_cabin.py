import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

os.environ["DAT_TESTING"] = "1"

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import openpyxl

import app as dat_app
import database
import export_excel
import laixetrungbo_service
import totnghiep_service


SAMPLE_CACHED_DT = {
    "cabin": {
        "baiHoanThanh": "1,2,3,4,5,6,7,8",
        "ghiChu": "",
        "hoanThanh": True,
        "tongGio": "2h1p",
        "phien": [
            {"idBaiTap": 2, "baiTap": "Bài lái trong đô thị", "ngay": "05/12/2026", "gioVao": "06:59", "gioRa": "07:01", "giay": 120},
            {"idBaiTap": 1, "baiTap": "Bài tập lái xe tổng hợp", "ngay": "05/12/2026", "gioVao": "07:01", "gioRa": "07:24", "giay": 1380},
            {"idBaiTap": 3, "baiTap": "Bài lái cao tốc", "ngay": "05/12/2026", "gioVao": "07:24", "gioRa": "07:25", "giay": 60},
            {"idBaiTap": 2, "baiTap": "Bài lái trong đô thị", "ngay": "08/12/2026", "gioVao": "14:09", "gioRa": "14:10", "giay": 60},
            {"idBaiTap": 4, "baiTap": "Bài lái đường đồi núi", "ngay": "08/12/2026", "gioVao": "14:10", "gioRa": "14:22", "giay": 720},
            {"idBaiTap": 5, "baiTap": "Bài lái xe lên, xuống phà", "ngay": "08/12/2026", "gioVao": "14:22", "gioRa": "14:33", "giay": 660},
            {"idBaiTap": 7, "baiTap": "Bài lái xe trong điều kiện sương mù", "ngay": "08/12/2026", "gioVao": "14:33", "gioRa": "14:44", "giay": 660},
            {"idBaiTap": 6, "baiTap": "Bài lái xe trên đường lầy", "ngay": "08/12/2026", "gioVao": "14:44", "gioRa": "15:27", "giay": 2580},
            {"idBaiTap": 8, "baiTap": "Lái xe qua đường ngập nước, lái xe qua ngầm", "ngay": "08/12/2026", "gioVao": "15:27", "gioRa": "15:44", "giay": 1020},
        ],
    },
    "caoToc": {
        "ghiChu": "",
        "hoanThanh": True,
        "tongGio": "1h4p",
        "tongKm": "66",
        "vanTocTB": "61",
    },
}

SAMPLE_STATUS_DT = {
    "server": {
        "ready": True,
        "appRunning": True,
        "autoStart": True,
        "online": 3,
        "total": 3,
        "machines": [
            {"id": 2, "name": "02", "status": "online", "responded": None, "recordsOnCabin": None, "note": None},
            {"id": 3, "name": "03", "status": "online", "responded": None, "recordsOnCabin": None, "note": None},
            {"id": 24, "name": "04", "status": "online", "responded": None, "recordsOnCabin": None, "note": None},
        ],
    },
    "inCabin": True,
    "current": {
        "cabin": {"seconds": 7260, "thresholdSeconds": 7200, "sessions": 9, "eligible": True, "lastSessionEnd": "2026-12-08T15:44:00"},
        "highway": {"hasData": True, "seconds": 3873, "km": 66.41, "sessions": 2, "eligible": True},
        "highwayApplies": True,
        "highwayError": None,
    },
    "blocked": None,
}

SAMPLE_PULL_DT = {
    "id": "job-123",
    "state": "done",
    "step": "done",
    "ahead": 0,
    "elapsedSeconds": 13,
    "error": None,
    "result": {
        "outcome": "success",
        "message": "3/3 máy con đang hoạt động. Kéo dữ liệu: 1/1 học viên.",
        "machines": [
            {"id": 2, "name": "02", "status": "online", "responded": True, "recordsOnCabin": 0, "note": None},
            {"id": 3, "name": "03", "status": "online", "responded": True, "recordsOnCabin": 9, "note": None},
            {"id": 24, "name": "04", "status": "online", "responded": True, "recordsOnCabin": 0, "note": None},
        ],
        "before": {
            "cabin": {"seconds": 7260, "thresholdSeconds": 7200, "sessions": 9, "eligible": True, "lastSessionEnd": "2026-12-08T15:44:00"},
            "highway": {"hasData": True, "seconds": 3873, "km": 66.41, "sessions": 2, "eligible": True},
            "highwayApplies": True,
        },
        "after": {
            "cabin": {"seconds": 7260, "thresholdSeconds": 7200, "sessions": 9, "eligible": True, "lastSessionEnd": "2026-12-08T15:44:00"},
            "highway": {"hasData": True, "seconds": 3873, "km": 66.41, "sessions": 2, "eligible": True},
            "highwayApplies": True,
        },
        "changes": {
            "cabinSecondsAdded": 0,
            "cabinSessionsAdded": 0,
            "cabinRecordsAdded": 9,
            "cabinRecordsRemoved": 9,
            "highwaySecondsAdded": 0,
            "highwaySessionsAdded": 0,
            "highwayKmAdded": 0,
        },
        "warnings": [],
    },
}


def _mock_resp(status_code=200, json_data=None):
    r = MagicMock()
    r.status_code = status_code
    r.json.return_value = json_data if json_data is not None else {}
    return r


class TestLaixeTrungBoCabin(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="lxtb_test_")
        self.orig_db_paths = (
            database.DATA_DIR,
            database.BACKUP_DIR,
            database.STUDENTS_FILE,
            database.ROSTER_FILE,
            database.DELETED_FILE,
            database.CONFIG_FILE,
            database.SETTINGS_FILE,
            database.AUDIT_LOG_FILE,
        )
        database.DATA_DIR = self.tmp_dir
        database.BACKUP_DIR = os.path.join(self.tmp_dir, "backups")
        database.STUDENTS_FILE = os.path.join(self.tmp_dir, "students.json")
        database.ROSTER_FILE = os.path.join(self.tmp_dir, "roster.json")
        database.DELETED_FILE = os.path.join(self.tmp_dir, "deleted_students.json")
        database.CONFIG_FILE = os.path.join(self.tmp_dir, "config.json")
        database.SETTINGS_FILE = os.path.join(self.tmp_dir, "settings.json")
        database.AUDIT_LOG_FILE = os.path.join(self.tmp_dir, "audit_log.json")
        os.makedirs(database.BACKUP_DIR, exist_ok=True)
        with open(database.CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump({"discord_token": "keep-this-token", "app_pin": "keep-this-pin"}, f)
        self.orig_service = laixetrungbo_service._service_instance
        laixetrungbo_service._service_instance = None

        self.orig_app_db = dat_app.db
        self.orig_app_dl = dat_app.DOWNLOADS_DIR
        self.dl_dir = os.path.join(self.tmp_dir, "downloads")
        os.makedirs(self.dl_dir, exist_ok=True)
        dat_app.db = database.StudentDatabase()
        dat_app.DOWNLOADS_DIR = self.dl_dir
        self.client = dat_app.app.test_client()

    def tearDown(self):
        dat_app.db = self.orig_app_db
        dat_app.DOWNLOADS_DIR = self.orig_app_dl
        laixetrungbo_service._service_instance = self.orig_service
        (
            database.DATA_DIR,
            database.BACKUP_DIR,
            database.STUDENTS_FILE,
            database.ROSTER_FILE,
            database.DELETED_FILE,
            database.CONFIG_FILE,
            database.SETTINGS_FILE,
            database.AUDIT_LOG_FILE,
        ) = self.orig_db_paths
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_helpers_and_normalize_real_payload(self):
        self.assertEqual(laixetrungbo_service.format_seconds_hm(7260), "2h01p")
        self.assertEqual(laixetrungbo_service.parse_hm_to_seconds("2h1p"), 7260)
        self.assertEqual(laixetrungbo_service.parse_hm_to_seconds("1 giờ 05 phút"), 3900)
        self.assertAlmostEqual(laixetrungbo_service.parse_float_safe("66,4 km"), 66.4, places=2)

        norm = laixetrungbo_service.normalize_cabin_caotoc_payload(
            cached_dt=SAMPLE_CACHED_DT,
            status_dt=SAMPLE_STATUS_DT,
            pull_dt=SAMPLE_PULL_DT,
        )
        self.assertTrue(norm["cabin_web_synced"])
        self.assertEqual(norm["cabin_gio_str"], "2h1p")
        self.assertEqual(norm["cabin_seconds"], 7260)
        self.assertEqual(norm["cabin_threshold_seconds"], 7200)
        self.assertEqual(norm["cabin_bai_count"], 8)
        self.assertEqual(norm["cabin_bai_hoan_thanh"], "1,2,3,4,5,6,7,8")
        self.assertEqual(norm["cabin_sessions_count"], 9)
        self.assertTrue(norm["cabin_dat"])
        self.assertEqual(len(norm["cabin_phien"]), 9)
        self.assertTrue(norm["caotoc_applies"])
        self.assertEqual(norm["caotoc_gio_str"], "1h4p")
        self.assertEqual(norm["caotoc_seconds"], 3873)
        self.assertAlmostEqual(norm["caotoc_km"], 66.41, places=2)
        self.assertAlmostEqual(norm["caotoc_van_toc_tb"], 61.0, places=1)
        self.assertEqual(norm["caotoc_sessions_count"], 2)
        self.assertTrue(norm["caotoc_dat"])
        self.assertEqual(norm["cabin_pull_last_result"]["elapsed_seconds"], 13)
        self.assertEqual(len(norm["cabin_pull_last_result"]["machines"]), 3)

    def test_config_preserves_existing_keys_and_hides_password(self):
        laixetrungbo_service.save_laixetrungbo_config(
            user="052000123456",
            password="super-secret-password",
            base_url="https://laixetrungbo.net",
            display_name="Trần Thái Trung Thắng",
            role="SupperTeacher",
        )
        with open(database.CONFIG_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        self.assertEqual(raw["discord_token"], "keep-this-token")
        self.assertEqual(raw["app_pin"], "keep-this-pin")
        self.assertEqual(raw["laixetrungbo_user"], "052000123456")

        pub = laixetrungbo_service.get_public_config_status()
        self.assertTrue(pub["configured"])
        self.assertNotIn("password", pub)
        self.assertNotIn("access_token", pub)

        r_unauth = self.client.get("/api/laixetrungbo/config")
        self.assertEqual(r_unauth.status_code, 401)
        with self.client.session_transaction() as sess:
            sess["dat_authed"] = True
        r = self.client.get("/api/laixetrungbo/config")
        self.assertEqual(r.status_code, 200)
        body = r.get_json()
        self.assertTrue(body["configured"])
        self.assertNotIn("super-secret-password", json.dumps(body))

    def test_client_login_relogin_on_401_and_polling_states(self):
        laixetrungbo_service.save_laixetrungbo_config("052000123456", "pw123")
        client = laixetrungbo_service.LaixeTrungBoClient()

        login_ok = _mock_resp(200, {
            "EC": 0,
            "EM": "OK",
            "DT": {
                "access_token": "tok-1",
                "username": "GV Test",
                "groupWithRoles": {"name": "SupperTeacher"},
            },
        })
        expired_401 = _mock_resp(401, {"EC": -1, "EM": "Token hết hạn"})
        login_ok_2 = _mock_resp(200, {
            "EC": 0,
            "EM": "OK",
            "DT": {"access_token": "tok-2", "username": "GV Test", "groupWithRoles": {"name": "SupperTeacher"}},
        })
        cached_ok = _mock_resp(200, {"EC": 0, "EM": "OK", "DT": SAMPLE_CACHED_DT})

        with patch.object(client._session, "post", side_effect=[login_ok, login_ok_2]) as mock_post, \
             patch.object(client._session, "request", side_effect=[expired_401, cached_ok]) as mock_req:
            res = client.get_student_cached("052202012315")
            self.assertTrue(res["success"])
            self.assertEqual(mock_post.call_count, 2)
            self.assertEqual(mock_req.call_count, 2)
            # Check login payload uses userEmail
            self.assertEqual(mock_post.call_args_list[0].kwargs["json"], {"userEmail": "052000123456", "password": "pw123"})

        # Polling: queued -> running -> transient 502 -> done -> fetch cached
        client._set_token("tok-valid")
        start_resp = _mock_resp(202, {"EC": 0, "DT": {"id": "job-1", "state": "queued", "step": "pull", "ahead": 1, "elapsedSeconds": 0}})
        poll_running = _mock_resp(200, {"EC": 0, "DT": {"id": "job-1", "state": "running", "step": "refresh", "ahead": 0, "elapsedSeconds": 5}})
        poll_502 = _mock_resp(502, {"EC": -1, "EM": "Bad gateway"})
        poll_done = _mock_resp(200, {"EC": 0, "DT": SAMPLE_PULL_DT})
        cached_after = _mock_resp(200, {"EC": 0, "DT": SAMPLE_CACHED_DT})

        steps_seen = []
        with patch.object(client._session, "request", side_effect=[start_resp, poll_running, poll_502, poll_done, cached_after]):
            res = client.pull_cabin_and_highway(
                "052202012315",
                poll_interval=0,
                max_wait_sec=10,
                progress_cb=lambda step="", state="", ahead=0, elapsed=0: steps_seen.append((state, step)),
            )
        self.assertTrue(res["success"])
        self.assertIn(("queued", "pull"), steps_seen)
        self.assertIn(("running", "refresh"), steps_seen)
        self.assertIn(("done", "done"), steps_seen)
        self.assertTrue(res["normalized"]["cabin_dat"])

        # Polling: immediate stop on HTTP 404
        start_resp2 = _mock_resp(202, {"EC": 0, "DT": {"id": "job-404", "state": "running", "step": "pull"}})
        poll_404 = _mock_resp(404, {"EC": -1, "EM": "Job not found"})
        with patch.object(client._session, "request", side_effect=[start_resp2, poll_404]) as mock_req2:
            res_404 = client.pull_cabin_and_highway("052202012315", poll_interval=0, max_wait_sec=10)
        self.assertFalse(res_404["success"])
        self.assertEqual(mock_req2.call_count, 2)

    def test_database_upsert_protects_cabin_web_fields_from_dat_overwrite(self):
        norm = laixetrungbo_service.normalize_cabin_caotoc_payload(SAMPLE_CACHED_DT, SAMPLE_STATUS_DT, SAMPLE_PULL_DT)
        st_payload = {"mahv": "52001-1", "cccd": "052202012315", "hoten": "NGUYỄN HOÀNG NAM", "hang": "B", "khoa": "CD_240B"}
        st_payload.update(norm)
        dat_app.db.upsert_student(st_payload)

        # Simulate subsequent /dat update with empty/zero cabin fields
        dat_app.db.upsert_student({
            "mahv": "52001-1",
            "cccd": "052202012315",
            "hoten": "NGUYỄN HOÀNG NAM",
            "quangduong": 815.0,
            "thoigian": 21.0,
            "thoigian_dem": 3.5,
            "thoigian_tudong": 2.5,
            "songay_str": "5/5 ngày",
            "cabin_web_synced": False,
            "cabin_gio_str": "",
            "cabin_seconds": 0,
            "cabin_phien": [],
            "caotoc_km": 0.0,
        })
        saved = dat_app.db.get_by_id("52001-1")
        self.assertTrue(saved["cabin_web_synced"])
        self.assertEqual(saved["cabin_gio_str"], "2h1p")
        self.assertEqual(saved["cabin_seconds"], 7260)
        self.assertEqual(len(saved["cabin_phien"]), 9)
        self.assertAlmostEqual(saved["caotoc_km"], 66.41, places=2)

        stats = dat_app.db.get_analytics()
        self.assertEqual(stats["overview"]["cabin_web_synced"], 1)
        self.assertEqual(stats["overview"]["cabin_web_dat"], 1)
        self.assertEqual(stats["overview"]["caotoc_web_dat"], 1)

    def test_totnghiep_service_with_and_without_pdf(self):
        norm = laixetrungbo_service.normalize_cabin_caotoc_payload(SAMPLE_CACHED_DT, SAMPLE_STATUS_DT, SAMPLE_PULL_DT)
        st = {
            "mahv": "52001-1",
            "cccd": "052202012315",
            "hoten": "NGUYỄN HOÀNG NAM",
            "hang": "B",
            "quangduong": 810.0,
            "quangduong_dat": True,
            "thoigian": 21.0,
            "thoigian_dat": True,
            "thoigian_dem": 3.5,
            "thoigian_dem_dat": True,
            "thoigian_tudong": 2.5,
            "thoigian_tudong_dat": True,
            "songay_str": "5/5 ngày",
            "songay_dat": True,
            "ketqua": "Đạt",
        }
        st.update(norm)

        # Case 1: Without PDF
        res_no_pdf = totnghiep_service.evaluate_student(dict(st), self.dl_dir)
        self.assertEqual(res_no_pdf["totnghiep_details"]["note_cabin"]["status"], "PASS")
        self.assertEqual(res_no_pdf["totnghiep_details"]["gio_cabin"]["status"], "PASS")
        self.assertEqual(res_no_pdf["totnghiep_details"]["gio_cao_toc"]["status"], "PASS")
        self.assertEqual(res_no_pdf["totnghiep_details"]["km_cao_toc"]["status"], "PASS")
        self.assertEqual(res_no_pdf["totnghiep_details"]["van_toc_tb"]["status"], "PASS")
        self.assertEqual(res_no_pdf["totnghiep_details"]["phap_luat"]["status"], "NONE")
        self.assertEqual(res_no_pdf["dieukien_totnghiep"], "Không")

        # Case 2: With PDF where cabin/highway were FAIL, web upgrades them to PASS
        pdf_path = os.path.join(self.dl_dir, "52001-1_lythuyet.pdf")
        with open(pdf_path, "wb") as f:
            f.write(b"%PDF-1.4 dummy")
        st_pdf = dict(st)
        st_pdf["lythuyet_pdf_filename"] = "52001-1_lythuyet.pdf"
        fake_pdf_res = {
            "ketqua_totnghiep": "Không",
            "is_dat": False,
            "failing_items": ["Note Cabin (Bài cabin)", "Giờ Cabin", "Giờ Cao Tốc", "Km Cao Tốc", "Vận tốc TB"],
            "passed_items": ["Pháp luật TT14", "Kỹ thuật lái xe TT14", "Cấu tạo TT14", "Đạo đức + PCCC TT14", "Mô phỏng (LT)", "Đã nộp SK", "Đã nộp HĐ"],
            "details": {
                k: {
                    "name": name,
                    "status": "FAIL" if k in ("note_cabin", "gio_cabin", "gio_cao_toc", "km_cao_toc", "van_toc_tb") else "PASS",
                    "exempt": is_ex,
                }
                for k, name, _, is_ex in totnghiep_service.ROW_DEFINITIONS
            },
            "xe_phan": "77A23180",
        }
        with patch.object(totnghiep_service, "evaluate_pdf_file", return_value=fake_pdf_res):
            res_with_pdf = totnghiep_service.evaluate_student(st_pdf, self.dl_dir)
        self.assertTrue(res_with_pdf["lythuyet_dat"])
        self.assertEqual(res_with_pdf["dieukien_totnghiep"], "Đạt")
        self.assertIn("laixetrungbo.net", res_with_pdf["totnghiep_details"]["gio_cabin"]["detail"])

    def test_flask_routes_and_excel_export(self):
        with self.client.session_transaction() as sess:
            sess["dat_authed"] = True
        dat_app.db.upsert_student({
            "mahv": "52001-1",
            "cccd": "052202012315",
            "hoten": "NGUYỄN HOÀNG NAM",
            "hang": "B",
            "khoa": "CD_240B",
        })

        # Before config -> need_config=True
        r_no_cfg = self.client.post("/api/laixetrungbo/cabin_pull", json={"student_key": "52001-1", "mode": "cached"})
        self.assertEqual(r_no_cfg.status_code, 400)
        self.assertTrue(r_no_cfg.get_json().get("need_config"))

        # Save config with mocked login
        fake_svc = MagicMock()
        fake_svc._lock = dat_app._init_lock
        fake_svc._access_token = "tok"
        fake_svc._connected = True
        fake_svc._display_name = "Trần Thái Trung Thắng"
        fake_svc._role = "SupperTeacher"
        fake_svc._base_url = "https://laixetrungbo.net"
        fake_svc._last_error = ""
        fake_svc.login.return_value = {
            "success": True,
            "user": "052000123456",
            "base_url": "https://laixetrungbo.net",
            "display_name": "Trần Thái Trung Thắng",
            "role": "SupperTeacher",
            "access_token": "tok",
        }
        norm = laixetrungbo_service.normalize_cabin_caotoc_payload(SAMPLE_CACHED_DT, SAMPLE_STATUS_DT, SAMPLE_PULL_DT)
        fake_svc.fetch_cached_cabin_and_highway.return_value = {
            "success": True,
            "normalized": norm,
            "status": SAMPLE_STATUS_DT,
            "cached": SAMPLE_CACHED_DT,
            "warning": None,
        }
        fake_svc.pull_cabin_and_highway.return_value = {
            "success": True,
            "message": "3/3 máy con đang hoạt động.",
            "normalized": norm,
            "pull_dt": SAMPLE_PULL_DT,
            "status": SAMPLE_STATUS_DT,
            "cached": SAMPLE_CACHED_DT,
        }

        with patch.object(laixetrungbo_service, "get_service", return_value=fake_svc):
            r_cfg = self.client.post("/api/laixetrungbo/config", json={"user": "052000123456", "password": "secret"})
            self.assertEqual(r_cfg.status_code, 200)
            self.assertTrue(r_cfg.get_json()["connected"])
            self.assertNotIn("secret", json.dumps(r_cfg.get_json()))

            r_status = self.client.post("/api/laixetrungbo/cabin_status", json={"student_key": "52001-1"})
            self.assertEqual(r_status.status_code, 200)
            self.assertTrue(r_status.get_json()["student"]["cabin_web_synced"])

            r_cached = self.client.post("/api/laixetrungbo/cabin_pull", json={"student_key": "52001-1", "mode": "cached"})
            self.assertEqual(r_cached.status_code, 200)
            self.assertEqual(r_cached.get_json()["student"]["cabin_bai_count"], 8)

            r_pull = self.client.post("/api/laixetrungbo/cabin_pull", json={"student_key": "52001-1", "mode": "pull"})
            self.assertEqual(r_pull.status_code, 200)
            job_id = r_pull.get_json()["job_id"]
            for _ in range(40):
                jr = self.client.get(f"/api/jobs/{job_id}").get_json()["job"]
                if jr["status"] in ("completed", "failed"):
                    break
                time.sleep(0.05)
            self.assertEqual(jr["status"], "completed")

            r_batch = self.client.post("/api/laixetrungbo/cabin_pull_batch", json={"mode": "course", "course": "CD_240B", "pull_mode": "cached"})
            self.assertEqual(r_batch.status_code, 200)
            b_job_id = r_batch.get_json()["job_id"]
            for _ in range(40):
                bjr = self.client.get(f"/api/jobs/{b_job_id}").get_json()["job"]
                if bjr["status"] in ("completed", "failed"):
                    break
                time.sleep(0.05)
            self.assertEqual(bjr["status"], "completed")
            self.assertEqual(bjr["result"]["ok_count"], 1)

        # Verify totnghiep_details endpoint returns web cabin/caotoc fields
        r_tn = self.client.get("/api/totnghiep_details/52001-1")
        self.assertEqual(r_tn.status_code, 200)
        tn_st = r_tn.get_json()["student"]
        self.assertTrue(tn_st["cabin_web_synced"])
        self.assertTrue(tn_st["cabin_dat"])
        self.assertTrue(tn_st["caotoc_dat"])

        # Verify Excel export has 22 columns (A1:V1)
        out_xlsx = os.path.join(self.tmp_dir, "out.xlsx")
        st_saved = dat_app.db.get_by_id("52001-1")
        export_excel.export_students_to_excel([st_saved], output_path=out_xlsx)
        wb = openpyxl.load_workbook(out_xlsx)
        ws = wb["Tất_Cả_Học_Viên"]
        merged = [str(m) for m in ws.merged_cells.ranges]
        self.assertIn("A1:V1", merged)
        headers = [ws.cell(row=5, column=c).value for c in range(1, 23)]
        self.assertEqual(headers[13], "Cabin (Web)")
        self.assertEqual(headers[14], "Cao tốc (Web)")
        self.assertIn("2h1p", ws.cell(row=6, column=14).value)
        self.assertIn("66.4km", ws.cell(row=6, column=15).value)

    def test_course_media_extraction_and_routes_and_path_traversal(self):
        import base64
        import zipfile

        # Valid 1x1 PNG (padded via Pillow-like bytes >= 32 bytes)
        png_bytes = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
        )
        b64_png = "data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii")

        laixetrungbo_service.save_laixetrungbo_config("052099001044", "pw123")
        svc = laixetrungbo_service.LaixeTrungBoClient()
        svc._set_token("tok-media")

        my_students_resp = _mock_resp(200, {
            "EC": 0,
            "DT": {
                "students": [
                    {"cccd": "052200001111", "hoTen": "NGUYỄN VĂN A", "ngaySinh": "01/02/2000", "maDK": "52001-17C1-01", "course": {"name": "CD_17C1", "hang": "C1"}},
                    {"cccd": "052200002222", "hoTen": "TRẦN THỊ B", "ngaySinh": "03/04/2001", "maDK": "52001-240B-01", "course": {"name": "CD_240B", "hang": "B"}},
                ]
            },
        })
        history_resp = _mock_resp(200, {
            "EC": 0,
            "DT": [
                {"cccd": "052200001111", "cccdFront": "/uploads/cccd-front.png", "cccdBack": "/uploads/cccd-back.png"}
            ],
        })
        profile_resp = _mock_resp(200, {
            "EC": 0,
            "DT": {"cccd": "052200001111", "hoTen": "NGUYỄN VĂN A", "portrait": b64_png, "course": {"name": "CD_17C1", "hang": "C1"}},
        })
        img_resp = MagicMock()
        img_resp.status_code = 200
        img_resp.content = png_bytes
        img_resp.headers = {"Content-Type": "image/png"}

        with patch.object(svc._session, "request", side_effect=[my_students_resp, history_resp, profile_resp]), \
             patch.object(svc._session, "get", return_value=img_resp):
            out_root = os.path.join(self.tmp_dir, "lxtb_media")
            res = svc.extract_course_media("17C1", out_root)

        self.assertTrue(res["success"])
        self.assertEqual(res["total"], 1)
        self.assertEqual(res["portrait_count"], 1)
        self.assertEqual(res["cccd_image_count"], 2)
        zip_path = os.path.join(out_root, res["zip_filename"])
        self.assertTrue(os.path.isfile(zip_path))
        with zipfile.ZipFile(zip_path, "r") as zf:
            names = zf.namelist()
        self.assertTrue(any(n.startswith("HinhThe/") for n in names))
        self.assertTrue(any(n.startswith("CCCD/") for n in names))
        self.assertTrue(any(n.endswith(".xlsx") for n in names))
        self.assertTrue(os.path.isfile(os.path.join(out_root, res["course_slug"], "manifest.json")))

        # Test Flask routes & path traversal guard
        orig_media_dir = dat_app.LXTB_MEDIA_DIR
        dat_app.LXTB_MEDIA_DIR = out_root
        try:
            with self.client.session_transaction() as sess:
                sess["dat_authed"] = True
            with patch.object(laixetrungbo_service, "get_service", return_value=svc):
                with patch.object(svc._session, "request", return_value=my_students_resp):
                    r_mc = self.client.get("/api/laixetrungbo/my_courses")
                self.assertEqual(r_mc.status_code, 200)
                self.assertEqual(r_mc.get_json()["total_students"], 2)

            r_saved_list = self.client.get("/api/laixetrungbo/saved_media")
            self.assertEqual(r_saved_list.status_code, 200)
            saved_items = r_saved_list.get_json()["items"]
            self.assertEqual(len(saved_items), 1)
            self.assertEqual(saved_items[0]["course_slug"], res["course_slug"])

            r_saved_det = self.client.get(f"/api/laixetrungbo/saved_media/{res['course_slug']}")
            self.assertEqual(r_saved_det.status_code, 200)
            self.assertEqual(r_saved_det.get_json()["portrait_count"], 1)

            r_saved_trav = self.client.get("/api/laixetrungbo/saved_media/..%2Fconfig")
            self.assertIn(r_saved_trav.status_code, (400, 404))

            p_rel = res["students"][0]["portrait_relpath"]
            r_img = self.client.get(f"/api/laixetrungbo/media_file/{res['course_slug']}/{p_rel}")
            self.assertEqual(r_img.status_code, 200)

            r_zip = self.client.get(f"/api/laixetrungbo/download_zip/{res['course_slug']}")
            self.assertEqual(r_zip.status_code, 200)

            r_trav = self.client.get("/api/laixetrungbo/media_file/17C1/../../config.json")
            self.assertIn(r_trav.status_code, (400, 404))
            r_trav2 = self.client.get("/api/laixetrungbo/download_zip/..%2Fconfig")
            self.assertIn(r_trav2.status_code, (400, 404))
        finally:
            dat_app.LXTB_MEDIA_DIR = orig_media_dir


if __name__ == "__main__":
    unittest.main()
