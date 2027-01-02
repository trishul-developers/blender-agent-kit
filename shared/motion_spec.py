"""Semantic checks across independently versioned motion declarations."""
from __future__ import annotations

import math
from pathlib import Path

from shared.motion_schema import read_motion_json, validate_motion_schema

_SCHEMA = Path(__file__).resolve().parents[1] / "schemas" / "motion-check.schema.json"
LOADED = frozenset(("grip", "support", "transfer"))


class MissingSurfaceEvidence(ValueError):
    """A pair cannot be evaluated, even before scene sampling."""

    def __init__(self, pair, field, clips):
        self.pair = pair
        self.field = field
        self.references = [(clip.get("name"), interval) for clip in clips if isinstance(clip, dict)
                           and isinstance(clip.get("surface_intervals"), list)
                           for interval in clip["surface_intervals"]
                           if isinstance(interval, dict) and interval.get("pair") == pair.get("id")]
        super().__init__(f"Surface pair {pair.get('id')!r} requires {field}")


def _index(items, key, label):
    result = {}
    for item in items:
        name = item[key]
        if not name.strip() or name in result:
            raise ValueError(f"Blank or duplicate {label}: {name!r}")
        result[name] = item
    return result


def _geometry(geometry, label):
    def reject(reason):
        raise ValueError(f"{label}: {reason}")

    if "object" in geometry and "track" in geometry:
        reject("choose an object or a track, not both")
    if "reimport_object" in geometry and "object" not in geometry:
        reject("reimport_object requires a source object")
    if geometry["kind"] == "mesh":
        if "vertex_group" in geometry and "vertex_indices" in geometry:
            reject("choose a vertex group or vertex indices, not both")
        if ("vertex_group" in geometry or "vertex_indices" in geometry) and "topology_sha256" not in geometry:
            reject("selected mesh regions require a topology_sha256 pin")
    if geometry["kind"] == "patch":
        if max(i for tri in geometry["triangles"] for i in tri) >= len(geometry["vertices_m"]):
            reject("triangle vertex index outside the patch")
    if geometry["kind"] == "plane":
        n, t = geometry["normal"], geometry["tangent"]
        if (abs(math.hypot(*n) - 1) > 1e-5 or abs(math.hypot(*t) - 1) > 1e-5 or
            abs(sum(a * b for a, b in zip(n, t))) > 1e-5):
            reject("plane normal and tangent must be perpendicular unit vectors")


