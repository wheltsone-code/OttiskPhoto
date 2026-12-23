"""Colour boundaries and manual passes: no physical printer submissions."""
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

from illusive_print.color_management import to_srgb, srgb_bytes
from illusive_print.core import Correction, Layout, Photo, load_source, render_page
from illusive_print.print_job import PrintJob, PrintSnapshot
from illusive_print.windows_print import DriverPaper, WindowsPrinter


class HeifColourTests(unittest.TestCase):
    def test_p3_nclx_is_converted_not_relabelled_and_is_idempotent(self):
        image = Image.new('RGB', (16, 16), (180, 90, 60))
        image.info['nclx_profile'] = dict(color_primaries=12, transfer_characteristics=13)
        actual = to_srgb(image)
        # Independently checked against LittleCMS with Apple's Display P3 ICC.
        self.assertEqual(actual.getpixel((0, 0)), (193, 83, 51))
        self.assertNotEqual(actual.tobytes(), image.tobytes())
        self.assertEqual(to_srgb(actual).tobytes(), actual.tobytes())
        self.assertNotIn('nclx_profile', actual.info)
        self.assertEqual(actual.info['icc_profile'], srgb_bytes())

    def test_srgb_ramp_and_icc_precedence(self):
        image = Image.fromarray(np.arange(256, dtype=np.uint8).reshape((16, 16))).convert('RGB')
        image.info['nclx_profile'] = dict(color_primaries=1, transfer_characteristics=13)
        self.assertEqual(to_srgb(image).tobytes(), image.tobytes())
        image.info['icc_profile'] = srgb_bytes()
        image.info['nclx_profile']['color_primaries'] = 12
        self.assertEqual(to_srgb(image).tobytes(), image.tobytes())

    def test_unknown_or_hdr_is_never_silently_assigned_srgb(self):
        for primaries, transfer in ((9, 16), (9, 18), (99, 13)):
            image = Image.new('RGB', (2, 2))
            image.info['nclx_profile'] = dict(color_primaries=primaries, transfer_characteristics=transfer)
            with self.assertRaisesRegex(ValueError, 'NCLX'):
                to_srgb(image)

    def test_real_heif_nclx_file_uses_common_import_and_preview(self):
        from pillow_heif import register_heif_opener
        from illusive_print.preview import load_preview_source
        register_heif_opener()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'p3.heic'
            Image.new('RGB', (32, 32), (180, 90, 60)).save(
                path, format='HEIF', quality=-1, chroma=444, icc_profile=None,
                color_primaries=12, transfer_characteristics=13, matrix_coefficients=0)
            with Image.open(path) as decoded:
                self.assertEqual(decoded.info['nclx_profile']['color_primaries'], 12)
                self.assertFalse(decoded.info.get('icc_profile'))
                expected = to_srgb(decoded)
                self.assertNotEqual(expected.tobytes(), decoded.tobytes())
            actual = load_source(path)
            self.assertEqual(actual.tobytes(), expected.tobytes())
            self.assertEqual(load_preview_source(path).tobytes(), expected.tobytes())


class ManualPrintTests(unittest.TestCase):
    def test_manual_passes_keep_blank_backs_and_booklet_order(self):
        from tests.test_beta import FakePrinter
        with tempfile.TemporaryDirectory() as folder:
            photos = []
            for index in range(8):
                path = Path(folder) / f'{index}.png'
                Image.new('RGB', (20, 20), (index * 30, 30, 60)).save(path)
                photos.append(Photo(path))
            layout = Layout(mode='booklet', paper_width=100, paper_height=70, margin=3)
            snap = PrintSnapshot.capture(photos, layout, Correction(), 0)
            self.assertEqual(list(snap.pages('fronts')), [0, 2])
            self.assertEqual(list(snap.pages('backs')), [1, 3])
            self.assertEqual(list(snap.pages('backs_reverse')), [3, 1])
            for scope in ('fronts', 'backs', 'backs_reverse'):
                backend = FakePrinter()
                job = PrintJob()
                job._run(snap, scope, 300, backend, 'Fake', {}, None)
                self.assertEqual(job.state, 'sent')
                self.assertFalse(backend.calls[0][3].duplex)
                for page, image in zip(snap.pages(scope), backend.calls[0][2]):
                    expected = render_page(snap.photos, layout, page, Correction(), 300 / 25.4)
                    self.assertEqual(image.tobytes(), expected.tobytes())
            blank = PrintSnapshot.capture(photos, replace(layout, mode='postcard', panels=(photos[0].uid, None, None, None)), Correction(), 0)
            self.assertEqual(list(blank.pages('backs')), [1])
            self.assertEqual(blank.prints('backs'), 0)

    def test_unsupported_media_blocks_duplex_but_allows_verified_simplex_pass(self):
        snap = PrintSnapshot((), Layout(mode='postcard', paper_id='A4'), Correction(), 0)
        paper = DriverPaper(210, 297, duplex_supported=False, duplex_mode=1)
        self.assertIn('бумаги', paper.mismatch(snap.layout))
        self.assertEqual(paper.mismatch(snap.driver_layout('fronts')), '')
        self.assertTrue(replace(paper, width=100).mismatch(snap.driver_layout('fronts')))
        self.assertTrue(replace(paper, scale=90).mismatch(snap.driver_layout('backs')))


