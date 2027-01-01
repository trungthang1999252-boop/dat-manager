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
import math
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


def _normalize_account_entry(raw, active_user=""):
    if not isinstance(raw, dict):
        return None
    user = str(raw.get("user") or "").strip()
    if not user:
        return None
    return {
        "user": user,
        "password": str(raw.get("password") or raw.get("pass") or ""),
        "base_url": _clean_base_url(raw.get("base_url") or DEFAULT_BASE_URL),
        "display_name": str(raw.get("display_name") or "").strip(),
        "role": str(raw.get("role") or "").strip(),
        "note": str(raw.get("note") or "").strip(),
        "updated_at": str(raw.get("updated_at") or "").strip(),
        "is_active": bool(active_user and user.lower() == active_user.lower()),
    }


def _extract_accounts_from_cfg(cfg):
    cfg = cfg if isinstance(cfg, dict) else {}
    env_user = str(os.environ.get("LAIXETRUNGBO_USER") or "").strip()
    env_pass = str(os.environ.get("LAIXETRUNGBO_PASS") or "")
    env_base = _clean_base_url(os.environ.get("LAIXETRUNGBO_BASE_URL") or DEFAULT_BASE_URL)
    active_user = str(
        cfg.get("laixetrungbo_active_user") or cfg.get("laixetrungbo_user") or env_user or ""
    ).strip()
    raw_list = cfg.get("laixetrungbo_accounts")
    accounts = []
    seen = set()
    if isinstance(raw_list, list):
        for item in raw_list:
            norm = _normalize_account_entry(item, active_user=active_user)
            if not norm:
                continue
            key = norm["user"].lower()
            if key in seen:
                continue
            seen.add(key)
            accounts.append(norm)

    # Tương thích ngược: gộp tài khoản đơn cũ trong config.json nếu chưa có
    legacy_user = str(cfg.get("laixetrungbo_user") or "").strip()
    legacy_pass = str(cfg.get("laixetrungbo_pass") or "")
    if legacy_user and legacy_user.lower() not in seen and legacy_pass:
        accounts.insert(0, {
            "user": legacy_user,
            "password": legacy_pass,
            "base_url": _clean_base_url(cfg.get("laixetrungbo_base_url") or DEFAULT_BASE_URL),
            "display_name": str(cfg.get("laixetrungbo_display_name") or "").strip(),
            "role": str(cfg.get("laixetrungbo_role") or "").strip(),
            "note": "",
            "updated_at": "",
            "is_active": bool(active_user and legacy_user.lower() == active_user.lower()),
        })
        seen.add(legacy_user.lower())
        if not active_user:
            active_user = legacy_user

    # Fallback biến môi trường LAIXETRUNGBO_ACCOUNTS_JSON (hỗ trợ Render lưu nhiều TK bền vững)
    raw_env_accs = os.environ.get("LAIXETRUNGBO_ACCOUNTS_JSON") or ""
    if raw_env_accs.strip():
        try:
            parsed_env = json.loads(raw_env_accs)
            if isinstance(parsed_env, list):
                for item in parsed_env:
                    norm = _normalize_account_entry(item, active_user=active_user)
                    if not norm or not norm.get("password"):
                        continue
                    key = norm["user"].lower()
                    if key in seen:
                        continue
                    seen.add(key)
                    accounts.append(norm)
        except Exception:
            pass

    # Fallback biến môi trường LAIXETRUNGBO_USER / LAIXETRUNGBO_PASS (tương thích Render hiện tại)
    if env_user and env_pass and env_user.lower() not in seen:
        cfg_dn = str(cfg.get("laixetrungbo_display_name") or "").strip() if (
            str(cfg.get("laixetrungbo_user") or "").strip().lower() == env_user.lower()
        ) else ""
        cfg_role = str(cfg.get("laixetrungbo_role") or "").strip() if (
            str(cfg.get("laixetrungbo_user") or "").strip().lower() == env_user.lower()
        ) else ""
        accounts.insert(0, {
            "user": env_user,
            "password": env_pass,
            "base_url": env_base,
            "display_name": cfg_dn,
            "role": cfg_role,
            "note": "",
            "updated_at": "",
            "is_active": bool(active_user and env_user.lower() == active_user.lower()),
        })
        seen.add(env_user.lower())
        if not active_user:
            active_user = env_user

    if accounts and not any(a["is_active"] for a in accounts):
        active_user = accounts[0]["user"]
        accounts[0]["is_active"] = True
    return active_user, accounts


def list_laixetrungbo_accounts(include_passwords=False):
    """Liệt kê tất cả tài khoản giáo viên laixetrungbo.net đã lưu (ẩn mật khẩu mặc định)."""
    with _CONFIG_LOCK:
        cfg = _read_config_file()
    _, accounts = _extract_accounts_from_cfg(cfg)
    out = []
    for a in accounts:
        item = {
            "user": a["user"],
            "base_url": a["base_url"],
            "display_name": a["display_name"],
            "role": a["role"],
            "note": a["note"],
            "updated_at": a["updated_at"],
            "is_active": bool(a["is_active"]),
            "has_password": bool(a["password"]),
        }
        if include_passwords:
            item["password"] = a["password"]
        out.append(item)
    return out


def load_laixetrungbo_config():
    """Đọc cấu hình tài khoản active laixetrungbo.net từ data/config.json, fallback biến môi trường."""
    with _CONFIG_LOCK:
        cfg = _read_config_file()

    active_user, accounts = _extract_accounts_from_cfg(cfg)
    active_acc = next((a for a in accounts if a["is_active"]), None)

    if active_acc and active_acc["user"] and active_acc["password"]:
        return {
            "user": active_acc["user"],
            "password": active_acc["password"],
            "base_url": active_acc["base_url"],
            "display_name": active_acc["display_name"],
            "role": active_acc["role"],
        }

    user = str(cfg.get("laixetrungbo_user") or os.environ.get("LAIXETRUNGBO_USER") or active_user or "").strip()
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


def save_laixetrungbo_config(user, password, base_url=DEFAULT_BASE_URL, display_name="", role="", note=None, set_active=True):
    """Lưu/cập nhật tài khoản đăng nhập laixetrungbo.net vào danh sách nhiều tài khoản trong data/config.json."""
    user_clean = str(user or "").strip()
    pass_val = str(password or "")
    base_clean = _clean_base_url(base_url)
    now_str = datetime.now().strftime("%d/%m/%Y %H:%M:%S")

    with _CONFIG_LOCK:
        cfg = _read_config_file()
        _, accounts = _extract_accounts_from_cfg(cfg)

        existing = None
        for a in accounts:
            if a["user"].lower() == user_clean.lower():
                existing = a
                break

        if existing:
            if pass_val:
                existing["password"] = pass_val
            else:
                pass_val = existing["password"]
            existing["base_url"] = base_clean
            if display_name:
                existing["display_name"] = str(display_name).strip()
            if role:
                existing["role"] = str(role).strip()
            if note is not None:
                existing["note"] = str(note).strip()
            existing["updated_at"] = now_str
            saved_entry = existing
        else:
            saved_entry = {
                "user": user_clean,
                "password": pass_val,
                "base_url": base_clean,
                "display_name": str(display_name or "").strip(),
                "role": str(role or "").strip(),
                "note": str(note or "").strip(),
                "updated_at": now_str,
                "is_active": False,
            }
            accounts.append(saved_entry)

        # Lưu lại danh sách sạch (bỏ cờ is_active tĩnh trong JSON)
        cfg["laixetrungbo_accounts"] = [
            {
                "user": a["user"],
                "password": a["password"],
                "base_url": a["base_url"],
                "display_name": a["display_name"],
                "role": a["role"],
                "note": a.get("note", ""),
                "updated_at": a.get("updated_at", ""),
            }
            for a in accounts
        ]

        if set_active or not cfg.get("laixetrungbo_active_user"):
            cfg["laixetrungbo_active_user"] = saved_entry["user"]
            cfg["laixetrungbo_user"] = saved_entry["user"]
            cfg["laixetrungbo_pass"] = saved_entry["password"]
            cfg["laixetrungbo_base_url"] = saved_entry["base_url"]
            cfg["laixetrungbo_display_name"] = saved_entry["display_name"]
            cfg["laixetrungbo_role"] = saved_entry["role"]

        _write_config_file(cfg)

    return {
        "user": saved_entry["user"],
        "base_url": saved_entry["base_url"],
        "display_name": saved_entry["display_name"],
        "role": saved_entry["role"],
        "note": saved_entry.get("note", ""),
    }


