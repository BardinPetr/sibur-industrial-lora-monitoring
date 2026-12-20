"""Профиль СИ-23 и прикладной кодек пульта."""
import os

from chirpstack_api import api, common

from .config import ROOT

CODEC_FILE = ROOT / "configuration" / "codecs" / "si-23-485.js"
PROFILE_NAME = "si-23-485-ru864"
APP_NAME = os.getenv("CHIRPSTACK_APPLICATION", "sibur-sim")


def si23_profile(tenant_id: str, class_c: bool = True, name: str = PROFILE_NAME) -> api.DeviceProfile:
    """Профиль СИ-23-485: RU864, LoRaWAN 1.0.2 rev B, OTAA, JS-кодек кадра Вега.

    class_c=True — по нашим заметкам СИ-23-485 работает в классе C (downlink уходит сразу, без ожидания
    uplink'а). ПРОВЕРИТЬ на железе; если устройство окажется классом A, команды будут ждать его uplink'а.
    class_c_timeout — сколько секунд ChirpStack ждёт ack на confirmed-downlink в классе C.
    """
    return api.DeviceProfile(
        tenant_id=tenant_id, name=name, region=common.Region.RU864,
        mac_version=common.MacVersion.LORAWAN_1_0_2, reg_params_revision=common.RegParamsRevision.B,
        supports_otaa=True, supports_class_c=class_c, class_c_timeout=10,
        adr_algorithm_id="default", uplink_interval=300, device_status_req_interval=1,
        payload_codec_runtime=api.CodecRuntime.JS, payload_codec_script=CODEC_FILE.read_text())
