from dataclasses import replace
from pathlib import Path
import json
import os
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from PIL import Image
from pypdf import PdfReader

from illusive_print.core import Photo, Layout, Correction, export_pdf
from illusive_print.print_job import PrintSnapshot
from illusive_print.projects import Project, SessionStore
from illusive_print.output_tasks import OutputManager, TERMINAL
from illusive_print.resources import Memory, GiB


class Backend:
    def __init__(self):self.calls=[];self.fail=False
    def submit(self,printer,settings,paths,layout,managed,title,before_start=None,**kwargs):
        if before_start and not before_start():
            from illusive_print.windows_print import PrintCancelled
            raise PrintCancelled()
        if self.fail:raise OSError('driver disconnected')
        with Image.open(paths[0]) as image:pixel=image.getpixel((0,0))
        self.calls.append((printer,settings,layout,pixel,threading.get_ident()))
        return len(self.calls)


class OutputQueueTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.folder=Path(self.temp.name)
        self.source=self.folder/'source.png';Image.new('RGB',(30,40),'red').save(self.source)
        self.photos=[Photo(self.source)]
        self.snapshot=PrintSnapshot.capture(self.photos,Layout(paper_width=30,paper_height=40,per_sheet=1),Correction(),0)
        self.manager=OutputManager(memory=lambda:Memory(32*GiB,24*GiB,GiB))
        self.backend=Backend()
        self.release=threading.Event()

    def wait(self,predicate,timeout=8):
        end=time.monotonic()+timeout
        while not predicate() and time.monotonic()<end:time.sleep(.01)
        self.assertTrue(predicate())

    def tearDown(self):
        self.release.set();self.manager.close()
        self.wait(lambda:not self.manager.running)
        self.manager.thread.join(2);self.temp.cleanup()

    def submit(self,printer='A',token=None):
        return self.manager.submit_print('p1','Order',self.snapshot,False,300,self.backend,printer,{'private':[1]},token=token)

    def test_printer_lanes_parallelism_snapshot_and_duplicate_token(self):
        entered=[]
        def render(*args):
            entered.append(threading.get_ident());self.release.wait(5)
            return Image.new('RGB',(20,30),'red')
        with patch('illusive_print.print_job.render_page',side_effect=render):
            first=self.submit(token='one');self.wait(lambda:len(entered)==1)
            duplicate=self.submit(token='one');self.assertIs(first,duplicate)
            second=self.submit('A');other=self.submit('B')
            self.wait(lambda:len(entered)==2)
            self.assertEqual(second.state,'queued')
            self.assertEqual(other.state,'preparing')
            self.photos[0].rotation=3;self.photos.clear()
            self.assertEqual(first.snapshot.photos[0].rotation,0)
            with self.assertRaises(AttributeError):first.snapshot.photos[0].rotation=3
            self.release.set();self.wait(lambda:all(t.state=='sent' for t in (first,second,other)))
        self.assertEqual([c[0] for c in self.backend.calls].count('A'),2)
        self.assertEqual(len(self.backend.calls),3)
        self.assertTrue(all(c[4]!=threading.get_ident() for c in self.backend.calls))

    def test_queued_and_render_cancellation_no_retry_and_source_lock(self):
        entered=threading.Event()
        def render(*args):entered.set();self.release.wait(5);return Image.new('RGB',(20,30),'red')
        with patch('illusive_print.print_job.render_page',side_effect=render):
            first=self.submit();self.assertTrue(entered.wait(3))
            second=self.submit();self.assertTrue(second.cancel());self.assertTrue(first.cancel())
            if os.name=='nt':
                with self.assertRaises(OSError):self.source.unlink()
            self.release.set();self.wait(lambda:first.state=='cancelled' and second.state=='cancelled')
            self.wait(lambda:not self.manager.running)
        self.assertFalse(self.backend.calls)
        self.backend.fail=True
        task=self.submit();self.wait(lambda:task.state=='error')
        time.sleep(.1);self.assertFalse(self.backend.calls)
        self.assertEqual(len(self.manager.tasks),3)

    def test_pdf_export_snapshot_cancel_and_locked_destination_recovery(self):
        entered=threading.Event()
        def blocked_export(*args,**kwargs):
            entered.set();self.release.wait(5);return export_pdf(*args,**kwargs)
        target=self.folder/'saved.pdf'
        task=self.manager.submit_pdf('p','PDF order',self.snapshot,300,target,blocked_export,'Test')
        self.assertTrue(entered.wait(3));self.photos[0].rotation=2
        self.assertTrue(task.cancel());self.release.set();self.wait(lambda:task.state=='cancelled')
        self.assertFalse(target.exists())
        task=self.manager.submit_pdf('p','PDF order',self.snapshot,300,target,export_pdf,'Test')
        self.wait(lambda:task.state=='done')
        page=PdfReader(target).pages[0]
        self.assertAlmostEqual(float(page.mediabox.width)*25.4/72,30)
        if os.name=='nt':
            import win32file,win32con
            handle=win32file.CreateFile(str(target),win32con.GENERIC_READ,win32con.FILE_SHARE_READ,None,win32con.OPEN_EXISTING,0,None)
            try:
                task=self.manager.submit_pdf('p','Locked PDF',self.snapshot,300,target,export_pdf,'Test')
                self.wait(lambda:task.state=='blocked');self.wait(lambda:not self.manager.running)
                stage=task.prepared.path
                with self.assertRaises(ValueError):self.manager.retry_pdf(task,self.source)
                new=self.folder/'recovered.pdf'
                self.assertTrue(self.manager.retry_pdf(task,new));self.wait(lambda:task.state=='done')
                self.assertTrue(new.exists());self.assertFalse(stage.exists())
            finally:handle.Close()


