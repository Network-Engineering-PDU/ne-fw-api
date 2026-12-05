"""The license generator window: what the customer gets on disk.

Needs a screen (Tk opens a window): skipped where there is none, such as
Linux CI. GitHub's Windows runner has one (.github/workflows/license-gui.yml).
"""
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import ne_gen_license as gen  # noqa: E402
from ttne import license as pdu_license  # noqa: E402

try:
    import tkinter as tk
    import ne_license_gui as gui
    _root = tk.Tk()
    _root.destroy()
    NO_SCREEN = None
except Exception as exc:  # no tkinter, or no display
    NO_SCREEN = str(exc) or type(exc).__name__


@unittest.skipIf(NO_SCREEN, f"no screen for Tk: {NO_SCREEN}")
class LicenseWindowTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.root = tk.Tk()
        gui.apply_scale(self.root)
        self.app = gui.LicenseApp(self.root)
        self.app.folder.set(self.folder)
        self.root.update()

    def tearDown(self):
        self.root.destroy()

    def files(self):
        return sorted(os.path.relpath(os.path.join(directory, name), self.folder)
                      .replace(os.sep, "/")
                      for directory, _, names in os.walk(self.folder) for name in names)

    def verify(self, name, sn):
        with open(os.path.join(self.folder, name)) as f:
            return pdu_license.verify_license(f.read(), gen.load_key(None).public_key(),
                                              sn, int(time.time()))

    def generate(self, sn, license_type, wifi=False, usb=False):
        self.app.sn.set(sn)
        self.app.license_type.set(license_type)
        self.app.wifi.set(wifi)
        self.app.usb_package.set(usb)
        self.app._generate()
        self.root.update()

    def test_a1_is_named_no_license(self):
        texts = []

        def walk(widget):
            for child in widget.winfo_children():
                if child.winfo_class() == "TRadiobutton":
                    texts.append(str(child.cget("text")))
                walk(child)
        walk(self.root)
        self.assertTrue(texts[0].startswith("A1 (no license)"), texts[0])

    def test_one_lic_per_license_in_the_folder(self):
        self.generate("F8DC7A9A8D44", "A2")
        self.assertEqual("License generated successfully", self.app.status.get())
        self.assertEqual("", self.app.sn.get())  # ready for the next PDU
        self.generate("F8DC7A9A8D45", "B2", wifi=True)
        self.generate("F8DC7A9A8D46", "A1", wifi=True)
        self.assertEqual(["A2_F8DC7A9A8D44.lic", "B2-WIFI_F8DC7A9A8D45.lic",
                          "WIFI_F8DC7A9A8D46.lic"], self.files())
        info = self.verify("B2-WIFI_F8DC7A9A8D45.lic", "F8DC7A9A8D45")
        self.assertEqual(("B2", True, True),
                         (info["type_id"], info["wifi_licensed"], info["never_expires"]))
        self.assertEqual("A1", self.verify("WIFI_F8DC7A9A8D46.lic", "F8DC7A9A8D46")["type_id"])

    def test_usb_package_only_when_ticked(self):
        self.generate("F8DC7A9A8D44", "B1", usb=True)
        self.assertEqual(["B1_F8DC7A9A8D44.lic", "B1_F8DC7A9A8D44/ttfile.bin"], self.files())

    def test_enter_in_the_serial_number_does_not_generate(self):
        self.root.deiconify()
        self.app.sn_entry.focus_force()
        self.root.update()
        self.app.sn.set("f8:dc:7a:9a:8d:44")
        self.app.sn_entry.event_generate("<KeyPress-Return>", when="now")
        self.root.update()
        self.assertEqual("F8DC7A9A8D44", self.app.sn.get())
        self.assertEqual([], self.files())

    def test_window_fits_a_small_screen(self):
        # A screen a fifth shorter than the window plus its title bar and
        # the taskbar, like 1024x768 Windows: the window shrinks to fit
        self.root.update_idletasks()
        screen = int(self.root.winfo_reqheight() * 0.8) + 90
        self.root.winfo_screenheight = lambda: screen
        gui.fit_to_screen(self.root)
        self.root.update_idletasks()
        self.assertLessEqual(self.root.winfo_reqheight(), screen - 90)

    def test_dated_license(self):
        self.app.never.set(False)
        self.app._update_date_state()
        self.app.day.set("1")
        self.app.month.set(gui.MONTHS[11])
        self.app.year.set(str(time.gmtime().tm_year + 2))
        self.generate("F8DC7A9A8D44", "A2")
        info = self.verify("A2_F8DC7A9A8D44.lic", "F8DC7A9A8D44")
        self.assertFalse(info["never_expires"])
        self.assertEqual(time.gmtime().tm_year + 2, time.gmtime(info["expires"]).tm_year)


if __name__ == "__main__":
    unittest.main()
