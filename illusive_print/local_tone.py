"""Spatial tone mapping in a common, linearised sRGB reference space."""
from functools import lru_cache

from PIL import Image


def _mean(values, radius):
    import numpy as np
    # Separable rolling sums, double accumulation avoids cancellation in flat areas.
    for axis in (0, 1):
        a = values.swapaxes(0, axis)
        padded = np.pad(a, ((radius+1, radius), (0, 0)), mode="edge")
        sums = padded.cumsum(axis=0, dtype=np.float64)
        n = 2*radius+1
        values = ((sums[n:] - sums[:-n])/n).astype("f").swapaxes(0, axis)
    return values


def _encode(x):
    import numpy as np
    return np.where(x <= .0031308, 12.92*x, 1.055*x**(1/2.4)-.055)


def _decode(x):
    import numpy as np
    return np.where(x <= .04045, x/12.92, ((x+.055)/1.055)**2.4)


@lru_cache(maxsize=6)
def _guide(size, pixels):
    import numpy as np
    rgb = np.frombuffer(pixels, np.uint8).reshape(size[1], size[0], 3)
    y = _encode(_decode(rgb.astype("f")/255) @ np.array([.2126,.7152,.0722], "f"))
    radius = max(1, round(min(size)*.028))
    mean = _mean(y, radius)
    variance = np.maximum(0, _mean(y*y, radius)-mean*mean)
    a = variance/(variance+.0016)
    return tuple(Image.fromarray(z) for z in (_mean(a,radius), _mean((1-a)*mean,radius)))


def apply_tones(image, exposure, blacks, shadows, whites, highlights):
    import numpy as np
    guide = None
    if shadows or highlights:
        scale = min(1, 640/max(image.size))
        size = tuple(max(1,round(n*scale)) for n in image.size)
        small = image.resize(size, Image.Resampling.BOX) if scale < 1 else image
        guide = _guide(size, small.tobytes())
    result = Image.new("RGB", image.size)
    weights = np.array([.2126,.7152,.0722], "f")
    linear = _decode(np.arange(256,dtype="f")/255)
    from .preview_tasks import check_preview_cancelled
    for top in range(0,image.height,128):
        check_preview_cancelled()
        bottom = min(image.height,top+128)
        rgb = linear[np.asarray(image.crop((0,top,image.width,bottom)))]
        y = rgb @ weights
        x = _encode(y * 2**exposure)
        if guide:
            box = (0,top*size[1]/image.height,
                   size[0],bottom*size[1]/image.height)
            a,b = (np.asarray(z.resize((image.width,bottom-top),Image.Resampling.BILINEAR,box))
                   for z in guide)
            base = np.clip(a*_encode(y)+b,0,1)
            # Shift the base, keep detail. Gate by actual lightness near endpoints
            # to avoid lifting black noise or greying a clipped paper white.
            u = np.clip(x,0,1)
            m = .72*u+.28*base
            x += u*(1-u)*((shadows*.012)*(1-m)**3*u/(u+.035)
                          + (highlights*.012)*m**3)
        for amount, reverse in ((blacks,False),(-whites,True)):
            if not amount:
                continue
            t = 1-x if reverse else x
            tail = np.clip(1-t,0,1)**8
            if amount > 0:
                t = t + (.0011*amount)*tail
            else:
                t = t/(1-.026*amount*tail)
            x = 1-t if reverse else t
        target = _decode(np.clip(x,0,1))
        chroma = rgb-y[...,None]
        # Preserve hue; compress chroma only as needed at the gamut boundary.
        gain = np.minimum(target/np.maximum(y,1e-8),
                          (1-target)/np.maximum(chroma.max(axis=2),1e-8))
        out = _encode(np.clip(target[...,None]+gain[...,None]*chroma,0,1))
        result.paste(Image.fromarray(np.rint(out*255).astype("uint8")), (0,top))
    result.info.update(image.info)
    return result
