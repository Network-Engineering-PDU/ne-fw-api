import base64
import importlib.util
import os
import pickle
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
        )
        for payload in invalid_payloads:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                pdu_license.parse_license_text(payload)

    def test_outlet_capabilities_are_derived_independently(self):
        self.assertEqual({
            "type_id": "A2",
            "license_id": 2,
            "expires": 0,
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
