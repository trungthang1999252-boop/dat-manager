"""
laixetrungbo_service.py - Client đồng bộ dữ liệu Cabin & Cao tốc từ https://laixetrungbo.net

Các endpoint đã xác thực trên https://laixetrungbo.net (quyền SupperTeacher):
1. POST /api/user/login
   Body: {"userEmail": "<cccd_or_email>", "password": "<password>"}
   Response: EC == 0, DT.access_token, DT.username, DT.userId, DT.groupWithRoles.name
2. GET  /api/account (kiểm tra phiên đăng nhập)
3. POST /api/super-teacher/my-students/cabin-status
   Body: {"cccd": "<cccd>"}
4. POST /api/super-teacher/my-students/cabin-pull
   Body: {"cccd": "<cccd>"} -> HTTP 202/200, DT.id (jobId)
5. GET  /api/super-teacher/my-students/cabin-pull/<jobId>
   Poll mỗi 3s khi state in ('queued', 'running'), tối đa 5 lỗi mạng liên tiếp (404 dừng ngay).
6. GET  /api/training/student-cached?cccd=<cccd>
   Trả DT.cabin & DT.caoToc.
"""

import base64
import json
import os
import re
import shutil
import threading
import time
import unicodedata
import urllib.parse
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

import requests

import database

DEFAULT_BASE_URL = "https://laixetrungbo.net"
MAX_POLL_FAILURES = 5

_CONFIG_LOCK = threading.Lock()
_SERVICE_LOCK = threading.Lock()
_service_instance = None

CABIN_WEB_FIELDS = (
    "cabin_web_synced",
    "cabin_web_sync_at",
    "cabin_gio_str",
    "cabin_seconds",
    "cabin_threshold_seconds",
    "cabin_hours",
    "cabin_bai_hoan_thanh",
    "cabin_bai_count",
    "cabin_sessions_count",
    "cabin_dat",
    "cabin_last_session_end",
    "cabin_ghi_chu",
    "cabin_phien",
    "caotoc_applies",
    "caotoc_gio_str",
    "caotoc_seconds",
    "caotoc_hours",
    "caotoc_km",
    "caotoc_van_toc_tb",
    "caotoc_sessions_count",
    "caotoc_dat",
    "caotoc_ghi_chu",
    "cabin_pull_last_result",
)


def _clean_base_url(base_url):
    url = str(base_url or DEFAULT_BASE_URL).strip().rstrip("/")
    if not url:
        return DEFAULT_BASE_URL
    if not re.match(r"^https?://", url, re.IGNORECASE):
        url = "https://" + url
    return url.rstrip("/")


def clean_cccd(raw):
    if not raw:
        return ""
    return re.sub(r"\D+", "", str(raw).strip())


def format_seconds_hm(seconds):
    """Định dạng số giây thành chuỗi giờ/phút ngắn gọn (vd: 7260 -> '2h01p')."""
    try:
        sec = max(0, int(round(float(seconds or 0))))
    except (TypeError, ValueError):
        sec = 0
    hours = sec // 3600
    minutes = (sec % 3600) // 60
    return f"{hours}h{minutes:02d}p"


def parse_hm_to_seconds(text):
    """Chuyển chuỗi '2h1p', '1h4p', '2 giờ 01 phút', '45p' thành số giây (int)."""
    if text is None:
        return 0
    if isinstance(text, (int, float)):
        return max(0, int(round(float(text))))
    s = str(text).strip().lower()
    if not s:
        return 0

    hours = 0
    minutes = 0
    secs = 0
    matched = False

    m_colon = re.fullmatch(r"(\d+)\s*:\s*(\d+)(?:\s*:\s*(\d+))?", s)
    if m_colon:
        hours = int(m_colon.group(1))
        minutes = int(m_colon.group(2))
        secs = int(m_colon.group(3) or 0)
        return hours * 3600 + minutes * 60 + secs

    m_h = re.search(r"(\d+)\s*(?:h|giờ|gio)", s)
    if m_h:
        hours = int(m_h.group(1))
        matched = True

    m_m = re.search(r"(\d+)\s*(?:p|phút|phut|m(?!s))", s)
    if m_m:
        minutes = int(m_m.group(1))
        matched = True

    m_s = re.search(r"(\d+)\s*(?:s|giây|giay)", s)
    if m_s:
        secs = int(m_s.group(1))
        matched = True

    if matched:
        return hours * 3600 + minutes * 60 + secs
    return 0


def parse_float_safe(val, default=0.0):
    """Chuyển số/chuỗi số (hỗ trợ dấu phẩy thập phân kiểu VN '66,4') thành float."""
    if val is None or val == "":
        return float(default)
    if isinstance(val, bool):
        return float(default)
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip()
    if not s:
        return float(default)
    m = re.search(r"-?\d+(?:[.,]\d+)?", s.replace(" ", ""))
    if not m:
        return float(default)
    num_str = m.group(0).replace(",", ".")
    try:
        return float(num_str)
    except ValueError:
        return float(default)


