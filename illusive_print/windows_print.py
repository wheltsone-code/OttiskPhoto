"""Windows GDI adapter. No PDF application, ShellExecute or automatic retry.

DocumentProperties returns the complete per-job DEVMODE, private bytes included.
The only spool-creating call is StartDoc in submit(), after preparation finishes.
"""
from dataclasses import dataclass
import ctypes
import math
import re
from ctypes import wintypes
from .diagnostics import record, devmode


class PrintCancelled(Exception):
    pass

class PrinterOpenError(RuntimeError):
    pass

class PrintContextError(RuntimeError):
    pass

class PrintSubmissionError(RuntimeError):
    pass


def close_paper(actual, target):
    """Oriented physical dimensions; tolerance never changes output scale."""
    return all(math.isfinite(a) and math.isfinite(t) and a > 0 and t > 0
               and abs(a - t) <= min(3.2, .03 * t) + 1e-7
               for a, t in zip(actual, target))


@dataclass(frozen=True)
class PaperFormat:
    identifier: int
    name: str
    width: float
    height: float

    def oriented(self, target):
        short, long = sorted((self.width, self.height))
        return (long, short) if target[0] > target[1] else (short, long)


def same_paper(actual, target, tolerance=.15):
    return all(math.isfinite(a) and math.isfinite(t) and a > 0 and t > 0
               and abs(a-t) <= tolerance for a,t in zip(actual,target))


def photo_intent(paper_id):
    return paper_id in ('10 × 15 см', '13 × 18 см', '15 × 21 см', '5 × 7″')


PHOTO_ALIASES={'10 × 15 см':((100,150),(101.6,152.4)),
               '13 × 18 см':((130,180),(127,177.8)),
               '15 × 21 см':((150,210),), '5 × 7″':((127,177.8),)}


def compatible_paper(layout,paper):
    """Nominal photo stocks are compatible; custom dimensions remain physical."""
    if photo_intent(layout.paper_id) and postcard_format(paper):return False
    if same_paper((paper.width,paper.height),layout.page_size):return True
    if not photo_intent(layout.paper_id):return False
    if (paper.width>paper.height)!=(layout.paper_width>layout.paper_height):return False
    return any(same_paper(sorted((paper.width,paper.height)),size)
               for size in PHOTO_ALIASES[layout.paper_id])


def postcard_format(paper):
    name=paper.name.casefold()
    return paper.identifier in (43,44,69,70,71,72) or any(
        token in name for token in ('hagaki','postcard','postal','почтов','открытк','はがき','葉書','envelope','конверт'))


def select_paper(formats, target, paper_id=None):
    candidates = [p for p in formats if close_paper(p.oriented(target), target)]
    if photo_intent(paper_id):
        candidates=[p for p in candidates if not postcard_format(p)]
        aliases=PHOTO_ALIASES[paper_id]
        candidates=[p for p in candidates if any(same_paper(sorted((p.width,p.height)),a) for a in aliases)]
    elif paper_id is not None:
        # A custom physical size is not a nominal alias for a nearby stock.
        candidates=[p for p in candidates if same_paper(p.oriented(target),target)]
    def rank(p):
        differences = [abs(a - t) for a, t in zip(p.oriented(target), target)]
        normalized=re.sub(r'[\s\"\u2033\u201c\u201d\u0027]','',p.name.casefold()).replace('×','x').replace('х','x')
        names={'10 × 15 см':('10x15','4x6'),'13 × 18 см':('13x18','5x7'),
               '15 × 21 см':('15x21',),'5 × 7″':('5x7',)}.get(paper_id,())
        named=any(re.search(r'(?<!\d)'+re.escape(alias)+r'(?!\d)',normalized) for alias in names)
        return (max(differences) > .1,not named if names else False,
                max(d / t for d, t in zip(differences, target)), sum(differences))
    return min(candidates, key=rank, default=None)


