"""Declarative motion-transition specification loading and semantic checks."""
from __future__ import annotations

import copy
import math
from pathlib import Path

from shared.motion_schema import load_schema_instance

_SCHEMA = Path(__file__).resolve().parents[1] / "schemas" / "transition.schema.json"


class TransitionError(ValueError):
    """Structured preflight/selection/verification error with a stable code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message

DEFAULT_TOLERANCES = {
    "max_root_jump_mm": 1.0,
    "max_seam_heading_deg": 0.5,
    "max_seam_pose_deg": 0.5,
    "max_seam_position_mm": 1.5,
    "max_seam_angular_velocity_step_deg_s": 180.0,
    "max_seam_linear_velocity_step_m_s": 0.25,
    "max_angular_velocity_deg_s": 720.0,
    "max_angular_accel_step_deg_s": 240.0,
    "max_linear_velocity_m_s": 5.0,
    "max_linear_velocity_step_m_s": 2.5,
}

DEFAULT_SEARCH = {
    "outgoing_step_frames": 1.0,
    "incoming_step_frames": 1.0,
    "max_window_pairs": 256,
    "max_reported_rejections": 32,
    "weights": {
        "phase": 10.0,
        "pose_deg": 1.0,
        "pose_position_mm": 0.05,
        "linear_velocity_m_s": 20.0,
        "angular_velocity_deg_s": 0.05,
    },
}

DEFAULT_VERIFICATION = {
    "tail_s": 0.5,
    "head_s": 0.5,
    "sample_rate_hz": 60.0,
    "allowed_unmapped_bones": [],
}

DEFAULT_PREVIEW = {
    "width": 480,
    "height": 360,
    "samples": 8,
    "sheet_radius_frames": 2,
    "camera_location_m": [4.2, -4.8, 2.4],
    "camera_target_m": [0.25, 0.0, 0.85],
    "ortho_scale_m": 3.2,
}

DEFAULT_CONTACT_SCOPE = ["outgoing_tail", "transition", "incoming_head"]


def resolve_bone(spec: dict, name: str) -> str:
    """Resolve a logical bone name declared in the spec to the rig bone name."""
    return spec.get("bone_map", {}).get(name, name)


def _geometry(surface: dict, label: str) -> None:
    def reject(reason: str):
        raise ValueError(f"{label}: {reason}")

    if surface["kind"] == "plane":
        n, t = surface["normal"], surface["tangent"]
        if abs(math.hypot(*n) - 1.0) > 1e-5 or abs(math.hypot(*t) - 1.0) > 1e-5:
            reject("plane normal and tangent must be unit vectors")
        if abs(sum(a * b for a, b in zip(n, t))) > 1e-5:
            reject("plane normal and tangent must be perpendicular")
    elif surface["kind"] == "patch":
        count = len(surface["vertices_m"])
        if any(i >= count for tri in surface["triangles"] for i in tri):
            reject("triangle vertex index outside the patch")
    elif surface["kind"] == "mesh":
        if "vertex_group" in surface and "vertex_indices" in surface:
            reject("choose a vertex group or vertex indices, not both")
        if ("vertex_group" in surface or "vertex_indices" in surface) and "topology_sha256" not in surface:
            reject("selected mesh regions require a topology_sha256 pin")


def _phase_markers(block: dict, label: str) -> None:
    seen = set()
    for marker in block.get("phase_markers", []):
        frame = float(marker["frame"])
        if not math.isfinite(frame):
            raise ValueError(f"{label}: non-finite phase marker frame")
        if frame in seen:
            raise ValueError(f"{label}: duplicate phase marker at frame {frame:g}")
        seen.add(frame)
        if "support" in marker and not marker["support"]:
            raise ValueError(f"{label}: phase marker support list cannot be empty")
        if len(set(marker.get("support", []))) != len(marker.get("support", [])):
            raise ValueError(f"{label}: duplicate support bone in phase marker")


def load_transition_spec(path) -> dict:
    spec = copy.deepcopy(load_schema_instance(path, _SCHEMA, "Transition spec"))
    root = spec["root"]
    root["heading_axis"] = root.get("heading_axis", "Z")
    root.setdefault("rotation_intent", "shortest_path")
    if root["rotation_intent"] not in ("shortest_path", "preserve_heading"):
        raise ValueError("Transition spec: unknown root rotation_intent")
    if not root["bone"].strip():
        raise ValueError("Transition spec: blank root bone")
    bone_map = spec.setdefault("bone_map", {})
    for logical, target in bone_map.items():
        if not logical.strip() or not target.strip():
            raise ValueError("Transition spec: blank bone_map entry")
        if logical == root["bone"] and target != root["bone"]:
            raise ValueError("Transition spec: root bone cannot be remapped")
    targets = list(bone_map.values())
    if len(set(targets)) != len(targets):
        raise ValueError("Transition spec: bone_map maps multiple names to the same rig bone")

    for key, label in (("outgoing", "outgoing"), ("incoming", "incoming")):
        block = spec[key]
        window = block["window"]
        lo, hi = float(window["frame_start"]), float(window["frame_end"])
        if not (math.isfinite(lo) and math.isfinite(hi)) or lo > hi:
            raise ValueError(f"Transition spec: invalid {label} window [{lo:g}, {hi:g}]")
        _phase_markers(block, label)

    contacts = spec.setdefault("contacts", [])
    seen = set()
    for contact in contacts:
        cid = contact["id"]
        if not cid.strip() or cid in seen:
            raise ValueError(f"Transition spec: blank or duplicate contact id {cid!r}")
        seen.add(cid)
        contact["point"] = contact.get("point", "tail")
        contact["penetration"] = contact.get("penetration", "plane")
        contact["scope"] = list(contact.get("scope", DEFAULT_CONTACT_SCOPE))
        contact["required"] = bool(contact.get("required", True))
        contact["require_support_phase"] = bool(contact.get("require_support_phase", False))
        surface = contact["surface"]
        _geometry(surface, f"contact {cid!r} surface")
        if (surface["kind"] == "plane") != (contact["penetration"] == "plane"):
            raise ValueError(
                f"contact {cid!r}: plane geometry and plane penetration must be declared together"
            )
        if contact["require_support_phase"] and contact["required"]:
            for key in ("outgoing", "incoming"):
                markers = spec[key].get("phase_markers") or []
                if not any("support" in m for m in markers):
                    raise ValueError(
                        f"contact {cid!r}: require_support_phase needs {key} phase markers with support"
                    )

    search = spec.setdefault("search", {})
    for key, value in DEFAULT_SEARCH.items():
        if key == "weights":
            weights = search.setdefault("weights", {})
            for wk, wv in value.items():
                weights.setdefault(wk, wv)
        else:
            search.setdefault(key, value)

    tolerances = spec.setdefault("tolerances", {})
    for key, value in DEFAULT_TOLERANCES.items():
        tolerances.setdefault(key, value)

    verification = spec.setdefault("verification", {})
    for key, value in DEFAULT_VERIFICATION.items():
        verification.setdefault(key, copy.deepcopy(value))
    span = max(spec["duration_s"], verification["tail_s"], verification["head_s"])
    if span * verification["sample_rate_hz"] > 200_000:
        raise ValueError("Transition verification exceeds 200,000 intervals per phase")

    preview = spec.setdefault("preview", {})
    for key, value in DEFAULT_PREVIEW.items():
        preview.setdefault(key, copy.deepcopy(value))
    spec.setdefault("output", {})

    # Cross-field sanity: duration and tolerance semantics are already numeric in schema.
    if spec["duration_s"] <= 0:
        raise ValueError("Transition spec: duration_s must be positive")
    return spec
