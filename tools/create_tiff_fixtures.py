"""Synthetic, asymmetric test images. No user photographs or cloud services."""
from pathlib import Path
import numpy as np
from PIL import Image
from illusive_print.color_management import srgb_bytes


def make_fixtures(folder, large=False):
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=True)
    source=Image.new('RGB',(80,60),(40,130,200))
    source.paste((240,30,50),(0,0,25,20));source.paste((20,200,50),(55,35,80,60))
    source.save(folder/'rgb.TIF',dpi=(300,300),compression='tiff_lzw',icc_profile=srgb_bytes())
    rgba=source.convert('RGBA');rgba.putalpha(Image.linear_gradient('L').resize(source.size))
    rgba.save(folder/'alpha.tiff',dpi=(300,300),compression='tiff_deflate')
    rgba.save(folder/'alpha.png',dpi=(300,300))
    source.convert('L').save(folder/'gray.TiFf',dpi=(300,300))
    gradient=Image.fromarray(np.tile(np.linspace(0,65535,80,dtype=np.uint16),(60,1)))
    gradient.save(folder/'gray16.tiff',dpi=(300,300),compression='tiff_deflate')
    gradient.save(folder/'gray16.png')
    Image.fromarray(np.asarray(gradient).astype('>u2')).save(folder/'gray16-big-endian.tif')
    for compression in ('raw','tiff_lzw'):
        for orientation in range(1,9):
            source.save(folder/f'orientation-{orientation}-{compression}.tiff',
                        compression=compression,tiffinfo={274:orientation},dpi=(300,300))
    frames=[source,Image.new('RGB',(60,80),(30,210,60)),Image.new('RGB',(100,60),(30,60,230))]
    frames[0].save(folder/'multipage.TIFF',save_all=True,append_images=frames[1:],
                   compression='tiff_deflate',dpi=(300,300))
    source.save(folder/'ordinary.jpg');source.save(folder/'ordinary.png')
    (folder/'damaged.tif').write_bytes(b'II*\x00\x08\x00\x00\x00not a TIFF directory')
    profiles=[Path(__file__).resolve().parents[1]/'dist/import-module/ghostscript/iccprofiles/default_cmyk.icc',
              Path('C:/Windows/System32/spool/drivers/color/CoatedFOGRA39.icc')]
    profile=next((p for p in profiles if p.is_file()),None)
    if profile:
        source.convert('CMYK').save(folder/'cmyk-icc.tiff',icc_profile=profile.read_bytes(),dpi=(300,300))
    if large:
        Image.linear_gradient('L').resize((6000,4000)).convert('RGB').save(folder/'large-24MP.tiff',compression='tiff_deflate',dpi=(300,300))
    return source


if __name__=='__main__':
    import sys
    make_fixtures(sys.argv[1],large='--large' in sys.argv)
