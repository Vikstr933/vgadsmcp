from copy import deepcopy

import pytest
from pydantic import ValidationError

from ads_mcp.meta_ad_specs import Targeting
from ads_mcp.meta_targeting import matches, merge
from ads_mcp.write_policy import WriteBlocked

CITY = {"key": "123", "radius": 17, "distance_unit": "kilometer"}
BASE = {"geo_locations": {"countries": ["SE"]}}


def test_original_audience_and_or_group_on_create():
    wanted = merge(
        {},
        Targeting(countries=["SE"], interest_ids=["2", "1", "1"], age_min=35),
        creating=True,
    )
    assert wanted["targeting_automation"] == {"advantage_audience": 0}
    assert wanted["flexible_spec"] == [{"interests": [{"id": "2"}, {"id": "1"}]}]
    assert "interests" not in wanted
    actual = deepcopy(wanted)
    actual["flexible_spec"] = [{"interests": [{"id": "1", "name": "A"}, {"id": "2"}]}]
    assert matches(actual, wanted, creating=True)
    actual["flexible_spec"][0]["interests"].pop()
    assert not matches(actual, wanted, creating=True)


def test_expansion_edit_preserves_siblings_and_checks_explicit_off():
    before = {
        **BASE,
        "targeting_automation": {"advantage_audience": 1, "other": 1},
        "targeting_relaxation_types": {"custom_audience": 1, "lookalike": 1},
        "custom_audiences": [{"id": "33"}],
    }
    wanted = merge(
        before,
        Targeting(
            targeting_automation={"advantage_audience": 0},
            targeting_relaxation_types={"custom_audience": 0},
        ),
    )
    assert wanted["targeting_automation"] == {"advantage_audience": 0, "other": 1}
    assert wanted["targeting_relaxation_types"] == {
        "custom_audience": 0,
        "lookalike": 1,
    }
    assert before["targeting_relaxation_types"]["custom_audience"] == 1
    for field in ("targeting_automation", "targeting_relaxation_types"):
        assert not matches({**wanted, field: before[field]}, wanted, before)
        assert not matches(
            {k: v for k, v in wanted.items() if k != field}, wanted, before
        )


def test_no_silent_advantage_adjustments():
    advantage = {"advantage_audience": 1}
    assert (
        merge(BASE, Targeting(targeting_automation=advantage))["targeting_automation"]
        == advantage
    )
    with pytest.raises(WriteBlocked):
        merge(BASE, Targeting(targeting_automation=advantage, age_min=35))
    with pytest.raises(WriteBlocked):
        merge(
            {**BASE, "targeting_automation": advantage},
            Targeting(targeting_relaxation_types={"custom_audience": 0}),
        )


def test_city_only_and_exclusions():
    audience = Targeting(
        countries=[],
        cities=[CITY],
        excluded_countries=["NO"],
        excluded_cities=[{"key": "33"}],
    )
    wanted = merge(BASE, audience)
    assert wanted["geo_locations"] == {"cities": [CITY]}
    assert wanted["excluded_geo_locations"] == {
        "countries": ["NO"],
        "cities": [{"key": "33"}],
    }
    assert (
        merge({}, audience, creating=True)["geo_locations"] == wanted["geo_locations"]
    )
    actual = deepcopy(wanted)
    actual["geo_locations"]["cities"][0].update(
        country="SE", name="City", region_id="33"
    )
    assert matches(actual, wanted)
    actual["geo_locations"]["cities"][0]["radius"] += 1
    assert not matches(actual, wanted)
    cleared = merge(wanted, Targeting(excluded_countries=[], excluded_cities=[]))
    assert "excluded_geo_locations" not in cleared
    assert not matches(wanted, cleared, wanted)


@pytest.mark.parametrize(
    "data",
    [
        {"countries": []},
        {"cities": [CITY]},
        {"countries": [], "cities": [CITY, CITY]},
        {"excluded_countries": ["SE"]},
        {"countries": [], "cities": [CITY], "excluded_cities": [CITY]},
    ],
)
def test_no_implicit_geo_expansion_or_contradictions(data):
    with pytest.raises(WriteBlocked):
        merge(BASE, Targeting(**data))


@pytest.mark.parametrize(
    "data",
    [
        {"targeting_relaxation_types": {}},
        {"targeting_automation": {"advantage_audience": 2}},
        {"targeting_relaxation_types": {"custom_audience": True}},
        {"cities": [{"key": "33", "radius": 10}]},
        {"cities": [{"key": "city"}]},
    ],
)
def test_bad_input_rejected(data):
    with pytest.raises(ValidationError):
        Targeting(**data)


def test_never_flatten_compound_rules():
    complex_group = [{"interests": [{"id": "11"}]}, {"behaviors": [{"id": "22"}]}]
    before = {**BASE, "flexible_spec": complex_group}
    with pytest.raises(WriteBlocked):
        merge(before, Targeting(interest_ids=[]))
    assert merge(before, Targeting(age_min=20))["flexible_spec"] == complex_group
    simple = {**BASE, "flexible_spec": complex_group[:1]}
    cleared = merge(simple, Targeting(interest_ids=[]))
    assert not matches(simple, cleared, simple)
