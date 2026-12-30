import os
from datetime import datetime
import openpyxl
from openpyxl.chart import BarChart, Reference
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

try:
    from database import BENCHMARKS_UPPER
except Exception:
    BENCHMARKS_UPPER = {
        'B.01': {'km': 710.0, 'gio': 12.0, 'dem': 2.5, 'tudong_min': 0.0, 'days': 5},
        'B1':   {'km': 710.0, 'gio': 12.0, 'dem': 2.5, 'tudong_min': 0.0, 'days': 5},
        'B':    {'km': 810.0, 'gio': 20.0, 'dem': 3.0, 'tudong_min': 2.0, 'days': 5},
        'B2':   {'km': 810.0, 'gio': 20.0, 'dem': 3.0, 'tudong_min': 2.0, 'days': 5},
        'C1':   {'km': 825.0, 'gio': 24.0, 'dem': 2.0, 'tudong_min': 2.0, 'days': 5},
        'C':    {'km': 825.0, 'gio': 24.0, 'dem': 2.0, 'tudong_min': 2.0, 'days': 5},
    }


def _safe_excel_text(val):
    """Ngăn lỗi Excel Formula Injection khi chuỗi bắt đầu bằng =, +, -, @, tab, CR."""
    if val is None:
        return ""
    s = str(val)
    if s and s[0] in ('=', '+', '-', '@', '\t', '\r'):
        return "'" + s
    return s


def _safe_float(val, default=0.0):
    if val is None or val == '':
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _get_benchmark(hang):
    h_up = str(hang or '').strip().upper()
    if h_up in BENCHMARKS_UPPER:
        return BENCHMARKS_UPPER[h_up]
    for k, v in BENCHMARKS_UPPER.items():
        if k in h_up:
            return v
    return {'km': 810.0, 'gio': 20.0, 'dem': 3.0, 'tudong_min': 2.0, 'days': 5}


def _setup_print_a4_landscape(ws, repeat_rows='1:5'):
    ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.page_margins.left = 0.35
    ws.page_margins.right = 0.35
    ws.page_margins.top = 0.45
    ws.page_margins.bottom = 0.45
    if repeat_rows:
        ws.print_title_rows = repeat_rows


def _build_action_alert_row(s):
    """Tính toán phần còn thiếu, mức ưu tiên và gợi ý xử lý cho học viên chưa hoàn thiện."""
    hang = str(s.get('hang') or '').strip()
    bm = _get_benchmark(hang)

    km_val = _safe_float(s.get('quangduong'))
    gio_val = _safe_float(s.get('thoigian'))
    dem_val = _safe_float(s.get('thoigian_dem'))
    td_val = _safe_float(s.get('thoigian_tudong'))
    pct_val = _safe_float(s.get('overall_pct'))

    km_target = _safe_float(bm.get('km'), 810.0)
    gio_target = _safe_float(bm.get('gio'), 20.0)
    dem_target = _safe_float(bm.get('dem'), 3.0)
    td_target = _safe_float(bm.get('tudong_min'), 0.0)
    days_target = int(bm.get('days') or 0)

    thieu_km = max(0.0, round(km_target - km_val, 1))
    thieu_gio = max(0.0, round(gio_target - gio_val, 1))
    thieu_dem = max(0.0, round(dem_target - dem_val, 1))
    thieu_td = max(0.0, round(td_target - td_val, 1)) if td_target > 0 else 0.0

    songay_str = str(s.get('songay_str') or '').strip()
    songay_dat = s.get('songay_dat')
    missing_day = (songay_dat is False) and (days_target > 0)

    cabin_synced = bool(s.get('cabin_web_synced'))
    cabin_dat = bool(s.get('cabin_dat'))
    caotoc_applies = s.get('caotoc_applies')
    caotoc_dat = bool(s.get('caotoc_dat'))
    missing_cabin = cabin_synced and not cabin_dat
    missing_caotoc = cabin_synced and (caotoc_applies is not False) and not caotoc_dat

    failing_list = [str(x).strip() for x in (s.get('totnghiep_failing') or []) if x]
    dk_tn = str(s.get('dieukien_totnghiep') or 'Chưa tra LT')
    ketqua = str(s.get('ketqua') or 'Chưa Đạt')

    is_incomplete = (
        ketqua != 'Đạt'
        or dk_tn != 'Đạt'
        or missing_cabin
        or missing_caotoc
    )
    if not is_incomplete:
        return None

    # Phân loại mức ưu tiên
    if pct_val < 50.0 or len(failing_list) >= 4:
        prio_rank = 0
        prio_label = "🔴 Nguy cấp"
    elif pct_val < 85.0 or thieu_dem > 0 or thieu_td > 0 or missing_cabin or missing_caotoc:
        prio_rank = 1
        prio_label = "🟠 Cần đẩy gấp"
    else:
        prio_rank = 2
        prio_label = "🟡 Sắp đạt"

    # Mô tả Cabin / Cao tốc
    if cabin_synced:
        cab_part = f"Cabin: {'Đạt' if cabin_dat else 'Thiếu'}"
        if caotoc_applies is False:
            ct_part = "CT: Miễn"
        else:
            ct_part = f"CT: {'Đạt' if caotoc_dat else 'Thiếu'}"
        cab_ct_str = f"{cab_part} | {ct_part}"
    else:
        cab_ct_str = "Chưa đồng bộ web"

    # Gợi ý xử lý ngắn gọn, hành động ngay
    tips = []
    if thieu_km > 0:
        tips.append(f"Bổ sung {thieu_km:.1f} km")
    if thieu_gio > 0:
        tips.append(f"chạy thêm {thieu_gio:.1f}h")
    if thieu_dem > 0:
        tips.append(f"bù {thieu_dem:.1f}h đêm")
    if thieu_td > 0:
        tips.append(f"bù {thieu_td:.1f}h tự động")
    if missing_day:
        tips.append("bổ sung đủ ngày đường")
    if missing_cabin:
        tips.append("hoàn tất Cabin")
    if missing_caotoc:
        tips.append("hoàn tất Cao tốc")
    if failing_list and len(tips) < 3:
        tips.append("hoàn thiện hồ sơ/LT")
    if not tips and dk_tn != 'Đạt':
        tips.append("kiểm tra báo cáo Lý thuyết")
    hint_str = "; ".join(tips).capitalize() if tips else "Rà soát lại dữ liệu DAT"

    day_display = songay_str or ('Đủ' if songay_dat else (f"Thiếu (<{days_target})" if missing_day else 'Chưa đủ'))

    return {
        'prio_rank': prio_rank,
        'prio_label': prio_label,
        'pct_val': pct_val,
        'mahv': s.get('mahv', ''),
        'hoten': s.get('hoten', ''),
        'khoa': s.get('khoa', ''),
        'hang': hang,
        'thieu_km': thieu_km,
        'thieu_gio': thieu_gio,
        'thieu_dem': thieu_dem,
        'thieu_td': thieu_td,
        'day_display': day_display,
        'cab_ct_str': cab_ct_str,
        'tn_missing': ", ".join(failing_list) if failing_list else ("" if dk_tn == 'Đạt' else dk_tn),
        'hint': hint_str,
    }


