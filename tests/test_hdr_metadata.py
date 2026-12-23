import unittest
from fractions import Fraction

from src.services.hdr_metadata import same_static_metadata


class MetadataRepresentationTests(unittest.TestCase):
    def test_ebml_float32_is_equivalent_to_sei_rational(self):
        kind = "Mastering display metadata"
        expected = {"red_x": Fraction(177, 250), "min_luminance": Fraction(1, 200)}
        actual = {"red_x": Fraction(11878269, 16777216), "min_luminance": Fraction(5368709, 1073741824)}
        self.assertTrue(same_static_metadata(kind, expected, actual))
        actual["red_x"] = expected["red_x"] + Fraction(1, 50000)
        self.assertFalse(same_static_metadata(kind, expected, actual))
        self.assertFalse(same_static_metadata(kind, expected, None))

    def test_missing_known_light_levels_fail_but_unspecified_zero_does_not(self):
        kind = "Content light level metadata"
        self.assertTrue(same_static_metadata(kind, {"max_content": 0, "max_average": 0}, None))
        for expected in ({"max_content": 1000, "max_average": 400}, {"max_content": 0, "max_average": 400}):
            self.assertFalse(same_static_metadata(kind, expected, None))
            self.assertFalse(same_static_metadata(kind, expected, {"max_content": 1000, "max_average": 300}))
