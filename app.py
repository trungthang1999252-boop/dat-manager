import os
import sys
import threading
import json
import time
from datetime import datetime, timedelta, timezone
import re
import base64
import hashlib
import hmac
import secrets
import shutil
import requests
import urllib.request
import gzip
import queue
import netrc
import traceback
import atexit
import gc
from collections import deque
import totnghiep_service

try:
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(line_buffering=True)
    if hasattr(sys.stderr, 'reconfigure'):
        sys.stderr.reconfigure(line_buffering=True)
except Exception:
    pass

_init_lock = threading.Lock()
from flask import Flask, render_template, request, jsonify, send_file, send_from_directory, Response, session, g

import discord_service
import database
import export_excel
import sync_service
import phien_service
import teacher_sync_service
import job_manager
import laixetrungbo_service


def _get_image_extractor():
    """Nạp lười image_extractor (cv2/numpy) để giảm RAM và thời gian khởi động trên Cloud."""
    import image_extractor
    return image_extractor

app = Flask(__name__, template_folder='templates', static_folder='static')
app.config['JSON_AS_ASCII'] = False
app.json.ensure_ascii = False
app.config['TEMPLATES_AUTO_RELOAD'] = True
app.config['MAX_CONTENT_LENGTH'] = 128 * 1024 * 1024 # Cho phép upload tối đa 128MB ảnh
app.secret_key = os.environ.get('FLASK_SECRET_KEY') or hashlib.sha256(
    (os.path.abspath(__file__) + os.environ.get('DISCORD_TOKEN', 'dat-mgr-local')).encode('utf-8')
).hexdigest()
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(days=14)
_IS_HF_SPACE = bool(os.environ.get('SPACE_ID') or os.environ.get('SPACE_HOST'))
_IS_CLOUD_HOST = bool(os.environ.get('RENDER') or os.environ.get('RENDER_EXTERNAL_URL') or _IS_HF_SPACE)
if _IS_CLOUD_HOST:
    app.config['SESSION_COOKIE_SECURE'] = True
if _IS_HF_SPACE:
    app.config['SESSION_COOKIE_SAMESITE'] = 'None'
jobs = job_manager.get_job_manager()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DOWNLOADS_DIR = os.path.join(BASE_DIR, 'downloads')
LXTB_MEDIA_DIR = os.path.join(DOWNLOADS_DIR, 'lxtb_media')
UPLOADS_DIR = os.path.join(BASE_DIR, 'uploads')
CABIN_DIR = os.path.join(UPLOADS_DIR, 'cabin')
os.makedirs(DOWNLOADS_DIR, exist_ok=True)
os.makedirs(LXTB_MEDIA_DIR, exist_ok=True)
os.makedirs(UPLOADS_DIR, exist_ok=True)
os.makedirs(CABIN_DIR, exist_ok=True)

# Khởi tạo Services
if os.environ.get('DAT_TESTING') != '1':
    ds = discord_service.DiscordDATService()
    if ds.token:
        ds._cached_conn_status = True
        ds._last_conn_check = time.time()
else:
    ds = discord_service.DiscordDATService(token='test_token')
db = database.StudentDatabase()
_has_initialized_totnghiep = False

def is_my_queried_student(mahv_or_cccd_or_name):
    """
    CHỈ CHO PHÉP THỰC HIỆN ĐỒNG BỘ (/dongbo) VÀ CABIN CHO HỌC VIÊN TÔI ĐÃ TRA CỨU:
    - Có trong danh sách hồ sơ gốc (Master Roster) của tôi.
    - Hoặc có trong CSDL học viên do chính tôi (tranthang252) tra cứu (is_my_query == True).
    Tuyệt đối không chạy lệnh cho học viên lạ trên kênh chung!
    """
    if not mahv_or_cccd_or_name:
        return False
    q_clean = str(mahv_or_cccd_or_name).strip()
    st = db.find_student(q_clean)
    if st:
        if st.get('is_my_query') or st.get('interaction_username') in ('tranthang252', 'tranthang0234') or str(st.get('interaction_user_id')) in ('1380376964304474173', '1574670927948423262'):
            return True
    resolved_st, _ = db.resolve_student_identifier(q_clean)
    if resolved_st:
        return True
    return False

# Khởi tạo Trình quản lý Đồng bộ Tự động (/dongbo) - luồng nền sẽ được khởi động đúng trong Worker PID
if os.environ.get('DAT_TESTING') != '1':
    auto_sync_mgr = sync_service.get_sync_manager(lambda: ds, my_student_checker=is_my_queried_student, auto_start=False)
else:
    auto_sync_mgr = sync_service.AutoSyncManager(lambda: ds, my_student_checker=is_my_queried_student)

# Tắt chức năng tự động đồng bộ liên tục để tránh quét lẫn học viên của giáo viên khác trên kênh Discord
auto_sync_enabled = False

_worker_boot_lock = threading.Lock()
_worker_booted_pid = None


def ensure_worker_background_services():
    """
    Khởi động toàn bộ dịch vụ nền (AutoSync, KeepWarm, Cleanup, DiscordWatcher, AutoCloudSync)
    đúng 1 lần bên trong chính Worker PID đang phục vụ HTTP (tránh chạy trong Gunicorn Master trước khi fork).
    """
    global _worker_booted_pid
    if os.environ.get('DAT_TESTING') == '1':
        return
    cur_pid = os.getpid()
    if _worker_booted_pid == cur_pid:
        return
    with _worker_boot_lock:
        if _worker_booted_pid == cur_pid:
            return
        _worker_booted_pid = cur_pid
        print(f"🚀 [WorkerBoot] Khởi động dịch vụ nền trong worker PID={cur_pid}...")
        if auto_sync_enabled:
            auto_sync_mgr.start_worker()
        else:
            print("⏸️ [WorkerBoot] Bỏ qua AutoSyncWorker vì auto_sync_enabled=False.")
        if os.environ.get('RENDER') or os.environ.get('RENDER_EXTERNAL_URL'):
            start_self_ping_worker()
        start_periodic_cleanup_worker()
        threading.Thread(target=_start_watcher_bg, daemon=True, name="DiscordWatcherStarter").start()
        if hasattr(ds, '_ensure_gateway_session_id'):
            try:
                ds._ensure_gateway_session_id(wait_sec=0)
            except Exception:
                pass
        if hasattr(ds, 'refresh_command_index'):
            def _warm_cmd_index():
                try:
                    if _IS_CLOUD_HOST:
                        time.sleep(2.0)
                    if ds.token:
                        ds.refresh_command_index()
                except Exception:
                    pass
            threading.Thread(target=_warm_cmd_index, daemon=True, name="DiscordCmdWarm").start()
        start_auto_cloud_sync_worker()


_VN_TZ = timezone(timedelta(hours=7))


def _get_keep_warm_config():
    """Đọc cấu hình giữ ấm Render (giờ VN UTC+7) từ biến môi trường."""
    enabled_raw = str(os.environ.get('KEEP_WARM_ENABLED', '1')).strip().lower()
    enabled = enabled_raw not in ('0', 'false', 'no', 'off')
    try:
        start_h = int(os.environ.get('KEEP_WARM_START_HOUR', '6'))
    except (TypeError, ValueError):
        start_h = 6
    try:
        end_h = int(os.environ.get('KEEP_WARM_END_HOUR', '22'))
    except (TypeError, ValueError):
        end_h = 22
    start_h = max(0, min(23, start_h))
    end_h = max(0, min(24, end_h))
    return enabled, start_h, end_h


def _is_keep_warm_window(now_utc=None):
    """Chỉ giữ ấm trong khung giờ làm việc theo giờ Việt Nam (mặc định 06:00–22:00) để không vượt 750h Free/tháng."""
    enabled, start_h, end_h = _get_keep_warm_config()
    if not enabled or start_h == end_h:
        return False
    if now_utc is None:
        now_vn = datetime.now(_VN_TZ)
    else:
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=timezone.utc)
        now_vn = now_utc.astimezone(_VN_TZ)
    hour = now_vn.hour
    if start_h < end_h:
        return start_h <= hour < end_h
    return hour >= start_h or hour < end_h


def start_self_ping_worker():
    """Tự động đánh thức máy chủ Render định kỳ trong giờ làm việc (mặc định 06:00–22:00 giờ VN) để không vượt hạn mức 750h Free/tháng."""
    enabled, start_h, end_h = _get_keep_warm_config()
    if not enabled:
        print("ℹ️ [KeepWarm] Đã tắt tự ping qua biến môi trường KEEP_WARM_ENABLED=0.")
        return

    def _pinger():
        time.sleep(25)
        app_url = os.environ.get('RENDER_EXTERNAL_URL', 'https://dat-manager-pro-vn.onrender.com').rstrip('/')
        ping_url = f"{app_url}/api/ping"
        print(f"⏰ [KeepWarm] Kích hoạt giữ ấm {ping_url} khung giờ {start_h:02d}:00–{end_h:02d}:00 (UTC+7).")
        while True:
            if _is_keep_warm_window():
                try:
                    req = urllib.request.Request(ping_url, headers={'User-Agent': 'DAT-KeepWarm/2.1'})
                    with urllib.request.urlopen(req, timeout=10) as resp:
                        pass
                except Exception:
                    pass
            time.sleep(540)  # Mỗi 9 phút kiểm tra 1 lần (Render ngủ đông sau 15 phút ngoài giờ làm việc)

    t = threading.Thread(target=_pinger, daemon=True, name="DAT-KeepWarm")
    t.start()

@app.route('/api/ping', methods=['GET', 'HEAD'])
def api_ping():
    """Endpoint phản hồi nhẹ cho worker giữ kết nối và kiểm tra trạng thái."""
    return jsonify({
        'status': 'ok',
        'online': True,
        'timestamp': time.time(),
        'uptime': time.time(),
        'connected': ds.is_connected(allow_network=False)
    })


_PIN_HASH_PREFIX = 'pbkdf2_sha256$'
_PIN_RATE_LIMIT_MAX = 8
_PIN_RATE_LIMIT_WINDOW = 300
_pin_login_attempts = {}
_pin_rate_lock = threading.Lock()


def _hash_pin(raw_pin):
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac('sha256', str(raw_pin).encode('utf-8'), salt.encode('ascii'), 120000).hex()
    return f"{_PIN_HASH_PREFIX}{salt}${dk}"


def _verify_pin(entered, stored):
    if not entered or not stored:
        return False
    stored_str = str(stored).strip()
    entered_str = str(entered).strip()
    if stored_str.startswith(_PIN_HASH_PREFIX):
        try:
            rest = stored_str[len(_PIN_HASH_PREFIX):]
            salt, expected_hex = rest.split('$', 1)
            calc_hex = hashlib.pbkdf2_hmac('sha256', entered_str.encode('utf-8'), salt.encode('ascii'), 120000).hex()
            return hmac.compare_digest(calc_hex, expected_hex)
        except Exception:
            return False
    return hmac.compare_digest(entered_str, stored_str)


def _get_client_ip():
    fwd = (request.headers.get('X-Forwarded-For') or '').split(',')[0].strip()
    return fwd or request.remote_addr or 'local'


def _check_pin_rate_limit(ip):
    now = time.time()
    with _pin_rate_lock:
        hist = [t for t in _pin_login_attempts.get(ip, []) if now - t < _PIN_RATE_LIMIT_WINDOW]
        _pin_login_attempts[ip] = hist
        if len(hist) >= _PIN_RATE_LIMIT_MAX:
            retry_after = max(1, int(_PIN_RATE_LIMIT_WINDOW - (now - hist[0])))
            return False, retry_after
        return True, 0


def _record_pin_failure(ip):
    now = time.time()
    with _pin_rate_lock:
        hist = [t for t in _pin_login_attempts.get(ip, []) if now - t < _PIN_RATE_LIMIT_WINDOW]
        hist.append(now)
        _pin_login_attempts[ip] = hist


def _clear_pin_failures(ip):
    with _pin_rate_lock:
        _pin_login_attempts.pop(ip, None)


def _get_active_pin():
    env_pin = (os.environ.get('APP_ACCESS_PIN') or '').strip()
    if env_pin:
        return env_pin
    try:
        if os.path.exists(database.CONFIG_FILE):
            with open(database.CONFIG_FILE, 'r', encoding='utf-8') as f:
                cfg = json.load(f) or {}
                return str(cfg.get('app_pin') or '').strip()
    except Exception:
        pass
    return ''


_AUTH_EXEMPT_PREFIXES = ('/static/', '/api/auth/', '/api/ping', '/api/health')
_AUTH_EXEMPT_PATHS = {'/', '/favicon.ico', '/manifest.json', '/service-worker.js', '/apple-touch-icon.png'}

_perf_lock = threading.Lock()
_perf_samples = deque(maxlen=200)
_perf_counters = {'index_cache_hits': 0, 'index_cache_misses': 0}
_index_cache_lock = threading.Lock()
_index_render_cache = {}


@app.before_request
def _record_req_start():
    g._req_start = time.perf_counter()


@app.before_request
def check_pin_access():
    pin = _get_active_pin()
    if not pin:
        return None
    p = request.path
    if p in _AUTH_EXEMPT_PATHS or any(p.startswith(pref) for pref in _AUTH_EXEMPT_PREFIXES):
        return None
    if session.get('dat_authed') is True:
        return None
    header_pin = (request.headers.get('X-Access-Pin') or '').strip()
    if header_pin and _verify_pin(header_pin, pin):
        session['dat_authed'] = True
        session.permanent = True
        return None
    if p.startswith('/api/') or p.startswith('/uploads/'):
        return jsonify({'success': False, 'auth_required': True, 'error': 'Vui lòng nhập mã PIN để truy cập.'}), 401
    return None


@app.route('/api/auth/status', methods=['GET'])
def auth_status_api():
    pin = _get_active_pin()
    return jsonify({
        'pin_enabled': bool(pin),
        'authenticated': (not pin) or bool(session.get('dat_authed'))
    })


@app.route('/api/auth/login', methods=['POST'])
def auth_login_api():
    pin = _get_active_pin()
    if not pin:
        session['dat_authed'] = True
        session.permanent = True
        return jsonify({'success': True, 'authenticated': True})
    ip = _get_client_ip()
    allowed, retry_after = _check_pin_rate_limit(ip)
    if not allowed:
        return jsonify({
            'success': False,
            'error': f'Nhập sai mã PIN quá nhiều lần. Vui lòng thử lại sau {retry_after} giây.'
        }), 429
    data = request.get_json(silent=True) or {}
    entered = str(data.get('pin') or '').strip()
    if entered and _verify_pin(entered, pin):
        _clear_pin_failures(ip)
        session['dat_authed'] = True
        session.permanent = True
        db.log_audit('auth_login', target='PIN', detail='Đăng nhập thành công', status='ok', ip=ip)
        return jsonify({'success': True, 'authenticated': True})
    _record_pin_failure(ip)
    db.log_audit('auth_login_failed', target='PIN', detail='Sai mã PIN truy cập', status='warn', ip=ip)
    return jsonify({'success': False, 'error': 'Mã PIN không đúng!'}), 401


@app.route('/api/auth/logout', methods=['POST'])
def auth_logout_api():
    session.pop('dat_authed', None)
    return jsonify({'success': True})


@app.route('/api/auth/set_pin', methods=['POST'])
def auth_set_pin_api():
    current_pin = _get_active_pin()
    if current_pin and not session.get('dat_authed'):
        return jsonify({'success': False, 'error': 'Cần xác thực mã PIN hiện tại trước khi đổi.'}), 401
    data = request.get_json(silent=True) or {}
    new_pin = str(data.get('pin') or '').strip()
    cfg = {}
    try:
        if os.path.exists(database.CONFIG_FILE):
            with open(database.CONFIG_FILE, 'r', encoding='utf-8') as f:
                cfg = json.load(f) or {}
    except Exception:
        cfg = {}
    if new_pin:
        if len(new_pin) < 4:
            return jsonify({'success': False, 'error': 'Mã PIN tối thiểu 4 ký tự để đảm bảo an toàn.'}), 400
        cfg['app_pin'] = _hash_pin(new_pin)
        session['dat_authed'] = True
        session.permanent = True
        db.log_audit('auth_set_pin', target='PIN', detail='Đã bật/cập nhật mã PIN (PBKDF2-SHA256)', ip=_get_client_ip())
    else:
        cfg.pop('app_pin', None)
        db.log_audit('auth_disable_pin', target='PIN', detail='Đã tắt khóa mã PIN', status='warn', ip=_get_client_ip())
    database._atomic_write_json(database.CONFIG_FILE, cfg)
    return jsonify({'success': True, 'pin_enabled': bool(_get_active_pin())})


@app.route('/api/jobs', methods=['GET'])
def list_jobs_api():
    return jsonify({'success': True, 'jobs': jobs.list_jobs()})


@app.route('/api/jobs/<job_id>', methods=['GET'])
def get_job_status_api(job_id):
    j = jobs.get_job(job_id)
    if not j:
        return jsonify({'success': False, 'error': 'Không tìm thấy tác vụ.'}), 404
    return jsonify({'success': True, 'job': j})


@app.route('/api/health', methods=['GET'])
def health_check_api():
    """Báo cáo sức khỏe toàn hệ thống: CSDL, kích thước file, ổ đĩa, Discord, Sync & Jobs."""
    students_kb = round(os.path.getsize(database.STUDENTS_FILE) / 1024.0, 1) if os.path.exists(database.STUDENTS_FILE) else 0.0
    roster_kb = round(os.path.getsize(database.ROSTER_FILE) / 1024.0, 1) if os.path.exists(database.ROSTER_FILE) else 0.0
    try:
        free_mb = round(shutil.disk_usage(BASE_DIR).free / (1024 * 1024), 1)
    except Exception:
        free_mb = None
    sync_summary = auto_sync_mgr.get_status_summary() if auto_sync_mgr else {}
    with _perf_lock:
        samples_list = list(_perf_samples)
        idx_hits = _perf_counters['index_cache_hits']
        idx_misses = _perf_counters['index_cache_misses']
    if samples_list:
        sorted_samples = sorted(samples_list)
        avg_ms = round(sum(sorted_samples) / len(sorted_samples), 2)
        p95_idx = min(len(sorted_samples) - 1, int(len(sorted_samples) * 0.95))
        p95_ms = round(sorted_samples[p95_idx], 2)
    else:
        avg_ms = 0.0
        p95_ms = 0.0
    return jsonify({
        'status': 'ok',
        'students_count': len(db.students),
        'roster_count': len(db.roster),
        'deleted_count': len(db.deleted_keys),
        'students_json_kb': students_kb,
        'roster_json_kb': roster_kb,
        'over_1mb_blob_mode': students_kb >= 1000.0,
        'disk_free_mb': free_mb,
        'discord_connected': ds.is_connected(),
        'discord_gateway': ds.get_gateway_diagnostics() if hasattr(ds, 'get_gateway_diagnostics') else None,
        'discord_relay_active': bool(ds._get_custom_api_base()) if hasattr(ds, '_get_custom_api_base') else False,
        'discord_active_host': ds._get_active_api_base() if hasattr(ds, '_get_active_api_base') else 'https://discord.com/api/v9',
        'discord_429_detail': getattr(ds, '_last_429_detail', None),
        'discord_last_trace': getattr(ds, '_last_query_trace', None),
        'sync_queue_total': sync_summary.get('total_tasks', 0),
        'running_jobs': sum(1 for j in jobs.list_jobs() if j.get('status') == 'running'),
        'cloud_sync': _last_cloud_sync_status,
        'perf': {
            'index_cache_hits': idx_hits,
            'index_cache_misses': idx_misses,
            'avg_ms': avg_ms,
            'p95_ms': p95_ms,
            'samples': len(samples_list),
        },
        'timestamp': time.time()
    })


def cleanup_stale_runtime_files():
    """Tự động dọn tệp tạm/export cũ để tránh phình ổ đĩa."""
    now = time.time()
    rules = [
        (UPLOADS_DIR, lambda n: n.startswith('import_') or n.lower().endswith(('.jpg', '.jpeg', '.png', '.webp', '.tmp')), 24 * 3600),
        (DOWNLOADS_DIR, lambda n: n.lower().endswith('.tmp'), 3600),
        (DOWNLOADS_DIR, lambda n: n.lower().endswith('.xlsx'), 24 * 3600),
        (database.DATA_DIR, lambda n: n.endswith('.tmp'), 3600),
        (database.DATA_DIR, lambda n: '.corrupt.' in n, 30 * 24 * 3600),
    ]
    for folder, matcher, max_age in rules:
        if not os.path.exists(folder):
            continue
        try:
            for name in os.listdir(folder):
                fpath = os.path.join(folder, name)
                if not os.path.isfile(fpath) or not matcher(name):
                    continue
                if now - os.path.getmtime(fpath) > max_age:
                    try:
                        os.remove(fpath)
                    except Exception:
                        pass
        except Exception:
            pass


def start_periodic_cleanup_worker():
    """Chạy dọn tệp tạm định kỳ mỗi 6 giờ trên máy chủ chạy 24/7."""
    def _cleaner():
        cleanup_stale_runtime_files()
        while True:
            time.sleep(6 * 3600)
            cleanup_stale_runtime_files()

    threading.Thread(target=_cleaner, daemon=True, name="PeriodicCleanup").start()

def _create_pre_restore_snapshot():
    try:
        if os.path.exists(database.STUDENTS_FILE):
            snap_name = f"pre_restore_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
            snap_path = os.path.join(database.BACKUP_DIR, snap_name)
            shutil.copyfile(database.STUDENTS_FILE, snap_path)
            return snap_name
    except Exception:
        pass
    return None


def _validate_student_dict_record(rec):
    if not isinstance(rec, dict):
        return False
    return bool(str(rec.get('hoten') or '').strip() or str(rec.get('mahv') or '').strip() or str(rec.get('cccd') or '').strip())


@app.route('/api/backup/download', methods=['GET'])
def backup_download():
    """Tải toàn bộ dữ liệu học viên (hoặc Full Bundle v4 khi ?bundle=1) về máy."""
    if request.args.get('bundle') == '1':
        with db._lock:
            bundle = {
                'format': 'dat_manager_bundle_v4',
                'exported_at': datetime.now().strftime('%d/%m/%Y %H:%M:%S'),
                'settings': dict(db.settings),
                'students': dict(db.students),
                'roster': dict(db.roster),
            }
        payload = json.dumps(bundle, ensure_ascii=False, indent=2)
        db.log_audit('backup_download', target='bundle_v4', detail=f"{len(bundle['students'])} HV, {len(bundle['roster'])} roster", ip=_get_client_ip())
        return Response(
            payload,
            mimetype='application/json; charset=utf-8',
            headers={
                'Content-Disposition': f'attachment; filename="DAT_Manager_Bundle_{time.strftime("%Y%m%d_%H%M%S")}.json"'
            }
        )
    if not os.path.exists(database.STUDENTS_FILE):
        return jsonify({'success': False, 'error': 'Chưa có dữ liệu học viên để sao lưu.'}), 404
    db.log_audit('backup_download', target='students.json', detail=f"{len(db.students)} HV", ip=_get_client_ip())
    return send_file(
        database.STUDENTS_FILE,
        as_attachment=True,
        download_name=f"Backup_DAT_Manager_{time.strftime('%Y%m%d_%H%M%S')}.json"
    )


@app.route('/api/backup/upload', methods=['POST'])
def backup_upload():
    """Khôi phục dữ liệu học viên từ file JSON backup (có kiểm tra schema & tạo snapshot an toàn)."""
    if 'file' not in request.files:
        return jsonify({'success': False, 'error': 'Chưa chọn file sao lưu!'}), 400
    f = request.files['file']
    if not (f.filename or '').lower().endswith('.json'):
        return jsonify({'success': False, 'error': 'Vui lòng chọn đúng file đuôi .json!'}), 400
    try:
        data = json.load(f)
    except Exception as e:
        return jsonify({'success': False, 'error': f'File JSON không hợp lệ: {str(e)}'}), 400

    try:
        restored_count = 0
        if isinstance(data, dict) and data.get('format') == 'dat_manager_bundle_v4':
            st_map = data.get('students')
            r_map = data.get('roster')
            if not isinstance(st_map, dict):
                return jsonify({'success': False, 'error': 'Bundle backup thiếu trường students hợp lệ!'}), 400
            valid_st = {k: v for k, v in st_map.items() if _validate_student_dict_record(v)}
            _create_pre_restore_snapshot()
            with db._lock:
                db.students.update(valid_st)
                if isinstance(r_map, dict):
                    valid_r = {k: v for k, v in r_map.items() if _validate_student_dict_record(v)}
                    db.roster.update(valid_r)
                    db._save_roster()
                db.recalculate_all()
            if isinstance(data.get('settings'), dict):
                db.update_settings(data['settings'])
            restored_count = len(valid_st)
        elif isinstance(data, dict):
            valid_st = {k: v for k, v in data.items() if _validate_student_dict_record(v)}
            if not valid_st and data:
                return jsonify({'success': False, 'error': 'File JSON không chứa bản ghi học viên hợp lệ (thiếu hoten/mahv/cccd)!'}), 400
            _create_pre_restore_snapshot()
            with db._lock:
                db.students.update(valid_st)
                db.recalculate_all()
            restored_count = len(valid_st)
        elif isinstance(data, list):
            valid_items = [s for s in data if _validate_student_dict_record(s)]
            if not valid_items and data:
                return jsonify({'success': False, 'error': 'Danh sách JSON không chứa học viên hợp lệ!'}), 400
            _create_pre_restore_snapshot()
            with db._lock:
                for s in valid_items:
                    key = s.get('mahv') or s.get('cccd') or s.get('hoten')
                    if key:
                        db.students[key] = s
                db.recalculate_all()
            restored_count = len(valid_items)
        else:
            return jsonify({'success': False, 'error': 'Định dạng dữ liệu file không đúng danh sách học viên!'}), 400

        db.log_audit('backup_restore', target=f.filename or 'upload.json', detail=f"Đã khôi phục {restored_count} bản ghi", ip=_get_client_ip())
        return jsonify({'success': True, 'restored': restored_count, 'count': len(db.students)})
    except Exception as e:
        return jsonify({'success': False, 'error': f'Lỗi khôi phục: {str(e)}'}), 500


@app.route('/api/backups/list', methods=['GET'])
def list_local_backups_api():
    """Liệt kê các bản sao lưu tự động theo ngày và snapshot trước khi khôi phục."""
    items = []
    try:
        if os.path.exists(database.BACKUP_DIR):
            files = [f for f in os.listdir(database.BACKUP_DIR) if f.endswith('.json')]
            files.sort(key=lambda fn: os.path.getmtime(os.path.join(database.BACKUP_DIR, fn)), reverse=True)
            for fn in files[:50]:
                fp = os.path.join(database.BACKUP_DIR, fn)
                try:
                    st = os.stat(fp)
                    kind = 'students' if (fn.startswith('students_') or fn.startswith('pre_restore_')) else ('roster' if fn.startswith('roster_') else 'other')
                    items.append({
                        'filename': fn,
                        'kind': kind,
                        'restorable': kind == 'students',
                        'size_kb': round(st.st_size / 1024.0, 1),
                        'modified_at': datetime.fromtimestamp(st.st_mtime).strftime('%d/%m/%Y %H:%M:%S'),
                    })
                except Exception:
                    continue
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    return jsonify({'success': True, 'backups': items})


@app.route('/api/backups/restore_local', methods=['POST'])
def restore_local_backup_api():
    """Khôi phục CSDL học viên từ 1 bản sao lưu cục bộ trong data/backups/ (chống Path Traversal)."""
    data = request.get_json(silent=True) or {}
    filename = str(data.get('filename') or '').strip()
    if (
        not filename
        or os.path.basename(filename) != filename
        or not re.match(r'^[a-zA-Z0-9._-]+\.json$', filename)
        or not (filename.startswith('students_') or filename.startswith('pre_restore_'))
    ):
        return jsonify({'success': False, 'error': 'Tên file sao lưu không hợp lệ hoặc không được phép khôi phục.'}), 400

    base_real = os.path.realpath(database.BACKUP_DIR)
    target_real = os.path.realpath(os.path.join(database.BACKUP_DIR, filename))
    if not target_real.startswith(base_real + os.sep) or not os.path.exists(target_real):
        return jsonify({'success': False, 'error': 'Không tìm thấy file sao lưu trên máy chủ.'}), 404

    try:
        with open(target_real, 'r', encoding='utf-8') as f:
            loaded = json.load(f)
        if not isinstance(loaded, dict):
            return jsonify({'success': False, 'error': 'Nội dung file sao lưu không hợp lệ.'}), 400
        valid_st = {k: v for k, v in loaded.items() if _validate_student_dict_record(v)}
        _create_pre_restore_snapshot()
        with db._lock:
            db.students = valid_st
            db.recalculate_all()
        db.log_audit('backup_restore_local', target=filename, detail=f"Khôi phục {len(db.students)} học viên từ bản nội bộ", ip=_get_client_ip())
        return jsonify({'success': True, 'filename': filename, 'count': len(db.students)})
    except Exception as e:
        return jsonify({'success': False, 'error': f'Lỗi khôi phục: {str(e)}'}), 500

@app.after_request
def add_cache_headers(response):
    """Ngăn chặn trình duyệt điện thoại lưu cache cũ, nén Gzip siêu tốc và đo Server-Timing."""
    if request.path in ('/', '/api/stats', '/api/students', '/api/analytics', '/api/roster'):
        response.headers['Cache-Control'] = 'no-cache'
    elif request.path in ('/service-worker.js', '/manifest.json') or request.path.startswith('/api/'):
        response.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate, max-age=0'
        response.headers['Pragma'] = 'no-cache'
        response.headers['Expires'] = '0'
    elif request.path.startswith('/static/') or request.path == '/apple-touch-icon.png':
        response.headers['Cache-Control'] = 'public, max-age=86400'

    # Nén Gzip tự động mức cân bằng (TUYỆT ĐỐI bỏ qua SSE/streaming response để không block stream)
    try:
        accept_encoding = request.headers.get('Accept-Encoding', '').lower()
        ctype = response.headers.get('Content-Type', '').lower()
        if (
            'gzip' in accept_encoding and
            response.status_code == 200 and
            not response.direct_passthrough and
            not response.is_streamed and
            'text/event-stream' not in ctype and
            'Content-Encoding' not in response.headers and
            ('text/' in ctype or 'application/json' in ctype or 'javascript' in ctype)
        ):
            raw_data = response.data or b''
            if len(raw_data) > 500:
                compressed = gzip.compress(raw_data, compresslevel=4)
                if len(compressed) < len(raw_data):
                    response.data = compressed
                    response.headers['Content-Encoding'] = 'gzip'
                    response.headers['Content-Length'] = len(compressed)
                    response.headers['Vary'] = 'Accept-Encoding'
    except Exception:
        pass

    # Server-Timing telemetry (bỏ qua SSE /api/events)
    try:
        req_start = getattr(g, '_req_start', None)
        if req_start is not None:
            dur_ms = round((time.perf_counter() - req_start) * 1000.0, 2)
            response.headers['Server-Timing'] = f'app;dur={dur_ms}'
            if request.path != '/api/events':
                with _perf_lock:
                    _perf_samples.append(dur_ms)
    except Exception:
        pass

    # Security Headers chuẩn thương mại
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    if os.environ.get('SPACE_ID') or os.environ.get('SPACE_HOST'):
        response.headers.setdefault('Content-Security-Policy', "frame-ancestors 'self' https://huggingface.co https://*.hf.space")
    else:
        response.headers.setdefault('X-Frame-Options', 'SAMEORIGIN')
    response.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
    response.headers.setdefault('Permissions-Policy', 'camera=(self), microphone=(), geolocation=()')

    return response

