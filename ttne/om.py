import os
import re
import json
import time
import math
import hashlib
import struct
import logging
import asyncio
from packaging import version

from ttne.i2c import I2COpcodes
from ttne.config import config
from ttne.version import OM_VERSION
from ttne.avr_bootloader import AvrBootloader
from ttne.dfu_utils import hex_load
from ttne.om_line import id_to_vline_tri, id_to_vline_bi

logger = logging.getLogger(__name__)

# Consecutive failed metric reads before an OM's readings are cleared.
OM_MAX_READ_FAILS = 3
# Remembers which version each OM hex file really installs, keyed by the
# file's SHA-256. The shipped fw-om_1.7.0 hex reports 1.6.0-dev, so without
# this every OM was reflashed on every boot.
OM_FW_RECORD = os.path.join(config.TTNE_DIR, "om_fw_flashed.json")
# While this file exists the CM never flashes an OM ("touch" it to pause
# OM updates, delete it to allow them again).
OM_UPDATE_DISABLED = os.path.join(config.TTNE_DIR, "om_update_disabled")


def _file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


# The OM app embeds a banner such as
# "app: fw-om v1.6.0-dev.e7fbc39 om_boardv1" in its flash image.
_HEX_VERSION_RE = re.compile(rb"fw-om v(\d+)\.(\d+)\.(\d+)")


def _hex_version(path):
    """The version the OM hex really installs, or None if not found."""
    try:
        with open(path) as f:
            data = hex_load(f.read())
    except (OSError, ValueError):
        return None
    if not data:
        return None
    image = bytes(data.get(a, 0xFF) for a in range(min(data), max(data) + 1))
    m = _HEX_VERSION_RE.search(image)
    if m is None:
        return None
    return ".".join(g.decode() for g in m.groups())


