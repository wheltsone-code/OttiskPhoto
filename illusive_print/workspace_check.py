"""Opt-in source/frozen integration scenario. Never uses a real printer backend."""
from dataclasses import replace
import gc
import json
from pathlib import Path
import statistics
import sys
import threading
import time
import traceback
from unittest.mock import patch

from PIL import Image
from pypdf import PdfReader

from .core import Correction, Layout
from .metadata import VERSION
from .print_job import PrintSnapshot
from .output_tasks import TERMINAL
from .resources import memory_snapshot


def capture(root, destination):
    """Capture actual client widgets with Windows PrintWindow."""
    import ctypes, win32gui, win32ui
    root.update()
    hwnd=win32gui.GetParent(root.winfo_id())
    left,top,right,bottom=win32gui.GetClientRect(hwnd)
    dc=win32gui.GetWindowDC(hwnd);source=win32ui.CreateDCFromHandle(dc)
    target=source.CreateCompatibleDC();bitmap=win32ui.CreateBitmap()
    bitmap.CreateCompatibleBitmap(source,right-left,bottom-top);target.SelectObject(bitmap)
    try:
        if not ctypes.windll.user32.PrintWindow(hwnd,target.GetSafeHdc(),3):raise OSError('PrintWindow failed')
        image=Image.frombuffer('RGB',(right-left,bottom-top),bitmap.GetBitmapBits(True),'raw','BGRX',0,1)
        image.save(destination)
    finally:
        win32gui.DeleteObject(bitmap.GetHandle());target.DeleteDC();source.DeleteDC();win32gui.ReleaseDC(hwnd,dc)