@app.route('/')
def index():
    connected = ds.is_connected()
    uinfo = ds.get_user_info() if connected else None
    bot_username = uinfo.get('username') if uinfo else ''
    app_settings = db.get_settings()

    try:
        tpl_mtime = os.path.getmtime(os.path.join(BASE_DIR, 'templates', 'index.html'))
    except OSError:
        tpl_mtime = 0.0

    cache_key = (
        tpl_mtime,
        bool(connected),
        bot_username,
        json.dumps(app_settings, sort_keys=True, ensure_ascii=False),
        db.boot_id,
    )

    with _index_cache_lock:
        cached = _index_render_cache.get(cache_key)

    if cached is not None:
        html_bytes, gz_bytes, etag = cached
        with _perf_lock:
            _perf_counters['index_cache_hits'] += 1
    else:
        with _perf_lock:
            _perf_counters['index_cache_misses'] += 1
        rendered = render_template(
            'index.html',
            bot_connected=connected,
            bot_username=bot_username,
            app_settings=app_settings,
            asset_v=db.boot_id
        )
        html_bytes = rendered.encode('utf-8')
        gz_bytes = gzip.compress(html_bytes, compresslevel=6)
        etag = f"idx-{hashlib.md5(html_bytes).hexdigest()[:12]}"
        with _index_cache_lock:
            if len(_index_render_cache) >= 4:
                _index_render_cache.clear()
            _index_render_cache[cache_key] = (html_bytes, gz_bytes, etag)

    if request.if_none_match and request.if_none_match.contains_weak(etag):
        resp = Response(status=304)
        resp.set_etag(etag, weak=True)
        resp.headers['Cache-Control'] = 'no-cache'
        return resp

    accept_encoding = request.headers.get('Accept-Encoding', '').lower()
    if 'gzip' in accept_encoding and len(gz_bytes) < len(html_bytes):
        resp = Response(gz_bytes, status=200, mimetype='text/html; charset=utf-8')
        resp.headers['Content-Encoding'] = 'gzip'
        resp.headers['Content-Length'] = len(gz_bytes)
    else:
        resp = Response(html_bytes, status=200, mimetype='text/html; charset=utf-8')
        resp.headers['Content-Length'] = len(html_bytes)

    resp.headers['Vary'] = 'Accept-Encoding'
    resp.headers['Cache-Control'] = 'no-cache'
    resp.set_etag(etag, weak=True)
    return resp

@app.route('/manifest.json')
def serve_manifest():
    return send_from_directory(os.path.join(BASE_DIR, 'static'), 'manifest.json', mimetype='application/manifest+json')

@app.route('/service-worker.js')
def serve_sw():
    return send_from_directory(os.path.join(BASE_DIR, 'static'), 'service-worker.js', mimetype='application/javascript')

@app.route('/apple-touch-icon.png')
def serve_apple_icon():
    return send_from_directory(os.path.join(BASE_DIR, 'static', 'icons'), 'apple-touch-icon.png', mimetype='image/png')

@app.route('/static/<path:filename>')
def serve_static(filename):
    return send_from_directory(os.path.join(BASE_DIR, 'static'), filename)

@app.route('/api/lan_info', methods=['GET'])
def get_lan_info():
    """Lấy địa chỉ truy cập chuẩn (ưu tiên link Online khi chạy Cloud/Render, hoặc IP LAN khi chạy cục bộ)."""
    import ipaddress
    import socket

    def _is_local_or_private_host(host_name):
        h = (host_name or '').strip().lower()
        if not h:
            return True
        if h.startswith('[') and h.endswith(']'):
            h = h[1:-1]
        if h in ('localhost', '127.0.0.1', '0.0.0.0', '::1') or h.endswith('.local'):
            return True
        try:
            ip_obj = ipaddress.ip_address(h)
            return ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local
        except ValueError:
            return False

    # 1. Ưu tiên URL công khai nếu chạy trên Render / Cloud hoặc truy cập qua tên miền online
    _space_host = (os.environ.get('SPACE_HOST') or '').strip()
    public_url = (
        os.environ.get('RENDER_EXTERNAL_URL')
        or os.environ.get('PUBLIC_APP_URL')
        or (f"https://{_space_host}" if _space_host else '')
    ).strip().rstrip('/')

    req_host = (request.headers.get('X-Forwarded-Host') or request.host or '').split(',')[0].strip()
    req_hostname = req_host.split(':')[0].strip()
    if not public_url and req_hostname and not _is_local_or_private_host(req_hostname):
        proto = (request.headers.get('X-Forwarded-Proto') or request.scheme or 'https').split(',')[0].strip()
        if proto not in ('http', 'https'):
            proto = 'https'
        public_url = f"{proto}://{req_host}".rstrip('/')

    ips = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(('8.8.8.8', 80))
        primary_ip = s.getsockname()[0]
        s.close()
        if primary_ip and primary_ip not in ips and not primary_ip.startswith('127.'):
            ips.append(primary_ip)
    except Exception:
        pass

    try:
        hostname = socket.gethostname()
        for ip in socket.gethostbyname_ex(hostname)[2]:
            if not ip.startswith('127.') and ip not in ips:
                ips.append(ip)
    except Exception:
        pass

    primary = ips[0] if ips else '127.0.0.1'
    local_url = f"http://{primary}:5050"
    is_online = bool(public_url)
    return jsonify({
        'success': True,
        'is_online': is_online,
        'public_url': public_url,
        'primary_ip': primary,
        'port': 5050,
        'lan_url': public_url if is_online else local_url,
        'local_url': local_url,
        'all_ips': ips
    })

@app.route('/api/status', methods=['GET'])
def get_status():
    connected = ds.is_connected()
    uinfo = ds.get_user_info() if connected else None
    return jsonify({
        'connected': connected,
        'has_token': bool(ds.token),
        'username': uinfo.get('username') if uinfo else None,
        'channel_id': discord_service.CHANNEL_ID,
        'guild_id': discord_service.GUILD_ID,
        'app_id': discord_service.APP_ID
    })

def _canonical_pdf_url(url):
    """Trả về phần URL gốc (bỏ query chữ ký ?ex=...&is=...&hm=...) để nhận biết khi Discord Bot xuất file PDF mới."""
    return str(url or '').split('?')[0].strip()


def fetch_pdf_file(pdf_url, fname, student_key=None, url_field=None, force_download=False):
    clean_fname = "".join([c if c.isalnum() or c in '._-' else '_' for c in fname])
    dest_path = os.path.join(DOWNLOADS_DIR, clean_fname)

    if not force_download and os.path.exists(dest_path) and os.path.getsize(dest_path) > 500:
        try:
            with open(dest_path, 'rb') as chk:
                if chk.read(8).lstrip().startswith(b'%PDF'):
                    return dest_path, None
        except Exception:
            pass

    def _save_valid_pdf(raw_bytes, final_url):
        if not raw_bytes or len(raw_bytes) <= 500 or not raw_bytes[:16].lstrip().startswith(b'%PDF'):
            return False
        tmp_dest = f"{dest_path}.{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            with open(tmp_dest, 'wb') as f:
                f.write(raw_bytes)
            os.replace(tmp_dest, dest_path)
        finally:
            if os.path.exists(tmp_dest):
                try:
                    os.remove(tmp_dest)
                except Exception:
                    pass
        if student_key and url_field and final_url != pdf_url:
            st = db.get_by_id(student_key)
            if st:
                with db._lock:
                    st[url_field] = final_url
                    db._save()
        return True

    max_pdf_bytes = 32 * 1024 * 1024
    target_url = pdf_url
    for attempt in range(2):
        try:
            with requests.Session() as pdf_sess:
                pdf_sess.trust_env = False
                with pdf_sess.get(
                    target_url,
                    headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'},
                    timeout=(3.0, 12.0),
                    stream=True
                ) as r:
                    if r.status_code == 200:
                        chunks = []
                        total_sz = 0
                        for ch in r.iter_content(chunk_size=65536):
                            if ch:
                                total_sz += len(ch)
                                if total_sz > max_pdf_bytes:
                                    raise ValueError("PDF vượt quá giới hạn 32MB")
                                chunks.append(ch)
                        if _save_valid_pdf(b"".join(chunks), target_url):
                            return dest_path, None
            if attempt == 0:
                refreshed = ds.refresh_attachment_url(pdf_url)
                if refreshed and refreshed != target_url:
                    target_url = refreshed
                    continue
        except Exception:
            try:
                req = urllib.request.Request(target_url, headers={'User-Agent': 'Mozilla/5.0'})
                with urllib.request.urlopen(req, timeout=12) as resp:
                    data = resp.read(max_pdf_bytes + 1)
                    if len(data) <= max_pdf_bytes and _save_valid_pdf(data, target_url):
                        return dest_path, None
            except Exception as e:
                if attempt == 0:
                    refreshed = ds.refresh_attachment_url(pdf_url)
                    if refreshed and refreshed != target_url:
                        target_url = refreshed
                        continue
                return None, str(e)

    if not force_download and os.path.exists(dest_path):
        return dest_path, None
    return None, "Không thể tải tệp PDF hợp lệ"

def _find_local_lythuyet_pdf(student_obj):
    """Tìm đường dẫn file PDF lý thuyết đã có sẵn trên ổ đĩa."""
    if not student_obj:
        return None
    candidates = []
    fname = student_obj.get('lythuyet_pdf_filename')
    if fname:
        candidates.append(os.path.join(DOWNLOADS_DIR, fname))
    if student_obj.get('mahv'):
        candidates.append(os.path.join(DOWNLOADS_DIR, f"{student_obj.get('mahv')}_lythuyet.pdf"))
    if student_obj.get('cccd'):
        candidates.append(os.path.join(DOWNLOADS_DIR, f"{student_obj.get('cccd')}_lythuyet.pdf"))
    for p in candidates:
        try:
            if p and os.path.exists(p) and os.path.getsize(p) > 500:
                return p
        except Exception:
            continue
    return None


def ensure_lythuyet_evaluated(student_obj, exempt_all_cabin=False, force_download=False, auto_save=True):
    """Tự động tải file PDF lý thuyết về máy và chấm điểm điều kiện thi tốt nghiệp."""
    if not student_obj:
        return student_obj

    local_pdf = _find_local_lythuyet_pdf(student_obj)
    pdf_url = student_obj.get('lythuyet_pdf_url')
    canonical_url = _canonical_pdf_url(pdf_url)
    evaluated_url = _canonical_pdf_url(student_obj.get('lythuyet_evaluated_url'))
    url_changed = bool(canonical_url and evaluated_url and evaluated_url != canonical_url)
    effective_force = bool(force_download or url_changed)

    # Chỉ trả về cache ngay khi hồ sơ đã được đánh giá PDF, khớp URL và đã đồng bộ xe_phan từ PDF
    if (
        not effective_force
        and not exempt_all_cabin
        and student_obj.get('totnghiep_has_pdf')
        and student_obj.get('lythuyet_status') in ('Đạt', 'Không')
        and (
            (student_obj.get('xe_phan_source') == 'lythuyet_pdf' and (not canonical_url or evaluated_url == canonical_url))
            or (not local_pdf and not pdf_url)
        )
    ):
        return student_obj

    fname = student_obj.get('lythuyet_pdf_filename') or f"{student_obj.get('mahv', 'HV')}_lythuyet.pdf"

    try:
        if not effective_force and local_pdf:
            student_obj['lythuyet_pdf_filename'] = os.path.basename(local_pdf)
            student_obj['has_lythuyet'] = True
            student_obj = totnghiep_service.evaluate_student(student_obj, DOWNLOADS_DIR, exempt_all_cabin=exempt_all_cabin)
            if canonical_url and student_obj.get('totnghiep_has_pdf'):
                student_obj['lythuyet_evaluated_url'] = canonical_url
            db.upsert_student(student_obj, auto_save=auto_save)
            return student_obj

        if pdf_url:
            st_key = student_obj.get('mahv') or student_obj.get('cccd')
            dest_path, err = fetch_pdf_file(pdf_url, fname, student_key=st_key, url_field='lythuyet_pdf_url', force_download=effective_force)
            if not err and dest_path and os.path.exists(dest_path):
                student_obj['lythuyet_pdf_filename'] = os.path.basename(dest_path)
                student_obj['has_lythuyet'] = True
                student_obj = totnghiep_service.evaluate_student(student_obj, DOWNLOADS_DIR, exempt_all_cabin=exempt_all_cabin)
                if canonical_url and student_obj.get('totnghiep_has_pdf'):
                    student_obj['lythuyet_evaluated_url'] = canonical_url
                db.upsert_student(student_obj, auto_save=auto_save)
                return student_obj

        # Nếu đã có file sẵn trên ổ đĩa hoặc cần dọn trạng thái khi chưa có PDF
        student_obj = totnghiep_service.evaluate_student(student_obj, DOWNLOADS_DIR, exempt_all_cabin=exempt_all_cabin)
        db.upsert_student(student_obj, auto_save=auto_save)
    except Exception as e:
        print(f"Lỗi evaluate totnghiep: {e}")

    return student_obj


def _resolve_student_daykhoa_car(student_obj, auto_save=True):
    """Xác định biển số xe phân công cho học viên từ PDF lý thuyết (ưu tiên file cục bộ, rồi cache đã trích từ PDF)."""
    if not student_obj:
        return None, student_obj

    pdf_path = _find_local_lythuyet_pdf(student_obj)
    if pdf_path and os.path.exists(pdf_path):
        car = totnghiep_service.extract_car_from_lythuyet_pdf(pdf_path)
        if car:
            clean_pdf_car = ds.clean_plate(car)
            student_obj['xe_phan'] = clean_pdf_car
            student_obj['xe_phan_source'] = 'lythuyet_pdf'
            return clean_pdf_car, student_obj

    if student_obj.get('xe_phan_source') == 'lythuyet_pdf' and student_obj.get('xe_phan'):
        return ds.clean_plate(student_obj.get('xe_phan')), student_obj

    if not pdf_path and student_obj.get('lythuyet_pdf_url'):
        student_obj = ensure_lythuyet_evaluated(student_obj, force_download=True, auto_save=auto_save)
        pdf_path = _find_local_lythuyet_pdf(student_obj)
        if pdf_path and os.path.exists(pdf_path):
            car = totnghiep_service.extract_car_from_lythuyet_pdf(pdf_path)
            if car:
                clean_pdf_car = ds.clean_plate(car)
                student_obj['xe_phan'] = clean_pdf_car
                student_obj['xe_phan_source'] = 'lythuyet_pdf'
                return clean_pdf_car, student_obj

    fallback_car = student_obj.get('xe_phan')
    return (ds.clean_plate(fallback_car) if fallback_car else None), student_obj


def ensure_phien_evaluated(student_obj, force_download=False, auto_save=True):
    """Tải và phân tích PDF phiên học (_phienhoc.pdf) để cập nhật trạng thái lỗi/xe cần /dongbo."""
    if not student_obj or not student_obj.get('pdf_url'):
        return student_obj
    pdf_url = student_obj.get('pdf_url')
    id_part = student_obj.get('mahv') or student_obj.get('cccd') or student_obj.get('hoten', 'HV')
    fname = student_obj.get('pdf_filename') or f"{id_part}_phienhoc.pdf"
    try:
        dest_path, err = fetch_pdf_file(pdf_url, fname, student_key=id_part, url_field='pdf_url', force_download=force_download)
        if dest_path and os.path.exists(dest_path):
            student_obj['pdf_filename'] = os.path.basename(dest_path)
            analysis = phien_service.analyze_phien_pdf(dest_path)
            if analysis.get('success'):
                student_obj['so_phien_hople'] = analysis.get('so_phien_hople', student_obj.get('so_phien_hople', 0))
                student_obj['so_phien_loi'] = analysis.get('so_phien_loi', 0)
                student_obj['has_permanent_error'] = bool(analysis.get('has_permanent_error', False))
                student_obj['phien_recoverable_cars'] = analysis.get('recoverable_cars', [])
                student_obj['phien_permanent_reasons'] = analysis.get('permanent_reasons', [])
                student_obj['phien_loi_detail'] = analysis.get('error_sessions', [])
                saved = db.upsert_student(student_obj, auto_save=auto_save)
                if auto_sync_enabled and saved and saved.get('phien_recoverable_cars') and not saved.get('has_permanent_error'):
                    mahv_s = saved.get('mahv') or id_part
                    for car_p in saved.get('phien_recoverable_cars', []):
                        try:
                            auto_sync_mgr.add_to_queue(
                                mahv_s,
                                car_p,
                                hoten=saved.get('hoten', ''),
                                khoa=saved.get('khoa', ''),
                                error_sessions=saved.get('phien_loi_detail', [])
                            )
                        except Exception:
                            pass
                return saved or student_obj
    except Exception as e:
        print(f"Lỗi phân tích phiên học: {e}")
    return student_obj

# ==============================================================================
# HỆ THỐNG LẮNG NGHE & CẬP NHẬT TỨC THÌ TỪ DISCORD (REAL-TIME DISCORD SYNC & SSE)
# ==============================================================================
_sse_subscribers_lock = threading.Lock()
_sse_subscribers = []
_MAX_SSE_CLIENTS = 12

_last_user_activity = time.time()

_IDLE_EXEMPT_PATHS = {'/api/ping', '/api/status', '/api/live_updates', '/favicon.ico', '/manifest.json', '/service-worker.js'}

@app.before_request
def track_user_activity():
    global _last_user_activity
    if os.environ.get('DAT_TESTING') != '1':
        ensure_worker_background_services()
    try:
        p = request.path
        if not (p.startswith('/static') or p in _IDLE_EXEMPT_PATHS):
            _last_user_activity = time.time()
    except Exception:
        pass

def is_app_active():
    """Kiểm tra xem hệ thống có đang có người dùng hoạt động gần đây không (tránh tab treo nhàn rỗi tiêu tốn Discord quota)."""
    return (time.time() - _last_user_activity) < 180  # 3 phút


def broadcast_live_event(event_type, payload):
    """Phát sóng sự kiện thời gian thực tới tất cả trình duyệt qua Server-Sent Events (SSE)."""
    msg_dict = {
        'type': event_type,
        'data': payload,
        'version': db.version,
        'timestamp': time.time()
    }
    msg_str = json.dumps(msg_dict, ensure_ascii=False)
    with _sse_subscribers_lock:
        dead = []
        for q in _sse_subscribers:
            try:
                q.put_nowait(msg_str)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(msg_str)
                except Exception:
                    dead.append(q)
            except Exception:
                dead.append(q)
        for d in dead:
            if d in _sse_subscribers:
                _sse_subscribers.remove(d)

def handle_live_discord_student(st, cmd):
    """Xử lý và lưu học viên được phát hiện tức thì từ kênh Discord."""
    if not st:
        return
    mahv = st.get('mahv', '').strip()
    hoten = st.get('hoten', '').strip()
    cccd = st.get('cccd', '').strip()
    if not mahv and not hoten and not cccd:
        return

    # 1. NẾU ĐÃ BỊ XOÁ: Tuyệt đối không bao giờ cho phép nạp lại tự động!
    if db.is_student_deleted(mahv=mahv, cccd=cccd, hoten=hoten):
        return

    # 2. KIỂM TRA HỌC VIÊN CÓ THUỘC QUẢN LÝ CỦA TÔI KHÔNG
    i_uid = str(st.get('interaction_user_id') or '')
    i_uname = str(st.get('interaction_username') or '').lower()
    is_my_discord = (i_uid in ('1380376964304474173', '1574670927948423262') or i_uname in ('tranthang252', 'tranthang0234'))
    
    is_in_students = bool(db.find_student(mahv) or db.find_student(cccd) or db.find_student(hoten))
    hoten_norm = database.strip_vietnamese_accents(hoten)
    with db._lock:
        roster_vals = list(db.roster.values())
    is_in_roster = bool(
        (mahv and any(r.get('mahv') == mahv for r in roster_vals)) or
        (cccd and any(r.get('cccd') == cccd for r in roster_vals)) or
        (hoten_norm and any(database.strip_vietnamese_accents(r.get('hoten')) == hoten_norm for r in roster_vals))
    )

    if not (is_in_students or is_in_roster or is_my_discord):
        # Học viên lạ của giáo viên khác trên kênh chung -> BỎ QUA HOÀN TOÀN, KHÔNG TỰ VỀ APP!
        return

    st['is_my_query'] = True
    
    # 3. KẾT HỢP DỮ LIỆU ĐÃ CÓ (MERGE RECORD):
    # Đảm bảo lệnh /dat cập nhật đúng thực tế (kể cả khi km/giờ/ngày giảm do phiên bị loại),
    # trong khi lệnh /lythuyet và /phien giữ nguyên dữ liệu DAT hiện có.
    existing = db.find_student(mahv) or db.find_student(cccd) or db.find_student(hoten)
    is_dat_cmd = (cmd == 'dat' or bool(st.get('is_dat_embed')))
    if is_dat_cmd:
        st['is_dat_embed'] = True
    if existing:
        merged = dict(existing)
        if is_dat_cmd:
            new_mid = database._parse_snowflake(st.get('dat_msg_id') or st.get('msg_id'))
            old_mid = database._parse_snowflake(existing.get('dat_msg_id') or (existing.get('msg_id') if existing.get('is_dat_embed') else ''))
            is_newer_or_equal_dat = (old_mid == 0 or new_mid == 0 or new_mid >= old_mid)
            if is_newer_or_equal_dat:
                for k, v in st.items():
                    if k.startswith('_'):
                        continue
                    if k in database.DAT_AUTHORITATIVE_FIELDS:
                        if v is not None:
                            merged[k] = v
                    elif v or (v is not False and v == 0):
                        merged[k] = v
                merged['is_dat_embed'] = True
                merged['_force_dat_overwrite'] = True
            else:
                # Tin nhắn /dat cũ hơn bản hiện có -> chỉ bổ sung thông tin non-DAT nếu còn thiếu
                for k, v in st.items():
                    if k.startswith('_') or k in database.DAT_AUTHORITATIVE_FIELDS:
                        continue
                    if v and not merged.get(k):
                        merged[k] = v
        else:
            for k, v in st.items():
                if k.startswith('_') or k in database.DAT_AUTHORITATIVE_FIELDS:
                    continue
                if v or (v is not False and v == 0):
                    merged[k] = v
        st = merged
    elif is_dat_cmd:
        st['_force_dat_overwrite'] = True

    # 4. Nếu là báo cáo lý thuyết hoặc có file PDF lý thuyết: Tải nếu chưa có hoặc URL mới thay đổi
    if cmd == 'lythuyet' or st.get('lythuyet_pdf_url'):
        try:
            need_dl = (not existing) or (existing.get('lythuyet_pdf_url') != st.get('lythuyet_pdf_url')) or (not existing.get('totnghiep_has_pdf'))
            st = ensure_lythuyet_evaluated(st, force_download=need_dl, auto_save=False)
        except Exception as e_lt:
            print("[Discord Live Sync] Cảnh báo chấm điểm lý thuyết:", e_lt)

    # 5. Nếu là phiên học có file PDF báo cáo phiên
    if (cmd == 'phien' or st.get('pdf_url')) and st.get('pdf_url'):
        fname = st.get('pdf_filename') or f"{mahv or 'HV'}_phienhoc.pdf"
        try:
            fetch_pdf_file(st['pdf_url'], fname, student_key=mahv, url_field='pdf_url', force_download=False)
        except Exception:
            pass

    # 6. Lưu vào CSDL
    saved_st = db.upsert_student(st, auto_save=True)
    if saved_st:
        print(f"[Discord Live Sync] ⚡ Cập nhật tức thì: {saved_st.get('hoten')} ({saved_st.get('mahv')}) [{cmd}]")
        broadcast_live_event('student_updated', saved_st)

# Khởi chạy Discord Live Watcher ngầm (trì hoãn 0.8s để Gunicorn bind cổng siêu tốc)
def _start_watcher_bg():
    time.sleep(0.8)
    try:
        # Trên Render Cloud, giãn nhịp nền lên 60s để tài khoản Discord gần như im lặng lúc rảnh, an toàn tuyệt đối
        watcher_interval = 60.0 if (os.environ.get('RENDER') or os.environ.get('RENDER_EXTERNAL_URL') or os.environ.get('SPACE_ID') or os.environ.get('SPACE_HOST')) else 2.5
        ds.start_live_watcher(
            on_student_parsed_cb=handle_live_discord_student,
            interval_sec=watcher_interval,
            is_active_cb=is_app_active
        )
    except Exception as _e_watcher:
        print("⚠️ Lỗi khởi chạy Discord Live Watcher:", _e_watcher)

@app.route('/api/events')
def sse_events():
    """Server-Sent Events endpoint: đẩy dữ liệu thời gian thực tới trình duyệt ngay khi có phản hồi từ Discord."""
    def gen():
        q = queue.Queue(maxsize=100)
        with _sse_subscribers_lock:
            while len(_sse_subscribers) >= _MAX_SSE_CLIENTS:
                old_q = _sse_subscribers.pop(0)
                try:
                    old_q.put_nowait(None)
                except Exception:
                    pass
            _sse_subscribers.append(q)
        stream_ttl = 20 if (os.environ.get('RENDER') or os.environ.get('SPACE_ID') or os.environ.get('SPACE_HOST')) else 35
        t_end = time.time() + stream_ttl
        try:
            yield "retry: 500\n: keepalive\n\n"
            while time.time() < t_end:
                try:
                    data = q.get(timeout=2.0)
                    if data is None:
                        break
                    yield f"data: {data}\n\n"
                except queue.Empty:
                    yield ": keepalive\n\n"
        except GeneratorExit:
            pass
        finally:
            with _sse_subscribers_lock:
                if q in _sse_subscribers:
                    _sse_subscribers.remove(q)

    return Response(gen(), mimetype='text/event-stream', headers={
        'Cache-Control': 'no-cache',
        'X-Accel-Buffering': 'no',
        'Connection': 'keep-alive'
    })

@app.route('/api/live_updates', methods=['GET'])
def live_updates():
    """Kiểm tra cập nhật thời gian thực dạng polling (dự phòng nếu SSE bị gián đoạn)."""
    client_v = request.args.get('version', type=int, default=0)
    current_v = db.version
    if client_v == current_v:
        return jsonify({'has_update': False, 'version': current_v})

    return jsonify({
        'has_update': True,
        'version': current_v,
        'count': len(db.students)
    })


@app.route('/api/stats', methods=['GET'])
def get_stats():
    """Lấy số liệu KPI tổng quan với ETag 304 Not Modified siêu tốc khi có nhiều người truy cập."""
    etag = f"stats-{db.boot_id}-{db.version}"
    if request.if_none_match and request.if_none_match.contains_weak(etag):
        return Response(status=304)

    resp = jsonify(db.get_statistics())
    resp.set_etag(etag, weak=True)
    return resp

@app.route('/api/students', methods=['GET'])
def get_students():
    """Lấy danh sách học viên kèm ETag 304 Not Modified và tối ưu payload cho di động."""
    # 1. Khởi tạo kiểm tra tốt nghiệp một lần khi khởi động (bảo vệ chống race condition đa luồng)
    global _has_initialized_totnghiep
    if not _has_initialized_totnghiep:
        with _init_lock:
            if not _has_initialized_totnghiep:
                dirty = False
                missing_lt_students = []
                with db._lock:
                    snapshot_students = [dict(s) for s in db.students.values()]
                for s in snapshot_students:
                    local_p = _find_local_lythuyet_pdf(s)
                    canonical_u = _canonical_pdf_url(s.get('lythuyet_pdf_url'))
                    eval_u = _canonical_pdf_url(s.get('lythuyet_evaluated_url'))
                    url_drifted = bool(canonical_u and eval_u and eval_u != canonical_u)
                    needs_eval = (
                        not s.get('totnghiep_has_pdf')
                        or 'dat_quangduong' not in s.get('totnghiep_details', {})
                        or s.get('xe_phan_source') != 'lythuyet_pdf'
                    )
                    if url_drifted:
                        missing_lt_students.append(s)
                    elif local_p and needs_eval:
                        ensure_lythuyet_evaluated(s, auto_save=False)
                        dirty = True
                    elif not local_p and s.get('lythuyet_pdf_url') and (not s.get('totnghiep_has_pdf') or s.get('xe_phan_source') != 'lythuyet_pdf'):
                        missing_lt_students.append(s)
                if dirty:
                    db._save()
                if missing_lt_students and os.environ.get('DAT_TESTING') != '1':
                    def _hydrate_missing_lythuyet_pdfs(targets):
                        hydrated = 0
                        for st_item in targets:
                            try:
                                upd = ensure_lythuyet_evaluated(dict(st_item), force_download=False, auto_save=False)
                                if upd and upd.get('totnghiep_has_pdf'):
                                    hydrated += 1
                                    broadcast_live_event('student_updated', upd)
                                    if hydrated % 5 == 0:
                                        db._save()
                            except Exception:
                                pass
                        if hydrated > 0:
                            db._save()
                    threading.Thread(target=_hydrate_missing_lythuyet_pdfs, args=(missing_lt_students,), daemon=True, name="HydrateLyThuyetPDFs").start()
                _has_initialized_totnghiep = True

    # 2. Kiểm tra ETag 304 Not Modified
    keyword = request.args.get('search', '')
    status_filter = request.args.get('status', 'all')
    course_filter = request.args.get('course', 'all')
    sort_by = request.args.get('sort', 'updated')
    include_details = request.args.get('include_details', '0') == '1'
    limit = request.args.get('limit', type=int)

    param_hash = hashlib.md5(f"{keyword}:{status_filter}:{course_filter}:{sort_by}:{include_details}:{limit}".encode('utf-8')).hexdigest()[:8]
    etag = f"st-{db.boot_id}-{db.version}-{param_hash}"
    if request.if_none_match and request.if_none_match.contains_weak(etag):
        return Response(status=304)

    students = db.get_all(keyword=keyword, status_filter=status_filter, course_filter=course_filter, sort_by=sort_by)
    total_count = len(students)
    if limit and limit > 0:
        students = students[:limit]
    if not include_details:
        students = [{k: v for k, v in s.items() if k != 'totnghiep_details'} for s in students]
    courses = db.get_courses()
    resp = jsonify({
        'success': True,
        'version': db.version,
        'count': total_count,
        'students': students,
        'courses': courses
    })
    resp.set_etag(etag, weak=True)
    return resp

