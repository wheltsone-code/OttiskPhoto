"""Opt-in real-app TIFF acceptance check; never sends a print job."""
import hashlib
import json
from pathlib import Path
import sys
import time
import traceback
from unittest.mock import patch
import numpy as np
from PIL import Image
from .core import Photo,Correction,load_source,render_page,source_size
from .metadata import VERSION
from .print_job import PrintSnapshot
from .preview import load_preview_source
from .workspace_check import capture


def run(app, output, fixtures):
    output=Path(output);output.mkdir(parents=True,exist_ok=True)
    fixtures=Path(fixtures)
    report=dict(version=VERSION,frozen=bool(getattr(sys,'frozen',False)),checks={},physical_print_submitted=False)
    checks=report['checks'];ticks=[];alive=[True]
    def heartbeat():
        ticks.append(time.monotonic())
        if alive[0]:app.root.after(20,heartbeat)
    def wait(predicate):
        end=time.monotonic()+120
        while not predicate() and time.monotonic()<end:app.root.update();time.sleep(.005)
        assert predicate(),'TIFF check timeout'
    try:
        app.root.after(20,heartbeat)
        names=['rgb.TIF','alpha.tiff','gray.TiFf','gray16.tiff','gray16-big-endian.tif','cmyk-icc.tiff',
               'orientation-6-tiff_lzw.tiff','multipage.TIFF','large-24MP.tiff','ordinary.jpg','ordinary.png','damaged.tif']
        paths=[fixtures/name for name in names]
        hashes={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
        started=time.perf_counter();app.start_import(paths)
        wait(lambda:not app._import_jobs)
        report['import_seconds']=time.perf_counter()-started
        assert len(app.photos)==13,(len(app.photos),app.last_import_errors)
        assert len(app.last_import_errors)==1 and 'TIFF cannot be read' in app.last_import_errors[0]
        checks['mixed_background_import_bad_file_isolation']=True
        multiple=[p for p in app.photos if p.path.name=='multipage.TIFF']
        assert [p.tiff_page for p in multiple]==[0,1,2]
        assert len(set(load_preview_source(p).getpixel((40,40)) for p in multiple))==3
        checks['multipage_order_and_distinct_cache_keys']=True
        oriented=next(p for p in app.photos if p.path.name.startswith('orientation-6'))
        assert load_source(oriented).size==(60,80)
        assert (source_size(oriented).width_px,source_size(oriented).height_px)==(60,80)
        checks['orientation_once_and_native_dimensions']=True
        grey=load_source(fixtures/'gray16.tiff')
        assert 125<=grey.getpixel((40,0))[0]<=131
        assert grey.tobytes()==load_source(fixtures/'gray16-big-endian.tif').tobytes()
        assert grey.tobytes()==load_source(fixtures/'gray16.png').tobytes()
        assert load_source(fixtures/'alpha.tiff').tobytes()==load_source(fixtures/'alpha.png').tobytes()
        checks['unsigned_16_to_8_and_png_alpha_rules']=True
        from PIL import ImageCms
        from io import BytesIO
        from .color_management import srgb_bytes
        with Image.open(fixtures/'cmyk-icc.tiff') as original:
            expected=ImageCms.profileToProfile(original,ImageCms.ImageCmsProfile(BytesIO(original.info['icc_profile'])),
                ImageCms.ImageCmsProfile(BytesIO(srgb_bytes())),outputMode='RGB')
        assert load_source(fixtures/'cmyk-icc.tiff').tobytes()==expected.tobytes()
        checks['cmyk_icc_matches_littlecms']=True
        large=next(p for p in app.photos if p.path.name.startswith('large-'))
        assert max(load_preview_source(large).size)<=1024
        checks['large_24mp_tiff_screen_pyramid']=True
        app.selected=0;app.selected_rows={0};app.reflect_photos();app.rotate_photo()
        app.undo();app.undo();assert not app.photos[0].flip_x and app.photos[0].rotation==0
        app.photos[0].zoom=1.15;app.photos[0].offset_x=.15;app.photos[0].rotation=1;app.photos[0].flip_y=True
        app.photos[1].correction=Correction(gamma=1.2,temperature=.1)
        app.paper_var.set('Свой размер');app.paper_w_var.set('20');app.paper_h_var.set('30');app.count_var.set('1')
        app.output_ppi_var.set('300');app.refresh();app.root.update()
        wait(lambda:not app._preview_pending)
        origin=app.active_project
        app.capture_project();app._session_store.save(app.projects,origin.uid)
        restored=app._session_store.load()[0][0]
        assert [(p.path,p.tiff_page) for p in restored.photos]==[(p.path,p.tiff_page) for p in app.photos]
        checks['editing_undo_and_session_frame_references']=True
        class Backend:
            from .windows_print import DriverPaper
            def printers(self):return ['TIFF check - no physical printer']
            def default(self):return self.printers()[0]
            def configure(self,name,layout):self.paper=self.DriverPaper(*layout.page_size);return {}
            def inspect(self,name,settings):return self.paper
            def submit(self,*args,**kwargs):raise AssertionError('Physical submission is forbidden')
        from .print_dialog import PrintDialog
        dialog=PrintDialog(app,backend=Backend());app.root.update()
        assert [p.tiff_page for p in dialog.snapshot.photos]==[p.tiff_page for p in app.photos]
        dialog.close();checks['print_dialog_snapshot_without_submission']=True
        capture(app.root,output/'tiff-ru.png')
        app.language_var.set('English');app.root.update();capture(app.root,output/'tiff-en.png')
        checks['ru_en_preview']=True
        snapshot=PrintSnapshot.capture(app.photos,app.layout,app.correction,app.page)
        target=output/'tiff-export.pdf';app._start_export(target);app.new_project()
        with patch('illusive_print.workspace.messagebox.askyesno',return_value=True):app.close_project(origin)
        wait(lambda:all(t.state in ('done','error','cancelled','blocked') for t in app.output_manager.tasks))
        assert target.exists(),[(t.state,t.message) for t in app.output_manager.tasks]
        import pypdfium2 as pdfium
        errors=[]
        with pdfium.PdfDocument(target) as document:
            assert len(document)==len(snapshot.pages(False))
            for index in range(len(document)):
                expected=render_page(snapshot.photos,snapshot.layout,index,snapshot.correction,300/25.4)
                page=document[index];bitmap=page.render(scale=300/72)
                try:actual=bitmap.to_pil().convert('RGB').resize(expected.size)
                finally:bitmap.close();page.close()
                errors.append(float(np.abs(np.asarray(expected,dtype=float)-np.asarray(actual,dtype=float)).mean()))
        assert max(errors)<3,errors
        report['pdf_mean_absolute_rgb_errors']=errors
        checks['background_pdf_matches_print_rasters_after_project_close']=True
        assert all(hashlib.sha256(p.read_bytes()).hexdigest()==hashes[p.name] for p in paths)
        checks['original_files_unchanged']=True
        report['passed']=all(checks.values())
    except Exception:report['passed']=False;report['error']=traceback.format_exc()
    finally:
        alive[0]=False
        report['heartbeat_max_gap_seconds']=max((b-a for a,b in zip(ticks,ticks[1:])),default=0)
        (output/'tiff-check.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        app.root.destroy()
