"""Dynamic tariff: unit price weighted by the consumption of each hour."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
from homeassistant.core import HomeAssistant

from custom_components.tariffy.coordinator import (
    _get_average_price,
    _get_weighted_price,
    _gewichteter_preis,
    _stundenpreis,
)

SENSOR = "sensor.zaehler"
SPOT = "sensor.spot"

STROM = {
    "sparte": "electricity",
    "anbieter": "Tibber",
    "arbeitspreis": 0.2977,
    "grundpreis": 5.99,
    "abschlag": 40.0,
    "beginn": "2026-01-01",
    "ende": "2026-12-31",
    "verbrauch_sensor": SENSOR,
    "erinnerung_monate": "0",
    "arbeitspreis_sensor": SPOT,
    "arbeitspreis_aufschlag": 0.0,
}

T0 = datetime(2026, 7, 1, tzinfo=UTC).timestamp()


def _preise(*werte: float) -> list[dict]:
    return [{"start": T0 + i * 3600, "mean": w} for i, w in enumerate(werte)]


def _verbrauch(*werte: float | None) -> list[dict]:
    return [{"start": T0 + i * 3600, "change": w} for i, w in enumerate(werte)]


class TestGewichteterPreis:
    def test_cheap_hours_with_high_consumption_lower_the_price(self):
        # 10 kWh at 0.20 (e.g. car charging at night), 1 kWh at 0.40 in the evening
        preis, abdeckung = _gewichteter_preis(_preise(0.20, 0.40), _verbrauch(10.0, 1.0))
        assert preis == pytest.approx((10 * 0.20 + 1 * 0.40) / 11)
        assert abdeckung == pytest.approx(1.0)

    def test_equal_consumption_gives_plain_average(self):
        preis, _ = _gewichteter_preis(_preise(0.20, 0.40), _verbrauch(1.0, 1.0))
        assert preis == pytest.approx(0.30)

    def test_coverage_counts_hours_with_a_consumption_entry(self):
        preis, abdeckung = _gewichteter_preis(_preise(0.20, 0.30, 0.40, 0.50), _verbrauch(1.0))
        assert preis == pytest.approx(0.20)
        assert abdeckung == pytest.approx(0.25)

    def test_negative_changes_are_ignored(self):
        # a meter swap shows up as a negative change, it is no consumption
        preis, abdeckung = _gewichteter_preis(_preise(0.20, 0.40), _verbrauch(2.0, -500.0))
        assert preis == pytest.approx(0.20)
        assert abdeckung == pytest.approx(1.0)

    def test_hours_without_price_are_skipped(self):
        verbrauch = [*_verbrauch(1.0), {"start": T0 + 99 * 3600, "change": 50.0}]
        preis, _ = _gewichteter_preis(_preise(0.25), verbrauch)
        assert preis == pytest.approx(0.25)

    def test_datetime_starts_are_understood(self):
        start = datetime(2026, 7, 1, tzinfo=UTC)
        preis, _ = _gewichteter_preis(
            [{"start": start, "mean": 0.3}], [{"start": start + timedelta(0), "change": 2.0}]
        )
        assert preis == pytest.approx(0.3)

    def test_price_sensor_without_mean_uses_hourly_state(self):
        # e.g. Tibber's price sensor for the Energy dashboard: state_class total, no mean
        preise = [{"start": T0, "mean": None, "state": 0.20}, {"start": T0 + 3600, "state": 0.40}]
        preis, _ = _gewichteter_preis(preise, _verbrauch(3.0, 1.0))
        assert preis == pytest.approx((3 * 0.20 + 1 * 0.40) / 4)

    @pytest.mark.parametrize(
        ("preise", "verbrauch"),
        [
            ([], _verbrauch(1.0)),
            (_preise(0.3), []),
            (_preise(0.3), _verbrauch(0.0)),
            (_preise(0.3), _verbrauch(None)),
        ],
    )
    def test_nothing_to_weigh(self, preise, verbrauch):
        assert _gewichteter_preis(preise, verbrauch) is None


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        ({"mean": 0.3, "state": 0.5}, 0.3),
        ({"mean": None, "state": 0.5}, 0.5),
        ({"state": 0}, 0.0),
        ({}, None),
    ],
)
def test_stundenpreis_prefers_mean(entry, expected):
    assert _stundenpreis(entry) == expected


def _fake_recorder(stats, calls=None):
    def fake_stats(_hass, _start, _end, statistic_ids, period, units, types):
        if calls is not None:
            calls.append((statistic_ids, period, types))
        return stats

    instance = MagicMock()

    async def run(job):
        return job()

    instance.async_add_executor_job = run
    return (
        patch("homeassistant.components.recorder.get_instance", return_value=instance),
        patch("homeassistant.components.recorder.statistics.statistics_during_period", fake_stats),
    )


class TestGetAveragePrice:
    START = datetime(2026, 7, 1, tzinfo=UTC)
    END = datetime(2026, 7, 2, tzinfo=UTC)

    async def test_state_fallback_only_when_asked(self, hass: HomeAssistant):
        stats = {SPOT: [{"start": T0, "state": 0.20}, {"start": T0 + 3600, "state": 0.40}]}
        calls = []
        a, b = _fake_recorder(stats, calls)
        with a, b:
            ohne = await _get_average_price(hass, SPOT, self.START, self.END)
            mit = await _get_average_price(hass, SPOT, self.START, self.END, stand_als_ersatz=True)
        assert ohne is None
        assert mit == pytest.approx(0.30)
        assert [c[2] for c in calls] == [{"mean"}, {"mean", "state"}]


class TestGetWeightedPrice:
    async def test_reads_both_sensors_and_converts_wh(self, hass: HomeAssistant):
        hass.states.async_set(SENSOR, "1000", {"unit_of_measurement": "Wh"})
        stats = {SPOT: _preise(0.20, 0.40), SENSOR: _verbrauch(3000.0, 1000.0)}
        calls = []

        def fake_stats(_hass, _start, _end, statistic_ids, period, units, types):
            calls.append((statistic_ids, period, types))
            return stats

        instance = MagicMock()

        async def run(job):
            return job()

        instance.async_add_executor_job = run
        with (
            patch("homeassistant.components.recorder.get_instance", return_value=instance),
            patch(
                "homeassistant.components.recorder.statistics.statistics_during_period",
                fake_stats,
            ),
        ):
            result = await _get_weighted_price(
                hass, SPOT, SENSOR, datetime(2026, 7, 1, tzinfo=UTC), datetime(2026, 7, 2, tzinfo=UTC)
            )
        assert result[0] == pytest.approx((3 * 0.20 + 1 * 0.40) / 4)
        assert result[1] == pytest.approx(1.0)
        assert calls == [({SPOT, SENSOR}, "hour", {"mean", "state", "change"})]

    async def test_errors_return_none(self, hass: HomeAssistant):
        with patch(
            "homeassistant.components.recorder.get_instance", side_effect=KeyError("recorder")
        ):
            assert (
                await _get_weighted_price(
                    hass, SPOT, SENSOR, datetime(2026, 7, 1, tzinfo=UTC), datetime(2026, 7, 2, tzinfo=UTC)
                )
                is None
            )


class TestCoordinator:
    async def test_weighted_price_replaces_average(self, setup_contract):
        _, d = await setup_contract(
            {**STROM, "arbeitspreis_aufschlag": 0.02},
            average_price=0.30,
            weighted_price=(0.24, 0.97),
            sensor_states={SPOT: "0.31"},
        )
        assert d["arbeitspreis"] == pytest.approx(0.26)
        assert d["arbeitspreis_methode"] == "verbrauchsgewichtet"
        assert d["arbeitspreis_mittel"] == pytest.approx(0.32)
        assert d["arbeitspreis_abdeckung"] == pytest.approx(0.97)

    async def test_weighted_price_feeds_costs_so_far(self, setup_contract):
        _, d = await setup_contract(
            STROM,
            today="2026-07-01",
            latest=(1000.0, 1000.0),
            offset=(0.0, 0.0),
            average_price=0.30,
            weighted_price=(0.25, 1.0),
        )
        monate = (datetime(2026, 7, 1) - datetime(2026, 1, 1)).days / 30.44
        assert d["kosten_bisher"] == pytest.approx(1000 * 0.25 + 5.99 * monate, abs=0.01)

    async def test_low_coverage_keeps_average(self, setup_contract):
        _, d = await setup_contract(STROM, average_price=0.30, weighted_price=(0.24, 0.5))
        assert d["arbeitspreis"] == pytest.approx(0.30)
        assert d["arbeitspreis_methode"] == "mittelwert"
        assert d["arbeitspreis_abdeckung"] == pytest.approx(0.5)

    async def test_without_meter_keeps_average(self, setup_contract):
        data = {k: v for k, v in STROM.items() if k != "verbrauch_sensor"}
        _, d = await setup_contract(data, average_price=0.30, weighted_price=(0.24, 1.0))
        assert d["arbeitspreis"] == pytest.approx(0.30)
        assert d["arbeitspreis_methode"] == "mittelwert"

    async def test_without_history_keeps_manual_price(self, setup_contract):
        _, d = await setup_contract(STROM, average_price=None, weighted_price=(0.24, 1.0))
        assert d["arbeitspreis"] == pytest.approx(0.2977)
        assert d["arbeitspreis_methode"] == "fest"
        assert d["arbeitspreis_mittel"] is None

    async def test_dual_tariff_is_not_weighted(self, setup_contract):
        data = {
            **STROM,
            "sparte": "electricity_ht_nt",
            "verbrauch_sensor_nt": "sensor.zaehler_nt",
            "arbeitspreis_nt": 0.20,
        }
        _, d = await setup_contract(data, average_price=0.30, weighted_price=(0.24, 1.0))
        assert d["arbeitspreis_methode"] == "mittelwert"

    async def test_fixed_tariff_has_no_method(self, setup_contract):
        data = {k: v for k, v in STROM.items() if not k.startswith("arbeitspreis_")}
        _, d = await setup_contract(data)
        assert d["arbeitspreis_methode"] is None