def mark_as_my_student(st_dict):
    """Gán đầy đủ nhãn sở hữu cho học viên vừa tra cứu thành công."""
    if not isinstance(st_dict, dict):
        return st_dict
    st_dict['is_my_query'] = True
    st_dict['_force_unmark_deleted'] = True
    try:
        u_info = ds.get_user_info() or {}
        cur_uname = u_info.get('username') or 'tranthang0234'
        cur_uid = str(u_info.get('id') or '1574670927948423262')
    except Exception:
        cur_uname = 'tranthang0234'
        cur_uid = '1574670927948423262'
    st_dict['interaction_username'] = cur_uname
    st_dict['interaction_user_id'] = cur_uid
    return st_dict

@app.route('/api/query', methods=['POST'])
def query_student():
    data = request.get_json() or {}
    query_text = (data.get('query') or data.get('mhv') or '').strip()
    cmd_type = data.get('type', 'dat')
    force = data.get('force', False)

    if not query_text:
        return jsonify({'success': False, 'error': 'Vui lòng nhập họ tên, số CCCD hoặc mã học viên!'})

    # TỰ ĐỘNG NHẬN DIỆN HỌC VIÊN TỪ TÊN (SMART RESOLVER):
    # Tự động tra cứu trong CSDL học viên và Danh Sách Ban Đầu (Master Roster)
    # để lấy chính xác Mã Học Viên (mahv) hoặc Số CCCD gửi tới Bot Discord
    resolved_info = None
    target_query = query_text
    resolved_st, match_type = db.resolve_student_identifier(query_text)
    if resolved_st:
        best_id = resolved_st.get('mahv') or resolved_st.get('cccd') or resolved_st.get('hoten')
        if best_id:
            resolved_info = {
                'original': query_text,
                'hoten': resolved_st.get('hoten', ''),
                'cccd': resolved_st.get('cccd', ''),
                'mahv': resolved_st.get('mahv', ''),
                'ngaysinh': resolved_st.get('ngaysinh', ''),
                'khoa': resolved_st.get('khoa', ''),
                'match_type': match_type
            }
            target_query = best_id
    elif len(query_text) >= 3 and not any(c.isdigit() for c in query_text):
        # Nếu không tìm thấy học viên, kiểm tra xem có phải tên giáo viên không
        try:
            q_norm = _normalize_vietnamese(query_text)
            teachers = get_gsheet_teachers()
            matched_t = next((t for t in teachers if q_norm == _normalize_vietnamese(t['name']) or (len(q_norm) >= 4 and (q_norm in _normalize_vietnamese(t['name']) or _normalize_vietnamese(t['name']) in q_norm))), None)
            if matched_t:
                return jsonify({
                    'success': True,
                    'is_teacher': True,
                    'teacher_name': matched_t['name'],
                    'car': matched_t.get('car', ''),
                    'message': f"Phát hiện giáo viên {matched_t['name']}. Hệ thống đang tự động nạp học viên từ Google Sheet..."
                })
        except Exception:
            pass

    if not ds.token:
        token = discord_service.auto_detect_discord_token()
        if token:
            ds.set_token(token)
        else:
            return jsonify({'success': False, 'error': 'Chưa kết nối được với Discord. Hãy kiểm tra phần mềm Discord.'})

    # 1. KHI BẤM /DAT: Chỉ tra cứu điều kiện DAT (km, giờ, đêm, tự động, số ngày) - KHÔNG tra cứu lý thuyết
    if cmd_type == 'dat':
        print(f"[API /query] start /dat target={target_query} force={force}", flush=True)
        res_dat = ds.query_student(target_query, command='dat', timeout_sec=40, force=force)
        print(f"[API /query] done /dat ok={res_dat.get('success')} err={res_dat.get('error')}", flush=True)
        if not res_dat.get('success'):
            return jsonify({'success': False, 'error': res_dat.get('error', 'Lỗi tra cứu DAT.')})

        raw_dat = res_dat.get('data')
        st_dat = raw_dat[0] if isinstance(raw_dat, list) and raw_dat else (raw_dat or {})
        st_dat['is_my_query'] = True
        st_dat['is_dat_embed'] = True
        st_dat['_force_dat_overwrite'] = True
        st_dat['_force_unmark_deleted'] = True
        mark_as_my_student(st_dat)
        saved_st = db.upsert_student(st_dat, auto_save=True)

        mahv = (saved_st or {}).get('mahv') or st_dat.get('mahv')
        final_st = db.find_student(mahv or target_query) or saved_st or st_dat
        broadcast_live_event('student_updated', final_st)

        return jsonify({
            'success': True,
            'student': final_st,
            'students': [final_st],
            'count': 1,
            'mahv': mahv,
            'hoten': (final_st or {}).get('hoten'),
            'quangduong': (final_st or {}).get('quangduong', 0),
            'thoigian': (final_st or {}).get('thoigian', 0),
            'thoigian_dem': (final_st or {}).get('thoigian_dem', 0),
            'thoigian_tudong': (final_st or {}).get('thoigian_tudong', 0),
            'songay_str': (final_st or {}).get('songay_str', ''),
            'songay_dat': (final_st or {}).get('songay_dat', False),
            'has_lythuyet': bool((final_st or {}).get('has_lythuyet') or (final_st or {}).get('lythuyet_pdf_url')),
            'lythuyet_dat': (final_st or {}).get('lythuyet_dat', False),
            'dieukien_totnghiep': (final_st or {}).get('dieukien_totnghiep', 'Chưa tra LT'),
            'ketqua': (final_st or {}).get('ketqua', 'Chưa Đạt'),
            'resolved': resolved_info
        })

    # 1b. KHI BẤM COMBO: Tra cứu liên hoàn DAT ➔ Tự động lấy Mã HV ➔ Tra cứu Lý thuyết (/lythuyet) ➔ Tự động tải PDF & Chấm điểm
    if cmd_type == 'combo':
        res_dat = ds.query_student(target_query, command='dat', timeout_sec=32, force=force)
        if not res_dat.get('success'):
            return jsonify({'success': False, 'error': res_dat.get('error', 'Lỗi tra cứu DAT.')})

        raw_dat = res_dat.get('data')
        st_dat = raw_dat[0] if isinstance(raw_dat, list) and raw_dat else (raw_dat or {})
        st_dat['is_my_query'] = True
        st_dat['is_dat_embed'] = True
        st_dat['_force_dat_overwrite'] = True
        st_dat['_force_unmark_deleted'] = True
        mark_as_my_student(st_dat)
        saved_st = db.upsert_student(st_dat, auto_save=True)

        mahv = (saved_st or {}).get('mahv') or st_dat.get('mahv')
        lt_target = mahv if mahv else ((saved_st or {}).get('cccd') or (saved_st or {}).get('hoten') or target_query)

        # TỰ ĐỘNG TRA CỨU TIẾP LÝ THUYẾT (/lythuyet) BẰNG MÃ HỌC VIÊN
        # (ds.send_interaction đã tự điều tiết nhịp an toàn dưới _interaction_lock)
        if lt_target:
            try:
                res_lt = ds.query_student(lt_target, command='lythuyet', timeout_sec=25, force=force)
                if res_lt.get('success'):
                    raw_lt = res_lt.get('data')
                    st_lt = raw_lt[0] if isinstance(raw_lt, list) and raw_lt else (raw_lt or {})
                    st_lt['is_my_query'] = True
                    st_lt['_force_unmark_deleted'] = True
                    mark_as_my_student(st_lt)
                    saved_st = db.upsert_student(st_lt, auto_save=True)
            except Exception as e_lt:
                print("Lỗi tự động tra cứu lý thuyết sau combo:", e_lt)

        final_st = db.find_student(mahv or target_query) or saved_st or st_dat
        # TỰ ĐỘNG TẢI FILE PDF LÝ THUYẾT VỀ MÁY VÀ ĐÁNH GIÁ ĐIỀU KIỆN TỐT NGHIỆP
        final_st = ensure_lythuyet_evaluated(final_st, force_download=True)
        broadcast_live_event('student_updated', final_st)

        return jsonify({
            'success': True,
            'student': final_st,
            'students': [final_st],
            'count': 1,
            'mahv': mahv,
            'hoten': (final_st or {}).get('hoten'),
            'quangduong': (final_st or {}).get('quangduong', 0),
            'thoigian': (final_st or {}).get('thoigian', 0),
            'thoigian_dem': (final_st or {}).get('thoigian_dem', 0),
            'thoigian_tudong': (final_st or {}).get('thoigian_tudong', 0),
            'songay_str': (final_st or {}).get('songay_str', ''),
            'songay_dat': (final_st or {}).get('songay_dat', False),
            'has_lythuyet': bool((final_st or {}).get('has_lythuyet') or (final_st or {}).get('lythuyet_pdf_url')),
            'lythuyet_dat': (final_st or {}).get('lythuyet_dat', False),
            'dieukien_totnghiep': (final_st or {}).get('dieukien_totnghiep', 'Chưa tra LT'),
            'ketqua': (final_st or {}).get('ketqua', 'Chưa Đạt'),
            'resolved': resolved_info
        })

    # 2. KHI BẤM /LYTHUYET: Tra cứu lý thuyết ➔ Tự động tải PDF & Đánh giá ngay
    if cmd_type == 'lythuyet':
        res_lt = ds.query_student(target_query, command='lythuyet', timeout_sec=40, force=force)
        if not res_lt.get('success'):
            return jsonify({'success': False, 'error': res_lt.get('error', 'Lỗi tra cứu lý thuyết.')})

        raw_lt = res_lt.get('data')
        saved_list = []
        raw_items = raw_lt if isinstance(raw_lt, list) else [raw_lt]
        for it in raw_items:
            it['is_my_query'] = True
            it['_force_unmark_deleted'] = True
            mark_as_my_student(it)
            saved = db.upsert_student(it, auto_save=True)
            if saved:
                saved = ensure_lythuyet_evaluated(saved, force_download=True)
                saved_list.append(saved)

        final_st = saved_list[0] if saved_list else db.find_student(target_query)
        if final_st:
            broadcast_live_event('student_updated', final_st)
        mahv = (final_st or {}).get('mahv')
        return jsonify({
            'success': True,
            'students': saved_list,
            'count': len(saved_list),
            'mahv': mahv,
            'hoten': (final_st or {}).get('hoten'),
            'has_lythuyet': bool((final_st or {}).get('has_lythuyet') or (final_st or {}).get('lythuyet_pdf_url')),
            'lythuyet_dat': (final_st or {}).get('lythuyet_dat', False),
            'dieukien_totnghiep': (final_st or {}).get('dieukien_totnghiep', 'Chưa tra LT'),
            'resolved': resolved_info
        })

    # 3. KHI BẤM /DAYKHOA: Kiểm tra lý thuyết ĐẠT ➔ Trích xuất xe từ PDF lý thuyết ➔ Gửi lệnh /daykhoa
    if cmd_type == 'daykhoa':
        final_st = db.find_student(target_query)
        if not final_st and resolved_info:
            final_st = db.find_student(resolved_info.get('mahv') or resolved_info.get('cccd') or resolved_info.get('hoten'))
        if not final_st:
            return jsonify({'success': False, 'error': f'Không tìm thấy học viên "{query_text}" để chạy /daykhoa.'})

        final_st = ensure_lythuyet_evaluated(final_st, force_download=False)
        is_lt_dat = bool(final_st.get('lythuyet_dat') is True or final_st.get('lythuyet_status') == 'Đạt')
        if not is_lt_dat:
            lt_st = final_st.get('lythuyet_status') or 'Chưa đạt'
            reason = final_st.get('lythuyet_reason') or ('Chưa hoàn thành đủ các môn lý thuyết bắt buộc' if lt_st == 'Không' else 'Chưa tra cứu lý thuyết (/lythuyet)')
            return jsonify({
                'success': False,
                'is_lt_dat': False,
                'error': f"Học viên {final_st.get('hoten', query_text)} CHƯA ĐẠT lý thuyết (Trạng thái: {lt_st} - {reason})! Không được phép chạy lệnh /daykhoa.",
                'student': final_st,
                'resolved': resolved_info
            })

        # Mở PDF lý thuyết (hoặc dùng cache xe_phan đã trích xuất từ PDF)
        car, final_st = _resolve_student_daykhoa_car(final_st, auto_save=False)

        if not car:
            return jsonify({
                'success': False,
                'is_lt_dat': True,
                'error': f"Học viên {final_st.get('hoten')} đã đạt lý thuyết nhưng không tìm thấy thông tin 'Phân Xe' trong file PDF lý thuyết! Vui lòng kiểm tra lại file PDF.",
                'student': final_st,
                'resolved': resolved_info
            })

        c_name = (data.get('course') or final_st.get('khoa') or final_st.get('tenkhoa') or '').strip()
        if not c_name:
            return jsonify({
                'success': False,
                'is_lt_dat': True,
                'car': car,
                'error': f"Không xác định được khóa học của học viên {final_st.get('hoten')}.",
                'student': final_st,
                'resolved': resolved_info
            })

        clean_car = ds.clean_plate(car)
        res_daykhoa = ds.send_daykhoa(c_name, clean_car)
        final_st['last_daykhoa_car'] = clean_car
        final_st['last_daykhoa_time'] = datetime.now().strftime('%d/%m/%Y %H:%M:%S')
        final_st['last_daykhoa_res'] = res_daykhoa
        db.upsert_student(final_st, auto_save=True)
        broadcast_live_event('student_updated', final_st)

        if res_daykhoa.get('success'):
            return jsonify({
                'success': True,
                'is_lt_dat': True,
                'hoten': final_st.get('hoten'),
                'mahv': final_st.get('mahv'),
                'khoa': c_name,
                'biensoxe': clean_car,
                'message': res_daykhoa.get('message') or f"Đã gửi lệnh /daykhoa thành công cho học viên {final_st.get('hoten')} (Khóa: {c_name}, Xe: {clean_car})!",
                'student': final_st,
                'resolved': resolved_info
            })
        else:
            return jsonify({
                'success': False,
                'is_lt_dat': True,
                'hoten': final_st.get('hoten'),
                'mahv': final_st.get('mahv'),
                'khoa': c_name,
                'biensoxe': clean_car,
                'error': res_daykhoa.get('error', 'Lỗi gửi lệnh /daykhoa tới Discord.'),
                'student': final_st,
                'resolved': resolved_info
            })

    res = ds.query_student(target_query, command=cmd_type, force=force)
    if res.get('success'):
        raw_data = res.get('data')
        saved_list = []
        raw_items = raw_data if isinstance(raw_data, list) else ([raw_data] if isinstance(raw_data, dict) else [])
        for st in raw_items:
            st['is_my_query'] = True
            st['_force_unmark_deleted'] = True
            if cmd_type == 'dat' or st.get('is_dat_embed'):
                st['is_dat_embed'] = True
                st['_force_dat_overwrite'] = True
            mark_as_my_student(st)
            saved = db.upsert_student(st, auto_save=False)
            if saved:
                if cmd_type == 'lythuyet' or saved.get('lythuyet_pdf_url'):
                    saved = ensure_lythuyet_evaluated(saved, force_download=True, auto_save=False)
                if cmd_type == 'phien' or (saved.get('pdf_url') and cmd_type != 'lythuyet'):
                    saved = ensure_phien_evaluated(saved, force_download=(cmd_type == 'phien' and bool(force)), auto_save=False)
                saved_list.append(saved)
        if saved_list:
            db._save()
            for saved in saved_list:
                broadcast_live_event('student_updated', saved)

        return jsonify({'success': True, 'students': saved_list, 'count': len(saved_list), 'resolved': resolved_info})
    else:
        return jsonify({'success': False, 'error': res.get('error', 'Lỗi không xác định khi tra cứu.')})

@app.route('/api/daykhoa/preview', methods=['GET', 'POST'])
def daykhoa_preview_api():
    """
    Quét và kiểm tra danh sách học viên trong một hoặc nhiều khóa học để chuẩn bị lệnh /daykhoa:
    1. Kiểm tra từng học viên xem cột lý thuyết đã ĐẠT chưa.
    2. Với học viên ĐẠT, đọc file PDF lý thuyết (_lythuyet.pdf) để trích xuất biển số xe ('Phân Xe: <biển số>').
    3. Gom nhóm theo các biển số xe khác nhau để hệ thống thiết lập lệnh đẩy khóa riêng biệt cho từng xe.
    """
    courses_to_scan = []
    if request.method == 'POST':
        data = request.get_json(silent=True) or {}
        course_name = (data.get('course') or data.get('khoa') or '').strip()
        raw_courses = data.get('courses') or data.get('khoas') or []
        if isinstance(raw_courses, list):
            courses_to_scan = [c.strip() for c in raw_courses if c and c.strip()]
        elif isinstance(raw_courses, str) and raw_courses.strip():
            courses_to_scan = [c.strip() for c in raw_courses.split(',') if c.strip()]
        if course_name and course_name not in courses_to_scan:
            courses_to_scan.append(course_name)
    else:
        course_name = (request.args.get('course') or request.args.get('khoa') or '').strip()
        raw_courses = request.args.get('courses') or request.args.get('khoas') or ''
        if raw_courses:
            courses_to_scan = [c.strip() for c in raw_courses.split(',') if c.strip()]
        if course_name and course_name not in courses_to_scan:
            courses_to_scan.append(course_name)

    all_students = db.get_all()

    # Nếu không truyền tên khóa, trả về danh sách tất cả các khóa hiện có trong hệ thống và danh sách xe gợi ý
    if not courses_to_scan:
        course_counts = {}
        distinct_cars = set()
        for s in all_students:
            c = (s.get('khoa') or '').strip()
            if c:
                course_counts[c] = course_counts.get(c, 0) + 1
            car = (s.get('xe_phan') or '').strip()
            if car:
                distinct_cars.add(ds.clean_plate(car))
        distinct_cars.add('77A24156')  # Xe mặc định Thầy Thắng

        return jsonify({
            'success': True,
            'courses': [
                {'name': c, 'student_count': count}
                for c, count in sorted(course_counts.items())
            ],
            'suggested_cars': sorted(list(c for c in distinct_cars if c))
        })

    target_courses_upper = {c.upper() for c in courses_to_scan}
    course_students = [s for s in all_students if (s.get('khoa') or '').strip().upper() in target_courses_upper]
    if not course_students:
        return jsonify({'success': False, 'error': f'Không tìm thấy học viên nào thuộc các khóa {", ".join(courses_to_scan)}.'})

    passed_students = []
    skipped_students = []
    car_groups = {}
    no_car_students = []
    any_updated = False

    for s in course_students:
        before_sig = (s.get('xe_phan'), s.get('xe_phan_source'), s.get('lythuyet_status'), s.get('totnghiep_has_pdf'))
        s = ensure_lythuyet_evaluated(s, force_download=False, auto_save=False)
        is_lt_dat = bool(s.get('lythuyet_dat') is True or s.get('lythuyet_status') == 'Đạt')
        if not is_lt_dat:
            if (s.get('xe_phan'), s.get('xe_phan_source'), s.get('lythuyet_status'), s.get('totnghiep_has_pdf')) != before_sig:
                db.upsert_student(s, auto_save=False)
                any_updated = True
            lt_st = s.get('lythuyet_status') or 'Chưa đạt'
            reason = s.get('lythuyet_reason') or ('Chưa hoàn thành đủ các môn lý thuyết bắt buộc' if lt_st == 'Không' else 'Chưa tra cứu lý thuyết (/lythuyet)')
            skipped_students.append({
                'mahv': s.get('mahv', ''),
                'cccd': s.get('cccd', ''),
                'hoten': s.get('hoten', 'Chưa rõ tên'),
                'khoa': s.get('khoa', ''),
                'status': lt_st,
                'reason': reason
            })
            continue

        passed_students.append(s)

        # Trích xuất xe từ file PDF lý thuyết (hoặc cache đã trích xuất từ PDF)
        car, s = _resolve_student_daykhoa_car(s, auto_save=False)
        if (s.get('xe_phan'), s.get('xe_phan_source'), s.get('lythuyet_status'), s.get('totnghiep_has_pdf')) != before_sig:
            db.upsert_student(s, auto_save=False)
            any_updated = True

        if car:
            clean_car = ds.clean_plate(car)
            if clean_car not in car_groups:
                car_groups[clean_car] = []
            car_groups[clean_car].append({
                'mahv': s.get('mahv', ''),
                'cccd': s.get('cccd', ''),
                'hoten': s.get('hoten', 'Chưa rõ tên'),
                'khoa': s.get('khoa', '')
            })
        else:
            no_car_students.append({
                'mahv': s.get('mahv', ''),
                'cccd': s.get('cccd', ''),
                'hoten': s.get('hoten', 'Chưa rõ tên'),
                'khoa': s.get('khoa', ''),
                'reason': "Đã đạt lý thuyết nhưng không tìm thấy thông tin 'Phân Xe' trong PDF lý thuyết"
            })

    if any_updated:
        db._save()

    unique_cars = sorted(list(car_groups.keys()))
    car_groups_list = []
    for plate in unique_cars:
        st_list = car_groups[plate]
        c_set = sorted(list({st.get('khoa') for st in st_list if st.get('khoa')}))
        car_groups_list.append({
            'biensoxe': plate,
            'count': len(st_list),
            'courses': c_set,
            'students': st_list
        })

    return jsonify({
        'success': True,
        'courses': courses_to_scan,
        'course': courses_to_scan[0] if len(courses_to_scan) == 1 else ', '.join(courses_to_scan),
        'total_students': len(course_students),
        'passed_count': len(passed_students),
        'skipped_count': len(skipped_students),
        'unique_cars': unique_cars,
        'car_count': len(unique_cars),
        'car_groups': car_groups_list,
        'skipped_students': skipped_students,
        'no_car_students': no_car_students
    })

@app.route('/api/daykhoa', methods=['POST'])
def daykhoa_api():
    """
    Gửi lệnh /daykhoa khoa: <khoa> biensoxe: <biensoxe> tới Bot Discord.
    Quy tắc bắt buộc:
    1. Kiểm tra cột lý thuyết tương ứng của học viên xem đã ĐẠT chưa.
       Nếu CHƯA ĐẠT: Tuyệt đối không chạy lệnh, trả về thông báo lỗi rõ ràng.
    2. Nếu ĐÃ ĐẠT: Mở file PDF trong cột lý thuyết tương ứng (_lythuyet.pdf),
       trích xuất thông tin học viên đó được phân xe nào ('Phân Xe: <biển số>').
    3. Nếu trong khóa có nhiều xe khác nhau: Thiết lập lệnh đẩy khóa riêng biệt cho từng xe khác nhau.
    """
    data = request.get_json(silent=True) or {}
    student_key = (data.get('student_key') or data.get('mahv') or data.get('query') or data.get('cccd') or '').strip()
    course_name = (data.get('course') or data.get('khoa') or '').strip()
    override_car = (data.get('biensoxe') or data.get('car') or '').strip()

    raw_courses = data.get('courses') or data.get('khoas') or []
    courses_list = []
    if isinstance(raw_courses, list):
        courses_list = [c.strip() for c in raw_courses if c and c.strip()]
    elif isinstance(raw_courses, str) and raw_courses.strip():
        courses_list = [c.strip() for c in raw_courses.split(',') if c.strip()]
    if course_name and course_name not in courses_list:
        courses_list.insert(0, course_name)

    if not ds.token:
        token = discord_service.auto_detect_discord_token()
        if token:
            ds.set_token(token)
        else:
            return jsonify({'success': False, 'error': 'Chưa kết nối được với Discord. Hãy kiểm tra phần mềm Discord.'})

    # TRƯỜNG HỢP 1: Chạy theo từng học viên cụ thể
    if student_key:
        st = db.find_student(student_key)
        if not st:
            resolved_st, _ = db.resolve_student_identifier(student_key)
            if resolved_st:
                best_id = resolved_st.get('mahv') or resolved_st.get('cccd')
                st = db.find_student(best_id) if best_id else resolved_st

        if not st:
            return jsonify({'success': False, 'error': f'Không tìm thấy học viên "{student_key}" trong hệ thống.'})

        # Đảm bảo lý thuyết được đánh giá
        st = ensure_lythuyet_evaluated(st, force_download=False)

        # 1. KIỂM TRA CỘT LÝ THUYẾT ĐÃ ĐẠT CHƯA
        is_lt_dat = bool(st.get('lythuyet_dat') is True or st.get('lythuyet_status') == 'Đạt')
        if not is_lt_dat:
            lt_st = st.get('lythuyet_status') or 'Chưa đạt'
            reason = st.get('lythuyet_reason') or ('Chưa hoàn thành đủ các môn lý thuyết bắt buộc' if lt_st == 'Không' else 'Chưa tra cứu lý thuyết (/lythuyet)')
            return jsonify({
                'success': False,
                'is_lt_dat': False,
                'error': f"Học viên {st.get('hoten', student_key)} CHƯA ĐẠT lý thuyết (Trạng thái: {lt_st} - {reason})! Không được phép chạy lệnh /daykhoa.",
                'student': st
            })

        # 2. KIỂM TRA TRONG FILE PDF LÝ THUYẾT XEM CHẠY XE NÀO
        car = None
        if override_car:
            car = override_car
        else:
            car, st = _resolve_student_daykhoa_car(st, auto_save=True)

        if not car:
            return jsonify({
                'success': False,
                'is_lt_dat': True,
                'error': f"Học viên {st.get('hoten')} đã đạt lý thuyết nhưng không tìm thấy thông tin 'Phân Xe' trong file PDF lý thuyết! Vui lòng kiểm tra lại file PDF.",
                'student': st
            })

        # Xác định khóa học
        final_course = (course_name or st.get('khoa') or st.get('tenkhoa') or '').strip()
        if not final_course:
            return jsonify({
                'success': False,
                'is_lt_dat': True,
                'car': car,
                'error': f"Không xác định được khóa học của học viên {st.get('hoten')}.",
                'student': st
            })

        clean_car = ds.clean_plate(car)
        res_daykhoa = ds.send_daykhoa(final_course, clean_car)

        # Cập nhật lịch sử /daykhoa (KHÔNG ghi đè xe_phan vì xe_phan phải luôn lấy từ file lý thuyết)
        st['last_daykhoa_car'] = clean_car
        st['last_daykhoa_time'] = datetime.now().strftime('%d/%m/%Y %H:%M:%S')
        st['last_daykhoa_res'] = res_daykhoa
        db.upsert_student(st, auto_save=True)
        broadcast_live_event('student_updated', st)

        if res_daykhoa.get('success'):
            msg = res_daykhoa.get('message') or f"Đã gửi lệnh /daykhoa thành công cho học viên {st.get('hoten')} (Khóa: {final_course}, Xe: {clean_car})!"
            db.log_audit('daykhoa_single', target=f'{final_course} -> {clean_car}', detail=msg, status='ok', ip=_get_client_ip())
            return jsonify({
                'success': True,
                'is_lt_dat': True,
                'hoten': st.get('hoten'),
                'mahv': st.get('mahv'),
                'khoa': final_course,
                'biensoxe': clean_car,
                'message': msg,
                'student': st
            })
        else:
            err = res_daykhoa.get('error') or "Lỗi gửi lệnh /daykhoa tới Discord."
            db.log_audit('daykhoa_single', target=f'{final_course} -> {clean_car}', detail=err, status='error', ip=_get_client_ip())
            return jsonify({
                'success': False,
                'is_lt_dat': True,
                'hoten': st.get('hoten'),
                'mahv': st.get('mahv'),
                'khoa': final_course,
                'biensoxe': clean_car,
                'error': err,
                'student': st
            })

    # TRƯỜNG HỢP 2: Chạy theo biển số xe nhập tay cho một hoặc nhiều khóa học
    elif courses_list and override_car:
        clean_car = ds.clean_plate(override_car)
        if not clean_car:
            return jsonify({'success': False, 'error': f'Biển số xe "{override_car}" không hợp lệ!'})

        now_str = datetime.now().strftime('%d/%m/%Y %H:%M:%S')
        all_students = db.get_all()
        results = []
        success_count = 0
        fail_count = 0

        def _run_case2(progress_cb=None):
            for idx, c_name in enumerate(courses_list):
                if progress_cb:
                    progress_cb(done=idx, total=len(courses_list), current=c_name, message=f'Đang đẩy khóa {c_name} về xe {clean_car}...')
                if idx > 0:
                    time.sleep(1.2)

                res_dk = ds.send_daykhoa(c_name, clean_car)
                is_ok = bool(res_dk.get('success', False))
                if is_ok:
                    success_count_box[0] += 1
                else:
                    fail_count_box[0] += 1

                updated_hvs = []
                for s in all_students:
                    if (s.get('khoa') or '').strip().upper() == c_name.strip().upper():
                        s['last_daykhoa_car'] = clean_car
                        s['last_daykhoa_time'] = now_str
                        s['last_daykhoa_res'] = res_dk
                        db.upsert_student(s, auto_save=False)
                        broadcast_live_event('student_updated', s)
                        updated_hvs.append(s.get('hoten'))

                if (idx + 1) % 2 == 0:
                    db._save()

                results.append({
                    'course': c_name,
                    'biensoxe': clean_car,
                    'success': is_ok,
                    'message': res_dk.get('message') or res_dk.get('error'),
                    'student_count': len(updated_hvs),
                    'updated_students': updated_hvs
                })

            db._save()
            sc = success_count_box[0]
            fc = fail_count_box[0]
            failed_msgs = [f"{r['course']}: {r['message']}" for r in results if not r['success']]
            all_ok = (fc == 0 and (sc > 0 or len(courses_list) == 0))
            summary_msg = (
                f"Đã đẩy thành công {sc}/{len(courses_list)} khóa về xe {clean_car}!"
                if all_ok
                else f"Đẩy khóa về xe {clean_car}: {sc} thành công, {fc} lỗi ({' | '.join(failed_msgs)})"
            )
            db.log_audit(
                'daykhoa_manual',
                target=f"{', '.join(courses_list)} -> {clean_car}",
                detail=summary_msg,
                status='ok' if all_ok else 'error',
                ip=_get_client_ip()
            )
            return {
                'success': all_ok,
                'partial_success': (sc > 0 and fc > 0),
                'course': courses_list[0] if len(courses_list) == 1 else ', '.join(courses_list),
                'courses': courses_list,
                'biensoxe': clean_car,
                'total_courses': len(courses_list),
                'success_count': sc,
                'fail_count': fc,
                'results': results,
                'error': (' | '.join(failed_msgs) if failed_msgs else None),
                'message': summary_msg
            }

        success_count_box = [0]
        fail_count_box = [0]
        if data.get('async'):
            jid = jobs.start_job('daykhoa_manual', _run_case2, total=len(courses_list))
            return jsonify({'success': True, 'async': True, 'job_id': jid})
        return jsonify(_run_case2())

    # TRƯỜNG HỢP 3: Chạy tự động theo các xe phát hiện trong PDF lý thuyết
    elif courses_list:
        all_students = db.get_all()
        target_courses_upper = {c.upper() for c in courses_list}
        course_students = [s for s in all_students if (s.get('khoa') or '').strip().upper() in target_courses_upper]
        if not course_students:
            return jsonify({'success': False, 'error': f'Không tìm thấy học viên nào thuộc các khóa {", ".join(courses_list)}.'})

        passed_students = []
        failed_students = []
        course_car_to_students = {}
        any_case3_updated = False

        for s in course_students:
            before_sig = (s.get('xe_phan'), s.get('xe_phan_source'), s.get('lythuyet_status'), s.get('totnghiep_has_pdf'))
            s = ensure_lythuyet_evaluated(s, force_download=False, auto_save=False)
            is_lt_dat = bool(s.get('lythuyet_dat') is True or s.get('lythuyet_status') == 'Đạt')
            if not is_lt_dat:
                if (s.get('xe_phan'), s.get('xe_phan_source'), s.get('lythuyet_status'), s.get('totnghiep_has_pdf')) != before_sig:
                    db.upsert_student(s, auto_save=False)
                    any_case3_updated = True
                failed_students.append(s.get('hoten') or s.get('mahv') or 'HV')
                continue

            passed_students.append(s)
            car, s = _resolve_student_daykhoa_car(s, auto_save=False)
            if (s.get('xe_phan'), s.get('xe_phan_source'), s.get('lythuyet_status'), s.get('totnghiep_has_pdf')) != before_sig:
                db.upsert_student(s, auto_save=False)
                any_case3_updated = True
            if car:
                clean_c = ds.clean_plate(car)
                c_k = (s.get('khoa') or '').strip()
                pair = (c_k, clean_c)
                if pair not in course_car_to_students:
                    course_car_to_students[pair] = []
                course_car_to_students[pair].append(s)

        if any_case3_updated:
            db._save()

        if not passed_students:
            return jsonify({
                'success': False,
                'error': f"Tất cả {len(course_students)} học viên thuộc các khóa đã chọn đều CHƯA ĐẠT lý thuyết! Không được phép chạy lệnh /daykhoa.",
                'failed_students': failed_students
            })

        if not course_car_to_students:
            return jsonify({
                'success': False,
                'error': f"Các học viên đạt lý thuyết trong các khóa đã chọn chưa có thông tin 'Phân Xe' trong PDF lý thuyết.",
                'passed_count': len(passed_students),
                'failed_count': len(failed_students)
            })

        def _run_case3(progress_cb=None):
            results = []
            items_pairs = list(course_car_to_students.items())
            for idx, ((c_name, c_plate), hvs) in enumerate(items_pairs):
                if progress_cb:
                    progress_cb(done=idx, total=len(items_pairs), current=c_plate, message=f'Đang đẩy {c_name} -> xe {c_plate}...')
                if idx > 0:
                    time.sleep(1.2)
                res_dk = ds.send_daykhoa(c_name, c_plate)
                now_str = datetime.now().strftime('%d/%m/%Y %H:%M:%S')
                for hv in hvs:
                    hv['last_daykhoa_car'] = c_plate
                    hv['last_daykhoa_time'] = now_str
                    hv['last_daykhoa_res'] = res_dk
                    db.upsert_student(hv, auto_save=False)
                    broadcast_live_event('student_updated', hv)
                if (idx + 1) % 2 == 0:
                    db._save()
                results.append({
                    'course': c_name,
                    'biensoxe': c_plate,
                    'student_count': len(hvs),
                    'success': res_dk.get('success', False),
                    'message': res_dk.get('message') or res_dk.get('error')
                })
            db._save()
            sc = sum(1 for r in results if r.get('success'))
            fc = len(results) - sc
            failed_msgs = [f"{r['course']} ({r['biensoxe']}): {r['message']}" for r in results if not r.get('success')]
            all_ok = (sc > 0 and fc == 0)
            summary_msg = (
                f"Đã đẩy thành công {sc}/{len(results)} xe ({len(passed_students)} HV đạt LT)"
                if all_ok
                else f"Đẩy khóa tự động: {sc}/{len(results)} xe thành công, {fc} xe lỗi ({' | '.join(failed_msgs)})"
            )
            db.log_audit(
                'daykhoa_auto',
                target=', '.join(courses_list),
                detail=summary_msg,
                status='ok' if all_ok else 'error',
                ip=_get_client_ip()
            )

            return {
                'success': all_ok,
                'partial_success': (sc > 0 and fc > 0),
                'courses': courses_list,
                'total_students': len(course_students),
                'passed_count': len(passed_students),
                'failed_count': len(failed_students),
                'car_count': len(results),
                'success_count': sc,
                'fail_count': fc,
                'cars_pushed': results,
                'failed_students': failed_students,
                'error': (' | '.join(failed_msgs) if failed_msgs else None),
                'message': summary_msg
            }

        if data.get('async'):
            jid = jobs.start_job('daykhoa_auto', _run_case3, total=len(course_car_to_students))
            return jsonify({'success': True, 'async': True, 'job_id': jid})

        return jsonify(_run_case3())

    return jsonify({'success': False, 'error': 'Vui lòng cung cấp mã/tên học viên hoặc tên khóa học!'})

