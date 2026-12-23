"""Bounded, daemon-owned driver queries. Only plain data crosses the UI boundary."""
from concurrent.futures import Future
import queue
import threading
from uuid import uuid4

from .windows_print import restore_devmode, same_paper, WindowsPrinter, compatible_paper
from dataclasses import replace


class DriverQueries:
    def __init__(self):
        self.queue=queue.Queue(maxsize=8)
        self.start_lock = threading.Lock()
        self.started = False

    def submit(self, function, *args):
        with self.start_lock:
            if not self.started:
                for _ in range(2):
                    threading.Thread(target=self._run,name='OttiskPrinterQuery',daemon=True).start()
                self.started = True
        future=Future()
        try:self.queue.put_nowait((future,function,args))
        except queue.Full:future.set_exception(RuntimeError('Принтер занят. Повторите запрос.'))
        return future

    def _run(self):
        while True:
            future,function,args=self.queue.get()
            try:
                if future.set_running_or_notify_cancel():
                    try:future.set_result(function(*args))
                    except Exception as error:future.set_exception(error)
            finally:self.queue.task_done()


QUERIES=DriverQueries()
EPOCH=uuid4().hex


def probe(backend,name,layout,saved=None,settings=None):
    if settings is None:
        if saved and isinstance(backend,WindowsPrinter):
            # Reconcile public paper/orientation fields with the saved vendor
            # options before DocumentProperties, preserving media/quality.
            settings=backend.configure(name,layout,saved=saved)
            return settings,backend.inspect(name,settings)
        settings=backend.configure(name,layout)
        if saved:
            try:
                restored=restore_devmode(saved,settings)
                paper=backend.inspect(name,restored)
                if not paper.mismatch(layout):settings=restored
            except (ValueError,TypeError,AttributeError):pass
    return settings,backend.inspect(name,settings)


def binding_for(layout,paper,require_margins=True):
    if not compatible_paper(layout,paper):
        raise ValueError('Выберите в драйвере формат бумаги макета.')
    if require_margins and paper.margins is None:raise ValueError('Драйвер не сообщил поля принтера.')
    size=layout.page_size if same_paper((paper.width,paper.height),layout.page_size) else (paper.width,paper.height)
    return {'size':size,'source_size':layout.page_size,'paper_id':layout.paper_id,'margins':paper.margins,'epoch':EPOCH,
            'context':(layout.mode,layout.binding_edge)}


def binding_matches(binding,layout,confirmed=True):
    return bool(binding and (not confirmed or binding.get('epoch')==EPOCH)
        and tuple(binding.get('source_size',binding['size']))==layout.page_size
        and binding.get('paper_id',layout.paper_id)==layout.paper_id
        and tuple(binding.get('context',()))==(layout.mode,layout.binding_edge))


def resolved_layout(layout,paper,hardware=False):
    if not compatible_paper(layout,paper):raise ValueError('Выберите в драйвере формат бумаги макета.')
    size=layout.page_size if same_paper((paper.width,paper.height),layout.page_size) else (paper.width,paper.height)
    return replace(layout,paper_width=size[0],paper_height=size[1],driver_margins=paper.margins if hardware else None)


def probe_default(backend,name,layout,saved=None):
    if not name:
        printers=backend.printers()
        if not printers:raise ValueError('Принтер не найден. Выберите принтер в настройках полей.')
        default=backend.default()
        name=default if default in printers else printers[0]
    settings,paper=probe(backend,name,layout,saved)
    return name,settings,paper
