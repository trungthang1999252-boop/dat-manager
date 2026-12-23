"""
totnghiep_service.py - Module đánh giá điều kiện thi tốt nghiệp học viên
Dựa trên việc tự động phân tích file PDF Báo Cáo Lý Thuyết từ Discord Bot (NLTB_Bot).

Quy tắc xét điều kiện thi tốt nghiệp (theo yêu cầu của thầy):
- Tự động chạy /dat rồi lấy mã học viên chạy tiếp /lythuyet.
- Nếu TẤT CẢ các cột/môn đều TÍCH XANH, TRỪ CỘT HÌNH CABIN (Nhận diện Cabin) thì ĐẠT.
- Còn lại nếu có bất kỳ dấu X nào thì KHÔNG (Không Đạt).
"""

import os
import re
import copy
import threading
try:
    import pymupdf as fitz
except ImportError:
    try:
        import fitz
    except ImportError:
        fitz = None

_PDF_EVAL_CACHE_LOCK = threading.Lock()
_PDF_EVAL_CACHE = {}  # (abs_path, mtime_ns, size, exempt_all_cabin) -> result dict

# 13 Hàng kiểm tra trong bảng báo cáo lý thuyết của Discord Bot
ROW_DEFINITIONS = [
    ('phap_luat', 'Pháp luật TT14', 321, False),
    ('ktlx', 'Kỹ thuật lái xe TT14', 351, False),
    ('cau_tao', 'Cấu tạo TT14', 381, False),
    ('dao_duc', 'Đạo đức + PCCC TT14', 411, False),
    ('mo_phong', 'Mô phỏng (LT)', 441, False),
    ('note_cabin', 'Note Cabin (Bài cabin)', 471, False),
    ('gio_cabin', 'Giờ Cabin', 501, False),
    ('da_nop_sk', 'Đã nộp SK', 531, False),
    ('da_nop_hd', 'Đã nộp HĐ', 561, False),
    ('gio_cao_toc', 'Giờ Cao Tốc', 591, False),
    ('km_cao_toc', 'Km Cao Tốc', 621, False),
    ('van_toc_tb', 'Vận tốc TB', 651, False),
    ('hinh_cabin', 'Nhận diện Cabin (Hình cabin)', 681, True)  # Luôn miễn trừ theo yêu cầu của thầy
]

_PLATE_PATTERN = re.compile(r'\b(\d{2}[A-Za-z]{1,2}(?:[-\s.]*\d){4,6})\b')
_PLATE_STRICT_CHECK = re.compile(r'^\d{2}[A-Z]{1,2}\d{4,6}$')


def _normalize_extracted_plate(raw_text):
    """Chuẩn hóa và xác thực chuỗi biển số xe hợp lệ (vd: 77A24156, 81A-782.93 -> 81A78293)."""
    if not raw_text:
        return None
    m_plate = _PLATE_PATTERN.search(raw_text)
    if not m_plate:
        return None
    clean = re.sub(r'[^A-Za-z0-9]', '', m_plate.group(1)).upper()
    if _PLATE_STRICT_CHECK.match(clean):
        return clean
    return None


def _extract_car_from_doc(doc):
    """Trích xuất biển số xe từ đối tượng PyMuPDF Document đã mở."""
    if not doc:
        return None
    for page in doc:
        text = page.get_text()
        for m in re.finditer(r'(?:Phân\s*Xe|Biển\s*số\s*xe)\s*[:：][ \t]*([^\n\r]*)', text, re.IGNORECASE):
            same_line = (m.group(1) or '').strip()
            plate = _normalize_extracted_plate(same_line)
            if plate:
                return plate
            # Nếu nhãn ở cuối dòng và giá trị biển số nằm ngay đầu dòng kế tiếp
            if not same_line:
                after = text[m.end():]
                next_line_m = re.match(r'[ \t]*\r?\n[ \t]*([^\n\r]+)', after)
                if next_line_m:
                    next_line = next_line_m.group(1).strip()
                    m_start_plate = re.match(r'^(\d{2}[A-Za-z]{1,2}(?:[-\s.]*\d){4,6})\b', next_line)
                    if m_start_plate:
                        plate = _normalize_extracted_plate(m_start_plate.group(1))
                        if plate:
                            return plate
    return None