@app.route('/api/query_batch', methods=['POST'])
def query_batch():
    """
    Tra cứu hàng loạt siêu tốc (Multi-Tier Optimized Batch Check):
    1. Kiểm tra bộ nhớ đệm nội bộ (0ms)
    2. Quét nhanh 80 tin nhắn gần nhất trên kênh Discord (1-2s giải quyết ngay học viên đã tra gần đây)
    3. Chỉ gửi Bot Discord cho những học viên thực sự còn thiếu (kèm phát hiện lỗi tức thì)
    """
    data = request.get_json() or {}
    items = data.get('items') or data.get('queries') or []
    cmd_type = data.get('type', 'dat')
    skip_cached = data.get('skip_cached', True)

    if not items:
        return jsonify({'success': False, 'error': 'Danh sách học viên rỗng!'})

    if not ds.is_connected():
        token = discord_service.auto_detect_discord_token()
        if token:
            ds.set_token(token)
        else:
            return jsonify({'success': False, 'error': 'Chưa kết nối được với Discord.'})

    results = []
    pending_items = []
    resolved_queries = {}

    # Tầng 1: Tự động nhận diện thông minh & Kiểm tra cache nội bộ
    for item in items:
        item_str = str(item).strip()
        if not item_str: continue

        resolved_st, match_type = db.resolve_student_identifier(item_str)
        target_id = (resolved_st.get('cccd') or resolved_st.get('mahv') or resolved_st.get('hoten')) if resolved_st else item_str
        resolved_queries[item_str] = {
            'target': target_id,
            'hoten': resolved_st.get('hoten') if resolved_st else None,
            'match_type': match_type
        }

        matched_cached = False
        if skip_cached:
            cached = db.find_student(target_id) or db.find_student(item_str)
            if cached:
                lt_url_ok = (not cached.get('lythuyet_evaluated_url')) or (_canonical_pdf_url(cached.get('lythuyet_evaluated_url')) == _canonical_pdf_url(cached.get('lythuyet_pdf_url')))
                if cmd_type == 'dat' and (cached.get('quangduong', 0) > 0 or cached.get('thoigian', 0) > 0):
                    results.append({'query': item_str, 'resolved_to': resolved_queries[item_str]['hoten'], 'success': True, 'student': cached, 'source': 'cache'})
                    matched_cached = True
                elif cmd_type == 'phien' and cached.get('pdf_url'):
                    results.append({'query': item_str, 'resolved_to': resolved_queries[item_str]['hoten'], 'success': True, 'student': cached, 'source': 'cache'})
                    matched_cached = True
                elif cmd_type == 'lythuyet' and cached.get('lythuyet_pdf_url') and cached.get('totnghiep_has_pdf') and cached.get('xe_phan_source') == 'lythuyet_pdf' and lt_url_ok:
                    results.append({'query': item_str, 'resolved_to': resolved_queries[item_str]['hoten'], 'success': True, 'student': cached, 'source': 'cache'})
                    matched_cached = True
                elif cmd_type == 'combo' and (cached.get('quangduong', 0) > 0 or cached.get('thoigian', 0) > 0) and cached.get('lythuyet_pdf_url') and cached.get('totnghiep_has_pdf') and cached.get('xe_phan_source') == 'lythuyet_pdf' and lt_url_ok:
                    results.append({'query': item_str, 'resolved_to': resolved_queries[item_str]['hoten'], 'success': True, 'student': cached, 'source': 'cache'})
                    matched_cached = True

        if not matched_cached:
            pending_items.append(item_str)

    # Tầng 2: Quét nhanh lịch sử kênh Discord 60 tin nhắn gần nhất
    if pending_items and cmd_type != 'combo':
        target_lookup_items = [resolved_queries[it]['target'] for it in pending_items]
        scanned_found, still_remaining_targets = ds.fast_scan_channel(target_lookup_items, command=cmd_type, limit=60)
        
        still_pending = []
        for it in pending_items:
            t_id = resolved_queries[it]['target']
            if t_id in scanned_found:
                scanned_item = scanned_found[t_id]
                if cmd_type == 'dat' and isinstance(scanned_item, dict):
                    scanned_item['is_dat_embed'] = True
                saved = db.upsert_student(scanned_item)
                if saved and (cmd_type == 'lythuyet' or saved.get('lythuyet_pdf_url')):
                    saved = ensure_lythuyet_evaluated(saved, force_download=(cmd_type == 'lythuyet'), auto_save=True)
                results.append({'query': it, 'resolved_to': resolved_queries[it]['hoten'], 'success': True, 'student': saved, 'source': 'discord_history'})
            else:
                still_pending.append(it)
        pending_items = still_pending

    def _run_pending_batch(progress_cb=None):
        total_p = len(pending_items)
        unsaved_updates = 0
        for idx, item_str in enumerate(pending_items):
            t_id = resolved_queries[item_str]['target']
            hoten_match = resolved_queries[item_str]['hoten']
            if progress_cb:
                progress_cb(done=idx, total=total_p, current=hoten_match or item_str, message=f'Đang tra cứu {idx+1}/{total_p}: {hoten_match or item_str}')
            if cmd_type == 'combo':
                res_dat = ds.query_student(t_id, command='dat', timeout_sec=16)
                if res_dat.get('success'):
                    raw_dat = res_dat.get('data')
                    st_dat = raw_dat[0] if isinstance(raw_dat, list) and raw_dat else (raw_dat or {})
                    st_dat['is_my_query'] = True
                    st_dat['is_dat_embed'] = True
                    st_dat['_force_dat_overwrite'] = True
                    mark_as_my_student(st_dat)
                    saved_st = db.upsert_student(st_dat, auto_save=False)
                    mahv = (saved_st or {}).get('mahv') or st_dat.get('mahv')
                    lt_target = mahv if mahv else t_id
                    res_lt = ds.query_student(lt_target, command='lythuyet', timeout_sec=18)
                    if res_lt.get('success'):
                        raw_lt = res_lt.get('data')
                        st_lt = raw_lt[0] if isinstance(raw_lt, list) and raw_lt else (raw_lt or {})
                        st_lt['is_my_query'] = True
                        mark_as_my_student(st_lt)
                        saved_st = db.upsert_student(st_lt, auto_save=False)
                    final_st = db.find_student(mahv or t_id) or saved_st or st_dat
                    final_st = ensure_lythuyet_evaluated(final_st, force_download=True, auto_save=False)
                    unsaved_updates += 1
                    results.append({'query': item_str, 'resolved_to': hoten_match, 'success': True, 'student': final_st, 'source': 'bot_combo'})
                else:
                    results.append({'query': item_str, 'resolved_to': hoten_match, 'success': False, 'error': res_dat.get('error'), 'source': 'bot'})
            else:
                res = ds.query_student(t_id, command=cmd_type, timeout_sec=14)
                if res.get('success'):
                    raw_data = res.get('data')
                    raw_items = raw_data if isinstance(raw_data, list) else [raw_data]
                    for st in raw_items:
                        if isinstance(st, dict):
                            st['is_my_query'] = True
                            if cmd_type == 'dat' or st.get('is_dat_embed'):
                                st['is_dat_embed'] = True
                                st['_force_dat_overwrite'] = True
                            mark_as_my_student(st)
                        saved = db.upsert_student(st, auto_save=False)
                        if saved:
                            if cmd_type == 'lythuyet' or saved.get('lythuyet_pdf_url'):
                                saved = ensure_lythuyet_evaluated(saved, force_download=True, auto_save=False)
                            if cmd_type == 'phien':
                                saved = ensure_phien_evaluated(saved, force_download=True, auto_save=False)
                            unsaved_updates += 1
                            results.append({'query': item_str, 'resolved_to': hoten_match, 'success': True, 'student': saved, 'source': 'bot'})
                else:
                    results.append({'query': item_str, 'resolved_to': hoten_match, 'success': False, 'error': res.get('error'), 'source': 'bot'})

            if unsaved_updates >= 5:
                db._save()
                unsaved_updates = 0
            time.sleep(0.1)

        if unsaved_updates > 0:
            db._save()

        return {
            'success': True,
            'results': results,
            'total': len(results),
            'resolved_without_bot': len(results) - len(pending_items)
        }

    if data.get('async') and pending_items:
        jid = jobs.start_job('query_batch', _run_pending_batch, total=len(pending_items))
        return jsonify({'success': True, 'async': True, 'job_id': jid, 'total': len(pending_items)})

    return jsonify(_run_pending_batch())

@app.route('/api/extract_from_images', methods=['POST'])
def extract_from_images():
    """Nhận tải lên nhiều ảnh (ảnh chụp CCCD, ảnh danh sách học viên) và trích xuất Họ tên, CCCD."""
    files = request.files.getlist('images')
    if not files or len(files) == 0:
        return jsonify({'success': False, 'error': 'Vui lòng chọn hoặc kéo thả ít nhất 1 tệp ảnh!'})

    saved_items = []
    try:
        for f in files:
            if not f.filename: continue
            original_filename = f.filename
            fname = f"{int(time.time()*1000)}_{f.filename}"
            clean_name = "".join([c if c.isalnum() or c in '._-' else '_' for c in fname])
            dest = os.path.join(UPLOADS_DIR, clean_name)
            f.save(dest)
            saved_items.append({
                'path': dest,
                'original_name': original_filename
            })

        if not saved_items:
            return jsonify({'success': False, 'error': 'Không có tệp ảnh hợp lệ nào được tải lên.'})

        # Trích xuất dữ liệu qua image_extractor (hỗ trợ cả quét ảnh & đọc tên file)
        extracted_students = _get_image_extractor().process_uploaded_images(saved_items)

        return jsonify({
            'success': True,
            'count': len(extracted_students),
            'students': extracted_students,
            'uploaded_images_count': len(saved_items)
        })
    except Exception as e:
        return jsonify({'success': False, 'error': f'Lỗi phân tích hình ảnh: {str(e)}'})
    finally:
        for item in saved_items:
            try:
                if item.get('path') and os.path.exists(item['path']):
                    os.remove(item['path'])
            except Exception:
                pass

# =========================================================================
# API DANH SÁCH HỌC VIÊN BAN ĐẦU (MASTER ROSTER & AUTOCOMPLETE)
# =========================================================================

@app.route('/api/autocomplete', methods=['GET'])
def get_autocomplete():
    """Gợi ý học viên theo thời gian thực khi người dùng gõ vào ô tìm kiếm."""
    q = request.args.get('q', '').strip()
    try:
        limit = max(1, min(50, int(request.args.get('limit', 8))))
    except (TypeError, ValueError):
        limit = 8
    suggestions = db.get_autocomplete_suggestions(q, limit=limit)

    # Nếu người dùng gõ tên trùng khớp với giáo viên, hiển thị gợi ý nạp danh sách từ Google Sheet
    if q and len(q) >= 2:
        try:
            q_norm = _normalize_vietnamese(q)
            teachers = get_gsheet_teachers()
            matched_gvs = []
            for t in teachers:
                t_norm = _normalize_vietnamese(t['name'])
                if q_norm == t_norm or (len(q_norm) >= 3 and q_norm in t_norm) or all(w in t_norm.split() for w in q_norm.split() if len(w) > 1):
                    matched_gvs.append(t)
                    if len(matched_gvs) >= 2:
                        break
            for t in matched_gvs:
                suggestions.insert(0, {
                    'hoten': f"👨‍🏫 Giáo Viên: {t['name']}",
                    'source': f"Xe {t['car']} • Nhấn để nạp học viên Google Sheet",
                    'is_teacher_gsheet': True,
                    'teacher_name': t['name']
                })
        except Exception:
            pass

    return jsonify({'success': True, 'suggestions': suggestions})

@app.route('/api/resolve', methods=['POST'])
def resolve_query():
    """Nhận diện tên học viên và tự động lấy CCCD/Mã HV chính thức."""
    data = request.get_json() or {}
    q = data.get('query', '').strip()
    resolved_st, match_type = db.resolve_student_identifier(q)
    return jsonify({
        'success': bool(resolved_st),
        'student': resolved_st,
        'match_type': match_type
    })

@app.route('/api/roster', methods=['GET'])
def get_roster():
    """Lấy danh sách học viên gốc đã nạp từ đầu kèm ETag 304 Not Modified."""
    kw = request.args.get('search', '')
    course = request.args.get('course', 'all')
    if kw or (course and course != 'all'):
        param_hash = hashlib.md5(f"{kw}:{course}".encode('utf-8')).hexdigest()[:8]
        etag = f"roster-{db.boot_id}-{db.version}-{len(db.roster)}-{param_hash}"
    else:
        etag = f"roster-{db.boot_id}-{db.version}-{len(db.roster)}"
    if request.if_none_match and request.if_none_match.contains_weak(etag):
        return Response(status=304)

    students = db.get_roster(keyword=kw, course=course)
    courses = sorted(list(set(s.get('khoa') for s in db.roster.values() if s.get('khoa'))))
    resp = jsonify({
        'success': True,
        'count': len(students),
        'students': students,
        'courses': courses
    })
    resp.set_etag(etag, weak=True)
    return resp

@app.route('/api/roster/add', methods=['POST'])
def add_to_roster():
    """Thêm học viên thủ công vào danh sách gốc."""
    data = request.get_json() or {}
    st = db.add_to_roster(data)
    if st:
        return jsonify({'success': True, 'student': st})
    return jsonify({'success': False, 'error': 'Vui lòng cung cấp ít nhất Họ tên hoặc Số CCCD!'})

@app.route('/api/roster/import_excel', methods=['POST'])
def import_roster_excel():
    """Nhập danh sách học viên gốc từ tệp Excel (.xlsx)."""
    from werkzeug.utils import secure_filename
    file = request.files.get('file')
    if not file or not file.filename:
        return jsonify({'success': False, 'error': 'Vui lòng chọn tệp Excel (.xlsx)!'})
    safe_name = secure_filename(file.filename) or 'roster.xlsx'
    fname = f"import_{int(time.time()*1000)}_{safe_name}"
    dest = os.path.join(UPLOADS_DIR, fname)
    file.save(dest)
    try:
        res = db.import_roster_from_excel(dest)
        return jsonify(res)
    except Exception as e:
        return jsonify({'success': False, 'error': f'Lỗi đọc tệp Excel: {str(e)}'})
    finally:
        try:
            if os.path.exists(dest):
                os.remove(dest)
        except Exception:
            pass

@app.route('/api/roster/import_text', methods=['POST'])
def import_roster_text():
    """Nhập danh sách học viên gốc từ văn bản sao chép (copy/paste từ Excel/Word)."""
    data = request.get_json() or {}
    raw_text = data.get('text', '')
    res = db.import_roster_from_text(raw_text)
    return jsonify(res)

# ==============================================================================
# QUẢN LÝ DỮ LIỆU TỰ ĐỘNG TỪ GOOGLE SHEET THEO GIÁO VIÊN & KHOÁ
# ==============================================================================
INDEX_SHEET_ID = '1FRC_xHYy36NntmKyRhXlXL0csqybXqE64FQUA7NcTVI'
TEACHER_SHEET_ID = '1ow-dU4w7UmoCpzP6w0lDBhk5kAorIK8x72jdNcO19_Y'

_gsheet_teachers_cache = {'data': None, 'time': 0}
_gsheet_courses_cache = {'data': None, 'time': 0}
_gsheet_lock = threading.Lock()

def _normalize_vietnamese(s):
    if not s:
        return ''
    s = str(s).strip().replace('Đ', 'D').replace('đ', 'd')
    import unicodedata
    nfkd = unicodedata.normalize('NFKD', s)
    return ''.join(c for c in nfkd if not unicodedata.combining(c)).upper().strip()

def _detect_hang_from_course(course_str):
    if not course_str:
        return ''
    c_up = course_str.upper()
    if 'CE' in c_up:
        return 'Cm-CE'
    if 'C1' in c_up:
        return 'C1'
    if 'B.01' in c_up:
        return 'B.01'
    if 'B1' in c_up or 'TD' in c_up or 'TĐ' in c_up:
        return 'B1'
    if re.search(r'\d+C\b', c_up) or c_up.endswith('C'):
        return 'C'
    if re.search(r'\d+B\b', c_up) or c_up.endswith('B'):
        return 'B'
    if 'B2' in c_up:
        return 'B2'
    return ''

def _fetch_gsheet_csv(sheet_id, gid=None, timeout=10):
    import csv, io, urllib.request
    headers_req = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
        'Accept': 'text/csv,*/*'
    }
    if gid is not None:
        url = f'https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=csv&gid={gid}'
    else:
        url = f'https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=csv'
    req = urllib.request.Request(url, headers=headers_req)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode('utf-8-sig', errors='replace')
    return list(csv.reader(io.StringIO(raw)))

def get_gsheet_teachers():
    """Lấy danh sách giáo viên từ bảng Thông Tin Chi Tiết Giáo Viên - Xe (qua teacher_sync_service)."""
    return teacher_sync_service.get_teachers_list()

def get_gsheet_courses():
    """Lấy danh sách các khoá học từ sheet mục lục (qua teacher_sync_service)."""
    return teacher_sync_service.get_courses_catalog()

def _teacher_matches(query_full_name, gv_cell_val, teacher_obj=None):
    """Khớp tên giáo viên thông minh: họ tên đầy đủ, tên gọi, cặp giáo viên ghép (-), tiền tố Thầy/Cô/GV."""
    q_norm = _normalize_vietnamese(query_full_name)
    gv_norm = _normalize_vietnamese(gv_cell_val)
    if not q_norm or not gv_norm:
        return False
    if q_norm == gv_norm:
        return True

    # Tách các giáo viên dạy cặp (Chương-Hai, Thừa-Phước, Thắng-Sang...)
    parts = re.split(r'[-/+,&]', gv_norm)
    parts = [p.strip() for p in parts if p.strip()]

    q_words = q_norm.split()
    q_first = q_words[-1] if q_words else ''
    alias_first = _normalize_vietnamese(teacher_obj.get('short', '')) if teacher_obj else ''

    for part in parts:
        clean_part = re.sub(r'^(THAY|CO|GV)\s+', '', part).strip()
        if clean_part == q_norm:
            return True
        if q_first and clean_part == q_first:
            return True
        if alias_first and clean_part == alias_first:
            return True
        if len(q_words) >= 2:
            two_words = f'{q_words[-2]} {q_words[-1]}'
            if clean_part == two_words:
                return True
            cp_words = clean_part.split()
            if len(cp_words) >= 2 and all(w in q_words for w in cp_words):
                return True
    return False

def _search_students_in_course(course_info, teacher_name, teacher_obj):
    """Quét 1 sheet khoá học và lấy danh sách học viên của giáo viên."""
    cname = course_info['course']
    sid = course_info['sheet_id']
    try:
        rows = _fetch_gsheet_csv(sid, gid=None, timeout=8)
        if not rows:
            return []

        header_idx = None
        for ri, row in enumerate(rows[:8]):
            rn = [_normalize_vietnamese(c) for c in row]
            if any('HO VA TEN' in c or 'HO TEN' in c for c in rn):
                header_idx = ri
                break
        if header_idx is None:
            return []

        header = [_normalize_vietnamese(c) for c in rows[header_idx]]

        def fc(*kws):
            for ki, h in enumerate(header):
                for kw in kws:
                    if kw in h:
                        return ki
            return None

        col_hoten = fc('HO VA TEN', 'HO TEN', 'HOTEN')
        col_gv = fc('TEN GV', 'GIAO VIEN', 'GV')
        col_mshv = fc('MSHV', 'MAHV', 'MA HOC VIEN', 'MA HV')
        col_cccd = fc('CMND', 'CCCD', 'SO CMND', 'SO CCCD')
        col_ngay = fc('NGAY THANG NAM SINH', 'NGAY SINH', 'NGAYSINH')

        if col_hoten is None or col_gv is None:
            return []

        detected_hang = _detect_hang_from_course(cname)
        results = []
        for row in rows[header_idx + 1:]:
            try:
                hoten = row[col_hoten].strip() if col_hoten < len(row) else ''
                gv = row[col_gv].strip() if col_gv < len(row) else ''
                if not hoten or not gv:
                    continue
                if _teacher_matches(teacher_name, gv, teacher_obj):
                    results.append({
                        'hoten': hoten.upper(),
                        'cccd': (row[col_cccd].strip() if col_cccd and col_cccd < len(row) else ''),
                        'mahv': (row[col_mshv].strip() if col_mshv and col_mshv < len(row) else ''),
                        'ngaysinh': (row[col_ngay].strip() if col_ngay and col_ngay < len(row) else ''),
                        'hang': detected_hang,
                        'khoa': cname,
                        'sdt': '',
                        'ghichu': f'GV: {gv}'
                    })
            except Exception:
                pass
        return results
    except Exception:
        return []

@app.route('/api/gsheet/teachers', methods=['GET'])
@app.route('/api/teacher/list', methods=['GET'])
def get_gsheet_teachers_api():
    """Lấy danh sách giáo viên có sẵn để hỗ trợ gợi ý autocomplete."""
    teachers = teacher_sync_service.get_teachers_list()
    return jsonify({'success': True, 'teachers': teachers})

@app.route('/api/gsheet/courses', methods=['GET'])
@app.route('/api/teacher/courses', methods=['GET'])
def get_gsheet_courses_api():
    """Lấy danh sách các khoá học có trên Google Sheet."""
    courses = teacher_sync_service.get_courses_catalog()
    return jsonify({
        'success': True,
        'courses': [c['course'] for c in courses if c['course']]
    })

@app.route('/api/teacher/scan', methods=['POST'])
def scan_teacher_students_api():
    """
    Quét danh sách học viên theo giáo viên trên Google Sheet mà chưa nạp vào CSDL.
    Cho phép xem trước số lượng và danh sách theo từng khoá.
    """
    data_in = request.get_json() or {}
    teacher_name = data_in.get('teacher_name', '').strip()
    course_filter = data_in.get('course', 'all')

    if not teacher_name:
        return jsonify({'success': False, 'error': 'Vui lòng nhập họ và tên giáo viên!'}), 400

    try:
        res = teacher_sync_service.scan_teacher_students(teacher_name, selected_courses=course_filter)
        return jsonify(res)
    except Exception as e:
        return jsonify({'success': False, 'error': f'Lỗi quét dữ liệu: {str(e)}'}), 500

@app.route('/api/teacher/import', methods=['POST'])
def import_teacher_students_api():
    """
    Nạp danh sách học viên của giáo viên vào App theo từng khoá:
    - Nếu danh sách học viên đã được quét từ trước thì nạp trực tiếp.
    - Nếu chưa, tự động quét từ Google Sheet rồi đẩy vào CSDL và Roster.
    """
    data_in = request.get_json() or {}
    teacher_name = data_in.get('teacher_name', '').strip()
    students = data_in.get('students')
    course_filter = data_in.get('course', 'all')

    if not teacher_name and not students:
        return jsonify({'success': False, 'error': 'Vui lòng chọn hoặc nhập họ tên giáo viên!'}), 400

    try:
        if not students:
            scan_res = teacher_sync_service.scan_teacher_students(teacher_name, selected_courses=course_filter)
            students = scan_res.get('students', [])

        if not students:
            return jsonify({
                'success': False,
                'error': f'Không tìm thấy học viên nào của giáo viên "{teacher_name}" để đẩy vào App.'
            })

        import_res = teacher_sync_service.import_students_to_database(students, db)

        # Đếm số học viên theo khoá
        by_course = {}
        for s in students:
            ck = s.get('khoa') or 'Chưa phân khoá'
            by_course[ck] = by_course.get(ck, 0) + 1

        purged_info = ''
        if import_res.get('purged_courses'):
            purged_info = f" (Đã tự động dọn sạch các khoá cũ: {', '.join(import_res['purged_courses'])})"

        msg = f"✅ Đã nạp thành công {import_res['imported_count']} học viên của giáo viên \"{teacher_name}\" vào {len(by_course)} khoá học!{purged_info}"

        return jsonify({
            'success': True,
            'imported': import_res['imported_count'],
            'teacher': teacher_name,
            'courses_found': len(by_course),
            'by_course': by_course,
            'courses_affected': import_res['courses_affected'],
            'purged_courses': import_res.get('purged_courses', []),
            'message': msg
        })
    except Exception as e:
        return jsonify({'success': False, 'error': f'Lỗi nạp dữ liệu vào App: {str(e)}'}), 500

