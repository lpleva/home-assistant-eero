"""Run the real entity platforms against stand-ins for Home Assistant.

The fork's tests run without Home Assistant installed, so this module loads
binary_sensor.py, sensor.py, switch.py and the other platforms with stand-in
`homeassistant` modules and a stand-in package in place of the real
custom_components/eero/__init__.py (which imports Home Assistant). Everything
else (const, util, the api package) is the fork's real code, and the account
tree comes from the real EeroAPI.update() on recorded responses.

The stand-in EeroEntity mirrors the real one's resource lookup (network by id,
then resource by id, None once the API stops reporting it), so an entity reads
exactly what it would read in Home Assistant.
"""

from __future__ import annotations

import asyncio
import copy
from dataclasses import dataclass
import datetime
import importlib
from pathlib import Path
import sys
import types
from typing import Any
from unittest import mock

from helpers import FakeSession, fixture, ok

EERO_DIR = Path(__file__).resolve().parents[1] / "custom_components" / "eero"
PACKAGE = "eero_platform_pkg"
PLATFORMS = (
    "binary_sensor",
    "button",
    "device_tracker",
    "light",
    "number",
    "select",
    "sensor",
    "switch",
    "time",
    "update",
)


class _Names(str):
    """An enum or constant stand-in: Enum.MEMBER reads as "member"."""

    def __getattr__(self, name: str) -> str:
        if name.startswith("__"):
            raise AttributeError(name)
        return name.lower()


@dataclass(kw_only=True)
class FakeEntityDescription:
    """Home Assistant's EntityDescription and its platform subclasses, merged."""

    key: str
    name: Any = None
    device_class: Any = None
    entity_category: Any = None
    entity_registry_enabled_default: bool = True
    entity_registry_visible_default: bool = True
    has_entity_name: bool = False
    icon: str | None = None
    translation_key: str | None = None
    unit_of_measurement: Any = None
    native_unit_of_measurement: Any = None
    state_class: Any = None
    options: Any = None
    suggested_display_precision: Any = None
    native_min_value: Any = None
    native_max_value: Any = None
    native_step: Any = None
    mode: Any = None


@dataclass
class FakeEeroEntityDescription(FakeEntityDescription):
    """EeroEntityDescription (custom_components/eero/__init__.py)."""

    extra_attrs: dict | None = None
    premium_type: bool = False
    request_refresh: bool = True
    translation_key: str | None = "all"


class FakeEeroEntity:
    """EeroEntity, reduced to what entities read: network, resource, ids, name."""

    def __init__(self, coordinator, network_id, resource_id, description, miscellaneous):
        self.coordinator = coordinator
        self.network_id = network_id
        self.resource_id = resource_id
        self.entity_description = description
        self.miscellaneous = miscellaneous

    @property
    def network(self):
        if (data := self.coordinator.data) is None:
            return None
        for network in data.networks:
            if network.id == self.network_id:
                return network
        return None

    @property
    def resource(self):
        if (network := self.network) is None:
            return None
        if self.resource_id is None:
            return network
        for resource in network.resources:
            if resource.id == self.resource_id:
                return resource
        return None

    @property
    def available(self) -> bool:
        return self.resource is not None

    @property
    def unique_id(self) -> str:
        if self.resource_id is None:
            return f"{self.network_id}-{self.entity_description.key}"
        return f"{self.network_id}-{self.resource_id}-{self.entity_description.key}"

    @property
    def name(self):
        return self.entity_description.name


