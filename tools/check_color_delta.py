"""Compare unquantized D50 XYZ references to the application's 8-bit sRGB output."""
import json
from pathlib import Path
import sys

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from illusive_print.color_management import profile_bytes, to_srgb


def delta00(lab1, lab2):
    # Sharma, Wu & Dalal, kL = kC = kH = 1. Angles in radians.
    L, a, b = lab1.T
    l, x, y = lab2.T
    c = (np.hypot(a, b) + np.hypot(x, y)) / 2
    g = 1 + .5 * (1 - np.sqrt(c**7 / (c**7 + 25**7)))
    c1, c2 = np.hypot(g*a, b), np.hypot(g*x, y)
    tau = 2*np.pi
    h1, h2 = np.arctan2(b, g*a) % tau, np.arctan2(y, g*x) % tau
    dh = h2 - h1
    zero = c1*c2 == 0
    d = np.where(zero, 0, np.where(abs(dh) <= np.pi, dh, dh - np.sign(dh)*tau))
    h = np.where(zero, h1+h2, (h1+h2 + np.where(abs(dh) <= np.pi, 0,
                                               np.where(h1+h2 < tau, tau, -tau)))/2)
    cm, lm = (c1+c2)/2, (L+l)/2
    t = (1 - .17*np.cos(h-np.pi/6) + .24*np.cos(2*h)
         + .32*np.cos(3*h+np.deg2rad(6)) - .20*np.cos(4*h-np.deg2rad(63)))
    dl = (l-L)/(1 + .015*(lm-50)**2/np.sqrt(20+(lm-50)**2))
    dc = (c2-c1)/(1+.045*cm)
    du = 2*np.sqrt(c1*c2)*np.sin(d/2)/(1+.015*cm*t)
    rt = -2*np.sqrt(cm**7/(cm**7+25**7))*np.sin(np.pi/3*np.exp(-((np.rad2deg(h)-275)/25)**2))
    return np.sqrt(dl**2+dc**2+du**2+rt*dc*du)


def lab(xyz):
    v = xyz / [.96422, 1, .82521]
    x, y, z = np.where(v > (6/29)**3, np.cbrt(v), v*(29/6)**2/3+4/29).T
    return np.stack((116*y-16, 500*(x-y), 200*(y-z)), axis=1)


def decode(rgb):
    return np.where(rgb <= .04045, rgb/12.92, ((rgb+.055)/1.055)**2.4)


if __name__ == "__main__":
    assert abs(delta00(np.array([[50, 2.6772, -79.7751]]),
                       np.array([[50, 0, -82.7485]]))[0] - 2.0425) < .0001
    # Fixed D50-adapted matrices independent of ICC tag generation.
    srgb = np.array([[.4360747,.3850649,.1430804],[.2225045,.7168786,.0606169],
                     [.0139322,.0971045,.7141733]])
    rgb = np.indices((9,9,9)).reshape(3,-1).T
    data = np.rint(rgb*255/8).astype('uint8')
    v = data / 255
    report = {}
    for key, linear, matrix in [
        ('display-p3', decode(v), [[.5151,.2920,.1571],[.2412,.6922,.0666],[-.00105,.04188,.78407]]),
        ('adobe-1998', v**(563/256), [[.6097559,.2052401,.149224],[.3111242,.625656,.0632197],
                                     [.0194811,.0608902,.7448387]]),
        ('prophoto', np.where(v < 1/32, v/16, v**1.8),
         [[.7976749,.1351917,.0313534],[.2880402,.7118741,.0000857],[0,0,.82521]])]:
        image = Image.fromarray(data.reshape(27,27,3))
        image.info['icc_profile'] = profile_bytes(key)
        out = np.asarray(to_srgb(image)).reshape(-1,3)
        xyz = linear @ np.array(matrix).T
        ref = xyz @ np.linalg.inv(srgb).T
        inside = ((ref >= -.0005) & (ref <= 1.0005)).all(axis=1)
        actual = lab(decode(out/255) @ srgb.T)
        for group, mask in [('in',inside), ('out',~inside)]:
            de = delta00(lab(xyz[mask]), actual[mask])
            report[key+'-'+group] = dict(n=len(de), mean=round(float(de.mean()),3),
                                          max=round(float(de.max()),3))
        gray = out[(rgb[:,0]==rgb[:,1]) & (rgb[:,1]==rgb[:,2])]
        report[key+'-gray-spread'] = int(np.ptp(gray,axis=1).max())
    print(json.dumps(report,indent=2))
