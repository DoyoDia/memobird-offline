#!/usr/bin/env python3
"""
咕咕机离线打印工具（图形界面）

    python3 mbgui.py

不需要联网、不需要登录，直接通过经典蓝牙控制打印机。
"""

import os
import queue
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk

from memobird import MemobirdPrinter, PrinterError, adapter_available, imaging, scan
from memobird import transport
from memobird.printer import NAME_HINTS

PREVIEW_MAX_HEIGHT = 460

# 配色：浅色、低饱和，只在主操作和状态提示上用彩色
BG = "#f4f5f7"          # 窗口底色
SURFACE = "#ffffff"     # 卡片/输入框
BORDER = "#d6d9de"
TEXT = "#1f2328"
MUTED = "#6b7280"
ACCENT = "#2563eb"      # 主操作
ACCENT_DARK = "#1d4ed8"
DANGER = "#b91c1c"
SUCCESS = "#15803d"
PREVIEW_BG = "#4b5058"  # 预览区背衬，衬托白纸

# 按偏好挑 UI 字体。X11 上如果 Tk 没编进 Xft，这些名字会全部落空，
# 那时就老老实实用 Tk 的默认字体，别硬塞一个更糟的。
_UI_FONT_PREFERENCE = (
    "Segoe UI", "Microsoft YaHei UI", "PingFang SC", "Helvetica Neue",
    "Noto Sans CJK SC", "Source Han Sans SC", "WenQuanYi Micro Hei",
    "Ubuntu", "Cantarell", "DejaVu Sans",
)


def resource_path(*parts) -> str:
    """
    定位随程序分发的资源。

    PyInstaller 打包后资源被解压到 sys._MEIPASS，跑源码时就在项目目录下，
    两种情况都要能找到。
    """
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, *parts)


def apply_window_icon(root) -> None:
    """给窗口设置图标。图标缺失不该让程序起不来，所以失败就算了。"""
    try:
        icon = Image.open(resource_path("assets", "icon.png"))
    except Exception:
        return
    try:
        root._icon_photo = ImageTk.PhotoImage(icon)   # 必须留引用，否则被回收
        root.iconphoto(True, root._icon_photo)
    except Exception:
        pass


def _pick_ui_font(root):
    """挑一个真正可用的界面字体，挑不到返回 None。"""
    import tkinter.font as tkfont
    available = {f.lower() for f in tkfont.families(root)}
    for name in _UI_FONT_PREFERENCE:
        if name.lower() in available:
            return name
    return None


