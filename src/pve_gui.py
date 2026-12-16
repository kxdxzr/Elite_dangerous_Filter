"""PvE search GUI; all Tk work stays on the main thread."""
import csv
from export_metadata import write_csv_provenance
from result_format import format_ly, format_ls, format_number
from result_copy import copy_result
import threading
import tkinter as tk
import webbrowser
import json
from datetime import datetime
from tkinter import filedialog

from localized_tk import ttk, messagebox, Toplevel
import pve_tool as tool
import faction_options
import edtools_snapshot
from powerplay_tool import POWERS, POWER_LABELS, normalize_power

NOTE_CN = '候选地点不保证实时任务。配对与 RES/CNB 数据来自 EDTools；非无政府小派系数量仅估计可能发任务的派系。星环视为推定 RES，不推定 Low；明确无环视为无 RES，CNB 独立判断；数据缺失仍为情况未知。请在游戏中确认 BGS、声望和任务。'


def open_window(app):
    return _PveWindow(app).win


class _PveWindow:
    """Keep Tk callbacks and mutable widget state local to one window."""

    def __init__(self, app):
        self.app = app
        self._build_form()
        self._build_catalog()
        self._build_results()
        self._build_actions()
        self._bind_window()

    def _build_form(self):
        self.win = Toplevel(self.app.root)
        self.win.title('海盗任务查找器')
        self.win.geometry('1400x820')
        from form_scroll import settings_form
        self.form = settings_form(self.win)
        controls = ttk.Frame(self.form, padding=8)
        controls.pack(fill='x')
        self.variables = {key: tk.StringVar(self.win, value=value) for key, value in {
            'reference': 'Sol', 'radius': '50', 'min_factions': '0', 'min_federation': '0', 'min_empire': '0',
            'source_faction': '', 'source_controller': '', 'target_controller': '', 'power': '',
            'power_scope': '任务来源', 'source_pad': '', 'source_station_max_ls': '', 'target_ring_max_ls': '',
             'site_type': '任意 RES（允许星环推定）'}.items()}
        self.variables.update(prefer_low=tk.BooleanVar(self.win, value=True), cnb_fallback=tk.BooleanVar(self.win, value=True))
        self.faction_feedback = tk.StringVar(self.win, value='输入至少两个字符联想；选择候选后使用完整名称。')
        self.faction_boxes = {}
        from filter_gui import attach_system_suggest
        self.site_values = {'任意 RES（允许星环推定）': 'any', '仅明确 RES': 'confirmed',
                       '仅 Low RES': 'low', '仅普通 RES': 'reg', '仅 High RES': 'high', '仅 Haz RES': 'haz'}
        self.control_widgets, self.action_widgets = {}, {}
        specs = [('site_type', 'RES 类型（任务派系数为0时）'),
                 ('reference', '参考星系'), ('radius', '半径 ly（0=无限）'),
                 ('min_factions', '最少任务派系（0–8）'), ('min_federation', '最少联邦派系（0–8）'),
                 ('min_empire', '最少帝国派系（0–8）'), ('source_faction', '来源存在派系'),
                 ('source_controller', '来源控制小派系'), ('target_controller', '目标控制小派系'),
                 ('power', '控制 Power'), ('power_scope', 'Power 筛选对象'),
                 ('source_pad', '来源停机坪（可停靠船型）'), ('source_station_max_ls', '来源空间站最大距离 Ls'),
                 ('target_ring_max_ls', '目标星环最大距离 Ls')]
        for index, (key, label) in enumerate(specs):
            row, column = divmod(index, 5)
            from journal_gui import system_label
            heading = (system_label(controls, label, self.variables[key]) if key == 'reference'
                       else ttk.Label(controls, text=label, wraplength=250))
            heading.grid(row=row * 2, column=column, sticky='w', padx=5)
            var = self.variables[key]
            if key == 'site_type':
                entry = ttk.Combobox(controls, textvariable=var,
                                     values=list(self.site_values),
                                     state='readonly', width=26)
            elif key.startswith('min_'):
                entry = ttk.Combobox(controls, textvariable=var, values=list(range(9)), state='readonly', width=18)
            elif key == 'source_pad':
                entry = ttk.Combobox(controls, textvariable=var, values=['', 'S', 'M', 'L'], state='readonly', width=22)
            elif key == 'power_scope':
                entry = ttk.Combobox(controls, textvariable=var, values=['任务来源', '击杀目标', '双方'], state='readonly', width=22)
            elif key == 'power':
                entry = ttk.Combobox(controls, textvariable=var, values=[''] + [POWER_LABELS[p] for p in POWERS], width=24)
            elif key in ('source_faction', 'source_controller', 'target_controller'):
                entry = ttk.Combobox(controls, textvariable=var, width=26)
                attach_system_suggest(entry, var, faction_options.suggest_factions, self.faction_feedback)
                self.faction_boxes[key] = entry
            else:
                entry = ttk.Entry(controls, textvariable=var, width=26)
            entry.grid(row=row * 2 + 1, column=column, sticky='ew', padx=5, pady=(2, 8))
            self.control_widgets[key] = entry
            controls.columnconfigure(column, weight=1)
        self.actions = ttk.Frame(self.win, padding=8)
        self.actions.pack(fill='x')
        for key, text in [('prefer_low', '优先 RES Low'), ('cnb_fallback', '无 RES 命中时回退 CNB')]:
            button = ttk.Checkbutton(self.actions, text=text, variable=self.variables[key])
            button.pack(side='left', padx=4)
            self.action_widgets[key] = button
        from usage_help import usage_help
        self.win.usage_help = usage_help(self.form, (
            NOTE_CN,
            '距离留空不限；来源停机坪与距离须同站满足。星环距离为最近已知有环天体的到达 Ls，不是具体 RES 位置。',
            '未知目标自动用 Spansh 天体数据复核星环（距离留空也复核）；未查到星环则排除，查询失败或数据不完整仍为未知。',
            '补充的 RES 星系按目标距离、目标控制小派系筛选；有已知任务来源的优先，未收录显示无数据。',
            '最少任务派系数为0：保留任务结果并补充 RES 星系；1–8：仅检索海盗任务。0时来源条件停用但保留。',
        ))
        ttk.Label(self.form, textvariable=self.faction_feedback, style='Muted.TLabel').pack(fill='x', padx=8)

    def _build_catalog(self):
        self.catalog_bar = ttk.Frame(self.form, padding=(8, 4))
        self.catalog_bar.pack(fill='x')
        self.catalog_text = tk.StringVar(self.win, value='正在检查 EDTools 清单…')
        self.catalog_state = dict(busy=False, result=None, metadata=None)
        ttk.Label(self.catalog_bar, textvariable=self.catalog_text, wraplength=650).pack(side='left', fill='x', expand=True)
        self.catalog_check_button = ttk.Button(self.catalog_bar, text='检查 EDTools 更新',
                                          command=lambda: self.catalogue_action(force=True))
        self.catalog_check_button.pack(side='left', padx=4)
        self.catalog_update_button = ttk.Button(self.catalog_bar, text='更新 EDTools 清单',
                                           command=lambda: self.catalogue_action('update'))
        self.catalog_update_button.pack(side='left', padx=4)

    def _build_results(self):
        self.status = tk.StringVar(self.win, value='半径针对任务来源星系；0 不限制距离。有环推定 RES；情况未知单独标注，不作为无 RES 的证据。')
        ttk.Label(self.win, textvariable=self.status, wraplength=1360).pack(fill='x', padx=8, pady=4)
        self.progress = ttk.Progressbar(self.win, mode='indeterminate')
        self.progress.pack(fill='x', padx=8)
        from search_progress import SearchProgress
        progress_text = tk.StringVar(self.win)
        ttk.Label(self.win, textvariable=progress_text).pack(fill='x', padx=8)
        self.tracker = SearchProgress(self.progress, progress_text, self.app.localizer)
        self.columns = [('source', '任务来源'), ('target', '目标星系'), ('distance', '距离 ly'), ('site', '战斗地点'),
                   ('factions', '任务派系数'), ('federation', '联邦派系数'), ('empire', '帝国派系数'),
                   ('source_controller', '来源控制派系'), ('target_controller', '目标控制派系'),
                   ('source_power', '来源 Power'), ('target_power', '目标 Power'), ('count_source', '派系计数数据源'),
                   ('site_record', '地点原始记录'), ('source_updated', '来源更新时间'), ('target_updated', '目标更新时间'),
                   ('source_station', '匹配来源空间站'), ('source_station_pad', '来源站最大停机坪'),
                   ('source_station_ls', '来源站距离 Ls'), ('target_ring_body', '目标有环天体'), ('target_ring_ls', '星环距离 Ls')]
        self.frame = ttk.Frame(self.win)
        self.frame.pack(fill='both', expand=True, padx=8, pady=6)
        self.tree = ttk.Treeview(self.frame, columns=[key for key, _ in self.columns], show='headings')
        for key, title in self.columns:
            self.tree.heading(key, text=title)
            self.tree.column(key, width=170 if key in ('source', 'target') or 'controller' in key else 120, stretch=False)
        vertical = ttk.Scrollbar(self.frame, orient='vertical', command=self.tree.yview)
        horizontal = ttk.Scrollbar(self.frame, orient='horizontal', command=self.tree.xview)
        self.tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        self.tree.grid(row=0, column=0, sticky='nsew')
        vertical.grid(row=0, column=1, sticky='ns')
        horizontal.grid(row=1, column=0, sticky='ew')
        self.frame.rowconfigure(0, weight=1)
        self.frame.columnconfigure(0, weight=1)
        self.state = {'page': None, 'rows': [], 'info': None}
        self.stop = threading.Event()

    def _build_actions(self):
        self.tree.bind('<Double-1>', self.copy_target)
        self.search_button = ttk.Button(self.actions, text='开始查询', command=self.run)
        self.search_button.pack(side='left', padx=8)
        ttk.Button(self.actions, text='停止', command=self.stop.set).pack(side='left')
        self.import_button = ttk.Button(self.actions, text='导入 PvE 网页', command=self.import_page)
        self.import_button.pack(side='left', padx=8)
        self.page_button = ttk.Button(self.actions, text='打开 PvE 网页', command=self.open_page)
        self.page_button.pack(side='left')
        self.online_button = ttk.Button(self.actions, text='使用 EDTools 清单', command=self.use_online)
        self.online_button.pack(side='left', padx=8)
        footer = ttk.Frame(self.win, padding=8)
        footer.pack(side='bottom', fill='x', before=self.frame)
        ttk.Button(footer, text='导出 CSV', command=self.export).pack(side='left')
        ttk.Button(footer, text='复制目标星系', command=self.copy_target).pack(side='left', padx=8)
        ttk.Button(footer, text='复制任务来源星系', command=lambda: self.copy_system(0)).pack(side='left', padx=8)
        ttk.Button(footer, text='复制来源空间站', command=lambda: copy_result(self.win, self.tree, 'source_station')).pack(side='left', padx=8)
        self.refresh_button = ttk.Button(footer, text='刷新动态资料并查询', command=lambda: self.run(refresh=True))
        self.refresh_button.pack(side='left', padx=8)
        ttk.Button(footer, text='检索说明', command=lambda: messagebox.showinfo('检索说明',
            NOTE_CN + '\n\n' + '\n'.join((self.state['info'] or {}).get('notes', [])) + '\n\n'
            + '\n'.join((self.state['info'] or {}).get('errors', []))
            + '\n\n' + self.app.localizer.tr('分阶段耗时：') + json.dumps((self.state['info'] or {}).get('timings', {}), indent=2)
            + '\n\n' + self.app.localizer.tr('缓存信息：') + json.dumps({key: (self.state['info'] or {}).get(key, [])
                for key in ('dataset_cache', 'controller_cache', 'power_cache')}, ensure_ascii=False, indent=2), parent=self.win)).pack(side='left')

    def _bind_window(self):
        self.app.bind_tool_state('pve', self.win, self.variables)
        if self.variables['site_type'].get() not in self.site_values:
            self.variables['site_type'].set('任意 RES（允许星环推定）')
        self._mode_trace = self.variables['min_factions'].trace_add('write', self.sync_mode)
        self.sync_mode()
        self.win.protocol('WM_DELETE_WINDOW', lambda: (self.stop.set(), self.win.destroy()))
        # Source smoke tests can exercise the real UI without invoking network queries.
        self.win.result_tree, self.win.search_state = self.tree, self.state
        self.win.faction_boxes, self.win.faction_feedback = self.faction_boxes, self.faction_feedback
        self.win.criteria, self.win.control_widgets = self.criteria, self.control_widgets
        self.win.catalog_state, self.win.catalog_action = self.catalog_state, self.catalogue_action
        self.app.localizer.register(self.render_catalog)
        self.catalogue_action()
        self.win.bind('<Destroy>', self.dispose, add='+')

    def render_catalog(self):
        tr = self.app.localizer.tr
        metadata = self.catalog_state['metadata']
        text = tr('EDTools：内置默认清单，可手动更新')
        if metadata:
            source = tr('内置清单') if metadata.get('bundled_at') else tr('用户更新清单')
            stamp = metadata.get('retrieved_at')
            date = datetime.fromtimestamp(stamp).isoformat(timespec='seconds') if stamp else '-'
            text = f"EDTools: {source} · {tr('最近下载时间（本地）')}: {date}"
        result = self.catalog_state['result'] or {}
        status_key = result.get('status')
        labels = dict(available='EDTools 有新清单，等待确认更新', unchanged='EDTools 清单内容未变化',
                      failed='EDTools 更新检查失败；仍使用已有清单', recent='24 小时内已获取或检查清单，暂不重复联网',
                      missing='未找到有效 EDTools 清单，可点击更新下载', installed='EDTools 清单已更新',
                      checking='正在检查 EDTools 清单…', installing='正在更新 EDTools 清单…')
        if status_key in labels:
            text += '\n' + tr(labels[status_key])
        self.catalog_text.set(text)

    def catalogue_action(self, action='check', force=False, expected=None):
        if self.catalog_state['busy']:
            return
        self.catalog_state['busy'] = True
        self.catalog_state['result'] = dict(status='installing' if action == 'update' else 'checking')
        for button in (self.catalog_check_button, self.catalog_update_button):
            button.configure(state='disabled')
        self.render_catalog()

        def work():
            try:
                if action == 'update':
                    edtools_snapshot.update(expected)
                    result = dict(status='installed')
                else:
                    result = edtools_snapshot.check(force=force)
                snapshot = edtools_snapshot.active_snapshot()
                metadata = ({key: snapshot.get(key) for key in ('installed_at', 'bundled_at', 'generation')}
                            if snapshot else None)
                if metadata is not None:
                    metadata['retrieved_at'] = max((record['fetched_at'] for record in
                        snapshot.get('resources', {}).values()), default=snapshot.get('installed_at', 0))
            except Exception as exc:
                result, metadata = dict(status='failed', error=str(exc)), None

            def show():
                self.catalog_state.update(busy=False, result=result)
                if metadata is not None:
                    self.catalog_state['metadata'] = metadata
                for button in (self.catalog_check_button, self.catalog_update_button):
                    button.configure(state='normal')
                self.render_catalog()
                if result['status'] == 'available':
                    if messagebox.askyesno('EDTools 清单更新',
                            '发现 EDTools 新清单。现在更新本地清单？不会改变正在进行的查询；之后的查询使用新版。', parent=self.win):
                        self.catalogue_action('update', expected=result['generation'])
                elif result['status'] == 'failed' and (force or action == 'update'):
                    messagebox.showerror('EDTools 清单更新', result.get('error', ''), parent=self.win)
            self.app._post(self.win, show)
        threading.Thread(target=work, daemon=True).start()

    def result_value(self, row, key):
        value = row.get(key, '')
        if value is None or value == '':
            return '-'
        if key == 'distance':
            return format_ly(value)
        if key in ('source_station_ls', 'target_ring_ls'):
            return format_ls(value, value if isinstance(value, str) else '')
        if key in ('factions', 'federation', 'empire'):
            return format_number(value, value)
        return value

    def criteria(self):
        args = {key: variable.get() for key, variable in self.variables.items()}
        args['search_mode'] = 'expanded' if int(args['min_factions']) == 0 else 'missions'
        args['site_type'] = self.site_values[args['site_type']]
        if args['search_mode'] == 'expanded':
            # Preserve disabled editor drafts but never apply mission-only filters.
            args.update(min_factions='0', min_federation='0', min_empire='0', source_faction='',
                        source_controller='', source_pad='', source_station_max_ls='',
                        power_scope='击杀目标')
        args['radius'] = float(args['radius'])
        for key in ('source_station_max_ls', 'target_ring_max_ls'):
            args[key] = float(args[key]) if args[key].strip() else None
        for key in ('min_factions', 'min_federation', 'min_empire'):
            args[key] = int(args[key])
        args['power_scope'] = {'任务来源': 'source', '击杀目标': 'target', '双方': 'both'}[args['power_scope']]
        if args['power'].strip():
            args['power'] = normalize_power(args['power'])
        return tool.Criteria(**args).validate()

    def import_page(self):
        path = filedialog.askopenfilename(parent=self.win, filetypes=[('HTML', '*.html *.htm')])
        if path:
            self.search_button.configure(state='disabled')
            self.import_button.configure(state='disabled')
            self.online_button.configure(state='disabled')
            self.refresh_button.configure(state='disabled')
            self.tracker.update('正在导入网页...')
            self.status.set('正在导入网页...')
            def work():
                try:
                    with open(path, 'rb') as file:
                        body = file.read(64 * 1024 * 1024 + 1)
                    if len(body) > 64 * 1024 * 1024:
                        raise ValueError('Imported HTML exceeds 64 MiB.')
                    parsed = tool.parse_page(body.decode('utf-8-sig'))
                    def show():
                        self.state['page'] = parsed
                        self.status.set('已导入网页；点击开始查询应用条件。')
                        self.finish()
                        self.tracker.finish(True)
                    self.app._post(self.win, show)
                except (OSError, ValueError) as exc:
                    def failed(error=str(exc)):
                        self.status.set('导入失败；保留之前导入的数据。')
                        self.tracker.finish(False)
                        self.finish()
                        messagebox.showerror('数据错误', error, parent=self.win)
                    self.app._post(self.win, failed)
            threading.Thread(target=work, daemon=True).start()

    def use_online(self):
        self.state.update(page=None, rows=[], info=None)
        self.tree.clear_rows()
        self.status.set('已切换本地 EDTools 清单；动态资料仍按需联网。')

    def open_page(self):
        try:
            webbrowser.open(tool.page_url(self.criteria()))
        except (ValueError, KeyError) as exc:
            messagebox.showwarning('参数错误', str(exc), parent=self.win)

    def finish(self):
        self.control_widgets['min_factions'].configure(state='readonly')
        self.search_button.configure(state='normal')
        self.import_button.configure(state='normal')
        self.online_button.configure(state='normal')
        self.refresh_button.configure(state='normal')
        self.progress.stop()
        self.sync_mode()

    def run(self, refresh=False):
        try:
            query = self.criteria()
        except (ValueError, KeyError) as exc:
            messagebox.showwarning('参数错误', str(exc), parent=self.win)
            return
        if refresh:
            self.state['page'] = None
        snapshot = self.state['page']
        self.control_widgets['min_factions'].configure(state='disabled')
        self.stop.clear()
        self.search_button.configure(state='disabled')
        self.import_button.configure(state='disabled')
        self.online_button.configure(state='disabled')
        self.refresh_button.configure(state='disabled')
        self.tracker.update()
        self.state.update(rows=[], info=None)
        self.tree.clear_rows()
        self.status.set('查询中...')
        token = object()
        self.state['run_token'] = token
        self.state['stream_failed'] = False
        self._start_worker(query, snapshot, refresh, token)

    def _start_worker(self, query, snapshot, refresh, token):
        pending_rows, pending_lock = [], threading.Lock()
        delivery = dict(queued=False)

        def drain_rows():
            with pending_lock:
                batch = pending_rows[:200]
                del pending_rows[:200]
                more = bool(pending_rows)
                delivery['queued'] = more
            if self.state.get('run_token') is not token:
                return
            self.state['rows'].extend(batch)
            self.tree.render_rows(self._records(batch), append=True)
            if not self.state['stream_failed']:
                self.status.set(self.app.localizer.tr('已核实部分结果；检索仍在进行，尚非完整结果。'))
            if more:
                self.app.root.after(1, lambda: self.app._post(self.win, drain_rows))

        def receive_rows(batch):
            with pending_lock:
                pending_rows.extend(batch)
                if delivery['queued']:
                    return
                delivery['queued'] = True
            self.app._post(self.win, drain_rows)

        def work():
            try:
                info, rows = tool.search(query, page=snapshot, stop=self.stop, refresh=refresh,
                    progress=lambda text: self.app._post(self.win, lambda: (self.status.set(text), self.tracker.update(text))),
                    on_results=receive_rows)

                self.app._post(self.win, self._show_results, token, query, info, rows)
            except Exception as exc:
                is_download = isinstance(exc, tool.PageDownloadError)
                url = exc.url if is_download else None
                self.app._post(self.win, self._show_failure, query, str(exc), is_download, url)

        threading.Thread(target=work, daemon=True).start()

    def _records(self, rows):
        for row in rows:
            yield [self.result_value(row, key) for key, _ in self.columns]

    def _show_results(self, token, query, info, rows):
        if self.state.get('run_token') is not token:
            return
        self.state['run_token'] = None
        self.state.update(rows=rows, info=info)
        faction_options.remember(row.get(key, '') for row in rows
                                 for key in ('source_controller', 'target_controller'))
        summary = self._summary(query, info, rows)

        def rendered():
            self.status.set(summary)
            self.finish()
            self.tracker.finish(info['complete'])

        self.tree.render_rows(self._records(rows), done=rendered)

    @staticmethod
    def _summary(query, info, rows):
        summary = (f"参考 {info.get('reference', query.reference)}，半径 {query.radius:,.2f} ly；{info['mode']}：命中 {len(rows):,} 条；已复核 {info['scanned']:,} 条。"
                   + ('已完成当前数据集检索。' if info['complete'] else '检索未完成；不能确认不存在 RES 命中。')
                   + (f" 数据错误 {len(info['errors'])} 条，详见检索说明。" if info['errors'] else '')
                   + f" 明确 RES：{info.get('confirmed_res', 0)}；星环推定：{info.get('inferred_res', 0)}；情况未知：{info.get('diagnostics', {}).get('unknown_sites', 0)}；用时 {info.get('timings', {}).get('total', 0):.2f} s。")
        stamps = [item['fetched_at'] for item in info.get('dataset_cache', []) if item.get('fetched_at')]
        if stamps:
            summary += ' 数据获取时间：' + datetime.fromtimestamp(min(stamps)).isoformat(sep=' ', timespec='seconds')
            summary += f"；缓存命中 {sum(bool(item.get('hit')) for item in info['dataset_cache'])}/{len(info['dataset_cache'])}。"
        return summary

    def _show_failure(self, query, error, is_download, url):
        self.state['stream_failed'] = True
        self.status.set('查询失败；保留已核实的部分结果，不能据此判断完整命中或确认没有 RES。')
        self.finish()
        if is_download:
            prompt = ('完整数据下载失败。网页最多覆盖 250 ly，保存的 HTML 只能用于对应有限半径。是否打开网页？'
                      if url in (tool.PAIRS_URL, tool.SITES_URL) else
                      'EDTools 页面下载失败。是否打开对应网页？在浏览器保存 HTML 后，点击“导入 PvE 网页”继续查询。')
            if messagebox.askyesno('EDTools 下载失败',
                self.app.localizer.tr(prompt)
                + '\n\n' + error, parent=self.win):
                webbrowser.open(tool.page_url(query) if url in (tool.PAIRS_URL, tool.SITES_URL) else url)
        else:
            messagebox.showerror('查询失败', error, parent=self.win)
        self.tracker.finish(False)

    def export(self):
        if not self.state['rows']:
            messagebox.showinfo('提示', '暂无结果', parent=self.win)
            return
        path = filedialog.asksaveasfilename(parent=self.win, defaultextension='.csv', filetypes=[('CSV', '*.csv')])
        if path:
            with open(path, 'w', encoding='utf-8-sig', newline='') as file:
                writer = csv.writer(file)
                write_csv_provenance(writer, len(self.columns), self.app.localizer.language)
                writer.writerow([self.app.localizer.tr(label) for _, label in self.columns])
                writer.writerows([self.app.localizer.tr(self.result_value(row, key))
                                   for key, _ in self.columns] for row in self.state['rows'])

    def copy_target(self, event=None):
        self.copy_system(1)

    def copy_system(self, column):
        copy_result(self.win, self.tree, self.columns[column][0])

    def sync_mode(self, *args):
        res_mode = self.variables['min_factions'].get() == '0'
        mission_only = ('min_federation', 'min_empire', 'source_faction',
                        'source_controller', 'power_scope', 'source_pad', 'source_station_max_ls')
        readonly = ('min_factions', 'min_federation', 'min_empire', 'power_scope', 'source_pad')
        for key in mission_only:
            self.control_widgets[key].configure(state='disabled' if res_mode else 'readonly' if key in readonly else 'normal')
        self.control_widgets['site_type'].configure(state='readonly' if res_mode else 'disabled')
        self.action_widgets['cnb_fallback'].configure(state='normal')
        for button in (self.import_button, self.page_button):
            button.configure(state='disabled' if res_mode else 'normal')

    def dispose(self, event):
        if event.widget is self.win:
            self.stop.set()
            self.variables['min_factions'].trace_remove('write', self._mode_trace)
            # Debug/accessor attributes must not leave window -> child -> window
            # cycles whose Tk variables might be collected by a worker thread.
            self.faction_boxes.clear()
            self.control_widgets.clear()
            self.action_widgets.clear()
            self.win.criteria = self.win.control_widgets = None
            self.win.result_tree = self.win.search_state = self.win.faction_feedback = None
            self.win.session_variables = {}
            self.app.localizer.callbacks.discard(self.render_catalog)
            self.win.catalog_action = self.win.catalog_state = None
