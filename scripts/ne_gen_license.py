#!/usr/bin/env python3
"""Network Engineering PDU licence generator.

    python3 ne_gen_license.py --date 13/05/2030 --type B1 --sn F8DC7A9A930C -o ~/ne_licenses/ttfile.bin

makes two files that install the same licence:

  ttfile.bin                    USB package: copy it to the root of a pendrive
                                and plug it into the PDU (or Settings >
                                Update > Update from USB on the touchscreen).
  license_<SN>_<TYPE>.lic       licence file: upload it on the web UI
                                (Settings > License) or copy it to a pendrive
                                and use Settings > Update > Add License on
                                the touchscreen.

An output name ending in .lic makes the licence file only.

Licence types: A1 input readings and Bluetooth sensors (default), A2 adds
outlet current readings, B1 adds outlet on/off control, B2 adds both.
The licence is valid until the start (00:00 UTC) of the expiry date.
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


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Network Engineering licenses generator.")
    parser.add_argument("--date", "-d", required=True,
                        type=lambda d: datetime.strptime(d, "%d/%m/%Y"),
                        help="License expiration date DD/MM/YYYY")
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
    # The PDU's serial number is its MAC address in capitals: accept it
    # written as a MAC too.
    args.sn = re.sub(r"[:\-\s]", "", args.sn).upper()
    if not re.fullmatch(r"[A-Z0-9]{1,32}", args.sn):
        parser.error("--sn must be letters and digits, for example F8DC7A9A930C")
    if args.date.replace(tzinfo=timezone.utc).timestamp() <= time.time():
        parser.error("--date must be in the future")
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


def main(argv=None):
    args = parse_args(argv)
    key = load_key(args.key)
    expires = int(args.date.replace(tzinfo=timezone.utc).timestamp())
    license_line = make_license(key, args.sn, expires, args.type, args.wifi)

    output = os.path.expanduser(args.output)
    directory = os.path.dirname(output) or "."
    os.makedirs(directory, exist_ok=True)
    if output.lower().endswith(".lic"):
        license_path = output
    else:
        license_path = os.path.join(directory, f"license_{args.sn}_{args.type}.lic")
        with open(output, "wb") as f:
            f.write(make_usb_package(key, install_script(license_line).encode()))
    with open(license_path, "w") as f:
        f.write(license_line + "\n")

    print(f"License {args.type} for SN {args.sn}, Wi-Fi "
          f"{'enabled' if args.wifi else 'disabled'}, valid until "
          f"{args.date.strftime('%d/%m/%Y')}")
    if license_path != output:
        print(f"  USB package:  {output}")
    print(f"  License file: {license_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
