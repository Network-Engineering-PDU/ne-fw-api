import sys
import unittest
from unittest.mock import MagicMock, patch


sys.modules.setdefault("ttgateway", MagicMock())
sys.modules.setdefault("ttgateway.commands", MagicMock())
sys.modules.setdefault("ttgateway.config", MagicMock())

from fastapi import HTTPException

from ttne.app.inputs import models, routers


def _pmb_with_switches(switches):
    pmb = MagicMock()
    pmb.get_switches.return_value = switches
    return pmb


class InputSwitchesTest(unittest.IsolatedAsyncioTestCase):
    async def test_returns_switches_when_pmb_reported_them(self):
        pmb = _pmb_with_switches({"branch": 1, "sys_type": 2, "curr_type": 0})
        with patch.object(routers, "PDU", MagicMock(get_pmb=MagicMock(return_value=pmb))):
            result = await routers.get_switches()

        self.assertEqual(
            result, models.InputSw(branch=1, sys_type=2, curr_type=0))

    async def test_unresponsive_pmb_returns_503_instead_of_crashing(self):
        pmb = _pmb_with_switches(
            {"branch": None, "sys_type": None, "curr_type": None})
        with patch.object(routers, "PDU", MagicMock(get_pmb=MagicMock(return_value=pmb))):
            with self.assertRaises(HTTPException) as ctx:
                await routers.get_switches()

        self.assertEqual(ctx.exception.status_code, 503)

    async def test_partially_read_switches_return_503(self):
        pmb = _pmb_with_switches({"branch": 1, "sys_type": None, "curr_type": 0})
        with patch.object(routers, "PDU", MagicMock(get_pmb=MagicMock(return_value=pmb))):
            with self.assertRaises(HTTPException) as ctx:
                await routers.get_switches()

        self.assertEqual(ctx.exception.status_code, 503)


if __name__ == "__main__":
    unittest.main()
