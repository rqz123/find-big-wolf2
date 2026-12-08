from __future__ import annotations

import unittest
from unittest.mock import Mock

import numpy as np

from core.person_detector import PersonDetector


class PersonDetectorConfirmationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.detector = object.__new__(PersonDetector)
        self.detector._direct_confidence = 0.70
        self.detector._upright_confidence = 0.50
        self.detector._upright_max_aspect_ratio = 1.25
        self.detector._min_box_height_ratio = 0.0
        self.detector._has_face_near = Mock(return_value=False)
        self.frame = np.zeros((20, 30, 3), dtype=np.uint8)
        self.box = (1, 2, 10, 18)

    def test_high_confidence_person_does_not_require_face(self) -> None:
        wide_box = (1, 2, 25, 18)
        confirmed = self.detector._confirm_detections(
            self.frame, [(wide_box, 0.75)]
        )

        self.assertEqual(confirmed, [(wide_box, 0.75)])
        self.detector._has_face_near.assert_not_called()

    def test_mid_confidence_upright_person_does_not_require_face(self) -> None:
        confirmed = self.detector._confirm_detections(
            self.frame, [(self.box, 0.54)]
        )

        self.assertEqual(confirmed, [(self.box, 0.54)])
        self.detector._has_face_near.assert_not_called()

    def test_low_confidence_person_requires_face(self) -> None:
        self.detector._has_face_near.return_value = True

        confirmed = self.detector._confirm_detections(
            self.frame, [(self.box, 0.35)]
        )

        self.assertEqual(confirmed, [(self.box, 0.35)])

    def test_clothed_chair_candidate_at_59_percent_is_rejected_without_face(self) -> None:
        wide_chair_box = (1, 5, 29, 18)
        confirmed = self.detector._confirm_detections(
            self.frame, [(wide_chair_box, 0.59)]
        )

        self.assertEqual(confirmed, [])

    def test_small_box_is_rejected_when_minimum_height_is_set(self) -> None:
        self.detector._min_box_height_ratio = 0.5
        small_box = (1, 2, 6, 8)  # 6 px of a 20 px frame
        self.detector._has_face_near.return_value = True

        confirmed = self.detector._confirm_detections(
            self.frame, [(small_box, 0.95), (self.box, 0.95)]
        )

        self.assertEqual(confirmed, [(self.box, 0.95)])


if __name__ == "__main__":
    unittest.main()
