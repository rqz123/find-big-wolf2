from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

from core.detector import MotionDetector


class MotionDetectorAlertTests(unittest.TestCase):
    def setUp(self) -> None:
        self.on_alert = Mock()
        self.detector = MotionDetector(
            cfg={
                "camera": {"device_index": 0},
                "detection": {
                    "backoff_intervals_sec": [300, 900, 1800, 3600],
                    "quiet_reset_sec": 1800,
                },
            },
            camera_list=[(0, "Test camera")],
            on_alert=self.on_alert,
            on_camera_error=Mock(),
            on_status_change=Mock(),
        )
        self.frame = np.zeros((8, 8, 3), dtype=np.uint8)

    @patch("core.detector.cv2.imwrite", return_value=True)
    @patch("core.detector.time.time", return_value=2001.0)
    def test_quiet_period_resets_backoff_before_debounce(
        self, _time: Mock, _imwrite: Mock
    ) -> None:
        self.detector._alert_state["movement"]["last_time"] = 100.0
        self.detector._alert_state["movement"]["backoff_index"] = 3

        self.detector._trigger_alert(self.frame, "movement")

        self.on_alert.assert_called_once()
        self.assertEqual(
            self.detector._alert_state["movement"]["backoff_index"], 1
        )

    @patch("core.detector.cv2.imwrite", return_value=True)
    @patch("core.detector.time.time", return_value=2001.0)
    def test_lighting_and_movement_have_independent_backoff(
        self, _time: Mock, _imwrite: Mock
    ) -> None:
        self.detector._trigger_alert(self.frame, "lighting")
        self.detector._trigger_alert(self.frame, "movement")

        self.assertEqual(self.on_alert.call_count, 2)

    @patch("core.detector.cv2.imwrite", return_value=True)
    def test_released_alert_restores_backoff_after_retry_gap(self, _imwrite: Mock) -> None:
        with patch("core.detector.time.time", return_value=5000.0):
            self.detector._trigger_alert(self.frame, "movement")
        self.assertEqual(self.on_alert.call_count, 1)
        self.assertEqual(self.detector._alert_state["movement"]["backoff_index"], 1)

        with patch("core.detector.time.time", return_value=5015.0):
            self.detector.release_alert("movement")
            self.detector._trigger_alert(self.frame, "movement")  # inside retry gap
        self.assertEqual(self.on_alert.call_count, 1)
        self.assertEqual(self.detector._alert_state["movement"]["backoff_index"], 0)

        with patch("core.detector.time.time", return_value=5026.0):
            self.detector._trigger_alert(self.frame, "movement")
        self.assertEqual(self.on_alert.call_count, 2)

    @patch("core.detector.cv2.imwrite", return_value=True)
    def test_unreleased_alert_keeps_backoff(self, _imwrite: Mock) -> None:
        with patch("core.detector.time.time", return_value=5000.0):
            self.detector._trigger_alert(self.frame, "movement")
        with patch("core.detector.time.time", return_value=5100.0):
            self.detector._trigger_alert(self.frame, "movement")
        self.assertEqual(self.on_alert.call_count, 1)

    def test_read_recovery_restores_active_status(self) -> None:
        self.detector._camera = Mock()
        self.detector._interruptible_sleep = Mock()
        for _ in range(5):
            self.detector._handle_read_failure()
        self.assertTrue(self.detector._read_error)
        self.detector._camera.close.assert_called_once()

    def test_dark_frames_slow_poll_without_reopening(self) -> None:
        for _ in range(3):
            self.detector._track_darkness(False)
        self.assertIsNone(self.detector._dark_since)
        self.detector._track_darkness(False)
        self.assertIsNotNone(self.detector._dark_since)
        self.detector._track_darkness(True)
        self.assertIsNone(self.detector._dark_since)

    def test_dark_room_poll_interval_grows_to_cap(self) -> None:
        self.detector._poll_interval = 0.5
        self.detector._dark_poll_step_sec = 300.0
        self.detector._dark_poll_max_sec = 4.0
        with patch("core.detector.time.time", return_value=10000.0):
            self.assertEqual(self.detector._current_poll_interval(), 0.5)
            self.detector._dark_since = 10000.0 - 650.0  # two steps
            self.assertEqual(self.detector._current_poll_interval(), 2.0)
            self.detector._dark_since = 10000.0 - 7200.0
            self.assertEqual(self.detector._current_poll_interval(), 4.0)

    def test_light_after_dark_baseline_is_lighting(self) -> None:
        black = np.zeros((80, 80, 3), dtype=np.uint8)
        lit = np.full((80, 80, 3), 70, dtype=np.uint8)
        self.detector._lighting_change_min_coverage = 0.6

        self.detector._classify_change(black)
        self.assertEqual(self.detector._classify_change(lit), ("lighting", True))

    def test_partial_brightness_change_is_movement_with_coverage_check(self) -> None:
        self.detector._lighting_change_min_coverage = 0.6
        dark = np.full((80, 80, 3), 10, dtype=np.uint8)
        near_person = dark.copy()
        near_person[:, 30:50] = 200  # a quarter of the frame, mean delta ~47

        self.detector._classify_change(dark)
        self.assertEqual(
            self.detector._classify_change(near_person), ("movement", True)
        )

    def test_whole_frame_brightening_is_lighting_with_coverage_check(self) -> None:
        self.detector._lighting_change_min_coverage = 0.6
        dark = np.full((80, 80, 3), 10, dtype=np.uint8)
        bright = np.full((80, 80, 3), 80, dtype=np.uint8)

        self.detector._classify_change(dark)
        self.assertEqual(self.detector._classify_change(bright), ("lighting", True))

    def test_only_dark_to_bright_is_a_lighting_alert(self) -> None:
        dark = np.full((80, 80, 3), 10, dtype=np.uint8)
        bright = np.full((80, 80, 3), 80, dtype=np.uint8)

        self.assertEqual(self.detector._classify_change(dark), (None, False))
        self.assertEqual(self.detector._classify_change(bright), ("lighting", True))
        self.assertEqual(self.detector._classify_change(dark), (None, False))

    def test_sensor_light_regions_detect_on_and_off_transitions(self) -> None:
        self.detector._lighting_state_regions = [(0.0, 0.0, 1.0, 0.20)]
        dark = np.full((100, 100, 3), 10, dtype=np.uint8)
        light_on = dark.copy()
        light_on[:20, :] = 255

        self.assertEqual(self.detector._classify_change(dark), (None, False))
        self.assertEqual(
            self.detector._classify_change(light_on), ("lighting", True)
        )
        self.assertEqual(self.detector._classify_change(dark), (None, False))

    def test_dark_room_uses_lower_motion_sensitivity(self) -> None:
        self.detector._lighting_state_regions = [(0.0, 0.0, 1.0, 0.20)]
        self.detector._dark_motion_pixel_threshold_multiplier = 2.0
        self.detector._dark_motion_area_multiplier = 4.0
        dark_base = np.zeros((100, 100, 3), dtype=np.uint8)
        dark_motion = dark_base.copy()
        dark_motion[40:80, 20:60] = 100

        self.detector._classify_change(dark_base)
        self.assertEqual(
            self.detector._classify_change(dark_motion), (None, False)
        )

        self.detector._prev_gray = None
        self.detector._room_lit = None
        lit_base = dark_base.copy()
        lit_base[:20, :] = 255
        lit_motion = lit_base.copy()
        lit_motion[40:80, 20:60] = 100
        self.detector._classify_change(lit_base)
        self.assertEqual(
            self.detector._classify_change(lit_motion), ("movement", True)
        )

    @patch("core.detector.time.sleep")
    def test_command_capture_discards_black_warmup_frames(
        self, _sleep: Mock
    ) -> None:
        black = np.zeros((8, 8, 3), dtype=np.uint8)
        good = np.full((8, 8, 3), 80, dtype=np.uint8)
        camera = Mock()
        camera.read_frame.side_effect = [black, black, good, good]
        self.detector._camera = camera

        frame = self.detector.capture_frame()

        self.assertIsNotNone(frame)
        self.assertEqual(float(frame.mean()), 80.0)
        camera.reopen.assert_not_called()

    @patch("core.detector.time.sleep")
    def test_command_capture_reopens_camera_after_failed_reads(
        self, _sleep: Mock
    ) -> None:
        black = np.zeros((8, 8, 3), dtype=np.uint8)
        good = np.full((8, 8, 3), 90, dtype=np.uint8)
        camera = Mock()
        camera.read_frame.side_effect = [None] * 4 + [black, good] + [good] * 6
        camera.reopen.return_value = True
        self.detector._camera = camera

        frame = self.detector.capture_frame()

        self.assertIsNotNone(frame)
        self.assertEqual(float(frame.mean()), 90.0)
        camera.reopen.assert_called_once()

    @patch("core.detector.time.sleep")
    def test_command_capture_accepts_dark_room_without_reopening(self, _sleep):
        camera = Mock(is_open=True)
        camera.read_frame.return_value = self.frame
        self.detector._camera = camera
        np.testing.assert_array_equal(self.detector.capture_frame(), self.frame)
        camera.reopen.assert_not_called()

    def test_monitor_dark_night_then_lights_on(self):
        for regions in ([], [(0.0, 0.0, 1.0, 1.0)]):
            with self.subTest(regions=regions):
                detector = self.detector
                detector._stop_event.clear()
                detector._prev_gray = None
                detector._room_lit = None
                detector._lighting_state_regions = regions
                detector._mode = "A"
                camera = Mock(is_open=True)
                camera.read_frame.side_effect = (
                    [np.full((80, 80, 3), 255, np.uint8)]
                    + [np.zeros((80, 80, 3), np.uint8)] * 100
                    + [np.full((80, 80, 3), 255, np.uint8)]
                )
                detector._camera = camera
                detector._maybe_cleanup_evidence = Mock()
                detector._trigger_alert = Mock()
                waits = []

                def wait(seconds):
                    waits.append(seconds)
                    if len(waits) == 102:
                        detector._stop_event.set()

                detector._interruptible_sleep = wait
                with patch("core.detector.log") as logger:
                    detector._loop()
                camera.open.assert_not_called()
                camera.reopen.assert_not_called()
                camera.close.assert_not_called()
                logger.warning.assert_not_called()
                self.assertEqual(waits[:101], [detector._poll_interval] * 101)
                detector._trigger_alert.assert_called_once()
                self.assertEqual(detector._trigger_alert.call_args.args[1], "lighting")

    def test_monitor_failed_reads_wait_before_recovery(self):
        camera = Mock(is_open=True)
        camera.read_frame.return_value = None
        self.detector._camera = camera
        self.detector._maybe_cleanup_evidence = Mock()
        waits = []

        def wait(seconds):
            waits.append(seconds)
            if len(waits) == 10:
                self.detector._stop_event.set()

        self.detector._interruptible_sleep = wait
        self.detector._loop()
        self.assertEqual(waits, [1.0] * 4 + [30.0] + [1.0] * 4 + [30.0])
        camera.close.assert_called_once()

    def test_cycle_camera_wraps_through_enumerated_list(self) -> None:
        self.detector._camera_list = [(0, "Front"), (2, "Rear")]
        self.detector._camera = Mock(device_index=2)
        self.detector.switch_camera = Mock(return_value=True)

        selected = self.detector.cycle_camera()

        self.assertEqual(selected, (0, "Front"))
        self.detector.switch_camera.assert_called_once_with(0)

    def test_cycle_camera_does_nothing_with_one_camera(self) -> None:
        self.detector.switch_camera = Mock(return_value=True)

        self.assertIsNone(self.detector.cycle_camera())
        self.detector.switch_camera.assert_not_called()

    @patch("core.detector.time.sleep")
    def test_capture_until_stops_when_frame_matches(self, _sleep: Mock) -> None:
        frame = np.full((8, 8, 3), 80, dtype=np.uint8)
        camera = Mock()
        camera.read_frame.side_effect = [frame] * 5
        self.detector._camera = camera
        stop_when = Mock(side_effect=[False, True])

        captured_count = self.detector.capture_until(10, 2, stop_when)

        self.assertEqual(captured_count, 2)
        self.assertEqual(stop_when.call_count, 2)
        self.assertEqual(camera.read_frame.call_count, 5)

    def test_cleanup_removes_only_expired_evidence_images(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            self.detector._log_dir = temp_dir
            self.detector._evidence_retention_days = 7
            old_alert = Path(temp_dir, "alert_20260101_000000.jpg")
            old_person = Path(temp_dir, "person_20260101_000000.jpg")
            recent_alert = Path(temp_dir, "alert_20260109_000000.jpg")
            unrelated_image = Path(temp_dir, "manual_photo.jpg")
            log_file = Path(temp_dir, "smartcam.log")

            for path in (
                old_alert,
                old_person,
                recent_alert,
                unrelated_image,
                log_file,
            ):
                path.write_bytes(b"test")

            os.utime(old_alert, (86400, 86400))
            os.utime(old_person, (86400, 86400))
            os.utime(recent_alert, (9 * 86400, 9 * 86400))
            now = 10 * 86400

            removed = self.detector._cleanup_old_evidence(now=now)

            self.assertEqual(removed, 2)
            self.assertFalse(old_alert.exists())
            self.assertFalse(old_person.exists())
            self.assertTrue(recent_alert.exists())
            self.assertTrue(unrelated_image.exists())
            self.assertTrue(log_file.exists())


class MotionDetectorPauseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.on_alert = Mock()
        self.detector = MotionDetector(
            cfg={"camera": {"device_index": 0}, "detection": {}},
            camera_list=[(0, "Test camera")],
            on_alert=self.on_alert,
            on_camera_error=Mock(),
            on_status_change=Mock(),
        )

    def _detector_with_state(self, state_path: str) -> MotionDetector:
        return MotionDetector(
            cfg={"camera": {"device_index": 0}, "detection": {}},
            camera_list=[(0, "Test camera")],
            on_alert=Mock(),
            on_camera_error=Mock(),
            on_status_change=Mock(),
            state_path=state_path,
        )

    def test_user_pause_survives_restart(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = os.path.join(tmp, "runtime_state.json")
            self._detector_with_state(state).user_pause()

            restarted = self._detector_with_state(state)
            self.assertTrue(restarted.restore_user_pause())
            self.assertTrue(restarted.is_user_paused)
            restarted.resume()  # scheduler entering work hours
            self.assertTrue(restarted.is_suspended)

            restarted.user_resume()
            after_auto = self._detector_with_state(state)
            self.assertFalse(after_auto.restore_user_pause())
            self.assertFalse(after_auto.is_suspended)

    def test_restore_without_state_file_does_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            detector = self._detector_with_state(os.path.join(tmp, "missing.json"))
            self.assertFalse(detector.restore_user_pause())
            self.assertFalse(detector.is_suspended)

    @patch("core.detector.time.time")
    def test_owner_pause_suspends_then_expires(self, now: Mock) -> None:
        now.return_value = 1000.0
        self.detector.owner_pause(600)

        self.assertTrue(self.detector.is_suspended)
        self.assertEqual(self.detector.owner_paused_until, 1600.0)

        now.return_value = 1601.0
        self.detector._check_owner_pause_expiry()

        self.assertFalse(self.detector.is_suspended)
        self.assertIsNone(self.detector.owner_paused_until)

    @patch("core.detector.time.time")
    def test_owner_pause_expiry_stays_suspended_outside_work_hours(
        self, now: Mock
    ) -> None:
        now.return_value = 1000.0
        self.detector.owner_pause(600)
        self.detector.suspend()

        now.return_value = 1601.0
        self.detector._check_owner_pause_expiry()

        self.assertTrue(self.detector.is_suspended)

    def test_scheduler_resume_does_not_override_owner_pause(self) -> None:
        self.detector.owner_pause(600)
        self.detector.resume()

        self.assertTrue(self.detector.is_suspended)

    def test_user_resume_cancels_owner_pause(self) -> None:
        self.detector.owner_pause(600)
        self.detector.user_resume(active=True)

        self.assertFalse(self.detector.is_suspended)
        self.assertIsNone(self.detector.owner_paused_until)

    @patch("core.detector.cv2.imwrite", return_value=True)
    def test_no_alert_while_suspended(self, _imwrite: Mock) -> None:
        self.detector.owner_pause(600)

        self.detector._trigger_alert(np.zeros((8, 8, 3), np.uint8), "movement")

        self.on_alert.assert_not_called()

    def test_paused_detector_releases_camera(self) -> None:
        camera = Mock(is_open=True)
        self.detector._camera = camera

        self.detector._release_camera_while_paused()

        camera.close.assert_called_once()

    def test_camera_kept_while_command_capture_runs(self) -> None:
        camera = Mock(is_open=True)
        self.detector._camera = camera

        with self.detector._command_capture_lock:
            self.detector._release_camera_while_paused()

        camera.close.assert_not_called()

    @patch("core.detector.time.sleep")
    def test_command_capture_opens_released_camera(self, _sleep: Mock) -> None:
        frame = np.full((8, 8, 3), 80, np.uint8)
        camera = Mock(is_open=False)
        camera.open.return_value = True
        camera.read_frame.return_value = frame
        self.detector._camera = camera

        captured = self.detector.capture_frame()

        camera.open.assert_called_once()
        self.assertIsNotNone(captured)


if __name__ == "__main__":
    unittest.main()
