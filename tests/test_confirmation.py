import cv2
import numpy as np

from petitplanet_zero.confirmation import _has_checkmark, dialog_signature, find_confirmation_button


def _button(pixels, x, y, checkmark):
    cv2.rectangle(pixels, (x, y), (x + 199, y + 49), (35, 40, 45), -1)
    cv2.putText(pixels, "Any label", (x + 70, y + 30), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (220, 220, 220), 1)
    if checkmark:
        mark = np.array([(x + 15, y + 17), (x + 23, y + 26), (x + 35, y + 14)], dtype=np.int32)
        cv2.polylines(pixels, [mark], False, (230, 245, 250), 7)


def test_confirmation_finds_the_checkmark_in_different_positions_with_other_buttons_present():
    pixels = np.full((140, 520, 3), (190, 210, 220), dtype=np.uint8)
    _button(pixels, 35, 57, False)
    assert find_confirmation_button(pixels) is None
    _button(pixels, 285, 57, True)
    assert find_confirmation_button(pixels) == (385, 82)

    pixels.fill(200)
    _button(pixels, 35, 48, True)
    assert find_confirmation_button(pixels) == (135, 73)
    _button(pixels, 285, 48, True)
    assert find_confirmation_button(pixels) is None


def test_checkmark_remains_valid_when_scaling_rounds_the_left_slope_to_half_a_pixel():
    icon = np.zeros((32, 48), dtype=np.uint8)
    icon[14:20, 4:12] = 255
    icon[14:21, 12:20] = 255
    icon[7:15, 20:28] = 255
    assert _has_checkmark(icon)

    icon.fill(0)
    icon[14:21, 4:20] = 255
    icon[7:15, 20:28] = 255
    assert not _has_checkmark(icon)


def test_dialog_signature_changes_when_the_body_changes_at_the_same_button_position():
    frame = np.full((720, 1280, 3), 225, dtype=np.uint8)
    cv2.putText(frame, "First dialog", (520, 376), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (65, 65, 65), 2)
    first = dialog_signature(frame, 450)
    frame[:, :400] = 30
    assert dialog_signature(frame, 450) == first
    frame[330:400, 500:780] = 225
    cv2.putText(frame, "One more step", (520, 376), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (65, 65, 65), 2)
    assert (dialog_signature(frame, 450) ^ first).bit_count() > 4
