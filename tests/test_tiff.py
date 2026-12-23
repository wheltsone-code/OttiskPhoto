from dataclasses import replace
from io import BytesIO
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
import numpy as np
from PIL import Image, ImageCms
from illusive_print.core import Photo, Layout, Correction, load_source, source_size, render_page, export_pdf
from illusive_print.preview import load_preview_source, PreviewRenderer
from illusive_print.tiff_sources import tiff_pages
from illusive_print.color_management import srgb_bytes, to_srgb
from illusive_print.projects import Project, SessionStore
from illusive_print.print_job import PrintSnapshot
from tools.create_tiff_fixtures import make_fixtures


class TiffCoreTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.folder=Path(self.temp.name)
        self.source=make_fixtures(self.folder)

    def tearDown(self):self.temp.cleanup()

    def test_modes_alpha_icc_and_16_bit_png_regression(self):
        for name in ('rgb.TIF','alpha.tiff','gray.TiFf','gray16.tiff'):
            self.assertEqual(load_source(Photo(self.folder/name,tiff_page=0)).mode,'RGB')
        self.assertEqual(load_source(self.folder/'alpha.tiff').tobytes(),load_source(self.folder/'alpha.png').tobytes())
        gray=load_source(self.folder/'gray16.tiff')
        self.assertEqual(gray.getpixel((0,0)),(0,0,0));self.assertEqual(gray.getpixel((79,0)),(255,255,255))
        self.assertTrue(125<=gray.getpixel((40,0))[0]<=131)
        self.assertEqual(gray.tobytes(),load_source(self.folder/'gray16.png').tobytes())
        self.assertEqual(gray.tobytes(),load_source(self.folder/'gray16-big-endian.tif').tobytes())
        cmyk=self.folder/'cmyk-icc.tiff'
        if not cmyk.exists():self.skipTest('No CMYK test ICC available')
        with Image.open(cmyk) as image:
            expected=ImageCms.profileToProfile(image,ImageCms.ImageCmsProfile(BytesIO(image.info['icc_profile'])),
                ImageCms.ImageCmsProfile(BytesIO(srgb_bytes())),outputMode='RGB',
                renderingIntent=1,flags=ImageCms.Flags.BLACKPOINTCOMPENSATION)
        self.assertEqual(load_source(cmyk).tobytes(),expected.tobytes())

    def test_orientation_once_raw_and_lzw(self):
        transforms={2:Image.Transpose.FLIP_LEFT_RIGHT,3:Image.Transpose.ROTATE_180,4:Image.Transpose.FLIP_TOP_BOTTOM,
                    5:Image.Transpose.TRANSPOSE,6:Image.Transpose.ROTATE_270,7:Image.Transpose.TRANSVERSE,8:Image.Transpose.ROTATE_90}
        for compression in ('raw','tiff_lzw'):
            for orientation in range(1,9):
                with self.subTest(compression=compression,orientation=orientation):
                    photo=Photo(self.folder/f'orientation-{orientation}-{compression}.tiff',tiff_page=0)
                    expected=self.source.transpose(transforms[orientation]) if orientation!=1 else self.source
                    actual=load_source(photo);info=source_size(photo)
                    self.assertEqual(actual.size,expected.size)
                    self.assertEqual((info.width_px,info.height_px),expected.size)
                    self.assertEqual(actual.tobytes(),expected.tobytes())
                    self.assertEqual(load_preview_source(photo).tobytes(),actual.tobytes())

    def test_pages_cache_eviction_snapshot_and_session(self):
        from illusive_print.image_cache import FULL_IMAGES,PREVIEW_IMAGES
        path=self.folder/'multipage.TIFF';self.assertEqual(tiff_pages(path),3)
        photos=[Photo(path,tiff_page=i) for i in range(3)]
        pixels=[load_preview_source(p).getpixel((40,40)) for p in photos]
        self.assertEqual(len(set(pixels)),3)
        snap=PrintSnapshot.capture(photos,Layout(),Correction(),0)
        photos[1].tiff_page=0;self.assertEqual(snap.photos[1].tiff_page,1)

    def test_model_roundtrip_and_eviction(self):
        from illusive_print.image_cache import FULL_IMAGES,PREVIEW_IMAGES
        photos=[Photo(self.folder/'multipage.TIFF',tiff_page=i) for i in range(3)]
        before=[load_preview_source(p).tobytes() for p in photos]
        store=SessionStore(self.folder/'state.json');project=Project('TIFF',photos=photos)
        store.save([project],project.uid);restored=store.load()[0][0]
        self.assertEqual([p.tiff_page for p in restored.photos],[0,1,2])
        FULL_IMAGES.clear();PREVIEW_IMAGES.clear()
        self.assertEqual(before,[load_preview_source(p).tobytes() for p in restored.photos])

    def test_preview_pdf_print_raster_geometry_colour_and_page_order(self):
        import pypdfium2 as pdfium
        photos=[Photo(self.folder/'multipage.TIFF',tiff_page=i,mode='fit') for i in range(3)]
        photos[0]=replace(photos[0],rotation=1,flip_x=True,zoom=1.2,offset_x=.2)
        photos[1].correction=Correction(gamma=1.2,temperature=.12)
        layout=Layout(paper_width=20,paper_height=30,per_sheet=1,autorotate=False)
        correction=Correction(vibrance=.15)
        path=self.folder/'pages.pdf';export_pdf(path,photos,layout,correction,300)
        with pdfium.PdfDocument(path) as document:
            self.assertEqual(len(document),3)
            for i in range(3):
                expected=render_page(photos,layout,i,correction,300/25.4)
                preview=PreviewRenderer().prepare(photos,layout,i,correction,300/25.4).image
                page=document[i];bitmap=page.render(scale=300/72)
                try:actual=bitmap.to_pil().convert('RGB').resize(expected.size)
                finally:bitmap.close();page.close()
                self.assertLess(np.abs(np.asarray(actual,dtype=float)-np.asarray(expected,dtype=float)).mean(),3)
                self.assertLess(np.abs(np.asarray(preview,dtype=float)-np.asarray(expected,dtype=float)).mean(),3)