def switch_laixetrungbo_account(user):
    """Chuyển sang một tài khoản giáo viên đã lưu và đăng nhập ngay trên laixetrungbo.net."""
    target_user = str(user or "").strip()
    if not target_user:
        return {"success": False, "not_found": True, "error": "Thiếu tài khoản cần chuyển."}

    accounts = list_laixetrungbo_accounts(include_passwords=True)
    acc = next((a for a in accounts if a["user"].lower() == target_user.lower()), None)
    if not acc:
        return {"success": False, "not_found": True, "error": f"Không tìm thấy tài khoản '{target_user}' trong danh sách đã lưu."}
    if not acc.get("password"):
        return {"success": False, "error": f"Tài khoản '{target_user}' chưa có mật khẩu đã lưu."}

    svc = get_service()
    login_res = svc.login(user_email=acc["user"], password=acc["password"], base_url=acc["base_url"])
    if not login_res.get("success"):
        return {
            "success": False,
            "error": login_res.get("error") or f"Đăng nhập tài khoản '{target_user}' thất bại!",
        }

    saved = save_laixetrungbo_config(
        user=login_res.get("user", acc["user"]),
        password=acc["password"],
        base_url=login_res.get("base_url", acc["base_url"]),
        display_name=login_res.get("display_name", acc.get("display_name", "")),
        role=login_res.get("role", acc.get("role", "")),
        note=None,
        set_active=True,
    )
    os.environ["LAIXETRUNGBO_USER"] = saved["user"]
    os.environ["LAIXETRUNGBO_PASS"] = acc["password"]
    os.environ["LAIXETRUNGBO_BASE_URL"] = saved["base_url"]
    return {
        "success": True,
        **get_public_config_status(),
        "message": f"Đã chuyển sang tài khoản {saved.get('display_name') or saved['user']}!",
    }


def delete_laixetrungbo_account(user):
    """Xóa một tài khoản giáo viên khỏi danh sách đã lưu (tự chuyển active sang tài khoản kế tiếp nếu có)."""
    target_user = str(user or "").strip()
    if not target_user:
        return {"success": False, "not_found": True, "error": "Thiếu tài khoản cần xóa."}

    with _CONFIG_LOCK:
        cfg = _read_config_file()
        active_user, accounts = _extract_accounts_from_cfg(cfg)
        remaining = [a for a in accounts if a["user"].lower() != target_user.lower()]
        if len(remaining) == len(accounts):
            return {"success": False, "not_found": True, "error": f"Không tìm thấy tài khoản '{target_user}'."}

        cfg["laixetrungbo_accounts"] = [
            {
                "user": a["user"],
                "password": a["password"],
                "base_url": a["base_url"],
                "display_name": a["display_name"],
                "role": a["role"],
                "note": a.get("note", ""),
                "updated_at": a.get("updated_at", ""),
            }
            for a in remaining
        ]

        was_active = bool(active_user and active_user.lower() == target_user.lower())
        if was_active:
            if remaining:
                nxt = remaining[0]
                cfg["laixetrungbo_active_user"] = nxt["user"]
                cfg["laixetrungbo_user"] = nxt["user"]
                cfg["laixetrungbo_pass"] = nxt["password"]
                cfg["laixetrungbo_base_url"] = nxt["base_url"]
                cfg["laixetrungbo_display_name"] = nxt["display_name"]
                cfg["laixetrungbo_role"] = nxt["role"]
            else:
                for k in (
                    "laixetrungbo_active_user", "laixetrungbo_user", "laixetrungbo_pass",
                    "laixetrungbo_display_name", "laixetrungbo_role",
                ):
                    cfg.pop(k, None)
        _write_config_file(cfg)

    if was_active:
        svc = get_service()
        with svc._lock:
            svc._access_token = None
            svc._connected = False
            svc._display_name = ""
            svc._role = ""
        if remaining:
            nxt = remaining[0]
            os.environ["LAIXETRUNGBO_USER"] = nxt["user"]
            os.environ["LAIXETRUNGBO_PASS"] = nxt["password"]
            os.environ["LAIXETRUNGBO_BASE_URL"] = nxt["base_url"]
        else:
            for ek in ("LAIXETRUNGBO_USER", "LAIXETRUNGBO_PASS"):
                os.environ.pop(ek, None)

    return {
        "success": True,
        **get_public_config_status(),
        "message": f"Đã xóa tài khoản '{target_user}' khỏi danh sách đã lưu.",
    }


def haversine_km(lat1, lon1, lat2, lon2):
    """Tính khoảng cách đường chim bay (km) giữa 2 tọa độ GPS."""
    r = 6371.0088
    p1 = math.radians(float(lat1))
    p2 = math.radians(float(lat2))
    dp = math.radians(float(lat2) - float(lat1))
    dl = math.radians(float(lon2) - float(lon1))
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r * math.asin(min(1.0, math.sqrt(a)))


def _parse_gps_timestamp(val, fallback_date=""):
    """Chuẩn hóa mốc thời gian GPS sang datetime naive local (hỗ trợ ISO, HH:MM:SS, epoch s/ms)."""
    if val is None or val == "":
        return None
    if isinstance(val, datetime):
        return val.replace(tzinfo=None)
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        ts = float(val)
        if ts > 1e12:
            ts /= 1000.0
        if ts <= 0:
            return None
        try:
            return datetime.fromtimestamp(ts)
        except (OSError, OverflowError, ValueError):
            return None
    s = str(val).strip()
    if not s:
        return None
    if re.fullmatch(r"\d{10,13}(?:\.\d+)?", s):
        return _parse_gps_timestamp(float(s), fallback_date)
    s_clean = s.replace("T", " ").replace("Z", "")
    # Bỏ offset múi giờ nếu có dạng +07:00
    s_clean = re.sub(r"[+-]\d{2}:?\d{2}$", "", s_clean).strip()
    for fmt in (
        "%Y-%m-%d %H:%M:%S.%f",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%d/%m/%Y %H:%M:%S",
        "%d/%m/%Y %H:%M",
    ):
        try:
            return datetime.strptime(s_clean, fmt)
        except ValueError:
            continue
    m_time = re.fullmatch(r"(\d{1,2}):(\d{2})(?::(\d{2}))?", s_clean)
    if m_time and fallback_date:
        fb = str(fallback_date).strip()[:10]
        base_dt = None
        for dfmt in ("%Y-%m-%d", "%d/%m/%Y"):
            try:
                base_dt = datetime.strptime(fb, dfmt)
                break
            except ValueError:
                continue
        if base_dt:
            return base_dt.replace(
                hour=int(m_time.group(1)),
                minute=int(m_time.group(2)),
                second=int(m_time.group(3) or 0),
            )
    return None


def _extract_gps_points(detail_dt, fallback_date=""):
    """Trích xuất linh hoạt danh sách điểm GPS từ response DT của /api/training/session-detail."""
    raw_list = []
    if isinstance(detail_dt, list):
        raw_list = detail_dt
    elif isinstance(detail_dt, dict):
        for k in ("points", "gps", "gpsPoints", "loTrinh", "route", "track", "coordinates", "data", "items"):
            v = detail_dt.get(k)
            if isinstance(v, list) and v:
                raw_list = v
                break
        if not raw_list:
            for v in detail_dt.values():
                if isinstance(v, list) and v and isinstance(v[0], dict):
                    sample_keys = {str(sk).lower() for sk in v[0].keys()}
                    if sample_keys & {"lat", "latitude", "vido", "lng", "lon", "longitude", "kinhdo"}:
                        raw_list = v
                        break
    points = []
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        lat = None
        lng = None
        t_val = None
        speed_val = None
        km_val = None
        for k, v in item.items():
            kl = str(k).lower()
            if lat is None and kl in ("lat", "latitude", "vido", "vi_do"):
                lat = parse_float_safe(v, None) if v not in (None, "") else None
            elif lng is None and kl in ("lng", "lon", "longitude", "kinhdo", "kinh_do"):
                lng = parse_float_safe(v, None) if v not in (None, "") else None
            elif t_val is None and kl in ("t", "time", "thoigian", "thoi_gian", "thoidiem", "thoi_diem", "timestamp", "at", "datetime"):
                t_val = v
            elif speed_val is None and kl in ("speed", "vantoc", "van_toc", "v", "kmh", "speedkmh"):
                speed_val = parse_float_safe(v, None) if v not in (None, "") else None
            elif km_val is None and kl in ("km", "distance", "quangduong", "quang_duong", "cumkm", "cum_km", "odometer"):
                km_val = parse_float_safe(v, None) if v not in (None, "") else None
        if lat is None or lng is None:
            continue
        if abs(lat) < 1e-5 and abs(lng) < 1e-5:
            continue
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
            continue
        dt_obj = _parse_gps_timestamp(t_val, fallback_date=fallback_date)
        points.append({
            "lat": float(lat),
            "lng": float(lng),
            "dt": dt_obj,
            "time_str": dt_obj.strftime("%H:%M:%S") if dt_obj else str(t_val or ""),
            "speed_raw": float(speed_val) if speed_val is not None else None,
            "km_raw": float(km_val) if km_val is not None else None,
        })
    return points