def extract_car_from_lythuyet_pdf(pdf_path):
    """
    Trích xuất biển số xe được phân trong file PDF báo cáo lý thuyết (_lythuyet.pdf).
    Tìm dòng 'Phân Xe: <biển số xe>' (VD: 81A78293, 77A24156).
    """
    if not pdf_path or not os.path.exists(pdf_path) or fitz is None:
        return None
    doc = None
    try:
        doc = fitz.open(pdf_path)
        return _extract_car_from_doc(doc)
    except Exception as e:
        print("Lỗi trích xuất xe từ PDF lý thuyết:", e)
    finally:
        if doc is not None:
            try:
                doc.close()
            except Exception:
                pass
    return None

# Từ khóa nhãn dòng để tự động hiệu chỉnh tọa độ Y nếu mẫu PDF dịch chuyển
_ROW_LABEL_HINTS = {
    'phap_luat': ['pháp luật', 'phap luat'],
    'ktlx': ['kỹ thuật lái', 'ky thuat lai'],
    'cau_tao': ['cấu tạo', 'cau tao'],
    'dao_duc': ['đạo đức', 'dao duc', 'pccc'],
    'mo_phong': ['mô phỏng', 'mo phong'],
    'note_cabin': ['note cabin', 'bài cabin'],
    'gio_cabin': ['giờ cabin', 'gio cabin'],
    'da_nop_sk': ['đã nộp sk', 'giấy khám', 'khám sức khỏe'],
    'da_nop_hd': ['đã nộp hđ', 'hợp đồng'],
    'gio_cao_toc': ['giờ cao tốc', 'gio cao toc'],
    'km_cao_toc': ['km cao tốc', 'km cao toc'],
    'van_toc_tb': ['vận tốc', 'van toc'],
    'hinh_cabin': ['hình cabin', 'nhận diện cabin', 'hinh_cabin']
}

def _detect_row_y_positions(page):
    """Dò tìm tọa độ Y thực tế của các dòng tiêu chí dựa trên chữ trên trang PDF."""
    detected = {}
    try:
        blocks = page.get_text("blocks")
        for b in blocks:
            txt = (b[4] or '').lower()
            y_mid = (b[1] + b[3]) / 2.0
            if y_mid < 200:
                continue
            for key, hints in _ROW_LABEL_HINTS.items():
                if key not in detected and any(h in txt for h in hints):
                    detected[key] = y_mid
    except Exception:
        pass
    return detected

