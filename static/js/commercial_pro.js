/* ============================================================================
   DAT MANAGER PRO v4.0 COMMERCIAL EDITION — FRONTEND MODULE
   - Dark / Light Theme + White-Label Branding
   - Executive Analytics Dashboard (SVG Charts & Bottlenecks & Alerts)
   - Command Palette (Ctrl+K / Cmd+K) + Global Escape Modal Closer
   - Pagination, Card/Table View Switcher, Filter Persistence & Bulk Actions
   - 1-Click Zalo Reminder & Student Care Timeline CRM
   - Commercial Operations Hub (Branding, Backups, Audit Log, Security)
   ============================================================================ */
(function () {
    'use strict';

    const LS_KEYS = {
        THEME: 'dat_theme',
        VIEW_MODE: 'dat_view_mode',
        PAGE_SIZE: 'dat_page_size',
        ANALYTICS_OPEN: 'dat_analytics_open',
        FILTER_COURSE: 'dat_filter_course',
        FILTER_STATUS: 'dat_filter_status',
        FILTER_SORT: 'dat_filter_sort',
    };

    const state = {
        page: 1,
        pageSize: parseInt(localStorage.getItem(LS_KEYS.PAGE_SIZE) || '50', 10) || 50,
        viewMode: localStorage.getItem(LS_KEYS.VIEW_MODE) || (window.innerWidth < 768 ? 'cards' : 'table'),
        selectedKeys: new Set(),
        lastFullList: [],
        analyticsOpen: localStorage.getItem(LS_KEYS.ANALYTICS_OPEN) === '1',
        analyticsData: null,
        analyticsVersion: -1,
        activeAlertTab: 'almost_done',
        activeHubTab: 'branding',
        activeCareKey: null,
        activeCareData: null,
        cmdResults: [],
        cmdSelectedIdx: 0,
    };

    function getStudentKey(s) {
        return String((s && (s.mahv || s.cccd || s.hoten)) || '').trim();
    }

    function escapeText(v) {
        if (typeof window.escHtml === 'function') return window.escHtml(v);
        return String(v ?? '')
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function notify(msg, ok = true) {
        if (typeof window.showToast === 'function') {
            window.showToast(msg, ok);
        }
    }

    // ------------------------------------------------------------------------
    // 1. DARK MODE & WHITE-LABEL BRANDING
    // ------------------------------------------------------------------------
    function syncDarkModeUI() {
        const isDark = document.documentElement.classList.contains('dark');
        const icon = document.getElementById('theme-toggle-icon');
        const lbl = document.getElementById('theme-toggle-label');
        if (icon) {
            icon.className = isDark ? 'fa-solid fa-sun text-amber-300' : 'fa-solid fa-moon';
        }
        if (lbl) {
            lbl.innerText = isDark ? 'Sáng' : 'Tối';
        }
        const metaTheme = document.querySelector('meta[name="theme-color"]');
        if (metaTheme) {
            metaTheme.setAttribute('content', isDark ? '#0f172a' : '#1e3a8a');
        }
    }

    window.toggleDarkMode = function () {
        const isDark = document.documentElement.classList.toggle('dark');
        localStorage.setItem(LS_KEYS.THEME, isDark ? 'dark' : 'light');
        syncDarkModeUI();
        notify(isDark ? '🌙 Đã chuyển sang Giao diện Tối (Dark Mode)' : '☀️ Đã chuyển sang Giao diện Sáng');
    };

    window.applyAppSettings = function (settings) {
        if (!settings || typeof settings !== 'object') return;
        window.APP_SETTINGS = Object.assign({}, window.APP_SETTINGS || {}, settings);
        const s = window.APP_SETTINGS;
        if (s.brand_accent) {
            document.body.setAttribute('data-accent', s.brand_accent);
        }
        const elName = document.getElementById('brand-app-name');
        if (elName && s.app_name) elName.innerText = s.app_name;

        const elTier = document.getElementById('brand-tier-badge');
        if (elTier && s.license_tier) elTier.innerText = s.license_tier;

        const elSub = document.getElementById('brand-org-subtitle');
        if (elSub) {
            elSub.innerText = `${s.app_tagline || 'Hệ thống quản lý & kiểm tra dữ liệu DAT học viên'} — ${s.org_short_name || s.org_name || ''}`;
        }
        const elPrintOrg = document.getElementById('print-org-name');
        if (elPrintOrg && s.org_name) elPrintOrg.innerText = s.org_name;

        const elFooterOrg = document.getElementById('footer-org-name');
        if (elFooterOrg) elFooterOrg.innerText = s.org_name || s.org_short_name || 'DAT Manager Pro';

        const elFooterMeta = document.getElementById('footer-org-meta');
        if (elFooterMeta) {
            const parts = [];
            if (s.org_code) parts.push(`Mã CSĐT: ${s.org_code}`);
            if (s.org_hotline) parts.push(`Hotline: ${s.org_hotline}`);
            if (s.org_address) parts.push(s.org_address);
            elFooterMeta.innerText = parts.join(' • ');
        }

        if (s.app_name) {
            document.title = `${s.app_name} - ${s.org_short_name || 'Quản Lý Đào Tạo Lái Xe'}`;
        }
    };

    // ------------------------------------------------------------------------
    // 2. EXECUTIVE ANALYTICS DASHBOARD (SVG CHARTS + BOTTLENECKS + ALERTS)
    // ------------------------------------------------------------------------
    window.toggleAnalyticsPanel = function (forceState) {
        const panel = document.getElementById('analytics-panel');
        if (!panel) return;
        state.analyticsOpen = typeof forceState === 'boolean' ? forceState : !state.analyticsOpen;
        localStorage.setItem(LS_KEYS.ANALYTICS_OPEN, state.analyticsOpen ? '1' : '0');
        panel.classList.toggle('hidden', !state.analyticsOpen);
        const btn = document.getElementById('btn-toggle-analytics');
        if (btn) {
            btn.classList.toggle('ring-2', state.analyticsOpen);
            btn.classList.toggle('ring-sky-300', state.analyticsOpen);
        }
        if (state.analyticsOpen) {
            window.loadAnalytics(false);
        }
    };

    window.loadAnalytics = async function (force = false) {
        const body = document.getElementById('analytics-body');
        if (!body) return;
        if (!force && state.analyticsData && state.analyticsVersion === window._lastServerVersion) {
            renderAnalytics(state.analyticsData);
            return;
        }
        try {
            const res = await fetch('/api/analytics');
            if (res.status === 304 && state.analyticsData) {
                renderAnalytics(state.analyticsData);
                return;
            }
            const d = await (window.safeJson ? window.safeJson(res) : res.json());
            if (d && d.analytics) {
                state.analyticsData = d.analytics;
                state.analyticsVersion = d.version ?? window._lastServerVersion;
                renderAnalytics(d.analytics);
            }
        } catch (err) {
            body.innerHTML = `<div class="text-xs text-rose-500 p-4">Không thể tải phân tích: ${escapeText(err.message)}</div>`;
        }
    };

    function buildDonutSvg(pct, strokeColor, label, sublabel) {
        const safePct = Math.max(0, Math.min(100, Number(pct) || 0));
        const r = 34;
        const c = 2 * Math.PI * r;
        const offset = c * (1 - safePct / 100);
        return `
            <div class="flex items-center space-x-3">
                <div class="relative w-20 h-20 shrink-0">
                    <svg viewBox="0 0 88 88" class="w-20 h-20 -rotate-90">
                        <circle cx="44" cy="44" r="${r}" fill="none" stroke="currentColor" stroke-width="8" class="text-slate-200 dark:text-slate-700"></circle>
                        <circle cx="44" cy="44" r="${r}" fill="none" stroke="${strokeColor}" stroke-width="8" stroke-linecap="round"
                            stroke-dasharray="${c.toFixed(1)}" stroke-dashoffset="${offset.toFixed(1)}"></circle>
                    </svg>
                    <div class="absolute inset-0 flex items-center justify-center">
                        <span class="text-sm font-black text-slate-800">${safePct.toFixed(0)}%</span>
                    </div>
                </div>
                <div>
                    <div class="text-xs font-bold text-slate-800">${escapeText(label)}</div>
                    <div class="text-[11px] text-slate-500 mt-0.5">${escapeText(sublabel)}</div>
                </div>
            </div>
        `;
    }

    function renderAnalytics(a) {
        const body = document.getElementById('analytics-body');
        if (!body || !a) return;
        const ov = a.overview || {};
        const courses = a.by_course || [];
        const bn = a.bottlenecks || {};
        const alerts = a.alerts || {};

        const bottleneckItems = [
            { key: 'fail_km', label: 'Thiếu Km đường', count: bn.km || 0, color: 'bg-rose-500' },
            { key: 'fail_km', label: 'Thiếu Tổng giờ', count: bn.gio || 0, color: 'bg-orange-500' },
            { key: 'missing_dem', label: 'Thiếu Giờ ban đêm', count: bn.dem || 0, color: 'bg-amber-500' },
            { key: 'missing_tudong', label: 'Thiếu Giờ xe tự động', count: bn.tudong || 0, color: 'bg-yellow-500' },
            { key: 'fail_day', label: 'Thiếu Ngày đường', count: bn.days || 0, color: 'bg-sky-500' },
            { key: 'totnghiep_fail', label: 'Vướng Hồ sơ / Lý thuyết', count: bn.lythuyet || 0, color: 'bg-purple-500' },
            { key: 'phien_error', label: 'Lỗi phiên vĩnh viễn', count: bn.phien_error || 0, color: 'bg-red-600' },
        ];
        const maxBn = Math.max(1, ...bottleneckItems.map(x => x.count));

        const activeTab = state.activeAlertTab || 'almost_done';
        const alertList = alerts[activeTab] || [];

        body.innerHTML = `
            <div class="grid grid-cols-1 lg:grid-cols-12 gap-4">
                <!-- Cột 1: Tỷ lệ hoàn thành & Điểm nghẽn -->
                <div class="lg:col-span-4 space-y-3">
                    <div class="p-3.5 rounded-2xl bg-slate-50 border border-slate-200 space-y-3">
                        <div class="text-xs font-black uppercase tracking-wider text-slate-500">Tỷ Lệ Hoàn Thành Toàn Hệ Thống</div>
                        <div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-1 gap-3">
                            ${buildDonutSvg(ov.dat_pass_rate, '#10b981', 'Đủ điều kiện DAT', `${ov.dat_passed || 0}/${ov.total || 0} học viên đạt`)}
                            ${buildDonutSvg(ov.totnghiep_pass_rate, '#8b5cf6', 'Đủ ĐK Thi Tốt Nghiệp', `${ov.totnghiep_passed || 0}/${ov.total || 0} học viên đủ ĐK`)}
                        </div>
                        <div class="grid grid-cols-3 gap-2 pt-2 border-t border-slate-200 text-center">
                            <div class="p-2 rounded-xl bg-white border border-slate-200">
                                <div class="text-[10px] text-slate-500 font-semibold">TB Tiến độ</div>
                                <div class="text-sm font-black text-blue-600">${Number(ov.avg_pct || 0).toFixed(1)}%</div>
                            </div>
                            <div class="p-2 rounded-xl bg-white border border-slate-200">
                                <div class="text-[10px] text-slate-500 font-semibold">Tổng Giờ</div>
                                <div class="text-sm font-black text-indigo-600">${Number(ov.total_hours || 0).toFixed(0)}h</div>
                            </div>
                            <div class="p-2 rounded-xl bg-white border border-slate-200">
                                <div class="text-[10px] text-slate-500 font-semibold">Lỗi Phiên</div>
                                <div class="text-sm font-black text-rose-600">${ov.permanent_errors || 0}</div>
                            </div>
                        </div>
                    </div>

                    <div class="p-3.5 rounded-2xl bg-slate-50 border border-slate-200 space-y-2.5">
                        <div class="text-xs font-black uppercase tracking-wider text-slate-500 flex items-center justify-between">
                            <span>Phân Tích Điểm Nghẽn</span>
                            <span class="text-[10px] font-normal normal-case">Bấm để lọc</span>
                        </div>
                        <div class="space-y-2">
                            ${bottleneckItems.map(item => {
                                const w = Math.round((item.count / maxBn) * 100);
                                return `
                                    <button type="button" onclick="window.__commercialFilterStatus('${item.key}')" class="w-full text-left group">
                                        <div class="flex justify-between text-[11px] font-semibold mb-0.5">
                                            <span class="text-slate-700 group-hover:text-blue-600 transition">${item.label}</span>
                                            <span class="font-mono font-bold text-slate-800">${item.count} HV</span>
                                        </div>
                                        <div class="w-full h-2 rounded-full bg-slate-200 overflow-hidden">
                                            <div class="h-full rounded-full ${item.color} transition-all" style="width:${item.count ? Math.max(6, w) : 0}%"></div>
                                        </div>
                                    </button>
                                `;
                            }).join('')}
                        </div>
                    </div>
                </div>

                <!-- Cột 2: Tiến độ theo Khóa học -->
                <div class="lg:col-span-4 p-3.5 rounded-2xl bg-slate-50 border border-slate-200 flex flex-col">
                    <div class="text-xs font-black uppercase tracking-wider text-slate-500 mb-2.5 flex items-center justify-between">
                        <span>Tiến Độ Theo Khóa Học (${courses.length})</span>
                        <span class="text-[10px] font-normal normal-case">Bấm tên khóa để lọc</span>
                    </div>
                    <div class="space-y-2.5 overflow-y-auto max-h-[370px] pr-1">
                        ${courses.length === 0 ? '<p class="text-xs text-slate-400 italic py-6 text-center">Chưa có dữ liệu khóa học</p>' : courses.map(c => `
                            <button type="button" onclick="window.__commercialFilterCourse('${escapeText(c.khoa)}')" class="w-full text-left p-2.5 rounded-xl bg-white border border-slate-200 hover:border-blue-400 transition">
                                <div class="flex items-center justify-between text-xs font-bold">
                                    <span class="text-slate-800 truncate">${escapeText(c.khoa)}</span>
                                    <span class="font-mono text-[11px] ${c.pass_rate >= 80 ? 'text-emerald-600' : 'text-blue-600'}">${c.dat_passed}/${c.total} Đạt (${c.pass_rate}%)</span>
                                </div>
                                <div class="w-full h-2 rounded-full bg-slate-200 overflow-hidden mt-1.5 flex">
                                    <div class="bg-emerald-500 h-full" style="width:${c.pass_rate}%"></div>
                                </div>
                                <div class="flex items-center justify-between text-[10px] text-slate-500 mt-1.5">
                                    <span>TB: ${c.avg_km} km (${c.avg_pct}%)</span>
                                    <span>ĐK TN: ${c.totnghiep_passed}/${c.total}${c.permanent_errors ? ` • <b class="text-rose-600">${c.permanent_errors} lỗi phiên</b>` : ''}</span>
                                </div>
                            </button>
                        `).join('')}
                    </div>
                </div>

                <!-- Cột 3: Cảnh báo Ưu tiên & Nhắc Zalo nhanh -->
                <div class="lg:col-span-4 p-3.5 rounded-2xl bg-slate-50 border border-slate-200 flex flex-col">
                    <div class="text-xs font-black uppercase tracking-wider text-slate-500 mb-2">Cảnh Báo & Hành Động Nhanh</div>
                    <div class="flex items-center gap-1.5 mb-2.5 flex-wrap">
                        <button type="button" onclick="window.__switchAlertTab('almost_done')" class="px-2.5 py-1 rounded-lg text-[11px] font-bold border transition ${activeTab === 'almost_done' ? 'bg-amber-500 text-white border-amber-500' : 'bg-white text-slate-600 border-slate-200'}">
                            Sắp về đích (${(alerts.almost_done || []).length})
                        </button>
                        <button type="button" onclick="window.__switchAlertTab('dat_pass_but_tn_fail')" class="px-2.5 py-1 rounded-lg text-[11px] font-bold border transition ${activeTab === 'dat_pass_but_tn_fail' ? 'bg-purple-600 text-white border-purple-600' : 'bg-white text-slate-600 border-slate-200'}">
                            Vướng TN (${(alerts.dat_pass_but_tn_fail || []).length})
                        </button>
                        <button type="button" onclick="window.__switchAlertTab('permanent_error_list')" class="px-2.5 py-1 rounded-lg text-[11px] font-bold border transition ${activeTab === 'permanent_error_list' ? 'bg-rose-600 text-white border-rose-600' : 'bg-white text-slate-600 border-slate-200'}">
                            Lỗi Phiên (${(alerts.permanent_error_list || []).length})
                        </button>
                    </div>
                    <div class="space-y-2 overflow-y-auto max-h-[330px] pr-1">
                        ${alertList.length === 0 ? '<p class="text-xs text-slate-400 italic py-8 text-center">Không có học viên nào trong nhóm cảnh báo này 🎉</p>' : alertList.map(item => `
                            <div class="p-2.5 rounded-xl bg-white border border-slate-200 flex items-center justify-between gap-2">
                                <div class="min-w-0">
                                    <div class="text-xs font-bold text-slate-800 truncate">${escapeText(item.hoten)} <span class="text-[10px] font-mono text-slate-400">${escapeText(item.khoa)}</span></div>
                                    <div class="text-[10px] text-rose-600 truncate mt-0.5">${escapeText(item.missing_summary)}</div>
                                </div>
                                <button type="button" onclick="openCareModal('${escapeText(item.key)}')" class="shrink-0 px-2.5 py-1 rounded-lg bg-emerald-50 hover:bg-emerald-100 text-emerald-700 border border-emerald-200 text-[11px] font-bold transition" title="Mở nhắc Zalo & Nhật ký chăm sóc">
                                    <i class="fa-solid fa-comments mr-1"></i>Nhắc
                                </button>
                            </div>
                        `).join('')}
                    </div>
                </div>
            </div>
        `;
    }

    window.__switchAlertTab = function (tab) {
        state.activeAlertTab = tab;
        if (state.analyticsData) renderAnalytics(state.analyticsData);
    };

    window.__commercialFilterCourse = function (khoa) {
        const cf = document.getElementById('course-filter');
        if (cf) {
            cf.value = khoa;
            localStorage.setItem(LS_KEYS.FILTER_COURSE, khoa);
        }
        state.page = 1;
        if (typeof window.loadStudents === 'function') window.loadStudents();
        document.getElementById('student-tbody')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    };

    window.__commercialFilterStatus = function (st) {
        const sf = document.getElementById('status-filter');
        if (sf) {
            if (!Array.from(sf.options).some(o => o.value === st)) {
                const opt = document.createElement('option');
                opt.value = st;
                opt.text = `Lọc nhanh: ${st}`;
                sf.appendChild(opt);
            }
            sf.value = st;
            localStorage.setItem(LS_KEYS.FILTER_STATUS, st);
        }
        state.page = 1;
        if (typeof window.loadStudents === 'function') window.loadStudents();
        document.getElementById('student-tbody')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    };

    // ------------------------------------------------------------------------
    // 3. PAGINATION, VIEW MODE (TABLE / CARDS) & BULK ACTIONS
    // ------------------------------------------------------------------------
    window.setStudentViewMode = function (mode) {
        state.viewMode = mode === 'cards' ? 'cards' : 'table';
        localStorage.setItem(LS_KEYS.VIEW_MODE, state.viewMode);
        syncViewModeButtons();
        if (typeof window.renderTable === 'function') {
            window.renderTable(state.lastFullList || window.currentStudents || []);
        }
    };

    function syncViewModeButtons() {
        const btnTbl = document.getElementById('btn-view-table');
        const btnCard = document.getElementById('btn-view-cards');
        if (btnTbl) {
            btnTbl.classList.toggle('bg-blue-600', state.viewMode === 'table');
            btnTbl.classList.toggle('text-white', state.viewMode === 'table');
            btnTbl.classList.toggle('text-slate-600', state.viewMode !== 'table');
        }
        if (btnCard) {
            btnCard.classList.toggle('bg-blue-600', state.viewMode === 'cards');
            btnCard.classList.toggle('text-white', state.viewMode === 'cards');
            btnCard.classList.toggle('text-slate-600', state.viewMode !== 'cards');
        }
    }

    window.changePageSize = function (newSize) {
        state.pageSize = newSize === 'all' ? 999999 : (parseInt(newSize, 10) || 50);
        localStorage.setItem(LS_KEYS.PAGE_SIZE, String(state.pageSize));
        state.page = 1;
        if (typeof window.renderTable === 'function') {
            window.renderTable(state.lastFullList || window.currentStudents || []);
        }
    };

    window.goToStudentPage = function (p) {
        const total = (state.lastFullList || []).length;
        const maxPage = Math.max(1, Math.ceil(total / state.pageSize));
        state.page = Math.max(1, Math.min(maxPage, p));
        if (typeof window.renderTable === 'function') {
            window.renderTable(state.lastFullList || []);
        }
        document.getElementById('student-table-wrap')?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    };

    function renderPaginationBar(totalCount) {
        const bar = document.getElementById('table-pagination-bar');
        if (!bar) return;
        if (totalCount === 0) {
            bar.classList.add('hidden');
            return;
        }
        bar.classList.remove('hidden');
        const totalPages = Math.max(1, Math.ceil(totalCount / state.pageSize));
        if (state.page > totalPages) state.page = totalPages;
        const startIdx = (state.page - 1) * state.pageSize + 1;
        const endIdx = Math.min(totalCount, state.page * state.pageSize);
        const selVal = state.pageSize >= 999999 ? 'all' : String(state.pageSize);

        bar.innerHTML = `
            <div class="text-xs text-slate-500 flex items-center gap-2 flex-wrap">
                <span>Hiển thị <b class="text-slate-800">${startIdx}-${endIdx}</b> trên <b class="text-slate-800">${totalCount}</b> học viên</span>
                <select onchange="changePageSize(this.value)" class="px-2 py-1 rounded-lg border border-slate-300 bg-white text-xs font-semibold">
                    <option value="25" ${selVal === '25' ? 'selected' : ''}>25 / trang</option>
                    <option value="50" ${selVal === '50' ? 'selected' : ''}>50 / trang</option>
                    <option value="100" ${selVal === '100' ? 'selected' : ''}>100 / trang</option>
                    <option value="all" ${selVal === 'all' ? 'selected' : ''}>Tất cả</option>
                </select>
            </div>
            <div class="flex items-center gap-1.5">
                <button type="button" onclick="goToStudentPage(${state.page - 1})" ${state.page <= 1 ? 'disabled' : ''} class="px-2.5 py-1 rounded-lg border border-slate-300 bg-white text-xs font-bold disabled:opacity-40 hover:bg-slate-100 transition">
                    <i class="fa-solid fa-chevron-left"></i>
                </button>
                <span class="text-xs font-bold text-slate-700 px-2">Trang ${state.page} / ${totalPages}</span>
                <button type="button" onclick="goToStudentPage(${state.page + 1})" ${state.page >= totalPages ? 'disabled' : ''} class="px-2.5 py-1 rounded-lg border border-slate-300 bg-white text-xs font-bold disabled:opacity-40 hover:bg-slate-100 transition">
                    <i class="fa-solid fa-chevron-right"></i>
                </button>
            </div>
        `;
    }

    function updateBulkBar() {
        const bar = document.getElementById('bulk-action-bar');
        const cntEl = document.getElementById('bulk-selected-count');
        const n = state.selectedKeys.size;
        if (cntEl) cntEl.innerText = String(n);
        if (bar) {
            if (n > 0) {
                bar.classList.remove('bulk-hidden');
                bar.classList.add('bulk-visible');
            } else {
                bar.classList.add('bulk-hidden');
                bar.classList.remove('bulk-visible');
            }
        }
        const selectAll = document.getElementById('bulk-select-all');
        if (selectAll) {
            const cbs = Array.from(document.querySelectorAll('.student-row-cb'));
            selectAll.checked = cbs.length > 0 && cbs.every(cb => cb.checked);
        }
    }

    window.toggleSelectStudent = function (key, checked) {
        const k = String(key || '').trim();
        if (!k) return;
        if (checked) state.selectedKeys.add(k);
        else state.selectedKeys.delete(k);
        updateBulkBar();
    };

    window.toggleSelectAllVisible = function (checked) {
        document.querySelectorAll('.student-row-cb').forEach(cb => {
            cb.checked = !!checked;
            const k = cb.getAttribute('data-key');
            if (k) {
                if (checked) state.selectedKeys.add(k);
                else state.selectedKeys.delete(k);
            }
        });
        updateBulkBar();
    };

    window.clearBulkSelection = function () {
        state.selectedKeys.clear();
        document.querySelectorAll('.student-row-cb').forEach(cb => { cb.checked = false; });
        const sa = document.getElementById('bulk-select-all');
        if (sa) sa.checked = false;
        updateBulkBar();
    };

    window.exportFilteredExcel = function (onlySelected = false) {
        const kw = document.getElementById('table-search')?.value || '';
        const cf = document.getElementById('course-filter')?.value || 'all';
        const sf = document.getElementById('status-filter')?.value || 'all';
        const sort = document.getElementById('sort-filter')?.value || 'updated';
        const params = new URLSearchParams({
            search: kw,
            course: cf,
            status: sf,
            sort: sort,
        });
        if (onlySelected && state.selectedKeys.size > 0) {
            params.set('keys', Array.from(state.selectedKeys).join(','));
        }
        window.location.href = `/api/export_excel?${params.toString()}`;
        notify('📊 Đang tạo và tải xuống file Excel chuẩn Sở GTVT...');
    };

    window.bulkQuerySelected = async function (cmdType) {
        const keys = Array.from(state.selectedKeys);
        if (keys.length === 0) return;
        if (!confirm(`Chạy lệnh /${cmdType} hàng loạt cho ${keys.length} học viên đã chọn?`)) return;
        notify(`⏳ Đang gửi ${keys.length} yêu cầu /${cmdType}...`);
        try {
            const res = await fetch('/api/query_batch', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ queries: keys, type: cmdType, async: true })
            });
            const d = await (window.safeJson ? window.safeJson(res) : res.json());
            if (d.async && d.job_id && typeof window.pollBackgroundJob === 'function') {
                const jobRes = await window.pollBackgroundJob(d.job_id, (j) => {
                    if (j && j.message) notify(`⏳ ${j.message} (${j.done || 0}/${j.total || keys.length})`);
                });
                notify(`✅ Hoàn tất /${cmdType}: ${jobRes.message || 'Đã cập nhật'}`);
            } else {
                notify(`✅ Đã hoàn tất tra cứu /${cmdType} cho ${keys.length} học viên!`);
            }
            if (typeof window.loadStudents === 'function') window.loadStudents();
            if (typeof window.loadStats === 'function') window.loadStats();
        } catch (err) {
            notify(`Lỗi tra cứu hàng loạt: ${err.message}`, false);
        }
    };

    window.bulkCopyZaloReminders = async function () {
        const keys = Array.from(state.selectedKeys);
        if (keys.length === 0) return;
        const list = (state.lastFullList || []).filter(s => keys.includes(getStudentKey(s)));
        const lines = list.map((s, i) => {
            const km = Number(s.quangduong || 0).toFixed(1);
            const tKm = Number(s.target_km || 810).toFixed(0);
            const gio = Number(s.thoigian || 0).toFixed(1);
            const tGio = Number(s.target_gio || 20).toFixed(0);
            const dem = Number(s.thoigian_dem || 0).toFixed(1);
            const tDem = Number(s.target_dem || 3).toFixed(1);
            return `${i + 1}. ${s.hoten} (${s.khoa || ''} - ${s.hang || ''}): ${km}/${tKm}km, ${gio}/${tGio}h, Đêm ${dem}/${tDem}h -> ${s.ketqua || 'Chưa Đạt'}`;
        });
        try {
            await navigator.clipboard.writeText(lines.join('\n'));
            notify(`📋 Đã sao chép tóm tắt ${lines.length} học viên vào Clipboard!`);
        } catch (_) {
            notify('Không thể tự động copy, vui lòng cấp quyền Clipboard.', false);
        }
    };

    function renderStudentCards(sliceList, fullList) {
        const container = document.getElementById('student-cards-container');
        if (!container) return;
        container.innerHTML = sliceList.map(s => {
            const key = getStudentKey(s);
            const safeKey = escapeText(key);
            const checked = state.selectedKeys.has(key) ? 'checked' : '';
            const fullIdx = fullList.indexOf(s);
            const km = Number(s.quangduong || 0).toFixed(1);
            const tKm = Number(s.target_km || 810).toFixed(0);
            const gio = Number(s.thoigian || 0).toFixed(2);
            const tGio = Number(s.target_gio || 20).toFixed(0);
            const dem = Number(s.thoigian_dem || 0).toFixed(2);
            const tDem = Number(s.target_dem || 3).toFixed(1);
            const pct = Math.min(100, Math.round(Number(s.overall_pct || 0)));
            const isDat = s.ketqua === 'Đạt';
            const isTn = s.dieukien_totnghiep === 'Đạt';

            return `
                <div class="student-card bg-white rounded-2xl border border-slate-200 p-4 shadow-xs space-y-3">
                    <div class="flex items-start justify-between gap-2">
                        <div class="flex items-start gap-2.5 min-w-0">
                            <input type="checkbox" data-key="${safeKey}" ${checked} onchange="toggleSelectStudent('${safeKey}', this.checked)" class="student-row-cb mt-1 w-4 h-4 rounded text-blue-600 cursor-pointer">
                            <div class="min-w-0">
                                <div class="font-bold text-sm text-slate-900 truncate cursor-pointer hover:text-blue-600" onclick="openDetailModal(${fullIdx})">${escapeText(s.hoten || '')}</div>
                                <div class="text-[11px] text-slate-500 font-mono truncate">${escapeText(s.mahv || s.cccd || '')} • ${escapeText(s.khoa || '')} (${escapeText(s.hang || '')})</div>
                            </div>
                        </div>
                        <span class="shrink-0 px-2 py-0.5 rounded-full text-[10px] font-bold ${isDat ? 'badge-pass' : 'badge-fail'}">${isDat ? 'Đạt DAT' : 'Chưa Đạt'}</span>
                    </div>

                    <div>
                        <div class="flex justify-between text-[11px] font-semibold mb-1">
                            <span class="text-slate-600">Tiến độ tổng thể</span>
                            <span class="font-mono font-bold text-blue-600">${pct}%</span>
                        </div>
                        <div class="w-full h-2 rounded-full bg-slate-100 overflow-hidden">
                            <div class="h-full rounded-full ${isDat ? 'bg-emerald-500' : 'bg-blue-600'}" style="width:${pct}%"></div>
                        </div>
                    </div>

                    <div class="grid grid-cols-3 gap-2 text-center text-[11px]">
                        <div class="p-2 rounded-xl bg-slate-50 border border-slate-200">
                            <div class="text-slate-400 text-[10px]">Quãng đường</div>
                            <div class="font-bold ${s.quangduong_dat ? 'text-emerald-600' : 'text-rose-600'}">${km}/${tKm}</div>
                        </div>
                        <div class="p-2 rounded-xl bg-slate-50 border border-slate-200">
                            <div class="text-slate-400 text-[10px]">Tổng giờ</div>
                            <div class="font-bold ${s.thoigian_dat ? 'text-emerald-600' : 'text-rose-600'}">${gio}/${tGio}h</div>
                        </div>
                        <div class="p-2 rounded-xl bg-slate-50 border border-slate-200">
                            <div class="text-slate-400 text-[10px]">Đêm / TN</div>
                            <div class="font-bold ${isTn ? 'text-purple-600' : 'text-amber-600'}">${dem}/${tDem}h • ${isTn ? 'Đủ TN' : 'Chưa'}</div>
                        </div>
                    </div>

                    <div class="flex items-center justify-between pt-2 border-t border-slate-100 gap-1.5">
                        <button type="button" onclick="openCareModal('${safeKey}')" class="flex-1 py-1.5 px-2.5 rounded-xl bg-emerald-50 hover:bg-emerald-100 text-emerald-700 border border-emerald-200 text-xs font-bold transition">
                            <i class="fa-solid fa-comments mr-1"></i>Nhắc Zalo / CS
                        </button>
                        <button type="button" onclick="reQueryStudent('${safeKey}', 'dat')" class="py-1.5 px-2.5 rounded-xl bg-blue-50 hover:bg-blue-100 text-blue-700 border border-blue-200 text-xs font-bold transition" title="Tra cứu /dat">
                            <i class="fa-solid fa-arrows-rotate"></i>
                        </button>
                        <button type="button" onclick="openDetailModal(${fullIdx})" class="py-1.5 px-2.5 rounded-xl bg-slate-100 hover:bg-slate-200 text-slate-700 text-xs font-bold transition" title="Chi tiết">
                            <i class="fa-solid fa-eye"></i>
                        </button>
                    </div>
                </div>
            `;
        }).join('');
    }

    function hookRenderPipeline() {
        const origRenderTable = window.renderTable;
        if (typeof origRenderTable === 'function' && !origRenderTable.__commercialWrapped) {
            const wrapped = function (list) {
                const fullList = Array.isArray(list) ? list : (window.currentStudents || []);
                state.lastFullList = fullList;

                const tableWrap = document.getElementById('student-table-wrap');
                const cardsWrap = document.getElementById('student-cards-container');
                const emptyState = document.getElementById('empty-state');
                const skel = document.getElementById('table-skeleton');
                if (skel) skel.classList.add('hidden');

                renderPaginationBar(fullList.length);

                const totalPages = Math.max(1, Math.ceil(fullList.length / state.pageSize));
                if (state.page > totalPages) state.page = totalPages;
                const start = (state.page - 1) * state.pageSize;
                const sliced = fullList.slice(start, start + state.pageSize);

                if (state.viewMode === 'cards' && cardsWrap && tableWrap) {
                    tableWrap.classList.add('hidden');
                    if (fullList.length === 0) {
                        cardsWrap.classList.add('hidden');
                        if (emptyState) emptyState.classList.remove('hidden');
                    } else {
                        if (emptyState) emptyState.classList.add('hidden');
                        cardsWrap.classList.remove('hidden');
                        renderStudentCards(sliced, fullList);
                    }
                } else {
                    if (tableWrap) tableWrap.classList.remove('hidden');
                    if (cardsWrap) cardsWrap.classList.add('hidden');
                    origRenderTable.call(this, sliced);
                    document.querySelectorAll('.student-row-cb').forEach(cb => {
                        const k = cb.getAttribute('data-key');
                        if (k && state.selectedKeys.has(k)) cb.checked = true;
                    });
                }
                syncViewModeButtons();
                updateBulkBar();
                if (state.analyticsOpen) {
                    window.loadAnalytics(false);
                }
            };
            wrapped.__commercialWrapped = true;
            window.renderTable = wrapped;
        }

        const origLoadStudents = window.loadStudents;
        if (typeof origLoadStudents === 'function' && !origLoadStudents.__commercialWrapped) {
            const wrappedLoad = async function () {
                const skel = document.getElementById('table-skeleton');
                if (skel && (!window.currentStudents || window.currentStudents.length === 0)) {
                    skel.classList.remove('hidden');
                }
                try {
                    return await origLoadStudents.apply(this, arguments);
                } finally {
                    if (skel) skel.classList.add('hidden');
                }
            };
            wrappedLoad.__commercialWrapped = true;
            window.loadStudents = wrappedLoad;
        }
    }

    // ------------------------------------------------------------------------
    // 4. COMMAND PALETTE (Ctrl+K / Cmd+K) & GLOBAL ESCAPE MODAL CLOSER
    // ------------------------------------------------------------------------
    const QUICK_COMMANDS = [
        { id: 'cmd_analytics', icon: 'fa-chart-pie text-indigo-500', title: 'Mở / Đóng Bảng Phân Tích Chuyên Sâu', sub: 'Xem biểu đồ tiến độ & điểm nghẽn', run: () => window.toggleAnalyticsPanel() },
        { id: 'cmd_dark', icon: 'fa-circle-half-stroke text-amber-500', title: 'Đổi Giao Diện Sáng / Tối (Dark Mode)', sub: 'Chuyển đổi theme hiển thị', run: () => window.toggleDarkMode() },
        { id: 'cmd_hub_brand', icon: 'fa-sliders text-blue-500', title: 'Trung Tâm Cài Đặt Thương Hiệu (White-Label)', sub: 'Tên trung tâm, màu sắc, mẫu tin Zalo', run: () => window.openCommercialHub('branding') },
        { id: 'cmd_hub_backup', icon: 'fa-clock-rotate-left text-emerald-500', title: 'Quản Lý Sao Lưu Theo Ngày & Khôi Phục', sub: 'Tải bundle hoặc khôi phục bản backup tự động', run: () => window.openCommercialHub('backups') },
        { id: 'cmd_hub_audit', icon: 'fa-shield-halved text-purple-500', title: 'Nhật Ký Hoạt Động Hệ Thống (Audit Log)', sub: 'Theo dõi lịch sử thao tác người dùng', run: () => window.openCommercialHub('audit') },
        { id: 'cmd_excel', icon: 'fa-file-excel text-emerald-600', title: 'Xuất Báo Cáo Excel Theo Bộ Lọc Hiện Tại', sub: 'Tải file .xlsx chuẩn Sở GTVT', run: () => window.exportFilteredExcel(false) },
        { id: 'cmd_sync_course', icon: 'fa-arrows-rotate text-amber-600', title: 'Cập Nhật Khóa Học (/capnhatkhoa)', sub: 'Đồng bộ khóa mới nhất từ trường', run: () => window.openSyncCourseModal && window.openSyncCourseModal() },
        { id: 'cmd_daykhoa', icon: 'fa-car-side text-sky-600', title: 'Đẩy Khóa Xuống Xe (/daykhoa)', sub: 'Tự động trích xe từ PDF lý thuyết', run: () => window.openDayKhoaModal && window.openDayKhoaModal() },
    ];

    window.openCommandPalette = function () {
        const modal = document.getElementById('command-palette-modal');
        const inp = document.getElementById('cmd-palette-input');
        if (!modal || !inp) return;
        modal.classList.remove('hidden');
        inp.value = '';
        state.cmdSelectedIdx = 0;
        renderCommandResults('');
        setTimeout(() => inp.focus(), 30);
    };

    function renderCommandResults(q) {
        const box = document.getElementById('cmd-palette-results');
        if (!box) return;
        const kw = String(q || '').trim().toLowerCase();
        const items = [];

        QUICK_COMMANDS.forEach(c => {
            if (!kw || c.title.toLowerCase().includes(kw) || c.sub.toLowerCase().includes(kw)) {
                items.push({ kind: 'command', ...c });
            }
        });

        const students = window.currentStudents || [];
        if (kw.length >= 1) {
            let matched = 0;
            for (let i = 0; i < students.length && matched < 8; i++) {
                const s = students[i];
                const hay = `${s.hoten || ''} ${s.mahv || ''} ${s.cccd || ''} ${s.khoa || ''}`.toLowerCase();
                if (hay.includes(kw)) {
                    matched++;
                    const k = getStudentKey(s);
                    items.push({
                        kind: 'student',
                        icon: 'fa-user-graduate text-blue-600',
                        title: `${s.hoten || ''} (${s.khoa || ''})`,
                        sub: `${s.mahv || s.cccd || ''} • ${(s.quangduong || 0).toFixed(1)}/${(s.target_km || 810).toFixed(0)} km • ${s.ketqua || 'Chưa Đạt'}`,
                        run: () => window.openCareModal(k),
                    });
                }
            }
        }

        state.cmdResults = items;
        if (state.cmdSelectedIdx >= items.length) state.cmdSelectedIdx = 0;
        if (items.length === 0) {
            box.innerHTML = `<div class="py-8 text-center text-xs text-slate-400">Không tìm thấy lệnh hoặc học viên phù hợp.</div>`;
            return;
        }
        box.innerHTML = items.map((it, idx) => `
            <button type="button" onclick="window.__runCmdIdx(${idx})" class="w-full text-left px-3.5 py-2.5 rounded-xl flex items-center gap-3 transition ${idx === state.cmdSelectedIdx ? 'bg-blue-50 border border-blue-200' : 'hover:bg-slate-50 border border-transparent'}">
                <div class="w-8 h-8 rounded-xl bg-slate-100 flex items-center justify-center shrink-0">
                    <i class="fa-solid ${it.icon} text-sm"></i>
                </div>
                <div class="min-w-0 flex-1">
                    <div class="text-xs font-bold text-slate-800 truncate">${escapeText(it.title)}</div>
                    <div class="text-[11px] text-slate-500 truncate">${escapeText(it.sub)}</div>
                </div>
                <span class="text-[10px] font-mono text-slate-400 uppercase">${it.kind === 'student' ? 'CRM' : 'Lệnh'}</span>
            </button>
        `).join('');
    }

    window.__runCmdIdx = function (idx) {
        const item = state.cmdResults[idx];
        if (!item) return;
        document.getElementById('command-palette-modal')?.classList.add('hidden');
        if (typeof item.run === 'function') item.run();
    };

    function closeTopmostOpenModal() {
        const modals = Array.from(document.querySelectorAll('.fixed.inset-0[id$="-modal"]:not(.hidden)'));
        const closeable = modals.filter(m => m.id !== 'pin-auth-modal');
        if (closeable.length === 0) return false;
        const top = closeable[closeable.length - 1];
        if (typeof window.closeModal === 'function') {
            window.closeModal(top.id);
        } else {
            top.classList.add('hidden');
        }
        return true;
    }

    // ------------------------------------------------------------------------
    // 5. STUDENT CARE CRM & 1-CLICK ZALO REMINDER
    // ------------------------------------------------------------------------
    const QUICK_TAGS = ['Ưu tiên thi', 'Cần chạy đêm', 'Chờ giấy tờ', 'Xe tự động', 'Đã hẹn lịch'];

    window.openCareModal = async function (studentKey) {
        const modal = document.getElementById('care-modal');
        if (!modal) return;
        state.activeCareKey = studentKey;
        modal.classList.remove('hidden');
        const bodyEl = document.getElementById('care-modal-body');
        if (bodyEl) {
            bodyEl.innerHTML = '<div class="py-10 text-center text-xs text-slate-400"><i class="fa-solid fa-spinner fa-spin mr-1.5"></i>Đang tải hồ sơ chăm sóc...</div>';
        }
        try {
            const res = await fetch(`/api/student/${encodeURIComponent(studentKey)}/care`);
            const d = await (window.safeJson ? window.safeJson(res) : res.json());
            if (d.care) {
                state.activeCareData = d.care;
                renderCareModal(d.care);
            }
        } catch (err) {
            if (bodyEl) bodyEl.innerHTML = `<div class="p-4 text-xs text-rose-500">Lỗi tải dữ liệu: ${escapeText(err.message)}</div>`;
        }
    };

    function renderCareModal(care) {
        const titleEl = document.getElementById('care-modal-title');
        const subEl = document.getElementById('care-modal-sub');
        const bodyEl = document.getElementById('care-modal-body');
        if (titleEl) titleEl.innerText = care.hoten || 'Chăm Sóc Học Viên';
        if (subEl) subEl.innerText = `${care.mahv || care.cccd || ''} • Khóa ${care.khoa || '-'} • Hạng ${care.hang || '-'}`;
        if (!bodyEl) return;

        const tags = Array.isArray(care.tags) ? care.tags : [];
        const logs = Array.isArray(care.care_logs) ? care.care_logs : [];
        const remText = (care.reminder && care.reminder.text) || '';
        const logIcons = {
            call: 'fa-phone text-blue-600 bg-blue-50',
            zalo: 'fa-comments text-emerald-600 bg-emerald-50',
            schedule: 'fa-calendar-check text-purple-600 bg-purple-50',
            note: 'fa-note-sticky text-amber-600 bg-amber-50',
        };

        bodyEl.innerHTML = `
            <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
                <!-- Trái: SĐT, Nhãn, Nhắn Zalo 1 chạm -->
                <div class="space-y-3">
                    <div class="p-3 rounded-2xl bg-slate-50 border border-slate-200 space-y-2">
                        <label class="block text-[11px] font-bold text-slate-600 uppercase">Số Điện Thoại / Zalo Học Viên</label>
                        <div class="flex items-center gap-2">
                            <input type="tel" id="care-phone-input" value="${escapeText(care.phone || '')}" placeholder="VD: 0912345678"
                                class="flex-1 px-3 py-1.5 rounded-xl border border-slate-300 text-xs font-mono">
                            <button type="button" onclick="saveCareProfile()" class="px-3 py-1.5 rounded-xl bg-blue-600 hover:bg-blue-700 text-white text-xs font-bold transition">Lưu SĐT</button>
                        </div>
                        <div class="pt-1">
                            <div class="text-[11px] font-bold text-slate-600 mb-1.5">Nhãn phân loại nhanh (Tags)</div>
                            <div class="flex flex-wrap gap-1.5">
                                ${QUICK_TAGS.map(t => {
                                    const active = tags.includes(t);
                                    return `<button type="button" onclick="toggleCareTag('${escapeText(t)}')" class="px-2 py-0.5 rounded-full text-[11px] font-semibold border transition ${active ? 'bg-indigo-600 text-white border-indigo-600' : 'bg-white text-slate-600 border-slate-300 hover:border-indigo-400'}">${escapeText(t)}</button>`;
                                }).join('')}
                            </div>
                        </div>
                    </div>

                    <div class="p-3 rounded-2xl bg-emerald-50/70 border border-emerald-200 space-y-2">
                        <div class="flex items-center justify-between">
                            <span class="text-xs font-bold text-emerald-900"><i class="fa-solid fa-paper-plane mr-1.5"></i>Tin Nhắn Nhắc Tiến Độ (Tự Động)</span>
                        </div>
                        <textarea id="care-zalo-text" rows="6" class="w-full px-3 py-2 rounded-xl border border-emerald-200 bg-white text-xs leading-relaxed">${escapeText(remText)}</textarea>
                        <div class="flex items-center gap-2">
                            <button type="button" onclick="copyZaloReminder()" class="flex-1 py-2 px-3 rounded-xl bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-bold transition">
                                <i class="fa-regular fa-copy mr-1"></i>Sao Chép Tin Zalo
                            </button>
                            <button type="button" onclick="openZaloLink()" class="py-2 px-3 rounded-xl bg-blue-600 hover:bg-blue-700 text-white text-xs font-bold transition">
                                <i class="fa-solid fa-arrow-up-right-from-square mr-1"></i>Mở Zalo
                            </button>
                        </div>
                    </div>
                </div>

                <!-- Phải: Ghi chú chính & Timeline Nhật Ký Chăm Sóc -->
                <div class="space-y-3 flex flex-col">
                    <div class="p-3 rounded-2xl bg-slate-50 border border-slate-200 space-y-2">
                        <label class="block text-[11px] font-bold text-slate-600 uppercase">Ghi Chú Giáo Viên (Hiện trên bảng)</label>
                        <div class="flex gap-2">
                            <input type="text" id="care-note-input" value="${escapeText(care.note || '')}" placeholder="VD: Hẹn thứ 7 chạy đêm..."
                                class="flex-1 px-3 py-1.5 rounded-xl border border-slate-300 text-xs">
                            <button type="button" onclick="saveCareProfile()" class="px-3 py-1.5 rounded-xl bg-slate-700 hover:bg-slate-800 text-white text-xs font-bold transition">Lưu</button>
                        </div>
                    </div>

                    <div class="p-3 rounded-2xl bg-slate-50 border border-slate-200 space-y-2 flex-1 flex flex-col">
                        <label class="block text-[11px] font-bold text-slate-600 uppercase">Thêm Nhật Ký Chăm Sóc</label>
                        <div class="flex gap-1.5">
                            <select id="care-log-type" class="px-2 py-1.5 rounded-xl border border-slate-300 text-xs font-semibold">
                                <option value="zalo">💬 Nhắn Zalo</option>
                                <option value="call">📞 Gọi điện</option>
                                <option value="schedule">📅 Hẹn lịch</option>
                                <option value="note">📝 Ghi chú</option>
                            </select>
                            <input type="text" id="care-log-content" placeholder="Nội dung trao đổi / lịch hẹn..."
                                onkeydown="if(event.key==='Enter') saveCareLogEntry()"
                                class="flex-1 px-3 py-1.5 rounded-xl border border-slate-300 text-xs">
                            <button type="button" onclick="saveCareLogEntry()" class="px-3 py-1.5 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-bold transition">Thêm</button>
                        </div>
                        <div class="space-y-2 overflow-y-auto max-h-[220px] pt-1 pr-1">
                            ${logs.length === 0 ? '<p class="text-xs text-slate-400 italic text-center py-6">Chưa có lịch sử chăm sóc học viên này.</p>' : logs.map(lg => `
                                <div class="p-2.5 rounded-xl bg-white border border-slate-200 flex items-start justify-between gap-2">
                                    <div class="flex items-start gap-2 min-w-0">
                                        <span class="w-7 h-7 rounded-lg flex items-center justify-center shrink-0 ${logIcons[lg.type] || logIcons.note}">
                                            <i class="fa-solid ${lg.type === 'call' ? 'fa-phone' : lg.type === 'zalo' ? 'fa-comments' : lg.type === 'schedule' ? 'fa-calendar-check' : 'fa-note-sticky'} text-xs"></i>
                                        </span>
                                        <div class="min-w-0">
                                            <div class="text-xs text-slate-800 break-words">${escapeText(lg.content)}</div>
                                            <div class="text-[10px] text-slate-400 font-mono mt-0.5">${escapeText(lg.time)}</div>
                                        </div>
                                    </div>
                                    <button type="button" onclick="deleteCareLog('${escapeText(lg.id)}')" class="text-slate-300 hover:text-rose-500 text-xs p-1" title="Xóa dòng này"><i class="fa-solid fa-trash"></i></button>
                                </div>
                            `).join('')}
                        </div>
                    </div>
                </div>
            </div>
        `;
    }

    async function postCareUpdate(payload, quiet = false) {
        if (!state.activeCareKey) return null;
        const res = await fetch(`/api/student/${encodeURIComponent(state.activeCareKey)}/care`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });
        const d = await (window.safeJson ? window.safeJson(res) : res.json());
        if (d.care) {
            state.activeCareData = d.care;
            renderCareModal(d.care);
            if (!quiet) notify('✅ Đã lưu thông tin chăm sóc học viên!');
            if (typeof window.loadStudents === 'function') window.loadStudents();
        }
        return d;
    }

    window.saveCareProfile = async function () {
        const phone = document.getElementById('care-phone-input')?.value ?? '';
        const note = document.getElementById('care-note-input')?.value ?? '';
        await postCareUpdate({ phone, note });
    };

    window.toggleCareTag = async function (tag) {
        const cur = Array.isArray(state.activeCareData?.tags) ? [...state.activeCareData.tags] : [];
        const idx = cur.indexOf(tag);
        if (idx >= 0) cur.splice(idx, 1);
        else cur.push(tag);
        await postCareUpdate({ tags: cur });
    };

    window.saveCareLogEntry = async function () {
        const type = document.getElementById('care-log-type')?.value || 'note';
        const inp = document.getElementById('care-log-content');
        const content = (inp?.value || '').trim();
        if (!content) {
            notify('Vui lòng nhập nội dung nhật ký!', false);
            return;
        }
        await postCareUpdate({ add_log: { type, content } });
    };

    window.deleteCareLog = async function (logId) {
        if (!state.activeCareKey || !logId) return;
        const res = await fetch(`/api/student/${encodeURIComponent(state.activeCareKey)}/care/${encodeURIComponent(logId)}`, { method: 'DELETE' });
        const d = await (window.safeJson ? window.safeJson(res) : res.json());
        if (d.care) {
            state.activeCareData = d.care;
            renderCareModal(d.care);
            notify('Đã xóa mục nhật ký.');
        }
    };

    window.copyZaloReminder = async function () {
        const txt = document.getElementById('care-zalo-text')?.value || '';
        if (!txt) return;
        try {
            await navigator.clipboard.writeText(txt);
            notify('📋 Đã sao chép tin nhắn nhắc tiến độ!');
            await postCareUpdate({ add_log: { type: 'zalo', content: 'Đã sao chép tin nhắn nhắc tiến độ DAT qua Zalo' } }, true);
        } catch (_) {
            notify('Vui lòng bôi đen và copy thủ công.', false);
        }
    };

    window.openZaloLink = function () {
        const raw = (document.getElementById('care-phone-input')?.value || '').replace(/[^\d]/g, '');
        if (!raw) {
            notify('Vui lòng nhập số điện thoại học viên trước khi mở Zalo!', false);
            return;
        }
        const phone84 = raw.startsWith('0') ? ('84' + raw.slice(1)) : raw;
        window.open(`https://zalo.me/${phone84}`, '_blank', 'noopener');
    };

    // ------------------------------------------------------------------------
    // 6. COMMERCIAL OPERATIONS HUB (BRANDING, BACKUPS, AUDIT, SECURITY)
    // ------------------------------------------------------------------------
    window.openCommercialHub = function (tab = 'branding') {
        const modal = document.getElementById('commercial-hub-modal');
        if (!modal) return;
        modal.classList.remove('hidden');
        window.switchHubTab(tab);
    };

    window.switchHubTab = function (tab) {
        state.activeHubTab = tab || 'branding';
        ['branding', 'backups', 'audit', 'security'].forEach(t => {
            const btn = document.getElementById(`hub-tab-btn-${t}`);
            if (btn) {
                btn.classList.toggle('bg-blue-600', t === state.activeHubTab);
                btn.classList.toggle('text-white', t === state.activeHubTab);
                btn.classList.toggle('text-slate-600', t !== state.activeHubTab);
                btn.classList.toggle('bg-slate-100', t !== state.activeHubTab);
            }
        });
        if (state.activeHubTab === 'branding') renderHubBranding();
        else if (state.activeHubTab === 'backups') renderHubBackups();
        else if (state.activeHubTab === 'audit') renderHubAudit();
        else if (state.activeHubTab === 'security') renderHubSecurity();
    };

    async function renderHubBranding() {
        const box = document.getElementById('commercial-hub-body');
        if (!box) return;
        let s = window.APP_SETTINGS || {};
        try {
            const res = await fetch('/api/settings');
            const d = await (window.safeJson ? window.safeJson(res) : res.json());
            if (d.settings) {
                s = d.settings;
                window.applyAppSettings(s);
            }
        } catch (_) {}

        const accents = [
            { id: 'blue', name: 'Xanh Dương Chuyên Nghiệp', cls: 'bg-blue-600' },
            { id: 'indigo', name: 'Tím Indigo Hiện Đại', cls: 'bg-indigo-600' },
            { id: 'emerald', name: 'Xanh Ngọc Tăng Trưởng', cls: 'bg-emerald-600' },
            { id: 'violet', name: 'Tím Royal Cao Cấp', cls: 'bg-violet-600' },
            { id: 'slate', name: 'Đen Xám Doanh Nghiệp', cls: 'bg-slate-800' },
        ];

        box.innerHTML = `
            <div class="space-y-4">
                <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
                    <div>
                        <label class="block text-[11px] font-bold text-slate-600 mb-1">Tên Phần Mềm (White-Label)</label>
                        <input id="set-app-name" type="text" value="${escapeText(s.app_name || '')}" class="w-full px-3 py-2 rounded-xl border border-slate-300 text-xs font-bold">
                    </div>
                    <div>
                        <label class="block text-[11px] font-bold text-slate-600 mb-1">Phiên Bản / Gói Thương Mại</label>
                        <input id="set-license-tier" type="text" value="${escapeText(s.license_tier || '')}" class="w-full px-3 py-2 rounded-xl border border-slate-300 text-xs">
                    </div>
                    <div class="sm:col-span-2">
                        <label class="block text-[11px] font-bold text-slate-600 mb-1">Tên Đầy Đủ Đơn Vị / Trung Tâm Đào Tạo (In trên Excel & Báo cáo)</label>
                        <input id="set-org-name" type="text" value="${escapeText(s.org_name || '')}" class="w-full px-3 py-2 rounded-xl border border-slate-300 text-xs">
                    </div>
                    <div>
                        <label class="block text-[11px] font-bold text-slate-600 mb-1">Tên Viết Tắt (Header & Zalo)</label>
                        <input id="set-org-short" type="text" value="${escapeText(s.org_short_name || '')}" class="w-full px-3 py-2 rounded-xl border border-slate-300 text-xs">
                    </div>
                    <div>
                        <label class="block text-[11px] font-bold text-slate-600 mb-1">Mã Cơ Sở Đào Tạo</label>
                        <input id="set-org-code" type="text" value="${escapeText(s.org_code || '')}" class="w-full px-3 py-2 rounded-xl border border-slate-300 text-xs font-mono">
                    </div>
                    <div>
                        <label class="block text-[11px] font-bold text-slate-600 mb-1">Hotline Hỗ Trợ Học Viên</label>
                        <input id="set-org-hotline" type="text" value="${escapeText(s.org_hotline || '')}" placeholder="VD: 0905.xxx.xxx" class="w-full px-3 py-2 rounded-xl border border-slate-300 text-xs">
                    </div>
                    <div>
                        <label class="block text-[11px] font-bold text-slate-600 mb-1">Địa Chỉ Trung Tâm</label>
                        <input id="set-org-address" type="text" value="${escapeText(s.org_address || '')}" class="w-full px-3 py-2 rounded-xl border border-slate-300 text-xs">
                    </div>
                </div>

                <div>
                    <label class="block text-[11px] font-bold text-slate-600 mb-1.5">Màu Chủ Đạo Thương Hiệu</label>
                    <div class="flex flex-wrap gap-2">
                        ${accents.map(a => `
                            <button type="button" onclick="window.__selectBrandAccent('${a.id}')" data-accent-opt="${a.id}" class="px-3 py-1.5 rounded-xl border text-xs font-bold flex items-center gap-2 transition ${s.brand_accent === a.id ? 'border-blue-500 ring-2 ring-blue-300 bg-blue-50' : 'border-slate-200 bg-white'}">
                                <span class="w-3.5 h-3.5 rounded-full ${a.cls}"></span>
                                <span>${a.name}</span>
                            </button>
                        `).join('')}
                    </div>
                    <input type="hidden" id="set-brand-accent" value="${escapeText(s.brand_accent || 'blue')}">
                </div>

                <div>
                    <label class="block text-[11px] font-bold text-slate-600 mb-1">Mẫu Tin Nhắn Nhắc Zalo Tự Động</label>
                    <textarea id="set-zalo-tpl" rows="4" class="w-full px-3 py-2 rounded-xl border border-slate-300 text-xs font-mono">${escapeText(s.zalo_template || '')}</textarea>
                    <p class="text-[10px] text-slate-400 mt-1">Biến hỗ trợ: <code>{hoten}</code>, <code>{khoa}</code>, <code>{hang}</code>, <code>{km_da_chay}</code>, <code>{km_muc_tieu}</code>, <code>{pct}</code>, <code>{chi_tiet_thieu}</code>, <code>{org_short_name}</code>.</p>
                </div>

                <div class="flex justify-end">
                    <button type="button" onclick="saveHubSettings()" class="px-5 py-2.5 rounded-xl bg-blue-600 hover:bg-blue-700 text-white text-xs font-bold shadow-sm transition">
                        <i class="fa-solid fa-floppy-disk mr-1.5"></i>Lưu Cấu Hình Thương Hiệu
                    </button>
                </div>
            </div>
        `;
    }

    window.__selectBrandAccent = function (accent) {
        const inp = document.getElementById('set-brand-accent');
        if (inp) inp.value = accent;
        document.querySelectorAll('[data-accent-opt]').forEach(btn => {
            const on = btn.getAttribute('data-accent-opt') === accent;
            btn.classList.toggle('border-blue-500', on);
            btn.classList.toggle('ring-2', on);
            btn.classList.toggle('ring-blue-300', on);
            btn.classList.toggle('bg-blue-50', on);
        });
        document.body.setAttribute('data-accent', accent);
    };

    window.saveHubSettings = async function () {
        const payload = {
            app_name: document.getElementById('set-app-name')?.value || '',
            license_tier: document.getElementById('set-license-tier')?.value || '',
            org_name: document.getElementById('set-org-name')?.value || '',
            org_short_name: document.getElementById('set-org-short')?.value || '',
            org_code: document.getElementById('set-org-code')?.value || '',
            org_hotline: document.getElementById('set-org-hotline')?.value || '',
            org_address: document.getElementById('set-org-address')?.value || '',
            brand_accent: document.getElementById('set-brand-accent')?.value || 'blue',
            zalo_template: document.getElementById('set-zalo-tpl')?.value || '',
        };
        try {
            const res = await fetch('/api/settings', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });
            const d = await (window.safeJson ? window.safeJson(res) : res.json());
            if (d.settings) {
                window.applyAppSettings(d.settings);
                notify('✅ Đã lưu cấu hình White-Label thành công!');
            }
        } catch (err) {
            notify(`Lỗi lưu cấu hình: ${err.message}`, false);
        }
    };

    async function renderHubBackups() {
        const box = document.getElementById('commercial-hub-body');
        if (!box) return;
        box.innerHTML = '<div class="py-8 text-center text-xs text-slate-400"><i class="fa-solid fa-spinner fa-spin mr-1.5"></i>Đang tải danh sách sao lưu...</div>';
        try {
            const res = await fetch('/api/backups/list');
            const d = await (window.safeJson ? window.safeJson(res) : res.json());
            const backups = d.backups || [];
            box.innerHTML = `
                <div class="space-y-4">
                    <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
                        <a href="/api/backup/download?bundle=1" class="p-3.5 rounded-2xl border border-emerald-200 bg-emerald-50 hover:bg-emerald-100 transition flex items-center gap-3">
                            <div class="w-10 h-10 rounded-xl bg-emerald-600 text-white flex items-center justify-center shrink-0"><i class="fa-solid fa-box-archive"></i></div>
                            <div>
                                <div class="text-xs font-bold text-emerald-900">Tải Full Bundle v4 (.json)</div>
                                <div class="text-[11px] text-emerald-700">Gồm Học viên + Hồ sơ gốc + Cài đặt</div>
                            </div>
                        </a>
                        <button type="button" onclick="window.exportFilteredExcel(false)" class="p-3.5 rounded-2xl border border-blue-200 bg-blue-50 hover:bg-blue-100 transition flex items-center gap-3 text-left">
                            <div class="w-10 h-10 rounded-xl bg-blue-600 text-white flex items-center justify-center shrink-0"><i class="fa-solid fa-file-excel"></i></div>
                            <div>
                                <div class="text-xs font-bold text-blue-900">Xuất Báo Cáo Excel (.xlsx)</div>
                                <div class="text-[11px] text-blue-700">Đầy đủ 2 sheet theo tên đơn vị mới</div>
                            </div>
                        </button>
                    </div>

                    <div class="p-3.5 rounded-2xl bg-slate-50 border border-slate-200 space-y-2.5">
                        <div class="flex items-center justify-between">
                            <span class="text-xs font-bold text-slate-800">Kho Sao Lưu Tự Động Trên Máy Chủ (${backups.length} bản)</span>
                            <button type="button" onclick="window.switchHubTab('backups')" class="text-xs text-blue-600 font-bold hover:underline">Làm mới</button>
                        </div>
                        <div class="space-y-1.5 max-h-[260px] overflow-y-auto pr-1">
                            ${backups.length === 0 ? '<p class="text-xs text-slate-400 italic py-4 text-center">Chưa có bản sao lưu tự động nào.</p>' : backups.map(b => `
                                <div class="p-2.5 rounded-xl bg-white border border-slate-200 flex items-center justify-between gap-2">
                                    <div class="min-w-0">
                                        <div class="text-xs font-mono font-bold text-slate-800 truncate">${escapeText(b.filename)}</div>
                                        <div class="text-[10px] text-slate-500">${escapeText(b.modified_at)} • ${b.size_kb} KB</div>
                                    </div>
                                    ${b.restorable ? `
                                        <button type="button" onclick="restoreLocalBackup('${escapeText(b.filename)}')" class="shrink-0 px-2.5 py-1 rounded-lg bg-amber-50 hover:bg-amber-100 text-amber-800 border border-amber-300 text-[11px] font-bold transition">
                                            Khôi phục
                                        </button>
                                    ` : '<span class="text-[10px] text-slate-400 px-2">Snapshot</span>'}
                                </div>
                            `).join('')}
                        </div>
                    </div>
                </div>
            `;
        } catch (err) {
            box.innerHTML = `<div class="p-4 text-xs text-rose-500">Lỗi tải danh sách backup: ${escapeText(err.message)}</div>`;
        }
    }

    window.restoreLocalBackup = async function (filename) {
        if (!confirm(`Khôi phục toàn bộ CSDL học viên từ bản "${filename}"?\nHệ thống sẽ tự tạo snapshot an toàn trước khi khôi phục.`)) return;
        try {
            const res = await fetch('/api/backups/restore_local', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ filename })
            });
            const d = await (window.safeJson ? window.safeJson(res) : res.json());
            notify(`✅ Đã khôi phục ${d.count} học viên từ ${filename}!`);
            if (typeof window.loadStudents === 'function') window.loadStudents();
            if (typeof window.loadStats === 'function') window.loadStats();
            renderHubBackups();
        } catch (err) {
            notify(`Lỗi khôi phục: ${err.message}`, false);
        }
    };

    async function renderHubAudit() {
        const box = document.getElementById('commercial-hub-body');
        if (!box) return;
        box.innerHTML = '<div class="py-8 text-center text-xs text-slate-400"><i class="fa-solid fa-spinner fa-spin mr-1.5"></i>Đang tải nhật ký hoạt động...</div>';
        try {
            const res = await fetch('/api/audit_logs?limit=100');
            const d = await (window.safeJson ? window.safeJson(res) : res.json());
            const logs = d.logs || [];
            box.innerHTML = `
                <div class="space-y-3">
                    <div class="flex items-center justify-between">
                        <span class="text-xs font-bold text-slate-700">Nhật Ký Hoạt Động Gần Đây (${logs.length})</span>
                        <div class="flex items-center gap-2">
                            <button type="button" onclick="window.switchHubTab('audit')" class="px-2.5 py-1 rounded-lg bg-slate-100 hover:bg-slate-200 text-xs font-bold">Làm mới</button>
                            <button type="button" onclick="clearHubAuditLogs()" class="px-2.5 py-1 rounded-lg bg-rose-50 hover:bg-rose-100 text-rose-700 border border-rose-200 text-xs font-bold">Dọn nhật ký</button>
                        </div>
                    </div>
                    <div class="space-y-1.5 max-h-[340px] overflow-y-auto pr-1">
                        ${logs.length === 0 ? '<p class="text-xs text-slate-400 italic py-8 text-center">Chưa có nhật ký nào được ghi lại.</p>' : logs.map(lg => `
                            <div class="p-2.5 rounded-xl bg-slate-50 border border-slate-200 flex items-start justify-between gap-2">
                                <div class="min-w-0">
                                    <div class="flex items-center gap-2 flex-wrap">
                                        <span class="px-2 py-0.5 rounded-md text-[10px] font-mono font-bold ${lg.status === 'warn' ? 'bg-amber-100 text-amber-800' : 'bg-blue-100 text-blue-800'}">${escapeText(lg.action)}</span>
                                        <span class="text-xs font-bold text-slate-800 truncate">${escapeText(lg.target || '-')}</span>
                                    </div>
                                    <div class="text-[11px] text-slate-600 mt-1 break-words">${escapeText(lg.detail || '')}</div>
                                </div>
                                <div class="text-right shrink-0">
                                    <div class="text-[10px] font-mono text-slate-500">${escapeText(lg.time)}</div>
                                    <div class="text-[10px] font-mono text-slate-400">${escapeText(lg.ip || '')}</div>
                                </div>
                            </div>
                        `).join('')}
                    </div>
                </div>
            `;
        } catch (err) {
            box.innerHTML = `<div class="p-4 text-xs text-rose-500">Lỗi tải audit log: ${escapeText(err.message)}</div>`;
        }
    }

    window.clearHubAuditLogs = async function () {
        if (!confirm('Xóa toàn bộ nhật ký hoạt động cũ?')) return;
        await fetch('/api/audit_logs/clear', { method: 'POST' });
        notify('Đã dọn nhật ký hoạt động.');
        renderHubAudit();
    };

    async function renderHubSecurity() {
        const box = document.getElementById('commercial-hub-body');
        if (!box) return;
        let auth = { pin_enabled: false };
        let health = {};
        try {
            const [r1, r2] = await Promise.all([fetch('/api/auth/status'), fetch('/api/health')]);
            auth = await r1.json();
            health = await r2.json();
        } catch (_) {}

        box.innerHTML = `
            <div class="space-y-4">
                <div class="p-4 rounded-2xl bg-slate-50 border border-slate-200 space-y-2.5">
                    <div class="flex items-center justify-between">
                        <div>
                            <div class="text-xs font-bold text-slate-800">Khóa Mã PIN Bảo Vệ Dữ Liệu (PBKDF2-SHA256)</div>
                            <div class="text-[11px] text-slate-500">Trạng thái: <b class="${auth.pin_enabled ? 'text-emerald-600' : 'text-amber-600'}">${auth.pin_enabled ? 'Đang bật (An toàn)' : 'Đang tắt'}</b> • Tự khóa sau 8 lần nhập sai</div>
                        </div>
                    </div>
                    <div class="flex items-center gap-2">
                        <input id="hub-new-pin" type="password" inputmode="numeric" placeholder="Nhập PIN mới (>=4 ký tự) hoặc để trống để tắt" class="flex-1 px-3 py-2 rounded-xl border border-slate-300 text-xs">
                        <button type="button" onclick="saveHubPin()" class="px-4 py-2 rounded-xl bg-blue-600 hover:bg-blue-700 text-white text-xs font-bold">Cập Nhật PIN</button>
                    </div>
                </div>

                <div class="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
                    <div class="p-3 rounded-xl bg-slate-50 border border-slate-200">
                        <div class="text-[10px] text-slate-500">Học viên</div>
                        <div class="text-sm font-black text-slate-800">${health.students_count ?? '-'}</div>
                    </div>
                    <div class="p-3 rounded-xl bg-slate-50 border border-slate-200">
                        <div class="text-[10px] text-slate-500">Dung lượng DB</div>
                        <div class="text-sm font-black text-blue-600">${health.students_json_kb ?? '-'} KB</div>
                    </div>
                    <div class="p-3 rounded-xl bg-slate-50 border border-slate-200">
                        <div class="text-[10px] text-slate-500">Ổ đĩa trống</div>
                        <div class="text-sm font-black text-emerald-600">${health.disk_free_mb ?? '-'} MB</div>
                    </div>
                    <div class="p-3 rounded-xl bg-slate-50 border border-slate-200">
                        <div class="text-[10px] text-slate-500">Cloud Sync</div>
                        <div class="text-xs font-bold ${health.cloud_sync?.ok ? 'text-emerald-600' : 'text-amber-600'} truncate">${escapeText(health.cloud_sync?.message || 'Sẵn sàng')}</div>
                    </div>
                </div>
            </div>
        `;
    }

    window.saveHubPin = async function () {
        const pin = (document.getElementById('hub-new-pin')?.value || '').trim();
        try {
            const res = await fetch('/api/auth/set_pin', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ pin })
            });
            const d = await (window.safeJson ? window.safeJson(res) : res.json());
            notify(d.pin_enabled ? '🔒 Đã bật mã PIN bảo mật PBKDF2-SHA256!' : '🔓 Đã tắt khóa mã PIN.');
            renderHubSecurity();
        } catch (err) {
            notify(`Lỗi cập nhật PIN: ${err.message}`, false);
        }
    };

    // ------------------------------------------------------------------------
    // 7. INITIALIZATION & KEYBOARD SHORTCUTS
    // ------------------------------------------------------------------------
    function restoreSavedFilters() {
        const cf = document.getElementById('course-filter');
        const sf = document.getElementById('status-filter');
        const sort = document.getElementById('sort-filter');
        const savedSort = localStorage.getItem(LS_KEYS.FILTER_SORT);
        if (sort && savedSort && Array.from(sort.options).some(o => o.value === savedSort)) {
            sort.value = savedSort;
        }
        sort?.addEventListener('change', () => localStorage.setItem(LS_KEYS.FILTER_SORT, sort.value));
        cf?.addEventListener('change', () => {
            state.page = 1;
            localStorage.setItem(LS_KEYS.FILTER_COURSE, cf.value);
        });
        sf?.addEventListener('change', () => {
            state.page = 1;
            localStorage.setItem(LS_KEYS.FILTER_STATUS, sf.value);
        });
    }

    function bindGlobalShortcuts() {
        document.addEventListener('keydown', (e) => {
            if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
                e.preventDefault();
                window.openCommandPalette();
                return;
            }
            if (e.key === 'Escape') {
                const cmdModal = document.getElementById('command-palette-modal');
                if (cmdModal && !cmdModal.classList.contains('hidden')) {
                    cmdModal.classList.add('hidden');
                    return;
                }
                closeTopmostOpenModal();
            }
        });

        const cmdInp = document.getElementById('cmd-palette-input');
        if (cmdInp) {
            cmdInp.addEventListener('input', () => {
                state.cmdSelectedIdx = 0;
                renderCommandResults(cmdInp.value);
            });
            cmdInp.addEventListener('keydown', (e) => {
                if (!state.cmdResults.length) return;
                if (e.key === 'ArrowDown') {
                    e.preventDefault();
                    state.cmdSelectedIdx = (state.cmdSelectedIdx + 1) % state.cmdResults.length;
                    renderCommandResults(cmdInp.value);
                } else if (e.key === 'ArrowUp') {
                    e.preventDefault();
                    state.cmdSelectedIdx = (state.cmdSelectedIdx - 1 + state.cmdResults.length) % state.cmdResults.length;
                    renderCommandResults(cmdInp.value);
                } else if (e.key === 'Enter') {
                    e.preventDefault();
                    window.__runCmdIdx(state.cmdSelectedIdx);
                }
            });
        }
    }

    document.addEventListener('DOMContentLoaded', () => {
        syncDarkModeUI();
        if (window.APP_SETTINGS) {
            window.applyAppSettings(window.APP_SETTINGS);
        }
        hookRenderPipeline();
        restoreSavedFilters();
        bindGlobalShortcuts();
        syncViewModeButtons();
        if (state.analyticsOpen) {
            window.toggleAnalyticsPanel(true);
        }
    });
})();
