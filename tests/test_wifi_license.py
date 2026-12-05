import sys
from unittest.mock import MagicMock

# The Yocto image supplies ttgateway (imported by the settings functions,
# which the network routes ask about the Wi-Fi licence).
sys.modules.setdefault("ttgateway", MagicMock())
sys.modules.setdefault("ttgateway.commands", MagicMock())
sys.modules.setdefault("ttgateway.config", MagicMock())

import json
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import Response

from ttne.app.network import functions, models, routers
from ttne.app.settings import functions as settings_functions
from ttne.network_config import NetworkConfig
from ttne.network_type import NetworkType


def _wifi_only():
    return models.BaseNetworkConfig(
        type=NetworkType.WIFI_DHCP, dhcp=True, nw_mode=NetworkConfig.NW_WIFI_ONLY,
        params=models.NetworkConfigParams(ssid="Office", password="secret-1"))


class WifiLicenseApiTest(unittest.IsolatedAsyncioTestCase):
    async def test_wifi_modes_are_refused_without_the_licence(self):
        with patch.object(routers.settings_functions, "wifi_licensed",
                          AsyncMock(return_value=False)), \
                patch.object(functions, "save_network_ui_config") as save, \
                patch.object(routers.utils, "schedule_in") as schedule:
            response = Response()
            result = await routers.put_interfaces(_wifi_only(), response)
        self.assertEqual(403, response.status_code)
        self.assertEqual("wifi_license", result["code"])
        save.assert_not_called()
        schedule.assert_not_called()

    async def test_lan_is_allowed_without_the_licence(self):
        lan = models.BaseNetworkConfig(
            type=NetworkType.ETH_DHCP, dhcp=True, nw_mode=NetworkConfig.NW_SINGLE_LAN,
            params=models.NetworkConfigParams())
        with patch.object(routers.settings_functions, "wifi_licensed",
                          AsyncMock(return_value=False)), \
                patch.object(functions, "save_network_ui_config"), \
                patch.object(routers.utils, "schedule_in") as schedule:
            response = Response()
            await routers.put_interfaces(lan, response)
        self.assertEqual(202, response.status_code)
        schedule.assert_called_once()


class WifiRadioTest(unittest.IsolatedAsyncioTestCase):
    async def test_radio_is_switched_only_when_it_differs(self):
        shell = AsyncMock(return_value=(0, "enabled\n"))
        with patch.object(functions.utils, "exec_command", shell):
            await functions.set_wifi_radio(True)
        shell.assert_called_once_with("nmcli", "radio", "wifi")

        shell = AsyncMock(return_value=(0, "enabled\n"))
        with patch.object(functions.utils, "exec_command", shell):
            await functions.set_wifi_radio(False)
        shell.assert_called_with("nmcli", "radio", "wifi", "off")


class LeaveWifiModesTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.ui_file = os.path.join(self.directory.name, "network_ui_config.json")
        self.paths = patch.object(functions, "NETWORK_UI_CONFIG_FILE", self.ui_file)
        self.paths.start()

    def tearDown(self):
        self.paths.stop()
        self.directory.cleanup()

    def _saved(self, **values):
        with open(self.ui_file, "w") as f:
            json.dump(values, f)

    async def _leave(self):
        apply = AsyncMock()
        with patch.object(functions, "set_network_config", apply):
            changed = await functions.leave_wifi_modes()
        return changed, apply

    async def test_lan_modes_are_left_alone(self):
        self._saved(nw_mode=NetworkConfig.NW_DUAL_LAN, type=3, dhcp=False)
        changed, apply = await self._leave()
        self.assertFalse(changed)
        apply.assert_not_called()

    async def test_wifi_only_becomes_single_lan_with_dhcp(self):
        self._saved(nw_mode=NetworkConfig.NW_WIFI_ONLY, type=5, dhcp=False,
                    ip="192.168.1.150", subnet_mask="255.255.255.0", ssid="Office")
        changed, apply = await self._leave()
        self.assertTrue(changed)
        config = apply.call_args.args[0]
        self.assertEqual(NetworkConfig.NW_SINGLE_LAN, config.nw_mode)
        self.assertEqual(NetworkType.ETH_DHCP, config.type)
        self.assertTrue(config.dhcp)
        self.assertEqual("Office", config.params.ssid)

    async def test_lan_wifi_keeps_its_static_lan_settings(self):
        self._saved(nw_mode=NetworkConfig.NW_LAN_WIFI, type=3, dhcp=False,
                    ip="192.168.1.100", subnet_mask="255.255.255.0",
                    gateway_ip="192.168.1.1", dns="8.8.8.8", eth_interface="eth1",
                    wifi_ip="192.168.1.150", ssid="Office")
        changed, apply = await self._leave()
        self.assertTrue(changed)
        config = apply.call_args.args[0]
        self.assertEqual(NetworkConfig.NW_SINGLE_LAN, config.nw_mode)
        self.assertEqual(NetworkType.ETH_STATIC, config.type)
        self.assertEqual("192.168.1.100", config.params.ip)
        self.assertEqual("eth1", config.eth_interface)


class EnforceWifiLicenseTest(unittest.IsolatedAsyncioTestCase):
    async def _enforce(self, licensed):
        radio, leave = AsyncMock(), AsyncMock()
        with patch.object(settings_functions, "wifi_licensed",
                          AsyncMock(return_value=licensed)), \
                patch.object(settings_functions.nw_functions, "set_wifi_radio", radio), \
                patch.object(settings_functions.nw_functions, "leave_wifi_modes", leave):
            await settings_functions.enforce_wifi_license()
        return radio, leave

    async def test_licensed_turns_the_radio_on(self):
        radio, leave = await self._enforce(True)
        radio.assert_called_once_with(True)
        leave.assert_not_called()

    async def test_unlicensed_turns_it_off_and_leaves_wifi_modes(self):
        radio, leave = await self._enforce(False)
        radio.assert_called_once_with(False)
        leave.assert_called_once()


if __name__ == "__main__":
    unittest.main()