def evaluate_pdf_file(pdf_path, exempt_all_cabin=False):
    """
    Phân tích file PDF Báo cáo lý thuyết:
    Quét vị trí tọa độ các hình ảnh Tích Xanh (cột Hoàn thành) và Dấu X (cột Không H/t)
    kết hợp dò nhãn dòng để đánh giá chính xác ngay cả khi mẫu PDF xê dịch nhẹ.
    """
    if not os.path.exists(pdf_path):
        return {
            'ketqua_totnghiep': 'Chưa tra LT',
            'is_dat': False,
            'failing_items': ['Chưa có file PDF'],
            'passed_items': [],
            'details': {}
        }

    if fitz is None:
        return {
            'ketqua_totnghiep': 'Chưa tra LT',
            'is_dat': False,
            'failing_items': ['Thư viện PDF chưa sẵn sàng'],
            'passed_items': [],
            'details': {}
        }

    cache_key = None
    try:
        st_info = os.stat(pdf_path)
        cache_key = (os.path.abspath(pdf_path), st_info.st_mtime_ns, st_info.st_size, bool(exempt_all_cabin))
        with _PDF_EVAL_CACHE_LOCK:
            cached = _PDF_EVAL_CACHE.get(cache_key)
            if cached is not None:
                return copy.deepcopy(cached)
    except Exception:
        cache_key = None

    doc = None
    try:
        doc = fitz.open(pdf_path)
        if len(doc) == 0:
            return {
                'ketqua_totnghiep': 'Chưa tra LT',
                'is_dat': False,
                'failing_items': ['File PDF rỗng'],
                'passed_items': [],
                'details': {}
            }

        checks = []
        crosses = []
        detected_ys = {}
        # Quét trang đầu, nếu không thấy ảnh thì kiểm tra trang kế tiếp
        for page_idx in range(min(2, len(doc))):
            page = doc[page_idx]
            img_list = page.get_images()
            p_checks = []
            p_crosses = []
            for info in img_list:
                xref = info[0]
                rects = page.get_image_rects(xref)
                for r in rects:
                    if 240 <= r.x0 <= 325 and r.y0 > 240:
                        p_checks.append(r.y0)
                    elif 325 < r.x0 <= 410 and r.y0 > 240:
                        p_crosses.append(r.y0)
            if p_checks or p_crosses:
                checks = p_checks
                crosses = p_crosses
                detected_ys = _detect_row_y_positions(page)
                break

        details = {}
        failing_items = []
        passed_items = []

        for key, name, default_y, is_exempt_default in ROW_DEFINITIONS:
            is_exempt = is_exempt_default or (exempt_all_cabin and 'cabin' in key)
            y_pos = detected_ys.get(key, default_y)

            is_pass = any(abs(c - y_pos) < 15 for c in checks)
            is_fail = any(abs(x - y_pos) < 15 for x in crosses)

            if is_pass and not is_fail:
                status = 'PASS'
                passed_items.append(name)
            elif is_fail:
                status = 'FAIL'
                if not is_exempt:
                    failing_items.append(name)
            else:
                status = 'NONE'
                if not is_exempt:
                    failing_items.append(name)

            details[key] = {
                'name': name,
                'status': status,
                'exempt': is_exempt
            }

        is_dat = (len(failing_items) == 0)
        xe_phan = _extract_car_from_doc(doc)

        res = {
            'ketqua_totnghiep': 'Đạt' if is_dat else 'Không',
            'is_dat': is_dat,
            'failing_items': failing_items,
            'passed_items': passed_items,
            'details': details,
            'xe_phan': xe_phan
        }
        if cache_key is not None:
            with _PDF_EVAL_CACHE_LOCK:
                if len(_PDF_EVAL_CACHE) > 512:
                    _PDF_EVAL_CACHE.clear()
                _PDF_EVAL_CACHE[cache_key] = copy.deepcopy(res)
        return res
    except Exception as e:
        print(f"Lỗi phân tích PDF tốt nghiệp ({pdf_path}):", e)
        return {
            'ketqua_totnghiep': 'Lỗi PDF',
            'is_dat': False,
            'failing_items': [f"Lỗi đọc file: {str(e)}"],
            'passed_items': [],
            'details': {}
        }
    finally:
        if doc is not None:
            try:
                doc.close()
            except Exception:
                pass

def _fmt_sec_hm(seconds):
    try:
        sec = max(0, int(round(float(seconds or 0))))
    except (TypeError, ValueError):
        sec = 0
    return f"{sec // 3600}h{(sec % 3600) // 60:02d}p"


def _remove_item_from_list(items, target_name):
    if not items or not target_name:
        return
    while target_name in items:
        items.remove(target_name)