class TiffUiTests(unittest.TestCase):
    def setUp(self):
        from illusive_print.app import create_root,IllusivePrintApp
        self.temp=tempfile.TemporaryDirectory();self.folder=Path(self.temp.name)
        make_fixtures(self.folder)
        self.environment=patch.dict(os.environ,{'OTTISK_PHOTO_PREFERENCES':str(self.folder/'prefs.json')});self.environment.start()
        self.root=create_root();self.app=IllusivePrintApp(self.root);self.root.update()

    def tearDown(self):
        self.root.destroy();self.environment.stop();self.temp.cleanup()

    def wait_import(self):
        deadline=time.monotonic()+20
        while self.app._import_jobs and time.monotonic()<deadline:self.root.update();time.sleep(.005)
        self.assertFalse(self.app._import_jobs)

    def test_open_folder_drop_recovery_and_bad_file_isolation(self):
        import hashlib
        from tests.test_file_drop import send_drop
        app=self.app;path=self.folder/'multipage.TIFF';digest=hashlib.sha256(path.read_bytes()).digest()
        with patch('illusive_print.app.filedialog.askopenfilenames',return_value=[str(path)]) as dialog:
            app.add_dialog();self.wait_import()
            self.assertIn('*.tif',dialog.call_args.kwargs['filetypes'][0][1])
        self.assertEqual([p.tiff_page for p in app.photos],[0,1,2])
        first=app.active_project;app.new_project()
        mixed=self.folder/'mixed';mixed.mkdir()
        for name in ('multipage.TIFF','ordinary.jpg','ordinary.png','damaged.tif'):
            (mixed/name).write_bytes((self.folder/name).read_bytes())
        with patch('illusive_print.app.filedialog.askdirectory',return_value=str(mixed)):
            app.folder_dialog();self.wait_import()
        self.assertEqual(len(app.photos),5);self.assertEqual(len(app.last_import_errors),1)
        self.assertIn('TIFF cannot be read',app.last_import_errors[0])
        send_drop(self.root,[self.folder/'rgb.TIF']);self.assertEqual(len(app.photos),6)
        app.switch_project(first);self.assertEqual([p.tiff_page for p in app.photos],[0,1,2])
        app.capture_project();app._session_store.save(app.projects,first.uid)
        app.restore_session(app._session_store.load());self.root.update()
        self.assertEqual([p.tiff_page for p in app.photos],[0,1,2])
        self.assertEqual(digest,hashlib.sha256(path.read_bytes()).digest())
        from tests.test_beta import FakePrinter
        from illusive_print.print_dialog import PrintDialog
        backend=FakePrinter();dialog=PrintDialog(app,backend=backend);self.root.update()
        self.assertEqual([p.tiff_page for p in dialog.snapshot.photos],[0,1,2])
        dialog.close();self.assertFalse(backend.calls)
