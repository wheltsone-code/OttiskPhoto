"""Tk adapter for independent project models and a single active editor."""
from collections import OrderedDict
from contextlib import contextmanager
from copy import deepcopy
import queue
import threading
import tkinter as tk
from tkinter import ttk, simpledialog

from PIL import Image, ImageTk, ImageOps

from .i18n import localize_tree, messagebox
from .projects import Project, PROJECT_FIELDS, SessionStore, project_data
from .preview import PreviewRenderer, load_preview_source
from .color_management import for_display
from .resources import memory_snapshot, MiB
from .widgets import CapsuleButton, RoundedCombo, FoldSection, CheckMark, LockButton, TickScale


class ProjectTab(CapsuleButton):
    """Use the existing capsule style with a separate close target."""
    _literal_text = True

    def redraw(self):
        super().redraw()
        width, height = self.winfo_width(), self.winfo_height()
        if width < 2 or height < 2:return
        for item in self.find_all():
            if self.type(item) == 'text':self.delete(item)
        caption = self.text
        if self.label_font.measure(caption) > width-48:
            while caption and self.label_font.measure(caption+'…') > width-48:
                caption = caption[:-1]
            caption += '…'
        self.create_text(14, height/2, text=caption, anchor='w', fill='#24242c', font=self.label_font)
        self.create_text(width-17, height/2, text='×', fill='#77717a', font=self.label_font)


class SessionWriter:
    """Latest-only disk writes; JSON snapshots supplied by Tk contain no widgets."""
    def __init__(self, store):
        self.store = store
        self.pending = queue.Queue(maxsize=1)
        self.errors = queue.Queue()
        self.thread = threading.Thread(target=self._run, name='OttiskSession', daemon=True)
        self.thread.start()

    def submit(self, projects, active, clean=False):
        # Serialize on the UI thread, before any project can be edited again.
        import json
        text = json.dumps(dict(schema=1, clean=clean, active=active,
            projects=[project_data(p) for p in projects]), ensure_ascii=False, allow_nan=False)
        try: self.pending.get_nowait(); self.pending.task_done()
        except queue.Empty: pass
        self.pending.put((text, clean))

    def _run(self):
        while True:
            text, clean = self.pending.get()
            if text is None:self.pending.task_done();return
            try:
                self.store.write(text)
            except OSError as error: self.errors.put(str(error))
            finally: self.pending.task_done()
            if clean: return

    def stop(self):
        try:self.pending.get_nowait();self.pending.task_done()
        except queue.Empty:pass
        self.pending.put((None,True))


@contextmanager
def quiet_variables(variables):
    """Temporarily detach Tcl traces without deleting their Python commands."""
    traces = []
    try:
        for var in variables:
            for mode, command in var.trace_info():
                var._tk.call('trace', 'remove', 'variable', var._name, mode, command)
                traces.append((var, mode, command))
        yield
    finally:
        for var, mode, command in reversed(traces):
            var._tk.call('trace', 'add', 'variable', var._name, mode, command)


