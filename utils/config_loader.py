"""
Config load / save: reads and writes config.yaml.

A machine-specific overlay, config.local.yaml next to config.yaml (Git
ignored), is deep-merged over the shared file.  Dicts merge key by key; any
other value, lists included, replaces the shared value.  While an overlay
exists, save_config() writes only the values that differ from the shared
file into the overlay and never touches config.yaml.
"""
import copy
import os
from typing import Any, Dict, Optional

import yaml

DEFAULT_CONFIG: Dict[str, Any] = {
    "schedule": {
        "start": "09:00",
        "end": "18:00",
        "weekdays": [0, 1, 2, 3, 4],  # 0=Mon ... 4=Fri
    },
    "camera": {
        "device_index": -1,   # -1 = first-run, prompt user to select
        "fps_high": 15,
        "poll_interval_sec": 0.5,
        "frame_width": 0,     # 0 = driver default resolution
        "frame_height": 0,
    },
    "detection": {
        "pixel_threshold": 25,
        "contour_min_area": 800,
        "brightness_change_threshold": 25,
        "lighting_change_min_coverage": 0.0,
        "lighting_state_regions": [
            [0.52, 0.16, 0.64, 0.30],
            [0.83, 0.14, 1.00, 0.28],
        ],
        "lighting_state_pixel_threshold": 220,
        "lighting_state_min_bright_ratio": 0.15,
        "dark_motion_pixel_threshold_multiplier": 2.0,
        "dark_motion_area_multiplier": 4.0,
        "evidence_fps": 2,
        "pre_event_buffer_sec": 3,
        "person_tracking_duration_sec": 15,
        "evidence_retention_days": 7,
        "evidence_cleanup_interval_hours": 6,
        "person_model_path": "models/person_detection_nanodet_2022nov.onnx",
        "person_confidence_threshold": 0.30,
        "person_direct_confidence_threshold": 0.70,
        "person_upright_confidence_threshold": 0.50,
        "person_upright_max_aspect_ratio": 1.25,
        "face_model_path": "models/face_detection_yunet_2023mar.onnx",
        "face_confidence_threshold": 0.60,
        "owner_recognition_enabled": True,
        "owner_faces_dir": "owner_faces",
        "owner_model_path": "models/face_recognition_sface_2021dec.onnx",
        "owner_match_threshold": 0.45,
        "owner_check_duration_sec": 4,
        "owner_pause_minutes": 90,
        "owner_pause_notify": False,
        "person_detection_regions": [
            [0.0, 0.0, 1.0, 1.0],
            [0.25, 0.10, 0.80, 1.0],
            [0.45, 0.20, 0.85, 0.95],
        ],
        "person_nms_threshold": 0.3,
        "person_min_box_height_ratio": 0.0,
        "backoff_intervals_sec": [300, 900, 1800, 3600],
        "quiet_reset_sec": 1800,
        "no_person_retry_sec": 10,
        "dark_poll_max_sec": 4.0,
        "dark_poll_step_min": 5,
    },
    "telegram": {
        "credentials_file": "telegram_credentials.yaml",
        "timeout_sec": 20,
        "retries": 3,
        "command_poll_timeout_sec": 20,
        "clip_duration_sec": 5,
        "clip_fps": 2,
        "clip_max_width": 640,
        "notify_no_person": True,
    },
    "logging": {
        "level": "INFO",
    },
}

_CONFIG_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "config.yaml")


def local_config_path(path: str = _CONFIG_PATH) -> str:
    """Return the machine-specific overlay path for a shared config path."""
    root, ext = os.path.splitext(path)
    return f"{root}.local{ext or '.yaml'}"


def _read_yaml(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a YAML mapping")
    return data


def _write_yaml(data: Dict[str, Any], path: str) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, default_flow_style=False)


def deep_merge(base: Dict[str, Any], overlay: Dict[str, Any]) -> Dict[str, Any]:
    """Return base with overlay merged in; nested dicts merge, other values replace."""
    merged = copy.deepcopy(base)
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def _diff(cfg: Dict[str, Any], base: Dict[str, Any]) -> Dict[str, Any]:
    """Return the parts of cfg that differ from base."""
    out: Dict[str, Any] = {}
    for key, value in cfg.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            nested = _diff(value, base[key])
            if nested:
                out[key] = nested
        elif key not in base or base[key] != value:
            out[key] = copy.deepcopy(value)
    return out


def _with_defaults(cfg: Dict[str, Any]) -> Dict[str, Any]:
    for key, val in DEFAULT_CONFIG.items():
        if key not in cfg:
            cfg[key] = copy.deepcopy(val)
    return cfg


def load_config(path: str = _CONFIG_PATH) -> Dict[str, Any]:
    """Load config.yaml plus config.local.yaml; write defaults if neither exists."""
    local_path = local_config_path(path)
    if not os.path.exists(path):
        if not os.path.exists(local_path):
            save_config(DEFAULT_CONFIG, path)
            return copy.deepcopy(DEFAULT_CONFIG)
        base: Dict[str, Any] = {}
    else:
        base = _read_yaml(path)

    cfg = _with_defaults(base)
    if os.path.exists(local_path):
        cfg = deep_merge(cfg, _read_yaml(local_path))
    return cfg


def save_config(cfg: Dict[str, Any], path: str = _CONFIG_PATH) -> None:
    """Persist cfg: into the local overlay if one exists, else into config.yaml."""
    local_path = local_config_path(path)
    if os.path.exists(local_path):
        base: Optional[Dict[str, Any]] = (
            _read_yaml(path) if os.path.exists(path) else {}
        )
        _write_yaml(_diff(cfg, _with_defaults(base)), local_path)
        return
    _write_yaml(cfg, path)