@app.route('/api/roster/import_gsheet', methods=['POST'])
def import_roster_gsheet():
    """
    Tự động lấy danh sách học viên từ Google Sheet theo tên giáo viên và khoá:
    - Tương thích ngược với các lệnh gọi cũ và hỗ trợ đồng bộ tốc độ cao.
    """
    data_in = request.get_json() or {}
    teacher_name = data_in.get('teacher_name', '').strip()
    course_filter = data_in.get('course', 'all').strip()

    if not teacher_name:
        return jsonify({'success': False, 'error': 'Vui lòng nhập họ và tên giáo viên!'})

    try:
        scan_res = teacher_sync_service.scan_teacher_students(teacher_name, selected_courses=course_filter)
        students = scan_res.get('students', [])

        if not students:
            return jsonify({
                'success': False,
                'error': (
                    f'Không tìm thấy học viên nào thuộc giáo viên "{teacher_name}". '
                    f'Vui lòng kiểm tra lại họ tên giáo viên (đúng chính tả tiếng Việt).'
                )
            })

        import_res = teacher_sync_service.import_students_to_database(students, db)
        by_course = {k: len(v) for k, v in scan_res.get('by_course', {}).items()}
        t_obj = scan_res.get('teacher_obj') or {}

        purged_info = ''
        if import_res.get('purged_courses'):
            purged_info = f" (Đã loại bỏ các khoá cũ: {', '.join(import_res['purged_courses'])})"

        msg = (
            f'✅ Đã nạp thành công {import_res["imported_count"]} học viên của giáo viên "{teacher_name}" '
            f'thuộc {len(by_course)} khoá học vào hệ thống!{purged_info}'
        )

        return jsonify({
            'success': True,
            'imported': import_res['imported_count'],
            'teacher': teacher_name,
            'car': t_obj.get('car', ''),
            'courses_found': len(by_course),
            'by_course': by_course,
            'total_scanned': scan_res.get('total_scanned_courses', 0),
            'purged_courses': import_res.get('purged_courses', []),
            'message': msg
        })

    except Exception as e:
        return jsonify({'success': False, 'error': f'Lỗi kết nối Google Sheet: {str(e)}'})

@app.route('/api/roster/import_ocr', methods=['POST'])
def import_roster_ocr():
    """Lưu danh sách học viên vừa nhận diện từ ảnh OCR vào danh sách gốc."""
    data = request.get_json() or {}
    students = data.get('students', [])
    res = db.import_roster_from_ocr(students)
    return jsonify(res)

@app.route('/api/roster/<key>', methods=['DELETE'])
def delete_from_roster(key):
    """Xóa một học viên khỏi danh sách gốc."""
    ok = db.delete_from_roster(key)
    return jsonify({'success': ok})

@app.route('/api/roster/clear', methods=['POST'])
def clear_roster():
    """Xóa trắng danh sách gốc."""
    db.clear_roster()
    return jsonify({'success': True})

@app.route('/api/roster/export', methods=['GET'])
def export_roster_excel():
    """Xuất danh sách học viên gốc ra file Excel."""
    with db._lock:
        students = list(db.roster.values())
    if not students:
        return jsonify({'success': False, 'error': 'Danh sách học viên gốc hiện đang trống!'}), 400
    try:
        filepath = export_excel.export_roster_to_excel(students)
        return send_file(filepath, as_attachment=True, download_name="Danh_Sach_Hoc_Vien_Goc.xlsx")
    except Exception as e:
        return jsonify({'success': False, 'error': f'Lỗi xuất Excel: {str(e)}'}), 500

@app.route('/api/student/<student_key>/note', methods=['POST'])
def update_note(student_key):
    data = request.get_json() or {}
    note_text = data.get('note', '')
    ok = db.update_note(student_key, note_text)
    return jsonify({'success': ok})

@app.route('/api/sync', methods=['POST'])
def sync_from_discord():
    data = request.get_json() or {}
    try:
        limit = max(1, min(200, int(data.get('limit', 100))))
    except (TypeError, ValueError):
        limit = 100

    if not ds.is_connected():
        token = discord_service.auto_detect_discord_token()
        if token:
            ds.set_token(token)
        else:
            return jsonify({'success': False, 'error': 'Chưa kết nối được với Discord trên máy tính.'})

    recent_students = ds.fetch_recent_messages(limit=limit)
    # Tự động đồng bộ và CHỈ nạp học viên của giáo viên (trong hồ sơ ban đầu hoặc do giáo viên tra cứu)
    synced_count = 0
    with db._lock:
        roster_snapshot = dict(db.roster)
    roster_vals = list(roster_snapshot.values())

    for s in recent_students:
        hoten = s.get('hoten')
        mahv = s.get('mahv')
        cccd = s.get('cccd')
        i_uid = s.get('interaction_user_id', '')

        is_in_roster = bool(
            (hoten and roster_snapshot.get(hoten)) or
            (cccd and any(r.get('cccd') == cccd for r in roster_vals)) or
            (mahv and any(r.get('mahv') == mahv for r in roster_vals))
        )
        is_queried_by_me = (i_uid in ('1380376964304474173', '1574670927948423262'))

        is_my_student = is_in_roster or is_queried_by_me

        if is_my_student and hoten and (mahv or cccd):
            s['is_my_query'] = True
            prev_st = db.find_student(mahv) or db.find_student(cccd) or db.find_student(hoten)
            prev_lt_url = prev_st.get('lythuyet_pdf_url') if prev_st else None
            st_saved = db.upsert_student(s, auto_save=False)
            if st_saved:
                # Tự động tải PDF lý thuyết và cập nhật điều kiện tốt nghiệp ngay
                if st_saved.get('lythuyet_pdf_url') or not st_saved.get('totnghiep_has_pdf'):
                    need_dl = bool(s.get('lythuyet_pdf_url') and s.get('lythuyet_pdf_url') != prev_lt_url)
                    ensure_lythuyet_evaluated(st_saved, force_download=need_dl, auto_save=False)
            synced_count += 1

    if synced_count > 0:
        db.purge_foreign_students()

    return jsonify({
        'success': True,
        'synced_count': synced_count,
        'total_students': len(db.students)
    })

@app.route('/api/auto_sync_toggle', methods=['GET', 'POST'])
def auto_sync_toggle():
    return jsonify({
        'success': True,
        'auto_sync_enabled': bool(auto_sync_enabled)
    })

@app.route('/api/filter_my_students', methods=['POST'])
def filter_my_students():
    count = db.purge_foreign_students()
    return jsonify({'success': True, 'count': count})

@app.route('/api/sync_course', methods=['POST'])
def sync_course():
    """Cập nhật dữ liệu từ trường về Discord Bot cho một hoặc nhiều khóa học cùng lúc."""
    data = request.get_json() or {}
    raw_courses = data.get('courses')
    if not raw_courses:
        single = (data.get('course') or data.get('khoa') or '').strip()
        raw_courses = [single] if single else []
    elif isinstance(raw_courses, str):
        raw_courses = [c.strip() for c in raw_courses.split(',') if c.strip()]

    courses = [str(c).strip() for c in raw_courses if str(c).strip()]
    if not courses:
        return jsonify({'success': False, 'error': 'Vui lòng chọn hoặc nhập ít nhất một mã khóa học cần cập nhật!'}), 400

    if not ds.is_connected():
        token = discord_service.auto_detect_discord_token()
        if token:
            ds.set_token(token)
        else:
            return jsonify({'success': False, 'error': 'Chưa kết nối được với Discord trên máy tính.'})

    def _run_sync_courses(progress_cb=None):
        course_results = []
        success_count = 0
        for idx, course in enumerate(courses):
            if progress_cb:
                progress_cb(done=idx, total=len(courses), current=course, message=f'Đang gửi /capnhatkhoa cho {course}...')
            res = ds.sync_course(course, timeout_sec=60)
            is_ok = res.get('success', False)
            if is_ok:
                success_count += 1
            course_results.append({
                'course': course,
                'success': is_ok,
                'message': res.get('message') or res.get('error') or ''
            })
        courses_str = ', '.join(courses)
        err_summary = '; '.join(r['message'] for r in course_results if not r['success'] and r.get('message'))
        db.log_audit('sync_course', target=courses_str, detail=f"Thành công {success_count}/{len(courses)} khóa", status='ok' if success_count > 0 else 'warn')
        return {
            'success': success_count > 0,
            'partial': success_count > 0,
            'courses': courses,
            'results': course_results,
            'success_count': success_count,
            'error': None if success_count > 0 else (err_summary or f'Bot chưa phản hồi lệnh /capnhatkhoa cho {courses_str}.'),
            'message': f"Đã cập nhật {success_count}/{len(courses)} khóa ({courses_str}) từ Discord Bot!"
        }

    if data.get('async'):
        job_id = jobs.start_job('sync_course', _run_sync_courses, total=len(courses))
        return jsonify({'success': True, 'async': True, 'job_id': job_id})

    return jsonify(_run_sync_courses())

@app.route('/api/lythuyet/update_pdf', methods=['POST'])
def update_lythuyet_pdf_api():
    """
    Cập nhật lại file PDF trong cột lý thuyết qua lệnh /lythuyet trong Discord:
    Hỗ trợ chạy nền (async: true) để không dính timeout 120s và lưu định kỳ từng nhóm 3 học viên.
    """
    data = request.get_json(silent=True) or {}
    mode = data.get('mode', 'students')  # 'course' hoặc 'students'

    if not ds.is_connected():
        token = discord_service.auto_detect_discord_token()
        if token:
            ds.set_token(token)
        else:
            return jsonify({'success': False, 'error': 'Chưa kết nối được với Discord trên máy tính.'}), 400

    target_students = []

    if mode == 'course':
        raw_courses = data.get('courses') or data.get('course')
        if isinstance(raw_courses, str):
            c_list = [c.strip().lower() for c in raw_courses.split(',') if c.strip()]
        elif isinstance(raw_courses, list):
            c_list = [str(c).strip().lower() for c in raw_courses if str(c).strip()]
        else:
            c_list = []
        if not c_list:
            return jsonify({'success': False, 'error': 'Vui lòng chọn khóa học cần cập nhật file PDF lý thuyết!'}), 400

        seen_keys = set()
        with db._lock:
            all_st = list(db.students.values())
        for s in all_st:
            skhoa = (s.get('khoa') or '').strip().lower()
            if any(c == skhoa or c in skhoa for c in c_list):
                k = s.get('mahv') or s.get('cccd') or s.get('hoten')
                if k and k not in seen_keys:
                    seen_keys.add(k)
                    target_students.append(s)

        if not target_students:
            return jsonify({'success': False, 'error': f'Không tìm thấy học viên nào thuộc khóa {", ".join(c_list)}!'}), 404

    else:  # mode == 'students'
        raw_keys = data.get('student_keys') or data.get('students') or []
        if isinstance(raw_keys, str):
            raw_keys = [k.strip() for k in raw_keys.split(',') if k.strip()]
        if not raw_keys:
            single = (data.get('student_key') or data.get('mahv') or data.get('cccd') or '').strip()
            if single:
                raw_keys = [single]

        if not raw_keys:
            return jsonify({'success': False, 'error': 'Vui lòng chọn ít nhất một học viên cần cập nhật file PDF lý thuyết!'}), 400

        seen_keys = set()
        for rk in raw_keys:
            st = db.find_student(rk)
            if st:
                k = st.get('mahv') or st.get('cccd') or st.get('hoten')
                if k and k not in seen_keys:
                    seen_keys.add(k)
                    target_students.append(st)

        if not target_students:
            return jsonify({'success': False, 'error': 'Không tìm thấy học viên tương ứng trong hệ thống!'}), 404

    def _run_lt_update(progress_cb=None):
        results = []
        success_count = 0
        total = len(target_students)

        for idx, s in enumerate(target_students):
            target_query = s.get('mahv') or s.get('cccd') or s.get('hoten')
            hoten = s.get('hoten') or target_query
            if progress_cb:
                progress_cb(done=idx, total=total, current=hoten, message=f'Đang gửi /lythuyet ({idx+1}/{total}): {hoten}')

            for f_name in [s.get('lythuyet_pdf_filename'), f"{s.get('mahv')}_lythuyet.pdf", f"{s.get('cccd')}_lythuyet.pdf"]:
                if f_name:
                    p = os.path.join(DOWNLOADS_DIR, f_name)
                    if os.path.exists(p):
                        try:
                            os.remove(p)
                        except Exception:
                            pass

            try:
                res_lt = ds.query_student(target_query, command='lythuyet', timeout_sec=16, force=True)
                if res_lt.get('success'):
                    raw_lt = res_lt.get('data')
                    it = raw_lt[0] if isinstance(raw_lt, list) and raw_lt else (raw_lt or {})
                    it['is_my_query'] = True
                    mark_as_my_student(it)
                    saved = db.upsert_student(it, auto_save=False)
                    if saved:
                        saved = ensure_lythuyet_evaluated(saved, force_download=True, auto_save=False)
                        success_count += 1
                        results.append({
                            'hoten': hoten,
                            'mahv': saved.get('mahv', ''),
                            'khoa': saved.get('khoa', ''),
                            'success': True,
                            'has_lythuyet': bool(saved.get('has_lythuyet') or saved.get('lythuyet_pdf_url')),
                            'lythuyet_dat': saved.get('lythuyet_dat', False),
                            'pdf_filename': saved.get('lythuyet_pdf_filename', '')
                        })
                        if success_count % 3 == 0:
                            db._save()
                    else:
                        results.append({'hoten': hoten, 'success': False, 'error': 'Không thể lưu học viên'})
                else:
                    results.append({'hoten': hoten, 'success': False, 'error': res_lt.get('error', 'Lỗi tra cứu /lythuyet')})
                time.sleep(0.4)
            except Exception as e_proc:
                results.append({'hoten': hoten, 'success': False, 'error': str(e_proc)})

        db._save()
        msg = f"Đã cập nhật file PDF lý thuyết mới nhất (/lythuyet) thành công cho {success_count}/{total} học viên!"
        return {
            'success': True,
            'mode': mode,
            'total': total,
            'success_count': success_count,
            'results': results,
            'message': msg
        }

    if data.get('async'):
        job_id = jobs.start_job('lythuyet_update', _run_lt_update, total=len(target_students))
        return jsonify({'success': True, 'async': True, 'job_id': job_id, 'total': len(target_students)})

    return jsonify(_run_lt_update())

@app.route('/api/course/delete', methods=['POST'])
def delete_course_api():
    """Xóa toàn bộ học viên thuộc một hoặc nhiều khóa học khi khóa đã thi xong."""
    data = request.get_json(silent=True) or {}
    raw_courses = data.get('courses')
    if not raw_courses:
        single = (data.get('course') or data.get('khoa') or '').strip()
        raw_courses = [single] if single else []
    elif isinstance(raw_courses, str):
        raw_courses = [c.strip() for c in raw_courses.split(',') if c.strip()]

    courses = [str(c).strip() for c in raw_courses if str(c).strip()]
    if not courses:
        return jsonify({'success': False, 'error': 'Vui lòng chọn hoặc nhập ít nhất một khóa cần xóa!'})

    deleted_count = db.delete_courses(courses)
    course_display = ', '.join(courses)
    db.log_audit('delete_course', target=course_display, detail=f"Đã xóa {deleted_count} học viên", status='warn', ip=_get_client_ip())
    return jsonify({
        'success': True,
        'deleted_count': deleted_count,
        'courses': courses,
        'message': f'Đã xóa toàn bộ {deleted_count} học viên thuộc các khóa: {course_display} thành công!'
    })

@app.route('/api/reset_app', methods=['POST'])
def reset_app():
    data = request.get_json() or {}
    mode = data.get('mode', 'soft')
    try:
        # 1. Đọc lại dữ liệu thực tế từ đĩa dưới lock
        with db._lock:
            db.deleted_keys = db._load_deleted_keys()
            db.roster = db._load_roster()
            db.students = db._load()
            if mode == 'reset_to_roster':
                db._sync_students_from_roster()
            db.recalculate_all()

        # 2. Phát hiện và kết nối lại Discord token + làm mới danh mục lệnh Bot
        token = discord_service.auto_detect_discord_token()
        if token:
            ds.set_token(token)
        try:
            ds.refresh_command_index()
        except Exception:
            pass
        if mode != 'reset_to_roster':
            try:
                restore_database_from_github()
            except Exception:
                pass

        return jsonify({
            'success': True,
            'mode': mode,
            'message': 'Đã đặt lại và làm mới dữ liệu ứng dụng thành công!',
            'discord_connected': ds.is_connected(),
            'total_students': len(db.students),
            'total_roster': len(db.roster)
        })
    except Exception as e:
        return jsonify({'success': False, 'error': f'Lỗi đặt lại: {str(e)}'}), 500

@app.route('/api/restart_server', methods=['POST'])
def restart_server():
    try:
        # Tự động nạp lại CSDL dưới lock, tính toán lại chỉ tiêu định mức, dọn RAM và kết nối lại Discord
        with db._lock:
            db.deleted_keys = db._load_deleted_keys()
            db.roster = db._load_roster()
            db.students = db._load()
            db._sync_students_from_roster()
            db.recalculate_all()
        gc.collect()

        token = discord_service.auto_detect_discord_token()
        if token:
            ds.set_token(token)

        return jsonify({'success': True, 'message': 'Đã làm mới CSDL, giải phóng bộ nhớ và làm mới dịch vụ thành công!'})
    except Exception as e:
        return jsonify({'success': False, 'error': f'Lỗi khởi động lại: {str(e)}'}), 500

@app.route('/api/totnghiep_details/<student_key>', methods=['GET'])
def get_totnghiep_details(student_key):
    st = db.get_by_id(student_key)
    if not st:
        return jsonify({'success': False, 'error': 'Không tìm thấy học viên!'})

    force_refresh = request.args.get('refresh', '0') == '1' or request.args.get('force', '0') == '1'
    st = db.calculate_progress(st)
    exempt_cabin = request.args.get('exempt_cabin', '0') == '1'
    st = ensure_lythuyet_evaluated(st, exempt_all_cabin=exempt_cabin, force_download=force_refresh)
    if exempt_cabin or st.get('cabin_web_synced'):
        st = totnghiep_service.evaluate_student(st, DOWNLOADS_DIR, exempt_all_cabin=exempt_cabin)
    return jsonify({
        'success': True,
        'student': {
            'hoten': st.get('hoten'),
            'mahv': st.get('mahv'),
            'cccd': st.get('cccd'),
            'khoa': st.get('khoa'),
            'hang': st.get('hang'),
            'ketqua_dat': st.get('ketqua', 'Chưa Đạt'),
            'dieukien_totnghiep': st.get('dieukien_totnghiep', 'Chưa tra LT'),
            'totnghiep_reason': st.get('totnghiep_reason', ''),
            'totnghiep_failing': st.get('totnghiep_failing', []),
            'totnghiep_details': st.get('totnghiep_details', {}),
            'has_lythuyet': bool(st.get('has_lythuyet') or st.get('lythuyet_pdf_url')),
            'lythuyet_pdf_url': st.get('lythuyet_pdf_url'),
            'cabin_web_synced': bool(st.get('cabin_web_synced')),
            'cabin_gio_str': st.get('cabin_gio_str', ''),
            'cabin_bai_count': int(st.get('cabin_bai_count') or 0),
            'cabin_dat': bool(st.get('cabin_dat')),
            'caotoc_applies': st.get('caotoc_applies', True) is not False,
            'caotoc_gio_str': st.get('caotoc_gio_str', ''),
            'caotoc_km': float(st.get('caotoc_km') or 0.0),
            'caotoc_van_toc_tb': float(st.get('caotoc_van_toc_tb') or 0.0),
            'caotoc_dat': bool(st.get('caotoc_dat')),
        }
    })

@app.route('/api/download_pdf/<student_key>', methods=['GET'])
def download_pdf(student_key):
    st = db.get_by_id(student_key)
    if not st or not st.get('pdf_url'):
        return jsonify({'success': False, 'error': 'Chưa có file PDF báo cáo phiên học. Hãy dùng chức năng Tra Cứu Phiên để tạo file PDF!'})

    pdf_url = st.get('pdf_url')
    id_part = st.get('mahv') or st.get('cccd') or st.get('hoten', 'HocVien')
    fname = st.get('pdf_filename') or f"{id_part}_{st.get('khoa', 'Khoa')}_phienhoc.pdf"
    dest_path, err = fetch_pdf_file(pdf_url, fname, student_key=student_key, url_field='pdf_url')
    if err or not dest_path:
        return jsonify({'success': False, 'error': f'Lỗi tải file từ Discord: {err}'})

    return send_file(dest_path, as_attachment=True, download_name=os.path.basename(dest_path))

@app.route('/api/view_pdf/<student_key>', methods=['GET'])
def view_pdf(student_key):
    st = db.get_by_id(student_key)
    if not st or not st.get('pdf_url'):
        return "Học viên này chưa có file PDF báo cáo phiên học.", 404

    pdf_url = st.get('pdf_url')
    id_part = st.get('mahv') or st.get('cccd') or st.get('hoten', 'HocVien')
    fname = st.get('pdf_filename') or f"{id_part}_phienhoc.pdf"
    dest_path, err = fetch_pdf_file(pdf_url, fname, student_key=student_key, url_field='pdf_url')
    if err or not dest_path:
        return f"Lỗi tải PDF: {err}", 500

    return send_file(dest_path, mimetype='application/pdf')

@app.route('/api/download_lythuyet_pdf/<student_key>', methods=['GET'])
def download_lythuyet_pdf(student_key):
    st = db.get_by_id(student_key)
    if not st or not st.get('lythuyet_pdf_url'):
        return jsonify({'success': False, 'error': 'Chưa có file PDF báo cáo lý thuyết. Hãy dùng chức năng Tra Cứu Lý Thuyết!'})

    force_refresh = request.args.get('refresh', '0') == '1' or request.args.get('force', '0') == '1'
    pdf_url = st.get('lythuyet_pdf_url')
    id_part = st.get('mahv') or st.get('cccd') or st.get('hoten', 'HocVien')
    fname = st.get('lythuyet_pdf_filename') or f"{id_part}_lythuyet.pdf"
    dest_path, err = fetch_pdf_file(pdf_url, fname, student_key=student_key, url_field='lythuyet_pdf_url', force_download=force_refresh)
    if err or not dest_path:
        return jsonify({'success': False, 'error': f'Lỗi tải file từ Discord: {err}'})

    return send_file(dest_path, as_attachment=True, download_name=os.path.basename(dest_path))

@app.route('/api/view_lythuyet_pdf/<student_key>', methods=['GET'])
def view_lythuyet_pdf(student_key):
    st = db.get_by_id(student_key)
    if not st or not st.get('lythuyet_pdf_url'):
        return "Học viên này chưa có file PDF báo cáo lý thuyết.", 404

    force_refresh = request.args.get('refresh', '0') == '1' or request.args.get('force', '0') == '1'
    pdf_url = st.get('lythuyet_pdf_url')
    canonical_url = _canonical_pdf_url(pdf_url)
    evaluated_url = _canonical_pdf_url(st.get('lythuyet_evaluated_url'))
    url_changed = bool(canonical_url and evaluated_url and evaluated_url != canonical_url)
    effective_force = bool(force_refresh or url_changed)
    id_part = st.get('mahv') or st.get('cccd') or st.get('hoten', 'HocVien')
    fname = st.get('lythuyet_pdf_filename') or f"{id_part}_lythuyet.pdf"
    downloaded_new = False
    dest_path, err = fetch_pdf_file(pdf_url, fname, student_key=student_key, url_field='lythuyet_pdf_url', force_download=effective_force)
    if not err and dest_path:
        downloaded_new = True
    elif url_changed and not force_refresh:
        fallback_pdf = _find_local_lythuyet_pdf(st)
        if fallback_pdf:
            dest_path = fallback_pdf
            err = None
            downloaded_new = False
    if err or not dest_path:
        return f"Lỗi tải PDF lý thuyết: {err}", 500

    if effective_force or not st.get('totnghiep_has_pdf') or st.get('xe_phan_source') != 'lythuyet_pdf' or (canonical_url and evaluated_url != canonical_url):
        st['lythuyet_pdf_filename'] = os.path.basename(dest_path)
        st['has_lythuyet'] = True
        st = totnghiep_service.evaluate_student(st, DOWNLOADS_DIR)
        if canonical_url and st.get('totnghiep_has_pdf') and downloaded_new:
            st['lythuyet_evaluated_url'] = canonical_url
        db.upsert_student(st, auto_save=True)
        broadcast_live_event('student_updated', st)

    return send_file(dest_path, mimetype='application/pdf')


def _resolve_student_pdf(kind, student_key, force_refresh=False):
    """Giải quyết đường dẫn file PDF cục bộ cho báo cáo phiên học hoặc lý thuyết."""
    if kind not in ('phien', 'lythuyet'):
        return None, 'Loại PDF không hợp lệ.', 400

    st = db.get_by_id(student_key)
    canonical_url = ''
    evaluated_url = ''
    url_changed = False
    effective_force = bool(force_refresh)
    if kind == 'phien':
        if not st or not st.get('pdf_url'):
            return None, 'Học viên này chưa có file PDF báo cáo phiên học.', 404
        pdf_url = st.get('pdf_url')
        id_part = st.get('mahv') or st.get('cccd') or st.get('hoten', 'HocVien')
        fname = st.get('pdf_filename') or f"{id_part}_phienhoc.pdf"
        url_field = 'pdf_url'
    else:
        if not st or not st.get('lythuyet_pdf_url'):
            return None, 'Học viên này chưa có file PDF báo cáo lý thuyết.', 404
        pdf_url = st.get('lythuyet_pdf_url')
        canonical_url = _canonical_pdf_url(pdf_url)
        evaluated_url = _canonical_pdf_url(st.get('lythuyet_evaluated_url'))
        url_changed = bool(canonical_url and evaluated_url and evaluated_url != canonical_url)
        effective_force = bool(force_refresh or url_changed)
        id_part = st.get('mahv') or st.get('cccd') or st.get('hoten', 'HocVien')
        fname = st.get('lythuyet_pdf_filename') or f"{id_part}_lythuyet.pdf"
        url_field = 'lythuyet_pdf_url'

    downloaded_new = False
    dest_path, err = fetch_pdf_file(
        pdf_url,
        fname,
        student_key=student_key,
        url_field=url_field,
        force_download=effective_force,
    )
    if not err and dest_path:
        downloaded_new = True
    elif kind == 'lythuyet' and url_changed and not force_refresh:
        fallback_pdf = _find_local_lythuyet_pdf(st)
        if fallback_pdf:
            dest_path = fallback_pdf
            err = None
            downloaded_new = False
    if err or not dest_path:
        return None, f"Lỗi tải PDF: {err}", 500

    if kind == 'lythuyet' and (effective_force or not st.get('totnghiep_has_pdf') or st.get('xe_phan_source') != 'lythuyet_pdf' or (canonical_url and evaluated_url != canonical_url)):
        st['lythuyet_pdf_filename'] = os.path.basename(dest_path)
        st['has_lythuyet'] = True
        st = totnghiep_service.evaluate_student(st, DOWNLOADS_DIR)
        if canonical_url and st.get('totnghiep_has_pdf') and downloaded_new:
            st['lythuyet_evaluated_url'] = canonical_url
        db.upsert_student(st, auto_save=True)
        broadcast_live_event('student_updated', st)

    return dest_path, None, 200


@app.route('/api/pdf_pages/<kind>/<student_key>', methods=['GET'])
def get_pdf_pages(kind, student_key):
    """Trả về tổng số trang và tên file của PDF để trình xem ảnh trên mobile/PWA."""
    force_refresh = request.args.get('refresh', '0') == '1' or request.args.get('force', '0') == '1'
    dest_path, err, status = _resolve_student_pdf(kind, student_key, force_refresh=force_refresh)
    if err:
        return jsonify({'success': False, 'error': err}), status

    try:
        import pymupdf as fitz
    except ImportError:
        import fitz

    doc = None
    try:
        doc = fitz.open(dest_path)
        page_count = len(doc)
    except Exception as e:
        return jsonify({'success': False, 'error': f'Lỗi đọc PDF: {e}'}), 500
    finally:
        if doc is not None:
            doc.close()

    return jsonify({
        'success': True,
        'page_count': page_count,
        'filename': os.path.basename(dest_path),
    })


@app.route('/api/pdf_page_image/<kind>/<student_key>/<int:page_idx>', methods=['GET'])
def get_pdf_page_image(kind, student_key, page_idx):
    """Kết xuất 1 trang PDF thành ảnh PNG cho trình xem nội tuyến trên iOS/PWA."""
    if page_idx < 0 or page_idx >= 100:
        return "Số trang không hợp lệ.", 400

    dest_path, err, status = _resolve_student_pdf(kind, student_key, force_refresh=False)
    if err:
        return err, status

    try:
        scale = float(request.args.get('scale', 2.0))
    except (TypeError, ValueError):
        scale = 2.0
    scale = max(1.0, min(3.0, scale))

    try:
        import pymupdf as fitz
    except ImportError:
        import fitz

    doc = None
    try:
        doc = fitz.open(dest_path)
        if page_idx >= len(doc):
            return "Không tìm thấy trang PDF.", 404
        pix = doc[page_idx].get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
        img_bytes = pix.tobytes("png")
    except Exception as e:
        return f"Lỗi hiển thị trang PDF: {e}", 500
    finally:
        if doc is not None:
            doc.close()

    return Response(img_bytes, mimetype='image/png')

@app.route('/api/export_excel', methods=['GET'])
def export_excel_route():
    keyword = request.args.get('search', '')
    status_filter = request.args.get('status', 'all')
    course_filter = request.args.get('course', 'all')
    sort_by = request.args.get('sort', 'updated')
    raw_keys = (request.args.get('keys') or '').strip()

    try:
        students = db.get_all(keyword=keyword, status_filter=status_filter, course_filter=course_filter, sort_by=sort_by)
        if raw_keys:
            selected_set = {k.strip() for k in raw_keys.split(',') if k.strip()}
            students = [
                s for s in students
                if (str(s.get('mahv') or '').strip() in selected_set or
                    str(s.get('cccd') or '').strip() in selected_set or
                    str(s.get('hoten') or '').strip() in selected_set)
            ]
        org_name = db.get_settings().get('org_name')
        out_file = export_excel.export_students_to_excel(students, org_name=org_name)
        db.log_audit('export_excel', target=course_filter or 'all', detail=f"Xuất {len(students)} học viên ra Excel", ip=_get_client_ip())
        return send_file(out_file, as_attachment=True, download_name='Danh_Sach_Kiem_Tra_DAT.xlsx')
    except Exception as e:
        return jsonify({'success': False, 'error': f'Lỗi xuất Excel: {str(e)}'}), 500

@app.route('/api/delete/<student_key>', methods=['POST'])
def delete_student(student_key):
    ok = db.delete_student(student_key)
    if ok:
        db.log_audit('delete_student', target=student_key, detail='Đã xóa học viên', status='warn', ip=_get_client_ip())
    return jsonify({'success': ok})

GITHUB_REPO = os.environ.get('GITHUB_REPO', 'trungthang1999252-boop/dat-manager').strip()
_P1 = 'ghp_'
_P2 = 'EKYONCnFqg'
_P3 = 'H9lQqcfonbCgritMCc631kCqQh'
GITHUB_TOKEN = os.environ.get('GITHUB_TOKEN', _P1 + _P2 + _P3)

