"""Opt-in acceptance run in an isolated profile. No Windows printer backend."""
import json
import sys
import time
import traceback
from types import SimpleNamespace

from PIL import Image, ImageDraw, ImageFont

from .core import Correction, effective_correction, export_pdf, render_page
from .metadata import VERSION
from .print_job import PrintJob, PrintSnapshot
from .projects import SessionStore
from .workspace_check import capture


def run(app, folder):
    folder.mkdir(parents=True, exist_ok=True)
    root = app.root
    report = dict(version=VERSION, frozen=bool(getattr(sys, 'frozen', False)), sizes={})

    def settle():
        app.refresh()
        root.update()
        deadline = time.monotonic() + 30
        while app._preview_pending:
            if time.monotonic() > deadline:
                raise TimeoutError(app.status_var.get())
            time.sleep(.01)
            root.update()
        app.draw_preview()
        root.update()

    def shot(name, scroll=0):
        settle()
        app.settings_canvas.yview_moveto(scroll)
        root.update()
        capture(root, folder / (name + '.png'))

    try:
        root.geometry('1260x900+0+0')
        app.language_var.set('Русский')
        app.unit_var.set('mm')
        settle()
        assert not app.color_section.opened and not app.curves_section.opened
        assert not app.photo_curve_button.enabled and not app.fill_button.enabled
        paths = []
        for n, color in enumerate(('#387883', '#be6949', '#59639a', '#9c476f'), 1):
            path = folder / f'Page-{n}.png'
            image = Image.new('RGB', (740, 1050), color)
            draw = ImageDraw.Draw(image)
            draw.rectangle((12, 12, 727, 1037), outline='white', width=6)
            draw.polygon([(370, 45), (314, 130), (355, 130), (355, 196),
                          (385, 196), (385, 130), (426, 130)], fill='white')
            for text, y, size in [('ВЕРХ', 260, 56), (str(n), 550, 262), ('ОТТИСК  /  2.0', 920, 38)]:
                draw.text((370, y), text, font=ImageFont.truetype('arial.ttf', size),
                          anchor='mm', fill='white')
            for x in (20, 675):
                draw.rectangle((x, 495, x + 44, 555), fill='white')
            image.save(path)
            paths.append(path)
        app.add_paths(paths[:1])
        settle()
        app.add_paths(paths[1:2])
        app.select_photo(0)
        app.count_var.set('4')
        app.copy_vars[0].set('2')
        settle()
        a, b = app.photos
        assert a.copies == 2
        shared = ((0, 0), (128, 155), (255, 255))
        app.set_curve(shared, final=True)
        start = time.perf_counter()
        for i,name in enumerate(("layout","photo","color","marks")):
            app.show_tool(i)
            shot(name)
        app.show_tool(2)
        samples = []
        for value in (20,40,60,80,40,0):
            start = time.perf_counter()
            app.shadows_scale.scale.set(value)
            root.update()
            while app._preview_pending and time.perf_counter()-start < 10:
                root.update()
                time.sleep(.002)
            assert not app._preview_pending
            samples.append(round(1000*(time.perf_counter()-start),1))
        report['preview_ms'] = samples
        start = time.perf_counter()
        app.show_color(1)
        root.update_idletasks()
        report['expand_ms'] = round((time.perf_counter()-start)*1000, 1)
        app.photo_curve_button.invoke()
        app.curves_button.invoke()
        editor = app._curves_editor
        editor.press(SimpleNamespace(**dict(zip(('x','y'), editor.to_canvas(128, 155)))))
        editor.motion(SimpleNamespace(**dict(zip(('x','y'), editor.to_canvas(128, 65)))))
        editor.release()
        editor.close()
        own = a.curve
        assert own and own[1][1] == 65 and a.correction is None
        assert effective_correction(b, app.correction).curve == shared
        app.select_photo(1)
        assert app.active_curve() == shared
        app.select_photo(0)
        shot('curves', 1)
        app.before_button.invoke()
        settle()
        assert app.preview_before
        export_pdf(folder / 'curves.pdf', app.photos, app.layout, app.correction)
        snapshot = PrintSnapshot.capture(app.photos, app.layout, app.correction, 0)

        class DryRun:
            def submit(self, printer, settings, files, *args, **kwargs):
                with Image.open(files[0]) as actual:
                    expected = render_page(snapshot.photos, snapshot.layout, 0, snapshot.correction, 300 / 25.4)
                    assert actual.tobytes() == expected.tobytes()
                return 1

        job = PrintJob()
        job._run(snapshot, True, 300, DryRun(), '', {}, None)
        assert job.state == 'sent', list(job.events.queue)
        app.after_button.invoke()
        settle()
        assert not app.preview_before
        app.photos.reverse()
        app.rebuild_library()
        app.select_photo(1)
        assert app.active_curve() == own
        project = app.active_project
        app.new_project()
        assert app.correction == Correction()
        app.switch_project(project)
        app.capture_project()
        store = SessionStore(folder / 'restore.json')
        store.save(app.projects, project.uid)
        app.restore_session(store.load())
        assert app.photos[1].uid == a.uid and app.active_curve() == own
        app.reset_curve()
        assert app.photos[1].curve is None and app.active_curve() == shared
        app.undo()
        assert app.active_curve() == own
        app.all_curve_button.invoke()
        app.reset_curve()
        assert app.photos[1].curve == own and app.correction == Correction()
        app.photo_curve_button.invoke()
        app.reset_curve()
        app.show_tool(0)
        app.mode_var.set('Фото с рамкой')
        shot('cards')
        app.new_project()
        app.add_paths(paths)
        app.mode_var.set('Буклет')
        settle()
        zero = app.layout
        export_pdf(folder / 'booklet-0.pdf', app.photos, zero, app.correction)
        app.inner_margin_var.set('5')
        settle()
        valid = app.layout
        assert valid.inner_margin == 5 and valid.cells() == zero.cells()
        export_pdf(folder / 'booklet-5.pdf', app.photos, valid, app.correction)
        shot('booklet')
        app.turn_page(1)
        shot('back')
        app.inner_margin_var.set('999')
        app.refresh()
        assert app.layout == valid and not app.save_button.enabled and not app.print_button.enabled
        app.inner_margin_var.set('5')
        for lang in ('Русский', 'English'):
            app.language_var.set(lang)
            for size in ('1260x900', '1080x640'):
                root.geometry(size + '+0+0')
                for mode in app.mode_combo.values:
                    app.mode_var.set(mode)
                    settle()
                    assert app.save_button.winfo_ismapped() and app.print_button.winfo_ismapped()
                    assert app.layout is not None, mode
                    report['sizes'][lang + size + mode] = [app.settings_inner.winfo_reqwidth(),
                                                           app.settings_canvas.winfo_width()]
                shot(('en' if lang == 'English' else 'ru') + size)
        app.mode_var.set('Буклет')
        app.show_tool(0)
        app.layout_advanced.set_open(True)
        app.separate_margins_var.set(True)
        app.booklet_method_var.set("Точный размер страницы")
        app.paper_var.set("Свой размер")
        settle()
        app.settings_canvas.yview_moveto(0)
        app.inner_entry.focus_force()
        root.update()
        start = time.perf_counter()
        for widget in (app.inner_entry, app.paper_combo):
            app.settings_canvas.yview_moveto(0)
            root.update()
            previous = app.settings_canvas.yview()[0]
            widget.event_generate('<MouseWheel>', delta=-120)
            root.update()
            assert app.settings_canvas.yview()[0] > previous
        report['scroll_ms'] = round((time.perf_counter()-start)*1000, 1)
        assert app.inner_margin_var.get() == '5'
        before = app.settings_canvas.yview()[0]
        app.refresh()
        root.update()
        assert abs(app.settings_canvas.yview()[0] - before) < .002
        assert root.focus_get() == app.inner_entry
        report['ok'] = True
    except Exception:
        report['error'] = traceback.format_exc()
    finally:
        (folder / 'result.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf8')
        root.destroy()
