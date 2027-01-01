import os
import sys
import re
import json
import time
import uuid
import base64
import ctypes
import unicodedata
import urllib.request
import urllib.parse
import requests
import threading
import random
import netrc
import traceback
from datetime import datetime, timezone

def strip_vietnamese_accents(s):
    if not s: return ''
    s = str(s).replace('Đ', 'D').replace('đ', 'd')
    nfkd = unicodedata.normalize('NFKD', s)
    return ''.join([c for c in nfkd if not unicodedata.combining(c)]).lower().strip()

_CONFIG_LOCK = threading.Lock()


def _save_discord_token_config(token, base_dir=None):
    """Lưu token Discord vào data/config.json một cách an toàn đa luồng."""
    if not token:
        return
    root_dir = base_dir or os.path.dirname(os.path.abspath(__file__))
    data_dir = os.path.join(root_dir, 'data')
    config_file = os.path.join(data_dir, 'config.json')
    with _CONFIG_LOCK:
        os.makedirs(data_dir, exist_ok=True)
        cfg_data = {}
        if os.path.exists(config_file):
            try:
                with open(config_file, 'r', encoding='utf-8') as rf:
                    cfg_data = json.load(rf) or {}
            except Exception:
                cfg_data = {}
        cfg_data['discord_token'] = token
        tmp_cf = f"{config_file}.{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            with open(tmp_cf, 'w', encoding='utf-8') as cf:
                json.dump(cfg_data, cf, ensure_ascii=False, indent=2)
            os.replace(tmp_cf, config_file)
        finally:
            if os.path.exists(tmp_cf):
                try:
                    os.remove(tmp_cf)
                except Exception:
                    pass

# Constants for Discord Server & Bot
GUILD_ID = "1100763300180017182"       # Trường CĐ Cơ điện - Xây dựng và Nông Lâm Trung Bộ
CHANNEL_ID = "1100763300180017185"     # Kênh tra cứu điều kiện DAT
APP_ID = "1376099961212502016"         # NLTB_Bot (BOT_KhaVy)

# Command Schemas (Đã đồng bộ trực tiếp từ Discord Application Command Index mới nhất)
CMD_DAT_ID = "1573173094867275821"
CMD_DAT_VER = "1573173098302152811"

CMD_PHIEN_ID = "1573173095735500833"
CMD_PHIEN_VER = "1573173098528768012"

CMD_LYTHUYET_ID = "1573173095735500832"
CMD_LYTHUYET_VER = "1573173098528768011"

CMD_CAPNHATKHOA_ID = "1573173094867275820"
CMD_CAPNHATKHOA_VER = "1573173098302152810"

CMD_XEONLINE_ID = "1573173096603713538"
CMD_XEONLINE_VER = "1573173098528768014"

CMD_DONGBO_ID = "1573173097115156596"
CMD_DONGBO_VER = "1573173098612662294"

CMD_DONGBOTC_ID = "1573173097115156598"
CMD_DONGBOTC_VER = "1573173098612662295"

CMD_CABIN_ID = "1573173094867275819"
CMD_CABIN_VER = "1573173098302152809"

CMD_DAYKHOA_ID = "1573173094867275823"
CMD_DAYKHOA_VER = "1573173098302152813"

CMD_KIEMTRAXE_ID = "1573173095735500830"
CMD_KIEMTRAXE_VER = "1573173098465992804"

CMD_DINHVIXE_ID = "1573173094867275825"
CMD_DINHVIXE_VER = "1573173098465992795"

CMD_DONGBOCABIN_ID = "1573173095211077643"
CMD_DONGBOCABIN_VER = "1573173098465992796"

CMD_DAYGIAOVIEN_ID = "1573173094867275822"
CMD_DAYGIAOVIEN_VER = "1573173098302152812"

CMD_TIMKHOA_ID = "1573173096603713537"
CMD_TIMKHOA_VER = "1573173098528768013"

# Anti-Detection: Discord Desktop Client Headers & Super Properties
DISCORD_SUPER_PROPERTIES = base64.b64encode(json.dumps({
    "os": "Windows",
    "browser": "Discord Client",
    "release_channel": "stable",
    "client_version": "1.0.9168",
    "os_version": "10.0.19045",
    "os_arch": "x64",
    "system_locale": "vi-VN",
    "client_build_number": 344837,
    "native_build_number": None,
    "client_event_source": None
}).encode('utf-8')).decode('utf-8')

DISCORD_DESKTOP_UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) discord/1.0.9168 Chrome/128.0.6613.186 Electron/32.2.7 Safari/537.36'

def get_discord_desktop_headers(token='', content_type='application/json'):
    """Tạo bộ headers chuẩn Discord Desktop Client đồng nhất cho mọi request."""
    h = {
        'Authorization': str(token or '').strip(),
        'User-Agent': DISCORD_DESKTOP_UA,
        'X-Super-Properties': DISCORD_SUPER_PROPERTIES,
        'X-Discord-Locale': 'vi',
        'X-Discord-Timezone': 'Asia/Ho_Chi_Minh'
    }
    if content_type:
        h['Content-Type'] = content_type
    return h



# Windows DPAPI decrypt (chỉ hỗ trợ trên Windows)
if sys.platform == 'win32':
    try:
        from ctypes import wintypes
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        class DATA_BLOB(ctypes.Structure):
            _fields_ = [('cbData', wintypes.DWORD), ('pbData', ctypes.POINTER(ctypes.c_byte))]

        def dpapi_decrypt(encrypted_bytes):
            crypt32 = ctypes.windll.crypt32
            blob_in = DATA_BLOB(len(encrypted_bytes), ctypes.cast(encrypted_bytes, ctypes.POINTER(ctypes.c_byte)))
            blob_out = DATA_BLOB()
            if crypt32.CryptUnprotectData(ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)):
                out_ptr = blob_out.pbData
                out_len = blob_out.cbData
                result = ctypes.string_at(out_ptr, out_len)
                ctypes.windll.kernel32.LocalFree(out_ptr)
                return result
            return None
    except Exception:
        def dpapi_decrypt(encrypted_bytes):
            return None
else:
    def dpapi_decrypt(encrypted_bytes):
        return None

def is_valid_discord_token(tok):
    """Kiểm tra token Discord có hợp lệ không. Chỉ từ chối khi Discord trả 401/403 rõ ràng."""
    if not tok or len(str(tok).strip()) < 20:
        return False
    try:
        req = urllib.request.Request(
            'https://discord.com/api/v9/users/@me',
            headers=get_discord_desktop_headers(tok, content_type=None)
        )
        with urllib.request.urlopen(req, timeout=3.5) as resp:
            return resp.status == 200
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return False
        # 429 hoặc 5xx tạm thời: vẫn giữ token để sử dụng
        return True
    except Exception:
        # Timeout hoặc lỗi mạng tạm thời trên Cloud: không vứt bỏ token hợp lệ
        return True

def auto_detect_discord_token():
    """Tự động trích xuất token Discord hợp lệ (hỗ trợ ENV, cache JSON và Windows DPAPI)."""
    is_cloud = bool(os.environ.get('RENDER') or os.environ.get('RENDER_EXTERNAL_URL') or os.environ.get('SPACE_ID') or os.environ.get('SPACE_HOST'))
    # 0. Kiểm tra biến môi trường DISCORD_TOKEN trên máy chủ Cloud
    env_token = os.environ.get('DISCORD_TOKEN', '').strip()
    if env_token:
        if is_cloud and len(env_token) >= 20:
            return env_token
        if is_valid_discord_token(env_token):
            return env_token
        else:
            print("[Discord Token] ⚠️ Biến môi trường DISCORD_TOKEN đã hết hạn (401). Đang chuyển sang tìm nguồn khác...")

    base_dir = os.path.dirname(os.path.abspath(__file__))
    config_file = os.path.join(base_dir, 'data', 'config.json')
    
    # 1. Thử lấy từ cache config.json
    if os.path.exists(config_file):
        try:
            with open(config_file, 'r', encoding='utf-8') as f:
                cfg = json.load(f)
            cached_token = cfg.get('discord_token')
            if cached_token and is_valid_discord_token(cached_token):
                return cached_token
        except Exception:
            pass

    # 2. Quét LevelDB qua DPAPI (chỉ chạy trên Windows)
    if sys.platform != 'win32':
        return None

    # Danh sách các nguồn quét khả dĩ: Discord App, Edge, Chrome
    scan_targets = [
        # (local_state, leveldb_dir, is_discord_app)
        (os.path.expandvars(r'%APPDATA%\discord\Local State'), os.path.expandvars(r'%APPDATA%\discord\Local Storage\leveldb'), True),
        (os.path.expandvars(r'%APPDATA%\discordcanary\Local State'), os.path.expandvars(r'%APPDATA%\discordcanary\Local Storage\leveldb'), True),
        (os.path.expandvars(r'%APPDATA%\discordptb\Local State'), os.path.expandvars(r'%APPDATA%\discordptb\Local Storage\leveldb'), True),
        (os.path.expandvars(r'%LOCALAPPDATA%\Microsoft\Edge\User Data\Local State'), os.path.expandvars(r'%LOCALAPPDATA%\Microsoft\Edge\User Data\Default\Local Storage\leveldb'), False),
        (os.path.expandvars(r'%LOCALAPPDATA%\Google\Chrome\User Data\Local State'), os.path.expandvars(r'%LOCALAPPDATA%\Google\Chrome\User Data\Default\Local Storage\leveldb'), False),
    ]

    for local_state_path, leveldb_dir, is_discord_app in scan_targets:
        if not (os.path.exists(local_state_path) and os.path.exists(leveldb_dir)):
            continue
        try:
            with open(local_state_path, 'r', encoding='utf-8') as f:
                ls = json.load(f)
            raw_key = base64.b64decode(ls['os_crypt']['encrypted_key'])[5:]
            master_key = dpapi_decrypt(raw_key)
            if not master_key:
                continue
            aesgcm = AESGCM(master_key)

            for fname in os.listdir(leveldb_dir):
                if not (fname.endswith('.ldb') or fname.endswith('.log')):
                    continue
                try:
                    with open(os.path.join(leveldb_dir, fname), 'rb') as f:
                        data = f.read()
                except Exception:
                    continue

                candidates = []
                # Nếu là Discord App: tìm dQw4w9WgXcQ:
                for m in re.findall(rb'dQw4w9WgXcQ:[^"\'\r\n\t ]+', data):
                    try:
                        payload = base64.b64decode(m.split(b'dQw4w9WgXcQ:')[1])
                        dec = aesgcm.decrypt(payload[3:15], payload[15:], None).decode('utf-8')
                        candidates.append(dec)
                    except Exception:
                        pass

                # Nếu là trình duyệt: tìm chuỗi token regex
                if not is_discord_app:
                    for m in re.findall(rb'[\w-]{24}\.[\w-]{6}\.[\w-]{27,}', data):
                        try:
                            candidates.append(m.decode('utf-8'))
                        except Exception:
                            pass

                for candidate in candidates:
                    try:
                        req = urllib.request.Request(
                            'https://discord.com/api/v9/users/@me',
                            headers={'Authorization': candidate, 'User-Agent': 'Mozilla/5.0'}
                        )
                        with urllib.request.urlopen(req, timeout=3) as resp:
                            if resp.status == 200:
                                _save_discord_token_config(candidate, base_dir=base_dir)
                                return candidate
                    except Exception:
                        pass
        except Exception:
            pass

    return None