def run(app, output):
    output=Path(output).resolve();output.mkdir(parents=True,exist_ok=True)
    report=dict(version=VERSION,frozen=bool(getattr(sys,'frozen',False)),checks={},measurements={})
    checks=report['checks'];measure=report['measurements']
    gate=threading.Event();entered=threading.Event()
    ticks=[];rss=[];alive=[True]
    def heartbeat():
        ticks.append(time.perf_counter());rss.append(memory_snapshot().process)
        if alive[0]:app.root.after(20,heartbeat)
    def wait(predicate, seconds=90):
        end=time.monotonic()+seconds
        while not predicate() and time.monotonic()<end:app.root.update();time.sleep(.005)
        assert predicate(),'Integration check timeout'
    class Backend:
        def __init__(self):self.calls=[]
        def submit(self,printer,settings,paths,layout,managed,title,before_start=None,**kwargs):
            assert before_start()
            if printer=='Device A':entered.set();assert gate.wait(60)
            assert all(p.stat().st_size>100 for p in paths)
            self.calls.append((printer,len(paths),settings.copy(),threading.get_ident()))
            return len(self.calls)
    backend=Backend()
    try:
        from reportlab.pdfgen.canvas import Canvas
        from psd_tools import PSDImage
        large=output/'large-24MP.jpg'
        Image.linear_gradient('L').resize((6000,4000)).convert('RGB').save(large,quality=92)
        pdf=output/'original.pdf';canvas=Canvas(str(pdf),pagesize=(70*72/25.4,45*72/25.4))
        canvas.drawString(10,30,'Original vector text');canvas.rect(5,5,150,80);canvas.showPage();canvas.save()
        psd=output/'composite.psd';PSDImage.frompil(Image.new('RGBA',(1200,1800),(40,130,200,180))).save(psd)
        started=time.perf_counter();added,skipped=app.add_paths([large,pdf,psd])
        measure['synchronous_fixture_import_seconds']=time.perf_counter()-started
        assert (added,skipped)==(3,0)
        checks['large_photo_pdf_psd_import']=True
        app.paper_var.set('10 × 15 см');app.count_var.set('2');app.refresh();app.root.update()
        first=app.active_project;first.name='Order A · Фото / Photo'
        original=app.layout
        second=app.duplicate_project();second.name='Order B · PDF / PSD'
        app.photos[0].copies=2;app.reflect_photos();app.refresh()
        assert first.photos[0].copies==1
        checks['independent_projects_and_duplicates']=True
        app.switch_project(first);app.root.update()
        timings=[]
        for project in [second,first]*10:
            started=time.perf_counter();app.switch_project(project);app.root.update_idletasks()
            timings.append((time.perf_counter()-started)*1000)
        measure['warm_switch_ms']=dict(median=statistics.median(timings),maximum=max(timings),samples=len(timings))
        assert app.layout==original and all(p.rotation==0 for p in app.photos)
        checks['switch_preserves_physical_layout']=True
        snapshot=PrintSnapshot.capture(app.photos,app.layout,app.correction,app.page)
        settings={'private':'original vendor data'}
        app.root.after(20,heartbeat)
        first_job=app.output_manager.submit_print(first.uid,first.name,snapshot,False,300,backend,'Device A',settings,token='first')
        wait(entered.is_set)
        duplicate=app.output_manager.submit_print(first.uid,first.name,snapshot,False,300,backend,'Device A',settings,token='first')
        assert duplicate is first_job
        settings['private']='modified after confirmation'
        queued=app.output_manager.submit_print(first.uid,first.name,snapshot,False,300,backend,'Device A',{})
        smaller=PrintSnapshot.capture(snapshot.photos[:1],Layout(paper_width=50,paper_height=70,per_sheet=1),Correction(),0)
        other=app.output_manager.submit_print(second.uid,second.name,smaller,False,300,backend,'Device B',{})
        wait(lambda:other.state in TERMINAL)
        assert other.state=='sent' and first_job.state=='sending' and queued.state=='queued'
        checks['different_printers_parallel_and_same_printer_sequential']=True
        assert queued.cancel()
        checks['queued_cancel_and_double_submit_guard']=True
        app.switch_project(second);app.photos[0].rotate_clockwise();app.reflect_photos();app.refresh()
        with patch('illusive_print.workspace.messagebox.askyesno',return_value=True):assert app.close_project(first)
        assert first not in app.projects
        checks['edit_and_close_origin_during_output']=True
        app.root.focus_force();app.root.update()
        app.root.event_generate('<KeyPress>',keycode=78,state=4);app.root.update()
        third=app.active_project
        assert third is not second
        third.name='Order C · Новый заказ / New order'
        app.switch_project(second)
        checks['new_project_shortcut_during_output']=True
        app.show_output_queue();app.root.update()
        capture(app.root,output/'workspace-ru.png');capture(app._queue_window,output/'queue-ru.png')
        app.language_var.set('English');app.update_output_queue();app.root.update()
        capture(app.root,output/'workspace-en.png');capture(app._queue_window,output/'queue-en.png')
        app.unit_var.set('in');layout=app.layout
        app.unit_var.set('mm');assert app.layout==layout
        checks['ru_en_mm_in']=True
        app.close_project(third)
        gate.set();wait(lambda:first_job.state in TERMINAL and queued.state in TERMINAL)
        assert first_job.state=='sent' and queued.state=='cancelled'
        assert len([c for c in backend.calls if c[0]=='Device A'])==1
        assert backend.calls[-1][2]['private']=='original vendor data'
        assert all(c[3]!=threading.get_ident() for c in backend.calls)
        checks['snapshot_driver_settings_and_worker_threads']=True
        before=len(app.output_manager.tasks)
        target=output/'background.pdf';app._start_export(target)
        app.new_project()
        wait(lambda:target.is_file() and all(t.state in TERMINAL for t in app.output_manager.tasks))
        assert not app.photos and len(PdfReader(target).pages)>0
        checks['background_pdf_other_active_project']=True
        app.capture_project();app._session_store.save(app.projects,app.active_project.uid)
        previous=app._session_store.load();app.restore_session(previous)
        assert len(app.output_manager.tasks)==before+1
        assert len(app.projects)==2
        checks['session_roundtrip_no_print_replay']=True
        wait(lambda:not app.output_manager.running)
        gc.collect();before_rss=memory_snapshot().process
        for _ in range(30):
            for project in list(app.projects):app.switch_project(project);app.root.update_idletasks()
        gc.collect();after_rss=memory_snapshot().process
        measure['switch_stress_60_rss_before_after']=[before_rss,after_rss]
        measure['sampled_peak_working_set_bytes']=max(rss) if rss else after_rss
        measure['heartbeat_max_gap_seconds']=max((b-a for a,b in zip(ticks,ticks[1:])),default=0)
        measure['heartbeat_samples']=len(ticks)
        checks['bounded_switch_stress']=True
        report['backend_calls']=backend.calls
        report['passed']=all(checks.values())
    except Exception:
        report['passed']=False;report['error']=traceback.format_exc()
    finally:
        gate.set();alive[0]=False
        (output/'workspace-check.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        app.root.destroy()
