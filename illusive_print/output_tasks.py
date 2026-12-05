"""Bounded output scheduler. Pure job data, no Tk objects or UI callbacks.

Printer lanes last through EndDoc. 'sent' means handed to the spooler, never
physical print completion. Nothing here persists/replays a submission.
"""
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
import queue
import threading
from uuid import uuid4

from .core import PDFReplaceError, page_count
from .job_sources import SourceLease
from .print_job import PrintJob
from .resources import memory_snapshot, MiB

TERMINAL = {'sent', 'done', 'error', 'cancelled', 'blocked', 'cancel_requested'}


def copy_settings(settings):
    if hasattr(settings, 'DriverExtra'):
        from .windows_print import clone_devmode
        return clone_devmode(settings)
    return deepcopy(settings)


@dataclass
class OutputTask:
    project_id: str
    project_name: str
    kind: str
    snapshot: object
    lease: object
    ppi: int
    token: str
    uid: str = field(default_factory=lambda: uuid4().hex)
    printer: str = ''
    settings: object = None
    backend: object = None
    current: bool | str = False
    profile: object = None
    manual: bool = False
    destination: Path | None = None
    exporter: object = None
    app_name: str = ''
    job: PrintJob = field(default_factory=PrintJob)
    message: str = ''
    prepared: object = None
    original_paths: tuple = ()
    sheets: int = 0

    @property
    def state(self): return self.job.state

    @property
    def lane(self):
        return ('printer', self.printer.casefold()) if self.kind == 'print' else ('pdf', str(self.destination).casefold())

    @property
    def estimate(self):
        layout = self.snapshot.layout
        # Page, colour transform, DIB transport and backend buffer headroom.
        return max(64*MiB, int(layout.paper_width*self.ppi/25.4)*int(layout.paper_height*self.ppi/25.4)*16)

    def cancel(self):
        if self.state == 'blocked':
            if self.prepared: self.prepared.cleanup(); self.prepared = None
            self.job.state = 'cancelled'
            return True
        return self.job.cancel()


