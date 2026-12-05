#!/usr/bin/env python3
"""Network Engineering PDU licence generator.

    python3 ne_gen_license.py --date 13/05/2030 --type B1 --sn F8DC7A9A930C -o ~/ne_licenses/ttfile.bin
    python3 ne_gen_license.py --never-expires --type B2 --sn F8DC7A9A930C

(ne_license_gui.py does the same in a window.)

makes two files that install the same licence:

  ttfile.bin                    USB package: copy it to the root of a pendrive
                                and plug it into the PDU (or Settings >
                                Update > Update from USB on the touchscreen).
  <TYPE>_<SN>.lic               licence file: upload it on the web UI
                                (Settings > License) or copy it to a pendrive
                                and use Settings > Update > Add License on
                                the touchscreen.

An output name ending in .lic makes the licence file only. <TYPE> is A1,
A2, B1 or B2, with -WIFI when Wi-Fi is licensed (WIFI alone for A1 with
Wi-Fi), e.g. B2-WIFI_F8DC7A9A930C.lic.

Licence types: A1 input readings and Bluetooth sensors (default), A2 adds
outlet current readings, B1 adds outlet on/off control, B2 adds both.
The licence is valid until the start (00:00 UTC) of the expiry date, or
forever with --never-expires (needs PDU software that knows such licences:
older PDUs refuse them as expired).
"""

import argparse
import base64
import gzip
import io
import os
import pickle
import re
import struct
import sys
import tarfile
import time
from datetime import datetime, timezone

from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

LICENSE_TYPES = ("A1", "A2", "B1", "B2")
API_URL = "http://127.0.0.1:8001/settings/license"
LICENSE_FILE = "/home/root/.ne/license"
# The expiry of a licence that never expires (ttne/license.py NEVER_EXPIRES)
NEVER_EXPIRES = 0

PRIVATE_KEY="""
-----BEGIN PRIVATE KEY-----
MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQCmVierPp1iVp5z
imxoLrr0grKN0lEoggh3ZmNERSYsCTmeWjUbtHQ4QJdWhY2dbNbUrem4BubGHOAv
i0sWs4cRmaxCZ3Lw9G9BM6QV/V2BbfEZCc+um4O83hia+B85NBVYcHAnndMplbzK
U0HHwplqX6bYBcrScSHXx4KMlTVnBFTalaJhHmru2PL/uKNpcqVA6hkdaXSxKk11
LS8rARkcAYqaskBfRjWYRd4LnRluC16uZWUNwclKJWSk3RN/+a8OOlbGEMNvpXTZ
7xaMoCNylJDOM72EXi1Nw9Zkyup7S3anIOslmOWkboDgkMGyaPGhMGFtvDe1d84U
xTsBVUHfAgMBAAECggEAArENNkeum0tEiCEazPrImrFMu1/GYW3tPiVhgNbPndHO
ZWIXTun2IXzmFgfWOVBsD4f66rft3xHTjOFnpyfjjSTb9T0gTobeEAOKabKuYyxI
xPt0KWKp2JINeuB9/Np7Z/F11yZGJvud0PZU76sV+XMvy3oYhJxBDHFVivnVIeQY
3hXS+bwGq+VzM3fOURegliynNGjA+bWzPRbWnCI0shFmsVMlT20RaFbF7s85MYPG
iMFvk2kZfS8D8f5isM/Orxo1tYpm74pQcy94FDbLssxGimoodHEqhv4jdqzTnYcL
M4rvw4XrDaKv31K5mwVHNuV8usI1LRPIAG9w3kksuQKBgQDXoQMQcGbZMzhtieZv
YoTriWI95k6LdT4lX/BwBCyu2cN9WFOWcHLowW1qh52i5PPlvR9x8ql0rJ+XbhV7
l/T3GAqDAGBodw4EPGzeq3x0VYL4DdCU90rnNsCSo6/TXMv4fi7ya1LwKD2C+EAe
Vdg9tWlUuOuCiho37rxIzQw3RwKBgQDFepUXDkmi5AgOeNY8+7ecErhn7w79Zj65
781qTtM/0+a5cMG5XWn4nVmIQXSo7gCmE3AdJU/gMb0M0cvk3Sf2oCeqT/tQe/ia
nkCdlV8Wpk7zOpsxlEm3RB0awxZvBbdw+6Z2JHGDK96Np/WmMvPcEjtATjy/ewlS
BdKPDn8cqQKBgA9ENxNS4fU+yx/2Q3pfX0nN0EbRp334Lw42XK+RnBhFErItLr3X
+ErCZxzDvUVrMFlzqmZG5/h6wFHYWW0GtTFJYnUj8a9zvmpOXObm/Ui/RSaK09m4
KHV2SuwW6rvsNgTB6lD/iD+4maJMMT30lfrIfUyiSwpS/Mg4/tuoqNTBAoGAFftK
IzHc8nvNhcbfmhQu4PmYe0E5+uzpqIrP47h4fU9aDGRHvBlw1VK2h5s5oCA2BEZ/
oU7o8Dy5HXcw6f3QF/zFzYhvograpmNdL+1Tk1LZ0OtCISeveO3lC3iRw7PwMmxg
oB/4XrCAamY6ytA7ItEItWTAEFRiujWZtYDYl1kCgYEAlXxl3TwRsLdNGEh34gvZ
dAw13uV90rE8QsAeKBDwtow+b0A8Xpkbyhc+TiDQqEqdwmKjSPNcrj94E+o3kkFP
OS7QUiPai5XzRg6SeWy+kwSdJM5/B5WRBA1e8xBwXId5Q6IrEfNoNqV98dW/JHva
1+CJB4T6zWmnUSIGLtSfN9g=
-----END PRIVATE KEY-----
"""


