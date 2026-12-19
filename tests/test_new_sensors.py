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
    THREAD_SECRETS,
    WIRED_ID,
    WIRELESS_ID,
    devices,
    entities,
    entity,
    network_body,
    snapshot,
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


# --- R4: Thread sensors and H8 ------------------------------------------------

THREAD_SENSORS = {
    "thread_channel": ("Thread Channel", 15),
    "thread_name": ("Thread Network Name", "eero-thread"),
    "thread_pan_id": ("Thread PAN ID", "0x1a2b"),
    "thread_xpan_id": ("Thread Extended PAN ID", "dead00beef00cafe"),
}


def test_network_has_four_diagnostic_thread_sensors() -> None:
    """R4: channel, network name, PAN ID and extended PAN ID."""
    found = entities()
    for key, (name, value) in THREAD_SENSORS.items():
        thread_sensor = sensor(found, None, key)
        assert thread_sensor is not None, key
        assert thread_sensor.name == name
        assert thread_sensor.native_value == value
        assert thread_sensor.entity_description.entity_category == "diagnostic"


def test_thread_sensors_match_the_thread_switch_attributes() -> None:
    """R4: the sensors carry the same data the Thread switch already shows."""
    found = entities()
    switch = entity(found, None, "thread_enabled")
    attrs = switch.extra_state_attributes

    assert sensor(found, None, "thread_channel").native_value == attrs["channel"]
    assert sensor(found, None, "thread_name").native_value == attrs["thread_network_name"]
    assert sensor(found, None, "thread_pan_id").native_value == attrs["pan_id"]
    assert sensor(found, None, "thread_xpan_id").native_value == attrs["extended_pan_id"]


def test_a_network_without_thread_gets_no_thread_sensors() -> None:
    """No Thread resource: no four sensors that could only ever read unknown."""
    body = network_body()
    del body["resources"]["thread"]
    found = entities(network=body)

    for key in THREAD_SENSORS:
        assert sensor(found, None, key) is None


def test_a_null_thread_body_raises_nothing() -> None:
    """The thread GET can answer null; the sensors read None instead of raising."""
    found = entities(thread=None)

    switch = entity(found, None, "thread_enabled")
    assert switch is not None
    assert not switch.is_on
    for key in THREAD_SENSORS:
        thread_sensor = sensor(found, None, key)
        assert thread_sensor is not None, key
        assert thread_sensor.native_value is None


def test_no_thread_secret_in_any_entity_state_or_attribute() -> None:
    """H8: the master key, commissioning credential and dataset appear nowhere.

    Every property of every entity of every platform is read, state and
    attributes alike, and checked by key name and by value.
    """
    found = entities()
    assert found
    for item in found:
        values = snapshot(item)
        attributes = values.get("extra_state_attributes") or {}
        for secret_key, secret_value in THREAD_SECRETS.items():
            assert secret_key not in attributes, (item.unique_id, secret_key)
            assert secret_value not in repr(values), (item.unique_id, secret_key)
        # The attribute name the Thread switch used for the master key before
        # the audit removed it (H8); checked by name since it carried no
        # separate value of its own.
        assert "thread_network_key" not in attributes, item.unique_id


def test_no_sensor_description_reads_a_thread_secret() -> None:
    """H8, at the source: no sensor key is a Thread secret property."""
    keys = {d.key for d in MODULES["sensor"].SENSOR_DESCRIPTIONS}

    assert not keys & {
        "thread_master_key",
        "thread_commissioning_credential",
        "thread_active_operational_dataset",
    }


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