def analyze_session_gps_segment(detail_dt, err_start="", err_end="", fallback_date=""):
    """
    Tính chính xác quãng đường (km) và tốc độ (km/h) toàn phiên và riêng trong đoạn [err_start, err_end].
    """
    points = _extract_gps_points(detail_dt, fallback_date=fallback_date)
    if not points:
        return {
            "has_gps": False,
            "error": "Không tìm thấy điểm tọa độ GPS trong dữ liệu chi tiết phiên.",
            "total_points": 0,
            "total_gps_km": 0.0,
            "segment_points_count": 0,
            "segment_km": 0.0,
            "start_km": 0.0,
            "end_km": 0.0,
            "start_time": str(err_start or ""),
            "end_time": str(err_end or ""),
            "duration_seconds": 0,
            "avg_speed_kmh": 0.0,
            "min_speed_kmh": 0.0,
            "max_speed_kmh": 0.0,
            "stationary_pct": 0.0,
            "is_moving": False,
            "checkpoints": [],
        }

    # Sắp xếp theo thời gian nếu có
    if all(p["dt"] is not None for p in points):
        points.sort(key=lambda x: x["dt"])

    if not fallback_date:
        first_dt = next((p["dt"] for p in points if p["dt"] is not None), None)
        if first_dt:
            fallback_date = first_dt.strftime("%Y-%m-%d")

    cum_km = 0.0
    speeds_all = []
    for idx, p in enumerate(points):
        if idx > 0:
            prev = points[idx - 1]
            step_km = haversine_km(prev["lat"], prev["lng"], p["lat"], p["lng"])
            # Bỏ qua bước nhảy lỗi GPS > 5 km giữa 2 điểm liền kề
            if step_km <= 5.0:
                cum_km += step_km
                if p["speed_raw"] is not None:
                    sp = max(0.0, float(p["speed_raw"]))
                elif prev["dt"] is not None and p["dt"] is not None:
                    ds = (p["dt"] - prev["dt"]).total_seconds()
                    sp = (step_km / (ds / 3600.0)) if ds > 0 else 0.0
                else:
                    sp = 0.0
                if sp > 180.0:
                    sp = 0.0
            else:
                sp = max(0.0, float(p["speed_raw"])) if p["speed_raw"] is not None else 0.0
            p["calc_speed"] = round(sp, 1)
            speeds_all.append(sp)
        else:
            sp0 = max(0.0, float(p["speed_raw"])) if p["speed_raw"] is not None else 0.0
            p["calc_speed"] = round(sp0, 1)
        p["cum_km"] = round(cum_km, 3)

    total_gps_km = round(cum_km, 2)
    dt_start = _parse_gps_timestamp(err_start, fallback_date=fallback_date)
    dt_end = _parse_gps_timestamp(err_end, fallback_date=fallback_date)

    # Xác định chỉ số bắt đầu & kết thúc đoạn lỗi
    has_ts = all(p["dt"] is not None for p in points)
    if has_ts and dt_start and dt_end:
        if dt_end < dt_start:
            dt_start, dt_end = dt_end, dt_start
        idx_before = [i for i, p in enumerate(points) if p["dt"] <= dt_start]
        if idx_before:
            start_idx = idx_before[-1]
        else:
            idx_after = [i for i, p in enumerate(points) if p["dt"] >= dt_start]
            start_idx = idx_after[0] if idx_after else 0

        idx_le_end = [i for i, p in enumerate(points) if p["dt"] <= dt_end]
        end_idx = idx_le_end[-1] if idx_le_end else len(points) - 1
        if end_idx < start_idx:
            end_idx = start_idx
        seg_pts = points[start_idx:end_idx + 1]
    else:
        seg_pts = points
        start_idx = 0
        end_idx = len(points) - 1

    start_pt = seg_pts[0]
    end_pt = seg_pts[-1]
    start_km = round(start_pt["cum_km"], 2)
    end_km = round(end_pt["cum_km"], 2)
    segment_km = round(max(0.0, end_pt["cum_km"] - start_pt["cum_km"]), 2)

    if start_pt["dt"] and end_pt["dt"]:
        dur_sec = max(0, int(round((end_pt["dt"] - start_pt["dt"]).total_seconds())))
    elif dt_start and dt_end:
        dur_sec = max(0, int(round((dt_end - dt_start).total_seconds())))
    else:
        dur_sec = 0

    seg_speeds = [p["calc_speed"] for p in seg_pts]
    if dur_sec > 0 and segment_km > 0:
        avg_speed = round(segment_km / (dur_sec / 3600.0), 1)
    elif seg_speeds:
        avg_speed = round(sum(seg_speeds) / len(seg_speeds), 1)
    else:
        avg_speed = 0.0
    min_speed = round(min(seg_speeds), 1) if seg_speeds else 0.0
    max_speed = round(max(seg_speeds), 1) if seg_speeds else 0.0
    stationary_cnt = sum(1 for s in seg_speeds if s < 2.0)
    stationary_pct = round((stationary_cnt / len(seg_speeds)) * 100.0, 1) if seg_speeds else 0.0
    is_moving = bool(segment_km >= 0.05 or max_speed >= 5.0)

    # Chọn tối đa 12 mốc trải đều trong đoạn lỗi để hiển thị bảng gọn gàng
    if len(seg_pts) <= 12:
        cp_pts = seg_pts
    else:
        step = (len(seg_pts) - 1) / 11.0
        idxs = sorted({int(round(i * step)) for i in range(12)})
        cp_pts = [seg_pts[i] for i in idxs if 0 <= i < len(seg_pts)]

    checkpoints = [
        {
            "time": p["time_str"],
            "cum_km": round(p["cum_km"], 2),
            "speed_kmh": p["calc_speed"],
            "lat": round(p["lat"], 6),
            "lng": round(p["lng"], 6),
        }
        for p in cp_pts
    ]

    # Server raw km (nếu API có sẵn để đối chiếu)
    raw_start_km = round(start_pt["km_raw"], 2) if start_pt.get("km_raw") is not None else None
    raw_end_km = round(end_pt["km_raw"], 2) if end_pt.get("km_raw") is not None else None

    return {
        "has_gps": True,
        "total_points": len(points),
        "total_gps_km": total_gps_km,
        "segment_points_count": len(seg_pts),
        "segment_km": segment_km,
        "start_km": start_km,
        "end_km": end_km,
        "server_start_km": raw_start_km,
        "server_end_km": raw_end_km,
        "start_time": start_pt["time_str"],
        "end_time": end_pt["time_str"],
        "requested_start": str(err_start or ""),
        "requested_end": str(err_end or ""),
        "duration_seconds": dur_sec,
        "avg_speed_kmh": avg_speed,
        "min_speed_kmh": min_speed,
        "max_speed_kmh": max_speed,
        "stationary_pct": stationary_pct,
        "is_moving": is_moving,
        "checkpoints": checkpoints,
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
        "active_user": cfg.get("user", ""),
        "base_url": active_base,
        "connected": connected,
        "display_name": display_name,
        "role": role,
        "last_error": last_error,
        "accounts": list_laixetrungbo_accounts(include_passwords=False),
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
        "cabin_source": "web",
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

    def get_rejected_sessions(self, timeout=30):
        """Lấy danh sách các phiên học bị cảnh báo/loại từ GET /api/super-teacher/my-students/rejected-sessions."""
        return self._request(
            "GET",
            "/api/super-teacher/my-students/rejected-sessions",
            retry_auth=True,
            timeout=timeout,
        )

    def get_session_status(self, cccd, timeout=25):
        """Lấy khung giờ cảnh báo (stretches) từ GET /api/training/session-status?cccd=..."""
        c = clean_cccd(cccd)
        if not c:
            return {"success": False, "error": "Thiếu số CCCD hợp lệ."}
        q = urllib.parse.urlencode({"cccd": c})
        return self._request("GET", f"/api/training/session-status?{q}", retry_auth=True, timeout=timeout)

    def get_rejected_session_groups(self, ma_dk, plate, login_at, timeout=25):
        """Lấy khung giờ các nhóm ảnh trùng (DT.groups: first/last) cho đúng phiên lỗi."""
        if not ma_dk or not plate or not login_at:
            return {"success": False, "error": "Thiếu ma_dk/plate/login_at."}
        params = urllib.parse.urlencode({
            "maDK": str(ma_dk).strip(),
            "plate": str(plate).strip(),
            "loginAt": str(login_at).strip().replace("T", " "),
            "width": "64",
        })
        return self._request(
            "GET",
            f"/api/super-teacher/my-students/rejected-sessions/photos?{params}",
            retry_auth=True,
            timeout=timeout,
        )

    def get_session_detail(self, ngay, login_at, logout_at, ma_dk, timeout=40):
        """Lấy toàn bộ tọa độ GPS của 1 phiên qua GET /api/training/session-detail."""
        norm_login = str(login_at or "").strip().replace(" ", "T")
        norm_logout = str(logout_at or "").strip().replace(" ", "T")
        norm_ngay = str(ngay or "").strip()[:10]
        if not norm_ngay and len(norm_login) >= 10:
            norm_ngay = norm_login[:10]
        params = urllib.parse.urlencode({
            "ngay": norm_ngay,
            "thoiDiemDangNhap": norm_login,
            "thoiDiemDangXuat": norm_logout,
            "maDK": str(ma_dk or "").strip(),
        })
        return self._request("GET", f"/api/training/session-detail?{params}", retry_auth=True, timeout=timeout)

    def analyze_error_segment(self, ma_dk, ngay, login_at, logout_at, err_start="", err_end="", cccd="", plate=""):
        """
        Tự động lấy khung giờ lỗi (ưu tiên từ rejected-sessions/photos theo đúng phiên,
        sau đó fallback sang session-status nếu chưa truyền err_start/err_end),
        tải tọa độ GPS từ session-detail và tính chính xác số km + tốc độ trong đoạn lỗi.
        """
        e_start = str(err_start or "").strip()
        e_end = str(err_end or "").strip()
        if (not e_start or not e_end) and ma_dk and plate and login_at:
            grp_res = self.get_rejected_session_groups(ma_dk=ma_dk, plate=plate, login_at=login_at)
            if grp_res.get("success") and isinstance(grp_res.get("DT"), dict):
                groups = grp_res["DT"].get("groups")
                if isinstance(groups, list) and groups:
                    firsts = [str(g.get("first") or "").strip() for g in groups if isinstance(g, dict) and g.get("first")]
                    lasts = [str(g.get("last") or "").strip() for g in groups if isinstance(g, dict) and g.get("last")]
                    if firsts and not e_start:
                        e_start = min(firsts)
                    if lasts and not e_end:
                        e_end = max(lasts)
        if (not e_start or not e_end) and cccd:
            st_res = self.get_session_status(cccd)
            if st_res.get("success") and isinstance(st_res.get("DT"), dict):
                stretches = st_res["DT"].get("stretches")
                if isinstance(stretches, list) and stretches:
                    first_s = stretches[0] if isinstance(stretches[0], dict) else {}
                    e_start = e_start or str(first_s.get("from") or "").strip()
                    e_end = e_end or str(first_s.get("to") or "").strip()

        det_res = self.get_session_detail(ngay=ngay, login_at=login_at, logout_at=logout_at, ma_dk=ma_dk)
        if not det_res.get("success"):
            return {
                "success": False,
                "error": det_res.get("error") or "Không tải được tọa độ GPS từ /api/training/session-detail.",
            }

        det_dt = det_res.get("DT")
        analysis = analyze_session_gps_segment(
            det_dt,
            err_start=e_start,
            err_end=e_end,
            fallback_date=str(ngay or "").strip()[:10] or str(login_at or "").strip()[:10],
        )
        return {
            "success": True,
            "analysis": analysis,
            "raw_points_count": analysis.get("total_points", 0),
        }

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


def _safe_excel_str(val):
    if val is None:
        return ""
    s = str(val)
    if s and s[0] in ("=", "+", "-", "@"):
        return "'" + s
    return s


def _fmt_duration_hms(seconds):
    try:
        sec = max(0, int(round(float(seconds or 0))))
    except (TypeError, ValueError):
        sec = 0
    h = sec // 3600
    m = (sec % 3600) // 60
    s = sec % 60
    if h > 0:
        return f"{h}h {m:02d}p {s:02d}s"
    return f"{m}p {s:02d}s"


def export_error_segments_excel(rows, output_path):
    """
    Xuất báo cáo Excel (20 cột A..T) gồm số kilomet & thời gian khi bắt đầu lỗi GPS.
    """
    import openpyxl
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Km_Doan_Loi_GPS"

    ws.merge_cells("A1:T1")
    ws["A1"] = "BÁO CÁO QUÃNG ĐƯỜNG (KM) & THỜI GIAN ĐOẠN LỖI GPS — LAIXETRUNGBO.NET"
    ws["A1"].font = Font(bold=True, size=13, color="9F1239")
    ws["A1"].alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 28

    ws.merge_cells("A2:T2")
    ws["A2"] = f"Thời điểm xuất: {datetime.now().strftime('%d/%m/%Y %H:%M:%S')} — Tổng số: {len(rows or [])} phiên cảnh báo"
    ws["A2"].font = Font(italic=True, size=10, color="475569")
    ws["A2"].alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[2].height = 20

    headers = [
        "STT", "Họ và tên", "Khóa", "Mã ĐK", "Biển số xe", "Giáo viên",
        "Ngày học", "Giờ phiên", "Tổng Km phiên", "Lý do cảnh báo",
        "Bắt đầu lỗi", "Kết thúc lỗi", "Thời lượng lỗi",
        "Km bắt đầu lỗi", "Km kết thúc lỗi", "Km chạy đoạn lỗi",
        "Tốc độ TB (km/h)", "Tốc độ Max (km/h)", "Trạng thái xe", "Ghi chú",
    ]

    thin = Border(
        left=Side(style="thin", color="CBD5E1"),
        right=Side(style="thin", color="CBD5E1"),
        top=Side(style="thin", color="CBD5E1"),
        bottom=Side(style="thin", color="CBD5E1"),
    )
    hdr_fill = PatternFill(start_color="BE123C", end_color="BE123C", fill_type="solid")
    hdr_font = Font(bold=True, color="FFFFFF", size=10)
    hl_fill = PatternFill(start_color="FFF1F2", end_color="FFF1F2", fill_type="solid")
    move_fill = PatternFill(start_color="ECFDF5", end_color="ECFDF5", fill_type="solid")
    stop_fill = PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid")
    total_fill = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")

    for col_i, h in enumerate(headers, start=1):
        c = ws.cell(row=4, column=col_i, value=h)
        c.fill = hdr_fill
        c.font = hdr_font
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        c.border = thin
    ws.row_dimensions[4].height = 30

    total_session_km = 0.0
    total_seg_km = 0.0
    total_dur_sec = 0

    row_idx = 5
    for idx, r in enumerate(rows or [], start=1):
        if not isinstance(r, dict):
            continue
        ok = bool(r.get("has_gps"))
        login_t = str(r.get("login_at") or "")
        logout_t = str(r.get("logout_at") or "")
        gio_phien = f"{login_t[11:16]}–{logout_t[11:16]}" if (len(login_t) >= 16 and len(logout_t) >= 16) else ""
        sess_km = round(parse_float_safe(r.get("tong_km"), 0.0), 2)
        seg_km = round(parse_float_safe(r.get("segment_km"), 0.0), 2) if ok else 0.0
        start_km = round(parse_float_safe(r.get("start_km"), 0.0), 2) if ok else ""
        end_km = round(parse_float_safe(r.get("end_km"), 0.0), 2) if ok else ""
        dur_sec = int(round(parse_float_safe(r.get("duration_seconds"), 0))) if ok else 0
        avg_sp = round(parse_float_safe(r.get("avg_speed_kmh"), 0.0), 1) if ok else ""
        max_sp = round(parse_float_safe(r.get("max_speed_kmh"), 0.0), 1) if ok else ""
        state_txt = ("Đang chạy" if r.get("is_moving") else "Đứng yên") if ok else "Chưa tính / Lỗi"
        note_txt = str(r.get("error") or "") if not ok else (
            f"GPS cả phiên: {parse_float_safe(r.get('total_gps_km'), 0.0):.2f} km ({int(r.get('total_points') or 0)} điểm)"
        )

        total_session_km += sess_km
        total_seg_km += seg_km
        total_dur_sec += dur_sec

        vals = [
            idx,
            _safe_excel_str(r.get("hoten", "")),
            _safe_excel_str(r.get("khoa", "")),
            _safe_excel_str(r.get("ma_dk", "")),
            _safe_excel_str(r.get("plate", "")),
            _safe_excel_str(r.get("ten_gv", "")),
            _safe_excel_str(r.get("ngay", "")),
            _safe_excel_str(gio_phien),
            sess_km,
            _safe_excel_str(r.get("reasons", "")),
            _safe_excel_str(r.get("start_time", "") if ok else ""),
            _safe_excel_str(r.get("end_time", "") if ok else ""),
            _safe_excel_str(_fmt_duration_hms(dur_sec) if ok else ""),
            start_km,
            end_km,
            seg_km if ok else "",
            avg_sp,
            max_sp,
            _safe_excel_str(state_txt),
            _safe_excel_str(note_txt),
        ]
        for col_i, v in enumerate(vals, start=1):
            c = ws.cell(row=row_idx, column=col_i, value=v)
            c.border = thin
            if col_i in (1, 3, 5, 7, 8, 11, 12, 13, 19):
                c.alignment = Alignment(horizontal="center", vertical="center")
            elif col_i in (9, 14, 15, 16, 17, 18):
                c.alignment = Alignment(horizontal="right", vertical="center")
                if isinstance(v, (int, float)):
                    c.number_format = "0.00" if col_i in (9, 14, 15, 16) else "0.0"
            else:
                c.alignment = Alignment(horizontal="left", vertical="center")
            if col_i == 2:
                c.font = Font(bold=True, size=10)
            if col_i in (11, 14, 16):
                c.fill = hl_fill
                if col_i in (14, 16):
                    c.font = Font(bold=True, color="9F1239", size=10)
            elif col_i == 19 and ok:
                c.fill = move_fill if r.get("is_moving") else stop_fill
                c.font = Font(bold=True, color="065F46" if r.get("is_moving") else "92400E", size=10)
        ws.row_dimensions[row_idx].height = 22
        row_idx += 1

    # Dòng TỔNG CỘNG
    ws.cell(row=row_idx, column=1, value="").border = thin
    ws.merge_cells(start_row=row_idx, start_column=2, end_row=row_idx, end_column=8)
    lbl = ws.cell(row=row_idx, column=2, value=f"TỔNG CỘNG ({len(rows or [])} phiên)")
    lbl.font = Font(bold=True, size=10, color="0F172A")
    lbl.alignment = Alignment(horizontal="right", vertical="center")
    for ci in range(1, 21):
        cell = ws.cell(row=row_idx, column=ci)
        cell.fill = total_fill
        cell.border = thin
    c_sk = ws.cell(row=row_idx, column=9, value=round(total_session_km, 2))
    c_sk.font = Font(bold=True)
    c_sk.number_format = "0.00"
    c_sk.alignment = Alignment(horizontal="right", vertical="center")
    c_sd = ws.cell(row=row_idx, column=13, value=_fmt_duration_hms(total_dur_sec))
    c_sd.font = Font(bold=True)
    c_sd.alignment = Alignment(horizontal="center", vertical="center")
    c_sg = ws.cell(row=row_idx, column=16, value=round(total_seg_km, 2))
    c_sg.font = Font(bold=True, color="9F1239", size=11)
    c_sg.number_format = "0.00"
    c_sg.alignment = Alignment(horizontal="right", vertical="center")
    ws.row_dimensions[row_idx].height = 25

    widths = [6, 24, 12, 23, 13, 20, 12, 13, 13, 30, 13, 13, 14, 15, 15, 16, 14, 14, 13, 30]
    for idx, w in enumerate(widths, start=1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(idx)].width = w

    ws.freeze_panes = "C5"
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    wb.save(output_path)
    return output_path


def export_error_segments_basic_excel(rows, output_path):
    """
    Xuất báo cáo Excel cơ bản (2 sheet) gồm: số kilomet lỗi, tổng thời gian lỗi,
    biển số xe lỗi; sắp xếp theo học viên; tổng hợp theo từng phiên lỗi:
      - Sheet 1: Theo_Phien_Loi (mặc định — từng phiên lỗi, sắp xếp theo học viên)
      - Sheet 2: Tong_Hop_Theo_Hoc_Vien (gộp 1 dòng / học viên + dòng TỔNG CỘNG)
    """
    import openpyxl
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    valid_rows = [r for r in (rows or []) if isinstance(r, dict)]
    valid_rows.sort(
        key=lambda r: (
            str(r.get("hoten") or r.get("ma_dk") or "").strip().upper(),
            str(r.get("khoa") or "").strip().upper(),
            str(r.get("ngay") or "").strip(),
            str(r.get("start_time") or "").strip(),
        )
    )

    # Gom nhóm theo từng học viên (giữ thứ tự đã sắp xếp)
    grouped = {}
    for r in valid_rows:
        hoten = str(r.get("hoten") or "").strip()
        khoa = str(r.get("khoa") or "").strip()
        ma_dk = str(r.get("ma_dk") or "").strip()
        plate = str(r.get("plate") or "").strip()
        key = (hoten.upper(), khoa.upper()) if hoten else (ma_dk.upper() or "UNKNOWN", khoa.upper())
        if key not in grouped:
            grouped[key] = {
                "hoten": hoten or ma_dk or "Chưa rõ tên",
                "khoa": khoa,
                "sessions": 0,
                "plates": [],
                "total_dur_sec": 0,
                "total_km": 0.0,
            }
        g = grouped[key]
        g["sessions"] += 1
        if plate and plate not in g["plates"]:
            g["plates"].append(plate)
        if r.get("has_gps"):
            dur_sec = int(round(parse_float_safe(r.get("duration_seconds"), 0)))
            seg_km = parse_float_safe(r.get("segment_km"), 0.0)
            g["total_dur_sec"] += dur_sec
            g["total_km"] += seg_km

    sorted_students = sorted(
        grouped.values(),
        key=lambda x: (x["hoten"].upper(), x["khoa"].upper()),
    )

    wb = openpyxl.Workbook()

    thin = Border(
        left=Side(style="thin", color="CBD5E1"),
        right=Side(style="thin", color="CBD5E1"),
        top=Side(style="thin", color="CBD5E1"),
        bottom=Side(style="thin", color="CBD5E1"),
    )
    hdr_fill = PatternFill(start_color="0F766E", end_color="0F766E", fill_type="solid")
    hdr_font = Font(bold=True, color="FFFFFF", size=10)
    hl_fill = PatternFill(start_color="FFF1F2", end_color="FFF1F2", fill_type="solid")
    subtotal_fill = PatternFill(start_color="CCFBF1", end_color="CCFBF1", fill_type="solid")
    total_fill = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
    now_str = datetime.now().strftime("%d/%m/%Y %H:%M:%S")

    # ── SHEET 1 (MẶC ĐỊNH): THEO TỪNG PHIÊN LỖI (SẮP XẾP THEO HỌC VIÊN) ────
    ws1 = wb.active
    ws1.title = "Theo_Phien_Loi"

    ws1.merge_cells("A1:H1")
    ws1["A1"] = "BÁO CÁO CƠ BẢN THEO TỪNG PHIÊN LỖI (SẮP XẾP THEO HỌC VIÊN)"
    ws1["A1"].font = Font(bold=True, size=13, color="0F766E")
    ws1["A1"].alignment = Alignment(horizontal="center", vertical="center")
    ws1.row_dimensions[1].height = 28

    ws1.merge_cells("A2:H2")
    ws1["A2"] = f"Thời điểm xuất: {now_str} — {len(sorted_students)} học viên / {len(valid_rows)} phiên lỗi"
    ws1["A2"].font = Font(italic=True, size=10, color="475569")
    ws1["A2"].alignment = Alignment(horizontal="center", vertical="center")
    ws1.row_dimensions[2].height = 20

    headers_1 = [
        "STT", "Họ và tên", "Khóa", "Ngày học",
        "Biển số xe lỗi", "Khung giờ lỗi", "Tổng thời gian lỗi", "Số kilomet lỗi (km)",
    ]
    for col_i, h in enumerate(headers_1, start=1):
        c = ws1.cell(row=4, column=col_i, value=h)
        c.fill = hdr_fill
        c.font = hdr_font
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        c.border = thin
    ws1.row_dimensions[4].height = 28

    # Nhóm theo từng học viên (giữ nguyên thứ tự đã sắp xếp) để chèn dòng tổng phụ khi > 1 phiên
    student_groups = []
    group_idx_map = {}
    for r in valid_rows:
        hoten = str(r.get("hoten") or "").strip()
        khoa = str(r.get("khoa") or "").strip()
        ma_dk = str(r.get("ma_dk") or "").strip()
        gkey = (hoten.upper(), khoa.upper()) if hoten else (ma_dk.upper() or "UNKNOWN", khoa.upper())
        if gkey not in group_idx_map:
            group_idx_map[gkey] = len(student_groups)
            student_groups.append((hoten or ma_dk or "Chưa rõ tên", []))
        student_groups[group_idx_map[gkey]][1].append(r)

    total_dur_sec = 0
    total_km = 0.0
    stt = 0
    r_idx = 5
    for stu_name, stu_rows in student_groups:
        stu_dur_sec = 0
        stu_km = 0.0
        for r in stu_rows:
            stt += 1
            ok = bool(r.get("has_gps"))
            if ok:
                dur_sec = int(round(parse_float_safe(r.get("duration_seconds"), 0)))
                seg_km = round(parse_float_safe(r.get("segment_km"), 0.0), 2)
                st = str(r.get("start_time") or "").strip()
                et = str(r.get("end_time") or "").strip()
                span_txt = f"{st} – {et}" if (st and et) else (st or et or "—")
                dur_txt = _fmt_duration_hms(dur_sec)
                km_val = seg_km
                stu_dur_sec += dur_sec
                stu_km += seg_km
                total_dur_sec += dur_sec
                total_km += seg_km
            else:
                span_txt = "—"
                dur_txt = "Chưa tính / Lỗi GPS"
                km_val = ""

            vals = [
                stt,
                _safe_excel_str(r.get("hoten", "")),
                _safe_excel_str(r.get("khoa", "")),
                _safe_excel_str(r.get("ngay", "")),
                _safe_excel_str(r.get("plate", "")),
                _safe_excel_str(span_txt),
                _safe_excel_str(dur_txt),
                km_val,
            ]
            for col_i, v in enumerate(vals, start=1):
                c = ws1.cell(row=r_idx, column=col_i, value=v)
                c.border = thin
                if col_i in (1, 3, 4, 5, 6, 7):
                    c.alignment = Alignment(horizontal="center", vertical="center")
                elif col_i == 8:
                    c.alignment = Alignment(horizontal="right", vertical="center")
                    if isinstance(v, (int, float)):
                        c.number_format = "0.00"
                    c.fill = hl_fill
                    c.font = Font(bold=True, color="9F1239", size=10)
                else:
                    c.alignment = Alignment(horizontal="left", vertical="center")
                if col_i == 2:
                    c.font = Font(bold=True, size=10)
                if col_i == 7 and ok:
                    c.fill = hl_fill
                    c.font = Font(bold=True, color="9F1239", size=10)
            ws1.row_dimensions[r_idx].height = 22
            r_idx += 1

        if len(stu_rows) > 1:
            ws1.cell(row=r_idx, column=1, value="").border = thin
            ws1.merge_cells(start_row=r_idx, start_column=2, end_row=r_idx, end_column=6)
            sub_lbl = ws1.cell(
                row=r_idx,
                column=2,
                value=f"Tổng học viên: {_safe_excel_str(stu_name)} ({len(stu_rows)} phiên)",
            )
            sub_lbl.font = Font(bold=True, size=10, color="0F766E")
            sub_lbl.alignment = Alignment(horizontal="right", vertical="center")
            for ci in range(1, 9):
                cell = ws1.cell(row=r_idx, column=ci)
                cell.fill = subtotal_fill
                cell.border = thin
            c_sd = ws1.cell(row=r_idx, column=7, value=_fmt_duration_hms(stu_dur_sec))
            c_sd.font = Font(bold=True, color="9F1239", size=10)
            c_sd.alignment = Alignment(horizontal="center", vertical="center")
            c_sk = ws1.cell(row=r_idx, column=8, value=round(stu_km, 2))
            c_sk.font = Font(bold=True, color="9F1239", size=10)
            c_sk.number_format = "0.00"
            c_sk.alignment = Alignment(horizontal="right", vertical="center")
            ws1.row_dimensions[r_idx].height = 23
            r_idx += 1

    ws1.cell(row=r_idx, column=1, value="").border = thin
    ws1.merge_cells(start_row=r_idx, start_column=2, end_row=r_idx, end_column=6)
    lbl1 = ws1.cell(row=r_idx, column=2, value=f"TỔNG CỘNG ({len(valid_rows)} phiên lỗi)")
    lbl1.font = Font(bold=True, size=10, color="0F172A")
    lbl1.alignment = Alignment(horizontal="right", vertical="center")
    for ci in range(1, 9):
        cell = ws1.cell(row=r_idx, column=ci)
        cell.fill = total_fill
        cell.border = thin
    c_d1 = ws1.cell(row=r_idx, column=7, value=_fmt_duration_hms(total_dur_sec))
    c_d1.font = Font(bold=True, color="9F1239")
    c_d1.alignment = Alignment(horizontal="center", vertical="center")
    c_k1 = ws1.cell(row=r_idx, column=8, value=round(total_km, 2))
    c_k1.font = Font(bold=True, color="9F1239", size=11)
    c_k1.number_format = "0.00"
    c_k1.alignment = Alignment(horizontal="right", vertical="center")
    ws1.row_dimensions[r_idx].height = 25

    widths_1 = [6, 26, 13, 13, 16, 22, 18, 20]
    for idx, w in enumerate(widths_1, start=1):
        ws1.column_dimensions[openpyxl.utils.get_column_letter(idx)].width = w
    ws1.freeze_panes = "C5"

    # ── SHEET 2: TỔNG HỢP THEO HỌC VIÊN ─────────────────────────────────────
    ws2 = wb.create_sheet(title="Tong_Hop_Theo_Hoc_Vien")

    ws2.merge_cells("A1:G1")
    ws2["A1"] = "TỔNG HỢP THEO HỌC VIÊN — KM LỖI, THỜI GIAN LỖI & BIỂN SỐ XE LỖI"
    ws2["A1"].font = Font(bold=True, size=13, color="0F766E")
    ws2["A1"].alignment = Alignment(horizontal="center", vertical="center")
    ws2.row_dimensions[1].height = 28

    ws2.merge_cells("A2:G2")
    ws2["A2"] = f"Thời điểm xuất: {now_str} — {len(sorted_students)} học viên / {len(valid_rows)} phiên lỗi"
    ws2["A2"].font = Font(italic=True, size=10, color="475569")
    ws2["A2"].alignment = Alignment(horizontal="center", vertical="center")
    ws2.row_dimensions[2].height = 20

    headers_2 = [
        "STT", "Họ và tên", "Khóa", "Số phiên lỗi",
        "Biển số xe lỗi", "Tổng thời gian lỗi", "Số kilomet lỗi (km)",
    ]
    for col_i, h in enumerate(headers_2, start=1):
        c = ws2.cell(row=4, column=col_i, value=h)
        c.fill = hdr_fill
        c.font = hdr_font
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        c.border = thin
    ws2.row_dimensions[4].height = 28

    sum_sessions = 0
    sum_dur_sec = 0
    sum_km = 0.0
    r2_idx = 5
    for idx, st_info in enumerate(sorted_students, start=1):
        sum_sessions += st_info["sessions"]
        sum_dur_sec += st_info["total_dur_sec"]
        sum_km += st_info["total_km"]
        plates_txt = ", ".join(st_info["plates"]) if st_info["plates"] else "—"
        vals = [
            idx,
            _safe_excel_str(st_info["hoten"]),
            _safe_excel_str(st_info["khoa"]),
            st_info["sessions"],
            _safe_excel_str(plates_txt),
            _safe_excel_str(_fmt_duration_hms(st_info["total_dur_sec"])),
            round(st_info["total_km"], 2),
        ]
        for col_i, v in enumerate(vals, start=1):
            c = ws2.cell(row=r2_idx, column=col_i, value=v)
            c.border = thin
            if col_i in (1, 3, 4, 5, 6):
                c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=(col_i == 5))
            elif col_i == 7:
                c.alignment = Alignment(horizontal="right", vertical="center")
                c.number_format = "0.00"
                c.fill = hl_fill
                c.font = Font(bold=True, color="9F1239", size=10)
            else:
                c.alignment = Alignment(horizontal="left", vertical="center")
            if col_i == 2:
                c.font = Font(bold=True, size=10)
            if col_i == 6:
                c.fill = hl_fill
                c.font = Font(bold=True, color="9F1239", size=10)
        ws2.row_dimensions[r2_idx].height = 22
        r2_idx += 1

    ws2.cell(row=r2_idx, column=1, value="").border = thin
    ws2.merge_cells(start_row=r2_idx, start_column=2, end_row=r2_idx, end_column=3)
    lbl2 = ws2.cell(row=r2_idx, column=2, value=f"TỔNG CỘNG ({len(sorted_students)} học viên)")
    lbl2.font = Font(bold=True, size=10, color="0F172A")
    lbl2.alignment = Alignment(horizontal="right", vertical="center")
    for ci in range(1, 8):
        cell = ws2.cell(row=r2_idx, column=ci)
        cell.fill = total_fill
        cell.border = thin
    c2_s = ws2.cell(row=r2_idx, column=4, value=sum_sessions)
    c2_s.font = Font(bold=True)
    c2_s.alignment = Alignment(horizontal="center", vertical="center")
    c2_d = ws2.cell(row=r2_idx, column=6, value=_fmt_duration_hms(sum_dur_sec))
    c2_d.font = Font(bold=True, color="9F1239")
    c2_d.alignment = Alignment(horizontal="center", vertical="center")
    c2_k = ws2.cell(row=r2_idx, column=7, value=round(sum_km, 2))
    c2_k.font = Font(bold=True, color="9F1239", size=11)
    c2_k.number_format = "0.00"
    c2_k.alignment = Alignment(horizontal="right", vertical="center")
    ws2.row_dimensions[r2_idx].height = 25

    widths_2 = [6, 26, 13, 14, 24, 18, 20]
    for idx, w in enumerate(widths_2, start=1):
        ws2.column_dimensions[openpyxl.utils.get_column_letter(idx)].width = w
    ws2.freeze_panes = "C5"

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    wb.save(output_path)
    return output_path