def _read_config_file():
    cfg_path = database.CONFIG_FILE
    if not os.path.exists(cfg_path):
        return {}
    try:
        with open(cfg_path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_config_file(cfg_data):
    cfg_path = database.CONFIG_FILE
    os.makedirs(os.path.dirname(os.path.abspath(cfg_path)), exist_ok=True)
    tmp_path = f"{cfg_path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(cfg_data, f, ensure_ascii=False, indent=2)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        os.replace(tmp_path, cfg_path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def load_laixetrungbo_config():
    """Đọc cấu hình laixetrungbo.net từ data/config.json, fallback sang biến môi trường."""
    with _CONFIG_LOCK:
        cfg = _read_config_file()

    user = str(cfg.get("laixetrungbo_user") or os.environ.get("LAIXETRUNGBO_USER") or "").strip()
    password = str(cfg.get("laixetrungbo_pass") or os.environ.get("LAIXETRUNGBO_PASS") or "")
    base_url = _clean_base_url(
        cfg.get("laixetrungbo_base_url") or os.environ.get("LAIXETRUNGBO_BASE_URL") or DEFAULT_BASE_URL
    )
    display_name = str(cfg.get("laixetrungbo_display_name") or "").strip()
    role = str(cfg.get("laixetrungbo_role") or "").strip()

    return {
        "user": user,
        "password": password,
        "base_url": base_url,
        "display_name": display_name,
        "role": role,
    }


def save_laixetrungbo_config(user, password, base_url=DEFAULT_BASE_URL, display_name="", role=""):
    """Lưu cấu hình đăng nhập laixetrungbo.net vào data/config.json (bảo toàn key khác)."""
    user_clean = str(user or "").strip()
    pass_val = str(password or "")
    base_clean = _clean_base_url(base_url)

    with _CONFIG_LOCK:
        cfg = _read_config_file()
        cfg["laixetrungbo_user"] = user_clean
        cfg["laixetrungbo_pass"] = pass_val
        cfg["laixetrungbo_base_url"] = base_clean
        if display_name:
            cfg["laixetrungbo_display_name"] = str(display_name).strip()
        if role:
            cfg["laixetrungbo_role"] = str(role).strip()
        _write_config_file(cfg)

    return {
        "user": user_clean,
        "base_url": base_clean,
        "display_name": str(display_name or "").strip(),
        "role": str(role or "").strip(),
    }


def get_public_config_status():
    """Trả trạng thái kết nối công khai (TUYỆT ĐỐI không lộ password hay access_token)."""
    svc = get_service()
    cfg = load_laixetrungbo_config()
    with svc._lock:
        connected = bool(svc._access_token and svc._connected)
        display_name = svc._display_name or cfg.get("display_name", "")
        role = svc._role or cfg.get("role", "")
        active_base = svc._base_url or cfg.get("base_url", DEFAULT_BASE_URL)
        last_error = svc._last_error
    return {
        "configured": bool(cfg.get("user") and cfg.get("password")),
        "user": cfg.get("user", ""),
        "base_url": active_base,
        "connected": connected,
        "display_name": display_name,
        "role": role,
        "last_error": last_error,
    }


def _normalize_cabin_sessions(raw_sessions):
    sessions = []
    if not isinstance(raw_sessions, list):
        return sessions
    for item in raw_sessions:
        if not isinstance(item, dict):
            continue
        try:
            giay = int(round(float(item.get("giay") or 0)))
        except (TypeError, ValueError):
            giay = 0
        id_raw = item.get("idBaiTap")
        try:
            id_bai = int(id_raw) if id_raw not in (None, "") else 0
        except (TypeError, ValueError):
            id_bai = 0
        sessions.append({
            "idBaiTap": id_bai,
            "baiTap": str(item.get("baiTap") or "").strip(),
            "ngay": str(item.get("ngay") or "").strip(),
            "gioVao": str(item.get("gioVao") or "").strip(),
            "gioRa": str(item.get("gioRa") or "").strip(),
            "giay": max(0, giay),
        })
    return sessions


def _extract_lesson_ids(bai_str, sessions):
    ids = []
    seen = set()
    if bai_str:
        for part in re.split(r"[,;\s]+", str(bai_str)):
            p = part.strip()
            if not p:
                continue
            try:
                num = int(p)
                if num > 0 and num not in seen:
                    seen.add(num)
                    ids.append(num)
            except ValueError:
                continue
    if not ids and sessions:
        for s in sessions:
            id_bai = s.get("idBaiTap")
            if isinstance(id_bai, int) and id_bai > 0 and id_bai not in seen:
                seen.add(id_bai)
                ids.append(id_bai)
    ids.sort()
    return ids


def _trim_pull_summary_side(side):
    if not isinstance(side, dict):
        return None
    cab = side.get("cabin") if isinstance(side.get("cabin"), dict) else {}
    hw = side.get("highway") if isinstance(side.get("highway"), dict) else {}
    return {
        "cabin": {
            "seconds": int(round(parse_float_safe(cab.get("seconds"), 0))),
            "thresholdSeconds": int(round(parse_float_safe(cab.get("thresholdSeconds"), 7200))),
            "sessions": int(round(parse_float_safe(cab.get("sessions"), 0))),
            "eligible": cab.get("eligible") if isinstance(cab.get("eligible"), bool) else None,
            "lastSessionEnd": cab.get("lastSessionEnd") or "",
        },
        "highway": {
            "hasData": bool(hw.get("hasData")),
            "seconds": int(round(parse_float_safe(hw.get("seconds"), 0))),
            "km": round(parse_float_safe(hw.get("km"), 0.0), 2),
            "sessions": int(round(parse_float_safe(hw.get("sessions"), 0))),
            "eligible": hw.get("eligible") if isinstance(hw.get("eligible"), bool) else None,
        },
        "highwayApplies": side.get("highwayApplies") if isinstance(side.get("highwayApplies"), bool) else True,
    }


def _trim_machines(machines):
    out = []
    if not isinstance(machines, list):
        return out
    for m in machines[:20]:
        if not isinstance(m, dict):
            continue
        out.append({
            "id": m.get("id"),
            "name": str(m.get("name") or ""),
            "status": str(m.get("status") or ""),
            "responded": m.get("responded"),
            "recordsOnCabin": m.get("recordsOnCabin"),
            "note": str(m.get("note") or "")[:200] if m.get("note") else None,
        })
    return out


def normalize_cabin_caotoc_payload(cached_dt=None, status_dt=None, pull_dt=None):
    """
    Chuẩn hóa dữ liệu Cabin & Cao tốc từ các endpoint laixetrungbo.net thành dict phẳng
    lưu trực tiếp lên bản ghi student trong StudentDatabase.
    """
    now_str = datetime.now().strftime("%d/%m/%Y %H:%M:%S")

    cached_dt = cached_dt if isinstance(cached_dt, dict) else {}
    status_dt = status_dt if isinstance(status_dt, dict) else {}
    pull_dt = pull_dt if isinstance(pull_dt, dict) else {}

    cached_cabin = cached_dt.get("cabin") if isinstance(cached_dt.get("cabin"), dict) else {}
    cached_caotoc = cached_dt.get("caoToc") if isinstance(cached_dt.get("caoToc"), dict) else {}

    pull_result = pull_dt.get("result") if isinstance(pull_dt.get("result"), dict) else {}
    pull_after = pull_result.get("after") if isinstance(pull_result.get("after"), dict) else {}
    pull_after_cabin = pull_after.get("cabin") if isinstance(pull_after.get("cabin"), dict) else {}
    pull_after_hw = pull_after.get("highway") if isinstance(pull_after.get("highway"), dict) else {}

    status_current = status_dt.get("current") if isinstance(status_dt.get("current"), dict) else {}
    status_cabin = status_current.get("cabin") if isinstance(status_current.get("cabin"), dict) else {}
    status_hw = status_current.get("highway") if isinstance(status_current.get("highway"), dict) else {}

    # ----- NHÓM CABIN -----
    sessions = _normalize_cabin_sessions(cached_cabin.get("phien"))
    raw_bai = str(cached_cabin.get("baiHoanThanh") or "").strip()
    lesson_ids = _extract_lesson_ids(raw_bai, sessions)
    bai_str = ",".join(str(x) for x in lesson_ids) if lesson_ids else raw_bai
    bai_count = len(lesson_ids)

    raw_cabin_sec = (
        pull_after_cabin.get("seconds")
        if pull_after_cabin.get("seconds") is not None
        else status_cabin.get("seconds")
    )
    if raw_cabin_sec is not None:
        cabin_seconds = max(0, int(round(parse_float_safe(raw_cabin_sec, 0))))
    else:
        parsed_sec = parse_hm_to_seconds(cached_cabin.get("tongGio"))
        if parsed_sec > 0:
            cabin_seconds = parsed_sec
        else:
            cabin_seconds = sum(s.get("giay", 0) for s in sessions)

    raw_threshold = (
        pull_after_cabin.get("thresholdSeconds")
        if pull_after_cabin.get("thresholdSeconds") is not None
        else status_cabin.get("thresholdSeconds")
    )
    cabin_threshold_seconds = max(60, int(round(parse_float_safe(raw_threshold, 7200)))) if raw_threshold else 7200

    cabin_gio_str = str(cached_cabin.get("tongGio") or "").strip() or format_seconds_hm(cabin_seconds)
    cabin_hours = round(cabin_seconds / 3600.0, 2)

    raw_sessions_count = (
        pull_after_cabin.get("sessions")
        if pull_after_cabin.get("sessions") is not None
        else status_cabin.get("sessions")
    )
    cabin_sessions_count = (
        max(0, int(round(parse_float_safe(raw_sessions_count, 0))))
        if raw_sessions_count is not None
        else len(sessions)
    )

    if isinstance(pull_after_cabin.get("eligible"), bool):
        cabin_dat = pull_after_cabin["eligible"]
    elif isinstance(cached_cabin.get("hoanThanh"), bool):
        cabin_dat = cached_cabin["hoanThanh"]
    elif isinstance(status_cabin.get("eligible"), bool):
        cabin_dat = status_cabin["eligible"]
    else:
        cabin_dat = bool(cabin_seconds >= cabin_threshold_seconds and (bai_count >= 8 if bai_count > 0 else True))

    cabin_last_session_end = str(
        pull_after_cabin.get("lastSessionEnd")
        or status_cabin.get("lastSessionEnd")
        or ""
    ).strip()
    if not cabin_last_session_end and sessions:
        last_s = sessions[-1]
        if last_s.get("ngay"):
            cabin_last_session_end = f"{last_s['ngay']} {last_s.get('gioRa', '')}".strip()

    cabin_ghi_chu = str(cached_cabin.get("ghiChu") or "").strip()

    # ----- NHÓM CAO TỐC -----
    if isinstance(pull_after.get("highwayApplies"), bool):
        caotoc_applies = pull_after["highwayApplies"]
    elif isinstance(status_current.get("highwayApplies"), bool):
        caotoc_applies = status_current["highwayApplies"]
    else:
        caotoc_applies = True

    raw_hw_sec = (
        pull_after_hw.get("seconds")
        if pull_after_hw.get("seconds") is not None
        else status_hw.get("seconds")
    )
    if raw_hw_sec is not None:
        caotoc_seconds = max(0, int(round(parse_float_safe(raw_hw_sec, 0))))
    else:
        caotoc_seconds = parse_hm_to_seconds(cached_caotoc.get("tongGio"))

    caotoc_gio_str = str(cached_caotoc.get("tongGio") or "").strip() or format_seconds_hm(caotoc_seconds)
    caotoc_hours = round(caotoc_seconds / 3600.0, 2)

    raw_hw_km = (
        pull_after_hw.get("km")
        if pull_after_hw.get("km") is not None
        else status_hw.get("km")
    )
    if raw_hw_km is not None:
        caotoc_km = round(parse_float_safe(raw_hw_km, 0.0), 2)
    else:
        caotoc_km = round(parse_float_safe(cached_caotoc.get("tongKm"), 0.0), 2)

    caotoc_van_toc_tb = round(parse_float_safe(cached_caotoc.get("vanTocTB"), 0.0), 1)
    if caotoc_van_toc_tb <= 0.0 and caotoc_km > 0.0 and caotoc_seconds > 0:
        caotoc_van_toc_tb = round(caotoc_km / (caotoc_seconds / 3600.0), 1)

    raw_hw_sessions = (
        pull_after_hw.get("sessions")
        if pull_after_hw.get("sessions") is not None
        else status_hw.get("sessions")
    )
    caotoc_sessions_count = (
        max(0, int(round(parse_float_safe(raw_hw_sessions, 0))))
        if raw_hw_sessions is not None
        else 0
    )

    if caotoc_applies is False:
        caotoc_dat = True
    elif isinstance(pull_after_hw.get("eligible"), bool):
        caotoc_dat = pull_after_hw["eligible"]
    elif isinstance(cached_caotoc.get("hoanThanh"), bool):
        caotoc_dat = cached_caotoc["hoanThanh"]
    elif isinstance(status_hw.get("eligible"), bool):
        caotoc_dat = status_hw["eligible"]
    else:
        caotoc_dat = bool(caotoc_seconds >= 3600 and caotoc_km >= 60.0 and caotoc_van_toc_tb >= 60.0)

    caotoc_ghi_chu = str(cached_caotoc.get("ghiChu") or "").strip()

    normalized = {
        "cabin_web_synced": True,
        "cabin_web_sync_at": now_str,
        "cabin_gio_str": cabin_gio_str,
        "cabin_seconds": cabin_seconds,
        "cabin_threshold_seconds": cabin_threshold_seconds,
        "cabin_hours": cabin_hours,
        "cabin_bai_hoan_thanh": bai_str,
        "cabin_bai_count": bai_count,
        "cabin_sessions_count": cabin_sessions_count,
        "cabin_dat": bool(cabin_dat),
        "cabin_last_session_end": cabin_last_session_end,
        "cabin_ghi_chu": cabin_ghi_chu,
        "cabin_phien": sessions,
        "caotoc_applies": bool(caotoc_applies),
        "caotoc_gio_str": caotoc_gio_str,
        "caotoc_seconds": caotoc_seconds,
        "caotoc_hours": caotoc_hours,
        "caotoc_km": caotoc_km,
        "caotoc_van_toc_tb": caotoc_van_toc_tb,
        "caotoc_sessions_count": caotoc_sessions_count,
        "caotoc_dat": bool(caotoc_dat),
        "caotoc_ghi_chu": caotoc_ghi_chu,
    }

    if pull_dt and pull_result:
        raw_changes = pull_result.get("changes") if isinstance(pull_result.get("changes"), dict) else {}
        warnings = pull_result.get("warnings") if isinstance(pull_result.get("warnings"), list) else []
        normalized["cabin_pull_last_result"] = {
            "at": now_str,
            "outcome": str(pull_result.get("outcome") or ""),
            "message": str(pull_result.get("message") or "")[:300],
            "elapsed_seconds": int(round(parse_float_safe(pull_dt.get("elapsedSeconds"), 0))),
            "machines": _trim_machines(pull_result.get("machines")),
            "before": _trim_pull_summary_side(pull_result.get("before")),
            "after": _trim_pull_summary_side(pull_result.get("after")),
            "changes": {
                "cabinSecondsAdded": int(round(parse_float_safe(raw_changes.get("cabinSecondsAdded"), 0))),
                "cabinSessionsAdded": int(round(parse_float_safe(raw_changes.get("cabinSessionsAdded"), 0))),
                "cabinRecordsAdded": int(round(parse_float_safe(raw_changes.get("cabinRecordsAdded"), 0))),
                "cabinRecordsRemoved": int(round(parse_float_safe(raw_changes.get("cabinRecordsRemoved"), 0))),
                "highwaySecondsAdded": int(round(parse_float_safe(raw_changes.get("highwaySecondsAdded"), 0))),
                "highwaySessionsAdded": int(round(parse_float_safe(raw_changes.get("highwaySessionsAdded"), 0))),
                "highwayKmAdded": round(parse_float_safe(raw_changes.get("highwayKmAdded"), 0.0), 2),
            },
            "warnings": [str(w)[:200] for w in warnings[:10]],
        }

    return normalized


class LaixeTrungBoClient:
    """Client HTTP thread-safe giao tiếp với API của https://laixetrungbo.net."""

    def __init__(self, base_url=None):
        self._lock = threading.Lock()
        self._req_lock = threading.Lock()
        cfg = load_laixetrungbo_config()
        self._base_url = _clean_base_url(base_url or cfg.get("base_url") or DEFAULT_BASE_URL)
        self._session = requests.Session()
        self._session.headers.update({
            "Accept": "application/json, text/plain, */*",
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
        })
        self._access_token = None
        self._connected = False
        self._display_name = cfg.get("display_name", "")
        self._role = cfg.get("role", "")
        self._last_error = ""

    def _build_url(self, path):
        if path.startswith("http://") or path.startswith("https://"):
            return path
        if not path.startswith("/"):
            path = "/" + path
        return self._base_url + path

    def _set_token(self, token, display_name="", role=""):
        with self._lock:
            self._access_token = token or None
            self._connected = bool(token)
            if display_name:
                self._display_name = str(display_name).strip()
            if role:
                self._role = str(role).strip()
            if self._access_token:
                self._session.headers["Authorization"] = f"Bearer {self._access_token}"
            else:
                self._session.headers.pop("Authorization", None)

    def _is_auth_expired_response(self, status_code, payload):
        if status_code in (401, 403):
            return True
        if isinstance(payload, dict):
            em = str(payload.get("EM") or "").lower()
            ec = payload.get("EC")
            if ec in (-1, 401, 403) and any(
                kw in em for kw in ("đăng nhập", "login", "token", "unauthorized", "hết hạn", "session", "phiên")
            ):
                return True
        return False

    def login(self, user_email=None, password=None, base_url=None, timeout=25):
        """Đăng nhập vào laixetrungbo.net qua POST /api/user/login."""
        cfg = load_laixetrungbo_config()
        target_user = str(user_email if user_email is not None else cfg.get("user") or "").strip()
        target_pass = str(password if password is not None else cfg.get("password") or "")
        target_base = _clean_base_url(base_url or cfg.get("base_url") or self._base_url or DEFAULT_BASE_URL)

        if not target_user or not target_pass:
            msg = "Chưa cấu hình tài khoản (CCCD/Email) hoặc mật khẩu laixetrungbo.net."
            with self._lock:
                self._connected = False
                self._last_error = msg
            return {"success": False, "error": msg}

        with self._req_lock:
            with self._lock:
                self._base_url = target_base
                self._session.headers["Origin"] = target_base
                self._session.headers["Referer"] = target_base + "/"
                self._session.headers.pop("Authorization", None)

            try:
                resp = self._session.post(
                    self._build_url("/api/user/login"),
                    json={"userEmail": target_user, "password": target_pass},
                    timeout=timeout,
                )
            except Exception as ex:
                msg = f"Không kết nối được tới {target_base}: {ex}"
                with self._lock:
                    self._connected = False
                    self._last_error = msg
                return {"success": False, "error": msg}

            try:
                data = resp.json()
            except Exception:
                msg = f"Máy chủ trả về phản hồi không hợp lệ (HTTP {resp.status_code})."
                with self._lock:
                    self._connected = False
                    self._last_error = msg
                return {"success": False, "error": msg}

            if resp.status_code >= 400 or not isinstance(data, dict) or data.get("EC") != 0:
                msg = (data.get("EM") if isinstance(data, dict) else None) or f"Đăng nhập thất bại (HTTP {resp.status_code})."
                with self._lock:
                    self._access_token = None
                    self._connected = False
                    self._last_error = msg
                return {"success": False, "error": msg}

            dt = data.get("DT") if isinstance(data.get("DT"), dict) else {}
            token = dt.get("access_token") or ""
            display_name = str(dt.get("username") or dt.get("displayName") or target_user).strip()
            gwr = dt.get("groupWithRoles") if isinstance(dt.get("groupWithRoles"), dict) else {}
            role = str(gwr.get("name") or dt.get("role") or "").strip()

            if not token:
                msg = "Đăng nhập phản hồi OK nhưng thiếu access_token."
                with self._lock:
                    self._connected = False
                    self._last_error = msg
                return {"success": False, "error": msg}

            self._set_token(token, display_name=display_name, role=role)
            with self._lock:
                self._last_error = ""

            return {
                "success": True,
                "user": target_user,
                "base_url": target_base,
                "display_name": display_name,
                "role": role,
                "access_token": token,
            }

    def check_account(self, timeout=15):
        """Kiểm tra phiên hiện tại bằng GET /api/account."""
        return self._request("GET", "/api/account", retry_auth=True, timeout=timeout)

    def ensure_logged_in(self):
        with self._lock:
            has_token = bool(self._access_token)
        if has_token:
            return {"success": True}
        return self.login()

    def _request(self, method, path, retry_auth=True, timeout=30, **kwargs):
        auth_res = self.ensure_logged_in()
        if not auth_res.get("success"):
            return {"success": False, "status_code": 401, "error": auth_res.get("error", "Chưa đăng nhập laixetrungbo.net.")}

        url = self._build_url(path)
        try:
            with self._req_lock:
                resp = self._session.request(method, url, timeout=timeout, **kwargs)
        except Exception as ex:
            return {"success": False, "status_code": 0, "error": f"Lỗi kết nối tới laixetrungbo.net: {ex}"}

        try:
            data = resp.json()
        except Exception:
            data = None

        if retry_auth and self._is_auth_expired_response(resp.status_code, data):
            relogin = self.login()
            if not relogin.get("success"):
                return {
                    "success": False,
                    "status_code": resp.status_code,
                    "error": relogin.get("error") or "Phiên đăng nhập laixetrungbo.net đã hết hạn.",
                }
            try:
                with self._req_lock:
                    resp = self._session.request(method, url, timeout=timeout, **kwargs)
            except Exception as ex:
                return {"success": False, "status_code": 0, "error": f"Lỗi kết nối sau khi đăng nhập lại: {ex}"}
            try:
                data = resp.json()
            except Exception:
                data = None

        if not isinstance(data, dict):
            return {
                "success": False,
                "status_code": resp.status_code,
                "error": f"Phản hồi không phải JSON hợp lệ (HTTP {resp.status_code}).",
            }

        if resp.status_code >= 400 or data.get("EC") not in (0, None):
            err_msg = data.get("EM") or f"Yêu cầu thất bại (HTTP {resp.status_code})."
            return {
                "success": False,
                "status_code": resp.status_code,
                "error": err_msg,
                "data": data,
            }

        return {
            "success": True,
            "status_code": resp.status_code,
            "EC": data.get("EC", 0),
            "EM": data.get("EM", "OK"),
            "DT": data.get("DT"),
        }

    def check_cabin_status(self, cccd, timeout=60):
        """Kiểm tra trạng thái máy chủ Cabin & tổng giờ/km hiện có của học viên."""
        c = clean_cccd(cccd)
        if not c:
            return {"success": False, "error": "Thiếu số CCCD hợp lệ."}
        return self._request(
            "POST",
            "/api/super-teacher/my-students/cabin-status",
            retry_auth=True,
            timeout=timeout,
            json={"cccd": c},
        )

    def get_student_cached(self, cccd, timeout=30):
        """Đọc nhanh dữ liệu đào tạo (gồm DT.cabin và DT.caoToc) từ cache web."""
        c = clean_cccd(cccd)
        if not c:
            return {"success": False, "error": "Thiếu số CCCD hợp lệ."}
        q = urllib.parse.urlencode({"cccd": c})
        return self._request(
            "GET",
            f"/api/training/student-cached?{q}",
            retry_auth=True,
            timeout=timeout,
        )

    def fetch_cached_cabin_and_highway(self, cccd):
        """Đọc nhanh dữ liệu Cabin + Cao tốc (cached + status), lỗi 1 bên vẫn giữ bên kia."""
        c = clean_cccd(cccd)
        if not c:
            return {"success": False, "error": "Học viên chưa có số CCCD để đồng bộ từ laixetrungbo.net."}

        cached_res = self.get_student_cached(c)
        status_res = self.check_cabin_status(c)

        cached_dt = cached_res.get("DT") if cached_res.get("success") else None
        status_dt = status_res.get("DT") if status_res.get("success") else None

        if not cached_res.get("success") and not status_res.get("success"):
            err = cached_res.get("error") or status_res.get("error") or "Không đọc được dữ liệu Cabin + Cao tốc."
            return {"success": False, "error": err, "status": None, "cached": None, "normalized": None}

        normalized = normalize_cabin_caotoc_payload(cached_dt=cached_dt, status_dt=status_dt)
        partial_warn = None
        if not cached_res.get("success"):
            partial_warn = f"Không đọc được chi tiết buổi tập ({cached_res.get('error')})"
        elif not status_res.get("success"):
            partial_warn = f"Không kiểm tra được máy chủ Cabin ({status_res.get('error')})"

        return {
            "success": True,
            "normalized": normalized,
            "status": status_dt,
            "cached": cached_dt,
            "warning": partial_warn,
            "error": None,
        }

    def pull_cabin_and_highway(self, cccd, poll_interval=3.0, max_wait_sec=120, progress_cb=None):
        """
        Gửi lệnh kéo trực tiếp dữ liệu Cabin + Cao tốc từ các máy con (02/03/04) qua web:
        POST cabin-pull -> poll GET cabin-pull/<jobId> -> GET student-cached (+ cabin-status nếu cần).
        """
        c = clean_cccd(cccd)
        if not c:
            return {"success": False, "error": "Học viên chưa có số CCCD để kéo dữ liệu từ laixetrungbo.net."}

        start_res = self._request(
            "POST",
            "/api/super-teacher/my-students/cabin-pull",
            retry_auth=True,
            timeout=60,
            json={"cccd": c},
        )
        if not start_res.get("success"):
            return {"success": False, "error": start_res.get("error") or "Không khởi tạo được lượt kéo Cabin."}

        start_dt = start_res.get("DT") if isinstance(start_res.get("DT"), dict) else {}
        job_id = str(start_dt.get("id") or "").strip()
        if not job_id:
            return {"success": False, "error": "Phản hồi cabin-pull không có mã job (DT.id)."}

        if progress_cb:
            try:
                progress_cb(
                    step=start_dt.get("step") or "pull",
                    state=start_dt.get("state") or "queued",
                    ahead=start_dt.get("ahead") or 0,
                    elapsed=start_dt.get("elapsedSeconds") or 0,
                )
            except Exception:
                pass

        deadline = time.monotonic() + max(5.0, float(max_wait_sec))
        poll_failures = 0
        final_dt = start_dt
        encoded_job_id = urllib.parse.quote(job_id, safe="")

        while True:
            cur_state = str(final_dt.get("state") or "").lower()
            if cur_state not in ("queued", "running"):
                break

            if time.monotonic() >= deadline:
                return {
                    "success": False,
                    "error": f"Quá thời gian chờ kéo dữ liệu Cabin ({int(max_wait_sec)} giây).",
                    "pull_dt": final_dt,
                }

            if poll_interval > 0:
                time.sleep(poll_interval)

            poll_res = self._request(
                "GET",
                f"/api/super-teacher/my-students/cabin-pull/{encoded_job_id}",
                retry_auth=True,
                timeout=30,
            )

            if not poll_res.get("success"):
                if poll_res.get("status_code") == 404:
                    return {
                        "success": False,
                        "error": poll_res.get("error") or "Lượt kéo Cabin không tồn tại trên máy chủ (404).",
                        "pull_dt": final_dt,
                    }
                poll_failures += 1
                if poll_failures >= MAX_POLL_FAILURES:
                    return {
                        "success": False,
                        "error": poll_res.get("error") or f"Mất kết nối khi theo dõi lượt kéo ({MAX_POLL_FAILURES} lần liên tiếp).",
                        "pull_dt": final_dt,
                    }
                continue

            poll_failures = 0
            dt = poll_res.get("DT")
            if not isinstance(dt, dict):
                poll_failures += 1
                if poll_failures >= MAX_POLL_FAILURES:
                    return {"success": False, "error": "Dữ liệu tiến độ kéo Cabin không hợp lệ."}
                continue

            final_dt = dt
            if progress_cb:
                try:
                    progress_cb(
                        step=final_dt.get("step") or "",
                        state=final_dt.get("state") or "",
                        ahead=final_dt.get("ahead") or 0,
                        elapsed=final_dt.get("elapsedSeconds") or 0,
                    )
                except Exception:
                    pass

        pull_result = final_dt.get("result") if isinstance(final_dt.get("result"), dict) else {}
        final_state = str(final_dt.get("state") or "").lower()
        final_err = final_dt.get("error")
        outcome = str(pull_result.get("outcome") or "").lower()

        if final_state == "failed" or (final_err and not pull_result) or outcome == "failed":
            err_msg = str(final_err or pull_result.get("message") or "Kéo dữ liệu từ máy chủ Cabin thất bại.")
            return {
                "success": False,
                "error": err_msg,
                "pull_dt": final_dt,
            }

        # Đọc lại chi tiết buổi tập & cao tốc sau khi máy chủ Cabin cập nhật xong
        cached_res = self.get_student_cached(c)
        cached_dt = cached_res.get("DT") if cached_res.get("success") else None

        status_dt = None
        if not isinstance(pull_result.get("after"), dict):
            st_res = self.check_cabin_status(c)
            if st_res.get("success"):
                status_dt = st_res.get("DT")

        normalized = normalize_cabin_caotoc_payload(
            cached_dt=cached_dt,
            status_dt=status_dt,
            pull_dt=final_dt,
        )

        msg = str(pull_result.get("message") or "Đã kéo dữ liệu Cabin + Cao tốc thành công.").strip()
        return {
            "success": True,
            "message": msg,
            "normalized": normalized,
            "pull_dt": final_dt,
            "status": status_dt,
            "cached": cached_dt,
            "error": None,
        }

    def list_my_students(self, timeout=40):
        """
        Lấy toàn bộ học viên của giáo viên từ GET /api/super-teacher/my-students
        (gồm cả các khóa mới chưa có trong students.json cục bộ).
        """
        res = self._request("GET", "/api/super-teacher/my-students", retry_auth=True, timeout=timeout)
        if not res.get("success"):
            return {"success": False, "error": res.get("error") or "Không tải được danh sách học viên từ laixetrungbo.net."}

        dt = res.get("DT")
        raw_items = []
        if isinstance(dt, list):
            raw_items = dt
        elif isinstance(dt, dict):
            for k in ("students", "rows", "items", "list", "data"):
                if isinstance(dt.get(k), list):
                    raw_items = dt[k]
                    break
            if not raw_items:
                for v in dt.values():
                    if isinstance(v, list) and (not v or isinstance(v[0], dict)):
                        raw_items = v
                        break

        students = []
        course_counts = {}
        seen_cccd = set()
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            cccd = clean_cccd(item.get("cccd") or item.get("soCCCD") or item.get("so_cccd") or "")
            hoten = str(item.get("hoTen") or item.get("hoten") or item.get("fullName") or "").strip()
            ngaysinh = str(item.get("ngaySinh") or item.get("ngaysinh") or item.get("birthday") or "").strip()
            mahv = str(item.get("maDK") or item.get("maHocVien") or item.get("mahv") or "").strip()
            course_obj = item.get("course") if isinstance(item.get("course"), dict) else {}
            khoa = str(
                course_obj.get("name")
                or course_obj.get("key")
                or item.get("tenKhoaHoc")
                or item.get("khoa")
                or item.get("courseName")
                or ""
            ).strip()
            hang = str(
                course_obj.get("hang")
                or item.get("hang")
                or item.get("hangDaoTao")
                or ""
            ).strip()
            diachi = str(item.get("diaChi") or item.get("diachi") or "").strip()
            if not cccd and not hoten:
                continue
            dedup_k = cccd or f"{hoten}|{khoa}"
            if dedup_k in seen_cccd:
                continue
            seen_cccd.add(dedup_k)
            students.append({
                "cccd": cccd,
                "hoten": hoten,
                "ngaysinh": ngaysinh,
                "mahv": mahv,
                "khoa": khoa,
                "hang": hang,
                "diachi": diachi,
            })
            c_key = khoa or "Chưa phân khóa"
            course_counts[c_key] = course_counts.get(c_key, 0) + 1

        courses = [
            {"khoa": k, "count": v}
            for k, v in sorted(course_counts.items(), key=lambda kv: kv[0])
        ]
        return {
            "success": True,
            "total_students": len(students),
            "courses": courses,
            "students": students,
        }

    def get_student_profile(self, cccd, timeout=30):
        """Lấy thông tin & hình thẻ (DT.portrait) qua POST /api/teacher/student-care/profile."""
        c = clean_cccd(cccd)
        if not c:
            return {"success": False, "error": "Thiếu số CCCD hợp lệ."}
        return self._request(
            "POST",
            "/api/teacher/student-care/profile",
            retry_auth=True,
            timeout=timeout,
            json={"cccd": c},
        )

    def get_teacher_history(self, timeout=30):
        """Đọc lịch sử nộp hồ sơ giáo viên (GET /api/teacher/history) để tìm ảnh CCCD."""
        return self._request(
            "GET",
            "/api/teacher/history",
            retry_auth=True,
            timeout=timeout,
        )

    def download_image_bytes(self, src, timeout=25):
        """Giải mã ảnh data:image/...;base64,... hoặc tải ảnh từ URL/đường dẫn tương đối."""
        if not src or not isinstance(src, str):
            return None, None
        s = src.strip()
        if not s:
            return None, None

        # data:image/jpeg;base64,...
        m_data = re.match(r"^data:image/([a-zA-Z0-9+.\-]+);base64,(.+)$", s, re.DOTALL)
        if m_data:
            subtype = m_data.group(1).lower()
            ext_map = {"jpeg": "jpg", "jpg": "jpg", "png": "png", "webp": "webp", "gif": "gif"}
            ext = ext_map.get(subtype, "jpg")
            b64_body = re.sub(r"\s+", "", m_data.group(2))
            try:
                raw = base64.b64decode(b64_body, validate=False)
                if raw and len(raw) >= 32:
                    return raw, ext
            except Exception:
                return None, None
            return None, None

        # URL tương đối hoặc tuyệt đối
        if s.startswith("/") or s.startswith("http://") or s.startswith("https://"):
            url = s if (s.startswith("http://") or s.startswith("https://")) else self._build_url(s)
            try:
                # Đảm bảo đã có session cookie/token khi gọi cùng origin
                if url.startswith(self._base_url):
                    self.ensure_logged_in()
                with self._req_lock:
                    resp = self._session.get(url, timeout=timeout)
                if resp.status_code != 200 or not resp.content or len(resp.content) < 32:
                    return None, None
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if "png" in ctype or s.lower().endswith(".png"):
                    ext = "png"
                elif "webp" in ctype or s.lower().endswith(".webp"):
                    ext = "webp"
                elif "pdf" in ctype or s.lower().endswith(".pdf"):
                    ext = "pdf"
                else:
                    ext = "jpg"
                return resp.content, ext
            except Exception:
                return None, None
        return None, None

    def _build_history_media_map(self, history_dt):
        """Quét đệ quy DT từ /api/teacher/history để lập map cccd -> danh sách ảnh hồ sơ."""
        media_map = {}
        records = []
        if isinstance(history_dt, list):
            records = history_dt
        elif isinstance(history_dt, dict):
            for k in ("items", "rows", "history", "records", "list", "data"):
                if isinstance(history_dt.get(k), list):
                    records = history_dt[k]
                    break
            if not records:
                for v in history_dt.values():
                    if isinstance(v, list) and (not v or isinstance(v[0], dict)):
                        records = v
                        break

        def _collect_imgs(obj, parent_key=""):
            found = []
            if isinstance(obj, dict):
                for k, v in obj.items():
                    found.extend(_collect_imgs(v, str(k)))
            elif isinstance(obj, list):
                for v in obj:
                    found.extend(_collect_imgs(v, parent_key))
            elif isinstance(obj, str):
                sv = obj.strip()
                pk = parent_key.lower()
                is_img_str = (
                    sv.startswith("data:image/")
                    or (
                        (sv.startswith("/") or sv.startswith("http://") or sv.startswith("https://"))
                        and (
                            bool(re.search(r"\.(?:jpg|jpeg|png|webp)(?:\?|$)", sv, re.IGNORECASE))
                            or "/uploads/" in sv.lower()
                            or "image" in pk
                            or "photo" in pk
                            or "cccd" in pk
                            or "portrait" in pk
                            or "anh" in pk
                            or "front" in pk
                            or "back" in pk
                        )
                        and "thumb" not in pk
                    )
                )
                if is_img_str:
                    if any(t in pk for t in ("cccd", "cmnd", "front", "back", "idcard", "id_card", "mattruoc", "matsau")):
                        kind = "cccd"
                    elif any(t in pk for t in ("portrait", "avatar", "hinh_the", "hinhthe", "anhthe", "anh_the")):
                        kind = "portrait"
                    else:
                        kind = "other"
                    found.append({"kind": kind, "src": sv, "key": parent_key})
            return found

        def _find_cccd(obj):
            if isinstance(obj, dict):
                for k, v in obj.items():
                    kl = str(k).lower()
                    if ("cccd" in kl or "cmnd" in kl or "identity" in kl) and isinstance(v, (str, int)):
                        c = clean_cccd(v)
                        if len(c) in (9, 12):
                            return c
                for v in obj.values():
                    c = _find_cccd(v)
                    if c:
                        return c
            elif isinstance(obj, list):
                for v in obj:
                    c = _find_cccd(v)
                    if c:
                        return c
            return ""

        for rec in records:
            if not isinstance(rec, dict):
                continue
            cccd = _find_cccd(rec)
            if not cccd:
                continue
            imgs = _collect_imgs(rec)
            if not imgs:
                continue
            bucket = media_map.setdefault(cccd, [])
            seen_src = {x["src"] for x in bucket}
            for im in imgs:
                if im["src"] not in seen_src:
                    seen_src.add(im["src"])
                    bucket.append(im)
        return media_map

    def extract_course_media(self, course_query, output_root, progress_cb=None, max_workers=3):
        """
        Tải hình thẻ + ảnh CCCD (nếu có trong hồ sơ) + xuất Excel danh sách CCCD + nén ZIP
        cho toàn bộ học viên thuộc khóa khớp với `course_query` (vd: '17C1').
        """
        q_raw = str(course_query or "").strip()
        if not q_raw:
            return {"success": False, "error": "Vui lòng nhập hoặc chọn tên khóa học (ví dụ: 17C1)."}

        if progress_cb:
            try:
                progress_cb(done=0, total=1, current=q_raw, message=f"Đang tải danh sách học viên khóa {q_raw} từ laixetrungbo.net...")
            except Exception:
                pass

        list_res = self.list_my_students()
        if not list_res.get("success"):
            return {"success": False, "error": list_res.get("error") or "Không tải được danh sách học viên."}

        q_norm = re.sub(r"[\s_\-]+", "", q_raw).upper()
        matched = []
        for s in list_res.get("students", []):
            k_norm = re.sub(r"[\s_\-]+", "", str(s.get("khoa") or "")).upper()
            if q_norm and (q_norm in k_norm or k_norm == q_norm):
                matched.append(s)

        if not matched:
            avail = ", ".join(c["khoa"] for c in list_res.get("courses", [])[:15])
            return {
                "success": False,
                "error": f"Không tìm thấy học viên nào thuộc khóa '{q_raw}' trong tài khoản hiện tại."
                         + (f" Các khóa đang có: {avail}" if avail else ""),
                "courses": list_res.get("courses", []),
            }

        # Đọc thêm lịch sử hồ sơ nộp (chứa ảnh CCCD nếu có); lỗi êm không làm gãy luồng
        history_map = {}
        try:
            hist_res = self.get_teacher_history()
            if hist_res.get("success"):
                history_map = self._build_history_media_map(hist_res.get("DT"))
        except Exception:
            history_map = {}

        course_slug = _safe_file_slug(q_raw) or "KHOA"
        course_dir = os.path.join(output_root, course_slug)
        if os.path.exists(course_dir):
            shutil.rmtree(course_dir, ignore_errors=True)
        hinh_the_dir = os.path.join(course_dir, "HinhThe")
        cccd_dir = os.path.join(course_dir, "CCCD")
        os.makedirs(hinh_the_dir, exist_ok=True)
        os.makedirs(cccd_dir, exist_ok=True)

        total = len(matched)
        results_by_idx = {}
        done_count = 0
        count_lock = threading.Lock()

        def _process_one(idx, st):
            nonlocal done_count
            cccd = st.get("cccd") or ""
            hoten = st.get("hoten") or cccd or f"HV_{idx}"
            safe_name = _safe_file_slug(hoten) or f"HV_{idx}"
            prefix = f"{idx:02d}_{safe_name}_{cccd or 'NOCCCD'}"

            portrait_src = ""
            cccd_sources = []
            ngaysinh = st.get("ngaysinh") or ""
            khoa = st.get("khoa") or q_raw
            hang = st.get("hang") or ""
            mahv = st.get("mahv") or ""
            diachi = st.get("diachi") or ""

            # 1. Lấy hình thẻ từ POST /api/teacher/student-care/profile
            if cccd:
                prof_res = self.get_student_profile(cccd)
                if prof_res.get("success") and isinstance(prof_res.get("DT"), dict):
                    pdt = prof_res["DT"]
                    portrait_src = str(pdt.get("portrait") or "").strip()
                    ngaysinh = ngaysinh or str(pdt.get("ngaySinh") or "").strip()
                    hang = hang or str(pdt.get("hang") or "").strip()
                    diachi = diachi or str(pdt.get("diaChi") or "").strip()
                    c_info = pdt.get("course") if isinstance(pdt.get("course"), dict) else {}
                    khoa = khoa or str(c_info.get("name") or "").strip()

            # 2. Fallback hình thẻ & giấy tờ từ GET /api/training/student-cached
            if (not portrait_src or not history_map.get(cccd)) and cccd:
                cached_res = self.get_student_cached(cccd)
                if cached_res.get("success") and isinstance(cached_res.get("DT"), dict):
                    cdt = cached_res["DT"]
                    hv = cdt.get("hocVien") if isinstance(cdt.get("hocVien"), dict) else {}
                    if not portrait_src and hv.get("anhHocVien"):
                        portrait_src = str(hv.get("anhHocVien")).strip()
                    if not mahv and hv.get("maDK"):
                        mahv = str(hv.get("maDK")).strip()
                    giay_to = cdt.get("giayTo")
                    if isinstance(giay_to, list):
                        for gt in giay_to:
                            if not isinstance(gt, dict):
                                continue
                            for gk, gv in gt.items():
                                if isinstance(gv, str) and gv.strip().startswith(("data:image/", "/uploads/", "http://", "https://")):
                                    gkl = gk.lower()
                                    g_name = str(gt.get("ten") or gt.get("loai") or "").lower()
                                    if any(t in gkl or t in g_name for t in ("cccd", "cmnd", "can cuoc", "anh", "url", "file", "image", "src")):
                                        cccd_sources.append(gv.strip())

            # 3. Ghép thêm ảnh từ lịch sử nộp hồ sơ giáo viên
            for im in history_map.get(cccd, []):
                if im["kind"] == "portrait" and not portrait_src:
                    portrait_src = im["src"]
                elif im["kind"] in ("cccd", "other"):
                    if im["src"] not in cccd_sources:
                        cccd_sources.append(im["src"])

            # 4. Lưu file hình thẻ
            portrait_rel = ""
            if portrait_src:
                img_bytes, ext = self.download_image_bytes(portrait_src)
                if img_bytes:
                    fname = f"{prefix}_hinhthe.{ext}"
                    fpath = os.path.join(hinh_the_dir, fname)
                    with open(fpath, "wb") as wf:
                        wf.write(img_bytes)
                    portrait_rel = f"HinhThe/{fname}"

            # 5. Lưu ảnh CCCD (giới hạn tối đa 6 ảnh/HV để an toàn bộ nhớ)
            cccd_rels = []
            for c_i, src in enumerate(cccd_sources[:6], start=1):
                img_bytes, ext = self.download_image_bytes(src)
                if img_bytes:
                    fname = f"{prefix}_cccd_{c_i}.{ext}"
                    fpath = os.path.join(cccd_dir, fname)
                    with open(fpath, "wb") as wf:
                        wf.write(img_bytes)
                    cccd_rels.append(f"CCCD/{fname}")

            with count_lock:
                done_count += 1
                cur_done = done_count
            if progress_cb:
                try:
                    progress_cb(
                        done=cur_done,
                        total=total,
                        current=hoten,
                        message=f"[{cur_done}/{total}] {hoten} ({cccd or 'thiếu CCCD'})",
                    )
                except Exception:
                    pass

            return {
                "stt": idx,
                "hoten": hoten,
                "cccd": cccd,
                "ngaysinh": ngaysinh,
                "khoa": khoa,
                "hang": hang,
                "mahv": mahv,
                "diachi": diachi,
                "portrait_relpath": portrait_rel,
                "cccd_relpaths": cccd_rels,
            }

        workers = max(1, min(int(max_workers or 3), 3))
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = {ex.submit(_process_one, idx, st): idx for idx, st in enumerate(matched, start=1)}
            for fut in as_completed(futs):
                idx = futs[fut]
                try:
                    results_by_idx[idx] = fut.result()
                except Exception:
                    st = matched[idx - 1]
                    results_by_idx[idx] = {
                        "stt": idx,
                        "hoten": st.get("hoten") or "",
                        "cccd": st.get("cccd") or "",
                        "ngaysinh": st.get("ngaysinh") or "",
                        "khoa": st.get("khoa") or q_raw,
                        "hang": st.get("hang") or "",
                        "mahv": st.get("mahv") or "",
                        "diachi": st.get("diachi") or "",
                        "portrait_relpath": "",
                        "cccd_relpaths": [],
                    }

        student_rows = [results_by_idx[i] for i in sorted(results_by_idx.keys())]
        portrait_count = sum(1 for r in student_rows if r.get("portrait_relpath"))
        cccd_image_count = sum(len(r.get("cccd_relpaths") or []) for r in student_rows)

        # 6. Xuất Excel danh sách CCCD
        excel_name = f"Danh_Sach_CCCD_{course_slug}.xlsx"
        excel_path = os.path.join(course_dir, excel_name)
        _write_course_media_excel(excel_path, q_raw, student_rows)

        # 7. Đóng gói ZIP
        zip_filename = f"{course_slug}_HinhThe_CCCD.zip"
        zip_path = os.path.join(output_root, zip_filename)
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for root_dir, _, fnames in os.walk(course_dir):
                for fn in fnames:
                    full_p = os.path.join(root_dir, fn)
                    arcname = os.path.relpath(full_p, course_dir)
                    zf.write(full_p, arcname=arcname)

        msg = (
            f"Đã lấy {total} học viên khóa {q_raw}: "
            f"{portrait_count} hình thẻ, {cccd_image_count} ảnh CCCD/hồ sơ."
        )
        manifest = {
            "success": True,
            "message": msg,
            "course_query": q_raw,
            "course_slug": course_slug,
            "updated_at": datetime.now().strftime("%d/%m/%Y %H:%M:%S"),
            "total": total,
            "portrait_count": portrait_count,
            "cccd_image_count": cccd_image_count,
            "excel_filename": excel_name,
            "zip_filename": zip_filename,
            "students": student_rows,
        }
        try:
            manifest_path = os.path.join(course_dir, "manifest.json")
            tmp_m = f"{manifest_path}.{os.getpid()}.{threading.get_ident()}.tmp"
            with open(tmp_m, "w", encoding="utf-8") as mf:
                json.dump(manifest, mf, ensure_ascii=False, indent=2)
            os.replace(tmp_m, manifest_path)
        except Exception:
            pass
        return manifest


def list_saved_course_media(output_root):
    """Liệt kê tất cả các khóa đã tải hình thẻ & CCCD (có manifest.json) trên máy."""
    if not output_root or not os.path.isdir(output_root):
        return []
    items = []
    for name in os.listdir(output_root):
        cdir = os.path.join(output_root, name)
        mpath = os.path.join(cdir, "manifest.json")
        if not os.path.isdir(cdir) or not os.path.isfile(mpath):
            continue
        try:
            with open(mpath, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                continue
            slug = str(data.get("course_slug") or name)
            zip_name = str(data.get("zip_filename") or f"{slug}_HinhThe_CCCD.zip")
            has_zip = os.path.isfile(os.path.join(output_root, zip_name))
            items.append({
                "course_slug": slug,
                "course_query": str(data.get("course_query") or slug),
                "updated_at": str(data.get("updated_at") or ""),
                "total": int(data.get("total") or 0),
                "portrait_count": int(data.get("portrait_count") or 0),
                "cccd_image_count": int(data.get("cccd_image_count") or 0),
                "has_zip": has_zip,
                "_mtime": os.path.getmtime(mpath),
            })
        except Exception:
            continue
    items.sort(key=lambda x: x.pop("_mtime", 0), reverse=True)
    return items


def load_saved_course_media(output_root, course_slug):
    """Đọc lại toàn bộ manifest.json của 1 khóa đã lưu trên máy."""
    slug = _safe_file_slug(course_slug)
    if not slug or slug != course_slug:
        return None
    mpath = os.path.join(output_root, slug, "manifest.json")
    if not os.path.isfile(mpath):
        return None
    try:
        with open(mpath, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _safe_file_slug(text):
    if not text:
        return ""
    s = str(text).replace("Đ", "D").replace("đ", "d")
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_")
    return s[:64]


def _write_course_media_excel(output_path, course_label, rows):
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "DS_CCCD_HinhThe"

    ws.merge_cells("A1:I1")
    ws["A1"] = f"DANH SÁCH CCCD & HÌNH THẺ HỌC VIÊN — KHÓA {course_label}"
    ws["A1"].font = Font(bold=True, size=13, color="1E3A8A")
    ws["A1"].alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 28

    headers = ["STT", "Họ và tên", "Số CCCD", "Ngày sinh", "Khóa", "Hạng", "Mã ĐK", "Hình thẻ", "Ảnh CCCD"]
    hdr_fill = PatternFill(start_color="0F766E", end_color="0F766E", fill_type="solid")
    hdr_font = Font(bold=True, color="FFFFFF")
    for col_i, h in enumerate(headers, start=1):
        cell = ws.cell(row=3, column=col_i, value=h)
        cell.fill = hdr_fill
        cell.font = hdr_font
        cell.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[3].height = 24

    for r_i, s in enumerate(rows, start=4):
        ws.cell(row=r_i, column=1, value=s.get("stt")).alignment = Alignment(horizontal="center")
        ws.cell(row=r_i, column=2, value=s.get("hoten", ""))
        cccd_cell = ws.cell(row=r_i, column=3, value=str(s.get("cccd", "")))
        cccd_cell.number_format = "@"
        cccd_cell.alignment = Alignment(horizontal="center")
        ws.cell(row=r_i, column=4, value=s.get("ngaysinh", "")).alignment = Alignment(horizontal="center")
        ws.cell(row=r_i, column=5, value=s.get("khoa", "")).alignment = Alignment(horizontal="center")
        ws.cell(row=r_i, column=6, value=s.get("hang", "")).alignment = Alignment(horizontal="center")
        ws.cell(row=r_i, column=7, value=s.get("mahv", "")).alignment = Alignment(horizontal="center")
        ws.cell(row=r_i, column=8, value=os.path.basename(s.get("portrait_relpath") or "") or "—")
        cccd_files = [os.path.basename(p) for p in (s.get("cccd_relpaths") or [])]
        ws.cell(row=r_i, column=9, value=", ".join(cccd_files) if cccd_files else "—")

    widths = [6, 26, 16, 13, 14, 8, 22, 32, 38]
    for idx, w in enumerate(widths, start=1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(idx)].width = w

    wb.save(output_path)


def get_service():
    global _service_instance
    if _service_instance is None:
        with _SERVICE_LOCK:
            if _service_instance is None:
                _service_instance = LaixeTrungBoClient()
    return _service_instance