class DiscordDATService:
    def __init__(self, token=None):
        self.token = token or auto_detect_discord_token()
        self.headers = {
            'Authorization': self.token or '',
            'Content-Type': 'application/json',
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) discord/1.0.9168 Chrome/128.0.6613.186 Electron/32.2.7 Safari/537.36',
            'X-Super-Properties': DISCORD_SUPER_PROPERTIES,
            'X-Discord-Locale': 'vi',
            'X-Discord-Timezone': 'Asia/Ho_Chi_Minh'
        }
        from urllib3.util.retry import Retry
        from requests.adapters import HTTPAdapter

        adapter = HTTPAdapter(
            pool_connections=15,
            pool_maxsize=30,
            max_retries=Retry(total=0)
        )
        self.session = requests.Session()
        self.session.trust_env = False
        self.session.mount('https://', adapter)
        self.session.mount('http://', adapter)
        self.session.headers.update(self.headers)
        self._thread_local = threading.local()
        self._is_cloud = bool(os.environ.get('RENDER') or os.environ.get('RENDER_EXTERNAL_URL') or os.environ.get('SPACE_ID') or os.environ.get('SPACE_HOST'))
        self._discord_hosts = (
            'https://discord.com/api/v9',
            'https://canary.discord.com/api/v9',
            'https://ptb.discord.com/api/v9',
        )
        self._active_host_idx = 0
        self._last_429_detail = None
        self.latest_msg_id = None
        self._latest_msg_ts = 0.0
        self._cached_conn_status = None
        self._cached_user_info = None
        self._last_conn_check = 0
        self._interaction_lock = threading.Lock()
        self._last_interaction_time = 0.0
        self._last_429_ts = 0.0
        self._last_query_trace = {}
        self._gw_session_id = None
        self._gw_token = None
        self._gw_pid = None
        self._gw_last_err = None
        self._gw_ready_ev = threading.Event()
        self._gw_lock = threading.Lock()
        self._gw_thread = None
        self._gw_msgs = {}
        self._gw_failed_nonces = {}
        self._gw_msg_cond = threading.Condition()
        self._rate_limit_until = 0.0
        self._rl_global_until = 0.0
        self._rl_messages_until = 0.0
        self._rl_interactions_until = 0.0
        self._msg_cache_lock = threading.Lock()
        self._msg_cache_data = []
        self._msg_cache_ts = 0.0
        self._msg_cache_limit = 0
        self._msg_inflight_ev = None
        self._msg_inflight_result = None
        self._in_flight_queries = {}
        self._in_flight_lock = threading.Lock()
        self._channel_cache = None
        self._channel_cache_ts = 0.0
        self._channel_cache_lock = threading.Lock()
        self._command_registry = {}
        self._last_cmd_refresh = 0.0
        self._registry_lock = threading.Lock()

    def _is_session_mocked(self, method_name):
        attr = getattr(self.session, method_name.lower(), None)
        return attr is not None and 'unittest.mock' in str(type(attr))

    DEFAULT_CLOUD_DISCORD_API_BASE = 'https://discord-api-relay.trungthang1999252.workers.dev/api/v9'

    def _get_custom_api_base(self):
        raw = (os.environ.get('DISCORD_API_BASE') or '').strip().rstrip('/')
        if raw.lower() in ('direct', 'off', 'none'):
            return ''
        if not raw:
            if getattr(self, '_is_cloud', False):
                return self.DEFAULT_CLOUD_DISCORD_API_BASE
            return ''
        if not raw.endswith('/api/v9'):
            if raw.endswith('/api'):
                raw = raw + '/v9'
            else:
                raw = raw + '/api/v9'
        return raw

    def _get_active_api_base(self):
        custom = self._get_custom_api_base()
        if custom:
            return custom
        hosts = getattr(self, '_discord_hosts', ('https://discord.com/api/v9',))
        idx = getattr(self, '_active_host_idx', 0) % len(hosts)
        return hosts[idx]

    def _rewrite_discord_url(self, url):
        prefix = 'https://discord.com/api/v9'
        if isinstance(url, str) and url.startswith(prefix):
            return self._get_active_api_base() + url[len(prefix):]
        return url

    def _get_thread_session(self):
        """Mỗi thread dùng Session riêng để tránh xung đột CookieJar/ConnectionPool của requests.Session."""
        if self._is_session_mocked('get') or self._is_session_mocked('post'):
            return self.session
        proxy_url = (os.environ.get('DISCORD_PROXY_URL') or '').strip()
        relay_secret = (os.environ.get('DISCORD_RELAY_SECRET') or '').strip()
        sess = getattr(self._thread_local, 'session', None)
        cur_proxy = getattr(self._thread_local, 'proxy_url', '')
        now_ts = time.time()
        last_used = getattr(self._thread_local, 'last_used_ts', 0.0)
        is_stale = sess is not None and (now_ts - last_used) > 25.0
        if sess is None or is_stale or sess.headers.get('Authorization') != (self.token or '') or cur_proxy != proxy_url:
            if sess is not None:
                try:
                    sess.close()
                except Exception:
                    pass
            from urllib3.util.retry import Retry
            from requests.adapters import HTTPAdapter
            sess = requests.Session()
            sess.trust_env = False
            if proxy_url:
                sess.proxies = {'http': proxy_url, 'https': proxy_url}
            adapter = HTTPAdapter(
                pool_connections=8,
                pool_maxsize=8,
                max_retries=Retry(total=0)
            )
            sess.mount('https://', adapter)
            sess.mount('http://', adapter)
            sess.headers.update(self.headers)
            sess.headers['Authorization'] = self.token or ''
            if relay_secret:
                sess.headers['X-Relay-Secret'] = relay_secret
            self._thread_local.session = sess
            self._thread_local.proxy_url = proxy_url
        self._thread_local.last_used_ts = now_ts
        return sess

    def _reset_thread_session(self):
        sess = getattr(self._thread_local, 'session', None)
        if sess is not None:
            try:
                sess.close()
            except Exception:
                pass
            self._thread_local.session = None
        self._thread_local.last_used_ts = 0.0

    @staticmethod
    def _is_transient_conn_error(exc):
        if isinstance(exc, requests.exceptions.Timeout):
            return False
        if isinstance(exc, (requests.exceptions.ConnectionError, requests.exceptions.ChunkedEncodingError)):
            return True
        msg = str(exc)
        return (
            'RemoteDisconnected' in msg
            or 'Connection aborted' in msg
            or 'ConnectionResetError' in msg
        )

    @classmethod
    def _format_send_error(cls, exc):
        if isinstance(exc, requests.exceptions.Timeout):
            return 'Kết nối tới Discord phản hồi quá chậm (timeout). Vui lòng thử lại!'
        if cls._is_transient_conn_error(exc):
            return 'Kết nối tới máy chủ Discord tạm thời bị ngắt. Vui lòng thử lại sau vài giây!'
        return str(exc)

    def _http_request(self, method, url, wall_timeout=6.0, bypass_relay=False, max_conn_retries=2, **kwargs):
        """
        Thực thi HTTP request với giới hạn thời gian tuyệt đối (wall-clock deadline).
        Tự động định tuyến qua DISCORD_API_BASE (Cloudflare Worker/Vercel Relay), Proxy hoặc xoay host dự phòng.
        """
        eff_url = url if bypass_relay else self._rewrite_discord_url(url)
        m_low = method.lower()
        if self._is_session_mocked(m_low):
            fn = getattr(self.session, m_low)
            return fn(eff_url, **kwargs)

        def _run_once(target_url):
            sess = self._get_thread_session()
            done_ev = threading.Event()
            result_box = [None, None]  # [response, exception]
            worker_ident = [None]

            def _worker():
                worker_ident[0] = threading.get_ident()
                try:
                    result_box[0] = sess.request(method.upper(), target_url, **kwargs)
                except Exception as ex:
                    result_box[1] = ex
                finally:
                    done_ev.set()

            t = threading.Thread(target=_worker, daemon=True, name="DiscordHTTP")
            t.start()

            if not done_ev.wait(timeout=wall_timeout):
                # Ghi lại stack trace chính xác của thread bị kẹt để chẩn đoán nếu xảy ra trên Cloud
                try:
                    wid = worker_ident[0]
                    frame = sys._current_frames().get(wid) if wid else None
                    stack_str = "".join(traceback.format_stack(frame)) if frame else "no_frame"
                    print(f"[DAT Trace] WALL TIMEOUT {wall_timeout}s on {method.upper()} {target_url}\n{stack_str}", flush=True)
                except Exception:
                    pass
                # Hủy bỏ session của thread hiện tại để không tái sử dụng socket/pool lỗi và giải phóng pool
                self._reset_thread_session()
                raise requests.exceptions.Timeout(f"Discord HTTP wall-timeout after {wall_timeout}s")

            if result_box[1] is not None:
                self._reset_thread_session()
                return None, result_box[1]
            self._thread_local.last_used_ts = time.time()
            return result_box[0], None

        total_retries = max(0, int(max_conn_retries))
        last_exc = None
        for attempt in range(1 + total_retries):
            resp, exc = _run_once(eff_url)
            if exc is None:
                return resp
            last_exc = exc
            if not self._is_transient_conn_error(exc):
                raise exc
            if attempt < total_retries:
                time.sleep(0.15 * (attempt + 1))
                continue

        if not bypass_relay and eff_url != url:
            resp, fallback_exc = _run_once(url)
            if fallback_exc is None:
                return resp
            last_exc = fallback_exc

        raise last_exc

    def set_token(self, token):
        changed = (str(token or '').strip() != str(self.token or '').strip())
        self.token = token
        self.headers['Authorization'] = token
        self.session.headers['Authorization'] = token
        self.session.headers['X-Super-Properties'] = DISCORD_SUPER_PROPERTIES
        self.session.headers['X-Discord-Locale'] = 'vi'
        self.session.headers['X-Discord-Timezone'] = 'Asia/Ho_Chi_Minh'
        if changed:
            self._cached_conn_status = None
            self._cached_user_info = None
            self._last_conn_check = 0
            self._gw_session_id = None
            self._gw_ready_ev.clear()
            with self._gw_msg_cond:
                self._gw_msgs.clear()
                self._gw_failed_nonces.clear()
                self._gw_msg_cond.notify_all()
        # Cập nhật cache an toàn
        _save_discord_token_config(token)

    def get_recent_messages_cached(self, limit=10, max_age=3.0):
        """Cache các tin nhắn gần nhất trong 1.5s để nhiều luồng tra cứu cùng lúc không làm ngập Discord."""
        now = time.time()
        with self._channel_cache_lock:
            if self._channel_cache and (now - self._channel_cache_ts < max_age) and len(self._channel_cache) >= limit:
                return self._channel_cache[:limit]
        try:
            r = self._http_request('GET', f"https://discord.com/api/v9/channels/{CHANNEL_ID}/messages?limit={limit}", timeout=(2.5, 6.0), wall_timeout=8.0)
            if r.status_code == 200:
                msgs = r.json()
                if isinstance(msgs, list):
                    with self._channel_cache_lock:
                        self._channel_cache = msgs
                        self._channel_cache_ts = time.time()
                    return msgs
        except Exception:
            pass
        with self._channel_cache_lock:
            return self._channel_cache[:limit] if self._channel_cache else []

    
    def refresh_command_index(self):
        """Tự động fetch danh mục lệnh mới nhất từ Discord API (application-command-index)."""
        with self._registry_lock:
            try:
                url = f"https://discord.com/api/v9/guilds/{GUILD_ID}/application-command-index"
                r = self._http_request('GET', url, timeout=(2.5, 6.5), wall_timeout=8.5)
                if r.status_code == 200:
                    d = r.json()
                    if not isinstance(d, dict):
                        return False
                    cmds = d.get('application_commands', [])
                    for c in cmds:
                        name = c.get('name')
                        if name:
                            self._command_registry[name] = {
                                'id': str(c.get('id')),
                                'version': str(c.get('version')),
                                'options': c.get('options', [])
                            }
                    self._last_cmd_refresh = time.time()
                    print(f"[DiscordService] Đã tự động nạp {len(self._command_registry)} lệnh từ application-command-index!")
                    return True
            except Exception as e:
                print(f"[DiscordService] Lỗi khi refresh_command_index: {e}")
        return False

    def get_command_info(self, cmd_name):
        """Lấy ID và Version của lệnh (ưu tiên bộ đệm động, dùng fallback tức thì và làm mới ngầm)."""
        if not self._command_registry or (time.time() - self._last_cmd_refresh > 1800):
            if not getattr(self, '_refreshing_commands', False):
                self._refreshing_commands = True
                def _bg_refresh():
                    try:
                        self.refresh_command_index()
                    finally:
                        self._refreshing_commands = False
                threading.Thread(target=_bg_refresh, daemon=True).start()

        with self._registry_lock:
            info = self._command_registry.get(cmd_name)
            if info:
                return info['id'], info['version']

        # Fallback constants (trả về tức thì 0ms, không block luồng tra cứu)
        defaults = {
            'dat': (CMD_DAT_ID, CMD_DAT_VER),
            'phien': (CMD_PHIEN_ID, CMD_PHIEN_VER),
            'lythuyet': (CMD_LYTHUYET_ID, CMD_LYTHUYET_VER),
            'capnhatkhoa': (CMD_CAPNHATKHOA_ID, CMD_CAPNHATKHOA_VER),
            'cabin': (CMD_CABIN_ID, CMD_CABIN_VER),
            'daykhoa': (CMD_DAYKHOA_ID, CMD_DAYKHOA_VER),
            'kiemtraxe': (CMD_KIEMTRAXE_ID, CMD_KIEMTRAXE_VER),
            'dinhvixe': (CMD_DINHVIXE_ID, CMD_DINHVIXE_VER),
            'dongbocabin': (CMD_DONGBOCABIN_ID, CMD_DONGBOCABIN_VER),
            'daygiaovien': (CMD_DAYGIAOVIEN_ID, CMD_DAYGIAOVIEN_VER),
            'timkhoa': (CMD_TIMKHOA_ID, CMD_TIMKHOA_VER),
            'xeonline': (CMD_XEONLINE_ID, CMD_XEONLINE_VER),
            'dongbo': (CMD_DONGBO_ID, CMD_DONGBO_VER),
            'dongbotc': (CMD_DONGBOTC_ID, CMD_DONGBOTC_VER),
        }
        if cmd_name in defaults:
            return defaults[cmd_name]

        tok = str(self.token or '').strip()
        if len(tok) >= 30 and not self._is_session_mocked('get'):
            self.refresh_command_index()
            with self._registry_lock:
                info = self._command_registry.get(cmd_name)
                if info:
                    return info['id'], info['version']

        return (CMD_DAT_ID, CMD_DAT_VER)

    def _ensure_gateway_session_id(self, wait_sec=4.5):
        """Giữ 1 kết nối Discord Gateway nhẹ ở nền để lấy session_id thật (tránh bị Discord silent-drop interaction)."""
        tok = str(self.token or '').strip()
        if not tok or len(tok) < 30:
            return None
        if self._is_session_mocked('get') or self._is_session_mocked('post'):
            return None
        cur_pid = os.getpid()
        with self._gw_lock:
            if self._gw_pid != cur_pid:
                self._gw_pid = cur_pid
                self._gw_session_id = None
                self._gw_thread = None
                self._gw_last_err = None
                self._gw_ready_ev.clear()
            if self._gw_session_id and self._gw_token == tok and self._gw_thread and self._gw_thread.is_alive():
                return self._gw_session_id
            if self._gw_token != tok or not self._gw_thread or not self._gw_thread.is_alive():
                self._gw_token = tok
                self._gw_session_id = None
                self._gw_last_err = None
                self._gw_ready_ev.clear()

                def _gw_runner(target_tok, target_pid):
                    import asyncio
                    try:
                        import websockets
                    except ImportError as imp_err:
                        self._gw_last_err = f"ImportError:{imp_err}"
                        return

                    async def _loop():
                        while self._gw_token == target_tok and self._gw_pid == target_pid:
                            try:
                                async with websockets.connect(
                                    'wss://gateway.discord.gg/?v=9&encoding=json',
                                    max_size=None,
                                    open_timeout=8,
                                    close_timeout=3,
                                ) as ws:
                                    hello_raw = await asyncio.wait_for(ws.recv(), timeout=8)
                                    hello = json.loads(hello_raw)
                                    hb_sec = max(10.0, float((hello.get('d') or {}).get('heartbeat_interval', 41250)) / 1000.0)
                                    await ws.send(json.dumps({
                                        'op': 2,
                                        'd': {
                                            'token': target_tok,
                                            'capabilities': 0,
                                            'large_threshold': 50,
                                            'properties': {
                                                'os': 'Windows',
                                                'browser': 'Discord Client',
                                                'release_channel': 'stable',
                                                'client_version': '1.0.9168',
                                                'os_version': '10.0.19045',
                                                'os_arch': 'x64',
                                                'system_locale': 'vi-VN',
                                                'client_build_number': 344837,
                                            },
                                            'compress': False,
                                        }
                                    }))
                                    last_hb = time.time()
                                    last_seq = None
                                    while self._gw_token == target_tok and self._gw_pid == target_pid:
                                        now_t = time.time()
                                        if now_t - last_hb >= hb_sec * 0.85:
                                            await ws.send(json.dumps({'op': 1, 'd': last_seq}))
                                            last_hb = now_t
                                        try:
                                            raw = await asyncio.wait_for(ws.recv(), timeout=min(5.0, hb_sec * 0.5))
                                            pkt = json.loads(raw)
                                            if pkt.get('s') is not None:
                                                last_seq = pkt.get('s')
                                            if pkt.get('op') == 1:
                                                await ws.send(json.dumps({'op': 1, 'd': last_seq}))
                                            elif pkt.get('op') in (7, 9):
                                                self._gw_session_id = None
                                                self._gw_ready_ev.clear()
                                                break
                                            elif pkt.get('t') == 'READY':
                                                sid = (pkt.get('d') or {}).get('session_id')
                                                if sid:
                                                    self._gw_session_id = sid
                                                    self._gw_last_err = None
                                                    self._gw_ready_ev.set()
                                            elif pkt.get('t') in ('MESSAGE_CREATE', 'MESSAGE_UPDATE'):
                                                d = pkt.get('d') or {}
                                                if str(d.get('channel_id') or '') == str(CHANNEL_ID):
                                                    mid = str(d.get('id') or '')
                                                    if mid:
                                                        with self._gw_msg_cond:
                                                            if pkt.get('t') == 'MESSAGE_UPDATE' and mid in self._gw_msgs:
                                                                merged = dict(self._gw_msgs[mid])
                                                                merged.update(d)
                                                                self._gw_msgs[mid] = merged
                                                            else:
                                                                self._gw_msgs[mid] = d
                                                            if len(self._gw_msgs) > 60:
                                                                oldest_keys = sorted(self._gw_msgs.keys(), key=lambda x: int(x) if x.isdigit() else 0)[:-60]
                                                                for ok in oldest_keys:
                                                                    self._gw_msgs.pop(ok, None)
                                                            self._gw_msg_cond.notify_all()
                                            elif pkt.get('t') == 'INTERACTION_FAILURE':
                                                d = pkt.get('d') or {}
                                                n_val = str(d.get('nonce') or '')
                                                if n_val:
                                                    with self._gw_msg_cond:
                                                        self._gw_failed_nonces[n_val] = d.get('reason_code')
                                                        if len(self._gw_failed_nonces) > 50:
                                                            self._gw_failed_nonces.clear()
                                                        self._gw_msg_cond.notify_all()
                                        except asyncio.TimeoutError:
                                            continue
                            except Exception as gw_ex:
                                self._gw_last_err = str(gw_ex)
                                self._gw_session_id = None
                                self._gw_ready_ev.clear()
                                if self._gw_token != target_tok or self._gw_pid != target_pid:
                                    break
                                await asyncio.sleep(2.5)

                    try:
                        asyncio.run(_loop())
                    except Exception as run_ex:
                        self._gw_last_err = str(run_ex)

                self._gw_thread = threading.Thread(target=_gw_runner, args=(tok, cur_pid), daemon=True, name="DiscordGateway")
                self._gw_thread.start()

        if wait_sec and wait_sec > 0:
            self._gw_ready_ev.wait(timeout=wait_sec)
        return self._gw_session_id

    def _get_gw_messages_since(self, after_id):
        """Lấy danh sách tin nhắn mới hơn after_id đã nhận realtime qua Gateway WebSocket."""
        with self._gw_msg_cond:
            return [m for mid, m in self._gw_msgs.items() if self._is_newer_msg(mid, after_id)]

    def get_gateway_diagnostics(self):
        """Trả về thông tin chẩn đoán trạng thái kết nối Discord Gateway WebSocket."""
        return {
            'alive': bool(self._gw_thread and self._gw_thread.is_alive()),
            'has_session': bool(self._gw_session_id),
            'last_err': self._gw_last_err,
            'cached_msgs': len(self._gw_msgs),
            'failed_nonces': len(self._gw_failed_nonces),
        }

    def build_interaction_payload(self, cmd_name, options, extra_data=None):
        """
        Xây dựng payload chuẩn xác 100% theo giao thức Discord Client interactions:
        - Tự động sinh snowflake nonce duy nhất từ timestamp hiện tại + random jitter
        - Dùng session_id thật từ Discord Gateway (nếu có) để tránh bị Discord silent-drop interaction
        - Bao gồm application_id, guild_id, channel_id, analytics_location và section_name
        - QUAN TRỌNG NHẤT: Bắt buộc nhúng 'guild_id' vào bên trong object 'data' (nếu thiếu, Discord trả về lỗi 400 - mã 10005 Tích Hợp Không Xác Định)
        """
        cmd_id, cmd_ver = self.get_command_info(cmd_name)
        nonce = str((int(time.time() * 1000 - 1420070400000) << 22) | random.randint(0, 4194303))
        real_sid = self._ensure_gateway_session_id(wait_sec=4.5)
        data = {
            'version': str(cmd_ver),
            'id': str(cmd_id),
            'name': cmd_name,
            'type': 1,
            'guild_id': GUILD_ID,
            'options': options
        }
        if extra_data:
            data.update(extra_data)

        payload = {
            'type': 2,
            'application_id': APP_ID,
            'guild_id': GUILD_ID,
            'channel_id': CHANNEL_ID,
            'session_id': real_sid or uuid.uuid4().hex,
            'nonce': nonce,
            'analytics_location': 'slash_ui',
            'section_name': 'NLTB_Bot',
            'data': data
        }
        return payload

    def _get_anchor_msg_id(self, max_age_sec=15.0):
        """Lấy ID tin nhắn mới nhất làm mốc ?after=, ưu tiên dùng cache nếu còn mới để tiết kiệm 1 HTTP GET."""
        eff_age = max(max_age_sec, 120.0) if getattr(self, '_is_cloud', False) else max_age_sec
        now_ts = time.time()
        if self.latest_msg_id and (now_ts - getattr(self, '_latest_msg_ts', 0.0) < eff_age):
            return self.latest_msg_id
        try:
            st_c, msgs, _ = self._fetch_channel_messages(
                limit=1,
                max_cache_age=eff_age,
                timeout=(2.5, 6.0),
                wall_timeout=8.0,
                max_429_wait=4.0,
            )
            if st_c == 200 and msgs:
                mid = msgs[0].get('id')
                if mid:
                    return mid
        except Exception:
            pass
        return self.latest_msg_id

    def _adaptive_poll_sleep(self, elapsed):
        """
        Nhịp chờ poll thích ứng: bắt phản hồi tức thì ở những giây đầu, giãn dần khi chờ lâu,
        kèm jitter ngẫu nhiên và tự động phanh (+0.8s) nếu gần đây gặp 429 để bảo vệ tài khoản.
        """
        recent_429_guard = 0.8 if (time.time() - getattr(self, '_last_429_ts', 0.0) < 180.0) else 0.0
        if getattr(self, '_is_cloud', False):
            if elapsed < 5.0:
                time.sleep(0.45 + recent_429_guard + random.uniform(0.05, 0.12))
            elif elapsed < 15.0:
                time.sleep(0.80 + recent_429_guard + random.uniform(0.08, 0.18))
            else:
                time.sleep(1.20 + recent_429_guard + random.uniform(0.10, 0.25))
            return
        if elapsed < 3.0:
            time.sleep(0.25 + recent_429_guard + random.uniform(0.03, 0.08))
        elif elapsed < 10.0:
            time.sleep(0.45 + recent_429_guard + random.uniform(0.05, 0.12))
        else:
            time.sleep(0.75 + recent_429_guard + random.uniform(0.08, 0.18))

    def _observe_rate_limit_headers(self, resp, bucket='messages'):
        """Chủ động đọc header X-RateLimit-* của Discord để tự giãn nhịp TRƯỚC khi đâm vào 429."""
        try:
            hdrs = getattr(resp, 'headers', None)
            if not hdrs or not hasattr(hdrs, 'get'):
                return
            rem_raw = hdrs.get('X-RateLimit-Remaining') or hdrs.get('x-ratelimit-remaining')
            rst_raw = hdrs.get('X-RateLimit-Reset-After') or hdrs.get('x-ratelimit-reset-after')
            if rem_raw is None or rst_raw is None:
                return
            rem = int(float(rem_raw))
            rst = float(rst_raw)
            if rem <= 0 and rst > 0:
                until_ts = time.time() + min(rst, 60.0) + 0.15
                if bucket == 'interactions':
                    self._rl_interactions_until = max(getattr(self, '_rl_interactions_until', 0.0), until_ts)
                else:
                    self._rl_messages_until = max(getattr(self, '_rl_messages_until', 0.0), until_ts)
        except Exception:
            pass

    def _get_bucket_cooldown(self, bucket='messages'):
        """Trả về số giây cần chờ trước khi gọi tiếp route `bucket` (tính cả global cooldown)."""
        now_ts = time.time()
        g_until = max(getattr(self, '_rl_global_until', 0.0), getattr(self, '_rate_limit_until', 0.0))
        if bucket == 'interactions':
            b_until = getattr(self, '_rl_interactions_until', 0.0)
        elif bucket == 'messages':
            b_until = getattr(self, '_rl_messages_until', 0.0)
        else:
            b_until = 0.0
        return max(0.0, max(g_until, b_until) - now_ts)

    def _fetch_channel_messages(self, limit=25, max_cache_age=None, timeout=(2.5, 6.5), wall_timeout=8.5, max_429_wait=12.0):
        """
        Gom yêu cầu GET /messages (Single-Flight Coalescing + Short TTL Cache):
        - Nhiều thread/nút làm mới cùng chờ kết quả chỉ phát sinh ĐÚNG 1 HTTP GET trong mỗi cửa sổ cache.
        - Tự động chờ êm ái nếu gặp 429 ngắn (<= max_429_wait) thay vì ném lỗi ra giao diện.
        Trả về tuple (status_code, messages_list, retry_after_sec).
        """
        is_cloud = getattr(self, '_is_cloud', False)
        has_relay = bool(self._get_custom_api_base())
        if max_cache_age is None:
            # Gom GET an toàn: tối đa ~1 GET / 0.75s khi dùng Relay (1.15s nếu Cloud trực tiếp, 0.45s trên Local)
            max_cache_age = 0.75 if (is_cloud and has_relay) else (1.15 if is_cloud else 0.45)

        # Kiểm tra cache tươi & gom yêu cầu đang chạy (single-flight)
        leader = False
        wait_ev = None
        with self._msg_cache_lock:
            now_ts = time.time()
            if (
                max_cache_age > 0
                and self._msg_cache_data
                and (now_ts - self._msg_cache_ts) <= max_cache_age
                and self._msg_cache_limit >= limit
            ):
                return 200, list(self._msg_cache_data[:limit]), 0.0
            if self._msg_inflight_ev is not None:
                wait_ev = self._msg_inflight_ev
            else:
                self._msg_inflight_ev = threading.Event()
                self._msg_inflight_result = None
                leader = True

        if not leader and wait_ev is not None:
            wait_ev.wait(timeout=max(wall_timeout + 1.5, 5.0))
            with self._msg_cache_lock:
                res = self._msg_inflight_result
                if res is not None:
                    st_code, data_list, ra_sec = res
                    if st_code == 200:
                        return 200, list(data_list[:limit]), 0.0
                    return st_code, [], ra_sec
                if self._msg_cache_data and (time.time() - self._msg_cache_ts) <= max(max_cache_age, 2.0):
                    return 200, list(self._msg_cache_data[:limit]), 0.0
            # Nếu leader quá hạn không trả kết quả, tự chạy độc lập
            return self._fetch_channel_messages(
                limit=limit,
                max_cache_age=0.0,
                timeout=timeout,
                wall_timeout=wall_timeout,
                max_429_wait=max_429_wait,
            )

        fetch_limit = max(limit, 25 if is_cloud else limit)
        result_tuple = (0, [], 0.0)
        try:
            # Kiểm tra cooldown chủ động cho bucket messages
            cd = self._get_bucket_cooldown('messages')
            if cd > 0:
                if cd <= max_429_wait:
                    time.sleep(cd + 0.25)
                else:
                    result_tuple = (429, [], cd)
                    return result_tuple

            url = f"https://discord.com/api/v9/channels/{CHANNEL_ID}/messages?limit={fetch_limit}"
            attempts = 0
            while attempts < 2:
                attempts += 1
                r = self._http_request('GET', url, timeout=timeout, wall_timeout=wall_timeout)
                self._observe_rate_limit_headers(r, bucket='messages')
                if r.status_code == 200:
                    msgs = r.json()
                    if isinstance(msgs, list):
                        if msgs and msgs[0].get('id'):
                            self.latest_msg_id = msgs[0].get('id')
                            self._latest_msg_ts = time.time()
                        with self._msg_cache_lock:
                            self._msg_cache_data = list(msgs)
                            self._msg_cache_ts = time.time()
                            self._msg_cache_limit = fetch_limit
                        result_tuple = (200, list(msgs[:limit]), 0.0)
                    else:
                        result_tuple = (200, [], 0.0)
                    return result_tuple
                elif r.status_code == 429:
                    ra = self._record_429(r, bucket='messages')
                    if attempts < 2 and ra <= max_429_wait:
                        time.sleep(ra + 0.30)
                        continue
                    result_tuple = (429, [], ra)
                    return result_tuple
                else:
                    result_tuple = (r.status_code, [], 0.0)
                    return result_tuple
        except Exception:
            result_tuple = (0, [], 0.0)
        finally:
            if leader:
                with self._msg_cache_lock:
                    self._msg_inflight_result = result_tuple
                    ev = self._msg_inflight_ev
                    self._msg_inflight_ev = None
                    if ev is not None:
                        ev.set()
        return result_tuple

    def send_interaction(self, payload, timeout=(3.5, 10.5), max_retry_wait=15.0, bypass_relay=False):
        """
        Gửi lệnh interaction tới Discord API kèm cơ chế điều tiết nhịp & tự phục hồi 429:
        - Đặt slot thời gian dưới lock rồi nhả lock trước khi sleep/POST để tránh nghẽn đa luồng
        - Chủ động tôn trọng X-RateLimit-* và tự chờ/thử lại tối đa 2 lần nếu gặp 429 ngắn (<= max_retry_wait)
        """
        interaction_url = 'https://discord.com/api/v9/interactions'
        is_cloud = getattr(self, '_is_cloud', False)
        has_relay = bool(self._get_custom_api_base())

        # Nếu bucket interactions đang trong cooldown ngắn, chờ êm ái trước khi đặt slot
        cd = self._get_bucket_cooldown('interactions')
        if cd > 0 and cd <= max_retry_wait:
            time.sleep(cd + 0.25)

        with self._interaction_lock:
            now_ts = time.time()
            # Lệnh đơn lẻ đầu tiên bay đi ngay lập tức (0ms chờ); các lệnh dồn liên tiếp giãn nhịp tự nhiên an toàn
            base_gap = 0.55 if has_relay else (0.85 if is_cloud else 0.45)
            safety_extra = (1.2 if is_cloud else 0.6) if (now_ts - getattr(self, '_last_429_ts', 0.0) < 180.0) else 0.0
            min_gap = base_gap + safety_extra + random.uniform(0.08, 0.20)
            target_ts = max(now_ts, self._last_interaction_time + min_gap)
            self._last_interaction_time = target_ts
        wait_sec = target_ts - time.time()
        if wait_sec > 0:
            time.sleep(wait_sec)

        resp = self._http_request('POST', interaction_url, json=payload, timeout=timeout, wall_timeout=12.5, bypass_relay=bypass_relay)
        self._observe_rate_limit_headers(resp, bucket='interactions')

        if resp.status_code == 401:
            self._cached_conn_status = False
            self._cached_user_info = None
            self._last_conn_check = time.time()
        elif resp.status_code in (200, 204):
            self._cached_conn_status = True
            self._last_conn_check = time.time()

        retry_count = 0
        while resp.status_code == 429 and retry_count < 2:
            retry_after = self._record_429(resp, bucket='interactions')
            if retry_after > max_retry_wait:
                break
            retry_count += 1
            time.sleep(retry_after + 0.35)
            with self._interaction_lock:
                self._last_interaction_time = max(time.time(), self._last_interaction_time)
            resp = self._http_request('POST', interaction_url, json=payload, timeout=timeout, wall_timeout=12.5, bypass_relay=bypass_relay)
            self._observe_rate_limit_headers(resp, bucket='interactions')
            if resp.status_code in (200, 204):
                self._cached_conn_status = True
                self._last_conn_check = time.time()
        if resp.status_code == 429:
            self._record_429(resp, bucket='interactions')
        return resp

    def _record_429(self, resp, bucket='global'):
        """Ghi nhận mốc giới hạn 429 từ Discord/Cloudflare (an toàn với cả JSON lẫn HTML 429)."""
        now_ts = time.time()
        self._last_429_ts = now_ts
        retry_after = 5.0
        is_global = (bucket == 'global')
        parsed_json = False
        try:
            data = resp.json()
            if isinstance(data, dict):
                parsed_json = True
                if data.get('retry_after') is not None:
                    retry_after = float(data.get('retry_after'))
                if data.get('global') is True:
                    is_global = True
        except Exception:
            # Cloudflare 429 thường trả HTML không phải JSON -> coi là IP-level global 429
            is_global = True

        if not parsed_json or retry_after <= 0:
            try:
                hdrs = getattr(resp, 'headers', None)
                if hdrs and hasattr(hdrs, 'get'):
                    hdr_ra = hdrs.get('Retry-After') or hdrs.get('retry-after') or hdrs.get('X-RateLimit-Reset-After')
                    if hdr_ra:
                        retry_after = float(hdr_ra)
                    if str(hdrs.get('X-RateLimit-Global') or '').lower() == 'true':
                        is_global = True
            except Exception:
                pass

        retry_after = max(0.05, min(retry_after, 120.0))
        until_ts = now_ts + retry_after
        if is_global:
            self._rl_global_until = max(getattr(self, '_rl_global_until', 0.0), until_ts)
            self._rate_limit_until = max(getattr(self, '_rate_limit_until', 0.0), until_ts)
        elif bucket == 'interactions':
            self._rl_interactions_until = max(getattr(self, '_rl_interactions_until', 0.0), until_ts)
        elif bucket == 'messages':
            self._rl_messages_until = max(getattr(self, '_rl_messages_until', 0.0), until_ts)
        else:
            self._rate_limit_until = max(getattr(self, '_rate_limit_until', 0.0), until_ts)

        # Ghi nhận chi tiết nguyên nhân 429 (Cloudflare HTML 1015 vs Discord JSON) để chẩn đoán chính xác
        try:
            raw_txt = str(getattr(resp, 'text', '') or '')
            clean_snip = re.sub(r'<[^>]+>', ' ', raw_txt)
            clean_snip = re.sub(r'\s+', ' ', clean_snip).strip()[:160]
        except Exception:
            clean_snip = ''
        self._last_429_detail = {
            'type': 'discord_json_429' if parsed_json else 'cloudflare_html_429',
            'bucket': bucket,
            'global': bool(is_global),
            'retry_after': round(retry_after, 2),
            'host': self._get_active_api_base(),
            'snippet': clean_snip,
            'time': time.strftime('%Y-%m-%d %H:%M:%S'),
        }

        # Nếu chưa cấu hình Relay riêng, tự động xoay sang host chính chủ dự phòng (canary/ptb) cho lần thử kế tiếp
        if not self._get_custom_api_base():
            hosts = getattr(self, '_discord_hosts', ())
            if len(hosts) > 1:
                self._active_host_idx = (getattr(self, '_active_host_idx', 0) + 1) % len(hosts)
        return retry_after

    @staticmethod
    def _is_newer_msg(mid, latest_id):
        if not mid:
            return False
        if latest_id is None:
            return True
        try:
            return int(mid) > int(latest_id)
        except (TypeError, ValueError):
            return str(mid) > str(latest_id)

    @staticmethod
    def _build_poll_url(after_id, limit=10, fallback_limit=5):
        if after_id:
            return f"https://discord.com/api/v9/channels/{CHANNEL_ID}/messages?after={after_id}&limit={limit}"
        return f"https://discord.com/api/v9/channels/{CHANNEL_ID}/messages?limit={fallback_limit}"

    def _advance_poll_cursor(self, raw_msgs, current_after_id, limit):
        """Chỉ tịnh tiến cursor ?after= khi trang đầy (>= limit) để không trôi tin nhắn nếu kênh bận."""
        if not isinstance(raw_msgs, list) or len(raw_msgs) < limit:
            return current_after_id
        best = current_after_id
        for m in raw_msgs:
            mid = m.get('id')
            if mid and self._is_newer_msg(mid, best):
                best = mid
        return best

    def _is_other_user_interaction(self, msg, my_uid):
        """Trả True nếu tin nhắn gắn rõ với user khác (tránh bắt nhầm lệnh giáo viên khác trên kênh chung)."""
        if not my_uid:
            return False
        inter = msg.get('interaction') or {}
        i_uid = str(inter.get('user', {}).get('id') or '')
        if not i_uid:
            return False
        allowed = {str(my_uid), '1380376964304474173', '1574670927948423262'}
        return i_uid not in allowed

    def is_connected(self, allow_network=True):
        if not self.token:
            return False
        now = time.time()
        # Cache kết quả kiểm tra kết nối trong 600 giây (10 phút) để tránh rate-limit Discord và phản hồi tức thì
        if self._cached_conn_status is True and (now - self._last_conn_check < 600):
            return True
        if self._cached_conn_status is False and (now - self._last_conn_check < 15):
            return False
        if not allow_network:
            return self._cached_conn_status is not False and len(str(self.token).strip()) > 20
        try:
            resp = self._http_request('GET', 'https://discord.com/api/v9/users/@me', timeout=(2.5, 6.0), wall_timeout=8.0)
            if resp.status_code == 200:
                self._cached_conn_status = True
                self._last_conn_check = now
                try:
                    self._cached_user_info = resp.json()
                except Exception:
                    pass
                return True
            elif resp.status_code in (401, 403):
                self._cached_conn_status = False
                self._last_conn_check = now
                return False
            else:
                # 429 hoặc 5xx tạm thời từ Discord/Cloudflare: giữ trạng thái cũ nếu có token
                return True if self._cached_conn_status is not False else False
        except Exception:
            # Nếu gặp timeout mạng đột xuất nhưng có token hợp lệ trước đó thì vẫn giữ trạng thái kết nối
            if self._cached_conn_status is True or (self.token and len(self.token) > 30):
                return True
            return False

    def verify_token(self, token_to_test):
        """Kiểm tra token Discord có hợp lệ và lấy thông tin tài khoản."""
        if not token_to_test or len(str(token_to_test).strip()) < 20:
            return None
        try:
            with requests.Session() as s:
                s.trust_env = False
                resp = s.get(
                    'https://discord.com/api/v9/users/@me',
                    headers=get_discord_desktop_headers(token_to_test, content_type=None),
                    timeout=(2.0, 4.0)
                )
            if resp.status_code == 200:
                return resp.json()
        except Exception:
            pass
        return None

    def get_user_info(self, allow_network=True):
        if not self.token:
            return None
        now = time.time()
        if self._cached_user_info and ((not allow_network) or (now - self._last_conn_check < 60)):
            return self._cached_user_info
        if not allow_network:
            return self._cached_user_info
        try:
            resp = self._http_request('GET', 'https://discord.com/api/v9/users/@me', timeout=(2.5, 6.0), wall_timeout=8.0)
            if resp.status_code == 200:
                data = resp.json()
                self._cached_user_info = data
                self._cached_conn_status = True
                self._last_conn_check = now
                return data
        except Exception:
            pass
        return self._cached_user_info

    def parse_embed_data(self, embed, attachments=None):
        data = {
            'mahv': '',
            'hoten': '',
            'ngaysinh': '',
            'cccd': '',
            'hang': '',
            'khoa': '',
            'quangduong': 0.0,
            'quangduong_dat': False,
            'quangduong_thieu': 0.0,
            'thoigian': 0.0,
            'thoigian_dat': False,
            'thoigian_thieu': 0.0,
            'thoigian_dem': 0.0,
            'thoigian_dem_dat': False,
            'thoigian_dem_toithieu': 0.0,
            'thoigian_tudong': 0.0,
            'thoigian_tudong_dat': False,
            'suckhoe': 'Chưa có dữ liệu',
            'songay_str': '',
            'songay_dat': False,
            'lich_trinh_ngay': [],
            'so_phien_hople': 0,
            'so_phien_loi': 0,
            'ketqua': 'Chưa rõ',
            'pdf_url': None,
            'pdf_filename': None,
            'note': ''
        }

        for f in embed.get('fields', []):
            name = f.get('name', '').strip()
            val = f.get('value', '').strip()
            val_clean = re.sub(r'[\*`]', '', val).strip()
            name_low = name.lower()
            
            if 'Mã học viên' in name:
                data['mahv'] = val_clean
            elif 'Họ tên' in name:
                data['hoten'] = val_clean
            elif 'Ngày sinh' in name:
                data['ngaysinh'] = val_clean
            elif 'CMND/CCCD' in name:
                data['cccd'] = val_clean
            elif 'Hạng đào tạo' in name:
                data['hang'] = val_clean
            elif 'khóa học' in name_low or 'khoá học' in name_low:
                data['khoa'] = val_clean
            elif 'Tổng quãng đường' in name:
                km_m = re.search(r'([\d\.]+)\s*Km', val_clean, re.IGNORECASE)
                if km_m:
                    data['quangduong'] = float(km_m.group(1))
                data['quangduong_dat'] = '✅' in val or 'Đủ' in val
                thieu_m = re.search(r'Còn thiếu:\s*([\d\.]+)', val_clean)
                if thieu_m:
                    data['quangduong_thieu'] = float(thieu_m.group(1))
            elif 'Tổng thời gian' in name:
                h_m = re.search(r'([\d\.]+)\s*Giờ', val_clean, re.IGNORECASE)
                if h_m:
                    data['thoigian'] = float(h_m.group(1))
                data['thoigian_dat'] = '✅' in val or 'Đủ' in val
                thieu_m = re.search(r'Còn thiếu:\s*([\d\.]+)', val_clean)
                if thieu_m:
                    data['thoigian_thieu'] = float(thieu_m.group(1))
            elif 'Thời gian ban đêm' in name:
                h_m = re.search(r'([\d\.]+)\s*Giờ', val_clean, re.IGNORECASE)
                if h_m:
                    data['thoigian_dem'] = float(h_m.group(1))
                data['thoigian_dem_dat'] = '✅' in val or 'Đủ' in val
                min_m = re.search(r'Tối thiểu:\s*([\d\.]+)', val_clean)
                if min_m:
                    data['thoigian_dem_toithieu'] = float(min_m.group(1))
            elif 'Thời gian xe tự động' in name:
                h_m = re.search(r'([\d\.]+)\s*Giờ', val_clean, re.IGNORECASE)
                if h_m:
                    data['thoigian_tudong'] = float(h_m.group(1))
                data['thoigian_tudong_dat'] = '✅' in val or 'Đủ' in val
                min_td = re.search(r'Tối thiểu:\s*([\d\.]+)', val_clean)
                if min_td:
                    data['thoigian_tudong_toithieu'] = float(min_td.group(1))
            elif 'Sức khỏe' in name:
                data['suckhoe'] = val_clean
            elif 'Số ngày thực hành' in name or 'số ngày' in name.lower():
                # Tình trạng hoàn thành: ✅ hoặc Đủ (loại trừ 'chưa' / 'không')
                name_clean = name.lower()
                is_ok = ('✅' in name) or ('đủ' in name_clean and 'chưa' not in name_clean and 'không' not in name_clean)
                data['songay_dat'] = is_ok

                # Trích xuất chuỗi số ngày, ví dụ: "3/5 ngày", "5/5 ngày", "1/2 ngày"
                day_m = re.search(r'(\d+/\d+)\s*ngày', val, re.IGNORECASE)
                if not day_m:
                    day_m = re.search(r'\*\*(\d+/\d+)', val)
                if not day_m:
                    day_m = re.search(r'(\d+/\d+)', val)

                if day_m:
                    data['songay_str'] = f"{day_m.group(1)} ngày"
                else:
                    first_line = val.split('\n')[0].strip()
                    clean_first = re.sub(r'[\*`]', '', first_line).strip()
                    data['songay_str'] = clean_first

                lines = val.split('\n')
                for line in lines:
                    line = line.strip()
                    if line.startswith('•'):
                        lm = re.search(r'•\s*(\d{2}/\d{2}/\d{4}):\s*([\d\.]+)\s*km\s*·\s*([\d\.]+)\s*h\s*·\s*(\d+)\s*phiên', line)
                        if lm:
                            data['lich_trinh_ngay'].append({
                                'ngay': lm.group(1),
                                'km': float(lm.group(2)),
                                'gio': float(lm.group(3)),
                                'phien': int(lm.group(4))
                            })

                # Tự tính số ngày từ lịch trình phiên chạy nếu chuỗi chưa bóc tách chuẩn
                if (not data['songay_str'] or 'ngày' not in data['songay_str']) and data['lich_trinh_ngay']:
                    data['songay_str'] = f"{len(data['lich_trinh_ngay'])}/5 ngày"

                m_calc = re.search(r'(\d+)\s*/\s*(\d+)', data.get('songay_str', ''))
                if m_calc:
                    if int(m_calc.group(1)) >= int(m_calc.group(2)):
                        data['songay_dat'] = True
            elif 'Số phiên hợp lệ' in name:
                try: data['so_phien_hople'] = int(val.strip())
                except: pass
            elif 'Số phiên lỗi' in name:
                try: data['so_phien_loi'] = int(val.strip())
                except: pass
            elif 'Kết quả' in name:
                v_low = val_clean.lower()
                if 'đạt' in v_low and 'không' not in v_low and 'chưa' not in v_low:
                    data['ketqua'] = 'Đạt'
                elif 'chưa' in v_low:
                    data['ketqua'] = 'Chưa Đạt'
                else:
                    data['ketqua'] = 'Không Đạt'

        if data['ketqua'] == 'Chưa rõ':
            if data['quangduong_dat'] and data['thoigian_dat'] and data['thoigian_dem_dat'] and data['songay_dat']:
                data['ketqua'] = 'Đạt'
            else:
                data['ketqua'] = 'Chưa Đạt'

        if embed.get('thumbnail') and embed['thumbnail'].get('url'):
            data['avatar_url'] = embed['thumbnail']['url']

        if attachments:
            for att in attachments:
                fname = att.get('filename', '')
                if 'lythuyet' in fname.lower() and fname.lower().endswith('.pdf'):
                    data['lythuyet_pdf_filename'] = fname
                    data['lythuyet_pdf_url'] = att.get('url')
                    data['has_lythuyet'] = True
                elif fname.lower().endswith('.pdf'):
                    data['pdf_filename'] = fname
                    data['pdf_url'] = att.get('url')

        return data

    def parse_discord_message(self, msg):
        """
        Phân tích toàn diện một tin nhắn từ Discord của NLTB_Bot:
        - /dat: Embed 'Thông tin học viên' hoặc 'Kiểm tra điều kiện DAT'
        - /phien: Embed 'Phiên học viên' + đính kèm file _phienhoc.pdf
        - /lythuyet: Plain text 'Báo cáo lý thuyết học viên...' + đính kèm file _lythuyet.pdf
        """
        if not msg:
            return []
        
        author_id = msg.get('author', {}).get('id')
        author_name = msg.get('author', {}).get('username', '')
        if author_id != APP_ID and author_name != 'NLTB_Bot':
            return []

        results = []
        mid = msg.get('id')
        mtime = msg.get('timestamp')
        content = msg.get('content', '')
        embeds = msg.get('embeds', [])
        attachments = msg.get('attachments', [])

        phien_pdf = None
        lythuyet_pdf = None
        for att in attachments:
            fname = att.get('filename', '')
            furl = att.get('url', '')
            if 'lythuyet' in fname.lower() and fname.lower().endswith('.pdf'):
                lythuyet_pdf = {'filename': fname, 'url': furl}
            elif fname.lower().endswith('.pdf'):
                phien_pdf = {'filename': fname, 'url': furl}

        # 1. Tin nhắn có Embeds (/dat hoặc /phien)
        if embeds:
            for e in embeds:
                parsed = self.parse_embed_data(e, attachments)
                e_title = e.get('title', '')
                is_phien = ('Phiên học' in e_title or 'phien' in (parsed.get('pdf_filename') or '').lower())
                if is_phien:
                    parsed['is_phien_embed'] = True
                elif 'Thông tin' in e_title or 'Kiểm tra' in e_title or 'DAT' in e_title or parsed.get('songay_str'):
                    parsed['is_dat_embed'] = True

                if phien_pdf:
                    parsed['pdf_filename'] = phien_pdf['filename']
                    parsed['pdf_url'] = phien_pdf['url']
                if lythuyet_pdf:
                    parsed['lythuyet_pdf_filename'] = lythuyet_pdf['filename']
                    parsed['lythuyet_pdf_url'] = lythuyet_pdf['url']
                    parsed['has_lythuyet'] = True
                    if not parsed.get('mahv'):
                        m_code = re.search(r'([A-Za-z0-9_-]+)_lythuyet\.pdf', lythuyet_pdf['filename'], re.IGNORECASE)
                        if m_code:
                            parsed['mahv'] = m_code.group(1).strip()
                if parsed.get('mahv') or parsed.get('hoten'):
                    parsed['msg_id'] = mid
                    parsed['msg_time'] = mtime
                    interaction = msg.get('interaction') or {}
                    i_user = interaction.get('user') or {}
                    parsed['interaction_user_id'] = str(i_user.get('id', ''))
                    parsed['interaction_username'] = str(i_user.get('username', ''))
                    results.append(parsed)

        # 2. Tin nhắn Plain text (/lythuyet không có embed)
        elif lythuyet_pdf or 'lý thuyết' in content.lower():
            hoten = ''
            mahv = ''
            m_name = re.search(r'lý thuyết học viên\s+\*{0,2}([^\*\n\r]+)', content, re.IGNORECASE)
            if m_name:
                hoten = re.sub(r'[\*`]', '', m_name.group(1)).strip()

            fname_lt = lythuyet_pdf['filename'] if lythuyet_pdf else ''
            url_lt = lythuyet_pdf['url'] if lythuyet_pdf else ''

            if fname_lt:
                m_code = re.search(r'([A-Za-z0-9_-]+)_lythuyet\.pdf', fname_lt, re.IGNORECASE)
                if m_code:
                    mahv = m_code.group(1).strip()

            if hoten or mahv or url_lt:
                interaction = msg.get('interaction') or {}
                i_user = interaction.get('user') or {}
                data = {
                    'mahv': mahv,
                    'hoten': hoten,
                    'lythuyet_pdf_filename': fname_lt,
                    'lythuyet_pdf_url': url_lt,
                    'has_lythuyet': True,
                    'msg_id': mid,
                    'msg_time': mtime,
                    'interaction_user_id': str(i_user.get('id', '')),
                    'interaction_username': str(i_user.get('username', ''))
                }
                results.append(data)

        return results

    def fetch_recent_messages(self, limit=50):
        url = f"https://discord.com/api/v9/channels/{CHANNEL_ID}/messages?limit={limit}"
        try:
            resp = self._http_request('GET', url, timeout=(2.0, 5.0), wall_timeout=7.0)
            if resp.status_code != 200:
                return []
            messages = resp.json()
            if messages and not self.latest_msg_id:
                self.latest_msg_id = messages[0]['id']
            students = []
            for msg in messages:
                parsed_list = self.parse_discord_message(msg)
                students.extend(parsed_list)
            return students
        except Exception as e:
            print("Lỗi fetch_recent_messages:", e)
            return []

    def fast_scan_channel(self, query_items, command='dat', limit=60):
        """
        Quét nhanh kênh Discord trong 1-2 giây để tìm học viên đã được tra cứu gần đây,
        giúp tiết kiệm hàng chục giây không cần gọi lại Bot.
        """
        found = {}
        try:
            recent_students = self.fetch_recent_messages(limit=limit)
            for item in query_items:
                q = str(item).strip().lower()
                for st in recent_students:
                    if (q == st.get('mahv', '').lower() or 
                        q == st.get('cccd', '').lower() or 
                        q == st.get('hoten', '').lower()):
                        if command == 'dat' and (st.get('quangduong', 0) > 0 or st.get('thoigian', 0) > 0):
                            found[item] = st
                            break
                        elif command == 'phien' and st.get('pdf_url'):
                            found[item] = st
                            break
                        elif command == 'lythuyet' and st.get('lythuyet_pdf_url'):
                            found[item] = st
                            break
        except Exception as e:
            print("Lỗi fast_scan_channel:", e)

        remaining = [item for item in query_items if item not in found]
        return found, remaining

    def query_student(self, query_text, command='dat', timeout_sec=22, force=False):
        """Tra cứu học viên với tính năng chống trùng lặp luồng an toàn (có TTL, không bao giờ chờ vô hạn)."""
        q_clean = str(query_text).strip()
        q_lower = q_clean.lower()
        if not q_clean:
            return {'success': False, 'error': 'Vui lòng cung cấp thông tin tra cứu.'}

        cache_key = f"{command}:{q_lower}"
        is_waiter = False
        now_ts = time.time()
        with self._in_flight_lock:
            existing = self._in_flight_queries.get(cache_key)
            if existing is not None:
                ev, holder, created_at = existing
                age = now_ts - created_at
                # Chỉ ghép chung luồng nếu luồng trước mới chạy (<12s) và không phải bấm làm mới lại sau >2s
                if age < 12.0 and not (force and age >= 2.0):
                    is_waiter = True
                else:
                    # Luồng cũ đã quá hạn hoặc người dùng chủ động bấm làm mới lại -> chạy luồng mới
                    ev = threading.Event()
                    holder = [None]
                    self._in_flight_queries[cache_key] = (ev, holder, now_ts)
            else:
                ev = threading.Event()
                holder = [None]
                self._in_flight_queries[cache_key] = (ev, holder, now_ts)

        if is_waiter:
            wait_limit = min(10.0, max(2.0, float(timeout_sec)))
            ev.wait(timeout=wait_limit)
            if holder[0] is not None:
                return holder[0]
            # Nếu luồng cũ chưa xong sau wait_limit -> tạo entry mới để tự chạy thay vì đứng chờ tiếp
            with self._in_flight_lock:
                ev = threading.Event()
                holder = [None]
                self._in_flight_queries[cache_key] = (ev, holder, time.time())

        try:
            res = self._do_query_student(query_text, command=command, timeout_sec=timeout_sec, force=force)
            with self._in_flight_lock:
                holder[0] = res
                ev.set()
                cur = self._in_flight_queries.get(cache_key)
                if cur and cur[0] is ev:
                    self._in_flight_queries.pop(cache_key, None)
            return res
        except Exception as e:
            err_res = {'success': False, 'error': str(e)}
            with self._in_flight_lock:
                holder[0] = err_res
                ev.set()
                cur = self._in_flight_queries.get(cache_key)
                if cur and cur[0] is ev:
                    self._in_flight_queries.pop(cache_key, None)
            return err_res

    def _do_query_student(self, query_text, command='dat', timeout_sec=22, force=False):
        """
        Gửi lệnh tra cứu (/dat, /phien, /lythuyet) với độ tin cậy và tốc độ cao:
        1. Quét nhanh kênh Discord (Fast Cache) khi force=False và tin nhắn mới <= 60s.
        2. Gửi Slash Command Interaction (tự động refresh + retry 1 lần nếu gặp 10005).
        3. Poll bằng `after={anchor_id}&limit=25` với wall-timeout tuyệt đối để không bao giờ bị treo.
        """
        t_entry = time.time()
        overall_deadline = t_entry + max(float(timeout_sec), 5.0) + 4.0
        q_clean = str(query_text).strip()
        q_lower = q_clean.lower()
        trace = {
            'cmd': command,
            'q': q_clean,
            'force': bool(force),
            'has_relay': bool(self._get_custom_api_base()),
            'api_base': self._get_active_api_base(),
            'b1': None,
            'b2': None,
            'b3_polls': 0,
            'b3_last_st': None,
            'b3_last_err': None,
        }
        self._last_query_trace = trace

        # Nếu IP đang trong thời gian cooldown 429 từ Discord:
        # Tự động chờ êm ái trong ngân sách cho phép (tối đa 15s khi timeout_sec=20) thay vì báo lỗi sớm ở 4.5s
        max_429_wait = min(15.0, max(4.0, float(timeout_sec) * 0.75))
        rl_rem = self._get_bucket_cooldown('interactions')
        if rl_rem > 0:
            if rl_rem <= max_429_wait:
                wait_s = rl_rem + 0.25
                time.sleep(wait_s)
                overall_deadline += wait_s
            else:
                return {
                    'success': False,
                    'retry_after': int(rl_rem) + 1,
                    'error': f'Máy chủ Cloud (Render) đang bị Discord giới hạn tạm thời (429). Vui lòng thử lại sau ~{int(rl_rem) + 1} giây hoặc dùng bản Local trên máy tính!'
                }

        # BƯỚC 1: Kiểm tra nhanh RAM Gateway (0ms) khi force=False, sau đó mới fallback HTTP nếu cần
        latest_id = self.latest_msg_id
        q_no_acc = strip_vietnamese_accents(q_lower)
        has_relay = bool(self._get_custom_api_base())
        if not force and self._gw_msgs:
            try:
                gw_recent = sorted(self._gw_msgs.values(), key=lambda x: int(x.get('id') or 0), reverse=True)[:15]
                if gw_recent:
                    latest_id = gw_recent[0].get('id') or latest_id
                    from datetime import datetime, timezone
                    now_utc = datetime.now(timezone.utc)
                    for m in gw_recent:
                        ts_str = m.get('timestamp', '')
                        if ts_str:
                            try:
                                msg_dt = datetime.fromisoformat(ts_str.replace('Z', '+00:00'))
                                if (now_utc - msg_dt).total_seconds() > 60:
                                    continue
                            except Exception:
                                continue
                        for st in self.parse_discord_message(m):
                            st_mahv = st.get('mahv', '').lower()
                            st_cccd = st.get('cccd', '').lower()
                            st_hoten = st.get('hoten', '').lower()
                            st_no_acc = strip_vietnamese_accents(st_hoten)
                            matched = (
                                (q_lower and (q_lower == st_mahv or q_lower == st_cccd or q_lower == st_hoten))
                                or (q_no_acc and (q_no_acc == st_no_acc or (len(q_no_acc) >= 4 and (q_no_acc in st_no_acc or st_no_acc in q_no_acc))))
                                or (q_lower and (q_lower in st_mahv or (len(q_lower) >= 6 and q_lower in st_cccd)))
                            )
                            if matched:
                                if command == 'dat' and not st.get('is_phien_embed') and (st.get('songay_str') or st.get('lich_trinh_ngay') or st.get('is_dat_embed') or st.get('quangduong', 0) > 0):
                                    return {'success': True, 'data': [st], 'source': 'gateway_ram_cache'}
                                elif command == 'phien' and (st.get('is_phien_embed') or st.get('pdf_url')):
                                    return {'success': True, 'data': [st], 'source': 'gateway_ram_cache'}
                                elif command == 'lythuyet' and (st.get('has_lythuyet') or st.get('lythuyet_pdf_url')):
                                    return {'success': True, 'data': [st], 'source': 'gateway_ram_cache'}
            except Exception:
                pass
        b1_cache_window = 180.0 if getattr(self, '_is_cloud', False) else (90.0 if getattr(self, '_watcher_running', False) else 35.0)
        # Khi force=True và đang dùng Edge Relay: bắn lệnh POST ngay tức thì (dùng snowflake mốc 2s trước), bỏ qua B1 GET dư thừa!
        skip_b1 = bool(force and (has_relay or (latest_id and (time.time() - getattr(self, '_latest_msg_ts', 0.0) < b1_cache_window))))
        if skip_b1 and force and has_relay:
            latest_id = str(int((time.time() - 2.0) * 1000 - 1420070400000) << 22)
        if not skip_b1:
            try:
                scan_limit = 15 if not force else 1
                print(f"[DAT Trace] B1 GET messages limit={scan_limit} q={q_clean}", flush=True)
                b1_cache_age = 3.0 if (not force and getattr(self, '_is_cloud', False)) else (0.5 if not force else 0.0)
                st_b1, raw_recent, ra_b1 = self._fetch_channel_messages(
                    limit=scan_limit,
                    max_cache_age=b1_cache_age,
                    timeout=(2.5, 6.0),
                    wall_timeout=8.0,
                    max_429_wait=max_429_wait,
                )
                print(f"[DAT Trace] B1 status={st_b1}", flush=True)
                if st_b1 == 429:
                    if ra_b1 > max_429_wait:
                        return {
                            'success': False,
                            'retry_after': int(ra_b1) + 1,
                            'error': f'Máy chủ Cloud (Render) đang bị Discord giới hạn tạm thời (429). Vui lòng thử lại sau ~{int(ra_b1) + 1} giây hoặc dùng bản Local trên máy tính!'
                        }
                elif st_b1 == 200 and raw_recent:
                    latest_id = raw_recent[0].get('id') or latest_id
                    if not force:
                        from datetime import datetime, timezone
                        now_utc = datetime.now(timezone.utc)
                        for m in raw_recent:
                            ts_str = m.get('timestamp', '')
                            if ts_str:
                                try:
                                    msg_dt = datetime.fromisoformat(ts_str.replace('Z', '+00:00'))
                                    if (now_utc - msg_dt).total_seconds() > 60:
                                        continue
                                except Exception:
                                    continue

                            for st in self.parse_discord_message(m):
                                st_mahv = st.get('mahv', '').lower()
                                st_cccd = st.get('cccd', '').lower()
                                st_hoten = st.get('hoten', '').lower()
                                st_no_acc = strip_vietnamese_accents(st_hoten)

                                matched = False
                                if q_lower and (q_lower == st_mahv or q_lower == st_cccd or q_lower == st_hoten):
                                    matched = True
                                elif q_no_acc and (q_no_acc == st_no_acc or (len(q_no_acc) >= 4 and (q_no_acc in st_no_acc or st_no_acc in q_no_acc))):
                                    matched = True
                                elif q_lower and (q_lower in st_mahv or (len(q_lower) >= 6 and q_lower in st_cccd)):
                                    matched = True

                                if matched:
                                    if command == 'dat' and not st.get('is_phien_embed') and (st.get('songay_str') or st.get('lich_trinh_ngay') or st.get('is_dat_embed') or st.get('quangduong', 0) > 0):
                                        return {'success': True, 'data': [st], 'source': 'recent_channel_cache'}
                                    elif command == 'phien' and (st.get('is_phien_embed') or st.get('pdf_url')):
                                        return {'success': True, 'data': [st], 'source': 'recent_channel_cache'}
                                    elif command == 'lythuyet' and (st.get('has_lythuyet') or st.get('lythuyet_pdf_url')):
                                        return {'success': True, 'data': [st], 'source': 'recent_channel_cache'}
            except Exception as e_b1:
                print(f"[DAT Trace] B1 fallback: {e_b1}", flush=True)

        if not latest_id:
            # Ước lượng snowflake mốc 3 giây trước nếu bước 1 bị lỗi mạng để vẫn dùng được ?after=
            latest_id = str(int((time.time() - 3.0) * 1000 - 1420070400000) << 22)

        # BƯỚC 2: Gửi Slash Command Interaction tới Discord Bot
        options = [{'type': 3, 'name': 'mhv', 'value': q_clean}]
        payload = self.build_interaction_payload(command, options)

        try:
            print(f"[DAT Trace] B2 send_interaction /{command} q={q_clean}", flush=True)
            t_b2 = time.time()
            resp = self.send_interaction(payload, timeout=(3.5, 10.5), max_retry_wait=max_429_wait)
            # Bù thời gian chờ rate-limit (nếu có) vào deadline để không bị timeout oan khi poll
            b2_elapsed = time.time() - t_b2
            if b2_elapsed > 2.0:
                overall_deadline += min(b2_elapsed, 16.0)
            print(f"[DAT Trace] B2 resp={resp.status_code}", flush=True)
            trace['b2'] = {'status': resp.status_code, 'elapsed': round(time.time() - t_b2, 2), 'cmd_id': payload.get('data', {}).get('id'), 'cmd_ver': payload.get('data', {}).get('version')}

            # Nếu Bot vừa cập nhật schema lệnh (10005), đồng bộ lại index và tự động gửi lại 1 lần
            if resp.status_code not in (200, 204) and '10005' in resp.text:
                if self.refresh_command_index():
                    payload = self.build_interaction_payload(command, options)
                    resp = self.send_interaction(payload, timeout=(3.5, 10.5), max_retry_wait=max_429_wait)

            if resp.status_code not in (200, 204):
                print(f"[Discord Error {resp.status_code}] {resp.text}")
                if '10005' in resp.text:
                    return {'success': False, 'error': 'Hệ thống lệnh Bot Discord trường vừa cập nhật phiên bản mới. Vui lòng thử lại sau giây lát!'}
                if resp.status_code == 401 or '401' in resp.text or 'Unauthorized' in resp.text:
                    return {'success': False, 'is_auth_error': True, 'error': 'Mã Token Discord đã hết hạn! Vui lòng mở cài đặt Bot Discord để dán mã Token mới.'}
                if resp.status_code == 429:
                    ra_rem = max(1, int(self._get_bucket_cooldown('interactions')) + 1)
                    return {
                        'success': False,
                        'retry_after': ra_rem,
                        'error': f'Máy chủ Cloud (Render) đang bị Discord giới hạn tạm thời (429) do dùng chung IP. Vui lòng thử lại sau ~{ra_rem} giây hoặc dùng bản Local trên máy tính!'
                    }
                return {'success': False, 'error': f'Lỗi Discord: {resp.status_code} ({resp.text[:100]})'}
        except Exception as e:
            print(f"[Discord Send Error] {e}", flush=True)
            return {'success': False, 'error': f'Không thể gửi lệnh: {self._format_send_error(e)}'}

        # BƯỚC 3: Chờ và bóc tách phản hồi Bot (ưu tiên realtime Gateway WebSocket, fallback HTTP GET)
        my_info = self.get_user_info(allow_network=False)
        my_uid = str(my_info.get('id') or '') if my_info else ''
        t_start = time.time()
        poll_deadline = min(overall_deadline, t_start + float(timeout_sec))
        sent_nonce = str(payload.get('nonce') or '')
        gw_active = bool(self._gw_session_id and self._gw_thread and self._gw_thread.is_alive())
        trace['gw_active'] = gw_active
        trace['gw_sid'] = bool(self._gw_session_id)
        trace['gw_err'] = self._gw_last_err
        # Đợi nhịp đầu ngắn (nếu Gateway đang mở, chỉ cần đợi điều kiện wake-up)
        if not gw_active:
            time.sleep((0.60 + random.uniform(0.05, 0.15)) if getattr(self, '_is_cloud', False) else 0.22)
        multi_courses_detected = None
        poll_after_id = latest_id
        gw_retry_sent = False
        last_http_poll_ts = 0.0

        while time.time() < poll_deadline:
            raw_msgs = []
            gw_active = bool(self._gw_session_id and self._gw_thread and self._gw_thread.is_alive())
            if gw_active and not self._is_session_mocked('get'):
                # Kiểm tra lỗi INTERACTION_FAILURE từ Bot (reason_code=2): thử gửi lại 1 lần ngay thay vì đợi 40s
                with self._gw_msg_cond:
                    fail_rc = self._gw_failed_nonces.get(sent_nonce)
                if fail_rc is not None and not gw_retry_sent and (poll_deadline - time.time()) >= 8.0:
                    gw_retry_sent = True
                    try:
                        retry_payload = self.build_interaction_payload(command, options)
                        sent_nonce = str(retry_payload.get('nonce') or '')
                        self.send_interaction(retry_payload, timeout=(3.5, 10.5), max_retry_wait=3.0)
                    except Exception:
                        pass
                raw_msgs = self._get_gw_messages_since(latest_id)
                now_loop = time.time()
                # Fallback HTTP định kỳ mỗi 3.0s độc lập với việc gw có tin nhắn của người khác hay không
                if now_loop - last_http_poll_ts >= 3.0:
                    last_http_poll_ts = now_loop
                    try:
                        st_p, fetched_msgs, ra_p = self._fetch_channel_messages(
                            limit=10,
                            max_cache_age=0.0,
                            timeout=(2.5, 6.5),
                            wall_timeout=8.5,
                            max_429_wait=min(max_429_wait, 10.0),
                        )
                        trace['b3_polls'] += 1
                        trace['b3_last_st'] = st_p
                        if st_p == 200 and fetched_msgs:
                            http_newer = [m for m in fetched_msgs if self._is_newer_msg(m.get('id'), latest_id)]
                            if http_newer:
                                by_id = {str(m.get('id')): m for m in raw_msgs if m.get('id')}
                                for hm in http_newer:
                                    if hm.get('id'):
                                        by_id[str(hm.get('id'))] = hm
                                raw_msgs = list(by_id.values())
                    except Exception as e_poll:
                        trace['b3_last_err'] = str(e_poll)
            else:
                try:
                    if self._is_session_mocked('get'):
                        poll_url = self._build_poll_url(poll_after_id, limit=25, fallback_limit=15)
                        r_poll = self._http_request('GET', poll_url, timeout=(2.5, 6.5), wall_timeout=8.5)
                        if r_poll.status_code == 429:
                            ra_p = self._record_429(r_poll, bucket='messages')
                            time.sleep(min(ra_p + 0.3, 6.0))
                            continue
                        raw_msgs = r_poll.json() if r_poll.status_code == 200 else []
                    else:
                        st_p, fetched_msgs, ra_p = self._fetch_channel_messages(
                            limit=25,
                            max_cache_age=0.0,
                            timeout=(2.5, 6.5),
                            wall_timeout=8.5,
                            max_429_wait=min(max_429_wait, 10.0),
                        )
                        trace['b3_polls'] += 1
                        trace['b3_last_st'] = st_p
                        if st_p == 429:
                            time.sleep(min(max(ra_p, 1.5) + 0.3, 6.0))
                            continue
                        raw_msgs = [m for m in fetched_msgs if self._is_newer_msg(m.get('id'), latest_id)] if st_p == 200 else []
                except Exception as e_poll:
                    trace['b3_last_err'] = str(e_poll)
                    raw_msgs = []

            if isinstance(raw_msgs, list) and raw_msgs:
                try:
                    raw_msgs.sort(key=lambda x: int(x.get('id') or 0))
                except Exception:
                    pass
                poll_after_id = self._advance_poll_cursor(raw_msgs, poll_after_id, 25)

            for m in raw_msgs:
                mid = m.get('id')
                if not self._is_newer_msg(mid, latest_id):
                    continue

                author_id = m.get('author', {}).get('id')
                author_name = m.get('author', {}).get('username', '')
                if author_id != APP_ID and author_name != 'NLTB_Bot':
                    continue

                embeds = m.get('embeds', [])
                first_embed = embeds[0] if embeds else {}
                title = first_embed.get('title', '')
                desc = first_embed.get('description', '')
                content = m.get('content', '')
                text_check = (title + ' ' + desc + ' ' + content).lower()
                i_uid = m.get('interaction', {}).get('user', {}).get('id', '')
                is_my_interaction = bool(i_uid and (i_uid == my_uid or i_uid in ('1380376964304474173', '1574670927948423262')))

                # 1. Phát hiện bot yêu cầu chọn khóa vì trùng tên
                if 'chọn khóa' in text_check or 'nhiều học viên' in text_check:
                    if is_my_interaction or not i_uid or (q_lower and q_lower in text_check) or (q_no_acc and q_no_acc in strip_vietnamese_accents(text_check)):
                        courses_found = re.findall(r'•\s*\*\*([A-Za-z0-9_\.]+)\*\*', desc)
                        multi_courses_detected = courses_found
                    continue

                # 2. Phát hiện lỗi không tìm thấy (chỉ bắt nếu đúng của mình hoặc khớp truy vấn)
                if '❌' in text_check and ('không tìm thấy' in text_check or 'dữ liệu trống' in text_check or 'lỗi' in text_check):
                    if is_my_interaction or not i_uid or (q_lower and q_lower in text_check) or (q_no_acc and q_no_acc in strip_vietnamese_accents(text_check)):
                        err_msg = re.sub(r'[\*`]', '', desc or content or title).strip()
                        self.latest_msg_id = mid
                        return {'success': False, 'error': err_msg or 'Không tìm thấy học viên này!'}
                    continue

                # 3. Bóc tách dữ liệu học viên hợp lệ (nếu bot đang defer/thinking chưa có embed thì tiếp tục đợi edit)
                parsed_list = self.parse_discord_message(m)
                matches = []
                for st in parsed_list:
                    st_mahv = st.get('mahv', '').lower()
                    st_hoten = st.get('hoten', '').lower()
                    st_cccd = st.get('cccd', '').lower()
                    st_no_acc = strip_vietnamese_accents(st_hoten)

                    is_query_match = (
                        (q_lower and q_lower in st_mahv) or
                        (q_lower and q_lower in st_hoten) or
                        (q_lower and q_lower in st_cccd) or
                        (q_no_acc and (q_no_acc in st_no_acc or st_no_acc in q_no_acc))
                    )
                    if is_query_match or is_my_interaction:
                        matches.append(st)

                if matches:
                    if command == 'dat':
                        dat_matches = [s for s in matches if not s.get('is_phien_embed') and (s.get('songay_str') or s.get('lich_trinh_ngay') or s.get('is_dat_embed') or s.get('quangduong', 0) > 0)]
                        if dat_matches:
                            self.latest_msg_id = mid
                            self._latest_msg_ts = time.time()
                            return {'success': True, 'data': dat_matches}
                    elif command == 'phien':
                        phien_matches = [s for s in matches if s.get('is_phien_embed') or s.get('pdf_url')]
                        if phien_matches:
                            self.latest_msg_id = mid
                            self._latest_msg_ts = time.time()
                            return {'success': True, 'data': phien_matches}
                    elif command == 'lythuyet':
                        lt_matches = [s for s in matches if s.get('has_lythuyet') or s.get('lythuyet_pdf_url')]
                        if lt_matches:
                            self.latest_msg_id = mid
                            self._latest_msg_ts = time.time()
                            return {'success': True, 'data': lt_matches}
                    else:
                        self.latest_msg_id = mid
                        self._latest_msg_ts = time.time()
                        return {'success': True, 'data': matches}

            elapsed = time.time() - t_start
            if not gw_active:
                self._adaptive_poll_sleep(elapsed)
            else:
                wait_slice = min(0.6 if raw_msgs else 1.0, max(0.08, poll_deadline - time.time()))
                with self._gw_msg_cond:
                    self._gw_msg_cond.wait(timeout=wait_slice)

        if multi_courses_detected:
            c_str = ", ".join(multi_courses_detected)
            return {'success': False, 'error': f'Trùng tên ở nhiều khóa ({c_str}). Vui lòng nhập số CCCD hoặc Mã học viên để tra cứu chính xác!'}

        return {'success': False, 'error': 'Bot phản hồi quá lâu hoặc không tìm thấy dữ liệu học viên này.'}

    def sync_course(self, course_name, timeout_sec=60):
        """
        Gửi lệnh /capnhatkhoa khoa: <course_name> tới Discord Bot để cập nhật
        dữ liệu thời lượng học lý thuyết, môn học TT14, cabin mới nhất từ Google Sheet/LMS của trường.
        """
        c_name = str(course_name).strip()
        if not c_name:
            return {'success': False, 'error': 'Tên khóa học không được để trống.'}

        # Lấy mốc ID tin nhắn mới nhất trước khi gửi lệnh (ưu tiên RAM Gateway 0ms)
        latest_id = self.latest_msg_id
        if self._gw_msgs:
            try:
                max_gw_id = max(self._gw_msgs.keys(), key=lambda x: int(x) if str(x).isdigit() else 0)
                if self._is_newer_msg(max_gw_id, latest_id):
                    latest_id = max_gw_id
            except Exception:
                pass
        if not latest_id:
            latest_id = self._get_anchor_msg_id(max_age_sec=15.0)
        if not latest_id:
            latest_id = str(int((time.time() - 3.0) * 1000 - 1420070400000) << 22)

        options = [{'type': 3, 'name': 'khoa', 'value': c_name}]
        payload = self.build_interaction_payload('capnhatkhoa', options)

        t_start = time.time()
        send_status = None
        last_fail_rc = None
        gw_has_session_at_send = bool(self._gw_session_id)
        try:
            resp = self.send_interaction(payload, timeout=(3.5, 10.5))
            if resp.status_code == 400 and not self._is_session_mocked('post') and not self._is_session_mocked('get'):
                if self.refresh_command_index():
                    payload = self.build_interaction_payload('capnhatkhoa', options)
                    resp = self.send_interaction(payload, timeout=(3.5, 10.5))

            send_status = resp.status_code
            if resp.status_code not in (200, 204):
                resp_txt = str(getattr(resp, 'text', '') or '')
                self._last_query_trace = {
                    'cmd': 'capnhatkhoa',
                    'course': c_name,
                    'gw_has_session': gw_has_session_at_send,
                    'gw_last_err': self._gw_last_err,
                    'send_status': send_status,
                    'fail_rc': None,
                    'elapsed_sec': round(time.time() - t_start, 2),
                }
                if resp.status_code == 401 or '401' in resp_txt or 'Unauthorized' in resp_txt:
                    return {'success': False, 'is_auth_error': True, 'error': 'Mã Token Discord đã hết hạn! Vui lòng cập nhật Token mới.'}
                if resp.status_code == 429:
                    return {'success': False, 'error': 'Discord đang giới hạn tốc độ (429). Vui lòng chờ vài giây rồi thử lại lệnh /capnhatkhoa!'}
                clean_snip = re.sub(r'<[^>]+>', ' ', resp_txt)
                clean_snip = re.sub(r'\s+', ' ', clean_snip).strip()[:160]
                return {'success': False, 'error': f'Lỗi Discord: {resp.status_code}' + (f' ({clean_snip})' if clean_snip else '')}
        except Exception as e:
            print(f"[Discord Send Error] {e}", flush=True)
            self._last_query_trace = {
                'cmd': 'capnhatkhoa',
                'course': c_name,
                'gw_has_session': gw_has_session_at_send,
                'gw_last_err': self._gw_last_err,
                'send_status': send_status,
                'fail_rc': None,
                'elapsed_sec': round(time.time() - t_start, 2),
            }
            return {'success': False, 'error': f'Không thể gửi lệnh: {self._format_send_error(e)}'}

        my_uid = str((self.get_user_info(allow_network=False) or {}).get('id') or '')
        sent_nonce = str(payload.get('nonce') or '')
        poll_deadline = t_start + float(timeout_sec)
        poll_after_id = latest_id
        gw_retry_sent = False
        last_http_poll_ts = 0.0

        while time.time() < poll_deadline:
            raw_msgs = []
            gw_active = bool(self._gw_session_id and self._gw_thread and self._gw_thread.is_alive())
            if gw_active and not self._is_session_mocked('get'):
                with self._gw_msg_cond:
                    fail_rc = self._gw_failed_nonces.get(sent_nonce)
                if fail_rc is not None:
                    last_fail_rc = fail_rc
                    if not gw_retry_sent and (poll_deadline - time.time()) >= 8.0:
                        gw_retry_sent = True
                        try:
                            retry_payload = self.build_interaction_payload('capnhatkhoa', options)
                            sent_nonce = str(retry_payload.get('nonce') or '')
                            self.send_interaction(retry_payload, timeout=(3.5, 10.5), max_retry_wait=3.0)
                        except Exception:
                            pass
                raw_msgs = self._get_gw_messages_since(latest_id)
                now_loop = time.time()
                if now_loop - last_http_poll_ts >= 3.5:
                    last_http_poll_ts = now_loop
                    try:
                        poll_url = self._build_poll_url(poll_after_id, limit=10, fallback_limit=5)
                        r_poll = self._http_request('GET', poll_url, timeout=(2.5, 6.5), wall_timeout=8.5)
                        if r_poll.status_code == 200:
                            http_msgs = r_poll.json() or []
                            if isinstance(http_msgs, list):
                                by_id = {str(m.get('id')): m for m in raw_msgs if isinstance(m, dict) and m.get('id')}
                                for hm in http_msgs:
                                    if isinstance(hm, dict) and hm.get('id') and (latest_id is None or self._is_newer_msg(hm.get('id'), latest_id)):
                                        by_id[str(hm.get('id'))] = hm
                                raw_msgs = list(by_id.values())
                        elif r_poll.status_code == 429:
                            self._record_429(r_poll, bucket='messages')
                    except Exception:
                        pass
            else:
                poll_url = self._build_poll_url(poll_after_id, limit=10, fallback_limit=5)
                try:
                    r_poll = self._http_request('GET', poll_url, timeout=(2.5, 6.5), wall_timeout=8.5)
                    if r_poll.status_code == 200:
                        parsed = r_poll.json()
                        raw_msgs = parsed if isinstance(parsed, list) else []
                    elif r_poll.status_code == 429:
                        self._record_429(r_poll, bucket='messages')
                        raw_msgs = []
                    else:
                        raw_msgs = []
                except Exception:
                    raw_msgs = []
                poll_after_id = self._advance_poll_cursor(raw_msgs, poll_after_id, 10)

            def _msg_sort_key(item):
                mid_s = str(item.get('id') or '')
                return int(mid_s) if mid_s.isdigit() else 0

            for m in sorted([x for x in raw_msgs if isinstance(x, dict)], key=_msg_sort_key, reverse=True):
                mid = m.get('id')
                if latest_id is None or self._is_newer_msg(mid, latest_id):
                    author_id = str((m.get('author') or {}).get('id') or '')
                    author_name = (m.get('author') or {}).get('username', '')
                    if (author_id == APP_ID or author_name == 'NLTB_Bot') and not self._is_other_user_interaction(m, my_uid):
                        inter = m.get('interaction') or m.get('interaction_metadata') or {}
                        iname = str(inter.get('name') or '').strip().lower()
                        if iname and iname != 'capnhatkhoa':
                            continue
                        content = m.get('content', '') or ''
                        embeds = m.get('embeds', []) or []
                        e0 = embeds[0] if embeds else {}
                        title = e0.get('title', '') or ''
                        desc = e0.get('description', '') or ''
                        fields_txt = " ".join(
                            f"{f.get('name', '')} {f.get('value', '')}"
                            for f in (e0.get('fields') or [])
                            if isinstance(f, dict)
                        ).strip()
                        full_text = " ".join(p for p in (content, title, desc, fields_txt) if p).strip()
                        if not full_text:
                            continue
                        f_low = full_text.lower()
                        is_pending = (
                            ('⏳' in full_text or 'đang xử lý' in f_low or 'đang cập nhật' in f_low or 'vui lòng chờ' in f_low)
                            and not any(k in f_low for k in ('✅', 'thành công', '❌', 'thất bại', 'lỗi'))
                        )
                        if is_pending:
                            continue
                        has_err_word = ('lỗi' in f_low) and not re.search(r'(?:0|không)\s*(?:phiên\s*)?lỗi', f_low)
                        is_error = (
                            '❌' in full_text
                            or '⚠️' in full_text
                            or 'không tìm thấy' in f_low
                            or 'thất bại' in f_low
                            or has_err_word
                            or 'chỉ dành cho admin' in f_low
                            or 'không có quyền' in f_low
                        )
                        if is_error:
                            self.latest_msg_id = mid
                            self._latest_msg_ts = time.time()
                            self._last_query_trace = {
                                'cmd': 'capnhatkhoa',
                                'course': c_name,
                                'gw_has_session': gw_has_session_at_send,
                                'gw_last_err': self._gw_last_err,
                                'send_status': send_status,
                                'fail_rc': last_fail_rc,
                                'elapsed_sec': round(time.time() - t_start, 2),
                            }
                            return {'success': False, 'error': full_text}
                        if '✅' in full_text or 'thành công' in f_low or 'đã cập nhật' in f_low:
                            self.latest_msg_id = mid
                            self._latest_msg_ts = time.time()
                            self._last_query_trace = {
                                'cmd': 'capnhatkhoa',
                                'course': c_name,
                                'gw_has_session': gw_has_session_at_send,
                                'gw_last_err': self._gw_last_err,
                                'send_status': send_status,
                                'fail_rc': last_fail_rc,
                                'elapsed_sec': round(time.time() - t_start, 2),
                            }
                            return {'success': True, 'message': full_text or f'Đã cập nhật khóa {c_name} thành công!'}

            rem_time = poll_deadline - time.time()
            if rem_time <= 0:
                break
            if gw_active:
                wait_slice = min(0.8 if raw_msgs else 1.2, max(0.08, rem_time))
                with self._gw_msg_cond:
                    self._gw_msg_cond.wait(timeout=wait_slice)
            else:
                self._adaptive_poll_sleep(time.time() - t_start)

        self._last_query_trace = {
            'cmd': 'capnhatkhoa',
            'course': c_name,
            'gw_has_session': gw_has_session_at_send,
            'gw_last_err': self._gw_last_err,
            'send_status': send_status,
            'fail_rc': last_fail_rc,
            'elapsed_sec': round(time.time() - t_start, 2),
        }
        err_msg = f'Bot chưa phản hồi lệnh /capnhatkhoa cho khóa {c_name} trong {timeout_sec}s.'
        if last_fail_rc is not None:
            err_msg += f' (Discord INTERACTION_FAILURE code={last_fail_rc})'
        return {'success': False, 'error': err_msg}

    def send_daykhoa(self, course_name, biensoxe, timeout_sec=28):
        """
        Gửi lệnh /daykhoa khoa: <course_name> biensoxe: <biensoxe> tới Discord Bot
        để đẩy dữ liệu khóa học xuống xe tập lái.
        """
        c_name = str(course_name).strip()
        c_plate = self.clean_plate(biensoxe)
        if not c_name or not c_plate:
            return {'success': False, 'error': 'Thiếu tên khóa học hoặc biển số xe.'}

        latest_id = self.latest_msg_id
        if self._gw_msgs:
            try:
                max_gw_id = max(self._gw_msgs.keys(), key=lambda x: int(x) if str(x).isdigit() else 0)
                if self._is_newer_msg(max_gw_id, latest_id):
                    latest_id = max_gw_id
            except Exception:
                pass
        if not latest_id:
            latest_id = self._get_anchor_msg_id(max_age_sec=15.0)
        if not latest_id:
            latest_id = str(int((time.time() - 3.0) * 1000 - 1420070400000) << 22)

        options = [
            {'type': 3, 'name': 'khoa', 'value': c_name},
            {'type': 3, 'name': 'biensoxe', 'value': c_plate}
        ]
        payload = self.build_interaction_payload('daykhoa', options)

        try:
            resp = self.send_interaction(payload, timeout=(3.5, 10.5))
            if resp.status_code == 400 and not self._is_session_mocked('post') and not self._is_session_mocked('get'):
                if self.refresh_command_index():
                    payload = self.build_interaction_payload('daykhoa', options)
                    resp = self.send_interaction(payload, timeout=(3.5, 10.5))

            if resp.status_code not in (200, 204):
                resp_txt = str(getattr(resp, 'text', '') or '')
                if resp.status_code == 401 or '401' in resp_txt or 'Unauthorized' in resp_txt:
                    return {'success': False, 'is_auth_error': True, 'error': 'Mã Token Discord đã hết hạn! Vui lòng cập nhật Token mới.'}
                if resp.status_code == 429:
                    return {'success': False, 'error': 'Discord đang giới hạn tốc độ (429). Vui lòng chờ vài giây rồi thử lại lệnh /daykhoa!'}
                clean_snip = re.sub(r'<[^>]+>', ' ', resp_txt)
                clean_snip = re.sub(r'\s+', ' ', clean_snip).strip()[:160]
                return {'success': False, 'error': f'Lỗi Discord: {resp.status_code}' + (f' ({clean_snip})' if clean_snip else '')}
        except Exception as e:
            print(f"[Discord Send Error] {e}", flush=True)
            return {'success': False, 'error': f'Không thể gửi lệnh /daykhoa: {self._format_send_error(e)}'}

        t_start = time.time()
        my_uid = str((self.get_user_info(allow_network=False) or {}).get('id') or '')
        sent_nonce = str(payload.get('nonce') or '')
        poll_deadline = t_start + float(timeout_sec)
        poll_after_id = latest_id
        gw_retry_sent = False
        last_http_poll_ts = 0.0

        gw_init_active = bool(self._gw_session_id and self._gw_thread and self._gw_thread.is_alive())
        if timeout_sec > 0.5 and not gw_init_active:
            time.sleep(0.25)

        while time.time() < poll_deadline:
            raw_msgs = []
            gw_active = bool(self._gw_session_id and self._gw_thread and self._gw_thread.is_alive())
            if gw_active and not self._is_session_mocked('get'):
                with self._gw_msg_cond:
                    fail_rc = self._gw_failed_nonces.get(sent_nonce)
                if fail_rc is not None and not gw_retry_sent and (poll_deadline - time.time()) >= 8.0:
                    gw_retry_sent = True
                    try:
                        retry_payload = self.build_interaction_payload('daykhoa', options)
                        sent_nonce = str(retry_payload.get('nonce') or '')
                        self.send_interaction(retry_payload, timeout=(3.5, 10.5), max_retry_wait=3.0)
                    except Exception:
                        pass
                raw_msgs = self._get_gw_messages_since(latest_id)
                now_loop = time.time()
                if now_loop - last_http_poll_ts >= 3.0:
                    last_http_poll_ts = now_loop
                    try:
                        poll_url = self._build_poll_url(poll_after_id, limit=10, fallback_limit=5)
                        r_poll = self._http_request('GET', poll_url, timeout=(2.5, 6.5), wall_timeout=8.5)
                        if r_poll.status_code == 200:
                            http_msgs = r_poll.json() or []
                            if isinstance(http_msgs, list):
                                by_id = {str(m.get('id')): m for m in raw_msgs if isinstance(m, dict) and m.get('id')}
                                for hm in http_msgs:
                                    if isinstance(hm, dict) and hm.get('id') and (latest_id is None or self._is_newer_msg(hm.get('id'), latest_id)):
                                        by_id[str(hm.get('id'))] = hm
                                raw_msgs = list(by_id.values())
                    except Exception:
                        pass
            else:
                poll_url = self._build_poll_url(poll_after_id, limit=10, fallback_limit=5)
                try:
                    r_poll = self._http_request('GET', poll_url, timeout=(2.5, 6.5), wall_timeout=8.5)
                    parsed = r_poll.json() if r_poll.status_code == 200 else []
                    raw_msgs = parsed if isinstance(parsed, list) else []
                except Exception:
                    raw_msgs = []
                poll_after_id = self._advance_poll_cursor(raw_msgs, poll_after_id, 10)

            def _msg_sort_key(item):
                mid_s = str(item.get('id') or '')
                return int(mid_s) if mid_s.isdigit() else 0

            for m in sorted([x for x in raw_msgs if isinstance(x, dict)], key=_msg_sort_key, reverse=True):
                mid = m.get('id')
                if latest_id is None or self._is_newer_msg(mid, latest_id):
                    author_id = str((m.get('author') or {}).get('id') or '')
                    author_name = (m.get('author') or {}).get('username', '')
                    if (author_id == APP_ID or author_name == 'NLTB_Bot') and not self._is_other_user_interaction(m, my_uid):
                        inter = m.get('interaction') or m.get('interaction_metadata') or {}
                        iname = str(inter.get('name') or '').strip().lower()
                        if iname and iname != 'daykhoa':
                            continue
                        i_uid = str((inter.get('user') or {}).get('id') or '')
                        if my_uid and i_uid and i_uid not in {str(my_uid), '1380376964304474173', '1574670927948423262'}:
                            continue

                        content = m.get('content', '') or ''
                        embeds = m.get('embeds', []) or []
                        e0 = embeds[0] if embeds else {}
                        e_title = e0.get('title', '') or ''
                        e_desc = e0.get('description', '') or ''
                        e_fields = " ".join(
                            f"{f.get('name', '')} {f.get('value', '')}"
                            for f in (e0.get('fields') or [])
                            if isinstance(f, dict)
                        ).strip()
                        full_txt = " ".join(p for p in (content, e_title, e_desc, e_fields) if p).strip()
                        if not full_txt:
                            continue

                        f_low = full_txt.lower()
                        is_pending = (
                            ('⏳' in full_txt or 'đang đẩy' in f_low or 'đang xử lý' in f_low)
                            and not any(k in f_low for k in ('✅', '❌', '⚠️', 'đã xuống', 'thành công', 'thất bại'))
                        )
                        if is_pending:
                            continue

                        is_unrelated_query_msg = (
                            not iname
                            and (
                                f_low.startswith('🔎')
                                or 'đang xem' in f_low
                                or 'tìm thấy nhiều học viên' in f_low
                                or 'thông tin học viên' in f_low
                                or 'phiên học viên' in f_low
                            )
                        )
                        if is_unrelated_query_msg:
                            continue

                        if (
                            iname == 'daykhoa'
                            or 'đẩy' in f_low
                            or 'khóa' in f_low
                            or 'khoá' in f_low
                            or c_plate.lower() in f_low
                            or c_name.lower() in f_low
                        ):
                            self.latest_msg_id = mid
                            self._latest_msg_ts = time.time()
                            has_err_word = ('lỗi' in f_low) and not re.search(r'(?:0|không)\s*(?:phiên\s*)?lỗi', f_low)
                            is_error = (
                                '❌' in full_txt
                                or '⚠️' in full_txt
                                or has_err_word
                                or 'không tìm thấy' in f_low
                                or 'chỉ dành cho admin' in f_low
                                or 'thất bại' in f_low
                                or 'không thể' in f_low
                                or 'không hợp lệ' in f_low
                                or 'chưa có học viên nào đủ điều' in f_low
                                or 'chưa được phân' in f_low
                            )
                            if is_error:
                                clean_err = re.sub(r'[\*`]', '', full_txt).strip()
                                return {'success': False, 'error': clean_err}
                            return {'success': True, 'message': full_txt or f'Đã đẩy khóa {c_name} xuống xe {c_plate} thành công!'}

            rem_time = poll_deadline - time.time()
            if rem_time <= 0:
                break
            if gw_active:
                wait_slice = min(0.8 if raw_msgs else 1.0, max(0.05, rem_time))
                with self._gw_msg_cond:
                    self._gw_msg_cond.wait(timeout=wait_slice)
            else:
                if rem_time > 0.3:
                    self._adaptive_poll_sleep(time.time() - t_start)
                else:
                    time.sleep(min(0.05, rem_time))

        return {'success': False, 'error': f'Bot chưa phản hồi lệnh /daykhoa khóa {c_name} xuống xe {c_plate} trong {timeout_sec}s.'}

    def refresh_attachment_url(self, url):
        """Làm mới link đính kèm Discord khi link cũ bị hết hạn chữ ký CDN."""
        if not url:
            return url
        try:
            r = self._http_request('POST', 'https://discord.com/api/v9/attachments/refresh-urls', json={'attachment_urls': [url]}, timeout=(2.0, 4.5), wall_timeout=6.5)
            if r.status_code == 200:
                data = r.json()
                refreshed = data.get('refreshed_urls', [])
                if refreshed and refreshed[0].get('refreshed'):
                    return refreshed[0]['refreshed']
        except Exception as e:
            print("Lỗi refresh_attachment_url:", e)
        return url

    def clean_plate(self, plate_str):
        """Chuẩn hóa biển số xe (loại bỏ dấu chấm, khoảng trắng, gạch ngang, ghi chú số tự động)."""
        if not plate_str:
            return ""
        s = str(plate_str).upper()
        s = re.sub(r'\(.*?\)', '', s)
        s = re.sub(r'\[.*?\]', '', s)
        s = re.sub(r'[^A-Z0-9]', '', s)
        if s.endswith('TD') and len(s) > 7:
            s = s[:-2]
        elif s.endswith('T') and len(s) > 7:
            s = s[:-1]
        return s.strip()

    def check_car_online(self, biensoxe, timeout_sec=5):
        """
        Kiểm tra trạng thái kết nối máy chủ của xe qua lệnh /xeonline biensoxe:<biensoxe>:
        - Trả về {'online': True, 'details': '...'} nếu xe đang nổ máy kết nối.
        - Trả về {'online': False, 'details': '...'} nếu xe tắt máy / mất GPS / không kết nối.
        """
        c_plate = self.clean_plate(biensoxe)
        if not c_plate:
            return {'online': False, 'details': 'Biển số không hợp lệ'}

        latest_id = self._get_anchor_msg_id(max_age_sec=15.0)

        payload = self.build_interaction_payload('xeonline', [{'type': 3, 'name': 'biensoxe', 'value': c_plate}])

        t_start = time.time()
        try:
            resp = self.send_interaction(payload, timeout=(3.5, 10.5))
            if resp.status_code not in (200, 204):
                return {'online': False, 'details': f'Lỗi Discord: {resp.status_code}'}
        except Exception as e:
            print(f"[Discord Send Error] {e}", flush=True)
            return {'online': False, 'details': f'Không thể gửi lệnh /xeonline: {self._format_send_error(e)}'}

        time.sleep(0.35)
        my_uid = str((self.get_user_info(allow_network=False) or {}).get('id') or '')
        poll_after_id = latest_id
        while time.time() - t_start < timeout_sec:
            poll_url = self._build_poll_url(poll_after_id, limit=10, fallback_limit=4)
            try:
                r_poll = self._http_request('GET', poll_url, timeout=(2.5, 6.5), wall_timeout=8.5)
                raw_msgs = r_poll.json() if r_poll.status_code == 200 else []
            except Exception:
                raw_msgs = []
            poll_after_id = self._advance_poll_cursor(raw_msgs, poll_after_id, 10)

            for m in raw_msgs:
                mid = m.get('id')
                if latest_id is None or self._is_newer_msg(mid, latest_id):
                    if m.get('author', {}).get('id') == APP_ID and not self._is_other_user_interaction(m, my_uid):
                        content = m.get('content', '')
                        embeds = m.get('embeds', [])
                        first_e = embeds[0] if embeds else {}
                        title = first_e.get('title', '')
                        desc = first_e.get('description', '')
                        fields_text = " ".join([f"{f.get('name','')} {f.get('value','')}" for f in first_e.get('fields', [])])
                        combined = f"{content} {title} {desc} {fields_text}".upper()

                        if 'KHÔNG KẾT NỐI' in combined or '🔴' in combined or 'KHÔNG TÌM THẤY' in combined or '❌' in combined:
                            self.latest_msg_id = mid
                            self._latest_msg_ts = time.time()
                            return {'online': False, 'details': f'Xe {c_plate} đang tắt máy / mất kết nối GPS'}

                        if 'XE ĐANG KẾT NỐI' in combined or '🟢' in combined or 'ĐANG ONLINE' in combined:
                            self.latest_msg_id = mid
                            self._latest_msg_ts = time.time()
                            return {'online': True, 'details': f'Xe {c_plate} đang online máy chủ'}

            self._adaptive_poll_sleep(time.time() - t_start)

        return {'online': False, 'details': f'Chưa xác nhận kết nối xe {c_plate}'}

    def send_dongbo(self, mhv, biensoxe, timeout_sec=8):
        """
        Gửi lệnh đồng bộ phiên lỗi lên máy chủ:
        1. Gửi lệnh /dongbo mhv:<mhv> biensoxe:<biensoxe> theo đúng yêu cầu giáo viên.
        2. Nếu bot phản hồi 'Tính năng này chỉ dành cho Admin':
           Tự động fallback gọi ngay /dongbotc với đúng mhv và xe đó để đảm bảo phiên được đẩy lên thành công!
        """
        c_plate = self.clean_plate(biensoxe)
        c_mhv = str(mhv).strip()
        if not c_mhv or not c_plate:
            return {'success': False, 'error': 'Thiếu mã học viên hoặc biển số xe.'}

        latest_id = self._get_anchor_msg_id(max_age_sec=15.0)

        # Bước 1: Gửi /dongbo
        payload_dongbo = self.build_interaction_payload('dongbo', [
            {'type': 3, 'name': 'mhv', 'value': c_mhv},
            {'type': 3, 'name': 'biensoxe', 'value': c_plate}
        ])

        t_start = time.time()
        try:
            resp = self.send_interaction(payload_dongbo, timeout=(3.5, 10.5))
            if resp.status_code not in (200, 204):
                if resp.status_code == 401 or '401' in resp.text or 'Unauthorized' in resp.text:
                    return {'success': False, 'is_auth_error': True, 'error': 'Mã Token Discord đã hết hạn! Vui lòng cập nhật Token mới.'}
                return {'success': False, 'error': f'Lỗi Discord: {resp.status_code}'}
        except Exception as e:
            print(f"[Discord Send Error] {e}", flush=True)
            return {'success': False, 'error': f'Không thể gửi lệnh /dongbo: {self._format_send_error(e)}'}

        time.sleep(0.55)
        my_uid = str((self.get_user_info(allow_network=False) or {}).get('id') or '')
        poll_after_id = latest_id
        admin_blocked = False
        bot_message = ""

        while time.time() - t_start < timeout_sec:
            poll_url = self._build_poll_url(poll_after_id, limit=10, fallback_limit=4)
            try:
                r_poll = self._http_request('GET', poll_url, timeout=(2.5, 6.5), wall_timeout=8.5)
                raw_msgs = r_poll.json() if r_poll.status_code == 200 else []
            except Exception:
                raw_msgs = []
            poll_after_id = self._advance_poll_cursor(raw_msgs, poll_after_id, 10)

            for m in raw_msgs:
                mid = m.get('id')
                if latest_id is None or self._is_newer_msg(mid, latest_id):
                    if m.get('author', {}).get('id') == APP_ID and not self._is_other_user_interaction(m, my_uid):
                        content = m.get('content', '')
                        embeds = m.get('embeds', [])
                        e_desc = embeds[0].get('description', '') if embeds else ''
                        e_title = embeds[0].get('title', '') if embeds else ''
                        text_all = f"{content} {e_title} {e_desc}".strip()

                        if 'chỉ dành cho admin' in text_all.lower():
                            admin_blocked = True
                            self.latest_msg_id = mid
                            self._latest_msg_ts = time.time()
                            break
                        elif text_all:
                            bot_message = text_all
                            self.latest_msg_id = mid
                            self._latest_msg_ts = time.time()
                            break

            if admin_blocked or bot_message:
                break
            self._adaptive_poll_sleep(time.time() - t_start)

        # Bước 2: Fallback sang /dongbotc nếu bị chặn Admin
        if admin_blocked:
            payload_fallback = self.build_interaction_payload('dongbotc', [
                {'type': 3, 'name': 'mhv', 'value': c_mhv},
                {'type': 3, 'name': 'biensoxe', 'value': c_plate}
            ])
            try:
                resp_fb = self.send_interaction(payload_fallback, timeout=(3.5, 10.5))
                if resp_fb.status_code not in (200, 204):
                    return {'success': False, 'error': f'Lỗi gửi lệnh dự phòng /dongbotc: {resp_fb.status_code}'}
                time.sleep(1.8)
                r_poll2 = self._http_request('GET', poll_url, timeout=(2.5, 6.5), wall_timeout=8.5)
                if r_poll2.status_code == 200:
                    for m in r_poll2.json():
                        mid2 = m.get('id')
                        if self._is_newer_msg(mid2, latest_id) and m.get('author', {}).get('id') == APP_ID:
                            content = m.get('content', '')
                            embeds = m.get('embeds', [])
                            e_desc = embeds[0].get('description', '') if embeds else ''
                            e_title = embeds[0].get('title', '') if embeds else ''
                            bot_message = f"{content} {e_title} {e_desc}".strip()
                            if bot_message:
                                self.latest_msg_id = mid2
                                break
                if not bot_message:
                    return {'success': False, 'error': f'Bot chưa phản hồi lệnh /dongbotc cho {c_mhv} trên xe {c_plate}.'}
                return {
                    'success': True,
                    'message': bot_message,
                    'command_used': 'dongbo (auto fallback dongbotc)'
                }
            except Exception as ef:
                return {'success': False, 'error': f'Lỗi khi gửi lệnh dự phòng: {ef}'}

        if not bot_message:
            return {'success': False, 'error': f'Bot chưa phản hồi lệnh /dongbo cho {c_mhv} trên xe {c_plate} trong {timeout_sec}s.'}

        return {
            'success': True,
            'message': bot_message,
            'command_used': 'dongbo'
        }

    def upload_cabin(self, mhv, image_bytes, filename='cabin.jpg', timeout_sec=12):
        """
        Gửi lệnh /cabin mhv:<mhv> image:<attachment> bằng multipart form data lên Discord Bot:
        - Tự động nạp khuôn mặt điểm danh cabin cho học viên tương ứng.
        - Bắt phản hồi xác nhận từ NLTB_Bot.
        """
        c_mhv = str(mhv).strip()
        if not c_mhv or not image_bytes:
            return {'success': False, 'error': 'Thiếu mã học viên hoặc file ảnh.'}

        latest_id = self.latest_msg_id
        try:
            r_l = self._http_request('GET', f"https://discord.com/api/v9/channels/{CHANNEL_ID}/messages?limit=1", timeout=(2.0, 3.5), wall_timeout=5.0)
            if r_l.status_code == 200 and r_l.json():
                latest_id = r_l.json()[0]['id']
                self.latest_msg_id = latest_id
        except Exception:
            pass

        boundary = f"----WebKitFormBoundary{uuid.uuid4().hex}"
        payload_json = self.build_interaction_payload(
            'cabin',
            [
                {'type': 3, 'name': 'mhv', 'value': c_mhv},
                {'type': 11, 'name': 'image', 'value': '0'}
            ],
            extra_data={'attachments': [{'id': '0', 'filename': filename}]}
        )

        import io
        body = io.BytesIO()
        body.write(f"--{boundary}\r\n".encode('utf-8'))
        body.write(b'Content-Disposition: form-data; name="payload_json"\r\n\r\n')
        body.write(json.dumps(payload_json).encode('utf-8'))
        body.write(b'\r\n')

        body.write(f"--{boundary}\r\n".encode('utf-8'))
        body.write(f'Content-Disposition: form-data; name="files[0]"; filename="{filename}"\r\n'.encode('utf-8'))
        content_type = 'image/png' if filename.lower().endswith('.png') else 'image/jpeg'
        body.write(f'Content-Type: {content_type}\r\n\r\n'.encode('utf-8'))
        body.write(image_bytes)
        body.write(b'\r\n')
        body.write(f"--{boundary}--\r\n".encode('utf-8'))

        post_data = body.getvalue()
        headers = {
            'Authorization': self.token,
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) discord/1.0.9168 Chrome/128.0.6613.186 Electron/32.2.7 Safari/537.36',
            'X-Super-Properties': DISCORD_SUPER_PROPERTIES,
            'X-Discord-Locale': 'vi',
            'X-Discord-Timezone': 'Asia/Ho_Chi_Minh',
            'Content-Type': f'multipart/form-data; boundary={boundary}'
        }

        t_start = time.time()
        try:
            resp = self._http_request('POST', 'https://discord.com/api/v9/interactions', data=post_data, headers=headers, timeout=(3.0, 7.0), wall_timeout=10.0)
            if resp.status_code not in (200, 204):
                return {'success': False, 'error': f'Discord API lỗi: {resp.status_code} ({resp.text[:120]})'}
        except Exception as e:
            return {'success': False, 'error': f'Lỗi kết nối khi gửi ảnh cabin: {e}'}

        time.sleep(1.5)
        my_uid = str((self.get_user_info(allow_network=False) or {}).get('id') or '')
        poll_after_id = latest_id
        while time.time() - t_start < timeout_sec:
            poll_url = self._build_poll_url(poll_after_id, limit=10, fallback_limit=4)
            try:
                r_poll = self._http_request('GET', poll_url, timeout=(2.0, 3.5), wall_timeout=5.0)
                raw_msgs = r_poll.json() if r_poll.status_code == 200 else []
            except Exception:
                raw_msgs = []
            poll_after_id = self._advance_poll_cursor(raw_msgs, poll_after_id, 10)

            for m in raw_msgs:
                mid = m.get('id')
                if latest_id is None or self._is_newer_msg(mid, latest_id):
                    if m.get('author', {}).get('id') == APP_ID and not self._is_other_user_interaction(m, my_uid):
                        content = m.get('content', '')
                        embeds = m.get('embeds', [])
                        e_desc = embeds[0].get('description', '') if embeds else ''
                        e_title = embeds[0].get('title', '') if embeds else ''
                        full_txt = f"{content} {e_title} {e_desc}".strip()
                        if 'điểm danh' in full_txt.lower() or 'khuôn mặt' in full_txt.lower() or '✅' in full_txt:
                            self.latest_msg_id = mid
                            return {'success': True, 'message': full_txt or 'Đã lưu dữ liệu điểm danh khuôn mặt thành công'}
                        elif '❌' in full_txt or ('lỗi' in full_txt.lower() and not re.search(r'(?:0|không)\s*lỗi', full_txt.lower())):
                            self.latest_msg_id = mid
                            return {'success': False, 'error': full_txt}

            time.sleep(0.5)

        return {'success': False, 'error': f'Bot chưa phản hồi lệnh /cabin cho {c_mhv} trong {timeout_sec}s.'}

    def execute_bot_command(self, cmd_name, options_list, timeout_sec=16):
        """
        Thực thi một lệnh Slash Command an toàn dành cho giáo viên trên Discord Bot
        (ví dụ: /kiemtraxe, /dinhvixe, /xeonline, /dongbocabin, /daygiaovien, /timkhoa)
        và trả về phản hồi có cấu trúc từ Bot NLTB_Bot.
        """
        if not self.token:
            return {'success': False, 'is_auth_error': True, 'error': 'Chưa cấu hình Token Discord.'}

        latest_id = self._get_anchor_msg_id(max_age_sec=15.0)

        payload = self.build_interaction_payload(cmd_name, options_list or [])
        t_start = time.time()
        try:
            resp = self.send_interaction(payload, timeout=(3.5, 10.5))
            if resp.status_code not in (200, 204):
                if resp.status_code == 401 or '401' in resp.text or 'Unauthorized' in resp.text:
                    return {'success': False, 'is_auth_error': True, 'error': 'Mã Token Discord đã hết hạn!'}
                return {'success': False, 'error': f'Lỗi Discord: {resp.status_code} ({resp.text[:120]})'}
        except Exception as e:
            print(f"[Discord Send Error] {e}", flush=True)
            return {'success': False, 'error': f'Không thể gửi lệnh /{cmd_name}: {self._format_send_error(e)}'}

        my_uid = str((self.get_user_info(allow_network=False) or {}).get('id') or '')
        time.sleep(0.3)
        poll_after_id = latest_id

        while time.time() - t_start < timeout_sec:
            poll_url = self._build_poll_url(poll_after_id, limit=10, fallback_limit=6)
            try:
                r_poll = self._http_request('GET', poll_url, timeout=(2.5, 6.5), wall_timeout=8.5)
                raw_msgs = r_poll.json() if r_poll.status_code == 200 else []
            except Exception:
                raw_msgs = []
            poll_after_id = self._advance_poll_cursor(raw_msgs, poll_after_id, 10)

            for m in raw_msgs:
                mid = m.get('id')
                if latest_id is None or int(mid) > int(latest_id):
                    author_id = str(m.get('author', {}).get('id') or '')
                    author_name = m.get('author', {}).get('username', '')
                    if author_id == APP_ID or author_name == 'NLTB_Bot':
                        inter = m.get('interaction') or {}
                        iname = inter.get('name') or ''
                        i_uid = str(inter.get('user', {}).get('id') or '')
                        # Nếu tin nhắn gắn rõ interaction của lệnh khác hoặc người khác thì bỏ qua
                        if iname and iname != cmd_name:
                            continue
                        if i_uid and my_uid and i_uid != my_uid:
                            continue

                        content = m.get('content', '') or ''
                        embeds = m.get('embeds', []) or []
                        e0 = embeds[0] if embeds else {}
                        title = e0.get('title', '') or ''
                        desc = e0.get('description', '') or ''
                        fields = [{'name': f.get('name', ''), 'value': f.get('value', '')} for f in e0.get('fields', [])]
                        img_url = (e0.get('image') or {}).get('url') or ''
                        att_urls = [a.get('url') for a in (m.get('attachments') or []) if a.get('url')]

                        combined = f"{content} {title} {desc}".strip()
                        if not combined and not fields and not img_url and not att_urls:
                            continue

                        self.latest_msg_id = mid
                        self._latest_msg_ts = time.time()
                        is_err = ('❌' in combined or 'chỉ dành cho admin' in combined.lower() or 'không tìm thấy' in combined.lower())
                        return {
                            'success': not is_err,
                            'command': cmd_name,
                            'title': title,
                            'message': content or desc or title,
                            'description': desc,
                            'fields': fields,
                            'image_url': img_url,
                            'attachments': att_urls,
                            'error': combined if is_err else None
                        }

            self._adaptive_poll_sleep(time.time() - t_start)

        return {'success': False, 'error': f'Bot chưa phản hồi lệnh /{cmd_name} trong {timeout_sec}s (hoặc phản hồi riêng tư trên Discord).'}

    def start_live_watcher(self, on_student_parsed_cb=None, interval_sec=3.5, is_active_cb=None):
        """
        Khởi chạy tiến trình ngầm (Daemon Thread) liên tục lắng nghe kênh Discord:
        Tự động bắt tức thì mọi phản hồi /dat, /lythuyet, /phien của Bot NLTB_Bot
        để cập nhật ngay vào hệ thống theo thời gian thực, kèm Smart Idle Sleep bảo vệ tài khoản.
        """
        if getattr(self, '_watcher_running', False) and getattr(self, '_watcher_thread', None) and self._watcher_thread.is_alive():
            return

        self._watcher_running = True

        def _watcher_loop():
            print("[Discord Live Watcher] 🟢 Bắt đầu lắng nghe tin nhắn Discord thời gian thực...")
            # Theo dõi trạng thái từng tin nhắn: msg_id -> (edited_timestamp, embed_count, attachment_count, content_len)
            seen_message_states = {}

            # BƯỚC 1: Quét khởi tạo (Initial Catch-up)
            # Trên Render Cloud trì hoãn 6s và chỉ quét 15 tin để tránh boot spike gây 429
            try:
                is_cloud = getattr(self, '_is_cloud', False)
                if is_cloud:
                    time.sleep(6.0)
                init_limit = 15 if is_cloud else 50
                st_init, init_msgs, _ = self._fetch_channel_messages(
                    limit=init_limit,
                    max_cache_age=10.0,
                    timeout=(2.5, 5.0),
                    wall_timeout=7.5,
                    max_429_wait=0.0,
                )
                if st_init == 200 and init_msgs:
                    for m in reversed(init_msgs):
                        mid = m.get('id')
                        if not mid:
                            continue
                        m_state = (
                            m.get('edited_timestamp') or '',
                            len(m.get('embeds', [])),
                            len(m.get('attachments', [])),
                            len(m.get('content', ''))
                        )
                        seen_message_states[mid] = m_state
                        parsed_list = self.parse_discord_message(m)
                        for st in parsed_list:
                            cmd = 'lythuyet' if st.get('has_lythuyet') or st.get('lythuyet_pdf_url') else ('phien' if st.get('is_phien_embed') or st.get('pdf_url') else 'dat')
                            if on_student_parsed_cb:
                                try:
                                    on_student_parsed_cb(st, cmd)
                                except Exception as ex_cb:
                                    print("[Discord Live Watcher] Lỗi callback khởi tạo:", ex_cb)
            except Exception as e_init:
                print("[Discord Live Watcher] Cảnh báo quét khởi tạo:", e_init)

            consecutive_errors = 0

            # BƯỚC 2: Vòng lặp lắng nghe thời gian thực (Real-time polling)
            while self._watcher_running:
                try:
                    if not self.token:
                        self.token = auto_detect_discord_token()
                        if self.token:
                            self.set_token(self.token)
                        else:
                            time.sleep(4)
                            continue

                    is_cloud = getattr(self, '_is_cloud', False)
                    # Nhường hoàn toàn quota Discord khi người dùng đang thao tác tra cứu trực tiếp hoặc vừa gặp 429 trên Cloud
                    if is_cloud:
                        with self._in_flight_lock:
                            has_active_query = bool(self._in_flight_queries)
                        if has_active_query:
                            time.sleep(4.0)
                            continue
                        if time.time() - getattr(self, '_last_429_ts', 0.0) < 120.0:
                            time.sleep(20.0)
                            continue

                    rl_wait = self._get_bucket_cooldown('messages')
                    if rl_wait > 0:
                        time.sleep(min(rl_wait + 1.5, 120.0))
                        continue

                    st_code, msgs, ra_w = self._fetch_channel_messages(
                        limit=10,
                        max_cache_age=(6.0 if is_cloud else 0.0),
                        timeout=(2.0, 3.0),
                        wall_timeout=5.0,
                        max_429_wait=0.0,
                    )

                    if st_code == 429:
                        time.sleep(min(max(ra_w + 2.0, 25.0 if is_cloud else 15.0), 120.0))
                        continue

                    if st_code == 200:
                        consecutive_errors = 0
                        if msgs and isinstance(msgs, list):
                            for m in reversed(msgs):
                                mid = m.get('id')
                                if not mid:
                                    continue
                                m_state = (
                                    m.get('edited_timestamp') or '',
                                    len(m.get('embeds', [])),
                                    len(m.get('attachments', [])),
                                    len(m.get('content', ''))
                                )
                                # Bắt tin nhắn mới HOẶC tin nhắn được Bot chỉnh sửa bổ sung embed/attachment
                                if mid not in seen_message_states or seen_message_states[mid] != m_state:
                                    seen_message_states[mid] = m_state
                                    self.latest_msg_id = mid
                                    self._latest_msg_ts = time.time()

                                    parsed_list = self.parse_discord_message(m)
                                    for st in parsed_list:
                                        cmd = 'lythuyet' if st.get('has_lythuyet') or st.get('lythuyet_pdf_url') else ('phien' if st.get('is_phien_embed') or st.get('pdf_url') else 'dat')
                                        if on_student_parsed_cb:
                                            try:
                                                on_student_parsed_cb(st, cmd)
                                            except Exception as ex_cb:
                                                print("[Discord Live Watcher] Lỗi callback:", ex_cb)

                            # Duy trì bộ nhớ đệm gọn nhẹ không quá 200 tin nhắn
                            if len(seen_message_states) > 200:
                                active_ids = set(m.get('id') for m in msgs if m.get('id'))
                                keys_to_keep = list(seen_message_states.keys())[-100:]
                                keys_to_keep_set = set(keys_to_keep) | active_ids
                                seen_message_states = {k: v for k, v in seen_message_states.items() if k in keys_to_keep_set}

                    elif st_code in (401, 403):
                        print("[Discord Live Watcher] Token hết hạn (401/403). Chờ người dùng cập nhật token mới...")
                        self._cached_conn_status = False
                        if sys.platform == 'win32':
                            new_t = auto_detect_discord_token()
                            if new_t and new_t != self.token:
                                self.set_token(new_t)
                                continue
                        time.sleep(60)
                        continue
                    else:
                        consecutive_errors += 1
                        time.sleep(min(1.5 * consecutive_errors, 6.0))

                except Exception as e_poll:
                    consecutive_errors += 1
                    time.sleep(min(1.5 * consecutive_errors, 5.0))

                # Smart Idle Sleep: giãn nhịp khi không có người dùng truy cập để bảo vệ tài khoản Discord
                if is_active_cb is not None and not is_active_cb():
                    time.sleep(random.uniform(45.0, 60.0))
                else:
                    # Nếu vừa gặp 429 trong 60s gần đây, tạm giãn thêm 2.5s để bảo vệ tài khoản
                    extra_guard = 2.5 if (time.time() - getattr(self, '_last_429_ts', 0.0) < 60.0) else 0.0
                    time.sleep(interval_sec + extra_guard + random.uniform(0.15, 0.45))

        t = threading.Thread(target=_watcher_loop, daemon=True, name="DiscordLiveWatcher")
        self._watcher_thread = t
        t.start()

    def stop_live_watcher(self):
        self._watcher_running = False

