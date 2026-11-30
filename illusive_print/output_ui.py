"""Main-thread output queue presentation and PDF recovery, owned by jobs."""
from pathlib import Path
import queue
import tkinter as tk
from tkinter import ttk

from .i18n import filedialog, messagebox, localize_tree
from .metadata import APP_NAME, set_icon
from .print_job import PrintSnapshot
from .output_tasks import TERMINAL
from .widgets import CapsuleButton

STATES = {
    'queued':'Ожидает', 'preparing':'Подготовка', 'sending':'Передача в Windows',
    'saving':'Запись PDF', 'sent':'Передано спулеру; физическая печать не подтверждена',
    'done':'PDF сохранён', 'error':'Ошибка', 'cancelled':'Отменено',
    'blocked':'PDF готов; файл назначения недоступен',
    'cancel_requested':'Запрошена отмена в Windows',
}


class OutputUIMixin:
    def update_queue_badge(self):
        pending=sum(t.state not in TERMINAL for t in self.output_manager.tasks)
        errors=any(t.state in ('error','blocked') and not getattr(t,'_noticed',False) for t in self.output_manager.tasks)
        self.queue_button.configure(text='Очередь'+(f' · {pending}' if pending else '')+(' !' if errors else ''))

    def open_source_paths(self):
        return {p.path.resolve() for project in self.projects for p in
                (self.photos if project is self.active_project else project.photos)}

    def project_task_marks(self):
        marks={}
        latest={}
        for task in self.output_manager.tasks:latest[(task.project_id,task.kind)]=task
        for task in self.output_manager.tasks:
            if task.state=='blocked' or (task.state=='error' and latest[(task.project_id,task.kind)] is task):marks[task.project_id]='! '
            elif task.state not in TERMINAL and marks.get(task.project_id)!='! ':marks[task.project_id]='◌ '
        for job in getattr(self,'_import_jobs',[]):marks.setdefault(job['project'].uid,'◌ ')
        return marks

    def _sync_output_flags(self):
        tasks=[t for t in self.output_manager.tasks if t.project_id==self.active_project.uid and t.kind=='pdf']
        self._exporting=any(t.state not in TERMINAL for t in tasks)
        blocked=next((t for t in reversed(tasks) if t.state=='blocked'),None)
        self._pending_pdf=blocked.prepared if blocked else None
        self._active_pdf_task=blocked or (tasks[-1] if tasks else None)

    def _start_export(self, destination):
        if self.layout is None or self._exporting or getattr(self,'_cut_error',None) or getattr(self,'_mark_issues',()):return
        try:
            if Path(destination).resolve() in self.open_source_paths():
                raise ValueError('Нельзя перезаписать исходную фотографию.')
            from .app import export_pdf
            snapshot=PrintSnapshot.capture(self.photos,self.layout,self.correction,self.page)
            task=self.output_manager.submit_pdf(self.active_project.uid,self.active_project.name,snapshot,
                int(self.output_ppi_var.get()),destination,export_pdf,self.display_text(APP_NAME))
        except Exception as error:
            messagebox.showerror('Ошибка экспорта PDF',str(error),parent=self.root);return
        self._active_pdf_task=task
        self._sync_output_flags()
        self.status_var.set('Создание PDF из исходных фотографий…')
        self.render_project_tabs()

    def _poll_export(self):self.poll_output(reschedule=False)

    def poll_output(self,reschedule=True):
        if reschedule:self._output_poll_job=None
        if self._closing:return
        changed=False
        for task in self.output_manager.tasks:
            while True:
                try:kind,text=task.job.events.get_nowait()
                except queue.Empty:break
                task.message=text
            signature=(task.state,task.job.progress,task.message)
            if signature!=getattr(task,'_shown',None):
                if task.state in ('error','blocked') and (not getattr(task,'_shown',None) or task._shown[0]!=task.state):task._noticed=False
                task._shown=signature;changed=True
                if task.project_id==self.active_project.uid:
                    self.status_var.set(task.message or STATES.get(task.state,task.state))
                if task.kind=='pdf' and task.state=='blocked' and task.project_id==self.active_project.uid and not getattr(task,'_recovery_shown',False):
                    task._recovery_shown=True;self.open_pdf_recovery(task)
        if changed:
            self._sync_output_flags()
            self.render_project_tabs()
            self.update_queue_badge()
            if self.layout:
                # Updating job status must not trigger layout or image work.
                valid=bool(self.photos) and not getattr(self,'_cut_error',None) and not getattr(self,'_mark_issues',())
                self._state(self.print_button,valid)
                self._state(self.save_button,valid and not self._exporting and self._pending_pdf is None)
            self.update_output_queue()
        if reschedule:self._output_poll_job=self.root.after(80,self.poll_output)

    def show_output_queue(self):
        for task in self.output_manager.tasks:
            if task.state in ('error','blocked'):task._noticed=True
        self.update_queue_badge()
        if getattr(self,'_queue_window',None) and self._queue_window.winfo_exists():
            self._queue_window.lift();return
        window=self._queue_window=tk.Toplevel(self.root)
        window.title(self.display_text('Очередь заданий'));window.transient(self.root);set_icon(window)
        window.geometry('880x300');window.minsize(650,240)
        box=ttk.Frame(window,padding=12);box.pack(fill='both',expand=True)
        columns=('project','printer','pages','state','progress')
        self.queue_tree=ttk.Treeview(box,columns=columns,show='headings',selectmode='browse',height=7)
        for key,width in zip(columns,(150,140,60,330,90)):
            self.queue_tree.column(key,width=width,stretch=key in ('project','state'))
        self.queue_tree.pack(fill='both',expand=True)
        self.queue_error_var=tk.StringVar(master=window)
        ttk.Label(box,textvariable=self.queue_error_var,wraplength=800,foreground='#ad275b').pack(fill='x',pady=4)
        self.queue_tree.bind('<<TreeviewSelect>>',lambda e:self.queue_selection())
        controls=ttk.Frame(box);controls.pack(fill='x')
        self.queue_cancel_button=CapsuleButton(controls,text='Отменить задание',command=self.cancel_output_task)
        self.queue_cancel_button.pack(side='left')
        self.queue_recovery_button=CapsuleButton(controls,text='Сохранить подготовленный PDF…',command=self.recover_selected_pdf)
        self.queue_recovery_button.pack(side='left',padx=6)
        CapsuleButton(controls,text='Закрыть',command=window.destroy).pack(side='right')
        self.update_output_queue()

    def update_output_queue(self):
        window=getattr(self,'_queue_window',None)
        if not window or not window.winfo_exists():return
        current={t.uid for t in self.output_manager.tasks}
        for uid in self.queue_tree.get_children():
            if uid not in current:self.queue_tree.delete(uid)
        for key,title in zip(('project','printer','pages','state','progress'),('Проект','Принтер','Листов','Состояние','Прогресс')):
            self.queue_tree.heading(key,text=self.display_text(title))
        for task in self.output_manager.tasks:
            values=(task.project_name,task.printer if task.kind=='print' else 'PDF',
                task.sheets,self.display_text(STATES.get(task.state,task.state)),f'{task.job.progress}/{task.job.total}')
            if self.queue_tree.exists(task.uid):self.queue_tree.item(task.uid,values=values)
            else:self.queue_tree.insert('', 'end',iid=task.uid,values=values)
        self.queue_selection();localize_tree(window)

    def selected_output_task(self):
        selection=self.queue_tree.selection()
        return next((t for t in self.output_manager.tasks if selection and t.uid==selection[0]),None)

    def queue_selection(self):
        task=self.selected_output_task()
        self.queue_error_var.set(task.message if task else '')
        can_cancel=task and (task.state in ('queued','preparing','blocked') or
            (task.state=='sent' and task.job.job_id and hasattr(task.backend,'cancel_job')))
        self.queue_cancel_button.configure(state='normal' if can_cancel else 'disabled')
        self.queue_recovery_button.configure(state='normal' if task and task.state=='blocked' else 'disabled')

    def cancel_output_task(self):
        task=self.selected_output_task()
        if not task:return
        if task.state=='sent' and task.job.job_id and hasattr(task.backend,'cancel_job'):
            # SetJob is a spooler call, potentially remote; keep it off Tk.
            import threading
            def cancel_spooled():
                try:
                    task.backend.cancel_job(task.printer,task.job.job_id)
                    task.job.state='cancel_requested'
                except Exception as error:task.message=str(error)
            threading.Thread(target=cancel_spooled,name='OttiskSpoolCancel',daemon=True).start()
        else:task.cancel()
        self.update_output_queue()

    def recover_selected_pdf(self):
        task=self.selected_output_task()
        if task and task.state=='blocked':self.open_pdf_recovery(task)

    def open_pdf_recovery(self,task):
        previous=getattr(self,'_pdf_recovery_window',None)
        if previous and previous.winfo_exists():
            if self._pdf_recovery_task is task:previous.lift();return
            previous.destroy()
        self._pdf_recovery_task=task
        self._pending_pdf=task.prepared if task.project_id==self.active_project.uid else self._pending_pdf
        window=self._pdf_recovery_window=tk.Toplevel(self.root)
        window.title(self.display_text('Сохранение PDF'));window.transient(self.root);set_icon(window)
        box=ttk.Frame(window,padding=16);box.pack(fill='both',expand=True)
        title=ttk.Label(box,text=task.project_name+'\n'+self.display_text(task.message),wraplength=460)
        title._l10n_skip=True;title.pack(anchor='w',pady=(0,12))
        controls=ttk.Frame(box);controls.pack(fill='x')
        CapsuleButton(controls,text='Повторить',command=lambda:self._retry_pdf(task.destination)).pack(side='left',padx=3)
        CapsuleButton(controls,text='Сохранить под другим именем',command=self._save_pdf_as).pack(side='left',padx=3)
        CapsuleButton(controls,text='Отмена',command=self._cancel_pdf_recovery).pack(side='left',padx=3)
        window.protocol('WM_DELETE_WINDOW',self._cancel_pdf_recovery)
        localize_tree(window)

    def _cancel_pdf_recovery(self):
        task=getattr(self,'_pdf_recovery_task',None)
        if task:task.cancel()
        if self._pdf_recovery_window:self._pdf_recovery_window.destroy();self._pdf_recovery_window=None
        self._sync_output_flags()

    def _save_pdf_as(self):
        name=filedialog.asksaveasfilename(parent=self._pdf_recovery_window,title='Сохранить PDF',
            defaultextension='.pdf',filetypes=[('Документ PDF','*.pdf')])
        if name:self._retry_pdf(Path(name))

    def _retry_pdf(self,destination):
        task=getattr(self,'_pdf_recovery_task',None)
        if task is None:return
        try:
            if Path(destination).resolve() in self.open_source_paths():
                raise ValueError('Нельзя перезаписать исходную фотографию.')
            accepted=self.output_manager.retry_pdf(task,destination)
        except ValueError as error:
            messagebox.showerror('Ошибка экспорта PDF',str(error),parent=self._pdf_recovery_window);return
        if not accepted:return
        # A fast retry may finish with exactly the previous blocked signature
        # before the next UI poll. It still represents a new attempt.
        task._shown=None
        task._recovery_shown=False
        if self._pdf_recovery_window:self._pdf_recovery_window.destroy();self._pdf_recovery_window=None
        self._sync_output_flags()