def setup_style(root):
    """
    统一外观。

    默认主题在 Linux 上是上世纪的凸起边框风格，clam 干净得多，而且四个平台都有。
    Windows 上系统自带的 vista 主题更贴近原生，就不覆盖了。
    """
    import tkinter.font as tkfont

    style = ttk.Style(root)
    themes = style.theme_names()
    if sys.platform == "win32" and "vista" in themes:
        style.theme_use("vista")
        native = True
    elif "clam" in themes:
        style.theme_use("clam")
        native = False
    else:
        native = True

    family = _pick_ui_font(root)
    if family:
        for name, size, weight in (("TkDefaultFont", 10, "normal"),
                                   ("TkTextFont", 10, "normal"),
                                   ("TkMenuFont", 10, "normal"),
                                   ("TkHeadingFont", 10, "bold")):
            font = tkfont.nametofont(name)
            font.configure(family=family, size=size, weight=weight)

    root.configure(background=BG)
    if native:
        # 原生主题下只做最小干预，免得和系统外观打架
        style.configure("Accent.TButton", font=("TkDefaultFont", 10, "bold"))
        style.configure("Muted.TLabel", foreground=MUTED)
        style.configure("Status.TLabel", foreground=MUTED)
        style.configure("Card.TLabelframe", padding=10)
        style.configure("Card.TLabelframe.Label", foreground=MUTED)
        return style

    style.configure(".", background=BG, foreground=TEXT,
                    fieldbackground=SURFACE, bordercolor=BORDER)
    style.configure("TFrame", background=BG)
    style.configure("TLabel", background=BG, foreground=TEXT)
    style.configure("Muted.TLabel", background=BG, foreground=MUTED)
    style.configure("Status.TLabel", background="#e9ebee", foreground=MUTED,
                    padding=(10, 6))

    # 卡片式分组：淡边框 + 内边距，标题用弱化色
    style.configure("Card.TLabelframe", background=BG, bordercolor=BORDER,
                    relief="solid", borderwidth=1, padding=12)
    style.configure("Card.TLabelframe.Label", background=BG, foreground=MUTED)

    style.configure("TButton", background="#e9ebee", foreground=TEXT,
                    bordercolor=BORDER, relief="flat", padding=(12, 7))
    style.map("TButton",
              background=[("pressed", "#d3d7dd"), ("active", "#dfe3e8"),
                          ("disabled", "#f0f1f3")],
              foreground=[("disabled", "#a5aab3")])

    # 主操作按钮：整个界面只有"打印"用这个样式
    style.configure("Accent.TButton", background=ACCENT, foreground="#ffffff",
                    bordercolor=ACCENT, relief="flat", padding=(12, 9))
    style.map("Accent.TButton",
              background=[("pressed", "#1e40af"), ("active", ACCENT_DARK),
                          ("disabled", "#c7d2e8")],
              foreground=[("disabled", "#eef2ff")])

    style.configure("TNotebook", background=BG, bordercolor=BORDER, tabmargins=(2, 6, 2, 0))
    style.configure("TNotebook.Tab", background="#e4e7ea", foreground=MUTED,
                    padding=(16, 8), bordercolor=BORDER)
    style.map("TNotebook.Tab",
              background=[("selected", BG)],
              foreground=[("selected", TEXT)],
              expand=[("selected", (0, 0, 0, 2))])

    style.configure("TEntry", fieldbackground=SURFACE, bordercolor=BORDER,
                    insertcolor=TEXT, padding=6)
    style.configure("TCombobox", fieldbackground=SURFACE, background=SURFACE,
                    bordercolor=BORDER, arrowcolor=MUTED, padding=5)
    style.map("TCombobox", fieldbackground=[("readonly", SURFACE)])
    style.configure("TSpinbox", fieldbackground=SURFACE, bordercolor=BORDER,
                    arrowcolor=MUTED, padding=5)
    style.configure("TCheckbutton", background=BG, foreground=TEXT)
    style.map("TCheckbutton", background=[("active", BG)])
    style.configure("TSeparator", background=BORDER)
    style.configure("TProgressbar", background=ACCENT, troughcolor="#e4e7ea",
                    bordercolor=BORDER, lightcolor=ACCENT, darkcolor=ACCENT)
    return style


