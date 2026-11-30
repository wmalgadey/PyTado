"""Enum fields in the models: known values, unknown values and str compatibility."""

from PyTado.models.home import AirComfort
from PyTado.models.line_x.device import Device
from PyTado.types import AirFreshness, HumidityLevel, MountingState, TemperatureLevel

AIR_COMFORT = {
    "freshness": {"value": "FAIR", "lastOpenWindow": "2026-11-30T08:00:00Z"},
    "comfort": [
        {"roomId": 1, "temperatureLevel": "COMFY", "humidityLevel": "HUMID"},
        {"roomId": 2},
    ],
}


def _device(mounting_state: str) -> dict:
    return {
        "serialNumber": "VA0000000001",
        "type": "VA04",
        "firmwareVersion": "243.1",
        "connection": {"state": "CONNECTED"},
        "mountingState": mounting_state,
    }


def test_air_comfort_known_values() -> None:
    air = AirComfort.model_validate(AIR_COMFORT)

    assert air.freshness.value is AirFreshness.FAIR
    assert air.comfort[0].temperature_level is TemperatureLevel.COMFY
    assert air.comfort[0].humidity_level is HumidityLevel.HUMID
    assert air.comfort[1].temperature_level is None


def test_enum_fields_still_compare_equal_to_str() -> None:
    """Code written against the former str fields keeps working."""
    air = AirComfort.model_validate(AIR_COMFORT)

    assert air.freshness.value == "FAIR"
    assert str(air.comfort[0].humidity_level) == "HUMID"
    assert isinstance(air.freshness.value, str)


def test_unknown_values_are_kept_instead_of_failing() -> None:
    data = {
        "freshness": {"value": "SOMETHING_NEW", "lastOpenWindow": "2026-11-30T08:00:00Z"},
        "comfort": [{"roomId": 1, "temperatureLevel": "FREEZING"}],
    }

    air = AirComfort.model_validate(data)

    assert air.freshness.value == "SOMETHING_NEW"
    assert isinstance(air.freshness.value, AirFreshness)
    assert air.comfort[0].temperature_level == "FREEZING"


def test_mounting_state() -> None:
    assert Device.model_validate(_device("CALIBRATED")).mounting_state is MountingState.CALIBRATED

    unknown = Device.model_validate(_device("UNMOUNTED")).mounting_state
    assert unknown == "UNMOUNTED"
    assert isinstance(unknown, MountingState)


def test_unknown_member_keeps_its_string_value() -> None:
    """An unknown member is the string it came from, not an empty string."""
    import json

    from PyTado.types import HvacMode

    mode = HvacMode("SOME_NEW_MODE")

    assert mode == "SOME_NEW_MODE"
    assert mode.value == "SOME_NEW_MODE"
    assert json.dumps(mode) == '"SOME_NEW_MODE"'
