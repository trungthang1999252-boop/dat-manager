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

import json
import os
import re
import threading
import time
import urllib.parse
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


def get_service():
    global _service_instance
    if _service_instance is None:
        with _SERVICE_LOCK:
            if _service_instance is None:
                _service_instance = LaixeTrungBoClient()
    return _service_instance
