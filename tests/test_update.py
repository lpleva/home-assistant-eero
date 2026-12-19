"""Tests for the update loop's tolerance of partial responses (audit H4, H3)."""

from __future__ import annotations

import pytest

from helpers import FakeResponse, build_api, eero_api, fixture, ok

ACCOUNT = "/2.2/account"
NETWORK = "/2.2/networks/1234567"
DEVICES = f"{NETWORK}/devices"
PROFILES = f"{NETWORK}/profiles"
THREAD = f"{NETWORK}/thread"
BACKUP = f"{NETWORK}/backup_access_points"
RESERVATIONS = f"{NETWORK}/reservations"


def full_routes(devices=None, network=None) -> dict:
    """Return routes for a network that reports everything."""
    return {
        ACCOUNT: ok(fixture("account")),
        NETWORK: ok(network if network is not None else fixture("network")),
        THREAD: ok(fixture("thread")),
        DEVICES: ok(fixture("devices") if devices is None else devices),
        PROFILES: ok([]),
        BACKUP: ok([]),
        RESERVATIONS: ok([]),
    }


def test_update_reads_a_complete_network() -> None:
    """The happy path still assembles the account tree."""
    api = build_api(full_routes())

    account = api.update()
    network = account.networks[0]

    assert network.id == "1234567"
    assert network.name == "TestNetwork"
    assert network.thread_name == "eero-thread"
    assert sorted(client.name for client in network.clients) == [
        "Chloe iPad",
        "Office Printer",
    ]


def test_network_without_a_thread_resource(caplog) -> None:
    """A network with no Thread border router must not raise KeyError (H4)."""
    routes = {
        ACCOUNT: ok(fixture("account")),
        NETWORK: ok(fixture("network_no_thread")),
        DEVICES: ok(fixture("devices")),
        RESERVATIONS: ok([]),
    }
    api = build_api(routes)

    account = api.update()

    assert account.networks[0].name == "TestNetwork"
    assert account.networks[0].thread_enabled is None
    assert (THREAD not in [path for _, path in api.session.calls])


def test_network_missing_capabilities_updates_and_timezone() -> None:
    """Absent capability, updates and timezone blocks are all optional (H4)."""
    network = {
        "url": NETWORK,
        "name": "TestNetwork",
        "resources": {"devices": DEVICES},
    }
    api = build_api(
        {
            ACCOUNT: ok(fixture("account")),
            NETWORK: ok(network),
            DEVICES: ok([]),
            RESERVATIONS: ok([]),
        }
    )

    account = api.update()

    assert account.networks[0].target_firmware.os_version is None
    assert account.networks[0].firmware_history == []
    assert account.networks[0].preferred_update_hour is None


def test_network_entry_without_a_url_is_skipped() -> None:
    """A malformed networks entry is skipped, not fatal (H4)."""
    account_body = {"name": "Test Account", "networks": {"data": [{"name": "broken"}]}}
    api = build_api({ACCOUNT: ok(account_body)})

    account = api.update()

    assert account.networks == []
    assert api.session.calls == [("GET", ACCOUNT)]


def test_empty_account_response_raises() -> None:
    """A body with no networks member is a failed poll, not zero entities (N6)."""
    api = build_api({ACCOUNT: ok({})})

    with pytest.raises(eero_api.EeroException):
        api.update()


def test_null_account_response_raises() -> None:
    """Same for a 200 carrying no data at all (N6)."""
    api = build_api({ACCOUNT: ok(None)})

    with pytest.raises(eero_api.EeroException):
        api.update()


def test_update_raises_rather_than_returning_stale_data() -> None:
    """A failed poll must not quietly return the last good tree (C4)."""
    api = build_api(full_routes())
    api.update()
    assert api.data.networks

    api.session.routes[ACCOUNT] = [
        FakeResponse(
            {"meta": {"code": 500, "error": "error.internal"}},
            status_code=500,
            reason="Internal Server Error",
        )
    ]

    with pytest.raises(eero_api.EeroException):
        api.update()


