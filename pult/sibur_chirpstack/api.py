"""Клиент gRPC API ChirpStack v4: шлюзы, профили, приложения, устройства, ключи, активация, очередь downlink.

Тонкая обёртка над официальными stub'ами (пакет chirpstack-api): прячет авторизацию, пагинацию
и коды ошибок gRPC, добавляет идемпотентные ensure_* для регистрации.

    from sibur_chirpstack import ChirpStackAPI
    with ChirpStackAPI.from_env() as cs:
        tenant = cs.default_tenant_id()
        app = cs.ensure_application(tenant, "sibur-sim")
        cs.ensure_device("0011223344556601", app, profile_id, name="si23-demo-a")
        cs.set_otaa_keys("0011223344556601", "00112233...")
        qid = cs.enqueue("0011223344556601", b"\\x01\\x03...", fport=2)

DevEUI / Gateway ID / ключи — hex-строки (как в веб-интерфейсе), полезная нагрузка — bytes.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterator, Optional

import grpc
from chirpstack_api import api, common
from google.protobuf.timestamp_pb2 import Timestamp

from .config import Settings

PAGE = 100


class ChirpStackError(RuntimeError):
    def __init__(self, method: str, err: grpc.RpcError):
        self.code = err.code()
        self.details = err.details()
        super().__init__(f"{method}: {self.code.name} {self.details}")


@dataclass
class DeviceState:
    """То, что нужно о устройстве в коде: сам объект + когда был в сети и какой класс включён."""
    device: api.Device
    last_seen_at: Optional[float]   # unix-время последнего uplink'а, None — ни разу не был в сети
    class_enabled: str              # CLASS_A / CLASS_B / CLASS_C
    activated: bool                 # есть ли сессия (прошёл join или ABP-активацию)
    dev_addr: Optional[str]


def _ts(t: Timestamp) -> Optional[float]:
    return t.seconds + t.nanos / 1e9 if t.seconds or t.nanos else None


class ChirpStackAPI:
    def __init__(self, target: str = "localhost:8080", token: str = "", tls: bool = False, timeout: float = 10):
        if not token:
            raise ValueError("нужен API-ключ ChirpStack (CHIRPSTACK_TOKEN или research/api_token.txt)")
        self.channel = (grpc.secure_channel(target, grpc.ssl_channel_credentials()) if tls
                        else grpc.insecure_channel(target))
        self.md = [("authorization", f"Bearer {token}")]
        self.timeout = timeout
        self.tenants = api.TenantServiceStub(self.channel)
        self.gateways = api.GatewayServiceStub(self.channel)
        self.profiles = api.DeviceProfileServiceStub(self.channel)
        self.apps = api.ApplicationServiceStub(self.channel)
        self.devices = api.DeviceServiceStub(self.channel)

    @classmethod
    def from_env(cls, settings: Settings | None = None) -> "ChirpStackAPI":
        s = settings or Settings()
        return cls(s.api, s.token, s.api_tls)

    def close(self):
        self.channel.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    # ---------- служебное ----------
    def _call(self, method, req):
        try:
            return method(req, metadata=self.md, timeout=self.timeout)
        except grpc.RpcError as e:
            raise ChirpStackError(method._method.decode() if hasattr(method, "_method") else str(method), e) from None

    def _get(self, method, req):
        """Как _call, но NOT_FOUND -> None."""
        try:
            return self._call(method, req)
        except ChirpStackError as e:
            if e.code == grpc.StatusCode.NOT_FOUND:
                return None
            raise

    def _pages(self, method, req) -> Iterator:
        req.limit, req.offset = PAGE, 0
        while True:
            resp = self._call(method, req)
            yield from resp.result
            req.offset += PAGE
            if req.offset >= resp.total_count:
                return

    @staticmethod
    def _by_name(items, name) -> Optional[str]:
        return next((x.id for x in items if x.name == name), None)

    # ---------- тенанты ----------
    def default_tenant_id(self) -> str:
        """Первый тенант. На стенде он один ("ChirpStack"); ключ тенанта видит только свой."""
        resp = self._call(self.tenants.List, api.ListTenantsRequest(limit=1))
        if not resp.result:
            raise RuntimeError("тенантов нет или у ключа нет прав их видеть (нужен admin-ключ)")
        return resp.result[0].id

    # ---------- шлюзы (БС) ----------
    def get_gateway(self, gateway_id: str) -> Optional[api.GetGatewayResponse]:
        return self._get(self.gateways.Get, api.GetGatewayRequest(gateway_id=gateway_id))

    def list_gateways(self, tenant_id: str | None = None) -> list:
        return list(self._pages(self.gateways.List, api.ListGatewaysRequest(tenant_id=tenant_id or "")))

    def ensure_gateway(self, gateway_id: str, tenant_id: str, name: str | None = None,
                       stats_interval: int = 30, tags: dict | None = None) -> bool:
        """Создаёт БС, если её нет. True — создана сейчас."""
        if self.get_gateway(gateway_id):
            return False
        gw = api.Gateway(gateway_id=gateway_id, name=name or f"bs-{gateway_id}", tenant_id=tenant_id,
                         stats_interval=stats_interval, tags=tags or {})
        self._call(self.gateways.Create, api.CreateGatewayRequest(gateway=gw))
        return True

    def delete_gateway(self, gateway_id: str):
        self._call(self.gateways.Delete, api.DeleteGatewayRequest(gateway_id=gateway_id))

    # ---------- профили устройств ----------
    def find_device_profile(self, tenant_id: str, name: str) -> Optional[str]:
        items = self._pages(self.profiles.List, api.ListDeviceProfilesRequest(tenant_id=tenant_id, search=name))
        return self._by_name(items, name)

    def get_device_profile(self, profile_id: str) -> Optional[api.DeviceProfile]:
        r = self._get(self.profiles.Get, api.GetDeviceProfileRequest(id=profile_id))
        return r.device_profile if r else None

    def ensure_device_profile(self, profile: api.DeviceProfile) -> str:
        """Создаёт профиль по имени или обновляет существующий (кодек, класс и т. п.). Возвращает id."""
        pid = self.find_device_profile(profile.tenant_id, profile.name)
        if pid is None:
            return self._call(self.profiles.Create, api.CreateDeviceProfileRequest(device_profile=profile)).id
        profile.id = pid
        self._call(self.profiles.Update, api.UpdateDeviceProfileRequest(device_profile=profile))
        return pid

    # ---------- приложения ----------
    def find_application(self, tenant_id: str, name: str) -> Optional[str]:
        items = self._pages(self.apps.List, api.ListApplicationsRequest(tenant_id=tenant_id, search=name))
        return self._by_name(items, name)

    def ensure_application(self, tenant_id: str, name: str, description: str = "") -> str:
        aid = self.find_application(tenant_id, name)
        if aid:
            return aid
        app = api.Application(tenant_id=tenant_id, name=name, description=description)
        return self._call(self.apps.Create, api.CreateApplicationRequest(application=app)).id

    def delete_application(self, application_id: str):
        self._call(self.apps.Delete, api.DeleteApplicationRequest(id=application_id))

    # ---------- устройства ----------
    def get_device(self, dev_eui: str) -> Optional[DeviceState]:
        r = self._get(self.devices.Get, api.GetDeviceRequest(dev_eui=dev_eui))
        if r is None:
            return None
        act = self.get_activation(dev_eui)
        return DeviceState(r.device, _ts(r.last_seen_at), common.DeviceClass.Name(r.class_enabled),
                           act is not None, act.dev_addr if act else None)

    def list_devices(self, application_id: str, search: str = "", tags: dict | None = None) -> list:
        req = api.ListDevicesRequest(application_id=application_id, search=search, tags=tags or {})
        return list(self._pages(self.devices.List, req))

    def ensure_device(self, dev_eui: str, application_id: str, device_profile_id: str, name: str | None = None,
                      join_eui: str = "0000000000000000", tags: dict | None = None,
                      variables: dict | None = None, description: str = "", *, create_only: bool = False) -> bool:
        """Создаёт устройство или приводит существующее к заданным полям (в том же приложении).
        True — создано сейчас. Если устройство числится в другом приложении — ошибка: используйте move_device."""
        dev = api.Device(dev_eui=dev_eui, name=name or f"dev-{dev_eui}", application_id=application_id,
                         device_profile_id=device_profile_id, join_eui=join_eui, tags=tags or {},
                         variables=variables or {}, description=description)
        # Simulator registration must not overwrite a concurrent manual registration.
        cur = None if create_only else self.get_device(dev_eui)
        if cur is None:
            self._call(self.devices.Create, api.CreateDeviceRequest(device=dev))
            return True
        if cur.device.application_id != application_id:
            raise RuntimeError(f"{dev_eui} уже в приложении {cur.device.application_id}; перенос — move_device()")
        self._call(self.devices.Update, api.UpdateDeviceRequest(device=dev))
        return False

    def update_device(self, dev_eui: str, **fields) -> api.Device:
        """Меняет отдельные поля (name, device_profile_id, tags, is_disabled, ...), остальные не трогает."""
        cur = self._call(self.devices.Get, api.GetDeviceRequest(dev_eui=dev_eui)).device
        for k, v in fields.items():
            if isinstance(v, dict):
                getattr(cur, k).clear()
                getattr(cur, k).update(v)
            else:
                setattr(cur, k, v)
        self._call(self.devices.Update, api.UpdateDeviceRequest(device=cur))
        return cur

    def move_device(self, dev_eui: str, application_id: str, device_profile_id: str | None = None):
        """Перепривязка устройства к другому приложению (и, по желанию, профилю).

        ChirpStack не даёт сменить application_id через Update, поэтому: запомнить устройство и ключи ->
        удалить -> создать в новом приложении -> вернуть ключи. Сессия при этом теряется — устройство
        должно заново пройти join (у OTAA-устройства это произойдёт само при потере связи / перезапуске).
        """
        r = self._call(self.devices.Get, api.GetDeviceRequest(dev_eui=dev_eui))
        keys = self.get_keys(dev_eui)
        dev = r.device
        dev.application_id = application_id
        if device_profile_id:
            dev.device_profile_id = device_profile_id
        self.delete_device(dev_eui)
        self._call(self.devices.Create, api.CreateDeviceRequest(device=dev))
        if keys is not None:
            self._call(self.devices.CreateKeys, api.CreateDeviceKeysRequest(device_keys=keys))

    def delete_device(self, dev_eui: str):
        self._call(self.devices.Delete, api.DeleteDeviceRequest(dev_eui=dev_eui))

    # ---------- ключи и активация ----------
    def get_keys(self, dev_eui: str) -> Optional[api.DeviceKeys]:
        r = self._get(self.devices.GetKeys, api.GetDeviceKeysRequest(dev_eui=dev_eui))
        return r.device_keys if r else None

    def set_otaa_keys(self, dev_eui: str, app_key: str, nwk_key: str | None = None, *, create_only: bool = False):
        """OTAA-ключи. LoRaWAN 1.0.x: корневой AppKey лежит в поле nwk_key (так устроен ChirpStack v4),
        поэтому для 1.0.x передавайте только app_key. LoRaWAN 1.1: app_key и nwk_key — разные ключи."""
        if nwk_key is None:
            keys = api.DeviceKeys(dev_eui=dev_eui, nwk_key=app_key, app_key="0" * 32)
        else:
            keys = api.DeviceKeys(dev_eui=dev_eui, nwk_key=nwk_key, app_key=app_key)
        if create_only or self.get_keys(dev_eui) is None:
            self._call(self.devices.CreateKeys, api.CreateDeviceKeysRequest(device_keys=keys))
        else:
            self._call(self.devices.UpdateKeys, api.UpdateDeviceKeysRequest(device_keys=keys))

    def get_activation(self, dev_eui: str) -> Optional[api.DeviceActivation]:
        r = self._get(self.devices.GetActivation, api.GetDeviceActivationRequest(dev_eui=dev_eui))
        if r is None or not r.HasField("device_activation") or not r.device_activation.dev_addr:
            return None
        return r.device_activation

    def activate_abp(self, dev_eui: str, dev_addr: str, app_s_key: str, nwk_s_key: str,
                     f_cnt_up: int = 0, f_cnt_down: int = 0):
        """ABP (без join). Для 1.0.x все три сетевых ключа равны NwkSKey."""
        act = api.DeviceActivation(dev_eui=dev_eui, dev_addr=dev_addr, app_s_key=app_s_key,
                                   nwk_s_enc_key=nwk_s_key, s_nwk_s_int_key=nwk_s_key, f_nwk_s_int_key=nwk_s_key,
                                   f_cnt_up=f_cnt_up, n_f_cnt_down=f_cnt_down, a_f_cnt_down=f_cnt_down)
        self._call(self.devices.Activate, api.ActivateDeviceRequest(device_activation=act))

    def deactivate(self, dev_eui: str):
        """Сбросить сессию: устройству придётся заново пройти join."""
        self._call(self.devices.Deactivate, api.DeactivateDeviceRequest(dev_eui=dev_eui))

    def flush_dev_nonces(self, dev_eui: str):
        """Забыть использованные DevNonce (нужно, если устройство/эмулятор сбросило счётчик)."""
        self._call(self.devices.FlushDevNonces, api.FlushDevNoncesRequest(dev_eui=dev_eui))

    # ---------- downlink ----------
    def enqueue(self, dev_eui: str, data: bytes, fport: int = 2, confirmed: bool = False) -> str:
        """Ставит downlink в очередь. Возвращает id элемента очереди — он же queueItemId
        в событиях txack/ack, по нему отслеживается доставка (см. mqtt.DownlinkTracker)."""
        if not 1 <= fport <= 223:
            raise ValueError("FPort приложения: 1..223")
        item = api.DeviceQueueItem(dev_eui=dev_eui, data=data, f_port=fport, confirmed=confirmed)
        return self._call(self.devices.Enqueue, api.EnqueueDeviceQueueItemRequest(queue_item=item)).id

    def queue(self, dev_eui: str) -> list:
        return list(self._call(self.devices.GetQueue, api.GetDeviceQueueItemsRequest(dev_eui=dev_eui)).result)

    def flush_queue(self, dev_eui: str):
        self._call(self.devices.FlushQueue, api.FlushDeviceQueueRequest(dev_eui=dev_eui))
