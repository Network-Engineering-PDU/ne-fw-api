"""Validation and capability mapping for signed PDU licences.

A licence file holds one line: a base64 pickle of {"license": text,
"signature": bytes}, the text being "SN,expiry epoch,type[,wifi]" signed
with the update key (PKCS#1 v1.5, SHA-256). An expiry of 0 (NEVER_EXPIRES)
makes a licence that never expires. scripts/ne_gen_license.py makes it.
"""

import base64
import binascii
import io
import pickle

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding


VALID_LICENSE_TYPES = frozenset(("A1", "A2", "B1", "B2"))
# The number GET /settings/license returns for each type
LICENSE_IDS = {"A1": 1, "A2": 2, "B1": 3, "B2": 4}
MAX_LICENSE_BYTES = 4096
# The expiry epoch of a licence that never expires
NEVER_EXPIRES = 0


class LicenseError(ValueError):
    """A licence that can not be installed. reason is one of "invalid",
    "signature", "serial" and "expired", for the touchscreen and web UI."""

    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


def default_license_info():
    return {
        "type_id": "A1",
        "license_id": LICENSE_IDS["A1"],
        "expires": 0,
        "never_expires": False,
        "wifi_licensed": False,
        "outlet_switch_licensed": False,
        "outlet_metering_licensed": False,
    }


def parse_license_text(license_text):
    """Parse a verified payload, accepting legacy three-field licences."""
    if not isinstance(license_text, str):
        raise ValueError("License payload must be text")
    fields = license_text.split(",")
    if len(fields) not in (3, 4):
        raise ValueError("License payload has an invalid field count")

    serial_number, expiration_text, license_type = fields[:3]
    if not serial_number or license_type not in VALID_LICENSE_TYPES:
        raise ValueError("License payload contains invalid identity data")

    expiration = int(expiration_text)
    if expiration < 0:
        raise ValueError("License expiry can not be negative")
    wifi_licensed = False
    if len(fields) == 4:
        if fields[3] not in ("0", "1"):
            raise ValueError("Wi-Fi license flag must be 0 or 1")
        wifi_licensed = fields[3] == "1"

    return serial_number, expiration, license_type, wifi_licensed


def license_info(license_type, wifi_licensed, expires=0, never_expires=False):
    if license_type not in VALID_LICENSE_TYPES:
        raise ValueError("Unknown outlet license type")
    return {
        "type_id": license_type,
        "license_id": LICENSE_IDS[license_type],
        "expires": int(expires),
        "never_expires": bool(never_expires),
        "wifi_licensed": bool(wifi_licensed),
        "outlet_switch_licensed": license_type in ("B1", "B2"),
        "outlet_metering_licensed": license_type in ("A2", "B2"),
    }


class _PrimitiveLicenseUnpickler(pickle.Unpickler):
    """Decode the legacy container without permitting object construction."""

    def find_class(self, module, name):
        raise pickle.UnpicklingError(
            f"Global object {module}.{name} is forbidden in a license"
        )


def _decode_license_container(license_line):
    encoded = base64.b64decode(license_line.encode(), validate=True)
    return _PrimitiveLicenseUnpickler(io.BytesIO(encoded)).load()


def verify_license(license_line, public_key, serial_number, now):
    """The capabilities of a licence file's line, checked against the
    signing key, this PDU's serial number and the time. Raises LicenseError."""
    if not isinstance(license_line, str):
        raise LicenseError("invalid", "License must be text")
    license_line = license_line.strip()
    if not license_line or len(license_line) > MAX_LICENSE_BYTES:
        raise LicenseError("invalid", "Not a license file")
    try:
        license_data = _decode_license_container(license_line)
        if not isinstance(license_data, dict):
            raise ValueError("License container is not a mapping")
        license_text = license_data["license"]
        license_sign = license_data["signature"]
        if not isinstance(license_text, str) or not isinstance(license_sign, bytes):
            raise ValueError("License container has invalid fields")
    except (ValueError, TypeError, KeyError, EOFError, IndexError,
            binascii.Error, pickle.PickleError) as exc:
        raise LicenseError("invalid", "Not a license file") from exc

    try:
        public_key.verify(license_sign, license_text.encode(),
                          padding.PKCS1v15(), hashes.SHA256())
    except InvalidSignature as exc:
        raise LicenseError("signature", "License signature is not valid") from exc

    try:
        sn, epoch_exp, license_type, wifi_licensed = parse_license_text(license_text)
    except ValueError as exc:
        raise LicenseError("invalid", str(exc)) from exc
    if sn.upper() != (serial_number or "").upper():
        raise LicenseError("serial",
                           f"License is for serial number {sn}, not {serial_number}")
    never_expires = epoch_exp == NEVER_EXPIRES
    if not never_expires and epoch_exp < now:
        raise LicenseError("expired", "License has expired")
    return license_info(license_type, wifi_licensed, epoch_exp, never_expires)