def test_resource_that_disappears_between_polls() -> None:
    """A client removed from the Eero app is simply gone from resources (H3)."""
    api = build_api(full_routes())
    before = api.update().networks[0]
    client_id = "aa:bb:cc:dd:ee:ff"
    assert client_id in [resource.id for resource in before.resources]

    remaining = [
        device
        for device in fixture("devices")
        if device["mac"] != client_id
    ]
    api.session.routes[DEVICES] = [ok(remaining)]
    after = api.update().networks[0]

    ids = [resource.id for resource in after.resources]
    assert client_id not in ids
    assert "11:22:33:44:55:66" in ids


# --- upstream 0403fc5 and 15dd127: a network that comes back empty -----------

TWO_NETWORKS = {
    "name": "Test Account",
    "networks": {
        "count": 2,
        "data": [
            {"url": NETWORK, "name": "TestNetwork"},
            {"url": "/2.2/networks/7654321", "name": "Cabin"},
        ],
    },
}


@pytest.mark.parametrize("body", [None, {}, ["private-body-marker"]])
def test_network_with_an_empty_body_is_skipped(body, caplog) -> None:
    """R7: a null, empty or non-object network body is skipped, not built.

    The skip is logged at DEBUG with the network id, never the body.
    """
    routes = full_routes()
    routes[ACCOUNT] = ok(TWO_NETWORKS)
    routes["/2.2/networks/7654321"] = ok(body)
    api = build_api(routes)

    with caplog.at_level("DEBUG", logger="eero_api"):
        account = api.update()

    assert [network.id for network in account.networks] == ["1234567"]
    skipped = [
        record
        for record in caplog.records
        if "7654321" in record.getMessage() and "no data" in record.getMessage()
    ]
    assert skipped and all(record.levelname == "DEBUG" for record in skipped)
    assert "private-body-marker" not in caplog.text


def test_unconfigured_update_with_every_network_empty_returns_no_networks() -> None:
    """R7: with no networks configured (the config flow) an empty answer is not an error."""
    routes = full_routes()
    routes[NETWORK] = ok(None)
    api = build_api(routes)

    assert api.update().networks == []


def test_a_network_with_no_url_has_no_id_rather_than_raising() -> None:
    """R7: building an id from a None url returns None instead of AttributeError."""
    network = eero_api.network.EeroNetwork(api=None, account=None, data={})
    client = eero_api.client.EeroClient(api=None, network=network, data={})

    assert network.id is None
    assert client.id is None


def test_configured_network_that_comes_back_empty_fails_the_poll() -> None:
    """R8: networks configured and none came back raises EeroException.

    So the first refresh retries setup, and a later poll marks the entities
    unavailable, instead of setting up with half the data.
    """
    routes = full_routes()
    routes[NETWORK] = ok(None)
    api = build_api(routes)

    with pytest.raises(eero_api.EeroException):
        api.update({"1234567": eero_api.EeroUpdateConfig(get_devices=True)})


def test_configured_network_missing_from_the_account_fails_the_poll() -> None:
    """R8: the account no longer lists the configured network at all."""
    api = build_api(full_routes())

    with pytest.raises(eero_api.EeroException):
        api.update({"9999999": eero_api.EeroUpdateConfig(get_devices=True)})


def test_one_configured_network_back_is_enough() -> None:
    """R8 applies only when none comes back; one of two is a normal poll."""
    routes = full_routes()
    routes[ACCOUNT] = ok(TWO_NETWORKS)
    routes["/2.2/networks/7654321"] = ok(None)
    api = build_api(routes)

    account = api.update(
        {
            "1234567": eero_api.EeroUpdateConfig(get_devices=True),
            "7654321": eero_api.EeroUpdateConfig(get_devices=True),
        }
    )

    assert [network.id for network in account.networks] == ["1234567"]
