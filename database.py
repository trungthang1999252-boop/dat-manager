import os
import re
import json
import shutil
import hashlib
import secrets
import unicodedata
import threading
import time
from datetime import datetime
from functools import lru_cache

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data')
DOWNLOADS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'downloads')
BACKUP_DIR = os.path.join(DATA_DIR, 'backups')
STUDENTS_FILE = os.path.join(DATA_DIR, 'students.json')
ROSTER_FILE = os.path.join(DATA_DIR, 'roster.json')
DELETED_FILE = os.path.join(DATA_DIR, 'deleted_students.json')
CONFIG_FILE = os.path.join(DATA_DIR, 'config.json')
SETTINGS_FILE = os.path.join(DATA_DIR, 'settings.json')
AUDIT_LOG_FILE = os.path.join(DATA_DIR, 'audit_log.json')

DEFAULT_APP_SETTINGS = {
    'app_name': 'DAT MANAGER PRO',
    'app_tagline': 'Hệ thống quản lý & kiểm tra dữ liệu DAT học viên',
    'org_name': 'Trường Cao đẳng Cơ điện - Xây dựng và Nông Lâm Trung Bộ',
    'org_short_name': 'Trường CĐ Cơ điện - XD & NL Trung Bộ',
    'org_code': '52001',
    'org_hotline': '',
    'org_address': '',
    'default_teacher': 'Trần Thái Trung Thắng',
    'default_vehicle': '77A24156',
    'brand_accent': 'blue',
    'license_tier': 'v4.0 Commercial',
    'zalo_template': (
        'Chào bạn {hoten} (Khóa {khoa} - Hạng {hang}),\n'
        'Tiến độ DAT hiện tại: {km_da_chay}/{km_muc_tieu} km ({pct}%).\n'
        '{chi_tiet_thieu}\n'
        'Vui lòng sắp xếp lịch tập sớm để đảm bảo điều kiện dự thi tốt nghiệp.\n'
        '— {org_short_name}{hotline_suffix}'
    ),
}
VALID_BRAND_ACCENTS = ('blue', 'indigo', 'emerald', 'violet', 'slate')

os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(BACKUP_DIR, exist_ok=True)

_on_change_callbacks = []

def register_on_change_callback(cb):
    if cb not in _on_change_callbacks:
        _on_change_callbacks.append(cb)

def notify_data_changed():
    for cb in list(_on_change_callbacks):
        try:
            cb()
        except Exception as e:
            pass

@lru_cache(maxsize=4096)
def _strip_vietnamese_accents_cached(s):
    s = s.replace('Đ', 'D').replace('đ', 'd')
    nfkd = unicodedata.normalize('NFKD', s)
    return ''.join(c for c in nfkd if not unicodedata.combining(c)).lower().strip()


def strip_vietnamese_accents(s):
    """Xóa bỏ toàn bộ dấu tiếng Việt và chuẩn hóa chữ thường để tìm kiếm thông minh."""
    if not s:
        return ''
    return _strip_vietnamese_accents_cached(str(s))


def _parse_snowflake(val):
    """Chuyển Discord message snowflake ID về số nguyên để so sánh độ mới; trả về 0 nếu không hợp lệ."""
    s = str(val or '').strip()
    return int(s) if s.isdigit() else 0


DAT_AUTHORITATIVE_FIELDS = {
    'quangduong', 'thoigian', 'thoigian_dem', 'thoigian_tudong',
    'quangduong_dat', 'thoigian_dat', 'thoigian_dem_dat', 'thoigian_tudong_dat',
    'quangduong_thieu', 'thoigian_thieu', 'thoigian_dem_thieu', 'thoigian_tudong_thieu',
    'lich_trinh_ngay', 'songay_str', 'songay_dat', 'suckhoe', 'ketqua',
    'dat_msg_id', 'dat_msg_time',
}

# Định mức chuẩn theo cấu hình yêu cầu của giáo viên & quy chuẩn Đào tạo lái xe
# Hạng B.01: Tổng giờ 12h, Bỏ qua giờ xe tự động
# Hạng C1: Tổng giờ 24h
# Hạng B: Tổng giờ 20h
BENCHMARKS = {
    'B.01':  {'km': 710.0, 'gio': 12.0, 'dem': 2.5, 'tudong_min': 0.0, 'days': 5},
    'B1':    {'km': 710.0, 'gio': 12.0, 'dem': 2.5, 'tudong_min': 0.0, 'days': 5},
    'B':     {'km': 810.0, 'gio': 20.0, 'dem': 3.0, 'tudong_min': 2.0, 'days': 5},
    'B2':    {'km': 810.0, 'gio': 20.0, 'dem': 3.0, 'tudong_min': 2.0, 'days': 5},
    'C1':    {'km': 825.0, 'gio': 24.0, 'dem': 2.0, 'tudong_min': 2.0, 'days': 5},
    'C':     {'km': 825.0, 'gio': 24.0, 'dem': 2.0, 'tudong_min': 2.0, 'days': 5},
    'B-CM':  {'km': 210.0, 'gio': 5.0,  'dem': 1.0, 'tudong_min': 0.0, 'days': 0},
    'B-Cm':  {'km': 210.0, 'gio': 5.0,  'dem': 1.0, 'tudong_min': 0.0, 'days': 0},
    'CM-CE': {'km': 210.0, 'gio': 5.0,  'dem': 1.0, 'tudong_min': 0.0, 'days': 2},
    'Cm-CE': {'km': 210.0, 'gio': 5.0,  'dem': 1.0, 'tudong_min': 0.0, 'days': 2},
    'C-D':   {'km': 235.0, 'gio': 6.0,  'dem': 1.0, 'tudong_min': 0.0, 'days': 0},
    'C-E':   {'km': 275.0, 'gio': 8.0,  'dem': 1.0, 'tudong_min': 0.0, 'days': 0},
}
BENCHMARKS_UPPER = {k.upper(): v for k, v in BENCHMARKS.items()}


@lru_cache(maxsize=2048)
def _parse_dt_sort_key(dt_str):
    """Chuyển chuỗi 'DD/MM/YYYY HH:MM:SS' thành tuple sắp xếp chuẩn thời gian."""
    if not dt_str:
        return (0, 0, 0, 0, 0, 0)
    try:
        dt = datetime.strptime(str(dt_str).strip(), '%d/%m/%Y %H:%M:%S')
        return (dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second)
    except Exception:
        return (0, 0, 0, 0, 0, 0)


def _atomic_write_json(filepath, data):
    """Ghi JSON nguyên tử (temp theo PID+TID, flush + fsync, os.replace)."""
    os.makedirs(os.path.dirname(filepath), exist_ok=True)
    tmp_file = f"{filepath}.{os.getpid()}.{threading.get_ident()}.tmp"
    with open(tmp_file, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_file, filepath)


_ROTATED_BACKUP_DATES = {}


def _rotate_daily_backup(source_file, prefix, keep_days=30):
    """Tạo backup theo ngày và tự dọn các bản cũ vượt quá keep_days."""
    if not os.path.exists(source_file):
        return
    today_str = datetime.now().strftime('%Y%m%d')
    cache_key = (BACKUP_DIR, prefix)
    if _ROTATED_BACKUP_DATES.get(cache_key) == today_str:
        return
    backup_file = os.path.join(BACKUP_DIR, f'{prefix}_{today_str}.json')
    if not os.path.exists(backup_file):
        shutil.copyfile(source_file, backup_file)
    try:
        files = sorted(
            f for f in os.listdir(BACKUP_DIR)
            if f.startswith(f'{prefix}_') and f.endswith('.json')
        )
        if len(files) > keep_days:
            for old_f in files[:-keep_days]:
                try:
                    os.remove(os.path.join(BACKUP_DIR, old_f))
                except Exception:
                    pass
    except Exception:
        pass
    _ROTATED_BACKUP_DATES[cache_key] = today_str

