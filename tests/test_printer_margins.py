"""Printer geometry and UI contracts. No physical printer submission."""
from dataclasses import replace
from pathlib import Path
import os
import tempfile
import time
import unittest
from unittest.mock import patch, Mock

from PIL import Image
from pypdf import PdfReader
from illusive_print.core import Layout, EdgeInsets, Photo, Correction, export_pdf, render_page
from illusive_print.print_job import PrintSnapshot
from illusive_print.windows_print import (PaperFormat,DriverPaper,WindowsPrinter,select_paper,
                                         clone_devmode,save_devmode,restore_devmode)
from illusive_print.printer_settings import binding_for, EPOCH
from illusive_print.printer_settings import resolved_layout


class MarginGeometryTests(unittest.TestCase):
    def test_nominal_resolution_preserves_exact_products_and_rejects_other_stocks(self):
        layout=Layout(mode='exact',paper_width=100,paper_height=150,paper_id='10 × 15 см',print_width=40,print_height=40)
        paper=DriverPaper(101.6,152.4,name='4x6',margins=EdgeInsets(3,4,7,9))
        resolved=resolved_layout(layout,paper,hardware=True)
        self.assertEqual(resolved.page_size,(101.6,152.4))
        self.assertEqual((resolved.print_width,resolved.print_height),(40,40))
        self.assertFalse(paper.mismatch(resolved))
        for bad in (DriverPaper(100,148,name='Hagaki',identifier=43),DriverPaper(210,297)):
            with self.assertRaises(ValueError):resolved_layout(layout,bad)
        with self.assertRaises(ValueError):resolved_layout(replace(layout,paper_id='Свой размер'),paper)

    def test_canon_photo_identity_beats_closer_postcard_both_orientations(self):
        formats=[PaperFormat(43,'Hagaki 100x148 mm',100,148),PaperFormat(172,'10x15 cm 4"x6"',101.6,152.4)]
        for size in ((100,150),(150,100)):
            self.assertEqual(select_paper(formats,size,'10 × 15 см').identifier,172)
            self.assertIsNone(select_paper(formats,size,'Свой размер'))
        self.assertIsNone(select_paper(formats[:1],(100,150),'10 × 15 см'))
        self.assertTrue(DriverPaper(100,148,name='Hagaki',identifier=43).mismatch(Layout(paper_id='10 × 15 см',paper_width=100,paper_height=150)))

    def test_asymmetric_area_and_exact_dimensions(self):
        e=EdgeInsets(3,4,7,9)
        layout=Layout(paper_width=100,paper_height=150,driver_margins=e,margin=20,per_sheet=1)
        self.assertEqual(layout.cells()[0].__dict__,dict(x=20,y=20,width=60,height=110))
        exact=replace(layout,mode='exact',print_width=40,print_height=50)
        self.assertTrue(all(sorted((r.width,r.height))==[40,50] for r in exact.cells()))
        self.assertEqual(replace(layout,driver_margins=None).effective_margins,EdgeInsets(20,20,20,20))
        self.assertEqual(replace(layout,driver_margins=EdgeInsets()).cells()[0].width,60)
        self.assertEqual(replace(layout,margin=5).effective_margins,EdgeInsets(5,5,7,9))
        with self.assertRaises(ValueError):replace(exact,print_width=100,print_height=150).validate()

    def test_duplex_intersection_preserves_registration(self):
        from illusive_print.production_geometry import side_cells,mirror_rect
        for edge in ('short','long'):
            layout=Layout(mode='repeat',repeat_duplex=True,paper_width=210,paper_height=297,
                print_width=40,print_height=50,driver_margins=EdgeInsets(3,4,8,12),flip_edge=edge)
            front=side_cells(layout,0);back=side_cells(layout,1)
            self.assertEqual(back,tuple(mirror_rect(r,layout) for r in front))
            for r in front+back:
                self.assertGreaterEqual(r.x,3-1e-7);self.assertGreaterEqual(r.y,4-1e-7)
                self.assertLessEqual(r.x+r.width,202+1e-7);self.assertLessEqual(r.y+r.height,285+1e-7)
        booklet=Layout(mode='booklet',paper_width=297,paper_height=210,booklet_page_size=(70,100),
                       driver_margins=EdgeInsets(3,4,8,12))
        booklet.validate();self.assertTrue(booklet.cells())

    def test_snapshot_pdf_and_raster_share_margins(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'original.png';Image.new('RGB',(240,360),'red').save(path)
            photo=Photo(path,mode='fit')
            layout=Layout(paper_width=100,paper_height=150,per_sheet=1,driver_margins=EdgeInsets(3,4,7,9))
            snapshot=PrintSnapshot.capture([photo],layout,Correction(),0)
            self.assertEqual(snapshot.layout.driver_margins,layout.driver_margins)
            raster=render_page(snapshot.photos,snapshot.layout,0,Correction(),2)
            self.assertEqual(raster.getpixel((0,0)),(255,255,255))
            self.assertEqual(raster.getpixel((100,140)),(255,0,0))
            dest=Path(folder)/'layout.pdf';export_pdf(dest,snapshot.photos,snapshot.layout,Correction())
            import pypdfium2 as pdfium
            pdf=pdfium.PdfDocument(dest);page=pdf[0];bitmap=page.render(scale=2*25.4/72)
            rendered=bitmap.to_pil().convert('RGB')
            self.assertEqual(rendered.getpixel((0,0)),raster.getpixel((0,0)))
            self.assertEqual(rendered.getpixel((100,140)),raster.getpixel((100,140)))
            self.assertAlmostEqual(float(PdfReader(dest).pages[0].mediabox.width)*25.4/72,100,places=4)
            rendered.close();bitmap.close();page.close();pdf.close();raster.close()

    def test_zero_private_devmode_roundtrip_and_simplex(self):
        import pywintypes
        dm=pywintypes.DEVMODEType()
        self.assertEqual(clone_devmode(dm).DriverExtra,0)
        self.assertEqual(restore_devmode(save_devmode(dm),dm).DriverExtra,0)
        dm=pywintypes.DEVMODEType(8);dm.DriverData=b'12345678';dm.Duplex=2;dm.Fields=4096
        backend=WindowsPrinter();requests=[]
        def normalize(hwnd,h,name,out,source,flags):requests.append(source.Duplex);return 1
        with patch.object(backend,'_open',return_value=1),patch.object(backend.api,'ClosePrinter'), \
             patch.object(backend.api,'GetPrinter',return_value={'pDevMode':dm,'pPortName':'p'}), \
             patch.object(backend,'paper_formats',return_value=[]), \
             patch.object(backend.api,'DocumentProperties',side_effect=normalize):
            backend.configure('Mock',Layout())
        self.assertEqual(requests,[1]);self.assertEqual(dm.Duplex,2)

    def test_invalid_caps_and_changed_bounds_block_before_startdoc(self):
        import pywintypes
        dm=pywintypes.DEVMODEType(8);dm.DriverData=b'12345678';dm.Scale=100;dm.Copies=1;dm.Fields=272
        dc=Mock();caps={88:254,90:254,110:1000,111:1500,112:30,113:40,8:900,10:1370}
        dc.GetDeviceCaps.side_effect=caps.__getitem__
        paper=WindowsPrinter.inspect_dc(dc,dm)
        self.assertEqual(paper.margins,EdgeInsets(3,4,7,9))
        caps[88]=0
        with self.assertRaises(ValueError):WindowsPrinter.inspect_dc(dc,dm)
        caps[88]=254
        gdi=Mock();gdi.SetICMMode.return_value=1
        backend=WindowsPrinter()
        with patch.object(backend,'_dc',return_value=dc),patch('illusive_print.windows_print.ctypes.WinDLL',return_value=gdi):
            with self.assertRaisesRegex(ValueError,'Поля принтера изменились'):
                backend.submit('Mock',dm,[],Layout(paper_width=100,paper_height=150,driver_margins=EdgeInsets(3,4,7,8)),False,'Check')
        dc.StartDoc.assert_not_called()

    def test_saved_vendor_options_survive_paper_and_orientation_reconciliation(self):
        import pywintypes
        dm=pywintypes.DEVMODEType(8);dm.DriverData=b'default!';dm.Orientation=1
        previous=clone_devmode(dm);previous.DriverData=b'photoICC';previous.MediaType=7
        backend=WindowsPrinter();requests=[]
        def normalize(hwnd,h,name,out,source,flags):
            requests.append((source.DriverData,source.MediaType,source.Orientation,source.PaperSize));return 1
        with patch.object(backend,'_open',return_value=1),patch.object(backend.api,'ClosePrinter'), \
             patch.object(backend.api,'GetPrinter',return_value={'pDevMode':dm,'pPortName':'p'}), \
             patch.object(backend,'paper_formats',return_value=[PaperFormat(172,'4x6',101.6,152.4)]), \
             patch.object(backend.api,'DocumentProperties',side_effect=normalize):
            backend.configure('Mock',Layout(paper_width=152.4,paper_height=101.6,paper_id='Свой размер'),saved=save_devmode(previous))
        self.assertEqual(requests,[(b'photoICC',7,2,172)])
        self.assertEqual(dm.DriverData,b'default!')


class MarginUITests(unittest.TestCase):
    def setUp(self):
        from illusive_print.app import create_root,IllusivePrintApp
        self.temp=tempfile.TemporaryDirectory();self.folder=Path(self.temp.name)
        self.env=patch.dict(os.environ,{'OTTISK_PHOTO_PREFERENCES':str(self.folder/'prefs.json')});self.env.start()
        self.root=create_root();self.app=IllusivePrintApp(self.root)

    def tearDown(self):
        self.root.destroy();self.env.stop();self.temp.cleanup()

    def pump(self,predicate):
        deadline=time.monotonic()+5
        while not predicate() and time.monotonic()<deadline:self.root.update();time.sleep(.005)
        self.assertTrue(predicate())

    def photo_order(self):
        path=self.folder/'photo.png';Image.new('RGB',(200,300),'red').save(path)
        self.app.add_paths([path]);self.app.paper_var.set('10 × 15 см');self.app.refresh()

    def test_nominal_order_uses_single_print_button_without_prompts(self):
        from tests.test_beta import FakePrinter
        from illusive_print.print_dialog import PrintDialog
        class Backend(FakePrinter):
            def configure(inner,name,layout):
                result=super().configure(name,layout)
                inner.paper=DriverPaper(101.6,152.4,name='4x6',margins=EdgeInsets(3,4,7,9))
                return result
        self.photo_order();backend=Backend()
        with patch('illusive_print.print_dialog.messagebox.askyesno') as prompt:
            dialog=PrintDialog(self.app,backend=backend)
            self.assertEqual(dialog.confirm_button.cget('state'),'normal')
            self.assertEqual(self.app.layout.page_size,(101.6,152.4))
            self.assertFalse(dialog.details.opened)
            self.assertFalse(dialog.override_box.winfo_manager())
            self.assertNotIn('обрез',dialog.summary_var.get())
            dialog.confirm();dialog.confirm()
            self.pump(lambda:dialog.job.state not in ('queued','preparing','sending'))
            self.assertEqual(dialog.job.state,'sent');self.assertEqual(len(backend.calls),1)
            self.assertFalse(backend.calls[0][3].driver_margins)
            prompt.assert_not_called()
            dialog.close()

    def test_toggle_queries_default_without_dialog_and_keeps_preview_and_pdf(self):
        from tests.test_beta import FakePrinter
        class Backend(FakePrinter):
            def configure(inner,name,layout):
                time.sleep(.12)
                result=super().configure(name,layout)
                inner.paper=DriverPaper(101.6,152.4,name='4x6',margins=EdgeInsets(3,4,7,9))
                return result
        self.photo_order();app=self.app
        with patch('illusive_print.windows_print.WindowsPrinter',return_value=Backend()), \
             patch.object(app,'open_printer_settings') as dialog:
            app.printer_margins_var.set(True);app.toggle_printer_margins()
            self.assertIsNotNone(app.layout)
            self.assertEqual(app.save_button.cget('state'),'normal')
            self.assertEqual(app.print_button.cget('state'),'disabled')
            self.pump(lambda:app.printer_binding is not None)
            self.assertEqual(app.layout.page_size,(101.6,152.4))
            self.assertEqual(app.print_button.cget('state'),'normal')
            self.assertNotEqual(app.status_var.get(),'Обновление полей…')
            dialog.assert_not_called()
        destination=self.folder/'resolved.pdf';app._start_export(destination)
        self.pump(lambda:destination.exists())
        self.assertAlmostEqual(float(PdfReader(destination).pages[0].mediabox.width)*25.4/72,101.6,places=4)

    def test_query_error_keeps_document_and_can_retry(self):
        from tests.test_beta import FakePrinter
        class Backend(FakePrinter):
            broken=True
            def configure(inner,name,layout):
                if inner.broken:raise OSError('Driver offline')
                result=super().configure(name,layout)
                inner.paper=replace(inner.paper,margins=EdgeInsets(3,4,7,9));return result
        self.photo_order();app=self.app;backend=Backend()
        with patch('illusive_print.windows_print.WindowsPrinter',return_value=backend):
            app.printer_margins_var.set(True);app.toggle_printer_margins()
            self.pump(lambda:'Не удалось' in app._margin_messages.get(app.active_project.uid,''))
            self.assertIsNotNone(app.layout)
            self.assertEqual(app.save_button.cget('state'),'normal')
            self.assertEqual(app.print_button.cget('state'),'disabled')
            self.assertNotIn(' / ',app.status_var.get())
            destination=self.folder/'offline.pdf';app._start_export(destination)
            self.pump(lambda:destination.exists())
            backend.broken=False
            app.printer_margins_var.set(False);app.toggle_printer_margins()
            app.printer_margins_var.set(True);app.toggle_printer_margins()
            self.pump(lambda:app.printer_binding is not None)
            self.assertEqual(app.print_button.cget('state'),'normal')

    def test_margin_setup_contains_only_relevant_summary(self):
        from tests.test_beta import FakePrinter
        from illusive_print.print_dialog import PrintDialog
        backend=FakePrinter()
        original=backend.configure
        def configure(name,layout):
            settings=original(name,layout);backend.paper=replace(backend.paper,margins=EdgeInsets(3.386666,2.963333,3.429,5.037666));return settings
        backend.configure=configure
        dialog=PrintDialog(self.app,backend=backend,setup_only=True)
        self.assertNotIn('ppi',dialog.summary_var.get());self.assertNotIn('отпечатков',dialog.summary_var.get())
        self.assertIn('3.39',dialog.summary_var.get());self.assertNotIn('3.386666',dialog.summary_var.get())
        from illusive_print.i18n import translate
        self.assertIn('Margins:',translate(dialog.summary_var.get(),'en'))
        self.assertEqual(translate('Поля: 25.4 / 50.8 / 76.2 / 101.6 мм','en','in'),'Margins: 1 / 2 / 3 / 4 in')
        self.assertFalse(dialog.details.winfo_manager());self.assertEqual(dialog.problem_var.get(),'')
        dialog.close()

    def test_setup_empty_project_toggle_restore_duplicate_and_recovery(self):
        from tests.test_beta import FakePrinter
        from illusive_print.print_dialog import PrintDialog
        from illusive_print.projects import project_data,project_from_data
        class Backend(FakePrinter):
            def configure(inner,name,layout):
                value=super().configure(name,layout)
                inner.paper=replace(inner.paper,margins=EdgeInsets(3,4,7,9))
                return value
        app=self.app;app.margin_var.set('11');app.refresh()
        dialog=PrintDialog(app,backend=Backend(),setup_only=True)
        dialog.apply_driver_layout()
        self.assertTrue(app.printer_margins_var.get())
        self.assertEqual(app.layout.driver_margins,EdgeInsets(3,4,7,9))
        original=app.active_project;app.capture_project()
        recovered=project_from_data(project_data(original))
        self.assertTrue(recovered.settings['printer_margins_var'])
        duplicate=app.duplicate_project()
        self.assertEqual(app.layout.driver_margins,EdgeInsets(3,4,7,9))
        app.printer_margins_var.set(False);app.toggle_printer_margins()
        self.assertEqual(app.layout.effective_margins,EdgeInsets(11,11,11,11))
        app.switch_project(original)
        self.assertTrue(app.printer_margins_var.get())
        app.new_project();self.assertFalse(app.printer_margins_var.get())

    def test_async_query_keeps_tk_available_and_cancel_is_safe(self):
        import threading
        from tests.test_beta import FakePrinter
        from illusive_print.print_dialog import PrintDialog
        ui_thread = threading.get_ident()
        discovery_threads = []
        class SlowBackend(FakePrinter,WindowsPrinter):
            def printers(inner):
                discovery_threads.append(threading.get_ident())
                return super().printers()

            def configure(inner,name,layout):
                time.sleep(.15)
                result=super().configure(name,layout)
                inner.paper=replace(inner.paper,margins=EdgeInsets(3,4,7,9))
                return result
        started=time.monotonic();dialog=PrintDialog(self.app,backend=SlowBackend(),setup_only=True)
        tick=[];self.root.after(10,lambda:tick.append(True))
        deadline=time.monotonic()+5
        while dialog.paper is None and time.monotonic()<deadline:self.root.update();time.sleep(.005)
        self.assertTrue(tick);self.assertIsNotNone(dialog.paper)
        self.assertEqual(len(discovery_threads), 1)
        self.assertNotEqual(discovery_threads[0], ui_thread)
        dialog.close()
        self.assertFalse(self.app.printer_margins_var.get())

    def test_changed_driver_sheet_requires_explicit_adoption(self):
        from tests.test_beta import FakePrinter
        from illusive_print.print_dialog import PrintDialog
        backend=FakePrinter();dialog=PrintDialog(self.app,backend=backend,setup_only=True)
        dialog.paper=DriverPaper(101.6,152.4,name='4x6',margins=EdgeInsets(3,4,7,9))
        with patch('illusive_print.print_dialog.messagebox.askyesno',return_value=False):dialog.apply_driver_layout()
        self.assertEqual(self.app.layout.page_size,(210,297))
        with patch('illusive_print.print_dialog.messagebox.askyesno',return_value=True):dialog.apply_driver_layout()
        self.assertEqual(self.app.layout.page_size,(101.6,152.4))


if __name__=='__main__':unittest.main()