def _load_fw_record():
    try:
        with open(OM_FW_RECORD) as f:
            record = json.load(f)
        return record if isinstance(record, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_fw_record(record):
    try:
        os.makedirs(os.path.dirname(OM_FW_RECORD), exist_ok=True)
        tmp = OM_FW_RECORD + ".tmp"
        with open(tmp, "w") as f:
            json.dump(record, f)
        os.replace(tmp, OM_FW_RECORD)
    except OSError:
        logger.exception("Could not save the OM firmware record")

class Om:
    devices = {}
    n = 0

    def __init__(self, pdu, i2c, addr, om_id):
        self.pdu = pdu
        self.i2c = i2c
        self.addr = addr
        self.id = om_id
        self.data = {}
        self.data["v"] = 0
        self.data["i"] = 0
        self.data["p"] = 0
        self.data["q"] = 0
        self.data["s"] = 0
        self.data["pf"] = 0
        self.data["ph"] = 0
        self.data["i_ph"] = 0
        self.data["f"] = 0
        self.data["e"] = 0
        self.data["sync_count"] = 0
        self.data["conn"] = 0
        self.data["fuse"] = 0
        self.last_time = 0
        self.read_fails = 0
        self.FW_DIR = "/opt/fw-om"
        self.OM_PHASE_CALIB = 60.0

    @property
    def vline_id(self):
        # The line follows the scan order, as in every release so far. How
        # DIP IDs are numbered across the two OM rows is not documented, so
        # mapping by DIP ID could move outputs to another phase.
        sw = self.pdu.get_pmb().get_switches()
        sys_type = sw["sys_type"]
        if sys_type == 0b00: # Mono
            return 0
        elif sys_type == 0b01: # Bi
            return id_to_vline_bi.get(self.id, self.id % 2)
        elif sys_type == 0b10 or sys_type == 0b11: # Tri+N and Tri
            return id_to_vline_tri.get(self.id, self.id % 3)

    def _find_update_file(self):
        try:
            names = sorted(os.listdir(self.FW_DIR))
        except OSError:
            return None
        for f in names:
            if f[-4:] == ".hex":
                return os.path.join(self.FW_DIR, f)
        return None

    async def update_fw(self):
        if os.path.exists(OM_UPDATE_DISABLED):
            logger.warning(f"OM[{self.id}] update skipped: "
                           f"{OM_UPDATE_DISABLED} exists")
            return
        om_ver = await self.get_fw_version()
        if om_ver is None:
            logger.error(f"OM[{self.id}] version unreadable; not updating")
            return
        logger.info(f"OM[{self.id}] version: {om_ver} (required: {OM_VERSION})")
        update_file = self._find_update_file()
        if update_file is None:
            logger.error(f"Update file not found")
            return
        hex_sha = _file_sha256(update_file)
        record = _load_fw_record()
        # What the hex really installs: its own banner first, else what an
        # earlier flash of this same file reported. The shipped
        # fw-om_1.7.0 hex contains 1.6.0, so trusting its name alone made
        # every OM reflash on every boot.
        installs = _hex_version(update_file) or record.get(hex_sha)

        if not config.OM_UPDATE_FORCE:
            if version.parse(om_ver) >= version.parse(OM_VERSION):
                return
            if installs is not None and \
                    version.parse(om_ver) >= version.parse(installs):
                # Flashing would change nothing, or downgrade this OM.
                logger.info(f"OM[{self.id}] has {om_ver}; "
                            f"{os.path.basename(update_file)} contains "
                            f"{installs}; not flashing")
                return

        logger.info(f"Updating OM[{self.id}]")
        bl = AvrBootloader(self.i2c)
        await bl.load_hex(update_file)

        # All OMs share the bootloader address 0x0F: make sure no other OM
        # is still in its bootloader before this one joins it there.
        if not await bl.wait_absent():
            logger.error("Another OM is stuck in its bootloader; "
                         "not updating")
            return
        await self.reset()
        await asyncio.sleep(1)
        # flash() stops before erasing anything if the bootloader does not
        # acknowledge the start command.
        ret = await bl.flash()
        await asyncio.sleep(2)
        new_om_ver = await self.get_fw_version()
        if ret and new_om_ver is not None:
            logger.info(f"OM[{self.id}] updated: {om_ver} -> {new_om_ver}")
            record[hex_sha] = new_om_ver
            _save_fw_record(record)
            if version.parse(new_om_ver) < version.parse(OM_VERSION):
                logger.warning(f"{os.path.basename(update_file)} installs "
                               f"{new_om_ver}, older than {OM_VERSION}")
        else:
            logger.error(f"OM[{self.id}] update FAILED")
        # Hardcode calibration value
        # await self.set_k(0.04)
        # await self.get_k()

    async def get_fw_version(self):
        om_ver = await self.i2c.read(self.addr,
                I2COpcodes.I2C_OP_FW_VER_MAJOR, 3)
        if om_ver is None:
            return None
        return ".".join(str(e) for e in om_ver)

    async def get_state(self):
        return await self.i2c.read_byte(self.addr, I2COpcodes.I2C_OP_STATE)

    async def get_connector(self):
        conn = await self.i2c.read_byte(self.addr, I2COpcodes.I2C_OP_CONN)
        self.data["conn"] = conn
        return conn

    async def get_fuse(self):
        fuse = await self.i2c.read_byte(self.addr, I2COpcodes.I2C_OP_FUSE)
        self.data["fuse"] = fuse
        return fuse

    async def get_relay(self):
        resp = await self.i2c.read_byte(self.addr,  I2COpcodes.I2C_OP_RELAY)
        return bool(resp)

    async def set_relay(self, status: bool):
        await self.i2c.write_byte(self.addr, I2COpcodes.I2C_OP_RELAY,
                1 if status else 0)

    async def reset(self):
        await self.i2c.write_byte(self.addr, I2COpcodes.I2C_OP_RESET, 1)

    async def get_current(self):
        resp = await self.i2c.read(self.addr, I2COpcodes.I2C_OP_CURRENT_MSB, 2)
        if resp is None:
            return None
        current, = struct.unpack('>H', bytearray(resp))
        return current / 100.0

    async def get_phase(self):
        resp = await self.i2c.read(self.addr, I2COpcodes.I2C_OP_PHASE_MSB, 2)
        if resp is None:
            return None
        phase, = struct.unpack('>H', bytearray(resp))
        return phase / 100.0

    async def get_sync_counter(self):
        # Note: the OM latches this counter when register 0x13 (current) is
        # read, so this returns the value from the last get_metrics().
        resp = await self.i2c.read(self.addr, I2COpcodes.I2C_OP_SYNC_C_MSB, 2)
        if resp is None:
            return None
        sync_counter, = struct.unpack('>H', bytearray(resp))
        return sync_counter

    async def get_metrics(self):
        resp = await self.i2c.read(self.addr, I2COpcodes.I2C_OP_CURRENT_MSB, 4)
        sync = None
        if resp is not None:
            sync = await self.i2c.read(self.addr,
                    I2COpcodes.I2C_OP_SYNC_C_MSB, 2)
        if resp is None or sync is None:
            # Keep the last good reading through a short glitch, but do not
            # keep reporting stale current from an OM that has gone away.
            self.read_fails += 1
            if self.read_fails == OM_MAX_READ_FAILS:
                logger.error(f"OM[{self.id}] at 0x{self.addr:02x} not "
                             f"answering; clearing its readings")
                self.data["i"] = 0
                self.data["i_ph"] = 0
            return None
        self.read_fails = 0
        current, phase = struct.unpack('>HH', bytearray(resp))
        sync_counter, = struct.unpack('>H', bytearray(sync))
        self.data["i"] = current / 100
        self.data["i_ph"] = phase / 100
        self.data["sync_count"] = sync_counter
        return sync

    def get_data(self):
        return self.data

    def om_calc(self, voltage, frequency, v_ph):
        current = self.data['i']
        phase = 0
        if current != 0:
            phase = v_ph - self.data['i_ph']
            phase += self.OM_PHASE_CALIB
            if phase > 180.0:
                phase -= 360.0
            elif phase < -180.0:
                phase += 360.0
        self.data['ph'] = phase
        self.data['v'] = voltage
        self.data['f'] = frequency
        self.data['p'] = voltage * current * math.cos(math.radians(phase))
        self.data['q'] = voltage * current * math.sin(math.radians(phase))
        self.data['s'] = voltage * current
        self.data['pf'] = math.cos(math.radians(phase))
        current_time = time.monotonic()
        energy = 0
        if self.last_time != 0:
            energy = self.data['p'] * ((current_time - self.last_time) / 3600)
        self.data['e'] += energy
        self.last_time = current_time
        logger.info(f"OM[{self.id}] {self.data['v']}V,{self.data['i']}A," \
                f"{self.data['f']}Hz,{self.data['ph']:.02f}deg," \
                f"{self.data['p']:.02f}W,{self.data['q']:.02f}VAr," \
                f"{self.data['s']:.02f}VA,{self.data['pf']:.02f}," \
                f"{self.data['e']:.02f}Wh")

    async def set_sync(self, enabled: bool):
        await self.i2c.write_byte(self.addr, I2COpcodes.I2C_OP_EN_MEASURE,
                1 if enabled else 0)
        await asyncio.sleep(0.5)

    async def set_k(self, k: float):
        calib_val = struct.pack('>f', k)
        # One byte per transaction (see I2C.write); the OM applies k when
        # the last byte (XLSB, 0x1C) arrives.
        ok = await self.i2c.write(self.addr, I2COpcodes.I2C_OP_CALIB_XMSB,
                list(calib_val))
        await asyncio.sleep(0.5)
        if ok:
            logger.debug(f"SET calibration constant (k = {k}) in addr {self.addr}")
        else:
            logger.error(f"Failed to set calibration constant in addr {self.addr}")
        return ok

    async def get_k(self) -> float:
        resp = await self.i2c.read(self.addr, I2COpcodes.I2C_OP_CALIB_XMSB, 4)
        if resp is None:
            return None
        k, = struct.unpack('>f', bytearray(resp))
        k = round(k, 4)
        logger.debug(f"GET calibration constant (k = {k}) in addr {self.addr}")
        return k
