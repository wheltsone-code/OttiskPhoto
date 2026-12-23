"""Local-only comparisons, ICC checks, DPI simulations. Never spools or uploads."""
import os
import sys
import json
import time
from pathlib import Path
from statistics import median
import tempfile

import numpy as np
from PIL import Image,ImageOps,ImageEnhance,ImageCms
from io import BytesIO

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from illusive_print.core import Correction,correct_image
from illusive_print.color_management import prepare_working,profile_bytes,to_srgb,srgb_bytes
from illusive_print.rgb_profiles import BUILTINS
from illusive_print.app import IllusivePrintApp,create_root
from illusive_print.workspace_check import capture

folder = ROOT/"tmp"/"v200-check"
folder.mkdir(parents=True,exist_ok=True)
report = {}
def save():
    (folder/"checks.json").write_text(json.dumps(report,indent=2,ensure_ascii=False),encoding="utf8")


def compare():
    original = Image.open(ROOT/"tmp/channel-gain/portrait.jpg").convert("RGB")
    landscape = Image.open("C:/Windows/Web/Screen/img101.jpg").convert("RGB")
    landscape.thumbnail((640,480))
    dark = ImageEnhance.Brightness(original).enhance(.50)
    gradient = Image.linear_gradient("L").rotate(90).convert("RGB")
    noise = np.random.default_rng(42).normal(35,5,(300,400)).astype("uint8")
    edge = Image.new("RGB",(400,300),"white")
    edge.paste((25,)*3,(0,0,200,300))
    patches = Image.fromarray(np.random.default_rng(0).integers(0,256,(6,10,3),dtype="uint8")).resize((400,240),0)
    white = ImageOps.expand(dark,64,"white")
    samples = dict(portrait=original,shadows=dark,white=white,landscape=landscape,
                   gradient=gradient,noise=Image.fromarray(noise).convert("RGB"),edges=edge,patches=patches)
    # Synthetic light/dark fabric, backlight, stepped grays and a hard silhouette.
    yy,xx=np.mgrid[:300,:400]
    fabric=8*np.sin(xx/13+np.sin(yy/23))+3*np.cos(xx*1.7)*np.sin(yy*1.4)
    for name,value in (("dark-fabric",23),("light-fabric",232)):
        samples[name]=Image.fromarray(np.uint8(value+fabric)).convert("RGB")
    samples["gray-scale"]=Image.fromarray(np.uint8(xx//20*13)).convert("RGB")
    rim=Image.new("RGB",original.size,"white")
    from PIL import ImageDraw,ImageFilter
    mask=Image.new("L",original.size,0)
    draw=ImageDraw.Draw(mask)
    draw.ellipse((118,24,390,400),fill=255)
    draw.ellipse((20,335,500,850),fill=255)
    rim.paste(dark,mask=mask.filter(ImageFilter.GaussianBlur(12)))
    samples["backlight"]=rim
    report["swatches"] = {}
    for key,image in samples.items():
        sheet = Image.new("RGB",(image.width*3,image.height))
        sheet.paste(image)
        assert correct_image(image,Correction()) is image
        for version in (1,2):
            sheet.paste(correct_image(image,Correction(shadows=85,tone_version=version)),(image.width*version,0))
        sheet.save(folder/(key+".png"))
        preview = ImageOps.contain(image,(320,300))
        for tool in ("shadows","highlights","blacks","whites"):
            for value in (-100,-50,-25,0,25,50,100):
                out = correct_image(preview,Correction(**{tool:value}))
                assert out.size==preview.size
        report["swatches"][key]=28
        combined = Correction(shadows=65,highlights=-40,blacks=-10,whites=12,exposure=.25)
        actual = correct_image(image,combined)
        assert actual.size==image.size
        avg = np.abs(np.asarray(actual.resize(preview.size),dtype=float)-
                     np.asarray(correct_image(preview,combined),dtype=float)).mean()
        report.setdefault("mean_abs_scale_difference",{})[key]=round(float(avg),3)
    for key in BUILTINS:
        profile = profile_bytes(key)
        patches.info["icc_profile"] = profile
        ref = ImageCms.profileToProfile(patches,ImageCms.ImageCmsProfile(BytesIO(profile)),
            ImageCms.ImageCmsProfile(BytesIO(srgb_bytes())),renderingIntent=1,flags=ImageCms.Flags.BLACKPOINTCOMPENSATION)
        assert ref.tobytes()==to_srgb(patches).tobytes()
        assert prepare_working(patches,("keep",1,True,"srgb")).tobytes()==patches.tobytes()
        patches.save(folder/(key+"-icc.png"),icc_profile=profile)
        report[key]="LittleCMS reference: identical"
    save()


def ui(dpi,w,h):
    with tempfile.TemporaryDirectory() as work:
        os.environ["OTTISK_PHOTO_PREFERENCES"]=str(Path(work)/"qa.json")
        root=create_root()
        root.tk.call("tk","scaling",dpi/100*96/72)
        app=IllusivePrintApp(root)
        errors=[]
        root.report_callback_exception=lambda t,v,tb:errors.append(str(v))
        root.geometry(f"{w}x{h-80}+0+0")
        root.update()
        app.add_paths([folder/"display-p3-icc.png",folder/"prophoto-icc.png"])
        app.mode_var.set("Задать размер фото")
        app.print_var.set("Свой размер")
        app.size_lock_var.set(False)
        app.print_w_var.set("94,000108333")
        app.print_h_var.set("54,000047222")
        app.trim_var.set("Метки и линии")
        app.refresh()
        root.update()
        times=[]
        sizes={}
        for lang in ("Русский","English"):
            app.language_var.set(lang)
            for i in range(4):
                start=time.perf_counter()
                app.show_tool(i)
                root.update()
                times.append(round((time.perf_counter()-start)*1000,1))
                sizes[lang+str(i)] = [app.settings_inner.winfo_reqwidth(),app.settings_canvas.winfo_width()]
                assert app.print_button.winfo_ismapped() and app.save_button.winfo_ismapped()
                if lang=="English" or dpi==100:
                    capture(root,folder/f"{dpi}-{lang}-{i}.png")
        if dpi==100:
            app.open_preferences()
            root.update()
            import tkinter as tk
            window=next(x for x in root.winfo_children() if isinstance(x,tk.Toplevel) and x.winfo_viewable())
            capture(window,folder/"settings.png")
            from tkinter import ttk
            from illusive_print.input_profiles import load_policy
            def descend(parent):
                for child in parent.winfo_children():
                    yield child
                    yield from descend(child)
            def choose(window,button,index):
                combos=[w for w in descend(window) if isinstance(w,ttk.Combobox)]
                target=next(w for w in combos if "Display P3" in w.cget("values"))
                target.current(index)
                next(w for w in descend(window) if isinstance(w,ttk.Button) and w.cget("text")==button).invoke()
                root.update()
            snapshot=[p.path.read_bytes() for p in app.photos]
            choose(window,"Save",1)
            assert load_policy()==app.input_policy and app.input_policy[0]=="display-p3"
            assert all(p.profile_policy[0]=="srgb" for p in app.photos)
            app.open_preferences()
            root.update()
            choose(next(x for x in root.winfo_children() if isinstance(x,tk.Toplevel) and x.winfo_viewable()),
                   "Apply to project files",2)
            assert all(p.profile_policy[0]=="adobe-1998" for p in app.photos)
            app.open_preferences(app.photos[0])
            root.update()
            choose(next(x for x in root.winfo_children() if isinstance(x,tk.Toplevel) and x.winfo_viewable()),
                   "Save",3)
            assert [p.profile_policy[0] for p in app.photos]==["prophoto","adobe-1998"]
            assert snapshot==[p.path.read_bytes() for p in app.photos]
            report["policy_roundtrip"]="global, project, individual; sources unchanged"
            app.show_tool(2)
            app.choose_scope(1)
            app.shadows_scale.scale.set(35)
            app.choose_scope(0)
            assert app.photos[app.selected].correction.shadows==35 and app.correction.shadows==0
            app.choose_scope(1)
            assert app.shadows_scale.scale.get()==35
            for i in range(16):
                app.select_photo(i%2)
                app.shadows_scale.scale.set(i*4)
            end=time.monotonic()+15
            while app._preview_pending and time.monotonic()<end:
                root.update()
            assert not app._preview_pending
            assert [p.correction.shadows for p in app.photos]==[56,60]
        report[str(dpi)] = dict(sizes=sizes,tab_ms=times,median=median(times),errors=errors)
        save()
        root.destroy()


if __name__=="__main__":
    compare()
    for dims in ((100,1280,720),(125,1366,768),(150,1600,900),(175,1920,1080),(200,2560,1440)):
        ui(*dims)
