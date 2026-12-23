import unittest
from pathlib import Path
from dataclasses import replace
from io import BytesIO
from PIL import Image, ImageCms
import numpy as np
from illusive_print.color_management import prepare_working, to_srgb, srgb_bytes, installed_profiles
from illusive_print.core import Correction, Layout, Photo, correct_image
from illusive_print.projects import decode, encode


class VersionTwo(unittest.TestCase):
    def test_local_and_endpoints(self):
        patches = np.tile(np.arange(256,dtype=np.uint8),(128,1))
        ramp = Image.fromarray(patches).convert("RGB")
        for key in ("blacks","whites","highlights","shadows"):
            for value in (-100,-50,-25,0,25,50,100):
                image = correct_image(ramp, Correction(**{key:value}))
                out = np.asarray(image).astype(int)
                self.assertTrue((out[:,:,0]==out[:,:,1]).all() and (out[:,:,1]==out[:,:,2]).all())
                self.assertTrue((np.diff(out[:,:,0],axis=1)>=0).all(),(key,value))
                if key in ("shadows","highlights"):
                    self.assertTrue((out[:,-1]==255).all())
                if not value:
                    self.assertIs(image,ramp)
        step = Image.new("RGB",(256,128),(40,)*3)
        step.paste("white",(128,0,256,128))
        out = np.asarray(correct_image(step,Correction(shadows=100)))
        self.assertLessEqual(np.ptp(out[:,:128]),2)
        self.assertTrue((out[:,128:]==255).all())
        self.assertGreater(out[0,0,0],40)

    def test_old_transfer_and_policy_snapshot(self):
        c = decode({"$type":"Correction","fields":{"shadows":70}})
        self.assertEqual(c.tone_version,1)
        p = Photo(Path("test.jpg"),correction=c,profile_policy=("keep",0,False,"srgb"))
        self.assertEqual(decode(encode(p)),p)

    def test_capacity_tolerance(self):
        sheet = Layout(mode="exact",paper_width=188,paper_height=108,margin=0,gap=0,
                       print_width=94.000108333,print_height=54.000047222)
        self.assertEqual(sheet.count,4)
        self.assertLess(replace(sheet,print_width=94.01).count,4)

    def test_reference_transform(self):
        image = Image.new("RGB",(40,20),(165,85,72))
        for path in installed_profiles():
            if path.name.lower() not in ("adobergb1998.icc","prophoto.icm","display p3.icc"):
                continue
            image.info["icc_profile"] = path.read_bytes()
            ref = ImageCms.profileToProfile(image,str(path),ImageCms.ImageCmsProfile(BytesIO(srgb_bytes())),
                renderingIntent=1,flags=ImageCms.Flags.BLACKPOINTCOMPENSATION)
            self.assertEqual(to_srgb(image).tobytes(),ref.tobytes())
            self.assertEqual(prepare_working(image,("keep",1,True,"srgb")).info["icc_profile"],path.read_bytes())
            self.assertEqual(prepare_working(image,(str(path),1,True,"srgb")).tobytes(),image.tobytes())
            rgb = prepare_working(ref,(str(path),1,True,"srgb"))
            self.assertEqual(rgb.info["icc_profile"],path.read_bytes())
            self.assertNotEqual(rgb.tobytes(),ref.tobytes())
