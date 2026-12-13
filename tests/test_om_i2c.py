"""CM-side OM fixes: I2C retries, byte-wise writes, fail-safe bootloader
flashing, no reflash loop, update pause switch."""
import os
import struct
import sys
import tempfile
import types
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

# smbus2 is only on the target; a stand-in lets ttne.i2c import here.
if "smbus2" not in sys.modules:
    fake = types.ModuleType("smbus2")

    class _Msg:
        def __init__(self, addr, data, read):
            self.addr, self.data, self.is_read = addr, list(data), read

        def __bytes__(self):
            return bytes(self.data)

        @staticmethod
        def write(addr, data):
            return _Msg(addr, data, False)

        @staticmethod
        def read(addr, length):
            return _Msg(addr, [0] * length, True)

    fake.i2c_msg = _Msg
    fake.SMBus = MagicMock
    sys.modules["smbus2"] = fake

from ttne import i2c as i2c_mod
from ttne import avr_bootloader as bl_mod
from ttne import om as om_mod
from ttne.i2c import I2C


class FakeBus:
    """Simulates OM apps and (at most) OM bootloaders on one bus."""

    def __init__(self):
        self.fail_reads = 0
        self.app_regs = {}       # addr -> {reg: value}
        self.bootloaders = 0     # how many OMs answer at 0x0F
        self.bl_status = bl_mod.STATUS_SUCCESS
        self.bl_status_readable = True
        self.bl_cmds = []
        self.byte_writes = []

    def i2c_rdwr(self, *msgs):
        if msgs[0].addr == bl_mod.I2C_ADDR:
            if self.bootloaders == 0:
                raise OSError(121, "NACK")
            if msgs[0].is_read:
                if not self.bl_status_readable:
                    raise OSError(110, "timeout")
                msgs[0].data = [self.bl_status]
            else:
                self.bl_cmds.append(bytes(msgs[0].data))
                if msgs[0].data[0] == bl_mod.END_CMD:
                    self.bootloaders = 0
            return
        if self.fail_reads:
            self.fail_reads -= 1
            raise OSError(121, "NACK")
        wr, rd = msgs
        regs = self.app_regs.get(wr.addr)
        if regs is None:
            raise OSError(121, "NACK")
        reg = wr.data[0]
        rd.data = [regs.get(reg + i, 0) for i in range(len(rd.data))]

    def write_byte_data(self, addr, reg, byte):
        if addr not in self.app_regs:
            raise OSError(121, "NACK")
        self.byte_writes.append((addr, reg, byte))
        self.app_regs[addr][reg] = byte


def make_i2c(bus):
    i2c = object.__new__(I2C)
    import asyncio
    i2c.lock = asyncio.Lock()
    i2c.i2c = bus
    return i2c


async def no_sleep(*_):
    return None


@patch("asyncio.sleep", no_sleep)
class I2CTest(unittest.IsolatedAsyncioTestCase):

    async def test_read_retries_then_succeeds(self):
        bus = FakeBus()
        bus.app_regs[0x10] = {0x06: 1, 0x07: 6, 0x08: 0}
        bus.fail_reads = 2
        self.assertEqual(await make_i2c(bus).read(0x10, 0x06, 3), [1, 6, 0])

    async def test_read_failure_returns_none_not_zeros(self):
        bus = FakeBus()
        self.assertIsNone(await make_i2c(bus).read(0x10, 0x13, 4))

    async def test_write_sends_one_byte_per_transaction(self):
        bus = FakeBus()
        bus.app_regs[0x10] = {}
        ok = await make_i2c(bus).write(0x10, 0x19, [1, 2, 3, 4])
        self.assertTrue(ok)
        self.assertEqual(bus.byte_writes, [(0x10, 0x19, 1), (0x10, 0x1A, 2),
                                           (0x10, 0x1B, 3), (0x10, 0x1C, 4)])