class _FakeModule(types.ModuleType):
    """A homeassistant module that hands out a stand-in for any name asked of it."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self._classes: dict[str, type] = {}

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        if name.endswith("EntityDescription"):
            return FakeEntityDescription
        if name.endswith("Entity"):
            return self._classes.setdefault(name, type(name, (), {}))
        if name in {"ConfigEntry", "HomeAssistant", "AddEntitiesCallback", "StateType",
                    "DataUpdateCoordinator"}:
            return object
        return _Names(name)


def _fake_modules() -> dict[str, types.ModuleType]:
    names = [
        "homeassistant",
        "homeassistant.components",
        "homeassistant.config_entries",
        "homeassistant.const",
        "homeassistant.core",
        "homeassistant.helpers",
        "homeassistant.helpers.entity_platform",
        "homeassistant.helpers.typing",
        "homeassistant.helpers.update_coordinator",
        "homeassistant.util",
    ] + [f"homeassistant.components.{platform}" for platform in PLATFORMS]
    modules = {name: _FakeModule(name) for name in names}
    dt = types.ModuleType("homeassistant.util.dt")
    dt.utcnow = lambda: datetime.datetime.now(datetime.UTC)
    dt.now = dt.utcnow
    modules["homeassistant.util"].dt = dt
    modules["homeassistant.util.dt"] = dt
    package = types.ModuleType(PACKAGE)
    package.__path__ = [str(EERO_DIR)]
    package.EeroEntity = FakeEeroEntity
    package.EeroEntityDescription = FakeEeroEntityDescription
    modules[PACKAGE] = package
    return modules


def load_platforms() -> dict[str, types.ModuleType]:
    """Return the real platform modules (and the api package under "api")."""
    with mock.patch.dict(sys.modules, _fake_modules()):
        loaded = {
            platform: importlib.import_module(f"{PACKAGE}.{platform}")
            for platform in PLATFORMS
        }
        loaded["api"] = importlib.import_module(f"{PACKAGE}.api")
        loaded["const"] = importlib.import_module(f"{PACKAGE}.const")
    return loaded


MODULES = load_platforms()


def build_account(routes: dict[str, Any]):
    """Run the real EeroAPI.update() on routes and return the account."""
    api = MODULES["api"].EeroAPI(user_token="TOKEN")
    api.session = FakeSession(routes)
    return api.update()


def setup_entities(account, platforms=PLATFORMS) -> list:
    """Run each platform's async_setup_entry with every resource configured."""
    const = MODULES["const"]
    entry = {
        const.CONF_ACTIVITY: {},
        const.CONF_MISCELLANEOUS: {},
        const.CONF_NETWORKS: [],
        const.CONF_RESOURCES: {},
        const.DATA_COORDINATOR: types.SimpleNamespace(data=account),
    }
    for network in account.networks:
        entry[const.CONF_NETWORKS].append(network.id)
        entry[const.CONF_MISCELLANEOUS][network.id] = {
            const.CONF_PREFIX_NETWORK_NAME: False,
            const.CONF_SUFFIX_CONNECTION_TYPE: False,
            const.CONF_CONSIDER_HOME: 0,
        }
        entry[const.CONF_RESOURCES][network.id] = {
            const.CONF_BACKUP_NETWORKS: [b.id for b in network.backup_networks],
            const.CONF_EEROS: [e.id for e in network.eeros],
            const.CONF_PROFILES: [p.id for p in network.profiles],
            const.CONF_WIRED_CLIENTS: [],
            const.CONF_WIRED_CLIENTS_FILTER: const.CONF_FILTER_EXCLUDE,
            const.CONF_WIRELESS_CLIENTS: [],
            const.CONF_WIRELESS_CLIENTS_FILTER: const.CONF_FILTER_EXCLUDE,
        }
    hass = types.SimpleNamespace(data={const.DOMAIN: {"entry": entry}})
    config_entry = types.SimpleNamespace(entry_id="entry")
    entities: list = []
    for platform in platforms:
        asyncio.run(
            MODULES[platform].async_setup_entry(hass, config_entry, entities.extend)
        )
    return entities


def entity(entities: list, resource_id: str | None, key: str):
    """Return the one entity for resource_id and key, or None."""
    found = [
        e
        for e in entities
        if e.resource_id == resource_id and e.entity_description.key == key
    ]
    assert len(found) <= 1, f"{len(found)} entities for {resource_id} {key}"
    return found[0] if found else None


def snapshot(item) -> dict[str, Any]:
    """Every property an entity publishes, read the way Home Assistant would.

    Walks the entity's own class and the stand-in EeroEntity, so state
    (native_value, is_on, current_option, ...) and extra_state_attributes are
    both covered. A property that raises is recorded as its exception's type.
    """
    values: dict[str, Any] = {}
    for cls in type(item).__mro__:
        if cls is object:
            continue
        for name, member in vars(cls).items():
            if name in values or not isinstance(member, property):
                continue
            try:
                values[name] = getattr(item, name)
            except Exception as error:  # noqa: BLE001
                values[name] = f"raised {type(error).__name__}"
    return values