def _apply_web_cabin_caotoc(student_record, combined_details, lt_fails, combined_failing, has_pdf, exempt_all_cabin=False):
    """
    Kết hợp dữ liệu Cabin & Cao tốc đã kéo trực tiếp từ laixetrungbo.net vào kết quả đánh giá tốt nghiệp:
    - Khi CHƯA có PDF /lythuyet: chấm ngay PASS/FAIL cho 5 mục Cabin & Cao tốc.
    - Khi ĐÃ có PDF /lythuyet: gắn số liệu thực tế (giờ, bài, km, vận tốc) vào 5 mục;
      nếu web xác nhận PASS (hoặc không áp dụng cao tốc) trong khi PDF cũ báo FAIL/NONE,
      nâng cấp sang PASS và gỡ khỏi danh sách lỗi.
    """
    if not student_record or not student_record.get('cabin_web_synced'):
        return

    row_names = {k: name for k, name, _, _ in ROW_DEFINITIONS}

    cabin_seconds = int(student_record.get('cabin_seconds') or 0)
    cabin_threshold = int(student_record.get('cabin_threshold_seconds') or 7200)
    if cabin_threshold <= 0:
        cabin_threshold = 7200
    cabin_gio_str = str(student_record.get('cabin_gio_str') or _fmt_sec_hm(cabin_seconds))
    threshold_str = _fmt_sec_hm(cabin_threshold)
    bai_str = str(student_record.get('cabin_bai_hoan_thanh') or '').strip()
    bai_count = int(student_record.get('cabin_bai_count') or 0)
    cabin_sessions = int(student_record.get('cabin_sessions_count') or len(student_record.get('cabin_phien') or []))
    cabin_dat = bool(student_record.get('cabin_dat'))

    caotoc_applies = student_record.get('caotoc_applies', True) is not False
    caotoc_seconds = int(student_record.get('caotoc_seconds') or 0)
    caotoc_gio_str = str(student_record.get('caotoc_gio_str') or _fmt_sec_hm(caotoc_seconds))
    caotoc_km = float(student_record.get('caotoc_km') or 0.0)
    caotoc_vt = float(student_record.get('caotoc_van_toc_tb') or 0.0)
    caotoc_sessions = int(student_record.get('caotoc_sessions_count') or 0)
    caotoc_dat = bool(student_record.get('caotoc_dat')) if caotoc_applies else True

    note_pass = bool(cabin_dat or bai_count >= 8)
    gio_cabin_pass = bool(cabin_dat or cabin_seconds >= cabin_threshold)

    if not caotoc_applies:
        ct_gio_pass = True
        ct_km_pass = True
        ct_vt_pass = True
        ct_gio_val = "Không áp dụng"
        ct_km_val = "Không áp dụng"
        ct_vt_val = "Không áp dụng"
        ct_detail = "Không áp dụng cho hạng này (laixetrungbo.net)"
    else:
        ct_gio_pass = bool(caotoc_dat or caotoc_seconds >= 3600)
        ct_km_pass = bool(caotoc_dat or caotoc_km >= 60.0)
        ct_vt_pass = bool(caotoc_dat or caotoc_vt >= 60.0)
        ct_gio_val = f"{caotoc_gio_str} ({caotoc_sessions} phiên)" if caotoc_sessions else caotoc_gio_str
        ct_km_val = f"{caotoc_km:.1f} km"
        ct_vt_val = f"{caotoc_vt:.1f} km/h"
        ct_detail = None

    note_val = f"{bai_count}/8 bài ({bai_str})" if bai_str else f"{bai_count}/8 bài"
    gio_cabin_val = f"{cabin_gio_str} / {threshold_str} ({cabin_sessions} buổi)"

    web_items = [
        (
            'note_cabin',
            note_pass,
            bool(exempt_all_cabin),
            note_val,
            f"{note_val} — {'Đạt' if note_pass else 'Chưa đủ 8 bài'}",
        ),
        (
            'gio_cabin',
            gio_cabin_pass,
            bool(exempt_all_cabin),
            gio_cabin_val,
            f"{gio_cabin_val} — {'Đạt' if gio_cabin_pass else 'Chưa đủ giờ'}",
        ),
        (
            'gio_cao_toc',
            ct_gio_pass,
            not caotoc_applies,
            ct_gio_val,
            ct_detail or f"{ct_gio_val} — {'Đạt' if ct_gio_pass else 'Chưa đủ 1h cao tốc'}",
        ),
        (
            'km_cao_toc',
            ct_km_pass,
            not caotoc_applies,
            ct_km_val,
            ct_detail or f"{ct_km_val} — {'Đạt' if ct_km_pass else 'Chưa đủ 60 km cao tốc'}",
        ),
        (
            'van_toc_tb',
            ct_vt_pass,
            not caotoc_applies,
            ct_vt_val,
            ct_detail or f"{ct_vt_val} — {'Đạt' if ct_vt_pass else 'Chưa đạt 60 km/h'}",
        ),
    ]

    for key, is_pass, is_exempt, val_str, detail_str in web_items:
        name = row_names.get(key, key)
        item = combined_details.get(key)
        if not item:
            item = {
                'name': name,
                'group': 'LY_THUYET',
                'status': 'NONE',
                'exempt': is_exempt,
                'rule': 'Miễn trừ (Bỏ qua)' if is_exempt else 'Bắt buộc đạt',
            }
            combined_details[key] = item

        item['value'] = val_str
        item['source'] = 'laixetrungbo.net'
        if (not caotoc_applies) and ('cao_toc' in key or key == 'van_toc_tb'):
            item['exempt'] = True
            item['rule'] = 'Miễn trừ (Không áp dụng)'

        if not has_pdf:
            item['status'] = 'PASS' if is_pass else 'FAIL'
            item['detail'] = f"{detail_str} (laixetrungbo.net)"
            if (not is_pass) and (not item.get('exempt')):
                if name not in combined_failing:
                    combined_failing.append(name)
        else:
            prev_status = item.get('status')
            if is_pass and prev_status in ('FAIL', 'NONE'):
                item['status'] = 'PASS'
                item['detail'] = f"{detail_str} (Cập nhật từ laixetrungbo.net)"
                _remove_item_from_list(lt_fails, name)
                _remove_item_from_list(combined_failing, name)
            elif (not is_pass) and item.get('exempt') and not caotoc_applies:
                item['detail'] = f"{detail_str} (laixetrungbo.net)"
                _remove_item_from_list(lt_fails, name)
                _remove_item_from_list(combined_failing, name)
            else:
                item['detail'] = f"{detail_str} (laixetrungbo.net)"


