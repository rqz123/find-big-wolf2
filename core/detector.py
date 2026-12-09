"""
Frame-difference motion detector with dual-mode state machine.

Mode A (power-save): reads one frame every poll_interval_sec seconds.
Mode B (high-sensitivity): triggered by motion, reads at fps_high;
                           reverts to Mode A after _MODE_B_IDLE_TIMEOUT seconds of no motion.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections import deque
from datetime import datetime
from math import ceil
from pathlib import Path
from typing import Callable, List, Optional, Tuple

import cv2
import numpy as np

from core.camera import CameraCapture
from utils.config_loader import save_config

log = logging.getLogger("smartcam.detector")

_MODE_B_IDLE_TIMEOUT = 10.0   # seconds of no motion before reverting to Mode A
_COMMAND_WARMUP_FRAMES = 4
_COMMAND_REOPEN_WARMUP_FRAMES = 8
_COMMAND_WARMUP_DELAY = 0.12
# After (re)opening, some cameras return dark frames and then jump as
# auto-exposure settles (~0.7 s on the DTEN HD Camera), which would read as
# "lights on".  Hold the frame-diff baseline until the picture is stable.
_CAMERA_SETTLE_SEC = 2.0
# Black frames are a dark room, not a failure: reopening cannot tell the two
# apart.  Dark frames stay the baseline so lights switching on are caught;
# after this many in a row the poll interval starts to stretch.
_DARK_FRAMES_FOR_DARK_ROOM = 4
# Reads that fail outright (device unplugged, held by another app): after this
# many in a row, wait before reopening instead of hammering the driver.
_READ_FAILURE_LIMIT = 5
_READ_FAILURE_RETRY_SEC = 30.0


class MotionDetector:
    """
    Motion detection engine running in a background thread.

    Parameters
    ----------
    cfg : dict
        Full config dict loaded from config.yaml.
    camera_list : list of (device_index, name)
        Available cameras enumerated at startup.  Stored as-is;
        switch_camera() reuses this list instead of re-enumerating
        (re-enumerating while the detector holds a camera causes the
        open() call to fail and the list to shrink).
    on_alert : Callable[[str, str, Optional[bool]], None]
        Called with snapshot path, event type, and light state at trigger time.
    on_camera_error : Callable
        Called when the camera fails repeatedly (signals tray to go red).
    on_status_change : Callable[[str], None]
        Called with 'active' | 'suspended' | 'error'.
    """

    def __init__(
        self,
        cfg: dict,
        camera_list: List[Tuple[int, str]],
        on_alert: Callable[[str], None],
        on_camera_error: Callable,
        on_status_change: Callable[[str], None],
        state_path: Optional[str] = None,
    ) -> None:
        self._cfg = cfg
        # Small JSON file that keeps the manual /pause across restarts.
        self._state_path: Optional[Path] = Path(state_path) if state_path else None
        self._camera_list = list(camera_list)   # stable copy, never re-enumerated
        self._on_alert = on_alert
        self._on_camera_error = on_camera_error
        self._on_status_change = on_status_change
        self._preview_update: Optional[Callable[[np.ndarray], None]] = None

        cam_cfg = cfg.get("camera", {})
        det_cfg = cfg.get("detection", {})

        self._camera = CameraCapture(
            device_index=cam_cfg.get("device_index", 0),
            on_error=self._handle_camera_error,
            frame_width=cam_cfg.get("frame_width", 0),
            frame_height=cam_cfg.get("frame_height", 0),
        )
        self._poll_interval: float = cam_cfg.get("poll_interval_sec", 30)
        self._fps_high: float = cam_cfg.get("fps_high", 15)
        self._pixel_threshold: int = det_cfg.get("pixel_threshold", 40)
        self._contour_min_area: int = det_cfg.get("contour_min_area", 1500)
        self._brightness_threshold: float = det_cfg.get("brightness_change_threshold", 25)
        self._lighting_change_min_coverage = max(
            0.0, min(1.0, float(det_cfg.get("lighting_change_min_coverage", 0.0)))
        )
        self._lighting_state_regions = self._validate_normalized_regions(
            det_cfg.get("lighting_state_regions", [])
        )
        self._lighting_state_pixel_threshold = max(
            1, min(254, int(det_cfg.get("lighting_state_pixel_threshold", 220)))
        )
        self._lighting_state_min_bright_ratio = max(
            0.01,
            min(
                0.99,
                float(det_cfg.get("lighting_state_min_bright_ratio", 0.15)),
            ),
        )
        self._dark_motion_pixel_threshold_multiplier = max(
            1.0,
            float(det_cfg.get("dark_motion_pixel_threshold_multiplier", 2.0)),
        )
        self._dark_motion_area_multiplier = max(
            1.0, float(det_cfg.get("dark_motion_area_multiplier", 4.0))
        )
        self._backoff_intervals: list = det_cfg.get("backoff_intervals_sec", [300, 900, 1800, 3600])
        self._quiet_reset_sec: float = det_cfg.get("quiet_reset_sec", 1800)
        self._alert_state = {
            "lighting": {"last_time": 0.0, "backoff_index": 0},
            "movement": {"last_time": 0.0, "backoff_index": 0},
        }
        self._alert_state_lock = threading.Lock()
        # Seconds before the next scan after an alert was released unsent.
        self._no_person_retry_sec = max(
            1.0, float(det_cfg.get("no_person_retry_sec", 10))
        )

        self._evidence_fps = max(0.5, float(det_cfg.get("evidence_fps", 2)))
        self._evidence_buffer_sec = max(
            1.0, float(det_cfg.get("pre_event_buffer_sec", 3))
        )
        self._evidence_retention_days = max(
            1.0, float(det_cfg.get("evidence_retention_days", 7))
        )
        self._evidence_cleanup_interval = max(
            3600.0,
            float(det_cfg.get("evidence_cleanup_interval_hours", 6)) * 3600.0,
        )
        self._next_evidence_cleanup_at = 0.0
        evidence_capacity = max(
            2, ceil(self._evidence_fps * self._evidence_buffer_sec) + 1
        )
        self._recent_frames = deque(maxlen=evidence_capacity)
        self._recent_frames_lock = threading.Lock()
        self._last_evidence_frame_at = 0.0
        self._dark_frames = 0
        self._failed_monitor_reads = 0
        self._read_error = False
        self._dark_since: Optional[float] = None   # set while the room is dark
        # In a dark room the poll interval doubles every dark_poll_step_min
        # minutes up to dark_poll_max_sec; any light restores the normal rate.
        self._dark_poll_max_sec = max(
            self._poll_interval, float(det_cfg.get("dark_poll_max_sec", 4.0))
        )
        self._dark_poll_step_sec = 60.0 * max(
            0.5, float(det_cfg.get("dark_poll_step_min", 5))
        )

        self._mode: str = "A"
        self._suspended: bool = False
        self._user_paused: bool = False
        self._schedule_active: bool = True
        self._owner_paused_until: float = 0.0
        self._running: bool = False
        self._thread: Optional[threading.Thread] = None
        self._prev_gray: Optional[np.ndarray] = None
        self._settle_until: float = 0.0
        self._room_lit: Optional[bool] = None
        self._lighting_bright_ratio: float = 0.0
        self._last_alert_time: float = 0.0
        self._last_motion_time: float = 0.0

        self._suspend_event = threading.Event()
        self._stop_event = threading.Event()
        self._wakeup_event = threading.Event()

        self._log_dir = os.path.join(
            os.path.dirname(os.path.dirname(__file__)), "logs"
        )
        os.makedirs(self._log_dir, exist_ok=True)

        self._on_camera_switched: Optional[Callable] = None
        self._switch_lock = threading.Lock()
        self._command_capture_lock = threading.Lock()

    # ------------------------------------------------------------------
    # Public control
    # ------------------------------------------------------------------

    def start(self) -> None:
        if self._running:
            return
        self._cleanup_old_evidence()
        self._next_evidence_cleanup_at = (
            time.monotonic() + self._evidence_cleanup_interval
        )
        if not self._camera.open():
            self._on_status_change("error")
            return
        self._reset_baseline()
        self._running = True
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, name="detector", daemon=True)
        self._thread.start()
        log.info("MotionDetector started")

    def stop(self) -> None:
        self._running = False
        self._stop_event.set()
        self._wakeup_event.set()
        self._suspend_event.set()
        if self._thread:
            self._thread.join(timeout=5)
        self._camera.close()
        log.info("MotionDetector stopped")

    def suspend(self) -> None:
        """Scheduler: leaving the work-hours window."""
        self._schedule_active = False
        self._apply_pause_state("outside work hours")

    def resume(self) -> None:
        """Scheduler: entering the work-hours window."""
        self._schedule_active = True
        self._apply_pause_state("work hours")

    def user_pause(self) -> None:
        self._user_paused = True
        self._save_user_pause()
        self._apply_pause_state("paused by user")

    def user_resume(self, active: bool = True) -> None:
        """Manual resume also cancels a pending owner pause."""
        self._user_paused = False
        self._save_user_pause()
        self._owner_paused_until = 0.0
        self._schedule_active = active
        self._apply_pause_state("resumed by user")

    def restore_user_pause(self) -> bool:
        """Re-apply a manual pause saved before the last restart."""
        if self._state_path is None or not self._state_path.exists():
            return False
        try:
            state = json.loads(self._state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            log.warning("Could not read pause state %s: %s", self._state_path, exc)
            return False
        if not state.get("user_paused"):
            return False
        self._user_paused = True
        self._apply_pause_state("paused by user before restart")
        return True

    def _save_user_pause(self) -> None:
        if self._state_path is None:
            return
        try:
            self._state_path.write_text(
                json.dumps({"user_paused": self._user_paused}), encoding="utf-8"
            )
        except OSError as exc:
            log.warning("Could not save pause state %s: %s", self._state_path, exc)

    def owner_pause(self, seconds: float) -> None:
        """Pause detection while the recognized owner is present."""
        self._owner_paused_until = time.time() + max(0.0, seconds)
        self._apply_pause_state(f"owner present, paused for {seconds / 60:.0f} min")

    @property
    def owner_paused_until(self) -> Optional[float]:
        """Epoch time when the owner pause ends, or None when not owner-paused."""
        if self._owner_paused_until > time.time():
            return self._owner_paused_until
        return None

    def _check_owner_pause_expiry(self) -> None:
        if self._owner_paused_until and time.time() >= self._owner_paused_until:
            self._owner_paused_until = 0.0
            self._apply_pause_state("owner pause expired")

    def _apply_pause_state(self, reason: str) -> None:
        should_suspend = (
            not self._schedule_active
            or self._user_paused
            or self.owner_paused_until is not None
        )
        if should_suspend and not self._suspended:
            self._suspended = True
            self._mode = "A"
            self._on_status_change("suspended")
            log.info("Detector suspended (%s)", reason)
        elif not should_suspend and self._suspended:
            self._suspended = False
            # Baselines from before the pause are stale; rebuild them quietly.
            self._reset_baseline()
            self._room_lit = None
            self._on_status_change("active")
            self._suspend_event.set()
            log.info("Detector resumed (%s)", reason)
        else:
            log.debug("Detector pause state unchanged (%s)", reason)

    @property
    def is_user_paused(self) -> bool:
        return self._user_paused

    @property
    def is_suspended(self) -> bool:
        return self._suspended

    @property
    def current_device_index(self) -> int:
        return self._camera.device_index

    @property
    def is_room_lit(self) -> Optional[bool]:
        return self._room_lit

    def capture_frame(self) -> Optional[np.ndarray]:
        """Read a warmed, non-black frame for an on-demand Telegram command."""
        with self._command_capture_lock:
            return self._capture_warmed_frame()

    def capture_frames(self, frame_count: int, fps: float) -> List[np.ndarray]:
        """Capture a short, low-frame-rate sequence without changing monitor mode."""
        count = max(1, int(frame_count))
        interval = 1.0 / max(0.2, float(fps))

        with self._command_capture_lock:
            first_frame = self._capture_warmed_frame()
            if first_frame is None:
                return []

            frames: List[np.ndarray] = [first_frame]
            next_frame_at = time.monotonic()
            for _ in range(count - 1):
                next_frame_at += interval
                remaining = next_frame_at - time.monotonic()
                if remaining > 0:
                    time.sleep(remaining)
                frame = self._camera.read_frame()
                if self.is_frame_usable(frame):
                    frames.append(frame.copy())

        return frames

    def capture_until(
        self,
        duration_sec: float,
        fps: float,
        stop_when: Callable[[np.ndarray], bool],
    ) -> int:
        """Capture for a bounded period, stopping as soon as a frame matches."""
        duration = max(0.1, float(duration_sec))
        interval = 1.0 / max(0.2, float(fps))

        with self._command_capture_lock:
            first_frame = self._capture_warmed_frame()
            if first_frame is None:
                return 0

            captured_count = 0
            started_at = time.monotonic()
            deadline = started_at + duration
            next_frame_at = started_at
            frame: Optional[np.ndarray] = first_frame

            while not self._stop_event.is_set():
                if self.is_frame_usable(frame):
                    captured = frame.copy()
                    captured_count += 1
                    if stop_when(captured):
                        break

                next_frame_at += interval
                if next_frame_at > deadline:
                    break
                remaining = next_frame_at - time.monotonic()
                if remaining > 0:
                    time.sleep(remaining)
                frame = self._camera.read_frame()

        return captured_count

    def recent_frames(self, seconds: float, max_count: int) -> List[np.ndarray]:
        """Return a copy of the low-rate rolling buffer preceding an event."""
        cutoff = time.monotonic() - max(0.0, float(seconds))
        with self._recent_frames_lock:
            frames = [
                frame.copy()
                for captured_at, frame in self._recent_frames
                if captured_at >= cutoff
            ]
        return frames[-max(1, int(max_count)):]

    @staticmethod
    def is_frame_usable(frame: Optional[np.ndarray]) -> bool:
        """Reject empty and almost perfectly black camera warm-up frames."""
        if frame is None or frame.size == 0:
            return False
        return float(frame.mean()) > 2.0 or float(frame.std()) > 2.0

    def _release_camera_while_paused(self) -> None:
        """Close the camera unless an on-demand capture is using it."""
        if not self._camera.is_open:
            return
        if not self._command_capture_lock.acquire(blocking=False):
            return
        try:
            self._camera.close()
            self._reset_baseline()
            log.info("Camera released while detection is paused")
        finally:
            self._command_capture_lock.release()

    def _capture_warmed_frame(self) -> Optional[np.ndarray]:
        if not self._camera.is_open:
            # Paused detection releases the camera; open it for this command.
            if not self._camera.open():
                return None
            frame = self._read_warmup_sequence(_COMMAND_REOPEN_WARMUP_FRAMES)
            if frame is not None:
                return frame
        frame = self._read_warmup_sequence(_COMMAND_WARMUP_FRAMES)
        if frame is not None:
            return frame

        log.warning("Camera returned no valid frames; reopening it")
        if not self._camera.reopen():
            return None
        self._reset_baseline()
        return self._read_warmup_sequence(_COMMAND_REOPEN_WARMUP_FRAMES)

    def _read_warmup_sequence(self, count: int) -> Optional[np.ndarray]:
        latest: Optional[np.ndarray] = None
        dark: Optional[np.ndarray] = None
        for index in range(count):
            frame = self._camera.read_frame()
            if self.is_frame_usable(frame):
                latest = frame.copy()
            elif frame is not None and frame.size:
                dark = frame.copy()
            if index < count - 1:
                time.sleep(_COMMAND_WARMUP_DELAY)
        # Darkness alone cannot distinguish a failed camera from lights off.
        return latest if latest is not None else dark

    def set_preview_callback(
        self, cb: Optional[Callable[[np.ndarray], None]]
    ) -> None:
        """Set or clear the per-frame preview callback.
        Immediately interrupts any ongoing sleep so the preview gets a frame quickly.
        The debug preview bypasses suspend state — it works outside work hours too.
        """
        self._preview_update = cb
        self._wakeup_event.set()
        self._suspend_event.set()

    def set_camera_switched_callback(self, cb: Optional[Callable]) -> None:
        self._on_camera_switched = cb

    def switch_camera(self, device_index: int) -> bool:
        """Switch to a different camera (thread-safe).

        Uses the camera_list provided at construction — does NOT call
        enumerate_cameras() again, because the detector is currently
        holding a camera and a re-enumeration would fail to open it,
        shrinking the list.
        """
        with self._switch_lock:
            if device_index == self._camera.device_index:
                return True

            log.info(f"Switching camera {self._camera.device_index} -> {device_index}")
            self._camera.close()
            self._camera.device_index = device_index
            self._reset_baseline()
            self._room_lit = None
            with self._recent_frames_lock:
                self._recent_frames.clear()

            if not self._camera.open():
                log.error(f"Failed to open camera index={device_index}")
                self._on_status_change("error")
                return False

            self._cfg["camera"]["device_index"] = device_index
            try:
                save_config(self._cfg)
            except Exception as exc:
                log.warning(f"Cannot save config after camera switch: {exc}")

            self._wakeup_event.set()
            self._suspend_event.set()
            log.info(f"Camera switched to index={device_index}")

            if self._on_camera_switched:
                try:
                    # Pass the stored list — no re-enumeration
                    self._on_camera_switched(self._camera_list, device_index)
                except Exception as exc:
                    log.warning(f"on_camera_switched callback error: {exc}")
            return True

    @property
    def camera_count(self) -> int:
        return len(self._camera_list)

    def cycle_camera(self) -> Optional[Tuple[int, str]]:
        """Switch to the next enumerated camera, wrapping at the end."""
        if len(self._camera_list) <= 1:
            return None

        current_index = self._camera.device_index
        current_position = next(
            (
                position
                for position, (device_index, _name) in enumerate(self._camera_list)
                if device_index == current_index
            ),
            -1,
        )
        next_camera = self._camera_list[(current_position + 1) % len(self._camera_list)]
        if not self.switch_camera(next_camera[0]):
            return None
        return next_camera

    # ------------------------------------------------------------------
    # Main loop
    # ------------------------------------------------------------------

    def _loop(self) -> None:
        self._on_status_change("active")
        while not self._stop_event.is_set():
            self._maybe_cleanup_evidence()
            self._check_owner_pause_expiry()
            if self._suspended and self._preview_update is None:
                # Paused and no preview open: release the camera (and its
                # indicator light) until monitoring resumes.
                self._release_camera_while_paused()
                self._suspend_event.clear()
                self._suspend_event.wait(timeout=1.0)
                continue

            if not self._camera.is_open:
                if not self._camera.open():
                    self._interruptible_sleep(5.0)
                    continue
                self._reset_baseline()

            frame = self._camera.read_frame()
            if frame is None or frame.size == 0:
                self._handle_read_failure()
                continue
            self._failed_monitor_reads = 0
            if self._read_error:
                self._read_error = False
                log.info("Camera reads recovered")
                self._on_status_change("active")
            usable = self.is_frame_usable(frame)
            self._track_darkness(usable)

            if time.time() < self._settle_until:
                self._interruptible_sleep(0.1)
                continue

            if usable:
                self._record_recent_frame(frame)

            if self._preview_update:
                try:
                    self._preview_update(frame)
                except Exception:
                    pass

            event_type, has_change = self._classify_change(frame)

            if has_change:
                self._last_motion_time = time.time()
                if self._mode == "A":
                    log.debug(f"{event_type} detected -> switch to Mode B (high-sensitivity)")
                    self._mode = "B"
                self._trigger_alert(frame, event_type)

            if self._mode == "B":
                idle = time.time() - self._last_motion_time
                if idle >= _MODE_B_IDLE_TIMEOUT:
                    log.debug(f"No motion for {idle:.1f}s -> switch back to Mode A")
                    self._mode = "A"

            if self._preview_update is not None or self._mode == "B":
                self._interruptible_sleep(1.0 / self._fps_high)
            else:
                self._interruptible_sleep(self._current_poll_interval())

    def _handle_read_failure(self) -> None:
        """Back off after repeated failed reads, then let the loop reopen."""
        self._failed_monitor_reads += 1
        if self._failed_monitor_reads < _READ_FAILURE_LIMIT:
            self._interruptible_sleep(1.0)
            return
        if not self._read_error:
            self._read_error = True
            log.warning(
                "Camera reads failing; retrying every %.0fs", _READ_FAILURE_RETRY_SEC
            )
        # Bound recovery attempts even if the device opens but keeps failing.
        self._interruptible_sleep(_READ_FAILURE_RETRY_SEC)
        if self._stop_event.is_set():
            return
        self._camera.close()
        self._failed_monitor_reads = 0

    def _track_darkness(self, usable: bool) -> None:
        """Note when the room goes dark or light; darkness slows the poll."""
        if usable:
            self._dark_frames = 0
            if self._dark_since is not None:
                log.info(
                    "Room no longer dark after %.0f min; normal monitoring",
                    (time.time() - self._dark_since) / 60,
                )
                self._dark_since = None
            return
        self._dark_frames += 1
        if self._dark_since is None and self._dark_frames >= _DARK_FRAMES_FOR_DARK_ROOM:
            self._dark_since = time.time()
            log.info(
                "Room is dark; watching for light, poll slowing to %.0fs",
                self._dark_poll_max_sec,
            )

    def _current_poll_interval(self) -> float:
        """Normal poll rate, doubling every step while the room stays dark."""
        if self._dark_since is None:
            return self._poll_interval
        steps = int((time.time() - self._dark_since) // self._dark_poll_step_sec)
        return min(self._dark_poll_max_sec, self._poll_interval * (2 ** min(steps, 16)))

    def _reset_baseline(self) -> None:
        """Drop the frame-diff baseline and wait for the camera to settle."""
        self._prev_gray = None
        self._settle_until = time.time() + _CAMERA_SETTLE_SEC

    def _interruptible_sleep(self, seconds: float) -> None:
        self._wakeup_event.wait(timeout=seconds)
        self._wakeup_event.clear()

    def _record_recent_frame(self, frame: np.ndarray) -> None:
        now = time.monotonic()
        if now - self._last_evidence_frame_at < 1.0 / self._evidence_fps:
            return
        with self._recent_frames_lock:
            self._recent_frames.append((now, frame.copy()))
        self._last_evidence_frame_at = now

    def _maybe_cleanup_evidence(self) -> None:
        now = time.monotonic()
        if now < self._next_evidence_cleanup_at:
            return
        self._cleanup_old_evidence()
        self._next_evidence_cleanup_at = now + self._evidence_cleanup_interval

    def _cleanup_old_evidence(self, now: Optional[float] = None) -> int:
        """Delete only expired automatic alert/person JPEG evidence files."""
        cutoff = (time.time() if now is None else now) - (
            self._evidence_retention_days * 86400.0
        )
        removed = 0
        log_dir = Path(self._log_dir)
        for pattern in ("alert_*.jpg", "person_*.jpg"):
            for image_path in log_dir.glob(pattern):
                try:
                    if image_path.is_file() and image_path.stat().st_mtime < cutoff:
                        image_path.unlink()
                        removed += 1
                except OSError as exc:
                    log.warning(
                        "Could not remove expired evidence %s (%s)",
                        image_path,
                        type(exc).__name__,
                    )
        if removed:
            log.info(
                "Removed %s expired evidence image(s); retention=%s days",
                removed,
                self._evidence_retention_days,
            )
        else:
            log.debug(
                "Evidence cleanup complete; no images older than %s days",
                self._evidence_retention_days,
            )
        return removed

    # ------------------------------------------------------------------
    # Change classification
    # ------------------------------------------------------------------

    def _classify_change(self, frame: np.ndarray):
        """
        Classify the current frame change as 'lighting', 'movement', or None.

        Returns (event_type, has_change):
          - ('lighting', True)  : global brightness delta exceeds threshold (lights on/off)
          - ('movement', True)  : localised contour motion detected
          - (None, False)       : no significant change
        """
        raw_gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        gray = cv2.GaussianBlur(raw_gray, (21, 21), 0)

        previous_room_lit = self._room_lit
        if self._lighting_state_regions:
            self._room_lit, self._lighting_bright_ratio = self._detect_room_lit(
                raw_gray
            )
            if self._room_lit != previous_room_lit:
                log.info(
                    "Sensor light state: %s (bright-pixel ratio=%.1f%%)",
                    "on" if self._room_lit else "off",
                    self._lighting_bright_ratio * 100,
                )

        if self._prev_gray is None:
            self._prev_gray = gray
            return None, False

        prev_gray = self._prev_gray
        self._prev_gray = gray

        brightness_delta = float(gray.mean()) - float(prev_gray.mean())
        if self._lighting_state_regions and previous_room_lit is not None:
            if not previous_room_lit and self._room_lit:
                log.debug(
                    "Sensor light switched on (brightness delta=%.1f)",
                    brightness_delta,
                )
                return "lighting", True
            if previous_room_lit and not self._room_lit:
                log.debug(
                    "Sensor light switched off; change ignored (brightness delta=%.1f)",
                    brightness_delta,
                )
                return None, False
            if abs(brightness_delta) > self._brightness_threshold:
                log.debug(
                    "Global brightness change ignored; sensor light state unchanged "
                    "(delta=%.1f)",
                    brightness_delta,
                )
                return None, False
        elif (
            abs(brightness_delta) > self._brightness_threshold
            and self._is_global_change(prev_gray, gray)
        ):
            if brightness_delta > 0:
                log.debug(
                    f"Dark-to-bright change detected (brightness delta={brightness_delta:.1f})"
                )
                return "lighting", True
            log.debug(
                f"Bright-to-dark change ignored (brightness delta={brightness_delta:.1f})"
            )
            return None, False

        # Movement: localised frame-diff contours
        room_lit = self._room_lit is not False
        pixel_threshold = self._pixel_threshold
        min_area = float(self._contour_min_area)
        if not room_lit:
            pixel_threshold = min(
                254,
                round(
                    pixel_threshold * self._dark_motion_pixel_threshold_multiplier
                ),
            )
            min_area *= self._dark_motion_area_multiplier
        diff = cv2.absdiff(prev_gray, gray)
        _, thresh = cv2.threshold(diff, pixel_threshold, 255, cv2.THRESH_BINARY)
        thresh = cv2.dilate(thresh, None, iterations=2)
        contours, _ = cv2.findContours(thresh, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for cnt in contours:
            if cv2.contourArea(cnt) >= min_area:
                log.debug(
                    "Movement detected (contour area=%.0f, light=%s, "
                    "pixel_threshold=%s, min_area=%.0f)",
                    cv2.contourArea(cnt),
                    "on" if room_lit else "off",
                    pixel_threshold,
                    min_area,
                )
                return "movement", True

        return None, False

    def _is_global_change(self, prev_gray: np.ndarray, gray: np.ndarray) -> bool:
        """
        Tell a lighting change from a large nearby object without light regions.

        A lamp shifts nearly every pixel a little; a person close to the camera
        shifts part of the frame a lot, which can move the mean just as far.
        With lighting_change_min_coverage > 0, a brightness change counts as
        lighting only when at least that fraction of pixels changed; otherwise
        it falls through to movement detection.
        """
        if self._lighting_change_min_coverage <= 0:
            return True
        level = max(8.0, self._brightness_threshold * 0.5)
        diff = cv2.absdiff(prev_gray, gray)
        coverage = float(np.mean(diff > level))
        if coverage < self._lighting_change_min_coverage:
            log.debug(
                "Brightness change covers %.0f%% of frame; treating as movement",
                coverage * 100,
            )
            return False
        return True

    def _detect_room_lit(self, gray: np.ndarray) -> Tuple[bool, float]:
        """Read configured ceiling-light regions, independent of window daylight."""
        height, width = gray.shape[:2]
        ratios = []
        for x1_ratio, y1_ratio, x2_ratio, y2_ratio in self._lighting_state_regions:
            left = round(width * x1_ratio)
            top = round(height * y1_ratio)
            right = round(width * x2_ratio)
            bottom = round(height * y2_ratio)
            region = gray[top:bottom, left:right]
            if region.size:
                ratios.append(
                    float(
                        np.mean(region >= self._lighting_state_pixel_threshold)
                    )
                )
        max_ratio = max(ratios, default=0.0)
        return max_ratio >= self._lighting_state_min_bright_ratio, max_ratio

    @staticmethod
    def _validate_normalized_regions(regions) -> List[Tuple[float, float, float, float]]:
        valid = []
        for region in regions if isinstance(regions, list) else []:
            if not isinstance(region, (list, tuple)) or len(region) != 4:
                continue
            try:
                x1, y1, x2, y2 = (float(value) for value in region)
            except (TypeError, ValueError):
                continue
            if 0 <= x1 < x2 <= 1 and 0 <= y1 < y2 <= 1:
                valid.append((x1, y1, x2, y2))
        return valid

    # ------------------------------------------------------------------
    # Alert with adaptive backoff
    # ------------------------------------------------------------------

    def _trigger_alert(self, frame: np.ndarray, event_type: str) -> None:
        if self._suspended:
            # Frames still flow while the preview window is open; never alert then.
            return
        with self._alert_state_lock:
            if not self._claim_alert_slot(event_type):
                return

        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        img_path = os.path.join(self._log_dir, f"alert_{ts}.jpg")
        cv2.imwrite(img_path, frame)
        log.warning(f"ALERT [{event_type}]: snapshot -> {img_path}")

        try:
            self._on_alert(img_path, event_type, self._room_lit)
        except Exception as exc:
            log.exception(f"on_alert callback failed: {exc}")

    def release_alert(self, event_type: str) -> None:
        """
        Undo the backoff step of an alert that ended without a notification.

        The backoff exists to limit messages; a scan that sent nothing (e.g.
        sunlight moving on a wall) must not hide a real person arriving soon
        after.  The next scan may start after no_person_retry_sec.
        """
        with self._alert_state_lock:
            state = self._alert_state.get(event_type)
            if not state or "previous" not in state:
                return
            state["last_time"], state["backoff_index"] = state.pop("previous")
            state["retry_after"] = time.time() + self._no_person_retry_sec
            log.debug(
                "Alert [%s] released without notification; next scan in %.0fs",
                event_type,
                self._no_person_retry_sec,
            )

    def _claim_alert_slot(self, event_type: str) -> bool:
        """Apply retry gap and adaptive backoff; return True if the alert may fire."""
        now = time.time()
        state = self._alert_state.setdefault(
            event_type, {"last_time": 0.0, "backoff_index": 0}
        )
        retry_after = state.get("retry_after", 0.0)
        if now < retry_after:
            log.debug("Alert retry gap — next scan in %.0fs", retry_after - now)
            return False
        elapsed = now - state["last_time"]

        # Quiet reset: long gap since last alert means a new activity session
        if state["backoff_index"] > 0 and elapsed > self._quiet_reset_sec:
            log.info(f"Backoff reset — {elapsed:.0f}s since last alert (quiet period)")
            state["backoff_index"] = 0

        current_debounce = self._backoff_intervals[state["backoff_index"]]
        if elapsed < current_debounce:
            remaining = current_debounce - elapsed
            log.debug(f"Alert debounced — next in {remaining:.0f}s (interval={current_debounce}s)")
            return False

        state["previous"] = (state["last_time"], state["backoff_index"])
        state["last_time"] = now
        next_idx = min(state["backoff_index"] + 1, len(self._backoff_intervals) - 1)
        next_interval = self._backoff_intervals[next_idx]
        log.debug(f"Next alert interval: {next_interval}s")
        state["backoff_index"] = next_idx
        return True

    def _handle_camera_error(self) -> None:
        self._on_status_change("error")
        self._on_camera_error()