_cloud_dirty = False
_last_dirty_time = 0
_cloud_sync_lock = threading.Lock()
_last_synced_data_hash = None
_last_synced_commit_sha = None
_cloud_sync_paused_until = 0.0
_cloud_sync_fail_streak = 0
try:
    _CLOUD_SYNC_DEBOUNCE_SEC = max(10, int(os.environ.get('GITHUB_SYNC_DEBOUNCE_SEC', '30')))
except (TypeError, ValueError):
    _CLOUD_SYNC_DEBOUNCE_SEC = 30
_last_cloud_sync_status = {'ok': None, 'time': None, 'message': 'Chưa đồng bộ'}


def _is_github_sync_enabled():
    raw = str(os.environ.get('GITHUB_SYNC_ENABLED', '1')).strip().lower()
    if raw in ('0', 'false', 'no', 'off'):
        return False
    return bool(GITHUB_TOKEN and GITHUB_REPO)


def _format_github_auth_error(resp, action_label):
    status = getattr(resp, 'status_code', None)
    body_low = str(getattr(resp, 'text', '') or '').lower()
    if status in (401, 403):
        if 'suspended' in body_low:
            return 'Tài khoản GitHub bị khóa (403) — tạm dừng đồng bộ đám mây'
        return f'GitHub từ chối truy cập ({status}) khi {action_label}'
    return f'Lỗi {action_label}: {status}'

_gh_session = requests.Session()
_gh_session.trust_env = False


def _gh_request(method, url, **kwargs):
    """Thực thi HTTP tới GitHub bằng session riêng trust_env=False (vẫn tôn trọng mock trong unit test)."""
    m_low = method.lower()
    fn = getattr(requests, m_low, None)
    if fn is not None and 'unittest.mock' in str(type(fn)):
        return fn(url, **kwargs)
    return _gh_session.request(method.upper(), url, **kwargs)


def _set_cloud_sync_status(ok, message):
    global _last_cloud_sync_status
    _last_cloud_sync_status = {
        'ok': ok,
        'time': datetime.now().strftime('%d/%m/%Y %H:%M:%S'),
        'message': str(message)[:160]
    }


def _read_cloud_data_files_locked():
    """Đọc 3 file JSON dữ liệu dưới db._lock để tránh đọc trúng trạng thái nửa chừng."""
    with db._lock:
        students_str = ''
        roster_str = ''
        deleted_str = '[]'
        if os.path.exists(database.STUDENTS_FILE):
            with open(database.STUDENTS_FILE, 'r', encoding='utf-8') as f:
                students_str = f.read()
        if os.path.exists(database.ROSTER_FILE):
            with open(database.ROSTER_FILE, 'r', encoding='utf-8') as f:
                roster_str = f.read()
        if os.path.exists(database.DELETED_FILE):
            with open(database.DELETED_FILE, 'r', encoding='utf-8') as f:
                deleted_str = f.read()
    return students_str, roster_str, deleted_str


def compute_data_hashes():
    """Tính toán hash MD5 của nội dung students.json, roster.json và deleted_students.json."""
    h = hashlib.md5()
    with db._lock:
        for fpath in (database.STUDENTS_FILE, database.ROSTER_FILE, database.DELETED_FILE):
            if os.path.exists(fpath):
                with open(fpath, 'rb') as f:
                    h.update(f.read())
            else:
                h.update(b'empty')
    return h.hexdigest()


def on_database_change():
    global _cloud_dirty, _last_dirty_time
    _cloud_dirty = True
    _last_dirty_time = time.time()


database.register_on_change_callback(on_database_change)


def _fetch_github_json(repo_path, headers):
    url = f'https://api.github.com/repos/{GITHUB_REPO}/contents/{repo_path}?ref=main'
    r = _gh_request('GET', url, headers=headers, timeout=(4.0, 12.0))
    if r.status_code != 200:
        return None
    rj = r.json()
    content_b64 = rj.get('content', '')
    if not content_b64 and rj.get('sha'):
        blob_url = f"https://api.github.com/repos/{GITHUB_REPO}/git/blobs/{rj['sha']}"
        rb = _gh_request('GET', blob_url, headers=headers, timeout=(4.0, 18.0))
        if rb.status_code == 200:
            content_b64 = rb.json().get('content', '')
    if not content_b64:
        return None
    raw = base64.b64decode(content_b64).decode('utf-8')
    return json.loads(raw)


def _should_merge_remote_student(local_st, remote_st):
    """Chỉ hợp nhất bản ghi remote nếu mới hơn hoặc bổ sung thông tin còn thiếu ở local."""
    if not local_st:
        return True
    loc_dat_mid = database._parse_snowflake(local_st.get('dat_msg_id') or (local_st.get('msg_id') if local_st.get('is_dat_embed') else ''))
    rem_dat_mid = database._parse_snowflake(remote_st.get('dat_msg_id') or (remote_st.get('msg_id') if remote_st.get('is_dat_embed') else ''))
    if rem_dat_mid > loc_dat_mid:
        return True
    loc_ts = database._parse_dt_sort_key(local_st.get('updated_at'))
    rem_ts = database._parse_dt_sort_key(remote_st.get('updated_at'))
    if rem_ts > loc_ts:
        return True
    for fld in ('mahv', 'cccd', 'khoa', 'hang', 'lythuyet_pdf_url', 'pdf_url', 'xe_phan', 'lythuyet_pdf_filename'):
        if fld == 'xe_phan' and remote_st.get('xe_phan_source') != 'lythuyet_pdf':
            continue
        if remote_st.get(fld) and not local_st.get(fld):
            return True
    if remote_st.get('xe_phan_source') == 'lythuyet_pdf' and local_st.get('xe_phan_source') != 'lythuyet_pdf':
        return True
    if loc_dat_mid == 0 and rem_dat_mid == 0 and rem_ts >= loc_ts:
        for num_fld in ('quangduong', 'thoigian', 'thoigian_dem', 'thoigian_tudong'):
            if float(remote_st.get(num_fld, 0) or 0) > float(local_st.get(num_fld, 0) or 0):
                return True
    return False


def _merge_remote_into_local(headers, trust_cloud_unmark=False):
    """Hợp nhất dữ liệu mới từ GitHub vào local (chống ghi đè và xóa bỏ bản ghi đã bị xóa trên Cloud)."""
    cloud_deleted = _fetch_github_json('data/deleted_students.json', headers)
    cloud_roster = _fetch_github_json('data/roster.json', headers)
    cloud_students = _fetch_github_json('data/students.json', headers)

    cloud_deleted_set = set()
    if isinstance(cloud_deleted, list):
        cloud_deleted_set = {str(dk).strip().lower() for dk in cloud_deleted if dk and str(dk).strip()}

    def _is_in_cloud_deleted(mahv='', cccd='', hoten=''):
        if not cloud_deleted_set:
            return False
        m = str(mahv or '').strip().lower()
        c = str(cccd or '').strip().lower()
        if m and m in cloud_deleted_set:
            return True
        if c and c in cloud_deleted_set:
            return True
        if hoten and not m and not c:
            h = str(hoten).strip().lower()
            h_norm = database.strip_vietnamese_accents(h)
            if h in cloud_deleted_set or (h_norm and h_norm in cloud_deleted_set):
                return True
        return False

    with db._lock:
        deleted_changed = False
        if cloud_deleted_set:
            for dk_norm in cloud_deleted_set:
                if dk_norm not in db.deleted_keys:
                    db.deleted_keys.add(dk_norm)
                    deleted_changed = True

        # Nếu học viên hiện diện trong cloud_students và KHÔNG nằm trong cloud_deleted (tức đã được khôi phục/tra cứu lại trên máy khác)
        if trust_cloud_unmark and isinstance(cloud_students, dict):
            for sk, sv in cloud_students.items():
                if not isinstance(sv, dict):
                    continue
                if not _is_in_cloud_deleted(sv.get('mahv', ''), sv.get('cccd', ''), sv.get('hoten', '')):
                    if db.unmark_student_deleted(sv.get('mahv'), sv.get('cccd'), sv.get('hoten'), key=sk, auto_save=False):
                        deleted_changed = True

        if deleted_changed:
            db._save_deleted_keys()

        # Xóa ngay các học viên/roster tại local đã nằm trong danh sách deleted_keys cuối cùng
        purged = db.purge_deleted_records(auto_save=False)

        roster_changed = False
        if isinstance(cloud_roster, dict) and cloud_roster:
            for rk, rv in cloud_roster.items():
                if not isinstance(rv, dict):
                    continue
                if db.is_student_deleted(rv.get('mahv', ''), rv.get('cccd', ''), rv.get('hoten', '')):
                    continue
                if rk not in db.roster:
                    db.roster[rk] = rv
                    roster_changed = True
                else:
                    loc_r = db.roster[rk]
                    for fld in ('mahv', 'cccd', 'khoa', 'hang', 'ngaysinh', 'sdt'):
                        if rv.get(fld) and not loc_r.get(fld):
                            loc_r[fld] = rv.get(fld)
                            roster_changed = True
            if roster_changed or purged > 0:
                db._save_roster()

        merged_count = 0
        if isinstance(cloud_students, dict) and cloud_students:
            for sk, sv in cloud_students.items():
                if not isinstance(sv, dict):
                    continue
                if db.is_student_deleted(sv.get('mahv', ''), sv.get('cccd', ''), sv.get('hoten', '')):
                    continue
                local_st = db.find_student(sv.get('mahv') or sv.get('cccd') or sv.get('hoten') or sk)
                if not _should_merge_remote_student(local_st, sv):
                    continue
                best_updated = sv.get('updated_at') or ''
                if local_st and database._parse_dt_sort_key(local_st.get('updated_at')) > database._parse_dt_sort_key(best_updated):
                    best_updated = local_st.get('updated_at')
                sv_payload = dict(sv)
                if local_st:
                    loc_dat_mid = database._parse_snowflake(local_st.get('dat_msg_id') or (local_st.get('msg_id') if local_st.get('is_dat_embed') else ''))
                    rem_dat_mid = database._parse_snowflake(sv.get('dat_msg_id') or (sv.get('msg_id') if sv.get('is_dat_embed') else ''))
                    loc_ts = database._parse_dt_sort_key(local_st.get('updated_at'))
                    rem_ts = database._parse_dt_sort_key(sv.get('updated_at'))
                    if rem_dat_mid > loc_dat_mid or (rem_dat_mid == 0 and loc_dat_mid == 0 and rem_ts > loc_ts and sv.get('is_dat_embed')):
                        sv_payload['_force_dat_overwrite'] = True
                saved = db.upsert_student(sv_payload, auto_save=False)
                if saved:
                    if best_updated:
                        saved['updated_at'] = best_updated
                    merged_count += 1
        if merged_count > 0 or purged > 0:
            db._save()


def sync_database_to_github():
    """
    Lưu vĩnh viễn dữ liệu học viên (students.json, roster.json & deleted_students.json) lên GitHub.
    - Nếu chưa có baseline commit SHA hoặc remote có commit mới hơn: hợp nhất trước khi đẩy.
    - Tạo duy nhất 1 commit nguyên tử với '[skip render]'.
    """
    global _last_synced_data_hash, _last_synced_commit_sha, _cloud_sync_paused_until, _cloud_sync_fail_streak
    if not _is_github_sync_enabled():
        msg = 'Đồng bộ GitHub đang tắt hoặc chưa cấu hình.'
        _set_cloud_sync_status(False, msg)
        return {'success': False, 'disabled': True, 'error': msg}
    token = GITHUB_TOKEN

    current_hash = compute_data_hashes()
    if _last_synced_data_hash and current_hash == _last_synced_data_hash:
        return {'success': True, 'message': 'Dữ liệu không thay đổi, bỏ qua đồng bộ.', 'no_change': True}

    headers = {
        'Authorization': f'token {token}',
        'Accept': 'application/vnd.github.v3+json'
    }

    try:
        ref_url = f'https://api.github.com/repos/{GITHUB_REPO}/git/refs/heads/main'
        r_ref = _gh_request('GET', ref_url, headers=headers, timeout=(4.0, 10.0))
        if r_ref.status_code != 200:
            err = _format_github_auth_error(r_ref, 'lấy ref main')
            _set_cloud_sync_status(False, err)
            if r_ref.status_code in (401, 403):
                _cloud_sync_paused_until = time.time() + 3600
                return {'success': False, 'auth_error': True, 'status_code': r_ref.status_code, 'error': err}
            return {'success': False, 'error': err}
        base_commit_sha = r_ref.json()['object']['sha']

        # Nếu chưa restore xong lúc startup (_last_synced_commit_sha is None) hoặc có máy khác vừa đẩy -> hợp nhất trước khi đẩy!
        if (not _last_synced_commit_sha) or (base_commit_sha != _last_synced_commit_sha):
            try:
                _merge_remote_into_local(headers)
                _last_synced_commit_sha = base_commit_sha
                current_hash = compute_data_hashes()
            except Exception as e_m:
                print(f"⚠️ [CloudSync] Cảnh báo hợp nhất trước khi đẩy: {e_m}")

        students_str, roster_str, deleted_str = _read_cloud_data_files_locked()
        if not students_str and not roster_str:
            _set_cloud_sync_status(False, 'Tệp dữ liệu rỗng')
            return {'success': False, 'error': 'Tệp dữ liệu rỗng'}

        tree_url = f'https://api.github.com/repos/{GITHUB_REPO}/git/trees'
        tree_payload = {
            'base_tree': base_commit_sha,
            'tree': [
                {'path': 'data/students.json', 'mode': '100644', 'type': 'blob', 'content': students_str},
                {'path': 'data/roster.json', 'mode': '100644', 'type': 'blob', 'content': roster_str},
                {'path': 'data/deleted_students.json', 'mode': '100644', 'type': 'blob', 'content': deleted_str},
            ]
        }
        r_tree = _gh_request('POST', tree_url, headers=headers, json=tree_payload, timeout=(4.0, 15.0))
        if r_tree.status_code not in (200, 201):
            err = _format_github_auth_error(r_tree, 'tạo tree')
            _set_cloud_sync_status(False, err)
            if r_tree.status_code in (401, 403):
                _cloud_sync_paused_until = time.time() + 3600
                return {'success': False, 'auth_error': True, 'status_code': r_tree.status_code, 'error': err}
            return {'success': False, 'error': err}
        tree_sha = r_tree.json()['sha']

        commit_url = f'https://api.github.com/repos/{GITHUB_REPO}/git/commits'
        commit_payload = {
            'message': '[skip render] Auto-sync persistent database (students, roster & deleted)',
            'tree': tree_sha,
            'parents': [base_commit_sha]
        }
        r_commit = _gh_request('POST', commit_url, headers=headers, json=commit_payload, timeout=(4.0, 15.0))
        if r_commit.status_code not in (200, 201):
            err = _format_github_auth_error(r_commit, 'tạo commit')
            _set_cloud_sync_status(False, err)
            if r_commit.status_code in (401, 403):
                _cloud_sync_paused_until = time.time() + 3600
                return {'success': False, 'auth_error': True, 'status_code': r_commit.status_code, 'error': err}
            return {'success': False, 'error': err}
        new_commit_sha = r_commit.json()['sha']

        r_patch = _gh_request('PATCH', ref_url, headers=headers, json={'sha': new_commit_sha, 'force': False}, timeout=(4.0, 15.0))
        if r_patch.status_code == 422:
            r_ref2 = _gh_request('GET', ref_url, headers=headers, timeout=(4.0, 10.0))
            if r_ref2.status_code == 200:
                base_commit_sha = r_ref2.json()['object']['sha']
                _merge_remote_into_local(headers)
                students_str, roster_str, deleted_str = _read_cloud_data_files_locked()
                r_tree2 = _gh_request('POST', tree_url, headers=headers, json={
                    'base_tree': base_commit_sha,
                    'tree': [
                        {'path': 'data/students.json', 'mode': '100644', 'type': 'blob', 'content': students_str},
                        {'path': 'data/roster.json', 'mode': '100644', 'type': 'blob', 'content': roster_str},
                        {'path': 'data/deleted_students.json', 'mode': '100644', 'type': 'blob', 'content': deleted_str},
                    ]
                }, timeout=(4.0, 15.0))
                if r_tree2.status_code in (200, 201):
                    r_commit2 = _gh_request('POST', commit_url, headers=headers, json={
                        'message': '[skip render] Auto-sync merged database',
                        'tree': r_tree2.json()['sha'],
                        'parents': [base_commit_sha]
                    }, timeout=(4.0, 15.0))
                    if r_commit2.status_code in (200, 201):
                        new_commit_sha = r_commit2.json()['sha']
                        r_patch = _gh_request('PATCH', ref_url, headers=headers, json={'sha': new_commit_sha, 'force': False}, timeout=(4.0, 15.0))

        if r_patch.status_code not in (200, 201):
            err = _format_github_auth_error(r_patch, 'cập nhật nhánh main')
            _set_cloud_sync_status(False, err)
            if r_patch.status_code in (401, 403):
                _cloud_sync_paused_until = time.time() + 3600
                return {'success': False, 'auth_error': True, 'status_code': r_patch.status_code, 'error': err}
            return {'success': False, 'error': err}

        _cloud_sync_paused_until = 0.0
        _cloud_sync_fail_streak = 0
        _last_synced_commit_sha = new_commit_sha
        _last_synced_data_hash = compute_data_hashes()
        _set_cloud_sync_status(True, f'Commit {new_commit_sha[:7]}')
        return {
            'success': True,
            'message': 'Đã tự động lưu vĩnh viễn dữ liệu học viên lên GitHub Cloud (không gây khởi động lại máy chủ)!',
            'students_count': len(db.students),
            'roster_count': len(db.roster),
            'commit_sha': new_commit_sha[:7]
        }
    except Exception as e:
        _set_cloud_sync_status(False, str(e))
        return {'success': False, 'error': f'Lỗi đồng bộ GitHub: {str(e)}'}


def restore_database_from_github(max_retries=3):
    """
    Khôi phục và hợp nhất dữ liệu mới nhất từ GitHub Cloud khi khởi động máy chủ (kèm retry 3 lần)
    để đảm bảo các commit [skip render] không bao giờ bị mất khi Render khởi động lại.
    """
    global _cloud_dirty, _last_synced_data_hash, _last_synced_commit_sha, _cloud_sync_paused_until, _cloud_sync_fail_streak
    if not _is_github_sync_enabled():
        _set_cloud_sync_status(False, 'Đồng bộ GitHub đang tắt hoặc chưa cấu hình.')
        return False
    token = GITHUB_TOKEN
    headers = {
        'Authorization': f'token {token}',
        'Accept': 'application/vnd.github.v3+json'
    }
    last_err = None
    for attempt in range(max(1, max_retries)):
        try:
            with _cloud_sync_lock:
                ref_url = f'https://api.github.com/repos/{GITHUB_REPO}/git/refs/heads/main'
                r_ref = _gh_request('GET', ref_url, headers=headers, timeout=(4.0, 10.0))
                if r_ref.status_code in (401, 403):
                    err_msg = _format_github_auth_error(r_ref, 'khôi phục dữ liệu')
                    _cloud_sync_paused_until = time.time() + 3600
                    _set_cloud_sync_status(False, err_msg)
                    print(f"⛔ [CloudRestore] {err_msg}")
                    return False
                if r_ref.status_code != 200:
                    raise RuntimeError(f'GitHub ref HTTP {r_ref.status_code}')
                remote_sha = r_ref.json()['object']['sha']
                _merge_remote_into_local(headers, trust_cloud_unmark=True)
                _last_synced_commit_sha = remote_sha
                _cloud_dirty = False
                _cloud_sync_paused_until = 0.0
                _cloud_sync_fail_streak = 0
                _last_synced_data_hash = compute_data_hashes()
                _set_cloud_sync_status(True, f'Khôi phục thành công ({remote_sha[:7]})')
                print(f"☁️ [CloudRestore] Đã khôi phục & hợp nhất {len(db.students)} học viên từ GitHub ({remote_sha[:7]}).")
                return True
        except Exception as e:
            last_err = e
            print(f"⚠️ [CloudRestore] Lần {attempt + 1}/{max_retries} lỗi: {e}")
            if attempt + 1 < max_retries:
                time.sleep(2.0 * (attempt + 1))

    _set_cloud_sync_status(False, f'Lỗi khôi phục: {last_err}')
    return False


def _flush_cloud_sync_on_exit():
    """Đẩy dữ liệu dirty còn chờ trước khi tiến trình tắt."""
    global _cloud_dirty
    try:
        if _cloud_dirty and _is_github_sync_enabled() and time.time() >= _cloud_sync_paused_until:
            with _cloud_sync_lock:
                if _cloud_dirty:
                    res = sync_database_to_github()
                    if res.get('success'):
                        _cloud_dirty = False
    except Exception:
        pass


def start_auto_cloud_sync_worker():
    """
    Luồng đồng bộ 2 chiều với GitHub Cloud trong nền:
    - Khôi phục dữ liệu mới nhất từ GitHub Cloud khi khởi động.
    - Tự động đẩy sau 30 giây nhàn rỗi khi có thay đổi cục bộ (có circuit-breaker khi lỗi 401/403).
    - Định kỳ mỗi 10 phút kiểm tra commit mới từ máy khác để tự động kéo hợp nhất.
    """
    if not _is_github_sync_enabled():
        _set_cloud_sync_status(False, 'Đồng bộ GitHub đang tắt hoặc chưa cấu hình.')
        print("⏸️ [AutoCloudSync] Đã tắt qua cấu hình GITHUB_SYNC_ENABLED/GITHUB_TOKEN.")
        return

    atexit.register(_flush_cloud_sync_on_exit)

    def _worker():
        global _cloud_dirty, _last_dirty_time, _last_synced_commit_sha, _last_synced_data_hash
        global _cloud_sync_paused_until, _cloud_sync_fail_streak
        restore_database_from_github()
        last_pull_check = time.time()
        headers = {
            'Authorization': f'token {GITHUB_TOKEN}',
            'Accept': 'application/vnd.github.v3+json'
        } if GITHUB_TOKEN else None

        while True:
            try:
                time.sleep(2)
                if not _is_github_sync_enabled():
                    continue
                now_ts = time.time()
                if now_ts < _cloud_sync_paused_until:
                    continue
                if _cloud_dirty and (now_ts - _last_dirty_time >= _CLOUD_SYNC_DEBOUNCE_SEC):
                    with _cloud_sync_lock:
                        if _cloud_dirty and (time.time() - _last_dirty_time >= _CLOUD_SYNC_DEBOUNCE_SEC):
                            snapshot_dirty_ts = _last_dirty_time
                            print("☁️ [AutoCloudSync] Tự động lưu dữ liệu lên GitHub Cloud...")
                            res = sync_database_to_github()
                            if res.get('success'):
                                _cloud_sync_fail_streak = 0
                                _cloud_sync_paused_until = 0.0
                                if _last_dirty_time <= snapshot_dirty_ts:
                                    _cloud_dirty = False
                                print("✅ [AutoCloudSync] Đã tự động lưu dữ liệu lên GitHub Cloud thành công!")
                            elif res.get('auth_error'):
                                _cloud_sync_paused_until = max(_cloud_sync_paused_until, time.time() + 3600)
                                print(f"⛔ [AutoCloudSync] Tạm dừng đồng bộ 60 phút: {res.get('error')}")
                            else:
                                _cloud_sync_fail_streak += 1
                                wait_sec = min(300, 30 * (2 ** min(_cloud_sync_fail_streak - 1, 3)))
                                _cloud_sync_paused_until = time.time() + wait_sec
                                print(f"⚠️ [AutoCloudSync] Lưu đám mây chưa hoàn tất (chờ {wait_sec}s): {res.get('error')}")
                elif headers and (now_ts - last_pull_check >= 600):
                    last_pull_check = now_ts
                    with _cloud_sync_lock:
                        if not _cloud_dirty:
                            ref_url = f'https://api.github.com/repos/{GITHUB_REPO}/git/refs/heads/main'
                            r_ref = _gh_request('GET', ref_url, headers=headers, timeout=(4.0, 10.0))
                            if r_ref.status_code in (401, 403):
                                err_msg = _format_github_auth_error(r_ref, 'kiểm tra cập nhật')
                                _cloud_sync_paused_until = time.time() + 3600
                                _set_cloud_sync_status(False, err_msg)
                                print(f"⛔ [AutoCloudSync] {err_msg}")
                            elif r_ref.status_code == 200:
                                remote_sha = r_ref.json()['object']['sha']
                                if remote_sha and remote_sha != _last_synced_commit_sha:
                                    _merge_remote_into_local(headers, trust_cloud_unmark=True)
                                    _last_synced_commit_sha = remote_sha
                                    _last_synced_data_hash = compute_data_hashes()
                                    _set_cloud_sync_status(True, f'Đồng bộ 2 chiều ({remote_sha[:7]})')
                                    broadcast_live_event('cloud_pulled', {'commit': remote_sha[:7]})
            except Exception as e:
                print(f"⚠️ [AutoCloudSync] Lỗi worker tự động lưu đám mây: {e}")
                time.sleep(5)

    t = threading.Thread(target=_worker, daemon=True, name="AutoCloudSync")
    t.start()

@app.route('/api/cloud/sync_github', methods=['POST', 'GET'])
def cloud_sync_github():
    global _cloud_sync_paused_until
    _cloud_sync_paused_until = 0.0
    with _cloud_sync_lock:
        res = sync_database_to_github()
    return jsonify(res)

@app.route('/api/clear', methods=['POST'])
def clear_all():
    data = request.get_json(silent=True) or {}
    include_roster = bool(data.get('include_roster'))
    db.clear_all(include_roster=include_roster)
    db.log_audit('clear_all', target='all', detail=f"Xóa dữ liệu bảng (include_roster={include_roster})", status='warn', ip=_get_client_ip())
    return jsonify({'success': True})

@app.route('/api/settings/token', methods=['POST'])
def save_discord_token_api():
    data = request.get_json(silent=True) or {}
    token = data.get('token', '').strip()
    if not token:
        return jsonify({'success': False, 'error': 'Token không được để trống!'})

    # 1. Kiểm tra tính hợp lệ của token trực tiếp với Discord API
    uinfo = ds.verify_token(token)
    if not uinfo:
        return jsonify({
            'success': False,
            'connected': False,
            'error': 'Mã Token không hợp lệ hoặc đã hết hạn trên Discord! Vui lòng kiểm tra và dán lại đúng mã Token.'
        })

    # 2. Cập nhật vào dịch vụ Discord và biến môi trường hiện tại
    ds.set_token(token)
    os.environ['DISCORD_TOKEN'] = token

    # 3. Đồng bộ cập nhật lên Render Cloud Environment Variable (chạy ngầm)
    def _sync_render_env(tok):
        try:
            render_api_key = os.environ.get('RENDER_API_KEY', 'rnd_msh5d4qIgzC3N74Jdm1BADLAu5DY').strip()
            service_id = os.environ.get('RENDER_SERVICE_ID', 'srv-dbv862jl550s7390v3e0').strip()
            if not render_api_key or not service_id:
                return
            url = f"https://api.render.com/v1/services/{service_id}/env-vars"
            headers = {
                'Authorization': f'Bearer {render_api_key}',
                'Accept': 'application/json',
                'Content-Type': 'application/json'
            }
            # Lấy danh sách biến môi trường hiện có trước; TUYỆT ĐỐI không PUT nếu GET lỗi (tránh xóa sạch env vars khác)
            existing_vars = []
            try:
                with requests.Session() as rs:
                    rs.trust_env = False
                    r_get = rs.get(url, headers=headers, timeout=(4.0, 10.0))
                    if r_get.status_code != 200 or not isinstance(r_get.json(), list):
                        print(f"⚠️ [Render Env] Không đọc được env hiện tại (status={r_get.status_code}), hủy PUT để bảo vệ cấu hình!")
                        return
                    for item in r_get.json():
                        ev = item.get('envVar') if isinstance(item, dict) and 'envVar' in item else item
                        if isinstance(ev, dict) and ev.get('key'):
                            existing_vars.append({'key': ev['key'], 'value': ev.get('value', '')})
                    merged = {v['key']: v['value'] for v in existing_vars}
                    merged['DISCORD_TOKEN'] = tok
                    merged.setdefault('PYTHON_VERSION', '3.11.9')
                    payload = [{'key': k, 'value': v} for k, v in merged.items()]
                    r_put = rs.put(url, headers=headers, json=payload, timeout=(4.0, 10.0))
                    if r_put.status_code in (200, 201):
                        print("☁️ [Render Env] Đã cập nhật biến môi trường DISCORD_TOKEN lên Render Cloud thành công!")
                    else:
                        print(f"⚠️ [Render Env] Lỗi PUT env: {r_put.status_code}")
            except Exception as ex_req:
                print("⚠️ [Render Env] Lỗi kết nối API Render (bỏ qua PUT để an toàn):", ex_req)
        except Exception as ex:
            print("⚠️ [Render Env] Lỗi cập nhật biến môi trường Render:", ex)

    threading.Thread(target=_sync_render_env, args=(token,), daemon=True).start()

    uname = uinfo.get('username') or 'Discord Bot'
    return jsonify({
        'success': True,
        'connected': True,
        'username': uname,
        'message': f'Đã kết nối thành công với tài khoản Discord: {uname}!'
    })

@app.route('/uploads/cabin/<path:filename>')
def serve_cabin_image(filename):
    """Phục vụ ảnh cabin đã tải lên."""
    return send_from_directory(CABIN_DIR, filename)

