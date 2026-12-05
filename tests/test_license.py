import base64
import importlib.util
import os
import pickle
import shutil
import subprocess
import tempfile
import unittest

from cryptography.hazmat.primitives.asymmetric import rsa

from ttne import license as pdu_license

_GENERATOR = os.path.join(os.path.dirname(__file__), "..", "scripts", "ne_gen_license.py")
_spec = importlib.util.spec_from_file_location("ne_gen_license", _GENERATOR)
gen = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gen)

NOW = 1_800_000_000


class LicensePayloadTest(unittest.TestCase):

    def test_legacy_payload_defaults_wifi_to_unlicensed(self):
        self.assertEqual(
            ("ABC123", 2000000000, "B2", False),
            pdu_license.parse_license_text("ABC123,2000000000,B2"),
        )

    def test_wifi_is_an_independent_signed_flag(self):
        self.assertEqual(
            ("ABC123", 2000000000, "A1", True),
            pdu_license.parse_license_text("ABC123,2000000000,A1,1"),
        )
        self.assertEqual(
            ("ABC123", 2000000000, "B2", False),
            pdu_license.parse_license_text("ABC123,2000000000,B2,0"),
        )

    def test_invalid_payload_is_rejected(self):
        invalid_payloads = (
            "ABC123,2000000000,C1,1",
            "ABC123,2000000000,B2,yes",
            "ABC123,not-an-epoch,B2,1",
            "ABC123,2000000000,B2,1,extra",
            "ABC123,-1,B2,1",
        )
        for payload in invalid_payloads:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                pdu_license.parse_license_text(payload)

    def test_outlet_capabilities_are_derived_independently(self):
        self.assertEqual({
            "type_id": "A2",
            "license_id": 2,
            "expires": 0,
            "never_expires": False,
            "wifi_licensed": True,
            "outlet_switch_licensed": False,
            "outlet_metering_licensed": True,
        }, pdu_license.license_info("A2", True))


class VerifyLicenseTest(unittest.TestCase):
    """The licences the generator makes, as the PDU checks them."""

    @classmethod
    def setUpClass(cls):
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.public_key = cls.key.public_key()

    def make(self, license_type, sn="F8DC7A9A930C", expires=NOW + 86400, wifi=False, key=None):
        return gen.make_license(key or self.key, sn, expires, license_type, wifi)

    def verify(self, line, sn="F8DC7A9A930C"):
        return pdu_license.verify_license(line, self.public_key, sn, NOW)

    def test_every_type_gives_its_number_and_outlet_rights(self):
        expected = {"A1": (1, False, False), "A2": (2, False, True),
                    "B1": (3, True, False), "B2": (4, True, True)}
        for license_type, (number, switch, metering) in expected.items():
            with self.subTest(license_type=license_type):
                info = self.verify(self.make(license_type) + "\n")
                self.assertEqual((license_type, number, switch, metering, NOW + 86400),
                                 (info["type_id"], info["license_id"],
                                  info["outlet_switch_licensed"],
                                  info["outlet_metering_licensed"], info["expires"]))

    def test_refusals_say_why(self):
        other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        tampered = pickle.loads(base64.b64decode(self.make("A1")))
        tampered["license"] = tampered["license"].replace("A1", "B2")
        cases = {
            "": "invalid",
            "not a license": "invalid",
            base64.b64encode(pickle.dumps(["x"])).decode(): "invalid",
            base64.b64encode(pickle.dumps(tampered)).decode(): "signature",
            self.make("B2", key=other_key): "signature",
            self.make("B2", sn="AABBCCDDEEFF"): "serial",
            self.make("B2", expires=NOW - 1): "expired",
        }
        for line, reason in cases.items():
            with self.subTest(reason=reason), self.assertRaises(pdu_license.LicenseError) as ctx:
                self.verify(line)
            self.assertEqual(reason, ctx.exception.reason)

    def test_dated_licence_is_not_never_expiring(self):
        self.assertFalse(self.verify(self.make("B2"))["never_expires"])

    def test_never_expiring_licence_is_accepted_at_any_time(self):
        line = self.make("B2", expires=gen.NEVER_EXPIRES)
        for now in (NOW, 4_000_000_000):
            with self.subTest(now=now):
                info = pdu_license.verify_license(line, self.public_key,
                                                  "F8DC7A9A930C", now)
                self.assertEqual(("B2", 0, True),
                                 (info["type_id"], info["expires"], info["never_expires"]))

    def test_no_licence_is_not_never_expiring(self):
        self.assertFalse(pdu_license.default_license_info()["never_expires"])

    def test_serial_number_case_does_not_matter(self):
        self.assertEqual("B1", self.verify(self.make("B1", sn="f8dc7a9a930c"))["type_id"])

    def test_pickled_objects_are_refused(self):
        class Evil:
            def __reduce__(self):
                return (os.system, ("true",))
        line = base64.b64encode(pickle.dumps(Evil())).decode()
        with self.assertRaises(pdu_license.LicenseError):
            self.verify(line)