@patch("asyncio.sleep", no_sleep)
class BootloaderTest(unittest.IsolatedAsyncioTestCase):

    def _bl(self, bus, data):
        bl = bl_mod.AvrBootloader(make_i2c(bus))
        bl.hex_data = data
        addrs = sorted(data)
        bl.start_address, bl.end_address = addrs[0], addrs[-1]
        bl.size = bl.end_address - bl.start_address
        return bl

    async def test_flash_pads_with_ff_and_sends_last_block(self):
        bus = FakeBus()
        bus.bootloaders = 1
        # Last byte starts a new 8-byte block; the old loop dropped it.
        data = {0x2000: 0xAA, 0x2008: 0xBB}
        self.assertTrue(await self._bl(bus, data).flash())
        blocks = [c for c in bus.bl_cmds if c[0] == bl_mod.DATA_CMD]
        self.assertEqual(blocks[0], struct.pack("<BH8s", 2, 0x2000,
                                                b"\xAA" + b"\xFF" * 7))
        self.assertEqual(blocks[1][1:3], struct.pack("<H", 0x2008))
        self.assertEqual(bus.bl_cmds[-1], bytes([bl_mod.END_CMD]))

    async def test_flash_retries_whole_image_then_gives_up(self):
        bus = FakeBus()
        bus.bootloaders = 1
        bus.bl_status = bl_mod.STATUS_ERROR
        self.assertFalse(await self._bl(bus, {0x2000: 1}).flash())
        starts = [c for c in bus.bl_cmds if c[0] == bl_mod.START_CMD]
        self.assertEqual(len(starts), bl_mod.FLASH_ATTEMPTS)
        self.assertNotIn(bytes([bl_mod.END_CMD]), bus.bl_cmds)

    async def test_unreadable_status_continues_like_old_flasher(self):
        # Never abort with the app erased just because the status byte,
        # which no earlier flasher used, cannot be read.
        bus = FakeBus()
        bus.bootloaders = 1
        bus.bl_status_readable = False
        data = {0x2000: 1, 0x2008: 2, 0x2010: 3}
        bl = self._bl(bus, data)
        with patch.object(bl_mod, "STATUS_POLL_TIMEOUT", 0):
            self.assertTrue(await bl.flash())
        blocks = [c for c in bus.bl_cmds if c[0] == bl_mod.DATA_CMD]
        self.assertEqual(len(blocks), 3)
        self.assertEqual(bus.bl_cmds[-1], bytes([bl_mod.END_CMD]))

    async def test_flash_fails_without_bootloader(self):
        self.assertFalse(await self._bl(FakeBus(), {0x2000: 1}).flash())


class FakePmb:
    def __init__(self, sys_type):
        self.sys_type = sys_type

    def get_switches(self):
        return {"sys_type": self.sys_type}


class FakePdu:
    def __init__(self, sys_type=0b10):
        self.pmb = FakePmb(sys_type)

    def get_pmb(self):
        return self.pmb