class LicenseInputError(ValueError):
    """A serial number or date the generator can not make a licence for."""


def normalize_sn(sn):
    """The PDU's serial number is its MAC address in capitals: accept it
    written as a MAC too."""
    sn = re.sub(r"[:\-\s]", "", sn or "").upper()
    if not re.fullmatch(r"[A-Z0-9]{1,32}", sn):
        raise LicenseInputError("The serial number must be letters and digits, "
                                "for example F8DC7A9A930C")
    return sn


def parse_date(text):
    """A DD/MM/YYYY expiry date in the future, as a UTC datetime."""
    try:
        date = datetime.strptime(text.strip(), "%d/%m/%Y").replace(tzinfo=timezone.utc)
    except ValueError:
        raise LicenseInputError("The date must be written DD/MM/YYYY, for example 13/05/2030")
    if date.timestamp() <= time.time():
        raise LicenseInputError("The expiry date must be in the future")
    return date


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Network Engineering licenses generator.")
    validity = parser.add_mutually_exclusive_group(required=True)
    validity.add_argument("--date", "-d",
                          help="License expiration date DD/MM/YYYY")
    validity.add_argument("--never-expires", action="store_true",
                          help="Make a license that never expires")
    parser.add_argument("--type", "-t", default="A1", type=str.upper,
                        choices=LICENSE_TYPES, help="License type [A1, A2, B1, B2]")
    parser.add_argument("--sn", "-s", required=True,
                        help="Serial number of the target PDU (touchscreen Info screen, or web Settings > PDU information)")
    parser.add_argument("--output", "-o", default="ttfile.bin",
                        help="USB package path (name it ttfile.bin on the pendrive), "
                             "or a .lic path for the license file only")
    parser.add_argument("--wifi", action="store_true",
                        help="License Wi-Fi for the whole PDU")
    parser.add_argument("--key", "-k",
                        help="Private key PEM file (default: the built-in update key)")
    args = parser.parse_args(argv)
    try:
        args.sn = normalize_sn(args.sn)
        args.date = None if args.never_expires else parse_date(args.date)
    except LicenseInputError as exc:
        parser.error(str(exc))
    return args


def load_key(path):
    pem = open(path, "rb").read() if path else PRIVATE_KEY.encode()
    return serialization.load_pem_private_key(pem, password=None, backend=default_backend())


def sign(key, data):
    return key.sign(data, padding.PKCS1v15(), hashes.SHA256())


def make_license(key, sn, expires, license_type, wifi):
    """The licence file's content: one line, see ttne/license.py."""
    license_text = f"{sn},{expires},{license_type},{1 if wifi else 0}"
    data = {"license": license_text, "signature": sign(key, license_text.encode())}
    return base64.b64encode(pickle.dumps(data)).decode("ascii")


