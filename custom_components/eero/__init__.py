"""The Eero integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_NAME, CONF_SCAN_INTERVAL, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
    UpdateFailed,
)

try:
    # Home Assistant 2026.12 and later; the UNDEFINED alias is deprecated there
    # (logged on import) and removed in 2027.12.
    from homeassistant.helpers.typing import Undefined
except ImportError:
    # Before 2026.12 (the fork's minimum is 2025.2) only UNDEFINED exists.
    from homeassistant.helpers.typing import UNDEFINED as Undefined

from .api import (
    EeroAPI,
    EeroException,
    EeroRateLimited,
    EeroSessionExpired,
    EeroUpdateConfig,
)
from .api.const import CONNECT_TIMEOUT, SUPPORTED_APPS
from .api.network import EeroNetwork
from .api.resource import EeroResource
from .config_flow import EeroConfigFlow
from .device_removal import can_remove_device
from .ha_compat import set_via_device_id
from .reservations import (
    check_reservation_is_new,
    clean_reservation_name,
    find_reservation,
    normalize_mac,
    select_one,
    validate_reservation_ip,
)
from .const import (
    ACTIVITIES_PREMIUM,
    ATTR_BLOCKED_APPS,
    ATTR_TARGET_NETWORK,
    ATTR_TARGET_PROFILE,
    CONF_ACTIVITY,
    CONF_ACTIVITY_CLIENTS,
    CONF_ACTIVITY_EEROS,
    CONF_ACTIVITY_NETWORK,
    CONF_ACTIVITY_PROFILES,
    CONF_BACKUP_NETWORKS,
    CONF_CONSIDER_HOME,
    CONF_EEROS,
    CONF_FILTER_EXCLUDE,
    CONF_FILTER_INCLUDE,
    CONF_MISCELLANEOUS,
    CONF_NETWORKS,
    CONF_PREFIX_NETWORK_NAME,
    CONF_PROFILES,
    CONF_RESOURCES,
    CONF_SAVE_RESPONSES,
    CONF_SUFFIX_CONNECTION_TYPE,
    CONF_TIMEOUT,
    CONF_USER_TOKEN,
    CONF_WIRED_CLIENTS,
    CONF_WIRED_CLIENTS_FILTER,
    CONF_WIRELESS_CLIENTS,
    CONF_WIRELESS_CLIENTS_FILTER,
    DATA_API,
    DATA_COORDINATOR,
    DATA_OPTIONS,
    DATA_UPDATE_LISTENER,
    DEFAULT_CONSIDER_HOME,
    DEFAULT_PREFIX_NETWORK_NAME,
    DEFAULT_SAVE_DIRECTORY,
    DEFAULT_SAVE_RESPONSES,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_SUFFIX_CONNECTION_TYPE,
    DEFAULT_TIMEOUT,
    DEFAULT_WIRED_CLIENTS_FILTER,
    DEFAULT_WIRELESS_CLIENTS_FILTER,
    DOMAIN,
    MANUFACTURER,
    MIN_SCAN_INTERVAL,
    MODEL_BACKUP_NETWORK,
    MODEL_CLIENT_WIRED,
    MODEL_CLIENT_WIRELESS,
    MODEL_NETWORK,
    MODEL_PROFILE,
    SERVICE_SET_BLOCKED_APPS,
)

SET_BLOCKED_APPS_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_BLOCKED_APPS): vol.All(
            cv.ensure_list, [vol.In(SUPPORTED_APPS.keys())]
        ),
        vol.Optional(ATTR_TARGET_PROFILE, default=[]): vol.All(
            cv.ensure_list, [vol.Any(cv.positive_int, cv.string)]
        ),
        vol.Optional(ATTR_TARGET_NETWORK, default=[]): vol.All(
            cv.ensure_list, [vol.Any(cv.positive_int, cv.string)]
        ),
    }
)

# DHCP reservation services (upstream PR #173). Input is checked by
# reservations.py before any request; voluptuous only types the fields.
ATTR_MAC = "mac"
ATTR_IP = "ip"
ATTR_NAME = "name"
SERVICE_SET_RESERVATION = "set_reservation"
SERVICE_DELETE_RESERVATION = "delete_reservation"

SET_RESERVATION_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_MAC): cv.string,
        vol.Required(ATTR_IP): cv.string,
        vol.Optional(ATTR_NAME, default=""): cv.string,
        vol.Optional(ATTR_TARGET_NETWORK, default=[]): vol.All(
            cv.ensure_list, [vol.Any(cv.positive_int, cv.string)]
        ),
    }
)

DELETE_RESERVATION_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_MAC): cv.string,
        vol.Optional(ATTR_TARGET_NETWORK, default=[]): vol.All(
            cv.ensure_list, [vol.Any(cv.positive_int, cv.string)]
        ),
    }
)

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.DEVICE_TRACKER,
    Platform.LIGHT,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.TIME,
    Platform.UPDATE,
]

_LOGGER = logging.getLogger(__name__)


async def async_migrate_entry(hass: HomeAssistant, config_entry: ConfigEntry) -> bool:
    """Migrate old entry."""
    if config_entry.version > EeroConfigFlow.VERSION:
        return False

    _LOGGER.info(
        "Migrating configuration from version: %s.%s",
        config_entry.version,
        config_entry.minor_version,
    )

    if config_entry.version < EeroConfigFlow.VERSION:
        data = dict(config_entry.data)
        _LOGGER.debug("Initial data keys: %s", sorted(data))

        options = dict(config_entry.options)
        _LOGGER.debug("Initial options:\n%s", options)

        if config_entry.version <= 1:
            resources = {}
            for network_id in options.get(CONF_NETWORKS, data.get(CONF_NETWORKS, [])):
                _LOGGER.info("Migrating resources for network: %s", network_id)
                resources[network_id] = {
                    CONF_BACKUP_NETWORKS: [],
                    CONF_EEROS: [],
                    CONF_PROFILES: [],
                    CONF_WIRED_CLIENTS: [],
                    CONF_WIRED_CLIENTS_FILTER: DEFAULT_WIRED_CLIENTS_FILTER,
                    CONF_WIRELESS_CLIENTS: [],
                    CONF_WIRELESS_CLIENTS_FILTER: DEFAULT_WIRELESS_CLIENTS_FILTER,
                }

            device_registry = dr.async_get(hass)
            for conf in [
                CONF_BACKUP_NETWORKS,
                CONF_EEROS,
                CONF_PROFILES,
                CONF_WIRED_CLIENTS,
                CONF_WIRELESS_CLIENTS,
            ]:
                for device_entry in dr.async_entries_for_config_entry(
                    device_registry, config_entry.entry_id
                ):
                    if network_device_id := device_entry.via_device_id:
                        network_id = list(
                            device_registry.async_get(network_device_id).identifiers
                        )[0][1]
                        network_name = device_registry.async_get(network_device_id).name
                        resource_id = list(device_entry.identifiers)[0][1]
                        if any(
                            [
                                resource_id in options.get(conf, data.get(conf, [])),
                                resource_id
                                in data.get(CONF_RESOURCES, {})
                                .get(network_id, {})
                                .get(conf, []),
                                resource_id
                                in options.get(CONF_RESOURCES, {})
                                .get(network_id, {})
                                .get(conf, []),
                            ]
                        ):
                            _LOGGER.info(
                                "Migrating resource: %s in network: %s\n- Name: %s\n- Type: %s\n- Network: %s",
                                resource_id,
                                network_id,
                                device_entry.name,
                                device_entry.model,
                                network_name,
                            )
                            resources[network_id][conf].append(resource_id)

            data[CONF_RESOURCES] = resources
            options[CONF_RESOURCES] = resources

        if config_entry.version <= 2:
            miscellaneous = {}
            for network_id in options.get(CONF_NETWORKS, data.get(CONF_NETWORKS, [])):
                _LOGGER.info(
                    "Migrating miscellaneous options for network: %s", network_id
                )
                miscellaneous[network_id] = {
                    CONF_CONSIDER_HOME: options.get(
                        CONF_CONSIDER_HOME,
                        data.get(CONF_CONSIDER_HOME, DEFAULT_CONSIDER_HOME),
                    ),
                    CONF_PREFIX_NETWORK_NAME: options.get(
                        CONF_PREFIX_NETWORK_NAME,
                        data.get(CONF_PREFIX_NETWORK_NAME, DEFAULT_PREFIX_NETWORK_NAME),
                    ),
                    CONF_SUFFIX_CONNECTION_TYPE: options.get(
                        CONF_SUFFIX_CONNECTION_TYPE,
                        data.get(
                            CONF_SUFFIX_CONNECTION_TYPE, DEFAULT_SUFFIX_CONNECTION_TYPE
                        ),
                    ),
                }

            data[CONF_MISCELLANEOUS] = miscellaneous
            options[CONF_MISCELLANEOUS] = miscellaneous

        _LOGGER.debug("Migrated data keys: %s", sorted(data))
        _LOGGER.debug("Migrated options:\n%s", options)

        hass.config_entries.async_update_entry(
            entry=config_entry,
            data=data,
            options=options,
            version=EeroConfigFlow.VERSION,
            minor_version=EeroConfigFlow.MINOR_VERSION,
        )

    _LOGGER.info(
        "Successfully migrated configuration to version: %s.%s",
        config_entry.version,
        config_entry.minor_version,
    )

    return True


async def async_setup_entry(hass: HomeAssistant, config_entry: ConfigEntry) -> bool:
    """Set up a config entry."""
    data = config_entry.data
    options = config_entry.options

    conf_networks = options.get(CONF_NETWORKS, data.get(CONF_NETWORKS, []))
    conf_resources = options.get(CONF_RESOURCES, data.get(CONF_RESOURCES, {}))
    conf_activity = options.get(CONF_ACTIVITY, data.get(CONF_ACTIVITY, {}))
    conf_miscellaneous = options.get(
        CONF_MISCELLANEOUS, data.get(CONF_MISCELLANEOUS, {})
    )
    conf_save_responses = options.get(
        CONF_SAVE_RESPONSES, data.get(CONF_SAVE_RESPONSES, DEFAULT_SAVE_RESPONSES)
    )
    # Clamped: an entry stored before the floor was raised would otherwise
    # poll faster than the integration now allows, and would fail validation
    # the moment the advanced options form was submitted.
    conf_scan_interval = max(
        MIN_SCAN_INTERVAL,
        options.get(
            CONF_SCAN_INTERVAL, data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        ),
    )
    conf_timeout = options.get(CONF_TIMEOUT, data.get(CONF_TIMEOUT, DEFAULT_TIMEOUT))

    device_registry = dr.async_get(hass)
    entity_registry = er.async_get(hass)

    for device_entry in dr.async_entries_for_config_entry(
        device_registry, config_entry.entry_id
    ):
        _LOGGER.debug(
            "Checking entries for device: %s - %s",
            device_entry.name,
            device_entry.model,
        )
        for network_id, resources in conf_resources.items():
            conf_identifiers = [
                (DOMAIN, resource_id)
                for resource_id in [network_id]
                + resources[CONF_BACKUP_NETWORKS]
                + resources[CONF_EEROS]
                + resources[CONF_PROFILES]
            ]
            conf_wired_client_identifiers = [
                (DOMAIN, resource_id) for resource_id in resources[CONF_WIRED_CLIENTS]
            ]
            conf_wireless_client_identifiers = [
                (DOMAIN, resource_id)
                for resource_id in resources[CONF_WIRELESS_CLIENTS]
            ]

            if any(
                [
                    all(
                        [
                            device_entry.model
                            not in [MODEL_CLIENT_WIRED, MODEL_CLIENT_WIRELESS],
                            all(
                                bool(identifier not in conf_identifiers)
                                for identifier in device_entry.identifiers
                            ),
                        ]
                    ),
                    all(
                        [
                            device_entry.model == MODEL_CLIENT_WIRED,
                            all(
                                bool(identifier in conf_wired_client_identifiers)
                                for identifier in device_entry.identifiers
                            ),
                            resources[CONF_WIRED_CLIENTS_FILTER] == CONF_FILTER_EXCLUDE,
                        ]
                    ),
                    all(
                        [
                            device_entry.model == MODEL_CLIENT_WIRED,
                            all(
                                bool(identifier not in conf_wired_client_identifiers)
                                for identifier in device_entry.identifiers
                            ),
                            resources[CONF_WIRED_CLIENTS_FILTER] == CONF_FILTER_INCLUDE,
                        ]
                    ),
                    all(
                        [
                            device_entry.model == MODEL_CLIENT_WIRELESS,
                            all(
                                bool(identifier in conf_wireless_client_identifiers)
                                for identifier in device_entry.identifiers
                            ),
                            resources[CONF_WIRELESS_CLIENTS_FILTER]
                            == CONF_FILTER_EXCLUDE,
                        ]
                    ),
                    all(
                        [
                            device_entry.model == MODEL_CLIENT_WIRELESS,
                            all(
                                bool(identifier not in conf_wireless_client_identifiers)
                                for identifier in device_entry.identifiers
                            ),
                            resources[CONF_WIRELESS_CLIENTS_FILTER]
                            == CONF_FILTER_INCLUDE,
                        ]
                    ),
                ]
            ):
                _LOGGER.debug(
                    "Removing device entry: %s - %s",
                    device_entry.name,
                    device_entry.model,
                )
                try:
                    device_registry.async_remove_device(device_entry.id)
                except KeyError:
                    # This loop iterates a snapshot of the registry, so a device
                    # already removed as a side effect of removing its
                    # via_device parent is reached a second time.
                    _LOGGER.debug(
                        "Device entry %s was already removed", device_entry.id
                    )
            else:
                for entity_entry in er.async_entries_for_device(
                    entity_registry, device_entry.id
                ):
                    unique_id = entity_entry.unique_id.split("-")
                    activity = conf_activity.get(unique_id[0], {})
                    if all(
                        [
                            unique_id[-1] in ACTIVITIES_PREMIUM,
                            any(
                                [
                                    device_entry.model == MODEL_NETWORK
                                    and unique_id[-1]
                                    not in activity.get(CONF_ACTIVITY_NETWORK, []),
                                    MANUFACTURER in device_entry.model
                                    and unique_id[-1]
                                    not in activity.get(CONF_ACTIVITY_EEROS, []),
                                    device_entry.model == MODEL_PROFILE
                                    and unique_id[-1]
                                    not in activity.get(CONF_ACTIVITY_PROFILES, []),
                                    device_entry.model
                                    in [MODEL_CLIENT_WIRED, MODEL_CLIENT_WIRELESS]
                                    and unique_id[-1]
                                    not in activity.get(CONF_ACTIVITY_CLIENTS, []),
                                ]
                            ),
                        ]
                    ):
                        _LOGGER.debug(
                            "Removing entity: %s from device entry: %s - %s",
                            entity_entry.name,
                            device_entry.name,
                            device_entry.model,
                        )
                        entity_registry.async_remove(entity_entry.entity_id)

    @callback
    def _persist_token(token: str) -> None:
        """Write a refreshed session token back to the config entry."""
        if token and token != config_entry.data.get(CONF_USER_TOKEN):
            hass.config_entries.async_update_entry(
                config_entry, data={**config_entry.data, CONF_USER_TOKEN: token}
            )

    api = EeroAPI(
        save_location=hass.config.path(".storage", DEFAULT_SAVE_DIRECTORY)
        if conf_save_responses
        else None,
        user_token=data[CONF_USER_TOKEN],
        request_timeout=(CONNECT_TIMEOUT, conf_timeout),
        token_callback=lambda token: hass.loop.call_soon_threadsafe(
            _persist_token, token
        ),
    )

    conf_update = {}
    for network_id, resources in conf_resources.items():
        conf_update[network_id] = EeroUpdateConfig(
            activity=conf_activity.get(network_id, {}),
            profiles=resources[CONF_PROFILES],
            get_backup_access_points=bool(resources[CONF_BACKUP_NETWORKS]),
            get_devices=any(
                [
                    resources[CONF_WIRED_CLIENTS_FILTER] == CONF_FILTER_EXCLUDE,
                    all(
                        [
                            resources[CONF_WIRED_CLIENTS_FILTER] == CONF_FILTER_INCLUDE,
                            bool(resources[CONF_WIRED_CLIENTS]),
                        ]
                    ),
                    resources[CONF_WIRELESS_CLIENTS_FILTER] == CONF_FILTER_EXCLUDE,
                    all(
                        [
                            resources[CONF_WIRELESS_CLIENTS_FILTER]
                            == CONF_FILTER_INCLUDE,
                            bool(resources[CONF_WIRELESS_CLIENTS]),
                        ]
                    ),
                ]
            ),
            get_release_notes=True,
        )

    async def async_update_data():
        """Fetch data from API endpoint.

        No asyncio timeout around the poll: cancelling the await abandons the
        coroutine without killing the worker thread, which is the leak H1 was
        about. Each request carries its own (connect, read) timeout instead,
        and a poll is many requests, so one budget for all of them was wrong
        anyway.
        """
        try:
            return await hass.async_add_executor_job(api.update, conf_update)
        except EeroSessionExpired as error:
            raise ConfigEntryAuthFailed(
                "Eero session expired, please sign in again"
            ) from error
        except EeroRateLimited as error:
            retry_after = error.retry_after or "unknown"
            raise UpdateFailed(
                f"Rate limited by the Eero API, retry after {retry_after}s"
            ) from error
        except EeroException as error:
            raise UpdateFailed(f"Error communicating with Eero API: {error}") from error

    coordinator = DataUpdateCoordinator(
        hass=hass,
        logger=_LOGGER,
        config_entry=config_entry,
        name=f"Eero ({data[CONF_NAME]})",
        update_method=async_update_data,
        update_interval=timedelta(seconds=conf_scan_interval),
    )
    await coordinator.async_config_entry_first_refresh()

    for network in coordinator.data.networks:
        if conf_miscellaneous_network := conf_miscellaneous.get(network.id):
            conf_consider_home = conf_miscellaneous_network[CONF_CONSIDER_HOME]
            if conf_consider_home and timedelta(
                minutes=conf_consider_home
            ) <= timedelta(seconds=conf_scan_interval):
                _LOGGER.info(
                    "For network: %s - Consider home interval, %s minute(s), should be set larger than polling interval, %s seconds, otherwise it has no functionality",
                    network.name_unique,
                    int(conf_consider_home),
                    int(conf_scan_interval),
                )

    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN][config_entry.entry_id] = {
        CONF_ACTIVITY: conf_activity,
        CONF_MISCELLANEOUS: conf_miscellaneous,
        CONF_NETWORKS: conf_networks,
        CONF_RESOURCES: conf_resources,
        DATA_API: api,
        DATA_COORDINATOR: coordinator,
        DATA_OPTIONS: dict(config_entry.options),
        DATA_UPDATE_LISTENER: config_entry.add_update_listener(async_update_listener),
    }

    async def async_set_blocked_apps(service):
        blocked_apps = service.data[ATTR_BLOCKED_APPS]
        for profile in _validate_profile(
            target_profile=service.data[ATTR_TARGET_PROFILE],
            target_network=service.data[ATTR_TARGET_NETWORK],
        ):
            await hass.async_add_executor_job(
                profile.set_blocked_applications, blocked_apps
            )
        await coordinator.async_request_refresh()

    def _one_network(target_network) -> EeroNetwork:
        """The single network a reservation write targets, or a validation error."""
        try:
            return select_one(
                _validate_network(target_network=target_network),
                "network",
                "name one in target_network",
            )
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err

    async def async_set_reservation(service):
        """Create exactly one DHCP reservation."""
        network = _one_network(service.data[ATTR_TARGET_NETWORK])
        try:
            mac = normalize_mac(service.data[ATTR_MAC])
            ip = validate_reservation_ip(
                service.data[ATTR_IP], network.lan_subnet, network.lan_gateway_ip
            )
            name = clean_reservation_name(service.data[ATTR_NAME])
            check_reservation_is_new(network.reservations, mac, ip)
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err
        try:
            await hass.async_add_executor_job(
                network.create_reservation, mac, ip, name
            )
        except EeroException as err:
            raise HomeAssistantError(
                f"Eero did not accept the reservation for {mac}: {err}"
            ) from err
        await coordinator.async_request_refresh()

    async def async_delete_reservation(service):
        """Delete exactly one DHCP reservation, the one for the given MAC."""
        network = _one_network(service.data[ATTR_TARGET_NETWORK])
        try:
            mac = normalize_mac(service.data[ATTR_MAC])
            reservation = find_reservation(network.reservations, mac)
            if reservation is None:
                raise ValueError(f"{mac} has no reservation on {network.name}")
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err
        try:
            await hass.async_add_executor_job(
                network.delete_reservation, reservation
            )
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err
        except EeroException as err:
            raise HomeAssistantError(
                f"Eero did not delete the reservation for {mac}: {err}"
            ) from err
        await coordinator.async_request_refresh()

    def _validate_network(target_network: str):
        return [
            network
            for network in coordinator.data.networks
            if any(
                [
                    not target_network,
                    network.id in target_network,
                    network.name in target_network,
                ]
            )
        ]

    def _validate_profile(target_profile: str, target_network: str):
        validated_profile = []
        for network in _validate_network(target_network=target_network):
            validated_profile.extend(
                profile
                for profile in network.profiles
                if any(
                    [
                        not target_profile,
                        profile.id in target_profile,
                        profile.name in target_profile,
                    ]
                )
            )
        return validated_profile

    if [
        profile
        for resources in conf_resources.values()
        for profile in resources[CONF_PROFILES]
    ]:
        hass.services.async_register(
            DOMAIN,
            SERVICE_SET_BLOCKED_APPS,
            async_set_blocked_apps,
            schema=SET_BLOCKED_APPS_SCHEMA,
        )

    hass.services.async_register(
        DOMAIN,
        SERVICE_SET_RESERVATION,
        async_set_reservation,
        schema=SET_RESERVATION_SCHEMA,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_DELETE_RESERVATION,
        async_delete_reservation,
        schema=DELETE_RESERVATION_SCHEMA,
    )

    for network in coordinator.data.networks:
        if network.id in conf_networks:
            device_registry.async_get_or_create(
                config_entry_id=config_entry.entry_id,
                identifiers={(DOMAIN, network.id)},
                manufacturer=MANUFACTURER,
                name=network.name,
                model=MODEL_NETWORK,
            )

    await hass.config_entries.async_forward_entry_setups(config_entry, PLATFORMS)

    return True



async def async_remove_config_entry_device(
    hass: HomeAssistant, config_entry: ConfigEntry, device_entry: dr.DeviceEntry
) -> bool:
    """Let Home Assistant delete a client device from its device page.

    Without this hook the delete button is refused ("Config entry does not
    support device removal"), and dead clients (a box whose wifi was turned
    off, a phone that never came back) stay forever with their 8 entities each,
    logged by the recorder every poll. The rule itself is in device_removal.py.
    """
    entry_data = hass.data.get(DOMAIN, {}).get(config_entry.entry_id)
    if entry_data is None:
        return False
    coordinator = entry_data[DATA_COORDINATOR]
    connected: set[str] = set()
    for network in coordinator.data.networks:
        if network is None:
            continue
        for client in network.clients:
            if client is not None and client.connected and client.id:
                connected.add(client.id)
    return can_remove_device(
        device_entry.model,
        device_entry.identifiers,
        DOMAIN,
        (MODEL_CLIENT_WIRED, MODEL_CLIENT_WIRELESS),
        connected,
    )


async def async_unload_entry(hass: HomeAssistant, config_entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(
        config_entry, PLATFORMS
    )
    if unload_ok:
        entry_data = hass.data[DOMAIN].pop(config_entry.entry_id)
        entry_data[DATA_UPDATE_LISTENER]()
        await hass.async_add_executor_job(entry_data[DATA_API].session.close)

    return unload_ok


async def async_update_listener(hass: HomeAssistant, config_entry: ConfigEntry) -> None:
    """Reload when the options change, or when a new session arrives from a flow.

    Home Assistant fires update listeners on any change to the entry, data
    included, and a refreshed session token is written back to the entry data
    on every rotation. Rebuilding every entity in the house for that would
    reset the device trackers' consider_home clocks, close a session an
    executor thread is still using, and start a second poll on top of the one
    in flight. The token this integration persisted itself is the one the
    running API object already holds, so it is the one change that needs no
    reload; a token that arrived from the reauth flow does not match, and does.
    """
    entry_data = hass.data.get(DOMAIN, {}).get(config_entry.entry_id)
    if entry_data is None:
        return
    options = dict(config_entry.options)
    if all(
        [
            options == entry_data[DATA_OPTIONS],
            config_entry.data.get(CONF_USER_TOKEN) == entry_data[DATA_API].user_token,
        ]
    ):
        return
    entry_data[DATA_OPTIONS] = options
    await hass.config_entries.async_reload(config_entry.entry_id)


class EeroEntity(CoordinatorEntity):
    """Representation of an Eero entity."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: DataUpdateCoordinator,
        network_id: str,
        resource_id: str,
        description: EeroEntityDescription,
        miscellaneous: dict[str, Any],
    ) -> None:
        """Initialize device."""
        super().__init__(coordinator)
        self.network_id = network_id
        self.resource_id = resource_id
        self.entity_description = description
        self.prefix_network_name = miscellaneous[CONF_PREFIX_NETWORK_NAME]
        self.suffix_connection_type = miscellaneous[CONF_SUFFIX_CONNECTION_TYPE]

    @property
    def network(self) -> EeroNetwork | None:
        """Return the network for this entity, or None if it is no longer reported."""
        if (data := self.coordinator.data) is None:
            return None
        for network in data.networks:
            if network.id == self.network_id:
                return network
        return None

    @property
    def resource(self) -> EeroResource | None:
        """Return the resource for this entity, or None if it is no longer reported."""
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
        """Return True if the coordinator succeeded and this resource still exists."""
        return bool(
            self.coordinator.last_update_success
            and self.network is not None
            and self.resource is not None
        )

    @property
    def unique_id(self) -> str:
        """Return a unique ID.

        Built from the configured IDs rather than from live data, so a resource
        that is missing at registration time cannot inherit the network's ID.
        """
        if self.resource_id is None:
            return f"{self.network_id}-{self.entity_description.key}"
        return f"{self.network_id}-{self.resource_id}-{self.entity_description.key}"

    @property
    def network_device(self) -> dr.DeviceEntry | None:
        """Return the registry entry for this entity's network device."""
        if (config_entry := self.coordinator.config_entry) is None:
            return None
        registry = dr.async_get(self.coordinator.hass)
        return registry.async_get_device_by_identifier(
            (DOMAIN, self.network_id), config_entry.entry_id
        )

    @property
    def device_info(self) -> dr.DeviceInfo | None:
        """Return device specific attributes.

        None rather than the network's device: attaching to the wrong device
        is permanent, because Home Assistant reads this once at registration.
        Entities are only built from live resources, so this is unreachable in
        practice.
        """
        if self.resource is None:
            return None
        name = self.resource.name
        if self.resource.is_network:
            model = MODEL_NETWORK
        elif self.resource.is_backup_network:
            model = MODEL_BACKUP_NETWORK
        elif self.resource.is_eero:
            model = self.resource.model
        elif self.resource.is_profile:
            model = MODEL_PROFILE
        elif self.resource.is_client:
            model = (
                MODEL_CLIENT_WIRELESS if self.resource.wireless else MODEL_CLIENT_WIRED
            )
            if self.suffix_connection_type:
                name = self.resource.name_connection_type
        if self.prefix_network_name and not self.resource.is_network:
            name = f"{self.network.name} {name}"

        entry_type, suggested_area, sw_version, hw_version = (
            None,
            None,
            None,
            None,
        )
        if any(
            [
                self.resource.is_backup_network,
                self.resource.is_network,
                self.resource.is_profile,
            ]
        ):
            entry_type = dr.DeviceEntryType.SERVICE
        if self.resource.is_eero:
            suggested_area = self.resource.location
            sw_version = self.resource.os_version
            hw_version = self.resource.model_number
        device_info = dr.DeviceInfo(
            entry_type=entry_type,
            hw_version=hw_version,
            identifiers={(DOMAIN, self.resource.id)},
            manufacturer=MANUFACTURER,
            model=model,
            name=name,
            suggested_area=suggested_area,
            sw_version=sw_version,
        )
        if any(
            [
                self.resource.is_backup_network,
                self.resource.is_eero,
                self.resource.is_profile,
                self.resource.is_client,
            ]
        ):
            # The link to the network device is set as via_device_id, a device
            # registry ID; the identifier-tuple via_device is deprecated and is
            # removed in Home Assistant 2027.8. The key is left out entirely
            # when the network device cannot be found, because Home Assistant
            # raises on an unknown via_device_id and the platform then drops the
            # entity. async_setup_entry registers every configured network
            # before it forwards the platforms, so the lookup finds it.
            if (network_device := self.network_device) is not None:
                set_via_device_id(device_info, network_device.id)
        return device_info

    @property
    def name(self) -> str | None:
        """Return the entity portion of the name.

        has_entity_name is set, so Home Assistant prefixes the device name and
        this returns the short suffix only. None means the entity carries the
        device name alone.
        """
        name = self.entity_description.name
        if name is Undefined:
            return None
        return name


@dataclass
class EeroEntityDescription(EntityDescription):
    """A class that describes Eero entities."""

    extra_attrs: dict[str, Callable] | None = None
    premium_type: bool = False
    request_refresh: bool = True
    translation_key: str | None = "all"
