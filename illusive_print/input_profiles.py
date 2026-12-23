"""Input policy is snapshotted for each source, not inherited at render time."""
from io import BytesIO
import json
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

from PIL import Image, ImageCms

from .color_management import DEFAULT_POLICY, installed_profiles, profile_bytes, _transform, srgb_bytes
from .i18n import preferences_path
from .rgb_profiles import BUILTINS


def load_policy():
    try:
        p = json.loads(preferences_path().with_suffix(".icc.json").read_text("utf8"))
        if len(p)==4 and p[1] in range(4) and isinstance(p[2],bool) and all(isinstance(p[i],str) for i in (0,3)):
            return tuple(p)
    except (OSError,ValueError,TypeError,KeyError):
        pass
    return DEFAULT_POLICY


def describe(photo):
    if photo.pdf_page is not None:
        photo.profile_label = "PDF"
        return
    if photo.path.suffix.lower()==".psd":
        from psd_tools import PSDImage
        from psd_tools.constants import Resource
        data = PSDImage.open(photo.path).image_resources.get_data(Resource.ICC_PROFILE)
        if data:
            photo.profile_label = ImageCms.getProfileDescription(ImageCms.ImageCmsProfile(BytesIO(data))).strip()
        return
    if photo.path.suffix.lower() in (".heif",".heic"):
        from pillow_heif import register_heif_opener
        register_heif_opener()
    with Image.open(photo.path) as im:
        if photo.tiff_page:
            im.seek(photo.tiff_page)
        data = im.info.get("icc_profile")
        if data:
            try:
                photo.profile_label = ImageCms.getProfileDescription(ImageCms.ImageCmsProfile(BytesIO(data))).strip()
            except (OSError,ValueError,ImageCms.PyCMSError) as exc:
                raise ValueError(f"Встроенный ICC не читается: {exc}") from exc
        elif im.info.get("nclx_profile"):
            photo.profile_label = {12:"Display P3",9:"BT.2020",1:"sRGB / BT.709"}.get(
                im.info["nclx_profile"].get("color_primaries"),"NCLX")
        elif im.mode == "CMYK":
            photo.profile_label = "CMYK ⚠ ICC?"
        elif im.getexif().get(40961)==2:
            photo.profile_label = "Adobe RGB (1998)"
        elif "srgb" in im.info or im.getexif().get(40961)==1:
            photo.profile_label = "sRGB"


def caption(photo, english):
    target,_,_,fallback = photo.profile_policy
    name = lambda key: "sRGB" if key=="srgb" else BUILTINS[key][0] if key in BUILTINS else Path(key).stem
    source = photo.profile_label or name(fallback)+(" (assigned)" if english else " (назначен)")
    if target!="keep" and photo.pdf_page is None and not source.startswith(name(target)):
        source += " → "+name(target)
    return ("Profile: " if english else "Профиль: ")+source