def install_script(license_line):
    """Run by usb_autorun.sh on the PDU. The API checks the licence is for
    this PDU and not expired, and saves it."""
    return f"""#!/bin/bash
LICENSE='{license_line}'
CODE=$(curl -s -m 20 -o /tmp/license_rsp -w '%{{http_code}}' -X PUT \\
    -H 'Content-Type: application/json' -d "{{\\"license\\": \\"$LICENSE\\"}}" \\
    {API_URL})
if [ "$CODE" = "200" ]; then
    echo "License installed: $(cat /tmp/license_rsp)"
    rm -f /tmp/license_rsp
    exit 0
fi
if [ "$CODE" = "000" ]; then
    # API not running: it checks the licence when it starts
    echo "$LICENSE" > {LICENSE_FILE}.tmp && sync && mv {LICENSE_FILE}.tmp {LICENSE_FILE} && sync
    echo "License saved"
    exit 0
fi
echo "License refused (HTTP $CODE): $(cat /tmp/license_rsp)"
rm -f /tmp/license_rsp
exit 1
"""


def _cpio_entry(name, data, mtime):
    """One entry of a cpio archive in the "crc" format (070702), as
    build_autorun.sh makes with cpio -H crc."""
    name_bytes = name.encode() + b"\0"
    header = "070702" + "".join("%08X" % v for v in (
        0, 0o100644 if data is not None else 0, 0, 0, 1 if data is not None else 0,
        mtime, len(data or b""), 0, 0, 0, 0, len(name_bytes),
        sum(data or b"") & 0xFFFFFFFF))
    entry = header.encode() + name_bytes
    entry += b"\0" * (-len(entry) % 4)
    if data:
        entry += data + b"\0" * (-len(data) % 4)
    return entry


def make_usb_package(key, script):
    """The ttfile.bin usb_autorun.sh runs: a cpio of data.tar.gz (holding
    script.sh) and its signature."""
    mtime = int(time.time())
    tar_buffer = io.BytesIO()
    with gzip.GzipFile(fileobj=tar_buffer, mode="wb", mtime=mtime) as gz:
        with tarfile.open(fileobj=gz, mode="w", format=tarfile.GNU_FORMAT) as tar:
            info = tarfile.TarInfo("script.sh")
            info.size = len(script)
            info.mode = 0o755
            info.mtime = mtime
            tar.addfile(info, io.BytesIO(script))
    data = tar_buffer.getvalue()
    return (_cpio_entry("data.tar.gz", data, mtime)
            + _cpio_entry("sign", sign(key, data), mtime)
            + _cpio_entry("TRAILER!!!", None, 0))


def describe(sn, license_type, wifi, date):
    validity = ("never expires" if date is None
                else f"valid until {date.strftime('%d/%m/%Y')}")
    return (f"License {license_type} for SN {sn}, Wi-Fi "
            f"{'enabled' if wifi else 'disabled'}, {validity}")


def license_file_name(sn, license_type, wifi):
    """The licence file's name, type first: A2_<SN>.lic, B2-WIFI_<SN>.lic,
    and WIFI_<SN>.lic for Wi-Fi on a PDU without a licence (A1)."""
    if wifi:
        name = "WIFI" if license_type == "A1" else f"{license_type}-WIFI"
    else:
        name = license_type
    return f"{name}_{sn}.lic"


def generate(sn, license_type, wifi, date, output, key_path=None, usb_package=None):
    """Write the licence for one PDU. date is a UTC datetime, or None for a
    licence that never expires. output is the USB package path, or a .lic
    path for the licence file only; usb_package also writes the USB package
    there when output is a .lic. Returns (licence file, USB package or
    None)."""
    key = load_key(key_path)
    expires = NEVER_EXPIRES if date is None else int(date.timestamp())
    license_line = make_license(key, sn, expires, license_type, wifi)

    output = os.path.expanduser(output)
    directory = os.path.dirname(output) or "."
    os.makedirs(directory, exist_ok=True)
    package_path = None
    if output.lower().endswith(".lic"):
        license_path = output
        if usb_package:
            package_path = os.path.expanduser(usb_package)
    else:
        license_path = os.path.join(directory, license_file_name(sn, license_type, wifi))
        package_path = output
    if package_path:
        os.makedirs(os.path.dirname(package_path) or ".", exist_ok=True)
        with open(package_path, "wb") as f:
            f.write(make_usb_package(key, install_script(license_line).encode()))
    with open(license_path, "w") as f:
        f.write(license_line + "\n")
    return license_path, package_path


def main(argv=None):
    args = parse_args(argv)
    license_path, package_path = generate(args.sn, args.type, args.wifi, args.date,
                                          args.output, args.key)
    print(describe(args.sn, args.type, args.wifi, args.date))
    if package_path:
        print(f"  USB package:  {package_path}")
    print(f"  License file: {license_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
