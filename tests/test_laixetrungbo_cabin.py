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
        self.orig_lxtb_env = {
            k: os.environ.pop(k, None)
            for k in ("LAIXETRUNGBO_USER", "LAIXETRUNGBO_PASS", "LAIXETRUNGBO_BASE_URL")
        }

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
        for k, v in self.orig_lxtb_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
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

    def test_gps_error_segment_analysis_and_routes(self):
        # Known distance between two Quy Nhon points (~0.63 km)
        d = laixetrungbo_service.haversine_km(13.806130, 109.208610, 13.807240, 109.214360)
        self.assertGreater(d, 0.55)
        self.assertLess(d, 0.72)

        sample_detail_dt = {
            "points": [
                {"lat": 13.817290, "lng": 109.147100, "time": "2026-12-21T22:25:00", "speed": 30},
                {"lat": 13.810000, "lng": 109.170000, "time": "2026-12-21T22:33:10", "speed": 28},
                {"lat": 13.806130, "lng": 109.208610, "time": "2026-12-21T22:42:08", "speed": 26},
                {"lat": 13.807240, "lng": 109.214360, "time": "2026-12-21T22:43:32", "speed": 27},
            ]
        }
        res = laixetrungbo_service.analyze_session_gps_segment(
            sample_detail_dt,
            err_start="22:33:10",
            err_end="22:43:39",
            fallback_date="2026-12-21",
        )
        self.assertTrue(res["has_gps"])
        self.assertEqual(res["total_points"], 4)
        self.assertEqual(res["segment_points_count"], 3)
        self.assertGreater(res["segment_km"], 4.0)
        self.assertTrue(res["is_moving"])
        self.assertGreater(res["avg_speed_kmh"], 20.0)
        self.assertEqual(res["start_time"], "22:33:10")
        self.assertEqual(res["end_time"], "22:43:32")
        self.assertEqual(len(res["checkpoints"]), 3)

        # Routes without config -> need_config=True
        with self.client.session_transaction() as sess:
            sess["dat_authed"] = True
        r_nc = self.client.get("/api/laixetrungbo/rejected_sessions")
        self.assertEqual(r_nc.status_code, 400)
        self.assertTrue(r_nc.get_json().get("need_config"))

        # Routes with config & mocked upstream APIs
        laixetrungbo_service.save_laixetrungbo_config("052099001044", "pw123")
        svc = laixetrungbo_service.LaixeTrungBoClient()
        svc._set_token("tok-gps")
        rej_resp = _mock_resp(200, {
            "EC": 0,
            "DT": {
                "totals": {"students": 1, "sessions": 1, "rejected": 1},
                "teachers": [{"id": 260, "name": "Trần Thái Trung Thắng", "kind": "me"}],
                "students": [{
                    "maDK": "52001-20261105-000096",
                    "hoTen": "NGUYỄN TRUNG ĐẠT",
                    "khoa": "CD_240B",
                    "sessions": [{
                        "plate": "76A40337",
                        "bienSo": "76A40337",
                        "tenGv": "Nguyễn Duy Trung",
                        "loginAt": "2026-12-21 19:27:02",
                        "ra": "2026-12-21 22:43:40",
                        "tongKm": 108.141,
                        "tongGiay": 11808,
                        "dupFrames": 4,
                        "totalFrames": 42,
                        "reasons": [{"rule": "frame", "text": "4 ảnh giống hệt nhau / 42 ảnh"}],
                    }],
                }],
            },
        })
        status_resp = _mock_resp(200, {
            "EC": 0,
            "DT": {"stretches": [{"from": "2026-12-21 22:33:10", "to": "2026-12-21 22:43:40"}]},
        })
        detail_resp = _mock_resp(200, {"EC": 0, "DT": sample_detail_dt})

        with patch.object(laixetrungbo_service, "get_service", return_value=svc):
            with patch.object(svc._session, "request", return_value=rej_resp):
                r_rej = self.client.get("/api/laixetrungbo/rejected_sessions")
            self.assertEqual(r_rej.status_code, 200)
            rj = r_rej.get_json()
            self.assertEqual(rj["total"], 1)
            self.assertEqual(rj["student_count"], 1)
            self.assertEqual(rj["sessions"][0]["ma_dk"], "52001-20261105-000096")
            self.assertEqual(rj["sessions"][0]["khoa"], "CD_240B")
            self.assertIn("4 ảnh giống hệt nhau", rj["sessions"][0]["reasons"])

            with patch.object(svc._session, "request", side_effect=[status_resp, detail_resp]):
                r_seg = self.client.post("/api/laixetrungbo/session_segment_km", json={
                    "ma_dk": "52001-20261105-000096",
                    "cccd": "038094008375",
                    "ngay": "2026-12-21",
                    "login_at": "2026-12-21T19:27:02",
                    "logout_at": "2026-12-21T22:43:40",
                })
            self.assertEqual(r_seg.status_code, 200)
            self.assertTrue(r_seg.get_json()["analysis"]["has_gps"])
            self.assertGreater(r_seg.get_json()["analysis"]["segment_km"], 4.0)

            # Batch endpoint (keep patch active while background thread runs)
            grp_resp = _mock_resp(200, {
                "EC": 0,
                "DT": {"groups": [{"g": "A", "n": 4, "first": "2026-12-21 22:33:10.000", "last": "2026-12-21 22:43:39.000"}]},
            })
            with patch.object(svc._session, "request", side_effect=[grp_resp, detail_resp]):
                r_batch = self.client.post("/api/laixetrungbo/session_segment_km_batch", json={
                    "sessions": [{
                        "hoten": "NGUYỄN TRUNG ĐẠT",
                        "khoa": "CD_240B",
                        "ma_dk": "52001-20261105-000096",
                        "cccd": "038094008375",
                        "plate": "76A40337",
                        "ngay": "2026-12-21",
                        "login_at": "2026-12-21 19:27:02",
                        "logout_at": "2026-12-21 22:43:40",
                        "tong_km": 108.14,
                        "reasons": "4 ảnh giống hệt nhau / 42 ảnh",
                    }],
                })
                self.assertEqual(r_batch.status_code, 200)
                b_job_id = r_batch.get_json()["job_id"]
                for _ in range(40):
                    bj = self.client.get(f"/api/jobs/{b_job_id}").get_json()["job"]
                    if bj["status"] in ("completed", "failed"):
                        break
                    time.sleep(0.05)
            self.assertEqual(bj["status"], "completed")
            self.assertEqual(bj["result"]["ok_count"], 1)
            batch_rows = bj["result"]["rows"]
            self.assertEqual(batch_rows[0]["start_time"], "22:33:10")

            # Export Excel endpoint
            orig_dl = dat_app.DOWNLOADS_DIR
            dat_app.DOWNLOADS_DIR = self.tmp_dir
            try:
                r_xls = self.client.post("/api/laixetrungbo/export_error_segments_excel", json={"rows": batch_rows})
                self.assertEqual(r_xls.status_code, 200)
                xls_bytes = r_xls.data
            finally:
                dat_app.DOWNLOADS_DIR = orig_dl
            xls_path = os.path.join(self.tmp_dir, "verify_seg.xlsx")
            with open(xls_path, "wb") as wf:
                wf.write(xls_bytes)
            wb = openpyxl.load_workbook(xls_path)
            ws = wb["Km_Doan_Loi_GPS"]
            hdrs = [ws.cell(row=4, column=c).value for c in range(1, 21)]
            self.assertIn("Bắt đầu lỗi", hdrs)
            self.assertIn("Km bắt đầu lỗi", hdrs)
            self.assertIn("Km chạy đoạn lỗi", hdrs)
            self.assertEqual(ws.cell(row=5, column=11).value, "22:33:10")
            self.assertIn("TỔNG CỘNG", str(ws.cell(row=6, column=2).value))
            wb.close()

            # Export basic Excel (unsorted input to verify student sorting + unique plates)
            basic_rows = [
                {
                    "hoten": "TRẦN VĂN B",
                    "khoa": "CD_240B",
                    "ngay": "2026-12-23",
                    "plate": "76A12345",
                    "has_gps": False,
                },
                dict(batch_rows[0], plate="76A99999", ngay="2026-12-22", duration_seconds=300, segment_km=3.81, start_time="10:00:00", end_time="10:05:00"),
                dict(batch_rows[0], plate="76A40337", ngay="2026-12-21", duration_seconds=600, segment_km=6.19, start_time="22:33:10", end_time="22:43:10"),
            ]
            orig_dl = dat_app.DOWNLOADS_DIR
            dat_app.DOWNLOADS_DIR = self.tmp_dir
            try:
                r_basic = self.client.post(
                    "/api/laixetrungbo/export_error_segments_excel",
                    json={"rows": basic_rows, "mode": "basic"},
                )
                self.assertEqual(r_basic.status_code, 200)
                basic_bytes = r_basic.data
            finally:
                dat_app.DOWNLOADS_DIR = orig_dl
            basic_path = os.path.join(self.tmp_dir, "verify_basic.xlsx")
            with open(basic_path, "wb") as wf:
                wf.write(basic_bytes)
            wb_b = openpyxl.load_workbook(basic_path)
            self.assertEqual(wb_b.sheetnames, ["Theo_Phien_Loi", "Tong_Hop_Theo_Hoc_Vien"])

            ws_ph = wb_b["Theo_Phien_Loi"]
            ph_hdrs = [ws_ph.cell(row=4, column=c).value for c in range(1, 9)]
            self.assertEqual(ph_hdrs, [
                "STT", "Họ và tên", "Khóa", "Ngày học",
                "Biển số xe lỗi", "Khung giờ lỗi", "Tổng thời gian lỗi", "Số kilomet lỗi (km)",
            ])
            # Sorted by student name, then date/start_time; subtotal row added when student has > 1 session
            self.assertEqual(ws_ph.cell(row=5, column=2).value, "NGUYỄN TRUNG ĐẠT")
            self.assertEqual(ws_ph.cell(row=5, column=4).value, "2026-12-21")
            self.assertEqual(ws_ph.cell(row=5, column=5).value, "76A40337")
            self.assertEqual(ws_ph.cell(row=6, column=2).value, "NGUYỄN TRUNG ĐẠT")
            self.assertEqual(ws_ph.cell(row=6, column=4).value, "2026-12-22")
            self.assertEqual(ws_ph.cell(row=6, column=5).value, "76A99999")
            # Subtotal row for NGUYỄN TRUNG ĐẠT (2 sessions)
            self.assertEqual(ws_ph.cell(row=7, column=2).value, "Tổng học viên: NGUYỄN TRUNG ĐẠT (2 phiên)")
            self.assertEqual(ws_ph.cell(row=7, column=7).value, "15p 00s")
            self.assertAlmostEqual(ws_ph.cell(row=7, column=8).value, 10.0, places=2)
            # Single session student (no subtotal row)
            self.assertEqual(ws_ph.cell(row=8, column=2).value, "TRẦN VĂN B")
            self.assertEqual(ws_ph.cell(row=8, column=7).value, "Chưa tính / Lỗi GPS")
            # Grand total (not double-counted)
            self.assertIn("TỔNG CỘNG", str(ws_ph.cell(row=9, column=2).value))
            self.assertEqual(ws_ph.cell(row=9, column=7).value, "15p 00s")
            self.assertAlmostEqual(ws_ph.cell(row=9, column=8).value, 10.0, places=2)

            ws_sum = wb_b["Tong_Hop_Theo_Hoc_Vien"]
            sum_hdrs = [ws_sum.cell(row=4, column=c).value for c in range(1, 8)]
            self.assertEqual(sum_hdrs, [
                "STT", "Họ và tên", "Khóa", "Số phiên lỗi",
                "Biển số xe lỗi", "Tổng thời gian lỗi", "Số kilomet lỗi (km)",
            ])
            self.assertEqual(ws_sum.cell(row=5, column=2).value, "NGUYỄN TRUNG ĐẠT")
            self.assertEqual(ws_sum.cell(row=5, column=4).value, 2)
            self.assertEqual(ws_sum.cell(row=5, column=5).value, "76A40337, 76A99999")
            self.assertEqual(ws_sum.cell(row=5, column=6).value, "15p 00s")
            self.assertAlmostEqual(ws_sum.cell(row=5, column=7).value, 10.0, places=2)
            self.assertIn("TỔNG CỘNG", str(ws_sum.cell(row=7, column=2).value))
            self.assertAlmostEqual(ws_sum.cell(row=7, column=7).value, 10.0, places=2)
            wb_b.close()


    def test_manual_save_cabin_and_caotoc(self):
        # Verify PIN auth guard blocks unauthenticated requests
        self.assertEqual(self.client.post("/api/laixetrungbo/cabin_manual_save", json={}).status_code, 401)
        with self.client.session_transaction() as sess:
            sess["dat_authed"] = True

        # Seed a student without Cabin data
        dat_app.db.upsert_student({
            "mahv": "52001-20261105-000888",
            "cccd": "052200008888",
            "hoten": "LÊ VĂN C",
            "khoa": "CD_17C1",
            "hang": "C1",
        }, auto_save=True)

        # 1. Manual save
        r_save = self.client.post("/api/laixetrungbo/cabin_manual_save", json={
            "student_key": "52001-20261105-000888",
            "cabin_gio_str": "2h15p",
            "cabin_threshold_str": "2h00p",
            "cabin_sessions_count": 3,
            "cabin_bai_hoan_thanh": [1, 2, 3, 4, 5, 6, 7, 8],
            "cabin_dat": "auto",
            "cabin_ghi_chu": "Nhập tay kiểm chứng",
            "caotoc_applies": True,
            "caotoc_gio_str": "1h05p",
            "caotoc_km": 68.5,
            "caotoc_van_toc_tb": 63.2,
            "caotoc_sessions_count": 2,
            "caotoc_dat": "auto",
            "caotoc_ghi_chu": "Đủ cao tốc",
        })
        self.assertEqual(r_save.status_code, 200)
        saved_st = r_save.get_json()["student"]
        self.assertTrue(saved_st["cabin_web_synced"])
        self.assertEqual(saved_st["cabin_source"], "manual")
        self.assertEqual(saved_st["cabin_gio_str"], "2h15p")
        self.assertEqual(saved_st["cabin_bai_count"], 8)
        self.assertTrue(saved_st["cabin_dat"])
        self.assertTrue(saved_st["caotoc_dat"])

        # Subsequent /dat update must NOT wipe manual Cabin + Cao tốc
        dat_app.db.upsert_student({
            "mahv": "52001-20261105-000888",
            "cccd": "052200008888",
            "hoten": "LÊ VĂN C",
            "quangduong": 500.0,
            "cabin_web_synced": False,
            "cabin_gio_str": "",
            "cabin_seconds": 0,
            "cabin_source": "",
        }, auto_save=True)
        after_dat = dat_app.db.get_by_id("52001-20261105-000888")
        self.assertTrue(after_dat["cabin_web_synced"])
        self.assertEqual(after_dat["cabin_source"], "manual")
        self.assertEqual(after_dat["cabin_gio_str"], "2h15p")

        # Verify removed Tab 3 routes return 404
        self.assertEqual(self.client.get("/api/laixetrungbo/cabin_export?format=json").status_code, 404)
        self.assertEqual(self.client.post("/api/laixetrungbo/cabin_import", json={}).status_code, 404)
        self.assertEqual(self.client.get("/api/laixetrungbo/peer_sync_config").status_code, 404)
        self.assertEqual(self.client.post("/api/laixetrungbo/peer_sync", json={}).status_code, 404)


    def test_multi_teacher_accounts_switch_delete_and_import_students(self):
        # Verify PIN auth guard blocks unauthenticated requests
        self.assertEqual(self.client.get("/api/laixetrungbo/accounts").status_code, 401)
        self.assertEqual(self.client.post("/api/laixetrungbo/accounts/switch", json={}).status_code, 401)
        self.assertEqual(self.client.post("/api/laixetrungbo/accounts/delete", json={}).status_code, 401)
        self.assertEqual(self.client.post("/api/laixetrungbo/accounts/import_students", json={}).status_code, 401)
        with self.client.session_transaction() as sess:
            sess["dat_authed"] = True

        # Save 2 teacher accounts (mock login)
        def _fake_login(user_email=None, password=None, base_url=None, timeout=25):
            names = {"gv1": ("Thầy Một", "Teacher"), "gv2": ("Cô Hai", "SupperTeacher")}
            dn, rl = names.get(user_email, (user_email, "Teacher"))
            return {"success": True, "user": user_email, "base_url": laixetrungbo_service.DEFAULT_BASE_URL, "display_name": dn, "role": rl}

        svc = laixetrungbo_service.get_service()
        with patch.object(svc, "login", side_effect=_fake_login):
            r1 = self.client.post("/api/laixetrungbo/config", json={"user": "gv1", "password": "secret-password-1", "note": "Xe 76A-11111"})
            self.assertEqual(r1.status_code, 200)
            r2 = self.client.post("/api/laixetrungbo/config", json={"user": "gv2", "password": "secret-password-2", "note": "Xe 76A-22222"})
            self.assertEqual(r2.status_code, 200)

        # List accounts — never leaks passwords
        r_list = self.client.get("/api/laixetrungbo/accounts")
        self.assertEqual(r_list.status_code, 200)
        lj = r_list.get_json()
        self.assertEqual(lj["active_user"], "gv2")
        self.assertEqual(len(lj["accounts"]), 2)
        self.assertNotIn("secret-password-1", str(lj))
        self.assertNotIn("secret-password-2", str(lj))

        # Switch back to gv1
        with patch.object(svc, "login", side_effect=_fake_login):
            r_sw = self.client.post("/api/laixetrungbo/accounts/switch", json={"user": "gv1"})
        self.assertEqual(r_sw.status_code, 200)
        self.assertEqual(r_sw.get_json()["active_user"], "gv1")

        # Seed existing student with DAT + Cabin data to verify import_students does NOT wipe it
        dat_app.db.upsert_student({
            "mahv": "52001-20261105-000555",
            "cccd": "052200005555",
            "hoten": "NGUYỄN VĂN CŨ",
            "khoa": "CD_17C1",
            "quangduong": 710.0,
            "cabin_web_synced": True,
            "cabin_gio_str": "2h05p",
            "cabin_seconds": 7500,
        }, auto_save=True)

        fake_students_res = {
            "success": True,
            "total_students": 2,
            "courses": [{"khoa": "CD_17C1", "count": 2}],
            "students": [
                {"cccd": "052200005555", "hoten": "NGUYỄN VĂN CŨ", "mahv": "52001-20261105-000555", "khoa": "CD_17C1", "hang": "C1"},
                {"cccd": "052200006666", "hoten": "PHẠM THỊ MỚI", "mahv": "52001-20261105-000666", "khoa": "CD_17C1", "hang": "C1"},
            ],
        }
        with patch.object(svc, "login", side_effect=_fake_login), \
             patch.object(svc, "list_my_students", return_value=fake_students_res):
            r_imp = self.client.post("/api/laixetrungbo/accounts/import_students", json={"user": "gv2"})
        self.assertEqual(r_imp.status_code, 200)
        ij = r_imp.get_json()
        self.assertEqual(ij["added"], 1)
        self.assertEqual(ij["updated"], 1)
        old_st = dat_app.db.get_by_id("52001-20261105-000555")
        self.assertEqual(old_st["quangduong"], 710.0)
        self.assertEqual(old_st["cabin_gio_str"], "2h05p")
        new_st = dat_app.db.get_by_id("52001-20261105-000666")
        self.assertIsNotNone(new_st)
        self.assertEqual(new_st["giaovien"], "Cô Hai")

        # Delete active account gv2 -> falls back to gv1
        r_del = self.client.post("/api/laixetrungbo/accounts/delete", json={"user": "gv2"})
        self.assertEqual(r_del.status_code, 200)
        dj = r_del.get_json()
        self.assertEqual(dj["active_user"], "gv1")
        self.assertEqual(len(dj["accounts"]), 1)

    def test_accounts_env_fallback_without_config_file(self):
        # Empty config.json with only env vars set (like on Render)
        with open(database.CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump({}, f)
        env_patch = {
            "LAIXETRUNGBO_USER": "env_gv_01",
            "LAIXETRUNGBO_PASS": "env-secret-1",
            "LAIXETRUNGBO_BASE_URL": laixetrungbo_service.DEFAULT_BASE_URL,
            "LAIXETRUNGBO_ACCOUNTS_JSON": json.dumps([
                {"user": "env_gv_02", "password": "env-secret-2", "display_name": "GV Hai"}
            ]),
        }
        with patch.dict(os.environ, env_patch, clear=False):
            accs = laixetrungbo_service.list_laixetrungbo_accounts(include_passwords=False)
            self.assertEqual(len(accs), 2)
            self.assertEqual(accs[0]["user"], "env_gv_01")
            self.assertTrue(accs[0]["is_active"])
            self.assertTrue(accs[0]["has_password"])
            self.assertNotIn("env-secret-1", str(accs))
            self.assertNotIn("env-secret-2", str(accs))
            self.assertEqual(accs[1]["user"], "env_gv_02")
            self.assertEqual(accs[1]["display_name"], "GV Hai")


    def test_hide_and_unhide_rejected_sessions(self):
        # Verify PIN auth guard blocks unauthenticated requests
        self.assertEqual(self.client.post("/api/laixetrungbo/rejected_sessions/hide", json={}).status_code, 401)
        self.assertEqual(self.client.post("/api/laixetrungbo/rejected_sessions/unhide", json={}).status_code, 401)
        with self.client.session_transaction() as sess:
            sess["dat_authed"] = True

        laixetrungbo_service.save_laixetrungbo_config("gv_test", "pw_test", display_name="GV Test", role="SupperTeacher")
        svc = laixetrungbo_service.get_service()
        svc._access_token = "tok_test"
        svc._connected = True
        rej_resp = _mock_resp(200, {
            "EC": 0,
            "DT": {
                "totals": {},
                "students": [
                    {
                        "maDK": "MDK-1",
                        "hoTen": "HỌC VIÊN A",
                        "khoa": "K1",
                        "sessions": [
                            {"plate": "76A11111", "loginAt": "2026-12-21 10:00:00", "ra": "2026-12-21 11:00:00", "tongKm": 20},
                            {"plate": "76A11111", "loginAt": "2026-12-22 10:00:00", "ra": "2026-12-22 11:00:00", "tongKm": 25},
                        ],
                    },
                    {
                        "maDK": "MDK-2",
                        "hoTen": "HỌC VIÊN B",
                        "khoa": "K1",
                        "sessions": [
                            {"plate": "76A22222", "loginAt": "2026-12-23 10:00:00", "ra": "2026-12-23 11:00:00", "tongKm": 30},
                        ],
                    },
                ],
            },
        })

        with patch.object(laixetrungbo_service, "get_service", return_value=svc):
            # Hide 1 session of MDK-1
            r_h1 = self.client.post("/api/laixetrungbo/rejected_sessions/hide", json={
                "session_keys": ["MDK-1|76A11111|2026-12-21 10:00:00"],
            })
            self.assertEqual(r_h1.status_code, 200)
            with patch.object(svc._session, "request", return_value=rej_resp):
                r_list1 = self.client.get("/api/laixetrungbo/rejected_sessions").get_json()
            self.assertEqual(r_list1["total"], 2)
            self.assertEqual(r_list1["student_count"], 2)
            self.assertEqual(r_list1["hidden_count"], 1)

            # Hide entire student MDK-2
            r_h2 = self.client.post("/api/laixetrungbo/rejected_sessions/hide", json={"student_keys": ["MDK-2"]})
            self.assertEqual(r_h2.status_code, 200)
            with patch.object(svc._session, "request", return_value=rej_resp):
                r_list2 = self.client.get("/api/laixetrungbo/rejected_sessions").get_json()
            self.assertEqual(r_list2["total"], 1)
            self.assertEqual(r_list2["student_count"], 1)
            self.assertEqual(r_list2["hidden_count"], 2)

            # Restore all
            r_un = self.client.post("/api/laixetrungbo/rejected_sessions/unhide", json={"clear_all": True})
            self.assertEqual(r_un.status_code, 200)
            with patch.object(svc._session, "request", return_value=rej_resp):
                r_list3 = self.client.get("/api/laixetrungbo/rejected_sessions").get_json()
            self.assertEqual(r_list3["total"], 3)
            self.assertEqual(r_list3["student_count"], 2)
            self.assertEqual(r_list3["hidden_count"], 0)


if __name__ == "__main__":
    unittest.main()
