"""Explicit ICC boundaries: imported pixels and corrections are working sRGB."""
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
import json
import os
from pathlib import Path

from PIL import Image, ImageCms


@lru_cache(maxsize=1)
def srgb_bytes() -> bytes:
    return ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()


def _nclx_to_srgb(image, profile):
    """libheif decodes YCbCr/range, but leaves RGB primaries and transfer intact.

    CICP/NCLX can be the only colour description in HEIF. Assigning sRGB to
    those pixels loses P3/BT.2020 saturation. Work in bounded rows to avoid
    allocating several full-resolution floating-point photos simultaneously.
    """
    import numpy as np
    primaries = profile.get('color_primaries', 2)
    transfer = profile.get('transfer_characteristics', 2)
    matrices = {
        1: np.eye(3),  # BT.709 / sRGB, D65
        12: np.array(((1.22494018, -.22494018, 0),
                      (-.04205695, 1.04205695, 0),
                      (-.01963755, -.07863605, 1.09827360))),  # Display P3
        9: np.array(((1.660491, -.587641, -.072850),
                     (-.124550, 1.132900, -.008350),
                     (-.018151, -.100579, 1.118730))),  # BT.2020
    }
    if primaries not in matrices or transfer not in (1, 4, 5, 6, 8, 13, 14, 15):
        raise ValueError(f'Цветовой профиль HEIC NCLX ({primaries}/{transfer}) пока не поддерживается. '
                         'Экспортируйте фото в SDR sRGB с цветовым профилем; HDR требует тонального преобразования.')
    rgb = image.convert('RGB')
    result = Image.new('RGB', rgb.size)
    for top in range(0, rgb.height, 128):
        bottom = min(top + 128, rgb.height)
        values = np.asarray(rgb.crop((0, top, rgb.width, bottom)), dtype=np.float32) / 255
        if transfer == 13:
            linear = np.where(values <= .04045, values / 12.92, ((values + .055) / 1.055) ** 2.4)
        elif transfer in (1, 6, 14, 15):
            linear = np.where(values < .081, values / 4.5, ((values + .099) / 1.099) ** (1 / .45))
        elif transfer == 8:
            linear = values
        else:
            linear = values ** (2.2 if transfer == 4 else 2.8)
        linear = np.clip(linear @ matrices[primaries].T, 0, 1)
        encoded = np.where(linear <= .0031308, linear * 12.92, 1.055 * linear ** (1 / 2.4) - .055)
        result.paste(Image.fromarray(np.rint(encoded * 255).astype(np.uint8)), (0, top))
    return result


DEFAULT_POLICY = ("srgb", 1, True, "srgb")


@lru_cache(maxsize=12)
def _profile_file(path, modified, size):
    if size > 16*1024*1024:
        raise ValueError("ICC > 16 MB")
    return OutputProfile.read(Path(path))


def profile_bytes(key):
    if key == "srgb":
        return srgb_bytes()
    from .rgb_profiles import BUILTINS,matrix_profile
    if key in BUILTINS:
        return matrix_profile(*BUILTINS[key])
    path = Path(key)
    stat = path.stat()
    return _profile_file(key, stat.st_mtime_ns, stat.st_size).data


@lru_cache(maxsize=16)
def _transform(source, target, mode, intent, bpc):
    return ImageCms.buildTransformFromOpenProfiles(
        ImageCms.ImageCmsProfile(BytesIO(source)), ImageCms.ImageCmsProfile(BytesIO(target)),
        mode, "RGB", renderingIntent=intent,
        flags=ImageCms.Flags.BLACKPOINTCOMPENSATION if bpc and intent != 3 else 0)


def convert_rgb(image, source, target, intent, bpc):
    if source == target and image.mode == "RGB":
        return image
    return ImageCms.applyTransform(image, _transform(source,target,image.mode,intent,bpc))


def prepare_working(image, policy=DEFAULT_POLICY):
    """Return pixels in the requested space; do not relabel an unconverted source."""
    target, intent, bpc, fallback = policy
    source = image.info.get("icc_profile")
    nclx = image.info.get("nclx_profile")
    if not source and nclx:
        if nclx.get("transfer_characteristics")==13 and nclx.get("color_primaries") in (1,12):
            source = profile_bytes("display-p3" if nclx["color_primaries"]==12 else "srgb")
        else:
            image = _nclx_to_srgb(image, nclx)
            source = srgb_bytes()
    if not source and image.mode == "CMYK":
        import warnings
        warnings.warn("CMYK без ICC: цвет приблизительный / Untagged CMYK: approximate colour")
        image = image.convert("RGB")
        source = srgb_bytes()
    if not source:
        if "srgb" in image.info or image.getexif().get(40961) == 1:
            fallback = "srgb"
        elif image.getexif().get(40961) == 2:
            fallback = "adobe-1998"
        elif "chromaticity" in image.info and image.info.get("gamma"):
            from .rgb_profiles import matrix_profile
            try:
                source = matrix_profile("PNG cHRM",tuple(image.info["chromaticity"]),1/image.info["gamma"])
            except (ArithmeticError,ValueError,TypeError):
                pass
        source = source or profile_bytes(fallback)
    if source == srgb_bytes() and target in ("srgb","keep") and image.mode=="RGB":
        result = image.copy()
        result.info["icc_profile"] = source
        return result
    profile = ImageCms.ImageCmsProfile(BytesIO(source))
    space = profile.profile.xcolor_space.strip()
    mode = image.mode if image.mode in ("CMYK","LAB","L") else "RGB"
    if mode == "L" and space == "RGB":
        mode = "RGB"
    if space != {"L":"GRAY"}.get(mode,mode):
        raise ValueError(f"{space} ICC / {mode}")
    dest = source if target == "keep" else profile_bytes(target)
    result = convert_rgb(image.convert(mode),source,dest,intent,bpc) if target != "keep" else image.convert(mode)
    result.info["icc_profile"] = dest
    return result


