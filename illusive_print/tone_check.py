"""Opt-in frozen UI smoke check. Inspect the driver; never confirm a job."""
import json
import sys
import time
import traceback
from types import SimpleNamespace

from PIL import Image


def run(app, folder, samples):
    root = app.root
    folder.mkdir(parents=True, exist_ok=True)
    report = {'frozen': bool(getattr(sys, 'frozen', False)), 'ms': {}}

    def wait(ready):
        deadline = time.monotonic() + 60
        while not ready():
            if time.monotonic() > deadline:
                raise TimeoutError(app.status_var.get())
            root.update()
            time.sleep(.005)
        root.update()

    def measure(name, action, ready=lambda: True):
        start = time.perf_counter()
        action()
        root.update()
        wait(ready)
        report['ms'][name] = round(1000 * (time.perf_counter() - start))

    try:
        report['optional_at_start'] = [m for m in ('numpy', 'reportlab', 'pypdf', 'pillow_heif') if m in sys.modules]
        root.geometry('1080x700+0+0')
        root.update()
        assert not app.color_section.opened and not app.curves_section.opened
        source = folder / 'first.jpg'
        Image.linear_gradient('L').resize((1600, 2400)).convert('RGB').save(source, quality=94)
        measure('import_to_preview', lambda: app.start_import([source]),
                lambda: not app._import_jobs and not app._preview_pending and bool(app.photos))
        measure('color', app.color_section.header.invoke)
        app.exposure_scale.scale.set(1)
        app.highlights_scale.scale.set(-65)
        measure('curves_section', app.curves_section.header.invoke)
        measure('curves_window', app.curves_button.invoke)
        editor = app._curves_editor
        wait(lambda: editor.poll_job is None)
        assert sum(editor.histogram)
        editor.close()
        app.set_curve(((0, 0), (128, 138), (255, 255)), final=True)
        first = app.active_project
        correction = app.correction
        app.new_project()
        assert app.correction.exposure == 0
        app.switch_project(first)
        assert app.correction == correction
        app.zoom_photo(10)
        assert app.photos[0].zoom > 1
        app.reset_frame()
        app.mode_var.set('Фото с рамкой')
        assert 'Фотокарточки' in app.mode_combo.display_value(app.mode_var.get())
        app.mode_var.set('Разделить лист')
        app.paper_var.set('10 × 15 см')
        app.refresh()
        wait(lambda: not app._preview_pending)
        start = time.perf_counter()
        measure('print_dialog', app.print_order)
        dialog = app._print_dialog
        wait(lambda: dialog.paper is not None or dialog.inspection_error not in ('', 'Получение параметров принтера…'))
        report['ms']['print_with_driver'] = round((time.perf_counter() - start) * 1000)
        if 'Canon G3010 series' in dialog.printer_combo.values:
            dialog.printer_var.set('Canon G3010 series')
            wait(lambda: dialog.paper is not None)
            report['canon'] = [dialog.paper.name, dialog.paper.identifier, dialog.paper.width, dialog.paper.height]
            assert not dialog.paper.mismatch(dialog.snapshot.layout)
        dialog.close()
        from .core import export_pdf
        export_pdf(folder / 'tones.pdf', app.photos, app.layout, app.correction)
        batch = folder / 'Фото для проверки'
        batch.mkdir(exist_ok=True)
        Image.new('RGB', (480, 320), (80, 120, 150)).save(batch / 'second photo.png')
        data = root.tk.call('list', str(batch.resolve()), *samples)
        event = SimpleNamespace(widget=app.preview_canvas, data=data)
        app.explorer_drop.drop(event)
        root.update()
        wait(lambda: not app._import_jobs and not app._preview_pending)
        report['imported'] = len(app.photos)
        assert len(app.photos) == 2 + len(samples), app.last_import_errors
        app.set_individual_color(True)
        app.exposure_scale.scale.set(-1)
        assert app.photos[0].correction.exposure == -1 and app.photos[1].correction is None
        app.exposure_scale.reset()
        assert app.photos[0].correction.exposure == 0
        app.reset_color()
        assert not any(app.photos[0].correction.tones)
        report['ok'] = True
    except Exception:
        report['error'] = traceback.format_exc()
    finally:
        (folder / 'result.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        root.destroy()