class App(ttk.Frame):
    def __init__(self, master):
        super().__init__(master, padding=10)
        self.grid(sticky="nsew")
        master.columnconfigure(0, weight=1)
        master.rowconfigure(0, weight=1)
        self.columnconfigure(1, weight=1)
        self.rowconfigure(1, weight=1)

        self.printer = None
        self.preview_image = None      # 当前要打印的 PIL 图（已二值化）
        self.preview_photo = None      # tkinter 引用，必须留着不然会被回收
        self._preview_size = (0, 0)
        self.source_image = None       # 用户选的原图
        self.events = queue.Queue()
        self._preview_job = None       # 防抖用的 after id

        self._build_connection_bar()
        self._build_left_panel()
        self._build_preview()
        self._build_status_bar()

        self.after(100, self._drain_events)
        self._check_adapter()
        # 一进来就把预览填上，别让用户对着空白框猜要点哪
        self.after(50, self.refresh_preview)

    # ------------------------------------------------------ 界面搭建
    def _build_connection_bar(self):
        bar = ttk.LabelFrame(self, text="连接", style="Card.TLabelframe")
        bar.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        bar.columnconfigure(1, weight=1)

        ttk.Label(bar, text="设备:").grid(row=0, column=0, padx=(0, 6))
        # 串口平台上允许手输 COM 口，扫描列不全时也能连
        self._readonly_devices = transport.default_backend() != "serial"
        self.device_box = ttk.Combobox(
            bar, state="readonly" if self._readonly_devices else "normal", width=44)
        self.device_box.grid(row=0, column=1, sticky="ew", padx=(0, 6))

        self.scan_btn = ttk.Button(bar, text="扫描", width=8, command=self.on_scan)
        self.scan_btn.grid(row=0, column=2, padx=2)
        self.connect_btn = ttk.Button(bar, text="连接", width=8, command=self.on_connect)
        self.connect_btn.grid(row=0, column=3, padx=2)

        self.info_label = ttk.Label(bar, text="未连接", style="Muted.TLabel")
        self.info_label.grid(row=1, column=0, columnspan=4, sticky="w", pady=(6, 0))

    def _build_left_panel(self):
        notebook = ttk.Notebook(self)
        notebook.grid(row=1, column=0, sticky="nsew", padx=(0, 8))
        self.notebook = notebook
        # 切换页签时把预览换成该页签的内容，免得看到的是上一页的东西
        notebook.bind("<<NotebookTabChanged>>", lambda _e: self.refresh_preview())

        # —— 文字 ——
        text_tab = ttk.Frame(notebook, padding=8)
        notebook.add(text_tab, text="文字")
        text_tab.columnconfigure(0, weight=1)
        text_tab.rowconfigure(0, weight=1)

        self.text_box = tk.Text(text_tab, width=34, height=13, wrap="char",
                                relief="solid", borderwidth=1, padx=8, pady=8,
                                background=SURFACE, foreground=TEXT,
                                insertbackground=TEXT,
                                highlightthickness=0, selectbackground="#cfe0ff")
        self.text_box.grid(row=0, column=0, columnspan=4, sticky="nsew")
        self.text_box.insert("1.0", "咕咕机离线打印\nHello, world!")
        # 边打字边刷新预览（防抖，免得每敲一个键就重排一次）
        self.text_box.bind("<KeyRelease>", lambda _e: self._schedule_preview())

        ttk.Label(text_tab, text="字号").grid(row=1, column=0, sticky="w", pady=(10, 0))
        self.font_size = tk.IntVar(value=24)
        ttk.Spinbox(text_tab, from_=10, to=72, width=5, textvariable=self.font_size,
                    command=self._schedule_preview).grid(row=1, column=1, sticky="w",
                                                         pady=(10, 0))

        ttk.Label(text_tab, text="对齐").grid(row=1, column=2, sticky="e", pady=(10, 0))
        self.align = tk.StringVar(value="left")
        align_box = ttk.Combobox(text_tab, textvariable=self.align, width=8,
                                 state="readonly", values=["left", "center", "right"])
        align_box.grid(row=1, column=3, sticky="w", pady=(10, 0))
        align_box.bind("<<ComboboxSelected>>", lambda _e: self._schedule_preview())

        # —— 图片 ——
        image_tab = ttk.Frame(notebook, padding=8)
        notebook.add(image_tab, text="图片")
        image_tab.columnconfigure(0, weight=1)

        ttk.Button(image_tab, text="选择图片…", command=self.on_pick_image).grid(
            row=0, column=0, columnspan=2, sticky="ew")
        self.image_path_label = ttk.Label(image_tab, text="（未选择）",
                                          style="Muted.TLabel", wraplength=250)
        self.image_path_label.grid(row=1, column=0, columnspan=2, sticky="w", pady=(6, 10))

        self.dither = tk.BooleanVar(value=True)
        ttk.Checkbutton(image_tab, text="抖动（照片建议开，线稿建议关）",
                        variable=self.dither,
                        command=self.on_preview_image).grid(row=2, column=0,
                                                            columnspan=2, sticky="w")
        self.invert = tk.BooleanVar(value=False)
        ttk.Checkbutton(image_tab, text="反色", variable=self.invert,
                        command=self.on_preview_image).grid(row=3, column=0,
                                                            columnspan=2, sticky="w")

        ttk.Label(image_tab, text="阈值").grid(row=4, column=0, sticky="w", pady=(8, 0))
        self.threshold = tk.IntVar(value=128)
        scale = ttk.Scale(image_tab, from_=1, to=254, variable=self.threshold,
                          command=lambda _: self.on_preview_image())
        scale.grid(row=4, column=1, sticky="ew", pady=(8, 0))

        # —— 二维码 ——
        qr_tab = ttk.Frame(notebook, padding=8)
        notebook.add(qr_tab, text="二维码")
        qr_tab.columnconfigure(0, weight=1)
        ttk.Label(qr_tab, text="内容（由打印机固件生成图形）").grid(
            row=0, column=0, sticky="w")
        self.qr_entry = ttk.Entry(qr_tab)
        self.qr_entry.grid(row=1, column=0, sticky="ew", pady=(4, 8))
        self.qr_entry.insert(0, "https://example.com")
        ttk.Button(qr_tab, text="打印二维码", command=self.on_print_qr).grid(
            row=2, column=0, sticky="ew")

        # —— 设置 ——
        settings_tab = ttk.Frame(notebook, padding=8)
        notebook.add(settings_tab, text="设置")
        settings_tab.columnconfigure(1, weight=1)

        ttk.Label(settings_tab, text="打印宽度").grid(row=0, column=0, sticky="w")
        self.width_var = tk.IntVar(value=384)
        width_box = ttk.Combobox(settings_tab, textvariable=self.width_var, width=8,
                                 state="readonly", values=[384, 576])
        width_box.grid(row=0, column=1, sticky="w")
        width_box.bind("<<ComboboxSelected>>", lambda _e: self._schedule_preview(0))
        ttk.Label(settings_tab, text="GO Pro/Teen 用 384，G4HD/TeenHD 用 576",
                  style="Muted.TLabel").grid(row=1, column=0, columnspan=2,
                                          sticky="w", pady=(0, 10))

        ttk.Separator(settings_tab, orient="horizontal").grid(
            row=2, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        ttk.Label(settings_tab, text="以下会写入打印机", style="Muted.TLabel").grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(0, 6))

        # —— 打印浓度 ——
        ttk.Label(settings_tab, text="打印浓度").grid(row=4, column=0, sticky="w")
        self.density = tk.IntVar(value=5)
        ttk.Spinbox(settings_tab, from_=1, to=30, width=6,
                    textvariable=self.density).grid(row=4, column=1, sticky="w")
        ttk.Label(settings_tab, text="GO Pro 参考值：淡 3 / 中 5 / 深 9",
                  style="Muted.TLabel").grid(row=5, column=0, columnspan=2, sticky="w")

        # —— 自动关机 ——
        ttk.Label(settings_tab, text="自动关机").grid(row=6, column=0, sticky="w",
                                                  pady=(8, 0))
        self.shutdown = tk.IntVar(value=30)
        ttk.Combobox(settings_tab, textvariable=self.shutdown, width=8,
                     state="readonly",
                     values=list(MemobirdPrinter.SHUTDOWN_CHOICES)).grid(
            row=6, column=1, sticky="w", pady=(8, 0))
        ttk.Label(settings_tab, text="分钟，无操作后自动断电",
                  style="Muted.TLabel").grid(row=7, column=0, columnspan=2, sticky="w")

        # —— 指示灯 ——
        self.led = tk.BooleanVar(value=True)
        ttk.Checkbutton(settings_tab, text="指示灯", variable=self.led).grid(
            row=8, column=0, columnspan=2, sticky="w", pady=(8, 0))

        self.apply_btn = ttk.Button(settings_tab, text="写入打印机",
                                    command=self.on_apply_settings)
        self.apply_btn.grid(row=9, column=0, columnspan=2, sticky="ew", pady=(10, 4))
        ttk.Label(settings_tab,
                  text="写入后会读回校验 —— 打印机的“成功”回包并不可信",
                  style="Muted.TLabel", wraplength=260).grid(
            row=10, column=0, columnspan=2, sticky="w")

        ttk.Separator(settings_tab, orient="horizontal").grid(
            row=11, column=0, columnspan=2, sticky="ew", pady=(10, 8))

        self.feed = tk.BooleanVar(value=True)
        ttk.Checkbutton(settings_tab, text="打印后走纸（方便撕纸，仅本机选项）",
                        variable=self.feed).grid(row=12, column=0, columnspan=2,
                                                 sticky="w")

    def _build_preview(self):
        frame = ttk.LabelFrame(self, text="打印预览 · 实际点阵",
                               style="Card.TLabelframe")
        frame.grid(row=1, column=1, sticky="nsew")
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)

        self.canvas = tk.Canvas(frame, bg=PREVIEW_BG, width=400,
                                height=PREVIEW_MAX_HEIGHT, highlightthickness=0)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        # 画布尺寸变了要重新居中
        self.canvas.bind("<Configure>", lambda _e: self._redraw_preview())
        # 这里先不填占位内容：print_btn / status 还没建好。
        # 构造函数末尾的 after(50, refresh_preview) 会统一把预览填上。

        self.print_btn = ttk.Button(frame, text="打印", style="Accent.TButton",
                                    command=self.on_print)
        self.print_btn.grid(row=1, column=0, sticky="ew", pady=(8, 0))

        self.progress = ttk.Progressbar(frame, mode="determinate")
        self.progress.grid(row=2, column=0, sticky="ew", pady=(6, 0))

    def _build_status_bar(self):
        self.status = ttk.Label(self, text="就绪", anchor="w", style="Status.TLabel")
        self.status.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(10, 0))

    # -------------------------------------------------------- 工具方法
    def set_status(self, text, color=None):
        if hasattr(self, "status"):
            self.status.configure(text=text, foreground=color or "")

    def _post(self, fn, *args):
        """从工作线程把回调丢回主线程执行。"""
        self.events.put((fn, args))

    def _drain_events(self):
        while True:
            try:
                fn, args = self.events.get_nowait()
            except queue.Empty:
                break
            try:
                fn(*args)
            except Exception as exc:
                messagebox.showerror("出错", str(exc))
        self.after(100, self._drain_events)

    def _run_bg(self, fn):
        threading.Thread(target=fn, daemon=True).start()

    def _check_adapter(self):
        """
        适配器缺失的提示放在连接栏而不是状态栏 —— 状态栏会被预览进度不断覆盖，
        而这条信息需要一直看得见。
        """
        if adapter_available():
            return
        if transport.default_backend() == "serial":
            message = ("缺少 pyserial —— 这个平台通过虚拟串口连接打印机，"
                       "请先 pip install pyserial")
        else:
            message = ("没有检测到蓝牙适配器 —— 请插入 USB 蓝牙棒，并执行 "
                       "sudo systemctl start bluetooth")
        self.info_label.configure(text=message, foreground=DANGER)
        self.scan_btn.configure(state="disabled")
        self.connect_btn.configure(state="disabled")

    # ---------------------------------------------------------- 扫描
    def on_scan(self):
        self.scan_btn.configure(state="disabled")
        if transport.default_backend() == "serial":
            self.set_status("正在列出串口…")
        else:
            self.set_status("正在扫描蓝牙设备（约 10 秒）…")

        def work():
            try:
                devices = scan(10)
            except PrinterError as exc:
                self._post(self.set_status, f"扫描失败：{exc}", DANGER)
                self._post(self.scan_btn.configure, {"state": "normal"})
                return
            self._post(self._fill_devices, devices)

        self._run_bg(work)

    def _fill_devices(self, devices):
        self.scan_btn.configure(state="normal")
        if not devices:
            if transport.default_backend() == "serial":
                self.set_status("没有可用串口。请先在系统蓝牙设置里配对打印机，"
                                "然后选『传出』的那个 COM 口。", DANGER)
            else:
                self.set_status("没扫到任何设备。确认打印机已开机、且不在省电休眠。", DANGER)
            return
        # 像打印机的排前面
        devices.sort(key=lambda d: any(h in d[1].lower() for h in NAME_HINTS),
                     reverse=True)
        self.device_box["values"] = [f"{name}  [{addr}]" for addr, name in devices]
        self._devices = devices
        self.device_box.current(0)
        self.set_status(f"扫到 {len(devices)} 个设备")

    # ---------------------------------------------------------- 连接
    def on_connect(self):
        if self.printer and self.printer.connected:
            self.printer.close()
            self.printer = None
            self.connect_btn.configure(text="连接")
            self.info_label.configure(text="未连接", foreground="#888")
            self.set_status("已断开")
            return

        selection = self.device_box.get()
        if not selection:
            messagebox.showwarning("提示", "请先扫描并选择一台打印机")
            return
        address = selection.rsplit("[", 1)[-1].rstrip("]")

        self.connect_btn.configure(state="disabled")
        self.set_status(f"正在连接 {address} …")

        def work():
            try:
                printer = MemobirdPrinter(address, width=self.width_var.get())
                printer.connect()
                info = printer.handshake()
            except PrinterError as exc:
                self._post(self.set_status, f"连接失败：{exc}", DANGER)
                self._post(self.connect_btn.configure, {"state": "normal"})
                return
            self._post(self._connected, printer, info)

        self._run_bg(work)

    def _connected(self, printer, info):
        self.printer = printer
        self.connect_btn.configure(state="normal", text="断开")
        self.info_label.configure(
            text=(f"固件 {info.version}   电量 {info.battery}%   "
                  f"浓度 {info.print_deep}   自动关机 {info.shutdown} 分钟   "
                  f"指示灯 {'开' if info.led_on else '关'}"),
            foreground=SUCCESS)
        self._fill_settings(info)
        self.set_status("已连接")

    def _require_printer(self):
        if not (self.printer and self.printer.connected):
            messagebox.showwarning("提示", "请先连接打印机")
            return False
        return True

    # ---------------------------------------------------------- 预览
    def _show_placeholder(self, message, status="没有可打印的内容"):
        """预览区没内容时显示提示，而不是一片空白让人以为坏了。"""
        self.preview_image = None
        self.preview_photo = None
        self.canvas.delete("all")
        self.canvas.configure(width=400, height=PREVIEW_MAX_HEIGHT)
        self.canvas.create_text(200, PREVIEW_MAX_HEIGHT // 2, text=message,
                                fill="#eeeeee", justify="center", width=340)
        # 顺手清掉上一次的"预览就绪"，免得状态栏和画面对不上
        if status is not None:
            self.set_status(status)
        if hasattr(self, "print_btn"):
            self.print_btn.configure(state="disabled")

    def _schedule_preview(self, delay=250):
        """防抖：连续输入时只在停手后刷新一次。"""
        if self._preview_job is not None:
            self.after_cancel(self._preview_job)
        self._preview_job = self.after(delay, self.refresh_preview)

    def refresh_preview(self):
        """按当前页签重新生成预览。"""
        self._preview_job = None
        try:
            tab = self.notebook.tab(self.notebook.select(), "text")
        except tk.TclError:
            return
        if tab == "文字":
            self.on_preview_text()
        elif tab == "图片":
            if self.source_image is None:
                self._show_placeholder("还没选图片\n点左边的“选择图片…”")
            else:
                self.on_preview_image()
        elif tab == "二维码":
            self._show_placeholder("二维码由打印机固件生成，\n没有点阵预览。\n"
                                   "直接点左边的“打印二维码”。")
        else:
            self._show_placeholder("在“文字”或“图片”页签里准备要打印的内容")

    def on_preview_text(self):
        text = self.text_box.get("1.0", "end").rstrip("\n")
        if not text.strip():
            self._show_placeholder("输入一些文字，这里会显示实际打印效果")
            return
        image = imaging.render_text(text, self.width_var.get(),
                                    font_size=self.font_size.get(),
                                    align=self.align.get())
        self._set_preview(imaging.prepare(image, self.width_var.get(), dither=False))

    def on_pick_image(self):
        path = filedialog.askopenfilename(
            title="选择图片",
            filetypes=[("图片", "*.png *.jpg *.jpeg *.bmp *.gif *.webp"), ("全部", "*.*")])
        if not path:
            return
        try:
            self.source_image = Image.open(path)
            self.source_image.load()
        except Exception as exc:
            messagebox.showerror("打不开", str(exc))
            return
        self.image_path_label.configure(text=path)
        self.on_preview_image()

    def on_preview_image(self):
        if self.source_image is None:
            return
        self._set_preview(imaging.prepare(
            self.source_image, self.width_var.get(),
            dither=self.dither.get(), threshold=int(self.threshold.get()),
            invert=self.invert.get()))

    def _set_preview(self, image):
        self.preview_image = image
        display = image
        scaled = False
        if display.height > PREVIEW_MAX_HEIGHT:
            ratio = PREVIEW_MAX_HEIGHT / display.height
            display = display.resize(
                (max(1, int(display.width * ratio)), PREVIEW_MAX_HEIGHT), Image.NEAREST)
            scaled = True

        self.preview_photo = ImageTk.PhotoImage(display)
        self._preview_size = display.size
        self.canvas.configure(width=max(display.width + 40, 360),
                              height=max(PREVIEW_MAX_HEIGHT, display.height + 40))
        self._redraw_preview()

        note = "（已缩放显示）" if scaled else ""
        self.print_btn.configure(state="normal")
        self.set_status(f"预览就绪：{image.width} × {image.height} 点{note}")

    def _redraw_preview(self):
        """把纸张画面居中。窗口缩放时也要重画，否则纸会一直贴在左上角。"""
        if self.preview_photo is None:
            return
        width, height = self._preview_size
        canvas_w = self.canvas.winfo_width() or width + 40
        canvas_h = self.canvas.winfo_height() or height + 40
        x = max(12, (canvas_w - width) // 2)
        y = 20

        self.canvas.delete("all")
        # 纸下面垫一层浅影，让白纸从深色背衬上浮起来
        self.canvas.create_rectangle(x + 4, y + 4, x + width + 5, y + height + 5,
                                     fill="#3c4046", outline="")
        self.canvas.create_image(x, y, anchor="nw", image=self.preview_photo)
        self.canvas.create_rectangle(x - 1, y - 1, x + width, y + height,
                                     outline="#8b9099")

    # ---------------------------------------------------------- 打印
    def on_print(self):
        if not self._require_printer():
            return
        if self.preview_image is None:
            messagebox.showwarning("提示", "先生成预览再打印")
            return

        self.print_btn.configure(state="disabled")
        self.set_status("正在打印…")
        image = self.preview_image
        feed = self.feed.get()

        def work():
            try:
                # 预览图已经是二值化好的，这里不要再抖动一遍
                self.printer.print_image(
                    image, dither=False, threshold=128, feed=feed,
                    progress=lambda done, total: self._post(self._progress, done, total))
            except Exception as exc:
                self._post(self.set_status, f"打印失败：{exc}", DANGER)
            else:
                self._post(self.set_status, "打印完成", SUCCESS)
            self._post(self.print_btn.configure, {"state": "normal"})

        self._run_bg(work)

    def _progress(self, done, total):
        self.progress.configure(maximum=total, value=done)
        self.set_status(f"正在打印… {done}/{total} 包")

    def on_print_qr(self):
        if not self._require_printer():
            return
        content = self.qr_entry.get().strip()
        if not content:
            return

        def work():
            try:
                self.printer.print_qrcode(content, feed=self.feed.get())
            except Exception as exc:
                self._post(self.set_status, f"打印失败：{exc}", DANGER)
            else:
                self._post(self.set_status, "二维码已发送", SUCCESS)

        self._run_bg(work)

    def on_apply_settings(self):
        """把浓度 / 自动关机 / 指示灯一起写进打印机，每项都读回校验。"""
        if not self._require_printer():
            return
        density = self.density.get()
        shutdown = self.shutdown.get()
        led = self.led.get()

        self.apply_btn.configure(state="disabled")
        self._post(self.set_status, "正在写入设置…")

        def work():
            done, failed = [], []
            for label, fn in (
                (f"浓度 {density}", lambda: self.printer.set_density(density)),
                (f"自动关机 {shutdown} 分钟",
                 lambda: self.printer.set_auto_shutdown(shutdown)),
                (f"指示灯{'开' if led else '关'}",
                 lambda: self.printer.set_led(led)),
            ):
                try:
                    fn()
                except Exception as exc:
                    failed.append(f"{label}（{exc}）")
                else:
                    done.append(label)

            if failed:
                self._post(self.set_status,
                           "部分失败：" + "；".join(failed), DANGER)
            else:
                self._post(self.set_status, "已写入：" + "、".join(done), SUCCESS)
            # 不管成没成，都按设备的真实状态刷新一遍界面
            try:
                info = self.printer.handshake()
            except Exception:
                pass
            else:
                self._post(self._fill_settings, info)
            self._post(self.apply_btn.configure, {"state": "normal"})

        self._run_bg(work)

    def _fill_settings(self, info):
        """用设备当前状态回填设置页签，免得界面显示的和实际不一致。"""
        if info.print_deep:
            self.density.set(info.print_deep)
        if info.shutdown in MemobirdPrinter.SHUTDOWN_CHOICES:
            self.shutdown.set(info.shutdown)
        self.led.set(info.led_on)


def selftest() -> int:
    """
    自检：把界面建起来、跑一遍预览，然后退出。

    专给打包后的 exe 用 —— 能跑通就说明 tkinter / Pillow / memobird
    都被正确打进去了。--windowed 的程序没有控制台输出，所以结果只能靠退出码：
    0 成功，1 失败。
    """
    try:
        root = tk.Tk()
        root.withdraw()                     # 自检不需要真显示出来
        setup_style(root)
        apply_window_icon(root)
        app = App(root)
        root.update()

        app.refresh_preview()
        root.update()
        assert app.preview_image is not None, "启动后没有生成预览"
        assert app.preview_image.width == 384, app.preview_image.width

        from PIL import Image as _Image
        app.source_image = _Image.new("RGB", (200, 100), (90, 90, 90))
        app.notebook.select(1)
        root.update()
        app.refresh_preview()
        root.update()
        assert app.preview_image is not None, "图片预览失败"

        # 协议层也过一遍，确认 memobird 包完整打进来了
        from memobird import imaging, protocol
        frame = protocol.cmd_handshake()
        assert sum(frame) & 0xFF == 0, "帧校验和不对"
        bmp = imaging.build_bmp(imaging.prepare(app.source_image, 384))
        assert bmp[:2] == b"BM", "BMP 生成失败"

        # 图标要跟着一起打包，漏了的话窗口和任务栏会是空白
        icon_path = resource_path("assets", "icon.png")
        assert os.path.exists(icon_path), f"图标资源没打包进来: {icon_path}"

        root.destroy()
    except Exception as exc:                # noqa: BLE001 - 自检要吞掉一切并报错
        import traceback
        traceback.print_exc()
        try:
            with open("selftest-error.txt", "w", encoding="utf-8") as fh:
                fh.write(f"{exc}\n\n")
                traceback.print_exc(file=fh)
        except OSError:
            pass
        return 1
    return 0


def main():
    import sys
    if "--selftest" in sys.argv:
        raise SystemExit(selftest())

    root = tk.Tk()
    root.title("咕咕机离线打印")
    root.minsize(880, 680)
    setup_style(root)
    apply_window_icon(root)
    app = App(root)

    def on_close():
        if app.printer:
            app.printer.close()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    root.mainloop()


if __name__ == "__main__":
    main()
