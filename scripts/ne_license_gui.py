#!/usr/bin/env python3
"""PowerIT Easy License Generator: ne_gen_license.py in a window.

Runs on Windows and Linux with Python 3.8+ and the cryptography package,
or as the single-file program build_license_gui.py makes.
"""

import os
import subprocess
import sys
import tkinter as tk
from datetime import datetime, timedelta, timezone
from tkinter import filedialog, font, ttk

import ne_gen_license as gen

APP_TITLE = "PowerIT Easy License Generator"
# Text and controls this much larger than the system's default
SCALE = 1.35
FONT_NAMES = ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont",
              "TkCaptionFont", "TkSmallCaptionFont", "TkIconFont", "TkTooltipFont",
              "TkFixedFont")

TYPE_DESCRIPTIONS = (
    ("A1", "Input readings and Bluetooth sensors"),
    ("A2", "A1 + outlet current readings"),
    ("B1", "A1 + outlet ON/OFF control"),
    ("B2", "A1 + outlet current readings and ON/OFF control"),
)
# A1 is what every PDU has without a licence
TYPE_NAMES = {"A1": "A1 (no license)"}
MONTHS = ("01 Jan", "02 Feb", "03 Mar", "04 Apr", "05 May", "06 Jun",
          "07 Jul", "08 Aug", "09 Sep", "10 Oct", "11 Nov", "12 Dec")


def default_output_folder():
    documents = os.path.join(os.path.expanduser("~"), "Documents")
    base = documents if os.path.isdir(documents) else os.path.expanduser("~")
    return os.path.join(base, "PDU licenses")


def open_folder(path):
    if sys.platform.startswith("win"):
        os.startfile(path)  # noqa: only on Windows
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