class StudentDatabase:
    def __init__(self):
        self._lock = threading.RLock()
        self._stats_cache = None
        self.version = 1
        self.boot_id = hashlib.md5(f"{os.getpid()}-{time.time()}-{id(self)}".encode()).hexdigest()[:8]
        self.last_modified = time.time()
        self._corrupt_load = False
        self.deleted_keys = self._load_deleted_keys()
        self.roster = self._load_roster()
        self.students = self._load()
        self.settings = self._load_settings()
        self.audit_logs = self._load_audit_logs()
        self._sync_students_from_roster()
        self.recalculate_all()

    def _sync_students_from_roster(self):
        """
        Đảm bảo CSDL chỉ chứa học viên do giáo viên nhập (từ danh sách gốc).
        Xóa bỏ toàn bộ học viên lạ khác của trung tâm, đồng thời giữ nguyên kết quả đã tra cứu.
        """
        with self._lock:
            if not self.roster:
                # Tuyệt đối không xóa trắng self.students nếu roster rỗng để bảo vệ dữ liệu
                return

            roster_keys = set()
            for r_key, r_st in self.roster.items():
                cccd = (r_st.get('cccd') or '').strip()
                mahv = (r_st.get('mahv') or '').strip()
                hoten = (r_st.get('hoten') or '').strip()
                key = mahv or cccd or hoten
                if not key: continue
                roster_keys.add(key)
                if cccd: roster_keys.add(cccd)
                if mahv: roster_keys.add(mahv)
                if hoten: roster_keys.add(strip_vietnamese_accents(hoten))

            cleaned_students = {}
            leaked_roster_changed = False
            for s_key, s_st in self.students.items():
                s_cccd = (s_st.get('cccd') or '').strip()
                s_mahv = (s_st.get('mahv') or '').strip()
                s_hoten = (s_st.get('hoten') or '').strip()
                s_hoten_norm = strip_vietnamese_accents(s_hoten)

                # Nếu học viên này đã bị đánh dấu xóa vĩnh viễn -> BỎ QUA HOÀN TOÀN
                if self.is_student_deleted(s_mahv, s_cccd, s_hoten):
                    continue

                # Chặn vĩnh viễn bản ghi rò rỉ từ tài khoản người khác (trongnhan0000)
                s_i_uid = str(s_st.get('interaction_user_id') or '').strip()
                s_i_uname = str(s_st.get('interaction_username') or '').strip().lower()
                if s_i_uid == '1380096710386384937' or s_i_uname == 'trongnhan0000':
                    for rk in list(self.roster.keys()):
                        rv = self.roster.get(rk) or {}
                        r_m = (rv.get('mahv') or '').strip()
                        r_c = (rv.get('cccd') or '').strip()
                        r_hn = strip_vietnamese_accents(rv.get('hoten') or '')
                        if (s_mahv and r_m == s_mahv) or (s_cccd and r_c == s_cccd) or (s_hoten_norm and r_hn == s_hoten_norm):
                            self.roster.pop(rk, None)
                            leaked_roster_changed = True
                    continue

                # Giữ lại học viên nếu thuộc danh sách quản lý (Roster) HOẶC do chính tôi tra cứu / đã đẩy vào hệ thống
                is_mine = (s_key in roster_keys or 
                           (s_cccd and s_cccd in roster_keys) or 
                           (s_mahv and s_mahv in roster_keys) or 
                           (s_hoten_norm and s_hoten_norm in roster_keys) or
                           s_st.get('is_my_query') or
                           bool(s_st.get('khoa')) or
                           s_st.get('quangduong', 0) > 0 or
                           s_st.get('thoigian', 0) > 0 or
                           s_st.get('has_lythuyet') or
                           s_st.get('interaction_username') in ('tranthang252', 'tranthang0234') or
                           s_st.get('interaction_user_id') in ('1380376964304474173', '1574670927948423262'))
                if is_mine:
                    key = s_mahv or s_cccd or s_hoten or s_key
                    if key:
                        cleaned_students[key] = s_st

            if leaked_roster_changed:
                self._save_roster()

            # Nạp các học viên trong roster vào students nếu chưa có (khởi tạo với các chỉ số ban đầu)
            now_str = datetime.now().strftime('%d/%m/%Y %H:%M:%S')
            for r_key, r_st in self.roster.items():
                cccd = (r_st.get('cccd') or '').strip()
                mahv = (r_st.get('mahv') or '').strip()
                hoten = (r_st.get('hoten') or '').strip()
                if self.is_student_deleted(mahv, cccd, hoten):
                    continue
                target_key = mahv or cccd or hoten
                if not target_key: continue

                existing = None
                if target_key in cleaned_students:
                    existing = cleaned_students[target_key]
                else:
                    for k, s in cleaned_students.items():
                        s_c = (s.get('cccd') or '').strip()
                        s_m = (s.get('mahv') or '').strip()
                        if (cccd and s_c == cccd) or (mahv and s_m == mahv):
                            existing = s
                            break
                        if hoten and strip_vietnamese_accents(s.get('hoten')) == strip_vietnamese_accents(hoten):
                            # Không gộp 2 học viên trùng tên nhưng khác CCCD hoặc khác Mã HV
                            if (cccd and s_c and cccd != s_c) or (mahv and s_m and mahv != s_m):
                                continue
                            existing = s
                            break

                if existing:
                    for field in ['hoten', 'cccd', 'ngaysinh', 'khoa', 'hang', 'sdt']:
                        if r_st.get(field) and not existing.get(field):
                            existing[field] = r_st.get(field)
                    # Đồng bộ ngược lại các trường đã có từ CSDL (đặc biệt là Mã HV và CCCD) vào Roster
                    for field in ['mahv', 'cccd', 'khoa', 'hang', 'ngaysinh']:
                        if existing.get(field) and not r_st.get(field):
                            r_st[field] = existing.get(field)
                    cleaned_students[target_key] = self.calculate_progress(existing)
                else:
                    new_st = {
                        'hoten': hoten,
                        'cccd': cccd,
                        'mahv': mahv,
                        'ngaysinh': r_st.get('ngaysinh', ''),
                        'khoa': r_st.get('khoa', ''),
                        'hang': r_st.get('hang', ''),
                        'sdt': r_st.get('sdt', ''),
                        'quangduong': 0.0,
                        'thoigian': 0.0,
                        'thoigian_dem': 0.0,
                        'thoigian_tudong': 0.0,
                        'songay_str': '0/5 ngày',
                        'songay_dat': False,
                        'quangduong_dat': False,
                        'thoigian_dat': False,
                        'thoigian_dem_dat': False,
                        'thoigian_tudong_dat': False,
                        'cabin_uploaded': r_st.get('cabin_uploaded', False),
                        'cabin_status': r_st.get('cabin_status', ''),
                        'cabin_image_url': r_st.get('cabin_image_url', ''),
                        'so_phien_hople': r_st.get('so_phien_hople', 0),
                        'so_phien_loi': r_st.get('so_phien_loi', 0),
                        'phien_status': r_st.get('phien_status', 'Chưa tra phiên'),
                        'phien_loi_detail': r_st.get('phien_loi_detail', []),
                        'phien_recoverable_cars': r_st.get('phien_recoverable_cars', []),
                        'phien_permanent_reasons': r_st.get('phien_permanent_reasons', []),
                        'has_lythuyet': False,
                        'lythuyet_pdf_url': None,
                        'pdf_url': None,
                        'ketqua': 'Chưa tra DAT',
                        'created_at': r_st.get('created_at', now_str),
                        'updated_at': r_st.get('updated_at', now_str),
                        'note': ''
                    }
                    cleaned_students[target_key] = self.calculate_progress(new_st)

            # Khử trùng lặp học viên theo CCCD, Mã HV và Họ tên chuẩn hóa (tránh gộp người khác CCCD/Mã HV)
            unique_students = {}
            for s in cleaned_students.values():
                matched_k = None
                s_name = strip_vietnamese_accents(s.get('hoten') or '')
                s_cccd = (s.get('cccd') or '').strip()
                s_mahv = (s.get('mahv') or '').strip()
                for uk, u in unique_students.items():
                    u_name = strip_vietnamese_accents(u.get('hoten') or '')
                    u_cccd = (u.get('cccd') or '').strip()
                    u_mahv = (u.get('mahv') or '').strip()
                    if (s_cccd and u_cccd == s_cccd) or (s_mahv and u_mahv == s_mahv):
                        matched_k = uk
                        break
                    if s_name and u_name and s_name == u_name:
                        if (s_cccd and u_cccd and s_cccd != u_cccd) or (s_mahv and u_mahv and s_mahv != u_mahv):
                            continue
                        matched_k = uk
                        break
                if matched_k:
                    u = unique_students[matched_k]
                    for f, v in s.items():
                        if f in ('xe_phan', 'xe_phan_source'):
                            continue
                        if v and not u.get(f):
                            u[f] = v
                    if float(s.get('quangduong', 0.0) or 0.0) > float(u.get('quangduong', 0.0) or 0.0):
                        u['quangduong'] = s['quangduong']
                    if float(s.get('thoigian', 0.0) or 0.0) > float(u.get('thoigian', 0.0) or 0.0):
                        u['thoigian'] = s['thoigian']
                    if float(s.get('thoigian_dem', 0.0) or 0.0) > float(u.get('thoigian_dem', 0.0) or 0.0):
                        u['thoigian_dem'] = s['thoigian_dem']
                    if float(s.get('thoigian_tudong', 0.0) or 0.0) > float(u.get('thoigian_tudong', 0.0) or 0.0):
                        u['thoigian_tudong'] = s['thoigian_tudong']
                    if s.get('songay_str') and s.get('songay_str') not in ('', '0/5 ngày'):
                        u['songay_str'] = s['songay_str']
                    if s.get('lich_trinh_ngay') and len(s.get('lich_trinh_ngay', [])) > len(u.get('lich_trinh_ngay', [])):
                        u['lich_trinh_ngay'] = s['lich_trinh_ngay']
                    if s.get('songay_dat'):
                        u['songay_dat'] = True
                    if s.get('pdf_url') and not u.get('pdf_url'):
                        u['pdf_url'] = s['pdf_url']
                    if s.get('lythuyet_pdf_url') and not u.get('lythuyet_pdf_url'):
                        u['lythuyet_pdf_url'] = s['lythuyet_pdf_url']
                    if s.get('xe_phan_source') == 'lythuyet_pdf' and u.get('xe_phan_source') != 'lythuyet_pdf':
                        u['xe_phan'] = s.get('xe_phan') or ''
                        u['xe_phan_source'] = 'lythuyet_pdf'
                        if s.get('lythuyet_evaluated_url') and not u.get('lythuyet_evaluated_url'):
                            u['lythuyet_evaluated_url'] = s['lythuyet_evaluated_url']
                    elif s.get('xe_phan') and not u.get('xe_phan') and u.get('xe_phan_source') != 'lythuyet_pdf' and s.get('totnghiep_has_pdf'):
                        u['xe_phan'] = s['xe_phan']
                        u['xe_phan_source'] = 'lythuyet_pdf'
                        if s.get('lythuyet_evaluated_url') and not u.get('lythuyet_evaluated_url'):
                            u['lythuyet_evaluated_url'] = s['lythuyet_evaluated_url']
                    if s.get('dieukien_totnghiep') in ('Đạt', 'Không') and u.get('dieukien_totnghiep') not in ('Đạt', 'Không'):
                        u['dieukien_totnghiep'] = s['dieukien_totnghiep']
                    if s.get('lythuyet_status') in ('Đạt', 'Không') and u.get('lythuyet_status') not in ('Đạt', 'Không'):
                        u['lythuyet_status'] = s['lythuyet_status']
                    if s.get('cabin_web_synced'):
                        s_sec = int(s.get('cabin_seconds') or 0)
                        u_sec = int(u.get('cabin_seconds') or 0)
                        s_sync = str(s.get('cabin_web_sync_at') or '')
                        u_sync = str(u.get('cabin_web_sync_at') or '')
                        s_phien_len = len(s.get('cabin_phien') or [])
                        u_phien_len = len(u.get('cabin_phien') or [])
                        def _ts_key(val):
                            try:
                                if '/' in val:
                                    return datetime.strptime(val[:19], '%d/%m/%Y %H:%M:%S').timestamp()
                                return datetime.strptime(val[:19], '%Y-%m-%d %H:%M:%S').timestamp()
                            except Exception:
                                return 0.0
                        s_ts = _ts_key(s_sync)
                        u_ts = _ts_key(u_sync)
                        if (not u.get('cabin_web_synced')) or (s_ts > u_ts) or (s_ts == u_ts and (s_sec > u_sec or (s_sec == u_sec and s_phien_len > u_phien_len))):
                            for cf in (
                                'cabin_web_synced', 'cabin_web_sync_at', 'cabin_source', 'cabin_gio_str', 'cabin_seconds',
                                'cabin_threshold_seconds', 'cabin_hours', 'cabin_bai_hoan_thanh', 'cabin_bai_count',
                                'cabin_sessions_count', 'cabin_dat', 'cabin_last_session_end', 'cabin_ghi_chu',
                                'cabin_phien', 'caotoc_applies', 'caotoc_gio_str', 'caotoc_seconds', 'caotoc_hours',
                                'caotoc_km', 'caotoc_van_toc_tb', 'caotoc_sessions_count', 'caotoc_dat',
                                'caotoc_ghi_chu', 'cabin_pull_last_result',
                            ):
                                if cf in s and s.get(cf) is not None:
                                    u[cf] = s[cf]
                    unique_students[matched_k] = self.calculate_progress(u)
                else:
                    canonical_k = s.get('mahv') or s.get('cccd') or s.get('hoten')
                    if canonical_k:
                        unique_students[canonical_k] = self.calculate_progress(s)

            if unique_students != self.students:
                self.students = unique_students
                self._save()
            else:
                self.students = unique_students

    def recalculate_all(self):
        """Tính toán lại tất cả các chỉ số theo định mức chuẩn mới cập nhật (chỉ ghi đĩa khi có thay đổi)."""
        with self._lock:
            before = json.dumps(self.students, sort_keys=True, ensure_ascii=False)
            for k, s in list(self.students.items()):
                if not isinstance(s, dict):
                    continue
                self.students[k] = self.calculate_progress(s)
            after = json.dumps(self.students, sort_keys=True, ensure_ascii=False)
            if (after != before) or ((self.students or not self._corrupt_load) and not os.path.exists(STUDENTS_FILE)):
                self._save()

    def purge_foreign_students(self):
        """
        Chỉ giữ lại những học viên có trong hồ sơ gốc (Roster)
        hoặc do chính giáo viên này tra cứu. Xóa sạch mọi học viên lạ bị lẫn từ kênh chung.
        """
        with self._lock:
            roster_keys = set()
            for r_key, r_st in self.roster.items():
                cccd = (r_st.get('cccd') or '').strip().lower()
                mahv = (r_st.get('mahv') or '').strip().lower()
                hoten = (r_st.get('hoten') or r_key or '').strip()
                if hoten:
                    roster_keys.add(hoten.lower())
                    roster_keys.add(strip_vietnamese_accents(hoten).lower())
                if cccd:
                    roster_keys.add(cccd)
                if mahv:
                    roster_keys.add(mahv)

            cleaned = {}
            for s_key, s in list(self.students.items()):
                s_cccd = (s.get('cccd') or '').strip().lower()
                s_mahv = (s.get('mahv') or '').strip().lower()
                s_hoten = (s.get('hoten') or '').strip().lower()
                s_no_acc = strip_vietnamese_accents(s.get('hoten') or '').lower()

                # Nếu đã bị đánh dấu xóa vĩnh viễn -> loại bỏ ngay
                if self.is_student_deleted(s_mahv, s_cccd, s.get('hoten')):
                    continue

                is_in_roster = (
                    (s_hoten and s_hoten in roster_keys) or
                    (s_no_acc and s_no_acc in roster_keys) or
                    (s_cccd and s_cccd in roster_keys) or
                    (s_mahv and s_mahv in roster_keys)
                )
                is_queried_by_me = (
                    s.get('interaction_username') in ('tranthang252', 'tranthang0234') or
                    str(s.get('interaction_user_id')) in ('1380376964304474173', '1574670927948423262') or
                    ('thắng' in str(s.get('note', '')).lower())
                )

                if is_in_roster or is_queried_by_me:
                    key = s.get('mahv') or s.get('cccd') or s.get('hoten')
                    if key:
                        cleaned[key] = s

            self.students = cleaned
            self._save()
            return len(cleaned)

    def _load_deleted_keys(self):
        if os.path.exists(DELETED_FILE):
            try:
                with open(DELETED_FILE, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    if isinstance(data, list):
                        return set(str(x).strip().lower() for x in data if str(x).strip())
            except Exception as e:
                print(f"⚠️ Lỗi đọc {DELETED_FILE}: {e}")
                try:
                    shutil.copyfile(DELETED_FILE, f"{DELETED_FILE}.corrupt.{int(time.time())}")
                except Exception:
                    pass
                return set()
        return set()

    def _save_deleted_keys(self):
        with self._lock:
            try:
                _atomic_write_json(DELETED_FILE, sorted(list(self.deleted_keys)))
                _rotate_daily_backup(DELETED_FILE, 'deleted_students', keep_days=30)
                notify_data_changed()
            except Exception as e:
                print("Lỗi lưu danh sách học viên đã xóa:", e)

    def is_student_deleted(self, mahv=None, cccd=None, hoten=None):
        """Kiểm tra học viên có thuộc danh sách đã bị xóa vĩnh viễn hay không."""
        with self._lock:
            if not self.deleted_keys:
                return False
            checks = []
            if mahv: checks.append(str(mahv).strip().lower())
            if cccd: checks.append(str(cccd).strip().lower())
            # Chỉ kiểm tra theo họ tên nếu không có cả Mã HV lẫn CCCD (tránh xóa nhầm người trùng tên)
            if hoten and not mahv and not cccd:
                h = str(hoten).strip().lower()
                checks.append(h)
                h_norm = strip_vietnamese_accents(h)
                if h_norm: checks.append(h_norm)
            return any(c in self.deleted_keys for c in checks if c)

    def mark_student_deleted(self, mahv=None, cccd=None, hoten=None, key=None, auto_save=True):
        """Ghi nhận học viên vào danh sách đã xóa vĩnh viễn (tránh đưa tên riêng vào nếu đã có Mã HV/CCCD)."""
        with self._lock:
            added = False
            has_strong_id = bool((mahv and str(mahv).strip()) or (cccd and str(cccd).strip()))
            targets = [mahv, cccd]
            if not has_strong_id:
                targets.extend([hoten, key])
            elif key and (str(key).strip() == str(mahv or '').strip() or str(key).strip() == str(cccd or '').strip()):
                targets.append(key)

            for val in targets:
                if val:
                    s_val = str(val).strip().lower()
                    if s_val and len(s_val) >= 2:
                        self.deleted_keys.add(s_val)
                        if not has_strong_id:
                            s_norm = strip_vietnamese_accents(s_val)
                            if s_norm and len(s_norm) >= 2:
                                self.deleted_keys.add(s_norm)
                        added = True
            if added and auto_save:
                self._save_deleted_keys()
            return added

    def purge_deleted_records(self, auto_save=True):
        """Xóa khỏi bộ nhớ (students & roster) các học viên có mặt trong danh sách deleted_keys."""
        with self._lock:
            if not self.deleted_keys:
                return 0
            removed_st = 0
            for sk in list(self.students.keys()):
                s = self.students[sk]
                if not isinstance(s, dict):
                    continue
                if self.is_student_deleted(s.get('mahv'), s.get('cccd'), s.get('hoten')) or str(sk).strip().lower() in self.deleted_keys:
                    self.students.pop(sk, None)
                    removed_st += 1
            removed_r = 0
            for rk in list(self.roster.keys()):
                r = self.roster[rk]
                if not isinstance(r, dict):
                    continue
                if self.is_student_deleted(r.get('mahv'), r.get('cccd'), r.get('hoten')) or str(rk).strip().lower() in self.deleted_keys:
                    self.roster.pop(rk, None)
                    removed_r += 1
            if auto_save:
                if removed_r > 0:
                    self._save_roster()
                if removed_st > 0:
                    self._save()
            return removed_st + removed_r

    def unmark_student_deleted(self, mahv=None, cccd=None, hoten=None, key=None, auto_save=True):
        """Xóa học viên khỏi danh sách đã xóa khi người dùng chủ động nạp lại."""
        with self._lock:
            removed = False
            for val in (mahv, cccd, hoten, key):
                if val:
                    s_val = str(val).strip().lower()
                    if s_val in self.deleted_keys:
                        self.deleted_keys.remove(s_val)
                        removed = True
                    s_norm = strip_vietnamese_accents(s_val)
                    if s_norm in self.deleted_keys:
                        self.deleted_keys.remove(s_norm)
                        removed = True
            if removed and auto_save:
                self._save_deleted_keys()
            return removed

    def _load_roster(self):
        if os.path.exists(ROSTER_FILE):
            try:
                with open(ROSTER_FILE, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        return data
            except Exception as e:
                print(f"⚠️ Lỗi đọc {ROSTER_FILE}: {e}")
                try:
                    shutil.copyfile(ROSTER_FILE, f"{ROSTER_FILE}.corrupt.{int(time.time())}")
                except Exception:
                    pass
                # Thử khôi phục từ backup gần nhất
                for bf in sorted((f for f in os.listdir(BACKUP_DIR) if f.startswith('roster_') and f.endswith('.json')), reverse=True):
                    try:
                        with open(os.path.join(BACKUP_DIR, bf), 'r', encoding='utf-8') as f:
                            data = json.load(f)
                            if isinstance(data, dict):
                                print(f"✅ Đã khôi phục roster từ backup: {bf}")
                                return data
                    except Exception:
                        continue
                return {}
        return {}

    def _save_roster(self):
        with self._lock:
            try:
                _atomic_write_json(ROSTER_FILE, self.roster)
                _rotate_daily_backup(ROSTER_FILE, 'roster', keep_days=30)
                self._stats_cache = None
                self.version += 1
                self.last_modified = time.time()
                notify_data_changed()
            except Exception as e:
                print("Lỗi lưu danh sách gốc:", e)

    def _load(self):
        if os.path.exists(STUDENTS_FILE):
            try:
                with open(STUDENTS_FILE, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        return data
            except Exception as e:
                print(f"⚠️ Lỗi đọc {STUDENTS_FILE}: {e}")
                self._corrupt_load = True
                try:
                    shutil.copyfile(STUDENTS_FILE, f"{STUDENTS_FILE}.corrupt.{int(time.time())}")
                except Exception:
                    pass
                for bf in sorted((f for f in os.listdir(BACKUP_DIR) if f.startswith('students_') and f.endswith('.json')), reverse=True):
                    try:
                        with open(os.path.join(BACKUP_DIR, bf), 'r', encoding='utf-8') as f:
                            data = json.load(f)
                            if isinstance(data, dict):
                                print(f"✅ Đã khôi phục CSDL từ backup: {bf}")
                                self._corrupt_load = False
                                return data
                    except Exception:
                        continue
                return {}
        return {}

    def _save(self):
        with self._lock:
            try:
                _atomic_write_json(STUDENTS_FILE, self.students)
                self._corrupt_load = False
                self._stats_cache = None
                self.version += 1
                self.last_modified = time.time()
                notify_data_changed()
                _rotate_daily_backup(STUDENTS_FILE, 'students', keep_days=30)
            except Exception as e:
                print("Lỗi lưu cơ sở dữ liệu:", e)

    def save(self):
        """Lưu cơ sở dữ liệu học viên ra đĩa."""
        return self._save()

    def calculate_progress(self, student):
        """Tính toán tỷ lệ hoàn thành % và các chỉ tiêu chuẩn hóa theo hạng xe."""
        hang = (student.get('hang') or '').strip().upper()
        # Tìm benchmark phù hợp (ưu tiên hạng nâng trước hạng đơn)
        bm = BENCHMARKS_UPPER.get(hang)
        if not bm:
            if 'CM-CE' in hang or 'CM - CE' in hang: bm = BENCHMARKS['CM-CE']
            elif 'C-E' in hang or 'C - E' in hang or 'C LÊN E' in hang: bm = BENCHMARKS['C-E']
            elif 'C-D' in hang or 'C - D' in hang or 'C LÊN D' in hang: bm = BENCHMARKS['C-D']
            elif 'B-CM' in hang or 'B LÊN' in hang or 'CM' in hang or 'LÊN' in hang: bm = BENCHMARKS['B-CM']
            elif 'B.01' in hang or 'B1' in hang: bm = BENCHMARKS['B.01']
            elif 'C1' in hang: bm = BENCHMARKS['C1']
            elif 'C' in hang and 'B' not in hang: bm = BENCHMARKS['C1']
            elif 'B' in hang: bm = BENCHMARKS['B']
            else: bm = BENCHMARKS['B']

        target_km = bm['km']
        target_gio = bm['gio']
        dem_min = float(bm.get('dem', 2.0))
        tudong_min = float(bm.get('tudong_min', 0.0))

        curr_km = float(student.get('quangduong', 0.0) or 0.0)
        curr_gio = float(student.get('thoigian', 0.0) or 0.0)
        curr_dem = float(student.get('thoigian_dem', 0.0) or 0.0)
        curr_tudong = float(student.get('thoigian_tudong', 0.0) or 0.0)

        pct_km = min(100.0, round((curr_km / target_km) * 100, 1)) if target_km > 0 else 100.0
        pct_gio = min(100.0, round((curr_gio / target_gio) * 100, 1)) if target_gio > 0 else 100.0
        overall_pct = min(100.0, round((pct_km * 0.6) + (pct_gio * 0.4), 1))

        # Đánh giá điều kiện từng trường dữ liệu (Đủ / Thiếu)
        is_km_ok = curr_km >= (target_km - 0.5)
        is_gio_ok = curr_gio >= (target_gio - 0.05)
        is_dem_ok = curr_dem >= (dem_min - 0.05)
        is_tudong_ok = (tudong_min == 0.0) or (curr_tudong >= (tudong_min - 0.05))

        songay_dat = bool(student.get('songay_dat', False))
        songay_str = (student.get('songay_str') or '').strip()
        lich_trinh = student.get('lich_trinh_ngay', []) or []
        target_days = int(bm.get('days', 5))

        # Tự động đồng bộ số ngày từ lịch trình phiên nếu songay_str rỗng hoặc 0/5
        if (not songay_str or songay_str in ('', '0/5 ngày', '0 ngày')) and len(lich_trinh) > 0:
            if target_days > 0:
                songay_str = f"{len(lich_trinh)}/{target_days} ngày"
            else:
                songay_str = f"{len(lich_trinh)} ngày"
            student['songay_str'] = songay_str

        if target_days == 0 and (curr_km > 0 or curr_gio > 0 or len(lich_trinh) > 0):
            songay_dat = True
        else:
            m_day = re.search(r'(\d+)\s*/\s*(\d+)', songay_str)
            if m_day and int(m_day.group(2)) > 0 and int(m_day.group(1)) >= int(m_day.group(2)):
                songay_dat = True

        student['target_km'] = target_km
        student['target_gio'] = target_gio
        student['thoigian_dem_toithieu'] = dem_min
        student['thoigian_tudong_toithieu'] = tudong_min
        student['pct_km'] = pct_km
        student['pct_gio'] = pct_gio
        student['overall_pct'] = overall_pct

        student['quangduong_dat'] = is_km_ok
        student['thoigian_dat'] = is_gio_ok
        student['thoigian_dem_dat'] = is_dem_ok
        student['thoigian_tudong_dat'] = is_tudong_ok
        student['songay_dat'] = songay_dat

        student['quangduong_thieu'] = max(0.0, round(target_km - curr_km, 1))
        student['thoigian_thieu'] = max(0.0, round(target_gio - curr_gio, 1))
        student['thoigian_dem_thieu'] = max(0.0, round(dem_min - curr_dem, 1))
        student['thoigian_tudong_thieu'] = max(0.0, round(tudong_min - curr_tudong, 1))

        student['has_lythuyet'] = bool(student.get('lythuyet_pdf_url') or student.get('has_lythuyet'))
        student['has_phien_pdf'] = bool(student.get('pdf_url'))

        # Đánh giá trạng thái phiên học (Phiên hợp lệ, Lỗi vĩnh viễn, hoặc Chờ đồng bộ)
        if student.get('has_permanent_error') or student.get('phien_permanent_reasons'):
            student['phien_status'] = 'Lỗi vĩnh viễn (Y/c chạy bù)'
        elif student.get('phien_recoverable_cars'):
            cars_str = ", ".join(student.get('phien_recoverable_cars', []))
            student['phien_status'] = f"Chờ đồng bộ ({cars_str})"
        elif student.get('so_phien_loi', 0) > 0:
            student['phien_status'] = f"Có {student.get('so_phien_loi')} phiên lỗi"
        elif student.get('so_phien_hople', 0) > 0:
            student['phien_status'] = 'Hợp lệ'
        elif not student.get('phien_status'):
            student['phien_status'] = 'Chưa tra phiên'

        # Đánh giá lại kết quả tổng DAT
        if is_km_ok and is_gio_ok and is_dem_ok and is_tudong_ok and songay_dat:
            student['ketqua'] = 'Đạt'
        elif curr_km == 0 and curr_gio == 0 and not songay_dat:
            student['ketqua'] = 'Chưa tra DAT'
        else:
            student['ketqua'] = 'Chưa Đạt'

        # Đánh giá điều kiện thi tốt nghiệp từ PDF lý thuyết
        try:
            import totnghiep_service
            student = totnghiep_service.evaluate_student(student, DOWNLOADS_DIR)
        except Exception as e:
            student['dieukien_totnghiep'] = student.get('dieukien_totnghiep', 'Chưa tra LT')

        return student

    def upsert_student(self, student_data, auto_save=True):
        if not student_data:
            return None

        data = dict(student_data)
        mahv = (data.get('mahv') or '').strip()
        cccd = (data.get('cccd') or '').strip()
        hoten = (data.get('hoten') or '').strip()

        with self._lock:
            # Kiểm tra nếu học viên này đã bị người dùng xóa: Tuyệt đối không cho phép tự động nạp lại
            if self.is_student_deleted(mahv, cccd, hoten) and not data.get('_force_unmark_deleted'):
                return None
            if data.get('_force_unmark_deleted'):
                self.unmark_student_deleted(mahv, cccd, hoten)

            if data.get('is_my_query') is None:
                data['is_my_query'] = True

            # 1. Tìm key hiện có qua MAHV, CCCD hoặc Họ tên (không gộp người khác CCCD/Mã HV)
            existing_key = None
            if mahv and mahv in self.students:
                existing_key = mahv
            elif cccd and cccd in self.students:
                existing_key = cccd
            else:
                for k, s in self.students.items():
                    if (mahv and s.get('mahv') == mahv) or (cccd and s.get('cccd') == cccd):
                        existing_key = k
                        break
                if not existing_key and hoten:
                    hoten_norm = strip_vietnamese_accents(hoten)
                    for k, s in self.students.items():
                        s_hoten = (s.get('hoten') or '').strip()
                        if s_hoten.lower() == hoten.lower() or (hoten_norm and strip_vietnamese_accents(s_hoten) == hoten_norm):
                            s_c = (s.get('cccd') or '').strip()
                            s_m = (s.get('mahv') or '').strip()
                            if (cccd and s_c and cccd != s_c) or (mahv and s_m and mahv != s_m):
                                continue
                            existing_key = k
                            break

            now_str = datetime.now().strftime('%d/%m/%Y %H:%M:%S')

            if existing_key:
                target_key = mahv if mahv else existing_key
                existing = self.students.pop(existing_key) if (target_key != existing_key and target_key) else self.students[existing_key]

                is_dat_payload = bool(data.get('is_dat_embed'))
                force_dat = bool(data.get('_force_overwrite') or data.get('_force_dat_overwrite'))
                new_dat_mid = _parse_snowflake(data.get('dat_msg_id') or (data.get('msg_id') if is_dat_payload else ''))
                old_dat_mid = _parse_snowflake(existing.get('dat_msg_id') or (existing.get('msg_id') if existing.get('is_dat_embed') else ''))
                is_stale_dat_payload = bool(is_dat_payload and not force_dat and old_dat_mid > 0 and new_dat_mid > 0 and new_dat_mid < old_dat_mid)
                is_dat_authoritative = bool(force_dat or (is_dat_payload and not is_stale_dat_payload))

                for k, v in data.items():
                    if k.startswith('_'):
                        continue
                    if is_stale_dat_payload and k in DAT_AUTHORITATIVE_FIELDS:
                        continue
                    if v is not None:
                        if k == 'lich_trinh_ngay':
                            if not is_dat_authoritative:
                                if not v and existing.get('lich_trinh_ngay'):
                                    continue
                                if len(v or []) < len(existing.get('lich_trinh_ngay') or []):
                                    continue
                        if k == 'note' and not v and existing.get('note'):
                            continue
                        # Chỉ chặn giảm quãng đường / thời gian khi KHÔNG phải bản chụp /dat mới từ Discord
                        if k in ('quangduong', 'thoigian', 'thoigian_dem', 'thoigian_tudong'):
                            curr_v = float(existing.get(k, 0.0) or 0.0)
                            new_v = float(v or 0.0)
                            if new_v < curr_v and not is_dat_authoritative:
                                continue
                        # Chỉ chặn ghi đè số ngày rỗng/0/5 khi KHÔNG phải bản chụp /dat mới từ Discord
                        if k == 'songay_str' and not is_dat_authoritative and (not v or v in ('', '0/5 ngày')) and existing.get('songay_str') and existing.get('songay_str') not in ('', '0/5 ngày'):
                            continue
                        if k == 'songay_dat' and not is_dat_authoritative and not v and existing.get('songay_dat') is True:
                            continue
                        # Bảo vệ kết quả lý thuyết và xe phân: xe_phan CHỈ được cập nhật từ kết quả đọc PDF lý thuyết
                        if k == 'xe_phan':
                            if data.get('totnghiep_has_pdf') is True or data.get('xe_phan_source') == 'lythuyet_pdf':
                                existing['xe_phan'] = v or ''
                                existing['xe_phan_source'] = 'lythuyet_pdf'
                            continue
                        if k == 'xe_phan_source':
                            if v == 'lythuyet_pdf':
                                existing['xe_phan_source'] = 'lythuyet_pdf'
                            continue
                        if k in ('lythuyet_status', 'dieukien_totnghiep', 'lythuyet_pdf_url', 'lythuyet_pdf_filename', 'lythuyet_evaluated_url') and not v and existing.get(k):
                            continue
                        if k in ('dieukien_totnghiep', 'lythuyet_status') and v in ('Chưa tra LT', 'Chưa tra', '') and existing.get(k) in ('Đạt', 'Không'):
                            continue
                        if v == '' and k in ('hoten', 'mahv', 'cccd', 'ngaysinh', 'khoa', 'hang', 'sdt', 'pdf_url') and existing.get(k):
                            continue
                        # Bảo vệ dữ liệu Cabin & Cao tốc đã đồng bộ từ laixetrungbo.net
                        # khỏi bị các lệnh /dat hoặc /lythuyet ghi đè rỗng/0/False
                        if k in (
                            'cabin_web_synced', 'cabin_web_sync_at', 'cabin_source', 'cabin_gio_str', 'cabin_seconds',
                            'cabin_threshold_seconds', 'cabin_hours', 'cabin_bai_hoan_thanh', 'cabin_bai_count',
                            'cabin_sessions_count', 'cabin_dat', 'cabin_last_session_end', 'cabin_ghi_chu',
                            'cabin_phien', 'caotoc_applies', 'caotoc_gio_str', 'caotoc_seconds', 'caotoc_hours',
                            'caotoc_km', 'caotoc_van_toc_tb', 'caotoc_sessions_count', 'caotoc_dat',
                            'caotoc_ghi_chu', 'cabin_pull_last_result',
                        ):
                            if not data.get('cabin_web_synced') and not data.get('_force_overwrite'):
                                if existing.get('cabin_web_synced') and v in (None, '', [], 0, 0.0, False):
                                    continue
                        existing[k] = v

                if is_dat_authoritative:
                    if new_dat_mid > 0:
                        existing['dat_msg_id'] = str(new_dat_mid)
                    dat_time = data.get('dat_msg_time') or (data.get('msg_time') if is_dat_payload else '')
                    if dat_time:
                        existing['dat_msg_time'] = dat_time

                existing['updated_at'] = now_str
                self.students[target_key] = self.calculate_progress(existing)

                # Tự động cập nhật Mã HV & CCCD vào Roster ban đầu để nhớ tên tra cứu cho lần sau
                if hoten or mahv or cccd:
                    norm_name = strip_vietnamese_accents(hoten)
                    roster_mod = False
                    matched_rk = None
                    for rk, r in self.roster.items():
                        r_norm = strip_vietnamese_accents(r.get('hoten', ''))
                        r_m = (r.get('mahv') or '').strip()
                        r_c = (r.get('cccd') or '').strip()
                        if (mahv and r_m == mahv) or (cccd and r_c == cccd):
                            matched_rk = rk
                            break
                        if norm_name and r_norm == norm_name:
                            if (cccd and r_c and cccd != r_c) or (mahv and r_m and mahv != r_m):
                                continue
                            matched_rk = rk
                            break
                    if matched_rk:
                        r = self.roster[matched_rk]
                        if mahv and r.get('mahv') != mahv: r['mahv'] = mahv; roster_mod = True
                        if cccd and r.get('cccd') != cccd: r['cccd'] = cccd; roster_mod = True
                        if data.get('khoa') and not r.get('khoa'): r['khoa'] = data.get('khoa'); roster_mod = True
                        if data.get('hang') and not r.get('hang'): r['hang'] = data.get('hang'); roster_mod = True
                    else:
                        self.roster[cccd or mahv or hoten] = {
                            'hoten': hoten,
                            'cccd': cccd,
                            'mahv': mahv,
                            'khoa': data.get('khoa', ''),
                            'hang': data.get('hang', ''),
                            'ngaysinh': data.get('ngaysinh', '')
                        }
                        roster_mod = True
                    if roster_mod:
                        self._save_roster()

                if auto_save: self._save()
                return self.students[target_key]
            else:
                key = mahv or cccd or hoten
                if not key:
                    return None
                clean_data = {k: v for k, v in data.items() if not k.startswith('_')}
                if clean_data.get('is_dat_embed'):
                    if clean_data.get('msg_id'):
                        clean_data.setdefault('dat_msg_id', str(clean_data.get('msg_id')))
                    if clean_data.get('msg_time'):
                        clean_data.setdefault('dat_msg_time', clean_data.get('msg_time'))
                clean_data['created_at'] = now_str
                clean_data['updated_at'] = now_str
                clean_data['note'] = clean_data.get('note', '')
                self.students[key] = self.calculate_progress(clean_data)

                # Tự động cập nhật Mã HV & CCCD vào Roster ban đầu
                if hoten or mahv or cccd:
                    norm_name = strip_vietnamese_accents(hoten)
                    roster_mod = False
                    matched_rk = None
                    for rk, r in self.roster.items():
                        r_norm = strip_vietnamese_accents(r.get('hoten', ''))
                        r_m = (r.get('mahv') or '').strip()
                        r_c = (r.get('cccd') or '').strip()
                        if (mahv and r_m == mahv) or (cccd and r_c == cccd):
                            matched_rk = rk
                            break
                        if norm_name and r_norm == norm_name:
                            if (cccd and r_c and cccd != r_c) or (mahv and r_m and mahv != r_m):
                                continue
                            matched_rk = rk
                            break
                    if matched_rk:
                        r = self.roster[matched_rk]
                        if mahv and r.get('mahv') != mahv: r['mahv'] = mahv; roster_mod = True
                        if cccd and r.get('cccd') != cccd: r['cccd'] = cccd; roster_mod = True
                    else:
                        self.roster[cccd or mahv or hoten] = {
                            'hoten': hoten,
                            'cccd': cccd,
                            'mahv': mahv,
                            'khoa': clean_data.get('khoa', ''),
                            'hang': clean_data.get('hang', ''),
                            'ngaysinh': clean_data.get('ngaysinh', '')
                        }
                        roster_mod = True
                    if roster_mod:
                        self._save_roster()

                if auto_save: self._save()
                return self.students[key]

    def upsert_many(self, students_list):
        with self._lock:
            count = 0
            for s in students_list:
                if self.upsert_student(s, auto_save=False):
                    count += 1
            if count > 0:
                self._save()
            return count

    def find_student(self, identifier):
        if not identifier: return None
        q = str(identifier).strip().lower()
        with self._lock:
            if q in self.students:
                return self.students[q]
            for s in self.students.values():
                if ((s.get('mahv') or '').lower() == q or 
                    (s.get('cccd') or '').lower() == q or 
                    (s.get('hoten') or '').strip().lower() == q):
                    return s
            return None

    def update_note(self, student_id, note_text):
        with self._lock:
            if student_id in self.students:
                self.students[student_id]['note'] = (note_text or '').strip()
                self.students[student_id]['updated_at'] = datetime.now().strftime('%d/%m/%Y %H:%M:%S')
                self._save()
                return True
            return False

    def get_all(self, keyword=None, status_filter='all', course_filter='all', sort_by='updated'):
        with self._lock:
            results = list(self.students.values())

        # Lọc theo từ khóa (Tên có dấu hoặc không dấu, CCCD, Mã HV, Khóa, Ghi chú, SĐT, Tags)
        if keyword:
            kw = keyword.lower().strip()
            kw_norm = strip_vietnamese_accents(kw)
            results = [
                s for s in results
                if (kw in (s.get('hoten') or '').lower() or
                    (kw_norm and kw_norm in strip_vietnamese_accents(s.get('hoten') or '')) or
                    kw in (s.get('mahv') or '').lower() or
                    kw in (s.get('cccd') or '').lower() or
                    kw in (s.get('khoa') or '').lower() or
                    kw in (s.get('phone') or s.get('sdt') or '').lower() or
                    any(kw in str(t).lower() or (kw_norm and kw_norm in strip_vietnamese_accents(str(t))) for t in (s.get('tags') or [])) or
                    kw in (s.get('note') or '').lower() or
                    (kw_norm and kw_norm in strip_vietnamese_accents(s.get('note') or '')))
            ]

        # Lọc theo khóa học
        if course_filter and course_filter != 'all':
            results = [s for s in results if s.get('khoa') == course_filter]

        # Lọc theo trạng thái
        if status_filter == 'pass':
            results = [s for s in results if s.get('ketqua') == 'Đạt']
        elif status_filter == 'fail_day':
            results = [s for s in results if s.get('songay_dat') is False and s.get('quangduong_dat') is True]
        elif status_filter == 'fail_km':
            results = [s for s in results if s.get('quangduong_dat') is False or s.get('thoigian_dat') is False]
        elif status_filter == 'fail_all':
            results = [s for s in results if s.get('ketqua') != 'Đạt']
        elif status_filter == 'totnghiep_pass':
            results = [s for s in results if s.get('dieukien_totnghiep') == 'Đạt']
        elif status_filter == 'totnghiep_fail':
            results = [s for s in results if s.get('dieukien_totnghiep') == 'Không']
        elif status_filter == 'phien_error':
            results = [s for s in results if bool(s.get('has_permanent_error'))]
        elif status_filter == 'almost_done':
            results = [s for s in results if 85.0 <= float(s.get('overall_pct') or 0.0) < 100.0 and s.get('ketqua') != 'Đạt']
        elif status_filter == 'dat_pass_tn_fail':
            results = [s for s in results if s.get('ketqua') == 'Đạt' and s.get('dieukien_totnghiep') != 'Đạt']
        elif status_filter == 'missing_dem':
            results = [s for s in results if s.get('thoigian_dem_dat') is False]
        elif status_filter == 'missing_tudong':
            results = [s for s in results if s.get('thoigian_tudong_dat') is False]

        # Sắp xếp
        if sort_by == 'name':
            results.sort(key=lambda x: ((x.get('hoten') or '').strip().split()[-1] if (x.get('hoten') or '').strip() else ''))
        elif sort_by == 'km_desc':
            results.sort(key=lambda x: float(x.get('quangduong', 0.0) or 0.0), reverse=True)
        elif sort_by == 'pct_desc':
            results.sort(key=lambda x: float(x.get('overall_pct', 0.0) or 0.0), reverse=True)
        else:
            results.sort(key=lambda x: _parse_dt_sort_key(x.get('updated_at', '')), reverse=True)

        return results

    def get_by_id(self, student_id):
        if not student_id:
            return None
        sid = str(student_id).strip()
        with self._lock:
            if sid in self.students:
                return self.students[sid]
            sid_norm = strip_vietnamese_accents(sid)
            for s in self.students.values():
                if str(s.get('mahv', '')).strip() == sid or str(s.get('cccd', '')).strip() == sid:
                    return s
                name_raw = str(s.get('hoten', '')).strip()
                if name_raw.lower() == sid.lower() or strip_vietnamese_accents(name_raw) == sid_norm:
                    return s
            return None

    def delete_student(self, student_id):
        """
        Xóa triệt để học viên khỏi cả CSDL kết quả (students) VÀ Danh sách gốc (roster).
        Đảm bảo không xóa lây sang học viên khác trùng tên khi đã có Mã HV/CCCD.
        """
        if not student_id:
            return False
        sid = str(student_id).strip()
        deleted = False
        target_student = None

        with self._lock:
            # 1. Tìm thông tin học viên trước khi xóa để gom đủ cccd, mahv
            if sid in self.students:
                target_student = self.students[sid]
            else:
                sid_norm = strip_vietnamese_accents(sid)
                for k, s in list(self.students.items()):
                    if str(s.get('mahv', '')).strip() == sid or str(s.get('cccd', '')).strip() == sid:
                        target_student = s
                        break
                    name_raw = str(s.get('hoten', '')).strip()
                    if name_raw.lower() == sid.lower() or strip_vietnamese_accents(name_raw) == sid_norm:
                        target_student = s
                        break

            # Nếu học viên có Mã HV hoặc CCCD -> chỉ xóa theo ID định danh (không purge theo tên để tránh xóa lây người trùng tên)
            t_mahv = str(target_student.get('mahv', '')).strip().lower() if target_student else ''
            t_cccd = str(target_student.get('cccd', '')).strip().lower() if target_student else ''
            has_strong_id = bool(t_mahv or t_cccd)

            keys_to_purge = {sid.lower()} if not has_strong_id else set()
            if not has_strong_id:
                sid_norm = strip_vietnamese_accents(sid).lower()
                if sid_norm:
                    keys_to_purge.add(sid_norm)

            if target_student:
                if t_mahv:
                    keys_to_purge.add(t_mahv)
                if t_cccd:
                    keys_to_purge.add(t_cccd)
                if not has_strong_id and target_student.get('hoten'):
                    h = str(target_student['hoten']).strip().lower()
                    keys_to_purge.add(h)
                    keys_to_purge.add(strip_vietnamese_accents(h))

            # 2. Xóa khỏi self.students
            if sid in self.students:
                del self.students[sid]
                deleted = True
            for k, s in list(self.students.items()):
                k_low = str(k).strip().lower()
                s_mahv = str(s.get('mahv', '')).strip().lower()
                s_cccd = str(s.get('cccd', '')).strip().lower()
                if has_strong_id:
                    match = (
                        (t_mahv and (s_mahv == t_mahv or k_low == t_mahv)) or
                        (t_cccd and (s_cccd == t_cccd or k_low == t_cccd))
                    )
                else:
                    k_norm = strip_vietnamese_accents(k_low)
                    s_hoten = str(s.get('hoten', '')).strip().lower()
                    s_norm = strip_vietnamese_accents(s_hoten)
                    match = (
                        k_low in keys_to_purge or k_norm in keys_to_purge or
                        (s_mahv and s_mahv in keys_to_purge) or
                        (s_cccd and s_cccd in keys_to_purge) or
                        (s_hoten and s_hoten in keys_to_purge) or
                        (s_norm and s_norm in keys_to_purge)
                    )
                if match:
                    del self.students[k]
                    deleted = True

            # 3. Xóa khỏi self.roster
            roster_deleted = False
            for rk, r in list(self.roster.items()):
                rk_low = str(rk).strip().lower()
                r_mahv = str(r.get('mahv', '')).strip().lower()
                r_cccd = str(r.get('cccd', '')).strip().lower()
                if has_strong_id:
                    match_r = (
                        (t_mahv and (r_mahv == t_mahv or rk_low == t_mahv)) or
                        (t_cccd and (r_cccd == t_cccd or rk_low == t_cccd))
                    )
                else:
                    rk_norm = strip_vietnamese_accents(rk_low)
                    r_hoten = str(r.get('hoten', '')).strip().lower()
                    r_norm = strip_vietnamese_accents(r_hoten)
                    match_r = (
                        rk_low in keys_to_purge or rk_norm in keys_to_purge or
                        (r_mahv and r_mahv in keys_to_purge) or
                        (r_cccd and r_cccd in keys_to_purge) or
                        (r_hoten and r_hoten in keys_to_purge) or
                        (r_norm and r_norm in keys_to_purge)
                    )
                if match_r:
                    del self.roster[rk]
                    roster_deleted = True

            # Ghi nhận vào danh sách xóa vĩnh viễn để chặn mọi luồng Discord hay ngầm tự ý nạp lại
            if target_student:
                self.mark_student_deleted(
                    mahv=target_student.get('mahv'),
                    cccd=target_student.get('cccd'),
                    hoten=target_student.get('hoten'),
                    key=sid
                )
            else:
                self.mark_student_deleted(key=sid)

            if deleted or roster_deleted:
                if deleted:
                    self._save()
                if roster_deleted:
                    self._save_roster()
                return True
            return False

    def delete_courses(self, course_names):
        """
        Xóa toàn bộ học viên thuộc một hoặc nhiều khóa học đã thi xong.
        Hỗ trợ: chuỗi 1 khóa, chuỗi ngăn cách dấu phẩy, hoặc danh sách list/tuple/set.
        """
        if not course_names:
            return 0
        if isinstance(course_names, str):
            c_list = [c.strip().lower() for c in course_names.split(',') if c.strip()]
        elif isinstance(course_names, (list, tuple, set)):
            c_list = [str(c).strip().lower() for c in course_names if str(c).strip()]
        else:
            c_list = [str(course_names).strip().lower()]

        if not c_list:
            return 0

        target_courses = set(c_list)
        with self._lock:
            # 1. Thu thập danh sách học viên thuộc các khóa cần xóa
            target_keys = set()
            for k, s in list(self.students.items()):
                s_khoa = str(s.get('khoa') or '').strip().lower()
                if s_khoa in target_courses:
                    if k: target_keys.add(str(k).strip().lower())
                    if s.get('mahv'): target_keys.add(str(s['mahv']).strip().lower())
                    if s.get('cccd'): target_keys.add(str(s['cccd']).strip().lower())
                    if s.get('hoten'):
                        target_keys.add(str(s['hoten']).strip().lower())
                        target_keys.add(strip_vietnamese_accents(s['hoten']).lower())

            for rk, r in list(self.roster.items()):
                r_khoa = str(r.get('khoa') or '').strip().lower()
                if r_khoa in target_courses:
                    if rk: target_keys.add(str(rk).strip().lower())
                    if r.get('mahv'): target_keys.add(str(r['mahv']).strip().lower())
                    if r.get('cccd'): target_keys.add(str(r['cccd']).strip().lower())
                    if r.get('hoten'):
                        target_keys.add(str(r['hoten']).strip().lower())
                        target_keys.add(strip_vietnamese_accents(r['hoten']).lower())

            # Loại bỏ hoàn toàn chuỗi rỗng và chuỗi quá ngắn khỏi target_keys để không bao giờ xóa nhầm học viên khác
            target_keys = {tk for tk in target_keys if tk and len(tk) >= 2}

            # Ghi nhận theo batch một lần vào deleted_keys (ưu tiên Mã HV/CCCD nếu có)
            changed_deleted = False
            for k, s in list(self.students.items()):
                if str(s.get('khoa') or '').strip().lower() in target_courses:
                    if self.mark_student_deleted(mahv=s.get('mahv'), cccd=s.get('cccd'), hoten=s.get('hoten'), key=k, auto_save=False):
                        changed_deleted = True
            for rk, r in list(self.roster.items()):
                if str(r.get('khoa') or '').strip().lower() in target_courses:
                    if self.mark_student_deleted(mahv=r.get('mahv'), cccd=r.get('cccd'), hoten=r.get('hoten'), key=rk, auto_save=False):
                        changed_deleted = True
            if changed_deleted:
                self._save_deleted_keys()

            count = 0
            # 2. Xóa khỏi self.students (ưu tiên khớp theo khóa học hoặc ID định danh)
            for k, s in list(self.students.items()):
                s_khoa = str(s.get('khoa') or '').strip().lower()
                s_mahv = str(s.get('mahv') or '').strip().lower()
                s_cccd = str(s.get('cccd') or '').strip().lower()
                should_delete = (
                    (s_khoa and s_khoa in target_courses) or
                    (s_mahv and s_mahv in target_keys) or
                    (s_cccd and s_cccd in target_keys) or
                    (not s_mahv and not s_cccd and str(k).strip().lower() in target_keys)
                )
                if should_delete:
                    del self.students[k]
                    count += 1

            # 3. Xóa khỏi self.roster
            roster_count = 0
            for rk, r in list(self.roster.items()):
                r_khoa = str(r.get('khoa') or '').strip().lower()
                r_mahv = str(r.get('mahv') or '').strip().lower()
                r_cccd = str(r.get('cccd') or '').strip().lower()
                should_delete_r = (
                    (r_khoa and r_khoa in target_courses) or
                    (r_mahv and r_mahv in target_keys) or
                    (r_cccd and r_cccd in target_keys) or
                    (not r_mahv and not r_cccd and str(rk).strip().lower() in target_keys)
                )
                if should_delete_r:
                    del self.roster[rk]
                    roster_count += 1

            if count > 0 or roster_count > 0:
                if count > 0:
                    self._save()
                if roster_count > 0:
                    self._save_roster()

            return count if count > 0 else roster_count

    def delete_course(self, course_name):
        return self.delete_courses(course_name)

    def clear_all(self, include_roster=False):
        with self._lock:
            self.students = {}
            self._save()
            if include_roster:
                self.roster = {}
                self._save_roster()

    def get_statistics(self):
        with self._lock:
            if self._stats_cache is not None:
                return dict(self._stats_cache)
            calc_version = self.version
            students_list = list(self.students.values())

        total = len(students_list)
        passed = sum(1 for s in students_list if s.get('ketqua') == 'Đạt')
        missing_days = sum(1 for s in students_list if s.get('songay_dat') is False and s.get('quangduong_dat') is True)
        missing_km = sum(1 for s in students_list if s.get('quangduong_dat') is False or s.get('thoigian_dat') is False)
        totnghiep_passed = sum(1 for s in students_list if s.get('dieukien_totnghiep') == 'Đạt')
        totnghiep_failed = sum(1 for s in students_list if s.get('dieukien_totnghiep') == 'Không')

        # One-pass grouping for courses and total_km (siêu tốc khi nhiều truy cập)
        total_km = 0.0
        course_buckets = {}
        for s in students_list:
            km = float(s.get('quangduong', 0.0) or 0.0)
            total_km += km
            c = s.get('khoa')
            if c:
                if c not in course_buckets:
                    course_buckets[c] = {'total': 0, 'passed': 0, 'totnghiep_passed': 0, 'km_sum': 0.0}
                b = course_buckets[c]
                b['total'] += 1
                if s.get('ketqua') == 'Đạt':
                    b['passed'] += 1
                if s.get('dieukien_totnghiep') == 'Đạt':
                    b['totnghiep_passed'] += 1
                b['km_sum'] += km

        courses = sorted(list(course_buckets.keys()))
        course_stats = {}
        for c in courses:
            b = course_buckets[c]
            cnt = max(1, b['total'])
            course_stats[c] = {
                'total': b['total'],
                'passed': b['passed'],
                'totnghiep_passed': b['totnghiep_passed'],
                'avg_km': round(b['km_sum'] / cnt, 1)
            }

        res = {
            'total': total,
            'passed': passed,
            'missing_days': missing_days,
            'missing_km': missing_km,
            'totnghiep_passed': totnghiep_passed,
            'totnghiep_failed': totnghiep_failed,
            'courses': courses,
            'course_stats': course_stats,
            'total_km': round(total_km, 2)
        }
        with self._lock:
            if self.version == calc_version:
                self._stats_cache = res
        return dict(res)

    def get_courses(self):
        """Trả về danh sách khóa học đã sắp xếp (tận dụng cache thống kê, thread-safe)."""
        return list(self.get_statistics().get('courses', []))

    # =========================================================================
    # QUẢN LÝ DANH SÁCH HỌC VIÊN BAN ĐẦU (MASTER ROSTER & SMART RESOLUTION)
    # =========================================================================

    def add_to_roster(self, student_data, auto_save=True):
        """Thêm hoặc cập nhật một học viên vào Danh Sách Học Viên Ban Đầu."""
        if not student_data: return None
        
        hoten = str(student_data.get('hoten') or '').strip()
        cccd = re.sub(r'\D', '', str(student_data.get('cccd') or ''))
        mahv = str(student_data.get('mahv') or '').strip()
        ngaysinh = str(student_data.get('ngaysinh') or '').strip()
        hang = str(student_data.get('hang') or '').strip().upper()
        khoa = str(student_data.get('khoa') or '').strip()
        sdt = str(student_data.get('sdt') or '').strip()
        ghichu = str(student_data.get('ghichu') or student_data.get('note') or '').strip()

        if not hoten and not cccd and not mahv:
            return None

        # Khóa định danh ưu tiên: CCCD > Mã HV > Họ tên
        key = cccd or mahv or hoten
        now_str = datetime.now().strftime('%d/%m/%Y %H:%M:%S')

        with self._lock:
            # Khi người dùng chủ động nạp học viên vào danh sách gốc: gỡ bỏ khỏi danh sách đã xóa
            self.unmark_student_deleted(mahv=mahv, cccd=cccd, hoten=hoten, key=key, auto_save=auto_save)

            # Kiểm tra xem đã có học viên này trong danh sách gốc chưa (không gộp người khác CCCD/Mã HV)
            existing_key = None
            if key in self.roster:
                existing_key = key
            else:
                for k, s in self.roster.items():
                    s_c = (s.get('cccd') or '').strip()
                    s_m = (s.get('mahv') or '').strip()
                    if (cccd and s_c == cccd) or (mahv and s_m == mahv):
                        existing_key = k
                        break
                    elif hoten and strip_vietnamese_accents(s.get('hoten')) == strip_vietnamese_accents(hoten):
                        if (cccd and s_c and cccd != s_c) or (mahv and s_m and mahv != s_m):
                            continue
                        existing_key = k
                        break

            target_key = key
            if existing_key and existing_key in self.roster:
                st = self.roster.pop(existing_key) if existing_key != target_key else self.roster[existing_key]
                st['hoten'] = hoten or st.get('hoten', '')
                st['cccd'] = cccd or st.get('cccd', '')
                st['mahv'] = mahv or st.get('mahv', '')
                st['ngaysinh'] = ngaysinh or st.get('ngaysinh', '')
                st['hang'] = hang or st.get('hang', '')
                st['khoa'] = khoa or st.get('khoa', '')
                st['sdt'] = sdt or st.get('sdt', '')
                st['ghichu'] = ghichu or st.get('ghichu', '')
                st['updated_at'] = now_str
                self.roster[target_key] = st
            else:
                st = {
                    'hoten': hoten,
                    'cccd': cccd,
                    'mahv': mahv,
                    'ngaysinh': ngaysinh,
                    'hang': hang,
                    'khoa': khoa,
                    'sdt': sdt,
                    'ghichu': ghichu,
                    'created_at': now_str,
                    'updated_at': now_str
                }
                self.roster[target_key] = st

            if auto_save:
                self._save_roster()
                self._sync_students_from_roster()
            return self.roster[target_key]

    def import_roster_from_excel(self, filepath):
        """
        Nhập danh sách học viên gốc từ tệp Excel (.xlsx).
        Tự động nhận diện các cột: Họ và tên, Số CCCD, Ngày sinh, Hạng, Khóa, SĐT.
        """
        import openpyxl
        wb = openpyxl.load_workbook(filepath, data_only=True)
        try:
            ws = wb.active

            headers = {}
            header_row_idx = None

            # 1. Tìm dòng tiêu đề (kiểm tra mahv trước hoten để 'ma hoc vien' không ghi đè 'hoten')
            for r_idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
                if r_idx > 15: break
                row_vals = [strip_vietnamese_accents(str(c or '')) for c in row]
                row_headers = {}
                for c_idx, val in enumerate(row_vals):
                    if not val:
                        continue
                    if any(k in val for k in ['mahv', 'ma hoc vien', 'mshv', 'ma so']):
                        row_headers['mahv'] = c_idx
                    elif any(k in val for k in ['ho va ten', 'ho ten', 'ten hoc vien', 'full name']) or val == 'hoc vien':
                        row_headers['hoten'] = c_idx
                    elif any(k in val for k in ['cccd', 'cmnd', 'can cuoc', 'dinh danh']):
                        row_headers['cccd'] = c_idx
                    elif any(k in val for k in ['ngay sinh', 'ngaysinh', 'nam sinh', 'dob', 'birth']):
                        row_headers['ngaysinh'] = c_idx
                    elif any(k in val for k in ['khoa hoc', 'khoa', 'lop']):
                        row_headers['khoa'] = c_idx
                    elif any(k in val for k in ['hang xe', 'hang dao tao', 'hang']):
                        row_headers['hang'] = c_idx
                    elif any(k in val for k in ['sdt', 'dien thoai', 'so dien thoai', 'phone']):
                        row_headers['sdt'] = c_idx

                if ('hoten' in row_headers or 'cccd' in row_headers) and len(row_headers) >= 2:
                    headers = row_headers
                    header_row_idx = r_idx
                    break

            if header_row_idx is None:
                header_row_idx = 0
                headers = {'hoten': 0, 'cccd': 1, 'ngaysinh': 2}

            added = []
            with self._lock:
                for r_idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
                    if r_idx <= header_row_idx: continue
                    if not row or all(c is None for c in row): continue

                    get_val = lambda col_key: str(row[headers[col_key]]).strip() if col_key in headers and headers[col_key] < len(row) and row[headers[col_key]] is not None else ''

                    hoten = get_val('hoten')
                    cccd = get_val('cccd')
                    ngaysinh = get_val('ngaysinh')
                    khoa = get_val('khoa')
                    hang = get_val('hang')
                    mahv = get_val('mahv')
                    sdt = get_val('sdt')

                    if isinstance(row[headers.get('ngaysinh', 0)] if 'ngaysinh' in headers and headers['ngaysinh'] < len(row) else None, datetime):
                        ngaysinh = row[headers['ngaysinh']].strftime('%d/%m/%Y')

                    if re.search(r'\d{9,12}', hoten) and not cccd:
                        cccd, hoten = hoten, cccd

                    st = self.add_to_roster({
                        'hoten': hoten,
                        'cccd': cccd,
                        'ngaysinh': ngaysinh,
                        'khoa': khoa,
                        'hang': hang,
                        'mahv': mahv,
                        'sdt': sdt
                    }, auto_save=False)
                    if st:
                        added.append(st)

                if added:
                    self._save_deleted_keys()
                    self._save_roster()
                    self._sync_students_from_roster()
            return {'success': True, 'count': len(added), 'students': added}
        finally:
            try:
                wb.close()
            except Exception:
                pass

    def import_roster_from_text(self, raw_text):
        """
        Nhập danh sách học viên từ văn bản copy/paste (hỗ trợ định dạng Excel copy Tab, Dấu phẩy, hoặc Gạch đứng).
        Tự động phân tách chính xác Họ tên, CCCD, Ngày sinh, Khóa học, Hạng đào tạo và SĐT.
        """
        if not raw_text: return {'success': False, 'count': 0, 'students': []}
        lines = [l.strip() for l in raw_text.split('\n') if l.strip()]
        added = []

        for line in lines:
            # Bỏ qua dòng tiêu đề
            lower_l = strip_vietnamese_accents(line)
            if any(lower_l.startswith(k) for k in ['ho va ten', 'stt', 'danh sach', 'ho ten']):
                continue

            parts = [p.strip() for p in re.split(r'[\t|,;]', line) if p.strip()]
            
            hoten = ''
            cccd = ''
            mahv = ''
            dob = ''
            khoa = ''
            hang = ''
            sdt = ''

            if len(parts) >= 2:
                # Phân tích từng cột riêng biệt
                remaining_parts = []
                for p in parts:
                    clean_p = p.strip()
                    # Check Mã HV
                    m_m = re.search(r'(52001-\d{8}-\d{6})', clean_p)
                    if m_m and not mahv:
                        mahv = m_m.group(1)
                        continue
                    # Check CCCD (12 hoặc 9 số)
                    m_c = re.search(r'(?<!\d)(0\d{11}|[0-3]\d{8})(?!\d)', clean_p)
                    if m_c and not cccd:
                        cccd = m_c.group(1)
                        continue
                    # Check Ngày sinh
                    m_d = re.search(r'(\d{1,2}[/.-]\d{1,2}[/.-]\d{4})', clean_p)
                    if m_d and not dob:
                        dob = m_d.group(1).replace('-', '/').replace('.', '/')
                        continue
                    # Check Khóa / Hạng (VD: CD_238B, CD_110B.01, CD_14C1, B2-K24, C-K10...)
                    m_cd = re.search(r'^(?:CD[_\-]?)?\d+\s*(B\.?01|B1|B2|B|C1|C|CE|D|E)$', clean_p, re.IGNORECASE)
                    m_k = m_cd or re.search(r'^(B\.?01|B11?|B2|C1|C|D|E|FC|FE)[\s\-_]*(K\d+)?$|^K\d+$', clean_p, re.IGNORECASE)
                    if m_k and not khoa:
                        khoa = clean_p.upper()
                        if m_cd:
                            hang = m_cd.group(1).upper().replace('B01', 'B.01')
                        else:
                            m_h = re.match(r'^(B\.?01|B11?|B2|C1|C|D|E|FC|FE)', clean_p, re.IGNORECASE)
                            if m_h: hang = m_h.group(1).upper().replace('B01', 'B.01')
                        continue
                    # Check SĐT (10 số bắt đầu bằng 03, 05, 07, 08, 09)
                    m_tel = re.search(r'^(0[35789]\d{8})$', clean_p)
                    if m_tel and not sdt:
                        sdt = m_tel.group(1)
                        continue
                    # Check STT (chỉ có số thứ tự 1, 2, 3...)
                    if re.match(r'^\d{1,4}\.?$', clean_p):
                        continue
                    remaining_parts.append(clean_p)

                # Cột còn lại có chứa chữ cái tiếng Việt là Họ tên
                for p in remaining_parts:
                    p_name = re.sub(r'[^a-zA-ZÀ-ỹ\s]', '', p).strip()
                    if len(p_name.split()) >= 1 and not hoten:
                        hoten = ' '.join(p_name.split()).title()
                        break
            else:
                # Xử lý văn bản tự do 1 dòng không phân tách cột
                m_cccd = re.search(r'(?<!\d)(0\d{11}|[0-3]\d{8})(?!\d)', line)
                if m_cccd: cccd = m_cccd.group(1)

                m_mahv = re.search(r'(52001-\d{8}-\d{6})', line)
                if m_mahv: mahv = m_mahv.group(1)

                m_dob = re.search(r'(\d{1,2}[/.-]\d{1,2}[/.-]\d{4})', line)
                if m_dob: dob = m_dob.group(1).replace('-', '/').replace('.', '/')

                m_k = re.search(r'\b((?:B11?|B2|C|D|E|FC|FE)[\s\-_]*K\d+|K\d+)\b', line, re.IGNORECASE)
                if m_k:
                    khoa = m_k.group(1).upper()
                    m_h = re.match(r'^(B11?|B2|C|D|E|FC|FE)', khoa, re.IGNORECASE)
                    if m_h: hang = m_h.group(1).upper()

                clean_name = line
                if cccd: clean_name = clean_name.replace(cccd, ' ')
                if mahv: clean_name = clean_name.replace(mahv, ' ')
                if dob: clean_name = clean_name.replace(dob, ' ')
                if m_k: clean_name = clean_name.replace(m_k.group(0), ' ')
                clean_name = re.sub(r'^(stt\s*)?\d+\s*[\.\-\)]?\s*', '', clean_name, flags=re.IGNORECASE)
                clean_name = re.sub(r'[^a-zA-ZÀ-ỹ\s]', ' ', clean_name)
                hoten = ' '.join(clean_name.split()).title()

            if hoten or cccd or mahv:
                st = self.add_to_roster({
                    'hoten': hoten,
                    'cccd': cccd,
                    'ngaysinh': dob,
                    'khoa': khoa,
                    'hang': hang,
                    'mahv': mahv,
                    'sdt': sdt
                }, auto_save=False)
                if st:
                    added.append(st)

        if added:
            self._save_roster()
            self._sync_students_from_roster()
        return {'success': True, 'count': len(added), 'students': added}

    def import_roster_from_ocr(self, students_list):
        """Nhập trực tiếp danh sách học viên vừa nhận diện từ ảnh OCR vào danh sách gốc."""
        added = []
        for s in students_list:
            st = self.add_to_roster(s, auto_save=False)
            if st: added.append(st)
        if added:
            self._save_roster()
            self._sync_students_from_roster()
        return {'success': True, 'count': len(added), 'students': added}

    def get_roster(self, keyword=None, course=None):
        """Lấy toàn bộ danh sách học viên ban đầu (kèm lọc theo từ khóa hoặc khóa học)."""
        with self._lock:
            res = list(self.roster.values())
        if keyword:
            kw = strip_vietnamese_accents(keyword)
            res = [
                s for s in res
                if kw in strip_vietnamese_accents(s.get('hoten', '')) or
                   kw in s.get('cccd', '').lower() or
                   kw in s.get('mahv', '').lower() or
                   kw in s.get('khoa', '').lower()
            ]
        if course and course != 'all':
            res = [s for s in res if s.get('khoa') == course]
        
        # Sắp xếp theo tên tiếng Việt (an toàn với tên chỉ có khoảng trắng)
        res.sort(key=lambda s: (strip_vietnamese_accents(s.get('hoten', '')).split()[-1] if strip_vietnamese_accents(s.get('hoten', '')).split() else ''))
        return res

    def get_roster_by_id(self, key):
        with self._lock:
            return self.roster.get(key)

    def delete_from_roster(self, key):
        """Xóa học viên khỏi danh sách gốc và CSDL một cách đồng bộ."""
        return self.delete_student(key)

    def clear_roster(self):
        with self._lock:
            self.roster = {}
            self.students = {}
            self._save_roster()
            self._save()

    def resolve_student_identifier(self, query):
        """
        TỰ ĐỘNG NHẬN DIỆN HỌC VIÊN TỪ TÊN (SMART RESOLVER):
        Khi giáo viên chỉ gõ một phần tên, tên không dấu hoặc tên gọi (VD: 'Trí', 'khoi', 'Pham Khoi', 'Vo Tinh'):
        Hệ thống tự động tra trong CSDL học viên và Danh sách Roster,
        trả về học viên khớp nhất KÈM MÃ HỌC VIÊN (mahv) HOẶC CCCD ĐÃ LƯU để gửi lệnh tới Bot Discord.
        """
        if not query:
            return None, 'none'
        q_raw = str(query).strip()
        q_norm = strip_vietnamese_accents(q_raw)
        q_digits = re.sub(r'\D', '', q_raw)

        # Tập hợp tất cả học viên đã có, ƯU TIÊN các bản ghi trong self.students vì đã có Mã HV (mahv) và CCCD
        with self._lock:
            st_values = list(self.students.values())
            roster_values = list(self.roster.values())

        pool = []
        seen = set()

        for s in st_values:
            key = s.get('mahv') or s.get('cccd') or s.get('hoten')
            if key and key not in seen:
                seen.add(key)
                pool.append(s)

        for r in roster_values:
            r_key = r.get('mahv') or r.get('cccd') or r.get('hoten')
            r_norm = strip_vietnamese_accents(r.get('hoten', ''))
            if r_key not in seen and r_norm not in seen:
                seen.add(r_key or r_norm)
                pool.append(r)

        def pick_best(candidates):
            if not candidates:
                return None
            # Ưu tiên tuyệt đối ứng viên đã có Mã HV (mahv) hoặc CCCD
            with_mahv = [c for c in candidates if c.get('mahv')]
            if with_mahv:
                return with_mahv[0]
            with_cccd = [c for c in candidates if c.get('cccd')]
            if with_cccd:
                return with_cccd[0]
            return candidates[0]

        # 1. Khớp theo Số CCCD (12 số hoặc ít nhất 6 số)
        if len(q_digits) >= 6:
            cands = [s for s in pool if s.get('cccd') and q_digits in s.get('cccd', '')]
            best = pick_best(cands)
            if best: return best, 'cccd'

        # 2. Khớp theo Mã học viên dạng 52001-...
        if '52001' in q_raw.lower():
            cands = [s for s in pool if s.get('mahv') and q_raw.lower() in s.get('mahv', '').lower()]
            best = pick_best(cands)
            if best: return best, 'mahv'

        # 3. Khớp chính xác tuyệt đối Họ và tên (kể cả có dấu hay không dấu)
        exact_cands = [s for s in pool if s.get('hoten') and strip_vietnamese_accents(s.get('hoten')) == q_norm]
        best = pick_best(exact_cands)
        if best: return best, 'exact_name'

        # 4. Khớp tên gọi cuối cùng (Tên riêng, VD: 'Khôi', 'Trí', 'Vũ', 'Tính', 'Tuấn', 'Ân')
        first_cands = []
        for s in pool:
            words = strip_vietnamese_accents(s.get('hoten', '')).split()
            if words and words[-1] == q_norm:
                first_cands.append(s)
        best = pick_best(first_cands)
        if best: return best, 'first_name'

        # 5. Khớp từ khóa Họ + Tên (VD: 'Phạm Khôi' khớp 'PHẠM ĐĂNG KHÔI', 'Võ Tính' khớp 'VÕ TRUNG TÍNH')
        q_words = q_norm.split()
        if len(q_words) >= 2:
            subset_cands = []
            for s in pool:
                name_words = strip_vietnamese_accents(s.get('hoten', '')).split()
                if all(qw in name_words for qw in q_words):
                    subset_cands.append(s)
            best = pick_best(subset_cands)
            if best: return best, 'word_subset'

        # 6. Khớp chuỗi con (VD: 'văn vũ' trong 'Dương Văn Vũ')
        sub_cands = [s for s in pool if q_norm in strip_vietnamese_accents(s.get('hoten', ''))]
        best = pick_best(sub_cands)
        if best: return best, 'substring'

        return None, 'none'

    def get_autocomplete_suggestions(self, query, limit=8):
        """
        Cung cấp gợi ý học viên tức thì (Live Autocomplete Suggestions) khi giáo viên đang gõ vào ô tìm kiếm.
        """
        if not query or len(str(query).strip()) == 0:
            return []
        
        q_raw = str(query).strip()
        q_norm = strip_vietnamese_accents(q_raw)
        q_digits = re.sub(r'\D', '', q_raw)
        
        seen_keys = set()
        suggestions = []

        def add_sug(s, source_label):
            key = s.get('cccd') or s.get('mahv') or s.get('hoten')
            if key and key not in seen_keys:
                seen_keys.add(key)
                suggestions.append({
                    'hoten': s.get('hoten', ''),
                    'cccd': s.get('cccd', ''),
                    'mahv': s.get('mahv', ''),
                    'ngaysinh': s.get('ngaysinh', ''),
                    'hang': s.get('hang', ''),
                    'khoa': s.get('khoa', ''),
                    'source': source_label,
                    'has_dat': bool(s.get('quangduong', 0) > 0 or s.get('thoigian', 0) > 0),
                    'has_pdf': bool(s.get('pdf_url')),
                    'has_lt': bool(s.get('lythuyet_pdf_url'))
                })

        # Quét trong Danh Sách Ban Đầu và CSDL đã tra cứu (copy an toàn dưới lock)
        with self._lock:
            roster_vals = list(self.roster.values())
            student_vals = list(self.students.values())

        for s in roster_vals:
            name_norm = strip_vietnamese_accents(s.get('hoten', ''))
            words = name_norm.split()
            first_name = words[-1] if words else ''
            
            matched = False
            if q_digits and len(q_digits) >= 3 and q_digits in s.get('cccd', ''):
                matched = True
            elif q_norm and (q_norm == name_norm or q_norm == first_name or q_norm in name_norm or all(w in words for w in q_norm.split())):
                matched = True
            elif q_raw.lower() in s.get('mahv', '').lower():
                matched = True
                
            if matched:
                add_sug(s, 'Danh Sách Gốc')
                if len(suggestions) >= limit:
                    return suggestions

        for s in student_vals:
            name_norm = strip_vietnamese_accents(s.get('hoten', ''))
            words = name_norm.split()
            first_name = words[-1] if words else ''
            
            matched = False
            if q_digits and len(q_digits) >= 3 and q_digits in s.get('cccd', ''):
                matched = True
            elif q_norm and (q_norm == name_norm or q_norm == first_name or q_norm in name_norm or all(w in words for w in q_norm.split())):
                matched = True
            elif q_raw.lower() in s.get('mahv', '').lower():
                matched = True
                
            if matched:
                add_sug(s, 'Đã Tra Cứu')
                if len(suggestions) >= limit:
                    break

        return suggestions

    # =========================================================================
    # COMMERCIAL FEATURES: WHITE-LABEL SETTINGS, AUDIT LOG, CRM & ANALYTICS
    # =========================================================================

    def _sanitize_settings(self, raw):
        res = dict(DEFAULT_APP_SETTINGS)
        if not isinstance(raw, dict):
            return res
        for k, default_val in DEFAULT_APP_SETTINGS.items():
            if k not in raw or raw[k] is None:
                continue
            val = str(raw[k]).strip()
            if k == 'brand_accent':
                res[k] = val if val in VALID_BRAND_ACCENTS else default_val
            elif k == 'zalo_template':
                res[k] = val[:1200] if val else default_val
            else:
                res[k] = val[:200]
        if not res.get('app_name'):
            res['app_name'] = DEFAULT_APP_SETTINGS['app_name']
        if not res.get('org_name'):
            res['org_name'] = DEFAULT_APP_SETTINGS['org_name']
        if not res.get('org_short_name'):
            res['org_short_name'] = res['org_name']
        return res

    def _load_settings(self):
        if os.path.exists(SETTINGS_FILE):
            try:
                with open(SETTINGS_FILE, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                return self._sanitize_settings(data)
            except Exception as e:
                print(f"⚠️ Lỗi đọc {SETTINGS_FILE}: {e}")
        return dict(DEFAULT_APP_SETTINGS)

    def get_settings(self):
        with self._lock:
            return dict(self.settings)

    def update_settings(self, payload):
        with self._lock:
            merged = dict(self.settings)
            if isinstance(payload, dict):
                for k in DEFAULT_APP_SETTINGS:
                    if k in payload:
                        merged[k] = payload[k]
            cleaned = self._sanitize_settings(merged)
            self.settings = cleaned
            try:
                _atomic_write_json(SETTINGS_FILE, cleaned)
                _rotate_daily_backup(SETTINGS_FILE, 'settings', keep_days=30)
            except Exception as e:
                print("⚠️ Lỗi lưu settings:", e)
            self.version += 1
            self.last_modified = time.time()
            notify_data_changed()
            return dict(self.settings)

    def _load_audit_logs(self):
        if os.path.exists(AUDIT_LOG_FILE):
            try:
                with open(AUDIT_LOG_FILE, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                if isinstance(data, list):
                    return data[:500]
            except Exception as e:
                print(f"⚠️ Lỗi đọc {AUDIT_LOG_FILE}: {e}")
        return []

    def log_audit(self, action, target='', detail='', status='ok', ip=''):
        try:
            entry = {
                'id': secrets.token_hex(6),
                'time': datetime.now().strftime('%d/%m/%Y %H:%M:%S'),
                'ts': round(time.time(), 3),
                'action': str(action or 'system')[:64],
                'target': str(target or '')[:120],
                'detail': str(detail or '')[:300],
                'status': str(status or 'ok')[:24],
                'ip': str(ip or '')[:64],
            }
            with self._lock:
                self.audit_logs.insert(0, entry)
                if len(self.audit_logs) > 500:
                    self.audit_logs = self.audit_logs[:500]
                _atomic_write_json(AUDIT_LOG_FILE, self.audit_logs)
            return entry
        except Exception:
            return None

    def get_audit_logs(self, limit=100, action_filter=''):
        with self._lock:
            logs = list(self.audit_logs)
        if action_filter:
            af = str(action_filter).strip().lower()
            logs = [x for x in logs if af in str(x.get('action', '')).lower()]
        try:
            lim = max(1, min(500, int(limit)))
        except (TypeError, ValueError):
            lim = 100
        return logs[:lim]

    def clear_audit_logs(self):
        with self._lock:
            self.audit_logs = []
            try:
                _atomic_write_json(AUDIT_LOG_FILE, [])
            except Exception:
                pass
        return True

    def _resolve_student_key_locked(self, student_key):
        if not student_key:
            return None
        sk = str(student_key).strip()
        if sk in self.students:
            return sk
        sk_low = sk.lower()
        sk_norm = strip_vietnamese_accents(sk)
        for k, s in self.students.items():
            if not isinstance(s, dict):
                continue
            if (k.lower() == sk_low or
                str(s.get('mahv') or '').strip().lower() == sk_low or
                str(s.get('cccd') or '').strip().lower() == sk_low):
                return k
        for k, s in self.students.items():
            if not isinstance(s, dict):
                continue
            hn = str(s.get('hoten') or '').strip()
            if hn and (hn.lower() == sk_low or strip_vietnamese_accents(hn) == sk_norm):
                return k
        return None

    def build_student_reminder_text(self, student, custom_template=None):
        s = student if isinstance(student, dict) else {}
        settings = self.get_settings()
        hoten = s.get('hoten') or s.get('mahv') or 'Học viên'
        khoa = s.get('khoa') or 'Chưa rõ'
        hang = s.get('hang') or 'B'
        km = float(s.get('quangduong') or 0.0)
        t_km = float(s.get('target_km') or 810.0)
        gio = float(s.get('thoigian') or 0.0)
        t_gio = float(s.get('target_gio') or 20.0)
        dem = float(s.get('thoigian_dem') or 0.0)
        t_dem = float(s.get('target_dem') or 3.0)
        td = float(s.get('thoigian_tudong') or 0.0)
        t_td = float(s.get('target_tudong') or 0.0)
        pct = float(s.get('overall_pct') or 0.0)

        missing = []
        if km < t_km:
            missing.append(f"- Quãng đường: còn thiếu {t_km - km:.1f} km ({km:.1f}/{t_km:.0f} km)")
        if gio < t_gio:
            missing.append(f"- Tổng giờ chạy: còn thiếu {t_gio - gio:.2f} giờ ({gio:.2f}/{t_gio:.1f}h)")
        if dem < t_dem:
            missing.append(f"- Giờ ban đêm: còn thiếu {t_dem - dem:.2f} giờ ({dem:.2f}/{t_dem:.1f}h)")
        if t_td > 0 and td < t_td:
            missing.append(f"- Giờ xe tự động: còn thiếu {t_td - td:.2f} giờ ({td:.2f}/{t_td:.1f}h)")
        if s.get('songay_dat') is False:
            missing.append(f"- Số ngày đường: {s.get('songay_str') or 'chưa đủ số ngày quy định'}")
        if s.get('has_permanent_error'):
            reasons = '; '.join(s.get('phien_permanent_reasons') or []) or 'Phiên học lỗi cần xử lý'
            missing.append(f"- Phiên DAT: {reasons}")
        if s.get('dieukien_totnghiep') == 'Không':
            tn_miss = s.get('totnghiep_missing') or []
            if isinstance(tn_miss, list) and tn_miss:
                missing.append(f"- Hồ sơ/Lý thuyết tốt nghiệp thiếu: {', '.join(str(x) for x in tn_miss[:5])}")
            elif s.get('lythuyet_reason'):
                missing.append(f"- Lý thuyết: {s.get('lythuyet_reason')}")

        is_complete = len(missing) == 0 and s.get('ketqua') == 'Đạt'
        if missing:
            detail_block = "Các nội dung cần bổ sung:\n" + "\n".join(missing)
        else:
            detail_block = "Bạn đã hoàn thành các chỉ tiêu DAT cơ bản. Chuẩn bị tốt cho kỳ thi sắp tới!"

        hotline = (settings.get('org_hotline') or '').strip()
        hotline_suffix = f" | Hotline: {hotline}" if hotline else ""
        tpl = custom_template or settings.get('zalo_template') or DEFAULT_APP_SETTINGS['zalo_template']

        safe_vars = {
            'hoten': hoten,
            'khoa': khoa,
            'hang': hang,
            'mahv': s.get('mahv') or '',
            'km_da_chay': f"{km:.1f}",
            'km_muc_tieu': f"{t_km:.0f}",
            'km_thieu': f"{max(0.0, t_km - km):.1f}",
            'gio_da_chay': f"{gio:.2f}",
            'gio_muc_tieu': f"{t_gio:.1f}",
            'gio_thieu': f"{max(0.0, t_gio - gio):.2f}",
            'dem_thieu': f"{max(0.0, t_dem - dem):.2f}",
            'pct': f"{pct:.0f}",
            'chi_tiet_thieu': detail_block,
            'org_short_name': settings.get('org_short_name') or settings.get('org_name') or '',
            'org_name': settings.get('org_name') or '',
            'hotline': hotline,
            'hotline_suffix': hotline_suffix,
        }
        try:
            text = tpl.format(**safe_vars)
        except Exception:
            text = DEFAULT_APP_SETTINGS['zalo_template'].format(**safe_vars)
        return {
            'text': text.strip(),
            'missing_items': missing,
            'is_complete': is_complete,
        }

    def get_student_care(self, student_key):
        with self._lock:
            k = self._resolve_student_key_locked(student_key)
            if not k:
                return None
            s = dict(self.students[k])
        reminder = self.build_student_reminder_text(s)
        phone = (s.get('phone') or s.get('sdt') or '').strip()
        tags = s.get('tags') if isinstance(s.get('tags'), list) else []
        care_logs = s.get('care_logs') if isinstance(s.get('care_logs'), list) else []
        return {
            'key': k,
            'hoten': s.get('hoten', ''),
            'mahv': s.get('mahv', ''),
            'cccd': s.get('cccd', ''),
            'khoa': s.get('khoa', ''),
            'hang': s.get('hang', ''),
            'phone': phone,
            'tags': tags,
            'note': s.get('note', ''),
            'care_logs': care_logs,
            'reminder': reminder,
        }

    def update_student_care(self, student_key, note=None, phone=None, tags=None, add_log=None):
        with self._lock:
            k = self._resolve_student_key_locked(student_key)
            if not k:
                return None
            s = self.students[k]
            if note is not None:
                s['note'] = str(note).strip()[:500]
            if phone is not None:
                clean_phone = re.sub(r'[^\d+]', '', str(phone).strip())[:20]
                s['phone'] = clean_phone
            if tags is not None and isinstance(tags, list):
                clean_tags = []
                for t in tags:
                    ts = str(t).strip()[:32]
                    if ts and ts not in clean_tags:
                        clean_tags.append(ts)
                    if len(clean_tags) >= 10:
                        break
                s['tags'] = clean_tags
            if isinstance(add_log, dict) and str(add_log.get('content') or '').strip():
                logs = s.get('care_logs') if isinstance(s.get('care_logs'), list) else []
                log_type = str(add_log.get('type') or 'note').strip().lower()
                if log_type not in ('call', 'zalo', 'schedule', 'note'):
                    log_type = 'note'
                logs.insert(0, {
                    'id': secrets.token_hex(4),
                    'time': datetime.now().strftime('%d/%m/%Y %H:%M'),
                    'type': log_type,
                    'content': str(add_log.get('content')).strip()[:400],
                })
                s['care_logs'] = logs[:50]
            s['updated_at'] = datetime.now().strftime('%d/%m/%Y %H:%M:%S')
            self._save()
        return self.get_student_care(k)

    def delete_student_care_log(self, student_key, log_id):
        with self._lock:
            k = self._resolve_student_key_locked(student_key)
            if not k:
                return None
            s = self.students[k]
            logs = s.get('care_logs') if isinstance(s.get('care_logs'), list) else []
            new_logs = [x for x in logs if str(x.get('id')) != str(log_id)]
            if len(new_logs) != len(logs):
                s['care_logs'] = new_logs
                s['updated_at'] = datetime.now().strftime('%d/%m/%Y %H:%M:%S')
                self._save()
        return self.get_student_care(k)

    def get_analytics(self):
        with self._lock:
            students_list = [dict(s) for s in self.students.values() if isinstance(s, dict)]

        total = len(students_list)
        dat_passed = 0
        totnghiep_passed = 0
        has_lythuyet_pdf = 0
        has_cabin = 0
        cabin_web_synced = 0
        cabin_web_dat = 0
        caotoc_web_dat = 0
        permanent_errors = 0
        total_km = 0.0
        total_hours = 0.0
        pct_sum = 0.0

        bottlenecks = {
            'km': 0,
            'gio': 0,
            'dem': 0,
            'tudong': 0,
            'days': 0,
            'lythuyet': 0,
            'phien_error': 0,
        }

        course_map = {}
        hang_map = {}
        almost_done = []
        dat_pass_but_tn_fail = []
        permanent_error_list = []

        for s in students_list:
            km = float(s.get('quangduong') or 0.0)
            gio = float(s.get('thoigian') or 0.0)
            pct = float(s.get('overall_pct') or 0.0)
            total_km += km
            total_hours += gio
            pct_sum += pct

            is_dat = s.get('ketqua') == 'Đạt'
            is_tn = s.get('dieukien_totnghiep') == 'Đạt'
            is_err = bool(s.get('has_permanent_error'))

            if is_dat:
                dat_passed += 1
            if is_tn:
                totnghiep_passed += 1
            if s.get('totnghiep_has_pdf') or s.get('lythuyet_pdf_url'):
                has_lythuyet_pdf += 1
            if s.get('cabin_uploaded') or s.get('cabin_image_url'):
                has_cabin += 1
            if s.get('cabin_web_synced'):
                cabin_web_synced += 1
                if s.get('cabin_dat'):
                    cabin_web_dat += 1
                if s.get('caotoc_dat') or s.get('caotoc_applies') is False:
                    caotoc_web_dat += 1
            if is_err:
                permanent_errors += 1

            if s.get('quangduong_dat') is False:
                bottlenecks['km'] += 1
            if s.get('thoigian_dat') is False:
                bottlenecks['gio'] += 1
            if s.get('thoigian_dem_dat') is False:
                bottlenecks['dem'] += 1
            if s.get('thoigian_tudong_dat') is False:
                bottlenecks['tudong'] += 1
            if s.get('songay_dat') is False:
                bottlenecks['days'] += 1
            if s.get('lythuyet_dat') is False or s.get('dieukien_totnghiep') == 'Không':
                bottlenecks['lythuyet'] += 1
            if is_err:
                bottlenecks['phien_error'] += 1

            khoa = s.get('khoa') or 'Chưa phân khóa'
            cb = course_map.setdefault(khoa, {
                'khoa': khoa, 'total': 0, 'dat_passed': 0, 'totnghiep_passed': 0,
                'missing_km_h': 0, 'missing_days': 0, 'permanent_errors': 0,
                'km_sum': 0.0, 'pct_sum': 0.0,
            })
            cb['total'] += 1
            cb['km_sum'] += km
            cb['pct_sum'] += pct
            if is_dat:
                cb['dat_passed'] += 1
            if is_tn:
                cb['totnghiep_passed'] += 1
            if s.get('quangduong_dat') is False or s.get('thoigian_dat') is False:
                cb['missing_km_h'] += 1
            if s.get('songay_dat') is False and s.get('quangduong_dat') is True:
                cb['missing_days'] += 1
            if is_err:
                cb['permanent_errors'] += 1

            hang = s.get('hang') or 'Khác'
            hb = hang_map.setdefault(hang, {'hang': hang, 'total': 0, 'dat_passed': 0})
            hb['total'] += 1
            if is_dat:
                hb['dat_passed'] += 1

            st_key = s.get('mahv') or s.get('cccd') or s.get('hoten') or ''
            phone = (s.get('phone') or s.get('sdt') or '').strip()

            if 85.0 <= pct < 100.0 and not is_dat:
                miss_parts = []
                t_km = float(s.get('target_km') or 810.0)
                t_gio = float(s.get('target_gio') or 20.0)
                t_dem = float(s.get('target_dem') or 3.0)
                dem = float(s.get('thoigian_dem') or 0.0)
                if km < t_km:
                    miss_parts.append(f"Thiếu {t_km - km:.1f} km")
                if gio < t_gio:
                    miss_parts.append(f"Thiếu {t_gio - gio:.1f}h")
                if dem < t_dem:
                    miss_parts.append(f"Thiếu {t_dem - dem:.1f}h đêm")
                if s.get('songay_dat') is False:
                    miss_parts.append(s.get('songay_str') or "Thiếu ngày")
                almost_done.append({
                    'key': st_key,
                    'hoten': s.get('hoten', ''),
                    'mahv': s.get('mahv', ''),
                    'khoa': khoa,
                    'hang': hang,
                    'overall_pct': round(pct, 1),
                    'missing_summary': ', '.join(miss_parts) or 'Sắp hoàn thành',
                    'phone': phone,
                })

            if is_dat and not is_tn:
                tn_miss = s.get('totnghiep_missing') or []
                miss_str = ', '.join(str(x) for x in tn_miss[:3]) if isinstance(tn_miss, list) and tn_miss else (s.get('lythuyet_reason') or 'Chưa có / chưa đạt Lý thuyết')
                dat_pass_but_tn_fail.append({
                    'key': st_key,
                    'hoten': s.get('hoten', ''),
                    'mahv': s.get('mahv', ''),
                    'khoa': khoa,
                    'hang': hang,
                    'overall_pct': round(pct, 1),
                    'missing_summary': miss_str,
                    'phone': phone,
                })

            if is_err:
                permanent_error_list.append({
                    'key': st_key,
                    'hoten': s.get('hoten', ''),
                    'mahv': s.get('mahv', ''),
                    'khoa': khoa,
                    'hang': hang,
                    'overall_pct': round(pct, 1),
                    'missing_summary': '; '.join(s.get('phien_permanent_reasons') or []) or 'Lỗi phiên vĩnh viễn',
                    'phone': phone,
                })

        by_course = []
        for k in sorted(course_map.keys()):
            b = course_map[k]
            cnt = max(1, b['total'])
            by_course.append({
                'khoa': b['khoa'],
                'total': b['total'],
                'dat_passed': b['dat_passed'],
                'totnghiep_passed': b['totnghiep_passed'],
                'missing_km_h': b['missing_km_h'],
                'missing_days': b['missing_days'],
                'permanent_errors': b['permanent_errors'],
                'avg_km': round(b['km_sum'] / cnt, 1),
                'avg_pct': round(b['pct_sum'] / cnt, 1),
                'pass_rate': round((b['dat_passed'] / cnt) * 100.0, 1) if b['total'] else 0.0,
            })

        by_hang = []
        for h in sorted(hang_map.keys()):
            hb = hang_map[h]
            cnt = max(1, hb['total'])
            by_hang.append({
                'hang': hb['hang'],
                'total': hb['total'],
                'dat_passed': hb['dat_passed'],
                'pass_rate': round((hb['dat_passed'] / cnt) * 100.0, 1) if hb['total'] else 0.0,
            })

        almost_done.sort(key=lambda x: x['overall_pct'], reverse=True)
        return {
            'overview': {
                'total': total,
                'dat_passed': dat_passed,
                'dat_pass_rate': round((dat_passed / total) * 100.0, 1) if total else 0.0,
                'totnghiep_passed': totnghiep_passed,
                'totnghiep_pass_rate': round((totnghiep_passed / total) * 100.0, 1) if total else 0.0,
                'has_lythuyet_pdf': has_lythuyet_pdf,
                'has_cabin': has_cabin,
                'cabin_web_synced': cabin_web_synced,
                'cabin_web_dat': cabin_web_dat,
                'caotoc_web_dat': caotoc_web_dat,
                'permanent_errors': permanent_errors,
                'avg_pct': round(pct_sum / total, 1) if total else 0.0,
                'total_km': round(total_km, 1),
                'total_hours': round(total_hours, 1),
            },
            'by_course': by_course,
            'by_hang': by_hang,
            'bottlenecks': bottlenecks,
            'alerts': {
                'almost_done': almost_done[:25],
                'dat_pass_but_tn_fail': dat_pass_but_tn_fail[:25],
                'permanent_error_list': permanent_error_list[:25],
            }
        }

