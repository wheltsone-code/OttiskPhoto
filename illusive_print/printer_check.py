"""Opt-in packaged integration check. Opens settings; never submits real print jobs."""
from dataclasses import replace
import json
from pathlib import Path
import sys
import time
import traceback
from unittest.mock import patch

from PIL import Image,ImageDraw
from pypdf import PdfReader

from .core import PAPERS
from .metadata import VERSION
from .print_dialog import PrintDialog
from .print_job import PrintSnapshot
from .windows_print import WindowsPrinter
from .workspace_check import capture


def run(app,output):
    output=Path(output).resolve();output.mkdir(parents=True,exist_ok=True)
    report={'version':VERSION,'frozen':bool(getattr(sys,'frozen',False)),'checks':{},'drivers':[]}
    checks=report['checks'];dialog=None
    def wait(predicate,seconds=45):
        deadline=time.monotonic()+seconds
        while not predicate() and time.monotonic()<deadline:app.root.update();time.sleep(.01)
        assert predicate(),'Printer integration check timeout'
    try:
        source=output/'sample.png'
        image=Image.new('RGB',(600,900),'#FD3977');draw=ImageDraw.Draw(image)
        draw.rectangle((0,0,200,300),fill='#204090');draw.text((30,40),'TOP / 40 mm',fill='white');image.save(source);image.close()
        app.add_paths([source]);app.mode_var.set('Задать размер фото')
        app.paper_var.set(next(k for k,v in PAPERS.items() if v==(100,150)))
        app.print_var.set('Свой размер');app.size_lock_var.set(False)
        app.print_w_var.set('40');app.print_h_var.set('40');app.size_lock_var.set(True)
        app.margin_var.set('7');app.gap_var.set('2');app.copy_vars[0].set('4');app.refresh()
        backend=WindowsPrinter();printers=backend.printers()
        name=next((p for p in printers if 'Canon G3010' in p),None)
        if name is None:raise RuntimeError('Canon G3010 driver is required for this explicit integration check')
        app.active_project.print_options={'printer':name}
        with patch('illusive_print.print_dialog.messagebox.askyesno') as prompt:
            dialog=PrintDialog(app,backend=backend)
            wait(lambda:dialog.paper is not None)
            prompt.assert_not_called()
        assert dialog.paper is not None,dialog.inspection_error
        assert dialog.settings.PaperSize==172
        assert (dialog.paper.width,dialog.paper.height)==(101.6,152.4)
        report['drivers'].append(dict(name=name,id=dialog.settings.PaperSize,size=[dialog.paper.width,dialog.paper.height],margins=dialog.paper.margins.values()))
        checks['canon_10x15_is_photo_id172_not_hagaki']=True
        assert dialog.confirm_button.cget('state')=='normal'
        assert not dialog.details.opened and not dialog.override_box.winfo_manager()
        capture(dialog.window,output/'print-dialog-ru.png')
        checks['nominal_photo_has_single_enabled_print_button_without_prompts']=True
        dialog.close();dialog=None
        app.printer_margins_var.set(True);app.toggle_printer_margins()
        assert app._print_dialog is None
        assert app.layout and app.printer_margins_var.get()
        assert app.layout.page_size==(101.6,152.4)
        assert all((r.width,r.height)==(40,40) for r in app.layout.cells())
        snapshot=PrintSnapshot.capture(app.photos,app.layout,app.correction,app.page)
        assert snapshot.layout.driver_margins==app.layout.driver_margins
        checks['automatic_sheet_resolution_exact_dimensions_and_snapshot']=True
        dialog=PrintDialog(app,backend=backend,setup_only=True)
        wait(lambda:dialog.paper is not None)
        assert not dialog.details.winfo_manager()
        assert not dialog.problem_var.get() and 'ppi' not in dialog.summary_var.get()
        capture(dialog.window,output/'margin-dialog-ru.png')
        app.language_var.set('English');app.root.update()
        capture(dialog.window,output/'margin-dialog-en.png')
        app.language_var.set('Русский');app.root.update()
        checks['margin_dialog_only_paper_and_rounded_margins']=True
        dialog.close();dialog=None
        app._start_export(output/'portrait.pdf')
        wait(lambda:app._active_pdf_task is not None and app._active_pdf_task.state in ('done','error','blocked'))
        assert app._active_pdf_task.state=='done',app._active_pdf_task.message
        page=PdfReader(output/'portrait.pdf').pages[0]
        assert abs(float(page.mediabox.width)*25.4/72-101.6)<.001
        checks['frozen_background_pdf_with_driver_margins']=True
        capture(app.root,output/'margins-ru.png')
        app.orientation_var.set('Альбомная');app.refresh()
        wait(lambda:app.layout is not None and app.layout.paper_width>app.layout.paper_height)
        assert abs(app.layout.driver_margins.left-report['drivers'][0]['margins'][1])<.01
        checks['orientation_requeries_asymmetric_driver_margins']=True
        app.language_var.set('English');app.unit_var.set('in');app.root.update()
        capture(app.root,output/'margins-en-in.png')
        checks['ru_en_mm_in_controls']=True
        origin=app.active_project
        current=app.layout
        app.duplicate_project();assert app.layout==current
        app.printer_margins_var.set(False);app.toggle_printer_margins()
        assert app.layout.margin==7 and app.layout.driver_margins is None
        app.switch_project(origin);assert app.printer_margins_var.get()
        checks['independent_project_policy_and_manual_margin_restoration']=True
        app.new_project();assert not app.printer_margins_var.get()
        checks['new_project_starts_without_printer_policy']=True
        # Regression: Canon disables duplex for Glossy Photo Paper (320), but
        # a separately selected manual pass must still print as real simplex.
        from .core import Layout, load_source
        from .windows_print import save_devmode
        from .color_management import to_srgb
        from .preview import load_preview_source
        from pillow_heif import register_heif_opener
        register_heif_opener()
        heic=output/'p3-nclx.heic'
        Image.new('RGB',(64,64),(180,90,60)).save(heic,format='HEIF',quality=-1,chroma=444,
            icc_profile=None,color_primaries=12,transfer_characteristics=13,matrix_coefficients=0)
        with Image.open(heic) as opened:
            expected=to_srgb(opened)
            assert expected.tobytes()!=opened.tobytes()
        assert load_source(heic).tobytes()==expected.tobytes()
        assert load_preview_source(heic).tobytes()==expected.tobytes()
        checks['heif_nclx_p3_converts_in_full_and_screen_paths']=True
        app.add_paths([heic]);app.mode_var.set('Открытка со сгибом')
        app.paper_var.set('A4');app.orientation_var.set('Альбомная');app.refresh()
        glossy=backend.configure(name,app.layout)
        glossy.MediaType=320;glossy.Fields|=0x2000000
        app.active_project.print_options={'printer':name,'devmode':save_devmode(glossy)}
        dialog=PrintDialog(app,backend=backend)
        wait(lambda:dialog.paper is not None)
        assert dialog.settings.MediaType==320
        assert dialog.paper.duplex_supported is False
        assert dialog.confirm_button.cget('state')=='disabled'
        for scope in ('Только лицевые стороны','Только оборотные стороны','Обороты в обратном порядке'):
            dialog.scope_var.set(scope)
            wait(lambda:dialog.paper is not None and dialog._query.done())
            assert dialog.settings.MediaType==320
            assert dialog.settings.Duplex==1
            assert dialog.confirm_button.cget('state')=='normal',dialog.problem_var.get()
            assert not dialog.format_problem()
            assert app.layout.duplex
        capture(dialog.window,output/'manual-pass.png')
        checks['canon_glossy_kept_and_manual_simplex_passes_enabled']=True
        dialog.scope_var.set('Все листы')
        wait(lambda:dialog.paper is not None and dialog._query.done())
        assert dialog.confirm_button.cget('state')=='disabled'
        dialog.close();dialog=None
        plain=backend.configure(name,Layout(mode='postcard',paper_id='A4',paper_width=297,paper_height=210))
        plain.MediaType=1;plain.Fields|=0x2000000
        plain=backend.configure(name,app.layout,saved=save_devmode(plain))
        assert backend.inspect(name,plain).duplex_supported is True
        checks['canon_plain_paper_accepts_driver_duplex']=True
        # Exercise the actual Canon DC and SetICMMode, substituting only the
        # spool/page boundaries and DIB transport. No native StartDoc is called.
        import ctypes
        from ctypes import wintypes
        from unittest.mock import Mock
        simplex=backend.configure(name,Layout(paper_id='A4'),saved=save_devmode(glossy))
        gdi=ctypes.WinDLL('gdi32',use_last_error=True)
        gdi.SetICMMode.argtypes=[wintypes.HDC,ctypes.c_int];gdi.SetICMMode.restype=ctypes.c_int
        observed=[]
        for managed,expected_mode in ((False,2),(True,4)):
            native=backend._dc(name,simplex)
            dc=Mock(wraps=native)
            dc.StartDoc=Mock(return_value=12345)
            # Reproduce StartPage's documented loss of ICM state.
            dc.StartPage=Mock(side_effect=lambda:gdi.SetICMMode(native.GetHandleOutput(),1))
            dc.EndPage=Mock();dc.EndDoc=Mock();dc.AbortDoc=Mock()
            modes=[]
            with patch.object(backend,'_dc',return_value=dc),patch('PIL.ImageWin.Dib') as dib:
                dib.return_value.draw.side_effect=lambda *args:modes.append(gdi.SetICMMode(native.GetHandleOutput(),3))
                backend.submit(name,simplex,[source,source],Layout(paper_id='A4'),managed,'No spool: colour verification')
            assert modes==[expected_mode,expected_mode],modes
            observed.append({'owner':'application' if managed else 'driver','page_icm_states':modes})
            dc.AbortDoc.assert_not_called()
        report['native_colour_probe']=observed
        checks['native_canon_icm_on_each_page_and_application_icc_bypass']=True
        report['physical_printing']='not invoked; no confirmation/submission was performed'
    except Exception:
        report['error']=traceback.format_exc()
    finally:
        if dialog and dialog.window.winfo_exists():dialog.close()
        (output/'result.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
        app.root.destroy()
