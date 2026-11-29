"""Dynamic tariff: weighted price against the real recorder statistics API."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from homeassistant.core import HomeAssistant

from custom_components.tariffy.coordinator import _get_weighted_price

SENSOR = "sensor.zaehler"
SPOT = "sensor.spot"


@pytest.fixture(autouse=True)
async def _notifications(recorder_mock):
    """The recorder has to start before hass; nothing else is needed here."""


async def test_real_recorder_statistics(hass: HomeAssistant):
    """End to end against the real recorder: imported hourly statistics in, weighted price out."""
    from homeassistant.components.recorder.models import StatisticMeanType
    from homeassistant.components.recorder.statistics import async_import_statistics
    from pytest_homeassistant_custom_component.components.recorder.common import (
        async_wait_recording_done,
    )

    start = datetime(2026, 7, 1, tzinfo=UTC)
    hours = [start + timedelta(hours=i) for i in range(3)]
    async_import_statistics(
        hass,
        {
            "source": "recorder",
            "statistic_id": SPOT,
            "unit_of_measurement": "EUR/kWh",
            "has_sum": False,
            "mean_type": StatisticMeanType.ARITHMETIC,
            "name": None,
            "unit_class": None,
        },
        [{"start": h, "mean": p, "min": p, "max": p} for h, p in zip(hours, (0.20, 0.40, 0.30))],
    )
    async_import_statistics(
        hass,
        {
            "source": "recorder",
            "statistic_id": SENSOR,
            "unit_of_measurement": "kWh",
            "has_sum": True,
            "mean_type": StatisticMeanType.NONE,
            "name": None,
            "unit_class": "energy",
        },
        # meter reading at the end of each hour: 10 kWh, then 1 kWh, then 1 kWh
        [
            {"start": start - timedelta(hours=1), "state": 100.0, "sum": 100.0},
            {"start": hours[0], "state": 110.0, "sum": 110.0},
            {"start": hours[1], "state": 111.0, "sum": 111.0},
            {"start": hours[2], "state": 112.0, "sum": 112.0},
        ],
    )
    await async_wait_recording_done(hass)

    result = await _get_weighted_price(hass, SPOT, SENSOR, start, start + timedelta(hours=3))
    assert result is not None
    assert result[0] == pytest.approx((10 * 0.20 + 1 * 0.40 + 1 * 0.30) / 12)
    assert result[1] == pytest.approx(1.0)

    # a price sensor with state_class total (Tibber for the Energy dashboard) has no mean,
    # only the state at the end of each hour
    tibber = "sensor.tibber_preis"
    async_import_statistics(
        hass,
        {
            "source": "recorder",
            "statistic_id": tibber,
            "unit_of_measurement": "EUR/kWh",
            "has_sum": True,
            "mean_type": StatisticMeanType.NONE,
            "name": None,
            "unit_class": None,
        },
        [{"start": h, "state": p, "sum": 0.0} for h, p in zip(hours, (0.30, 0.50, 0.40))],
    )
    await async_wait_recording_done(hass)
    result = await _get_weighted_price(hass, tibber, SENSOR, start, start + timedelta(hours=3))
    assert result is not None
    assert result[0] == pytest.approx((10 * 0.30 + 1 * 0.50 + 1 * 0.40) / 12)