@patch("asyncio.sleep", no_sleep)
class OmTest(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fw_dir = os.path.join(self.tmp.name, "fw-om")
        os.mkdir(self.fw_dir)
        with open(os.path.join(self.fw_dir, "fw-om_1.7.0.hex"), "w") as f:
            f.write(":02200000AABB79\n:00000001FF\n")
        rec = patch.object(om_mod, "OM_FW_RECORD",
                           os.path.join(self.tmp.name, "om_fw.json"))
        rec.start()
        self.addCleanup(rec.stop)
        self.disabled = os.path.join(self.tmp.name, "om_update_disabled")
        dis = patch.object(om_mod, "OM_UPDATE_DISABLED", self.disabled)
        dis.start()
        self.addCleanup(dis.stop)
        self.addCleanup(self.tmp.cleanup)

    def _om(self, bus, addr=0x10, idx=0, sys_type=0b10):
        om = om_mod.Om(FakePdu(sys_type), make_i2c(bus), addr, idx)
        om.FW_DIR = self.fw_dir
        return om

    def test_phase_follows_scan_order_as_before(self):
        # Scan index 1 at address 0x12: tri-phase line L2, as in 0.7.1.
        self.assertEqual(self._om(FakeBus(), addr=0x12, idx=1).vline_id, 1)
        self.assertEqual(self._om(FakeBus(), addr=0x12, idx=1,
                                  sys_type=0b01).vline_id, 1)
        self.assertEqual(self._om(FakeBus(), addr=0x12, idx=1,
                                  sys_type=0b00).vline_id, 0)
        # Beyond the 48-entry tables it no longer raises KeyError.
        self.assertEqual(self._om(FakeBus(), idx=49).vline_id, 1)

    async def test_metrics_keep_last_value_then_clear(self):
        bus = FakeBus()
        bus.app_regs[0x10] = {0x13: 0x01, 0x14: 0xF4, 0x15: 0, 0x16: 100,
                              0x20: 0, 0x21: 7}
        om = self._om(bus)
        await om.get_metrics()
        self.assertEqual(om.data["i"], 5.0)
        del bus.app_regs[0x10]
        for _ in range(om_mod.OM_MAX_READ_FAILS - 1):
            self.assertIsNone(await om.get_metrics())
            self.assertEqual(om.data["i"], 5.0)
        await om.get_metrics()
        self.assertEqual(om.data["i"], 0)

    async def test_flashes_once_then_stops_reflashing(self):
        bus = FakeBus()
        bus.app_regs[0x10] = {0x06: 1, 0x07: 5, 0x08: 0}
        om = self._om(bus)

        async def reset():
            bus.bootloaders = 1
            bus.app_regs[0x10].update({0x06: 1, 0x07: 6, 0x08: 0})
        om.reset = reset

        await om.update_fw()   # 1.5.0 -> hex really installs 1.6.0
        self.assertIn(bytes([bl_mod.END_CMD]), bus.bl_cmds)

        bus.bl_cmds.clear()
        await om.update_fw()   # still 1.6.0 < 1.7.0, but same hex
        self.assertEqual(bus.bl_cmds, [])

    async def test_does_not_flash_while_another_om_in_bootloader(self):
        bus = FakeBus()
        bus.app_regs[0x10] = {0x06: 1, 0x07: 5, 0x08: 0}
        bus.bootloaders = 1    # some other OM stuck at 0x0F
        om = self._om(bus)
        om.reset = AsyncMock()
        with patch.object(bl_mod.AvrBootloader, "wait_absent",
                          AsyncMock(return_value=False)):
            await om.update_fw()
        om.reset.assert_not_called()
        self.assertEqual(bus.bl_cmds, [])

    async def test_disable_file_stops_flashing(self):
        bus = FakeBus()
        bus.app_regs[0x10] = {0x06: 1, 0x07: 5, 0x08: 0}
        om = self._om(bus)
        om.reset = AsyncMock()
        open(self.disabled, "w").close()
        await om.update_fw()
        om.reset.assert_not_called()

    def test_reads_version_from_shipped_hex(self):
        shipped = os.path.join(os.path.dirname(__file__), "..", "..",
                               "fw-om-avr", "fw-om_1.7.0_om_boardv1.hex")
        if not os.path.exists(shipped):
            self.skipTest("fw-om-avr checkout not next to ne-fw-api")
        self.assertEqual(om_mod._hex_version(shipped), "1.6.0")

    async def test_never_downgrades_to_hex_version(self):
        banner = b"app: fw-om v1.6.0-dev.abc om_boardv1"
        rec = bytes([len(banner), 0x20, 0x00, 0x00]) + banner
        line = ":" + rec.hex().upper() + "%02X" % ((-sum(rec)) & 0xFF)
        with open(os.path.join(self.fw_dir, "fw-om_1.7.0.hex"), "w") as f:
            f.write(line + "\n:00000001FF\n")
        for ver, flashes in (((1, 6, 0), False), ((1, 6, 5), False),
                             ((1, 5, 0), True)):
            bus = FakeBus()
            bus.app_regs[0x10] = dict(zip((6, 7, 8), ver))
            om = self._om(bus)
            om.reset = AsyncMock()
            await om.update_fw()
            self.assertEqual(om.reset.called, flashes, ver)

    async def test_unreadable_version_skips_update(self):
        om = self._om(FakeBus())
        om.reset = AsyncMock()
        await om.update_fw()
        om.reset.assert_not_called()


if __name__ == "__main__":
    unittest.main()
