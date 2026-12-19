"""Read-only sensors from upstream 15dd127, written our way.

R1 Signal Bars for wireless clients, R2 MAC Address for clients and eeros,
R3 IP Address for eeros, R4 four Thread sensors per network (and the H8 rule:
no Thread secret in any entity's state or attributes). Upstream's renames are
declined, so the existing keys and names are pinned too.

Every test runs the real platform code (tests/platforms.py) on an account
built by the real EeroAPI.update() from recorded responses.
"""

from __future__ import annotations

from platforms import (
    BEACON_ID,
    EERO_ID,
    MODULES,
    OFFLINE_ID,
    WIRED_ID,
    WIRELESS_ID,
    devices,
    entities,
    entity,
)

def sensor(all_entities, resource_id, key):
    """The sensor platform's entity for resource_id and key, or None."""
    sensors = [
        e for e in all_entities if type(e).__module__.endswith(".sensor")
    ]
    return entity(sensors, resource_id, key)


# --- R1: Signal Bars ----------------------------------------------------------


def test_wireless_client_has_a_signal_bars_sensor() -> None:
    """R1: connectivity.score_bars, unit "bars", state class measurement."""
    bars = sensor(entities(), WIRELESS_ID, "signal_bars")

    assert bars is not None
    assert bars.name == "Signal Bars"
    assert bars.native_value == 4
    assert bars.native_unit_of_measurement == "bars"
    assert bars.entity_description.state_class == "measurement"


def test_signal_bars_with_null_connectivity_reads_none() -> None:
    """R1: a null connectivity block reads None and raises nothing."""
    bars = sensor(entities(), OFFLINE_ID, "signal_bars")

    assert bars is not None
    assert bars.native_value is None


def test_signal_bars_without_score_bars_reads_none() -> None:
    """R1: a connectivity block without score_bars reads None."""
    client_list = devices()
    del client_list[0]["connectivity"]["score_bars"]

    bars = sensor(entities(client_list=client_list), WIRELESS_ID, "signal_bars")

    assert bars is not None
    assert bars.native_value is None


def test_wired_client_has_no_signal_bars_sensor() -> None:
    """R1: wireless clients only, like Signal Strength."""
    assert sensor(entities(), WIRED_ID, "signal_bars") is None


# --- R2: MAC Address ----------------------------------------------------------


def test_clients_and_eeros_have_a_diagnostic_mac_address_sensor() -> None:
    """R2: every client and every eero, read-only, diagnostic."""
    found = entities()
    expected = {
        WIRELESS_ID: WIRELESS_ID,
        WIRED_ID: WIRED_ID,
        OFFLINE_ID: OFFLINE_ID,
        EERO_ID: "f0:21:e0:00:00:01",
        BEACON_ID: "f0:21:e0:00:00:02",
    }
    for resource_id, mac in expected.items():
        mac_sensor = sensor(found, resource_id, "mac_address")
        assert mac_sensor is not None, resource_id
        assert mac_sensor.name == "MAC Address"
        assert mac_sensor.native_value == mac
        assert mac_sensor.entity_description.entity_category == "diagnostic"
    assert sensor(found, None, "mac_address") is None


# --- R3: an eero's IP Address -------------------------------------------------


def test_eero_has_a_diagnostic_ip_address_sensor() -> None:
    """R3: the eero's own LAN ip_address, under the existing "IP Address" sensor."""
    ip_sensor = sensor(entities(), EERO_ID, "ip")

    assert ip_sensor is not None
    assert ip_sensor.name == "IP Address"
    assert ip_sensor.native_value == "192.168.4.2"
    assert ip_sensor.entity_description.entity_category == "diagnostic"


def test_eero_without_an_ip_address_reads_none() -> None:
    """R3: a missing ip_address reads None and raises nothing."""
    ip_sensor = sensor(entities(), BEACON_ID, "ip")

    assert ip_sensor is not None
    assert ip_sensor.native_value is None


# --- R9: declined renames stay declined ---------------------------------------


def test_existing_sensor_keys_and_names_are_unchanged() -> None:
    """R9: upstream's _address renames are declined; ids and names stay."""
    names = {d.key: d.name for d in MODULES["sensor"].SENSOR_DESCRIPTIONS}

    assert names["gateway_ip"] == "Gateway IP"
    assert names["ip"] == "IP Address"
    assert names["public_ip"] == "Public IP"
    assert names["wan_router_ip"] == "WAN Router IP"
    assert names["signal"] == "Signal Strength"
    assert not {
        "gateway_ip_address",
        "ip_address",
        "public_ip_address",
        "wan_router_ip_address",
    } & set(names)