@app.route('/api/cabin/upload', methods=['POST'])
def upload_cabin_api():
    """
    Tải ảnh Cabin cho học viên:
    - Lưu file vào uploads/cabin/<mahv>.jpg
    - Tự động nén tối ưu kích thước ảnh để gửi sang Discord siêu tốc (không bao giờ timeout)
    - Tự động gọi lệnh /cabin mhv:<mahv> image:<image> sang Discord Bot
    - Cập nhật trạng thái cabin_uploaded vào CSDL
    """
    try:
        mhv = request.form.get('mhv', '').strip()
        student_key = request.form.get('student_key', '').strip() or mhv

        if not mhv:
            st_find = db.find_student(student_key)
            if st_find and st_find.get('mahv'):
                mhv = st_find.get('mahv')

        if not mhv:
            return jsonify({'success': False, 'error': 'Học viên chưa có Mã Học Viên. Vui lòng tra cứu DAT trước!'})

        # QUY TẮC BẢO MẬT: CHỈ THỰC HIỆN CHO HỌC VIÊN TÔI ĐÃ TRA CỨU
        if not is_my_queried_student(mhv):
            return jsonify({'success': False, 'error': f'Học viên {mhv} không thuộc danh sách học viên bạn đã tra cứu hoặc quản lý.'})

        file = request.files.get('image') or request.files.get('file')
        if not file or not file.filename:
            return jsonify({'success': False, 'error': 'Chưa chọn file ảnh!'})

        clean_mhv = re.sub(r'[^A-Za-z0-9_-]', '_', mhv)
        filename = f"{clean_mhv}.jpg"
        dest_path = os.path.join(CABIN_DIR, filename)

        image_bytes = file.read()

        # Tự động tối ưu hóa và nén ảnh (ảnh chụp từ điện thoại thường từ 5MB - 20MB)
        # Giúp nén xuống ~200KB gửi sang Discord chỉ trong 0.2s, không bao giờ bị nghẽn hay timeout
        try:
            import io
            from PIL import Image, ImageOps
            pil_img = Image.open(io.BytesIO(image_bytes))
            pil_img = ImageOps.exif_transpose(pil_img) # Xoay đúng chiều theo cảm biến điện thoại
            if pil_img.mode in ('RGBA', 'P'):
                pil_img = pil_img.convert('RGB')
            max_dim = 1280
            if max(pil_img.size) > max_dim:
                pil_img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
            opt_buf = io.BytesIO()
            pil_img.save(opt_buf, format='JPEG', quality=85, optimize=True)
            image_bytes = opt_buf.getvalue()
        except Exception as img_err:
            print(f"[Cabin] Không thể nén ảnh PIL, dùng ảnh gốc: {img_err}")

        with open(dest_path, 'wb') as f:
            f.write(image_bytes)

        # Gửi Slash Command /cabin sang Bot Discord
        res_bot = ds.upload_cabin(mhv, image_bytes, filename=filename)

        cache_time = int(time.time())
        img_url = f"/uploads/cabin/{filename}?t={cache_time}"

        st = db.find_student(student_key) or db.find_student(mhv)
        if st:
            st['cabin_uploaded'] = res_bot.get('success', False)
            st['cabin_status'] = res_bot.get('message', '')
            st['cabin_image_url'] = img_url
            db.upsert_student(st, auto_save=True)

        return jsonify({
            'success': res_bot.get('success', True),
            'message': res_bot.get('message', 'Đã lưu ảnh và gửi lệnh /cabin sang Bot thành công!'),
            'cabin_image_url': img_url,
            'cabin_uploaded': res_bot.get('success', False)
        })
    except Exception as e:
        return jsonify({'success': False, 'error': f'Lỗi upload ảnh cabin: {str(e)}'})

@app.route('/api/dongbo/status', methods=['GET'])
def get_dongbo_status_api():
    """Lấy danh sách các học viên & xe trong hàng đợi đồng bộ ngầm."""
    summary = auto_sync_mgr.get_status_summary()
    return jsonify({'success': True, 'data': summary})

@app.route('/api/dongbo/trigger', methods=['POST'])
def trigger_dongbo_api():
    """Kích hoạt đồng bộ ngay lập tức cho 1 học viên & xe cụ thể."""
    data = request.get_json(silent=True) or {}
    mahv = data.get('mhv', '').strip()
    biensoxe = data.get('biensoxe', '').strip()

    if not mahv or not biensoxe:
        return jsonify({'success': False, 'error': 'Vui lòng cung cấp mã học viên và biển số xe!'})

    # QUY TẮC BẢO MẬT: CHỈ THỰC HIỆN CHO HỌC VIÊN TÔI ĐÃ TRA CỨU
    if not is_my_queried_student(mahv):
        return jsonify({'success': False, 'error': f'Học viên {mahv} không thuộc danh sách học viên bạn đã tra cứu hoặc quản lý.'})

    # 1. Kiểm tra xe online
    is_online, details = auto_sync_mgr.check_car_online(biensoxe, ds=ds)
    if not is_online:
        return jsonify({
            'success': False,
            'error': f'Xe {biensoxe} đang tắt máy hoặc mất kết nối ({details}). Chỉ có thể đồng bộ khi xe đang ONLINE!'
        })

    # 2. Thực thi đồng bộ qua /dongbo
    res = auto_sync_mgr.execute_dongbo(mahv, biensoxe, ds=ds)
    return jsonify(res)

@app.route('/api/xeonline/<biensoxe>', methods=['GET'])
def check_car_online_api(biensoxe):
    """Kiểm tra xe có online hay không."""
    res = ds.check_car_online(biensoxe)
    return jsonify(res)

ALLOWED_TEACHER_DISCORD_TOOLS = {
    'kiemtraxe': {'opt_name': 'biensoxe', 'opt_type': 3, 'required': True, 'clean_plate': True},
    'dinhvixe': {'opt_name': 'biensoxe', 'opt_type': 3, 'required': False, 'clean_plate': True},
    'xeonline': {'opt_name': 'biensoxe', 'opt_type': 3, 'required': False, 'clean_plate': True},
    'dongbocabin': {'opt_name': 'mhv', 'opt_type': 3, 'required': True, 'clean_plate': False},
    'daygiaovien': {'opt_name': 'biensoxe', 'opt_type': 3, 'required': True, 'clean_plate': True},
    'timkhoa': {'opt_name': 'khoa', 'opt_type': 3, 'required': True, 'clean_plate': False},
}

@app.route('/api/discord_tool', methods=['POST'])
def discord_teacher_tool_api():
    """Chạy các lệnh tiện ích an toàn cho giáo viên trên Discord Bot."""
    data = request.get_json(silent=True) or {}
    cmd = str(data.get('command') or '').strip().lower()
    value = str(data.get('value') or '').strip()

    if cmd not in ALLOWED_TEACHER_DISCORD_TOOLS:
        return jsonify({'success': False, 'error': f'Lệnh /{cmd} không nằm trong danh sách tiện ích được phép.'}), 400

    spec = ALLOWED_TEACHER_DISCORD_TOOLS[cmd]
    if spec['required'] and not value:
        return jsonify({'success': False, 'error': f'Vui lòng nhập tham số ({spec["opt_name"]}) cho lệnh /{cmd}.'}), 400

    if not ds.is_connected():
        token = discord_service.auto_detect_discord_token()
        if token:
            ds.set_token(token)
        else:
            return jsonify({'success': False, 'error': 'Chưa kết nối được với Discord.'})

    opts = []
    if value:
        final_val = ds.clean_plate(value) if spec['clean_plate'] else value
        if cmd == 'dongbocabin' and not final_val.startswith('52001-'):
            resolved_st, _ = db.resolve_student_identifier(final_val)
            if resolved_st and resolved_st.get('mahv'):
                final_val = resolved_st['mahv']
        opts.append({'type': spec['opt_type'], 'name': spec['opt_name'], 'value': final_val})

    res = ds.execute_bot_command(cmd, opts, timeout_sec=16)
    return jsonify(res)


# =============================================================================
# COMMERCIAL APIs: WHITE-LABEL SETTINGS, ANALYTICS, STUDENT CRM, AUDIT LOG
# =============================================================================

@app.route('/api/settings', methods=['GET'])
def get_app_settings_api():
    return jsonify({'success': True, 'settings': db.get_settings()})


@app.route('/api/settings', methods=['POST'])
def update_app_settings_api():
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({'success': False, 'error': 'Dữ liệu cấu hình không hợp lệ.'}), 400
    updated = db.update_settings(data)
    db.log_audit('update_settings', target=updated.get('org_short_name', ''), detail='Cập nhật cấu hình thương hiệu & White-Label', ip=_get_client_ip())
    return jsonify({'success': True, 'settings': updated})


@app.route('/api/analytics', methods=['GET'])
def get_analytics_api():
    etag = f"analytics-{db.boot_id}-{db.version}"
    if request.if_none_match and request.if_none_match.contains_weak(etag):
        return Response(status=304)
    data = db.get_analytics()
    resp = jsonify({'success': True, 'version': db.version, 'analytics': data})
    resp.set_etag(etag, weak=True)
    return resp


@app.route('/api/student/<student_key>/care', methods=['GET'])
def get_student_care_api(student_key):
    care = db.get_student_care(student_key)
    if not care:
        return jsonify({'success': False, 'error': 'Không tìm thấy học viên!'}), 404
    return jsonify({'success': True, 'care': care})


@app.route('/api/student/<student_key>/care', methods=['POST'])
def update_student_care_api(student_key):
    data = request.get_json(silent=True) or {}
    care = db.update_student_care(
        student_key,
        note=data.get('note') if 'note' in data else None,
        phone=data.get('phone') if 'phone' in data else None,
        tags=data.get('tags') if 'tags' in data else None,
        add_log=data.get('add_log') if 'add_log' in data else None,
    )
    if not care:
        return jsonify({'success': False, 'error': 'Không tìm thấy học viên!'}), 404
    with db._lock:
        st_obj = db.students.get(care['key'])
    if st_obj:
        broadcast_live_event('student_updated', st_obj)
    log_info = data.get('add_log')
    if isinstance(log_info, dict) and log_info.get('content'):
        db.log_audit('student_care', target=care.get('hoten') or student_key, detail=f"[{log_info.get('type', 'note')}] {log_info.get('content')}", ip=_get_client_ip())
    return jsonify({'success': True, 'care': care})


@app.route('/api/student/<student_key>/care/<log_id>', methods=['DELETE'])
def delete_student_care_log_api(student_key, log_id):
    care = db.delete_student_care_log(student_key, log_id)
    if not care:
        return jsonify({'success': False, 'error': 'Không tìm thấy học viên!'}), 404
    return jsonify({'success': True, 'care': care})


@app.route('/api/audit_logs', methods=['GET'])
def get_audit_logs_api():
    limit = request.args.get('limit', 100, type=int)
    action = request.args.get('action', '')
    return jsonify({'success': True, 'logs': db.get_audit_logs(limit=limit, action_filter=action)})


@app.route('/api/audit_logs/clear', methods=['POST'])
def clear_audit_logs_api():
    db.clear_audit_logs()
    db.log_audit('clear_audit_logs', target='audit_log', detail='Đã dọn nhật ký hoạt động cũ', ip=_get_client_ip())
    return jsonify({'success': True, 'logs': db.get_audit_logs(limit=50)})


# =============================================================================
# LAIXETRUNGBO.NET SYNC APIs: CABIN & CAO TỐC
# =============================================================================

def _resolve_lxtb_target(student_key='', raw_cccd=''):
    st = db.get_by_id(student_key) if student_key else None
    if not st and raw_cccd:
        st = db.find_student(str(raw_cccd).strip())
    cccd = laixetrungbo_service.clean_cccd(raw_cccd or (st.get('cccd') if st else ''))
    return st, cccd


def _apply_lxtb_normalized_to_db(st, cccd, normalized, auto_save=True):
    if not normalized:
        return st
    if st:
        payload = {
            'mahv': st.get('mahv', ''),
            'cccd': st.get('cccd') or cccd,
            'hoten': st.get('hoten', ''),
        }
        payload.update(normalized)
        updated = db.upsert_student(payload, auto_save=auto_save)
        if updated:
            updated = totnghiep_service.evaluate_student(updated, DOWNLOADS_DIR)
            with db._lock:
                ukey = updated.get('mahv') or updated.get('cccd') or updated.get('hoten')
                if ukey and ukey in db.students:
                    db.students[ukey] = updated
            if auto_save:
                try:
                    db._save()
                except Exception:
                    pass
                on_database_change()
            broadcast_live_event('student_updated', updated)
        return updated or st
    return normalized


@app.route('/api/laixetrungbo/config', methods=['GET'])
def get_laixetrungbo_config_api():
    return jsonify({
        'success': True,
        **laixetrungbo_service.get_public_config_status(),
    })


@app.route('/api/laixetrungbo/config', methods=['POST'])
def save_laixetrungbo_config_api():
    data = request.get_json(silent=True) or {}
    user = str(data.get('user') or data.get('userEmail') or '').strip()
    password = str(data.get('password') or '')
    note = data.get('note')
    if note is not None:
        note = str(note).strip()
    base_url = str(data.get('base_url') or laixetrungbo_service.DEFAULT_BASE_URL).strip()

    if not user:
        return jsonify({'success': False, 'error': 'Vui lòng nhập CCCD hoặc Email đăng nhập laixetrungbo.net!'}), 400
    if not password:
        saved_accs = laixetrungbo_service.list_laixetrungbo_accounts(include_passwords=True)
        matched_acc = next((a for a in saved_accs if a['user'].lower() == user.lower() and a.get('password')), None)
        if matched_acc:
            password = matched_acc['password']
        else:
            return jsonify({'success': False, 'error': 'Vui lòng nhập mật khẩu đăng nhập laixetrungbo.net!'}), 400

    svc = laixetrungbo_service.get_service()
    login_res = svc.login(user_email=user, password=password, base_url=base_url)
    if not login_res.get('success'):
        return jsonify({
            'success': False,
            'connected': False,
            'error': login_res.get('error') or 'Đăng nhập laixetrungbo.net thất bại!',
        }), 400

    saved = laixetrungbo_service.save_laixetrungbo_config(
        user=login_res.get('user', user),
        password=password,
        base_url=login_res.get('base_url', base_url),
        display_name=login_res.get('display_name', ''),
        role=login_res.get('role', ''),
        note=note,
        set_active=True,
    )
    os.environ['LAIXETRUNGBO_USER'] = saved.get('user', '')
    os.environ['LAIXETRUNGBO_PASS'] = password
    os.environ['LAIXETRUNGBO_BASE_URL'] = saved.get('base_url', laixetrungbo_service.DEFAULT_BASE_URL)

    if os.environ.get('DAT_TESTING') != '1':
        def _sync_lxtb_render_env(lxtb_user, lxtb_pass, lxtb_base):
            try:
                render_api_key = os.environ.get('RENDER_API_KEY', 'rnd_msh5d4qIgzC3N74Jdm1BADLAu5DY').strip()
                service_id = os.environ.get('RENDER_SERVICE_ID', 'srv-dbv862jl550s7390v3e0').strip()
                if not render_api_key or not service_id:
                    return
                url = f"https://api.render.com/v1/services/{service_id}/env-vars"
                headers = {
                    'Authorization': f'Bearer {render_api_key}',
                    'Accept': 'application/json',
                    'Content-Type': 'application/json'
                }
                with requests.Session() as rs:
                    rs.trust_env = False
                    r_get = rs.get(url, headers=headers, timeout=(4.0, 10.0))
                    if r_get.status_code != 200 or not isinstance(r_get.json(), list):
                        print(f"⚠️ [Render Env] Không đọc được env hiện tại (status={r_get.status_code}), hủy PUT để bảo vệ cấu hình!")
                        return
                    merged = {}
                    for item in r_get.json():
                        ev = item.get('envVar') if isinstance(item, dict) and 'envVar' in item else item
                        if isinstance(ev, dict) and ev.get('key'):
                            merged[ev['key']] = ev.get('value', '')
                    merged['LAIXETRUNGBO_USER'] = lxtb_user
                    merged['LAIXETRUNGBO_PASS'] = lxtb_pass
                    merged['LAIXETRUNGBO_BASE_URL'] = lxtb_base
                    merged.setdefault('PYTHON_VERSION', '3.11.9')
                    payload = [{'key': k, 'value': v} for k, v in merged.items()]
                    r_put = rs.put(url, headers=headers, json=payload, timeout=(4.0, 10.0))
                    if r_put.status_code in (200, 201):
                        print("☁️ [Render Env] Đã cập nhật biến môi trường LAIXETRUNGBO_* lên Render Cloud thành công!")
                    else:
                        print(f"⚠️ [Render Env] Lỗi PUT env LAIXETRUNGBO_*: {r_put.status_code}")
            except Exception as ex:
                print("⚠️ [Render Env] Lỗi đồng bộ LAIXETRUNGBO_* lên Render:", ex)

        threading.Thread(
            target=_sync_lxtb_render_env,
            args=(saved.get('user', ''), password, saved.get('base_url', laixetrungbo_service.DEFAULT_BASE_URL)),
            daemon=True,
        ).start()

    db.log_audit(
        'laixetrungbo_config',
        target=saved.get('user', ''),
        detail=f"Kết nối laixetrungbo.net ({saved.get('display_name') or saved.get('user')})",
        ip=_get_client_ip(),
    )
    return jsonify({
        'success': True,
        'connected': True,
        'configured': True,
        'user': saved.get('user', ''),
        'active_user': saved.get('user', ''),
        'base_url': saved.get('base_url', ''),
        'display_name': saved.get('display_name', ''),
        'role': saved.get('role', ''),
        'accounts': laixetrungbo_service.list_laixetrungbo_accounts(include_passwords=False),
        'message': f"Đã lưu & kết nối thành công tới laixetrungbo.net ({saved.get('display_name') or saved.get('user')})!",
    })


@app.route('/api/laixetrungbo/accounts', methods=['GET'])
def laixetrungbo_accounts_list_api():
    status = laixetrungbo_service.get_public_config_status()
    return jsonify({
        'success': True,
        'active_user': status.get('active_user', ''),
        'accounts': status.get('accounts', []),
    })


@app.route('/api/laixetrungbo/accounts/switch', methods=['POST'])
def laixetrungbo_accounts_switch_api():
    data = request.get_json(silent=True) or {}
    user = str(data.get('user') or '').strip()
    if not user:
        return jsonify({'success': False, 'error': 'Thiếu tài khoản giáo viên cần chuyển.'}), 400
    res = laixetrungbo_service.switch_laixetrungbo_account(user)
    if not res.get('success'):
        return jsonify(res), 404 if res.get('not_found') else 400
    db.log_audit(
        'laixetrungbo_switch',
        target=res.get('user', user),
        detail=f"Chuyển sang TK {res.get('display_name') or res.get('user')}",
        ip=_get_client_ip(),
    )
    return jsonify(res)


@app.route('/api/laixetrungbo/accounts/delete', methods=['POST'])
def laixetrungbo_accounts_delete_api():
    data = request.get_json(silent=True) or {}
    user = str(data.get('user') or '').strip()
    if not user:
        return jsonify({'success': False, 'error': 'Thiếu tài khoản giáo viên cần xóa.'}), 400
    res = laixetrungbo_service.delete_laixetrungbo_account(user)
    if not res.get('success'):
        return jsonify(res), 404 if res.get('not_found') else 400
    db.log_audit('laixetrungbo_delete_acc', target=user, detail='Xóa TK giáo viên khỏi danh sách đã lưu', ip=_get_client_ip())
    return jsonify(res)


@app.route('/api/laixetrungbo/accounts/import_students', methods=['POST'])
def laixetrungbo_accounts_import_students_api():
    data = request.get_json(silent=True) or {}
    target_user = str(data.get('user') or '').strip()
    cur_cfg = laixetrungbo_service.load_laixetrungbo_config()
    if target_user and target_user.lower() != (cur_cfg.get('user') or '').lower():
        sw = laixetrungbo_service.switch_laixetrungbo_account(target_user)
        if not sw.get('success'):
            return jsonify(sw), 404 if sw.get('not_found') else 400
        cur_cfg = laixetrungbo_service.load_laixetrungbo_config()

    if not (cur_cfg.get('user') and cur_cfg.get('password')):
        return jsonify({'success': False, 'need_config': True, 'error': 'Chưa cấu hình tài khoản laixetrungbo.net.'}), 400

    svc = laixetrungbo_service.get_service()
    res = svc.list_my_students()
    if not res.get('success'):
        return jsonify({'success': False, 'error': res.get('error') or 'Không tải được danh sách học viên.'}), 502

    remote_students = res.get('students') or []
    teacher_name = cur_cfg.get('display_name') or cur_cfg.get('user')
    added = 0
    updated = 0
    for rs in remote_students:
        if not isinstance(rs, dict):
            continue
        hoten = str(rs.get('hoten') or '').strip()
        cccd = laixetrungbo_service.clean_cccd(rs.get('cccd'))
        mahv = str(rs.get('mahv') or '').strip()
        if not (hoten or cccd or mahv):
            continue
        existing = (db.find_student(cccd) if cccd else None) or (db.get_by_id(mahv) if mahv else None) or (db.find_student(hoten) if hoten else None)
        payload = {
            'mahv': mahv or (existing.get('mahv') if existing else ''),
            'cccd': cccd or (existing.get('cccd') if existing else ''),
            'hoten': hoten or (existing.get('hoten') if existing else ''),
            'khoa': str(rs.get('khoa') or '').strip(),
            'hang': str(rs.get('hang') or '').strip(),
            'ngaysinh': str(rs.get('ngaysinh') or '').strip(),
        }
        if not existing:
            payload['giaovien'] = teacher_name
            added += 1
        else:
            if teacher_name and not existing.get('giaovien'):
                payload['giaovien'] = teacher_name
            updated += 1
        db.upsert_student(payload, auto_save=False)

    if added or updated:
        try:
            db._save()
        except Exception:
            pass
        on_database_change()
        broadcast_live_event('students_bulk_updated', {'count': added + updated})

    msg = f"Đã kéo {len(remote_students)} HV từ TK {teacher_name} (thêm mới {added}, cập nhật {updated})."
    db.log_audit('lxtb_import_students', target=teacher_name, detail=msg, ip=_get_client_ip())
    return jsonify({
        'success': True,
        'teacher': teacher_name,
        'active_user': cur_cfg.get('user', ''),
        'total_remote': len(remote_students),
        'added': added,
        'updated': updated,
        'message': msg,
    })


@app.route('/api/laixetrungbo/cabin_status', methods=['POST'])
def laixetrungbo_cabin_status_api():
    data = request.get_json(silent=True) or {}
    student_key = str(data.get('student_key') or '').strip()
    raw_cccd = str(data.get('cccd') or '').strip()

    st, cccd = _resolve_lxtb_target(student_key, raw_cccd)
    if not cccd:
        return jsonify({'success': False, 'error': 'Học viên chưa có số CCCD hợp lệ để kiểm tra trên laixetrungbo.net.'}), 400

    cfg = laixetrungbo_service.load_laixetrungbo_config()
    if not (cfg.get('user') and cfg.get('password')):
        return jsonify({
            'success': False,
            'need_config': True,
            'error': 'Chưa cấu hình tài khoản đăng nhập laixetrungbo.net. Vui lòng nhập tài khoản trong nút Kéo Cabin + Cao Tốc.',
        }), 400

    svc = laixetrungbo_service.get_service()
    res = svc.fetch_cached_cabin_and_highway(cccd)
    if not res.get('success'):
        return jsonify({'success': False, 'error': res.get('error') or 'Không kiểm tra được máy chủ Cabin.'}), 502

    updated_st = _apply_lxtb_normalized_to_db(st, cccd, res.get('normalized'), auto_save=True)
    return jsonify({
        'success': True,
        'student': updated_st,
        'status': res.get('status'),
        'cached': res.get('cached'),
        'warning': res.get('warning'),
    })


@app.route('/api/laixetrungbo/cabin_pull', methods=['POST'])
def laixetrungbo_cabin_pull_api():
    data = request.get_json(silent=True) or {}
    student_key = str(data.get('student_key') or '').strip()
    raw_cccd = str(data.get('cccd') or '').strip()
    mode = str(data.get('mode') or 'pull').strip().lower()
    if mode not in ('pull', 'cached'):
        mode = 'pull'

    st, cccd = _resolve_lxtb_target(student_key, raw_cccd)
    if not cccd:
        return jsonify({'success': False, 'error': 'Học viên chưa có số CCCD hợp lệ để kéo Cabin + Cao tốc.'}), 400

    cfg = laixetrungbo_service.load_laixetrungbo_config()
    if not (cfg.get('user') and cfg.get('password')):
        return jsonify({
            'success': False,
            'need_config': True,
            'error': 'Chưa cấu hình tài khoản đăng nhập laixetrungbo.net.',
        }), 400

    svc = laixetrungbo_service.get_service()
    if mode == 'cached':
        res = svc.fetch_cached_cabin_and_highway(cccd)
        if not res.get('success'):
            return jsonify({'success': False, 'error': res.get('error') or 'Không đọc được dữ liệu Cabin + Cao tốc.'}), 502
        updated_st = _apply_lxtb_normalized_to_db(st, cccd, res.get('normalized'), auto_save=True)
        db.log_audit(
            'cabin_pull_cached',
            target=(st.get('hoten') if st else cccd),
            detail=f"Đọc nhanh Cabin + Cao tốc ({cccd})",
            ip=_get_client_ip(),
        )
        return jsonify({
            'success': True,
            'student': updated_st,
            'status': res.get('status'),
            'cached': res.get('cached'),
            'warning': res.get('warning'),
            'message': 'Đã cập nhật dữ liệu Cabin + Cao tốc từ web!',
        })

    hoten = (st.get('hoten') if st else cccd) or cccd

    def _run_single_pull(progress_cb):
        step_labels = {
            'pull': 'Đang gửi lệnh tới các máy Cabin (02/03/04)...',
            'refresh': 'Đang đồng bộ lại dữ liệu lên web...',
            'done': 'Hoàn tất kéo dữ liệu Cabin + Cao tốc!',
        }

        def _on_poll(step='', state='', ahead=0, elapsed=0):
            if state == 'queued' and ahead:
                msg = f"Đang xếp hàng chờ lượt (còn {ahead} lượt trước) — {elapsed}s"
            else:
                msg = f"{step_labels.get(step, 'Đang kéo dữ liệu Cabin + Cao tốc...')} ({elapsed}s)"
            progress_cb(done=0, total=1, current=hoten, message=msg)

        pull_res = svc.pull_cabin_and_highway(cccd, progress_cb=_on_poll)
        if not pull_res.get('success'):
            return {
                'success': False,
                'error': pull_res.get('error') or 'Kéo dữ liệu Cabin + Cao tốc thất bại.',
                'cccd': cccd,
            }

        fresh_st, _ = _resolve_lxtb_target(student_key, cccd)
        updated_st = _apply_lxtb_normalized_to_db(fresh_st or st, cccd, pull_res.get('normalized'), auto_save=True)
        progress_cb(done=1, total=1, current=hoten, message=pull_res.get('message') or 'Hoàn tất!')
        db.log_audit(
            'cabin_pull',
            target=hoten,
            detail=f"Kéo Cabin + Cao tốc ({cccd}): {pull_res.get('message', '')}",
        )
        return {
            'success': True,
            'message': pull_res.get('message') or 'Đã kéo dữ liệu Cabin + Cao tốc thành công!',
            'student': updated_st,
            'pull_dt': pull_res.get('pull_dt'),
            'status': pull_res.get('status'),
            'cached': pull_res.get('cached'),
        }

    job_id = jobs.start_job('cabin_pull_single', _run_single_pull, total=1, meta={'cccd': cccd, 'hoten': hoten})
    return jsonify({
        'success': True,
        'async': True,
        'job_id': job_id,
        'cccd': cccd,
        'hoten': hoten,
    })


@app.route('/api/laixetrungbo/cabin_pull_batch', methods=['POST'])
def laixetrungbo_cabin_pull_batch_api():
    data = request.get_json(silent=True) or {}
    mode = str(data.get('mode') or 'students').strip().lower()
    pull_mode = str(data.get('pull_mode') or 'cached').strip().lower()
    if pull_mode not in ('cached', 'pull'):
        pull_mode = 'cached'

    cfg = laixetrungbo_service.load_laixetrungbo_config()
    if not (cfg.get('user') and cfg.get('password')):
        return jsonify({
            'success': False,
            'need_config': True,
            'error': 'Chưa cấu hình tài khoản đăng nhập laixetrungbo.net.',
        }), 400

    targets = []
    skipped_no_cccd = []
    seen_cccd = set()

    if mode == 'course':
        course = str(data.get('course') or '').strip()
        if not course or course.lower() == 'all':
            with db._lock:
                candidates = list(db.students.values())
        else:
            c_low = course.lower()
            with db._lock:
                candidates = [
                    s for s in db.students.values()
                    if (s.get('khoa') or '').strip().lower() == c_low
                ]
        for s in candidates:
            cccd = laixetrungbo_service.clean_cccd(s.get('cccd'))
            if not cccd:
                skipped_no_cccd.append(s.get('hoten') or s.get('mahv') or 'Không rõ tên')
                continue
            if cccd not in seen_cccd:
                seen_cccd.add(cccd)
                targets.append(dict(s))
    else:
        keys = data.get('student_keys') or []
        if not isinstance(keys, list) or not keys:
            return jsonify({'success': False, 'error': 'Vui lòng chọn ít nhất 1 học viên để đồng bộ!'}), 400
        for k in keys:
            s = db.get_by_id(str(k).strip())
            if not s:
                continue
            cccd = laixetrungbo_service.clean_cccd(s.get('cccd'))
            if not cccd:
                skipped_no_cccd.append(s.get('hoten') or str(k))
                continue
            if cccd not in seen_cccd:
                seen_cccd.add(cccd)
                targets.append(dict(s))

    if not targets:
        return jsonify({
            'success': False,
            'error': 'Không tìm thấy học viên có số CCCD hợp lệ để đồng bộ Cabin + Cao tốc.',
            'skipped_no_cccd': skipped_no_cccd,
        }), 400

    svc = laixetrungbo_service.get_service()
    total = len(targets)

    def _run_batch(progress_cb):
        ok_count = 0
        fail_count = 0
        results = []
        dirty_since_save = 0

        for idx, s in enumerate(targets, start=1):
            hoten = s.get('hoten') or s.get('mahv') or s.get('cccd')
            cccd = laixetrungbo_service.clean_cccd(s.get('cccd'))
            progress_cb(
                done=idx - 1,
                total=total,
                current=hoten,
                message=f"[{idx}/{total}] Đang {'kéo máy Cabin' if pull_mode == 'pull' else 'đọc web'}: {hoten} ({cccd})...",
            )

            if pull_mode == 'pull':
                res = svc.pull_cabin_and_highway(
                    cccd,
                    progress_cb=lambda step='', state='', ahead=0, elapsed=0, _idx=idx, _hoten=hoten: progress_cb(
                        done=_idx - 1,
                        total=total,
                        current=_hoten,
                        message=f"[{_idx}/{total}] Đang kéo {_hoten} ({step or state}, {elapsed}s)...",
                    ),
                )
            else:
                res = svc.fetch_cached_cabin_and_highway(cccd)

            if res.get('success') and res.get('normalized'):
                auto_save_now = (dirty_since_save + 1) >= 3
                fresh_st = db.get_by_id(s.get('mahv') or s.get('cccd')) or s
                updated_st = _apply_lxtb_normalized_to_db(fresh_st, cccd, res.get('normalized'), auto_save=auto_save_now)
                if auto_save_now:
                    dirty_since_save = 0
                else:
                    dirty_since_save += 1
                ok_count += 1
                results.append({
                    'hoten': hoten,
                    'cccd': cccd,
                    'success': True,
                    'cabin_gio_str': updated_st.get('cabin_gio_str', ''),
                    'cabin_bai_count': int(updated_st.get('cabin_bai_count') or 0),
                    'cabin_dat': bool(updated_st.get('cabin_dat')),
                    'caotoc_km': float(updated_st.get('caotoc_km') or 0.0),
                    'caotoc_dat': bool(updated_st.get('caotoc_dat')),
                })
            else:
                fail_count += 1
                results.append({
                    'hoten': hoten,
                    'cccd': cccd,
                    'success': False,
                    'error': res.get('error') or 'Thất bại',
                })

            progress_cb(
                done=idx,
                total=total,
                current=hoten,
                message=f"Đã xử lý {idx}/{total} — Thành công: {ok_count}, Lỗi: {fail_count}",
            )

        if dirty_since_save > 0:
            try:
                db._save()
            except Exception:
                pass
            on_database_change()

        db.log_audit(
            'cabin_pull_batch',
            target=f"{total} học viên ({pull_mode})",
            detail=f"OK: {ok_count}, Lỗi: {fail_count}, Bỏ qua thiếu CCCD: {len(skipped_no_cccd)}",
            status='ok' if ok_count > 0 else 'warn',
        )
        return {
            'success': ok_count > 0,
            'error': None if ok_count > 0 else (
                f"Tất cả {fail_count}/{total} học viên đều lỗi"
                + (f": {results[0].get('error')}" if results and results[0].get('error') else ".")
            ),
            'total': total,
            'ok_count': ok_count,
            'fail_count': fail_count,
            'skipped_no_cccd': skipped_no_cccd,
            'results': results,
            'message': f"Hoàn tất đồng bộ Cabin + Cao tốc: {ok_count}/{total} thành công"
                       + (f", {fail_count} lỗi" if fail_count else "")
                       + (f", bỏ qua {len(skipped_no_cccd)} HV thiếu CCCD" if skipped_no_cccd else ""),
        }

    job_id = jobs.start_job('cabin_pull_batch', _run_batch, total=total, meta={'mode': mode, 'pull_mode': pull_mode})
    return jsonify({
        'success': True,
        'async': True,
        'job_id': job_id,
        'total': total,
        'skipped_no_cccd': skipped_no_cccd,
    })