class GeneratorTest(unittest.TestCase):
    # Only the PDU unpacks the package: Windows has no cpio to check it with
    @unittest.skipUnless(shutil.which("cpio"), "no cpio here")
    def test_usb_package_is_a_signed_cpio_with_the_install_script(self):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        package = gen.make_usb_package(key, gen.install_script("TEST").encode())
        with tempfile.TemporaryDirectory() as directory:
            subprocess.run(["cpio", "-idm", "--quiet", "-D", directory],
                           input=package, check=True)
            self.assertEqual(["data.tar.gz", "sign"], sorted(os.listdir(directory)))
            data = open(os.path.join(directory, "data.tar.gz"), "rb").read()
            key.public_key().verify(open(os.path.join(directory, "sign"), "rb").read(),
                                    data, gen.padding.PKCS1v15(), gen.hashes.SHA256())
            subprocess.run(["tar", "-zxf", "data.tar.gz"], cwd=directory, check=True)
            script = open(os.path.join(directory, "script.sh")).read()
        self.assertIn("LICENSE='TEST'", script)
        self.assertIn(gen.API_URL, script)

    def test_arguments(self):
        args = gen.parse_args(["--date", "13/05/2030", "--type", "b2",
                               "--sn", "f8:dc:7a:9a:93:0c"])
        self.assertEqual(("B2", "F8DC7A9A930C", "ttfile.bin"),
                         (args.type, args.sn, args.output))
        for bad in (["--date", "13/05/2030", "--sn", "F8DC,7A"],
                    ["--date", "13/05/2020", "--sn", "F8DC7A9A930C"],
                    ["--date", "13/05/2030", "--sn", "F8DC7A9A930C", "--type", "C1"]):
            with self.subTest(args=bad), self.assertRaises(SystemExit):
                gen.parse_args(bad)


if __name__ == "__main__":
    unittest.main()


class GeneratorValidityTest(unittest.TestCase):
    def test_never_expires_and_date_are_exclusive_and_one_is_needed(self):
        args = gen.parse_args(["--never-expires", "--sn", "F8DC7A9A930C"])
        self.assertIsNone(args.date)
        for bad in (["--sn", "F8DC7A9A930C"],
                    ["--never-expires", "--date", "13/05/2030", "--sn", "F8DC7A9A930C"]):
            with self.subTest(args=bad), self.assertRaises(SystemExit):
                gen.parse_args(bad)

    def test_input_checks_explain_the_problem(self):
        self.assertEqual("F8DC7A9A930C", gen.normalize_sn(" f8-dc:7a 9a:93:0c "))
        for bad in ("", "F8DC,7A", "F8DC_7A"):
            with self.subTest(sn=bad), self.assertRaises(gen.LicenseInputError):
                gen.normalize_sn(bad)
        for bad in ("2030-05-13", "31/02/2030", "13/05/2020"):
            with self.subTest(date=bad), self.assertRaises(gen.LicenseInputError):
                gen.parse_date(bad)

    def test_generate_writes_both_files_or_only_the_lic(self):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = key.private_bytes(gen.serialization.Encoding.PEM,
                                gen.serialization.PrivateFormat.PKCS8,
                                gen.serialization.NoEncryption())
        with tempfile.TemporaryDirectory() as directory:
            key_path = os.path.join(directory, "key.pem")
            with open(key_path, "wb") as f:
                f.write(pem)
            lic, package = gen.generate("F8DC7A9A930C", "B1", True, None,
                                        os.path.join(directory, "out", "ttfile.bin"), key_path)
            self.assertEqual(os.path.join(directory, "out", "B1-WIFI_F8DC7A9A930C.lic"), lic)
            self.assertTrue(os.path.isfile(package))
            info = pdu_license.verify_license(open(lic).read(), key.public_key(),
                                              "F8DC7A9A930C", NOW)
            self.assertEqual(("B1", True, True),
                             (info["type_id"], info["never_expires"], info["wifi_licensed"]))
            only = os.path.join(directory, "only.lic")
            self.assertEqual((only, None),
                             gen.generate("F8DC7A9A930C", "A2", False,
                                          gen.parse_date("13/05/2030"), only, key_path))
            # The window's choice: the .lic, and the USB package elsewhere
            lic = os.path.join(directory, "A2_F8DC7A9A930C.lic")
            usb = os.path.join(directory, "usb", "ttfile.bin")
            self.assertEqual((lic, usb),
                             gen.generate("F8DC7A9A930C", "A2", False, None, lic,
                                          key_path, usb_package=usb))
            self.assertTrue(os.path.isfile(usb))

    def test_license_file_name_puts_the_type_first(self):
        sn = "F8DC7A9A930C"
        self.assertEqual("A2_F8DC7A9A930C.lic", gen.license_file_name(sn, "A2", False))
        self.assertEqual("B2-WIFI_F8DC7A9A930C.lic", gen.license_file_name(sn, "B2", True))
        self.assertEqual("WIFI_F8DC7A9A930C.lic", gen.license_file_name(sn, "A1", True))
        self.assertEqual("A1_F8DC7A9A930C.lic", gen.license_file_name(sn, "A1", False))