@dataclass(frozen=True)
class DriverPaper:
    width: float
    height: float
    scale: int = 100
    copies: int = 1
    name: str = ''
    margins: object = None
    duplex_supported: bool | None = None
    identifier: int | None = None
    duplex_mode: int | None = None
    dpi: tuple[float,float] = (600,600)

    def mismatch(self, layout) -> str:
        orientation = lambda w, h: "альбомная" if w > h else "книжная"
        if layout.duplex and self.duplex_supported is False:
            return ('Двусторонняя печать недоступна с текущими настройками бумаги. '
                    'Canon разрешает ручной дуплекс не для всех типов носителя. '
                    'Выберите подходящий тип бумаги в свойствах или печатайте отдельно '
                    '«Только лицевые стороны» и «Только оборотные стороны».')
        if self.duplex_mode is not None:
            expected=(3 if layout.binding_edge=='short' else 2) if layout.duplex else 1
            if self.duplex_mode!=expected:
                return 'Режим или край двусторонней печати не совпадает с макетом.'
        if photo_intent(layout.paper_id) and postcard_format(self):
            return 'Драйвер выбрал почтовую карточку вместо фотобумаги.'
        # Legacy anonymous layouts retain the explicit nearby-paper contract.
        matches=compatible_paper(layout,self) or (layout.paper_id is None and not layout.driver_margins and close_paper((self.width,self.height),layout.page_size))
        if (not matches
                or self.scale != 100 or self.copies != 1):
            return (f"Макет: {layout.paper_width:g} × {layout.paper_height:g} мм, "
                    f"{orientation(layout.paper_width, layout.paper_height)}.\n"
                    f"Драйвер: {self.width:g} × {self.height:g} мм, {orientation(self.width, self.height)}, "
                    f"масштаб {self.scale}%, копий {self.copies}.\n"
                    "Вернитесь в «Свойства принтера…»: нужен формат макета, масштаб 100% и одна копия. "
                    "Макет не подгоняется.")
        return ""


def clone_devmode(source):
    import pywintypes
    result = pywintypes.DEVMODEType(source.DriverExtra)
    # Every public scalar plus the complete opaque driver extension survives.
    for field in dir(source):
        if field.startswith("_") or field in ("Clear", "DriverExtra", "DriverData", "Size", "Fields"):
            continue
        value = getattr(source, field)
        if isinstance(value, (int, str, bytes)):
            setattr(result, field, value)
    if source.DriverExtra:
        result.DriverData = source.DriverData or bytes(source.DriverExtra)
    result.Fields = source.Fields
    return result


def save_devmode(source):
    """JSON-safe per-project DEVMODE including opaque vendor bytes."""
    if not hasattr(source,'DriverExtra'):return None
    import base64
    values={}
    for name in dir(source):
        if name.startswith('_') or name in ('Clear','DriverData','DriverExtra','Size'):continue
        value=getattr(source,name)
        if isinstance(value,(int,str)):values[name]=value
    return dict(values=values,extra=source.DriverExtra,size=source.Size,
                private=base64.b64encode(source.DriverData or b'').decode('ascii'))


def restore_devmode(data, current):
    import base64
    # Driver upgrades invalidate opaque private layouts; use newly configured
    # settings rather than passing an old vendor blob to an incompatible driver.
    if not hasattr(current,'DriverExtra'):raise ValueError('Not a native DEVMODE')
    values=data['values']
    for name in ('DriverVersion','SpecVersion','DeviceName'):
        if values.get(name)!=getattr(current,name):raise ValueError('Driver changed')
    if data['size']!=current.Size or data['extra']!=current.DriverExtra:raise ValueError('Driver layout changed')
    result=clone_devmode(current)
    for name,value in values.items():
        if name!='Fields' and hasattr(result,name):setattr(result,name,value)
    private=base64.b64decode(data['private'],validate=True)
    if len(private)!=result.DriverExtra:raise ValueError('Driver data size changed')
    if result.DriverExtra:result.DriverData=private
    result.Fields=values['Fields']
    return result


