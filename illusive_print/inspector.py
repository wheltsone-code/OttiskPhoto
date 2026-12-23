"""Persistent inspector views. Switching views does not touch the renderer."""
import tkinter as tk
from tkinter import ttk

from .widgets import CapsuleButton, ToolTip, TickScale


class Inspector:
    def build_inspector(self, outer, inner):
        self.tool_tab = 0
        self.color_tab = 0
        self.tool_scroll = {}
        self.scope_override = None
        # Keep historical indexes for saved project sessions (colour=2,
        # marks=3), but there is no longer a photo inspector tab.
        self.tab_labels = [None] * 4
        bar = ttk.Frame(outer, padding=(6, 2, 6, 10))
        bar.grid(row=0,column=0,columnspan=2,sticky="ew")
        inner.columnconfigure(0,weight=1)
        self.pages = [ttk.Frame(inner) for _ in range(4)]
        for column,(i,name) in enumerate(((0,"Макет"),(2,"Цвет"),(3,"Метки"))):
            bar.columnconfigure(column,weight=1,uniform="tools")
            label = tk.Label(bar,text=name,bg="white",fg="#181A21",cursor="hand2",
                             takefocus=True,pady=7)
            label.grid(row=0,column=column,sticky="ew")
            line = tk.Frame(bar,height=3)
            line.grid(row=1,column=column,sticky="ew")
            dot = tk.Canvas(bar,width=7,height=7,bg="white",highlightthickness=0)
            dot.create_oval(0,0,6,6,fill="#FD3977",outline="")
            dot.bind("<Button-1>",lambda e,n=i:self.show_tool(n))
            self.tab_labels[i] = (label,line,dot)
            for event in ("<Button-1>","<Return>","<space>"):
                label.bind(event,lambda e,n=i:self.show_tool(n))
            self.pages[i].columnconfigure(1,weight=1)
        self.pages[0].grid(row=0,column=0,sticky="ew")
        self.paint_tabs()

    def paint_tabs(self):
        for i,tab in enumerate(self.tab_labels):
            if tab is None:
                continue
            label,line,_ = tab
            active = i == self.tool_tab
            label.configure(font=("Segoe UI",10,"bold" if active else "normal"))
            line.configure(bg="#FD3977" if active else "#DFE3EA")

    def show_tool(self, index, restore=False):
        # Old projects may have saved the removed photo tab.
        if index not in (0, 2, 3):
            index = 0
        if not restore:
            self.tool_scroll[str(self.tool_tab)] = self.settings_canvas.yview()[0]
        self.tool_tab = index
        for i,page in enumerate(self.pages):
            if i == index:
                page.grid(row=0,column=0,sticky="ew")
            else:
                page.grid_remove()
        if index == 2:
            self.show_color(self.color_tab)
        elif index == 3:
            for section in (self.trim_section,self.bleed_section):
                section.set_open(True)
                section.header.pack_forget()
            self.draw_marks()
        self.paint_tabs()
        def position():
            if not self._closing and index == self.tool_tab:
                self._update_settings_scroll()
                self.settings_canvas.yview_moveto(self.tool_scroll.get(str(index),0))
        if restore:
            self.settings_canvas.update_idletasks()
            position()
        else:
            self.settings_canvas.after_idle(position)

    def finish_inspector(self):
        panel = self.pages[2]
        self.individual_color_check.grid_remove()
        self.scope_buttons = []
        self.color_buttons = []
        for row,labels,buttons,command in (
                (0,("Все фото","Выбранное фото"),self.scope_buttons,self.choose_scope),
                (1,("Коррекция","Кривые"),self.color_buttons,self.show_color)):
            bar = ttk.Frame(panel)
            bar.grid(row=row,column=0,columnspan=2,sticky="ew",pady=3)
            for i,text in enumerate(labels):
                bar.columnconfigure(i,weight=1,uniform="pair")
                button = CapsuleButton(bar,text=text,height=30,command=lambda n=i,f=command:f(n))
                button.grid(row=0,column=i,sticky="ew",padx=2)
                buttons.append(button)
        self.all_curve_button.master.grid_remove()
        self.color_section.body.columnconfigure(1,minsize=74)
        self.curves_section.header.pack_forget()
        self.color_section.header.pack_forget()
        self.curves_section.grid_remove()
        self.color_section.grid_remove()
        compare = ttk.Frame(self.color_section.body)
        compare.grid(row=12,column=0,columnspan=2,sticky="ew",pady=6)
        compare.columnconfigure((0,1),weight=1,uniform="comparison")
        self.compare_buttons = []
        for i,name in enumerate(("До","После")):
            button = CapsuleButton(compare,text=name,height=28,command=lambda b=i==0:self.set_before(b))
            button.grid(row=0,column=i,sticky="ew",padx=2)
            self.compare_buttons.append(button)
        CapsuleButton(self.curves_section.body,text="Сбросить кривые",command=self.reset_curve).grid(
            row=3,column=0,columnspan=3,sticky="ew")
        self.profile_button = CapsuleButton(self.selected_box,text="ICC",height=28,style="Tool.TButton",
                                             command=lambda:self.open_preferences(self.curve_photo()))
        self.profile_button.grid(row=2,column=6,columnspan=2,sticky="ew",padx=(0,3),pady=2)
        self._profile_caption = "ICC"
        ToolTip(self.profile_button, lambda: self._profile_caption)
        self.crop_value = tk.DoubleVar(value=100)
        self.crop_scale = TickScale(self.selected_box,self.crop_value,100,500,1,10,100,
                                    self.crop_changed,gradient=("#DFE3EA","#DFE3EA"))
        self.crop_scale.ticks.pack_forget()
        self.crop_scale.grid(row=3,column=0,columnspan=8,sticky="ew",pady=2)
        for section in (self.trim_section,self.bleed_section):
            title = ttk.Label(section,text=section.title,style="Heading.TLabel")
            title.pack(fill="x",before=section.header,pady=(8,4))
        self.diagram = tk.Canvas(self.pages[3],height=140,width=200,bg="#F8F9FB",highlightthickness=0)
        self.diagram.grid(row=15,column=0,columnspan=2,sticky="ew",pady=8)
        self.diagram.bind("<Configure>",lambda e:self.draw_marks())
        self.preview_canvas.bind("<Double-Button-1>",self.open_selected_photo)

    def open_selected_photo(self,event):
        from .core import page_items
        from .production_geometry import page_cells
        if not self.layout or self._preview_pending:
            return
        x,y = [(v-o)/self.preview_scale for v,o in zip((event.x,event.y),self.preview_origin)]
        for (i,_),cell in zip(page_items(self.photos,self.layout,self.page),page_cells(self.photos,self.layout,self.page)):
            if i >= 0 and cell.contains(x,y):
                self.select_photo(i,keep_page=True)
                return "break"

    def crop_changed(self,value):
        photo = self.curve_photo()
        if photo:
            self.zoom_photo(round(float(value)-photo.zoom*100))

    def choose_scope(self, index):
        self.scope_override = bool(index and self.curve_photo())
        self.set_individual_curve(self.scope_override)
        self.sync_color_controls(force=True)

    def show_color(self,index):
        self.color_tab = index
        for i,section in enumerate((self.color_section,self.curves_section)):
            self.color_buttons[i].configure(style="Chosen.TButton" if i==index else "TButton")
            if i==index:
                section.set_open(True)
                section.grid()
            else:
                section.grid_remove()

    def draw_marks(self):
        if self.tool_tab != 3 or not self.layout:
            return
        from .production_geometry import output_segments,cut_geometry
        c = self.diagram
        c.delete("all")
        layout = self.layout
        k = min((c.winfo_width()-20)/layout.paper_width,120/layout.paper_height)
        if k<=0:
            return
        x = (c.winfo_width()-k*layout.paper_width)/2
        c.create_rectangle(x,10,x+k*layout.paper_width,10+k*layout.paper_height,fill="white",outline="#ABB4C4")
        try:
            for item in cut_geometry(layout,self.page,limit=500):
                r = item.paint
                c.create_rectangle(x+k*r.x,10+k*r.y,x+k*(r.x+r.width),10+k*(r.y+r.height),
                                   fill="#E8ECF3",outline="#C1CBDA")
                r = item.trim
                c.create_rectangle(x+k*r.x,10+k*r.y,x+k*(r.x+r.width),10+k*(r.y+r.height),
                                   outline="#687080",dash=(3,2))
            for a,b,d,e in output_segments(layout,self.page,limit=500):
                c.create_line(x+k*a,10+k*b,x+k*d,10+k*e,fill="#C62159")
        except ValueError:
            c.delete("all")

    def open_preferences(self,photo=None):
        from .input_profiles import settings_dialog
        settings_dialog(self,photo)
