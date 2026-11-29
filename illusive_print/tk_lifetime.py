"""Finalize widget-owned Tcl variables on the UI thread, before cyclic GC."""
import tkinter as tk
from tkinter import font as tkfont
from PIL import ImageTk
import gc
import threading

# A Tcl interpreter must itself be finalized on its creating thread. A closed
# root can otherwise survive in callback cycles until a worker triggers GC.
_roots=[]


def retain_root(root):
    if root in _roots:return
    _roots.append(root)
    def destroyed(event):
        if event.widget is root:root._ottisk_destroyed=True
    root.bind('<Destroy>',destroyed,add=True)


def collect_closed_roots():
    # Do not release an interpreter while a retiring application's workers may
    # still hold Python callback graphs (including third-party test backends).
    if any(t.name.startswith('Ottisk') for t in threading.enumerate()):return
    enabled=gc.isenabled();gc.disable()
    try:
        _roots[:]=[root for root in _roots if not getattr(root,'_ottisk_destroyed',False)]
        gc.collect()
    finally:
        if enabled:gc.enable()


def dispose_variable(variable):
    if isinstance(variable,tk.Variable) and variable._tk is not None:
        try:variable.__del__()
        except tk.TclError:pass
        finally:variable._tk=None


def dispose_images(value, seen=None):
    """Remove native images/fonts while Tk is still on its owning thread."""
    seen=set() if seen is None else seen
    if id(value) in seen:return
    seen.add(id(value))
    if isinstance(value,ImageTk.PhotoImage):
        dispose_images(getattr(value,'_PhotoImage__photo',None),seen)
    elif isinstance(value,tk.Image):
        if value.tk is not None:
            try:value.__del__()
            except tk.TclError:pass
            finally:value.name=None;value.tk=None
    elif isinstance(value,tkfont.Font):
        value.__del__();value.delete_font=False
    elif isinstance(value,dict):
        for item in value.values():dispose_images(item,seen)
    elif isinstance(value,(list,tuple)):
        for item in value:dispose_images(item,seen)


def widget_destroyed(event):
    widget=event.widget
    # These are presentation variables owned by this widget, not model vars.
    for name in ('_display_variable','unit_display'):
        dispose_variable(getattr(widget,name,None))
    from .widgets import TickScale
    if isinstance(widget,TickScale):dispose_variable(widget.value)
    for variable in getattr(widget,'_owned_variables',()):dispose_variable(variable)
    for value in tuple(vars(widget).values()):dispose_images(value)