def evaluate_student(student_record, downloads_dir, exempt_all_cabin=False):
    """
    Đánh giá điều kiện thi tốt nghiệp toàn diện cho một bản ghi học viên.
    Bao gồm cả 2 nhóm điều kiện bắt buộc:
    1. Nhóm thực hành DAT: Số Km thực hành, Số giờ thực hành (gồm đêm, tự động), và Số ngày đường.
    2. Nhóm lý thuyết & hồ sơ: 13 mục từ báo cáo của bot Discord (Tất cả tích xanh, miễn trừ hình cabin).
    """
    if not student_record:
        return student_record

    # 1. Đánh giá nhóm thực hành DAT (Số Km, Số Giờ, Số Ngày Đường)
    curr_km = float(student_record.get('quangduong', 0.0) or 0.0)
    target_km = float(student_record.get('target_km', 810.0) or 810.0)
    km_ok = bool(student_record.get('quangduong_dat', False))
    km_thieu = float(student_record.get('quangduong_thieu', 0.0) or 0.0)

    curr_gio = float(student_record.get('thoigian', 0.0) or 0.0)
    target_gio = float(student_record.get('target_gio', 20.0) or 20.0)
    gio_ok = bool(student_record.get('thoigian_dat', False))
    dem_ok = bool(student_record.get('thoigian_dem_dat', False))
    target_td_raw = student_record.get('thoigian_tudong_toithieu')
    target_td = float(target_td_raw) if target_td_raw is not None else 2.0
    tudong_ok = bool(student_record.get('thoigian_tudong_dat', False)) or (target_td == 0.0)
    all_time_ok = gio_ok and dem_ok and tudong_ok

    curr_dem = float(student_record.get('thoigian_dem', 0.0) or 0.0)
    target_dem = float(student_record.get('thoigian_dem_toithieu', 2.0) or 2.0)
    curr_td = float(student_record.get('thoigian_tudong', 0.0) or 0.0)

    songay_str = student_record.get('songay_str', '0/5 ngày')
    songay_ok = bool(student_record.get('songay_dat', False))

    combined_details = {}
    combined_failing = []

    # Mục DAT 1: Số Km thực hành
    km_info = f"Đã hoàn thành {curr_km:.1f} / {target_km:.0f} km" if km_ok else (
        f"Thiếu {km_thieu:.1f} km" if curr_km > 0 else f"Chưa hoàn thành số km (0.0 / {target_km:.0f} km)"
    )
    combined_details['dat_quangduong'] = {
        'name': 'Số Km thực hành DAT',
        'group': 'DAT',
        'status': 'PASS' if km_ok else 'FAIL',
        'value': f"{curr_km:.1f} / {target_km:.0f} km",
        'detail': km_info,
        'rule': f"Định mức tối thiểu {target_km:.0f} km",
        'exempt': False
    }
    if not km_ok:
        combined_failing.append(f"Số Km DAT ({curr_km:.1f}/{target_km:.0f} km)")

    # Mục DAT 2: Số Giờ thực hành
    missing_time_parts = []
    if not gio_ok:
        thieu_h = float(student_record.get('thoigian_thieu', 0.0) or 0.0)
        missing_time_parts.append(f"thiếu {thieu_h:.1f}h")
    if not dem_ok:
        missing_time_parts.append(f"thiếu đêm ({curr_dem:.1f}/{target_dem:.1f}h)")
    if target_td > 0.0 and not tudong_ok:
        missing_time_parts.append(f"thiếu TĐ ({curr_td:.1f}/{target_td:.1f}h)")

    time_info = f"Đã hoàn thành {curr_gio:.1f} / {target_gio:.0f}h" if all_time_ok else (
        f"Chưa đạt thời gian ({', '.join(missing_time_parts)})"
    )
    td_val_str = "Bỏ qua" if target_td == 0.0 else f"{curr_td:.1f}h"
    rule_td_str = "miễn trừ xe tự động" if target_td == 0.0 else f"tự động {target_td:.1f}h"
    combined_details['dat_thoigian'] = {
        'name': 'Thời gian thực hành DAT',
        'group': 'DAT',
        'status': 'PASS' if all_time_ok else 'FAIL',
        'value': f"{curr_gio:.1f} / {target_gio:.0f}h (Đêm: {curr_dem:.1f}h, TĐ: {td_val_str})",
        'detail': time_info,
        'rule': f"Tối thiểu {target_gio:.0f}h (gồm đêm; {rule_td_str})",
        'exempt': False
    }
    if not all_time_ok:
        combined_failing.append(f"Thời gian DAT ({', '.join(missing_time_parts) if missing_time_parts else 'chưa đủ giờ'})")

    # Mục DAT 3: Số Ngày chạy đường
    day_info = f"Đã hoàn thành {songay_str}" if songay_ok else f"Chưa đủ số ngày đường ({songay_str})"
    combined_details['dat_songay'] = {
        'name': 'Số ngày chạy đường DAT',
        'group': 'DAT',
        'status': 'PASS' if songay_ok else 'FAIL',
        'value': songay_str,
        'detail': day_info,
        'rule': "Tối thiểu 4 hoặc 5 ngày đường",
        'exempt': False
    }
    if not songay_ok:
        combined_failing.append(f"Số ngày đường ({songay_str})")

    # 2. Đánh giá nhóm Lý Thuyết & Hồ Sơ từ file PDF
    fname = student_record.get('lythuyet_pdf_filename')
    mahv = student_record.get('mahv', '')
    cccd = student_record.get('cccd', '')

    pdf_path = None
    if fname:
        candidate = os.path.join(downloads_dir, fname)
        if os.path.exists(candidate):
            pdf_path = candidate

    if not pdf_path and mahv:
        candidate = os.path.join(downloads_dir, f"{mahv}_lythuyet.pdf")
        if os.path.exists(candidate):
            pdf_path = candidate

    if not pdf_path and cccd:
        candidate = os.path.join(downloads_dir, f"{cccd}_lythuyet.pdf")
        if os.path.exists(candidate):
            pdf_path = candidate

    has_pdf = False
    lt_fails = []
    was_evaluated_from_pdf = bool(
        student_record.get('totnghiep_has_pdf')
        and student_record.get('lythuyet_status') in ('Đạt', 'Không')
    )
    if pdf_path and os.path.exists(pdf_path):
        has_pdf = True
        res = evaluate_pdf_file(pdf_path, exempt_all_cabin=exempt_all_cabin)
        if res.get('ketqua_totnghiep') in ('Đạt', 'Không'):
            car = res.get('xe_phan') or ''
            student_record['xe_phan'] = car
            student_record['xe_phan_source'] = 'lythuyet_pdf'
        pdf_details = res.get('details', {})
        if pdf_details:
            for k, v in pdf_details.items():
                v['group'] = 'LY_THUYET'
                v['rule'] = 'Miễn trừ (Bỏ qua)' if v.get('exempt') else 'Bắt buộc đạt'
                combined_details[k] = v
        else:
            for key, name, y_pos, is_exempt_default in ROW_DEFINITIONS:
                is_exempt = is_exempt_default or (exempt_all_cabin and 'cabin' in key)
                combined_details[key] = {
                    'name': name,
                    'group': 'LY_THUYET',
                    'status': 'NONE',
                    'exempt': is_exempt,
                    'rule': 'Miễn trừ (Bỏ qua)' if is_exempt else 'Bắt buộc đạt',
                    'detail': res.get('ketqua_totnghiep', 'Lỗi đọc PDF')
                }
        lt_fails = res.get('failing_items', [])
        for f_item in lt_fails:
            combined_failing.append(f_item)
    elif was_evaluated_from_pdf:
        # Trên Cloud khi đĩa tạm vừa reset (chưa tải lại file PDF), bảo toàn kết quả PDF lý thuyết đã chấm
        has_pdf = True
        if student_record.get('xe_phan') and student_record.get('xe_phan_source') != 'lythuyet_pdf':
            student_record['xe_phan_source'] = 'lythuyet_pdf'

        prev_details = student_record.get('totnghiep_details') if isinstance(student_record.get('totnghiep_details'), dict) else {}
        has_saved_lt_details = any(
            k in prev_details and isinstance(prev_details.get(k), dict) and prev_details[k].get('status') in ('PASS', 'FAIL', 'EXEMPT')
            for k, _, _, _ in ROW_DEFINITIONS
        )
        if has_saved_lt_details:
            for key, name, y_pos, is_exempt_default in ROW_DEFINITIONS:
                prev_item = prev_details.get(key)
                item = dict(prev_item) if isinstance(prev_item, dict) else {}
                is_exempt = is_exempt_default or (exempt_all_cabin and 'cabin' in key)
                item['name'] = name
                item['group'] = 'LY_THUYET'
                item['exempt'] = is_exempt
                item['rule'] = 'Miễn trừ (Bỏ qua)' if is_exempt else 'Bắt buộc đạt'
                if not item.get('status'):
                    item['status'] = 'EXEMPT' if is_exempt else 'NONE'
                    item['detail'] = 'Miễn trừ (Bỏ qua)' if is_exempt else 'Đã lưu từ PDF lý thuyết'
                elif is_exempt and item.get('status') == 'FAIL':
                    item['status'] = 'EXEMPT'
                combined_details[key] = item
                if item.get('status') == 'FAIL' and not is_exempt:
                    lt_fails.append(name)
                    combined_failing.append(name)
        else:
            prev_lt_dat = bool(student_record.get('lythuyet_dat') is True or student_record.get('lythuyet_status') == 'Đạt')
            for key, name, y_pos, is_exempt_default in ROW_DEFINITIONS:
                is_exempt = is_exempt_default or (exempt_all_cabin and 'cabin' in key)
                combined_details[key] = {
                    'name': name,
                    'group': 'LY_THUYET',
                    'status': 'EXEMPT' if is_exempt else ('PASS' if prev_lt_dat else 'NONE'),
                    'exempt': is_exempt,
                    'rule': 'Miễn trừ (Bỏ qua)' if is_exempt else 'Bắt buộc đạt',
                    'detail': 'Đã đánh giá Đạt từ PDF lý thuyết' if prev_lt_dat else (student_record.get('lythuyet_reason') or 'Chưa đạt lý thuyết'),
                }
            if not prev_lt_dat:
                prev_failing = [
                    str(x) for x in (student_record.get('totnghiep_failing') or [])
                    if x and not any(pfx in str(x) for pfx in ('Số Km DAT', 'Thời gian DAT', 'Số ngày đường', 'Đang chờ tải', 'Chưa tra cứu lý thuyết'))
                ]
                if not prev_failing:
                    prev_failing = [student_record.get('lythuyet_reason') or 'Chưa đạt lý thuyết']
                for f_item in prev_failing:
                    lt_fails.append(f_item)
                    combined_failing.append(f_item)
    else:
        # Nếu chưa có PDF lý thuyết
        for key, name, y_pos, is_exempt_default in ROW_DEFINITIONS:
            is_exempt = is_exempt_default or (exempt_all_cabin and 'cabin' in key)
            combined_details[key] = {
                'name': name,
                'group': 'LY_THUYET',
                'status': 'NONE',
                'exempt': is_exempt,
                'rule': 'Miễn trừ (Bỏ qua)' if is_exempt else 'Bắt buộc đạt',
                'detail': 'Chưa tải báo cáo lý thuyết'
            }
        if student_record.get('lythuyet_pdf_url'):
            combined_failing.append("Đang chờ tải báo cáo lý thuyết")
            if was_evaluated_from_pdf and student_record.get('xe_phan_source') != 'lythuyet_pdf':
                student_record['xe_phan_source'] = 'lythuyet_pdf'
            # Chỉ giữ xe_phan khi đã xác thực từ PDF lý thuyết; dọn sạch mọi biển số không rõ nguồn hoặc từ /daykhoa
            if not was_evaluated_from_pdf and student_record.get('xe_phan_source') != 'lythuyet_pdf':
                student_record['xe_phan'] = ''
                student_record['xe_phan_source'] = ''
        else:
            combined_failing.append("Chưa tra cứu lý thuyết (/lythuyet)")
            student_record['xe_phan'] = ''
            student_record['xe_phan_source'] = ''

    # Kết hợp dữ liệu Cabin & Cao tốc kéo trực tiếp từ laixetrungbo.net (nếu có)
    _apply_web_cabin_caotoc(
        student_record,
        combined_details,
        lt_fails,
        combined_failing,
        has_pdf=has_pdf,
        exempt_all_cabin=exempt_all_cabin,
    )

    # Đánh giá riêng phần Lý thuyết
    if has_pdf:
        if len(lt_fails) == 0:
            student_record['lythuyet_dat'] = True
            student_record['lythuyet_status'] = 'Đạt'
            student_record['lythuyet_reason'] = 'Tất cả các môn lý thuyết đều tích xanh (đã miễn trừ cabin)'
        else:
            student_record['lythuyet_dat'] = False
            student_record['lythuyet_status'] = 'Không'
            student_record['lythuyet_reason'] = f"Chưa đạt các môn: {', '.join(lt_fails)}"
    else:
        student_record['lythuyet_dat'] = False
        if student_record.get('lythuyet_pdf_url'):
            student_record['lythuyet_status'] = 'Đang tải'
            student_record['lythuyet_reason'] = 'Đang chờ tải báo cáo lý thuyết'
        else:
            student_record['lythuyet_status'] = 'Chưa tra'
            student_record['lythuyet_reason'] = 'Chưa tra cứu lý thuyết (/lythuyet)'

    # 3. Kết luận tổng hợp điều kiện thi tốt nghiệp
    # ĐẠT = Hoàn thành đủ số km, đủ giờ, đủ ngày đường VÀ tất cả môn lý thuyết đều tích xanh (trừ hình cabin)
    is_totnghiep_dat = (len(combined_failing) == 0)

    student_record['totnghiep_details'] = combined_details
    student_record['totnghiep_failing'] = combined_failing
    student_record['totnghiep_has_pdf'] = has_pdf

    if is_totnghiep_dat:
        student_record['dieukien_totnghiep'] = 'Đạt'
        student_record['totnghiep_reason'] = 'Đủ điều kiện thi tốt nghiệp: Đủ Km, Giờ, Ngày đường thực hành DAT và các môn Lý thuyết (Miễn trừ hình cabin)'
    else:
        is_brand_new = (
            (student_record.get('ketqua') == 'Chưa tra DAT')
            and (not has_pdf)
            and (not student_record.get('lythuyet_pdf_url'))
            and (not student_record.get('cabin_web_synced'))
        )
        if is_brand_new:
            student_record['dieukien_totnghiep'] = 'Chưa tra'
            student_record['totnghiep_reason'] = 'Chưa tra cứu DAT và Lý thuyết'
        else:
            student_record['dieukien_totnghiep'] = 'Không'
            student_record['totnghiep_reason'] = f"Chưa đạt: {', '.join(combined_failing)}"

    return student_record
