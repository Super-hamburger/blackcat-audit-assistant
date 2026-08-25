import unittest

from modules.label_printing.calibration import (
    DEFAULT_SCALE_TENTH_PERCENT,
    LABEL_TYPES,
    POINTS_PER_TENTH_MM,
    LabelPrintAdjustment,
    default_label_print_adjustments,
    normalize_label_print_adjustments,
    placement_rect_values,
    serialize_label_print_adjustments,
)


class LabelPrintCalibrationTest(unittest.TestCase):
    def test_defaults_are_identity_adjustments_for_both_label_types(self):
        adjustments = default_label_print_adjustments()

        self.assertEqual(tuple(adjustments), LABEL_TYPES)
        self.assertEqual(
            adjustments,
            {
                "投函": LabelPrintAdjustment(),
                "宅急便": LabelPrintAdjustment(),
            },
        )

    def test_normalization_keeps_each_valid_label_type_independent(self):
        adjustments = normalize_label_print_adjustments({
            "投函": {
                "offset_x_tenth_mm": 15,
                "offset_y_tenth_mm": -20,
                "scale_tenth_percent": 925,
            },
            "宅急便": {
                "offset_x_tenth_mm": -35,
                "offset_y_tenth_mm": 40,
                "scale_tenth_percent": 1100,
            },
        })

        self.assertEqual(
            adjustments["投函"],
            LabelPrintAdjustment(15, -20, 925),
        )
        self.assertEqual(
            adjustments["宅急便"],
            LabelPrintAdjustment(-35, 40, 1100),
        )

    def test_invalid_type_uses_its_default_without_discarding_other_type(self):
        adjustments = normalize_label_print_adjustments({
            "投函": {
                "offset_x_tenth_mm": 200,
                "offset_y_tenth_mm": -200,
                "scale_tenth_percent": 1500,
            },
            "宅急便": {
                "offset_x_tenth_mm": 201,
                "offset_y_tenth_mm": 0,
                "scale_tenth_percent": 1000,
            },
        })

        self.assertEqual(
            adjustments["投函"],
            LabelPrintAdjustment(200, -200, 1500),
        )
        self.assertEqual(adjustments["宅急便"], LabelPrintAdjustment())
        self.assertEqual(
            serialize_label_print_adjustments(adjustments),
            {
                "投函": {
                    "offset_x_tenth_mm": 200,
                    "offset_y_tenth_mm": -200,
                    "scale_tenth_percent": 1500,
                },
                "宅急便": {
                    "offset_x_tenth_mm": 0,
                    "offset_y_tenth_mm": 0,
                    "scale_tenth_percent": DEFAULT_SCALE_TENTH_PERCENT,
                },
            },
        )

    def test_placement_centers_scaling_then_applies_two_axis_offsets(self):
        adjustment = LabelPrintAdjustment(
            offset_x_tenth_mm=25,
            offset_y_tenth_mm=-15,
            scale_tenth_percent=800,
        )

        left, top, width, height = placement_rect_values(300, 500, adjustment)

        self.assertAlmostEqual(width, 240)
        self.assertAlmostEqual(height, 400)
        self.assertAlmostEqual(
            left,
            30 + 25 * POINTS_PER_TENTH_MM,
        )
        self.assertAlmostEqual(
            top,
            50 - 15 * POINTS_PER_TENTH_MM,
        )


if __name__ == "__main__":
    unittest.main()