class OutputManager:
    def __init__(self, max_workers=2, memory=memory_snapshot):
        self.max_workers = max_workers
        self.memory = memory
        self.tasks = []
        self.tokens = {}
        self.condition = threading.Condition()
        self.running = {}
        self.closed = False
        self.thread = threading.Thread(target=self._schedule, name='OttiskOutputQueue', daemon=True)
        self.thread.start()

    def _enqueue(self, task):
        with self.condition:
            if self.closed:
                if task.lease: task.lease.close()
                raise RuntimeError('Output queue is closed')
            if task.token in self.tokens:
                task.lease.close()
                return self.tokens[task.token]
            # Bound queued resource leases as well as running raster jobs.
            if sum(t.state not in TERMINAL or t.prepared is not None for t in self.tasks) >= 64:
                task.lease.close()
                raise ValueError('Очередь заполнена / Output queue is full')
            task.job.state = 'queued'
            self.tasks.append(task); self.tokens[task.token] = task
            if len(self.tasks)>256:
                removable=[t for t in self.tasks if t is not task and t.state in TERMINAL
                    and not t.prepared and t.uid not in self.running][:len(self.tasks)-256]
                for old in removable:
                    self.tasks.remove(old);self.tokens.pop(old.token,None)
            self.condition.notify_all()
        return task

    def submit_print(self, project_id, name, snapshot, current, ppi, backend, printer, settings, profile=None,
                     manual=False, token=None):
        token = token or uuid4().hex
        with self.condition:
            if token in self.tokens: return self.tokens[token]
        lease = SourceLease(snapshot.photos, snapshot.original_paths)
        try:
            task = OutputTask(project_id, name, 'print', snapshot, lease, ppi, token,
                printer=printer, backend=backend, settings=copy_settings(settings),
                current=current, profile=profile, manual=manual,
                original_paths=tuple(set(snapshot.original_paths)|{p.path.resolve() for p in snapshot.photos}))
            task.job.total = len(snapshot.pages(current))
            task.sheets = task.job.total//2 if snapshot.layout.duplex and current not in ('fronts','backs','backs_reverse') else task.job.total
            task.job.title = name
            return self._enqueue(task)
        except Exception:
            lease.close(); raise

    def submit_pdf(self, project_id, name, snapshot, ppi, destination, exporter, app_name, token=None):
        destination = Path(destination).resolve()
        originals = tuple(set(snapshot.original_paths)|{p.path.resolve() for p in snapshot.photos})
        if destination in originals: raise ValueError('Нельзя перезаписать исходную фотографию.')
        lease = SourceLease(snapshot.photos, snapshot.original_paths)
        task = OutputTask(project_id, name, 'pdf', snapshot, lease, ppi, token or uuid4().hex,
            destination=destination, exporter=exporter, app_name=app_name, original_paths=originals)
        task.job.total = page_count(snapshot.photos, snapshot.layout)
        task.sheets = task.job.total
        return self._enqueue(task)

    def _schedule(self):
        while True:
            with self.condition:
                waiting = [t for t in self.tasks if t.state == 'queued']
                for task in waiting:
                    if task.job.cancelled.is_set():
                        task.job.state = 'cancelled'
                        if task.lease:task.lease.close(); task.lease = None
                        if task.prepared:task.prepared.cleanup();task.prepared=None
                waiting = [t for t in waiting if t.state == 'queued']
                if self.closed and not self.running: return
                lanes = {t.lane for t in self.running.values()}
                budget = max(128*MiB, self.memory().available//2)
                used = sum(t.estimate for t in self.running.values())
                selected = next((t for t in waiting if t.lane not in lanes and
                    len(self.running) < self.max_workers and (not self.running or used+t.estimate <= budget)), None)
                if selected is None:
                    self.condition.wait(.1); continue
                selected.job.state = 'preparing'
                self.running[selected.uid] = selected
                threading.Thread(target=self._execute, args=(selected,), name='OttiskOutput', daemon=True).start()

    def _execute(self, task):
        try:
            from .resources import RESOURCES
            from .job_sources import background_priority
            background_priority()
            RESOURCES.refresh(True)
            if not task.prepared and task.estimate>self.memory().available*.85:
                raise MemoryError('Недостаточно памяти для выбранного разрешения вывода / Not enough memory for the selected output resolution')
            if task.lease: task.lease.verify()
            if task.job.cancelled.is_set():
                task.job.state = 'cancelled'; return
            if task.kind == 'print':
                task.job._run(task.snapshot, task.current, task.ppi, task.backend,
                    task.printer, task.settings, task.profile, task.manual)
            else:
                if task.prepared:
                    if not self._commit_pdf(task): return
                    task.prepared.commit(task.destination)
                    count = task.prepared.pages
                    task.prepared = None
                else:
                    def progress(current, total):
                        task.job.progress, task.job.total = current, total
                    count = task.exporter(task.destination, task.snapshot.photos, task.snapshot.layout,
                        task.snapshot.correction, task.ppi, app_name=task.app_name,
                        cancel=task.job.cancelled, progress=progress,
                        before_commit=lambda: self._commit_pdf(task))
                task.job.progress = count
                task.job.state = 'done'
                task.message = f'Сохранено листов: {count}. {task.destination}'
        except PDFReplaceError as error:
            task.prepared = error.prepared
            task.job.progress = task.job.total
            task.destination = error.destination
            task.message = str(error)
            task.job.state = 'blocked'
        except Exception as error:
            if task.job.cancelled.is_set(): task.job.state = 'cancelled'
            else: task.job.state = 'error'; task.message = str(error)
        finally:
            if task.lease: task.lease.close(); task.lease = None
            # Jobs retain only the small status record after completion.
            with self.condition:
                self.running.pop(task.uid, None)
                task.snapshot = None
                task.profile = None
                task.exporter = None
                if task.state=='cancelled' and task.prepared:
                    task.prepared.cleanup();task.prepared=None
                if self.closed and task.prepared:
                    task.prepared.cleanup(); task.prepared = None
                self.condition.notify_all()

    def _commit_pdf(self, task):
        with task.job.lock:
            if task.job.cancelled.is_set():
                task.job.state = 'cancelled'
                return False
            task.job.state = 'saving'
            return True

    def retry_pdf(self, task, destination):
        with self.condition:
            if task.state != 'blocked' or not task.prepared or task.uid in self.running: return False
            destination = Path(destination).resolve()
            if destination in task.original_paths:
                raise ValueError('Нельзя перезаписать исходную фотографию.')
            # No re-render; the prepared document is already independent.
            task.destination = destination
            task.job.cancelled.clear()
            task.snapshot = _RetrySnapshot()
            task.job.state = 'queued'
            self.condition.notify_all()
        return True

    def close(self):
        with self.condition:
            self.closed = True
            for task in self.tasks:
                task.cancel()
                if task.state == 'queued':
                    task.job.state = 'cancelled'
                    if task.lease:task.lease.close(); task.lease = None
                    if task.prepared:task.prepared.cleanup();task.prepared=None
            self.condition.notify_all()


class _RetrySnapshot:
    # A retry copies a finished PDF; it does not allocate a page raster.
    from .core import Layout
    layout = Layout(paper_width=1, paper_height=1)
