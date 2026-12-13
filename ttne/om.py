import os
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
from ttne.om_line import id_to_vline_tri, id_to_vline_bi

logger = logging.getLogger(__name__)

# The OM app answers at 0x10 + the ID set on its DIP switch (S5, 1-6).
OM_BASE_ADDR = 0x10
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
    def dip_id(self):
        """The ID set on this OM's DIP switch, from its I2C address."""
        return self.addr - OM_BASE_ADDR

    @property
    def vline_id(self):
        # The voltage line an output sits on follows its DIP ID (its
        # position in the PDU), not the order the scan found it in, so one
        # missing OM no longer shifts every later OM onto the wrong phase.
        sw = self.pdu.get_pmb().get_switches()
        sys_type = sw["sys_type"]
        if sys_type == 0b00: # Mono
            return 0
        elif sys_type == 0b01: # Bi
            return id_to_vline_bi.get(self.dip_id, self.dip_id % 2)
        elif sys_type == 0b10 or sys_type == 0b11: # Tri+N and Tri
            return id_to_vline_tri.get(self.dip_id, self.dip_id % 3)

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
        installs = record.get(hex_sha)

        if not config.OM_UPDATE_FORCE:
            if version.parse(om_ver) >= version.parse(OM_VERSION):
                return
            if installs == om_ver:
                # This OM already runs what the hex contains; flashing it
                # again would change nothing.
                logger.info(f"OM[{self.id}] already has {om_ver} from "
                            f"{os.path.basename(update_file)}; not reflashing")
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
        if not await bl.present():
            logger.error(f"OM[{self.id}] did not enter its bootloader")
            return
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
        # The OM latches the sync counter when register 0x13 (current) is
        # read, so 0x20/0x21 read alone return the previous snapshot. Read
        # it the way get_metrics does to get a current value.
        if await self.get_metrics() is None:
            return None
        return self.data["sync_count"]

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
