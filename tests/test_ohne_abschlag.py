"""Electricity billed monthly by consumption (Tibber and co.): no instalment, monthly bill."""

from __future__ import annotations

from datetime import datetime

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

SENSOR = "sensor.zaehler"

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
}


def _tage_seit(tag: str) -> float:
    start = datetime.fromisoformat(tag).replace(tzinfo=dt_util.get_default_time_zone())
    return (dt_util.now() - start).total_seconds() / 86400


async def test_monthly_cost_and_forecast(setup_contract):
    # 100 kWh since 1 July (the patched statistics give the same start reading for every day)
    _, d = await setup_contract(STROM, latest=(1500.0, 1500.0), offset=(1400.0, 1400.0))
    tage = _tage_seit("2026-07-01")
    assert d["kosten_monat"] == pytest.approx(100 * 0.30 + 6.0 * tage / 31, abs=0.01)
    assert d["prognose_monat"] == pytest.approx(100 * 31 / tage * 0.30 + 6.0, abs=0.01)
    details = d["monat_details"]
    assert details["monat_ab"] == "2026-07-01"
    assert details["verbrauch_monat"] == pytest.approx(100.0)
    assert details["preis_methode"] == "vertrag"
    assert details["grundpreis_monat"] == pytest.approx(6.0)


async def test_no_instalment_figures(setup_contract):
    _, d = await setup_contract(STROM, latest=(1500.0, 1500.0), offset=(1400.0, 1400.0))
    assert d["ohne_abschlag"] is True
    assert d["abschlag"] is None
    for key in ("prognose_real", "guthaben_bisher", "abschlag_anpassung_empfohlen", "empfohlener_abschlag"):
        assert d.get(key) is None, key
    # the real cost so far stays
    assert d["kosten_bisher"] is not None


async def test_dynamic_price_of_the_month(setup_contract):
    data = {**STROM, "arbeitspreis_sensor": "sensor.spot", "arbeitspreis_aufschlag": 0.01}
    _, d = await setup_contract(
        data,
        latest=(1500.0, 1500.0),
        offset=(1400.0, 1400.0),
        average_price=0.28,
        weighted_price=(0.24, 1.0),
    )
    tage = _tage_seit("2026-07-01")
    assert d["monat_details"]["preis_methode"] == "verbrauchsgewichtet"
    assert d["monat_details"]["preis_monat"] == pytest.approx(0.25)
    assert d["kosten_monat"] == pytest.approx(100 * 0.25 + 6.0 * tage / 31, abs=0.01)


async def test_dynamic_price_falls_back_to_mean(setup_contract):
    data = {**STROM, "arbeitspreis_sensor": "sensor.spot"}
    _, d = await setup_contract(
        data, latest=(1500.0, 1500.0), offset=(1400.0, 1400.0), average_price=0.28, weighted_price=(0.24, 0.3)
    )
    assert d["monat_details"]["preis_methode"] == "mittelwert"
    assert d["monat_details"]["preis_monat"] == pytest.approx(0.28)


async def test_contract_starting_this_month(setup_contract):
    _, d = await setup_contract(
        {**STROM, "beginn": "2026-07-05"}, latest=(1500.0, 1500.0), offset=(1400.0, 1400.0)
    )
    tage = _tage_seit("2026-07-05")
    assert d["monat_details"]["monat_ab"] == "2026-07-05"
    assert d["monat_details"]["tage_gesamt"] == pytest.approx(27)
    # only the days with a contract carry the standing charge
    assert d["prognose_monat"] == pytest.approx(100 * 27 / tage * 0.30 + 6.0 * 27 / 31, abs=0.01)


async def test_no_forecast_in_the_first_hours(setup_contract):
    _, d = await setup_contract(
        STROM, today="2026-07-01", latest=(1401.0, 1401.0), offset=(1400.0, 1400.0)
    )
    if _tage_seit("2026-07-01") < 0.5:
        assert d["prognose_monat"] is None
        assert d["kosten_monat"] is not None


async def test_without_meter_no_monthly_figures(setup_contract):
    data = {k: v for k, v in STROM.items() if k != "verbrauch_sensor"}
    _, d = await setup_contract(data)
    assert d["kosten_monat"] is None
    assert d["prognose_monat"] is None


async def test_flag_only_for_single_register_electricity(setup_contract):
    data = {
        **STROM,
        "sparte": "electricity_ht_nt",
        "abschlag": 40.0,
        "verbrauch_sensor_nt": "sensor.zaehler_nt",
        "arbeitspreis_nt": 0.20,
    }
    _, d = await setup_contract(data, latest=(1500.0, 1500.0), offset=(1400.0, 1400.0))
    assert d["ohne_abschlag"] is False
    assert d["abschlag"] == pytest.approx(40.0)
    assert d["kosten_monat"] is None


async def test_without_flag_nothing_changes(setup_contract):
    data = {**STROM, "ohne_abschlag": False, "abschlag": 40.0}
    _, d = await setup_contract(data, latest=(1500.0, 1500.0), offset=(1400.0, 1400.0))
    assert d["abschlag"] == pytest.approx(40.0)
    assert d["prognose_real"] is not None
    assert d["kosten_monat"] is None


async def test_entities(hass: HomeAssistant, setup_contract):
    entry, _ = await setup_contract(STROM, latest=(1500.0, 1500.0), offset=(1400.0, 1400.0))
    registry = er.async_get(hass)
    keys = {
        e.unique_id.removeprefix(f"{entry.entry_id}_")
        for e in er.async_entries_for_config_entry(registry, entry.entry_id)
        if e.domain == "sensor"
    }
    assert {"kosten_monat", "prognose_monat", "kosten_bisher"} <= keys
    assert not keys & {"abschlag", "jahreskosten", "prognose_real", "guthaben_bisher", "empfohlener_abschlag", "abschlag_anpassung_empfohlen"}

    entity_id = registry.async_get_entity_id("sensor", "tariffy", f"{entry.entry_id}_prognose_monat")
    state = hass.states.get(entity_id)
    assert state.attributes["unit_of_measurement"] == hass.config.currency
    assert state.attributes["preis_methode"] == "vertrag"


async def test_entities_with_instalment(hass: HomeAssistant, setup_contract):
    entry, _ = await setup_contract(
        {**STROM, "ohne_abschlag": False, "abschlag": 40.0}, latest=(1500.0, 1500.0), offset=(1400.0, 1400.0)
    )
    registry = er.async_get(hass)
    keys = {
        e.unique_id.removeprefix(f"{entry.entry_id}_")
        for e in er.async_entries_for_config_entry(registry, entry.entry_id)
    }
    assert "abschlag" in keys
    assert not keys & {"kosten_monat", "prognose_monat"}
