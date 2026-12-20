"""Gateway replacement must preserve the test pair without exporting other devices."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi import HTTPException

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    from pult.backend import demo_devices as demo
    from sibur_chirpstack import ChirpStackAPI


class DemoDevicesTest(unittest.TestCase):
    def setUp(self):
        self.client = Mock(spec=ChirpStackAPI)
        self.client.find_application.return_value = "app"
        self.client.find_device_profile.return_value = "profile"
        self.devices = {
            eui: SimpleNamespace(device=SimpleNamespace(
                name=name, application_id="app", device_profile_id="profile",
                tags={"simulator_gateway": "0102030405060708"},
            )) for eui, name in demo.DEVICES.items()
        }
        self.client.get_device.side_effect = self.devices.get
        self.client.get_keys.side_effect = lambda eui: SimpleNamespace(nwk_key="test-" + eui)
        self.ensure_map = self.enterContext(patch.object(demo, "ensure_map", return_value="SIM_CR110"))

    def test_existing_pair_survives_replacement_of_first_gateway(self):
        for tags in ({"simulator_gateway": "0102030405060708"}, {"sibur_simulator": "si23"}):
            with self.subTest(tags=tags):
                for state in self.devices.values():
                    state.device.tags = tags
                devices, room = demo.prepare(self.client, "tenant")
                self.assertEqual(room, "SIM_CR110")
                self.assertEqual([d["app_key"] for d in devices], ["test-" + e for e in demo.DEVICES])
        self.client.ensure_device.assert_not_called()
        self.client.set_otaa_keys.assert_not_called()
        self.client.ensure_device_profile.assert_not_called()

    def test_other_device_blocks_entire_export_before_keys_and_map(self):
        second = list(self.devices.values())[1].device
        for fields in ({"tags": {}}, {"tags": {"simulator_gateway": "invalid"}},
                       {"tags": {"site": "stand"}}, {"name": "real"},
                       {"application_id": "other"}, {"device_profile_id": "other"}):
            with self.subTest(fields=fields), patch.multiple(second, **fields):
                with self.assertRaises(HTTPException) as error:
                    demo.prepare(self.client, "tenant")
                self.assertEqual(error.exception.status_code, 409)
        self.ensure_map.assert_not_called()
        self.client.get_keys.assert_not_called()
        self.client.ensure_device.assert_not_called()
        self.client.set_otaa_keys.assert_not_called()

    def test_first_kit_creates_only_network_scoped_test_devices(self):
        self.devices.clear()
        self.client.find_device_profile.return_value = None
        self.client.ensure_device_profile.return_value = "profile"
        devices, _ = demo.prepare(self.client, "tenant")
        self.assertEqual([d["dev_eui"] for d in devices], list(demo.DEVICES))
        for device in devices:
            eui = device["dev_eui"]
            self.client.ensure_device.assert_any_call(
                eui, "app", "profile", name=demo.DEVICES[eui],
                tags={"sibur_simulator": "si23"}, create_only=True,
            )
            self.client.set_otaa_keys.assert_any_call(eui, device["app_key"], create_only=True)

    def test_concurrent_manual_registration_never_uses_update(self):
        client = ChirpStackAPI.__new__(ChirpStackAPI)
        client.devices = Mock()
        client._call = Mock()
        eui = next(iter(demo.DEVICES))
        client.ensure_device(eui, "app", "profile", create_only=True)
        client.set_otaa_keys(eui, "0" * 32, create_only=True)
        self.assertEqual([call.args[0] for call in client._call.call_args_list],
                         [client.devices.Create, client.devices.CreateKeys])
