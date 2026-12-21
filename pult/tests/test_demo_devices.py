"""Gateway replacement must preserve the test pair without exporting other devices."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi import HTTPException

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    from pult.backend import demo_devices as demo, gateway_download
    from pult.backend.simulator_map import LEGACY_RADIOS, room_radios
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
            )) for eui, name in LEGACY_RADIOS.items()
        }
        self.client.get_device.side_effect = self.devices.get
        self.client.get_keys.side_effect = lambda eui: SimpleNamespace(nwk_key="test-" + eui)
        plan = {eui: [{"setting": 16}] for eui in LEGACY_RADIOS}
        self.bind_room = self.enterContext(patch.object(demo, "bind_room", return_value=("CR110", plan)))

    def test_simulator_without_selected_room_has_no_side_effects(self):
        for room_id in (None, 0, -1):
            body = gateway_download.Download(arch="amd64", simulator=True, room_id=room_id)
            with self.subTest(room_id=room_id), patch.object(gateway_download, "options", return_value={"local": True}), \
                    patch.object(gateway_download, "credentials") as issue:
                with self.assertRaises(HTTPException) as error:
                    gateway_download.download(self.client, "0102030405060708", body)
                self.assertEqual(error.exception.status_code, 400)
                issue.assert_not_called()
        self.assertFalse(self.client.mock_calls)
        self.bind_room.assert_not_called()

    def test_station_cannot_receive_a_room(self):
        body = gateway_download.Download(arch="amd64", room_id=45)
        with self.assertRaises(HTTPException) as error:
            gateway_download.download(self.client, "0102030405060708", body)
        self.assertEqual(error.exception.status_code, 400)
        self.assertFalse(self.client.mock_calls)
        self.bind_room.assert_not_called()

    def test_existing_pair_survives_replacement_of_first_gateway(self):
        for tags in ({"simulator_gateway": "0102030405060708"}, {"sibur_simulator": "si23"}):
            with self.subTest(tags=tags):
                for state in self.devices.values():
                    state.device.tags = tags
                devices, room = demo.prepare(self.client, "tenant", 45, LEGACY_RADIOS)
                self.assertEqual(room, "CR110")
                self.bind_room.assert_called_with(45, LEGACY_RADIOS)
                self.assertEqual([d["app_key"] for d in devices], ["test-" + e for e in LEGACY_RADIOS])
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
                    demo.prepare(self.client, "tenant", 45, LEGACY_RADIOS)
                self.assertEqual(error.exception.status_code, 409)
        self.bind_room.assert_not_called()
        self.client.get_keys.assert_not_called()
        self.client.ensure_device.assert_not_called()
        self.client.set_otaa_keys.assert_not_called()

    def test_new_rooms_use_distinct_single_devices(self):
        self.client.find_device_profile.return_value = None
        self.client.ensure_device_profile.return_value = "profile"
        self.assertEqual(room_radios(45, list(LEGACY_RADIOS)), LEGACY_RADIOS)
        self.assertNotEqual(room_radios(45, None), room_radios(46, None))
        radios = room_radios(45, None)
        eui, = radios
        self.bind_room.return_value = ("CR110", {eui: [{"setting": 16}]})
        devices, _ = demo.prepare(self.client, "tenant", 45, radios)
        self.assertEqual([d["dev_eui"] for d in devices], [eui])
        self.client.ensure_device.assert_called_once_with(
            eui, "app", "profile", name=radios[eui], tags={"sibur_simulator": "si23"}, create_only=True)
        self.client.set_otaa_keys.assert_called_once_with(eui, devices[0]["app_key"], create_only=True)

    def test_concurrent_manual_registration_never_uses_update(self):
        client = ChirpStackAPI.__new__(ChirpStackAPI)
        client.devices = Mock()
        client._call = Mock()
        eui = next(iter(LEGACY_RADIOS))
        client.ensure_device(eui, "app", "profile", create_only=True)
        client.set_otaa_keys(eui, "0" * 32, create_only=True)
        self.assertEqual([call.args[0] for call in client._call.call_args_list],
                         [client.devices.Create, client.devices.CreateKeys])
