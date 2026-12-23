from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PIL import Image
import pymupdf
from reportlab.pdfgen.canvas import Canvas

from illusive_print.color import IDENTITY
from illusive_print.core import (Correction, Layout, Photo, Rect, InnerMarginError,
                                 export_pdf, render_page, effective_correction)
from illusive_print.preview import PreviewRenderer
from illusive_print.production_geometry import (side_cells, placements, fold_guides,
                                                cut_geometry, spread_grid)
from illusive_print.projects import Project, project_data, project_from_data


class ReleaseChecks(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        path = self.folder / 'source.png'
        Image.new('RGB', (250, 400), '#807060').save(path)
        self.photos = [Photo(path) for _ in range(4)]

    def test_booklet_zero_and_both_bindings(self):
        base = Layout(mode='booklet', paper_width=297, paper_height=210, margin=3, gap=7)
        self.assertEqual(base.cells(), (Rect(3,3,142.5,204),Rect(151.5,3,142.5,204)))
        with self.assertRaises(InnerMarginError):
            replace(base, inner_margin=142.5).validate()
        for edge in ('long','short'):
            for fixed, w, h in ((None,297,210), ((70,100),300,120), ((70,100),120,300)):
                zero = replace(base, flip_edge=edge, paper_width=w, paper_height=h,
                               booklet_page_size=fixed, booklet_copies=2 if fixed else 1)
                layout = replace(zero, inner_margin=5)
                layout.validate()
                turned = fixed and spread_grid(layout)[4]
                for page in (0,1):
                    self.assertEqual(fold_guides(layout,page), fold_guides(zero,page))
                    self.assertEqual(cut_geometry(layout,page), cut_geometry(zero,page))
                    cells = side_cells(zero,page)
                    self.assertEqual(len(cells), 2*layout.booklet_copies)
                    for slot, cell in enumerate(cells):
                        self.assertEqual(zero.photo_area(cell,slot), cell)
                        expected = (Rect(cell.x, cell.y+5*(slot%2), cell.width, cell.height-5)
                                    if turned else Rect(cell.x+5*(slot%2), cell.y, cell.width-5, cell.height))
                        self.assertEqual(placements(self.photos,layout,page)[slot].paint, expected)

    def test_vector_and_raster_pdf_gutter_matches_print_and_preview(self):
        source = self.folder / 'original.pdf'
        pdf = Canvas(str(source), pagesize=(250,400))
        pdf.setFillColorRGB(.3,.4,.5)
        pdf.rect(0,0,250,400,stroke=0,fill=1)
        pdf.showPage()
        pdf.save()
        for vector in (True,False):
            for mode in ('fit','fill'):
                photos = [Photo(source, pdf_page=0, mode=mode) if vector else replace(p,mode=mode)
                          for p in self.photos]
                for margin in (0,5):
                    layout = Layout(mode='booklet', paper_width=100, paper_height=80, margin=0,
                                    inner_margin=margin, autorotate=False)
                    path = self.folder / f'{mode}-{vector}-{margin}.pdf'
                    export_pdf(path, photos, layout, Correction())
                    with pymupdf.open(path) as doc:
                        self.assertEqual(len(doc),2)
                        for page in (0,1):
                            if vector:
                                self.assertFalse(doc[page].get_images())
                                self.assertTrue(doc[page].get_drawings())
                            pix = doc[page].get_pixmap(matrix=pymupdf.Matrix(25.4*4/72,25.4*4/72))
                            screen = PreviewRenderer().prepare(photos,layout,page,Correction(),4).image
                            printed = render_page(photos,layout,page,Correction(),4)
                            for x in (43,46,49,51,54,57):
                                white = abs(x-50) < margin
                                for color in (pix.pixel(x*4,160),screen.getpixel((x*4,160)),
                                              printed.getpixel((x*4,160))):
                                    self.assertEqual(min(color)>245, white, (vector,mode,page,x,color))

    def test_before_does_not_poison_production_cache(self):
        p = self.photos[0]
        p.curve = ((0,0),(128,60),(255,255))
        layout = Layout(mode='exact',paper_width=60,paper_height=90,print_width=50,print_height=80)
        renderer = PreviewRenderer()
        def pixel(apply):
            return renderer.prepare([p],layout,0,Correction(),2,apply).image.getpixel((60,90))
        after = pixel(True)
        self.assertNotEqual(after, pixel(False))
        self.assertEqual(after,pixel(True))

    def test_legacy_session_and_global_inheritance(self):
        own = ((0,0),(128,80),(255,255))
        project = Project('1.3.4',photos=[Photo(self.photos[0].path,correction=Correction(gamma=1.2,curve=own))])
        data = project_data(project)
        del data['independent_curves']
        data['photos'][0]['fields']['curve'] = None
        photo = project_from_data(data).photos[0]
        self.assertEqual(effective_correction(photo, Correction()), Correction(gamma=1.2,curve=own))
        inherited = Photo(photo.path, correction=Correction(gamma=1.3))
        self.assertEqual(effective_correction(inherited, Correction(curve=own)).curve, own)
        self.assertIsNone(inherited.curve)
        self.assertEqual(effective_correction(inherited, Correction()).curve, IDENTITY)
