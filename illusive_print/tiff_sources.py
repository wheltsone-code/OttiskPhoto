"""Pillow TIFF frames, decoded sequentially; never modify the source."""
from contextlib import contextmanager
from pathlib import Path
from PIL import Image
from .color_management import to_srgb, DEFAULT_POLICY
from .resources import RESOURCES

TIFF_EXTENSIONS = {'.tif', '.tiff'}


@contextmanager
def tiff_frame(path, index=0):
    try:
        with Image.open(path) as image:
            if image.format != 'TIFF':
                raise ValueError('File content is not TIFF')
            image.seek(index)
            yield image
    except Exception as error:
        raise ValueError(f'{Path(path).name}: TIFF не читается, повреждён или не поддерживается / '
                         f'TIFF cannot be read, is damaged or unsupported: {error}') from error


def tiff_pages(path):
    with tiff_frame(path) as image:
        return image.n_frames


def tiff_image(path, index=0, long_edge=None, policy=DEFAULT_POLICY):
    with tiff_frame(path, index) as image:
        with RESOURCES.working(image.width*image.height*20):
            # Pillow applies TIFF Orientation while loading (including libtiff).
            # Do not pre-read/reapply the orientation to the decoded pixels.
            image.load()
            if image.mode in ('I', 'F'):
                raise ValueError('Signed/32-bit/floating-point TIFF is unsupported')
            result = to_srgb(image,policy)
            if long_edge and max(result.size)>long_edge:
                result.thumbnail((long_edge,long_edge), Image.Resampling.LANCZOS, reducing_gap=3)
            return result
