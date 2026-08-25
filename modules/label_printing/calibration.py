from dataclasses import dataclass


LABEL_TYPES = ("投函", "宅急便")

OFFSET_MIN_TENTH_MM = -200
OFFSET_MAX_TENTH_MM = 200
SCALE_MIN_TENTH_PERCENT = 500
SCALE_MAX_TENTH_PERCENT = 1500
DEFAULT_SCALE_TENTH_PERCENT = 1000
POINTS_PER_TENTH_MM = 72 / 254


@dataclass(frozen=True)
class LabelPrintAdjustment:
    offset_x_tenth_mm: int = 0
    offset_y_tenth_mm: int = 0
    scale_tenth_percent: int = DEFAULT_SCALE_TENTH_PERCENT


def default_label_print_adjustments():
    return {label_type: LabelPrintAdjustment() for label_type in LABEL_TYPES}


def validate_label_print_adjustment(adjustment):
    if not isinstance(adjustment, LabelPrintAdjustment):
        raise TypeError("面单校准参数格式错误")
    values = (
        adjustment.offset_x_tenth_mm,
        adjustment.offset_y_tenth_mm,
        adjustment.scale_tenth_percent,
    )
    if any(type(value) is not int for value in values):
        raise TypeError("面单校准参数必须使用整数")
    if not OFFSET_MIN_TENTH_MM <= adjustment.offset_x_tenth_mm <= OFFSET_MAX_TENTH_MM:
        raise ValueError("横向偏移必须在 -20.0 至 20.0 mm 之间")
    if not OFFSET_MIN_TENTH_MM <= adjustment.offset_y_tenth_mm <= OFFSET_MAX_TENTH_MM:
        raise ValueError("纵向偏移必须在 -20.0 至 20.0 mm 之间")
    if not SCALE_MIN_TENTH_PERCENT <= adjustment.scale_tenth_percent <= SCALE_MAX_TENTH_PERCENT:
        raise ValueError("缩放必须在 50.0% 至 150.0% 之间")


def adjustment_from_dict(value):
    if not isinstance(value, dict):
        raise TypeError("面单校准参数必须是对象")
    field_names = (
        "offset_x_tenth_mm",
        "offset_y_tenth_mm",
        "scale_tenth_percent",
    )
    if any(type(value.get(field)) is not int for field in field_names):
        raise TypeError("面单校准参数必须使用整数")
    adjustment = LabelPrintAdjustment(
        value["offset_x_tenth_mm"],
        value["offset_y_tenth_mm"],
        value["scale_tenth_percent"],
    )
    validate_label_print_adjustment(adjustment)
    return adjustment


def adjustment_to_dict(adjustment):
    validate_label_print_adjustment(adjustment)
    return {
        "offset_x_tenth_mm": adjustment.offset_x_tenth_mm,
        "offset_y_tenth_mm": adjustment.offset_y_tenth_mm,
        "scale_tenth_percent": adjustment.scale_tenth_percent,
    }


def normalize_label_print_adjustments(value):
    adjustments = default_label_print_adjustments()
    if not isinstance(value, dict):
        return adjustments
    for label_type in LABEL_TYPES:
        try:
            candidate = value.get(label_type)
            if isinstance(candidate, LabelPrintAdjustment):
                validate_label_print_adjustment(candidate)
                adjustments[label_type] = candidate
            else:
                adjustments[label_type] = adjustment_from_dict(candidate)
        except (TypeError, ValueError):
            continue
    return adjustments


def serialize_label_print_adjustments(adjustments):
    normalized = normalize_label_print_adjustments(adjustments)
    return {
        label_type: adjustment_to_dict(normalized[label_type])
        for label_type in LABEL_TYPES
    }


def is_identity_adjustment(adjustment):
    validate_label_print_adjustment(adjustment)
    return adjustment == LabelPrintAdjustment()


def placement_rect_values(page_width, page_height, adjustment):
    validate_label_print_adjustment(adjustment)
    if page_width <= 0 or page_height <= 0:
        raise ValueError("面单页面尺寸无效")

    scale = adjustment.scale_tenth_percent / DEFAULT_SCALE_TENTH_PERCENT
    draw_width = page_width * scale
    draw_height = page_height * scale
    offset_x = adjustment.offset_x_tenth_mm * POINTS_PER_TENTH_MM
    offset_y = adjustment.offset_y_tenth_mm * POINTS_PER_TENTH_MM
    left = (page_width - draw_width) / 2 + offset_x
    top = (page_height - draw_height) / 2 + offset_y
    return left, top, draw_width, draw_height