def load_motion_spec(path):
    spec = read_motion_json(path)
    if isinstance(spec, dict) and isinstance(spec.get("surface_pairs"), list):
        for pair in spec["surface_pairs"]:
            if isinstance(pair, dict):
                for field in ("calibration", "subject", "surface"):
                    if not pair.get(field) or (field == "calibration" and not str(pair[field]).strip()):
                        raise MissingSurfaceEvidence(pair, field, spec["clips"] if isinstance(spec.get("clips"), list) else [])
    try:
        validate_motion_schema(spec, read_motion_json(_SCHEMA))
    except ValueError as exc:
        raise ValueError(f"Motion check spec: {exc}") from exc
    contacts = _index(spec.get("contacts", []), "id", "contact id")
    pairs = _index(spec.get("surface_pairs", []), "id", "surface pair id")
    clips = _index(spec["clips"], "name", "clip name")
    _index(spec.get("segments", []), "id", "segment id")
    for contact in contacts.values():
        key = {"bone": "bone", "mesh_vertex_group": "vertex_group"}[contact["source_type"]]
        if not contact.get(key):
            raise ValueError(f"Contact {contact['id']!r} requires {key}")
    for seg in spec.get("segments", []):
        if seg.get("bone"):
            invalid = "start_bone" in seg or "end_bone" in seg
        else:
            invalid = not seg.get("start_bone") or not seg.get("end_bone") or seg["start_bone"] == seg["end_bone"]
        if invalid:
            raise ValueError(f"Segment {seg['id']!r}: declare one bone or two distinct endpoints")
    for pair_id, pair in pairs.items():
        for key in ("subject", "surface", "reimport_subject", "reimport_surface", "penetration_subject",
                    "penetration_surface", "proxy_subject", "proxy_surface",
                    "reimport_proxy_subject", "reimport_proxy_surface"):
            if key in pair:
                _geometry(pair[key], f"{pair_id}.{key}")
        plane = pair["penetration"] == "plane"
        if any((pair[key]["kind"] == "plane") != plane for key in ("surface", "reimport_surface") if key in pair):
            raise ValueError(f"Surface pair {pair_id!r}: plane geometry and plane penetration must be declared together")
        if plane and "penetration_surface" in pair:
            raise ValueError(f"Surface pair {pair_id!r}: the plane is the penetration surface")
        for proxy, reimport_proxy in (("proxy_subject", "reimport_proxy_subject"),
                                      ("proxy_surface", "reimport_proxy_surface")):
            if reimport_proxy in pair and proxy not in pair:
                raise ValueError(f"Surface pair {pair_id!r}: {reimport_proxy} requires {proxy}")
            if plane and proxy in pair:
                raise ValueError(f"Surface pair {pair_id!r}: plane penetration is exact and takes no {proxy}")
        if pair["penetration"] == "none" and any(
            key in pair for key in ("penetration_subject", "penetration_surface", "proxy_subject",
                                    "proxy_surface", "reimport_proxy_subject", "reimport_proxy_surface")
        ):
            raise ValueError(
                f"Surface pair {pair_id!r}: penetration \"none\" declares no depth solid and takes no penetration/proxy geometry")
    for name, clip in clips.items():
        lo, hi = clip["frame_start"], clip["frame_end"]

        def span(a, b, label):
            if not lo <= a <= b <= hi:
                raise ValueError(f"Clip {name!r}: invalid {label} range [{a}, {b}] outside [{lo}, {hi}]")

        span(lo, hi, "clip")
        if lo == hi and (clip["type"] == "loop" or clip.get("require_non_frozen")):
            raise ValueError(f"Clip {name!r}: a loop or non-frozen motion needs a positive duration")
        if "sample_step" in clip and not 1 <= clip["sample_step"] <= 1_000_000:
            raise ValueError(f"Clip {name!r}: invalid sample_step")
        if "max_finger_rotation_per_tick_deg" in clip and not clip["max_finger_rotation_per_tick_deg"] > 0:
            raise ValueError(f"Clip {name!r}: invalid max_finger_rotation_per_tick_deg")
        for joint_name, cap in (clip.get("finger_rotation_limits") or {}).items():
            if not joint_name.strip() or not cap > 0:
                raise ValueError(f"Clip {name!r}: invalid finger_rotation_limits entry {joint_name!r}")
        for contact_id, contact in _index(clip.get("contacts", []), "contact_id", f"{name} contact").items():
            if contact_id not in contacts:
                raise ValueError(f"Clip {name!r}: undefined contact {contact_id!r}")
            for a, b in contact["loaded_intervals"]:
                span(a, b, f"{contact_id} loaded interval")
        for hit in clip.get("intended_impacts", []):
            if hit.get("clip", name) != name:
                raise ValueError(f"Clip {name!r}: local impact names a different clip")
            span(hit["start_frame"], hit["end_frame"], "intended impact")
        for track, keys in clip.get("object_tracks", {}).items():
            if not track.strip() or any(a["time_s"] >= b["time_s"] for a, b in zip(keys, keys[1:])):
                raise ValueError(f"Clip {name!r}: track {track!r} must have strictly increasing times")
            if any(abs(math.hypot(*k["rotation_xyzw"]) - 1) > 1e-5 for k in keys):
                raise ValueError(f"Clip {name!r}: track {track!r} requires unit XYZW rotations")
        intervals = _index(clip.get("surface_intervals", []), "id", f"{name} interval")
        for iid, interval in intervals.items():
            span(interval["frame_start"], interval["frame_end"], iid)
            if interval["pair"] not in pairs:
                raise ValueError(f"Clip {name!r}: undefined surface pair {interval['pair']!r}")
            role, tol = interval["role"], interval.get("tolerances", {})
            allowed = interval.get("allowed_motion")
            penetration = pairs[interval["pair"]]["penetration"]
            # "none" pairs declare no depth solid, so max_penetration_mm is not
            # required (an already-declared value is ignored, easing migration);
            # max_crossings is the optional extra everywhere.
            depth_tol = set() if penetration == "none" else {"max_penetration_mm"}
            optional_tol = {"max_crossings"} | {"max_penetration_mm"} if penetration == "none" else {"max_crossings"}
            if role in LOADED:
                required_tol = {"max_gap_mm", "max_drift_mm", "max_twist_deg"} | depth_tol
                if not allowed or "orientation_vertices" not in allowed or not required_tol <= set(tol) <= required_tol | optional_tol:
                    raise ValueError(f"Interval {iid!r}: loaded contact requires motion landmarks and calibrated tolerances {sorted(required_tol)} (max_crossings optional)")
                if (allowed["mode"] == "pivot") != ("anchor_vertex" in allowed):
                    raise ValueError(f"Interval {iid!r}: pivot requires its own anchor_vertex; other modes do not use one")
            elif allowed or role == "clearance" or tol:
                base_tol = {"min_clearance_mm"} | depth_tol
                if allowed or not (base_tol <= set(tol) <= base_tol | optional_tol or set(tol) == {"max_crossings"}):
                    raise ValueError(f"Interval {iid!r}: clearance requires {sorted(base_tol)} (max_crossings optional, or a crossing-only check); allowed_motion is for loaded roles")
            if "max_crossings" in tol and penetration == "plane":
                raise ValueError(f"Interval {iid!r}: crossing checks need finite surfaces, not a plane")
            if interval.get("buffer_ticks") and not (
                "max_crossings" in tol or "min_clearance_mm" in tol or
                (penetration != "none" and "max_penetration_mm" in tol)
            ):
                raise ValueError(f"Interval {iid!r}: buffer_ticks needs a depth, crossing or clearance check")
            if interval.get("rigid_sleeve") and (penetration != "both" or "max_penetration_mm" not in tol):
                raise ValueError(f"Interval {iid!r}: rigid-sleeve collision requires bidirectional penetration (both) and max_penetration_mm")
        for transfer in clip.get("transfers", []):
            a, b = (intervals.get(transfer[k]) for k in ("from", "to"))
            if (not a or not b or a["pair"] == b["pair"] or any(
                r["role"] not in LOADED or not r.get("required", True) for r in (a, b)
            )):
                raise ValueError(f"Clip {name!r}: transfer {transfer} needs two distinct required loaded pairs")
            item = pairs[a["pair"]].get("item")
            if not item or item != pairs[b["pair"]].get("item"):
                raise ValueError(f"Clip {name!r}: transfer {transfer} must support the same declared item")
            if not b["frame_start"] <= a["frame_end"] <= b["frame_end"]:
                raise ValueError(f"Clip {name!r}: transfer {transfer} leaves the item unsupported at release")
    for hit in spec.get("intended_impacts", []):
        if "clip" in hit and hit["clip"] not in clips:
            raise ValueError(f"Intended impact references unknown clip {hit['clip']!r}")
        if hit["start_frame"] > hit["end_frame"]:
            raise ValueError("Reversed intended impact interval")
        if "clip" in hit:
            clip = clips[hit["clip"]]
            if not clip["frame_start"] <= hit["start_frame"] <= hit["end_frame"] <= clip["frame_end"]:
                raise ValueError(f"Intended impact lies outside clip {hit['clip']!r}")
    for take, (lo, hi) in spec.get("fbx_roundtrip", {}).get("expected_takes", {}).items():
        if lo > hi:
            raise ValueError(f"Reversed FBX range for {take!r}")
    return spec