class WindowsPrinter:
    def __init__(self):
        import win32print
        self.api = win32print

    def printers(self):
        return sorted({item[2] for item in self.api.EnumPrinters(2 | 4)})

    def default(self):
        try:
            return self.api.GetDefaultPrinter()
        except Exception:
            return ""

    def cancel_job(self, name, job_id):
        handle = self._open(name)
        try:
            self.api.SetJob(handle, job_id, 0, None, self.api.JOB_CONTROL_CANCEL)
        finally:
            self.api.ClosePrinter(handle)

    def configure(self, name, layout, saved=None):
        handle = self._open(name)
        try:
            info = self.api.GetPrinter(handle, 2)
            dm = clone_devmode(info["pDevMode"]) if info["pDevMode"] is not None else None
            if dm is None:
                raise ValueError("Драйвер не вернул параметры DEVMODE.")
            if saved:
                try:dm=restore_devmode(saved,dm)
                except (ValueError,TypeError,KeyError,AttributeError):
                    record('printer.saved_settings.invalid',printer=name)
            try:
                formats = self.paper_formats(name, info['pPortName'],dm)
            except Exception as error:
                record('printer.paper_list.error', printer=name, error=repr(error))
                formats = []
            match = select_paper(formats, layout.page_size, layout.paper_id)
            if match is None:
                width,height=sorted(layout.page_size)
                dm.PaperSize=256  # DMPAPER_USER; read back the driver's accepted form.
                dm.PaperWidth,dm.PaperLength=round(width*10),round(height*10)
                dm.Orientation=2 if layout.paper_width>layout.paper_height else 1
                dm.Fields=(dm.Fields|2|4|8)&~65536
            else:
                dm.Orientation = 1 if (match.width > match.height) == (layout.paper_width > layout.paper_height) else 2
                dm.PaperSize = match.identifier
                dm.Fields = (dm.Fields | 2) & ~(4 | 8 | 65536)
            dm.Scale, dm.Copies = 100, 1
            dm.Fields |= 1 | 16 | 256  # ORIENTATION, SCALE, COPIES
            if layout.duplex:
                dm.Duplex=3 if layout.binding_edge=='short' else 2
                dm.Fields|=4096
            else:
                dm.Duplex=1
                dm.Fields|=4096
            returned = clone_devmode(dm)
            result = self.api.DocumentProperties(0, handle, name, returned, dm, 2 | 8)
            if result != 1:
                raise ValueError(f"Драйвер отклонил параметры бумаги (код {result}).")
            record('printer.configure', printer=name, layout=layout.page_size, selected=vars(match) if match else 'custom', returned=devmode(returned))
            return returned
        finally:
            self.api.ClosePrinter(handle)

    def paper_formats(self, name, port=None, settings=None):
        if port is None:
            handle = self._open(name)
            try:
                port = self.api.GetPrinter(handle, 2)['pPortName']
            finally:
                self.api.ClosePrinter(handle)
        def capability(code):
            return self.api.DeviceCapabilities(name,port,code,settings) if settings is not None else self.api.DeviceCapabilities(name,port,code)
        ids = capability(2) or ()
        sizes = capability(3) or ()
        if len(ids)!=len(sizes):
            raise ValueError('Несогласованный список бумаги драйвера.')
        try:
            names = capability(16) or ()
        except Exception:
            names = ()
        return [PaperFormat(identifier, str(names[index]).strip('\x00 ') if index < len(names) else '',
                            size['x'] / 10, size['y'] / 10)
                for index, (identifier, size) in enumerate(zip(ids, sizes))]

    def paper_name(self, name, settings):
        try:
            return next(p.name for p in self.paper_formats(name,settings=settings) if p.identifier == settings.PaperSize)
        except Exception:
            return getattr(settings, 'FormName', '')

    def properties(self, hwnd, name, settings):
        handle = self._open(name)
        try:
            returned = clone_devmode(settings)
            input_settings = clone_devmode(settings)
            result = self.api.DocumentProperties(hwnd, handle, name, returned, input_settings, 2 | 4 | 8)
            if result == 2:
                record('printer.properties.cancel', printer=name, previous=devmode(settings))
                return None  # native Cancel preserves the previous job settings
            if result != 1:
                raise ValueError(f"Не удалось открыть свойства драйвера (код {result}).")
            record('printer.properties.ok', printer=name, returned=devmode(returned))
            return returned
        finally:
            self.api.ClosePrinter(handle)

    def _dc(self, name, settings):
        import win32gui
        import win32ui
        try:
            # Always a fresh DC from this job's entire DEVMODE, never defaults.
            return win32ui.CreateDCFromHandle(win32gui.CreateDC("WINSPOOL", name, settings))
        except Exception as error:
            record('printer.context.error', printer=name, error=repr(error))
            raise PrintContextError(f"Не удалось создать контекст печати: {error}") from error

    def _open(self, name):
        try:
            return self.api.OpenPrinter(name)
        except Exception as error:
            record('printer.open.error', printer=name, error=repr(error))
            raise PrinterOpenError(f"Не удалось открыть принтер: {error}") from error

    def inspect(self, name, settings):
        dc = self._dc(name, settings)
        try:
            paper = self.inspect_dc(dc,settings,self.paper_name(name, settings))
            from dataclasses import replace
            try:
                handle=self._open(name)
                try:port=self.api.GetPrinter(handle,2)['pPortName']
                finally:self.api.ClosePrinter(handle)
                capability=self.api.DeviceCapabilities(name,port,7,settings)
                if capability in (0,1):paper=replace(paper,duplex_supported=bool(capability))
            except Exception:pass
            record('printer.inspect', printer=name, settings=devmode(settings), physical=vars(paper),
                   printable_pixels=[dc.GetDeviceCaps(8), dc.GetDeviceCaps(10)])
            if paper.width <= 0 or paper.height <= 0:
                raise ValueError('Физический формат бумаги драйвера не удалось подтвердить.')
            return paper
        finally:
            dc.DeleteDC()

    @staticmethod
    def inspect_dc(dc,settings,name=''):
        from .core import EdgeInsets
        x,y=dc.GetDeviceCaps(88),dc.GetDeviceCaps(90)
        w,h=dc.GetDeviceCaps(110),dc.GetDeviceCaps(111)
        ox,oy=dc.GetDeviceCaps(112),dc.GetDeviceCaps(113)
        rw,rh=dc.GetDeviceCaps(8),dc.GetDeviceCaps(10)
        if min(x,y,w,h,rw,rh)<=0 or min(ox,oy)<0 or ox+rw>w+2 or oy+rh>h+2:
            raise ValueError('Некорректная область печати драйвера.')
        return DriverPaper(w*25.4/x,h*25.4/y,
            settings.Scale if settings.Fields&16 else 100,
            settings.Copies if settings.Fields&256 else 1,name,
            EdgeInsets(ox*25.4/x,oy*25.4/y,max(0,w-ox-rw)*25.4/x,max(0,h-oy-rh)*25.4/y),
            identifier=settings.PaperSize,duplex_mode=settings.Duplex if settings.Fields&4096 else None,dpi=(x,y))

    def profile_mode(self, settings):
        return f"media={settings.MediaType};quality={settings.PrintQuality};y={settings.YResolution};color={settings.Color}"

    def _is_printfab(self, name):
        """Identify the driver, not the user-editable printer queue name."""
        try:
            handle = self._open(name)
            try:
                driver = self.api.GetPrinter(handle, 2).get('pDriverName', '') or ''
            finally:
                self.api.ClosePrinter(handle)
            return 'printfab' in driver.casefold()
        except Exception as error:
            record('printer.driver_lookup.error', printer=name, error=repr(error))
            return False

    def submit(self, name, settings, paths, layout, app_managed, title, before_start=None, allow_driver_settings=False):
        from PIL import Image, ImageWin
        dm = clone_devmode(settings)
        # Preserve paper and opaque vendor choices. Set the ICM owner and the
        # application's 100%/single-job-copy contract, never fit the layout.
        dm.ICMMethod = 1 if app_managed else 3  # NONE / DRIVER
        dm.Scale, dm.Copies = 100, 1
        dm.Fields |= 0x00800000 | 16 | 256
        dc = self._dc(name, dm)
        started = False
        try:
            gdi = ctypes.WinDLL("gdi32", use_last_error=True)
            gdi.SetICMMode.argtypes = [wintypes.HDC, ctypes.c_int]
            gdi.SetICMMode.restype = ctypes.c_int
            # Driver-managed sRGB needs ICM_ON. ICM_OFF overrides the enabled
            # DEVMODE/DC state and can disable the driver's ICC matching.
            # App-managed pixels have already received their output transform.
            # PrintFab performs its own driver colour conversion. Enabling WCS
            # here both requires a Windows printer profile and can add a second
            # conversion. Its source colour space must be configured as sRGB.
            is_printfab = self._is_printfab(name)
            icm_mode = 4 if app_managed else 1 if is_printfab else 2
            def set_color_mode():
                nonlocal icm_mode
                if not gdi.SetICMMode(dc.GetHandleOutput(), icm_mode):
                    # Some PrintFab DCs do not implement DONE_OUTSIDEDC. OFF
                    # still explicitly disables Windows colour matching; the
                    # vendor driver's own colour processing must be disabled
                    # separately by the operator for application-managed jobs.
                    if is_printfab and app_managed and icm_mode == 4 and gdi.SetICMMode(dc.GetHandleOutput(), 1):
                        icm_mode = 1
                        return
                    raise OSError('Windows не разрешила задать режим управления цветом.')
            set_color_mode()  # Validate before creating any spool job.
            record('printer.color', printer=name, owner='application' if app_managed else 'driver',
                   icm_mode=icm_mode, icm_method=dm.ICMMethod, input_space='device RGB' if app_managed else 'sRGB',
                   printfab_driver=is_printfab)
            try:paper = self.inspect_dc(dc,dm)
            except ValueError:
                if not allow_driver_settings or layout.driver_margins:raise
                x,y=dc.GetDeviceCaps(88),dc.GetDeviceCaps(90)
                if min(x,y)<=0:raise
                paper=DriverPaper(dc.GetDeviceCaps(110)*25.4/x,dc.GetDeviceCaps(111)*25.4/y)
            record('printer.submit.context', printer=name, settings=devmode(dm), physical=vars(paper),
                   layout=layout.page_size, manual=allow_driver_settings)
            if paper.mismatch(layout) and not allow_driver_settings:
                raise ValueError(paper.mismatch(layout))
            if layout.driver_margins and any(abs(a-b)>.15 for a,b in zip(layout.driver_margins.values(),paper.margins.values())):
                raise ValueError('Поля принтера изменились. Обновите макет.')
            dc.SetMapMode(1)  # MM_TEXT: physical printer pixels, never fit-to-page
            offset_x, offset_y = dc.GetDeviceCaps(112), dc.GetDeviceCaps(113)
            width = round(layout.paper_width * dc.GetDeviceCaps(88) / 25.4)
            height = round(layout.paper_height * dc.GetDeviceCaps(90) / 25.4)
            if before_start and not before_start():
                raise PrintCancelled()
            try:
                job_id = dc.StartDoc(title)
            except Exception as error:
                raise PrintSubmissionError(f"Не удалось создать задание печати: {error}") from error
            started = True
            for path in paths:
                dc.StartPage()
                # StartPage restores the DC; Microsoft requires enabling ICM
                # again for each page, before any DIB pixels are transferred.
                set_color_mode()
                with Image.open(path) as image:
                    ImageWin.Dib(image).draw(dc.GetHandleOutput(),
                                           (-offset_x, -offset_y, width - offset_x, height - offset_y))
                dc.EndPage()
            dc.EndDoc()
            started = False
            return job_id
        except Exception:
            if started:
                dc.AbortDoc()
            raise
        finally:
            dc.DeleteDC()
