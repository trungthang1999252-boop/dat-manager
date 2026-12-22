try:
    import pymupdf as fitz
except ImportError:
    import fitz  # PyMuPDF
import re
import requests

PERMANENT_ERROR_CODES = {
    'B-0015': 'Phiên học vi phạm thời gian (nhỏ hơn 5 phút/phiên)',
    'B-0017': 'Phiên học vi phạm thời gian (lớn hơn 10 giờ/phiên)',
    'B-0020': 'Vi phạm thời gian: 2 phiên liên tiếp cách nhau dưới 15 phút',
    '*': 'Dữ liệu bị SGTVT từ chối (Sở từ chối)',
    '4': 'Biển số xe sai định dạng',
    'Y/C CHẠY BÙ': 'Vận tốc TB < 20 km/h hoặc thời gian quá ngắn (Yêu cầu chạy bù)'
}

def analyze_phien_pdf(pdf_path_or_bytes):
    """
    Phân tích file PDF báo cáo phiên học (_phienhoc.pdf):
    - Trích xuất thông tin từng phiên bị lỗi (Bảng III và chi tiết các phiên).
    - Phân loại lỗi vĩnh viễn (không thể đồng bộ, bắt buộc chạy bù) vs lỗi có thể cứu được (/dongbo).
    - Trích xuất biển số xe bị lỗi để chuẩn bị tham số chạy lệnh /dongbo.
    """
    doc = None
    try:
        if isinstance(pdf_path_or_bytes, (bytes, bytearray)):
            if not bytes(pdf_path_or_bytes[:8]).lstrip().startswith(b'%PDF'):
                return {'success': False, 'error': 'Dữ liệu không phải file PDF hợp lệ'}
            doc = fitz.open(stream=pdf_path_or_bytes, filetype="pdf")
        elif str(pdf_path_or_bytes).startswith(('http://', 'https://')):
            try:
                with requests.Session() as sess:
                    sess.trust_env = False
                    resp = sess.get(pdf_path_or_bytes, timeout=(3.0, 15.0))
            except Exception as req_err:
                return {'success': False, 'error': f'Lỗi tải PDF: {req_err}'}
            if resp.status_code != 200:
                return {'success': False, 'error': f'Không thể tải PDF ({resp.status_code})'}
            if not resp.content[:8].lstrip().startswith(b'%PDF'):
                return {'success': False, 'error': 'Tệp tải về không phải PDF hợp lệ'}
            doc = fitz.open(stream=resp.content, filetype="pdf")
        else:
            doc = fitz.open(pdf_path_or_bytes)

        result = {
            'success': True,
            'mahv': '',
            'hoten': '',
            'khoa': '',
            'total_phiens': 0,
            'so_phien_hople': 0,
            'so_phien_loi': 0,
            'error_sessions': [],
            'has_permanent_error': False,
            'has_recoverable_error': False,
            'recoverable_cars': [],
            'permanent_reasons': []
        }

        full_text = ""
        for page in doc:
            full_text += page.get_text().replace('\xa0', ' ').replace('\xad', '-') + "\n"

        # Trích xuất mã học viên, họ tên từ trang 1
        m_mahv = re.search(r'Mã học viên\s*[:\n]\s*([0-9\-\_]+)', full_text)
        if m_mahv:
            result['mahv'] = m_mahv.group(1).strip()

        m_name = re.search(r'Tên học viên\s*[:\n]\s*([^\n\r]+)', full_text)
        if m_name:
            result['hoten'] = m_name.group(1).strip()

        m_khoa = re.search(r'Tên\s*kh[oó]a\s*h[oọ]c\s*[:\n]\s*([^\n\r]+)', full_text, re.IGNORECASE)
        if m_khoa:
            result['khoa'] = m_khoa.group(1).strip()

        # Trích xuất tổng phiên, hợp lệ, lỗi từ trang đầu
        m_tl = re.search(r'Số phiên lỗi\s*[:\n]\s*(\d+)', full_text)
        if m_tl:
            result['so_phien_loi'] = int(m_tl.group(1))

        m_hl = re.search(r'Số phiên hợp lệ\s*[:\n]\s*(\d+)', full_text)
        if m_hl:
            result['so_phien_hople'] = int(m_hl.group(1))
        else:
            m_hl2 = re.search(r'(\d+)\s*\n\s*Đã lên TC\b', full_text)
            if m_hl2:
                result['so_phien_hople'] = int(m_hl2.group(1))

        end_markers_lower = ('chú thích trạng thái phiên', 'chú thích mã lỗi', 'chi tiết từng phiên')
        end_markers_search = ('Chú thích trạng thái phiên', 'Chú thích mã lỗi', 'CHI TIẾT TỪNG PHIÊN')
        in_section_iii = False

        # Tìm bảng III (chỉ quét đúng vùng sau tiêu đề Mục III và trước các mục chú thích/chi tiết)
        error_list = []
        for page_idx in range(len(doc)):
            page = doc[page_idx]
            text_page = page.get_text().replace('\xa0', ' ').replace('\xad', '-')
            text_lower = text_page.lower()
            has_heading = 'thống kê các phiên bị lỗi' in text_lower

            if has_heading:
                in_section_iii = True
                heading_rects = page.search_for('THỐNG KÊ CÁC PHIÊN BỊ LỖI')
                if not heading_rects:
                    heading_rects = page.search_for('THỐNG KÊ CÁC PHIÊN')
                min_y = min(r.y0 for r in heading_rects) if heading_rects else None

                after_heading = text_lower.split('thống kê các phiên bị lỗi', 1)[1]
                section_slice = after_heading
                has_end_marker = False
                end_pos = None
                for mk in end_markers_lower:
                    pos = after_heading.find(mk)
                    if pos != -1 and (end_pos is None or pos < end_pos):
                        end_pos = pos
                if end_pos is not None:
                    has_end_marker = True
                    section_slice = after_heading[:end_pos]

                if 'không có phiên lỗi' in section_slice:
                    in_section_iii = False
                    continue
            else:
                if not in_section_iii:
                    continue
                min_y = 0.0
                section_slice = text_lower
                has_end_marker = False
                end_pos = None
                for mk in end_markers_lower:
                    pos = text_lower.find(mk)
                    if pos != -1 and (end_pos is None or pos < end_pos):
                        end_pos = pos
                if end_pos is not None:
                    has_end_marker = True
                    section_slice = text_lower[:end_pos]

                if 'không có phiên lỗi' in section_slice:
                    in_section_iii = False
                    continue

            max_y = None
            if has_end_marker:
                end_rects = []
                ref_y = (min_y or 0.0) - 2
                for mk in end_markers_search:
                    for r in page.search_for(mk):
                        if r.y0 >= ref_y:
                            end_rects.append(r)
                if end_rects:
                    max_y = min(r.y0 for r in end_rects)

            tabs = page.find_tables()
            for t in tabs:
                if min_y is not None and t.bbox[1] < min_y - 2:
                    continue
                if max_y is not None and t.bbox[1] >= max_y:
                    continue

                df = t.extract()
                if not df:
                    continue

                first_row = next((r for r in df if r and any(str(c or '').strip() for c in r)), None)
                if not first_row:
                    continue
                first_compact = re.sub(r'\s+', '', " ".join(str(c) for c in first_row if c)).lower()
                if 'stt' in first_compact and 'mãlỗi' not in first_compact:
                    continue

                for row in df:
                    row_str = " ".join([str(c).replace('\xa0', ' ').replace('\xad', '-') for c in row if c])
                    row_compact = re.sub(r'\s+', '', row_str).lower()
                    # Bỏ qua dòng rỗng, tiêu đề, tổng kết/chân bảng, báo không lỗi
                    if not row_compact or any(h in row_compact for h in (
                        'mãlỗi', 'phiênđàotạo', 'trạngthái', 'tỉlệnhậndiện',
                        'thờigianđàotạo', 'đủđiềukiệnthi', 'khôngcóphiênlỗi'
                    )):
                        continue
                    # Bỏ qua dòng trạng thái đã hợp lệ
                    if 'đãlêntc' in row_compact and not any(k in row_compact for k in ('chưalêntc', 'khônglêntc', 'chạybù', 'từchối')):
                        continue

                    # Tìm biển số xe trước rồi xóa khỏi bản sao để tránh trùng mã lỗi (vd 77A15036 chứa 503)
                    m_bs = re.search(r'(\d{2}[A-Z]{1,2}[-\s.]?\d{4,6})', row_str)
                    bienso = re.sub(r'[-\s.]', '', m_bs.group(1)) if m_bs else ''

                    # Tìm thời gian phiên
                    m_time = re.search(r'(\d{1,2}:\d{2}\s*-\s*\d{1,2}:\d{2})', row_str)
                    phien_time = m_time.group(1) if m_time else ''

                    # Tìm tỉ lệ nhận diện (chấp nhận khoảng trắng quanh dấu chấm, vd "100 .0%", "89 .7%")
                    m_nd = re.search(r'Nhận\s*diện\s*(\d+(?:\s*\.\s*\d+)?)\s*%', row_str, re.IGNORECASE)
                    nd_pct = float(re.sub(r'\s+', '', m_nd.group(1))) if m_nd else None

                    # Chuỗi đã loại bỏ biển số, giờ phiên, % nhận diện để dò mã lỗi chính xác
                    row_for_code = row_str
                    if m_bs:
                        row_for_code = row_for_code.replace(m_bs.group(1), ' ')
                    if m_time:
                        row_for_code = row_for_code.replace(m_time.group(1), ' ')
                    if m_nd:
                        row_for_code = row_for_code.replace(m_nd.group(0), ' ')

                    ma_loi = ''
                    for code in ['B-0015', 'B-0017', 'B-0020', 'B-0010', 'B-0011', 'C-0003', 'C-0010', '503', '409', '103', '-99', 'null', '*', '4']:
                        if code == '*':
                            if re.search(r'(?:^|\s)\*(?:\s|$)', row_for_code):
                                ma_loi = '*'
                                break
                        elif re.search(r'(?<![A-Za-z0-9-])' + re.escape(code) + r'(?![A-Za-z0-9-])', row_for_code):
                            ma_loi = code
                            break
                    if not ma_loi and (nd_pct is not None and nd_pct < 90.0):
                        ma_loi = '103'

                    if ma_loi or bienso or (nd_pct is not None):
                        is_chay_bu = 'chạy bù' in row_str.lower()
                        is_perm = (ma_loi in PERMANENT_ERROR_CODES) or is_chay_bu
                        if is_chay_bu and not ma_loi:
                            ma_loi = 'Y/C CHẠY BÙ'
                        ly_do = PERMANENT_ERROR_CODES.get(
                            ma_loi,
                            PERMANENT_ERROR_CODES['Y/C CHẠY BÙ'] if is_perm else 'Phiên chưa đồng bộ lên Tổng cục (xử lý qua /dongbo)'
                        )
                        error_list.append({
                            'ma_loi': ma_loi or 'Chưa lên TC',
                            'biensoxe': bienso,
                            'nhan_dien_pct': nd_pct,
                            'phien_time': phien_time,
                            'raw_text': row_str[:120],
                            'is_permanent': is_perm,
                            'ly_do': ly_do
                        })

            if has_end_marker:
                in_section_iii = False

        # Ngoài ra quét các trang chi tiết từng phiên để phát hiện mã phản hồi TC
        for page_idx in range(len(doc)):
            page = doc[page_idx]
            ptxt = page.get_text().replace('\xa0', ' ').replace('\xad', '-')
            if 'Mã phản hồi TC:' in ptxt or 'Chưa lên TC' in ptxt or 'Không lên TC' in ptxt:
                phien_blocks = re.split(r'(Phiên\s*#\d+)', ptxt)
                for i in range(1, len(phien_blocks), 2):
                    body = phien_blocks[i+1] if i+1 < len(phien_blocks) else ''
                    body_low = body.lower()
                    if 'chưa lên tc' in body_low or 'không lên tc' in body_low or 'y/c chạy bù' in body_low:
                        m_code = re.search(r'Mã phản hồi TC:\s*([A-Za-z0-9_*-]+)', body)
                        code = m_code.group(1) if m_code else ''
                        m_bs = re.search(r'Biển số\s*[:\n\s]+(\d{2}[A-Z]{1,2}[-\s.]?\d{4,6})', body)
                        bs = re.sub(r'[-\s.]', '', m_bs.group(1)) if m_bs else ''
                        m_dur = re.search(r'Thời gian\s*[:\n]\s*([^\n]+)', body)
                        dur = m_dur.group(1).strip() if m_dur else ''
                        m_km = re.search(r'Quãng đường\s*[:\n\s]+([\d\.]+)\s*km', body, re.IGNORECASE)
                        km = float(m_km.group(1)) if m_km else 0.0
                        m_nd = re.search(r'Tỉ lệ nhận diện\s*[:\n\s]+(\d+(?:\s*\.\s*\d+)?)\s*%', body, re.IGNORECASE)
                        nd = float(re.sub(r'\s+', '', m_nd.group(1))) if m_nd else None
                        m_tr = re.search(r'(\d{1,2}:\d{2}\s*-\s*\d{1,2}:\d{2})', body)
                        time_range = re.sub(r'\s+', '', m_tr.group(1)) if m_tr else ''

                        is_perm = False
                        lydo = 'Chưa lên TC'
                        if code in PERMANENT_ERROR_CODES:
                            is_perm = True
                            lydo = PERMANENT_ERROR_CODES[code]
                        elif 'y/c chạy bù' in body_low or 'chạy bù' in body_low:
                            is_perm = True
                            lydo = PERMANENT_ERROR_CODES['Y/C CHẠY BÙ']

                        eff_code = code or ('103' if (nd is not None and nd < 90.0) else 'Chưa lên TC')
                        norm_dur = re.sub(r'\s+', '', dur)
                        exists = any(
                            e.get('biensoxe') == bs
                            and (not eff_code or e.get('ma_loi') == eff_code)
                            and (
                                (time_range and re.sub(r'\s+', '', str(e.get('phien_time', ''))) == time_range)
                                or (norm_dur and re.sub(r'\s+', '', str(e.get('duration', ''))) == norm_dur)
                                or (not time_range and not norm_dur)
                            )
                            for e in error_list if bs
                        )
                        if not exists and (bs or code):
                            error_list.append({
                                'ma_loi': eff_code,
                                'biensoxe': bs,
                                'duration': dur,
                                'km': km,
                                'nhan_dien_pct': nd,
                                'is_permanent': is_perm,
                                'ly_do': lydo
                            })

        result['error_sessions'] = error_list
        if error_list:
            result['so_phien_loi'] = max(result['so_phien_loi'], len(error_list))
            result['has_permanent_error'] = any(e['is_permanent'] for e in error_list)
            result['has_recoverable_error'] = any(not e['is_permanent'] for e in error_list)
            result['recoverable_cars'] = list(dict.fromkeys(e['biensoxe'] for e in error_list if not e['is_permanent'] and e['biensoxe']))
            result['permanent_reasons'] = list(dict.fromkeys(e['ly_do'] for e in error_list if e['is_permanent']))
        result['total_phiens'] = result['so_phien_hople'] + result['so_phien_loi']

        return result
    except Exception as e:
        return {'success': False, 'error': f'Lỗi phân tích PDF phiên: {str(e)}'}
    finally:
        if doc is not None:
            try:
                doc.close()
            except Exception:
                pass