def settings_dialog(app,photo):
    en = app.language_var.get()=="English"
    def tr(ru,eng):
        return eng if en else ru
    win = tk.Toplevel(app.root)
    win.title(tr("Настройки","Settings"))
    win.transient(app.root)
    win.grab_set()
    body = ttk.Frame(win,padding=16)
    body.pack(fill="both",expand=True)
    def label(text):
        ttk.Label(body,text=text,wraplength=415).pack(anchor="w",pady=(7,2))
    def combo(values,index=0):
        box = ttk.Combobox(body,values=values,state="readonly",width=45)
        box.current(index)
        box.pack(fill="x")
        return box
    if not photo:
        row = ttk.Frame(body)
        row.pack(fill="x")
        for var,values in ((app.language_var,("Русский","English")),(app.unit_var,("mm","in"))):
            box=ttk.Combobox(row,textvariable=var,values=values,width=11,state="readonly")
            box.pack(side="left",padx=(0,6))
            box.bind("<<ComboboxSelected>>",lambda e:(win.destroy(),app.open_preferences()))
        ttk.Button(row,text=tr("Сбросить…","Reset…"),command=app.reset_settings).pack(side="right")
    else:
        label(photo.name+"\n"+caption(photo,en))
        if photo.pdf_page is not None:
            label(tr("Цвет PDF обрабатывается при растеризации.","PDF color is handled by the renderer."))
            return
    ttk.Label(body,text=tr("Управление цветом","Color management"),style="Heading.TLabel").pack(anchor="w",pady=(14,3))
    target,intent,bpc,fallback = photo.profile_policy if photo else app.input_policy
    names = {"srgb":"sRGB IEC61966-2.1",**{k:v[0] for k,v in BUILTINS.items()}}
    def add(path):
        data = profile_bytes(str(path))
        p = ImageCms.ImageCmsProfile(BytesIO(data))
        if p.profile.device_class.strip() not in ("mntr","spac","scnr"):
            raise ValueError("RGB input / display ICC required")
        _transform(data,srgb_bytes(),"RGB",1,True)
        names[str(path)] = ImageCms.getProfileDescription(p).strip()+" · "+Path(path).name
    for path in [*installed_profiles(),target,fallback]:
        if str(path) not in names and path!="keep":
            try:
                add(path)
            except (OSError,ValueError,ImageCms.PyCMSError):
                continue
    label(tr("При добавлении изображений","When adding images"))
    mode = combo((tr("Конвертировать в выбранный профиль","Convert to selected profile"),
                  tr("Сохранить встроенный профиль","Preserve embedded profile")),int(target=="keep"))
    label(tr("Рабочий профиль","Working profile"))
    working = combo(list(names.values()),list(names).index(target) if target in names else 0)
    def sync(*_):
        working.configure(state="disabled" if mode.current() else "readonly")
    mode.bind("<<ComboboxSelected>>",sync)
    sync()
    def browse():
        path = filedialog.askopenfilename(parent=win,filetypes=[("ICC","*.icc *.icm")])
        if path:
            try:
                add(path)
                for box in (working,untagged):
                    box.configure(values=list(names.values()))
                working.current(list(names).index(path))
            except (OSError,ValueError,ImageCms.PyCMSError) as exc:
                messagebox.showerror("ICC",str(exc),parent=win)
    ttk.Button(body,text=tr("Загрузить ICC-профиль…","Load ICC profile…"),command=browse).pack(anchor="w",pady=4)
    label(tr("RGB без профиля","Untagged RGB"))
    untagged = combo(list(names.values()),list(names).index(fallback) if fallback in names else 0)
    label(tr("Преобразование цвета","Rendering intent"))
    rendering = combo(("Perceptual","Relative colorimetric","Saturation","Absolute colorimetric") if en else
                      ("Перцепционный","Относительный колориметрический","Насыщенность","Абсолютный колориметрический"),intent)
    black = tk.BooleanVar(win,value=bpc)
    from .widgets import CheckMark
    CheckMark(body,text=tr("Компенсация точки чёрного","Black point compensation"),variable=black).pack(fill="x",pady=8)
    def save(project=False):
        policy = ("keep" if mode.current() else list(names)[working.current()],rendering.current(),
                  black.get(),list(names)[untagged.current()])
        try:
            for profile in (policy[0],policy[3]):
                if profile not in ("keep","srgb"):
                    data = profile_bytes(profile)
                    _transform(srgb_bytes(),data,"RGB",policy[1],policy[2])
                    _transform(data,srgb_bytes(),"RGB",policy[1],policy[2])
        except (OSError,ValueError,ImageCms.PyCMSError) as exc:
            messagebox.showerror("ICC",str(exc),parent=win)
            return
        if not photo:
            path = preferences_path().with_suffix(".icc.json")
            path.parent.mkdir(parents=True,exist_ok=True)
            temporary = path.with_suffix(".tmp")
            temporary.write_text(json.dumps(policy),encoding="utf8")
            temporary.replace(path)
            app.input_policy = policy
        if photo or project:
            for item in ([photo] if photo else app.photos):
                if item.pdf_page is None:
                    item.profile_policy = policy
            app._preview_ready_key = None
            app._thumb_cache.clear()
            app._rebuild_project_library()
            app.refresh()
        win.destroy()
    if not photo:
        ttk.Button(body,text=tr("Применить к файлам проекта","Apply to project files"),
                   command=lambda:save(True)).pack(side="left")
    ttk.Button(body,text=tr("Сохранить","Save"),command=save).pack(side="right")
