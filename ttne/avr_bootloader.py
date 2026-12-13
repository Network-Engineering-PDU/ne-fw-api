#!/usr/bin/env python3

import asyncio
import logging
import struct

from ttne.dfu_utils import hex_load

# Every OM's bootloader answers at this same address, so only one OM may be
# in its bootloader while we talk to it.
I2C_ADDR = 0x0F

START_CMD = 0x01
DATA_CMD = 0x02
END_CMD = 0x03

# Status byte returned by a plain read from the bootloader
# (avr-bootloader/src/main.c, i2c_status_t).
STATUS_INVALID = 0x00
STATUS_SUCCESS = 0x01
STATUS_ERROR = 0x02
STATUS_WORKING = 0xFF

# The bootloader polls the TWI from its main loop, so while it erases flash
# it does not answer. Give the erase time before asking for its status.
ERASE_WAIT = 1.0
STATUS_POLL_DELAY = 0.02
# Never poll longer than this: the bootloader's 4 s watchdog only restarts
# on a command, and if it expires mid-update the OM boots a half-written app.
STATUS_POLL_TIMEOUT = 1.0
# The bootloader leaves on its own 4 s after the last command (WDT).
BOOTLOADER_WINDOW = 4.0
# Whole-image attempts while the OM is still in its bootloader.
FLASH_ATTEMPTS = 3

logger = logging.getLogger(__name__)


class AvrBootloader:
    def __init__(self, i2c):
        self.i2c = i2c
        self.hex_data = None

    async def present(self):
        """True if some OM bootloader answers at 0x0F right now."""
        data = await self.i2c.read_data(I2C_ADDR, 1, retries=1)
        return data is not None

    async def wait_absent(self, timeout=BOOTLOADER_WINDOW + 2):
        """Wait until no OM sits in its bootloader, so the OM we reset next
        is the only one listening at 0x0F."""
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while loop.time() < end:
            if not await self.present():
                return True
            await asyncio.sleep(0.5)
        return False

    async def wait_status(self):
        """Poll the status of the last command until it is done.

        Returns the status byte, or None if it could not be read in time.
        """
        loop = asyncio.get_running_loop()
        end = loop.time() + STATUS_POLL_TIMEOUT
        while True:
            data = await self.i2c.read_data(I2C_ADDR, 1, retries=1)
            if data is not None and data[0] != STATUS_WORKING:
                return data[0]
            if loop.time() >= end:
                return None
            await asyncio.sleep(STATUS_POLL_DELAY)

    async def _check(self, what):
        """Check the result of the last command.

        Returns False only when the bootloader positively reports a failure.
        The status read was never used by earlier flashers, so if it cannot
        be read we stop asking and carry on as they did, rather than abort
        with the app already erased.
        """
        if self.blind:
            return True
        status = await self.wait_status()
        if status == STATUS_SUCCESS:
            return True
        if status is None:
            logger.warning(f"OM bootloader status unreadable after {what}; "
                           f"continuing without status checks")
            self.blind = True
            return True
        logger.error(f"OM bootloader reported status {status} after {what}")
        return False

    async def send_data(self, addr, data):
        data_tx = struct.pack("<BH8s", DATA_CMD, addr, bytearray(data))
        if not await self.i2c.write_data(I2C_ADDR, list(data_tx)):
            logger.error(f"OM bootloader did not accept block 0x{addr:04x}")
            return False
        return await self._check(f"block 0x{addr:04x}")

    async def load_hex(self, hex_file):
        with open(hex_file) as f:
            app_hex = f.read()

        hex_data = hex_load(app_hex)

        addrs = list(hex_data.keys())
        addrs.sort()
        self.start_address = addrs[0]
        self.end_address = addrs[-1]
        self.size = self.end_address - self.start_address
        self.hex_data = hex_data

        logger.debug(f"Update size: {self.size}")

    async def _flash_once(self):
        data_tx = struct.pack("<BH", START_CMD, self.size)
        if not await self.i2c.write_data(I2C_ADDR, list(data_tx)):
            logger.error("Bootloader not present in this OM")
            return False
        await asyncio.sleep(ERASE_WAIT)
        if not await self._check("erase"):
            return False

        logger.debug("Start sending data")

        start_address = 8 * (self.start_address // 8)

        # Include the last byte: end_address is the last address in the hex.
        for a in range(start_address, self.end_address + 1, 8):
            send_list = []
            send = False
            for b in range(8):
                addr = a + b
                if addr in self.hex_data:
                    send_list.append(self.hex_data[addr])
                    send = True
                else:
                    # 0xFF is erased flash, so gaps stay as they were.
                    send_list.append(0xFF)
            if send:
                if not await self.send_data(a, send_list):
                    return False
        return True

    async def flash(self):
        """Flash the loaded hex. The OM must already be in its bootloader.

        On a failure the whole image is sent again straight away, while the
        OM is still in its bootloader. Returns True when an attempt went
        through; the caller must still check the version the OM reports after
        it restarts, because the bootloader cannot read flash back.
        """
        if self.hex_data is None:
            logger.error("No hex data to flash")
            return False

        self.blind = False
        for attempt in range(1, FLASH_ATTEMPTS + 1):
            if await self._flash_once():
                # END makes the bootloader start the app; it sends no status.
                data_tx = struct.pack("<B", END_CMD)
                await self.i2c.write_data(I2C_ADDR, list(data_tx))
                return True
            logger.error(f"OM flash attempt {attempt}/{FLASH_ATTEMPTS} failed")
        return False
