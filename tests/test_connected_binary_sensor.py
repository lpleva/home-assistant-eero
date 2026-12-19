"""The Connected binary sensor's wireless attributes (upstream 15dd127, R6).

A wireless-only attribute whose value is None is left out, and operating_band
is published only when the frequency is known (it used to read "None None").
The attribute keeps its name; upstream's rename to band is declined.
"""

from __future__ import annotations

from platforms import devices, entities, entity


# --- R6: the Connected binary sensor's wireless attributes --------------------


def connected(client_list) -> dict:
    """The Connected binary sensor's attributes for the first client."""
    found = entities(client_list=client_list)
    binary = [e for e in found if type(e).__module__.endswith(".binary_sensor")]
    return entity(binary, client_list[0]["mac"], "connected").extra_state_attributes


def test_connected_wireless_attributes_when_everything_is_known() -> None:
    """R6: the attribute keeps the name operating_band."""
    attrs = connected(devices())

    assert attrs == {
        "bandwidth_receive": "80 MHz",
        "bandwidth_transmit": "40 MHz",
        "channel": 36,
        "operating_band": "5 GHz",
    }


def test_unknown_band_is_left_out_not_none_none() -> None:
    """R6: no frequency, no operating_band (it used to read "None None")."""
    client_list = devices()
    client_list[0]["interface"] = None

    attrs = connected(client_list)

    assert "operating_band" not in attrs
    assert attrs["channel"] == 36


def test_none_wireless_attributes_are_left_out() -> None:
    """R6: a wireless-only attribute whose value is None is not published."""
    client_list = devices()
    client_list[0]["connectivity"] = None
    del client_list[0]["channel"]

    attrs = connected(client_list)

    assert attrs == {"operating_band": "5 GHz"}
    assert None not in attrs.values()


def test_frequency_without_a_unit_is_published_alone() -> None:
    """R6: a frequency with no unit reads "5", never "5 None"."""
    client_list = devices()
    client_list[0]["interface"] = {"frequency": "5"}

    assert connected(client_list)["operating_band"] == "5"