class WorkspaceMixin:
    def init_workspace(self):
        from .output_tasks import OutputManager
        self.output_manager = OutputManager()
        self.projects = []
        self.active_project = None
        self._project_switching = False
        self._thumb_cache = OrderedDict()
        self._tab_drag = None
        self._tab_caption_key = None
        self._session_store = SessionStore()
        self._session_writer = SessionWriter(self._session_store)
        self._project_variables = {key: value for key, value in vars(self).items()
            if isinstance(value, tk.Variable) and key not in ('language_var', 'unit_var')}
        self._project_variables.update({'bleed_'+str(i): v for i, v in enumerate(self.bleed_vars)})
        self.active_project = Project(self.display_text('Проект')+' 1')
        self.projects.append(self.active_project)
        self.capture_project()
        self._empty_project = self.active_project.duplicate('')
        # Insert the strip directly below the existing header.
        for child in self.root.grid_slaves():
            info = child.grid_info()
            if int(info.get('row', 0)) >= 1: child.grid_configure(row=int(info['row'])+1)
        self.root.rowconfigure(1, weight=0); self.root.rowconfigure(2, weight=1)
        self._build_project_tabs()
        self.render_project_tabs()
        for shortcut, callback in (
            ('<Control-n>', self.new_project), ('<Control-o>', self.add_dialog),
            ('<Control-w>', self.close_project), ('<Control-p>', self.print_order),
            ('<Control-Tab>', lambda: self.cycle_project(1)),
            ('<Control-Shift-Tab>', lambda: self.cycle_project(-1)),
            ('<Control-ISO_Left_Tab>', lambda: self.cycle_project(-1)),
        ):
            self.root.bind(shortcut, lambda event, action=callback: (action(), 'break')[1])
        self.root.protocol('WM_DELETE_WINDOW', self.close_workspace)
        self._output_poll_job = self.root.after(80, self.poll_output)
        self._autosave_job = self.root.after(1500, self.autosave_session)
        self._recovering = self._session_store.path.exists()
        self._recovery_job = None
        if self._recovering:
            results = queue.SimpleQueue()
            store = self._session_store
            def read_session():
                try:
                    results.put(store.load(recovery_only=True))
                except Exception as error:
                    results.put(error)
            threading.Thread(target=read_session, daemon=True, name='OttiskRecovery').start()
            def check_session():
                if results.empty():
                    self._recovery_job = self.root.after(50, check_session)
                    return
                self._recovery_job = None
                previous = results.get()
                if isinstance(previous, Exception):
                    self.status_var.set('Не удалось восстановить сессию / Could not restore session: '+str(previous))
                elif previous and any(p.photos for p in previous[0]):
                    self.offer_session(previous, preserve_current=True)
                self._recovering = False
            self._recovery_job = self.root.after(150, check_session)

    def _build_project_tabs(self):
        strip = self.tab_strip = ttk.Frame(self.root, padding=(10, 0, 10, 5))
        strip.grid(row=1, column=0, sticky='ew'); strip.columnconfigure(0, weight=1)
        self.tab_canvas = tk.Canvas(strip, height=32, bg='#ffffff', highlightthickness=0)
        self.tab_canvas.grid(row=0, column=0, sticky='ew')
        self.tab_arrows = ttk.Frame(strip)
        for step,sign in ((-1,"‹"),(1,"›")):
            CapsuleButton(self.tab_arrows,text=sign,width=3,height=28,
                          command=lambda d=step:self.tab_canvas.xview_scroll(d,"pages")).pack(side="left")
        def fit_tabs(event=None):
            bounds = self.tab_canvas.bbox("all")
            if not bounds:
                return
            self.tab_canvas.configure(scrollregion=bounds)
            if bounds[2] > strip.winfo_width()-20:
                self.tab_arrows.grid(row=0,column=1)
            else:
                self.tab_arrows.grid_remove()
                self.tab_canvas.xview_moveto(0)
        strip.bind("<Configure>",fit_tabs)
        self.tab_inner = ttk.Frame(self.tab_canvas)
        self.tab_canvas.create_window((0, 0), window=self.tab_inner, anchor='nw')
        self.tab_inner.bind('<Configure>',fit_tabs)
        self.tab_canvas.bind('<MouseWheel>', lambda e: self.tab_canvas.xview_scroll(-1 if e.delta>0 else 1, 'units'))
        self.queue_button = CapsuleButton(self.top_bar, text='Очередь', width=14, height=28, command=self.show_output_queue)
        self.queue_button.pack(side='right',padx=8)
        if self.explorer_drop:
            from .file_drop import ExplorerDrop
            self.tab_drop = ExplorerDrop(self.root, self.drop_on_tabs, register_root=False)
            self.tab_drop.register(self.tab_canvas); self.tab_drop.register(self.tab_inner)

    def capture_project(self):
        if self.active_project is None: return
        project = self.active_project
        project.photos = self.photos
        project.settings = {k: v.get() for k, v in self._project_variables.items()}
        project.settings['_inspector'] = (self.tool_tab,self.color_tab,dict(self.tool_scroll),self.scope_override)
        project.settings['_sections'] = {k: v.opened for k,v in vars(self).items() if isinstance(v, FoldSection)}
        try:project.settings['_scroll'] = [self.library_canvas.yview()[0], self.settings_canvas.yview()[0]]
        except tk.TclError:pass  # Root Destroy runs after its child canvases.
        project.state = {key: getattr(self, key) for key in PROJECT_FIELDS if hasattr(self, key)}
        project.renderer = self._preview_renderer
        project.preview_key = self._preview_ready_key

    def _leave_project(self):
        if self._drag: self.end_drag()
        if self._curves_editor:
            self._curves_editor.window.destroy()
            self._curves_editor = None
        self.preview_before = False
        self.capture_project()
        self.cancel_async_preview()
        if self._refresh_job:
            self.root.after_cancel(self._refresh_job); self._refresh_job = None
        # Close dropdowns before changing their model values.
        def close_popups(widget):
            if not widget.winfo_exists():return
            if isinstance(widget, RoundedCombo) and widget.popup: widget.close()
            for child in widget.winfo_children(): close_popups(child)
        close_popups(self.root)

    def switch_project(self, project):
        if isinstance(project, str): project = next(p for p in self.projects if p.uid == project)
        if project is self.active_project: return
        self._leave_project()
        self._project_switching = True
        try:
            self.active_project = project
            self._sync_output_flags()
            self.photos = project.photos
            for key in PROJECT_FIELDS:
                if key in project.state: setattr(self, key, project.state[key])
                elif key in self._empty_project.state: setattr(self, key, deepcopy(self._empty_project.state[key]))
            for mode, defaults in self._factory_settings.items():
                self._mode_settings[mode] = {**defaults, **self._mode_settings.get(mode, {})}
            with quiet_variables(self._project_variables.values()):
                changed_variables=set()
                for key, var in self._project_variables.items():
                    value=project.settings.get(key,self._empty_project.settings[key])
                    if var.get()!=value:changed_variables.add(var._name)
                    var.set(value)
            self._preview_renderer = project.renderer or PreviewRenderer()
            self._preview_ready_key = getattr(project, 'preview_key', None)
            self._preview_display_structure = None
            self.preview_image = None
            self._target_images.clear()
            self._color_selection = None
            self._booklet_card_key = None
            self._fold_mode = None
            self.repeat_front_combo.values=tuple(self._repeat_sources)
            self.repeat_back_combo.values=('Пустой оборот',*self._repeat_sources)
            self._rebuild_project_library()
            tab,self.color_tab,scrolls,self.scope_override = project.settings.get('_inspector',(0,0,{},None))
            self.tool_scroll = dict(scrolls)
            self.refresh()
            for key, opened in project.settings.get('_sections', {}).items():
                section = getattr(self, key, None)
                if isinstance(section, FoldSection): section.set_open(opened)
            for field in self.unit_fields: field.update_unit_display()
            def sync(widget):
                variable=getattr(widget,'variable',None)
                if isinstance(variable,tk.Variable) and variable._name in changed_variables:
                    if isinstance(widget,(RoundedCombo,TickScale)):widget._sync()
                    elif isinstance(widget,(CheckMark,LockButton)):widget.redraw()
                if hasattr(widget, '_update_translation'):widget._update_translation()
                for child in widget.winfo_children(): sync(child)
            sync(self.root)
            self.show_tool(tab,restore=True)
            scroll = project.settings.get('_scroll', (0, 0))
            self.library_canvas.yview_moveto(scroll[0]); self.settings_canvas.yview_moveto(scroll[1])
        finally: self._project_switching = False
        self.trim_project_previews()
        self.render_project_tabs()

    def remember_thumbnail(self, photo, image):
        if not hasattr(self, '_thumb_cache'): return
        key = self.thumbnail_key(photo)
        self._thumb_cache[key] = image.copy()
        self._thumb_cache.move_to_end(key)
        budget = max(64, min(1024, memory_snapshot().available//(128*1024)))
        while len(self._thumb_cache)>budget: self._thumb_cache.popitem(last=False)

    @staticmethod
    def thumbnail_key(photo):
        try: stat = photo.path.stat(); identity = (stat.st_mtime_ns, stat.st_size)
        except OSError: identity = (0, 0)
        return (str(photo.path), photo.source_page, photo.profile_policy, *identity)

    def _rebuild_project_library(self):
        keys=tuple(self.thumbnail_key(p) for p in self.photos)
        if keys==tuple(getattr(row[0],'_source_key',None) for row in self.thumbnail_widgets):
            with quiet_variables(self.copy_vars):
                for var,photo in zip(self.copy_vars,self.photos):var.set(str(photo.copies))
            for badge,photo in zip(self.curve_badges,self.photos):
                badge.configure(text='Своя кривая' if photo.curve is not None else '')
                badge.grid() if photo.curve is not None else badge.grid_remove()
            self.update_selection()
            return
        for variable, trace in zip(self.copy_vars, self.copy_traces):
            variable.trace_remove('write', trace)
        for row in self.thumbnail_widgets: row[0].destroy()
        for row in self._booklet_cards: row.destroy()
        self._booklet_cards=[]
        self.thumbnail_widgets=[]; self.thumbnail_images=[]; self.curve_badges=[]
        self.copy_vars=[]; self.copy_entries=[]; self.copy_traces=[]; self.copy_buttons=[]
        for index, photo in enumerate(self.photos):
            thumb = self._thumb_cache.get(self.thumbnail_key(photo))
            if thumb is None:
                try: thumb = ImageOps.contain(load_preview_source(photo), (90,72), Image.Resampling.LANCZOS)
                except (OSError, ValueError): thumb = Image.new('RGB', (90,72), '#ded9df')
                self.remember_thumbnail(photo,thumb)
            image = ImageTk.PhotoImage(for_display(thumb), master=self.root)
            self.thumbnail_images.append(image); self._add_thumbnail(index, image)
        if self.photos: self.empty_label.pack_forget()
        else: self.empty_label.pack(fill='x')
        self.update_selection()

    def trim_project_previews(self):
        budget = min(128*MiB, memory_snapshot().available//16)
        used = 0
        for project in [self.active_project, *(p for p in reversed(self.projects) if p is not self.active_project)]:
            if project is None or project.renderer is None or project.renderer.frame is None: continue
            frame = project.renderer.frame
            size = frame.image.width*frame.image.height*4
            used += size
            if project is not self.active_project and used>budget:
                project.renderer = None; project.preview_key = None

    def new_project(self):
        project = self._empty_project.duplicate(self.display_text('Проект')+' '+str(len(self.projects)+1))
        self.projects.append(project); self.switch_project(project)
        return project

    def duplicate_project(self, project=None):
        self.capture_project()
        project = project or self.active_project
        clone = project.duplicate(project.name+' '+self.display_text('(копия)'))
        self.projects.insert(self.projects.index(project)+1, clone); self.switch_project(clone)
        return clone

    def close_project(self, project=None):
        project = project or self.active_project
        if project is self.active_project:self.capture_project()
        if project.photos and not messagebox.askyesno('Закрыть проект',
            'Закрыть проект? Фоновые задания продолжат работу.', parent=self.root): return False
        if getattr(self, '_import_jobs', None):
            for job in self._import_jobs:
                if job.get('project') is project: job['cancel'].set()
        index = self.projects.index(project)
        if project is self.active_project:
            if len(self.projects)==1: self.new_project()
            else: self.switch_project(self.projects[(index+1)%len(self.projects)])
        self.projects.remove(project)
        project.renderer=None
        from .vector_import import retain_prepared_sources
        retain_prepared_sources(self.open_source_paths())
        self.render_project_tabs(); self.autosave_session(reschedule=False)
        return True

    def rename_project(self, project=None):
        project = project or self.active_project
        name = simpledialog.askstring(self.display_text('Переименовать проект'), self.display_text('Название проекта'),
            initialvalue=project.name, parent=self.root)
        if name and name.strip(): project.name=name.strip()[:120]; self.render_project_tabs()

    def cycle_project(self, direction):
        self.switch_project(self.projects[(self.projects.index(self.active_project)+direction)%len(self.projects)])

    def reorder_project(self, project, index):
        self.projects.remove(project); self.projects.insert(max(0,min(index,len(self.projects))),project)
        self.render_project_tabs()

    def render_project_tabs(self):
        marks = self.project_task_marks() if hasattr(self, 'output_manager') else {}
        key = (self.active_project.uid, tuple((p.uid,p.name,marks.get(p.uid,'')) for p in self.projects), self.language_var.get())
        if key == self._tab_caption_key: return
        self._tab_caption_key = key
        for child in self.tab_inner.winfo_children(): child.destroy()
        self.tab_widgets = []
        for project in self.projects:
            active = project is self.active_project
            tab = ProjectTab(self.tab_inner, text=marks.get(project.uid,'')+project.name,
                width=min(27,max(15,len(project.name)+6)), height=30,
                style='Chosen.TButton' if active else 'TButton',
                command=lambda p=project:self.switch_project(p), cursor='hand2')
            tab.pack(side='left', padx=(0,6))
            tab.bind('<Button-1>', lambda e,p=project:self._tab_press(p,e))
            tab.bind('<B1-Motion>', self._tab_motion)
            tab.bind('<ButtonRelease-1>', lambda e,p=project:self._tab_click_release(p,e))
            tab.bind('<Double-Button-1>', lambda e,p=project:self.rename_project(p))
            tab.bind('<Button-3>', lambda e,p=project:self.tab_menu(p,e))
            if hasattr(self,'tab_drop'): self.tab_drop.register(tab)
            from .widgets import ToolTip
            ToolTip(tab,lambda p=project:p.name)
            self.tab_widgets.append((project,tab))
        self.new_project_button = CapsuleButton(self.tab_inner, text='+', width=2, height=30,
            command=self.new_project)
        self.new_project_button.pack(side='left', padx=(0,4))
        if hasattr(self,'tab_drop'):self.tab_drop.register(self.new_project_button)
        if getattr(self, '_tab_reveal_job', None):
            self.root.after_cancel(self._tab_reveal_job)
        def reveal():
            self._tab_reveal_job = None
            if self._closing:
                return
            width = max(1,self.tab_inner.winfo_reqwidth())
            left = self.tab_canvas.canvasx(0)
            for p,widget in self.tab_widgets:
                if p is self.active_project:
                    x = widget.winfo_x()
                    end = x+widget.winfo_width()+40
                    if x<left or end>left+self.tab_canvas.winfo_width():
                        self.tab_canvas.xview_moveto(max(0,min(x,end-self.tab_canvas.winfo_width()))/width)
        self._tab_reveal_job = self.root.after_idle(reveal)

    def _tab_click_release(self, project, event):
        if self._tab_drag and not self._tab_drag[2] and event.x >= event.widget.winfo_width()-30:
            self._tab_drag=None
            self.close_project(project)
        else:self._tab_release(event)

    def _tab_press(self, project, event):
        self._tab_drag=(project,event.x_root,False)

    def _tab_motion(self, event):
        if not self._tab_drag:return
        p,x,_=self._tab_drag
        self._tab_drag=(p,x,abs(event.x_root-x)>5)

    def _tab_release(self, event):
        if not self._tab_drag:return
        project,_,moved=self._tab_drag; self._tab_drag=None
        if moved:
            index=sum(event.x_root>frame.winfo_rootx()+frame.winfo_width()/2 for _,frame in self.tab_widgets)
            old=self.projects.index(project)
            self.reorder_project(project,index-1 if index>old else index)
        else:self.switch_project(project)

    def tab_menu(self, project, event):
        menu=tk.Menu(self.root,tearoff=False)
        for text,callback in (('Новый проект',self.new_project),('Переименовать проект',lambda:self.rename_project(project)),
            ('Дублировать проект',lambda:self.duplicate_project(project)),('Закрыть проект',lambda:self.close_project(project))):
            menu.add_command(label=self.display_text(text),command=callback)
        menu.tk_popup(event.x_root,event.y_root)

    def drop_on_tabs(self, paths):
        self.new_project(); self.drop_paths(paths)

    def _paper_snapshot_before_change(self,identifier,new_size=None):
        preset=self.paper_store.presets.get(identifier)
        super()._paper_snapshot_before_change(identifier,new_size)
        if not preset or new_size==(preset.width,preset.height):return
        for project in self.projects:
            if project is self.active_project:continue
            if project.settings.get('paper_var')==identifier:
                project.settings.update(paper_var='Свой размер',paper_w_var=repr(preset.width),paper_h_var=repr(preset.height))
            for settings in project.state.get('_mode_settings',{}).values():
                if settings.get('paper')==identifier:
                    settings.update(paper='Свой размер',paper_w=repr(preset.width),paper_h=repr(preset.height))

    def offer_session(self, previous, preserve_current=False):
        if self._closing: return
        try:
            if messagebox.askyesno('Восстановление сессии', 'Восстановить проекты после незавершённого сеанса?', parent=self.root):
                if preserve_current and (len(self.projects) > 1 or self.photos or getattr(self, '_import_jobs', None)):
                    self.projects.extend(previous[0])
                    self.render_project_tabs()
                else:
                    self.restore_session(previous)
        finally:self._recovering=False

    def restore_session(self, previous=None):
        previous = previous or self._session_store.load()
        if previous is None:return
        projects,active,_=previous
        self._leave_project(); self.projects=projects
        self.switch_project(next((p for p in projects if p.uid==active),projects[0]))
        missing=[name for p in projects for name in p.missing]
        if missing: messagebox.showwarning('Недоступные исходные файлы', '\n'.join(missing[:20]),parent=self.root)

    def autosave_session(self, reschedule=True):
        if self._closing:return
        if self._recovering:
            if reschedule:self._autosave_job=self.root.after(1500,self.autosave_session)
            return
        try:
            self.capture_project()
            self._session_writer.submit(self.projects,self.active_project.uid)
            error=self._session_writer.errors.get_nowait()
            self.status_var.set('Не удалось сохранить сессию / Could not save session: '+error)
        except queue.Empty:pass
        except (OSError,ValueError,TypeError) as error:self.status_var.set(str(error))
        if reschedule:self._autosave_job=self.root.after(1500,self.autosave_session)

    def close_workspace(self):
        if any(t.state not in ('sent','done','error','cancelled','blocked') for t in self.output_manager.tasks):
            if not messagebox.askyesno('Закрыть приложение',
                'Есть фоновые задания. Закрытие отменит подготовку; уже переданные Windows задания не отзываются. Закрыть приложение?',parent=self.root):return
        self.output_manager.close()
        self.root.destroy()

    def shutdown_workspace(self):
        self.capture_project()
        try:
            if self._recovering:self._session_writer.stop()
            else:self._session_writer.submit(self.projects,self.active_project.uid,clean=True)
        except (OSError,ValueError,TypeError):pass
        self.output_manager.close()
        for job in getattr(self,'_import_jobs',[]):job['cancel'].set()
        for key in ('_autosave_job','_output_poll_job','_import_poll_job','_recovery_job','_tab_reveal_job'):
            job=getattr(self,key,None)
            if job:self.root.after_cancel(job);setattr(self,key,None)
        self._session_writer.thread.join(timeout=2)