class ProjectModelTests(unittest.TestCase):
    def test_driver_serialization_retains_private_bytes_and_rejects_driver_upgrade(self):
        import pywintypes
        from illusive_print.windows_print import save_devmode,restore_devmode,clone_devmode
        dm=pywintypes.DEVMODEType(8);dm.DriverData=b'PRIVATE!'
        dm.Scale=100;dm.Copies=1;dm.Fields=16|256
        data=json.loads(json.dumps(save_devmode(dm)))
        restored=restore_devmode(data,clone_devmode(dm))
        self.assertEqual(restored.DriverData,b'PRIVATE!')
        self.assertEqual((restored.Scale,restored.Copies,restored.Fields),(100,1,16|256))
        current=clone_devmode(dm);current.DriverVersion+=1
        with self.assertRaises(ValueError):restore_devmode(data,current)

    def test_duplicate_session_history_and_missing_files(self):
        with tempfile.TemporaryDirectory() as folder:
            folder=Path(folder);source=folder/'photo.png';Image.new('RGB',(5,7)).save(source)
            photo=Photo(source,flip_x=True,rotation=1,correction=Correction(.3,1.2))
            project=Project('Order',photos=[photo],settings={'paper_w_var':'123.456789','bleed_0':'2'})
            project.state={'layout':Layout(paper_width=123.456789),'correction':Correction(),
                '_undo_stack':[[(photo,'fill',0.,0.,0,1.,False,False)]],
                'selected_rows':{0},'print_sequence':((photo.uid,0),)}
            clone=project.duplicate('Copy')
            self.assertIsNot(clone.photos[0],photo)
            self.assertIs(clone.state['_undo_stack'][0][0][0],clone.photos[0])
            clone.photos[0].rotation=3;self.assertEqual(photo.rotation,1)
            store=SessionStore(folder/'session.json');store.save([project,clone],clone.uid)
            store.path.with_suffix('.writing').write_text('{interrupted',encoding='utf8')
            restored,active,clean=store.load()
            self.assertEqual(active,clone.uid);self.assertFalse(clean)
            self.assertEqual(restored[0].photos[0],photo)
            self.assertIs(restored[0].state['_undo_stack'][0][0][0],restored[0].photos[0])
            self.assertNotIn('tasks',json.loads(store.path.read_text(encoding='utf8')))
            source.unlink();self.assertTrue(store.load()[0][0].missing)


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        from illusive_print.app import IllusivePrintApp,create_root
        self.temp=tempfile.TemporaryDirectory();self.folder=Path(self.temp.name)
        self.environment=patch.dict(os.environ,{'OTTISK_PHOTO_PREFERENCES':str(self.folder/'preferences.json')})
        self.environment.start()
        self.root=create_root();self.app=IllusivePrintApp(self.root)
        self.source=self.folder/'photo.png';Image.new('RGB',(200,300),'red').save(self.source)
        self.app.add_paths([self.source]);self.root.update()

    def tearDown(self):
        self.root.destroy();self.environment.stop();self.temp.cleanup()

    def test_switch_duplicate_history_units_and_restore(self):
        app=self.app;first=app.active_project
        app.mode_var.set('Задать размер фото');app.paper_var.set('Свой размер')
        app.paper_w_var.set('123.456789');app.paper_h_var.set('200')
        app.margin_var.set('4.5');app.gap_var.set('2.75')
        app.reflect_photos();app.refresh()
        layout=app.layout;photo=app.photos[0]
        second=app.new_project();self.assertEqual(app.photos,[])
        app.paper_var.set('A3');app.count_var.set('8');app.refresh()
        app.switch_project(first)
        self.assertEqual(app.paper_w_var.get(),'123.456789')
        self.assertEqual(app.layout,layout);self.assertIs(app.photos[0],photo)
        self.assertTrue(photo.flip_x)
        app.undo();self.assertFalse(photo.flip_x)
        app.unit_var.set('in');app.language_var.set('English')
        app.switch_project(second);self.assertEqual(app.paper_var.get(),'A3')
        self.assertEqual(app.count_var.get(),'8')
        clone=app.duplicate_project(first)
        self.assertEqual(app.layout,layout);self.assertIsNot(app.photos[0],photo)
        app.photos[0].copies=5;self.assertEqual(photo.copies,1)
        app.reorder_project(clone,0);self.assertIs(app.projects[0],clone)
        app.capture_project();app._session_store.save(app.projects,clone.uid)
        restored=app._session_store.load()
        app.new_project();app.restore_session(restored)
        self.assertEqual(app.active_project.uid,clone.uid)
        self.assertEqual(app.photos[0].copies,5)
        self.assertEqual(app.unit_var.get(),'in');self.assertEqual(app.language_var.get(),'English')

    def test_background_print_and_pdf_survive_project_close(self):
        app=self.app;owner=app.active_project
        entered=threading.Event();release=threading.Event();backend=Backend()
        snapshot=PrintSnapshot.capture(app.photos,app.layout,app.correction,app.page)
        def render(*args):entered.set();release.wait(5);return Image.new('RGB',(20,30),'red')
        try:
            with patch('illusive_print.print_job.render_page',side_effect=render):
                task=app.output_manager.submit_print(owner.uid,owner.name,snapshot,False,300,backend,'A',{})
                self.assertTrue(entered.wait(3))
                other=app.new_project();app.add_paths([self.source]);app.photos[0].rotation=2
                app.reflect_photos();app.root.update()
                with patch('illusive_print.workspace.messagebox.askyesno',return_value=True):app.close_project(owner)
                self.assertIs(app.active_project,other);self.assertNotIn(owner,app.projects)
                release.set()
                end=time.monotonic()+8
                while task.state not in TERMINAL and time.monotonic()<end:self.root.update();time.sleep(.01)
                self.assertEqual(task.state,'sent');self.assertEqual(len(backend.calls),1)
            target=self.folder/'background.pdf'
            app._start_export(target);app.new_project()
            end=time.monotonic()+15
            while not target.exists() and time.monotonic()<end:self.root.update();time.sleep(.01)
            self.assertTrue(target.exists());self.assertEqual(app.photos,[])
        finally:release.set()

    def test_import_remains_bound_to_its_project(self):
        app=self.app;owner=app.active_project
        entered=threading.Event();release=threading.Event()
        from illusive_print.import_tasks import load_preview_source
        def slow(*args):entered.set();release.wait(5);return load_preview_source(*args)
        new=self.folder/'other.png';Image.new('RGB',(50,70),'blue').save(new)
        with patch('illusive_print.import_tasks.load_preview_source',side_effect=slow):
            app.start_import([new]);self.assertTrue(entered.wait(3))
            other=app.new_project();release.set()
            end=time.monotonic()+8
            while app.root._ottisk_import_pending and time.monotonic()<end:self.root.update();time.sleep(.01)
        self.assertEqual(app.photos,[]);self.assertIs(app.active_project,other)
        app.switch_project(owner);self.assertEqual(len(app.photos),2)

    def test_dialog_handoff_releases_modal_and_freezes_driver_settings(self):
        from illusive_print.print_dialog import PrintDialog
        from tests.test_beta import FakePrinter
        app=self.app;app.paper_var.set('10 × 15 см');app.refresh()
        backend=FakePrinter();entered=threading.Event();release=threading.Event()
        def render(*args):entered.set();release.wait(5);return Image.new('RGB',(20,30),'red')
        dialog=PrintDialog(app,backend=backend)
        self.assertIs(self.root.grab_current(),dialog.window)
        original=dialog.settings
        try:
            with patch('illusive_print.print_job.render_page',side_effect=render):
                dialog.confirm();dialog.confirm()
                self.assertTrue(entered.wait(3));self.assertTrue(dialog.managed)
                self.assertIsNone(self.root.grab_current())
                self.assertIsNone(app._print_dialog)
                original['token']='changed after confirmation'
                self.assertNotEqual(dialog.task.settings,original)
                dialog.window.destroy()  # even the settings window no longer owns the job
                app.new_project();app.count_var.set('9');app.refresh()
                release.set()
                end=time.monotonic()+8
                while dialog.job.state not in TERMINAL and time.monotonic()<end:self.root.update();time.sleep(.01)
                self.assertEqual(dialog.job.state,'sent');self.assertEqual(len(backend.calls),1)
                self.assertNotEqual(backend.calls[0][1]['token'],original['token'])
        finally:release.set()

    def test_repeat_sources_asymmetric_bleeds_and_project_print_options(self):
        app=self.app;first=app.active_project
        second_source=self.folder/'back.png';Image.new('RGB',(200,300),'blue').save(second_source)
        app.add_paths([second_source]);app.mode_var.set('Тираж')
        app.repeat_lock_var.set(False);app.repeat_w_var.set('30');app.repeat_h_var.set('40')
        app.repeat_duplex_var.set(True);app.repeat_back_var.set(next(iter(app._repeat_sources)))
        app.repeat_front_var.set(list(app._repeat_sources)[-1])
        app.repeat_fill_var.set('Задать тираж');app.repeat_quantity_var.set('17')
        app.bleed_lock_var.set(False)
        for variable,value in zip(app.bleed_vars,('1','2','3','4')):variable.set(value)
        app.refresh();layout=app.layout
        first.print_options={'printer':'A','scope':'Текущий лист','ppi':'600'}
        other=app.new_project();app.add_paths([self.source]);other.print_options={'printer':'B'}
        app.switch_project(first)
        self.assertEqual(app.layout,layout)
        self.assertEqual(app.repeat_front_combo.values,tuple(app._repeat_sources))
        self.assertEqual(len(app.repeat_front_combo.values),2)
        self.assertFalse(app.bleed_lock_check.variable.get())
        self.assertEqual(app.active_project.print_options['printer'],'A')
        app.switch_project(other);self.assertEqual(app.active_project.print_options,{'printer':'B'})

    def test_shortcuts_native_drop_callbacks_and_rename(self):
        from tests.test_file_drop import send_drop
        app=self.app;owner=app.active_project
        self.root.focus_force();self.root.update()
        self.root.event_generate('<KeyPress>',keycode=78,state=4);self.root.update()
        other=app.active_project;self.assertIsNot(other,owner)
        self.root.event_generate('<KeyPress>',keycode=9,state=5);self.root.update()
        self.assertIs(app.active_project,owner)
        self.root.event_generate('<KeyPress>',keycode=9,state=4);self.root.update()
        self.assertIs(app.active_project,other)
        self.root.event_generate('<KeyPress>',keycode=87,state=4);self.root.update()
        self.assertEqual(len(app.projects),1)
        with patch('illusive_print.workspace.simpledialog.askstring',return_value='Named order'):
            app.rename_project()
        self.assertEqual(owner.name,'Named order')
        send_drop(app.tab_canvas,[self.source])
        self.assertEqual(len(app.projects),2);self.assertIsNot(app.active_project,owner)
        self.assertEqual(len(app.photos),1)
        extra=self.folder/'extra.png';Image.new('RGB',(40,60),'green').save(extra)
        with patch('illusive_print.app.filedialog.askopenfilenames',return_value=[str(extra)]):
            self.root.focus_force();self.root.event_generate('<KeyPress>',keycode=79,state=4);self.root.update()
        end=time.monotonic()+8
        while app.root._ottisk_import_pending and time.monotonic()<end:self.root.update();time.sleep(.01)
        self.assertEqual(len(app.photos),2)
        with patch('illusive_print.print_dialog.PrintDialog') as dialog:
            self.root.focus_force();self.root.event_generate('<KeyPress>',keycode=80,state=4);self.root.update()
            dialog.assert_called_once_with(app)
        app._print_dialog=None

    def test_recovery_prompt_missing_sources_and_no_job_replay(self):
        app=self.app;app.capture_project();app._session_store.save(app.projects,app.active_project.uid)
        self.source.unlink();previous=app._session_store.load()
        with patch('illusive_print.workspace.messagebox.askyesno',return_value=True), \
             patch('illusive_print.workspace.messagebox.showwarning') as warning:
            app.offer_session(previous)
        self.assertEqual(len(app.photos),1);self.assertEqual(app.output_manager.tasks,[])
        self.assertIn(str(self.source),warning.call_args.args[1])

    def test_pdf_recovery_is_owned_by_job_across_project_switches(self):
        import win32file,win32con
        app=self.app;app.paper_var.set('10 × 15 см');app.refresh();first=app.active_project
        a=self.folder/'locked-a.pdf';b=self.folder/'locked-b.pdf'
        export_pdf(a,app.photos,app.layout,app.correction)
        export_pdf(b,app.photos,app.layout,app.correction)
        handles=[win32file.CreateFile(str(p),win32con.GENERIC_READ,win32con.FILE_SHARE_READ,None,win32con.OPEN_EXISTING,0,None) for p in (a,b)]
        def pump(predicate):
            end=time.monotonic()+15
            while not predicate() and time.monotonic()<end:self.root.update();time.sleep(.01)
            self.assertTrue(predicate())
        try:
            app._start_export(a);second=app.new_project();app.add_paths([self.source])
            app.paper_var.set('10 × 15 см');app.refresh();app._start_export(b)
            pump(lambda:all(t.state=='blocked' for t in app.output_manager.tasks) and not app.output_manager.running)
            app.poll_output(reschedule=False)
            task_a,task_b=app.output_manager.tasks
            self.assertIsNone(self.root.grab_current())
            app.switch_project(first);app.save_pdf()
            self.assertIs(app._pdf_recovery_task,task_a)
            app._retry_pdf(self.folder/'recovered-a.pdf');app.switch_project(second)
            pump(lambda:task_a.state=='done')
            self.assertEqual(task_b.state,'blocked');self.assertTrue(task_b.prepared.path.exists())
            app.save_pdf();self.assertIs(app._pdf_recovery_task,task_b)
            app._cancel_pdf_recovery();self.assertEqual(task_b.state,'cancelled')
        finally:
            for handle in handles:handle.Close()

    def test_closed_widgets_can_be_collected_on_a_worker_without_tcl_calls(self):
        import gc,sys,tkinter as tk
        from illusive_print.widgets import CapsuleButton
        from PIL import ImageTk
        errors=[]
        for _ in range(4):
            window=tk.Toplevel(self.root)
            window._image_bank=[ImageTk.PhotoImage(Image.new('RGB',(20,20)),master=window)]
            window._owned_variables=[tk.StringVar(master=window,value='temporary')]
            button=CapsuleButton(window,text='Test');button.pack();window.update_idletasks()
            window.destroy();del button,window
        with patch.object(sys,'unraisablehook',side_effect=lambda event:errors.append(str(event.exc_value))):
            collector=threading.Thread(target=gc.collect);collector.start();collector.join(4)
        self.assertFalse(collector.is_alive());self.assertEqual(errors,[])