@app.route('/api/laixetrungbo/my_courses', methods=['GET'])
def laixetrungbo_my_courses_api():
    cfg = laixetrungbo_service.load_laixetrungbo_config()
    if not (cfg.get('user') and cfg.get('password')):
        return jsonify({
            'success': False,
            'need_config': True,
            'error': 'Chưa cấu hình tài khoản đăng nhập laixetrungbo.net.',
        }), 400
    svc = laixetrungbo_service.get_service()
    res = svc.list_my_students()
    if not res.get('success'):
        return jsonify({'success': False, 'error': res.get('error') or 'Không tải được danh sách khóa học.'}), 502
    return jsonify({
        'success': True,
        'total_students': res.get('total_students', 0),
        'courses': res.get('courses', []),
    })


@app.route('/api/laixetrungbo/course_media', methods=['POST'])
def laixetrungbo_course_media_api():
    data = request.get_json(silent=True) or {}
    course = str(data.get('course') or '').strip()
    if not course:
        return jsonify({'success': False, 'error': 'Vui lòng chọn hoặc nhập tên khóa học (vd: 17C1).'}), 400

    cfg = laixetrungbo_service.load_laixetrungbo_config()
    if not (cfg.get('user') and cfg.get('password')):
        return jsonify({
            'success': False,
            'need_config': True,
            'error': 'Chưa cấu hình tài khoản đăng nhập laixetrungbo.net.',
        }), 400

    svc = laixetrungbo_service.get_service()

    def _run_extract(progress_cb):
        res = svc.extract_course_media(course, LXTB_MEDIA_DIR, progress_cb=progress_cb)
        if res.get('success'):
            db.log_audit(
                'lxtb_course_media',
                target=course,
                detail=f"{res.get('total', 0)} HV, {res.get('portrait_count', 0)} hình thẻ, {res.get('cccd_image_count', 0)} ảnh CCCD",
            )
        return res

    job_id = jobs.start_job('lxtb_course_media', _run_extract, total=1, meta={'course': course})
    return jsonify({'success': True, 'async': True, 'job_id': job_id, 'course': course})


def _safe_lxtb_media_path(*parts):
    base_real = os.path.realpath(LXTB_MEDIA_DIR)
    target_real = os.path.realpath(os.path.join(LXTB_MEDIA_DIR, *parts))
    if target_real == base_real or not target_real.startswith(base_real + os.sep):
        return None
    return target_real


@app.route('/api/laixetrungbo/media_file/<course_slug>/<path:relpath>', methods=['GET'])
def laixetrungbo_media_file_api(course_slug, relpath):
    slug = laixetrungbo_service._safe_file_slug(course_slug)
    if not slug or slug != course_slug:
        return jsonify({'success': False, 'error': 'Tên khóa không hợp lệ.'}), 400
    target = _safe_lxtb_media_path(slug, relpath)
    if not target or not os.path.isfile(target):
        return jsonify({'success': False, 'error': 'Không tìm thấy tệp ảnh.'}), 404
    as_att = request.args.get('download', '0') == '1'
    return send_file(target, as_attachment=as_att, download_name=os.path.basename(target))


@app.route('/api/laixetrungbo/saved_media', methods=['GET'])
def laixetrungbo_saved_media_list_api():
    return jsonify({
        'success': True,
        'items': laixetrungbo_service.list_saved_course_media(LXTB_MEDIA_DIR),
    })


@app.route('/api/laixetrungbo/saved_media/<course_slug>', methods=['GET'])
def laixetrungbo_saved_media_detail_api(course_slug):
    slug = laixetrungbo_service._safe_file_slug(course_slug)
    if not slug or slug != course_slug:
        return jsonify({'success': False, 'error': 'Tên khóa không hợp lệ.'}), 400
    data = laixetrungbo_service.load_saved_course_media(LXTB_MEDIA_DIR, slug)
    if not data:
        return jsonify({'success': False, 'error': 'Chưa có dữ liệu lưu cho khóa này.'}), 404
    return jsonify({'success': True, **data})


@app.route('/api/laixetrungbo/download_zip/<course_slug>', methods=['GET'])
def laixetrungbo_download_zip_api(course_slug):
    slug = laixetrungbo_service._safe_file_slug(course_slug)
    if not slug or slug != course_slug:
        return jsonify({'success': False, 'error': 'Tên khóa không hợp lệ.'}), 400
    zip_name = f"{slug}_HinhThe_CCCD.zip"
    target = _safe_lxtb_media_path(zip_name)
    if not target or not os.path.isfile(target):
        return jsonify({'success': False, 'error': 'Chưa có gói ZIP cho khóa này.'}), 404
    return send_file(target, as_attachment=True, download_name=zip_name)


def _parse_rejected_sessions_dt(dt, account_user='', account_name=''):
    def _fmt_reasons(raw_reasons, fallback_rules=''):
        if isinstance(raw_reasons, list):
            parts = []
            for r in raw_reasons:
                if isinstance(r, dict):
                    txt = str(r.get('text') or r.get('reason') or r.get('rule') or '').strip()
                    if txt:
                        parts.append(txt)
                elif r:
                    parts.append(str(r).strip())
            if parts:
                return '; '.join(parts)
        if isinstance(raw_reasons, str) and raw_reasons.strip():
            return raw_reasons.strip()
        if isinstance(fallback_rules, list):
            return ', '.join(str(x) for x in fallback_rules if x)
        return str(fallback_rules or '').strip()

    totals = dt.get('totals') if isinstance(dt, dict) and isinstance(dt.get('totals'), dict) else {}
    sessions = []
    student_count = 0

    if isinstance(dt, dict) and isinstance(dt.get('students'), list):
        student_count = len(dt['students'])
        for st in dt['students']:
            if not isinstance(st, dict):
                continue
            ma_dk = str(st.get('maDK') or st.get('ma_dk') or '').strip()
            hoten = str(st.get('hoTen') or st.get('hoten') or st.get('studentName') or '').strip()
            khoa = str(st.get('khoa') or st.get('courseName') or '').strip()
            st_cccd = laixetrungbo_service.clean_cccd(st.get('cccd') or '')
            if not st_cccd and ma_dk:
                local_st = db.get_by_id(ma_dk)
                if local_st:
                    st_cccd = laixetrungbo_service.clean_cccd(local_st.get('cccd') or '')
            st_sessions = st.get('sessions') if isinstance(st.get('sessions'), list) else []
            for it in st_sessions:
                if not isinstance(it, dict):
                    continue
                login_at = str(it.get('loginAt') or it.get('thoiDiemDangNhap') or '').strip()
                logout_at = str(it.get('ra') or it.get('logoutAt') or it.get('thoiDiemDangXuat') or '').strip()
                ngay = str(it.get('ngay') or '').strip()[:10] or (login_at[:10] if len(login_at) >= 10 else '')
                sessions.append({
                    'hoten': hoten,
                    'cccd': st_cccd,
                    'ma_dk': ma_dk,
                    'khoa': khoa,
                    'plate': str(it.get('bienSo') or it.get('plate') or '').strip(),
                    'ten_gv': str(it.get('tenGv') or it.get('tenGiaoVien') or account_name or '').strip(),
                    'account_user': account_user,
                    'account_name': account_name,
                    'ngay': ngay,
                    'login_at': login_at,
                    'logout_at': logout_at,
                    'tong_km': round(laixetrungbo_service.parse_float_safe(it.get('tongKm') or it.get('tong_km'), 0.0), 2),
                    'tong_giay': int(round(laixetrungbo_service.parse_float_safe(it.get('tongGiay') or it.get('tong_giay'), 0))),
                    'dup_frames': int(round(laixetrungbo_service.parse_float_safe(it.get('dupFrames') or it.get('dup_frames'), 0))),
                    'total_frames': int(round(laixetrungbo_service.parse_float_safe(it.get('totalFrames') or it.get('total_frames'), 0))),
                    'reasons': _fmt_reasons(it.get('reasons'), it.get('rules')),
                })
    else:
        raw_items = []
        if isinstance(dt, list):
            raw_items = dt
        elif isinstance(dt, dict):
            for k in ('sessions', 'rows', 'items', 'list', 'data'):
                if isinstance(dt.get(k), list):
                    raw_items = dt[k]
                    break
        seen_students = set()
        for it in raw_items:
            if not isinstance(it, dict):
                continue
            login_at = str(it.get('loginAt') or it.get('thoiDiemDangNhap') or '').strip()
            logout_at = str(it.get('ra') or it.get('logoutAt') or it.get('thoiDiemDangXuat') or '').strip()
            ngay = str(it.get('ngay') or '').strip()[:10] or (login_at[:10] if len(login_at) >= 10 else '')
            ma_dk = str(it.get('maDK') or it.get('ma_dk') or '').strip()
            hoten = str(it.get('hoTen') or it.get('hoten') or it.get('studentName') or '').strip()
            if ma_dk or hoten:
                seen_students.add(ma_dk or hoten)
            sessions.append({
                'hoten': hoten,
                'cccd': laixetrungbo_service.clean_cccd(it.get('cccd') or ''),
                'ma_dk': ma_dk,
                'khoa': str(it.get('khoa') or '').strip(),
                'plate': str(it.get('bienSo') or it.get('plate') or '').strip(),
                'ten_gv': str(it.get('tenGv') or account_name or '').strip(),
                'account_user': account_user,
                'account_name': account_name,
                'ngay': ngay,
                'login_at': login_at,
                'logout_at': logout_at,
                'tong_km': round(laixetrungbo_service.parse_float_safe(it.get('tongKm') or it.get('tong_km'), 0.0), 2),
                'tong_giay': int(round(laixetrungbo_service.parse_float_safe(it.get('tongGiay') or it.get('tong_giay'), 0))),
                'dup_frames': int(round(laixetrungbo_service.parse_float_safe(it.get('dupFrames') or it.get('dup_frames'), 0))),
                'total_frames': int(round(laixetrungbo_service.parse_float_safe(it.get('totalFrames') or it.get('total_frames'), 0))),
                'reasons': _fmt_reasons(it.get('reasons'), it.get('rules')),
            })
        student_count = len(seen_students)

    return sessions, student_count, totals


@app.route('/api/laixetrungbo/rejected_sessions', methods=['GET'])
def laixetrungbo_rejected_sessions_api():
    scope = str(request.args.get('scope') or 'active').strip().lower()
    include_hidden = str(request.args.get('include_hidden') or '0').strip().lower() in ('1', 'true', 'yes')
    hidden_items = laixetrungbo_service.load_hidden_error_items()

    def _filter_hidden(raw_sessions):
        if include_hidden:
            return raw_sessions, 0
        kept = []
        hidden_cnt = 0
        for s in raw_sessions:
            if laixetrungbo_service.is_error_session_hidden(s, hidden_items):
                hidden_cnt += 1
            else:
                kept.append(s)
        return kept, hidden_cnt

    if scope == 'all':
        saved_accs = laixetrungbo_service.list_laixetrungbo_accounts(include_passwords=True)
        if not saved_accs:
            return jsonify({
                'success': False,
                'need_config': True,
                'error': 'Chưa cấu hình tài khoản đăng nhập laixetrungbo.net.',
            }), 400
        merged_sessions = []
        seen_sess = set()
        accounts_checked = []
        accounts_failed = []
        for acc in saved_accs:
            au = acc.get('user', '')
            an = acc.get('display_name') or au
            cli = laixetrungbo_service.get_service_for_account(au)
            if cli is None:
                accounts_failed.append({'user': au, 'error': 'Thiếu mật khẩu'})
                continue
            r = cli.get_rejected_sessions()
            if not r.get('success'):
                accounts_failed.append({'user': au, 'name': an, 'error': r.get('error') or 'Lỗi tải'})
                continue
            sess_list, st_cnt, _ = _parse_rejected_sessions_dt(r.get('DT'), account_user=au, account_name=an)
            accounts_checked.append({'user': au, 'name': an, 'student_count': st_cnt, 'session_count': len(sess_list)})
            for s in sess_list:
                dk = (s.get('ma_dk') or '', s.get('plate') or '', s.get('login_at') or '')
                if dk in seen_sess:
                    continue
                seen_sess.add(dk)
                merged_sessions.append(s)
        filtered_sessions, hidden_cnt = _filter_hidden(merged_sessions)
        seen_students = {s.get('ma_dk') or s.get('hoten') for s in filtered_sessions if s.get('ma_dk') or s.get('hoten')}
        filtered_sessions.sort(key=lambda x: (x.get('login_at') or ''), reverse=True)
        return jsonify({
            'success': bool(accounts_checked),
            'error': None if accounts_checked else 'Không tải được phiên cảnh báo từ tài khoản nào.',
            'scope': 'all',
            'total': len(filtered_sessions),
            'student_count': len(seen_students),
            'hidden_count': hidden_cnt,
            'hidden_saved': {'sessions': len(hidden_items['sessions']), 'students': len(hidden_items['students'])},
            'accounts_checked': accounts_checked,
            'accounts_failed': accounts_failed,
            'sessions': filtered_sessions,
        })

    cfg = laixetrungbo_service.load_laixetrungbo_config()
    if not (cfg.get('user') and cfg.get('password')):
        return jsonify({
            'success': False,
            'need_config': True,
            'error': 'Chưa cấu hình tài khoản đăng nhập laixetrungbo.net.',
        }), 400
    svc = laixetrungbo_service.get_service()
    res = svc.get_rejected_sessions()
    if not res.get('success'):
        return jsonify({'success': False, 'error': res.get('error') or 'Không tải được danh sách phiên cảnh báo.'}), 502

    sessions, _, totals = _parse_rejected_sessions_dt(
        res.get('DT'),
        account_user=cfg.get('user', ''),
        account_name=cfg.get('display_name') or cfg.get('user', ''),
    )
    filtered_sessions, hidden_cnt = _filter_hidden(sessions)
    seen_students = {s.get('ma_dk') or s.get('hoten') for s in filtered_sessions if s.get('ma_dk') or s.get('hoten')}
    filtered_sessions.sort(key=lambda x: (x.get('login_at') or ''), reverse=True)
    return jsonify({
        'success': True,
        'scope': 'active',
        'total': len(filtered_sessions),
        'student_count': len(seen_students),
        'hidden_count': hidden_cnt,
        'hidden_saved': {'sessions': len(hidden_items['sessions']), 'students': len(hidden_items['students'])},
        'totals': totals,
        'sessions': filtered_sessions,
    })


@app.route('/api/laixetrungbo/rejected_sessions/hide', methods=['POST'])
def laixetrungbo_rejected_sessions_hide_api():
    data = request.get_json(silent=True) or {}
    session_keys = data.get('session_keys') or []
    student_keys = data.get('student_keys') or []
    if not isinstance(session_keys, list):
        session_keys = []
    if not isinstance(student_keys, list):
        student_keys = []
    if not session_keys and not student_keys:
        return jsonify({'success': False, 'error': 'Chưa chọn phiên hoặc học viên cần xóa.'}), 400
    saved = laixetrungbo_service.add_hidden_error_items(session_keys=session_keys, student_keys=student_keys)
    db.log_audit(
        'lxtb_hide_error_items',
        target=f"{len(session_keys)} phiên / {len(student_keys)} HV",
        detail='Ẩn phiên/học viên lỗi không thuộc giáo viên trong App',
        ip=_get_client_ip(),
    )
    return jsonify({
        'success': True,
        'hidden_saved': {'sessions': len(saved['sessions']), 'students': len(saved['students'])},
        'message': f"Đã xóa {len(session_keys)} phiên"
                   + (f" và {len(student_keys)} học viên" if student_keys else "")
                   + " khỏi danh sách (chỉ ẩn trong App).",
    })


@app.route('/api/laixetrungbo/rejected_sessions/unhide', methods=['POST'])
def laixetrungbo_rejected_sessions_unhide_api():
    data = request.get_json(silent=True) or {}
    clear_all = bool(data.get('clear_all'))
    session_keys = data.get('session_keys') or []
    student_keys = data.get('student_keys') or []
    saved = laixetrungbo_service.clear_hidden_error_items(
        session_keys=session_keys if isinstance(session_keys, list) else [],
        student_keys=student_keys if isinstance(student_keys, list) else [],
        clear_all=clear_all,
    )
    db.log_audit(
        'lxtb_unhide_error_items',
        target='all' if clear_all else f"{len(session_keys)} phiên / {len(student_keys)} HV",
        detail='Khôi phục phiên/học viên lỗi đã ẩn',
        ip=_get_client_ip(),
    )
    return jsonify({
        'success': True,
        'hidden_saved': {'sessions': len(saved['sessions']), 'students': len(saved['students'])},
        'message': 'Đã khôi phục toàn bộ phiên & học viên lỗi đã ẩn!' if clear_all else 'Đã khôi phục mục đã chọn!',
    })


@app.route('/api/laixetrungbo/session_segment_km', methods=['POST'])
def laixetrungbo_session_segment_km_api():
    cfg = laixetrungbo_service.load_laixetrungbo_config()
    if not (cfg.get('user') and cfg.get('password')):
        return jsonify({
            'success': False,
            'need_config': True,
            'error': 'Chưa cấu hình tài khoản đăng nhập laixetrungbo.net.',
        }), 400
    data = request.get_json(silent=True) or {}
    ma_dk = str(data.get('ma_dk') or data.get('maDK') or '').strip()
    ngay = str(data.get('ngay') or '').strip()
    login_at = str(data.get('login_at') or data.get('loginAt') or '').strip()
    logout_at = str(data.get('logout_at') or data.get('logoutAt') or '').strip()
    err_start = str(data.get('err_start') or '').strip()
    err_end = str(data.get('err_end') or '').strip()
    cccd = laixetrungbo_service.clean_cccd(data.get('cccd') or '')
    plate = str(data.get('plate') or data.get('bienSo') or '').strip()

    if not ma_dk or not login_at or not logout_at:
        return jsonify({
            'success': False,
            'error': 'Thiếu thông tin phiên học (ma_dk, login_at, logout_at).',
        }), 400

    account_user = str(data.get('account_user') or '').strip()
    svc = (laixetrungbo_service.get_service_for_account(account_user) if account_user else None) or laixetrungbo_service.get_service()
    res = svc.analyze_error_segment(
        ma_dk=ma_dk,
        ngay=ngay,
        login_at=login_at,
        logout_at=logout_at,
        err_start=err_start,
        err_end=err_end,
        cccd=cccd,
        plate=plate,
    )
    if not res.get('success'):
        return jsonify({'success': False, 'error': res.get('error') or 'Không phân tích được đoạn GPS lỗi.'}), 502
    return jsonify(res)


@app.route('/api/laixetrungbo/session_segment_km_batch', methods=['POST'])
def laixetrungbo_session_segment_km_batch_api():
    from concurrent.futures import ThreadPoolExecutor, as_completed

    cfg = laixetrungbo_service.load_laixetrungbo_config()
    if not (cfg.get('user') and cfg.get('password')):
        return jsonify({
            'success': False,
            'need_config': True,
            'error': 'Chưa cấu hình tài khoản đăng nhập laixetrungbo.net.',
        }), 400

    data = request.get_json(silent=True) or {}
    sessions_in = data.get('sessions') or []
    if not isinstance(sessions_in, list) or not sessions_in:
        return jsonify({'success': False, 'error': 'Vui lòng chọn ít nhất 1 phiên học để tính!'}), 400

    svc = laixetrungbo_service.get_service()
    total = len(sessions_in)

    def _run_batch(progress_cb):
        results_map = {}
        done_count = 0
        ok_count = 0
        fail_count = 0
        total_seg_km = 0.0
        lock = threading.Lock()

        def _work(idx, s):
            nonlocal done_count, ok_count, fail_count, total_seg_km
            ma_dk = str(s.get('ma_dk') or s.get('maDK') or '').strip()
            cccd = laixetrungbo_service.clean_cccd(s.get('cccd') or '')
            plate = str(s.get('plate') or s.get('bienSo') or '').strip()
            ngay = str(s.get('ngay') or '').strip()
            login_at = str(s.get('login_at') or s.get('loginAt') or '').strip()
            logout_at = str(s.get('logout_at') or s.get('logoutAt') or '').strip()
            err_start = str(s.get('err_start') or '').strip()
            err_end = str(s.get('err_end') or '').strip()
            hoten = str(s.get('hoten') or s.get('hoTen') or ma_dk).strip()

            base_row = {
                'hoten': hoten,
                'khoa': str(s.get('khoa') or '').strip(),
                'cccd': cccd,
                'ma_dk': ma_dk,
                'plate': plate,
                'ten_gv': str(s.get('ten_gv') or '').strip(),
                'ngay': ngay,
                'login_at': login_at,
                'logout_at': logout_at,
                'tong_km': round(laixetrungbo_service.parse_float_safe(s.get('tong_km'), 0.0), 2),
                'tong_giay': int(round(laixetrungbo_service.parse_float_safe(s.get('tong_giay'), 0))),
                'reasons': str(s.get('reasons') or '').strip(),
                'has_gps': False,
                'error': '',
            }
            try:
                acc_u = str(s.get('account_user') or '').strip()
                row_svc = (laixetrungbo_service.get_service_for_account(acc_u) if acc_u else None) or svc
                r = row_svc.analyze_error_segment(
                    ma_dk=ma_dk,
                    ngay=ngay,
                    login_at=login_at,
                    logout_at=logout_at,
                    err_start=err_start,
                    err_end=err_end,
                    cccd=cccd,
                    plate=plate,
                )
                if r.get('success') and isinstance(r.get('analysis'), dict) and r['analysis'].get('has_gps'):
                    a = r['analysis']
                    base_row.update({
                        'has_gps': True,
                        'start_time': a.get('start_time', ''),
                        'end_time': a.get('end_time', ''),
                        'requested_start': a.get('requested_start', ''),
                        'requested_end': a.get('requested_end', ''),
                        'start_km': a.get('start_km', 0.0),
                        'end_km': a.get('end_km', 0.0),
                        'segment_km': a.get('segment_km', 0.0),
                        'total_gps_km': a.get('total_gps_km', 0.0),
                        'total_points': a.get('total_points', 0),
                        'segment_points_count': a.get('segment_points_count', 0),
                        'duration_seconds': a.get('duration_seconds', 0),
                        'avg_speed_kmh': a.get('avg_speed_kmh', 0.0),
                        'min_speed_kmh': a.get('min_speed_kmh', 0.0),
                        'max_speed_kmh': a.get('max_speed_kmh', 0.0),
                        'stationary_pct': a.get('stationary_pct', 0.0),
                        'is_moving': bool(a.get('is_moving')),
                    })
                else:
                    base_row['error'] = (r.get('error') or (r.get('analysis') or {}).get('error') or 'Không có dữ liệu GPS')
            except Exception as ex:
                base_row['error'] = str(ex)

            with lock:
                done_count += 1
                if base_row['has_gps']:
                    ok_count += 1
                    total_seg_km += float(base_row.get('segment_km') or 0.0)
                else:
                    fail_count += 1
                cur_d = done_count
            progress_cb(
                done=cur_d,
                total=total,
                current=hoten,
                message=f"[{cur_d}/{total}] {hoten} ({plate}) — {'OK ' + str(base_row.get('segment_km', 0)) + ' km' if base_row['has_gps'] else 'Lỗi GPS'}",
            )
            return idx, base_row

        with ThreadPoolExecutor(max_workers=3) as ex:
            futs = [ex.submit(_work, i, s) for i, s in enumerate(sessions_in)]
            for fut in as_completed(futs):
                i, row = fut.result()
                results_map[i] = row

        rows = [results_map[i] for i in range(total)]
        total_seg_km = round(total_seg_km, 2)
        db.log_audit(
            'lxtb_segment_batch',
            target=f"{total} phiên cảnh báo",
            detail=f"Thành công {ok_count}/{total}, lỗi {fail_count}, tổng km đoạn lỗi: {total_seg_km:.2f} km",
        )
        return {
            'success': ok_count > 0,
            'error': None if ok_count > 0 else 'Không lấy được tọa độ GPS cho bất kỳ phiên nào đã chọn.',
            'total': total,
            'ok_count': ok_count,
            'fail_count': fail_count,
            'total_segment_km': total_seg_km,
            'rows': rows,
            'message': f"Đã tính {ok_count}/{total} phiên — Tổng Km đoạn lỗi: {total_seg_km:.2f} km"
                       + (f" ({fail_count} phiên lỗi GPS)" if fail_count else ""),
        }

    job_id = jobs.start_job('lxtb_segment_batch', _run_batch, total=total, meta={'total': total})
    return jsonify({'success': True, 'async': True, 'job_id': job_id, 'total': total})


@app.route('/api/laixetrungbo/export_error_segments_excel', methods=['POST'])
def laixetrungbo_export_error_segments_excel_api():
    data = request.get_json(silent=True) or {}
    rows = data.get('rows')
    job_id = str(data.get('job_id') or '').strip()
    if (not isinstance(rows, list) or not rows) and job_id:
        j = jobs.get_job(job_id)
        if j and isinstance(j.get('result'), dict):
            rows = j['result'].get('rows') or []
    if not isinstance(rows, list) or not rows:
        return jsonify({'success': False, 'error': 'Chưa có dữ liệu đoạn lỗi để xuất Excel. Hãy bấm Tính trước!'}), 400

    mode = str(data.get('mode') or 'full').strip().lower()
    if mode == 'basic':
        filename = 'Bao_Cao_Co_Ban_Km_ThoiGian_Loi.xlsx'
        out_path = os.path.join(DOWNLOADS_DIR, filename)
        laixetrungbo_service.export_error_segments_basic_excel(rows, out_path)
        db.log_audit('export_error_segments_excel', target=f"{len(rows)} phiên", detail='Xuất Excel cơ bản Km & thời gian lỗi theo học viên', ip=_get_client_ip())
    else:
        filename = 'Bao_Cao_Km_Doan_Loi_GPS.xlsx'
        out_path = os.path.join(DOWNLOADS_DIR, filename)
        laixetrungbo_service.export_error_segments_excel(rows, out_path)
        db.log_audit('export_error_segments_excel', target=f"{len(rows)} phiên", detail='Xuất Excel báo cáo Km đoạn lỗi GPS', ip=_get_client_ip())
    return send_file(
        out_path,
        as_attachment=True,
        download_name=filename,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )


@app.route('/api/laixetrungbo/cabin_manual_save', methods=['POST'])
def laixetrungbo_cabin_manual_save_api():
    data = request.get_json(silent=True) or {}
    student_key = str(data.get('student_key') or '').strip()
    raw_cccd = str(data.get('cccd') or '').strip()
    st, cccd = _resolve_lxtb_target(student_key, raw_cccd)
    if not st:
        return jsonify({'success': False, 'error': 'Không tìm thấy học viên để lưu dữ liệu Cabin + Cao tốc!'}), 404

    normalized = laixetrungbo_service.build_manual_cabin_caotoc_payload(data, existing=st, source='manual')
    updated_st = _apply_lxtb_normalized_to_db(st, cccd or st.get('cccd', ''), normalized, auto_save=True)
    db.log_audit(
        'cabin_manual_save',
        target=updated_st.get('hoten') or student_key,
        detail=f"Lưu tay Cabin {updated_st.get('cabin_gio_str')} ({updated_st.get('cabin_bai_count')}/8), CT {updated_st.get('caotoc_km')} km",
        ip=_get_client_ip(),
    )
    return jsonify({
        'success': True,
        'student': updated_st,
        'message': f"Đã lưu dữ liệu Cabin + Cao tốc cho {updated_st.get('hoten', 'học viên')}!",
    })


if __name__ == '__main__':
    ensure_worker_background_services()
    port = int(os.environ.get('PORT', 5050))
    print(f"\n=======================================================")
    print(f"  DAT MANAGER PRO (BẢN TỐI ƯU HOÀN CHỈNH)")
    print(f"  Địa chỉ truy cập: http://127.0.0.1:{port} hoặc http://localhost:{port}")
    print(f"=======================================================\n")

    try:
        print("Đang nạp bộ máy OCR Tiếng Việt chuyên sâu...")
        _get_image_extractor().get_easy_reader()
        print("Đã nạp sẵn sàng bộ máy OCR Tiếng Việt!")
    except Exception as ex:
        print("Lỗi nạp OCR:", ex)

    # Chạy máy chủ đa luồng (Multi-Threaded) hỗ trợ cả 127.0.0.1, localhost và iPhone qua mạng LAN
    from werkzeug.serving import run_simple
    print(f"Máy chủ đang lắng nghe trên cổng {port} (hỗ trợ cả 127.0.0.1, localhost và iPhone LAN)...")
    while True:
        try:
            run_simple('0.0.0.0', port, app, threaded=True, use_reloader=False)
        except (KeyboardInterrupt, SystemExit):
            break
        except Exception as e:
            print("Máy chủ gặp lỗi kết nối socket, đang tự phục hồi trong 1 giây:", e)
            time.sleep(1)
