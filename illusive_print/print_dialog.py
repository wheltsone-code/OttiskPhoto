"""Per-job printer settings and confirmation; workers never touch Tk."""
import queue
from dataclasses import replace
from uuid import uuid4
import tkinter as tk
from tkinter import ttk
from .i18n import filedialog, messagebox, localize_tree
from pathlib import Path

from .color_management import OutputProfile, ProfileStore, installed_profiles
from .core import page_count, page_items, effective_ppi
from .metadata import APP_NAME, set_icon
from .print_job import PrintJob, PrintSnapshot
from .widgets import CapsuleButton, RoundedCombo, FoldSection
from .windows_print import WindowsPrinter
from .diagnostics import record

PRINTER_COLOR = "Цветом управляет принтер"
APP_COLOR = f"Цветом управляет {APP_NAME}"


class PrintDialog:
    def __init__(self, app, backend=None, store=None, *, setup_only=False, layout=None):
        self.app = app
        self.setup_only=setup_only
        self._query=None
        self._query_generation=0
        self._needs_apply=False
        self.project = app.active_project
        self.token = uuid4().hex
        self.managed = False
        self.snapshot = PrintSnapshot.capture(app.photos, layout or app.layout, app.correction, app.page)
        self.backend, self.store = backend or WindowsPrinter(), store or ProfileStore()
        self.job, self.settings, self.paper = PrintJob(), None, None
        self.inspection_error = ''
        self._confirming = False
        self._poll_job = None
        self.profile = None
        self.window = tk.Toplevel(app.root)
        self.window.title(f"Печать — {APP_NAME}")
        set_icon(self.window)
        self.window.transient(app.root)
        self.window.resizable(False, False)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.bind("<Destroy>", self.destroyed, add=True)
        self.window.bind("<Return>", lambda e: self.confirm())
        self.window.bind("<Escape>", lambda e: self.close())
        box = ttk.Frame(self.window, padding=18)
        box.pack(fill="both", expand=True)
        box.columnconfigure(1, weight=1)
        self.printer_var = tk.StringVar()
        self.color_var = tk.StringVar(value=PRINTER_COLOR)
        options = self.project.print_options
        self.scope_var = tk.StringVar(value=options.get('scope',"Все листы"))
        self.ppi_var = tk.StringVar(value=options.get('ppi',app.output_ppi_var.get()))
        self.icc_var = tk.StringVar()
        self.summary_var = tk.StringVar()
        self.problem_var = tk.StringVar()
        self.progress_var = tk.StringVar()
        for row, label in enumerate(("Принтер", "Разрешение вывода", "Объём печати", "Управление цветом")):
            ttk.Label(box, text=label).grid(row=row, column=0, sticky="w", padx=(0, 10), pady=4)
        self.printer_combo = RoundedCombo(box, self.printer_var, (), width=34)
        self.printer_combo.grid(row=0, column=1, sticky="ew")
        self.ppi_combo = RoundedCombo(box, self.ppi_var, ("300", "600"), width=34)
        self.ppi_combo.grid(row=1, column=1, sticky="ew")
        scopes = ("Все листы", "Текущий лист")
        if self.snapshot.layout.duplex:
            scopes += ("Только лицевые стороны", "Только оборотные стороны", "Обороты в обратном порядке")
        if self.scope_var.get() not in scopes:self.scope_var.set(scopes[0])
        self.scope_combo = RoundedCombo(box, self.scope_var, scopes, width=34)
        self.scope_combo.grid(row=2, column=1, sticky="ew")
        self.color_combo = RoundedCombo(box, self.color_var, (PRINTER_COLOR, APP_COLOR), width=34)
        self.color_combo.grid(row=3, column=1, sticky="ew")
        self.properties_button = CapsuleButton(box, text="Свойства принтера…", command=self.properties)
        self.properties_button.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(7, 5))
        self.icc_box = ttk.Frame(box)
        self.icc_box.grid(row=5, column=0, columnspan=2, sticky="ew")
        self.profile_paths = {}
        self.profile_combo = RoundedCombo(self.icc_box, self.icc_var, tuple(self.profile_paths), width=42)
        self.profile_combo.pack(fill="x", pady=3)
        CapsuleButton(self.icc_box, text="Выбрать ICC из файла…", command=self.choose_profile).pack(fill="x")
        self.profile_hint = tk.StringVar()
        ttk.Label(self.icc_box, textvariable=self.profile_hint, wraplength=490, style="Muted.TLabel").pack(anchor="w", pady=4)
        edge_hint = ("Поля 0 мм: драйвер может обрезать край, а «Без полей» может увеличить изображение. "
                     if self.snapshot.layout.mode == "exact" and self.snapshot.layout.margin == 0
                     else "Для точных размеров отключите «Без полей». ")
        warning = (edge_hint +
                   "Приложение печатает в масштабе 100%; драйвер может обрезать края листа.\n"
                   "«Без полей», внутреннее увеличение и цветокоррекцию драйвера проверить нельзя — задайте их вручную в свойствах.")
        warning += (' При управлении цветом принтером выберите в драйвере «Согласование с драйвером» или ICM. '
                    '«Нет» используйте только при преобразовании через выходной ICC в программе.')
        if self.snapshot.layout.duplex:
            edge='короткому' if self.snapshot.layout.binding_edge=='short' else 'длинному'
            warning = (f"Для печати одним заданием включите в свойствах двустороннюю печать с переворотом по {edge} краю. "
                       "Если драйвер не разрешает её для выбранной бумаги, печатайте лицевые и оборотные стороны отдельно. " + warning)
        self.details=FoldSection(box,'Подробности',opened=False)
        self.details.grid(row=14,column=0,columnspan=2,sticky='ew',pady=(5,0))
        ttk.Label(self.details.body,text=warning,wraplength=490,style='Muted.TLabel').pack(fill='x')
        self.details_var=tk.StringVar()
        ttk.Label(self.details.body,textvariable=self.details_var,wraplength=490,style='Muted.TLabel').pack(fill='x',pady=4)
        ttk.Label(box, textvariable=self.problem_var, foreground="#ad275b", wraplength=505).grid(row=7, column=0, columnspan=2, sticky="w")
        ttk.Separator(box).grid(row=8, column=0, columnspan=2, sticky="ew", pady=8)
        ttk.Label(box, textvariable=self.summary_var, wraplength=505, font=("Segoe UI", 10, "bold")).grid(row=9, column=0, columnspan=2, sticky="w")
        ttk.Label(box, textvariable=self.progress_var, wraplength=505).grid(row=10, column=0, columnspan=2, sticky="w", pady=8)
        controls = ttk.Frame(box)
        controls.grid(row=11, column=0, columnspan=2, sticky="ew")
        self.override_box = ttk.Frame(self.details.body)
        self.override_box.pack(fill='x',pady=(6,0))
        self.return_properties_button = CapsuleButton(self.override_box, text='Вернуться в свойства', command=self.properties)
        self.return_properties_button.pack(side='left', padx=(0, 5))
        self.override_button = CapsuleButton(self.override_box, text='Печатать с настройками драйвера', command=self.confirm_override)
        self.override_button.pack(side='right')
        self.cancel_button = CapsuleButton(controls, text="Отмена", command=self.close)
        self.cancel_button.pack(side="left")
        self.confirm_button = CapsuleButton(controls, text="Печатать", style="Accent.TButton", command=self.confirm)
        self.confirm_button.pack(side="right")
        self.apply_button=CapsuleButton(self.details.body,text='Применить бумагу и поля',command=self.apply_driver_layout)
        self.apply_button.pack(fill='x',pady=(5,0))
        self.inputs = (self.printer_combo, self.ppi_combo, self.scope_combo, self.color_combo, self.properties_button, self.profile_combo)
        self.printer_var.trace_add("write", self.printer_changed)
        self.color_var.trace_add("write", self.color_changed)
        self.icc_var.trace_add("write", self.profile_changed)
        self.ppi_var.trace_add("write", self.update_summary)
        self._side_scope = self.current in ('fronts', 'backs', 'backs_reverse')
        self.scope_var.trace_add("write", self.scope_changed)
        self._discovery = None
        if isinstance(self.backend, WindowsPrinter):
            from .printer_settings import QUERIES
            self.printer_combo.configure(state='disabled')
            self.inspection_error = 'Получение параметров принтера…'
            self._discovery = QUERIES.submit(self._available, self.backend)
            self.window.after(20, self._load_printers)
        else:
            self._load_printers()
        self.color_changed()
        if setup_only:
            self.window.title(app.display_text('Поля принтера'))
            self.confirm_button.configure(text='Готово',command=self.apply_driver_layout)
            self.window.bind('<Return>',lambda e:self.apply_driver_layout())
            for child in box.grid_slaves():
                if int(child.grid_info()['row']) in (1,2,3,5,14):child.grid_remove()
        self.window._owned_variables=[v for v in vars(self).values() if isinstance(v,tk.Variable)]
        self.window.grab_set()
        self._poll_job = self.window.after(70, self.poll)
        localize_tree(self.window)

    @staticmethod
    def _available(backend):
        names = backend.printers()
        return names, backend.default() if names else ""

    def _load_printers(self):
        if self._discovery and not self._discovery.done():
            self.window.after(40, self._load_printers)
            return
        try:
            printers, default = self._discovery.result() if self._discovery else self._available(self.backend)
        except Exception as error:
            self.inspection_error = str(error)
            self.update_summary()
            return
        if not printers:
            self.inspection_error = "В Windows нет доступных принтеров. Установите драйвер и откройте диалог заново."
            self.update_summary()
            return
        self.printer_combo.values = tuple(printers)
        self.printer_combo.configure(state='normal')
        options = self.project.print_options
        previous = options.get('printer', default)
        self.printer_var.set(previous if previous in printers else printers[0])
        saved = options.get('devmode')
        if saved and self.printer_var.get()==options.get('printer') and not isinstance(self.backend,WindowsPrinter):
            from .windows_print import restore_devmode
            try:
                self.settings=restore_devmode(saved,self.settings)
                self.inspect_current()
            except (ValueError,TypeError,AttributeError):pass
        self.color_var.set(options.get('colour',PRINTER_COLOR))
        if options.get('icc'):self.icc_var.set(options['icc'])

    def destroyed(self, event):
        if event.widget == self.window:
            if self._discovery:self._discovery.cancel()
            if self._query:self._query.cancel()
            if not self.managed:self.job.cancel()
            if self._poll_job:
                self.window.after_cancel(self._poll_job)
                self._poll_job = None

    @property
    def current(self):
        if self.scope_var.get() == 'Только лицевые стороны':return 'fronts'
        if self.scope_var.get() == 'Только оборотные стороны':return 'backs'
        if self.scope_var.get() == 'Обороты в обратном порядке':return 'backs_reverse'
        return self.scope_var.get() == "Текущий лист"

    def scope_changed(self, *_):
        side_scope = self.current in ('fronts', 'backs', 'backs_reverse')
        if side_scope != self._side_scope and self.printer_var.get():
            self._side_scope = side_scope
            if isinstance(self.backend, WindowsPrinter):
                from .windows_print import save_devmode
                self.query_driver(saved=save_devmode(self.settings) if self.settings is not None else None)
            else:
                self.settings = self.backend.configure(self.printer_var.get(), self.snapshot.driver_layout(self.current))
                self.inspect_current()
        self.update_summary()

    def profile_key(self):
        layout = self.snapshot.layout
        mode = self.backend.profile_mode(self.settings) if self.settings is not None else ""
        return f"{self.printer_var.get()}|{layout.paper_width:g}x{layout.paper_height:g}|{layout.mode}|{mode}"

    def printer_changed(self, *_):
        self.problem_var.set("")
        self.settings, self.paper, self.inspection_error = None, None, ''
        self.app.preview_driver_margins=None
        if isinstance(self.backend,WindowsPrinter):
            options=self.project.print_options
            saved=options.get('devmode') if options.get('printer')==self.printer_var.get() else None
            self.query_driver(saved=saved)
            return
        try:
            self.settings = self.backend.configure(self.printer_var.get(), self.snapshot.driver_layout(self.current))
            self.inspect_current()
        except Exception as error:
            self.inspection_error = str(error)
        self.restore_profile()
        self.update_summary()

    def inspect_current(self):
        self.paper, self.inspection_error = None, ''
        try:
            self.paper = self.backend.inspect(self.printer_var.get(), self.settings)
            self.app.preview_driver_margins=getattr(self.paper,'margins',None)
            if not self.setup_only:self.apply_driver_layout(automatic=True)
            if self.app.preview_driver_margins:self.app.draw_preview(fast=True)
        except Exception as error:
            self.inspection_error = str(error)

    def query_driver(self, *, saved=None, settings=None):
        from .printer_settings import QUERIES,probe
        if self._query:self._query.cancel()
        self._query_generation+=1
        generation=self._query_generation
        self.paper=None
        self.inspection_error='Получение параметров принтера…'
        self._query=QUERIES.submit(probe,self.backend,self.printer_var.get(),self.snapshot.driver_layout(self.current),saved,settings)
        self.update_summary()
        def poll():
            if not self.window.winfo_exists() or generation!=self._query_generation:return
            if not self._query.done():self.window.after(70,poll);return
            try:
                self.settings,self.paper=self._query.result()
                self.inspection_error=''
                self.app.preview_driver_margins=self.paper.margins
                if not self.setup_only:self.apply_driver_layout(automatic=True)
                self.app.draw_preview(fast=True)
                self.restore_profile()
            except Exception as error:self.inspection_error=str(error)
            self.update_summary()
        self.window.after(70,poll)

    def apply_driver_layout(self,automatic=False):
        if self.paper is None or self.settings is None or self.managed:return 'break'
        from .windows_print import same_paper,save_devmode,compatible_paper
        from .printer_settings import binding_for
        app=self.app
        try:
            app._margin_query_key=None
            if app._margin_query:app._margin_query.cancel()
            raw=app.read_layout(ignore_printer=True)
            compatible=compatible_paper(raw,self.paper)
            if automatic and not compatible:return 'break'
            if not compatible:
                question=(f'{raw.paper_width:g} × {raw.paper_height:g} мм → '
                          f'{self.paper.width:g} × {self.paper.height:g} мм ({self.paper.name}).\n'
                          'Изменить размер листа и перестроить макет? Размер изделий в точном режиме сохранится.')
                if not messagebox.askyesno('Применить бумагу и поля',question,parent=self.window,default='no'):return 'break'
                w,h=sorted((self.paper.width,self.paper.height))
                app.paper_var.set('Свой размер')
                app.paper_w_var.set(f'{w:.6f}');app.paper_h_var.set(f'{h:.6f}')
                app.orientation_var.set('Альбомная' if self.paper.width>self.paper.height else 'Книжная')
                raw=app.read_layout(ignore_printer=True)
            enabled=self.setup_only or app.printer_margins_var.get()
            app.printer_binding=binding_for(raw,self.paper,require_margins=enabled)
            if enabled:app.printer_margins_var.set(True)
            app.preview_driver_margins=self.paper.margins
            self.project.print_options.update(printer=self.printer_var.get(),devmode=save_devmode(self.settings))
            previous=app._margin_messages.pop(self.project.uid,None)
            if previous and app.status_var.get()==previous:app.status_var.set('')
            app.refresh()
            if app.layout is None:raise ValueError(app.status_var.get())
            self.snapshot=PrintSnapshot.capture(app.photos,app.layout,app.correction,app.page)
            self._needs_apply=False
            self.update_summary()
            if self.setup_only and not automatic:self.close()
        except Exception as error:
            self._needs_apply=True
            self.inspection_error=str(error)
            self.problem_var.set(str(error))
        return 'break'

    def format_problem(self):
        if self._needs_apply:
            return self.inspection_error or 'Не удалось подготовить макет для выбранного принтера.'
        if self.paper is not None:
            return self.paper.mismatch(self.snapshot.driver_layout(self.current))
        w, h = self.snapshot.layout.page_size
        return f'Макет: {w:g} × {h:g} мм.\nФормат бумаги драйвера не подтверждён. {self.inspection_error}'

    def restore_profile(self):
        path = self.store.get(self.profile_key())
        self.icc_var.set(str(path) if path else "")

    def properties(self):
        if self.job.state in ("queued", "preparing", "sending", "sent") or self.settings is None:
            return
        try:
            returned = self.backend.properties(self.window.winfo_id(), self.printer_var.get(), self.settings)
            if returned is not None:
                self.settings = returned
                if isinstance(self.backend,WindowsPrinter):self.query_driver(settings=returned)
                else:
                    self.inspect_current()
                    self.restore_profile()
        except Exception as error:
            self.inspection_error = str(error)
            self.paper = None
        self.update_summary()

    def choose_profile(self):
        if self.job.state in ("queued", "preparing", "sending", "sent"):
            return
        path = filedialog.askopenfilename(parent=self.window, title="Выбрать выходной ICC",
                                          filetypes=[("Цветовые профили", "*.icc *.icm")])
        if path:
            self.icc_var.set(path)

    def color_changed(self, *_):
        if self.color_var.get() == APP_COLOR:
            if not self.profile_paths:
                self.profile_paths = {f"{p.name} · {p.parent}": p for p in installed_profiles()}
                self.profile_combo.values = tuple(self.profile_paths)
            self.icc_box.grid()
        else:
            self.icc_box.grid_remove()
        self.profile_changed()

    def profile_changed(self, *_):
        self.profile = None
        self.profile_hint.set("")
        if self.color_var.get() == APP_COLOR:
            path = self.profile_paths.get(self.icc_var.get(), Path(self.icc_var.get()))
            try:
                self.profile = OutputProfile.read(path)
                self.profile_hint.set(self.profile.name + " · вручную отключите цветокоррекцию в свойствах драйвера.")
            except ValueError as error:
                self.profile_hint.set("Выберите пригодный RGB ICC заново. " + str(error))
        self.update_summary()

    def update_summary(self, *_):
        if not hasattr(self, "confirm_button"):
            return
        layout = self.snapshot.layout
        count = page_count(self.snapshot.photos, layout)
        scope = f"текущий лист {self.snapshot.current_page + 1} из {count}" if self.current else f"все листы: {count}"
        if layout.duplex:
            scope=(f"текущий лист {self.snapshot.current_page//2+1} из {count//2} · 2 стороны" if self.current else f"все листы: {count//2} · {count} сторон")
        if self.current in ('fronts', 'backs', 'backs_reverse'):
            scope=f'{self.scope_var.get()} · {len(self.snapshot.pages(self.current))} листов'
        dimensions = (self.paper.width, self.paper.height) if self.paper else layout.page_size
        orientation = "альбомная" if dimensions[0] > dimensions[1] else "книжная"
        icc = f" · ICC: {self.profile.name}" if self.profile else " · sRGB"
        number=lambda v:f'{v:.2f}'.rstrip('0').rstrip('.')
        driver_size = (f'{self.paper.name + " " if self.paper.name else ""}({number(self.paper.width)} × {number(self.paper.height)} мм)'
                       if self.paper else 'Формат бумаги драйвера не подтверждён')
        self.summary_var.set(f"{self.printer_var.get() or 'Принтер не выбран'} · Бумага: {driver_size} · "
                             f"{orientation} · {self.ppi_var.get()} ppi · {scope} · "
                             f"{self.snapshot.prints(self.current)} отпечатков\nМакет: {layout.paper_width:g} × {layout.paper_height:g} мм\n{self.color_var.get()}{icc}")
        if self.paper and (self.paper.width < layout.paper_width - .1 or self.paper.height < layout.paper_height - .1):
            self.summary_var.set(self.summary_var.get() + '\nКрая макета могут быть обрезаны')
        warning=''
        if self.paper and not self.setup_only:
            from .production_geometry import clipping_warning
            warning=clipping_warning(self.snapshot.photos,layout,self.paper,self.snapshot.current_page if self.current else None)
            if warning:self.summary_var.set(self.summary_var.get()+'\n'+warning)
        self.details_var.set(self.summary_var.get())
        if self.setup_only:
            margins=' / '.join(f'{v:.2f}' for v in self.paper.margins.values()) if self.paper and self.paper.margins else '—'
            self.summary_var.set(f'Бумага: {driver_size}\nПоля: {margins} мм')
        else:
            self.summary_var.set(f'{self.printer_var.get()}\n{driver_size} · {orientation}\n'
                f'{scope} · {self.snapshot.prints(self.current)} отпечатков · {self.ppi_var.get()} ppi')
        mismatch = self.format_problem()
        if self.setup_only:
            mismatch='' if self.paper is not None and self.paper.margins is not None else self.inspection_error
        self.problem_var.set(mismatch)
        if self.current in ('fronts', 'backs', 'backs_reverse') and not mismatch:
            self.problem_var.set('Ручной переворот: сначала напечатайте лицевые стороны. Дождитесь окончания печати, '
                'переверните стопу и загрузите её для печати на чистой стороне. Выберите порядок оборотов по порядку подачи стопы. '
                'Перед тиражом проверьте направление подачи на одном листе.')
        if warning and not mismatch and layout.mode in ('exact','repeat','booklet','postcard'):
            self.problem_var.set('Часть изображения или меток находится за границей печати.')
        if mismatch and not self.setup_only:
            self.override_box.pack(fill='x',pady=(6,0))
            self.apply_button.pack(fill='x',pady=(5,0))
        else:
            self.override_box.pack_forget()
            self.apply_button.pack_forget()
        valid = self.settings is not None and self.paper is not None and not mismatch
        valid &= self.color_var.get() != APP_COLOR or self.profile is not None
        valid &= self.job.state not in ("queued", "preparing", "sending", "sent")
        self.confirm_button.configure(state="normal" if valid else "disabled")
        manual_valid = (self.settings is not None and self.job.state not in ('queued', 'preparing', 'sending', 'sent')
                        and (self.color_var.get() != APP_COLOR or self.profile is not None))
        if self._query and not self._query.done():manual_valid=False
        if self.app.printer_margins_var.get() and mismatch:manual_valid=False
        self.override_button.configure(state='normal' if manual_valid else 'disabled')
        ready=self.settings is not None and self.job.state=='idle' and (self._query is None or self._query.done())
        self.return_properties_button.configure(state='normal' if ready else 'disabled')
        self.properties_button.configure(state='normal' if ready else 'disabled')
        if hasattr(self,'apply_button'):
            self.apply_button.configure(state='normal' if self.paper is not None and self.settings is not None and self.job.state=='idle' else 'disabled')
        if self.setup_only:
            self.override_box.pack_forget()
            self.confirm_button.configure(state='normal' if self.paper is not None and self.paper.margins is not None else 'disabled')
        record('printer.summary', printer=self.printer_var.get(), summary=self.summary_var.get(), problem=mismatch)

    def confirm_override(self):
        return self.confirm(manual=True)

    def confirm(self, manual=False):
        if self.setup_only:return self.apply_driver_layout()
        if self._confirming or self.managed or self.job.state in ("queued", "preparing", "sending", "sent"):
            return "break"
        self.update_summary()
        if (self.override_button if manual else self.confirm_button).cget("state") == "disabled":
            return "break"
        # Recheck at the last boundary; changing global driver defaults cannot
        # silently alter this captured per-job DEVMODE.
        try:
            if not isinstance(self.backend,WindowsPrinter):self.inspect_current()
            mismatch = self.format_problem()
            if mismatch and not manual:
                self.problem_var.set(mismatch)
                self.update_summary()
                return "break"
            if manual:
                self._confirming = True
                warning = mismatch + '\nПечать с настройками текущего задания драйвера: масштаб 100%, без подгонки.'
                if self.paper and (self.paper.width < self.snapshot.layout.paper_width - .5
                                   or self.paper.height < self.snapshot.layout.paper_height - .5):
                    warning += '\nБумага меньше макета: края изображения могут быть обрезаны.'
                elif not self.paper:
                    warning += '\nРазмер бумаги неизвестен: возможна обрезка краёв.'
                try:
                    accepted = messagebox.askyesno('Печатать с настройками драйвера', warning, parent=self.window, default='no')
                finally:
                    self._confirming = False
                if not accepted:
                    return 'break'
            profile = OutputProfile.read(self.profile.path) if self.color_var.get() == APP_COLOR else None
            if profile:
                self.store.put(self.profile_key(), profile.path)
        except Exception as error:
            self.problem_var.set(str(error))
            return "break"
        self.app.output_ppi_var.set(self.ppi_var.get())
        try:
            from .windows_print import save_devmode
            print_options=dict(printer=self.printer_var.get(),ppi=self.ppi_var.get(),
                scope=self.scope_var.get(),colour=self.color_var.get(),icc=self.icc_var.get(),
                devmode=save_devmode(self.settings))
            task = self.app.output_manager.submit_print(self.project.uid,self.project.name,self.snapshot,
                self.current,int(self.ppi_var.get()),self.backend,self.printer_var.get(),self.settings,
                profile,manual=manual,token=self.token)
            self.settings = task.settings
            self.job = task.job
            self.task = task
            self.managed = True
            self.project.print_options=print_options
        except Exception as error:
            self.problem_var.set(str(error));return 'break'
        if self.managed:
            self.confirm_button.configure(state="disabled")
            self.override_button.configure(state='disabled')
            self.return_properties_button.configure(state='disabled')
            for widget in self.inputs:
                widget.configure(state="disabled")
            self.progress_var.set("Подготовка листов…")
            if self._poll_job:self.window.after_cancel(self._poll_job);self._poll_job=None
            self.window.grab_release()
            self.window.withdraw()
            self.app._print_dialog=None
            dialogs=getattr(self.app,'_submitted_dialogs',[])
            # Keep a small UI-owned history; never let a worker own Tk objects.
            for previous in list(dialogs[:-15]):
                if previous.job.state in ('sent','error','cancelled'):
                    if previous.window.winfo_exists():previous.window.destroy()
                    dialogs.remove(previous)
            dialogs.append(self);self.app._submitted_dialogs=dialogs
            self.app.render_project_tabs()
        return "break"

    def poll(self):
        self._poll_job = None
        if not self.window.winfo_exists():
            return
        while True:
            try:
                kind, text = self.job.events.get_nowait()
            except queue.Empty:
                break
            self.progress_var.set(text)
            if kind == "sending":
                self.cancel_button.configure(state="disabled")
            elif kind in ("sent", "error", "cancelled"):
                self.app.status_var.set(text)
                self.cancel_button.configure(text="Закрыть", state="normal")
                if kind != "sent":
                    for widget in self.inputs:
                        widget.configure(state="normal")
                    self.update_summary()
                if kind == "error":
                    messagebox.showerror("Ошибка прямой печати", text + "\nАвтоматическая повторная отправка не выполняется.", parent=self.window)
        self._poll_job = self.window.after(70, self.poll)

    def close(self):
        if self.managed:
            self.window.destroy()
            return 'break'
        if self.job.state == "preparing":
            if self.job.cancel():
                self.progress_var.set("Отмена подготовки… Задание не будет создано.")
            return "break"
        if self.job.state == "sending":
            self.progress_var.set("Передача задания Windows уже началась. Дождитесь результата.")
            return "break"
        self.window.grab_release()
        self.window.destroy()
        self.app._print_dialog = None
        self.app.refresh()
        return "break"
