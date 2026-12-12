"""Home Assistant compatibility shims that need no Home Assistant import."""

from __future__ import annotations

from typing import Any


def set_via_device_id(device_info: Any, device_id: str) -> None:
    """Link a device info to its parent device by device registry id.

    From Home Assistant 2026.12 DeviceInfo is a dataclass and setting it like a
    dict (device_info["via_device_id"]) is deprecated, logged, and stops
    working in 2027.12; the attribute is the supported form. Up to 2026.11
    (the fork's minimum is 2025.2) DeviceInfo is a TypedDict, a plain dict with
    no attributes, so the key is the only form there. Chosen by the object's
    type, not by Home Assistant's version.
    """
    if isinstance(device_info, dict):
        device_info["via_device_id"] = device_id
    else:
        device_info.via_device_id = device_id
