"""Regression coverage for tone transfer, shared output and latest-frame UI."""
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image
import pymupdf

from illusive_print.app import IllusivePrintApp, create_root
from illusive_print.color import tone_lut
from illusive_print.core import Correction, Layout, Photo, correct_image, export_pdf
from illusive_print.preview import PreviewRenderer
from illusive_print.print_job import PrintJob, PrintSnapshot
from illusive_print.projects import decode, encode, SessionStore
from tests.support import make_color_samples
from tests.test_beta import FakePrinter


class ToneTests(unittest.TestCase):
    def test_linear_ev_headroom_and_smooth_ranges(self):
        ramp = Image.frombytes('L', (256, 1), bytes(range(256))).convert('RGB')
        self.assertIs(correct_image(ramp, Correction()), ramp)
        for ev, mid in ((-1, 92), (0, 128), (1, 176)):
            self.assertEqual(correct_image(ramp, Correction(exposure=ev)).getpixel((128, 0)), (mid,) * 3)
        recovered = tone_lut(1, 0, 0, 0, -80)
        self.assertLess(recovered[205], recovered[245])
        self.assertLess(recovered[245], 255)
        for key in ('blacks', 'shadows', 'whites', 'highlights'):
            for amount in (-100, -40, 40, 100):
                image = correct_image(ramp, Correction(**{key: amount}))
                r, g, b = [c.tobytes() for c in image.split()]
                self.assertEqual(r, g)
                self.assertEqual(b, g)
                self.assertEqual(sorted(r), list(r))
                self.assertLessEqual(max(y-x for x, y in zip(r, r[1:])), 5)
                self.assertGreater(max(abs(i-v) for i, v in enumerate(r)), 2)
        black, shadow, white, high = [tone_lut(*Correction(**{key: -80}).tones)
                                       for key in ('blacks', 'shadows', 'whites', 'highlights')]
        self.assertLess(black[10], shadow[10])
        self.assertGreater(black[75], shadow[75])
        self.assertGreater(white[175] - high[175], 10)
        self.assertGreater(255 - white[255], 10)

    def test_legacy_and_limits(self):
        old = decode({'$type': 'Correction', 'fields': {'gamma': 1.12}})
        self.assertEqual(old.tones, (0,) * 5)
        for key, bad in [('exposure', 3.1), ('shadows', -101), ('whites', float('nan'))]:
            with self.assertRaises(ValueError):
                replace(old, **{key: bad})
        c = replace(old, exposure=.3, shadows=42, blacks=-55, whites=17, highlights=-60)
        self.assertEqual(decode(encode(c)), c)

    def test_preview_rendered_pdf_and_print_bmp(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'swatches.png'
            pdf = source.with_suffix('.pdf')
            sample = make_color_samples()
            sample.save(source)
            layout = Layout(paper_width=140, paper_height=20, per_sheet=1, margin=0)
            for ev in (-1, 0, 1):
                c = Correction(exposure=ev, blacks=-30, shadows=23, whites=-18, highlights=-70,
                               temperature=.12, tint=-.06, vibrance=.25, curve=((0, 0), (110, 125), (255, 255)))
                photos = [Photo(source, correction=c)]
                expected = correct_image(sample, c)
                preview = PreviewRenderer().prepare(photos, layout, 0, Correction(), 2).image
                export_pdf(pdf, photos, layout, Correction())
                backend = FakePrinter()
                job = PrintJob()
                job._run(PrintSnapshot.capture(photos, layout, Correction(), 0), False, 300, backend, 'Fake', {}, None)
                self.assertEqual(job.state, 'sent')
                bmp = backend.calls[0][2][0]
                with pymupdf.open(pdf) as doc:
                    pix = doc[0].get_pixmap(matrix=pymupdf.Matrix(50.8 / 72, 50.8 / 72))
                    for x in range(20, 280, 40):
                        color = expected.getpixel((x, 20))
                        self.assertEqual(preview.getpixel((x, 20)), color)
                        self.assertEqual(pix.pixel(x, 20), color)
                        self.assertEqual(bmp.getpixel((round(x * 150 / 25.4), bmp.height // 2)), color)

    def test_scopes_restore_and_cancel_obsolete_render(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ', {
                'OTTISK_PHOTO_PREFERENCES': str(Path(folder) / 'prefs.json')}):
            root = create_root()
            try:
                app = IllusivePrintApp(root)
                paths = [Path(folder) / f'{i}.png' for i in range(2)]
                for path in paths:
                    make_color_samples().save(path)
                app.add_paths(paths)
                app.curves_section.header.invoke()
                self.assertFalse(app.color_section.opened)
                app.color_section.header.invoke()
                self.assertTrue(app.curves_section.opened)
                app.exposure_scale.scale.nudge(1)
                self.assertEqual(app.correction.exposure, .1)
                app.set_individual_color(True)
                app.shadows_scale.scale.set(30)
                app.photo_curve_button.invoke()
                app.set_curve(((0, 0), (110, 125), (255, 255)), final=True)
                first = app.photos[0].correction
                self.assertIsNone(app.photos[1].correction)
                app.capture_project()
                store = SessionStore(Path(folder) / 'saved.json')
                store.save(app.projects, app.active_project.uid)
                app.new_project()
                self.assertEqual(app.correction, Correction())
                app.restore_session(store.load())
                self.assertEqual(app.photos[0].correction, first)
                self.assertEqual(app.shadows_scale.scale.get(), 30)
                app.reset_color()
                self.assertEqual(app.photos[0].correction.tones, (0,) * 5)
                self.assertEqual(app.active_curve(), first.curve)
                app.set_individual_color(False)
                app._interactive_background = True
                app.preview_frame(1)
                ready = app._preview_request_key
                app._preview_ready_key = ready
                app._preview_pending = False
                app.correction = replace(app.correction, exposure=1)
                app.preview_frame(1)
                generation = app._preview_generation
                app.correction = replace(app.correction, exposure=.1)
                app.preview_frame(1)
                self.assertFalse(app._preview_pending)
                self.assertGreater(app._preview_generation, generation)
            finally:
                root.destroy()
