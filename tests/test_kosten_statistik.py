"""Price from the supplier's cost statistic (e.g. Tibber's hourly totalCost)."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import pytest
from homeassistant.core import HomeAssistant

from custom_components.tariffy.coordinator import _get_price_from_costs, _preis_aus_kosten

SENSOR = "sensor.zaehler"
KOSTEN = "tibber:energy_totalcost_abc"
T0 = datetime(2026, 7, 1, tzinfo=UTC).timestamp()

STROM = {
    "sparte": "electricity",
    "anbieter": "Tibber",
    "arbeitspreis": 0.30,
    "grundpreis": 6.0,
    "abschlag": 0.0,
    "ohne_abschlag": True,
    "beginn": "2026-01-01",
    "verbrauch_sensor": SENSOR,
    "erinnerung_monate": "0",
    "kosten_statistik": KOSTEN,
}


def _rows(*werte):
    return [{"start": T0 + i * 3600, "change": w} for i, w in enumerate(werte)]


class TestPreisAusKosten:
    def test_total_cost_over_total_kwh(self):
        preis, abdeckung = _preis_aus_kosten(_rows(2.0, 0.5), _rows(4.0, 1.0))
        assert preis == pytest.approx(2.5 / 5.0)
        assert abdeckung == pytest.approx(1.0)

    def test_only_hours_the_supplier_already_reported(self):
        # the supplier lags behind: the third meter hour has no cost yet and is left out
        preis, abdeckung = _preis_aus_kosten(_rows(1.0, 1.0), _rows(2.0, 2.0, 50.0))
        assert preis == pytest.approx(0.5)
        assert abdeckung == pytest.approx(1.0)

    def test_coverage_counts_cost_hours_with_meter_value(self):
        _, abdeckung = _preis_aus_kosten(_rows(1.0, 1.0, 1.0, 1.0), _rows(2.0))
        assert abdeckung == pytest.approx(0.25)

    def test_hours_without_consumption_are_skipped(self):
        preis, _ = _preis_aus_kosten(_rows(1.0, 0.0), _rows(2.0, -300.0))
        assert preis == pytest.approx(0.5)

    @pytest.mark.parametrize(
        ("kosten", "verbrauch"),
        [([], _rows(1.0)), (_rows(1.0), []), (_rows(1.0), _rows(0.0)), (_rows(None), _rows(1.0))],
    )
    def test_nothing_to_divide(self, kosten, verbrauch):
        assert _preis_aus_kosten(kosten, verbrauch) is None


async def test_reads_both_statistics_and_converts_wh(hass: HomeAssistant):
    hass.states.async_set(SENSOR, "1000", {"unit_of_measurement": "Wh"})
    stats = {KOSTEN: _rows(1.5), SENSOR: _rows(3000.0)}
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
        patch("homeassistant.components.recorder.statistics.statistics_during_period", fake_stats),
    ):
        result = await _get_price_from_costs(
            hass, KOSTEN, SENSOR, datetime(2026, 7, 1, tzinfo=UTC), datetime(2026, 7, 2, tzinfo=UTC)
        )
    assert result[0] == pytest.approx(0.5)
    assert calls == [({KOSTEN, SENSOR}, "hour", {"change"})]


async def test_errors_return_none(hass: HomeAssistant):
    with patch("homeassistant.components.recorder.get_instance", side_effect=KeyError("recorder")):
        assert (
            await _get_price_from_costs(
                hass, KOSTEN, SENSOR, datetime(2026, 7, 1, tzinfo=UTC), datetime(2026, 7, 2, tzinfo=UTC)
            )
            is None
        )


async def test_cost_price_beats_price_sensor(setup_contract):
    data = {**STROM, "arbeitspreis_sensor": "sensor.spot", "arbeitspreis_aufschlag": 0.02}
    _, d = await setup_contract(
        data,
        latest=(1500.0, 1500.0),
        offset=(1400.0, 1400.0),
        average_price=0.28,
        price_stats=(0.28, 0.26),
        cost_price=(0.515, 0.99),
    )
    # the supplier's cost already contains its markup
    assert d["arbeitspreis"] == pytest.approx(0.515)
    assert d["arbeitspreis_abrechnung"] == pytest.approx(0.515)
    assert d["arbeitspreis_gewichtet"] == pytest.approx(0.28)
    assert d["monat_details"]["preis_methode"] == "abrechnung"
    assert d["monat_details"]["preis_monat"] == pytest.approx(0.515)


async def test_works_without_price_sensor(setup_contract):
    _, d = await setup_contract(
        STROM, latest=(1500.0, 1500.0), offset=(1400.0, 1400.0), cost_price=(0.5, 1.0)
    )
    assert d["arbeitspreis"] == pytest.approx(0.5)
    assert d["arbeitspreis_abrechnung"] == pytest.approx(0.5)
    assert d["monat_details"]["preis_methode"] == "abrechnung"


async def test_low_coverage_keeps_price_sensor(setup_contract):
    data = {**STROM, "arbeitspreis_sensor": "sensor.spot"}
    _, d = await setup_contract(
        data,
        latest=(1500.0, 1500.0),
        offset=(1400.0, 1400.0),
        average_price=0.28,
        price_stats=(0.28, 0.26),
        cost_price=(0.515, 0.5),
    )
    assert d["arbeitspreis_abrechnung"] is None
    assert d["arbeitspreis"] == pytest.approx(0.26)
    assert d["monat_details"]["preis_methode"] == "verbrauchsgewichtet"


async def test_without_meter_ignored(setup_contract):
    data = {k: v for k, v in STROM.items() if k != "verbrauch_sensor"}
    _, d = await setup_contract(data, cost_price=(0.5, 1.0))
    assert d["arbeitspreis"] == pytest.approx(0.30)
    assert d["arbeitspreis_abrechnung"] is None