def _parse_bool_flexible(val, default=False):
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return val != 0
    s = str(val or "").strip().lower()
    if not s:
        return default
    if s in ("1", "true", "yes", "co", "có", "dat", "đạt", "đủ đk", "du dk", "pass", "ok", "x"):
        return True
    if s in ("0", "false", "no", "khong", "không", "chua", "chưa", "thieu", "thiếu", "fail", "mien", "miễn", "không ad", "khong ad"):
        return False
    return default


def build_manual_cabin_caotoc_payload(data, existing=None, source="manual"):
    """
    Chuẩn hóa dữ liệu Cabin + Cao tốc do người dùng nhập/sửa tay hoặc nhập từ file.
    Giữ lại các trường lịch sử (cabin_phien, cabin_pull_last_result) nếu không ghi đè.
    """
    data = data if isinstance(data, dict) else {}
    existing = existing if isinstance(existing, dict) else {}

    # ----- CABIN -----
    if data.get("cabin_seconds") not in (None, ""):
        cabin_seconds = max(0, int(round(parse_float_safe(data.get("cabin_seconds"), 0))))
    elif data.get("cabin_gio_str") not in (None, ""):
        cabin_seconds = parse_hm_to_seconds(data.get("cabin_gio_str"))
    else:
        cabin_seconds = max(0, int(round(parse_float_safe(existing.get("cabin_seconds"), 0))))

    if data.get("cabin_threshold_seconds") not in (None, ""):
        cabin_threshold_seconds = max(60, int(round(parse_float_safe(data.get("cabin_threshold_seconds"), 7200))))
    elif data.get("cabin_threshold_str") not in (None, ""):
        t_parsed = parse_hm_to_seconds(data.get("cabin_threshold_str"))
        cabin_threshold_seconds = t_parsed if t_parsed >= 60 else 7200
    else:
        cabin_threshold_seconds = max(60, int(round(parse_float_safe(existing.get("cabin_threshold_seconds"), 7200))))

    cabin_gio_str = format_seconds_hm(cabin_seconds)
    cabin_hours = round(cabin_seconds / 3600.0, 2)

    raw_bai = data.get("cabin_bai_hoan_thanh")
    if isinstance(raw_bai, list):
        lesson_ids = sorted({int(x) for x in raw_bai if str(x).strip().isdigit() and 1 <= int(x) <= 8})
    elif raw_bai is not None:
        lesson_ids = sorted({int(m) for m in re.findall(r"\b([1-8])\b", str(raw_bai))})
    else:
        ex_bai = str(existing.get("cabin_bai_hoan_thanh") or "")
        lesson_ids = sorted({int(m) for m in re.findall(r"\b([1-8])\b", ex_bai)})
    bai_str = ",".join(str(x) for x in lesson_ids)
    bai_count = len(lesson_ids)
    if raw_bai is None and data.get("cabin_bai_count") not in (None, ""):
        bai_count = max(0, min(8, int(round(parse_float_safe(data.get("cabin_bai_count"), bai_count)))))

    if data.get("cabin_sessions_count") not in (None, ""):
        cabin_sessions_count = max(0, int(round(parse_float_safe(data.get("cabin_sessions_count"), 0))))
    else:
        cabin_sessions_count = max(0, int(round(parse_float_safe(existing.get("cabin_sessions_count"), 0))))

    if isinstance(data.get("cabin_dat"), bool):
        cabin_dat = data["cabin_dat"]
    elif data.get("cabin_dat") not in (None, "", "auto"):
        cabin_dat = _parse_bool_flexible(data.get("cabin_dat"), False)
    else:
        cabin_dat = bool(cabin_seconds >= cabin_threshold_seconds and bai_count >= 8)

    cabin_last_session_end = str(
        data["cabin_last_session_end"] if "cabin_last_session_end" in data else existing.get("cabin_last_session_end", "")
    ).strip()
    cabin_ghi_chu = str(
        data["cabin_ghi_chu"] if "cabin_ghi_chu" in data else existing.get("cabin_ghi_chu", "")
    ).strip()
    cabin_phien = data["cabin_phien"] if isinstance(data.get("cabin_phien"), list) else (
        existing.get("cabin_phien") if isinstance(existing.get("cabin_phien"), list) else []
    )

    # ----- CAO TỐC -----
    if "caotoc_applies" in data and data.get("caotoc_applies") is not None and str(data.get("caotoc_applies")).strip() != "":
        caotoc_applies = _parse_bool_flexible(data.get("caotoc_applies"), True)
    else:
        caotoc_applies = existing.get("caotoc_applies", True) is not False

    if data.get("caotoc_seconds") not in (None, ""):
        caotoc_seconds = max(0, int(round(parse_float_safe(data.get("caotoc_seconds"), 0))))
    elif data.get("caotoc_gio_str") not in (None, ""):
        caotoc_seconds = parse_hm_to_seconds(data.get("caotoc_gio_str"))
    else:
        caotoc_seconds = max(0, int(round(parse_float_safe(existing.get("caotoc_seconds"), 0))))

    caotoc_gio_str = format_seconds_hm(caotoc_seconds)
    caotoc_hours = round(caotoc_seconds / 3600.0, 2)

    if data.get("caotoc_km") not in (None, ""):
        caotoc_km = max(0.0, round(parse_float_safe(data.get("caotoc_km"), 0.0), 2))
    else:
        caotoc_km = max(0.0, round(parse_float_safe(existing.get("caotoc_km"), 0.0), 2))

    if data.get("caotoc_van_toc_tb") not in (None, ""):
        caotoc_van_toc_tb = max(0.0, round(parse_float_safe(data.get("caotoc_van_toc_tb"), 0.0), 1))
    else:
        caotoc_van_toc_tb = max(0.0, round(parse_float_safe(existing.get("caotoc_van_toc_tb"), 0.0), 1))
    if caotoc_van_toc_tb <= 0.0 and caotoc_km > 0.0 and caotoc_seconds > 0:
        caotoc_van_toc_tb = round(caotoc_km / (caotoc_seconds / 3600.0), 1)

    if data.get("caotoc_sessions_count") not in (None, ""):
        caotoc_sessions_count = max(0, int(round(parse_float_safe(data.get("caotoc_sessions_count"), 0))))
    else:
        caotoc_sessions_count = max(0, int(round(parse_float_safe(existing.get("caotoc_sessions_count"), 0))))

    if not caotoc_applies:
        caotoc_dat = True
    elif isinstance(data.get("caotoc_dat"), bool):
        caotoc_dat = data["caotoc_dat"]
    elif data.get("caotoc_dat") not in (None, "", "auto"):
        caotoc_dat = _parse_bool_flexible(data.get("caotoc_dat"), False)
    else:
        caotoc_dat = bool(caotoc_seconds >= 3600 and caotoc_km >= 60.0 and caotoc_van_toc_tb >= 60.0)

    caotoc_ghi_chu = str(
        data["caotoc_ghi_chu"] if "caotoc_ghi_chu" in data else existing.get("caotoc_ghi_chu", "")
    ).strip()

    sync_at = str(data.get("cabin_web_sync_at") or "").strip() or datetime.now().strftime("%d/%m/%Y %H:%M:%S")
    src = str(data.get("cabin_source") or source or "manual").strip()

    out = {
        "cabin_web_synced": True,
        "cabin_web_sync_at": sync_at,
        "cabin_source": src,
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
        "cabin_phien": cabin_phien,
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
    if isinstance(data.get("cabin_pull_last_result"), dict):
        out["cabin_pull_last_result"] = data["cabin_pull_last_result"]
    elif isinstance(existing.get("cabin_pull_last_result"), dict):
        out["cabin_pull_last_result"] = existing["cabin_pull_last_result"]
    return out


def _error_session_key_str(s):
    if not isinstance(s, dict):
        return ""
    return f"{str(s.get('ma_dk') or '').strip()}|{str(s.get('plate') or '').strip()}|{str(s.get('login_at') or '').strip()}"


def _error_student_key_str(s):
    if not isinstance(s, dict):
        return ""
    ma = str(s.get("ma_dk") or "").strip()
    if ma:
        return ma
    return str(s.get("hoten") or "").strip().upper()


def load_hidden_error_items():
    """Đọc danh sách phiên lỗi / học viên lỗi đã ẩn (xóa khỏi danh sách làm việc trong App)."""
    with _CONFIG_LOCK:
        cfg = _read_config_file()
    raw = cfg.get("lxtb_hidden_error_items") if isinstance(cfg.get("lxtb_hidden_error_items"), dict) else {}
    sessions = [str(x).strip() for x in (raw.get("sessions") or []) if str(x).strip()]
    students = [str(x).strip() for x in (raw.get("students") or []) if str(x).strip()]
    return {"sessions": sorted(set(sessions)), "students": sorted(set(students))}


def add_hidden_error_items(session_keys=None, student_keys=None):
    """Lưu thêm các phiên lỗi / học viên lỗi cần ẩn vào data/config.json (bảo toàn mọi key khác)."""
    with _CONFIG_LOCK:
        cfg = _read_config_file()
        raw = cfg.get("lxtb_hidden_error_items") if isinstance(cfg.get("lxtb_hidden_error_items"), dict) else {}
        sess_set = {str(x).strip() for x in (raw.get("sessions") or []) if str(x).strip()}
        stu_set = {str(x).strip() for x in (raw.get("students") or []) if str(x).strip()}
        for k in (session_keys or []):
            ks = str(k).strip()
            if ks:
                sess_set.add(ks)
        for k in (student_keys or []):
            ks = str(k).strip()
            if ks:
                stu_set.add(ks)
        cfg["lxtb_hidden_error_items"] = {
            "sessions": sorted(sess_set),
            "students": sorted(stu_set),
        }
        _write_config_file(cfg)
    return {"sessions": sorted(sess_set), "students": sorted(stu_set)}


def clear_hidden_error_items(session_keys=None, student_keys=None, clear_all=False):
    """Khôi phục các phiên lỗi / học viên lỗi đã ẩn (hoặc khôi phục tất cả)."""
    with _CONFIG_LOCK:
        cfg = _read_config_file()
        if clear_all:
            sess_set, stu_set = set(), set()
        else:
            raw = cfg.get("lxtb_hidden_error_items") if isinstance(cfg.get("lxtb_hidden_error_items"), dict) else {}
            sess_set = {str(x).strip() for x in (raw.get("sessions") or []) if str(x).strip()}
            stu_set = {str(x).strip() for x in (raw.get("students") or []) if str(x).strip()}
            for k in (session_keys or []):
                sess_set.discard(str(k).strip())
            for k in (student_keys or []):
                stu_set.discard(str(k).strip())
        if not sess_set and not stu_set:
            cfg.pop("lxtb_hidden_error_items", None)
        else:
            cfg["lxtb_hidden_error_items"] = {
                "sessions": sorted(sess_set),
                "students": sorted(stu_set),
            }
        _write_config_file(cfg)
    return {"sessions": sorted(sess_set), "students": sorted(stu_set)}


def is_error_session_hidden(session_dict, hidden_items):
    if not isinstance(session_dict, dict) or not isinstance(hidden_items, dict):
        return False
    sess_set = set(hidden_items.get("sessions") or [])
    stu_set = set(hidden_items.get("students") or [])
    stu_k = _error_student_key_str(session_dict)
    name_up = str(session_dict.get("hoten") or "").strip().upper()
    if (stu_k and stu_k in stu_set) or (name_up and name_up in stu_set):
        return True
    sk = _error_session_key_str(session_dict)
    return bool(sk and sk in sess_set)


_ACCOUNT_CLIENTS = {}
_ACCOUNT_CLIENTS_LOCK = threading.Lock()


def get_service():
    global _service_instance
    if _service_instance is None:
        with _SERVICE_LOCK:
            if _service_instance is None:
                _service_instance = LaixeTrungBoClient()
    return _service_instance


def get_service_for_account(user):
    """Lấy client riêng (đã đăng nhập) cho 1 tài khoản giáo viên cụ thể mà không ghi đè tài khoản active."""
    target = str(user or "").strip()
    if not target:
        return get_service()
    cur_cfg = load_laixetrungbo_config()
    if cur_cfg.get("user") and cur_cfg["user"].lower() == target.lower():
        return get_service()

    accounts = list_laixetrungbo_accounts(include_passwords=True)
    acc = next((a for a in accounts if a["user"].lower() == target.lower()), None)
    if not acc or not acc.get("password"):
        return None

    key = acc["user"].lower()
    with _ACCOUNT_CLIENTS_LOCK:
        cli = _ACCOUNT_CLIENTS.get(key)
        if cli is None:
            cli = LaixeTrungBoClient(base_url=acc["base_url"])
            _ACCOUNT_CLIENTS[key] = cli

    with cli._lock:
        has_token = bool(cli._access_token and cli._connected)
    if not has_token:
        cli.login(user_email=acc["user"], password=acc["password"], base_url=acc["base_url"])
    return cli
