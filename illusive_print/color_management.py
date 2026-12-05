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


def to_srgb(image: Image.Image) -> Image.Image:
    """Never claim a broken/unsupported embedded ICC has been converted."""
    if image.mode.startswith('I;16'):
        import numpy as np
        metadata = image.info.copy()
        values = np.asarray(image).astype(np.uint32)
        image = Image.fromarray(((values+128)//257).astype(np.uint8))
        image.info.update(metadata)
    embedded = image.info.get("icc_profile")
    alpha = image.convert("RGBA").getchannel("A") if "A" in image.getbands() or "transparency" in image.info else None
    if embedded:
        try:
            profile = ImageCms.ImageCmsProfile(BytesIO(embedded))
            mode = image.mode if image.mode in ("RGB", "CMYK", "LAB", "L") else "RGB"
            result = ImageCms.profileToProfile(image.convert(mode), profile,
                                               ImageCms.ImageCmsProfile(BytesIO(srgb_bytes())), outputMode="RGB")
        except (OSError, ValueError, TypeError, ImageCms.PyCMSError) as error:
            raise ValueError(f"Встроенный ICC не читается или несовместим: {error}. Фото не импортировано.") from error
    elif image.info.get('nclx_profile'):
        result = _nclx_to_srgb(image, image.info['nclx_profile'])
    else:
        result = image.convert("RGB")
    if alpha is not None:
        white = Image.new("RGB", result.size, "white")
        white.paste(result, mask=alpha)
        result = white
    result.info["icc_profile"] = srgb_bytes()
    result.info.pop('nclx_profile', None)
    return result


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