# --- A house scenario: one network with an eero, a beacon, Thread, three clients

ACCOUNT = "/2.2/account"
NETWORK = "/2.2/networks/1234567"
DEVICES = f"{NETWORK}/devices"
PROFILES = f"{NETWORK}/profiles"
THREAD = f"{NETWORK}/thread"
BACKUP = f"{NETWORK}/backup_access_points"
RESERVATIONS = f"{NETWORK}/reservations"
EERO_ID = "11111"
BEACON_ID = "22222"
WIRELESS_ID = "aa:bb:cc:dd:ee:ff"
WIRED_ID = "11:22:33:44:55:66"
OFFLINE_ID = "de:ad:be:ef:00:01"

# Distinctive values, so a leak is found by value as well as by key.
THREAD_SECRETS = {
    "master_key": "MASTERKEY-5ec7e7-00112233445566778899aabbccddeeff",
    "commissioning_credential": "PSKC-5ec7e7-commissioning",
    "active_operational_dataset": "DATASET-5ec7e7-0e08000000000001",
}
THREAD_BODY = {
    "enabled": True,
    "name": "eero-thread",
    "channel": 15,
    "pan_id": "0x1a2b",
    "xpan_id": "dead00beef00cafe",
    **THREAD_SECRETS,
}


def network_body(**overrides) -> dict:
    """The recorded network, plus an eero, a beacon and a thread resource."""
    body = copy.deepcopy(fixture("network"))
    body["eeros"] = {
        "count": 2,
        "data": [
            {
                "url": f"/2.2/eeros/{EERO_ID}",
                "serial": "GGC1",
                "location": "Office",
                "model": "eero Pro 6E",
                "mac_address": "f0:21:e0:00:00:01",
                "ip_address": "192.168.4.2",
                "status": "green",
            },
            {
                "url": f"/2.2/eeros/{BEACON_ID}",
                "serial": "GGC2",
                "location": "Hallway",
                "model": "eero Beacon",
                "mac_address": "f0:21:e0:00:00:02",
                "status": "green",
            },
        ],
    }
    body.update(overrides)
    return body


def devices() -> list[dict]:
    """A wireless client with signal bars, a wired one, and an offline wireless one."""
    return [
        {
            "url": f"{NETWORK}/devices/{WIRELESS_ID}",
            "mac": WIRELESS_ID,
            "nickname": "Chloe iPad",
            "ip": "192.168.4.21",
            "connected": True,
            "wireless": True,
            "channel": 36,
            "interface": {"frequency": "5", "frequency_unit": "GHz"},
            "connectivity": {
                "signal": "-42 dBm",
                "score_bars": 4,
                "rx_rate_info": {"channel_width": "80 MHz"},
                "tx_rate_info": {"channel_width": "40 MHz"},
            },
        },
        {
            "url": f"{NETWORK}/devices/{WIRED_ID}",
            "mac": WIRED_ID,
            "nickname": "Office Printer",
            "ip": "192.168.4.30",
            "connected": True,
            "wireless": False,
        },
        {
            "url": f"{NETWORK}/devices/{OFFLINE_ID}",
            "mac": OFFLINE_ID,
            "nickname": "Old Kindle",
            "connected": True,
            "wireless": True,
            "interface": None,
            "connectivity": None,
        },
    ]


def routes(network=None, thread=THREAD_BODY, client_list=None) -> dict:
    """Routes for one network that reports everything."""
    return {
        ACCOUNT: ok(fixture("account")),
        NETWORK: ok(network if network is not None else network_body()),
        THREAD: ok(thread),
        DEVICES: ok(devices() if client_list is None else client_list),
        PROFILES: ok([]),
        BACKUP: ok([]),
        RESERVATIONS: ok([]),
    }


def entities(**kwargs) -> list:
    """Every entity of every platform for the account the routes describe."""
    return setup_entities(build_account(routes(**kwargs)))