def export_students_to_excel(students_list, output_path=None, org_name=None):
    if not output_path:
        base_dir = os.path.dirname(os.path.abspath(__file__))
        downloads_dir = os.path.join(base_dir, 'downloads')
        os.makedirs(downloads_dir, exist_ok=True)
        output_path = os.path.join(downloads_dir, f'Danh_Sach_Kiem_Tra_DAT_{int(datetime.now().timestamp())}.xlsx')

    org_title = (str(org_name).strip().upper() if org_name and str(org_name).strip()
                 else "TRƯỜNG CAO ĐẲNG CƠ ĐIỆN - XÂY DỰNG VÀ NÔNG LÂM TRUNG BỘ")

    wb = openpyxl.Workbook()
    try:
        # Styling elements
        font_header_title = Font(name="Times New Roman", size=14, bold=True, color="1E3A8A")
        font_sub_title = Font(name="Times New Roman", size=11, italic=True, color="334155")
        font_col_header = Font(name="Times New Roman", size=10, bold=True, color="FFFFFF")
        font_cell = Font(name="Times New Roman", size=10)
        font_cell_bold = Font(name="Times New Roman", size=10, bold=True)
        font_kpi_label = Font(name="Times New Roman", size=9, bold=True, color="475569")
        font_kpi_value = Font(name="Times New Roman", size=12, bold=True, color="1E3A8A")
        font_total = Font(name="Times New Roman", size=10, bold=True, color="0F172A")

        fill_primary = PatternFill(start_color="1E3A8A", end_color="1E3A8A", fill_type="solid")
        fill_pass = PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid")
        fill_fail = PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid")
        fill_warn = PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid")
        fill_orange = PatternFill(start_color="FFEDD5", end_color="FFEDD5", fill_type="solid")
        fill_zebra = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")
        fill_kpi = PatternFill(start_color="EFF6FF", end_color="EFF6FF", fill_type="solid")
        fill_total = PatternFill(start_color="DBEAFE", end_color="DBEAFE", fill_type="solid")
        fill_alert_hdr = PatternFill(start_color="991B1B", end_color="991B1B", fill_type="solid")

        align_center = Alignment(horizontal="center", vertical="center", wrap_text=True)
        align_left = Alignment(horizontal="left", vertical="center", wrap_text=True)
        align_right = Alignment(horizontal="right", vertical="center")

        thin_border = Border(
            left=Side(style='thin', color='CBD5E1'),
            right=Side(style='thin', color='CBD5E1'),
            top=Side(style='thin', color='CBD5E1'),
            bottom=Side(style='thin', color='CBD5E1')
        )
        med_border = Border(
            left=Side(style='thin', color='93C5FD'),
            right=Side(style='thin', color='93C5FD'),
            top=Side(style='medium', color='1E3A8A'),
            bottom=Side(style='medium', color='1E3A8A')
        )

        headers = [
            "STT", "Mã học viên", "Họ và tên", "Ngày sinh", "Số CCCD",
            "Khóa học", "Hạng", "Tổng Km", "Đủ Km?", "Tổng Giờ",
            "Giờ đêm", "Giờ tự động", "Số ngày đường", "Cabin (Web)", "Cao tốc (Web)",
            "Tiến độ %", "Kết quả DAT",
            "ĐK Thi Tốt Nghiệp", "Chi Tiết Thiếu (Tốt Nghiệp)",
            "Báo cáo Phiên", "Báo cáo Lý Thuyết", "Ghi chú giáo viên"
        ]

        def render_student_sheet(ws, title_text, s_list):
            ws.merge_cells('A1:V1')
            ws['A1'] = org_title
            ws['A1'].font = font_header_title
            ws['A1'].alignment = align_center

            ws.merge_cells('A2:V2')
            ws['A2'] = title_text
            ws['A2'].font = font_cell_bold
            ws['A2'].alignment = align_center

            ws.merge_cells('A3:V3')
            ws['A3'] = f"Thời điểm xuất báo cáo: {datetime.now().strftime('%d/%m/%Y %H:%M')} — Tổng số: {len(s_list)} học viên"
            ws['A3'].font = font_sub_title
            ws['A3'].alignment = align_center

            row_idx = 5
            for col_idx, h in enumerate(headers, 1):
                cell = ws.cell(row=row_idx, column=col_idx, value=h)
                cell.font = font_col_header
                cell.fill = fill_primary
                cell.alignment = align_center
                cell.border = thin_border
            ws.row_dimensions[row_idx].height = 28

            for i, s in enumerate(s_list, 1):
                row_idx += 1
                ws.row_dimensions[row_idx].height = 22
                is_even = (i % 2 == 0)

                km_val = _safe_float(s.get('quangduong'))
                gio_val = _safe_float(s.get('thoigian'))
                dem_val = _safe_float(s.get('thoigian_dem'))
                td_val = _safe_float(s.get('thoigian_tudong'))
                songay = s.get('songay_str') or ('Đủ (5/5)' if s.get('songay_dat') else 'Chưa đủ')
                ketqua = s.get('ketqua') or 'Chưa Đạt'
                pct = f"{_safe_float(s.get('overall_pct')):.1f}%"
                note = s.get('note') or ''

                has_phien = bool(s.get('pdf_url'))
                has_lt = bool(s.get('lythuyet_pdf_url') or s.get('totnghiep_has_pdf'))
                is_lt_pass = bool(s.get('lythuyet_dat'))

                is_passed = ketqua == 'Đạt'
                is_km_ok = bool(s.get('quangduong_dat', False))

                dk_totnghiep = s.get('dieukien_totnghiep') or 'Chưa tra LT'
                is_tn_pass = (dk_totnghiep == 'Đạt')
                is_tn_fail = (dk_totnghiep == 'Không')
                failing_list = [str(x) for x in (s.get('totnghiep_failing') or []) if x]
                tn_detail = ", ".join(failing_list) if is_tn_fail else ("Đạt chuẩn thi tốt nghiệp" if is_tn_pass else "")

                lt_display = "ĐẠT (PDF)" if is_lt_pass else ("CHƯA ĐẠT (PDF)" if has_lt else "—")
                lt_fill = fill_pass if is_lt_pass else (fill_fail if has_lt else None)

                if s.get('cabin_web_synced'):
                    cab_gio = s.get('cabin_gio_str') or '0h00p'
                    cab_bai = int(s.get('cabin_bai_count') or 0)
                    cab_ok = bool(s.get('cabin_dat'))
                    cabin_web_str = f"{cab_gio} · {cab_bai}/8 ({'ĐẠT' if cab_ok else 'THIẾU'})"
                    cabin_web_fill = fill_pass if cab_ok else fill_fail

                    if s.get('caotoc_applies') is False:
                        caotoc_web_str = "Miễn (Không AD)"
                        caotoc_web_fill = fill_pass
                    else:
                        ct_gio = s.get('caotoc_gio_str') or '0h00p'
                        ct_km = _safe_float(s.get('caotoc_km'))
                        ct_vt = _safe_float(s.get('caotoc_van_toc_tb'))
                        ct_ok = bool(s.get('caotoc_dat'))
                        caotoc_web_str = f"{ct_gio} · {ct_km:.1f}km · {ct_vt:.0f}km/h ({'ĐẠT' if ct_ok else 'THIẾU'})"
                        caotoc_web_fill = fill_pass if ct_ok else fill_fail
                else:
                    cabin_web_str = "—"
                    cabin_web_fill = None
                    caotoc_web_str = "—"
                    caotoc_web_fill = None

                vals = [
                    (i, align_center, None, None),
                    (_safe_excel_text(s.get('mahv', '')), align_center, None, None),
                    (_safe_excel_text(s.get('hoten', '')), align_left, font_cell_bold, None),
                    (_safe_excel_text(s.get('ngaysinh', '')), align_center, None, None),
                    (_safe_excel_text(s.get('cccd', '')), align_center, None, None),
                    (_safe_excel_text(s.get('khoa', '')), align_center, None, None),
                    (_safe_excel_text(s.get('hang', '')), align_center, None, None),
                    (km_val, align_right, None, '#,##0.0'),
                    ("ĐỦ" if is_km_ok else "THIẾU", align_center, fill_pass if is_km_ok else fill_fail, None),
                    (gio_val, align_right, None, '#,##0.0'),
                    (dem_val, align_right, None, '#,##0.0'),
                    (td_val, align_right, None, '#,##0.0'),
                    (_safe_excel_text(songay), align_center, fill_pass if s.get('songay_dat') else fill_warn, None),
                    (_safe_excel_text(cabin_web_str), align_center, cabin_web_fill, None),
                    (_safe_excel_text(caotoc_web_str), align_center, caotoc_web_fill, None),
                    (pct, align_center, fill_pass if is_passed else None, None),
                    (ketqua, align_center, fill_pass if is_passed else fill_fail, None),
                    (dk_totnghiep, align_center, fill_pass if is_tn_pass else (fill_fail if is_tn_fail else fill_warn), None),
                    (_safe_excel_text(tn_detail), align_left, None, None),
                    ("ĐÃ CÓ PDF" if has_phien else "—", align_center, fill_pass if has_phien else None, None),
                    (lt_display, align_center, lt_fill, None),
                    (_safe_excel_text(note), align_left, None, None)
                ]

                for col_idx, (v, aln, custom_style, num_fmt) in enumerate(vals, 1):
                    cell = ws.cell(row=row_idx, column=col_idx, value=v)
                    cell.font = custom_style if isinstance(custom_style, Font) else font_cell
                    cell.alignment = aln
                    cell.border = thin_border
                    if isinstance(custom_style, PatternFill):
                        cell.fill = custom_style
                    elif is_even:
                        cell.fill = fill_zebra
                    if num_fmt:
                        cell.number_format = num_fmt

            for col in ws.columns:
                col_letter = get_column_letter(col[0].column)
                max_len = max(len(str(cell.value or '')) for cell in col)
                ws.column_dimensions[col_letter].width = min(max(max_len + 3, 10), 48)
            ws.column_dimensions['A'].width = 5
            ws.column_dimensions['B'].width = 24
            ws.column_dimensions['C'].width = 24
            ws.column_dimensions['N'].width = 20
            ws.column_dimensions['O'].width = 26
            ws.column_dimensions['R'].width = 25

            ws.freeze_panes = 'D6'
            ws.auto_filter.ref = f"A5:V{max(row_idx, 5)}"
            _setup_print_a4_landscape(ws, repeat_rows='1:5')

        # 1. Sheet Tổng hợp
        ws_all = wb.active
        ws_all.title = "Tất_Cả_Học_Viên"
        render_student_sheet(ws_all, "BẢNG TỔNG HỢP THEO DÕI & KIỂM TRA ĐIỀU KIỆN CHẠY DAT TOÀN KHÓA", students_list)

        # 2. Tự động tạo Sheet riêng theo từng Khóa học (tránh trùng tên sheet > 30 ký tự)
        courses = sorted(list(set(str(s.get('khoa')) for s in students_list if s.get('khoa'))))
        used_titles = {"Tất_Cả_Học_Viên", "Thống_Kê_Tóm_Tắt", "Cảnh_Báo_Cần_Xử_Lý"}
        for c in courses:
            base_title = "".join(ch if ch.isalnum() or ch in '_-' else '_' for ch in str(c))[:28] or "Khoa"
            safe_title = base_title
            suffix = 2
            while safe_title in used_titles:
                safe_title = f"{base_title[:25]}_{suffix}"
                suffix += 1
            used_titles.add(safe_title)
            c_students = [s for s in students_list if str(s.get('khoa') or '') == c]
            if c_students:
                ws_c = wb.create_sheet(title=safe_title)
                render_student_sheet(ws_c, f"BẢNG KIỂM TRA ĐIỀU KIỆN CHẠY DAT — KHÓA HỌC: {c}", c_students)

        # 3. Sheet Cảnh_Báo_Cần_Xử_Lý (index=1)
        alert_items = []
        for s in students_list:
            item = _build_action_alert_row(s)
            if item is not None:
                alert_items.append(item)
        alert_items.sort(key=lambda x: (x['prio_rank'], x['pct_val'], str(x['hoten'] or '')))

        ws_alert = wb.create_sheet(title="Cảnh_Báo_Cần_Xử_Lý", index=0)
        ws_alert.merge_cells('A1:O1')
        ws_alert['A1'] = org_title
        ws_alert['A1'].font = font_header_title
        ws_alert['A1'].alignment = align_center

        ws_alert.merge_cells('A2:O2')
        ws_alert['A2'] = "DANH SÁCH CẢNH BÁO HỌC VIÊN CẦN XỬ LÝ (ƯU TIÊN THEO MỨC ĐỘ RỦI RO)"
        ws_alert['A2'].font = Font(name="Times New Roman", size=11, bold=True, color="991B1B")
        ws_alert['A2'].alignment = align_center

        n_crit = sum(1 for a in alert_items if a['prio_rank'] == 0)
        n_urg = sum(1 for a in alert_items if a['prio_rank'] == 1)
        n_near = sum(1 for a in alert_items if a['prio_rank'] == 2)
        ws_alert.merge_cells('A3:O3')
        ws_alert['A3'] = (
            f"Tổng cần xử lý: {len(alert_items)} HV  |  "
            f"🔴 Nguy cấp: {n_crit}  |  🟠 Cần đẩy gấp: {n_urg}  |  🟡 Sắp đạt: {n_near}  —  "
            f"Xuất lúc: {datetime.now().strftime('%d/%m/%Y %H:%M')}"
        )
        ws_alert['A3'].font = font_sub_title
        ws_alert['A3'].alignment = align_center

        alert_headers = [
            "STT", "Mức ưu tiên", "Mã học viên", "Họ và tên", "Khóa học", "Hạng",
            "Tiến độ %", "Thiếu Km", "Thiếu Giờ", "Thiếu Đêm", "Thiếu Tự động",
            "Ngày đường", "Cabin / Cao tốc", "Hạng mục thiếu (Tốt nghiệp)", "Gợi ý xử lý"
        ]
        ws_alert.row_dimensions[5].height = 28
        for col_idx, h in enumerate(alert_headers, 1):
            c_hdr = ws_alert.cell(row=5, column=col_idx, value=h)
            c_hdr.font = font_col_header
            c_hdr.fill = fill_alert_hdr
            c_hdr.alignment = align_center
            c_hdr.border = thin_border

        r_alert = 5
        for idx_a, a in enumerate(alert_items, 1):
            r_alert += 1
            ws_alert.row_dimensions[r_alert].height = 24
            is_even = (idx_a % 2 == 0)
            prio_fill = fill_fail if a['prio_rank'] == 0 else (fill_orange if a['prio_rank'] == 1 else fill_warn)
            row_vals = [
                (idx_a, align_center, None, None),
                (a['prio_label'], align_center, prio_fill, None),
                (_safe_excel_text(a['mahv']), align_center, None, None),
                (_safe_excel_text(a['hoten']), align_left, font_cell_bold, None),
                (_safe_excel_text(a['khoa']), align_center, None, None),
                (_safe_excel_text(a['hang']), align_center, None, None),
                (f"{a['pct_val']:.1f}%", align_center, None, None),
                (a['thieu_km'], align_right, None, '#,##0.0'),
                (a['thieu_gio'], align_right, None, '#,##0.0'),
                (a['thieu_dem'], align_right, None, '#,##0.0'),
                (a['thieu_td'], align_right, None, '#,##0.0'),
                (_safe_excel_text(a['day_display']), align_center, None, None),
                (_safe_excel_text(a['cab_ct_str']), align_center, None, None),
                (_safe_excel_text(a['tn_missing']), align_left, None, None),
                (_safe_excel_text(a['hint']), align_left, None, None),
            ]
            for col_idx, (v, aln, c_style, num_fmt) in enumerate(row_vals, 1):
                cell = ws_alert.cell(row=r_alert, column=col_idx, value=v)
                cell.font = c_style if isinstance(c_style, Font) else font_cell
                cell.alignment = aln
                cell.border = thin_border
                if isinstance(c_style, PatternFill):
                    cell.fill = c_style
                elif is_even:
                    cell.fill = fill_zebra
                if num_fmt:
                    cell.number_format = num_fmt

        alert_widths = [5, 16, 22, 24, 15, 9, 11, 11, 11, 11, 13, 15, 22, 28, 34]
        for col_idx, w in enumerate(alert_widths, 1):
            ws_alert.column_dimensions[get_column_letter(col_idx)].width = w
        ws_alert.freeze_panes = 'E6'
        ws_alert.auto_filter.ref = f"A5:O{max(r_alert, 5)}"
        _setup_print_a4_landscape(ws_alert, repeat_rows='1:5')

        # 4. Sheet Thống_Kê_Tóm_Tắt (Executive Dashboard, index=0)
        ws_sum = wb.create_sheet(title="Thống_Kê_Tóm_Tắt", index=0)
        ws_sum.merge_cells('A1:K1')
        ws_sum['A1'] = org_title
        ws_sum['A1'].font = font_header_title
        ws_sum['A1'].alignment = align_center

        ws_sum.merge_cells('A2:K2')
        ws_sum['A2'] = "BÁO CÁO ĐIỀU HÀNH TỔNG HỢP TIẾN ĐỘ DAT & ĐIỀU KIỆN TỐT NGHIỆP"
        ws_sum['A2'].font = Font(name="Times New Roman", size=12, bold=True, color="0F172A")
        ws_sum['A2'].alignment = align_center

        ws_sum.merge_cells('A3:K3')
        ws_sum['A3'] = f"Thời điểm xuất báo cáo: {datetime.now().strftime('%d/%m/%Y %H:%M')} — Số khóa học: {len(courses)}"
        ws_sum['A3'].font = font_sub_title
        ws_sum['A3'].alignment = align_center

        # Khối KPI Tổng Quan (Row 5-6)
        tot_all = len(students_list)
        dat_all = sum(1 for s in students_list if s.get('ketqua') == 'Đạt')
        tn_all = sum(1 for s in students_list if s.get('dieukien_totnghiep') == 'Đạt')
        cab_all = sum(1 for s in students_list if s.get('cabin_web_synced') and s.get('cabin_dat'))
        ct_all = sum(1 for s in students_list if s.get('cabin_web_synced') and (s.get('caotoc_applies') is False or s.get('caotoc_dat')))
        avg_pct = (sum(_safe_float(s.get('overall_pct')) for s in students_list) / tot_all) if tot_all > 0 else 0.0
        sum_km = sum(_safe_float(s.get('quangduong')) for s in students_list)

        kpi_cards = [
            ('A5:B5', 'A6:B6', 'TỔNG HỌC VIÊN', f"{tot_all}"),
            ('C5:D5', 'C6:D6', 'ĐẠT DAT', f"{dat_all} ({(dat_all/tot_all*100 if tot_all else 0):.1f}%)"),
            ('E5:F5', 'E6:F6', 'ĐỦ ĐK TỐT NGHIỆP', f"{tn_all} ({(tn_all/tot_all*100 if tot_all else 0):.1f}%)"),
            ('G5:H5', 'G6:H6', 'ĐẠT CABIN (WEB)', f"{cab_all} ({(cab_all/tot_all*100 if tot_all else 0):.1f}%)"),
            ('I5:I5', 'I6:I6', 'ĐẠT CAO TỐC', f"{ct_all} ({(ct_all/tot_all*100 if tot_all else 0):.1f}%)"),
            ('J5:K5', 'J6:K6', 'TIẾN ĐỘ TB / TỔNG KM', f"{avg_pct:.1f}%  |  {sum_km:,.1f} km"),
        ]
        ws_sum.row_dimensions[5].height = 18
        ws_sum.row_dimensions[6].height = 26
        for lbl_rng, val_rng, lbl, val in kpi_cards:
            if ':' in lbl_rng and lbl_rng.split(':')[0] != lbl_rng.split(':')[1]:
                ws_sum.merge_cells(lbl_rng)
                ws_sum.merge_cells(val_rng)
            top_cell = ws_sum[lbl_rng.split(':')[0]]
            bot_cell = ws_sum[val_rng.split(':')[0]]
            top_cell.value = lbl
            top_cell.font = font_kpi_label
            top_cell.alignment = align_center
            bot_cell.value = val
            bot_cell.font = font_kpi_value
            bot_cell.alignment = align_center
            start_col = openpyxl.utils.column_index_from_string(''.join(ch for ch in lbl_rng.split(':')[0] if ch.isalpha()))
            end_col = openpyxl.utils.column_index_from_string(''.join(ch for ch in lbl_rng.split(':')[1] if ch.isalpha()))
            for c_i in range(start_col, end_col + 1):
                c_top = ws_sum.cell(row=5, column=c_i)
                c_bot = ws_sum.cell(row=6, column=c_i)
                c_top.fill = fill_kpi
                c_bot.fill = fill_kpi
                c_top.border = thin_border
                c_bot.border = thin_border

        # Bảng Thống Kê Theo Khóa (bắt đầu Row 8)
        sum_headers = [
            "STT", "Mã Khóa Học", "Tổng HV", "Đạt DAT", "Tỷ Lệ DAT %",
            "Đủ ĐK Tốt Nghiệp", "Tỷ Lệ TN %", "Đạt Cabin", "Đạt Cao Tốc",
            "Thiếu Km/Giờ", "Thiếu Ngày Đường"
        ]
        row_sum = 8
        ws_sum.row_dimensions[row_sum].height = 28
        for col_idx, h in enumerate(sum_headers, 1):
            cell = ws_sum.cell(row=row_sum, column=col_idx, value=h)
            cell.font = font_col_header
            cell.fill = fill_primary
            cell.alignment = align_center
            cell.border = thin_border

        data_start_row = row_sum + 1
        for i, c in enumerate(courses, 1):
            row_sum += 1
            ws_sum.row_dimensions[row_sum].height = 22
            is_even = (i % 2 == 0)
            c_list = [s for s in students_list if str(s.get('khoa') or '') == c]
            tot = len(c_list)
            p_dat = sum(1 for s in c_list if s.get('ketqua') == 'Đạt')
            p_tn = sum(1 for s in c_list if s.get('dieukien_totnghiep') == 'Đạt')
            p_cab = sum(1 for s in c_list if s.get('cabin_web_synced') and s.get('cabin_dat'))
            p_ct = sum(1 for s in c_list if s.get('cabin_web_synced') and (s.get('caotoc_applies') is False or s.get('caotoc_dat')))
            m_km = sum(1 for s in c_list if s.get('quangduong_dat') is False or s.get('thoigian_dat') is False)
            m_days = sum(1 for s in c_list if s.get('songay_dat') is False and s.get('quangduong_dat') is True)

            vals_sum = [
                (i, align_center, font_cell, None),
                (_safe_excel_text(c), align_left, font_cell_bold, None),
                (tot, align_center, font_cell, '#,##0'),
                (p_dat, align_center, font_cell, '#,##0'),
                (f"=IF(C{row_sum}>0,D{row_sum}/C{row_sum},0)", align_center, font_cell, '0.0%'),
                (p_tn, align_center, font_cell, '#,##0'),
                (f"=IF(C{row_sum}>0,F{row_sum}/C{row_sum},0)", align_center, font_cell, '0.0%'),
                (p_cab, align_center, font_cell, '#,##0'),
                (p_ct, align_center, font_cell, '#,##0'),
                (m_km, align_center, font_cell, '#,##0'),
                (m_days, align_center, font_cell, '#,##0'),
            ]
            for col_idx, (v, aln, fnt, num_fmt) in enumerate(vals_sum, 1):
                cell = ws_sum.cell(row=row_sum, column=col_idx, value=v)
                cell.font = fnt
                cell.alignment = aln
                cell.border = thin_border
                if is_even:
                    cell.fill = fill_zebra
                if num_fmt:
                    cell.number_format = num_fmt

        last_data_row = row_sum

        # Dòng TỔNG CỘNG
        row_total = row_sum + 1
        ws_sum.row_dimensions[row_total].height = 24
        if courses:
            total_formulas = [
                ("", align_center, None),
                ("TỔNG CỘNG", align_left, None),
                (f"=SUM(C{data_start_row}:C{last_data_row})", align_center, '#,##0'),
                (f"=SUM(D{data_start_row}:D{last_data_row})", align_center, '#,##0'),
                (f"=IF(C{row_total}>0,D{row_total}/C{row_total},0)", align_center, '0.0%'),
                (f"=SUM(F{data_start_row}:F{last_data_row})", align_center, '#,##0'),
                (f"=IF(C{row_total}>0,F{row_total}/C{row_total},0)", align_center, '0.0%'),
                (f"=SUM(H{data_start_row}:H{last_data_row})", align_center, '#,##0'),
                (f"=SUM(I{data_start_row}:I{last_data_row})", align_center, '#,##0'),
                (f"=SUM(J{data_start_row}:J{last_data_row})", align_center, '#,##0'),
                (f"=SUM(K{data_start_row}:K{last_data_row})", align_center, '#,##0'),
            ]
        else:
            total_formulas = [
                ("", align_center, None), ("TỔNG CỘNG", align_left, None),
                (0, align_center, '#,##0'), (0, align_center, '#,##0'),
                (0.0, align_center, '0.0%'), (0, align_center, '#,##0'),
                (0.0, align_center, '0.0%'), (0, align_center, '#,##0'),
                (0, align_center, '#,##0'), (0, align_center, '#,##0'),
                (0, align_center, '#,##0'),
            ]

        for col_idx, (v, aln, num_fmt) in enumerate(total_formulas, 1):
            cell = ws_sum.cell(row=row_total, column=col_idx, value=v)
            cell.font = font_total
            cell.fill = fill_total
            cell.alignment = aln
            cell.border = med_border
            if num_fmt:
                cell.number_format = num_fmt

        sum_widths = [6, 22, 11, 11, 13, 16, 13, 12, 13, 14, 16]
        for col_idx, w in enumerate(sum_widths, 1):
            ws_sum.column_dimensions[get_column_letter(col_idx)].width = w

        # Biểu đồ cột nhúng so sánh Tổng HV, Đạt DAT, Đủ ĐK Tốt Nghiệp
        if len(courses) >= 1:
            chart = BarChart()
            chart.type = "col"
            chart.grouping = "clustered"
            chart.style = 10
            chart.title = "So Sánh Tiến Độ Đạt DAT & Tốt Nghiệp Theo Khóa"
            chart.y_axis.title = "Số học viên"
            chart.x_axis.title = "Khóa học"
            chart.width = 24
            chart.height = 11

            cats = Reference(ws_sum, min_col=2, min_row=data_start_row, max_row=last_data_row)
            s_tot = Reference(ws_sum, min_col=3, min_row=8, max_row=last_data_row)
            s_dat = Reference(ws_sum, min_col=4, min_row=8, max_row=last_data_row)
            s_tn = Reference(ws_sum, min_col=6, min_row=8, max_row=last_data_row)

            chart.add_data(s_tot, titles_from_data=True)
            chart.add_data(s_dat, titles_from_data=True)
            chart.add_data(s_tn, titles_from_data=True)
            chart.set_categories(cats)

            colors = ["3B82F6", "10B981", "6366F1"]
            for idx_s, color in enumerate(colors):
                if idx_s < len(chart.series):
                    chart.series[idx_s].graphicalProperties.solidFill = color

            ws_sum.add_chart(chart, f"A{row_total + 2}")

        ws_sum.freeze_panes = 'C9'
        _setup_print_a4_landscape(ws_sum, repeat_rows='1:8')

        wb.save(output_path)
        return output_path
    finally:
        try:
            wb.close()
        except Exception:
            pass