class PrintColourOwnershipTests(unittest.TestCase):
    def test_printfab_driver_owns_colour_without_windows_icm(self):
        import pywintypes
        dm = pywintypes.DEVMODEType(8)
        dm.DriverData = b'vendor!!'
        backend = WindowsPrinter()
        dc, gdi = Mock(), Mock()
        dc.GetHandleOutput.return_value = 123
        dc.GetDeviceCaps.side_effect = {88:254,90:254,110:1000,111:1500,112:0,113:0,8:1000,10:1500}.__getitem__
        gdi.SetICMMode.return_value = 1
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'page.bmp'
            Image.new('RGB', (20, 30), 'red').save(path)
            with patch.object(backend, '_is_printfab', return_value=True), \
                 patch.object(backend, '_dc', return_value=dc) as create, \
                 patch('illusive_print.windows_print.ctypes.WinDLL', return_value=gdi), \
                 patch('PIL.ImageWin.Dib'):
                backend.submit('Queue', dm, [path], Layout(paper_width=100, paper_height=150), False, 'Colour')
            self.assertEqual([call.args for call in gdi.SetICMMode.call_args_list], [(123, 1), (123, 1)])
            self.assertEqual(create.call_args.args[1].ICMMethod, 3)

    def test_printfab_detection_uses_driver_not_queue_name(self):
        backend = WindowsPrinter()
        with patch.object(backend, '_open', return_value='handle'), \
             patch.object(backend.api, 'GetPrinter', return_value={'pDriverName': 'PrintFab Pro'}), \
             patch.object(backend.api, 'ClosePrinter') as close:
            self.assertTrue(backend._is_printfab('Renamed queue'))
            close.assert_called_once_with('handle')

    def test_printfab_application_colour_falls_back_to_icm_off(self):
        import pywintypes
        dm = pywintypes.DEVMODEType(8)
        dm.DriverData = b'vendor!!'
        backend = WindowsPrinter()
        dc, gdi = Mock(), Mock()
        dc.GetHandleOutput.return_value = 123
        dc.GetDeviceCaps.side_effect = {88:254,90:254,110:1000,111:1500,112:0,113:0,8:1000,10:1500}.__getitem__
        gdi.SetICMMode.side_effect = [0, 1, 1]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'page.bmp'
            Image.new('RGB', (20, 30), 'red').save(path)
            with patch.object(backend, '_is_printfab', return_value=True), \
                 patch.object(backend, '_dc', return_value=dc) as create, \
                 patch('illusive_print.windows_print.ctypes.WinDLL', return_value=gdi), \
                 patch('PIL.ImageWin.Dib'):
                backend.submit('Queue', dm, [path], Layout(paper_width=100, paper_height=150), True, 'Colour')
        self.assertEqual([call.args for call in gdi.SetICMMode.call_args_list], [(123, 4), (123, 1), (123, 1)])
        self.assertEqual(create.call_args.args[1].ICMMethod, 1)

    def test_colour_mode_is_restored_after_startpage_before_each_bitmap(self):
        import pywintypes
        dm=pywintypes.DEVMODEType(8);dm.DriverData=b'vendor!!'
        dm.Scale=100;dm.Copies=1;dm.Fields=16|256
        backend=WindowsPrinter()
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'page.bmp';Image.new('RGB',(20,30),'red').save(path)
            for managed,mode,method in ((False,2,3),(True,4,1)):
                with self.subTest(managed=managed):
                    events=[];dc=Mock();gdi=Mock()
                    dc.GetHandleOutput.return_value=123
                    dc.GetDeviceCaps.side_effect={88:254,90:254,110:1000,111:1500,112:0,113:0,8:1000,10:1500}.__getitem__
                    dc.StartDoc.side_effect=lambda *a:events.append('document') or 42
                    dc.StartPage.side_effect=lambda:events.append('page')
                    gdi.SetICMMode.side_effect=lambda handle,value:events.append(('colour',value)) or 1
                    with patch.object(backend,'_dc',return_value=dc) as create, \
                         patch('illusive_print.windows_print.ctypes.WinDLL',return_value=gdi), \
                         patch('PIL.ImageWin.Dib') as dib:
                        dib.return_value.draw.side_effect=lambda *a:events.append('bitmap')
                        backend.submit('Fake',dm,[path,path],Layout(paper_width=100,paper_height=150),managed,'Colour')
                    self.assertEqual(events,[('colour',mode),'document','page',('colour',mode),'bitmap','page',('colour',mode),'bitmap'])
                    self.assertEqual(create.call_args.args[1].ICMMethod,method)
                    self.assertEqual(create.call_args.args[1].DriverData,dm.DriverData)
                    dc.AbortDoc.assert_not_called()

    def test_colour_failure_before_submission_never_creates_a_job(self):
        import pywintypes
        backend=WindowsPrinter();dc=Mock();gdi=Mock();gdi.SetICMMode.return_value=0
        with patch.object(backend,'_dc',return_value=dc), \
             patch('illusive_print.windows_print.ctypes.WinDLL',return_value=gdi):
            with self.assertRaisesRegex(OSError,'цветом'):
                backend.submit('Fake',pywintypes.DEVMODEType(),[],Layout(),False,'Colour')
        dc.StartDoc.assert_not_called();dc.DeleteDC.assert_called_once()


if __name__ == '__main__':
    unittest.main()
