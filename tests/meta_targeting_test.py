import unittest

from ads_mcp import meta_targeting as targeting

APPROVED = {
    "geo_locations": {"countries": ["SE"]},
    "age_min": 25,
    "age_max": 55,
}
META_DEFAULTS = ["home", "recent"]


def created(geo):
    return {**APPROVED, "geo_locations": geo}


class CreatedTargetingReadbackTest(unittest.TestCase):

    def test_accepts_location_types_added_by_meta(self):
        actual = created({"countries": ["SE"], "location_types": META_DEFAULTS})

        self.assertTrue(targeting.matches(actual, APPROVED, creating=True))

    def test_still_flags_a_different_country(self):
        actual = created({"countries": ["NO"], "location_types": META_DEFAULTS})

        (difference,) = targeting.differences(actual, APPROVED, creating=True)
        self.assertEqual(difference["field"], "targeting.geo_locations")
        self.assertEqual(difference["actual"], {"countries": ["NO"]})

    def test_still_flags_extra_geographic_areas(self):
        actual = created(
            {
                "countries": ["SE"],
                "regions": [{"key": "3062"}],
                "location_types": META_DEFAULTS,
            }
        )

        self.assertFalse(targeting.matches(actual, APPROVED, creating=True))

    def test_checks_location_types_that_were_approved(self):
        approved = created({"countries": ["SE"], "location_types": ["home"]})
        actual = created({"countries": ["SE"], "location_types": META_DEFAULTS})

        self.assertFalse(targeting.matches(actual, approved, creating=True))

    def test_edit_readback_stays_strict(self):
        actual = created({"countries": ["SE"], "location_types": META_DEFAULTS})

        self.assertFalse(targeting.matches(actual, APPROVED))


if __name__ == "__main__":
    unittest.main()