class LicenseApp(ttk.Frame):
    def __init__(self, root):
        super().__init__(root, padding=22)
        self.root = root
        self.last_folder = None
        in_a_year = datetime.now(timezone.utc) + timedelta(days=365)

        self.sn = tk.StringVar()
        self.license_type = tk.StringVar(value="B2")
        self.wifi = tk.BooleanVar(value=False)
        self.never = tk.BooleanVar(value=True)
        self.day = tk.StringVar(value=str(in_a_year.day))
        self.month = tk.StringVar(value=MONTHS[in_a_year.month - 1])
        self.year = tk.StringVar(value=str(in_a_year.year))
        self.folder = tk.StringVar(value=default_output_folder())
        self.usb_package = tk.BooleanVar(value=False)
        self.status = tk.StringVar()

        self.grid(sticky="nsew")
        self.columnconfigure(0, weight=1)
        self._build()

    def _section(self, row, text):
        frame = ttk.LabelFrame(self, text=text, padding=14)
        frame.grid(row=row, column=0, sticky="ew", pady=(0, 14))
        frame.columnconfigure(1, weight=1)
        return frame

    def _build(self):
        pdu = self._section(0, "1. PDU")
        ttk.Label(pdu, text="Serial number").grid(row=0, column=0, sticky="w", padx=(0, 8))
        self.sn_entry = ttk.Entry(pdu, textvariable=self.sn, width=30)
        self.sn_entry.grid(row=0, column=1, sticky="ew")
        self.sn_entry.focus_set()
        # A barcode scanner types the code and then Enter: that only
        # finishes the serial number, it doesn't generate
        self.sn_entry.bind("<Return>", self._finish_sn)
        ttk.Label(pdu, foreground="gray",
                  text="Type it or scan its code.  Touchscreen: Info screen, SN line.  "
                       "Web: Settings > PDU information.", wraplength=720).grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(4, 0))

        lic = self._section(1, "2. License")
        for row, (code, text) in enumerate(TYPE_DESCRIPTIONS):
            ttk.Radiobutton(lic, text=f"{TYPE_NAMES.get(code, code)}   {text}", value=code,
                            variable=self.license_type).grid(row=row, column=0,
                                                             columnspan=2, sticky="w",
                                                             pady=2)
        ttk.Checkbutton(lic, text="Also license Wi-Fi for the whole PDU",
                        style="Square.TCheckbutton", variable=self.wifi).grid(row=len(TYPE_DESCRIPTIONS), column=0,
                                                 columnspan=2, sticky="w", pady=(6, 0))

        validity = self._section(2, "3. Validity")
        ttk.Radiobutton(validity, text="Never expires", value=True, variable=self.never,
                        command=self._update_date_state).grid(row=0, column=0,
                                                              columnspan=2, sticky="w",
                                                              pady=(0, 4))
        ttk.Radiobutton(validity, text="Expires on", value=False, variable=self.never,
                        command=self._update_date_state).grid(row=1, column=0, sticky="w")
        date_row = ttk.Frame(validity)
        date_row.grid(row=1, column=1, sticky="w", padx=(8, 0))
        this_year = datetime.now().year
        self.date_widgets = (
            ttk.Spinbox(date_row, from_=1, to=31, width=4, textvariable=self.day, wrap=True),
            ttk.Combobox(date_row, values=MONTHS, width=7, textvariable=self.month,
                         state="readonly"),
            ttk.Spinbox(date_row, from_=this_year, to=this_year + 99, width=6,
                        textvariable=self.year),
        )
        for column, widget in enumerate(self.date_widgets):
            widget.grid(row=0, column=column, padx=(0, 4))
        ttk.Label(date_row, text="(valid until 00:00 UTC that day)",
                  foreground="gray").grid(row=0, column=3, padx=(4, 0))
        self._update_date_state()

        output = self._section(3, "4. Save to folder")
        ttk.Entry(output, textvariable=self.folder).grid(row=0, column=0, columnspan=2,
                                                         sticky="ew")
        ttk.Button(output, text="Browse...", command=self._browse).grid(row=0, column=2,
                                                                        padx=(6, 0))
        ttk.Label(output, foreground="gray",
                  text="Each license is saved here as one .lic file, e.g. "
                       "A2_F8DC7A9A8D44.lic.").grid(row=1, column=0, columnspan=3,
                                                    sticky="w", pady=(4, 0))
        ttk.Checkbutton(output, text="Also make ttfile.bin for USB autorun (in its own folder)",
                        style="Square.TCheckbutton", variable=self.usb_package).grid(
            row=2, column=0, columnspan=3, sticky="w", pady=(6, 0))

        buttons = ttk.Frame(self)
        buttons.grid(row=4, column=0, sticky="ew", pady=(4, 8))
        ttk.Button(buttons, text="Generate license", style="Accent.TButton",
                   command=self._generate).pack(side="left")
        self.open_button = ttk.Button(buttons, text="Open folder", state="disabled",
                                      command=lambda: open_folder(self.last_folder))
        self.open_button.pack(side="left", padx=(8, 0))

        # Results and mistakes show here: Tk's message boxes squeeze long
        # text into a narrow column on Linux
        self.status_label = ttk.Label(self, textvariable=self.status, justify="left",
                                      wraplength=720)
        self.status_label.grid(row=5, column=0, sticky="w")
        self.root.bind("<Return>", lambda _event: self._generate())

    def _show(self, text, error=False, success=False):
        self.status_label.configure(style="Error.TLabel" if error
                                    else "Success.TLabel" if success else "TLabel")
        self.status.set(text)
        if error:
            self.root.bell()

    def _finish_sn(self, _event):
        try:
            self.sn.set(gen.normalize_sn(self.sn.get()))
            self._show("")
        except gen.LicenseInputError as exc:
            self._show(f"{exc}.", error=True)
        return "break"

    def _update_date_state(self):
        for widget in self.date_widgets:
            if self.never.get():
                widget.state(["disabled"])
            else:
                widget.state(["!disabled"])
                if isinstance(widget, ttk.Combobox):
                    widget.state(["readonly"])

    def _browse(self):
        folder = filedialog.askdirectory(initialdir=self.folder.get() or os.path.expanduser("~"))
        if folder:
            self.folder.set(folder)

    def _read_date(self):
        if self.never.get():
            return None
        month = self.month.get().split(" ")[0]
        return gen.parse_date(f"{self.day.get().strip()}/{month}/{self.year.get().strip()}")

    def _generate(self):
        try:
            sn = gen.normalize_sn(self.sn.get())
            date = self._read_date()
        except gen.LicenseInputError as exc:
            self._show(f"Not generated: {exc}.", error=True)
            return
        license_type = self.license_type.get()
        wifi = self.wifi.get()
        folder = os.path.expanduser(self.folder.get().strip() or default_output_folder())
        name = gen.license_file_name(sn, license_type, wifi)
        usb_package = None
        if self.usb_package.get():
            # Its own folder: a pendrive holds only one ttfile.bin
            usb_package = os.path.join(folder, name[:-len(".lic")], "ttfile.bin")
        try:
            gen.generate(sn, license_type, wifi, date, os.path.join(folder, name),
                         usb_package=usb_package)
        except Exception as exc:  # shown to the user, nothing else to do
            self._show(f"Could not write the license: {exc}", error=True)
            return
        self.last_folder = folder
        self.open_button.state(["!disabled"])
        self._show("License generated successfully", success=True)
        # Ready for the next PDU
        self.sn.set("")
        self.sn_entry.focus_set()