def export_roster_to_excel(roster_list, output_path=None, org_name=None):
    """Xuất danh sách học viên gốc ra file Excel chuẩn."""
    if not output_path:
        base_dir = os.path.dirname(os.path.abspath(__file__))
        downloads_dir = os.path.join(base_dir, 'downloads')
        os.makedirs(downloads_dir, exist_ok=True)
        output_path = os.path.join(downloads_dir, f'Danh_Sach_Hoc_Vien_Goc_{int(datetime.now().timestamp())}.xlsx')

    wb = openpyxl.Workbook()
    try:
        ws = wb.active
        ws.title = "Danh Sách Học Viên Gốc"

        font_header_title = Font(name="Times New Roman", size=14, bold=True, color="1E3A8A")
        font_col_header = Font(name="Times New Roman", size=10, bold=True, color="FFFFFF")
        font_cell_bold = Font(name="Times New Roman", size=10, bold=True)
        fill_primary = PatternFill(start_color="1E3A8A", end_color="1E3A8A", fill_type="solid")
        align_center = Alignment(horizontal="center", vertical="center")
        align_left = Alignment(horizontal="left", vertical="center")
        thin_border = Border(
            left=Side(style='thin', color='CBD5E1'),
            right=Side(style='thin', color='CBD5E1'),
            top=Side(style='thin', color='CBD5E1'),
            bottom=Side(style='thin', color='CBD5E1')
        )

        ws.merge_cells('A1:H1')
        roster_title = "DANH SÁCH HỌC VIÊN ĐÀO TẠO LÁI XE (HỒ SƠ GỐC BAN ĐẦU)"
        if org_name and str(org_name).strip():
            roster_title = f"{str(org_name).strip().upper()} — {roster_title}"
        ws['A1'] = roster_title
        ws['A1'].font = font_header_title
        ws['A1'].alignment = align_center

        headers = ["STT", "Họ và Tên", "Số CCCD / CMND", "Ngày sinh", "Hạng Đào Tạo", "Khóa Học", "Mã Học Viên", "Số Điện Thoại"]
        ws.row_dimensions[3].height = 24
        for col_idx, h in enumerate(headers, 1):
            cell = ws.cell(row=3, column=col_idx, value=h)
            cell.font = font_col_header
            cell.fill = fill_primary
            cell.alignment = align_center
            cell.border = thin_border

        for i, s in enumerate(roster_list, 1):
            r = 3 + i
            ws.row_dimensions[r].height = 20
            ws.cell(row=r, column=1, value=i).alignment = align_center
            ws.cell(row=r, column=2, value=_safe_excel_text(s.get('hoten', ''))).font = font_cell_bold
            ws.cell(row=r, column=2).alignment = align_left
            ws.cell(row=r, column=3, value=_safe_excel_text(s.get('cccd', ''))).alignment = align_center
            ws.cell(row=r, column=4, value=_safe_excel_text(s.get('ngaysinh', ''))).alignment = align_center
            ws.cell(row=r, column=5, value=_safe_excel_text(s.get('hang', ''))).alignment = align_center
            ws.cell(row=r, column=6, value=_safe_excel_text(s.get('khoa', ''))).alignment = align_left
            ws.cell(row=r, column=7, value=_safe_excel_text(s.get('mahv', ''))).alignment = align_center
            ws.cell(row=r, column=8, value=_safe_excel_text(s.get('sdt', ''))).alignment = align_center

            for col_idx in range(1, 9):
                ws.cell(row=r, column=col_idx).border = thin_border

        for col in ws.columns:
            col_letter = get_column_letter(col[0].column)
            max_len = max(len(str(cell.value or '')) for cell in col[1:] or col)
            ws.column_dimensions[col_letter].width = max(max_len + 4, 12)
        ws.column_dimensions['A'].width = 6

        wb.save(output_path)
        return output_path
    finally:
        try:
            wb.close()
        except Exception:
            pass