def to_srgb(image: Image.Image, policy=DEFAULT_POLICY) -> Image.Image:
    """Normalise only at the common correction/display/output boundary."""
    if image.mode.startswith('I;16'):
        import numpy as np
        metadata = image.info.copy()
        values = np.asarray(image).astype(np.uint32)
        image = Image.fromarray(((values+128)//257).astype(np.uint8))
        image.info.update(metadata)
    alpha = image.convert("RGBA").getchannel("A") if "A" in image.getbands() or "transparency" in image.info else None
    try:
        working = prepare_working(image, policy)
        result = convert_rgb(working,working.info["icc_profile"],srgb_bytes(),policy[1],policy[2])
    except (OSError, ValueError, TypeError, ImageCms.PyCMSError) as error:
        raise ValueError(f"Встроенный ICC не читается или несовместим: {error}. Фото не импортировано.") from error
    if alpha is not None:
        white = Image.new("RGB", result.size, "white")
        white.paste(result, mask=alpha)
        result = white
    result.info["icc_profile"] = srgb_bytes()
    result.info.pop('nclx_profile', None)
    return result



@lru_cache(maxsize=1)
def _monitor_transform():
    # Tk does not colour manage PhotoImage. Query the Windows default display
    # once, at first presentation; never use its profile for print or export.
    try:
        display = ImageCms.get_display_profile()
        if display is not None and display.profile.xcolor_space.strip()=="RGB":
            return _transform(srgb_bytes(),display.tobytes(),"RGB",1,True)
    except (AttributeError,OSError,ValueError,TypeError,ImageCms.PyCMSError):
        pass
    return None


def for_display(image):
    transform = _monitor_transform()
    return ImageCms.applyTransform(image,transform) if transform is not None else image


@dataclass(frozen=True)
class OutputProfile:
    path: Path
    name: str
    data: bytes

    @classmethod
    def read(cls, path: Path):
        try:
            data = path.read_bytes()
            profile = ImageCms.ImageCmsProfile(BytesIO(data))
            # GDI's bitmap transport is RGB. CMYK/Lab/device-link profiles cannot
            # be silently treated as RGB device output.
            if profile.profile.xcolor_space.strip() != "RGB" or profile.profile.device_class.strip() == "link":
                raise ValueError("для вывода GDI нужен обычный RGB ICC; CMYK, Lab и DeviceLink не поддерживаются")
            ImageCms.buildTransformFromOpenProfiles(ImageCms.ImageCmsProfile(BytesIO(srgb_bytes())), profile, "RGB", "RGB")
            return cls(path.resolve(), ImageCms.getProfileDescription(profile).strip(), data)
        except (OSError, ValueError, TypeError, ImageCms.PyCMSError) as error:
            raise ValueError(f"Несовместимый или недоступный выходной ICC: {path.name}. {error}") from error

    def convert(self, image):
        transform = _output_transform(self.data)
        return ImageCms.applyTransform(image, transform)


@lru_cache(maxsize=4)
def _output_transform(data):
    return ImageCms.buildTransformFromOpenProfiles(
        ImageCms.ImageCmsProfile(BytesIO(srgb_bytes())), ImageCms.ImageCmsProfile(BytesIO(data)), "RGB", "RGB")


def installed_profiles() -> list[Path]:
    folder = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/spool/drivers/color"
    return sorted((p for p in folder.glob("*") if p.suffix.lower() in (".icc", ".icm")), key=lambda p: p.name.casefold())


class ProfileStore:
    def __init__(self, path=None):
        self.path = Path(path) if path else Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "OttiskPhoto" / "profiles.json"

    def load(self):
        try:
            result = json.loads(self.path.read_text(encoding="utf-8"))
            return result if isinstance(result, dict) else {}
        except (OSError, ValueError):
            return {}

    def get(self, key):
        value = self.load().get(key)
        return Path(value) if isinstance(value, str) else None

    def put(self, key, profile):
        values = self.load()
        values[key] = str(profile)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(values, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(self.path)