def _box_image(root, size, filled):
    """A check box: a dark frame on white, with a black square inside when
    filled, and a transparent strip on the right between it and the text."""
    image = tk.PhotoImage(master=root, width=size + max(6, size // 2), height=size)
    image.put("#ffffff", to=(0, 0, size, size))
    border = max(1, size // 12)
    for i in range(border):
        image.put("#444444", to=(i, i, size - i, i + 1))
        image.put("#444444", to=(i, size - i - 1, size - i, size - i))
        image.put("#444444", to=(i, i, i + 1, size - i))
        image.put("#444444", to=(size - i - 1, i, size - i, size - i))
    if filled:
        gap = max(3, size // 4)
        image.put("#000000", to=(gap, gap, size - gap, size - gap))
    return image


def _add_square_checkbox(root, style, size):
    """Square.TCheckbutton: ticked shows a filled black square, not the
    theme's cross or tick."""
    # Kept on root: Tk forgets an image when its Python object is collected
    root.box_images = (_box_image(root, size, False), _box_image(root, size, True))
    if "Square.Checkbutton.indicator" not in style.element_names():
        style.element_create("Square.Checkbutton.indicator", "image", root.box_images[0],
                             ("selected", root.box_images[1]), padding=0)

    def swap(layout):
        return [("Square.Checkbutton.indicator" if name == "Checkbutton.indicator" else name,
                 dict(options, children=swap(options["children"]))
                 if "children" in options else options)
                for name, options in layout]

    style.layout("Square.TCheckbutton", swap(style.layout("TCheckbutton")))
    style.configure("Square.TCheckbutton", padding=(2, 3))


def apply_scale(root):
    """Make the text, and the controls sized by it, SCALE times larger."""
    for name in FONT_NAMES:
        try:
            # No root argument: Python before 3.10 doesn't take one, and
            # this is the only Tk window
            named = font.nametofont(name)
        except tk.TclError:
            continue
        size = named.cget("size")
        named.configure(size=round(size * SCALE) if size > 0 else round(size * SCALE))
    root.option_add("*TCombobox*Listbox.font", "TkTextFont")
    style = ttk.Style(root)
    if not sys.platform.startswith("win"):
        # Tk's default Linux theme draws tiny radio buttons and check boxes
        style.theme_use("clam")
    indicator = round(13 * SCALE)
    for widget in ("TRadiobutton", "TCheckbutton"):
        style.configure(widget, indicatorsize=indicator, indicatordiameter=indicator,
                        padding=(2, 3))
    _add_square_checkbox(root, style, indicator)
    style.configure("TButton", padding=(14, 7))
    # Kept on root: Tk deletes a font when its Python object is collected
    root.bold_font = font.Font(root, font="TkDefaultFont")
    root.bold_font.configure(weight="bold")
    style.configure("Accent.TButton", padding=(18, 8), font=root.bold_font)
    style.configure("TLabelframe.Label", font=root.bold_font)
    style.configure("Error.TLabel", foreground="#b00020", font=root.bold_font)
    style.configure("Success.TLabel", foreground="#1b7f3b", font=root.bold_font)
    style.configure("TEntry", padding=5)
    style.configure("TSpinbox", padding=4)
    style.configure("TCombobox", padding=4)


def _all_widgets(widget):
    for child in widget.winfo_children():
        yield child
        yield from _all_widgets(child)


def fit_to_screen(root, margin=90):
    """Smaller text while the window is taller than the screen (a 768-pixel
    laptop screen, or Windows display scaling at 125-150 %), so Generate
    and its message stay on screen. margin leaves room for the title bar
    and the taskbar."""
    def fits():
        root.update_idletasks()
        return root.winfo_reqheight() <= root.winfo_screenheight() - margin

    if fits():
        return
    # First the space between the sections, then the text
    for widget in _all_widgets(root):
        if isinstance(widget, ttk.LabelFrame):
            widget.configure(padding=(10, 4))
            widget.grid_configure(pady=(0, 6))
        elif isinstance(widget, LicenseApp):
            widget.configure(padding=(16, 10))
    for _ in range(12):
        if fits():
            return
        fonts = [root.bold_font]
        for name in FONT_NAMES:
            try:
                fonts.append(font.nametofont(name))
            except tk.TclError:
                pass
        smaller = False
        for each in fonts:
            size = each.cget("size")
            new = max(7, int(abs(size) * 0.9))
            if new < abs(size):
                each.configure(size=new if size > 0 else -new)
                smaller = True
        if not smaller:
            return


def main():
    if sys.platform.startswith("win"):
        try:  # sharp text on high-DPI Windows screens
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    root = tk.Tk()
    apply_scale(root)
    root.title(APP_TITLE)
    root.resizable(False, False)
    root.columnconfigure(0, weight=1)
    LicenseApp(root)
    fit_to_screen(root)
    root.mainloop()


if __name__ == "__main__":
    main()
