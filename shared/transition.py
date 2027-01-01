"""Headless deterministic motion-transition selection, authoring, verification and reporting."""
from __future__ import annotations

import argparse
import copy
import math
import re
from pathlib import Path
from typing import Any

from shared.motion_clock import FRAME_EPS, scene_fps
from shared.transition_math import (
    angular_velocity_vec_deg_s,
    axis_vector,
    blend_quat,
    blend_quat_hermite,
    candidate_total,
    compare_window_states,
    contact_compatibility,
    enumerate_candidate_frames,
    hermite_vec3,
    linear_velocity_vec,
    phase_at_frame,
    rank_candidates,
    rotate_about_axis,
    window_phase_score,
    wrap_deg,
)
from shared.transition_spec import TransitionError, load_transition_spec, resolve_bone
from shared.transition_verify import (
    apply_alignment,
    compute_alignment,
    failure_record,
    grid_frames,
    playback_frames,
    stage_result,
    verify_timeline,
)


def _preflight_error(code: str, message: str, *, stage: str = "preflight") -> dict[str, Any]:
    row = failure_record(
        stage=stage, clip=None, phase=None, frame=None, time_s=None, target="transition",
        check="preflight" if stage == "preflight" else "transition", code=code,
        measured=None, threshold=None, units=None, message=message,
    )
    return {
        "status": "error", "passed": False, "error": message,
        "first_failure": row, "first_failing_stage": stage,
        "failures": [row], "warnings": [], "unverified": [],
    }


def _error_report(code: str, message: str, *, stage: str, extra: dict | None = None) -> dict[str, Any]:
    row = failure_record(
        stage=stage, clip="transition", phase=None, frame=None, time_s=None, target="transition",
        check="transition", code=code, measured=None, threshold=None, units=None, message=message,
    )
    report = {
        "status": "error", "passed": False, "error": message,
        "first_failure": row, "first_failing_stage": stage,
        "failures": [row], "warnings": [], "unverified": [],
    }
    if extra:
        report.update(extra)
    if code in {"unsupported_alignment", "unsupported_rotation_intent", "unsupported_rig_transform"}:
        row["required"] = True
        report.update(failures=[], unverified=[row])
        report[stage] = stage_result(stage, unverified=[row])
    return report


def _check_saved_heading(report, captures, blend, root, axis):
    """Integrate relative world rotations on reopened playback, not authored key values."""
    if blend.get("rotation_intent") != "preserve_heading":
        return
    rows = captures["phases"]["transition"]
    component = "XYZ".index(axis)
    measured = math.fsum(
        angular_velocity_vec_deg_s(a["root_quat"], b["root_quat"], 1.0)[component]
        for a, b in zip(rows, rows[1:])
    )
    requested = blend["requested_heading_deg"]
    error = abs(measured - requested)
    report["rotation_intent"] = {
        "policy": "preserve_heading", "requested_heading_deg": requested,
        "measured_heading_deg": round(measured, 6), "error_deg": round(error, 6),
    }
    if error > .01:
        issue = failure_record(
            stage="saved_result", clip="transition", phase="transition", frame=rows[-1]["frame"],
            time_s=rows[-1]["t"], target=root, check="rotation_intent", code="heading_winding_mismatch",
            measured=error, threshold=.01, units="deg",
            message=f"Saved playback accumulated {measured:g}° instead of {requested:g}°.",
        )
        report["failures"].append(issue)
        report.update(status="fail", passed=False, first_failure=report["first_failure"] or issue)


def _prepare_rig(spec: dict):
    import bpy

    armature_name = spec.get("armature_name")
    if armature_name:
        rig = bpy.context.view_layer.objects.get(armature_name)
        if rig is None or rig.type != "ARMATURE":
            raise TransitionError("missing_armature", f"Armature {armature_name!r} was not found in the scene.")
        return rig
    armatures = [obj for obj in bpy.context.view_layer.objects if obj.type == "ARMATURE"]
    if not armatures:
        raise TransitionError("missing_armature", "No armature object exists in the scene.")
    if len(armatures) > 1:
        names = ", ".join(sorted(obj.name for obj in armatures))
        raise TransitionError(
            "ambiguous_armature",
            f"Scene has {len(armatures)} armatures ({names}); declare armature_name in the spec.",
        )
    return armatures[0]


def _resolve_markers(spec: dict, which: str, bone_map: dict[str, str]) -> list[dict]:
    markers: list[dict] = []
    for marker in spec[which].get("phase_markers") or []:
        row: dict[str, Any] = {"frame": float(marker["frame"]), "phase": marker["phase"]}
        if "support" in marker:
            row["support"] = sorted({bone_map.get(name, name) for name in marker["support"]})
        markers.append(row)
    return markers


def _validate_constraint_target(rig, target, subtarget):
    if target.type == "ARMATURE" and subtarget and subtarget not in target.pose.bones:
        raise TransitionError("unsupported_alignment", f"Missing target bone {target.name!r}/{subtarget!r}.")
    # Only the rig's own selected slot contributes events to the playback clock.
    # An external animation or driven parent could hide motion between those events.
    while target is not None and target != rig:
        ad = target.animation_data
        if ((ad and (ad.action or ad.drivers or ad.nla_tracks))
                or any(not c.mute and c.influence > 0 for c in target.constraints)):
            raise TransitionError("unsupported_alignment",
                                  f"External target {target.name!r} has independent animation or constraints.")
        target = target.parent


def _prepare_bones(spec: dict, rig) -> dict[str, Any]:
    root_bone = resolve_bone(spec, spec["root"]["bone"])
    pose_bones = rig.pose.bones
    if root_bone not in pose_bones:
        raise TransitionError("missing_root_bone", f"Root bone {root_bone!r} is missing from rig {rig.name!r}.")
    bone_map = dict(spec.get("bone_map") or {})
    mapped_targets = []
    for logical, target in bone_map.items():
        if target not in pose_bones:
            raise TransitionError(
                "missing_bone", f"bone_map maps {logical!r} to {target!r}, which is missing from rig {rig.name!r}.",
            )
        if target not in mapped_targets:
            mapped_targets.append(target)

    used = [root_bone, *[b for b in mapped_targets if b != root_bone]]
    contacts: list[dict] = []
    for contact in spec.get("contacts") or []:
        row = copy.deepcopy(contact)
        row["bone"] = resolve_bone(spec, contact["bone"])
        if row["bone"] not in pose_bones:
            raise TransitionError(
                "missing_bone", f"Contact {contact['id']!r} references bone {row['bone']!r}, missing from the rig.",
            )
        if row["bone"] not in used:
            used.append(row["bone"])
        contacts.append(row)

    allowed = set(spec["verification"].get("allowed_unmapped_bones") or [])
    rig_bone_names = [pb.name for pb in pose_bones]
    unmapped = [name for name in rig_bone_names if name not in set(used) and name not in allowed]
    if unmapped:
        raise TransitionError(
            "unmapped_bones",
            "Rig bones are neither mapped nor in verification.allowed_unmapped_bones: " + ", ".join(unmapped),
        )
    used_ordered = [name for name in rig_bone_names if name in set(used)]
    root_data = rig.data.bones.get(root_bone)
    if root_data is not None and root_data.parent is not None:
        raise TransitionError("unsupported_root_parent", f"Root bone {root_bone!r} must not have a parent bone.")
    root_pb = pose_bones[root_bone]
    active_constraints = [
        con.name for con in root_pb.constraints
        if not con.mute and float(getattr(con, "influence", 1.0)) > 0.0
    ]
    if active_constraints:
        raise TransitionError(
            "unsupported_root_constraint",
            f"Root bone {root_bone!r} has active constraints ({', '.join(active_constraints)}); "
            "constraints on the root cannot be evaluated without double evaluation.",
        )
    if any(not c.mute and c.influence > 0 for c in rig.constraints):
        raise TransitionError("unsupported_alignment", "Active armature object constraints can override alignment.")
    constrained = False
    for pb in pose_bones:
        for constraint in pb.constraints:
            if constraint.mute or constraint.influence <= 0:
                continue
            constrained = True
            if constraint.type in {"IK", "SPLINE_IK"} and root_pb in pb.parent_recursive:
                depth = list(pb.parent_recursive).index(root_pb) + 1
                if constraint.type == "IK" and not constraint.use_tail:
                    depth -= 1
                if not constraint.chain_count or constraint.chain_count > depth:
                    raise TransitionError("unsupported_alignment", f"{pb.name!r} IK chain controls the root.")
            if constraint.type in {"COPY_TRANSFORMS", "COPY_LOCATION", "COPY_ROTATION", "IK", "SPLINE_IK"}:
                if not constraint.target or not constraint.is_valid:
                    raise TransitionError("unsupported_alignment", f"{pb.name!r} has an unresolved constraint target.")
            for prefix in ("", "pole_"):
                target = getattr(constraint, prefix + "target", None)
                if target is not None:
                    _validate_constraint_target(rig, target, getattr(constraint, prefix + "subtarget", ""))
    return {
        "root_bone": root_bone,
        "constrained": constrained,
        "bone_map": bone_map,
        "contacts": contacts,
        "used_bones": used_ordered,
        "non_root_bones": [b for b in used_ordered if b != root_bone],
    }


def _resolve_action_window(spec: dict, which: str, rig) -> dict[str, Any]:
    from shared.transition_blender import resolve_action, resolve_action_slot, slot_range, validate_pose_channels

    block = spec[which]
    action = resolve_action(block["action"], rig.name)
    slot = resolve_action_slot(action, block.get("slot"))
    validate_pose_channels(rig, action, slot)
    window = block["window"]
    lo, hi = float(window["frame_start"]), float(window["frame_end"])
    ar_lo, ar_hi = slot_range(action, slot)
    if lo < ar_lo - FRAME_EPS or hi > ar_hi + FRAME_EPS:
        raise TransitionError(
            "window_out_of_range",
            f"{which}.window [{lo:g}, {hi:g}] is outside action {action.name!r} range [{ar_lo:g}, {ar_hi:g}].",
        )
    return {
        "action": action,
        "slot": slot,
        "window": (max(lo, ar_lo), min(hi, ar_hi)),
        "action_range": (ar_lo, ar_hi),
        "action_name": action.name,
        "slot_identifier": slot.identifier if slot is not None else None,
    }


def _velocity_interval(frame: float, ar_lo: float, ar_hi: float, h_frames: float,
                       prefer: str = "backward") -> tuple[float, float]:
    frame = float(frame)
    backward = (max(ar_lo, frame - h_frames), frame)
    forward = (frame, min(ar_hi, frame + h_frames))
    if prefer == "forward":
        if frame + h_frames <= ar_hi + FRAME_EPS:
            return forward
        if frame - h_frames >= ar_lo - FRAME_EPS:
            return backward
        return (frame, ar_hi) if frame < ar_hi - FRAME_EPS else (ar_lo, frame)
    if frame - h_frames >= ar_lo - FRAME_EPS:
        return backward
    if frame + h_frames <= ar_hi + FRAME_EPS:
        return forward
    return (ar_lo, frame) if frame > ar_lo + FRAME_EPS else (frame, ar_hi)


def _velocity_view(samples: dict[float, dict], frames: tuple[float, float], fps: float,
                   bones: list[str]) -> dict[str, Any]:
    a, b = float(frames[0]), float(frames[1])
    dt = (b - a) / fps
    if dt <= 1e-9:
        zero = (0.0, 0.0, 0.0)
        return {
            "root_linear_m_s": zero,
            "root_angular_deg_s": zero,
            "local_angular_deg_s": {bone: zero for bone in bones},
            "basis_angular_deg_s": {bone: zero for bone in bones},
            "basis_linear_per_s": {bone: zero for bone in bones},
        }
    sa, sb = samples[a], samples[b]
    local_ang = {}
    basis_ang = {}
    for bone in bones:
        qa = sa["local_quats"].get(bone)
        qb = sb["local_quats"].get(bone)
        if qa is None or qb is None:
            local_ang[bone] = (0.0, 0.0, 0.0)
        else:
            local_ang[bone] = angular_velocity_vec_deg_s(qa, qb, dt)
        ba = sa.get("basis", {}).get(bone, {}).get("quat")
        bb = sb.get("basis", {}).get(bone, {}).get("quat")
        if ba is None or bb is None:
            basis_ang[bone] = (0.0, 0.0, 0.0)
        else:
            basis_ang[bone] = angular_velocity_vec_deg_s(ba, bb, dt)
    return {
        "root_linear_m_s": linear_velocity_vec(sa["root_pos"], sb["root_pos"], dt),
        "root_angular_deg_s": angular_velocity_vec_deg_s(sa["root_quat"], sb["root_quat"], dt),
        "local_angular_deg_s": local_ang,
        "basis_angular_deg_s": basis_ang,
        "basis_linear_per_s": {
            bone: linear_velocity_vec(sa["basis"][bone]["loc"], sb["basis"][bone]["loc"], dt)
            for bone in bones
        },
    }


def _state_view(state: dict) -> dict[str, Any]:
    return {
        "root_pos": state["root_pos"],
        "root_quat": state["root_quat"],
        "heads": state["heads"],
        "local_quats": state["local_quats"],
    }


def _select_windows(spec: dict, rig, out_info: dict, in_info: dict, bones_ctx: dict,
                    out_markers: list[dict], in_markers: list[dict], fps: float) -> dict[str, Any]:
    from shared.transition_blender import sample_action_states

    search = spec["search"]
    rate = float(spec["verification"]["sample_rate_hz"])
    h_frames = fps / rate
    out_candidates = enumerate_candidate_frames(
        out_info["window"][0], out_info["window"][1], float(search["outgoing_step_frames"]),
    )
    in_candidates = enumerate_candidate_frames(
        in_info["window"][0], in_info["window"][1], float(search["incoming_step_frames"]),
    )
    # Subsample the Cartesian product before touching the dependency graph.
    total_pairs = len(out_candidates) * len(in_candidates)
    max_pairs = int(search["max_window_pairs"])
    truncated = total_pairs > max_pairs
    count = min(max_pairs, total_pairs)
    indices = (divmod(j * total_pairs // count, len(in_candidates)) for j in range(count))
    pairs = [(out_candidates[o], in_candidates[i]) for o, i in indices]
    tail_frames = spec["verification"]["tail_s"] * fps
    head_frames = spec["verification"]["head_s"] * fps

    def has_tail(frame):
        return min(frame - out_info["action_range"][0], tail_frames) > FRAME_EPS

    def has_head(frame):
        return min(in_info["action_range"][1] - frame, head_frames) > FRAME_EPS

    # A tiny budget must not be spent entirely on structurally invalid edges.
    if truncated and not any(has_tail(o) and has_head(i) for o, i in pairs):
        first_exit = next((f for f in out_candidates if has_tail(f)), None)
        first_entry = next((f for f in in_candidates if has_head(f)), None)
        if first_exit is not None and first_entry is not None:
            pairs[-1] = (first_exit, first_entry)
    exits = sorted({o for o, _ in pairs})
    entries_in = sorted({i for _, i in pairs})
    out_frames = set(exits)
    out_intervals = {}
    for frame in exits:
        interval = _velocity_interval(frame, out_info["action_range"][0], out_info["action_range"][1],
                                      h_frames, prefer="backward")
        out_intervals[frame] = interval
        out_frames.update(interval)
    in_frames = set(entries_in)
    in_intervals = {}
    for frame in entries_in:
        interval = _velocity_interval(frame, in_info["action_range"][0], in_info["action_range"][1],
                                      h_frames, prefer="forward")
        in_intervals[frame] = interval
        in_frames.update(interval)
    anchor_frame = float(in_info["action_range"][0])
    in_frames.add(anchor_frame)

    non_root = bones_ctx["non_root_bones"]
    root_bone = bones_ctx["root_bone"]
    out_samples = sample_action_states(
        rig, out_info["action"], out_info["slot"], sorted(out_frames),
        bones=[root_bone, *non_root], root_bone=root_bone,
    )
    in_samples = sample_action_states(
        rig, in_info["action"], in_info["slot"], sorted(in_frames),
        bones=[root_bone, *non_root], root_bone=root_bone,
    )
    out_states = {f: _state_view(out_samples[f]) for f in exits}
    in_states = {f: _state_view(in_samples[f]) for f in entries_in}
    out_velocities = {
        f: _velocity_view(out_samples, out_intervals[f], fps, [root_bone, *non_root]) for f in exits
    }
    in_velocities = {
        f: _velocity_view(in_samples, in_intervals[f], fps, [root_bone, *non_root]) for f in entries_in
    }

    up_axis = spec["root"].get("heading_axis", "Z")
    contacts = bones_ctx["contacts"]
    entries = []
    current_exit = None
    aligned_frames = {}
    if bones_ctx["constrained"]:
        for o, i in pairs:
            aligned_frames.setdefault(o, set()).update((i, *in_intervals[i]))
    for out_f, in_f in pairs:
        reasons: list[str] = []
        if not has_tail(out_f):
            reasons.append("insufficient_transition_samples: no outgoing tail for seam velocity")
        if not has_head(in_f):
            reasons.append("insufficient_transition_samples: no incoming head for seam velocity")
        for contact in contacts:
            ok, why = contact_compatibility(contact, out_markers, in_markers, out_f, in_f, None)
            if not ok:
                reasons.extend(f"{contact['id']}: {reason}" for reason in why)
        state_in, velocity_in = in_states[in_f], in_velocities[in_f]
        if bones_ctx["constrained"]:
            # World targets do not follow the root. Evaluate only the sampled
            # pairs, keeping at most one exit's aligned states in memory.
            if current_exit != out_f:
                current_exit = out_f
                pad = compute_alignment(out_samples[out_f], in_samples[anchor_frame], spec)
                aligned = sample_action_states(
                    rig, in_info["action"], in_info["slot"], sorted(aligned_frames[out_f]),
                    bones=[root_bone, *non_root], root_bone=root_bone, alignment=pad,
                )
            state_in = aligned[in_f]
            velocity_in = _velocity_view(aligned, in_intervals[in_f], fps, [root_bone, *non_root])
        comparison = compare_window_states(
            state_out=out_states[out_f], velocity_out=out_velocities[out_f],
            state_in=state_in, velocity_in=velocity_in,
            bones=[root_bone, *non_root], root_bone=root_bone, up_axis=up_axis,
        )
        if bones_ctx["constrained"]:
            # The public diagnostic is the original, pre-alignment heading difference.
            from shared.transition_math import heading_deg
            comparison["heading_delta_deg"] = round(wrap_deg(
                heading_deg(in_states[in_f]["root_quat"], up_axis)
                - heading_deg(out_states[out_f]["root_quat"], up_axis)), 6)
        out_marker = phase_at_frame(out_markers, out_f)
        in_marker = phase_at_frame(in_markers, in_f)
        entries.append({
            "out_frame": round(float(out_f), 9),
            "in_frame": round(float(in_f), 9),
            "out_phase": out_marker.get("phase") if out_marker else None,
            "in_phase": in_marker.get("phase") if in_marker else None,
            "phase_score": window_phase_score(out_markers, in_markers, out_f, in_f),
            **comparison,
            "compatible": not reasons,
            "rejection_reasons": reasons,
        })
    ranking = rank_candidates(entries, search)
    selected = ranking["selected"]
    top = []
    for row in ranking["ranked"][:5]:
        top.append({
            key: row.get(key) for key in (
                "out_frame", "in_frame", "out_phase", "in_phase", "total_score", "phase_score",
                "pose_deg", "aligned_position_mm", "linear_velocity_m_s", "angular_velocity_deg_s",
                "heading_delta_deg",
            )
        })
    if selected is None:
        failure = failure_record(
            stage="source_selection", clip="transition", phase="selection", frame=None, time_s=None,
            target="window_pair", check="window_selection", code="no_compatible_window",
            measured=0, threshold=1, units="candidates",
            message=(
                f"No compatible outgoing/incoming window pair was found among {len(entries)} evaluated "
                f"pair(s); {ranking['rejected_total']} rejected."
            ),
        )
        report = stage_result(
            "source_selection", failures=[failure],
            candidates={
                "outgoing_frames": len(out_candidates), "incoming_frames": len(in_candidates),
                "total_pairs": total_pairs, "evaluated_pairs": len(entries),
                "truncated": truncated, "max_window_pairs": max_pairs,
                "outgoing_step_frames": float(search["outgoing_step_frames"]),
                "incoming_step_frames": float(search["incoming_step_frames"]),
            },
            selected=None, ranked_top=top, candidates_evaluated=ranking["candidates_evaluated"],
            compatible_candidates=ranking["compatible_candidates"],
            rejected_total=ranking["rejected_total"],
            rejected_candidates=ranking["rejected_candidates"],
            rejected_trimmed=ranking["rejected_trimmed"],
            weights=dict(search.get("weights") or {}),
        )
        return {
            "report": report, "selected": None,
            "out_samples": out_samples, "in_samples": in_samples,
            "out_intervals": out_intervals, "in_intervals": in_intervals,
            "anchor_frame": anchor_frame,
        }
    report = stage_result(
        "source_selection",
        candidates={
            "outgoing_frames": len(out_candidates), "incoming_frames": len(in_candidates),
            "total_pairs": total_pairs, "evaluated_pairs": len(entries),
            "truncated": truncated, "max_window_pairs": max_pairs,
            "outgoing_step_frames": float(search["outgoing_step_frames"]),
            "incoming_step_frames": float(search["incoming_step_frames"]),
        },
        selected=selected, ranked_top=top, candidates_evaluated=ranking["candidates_evaluated"],
        compatible_candidates=ranking["compatible_candidates"],
        rejected_total=ranking["rejected_total"],
        rejected_candidates=ranking["rejected_candidates"],
        rejected_trimmed=ranking["rejected_trimmed"],
        weights=dict(search.get("weights") or {}),
    )
    return {
        "report": report, "selected": selected,
        "out_samples": out_samples, "in_samples": in_samples,
        "out_intervals": out_intervals, "in_intervals": in_intervals,
        "anchor_frame": anchor_frame,
    }


def _output_action_name(spec: dict) -> str:
    configured = (spec.get("output") or {}).get("action_name")
    if configured:
        return str(configured)
    raw = f"{spec['spec_id']}_transition"
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", raw).strip("_") or "Transition"
    return cleaned[:56]


def _incoming_heading(rig, info, root, start, end, rate, fps, axis, q0, q1, omega0, omega1):
    """Unwrap evaluated orientation changes, not Euler values or quaternion signs."""
    from shared.motion_constraints import quat_from_axis_angle_xyzw, quat_mul_xyzw
    from shared.transition_blender import sample_action_states, slot_fcurves
    from shared.transition_math import quat_angle_deg

    def unsupported(reason):
        raise TransitionError("unsupported_rotation_intent", reason)

    index = "XYZ".index(axis)
    action, slot = info["action"], info["slot"]
    frames = playback_frames(action, slot, start, end, max(rate, fps), fps, interkeys=True)
    # An aliased multi-turn Euler jump can look like a small (or zero) quaternion
    # change. Refuse under-resolved channels instead of choosing a winding.
    pb = rig.pose.bones[root]
    paths = {pb.path_from_id("rotation_euler"), pb.path_from_id("rotation_axis_angle")}
    for curve in slot_fcurves(action, slot):
        if curve.data_path not in paths:
            continue
        if curve.data_path.endswith("rotation_axis_angle") and curve.array_index != 0:
            continue
        previous = curve.evaluate(start)
        for f in frames[1:]:
            value = curve.evaluate(f)
            if abs(value - previous) >= math.radians(179.9):
                unsupported(f"Unresolved angular step at incoming frame {f:g}.")
            previous = value
    states = sample_action_states(rig, action, slot, frames, bones=[root], root_bone=root)
    steps = []
    for a, b in zip(frames, frames[1:]):
        delta = angular_velocity_vec_deg_s(states[a]["root_quat"], states[b]["root_quat"], 1)
        if pb.rotation_mode == "QUATERNION":
            qa, qb = (states[f]["root_basis"]["quat"] for f in (a, b))
            if sum(x*y for x, y in zip(qa, qb)) < 0 and math.hypot(*delta) > .001:
                unsupported(f"Under-resolved quaternion interpolation at incoming frame {b:g}.")
        if math.hypot(*delta) >= 179.9:
            unsupported(f"Ambiguous heading at incoming frame {b:g}.")
        if any(abs(x) > .001 for i, x in enumerate(delta) if i != index):
            unsupported(f"Non-heading rotation at incoming frame {b:g}.")
        steps.append(delta[index])
    angle = math.fsum(steps)
    expected = quat_mul_xyzw(quat_from_axis_angle_xyzw(axis_vector(axis), angle), q0)
    if quat_angle_deg(expected, q1) > .001 or any(
            abs(x) > .01 for omega in (omega0, omega1) for i, x in enumerate(omega) if i != index):
        unsupported("preserve_heading requires compatible root tilt and heading-only boundary velocities.")
    return angle


def _blend_scalar_triple(a, b, u: float) -> tuple[float, float, float]:
    return tuple(float(a[i]) + (float(b[i]) - float(a[i])) * u for i in range(3))  # type: ignore[return-value]


def _generate_transition(rig, spec: dict, bones_ctx: dict, selection: dict,
                         out_info: dict, in_info: dict, fps: float, action_name: str) -> dict[str, Any]:
    from shared.transition_blender import author_action, root_world_to_basis
    from shared.transition_math import heading_deg

    selected = selection["selected"]
    out_frame = float(selected["out_frame"])
    in_frame = float(selected["in_frame"])
    out_samples = selection["out_samples"]
    in_samples = selection["in_samples"]
    root_bone = bones_ctx["root_bone"]
    non_root = bones_ctx["non_root_bones"]
    out_state = out_samples[out_frame]
    in_state = in_samples[in_frame]
    anchor_state = in_samples[selection["anchor_frame"]]
    alignment = compute_alignment(out_state, anchor_state, spec)
    up_axis = alignment["up_axis"]
    yaw = float(alignment["yaw_deg"])
    aligned_in = apply_alignment(in_state, alignment)

    p0 = tuple(float(v) for v in out_state["root_pos"])
    q0 = tuple(float(v) for v in out_state["root_quat"])
    p1 = tuple(float(v) for v in aligned_in["root_pos"])
    q1 = tuple(float(v) for v in aligned_in["root_quat"])
    velocity_bones = [root_bone, *non_root]
    out_velocity = _velocity_view(out_samples, selection["out_intervals"][out_frame], fps, velocity_bones)
    in_velocity = _velocity_view(in_samples, selection["in_intervals"][in_frame], fps, velocity_bones)
    v0 = out_velocity["root_linear_m_s"]
    v1 = rotate_about_axis(in_velocity["root_linear_m_s"], up_axis, yaw)
    omega_root0 = out_velocity["root_angular_deg_s"]
    omega_root1 = rotate_about_axis(in_velocity["root_angular_deg_s"], up_axis, yaw)
    basis_omega0 = out_velocity["basis_angular_deg_s"]
    basis_omega1 = in_velocity["basis_angular_deg_s"]

    duration_frames = float(spec["duration_s"]) * fps
    duration_s = duration_frames / fps
    rate = float(spec["verification"]["sample_rate_hz"])
    intent = spec["root"]["rotation_intent"]
    turn = None
    if intent == "preserve_heading":
        from shared.motion_constraints import quat_from_axis_angle_xyzw, quat_mul_xyzw
        from shared.transition_math import hermite_scalar
        turn = _incoming_heading(rig, in_info, root_bone, selection["anchor_frame"], in_frame,
                                 rate, fps, up_axis, q0, q1, omega_root0, omega_root1)
        idx = "XYZ".index(up_axis)
        w0, w1 = omega_root0[idx], omega_root1[idx]
        # Derivative bound from the three quadratic Bezier controls of the cubic.
        speed_bound = max(abs(w0), abs(w1), abs(3*turn/duration_s - w0 - w1))
        rate = max(rate, speed_bound / 45)
        if rate * duration_s > 200_000:
            raise TransitionError("unsupported_rotation_intent", "Turn exceeds the heading sample budget.")
    key_frames = grid_frames(0.0, duration_frames, rate, fps)
    out_root_scale = out_state.get("root_basis", {}).get("scale", (1.0, 1.0, 1.0))
    in_root_scale = in_state.get("root_basis", {}).get("scale", (1.0, 1.0, 1.0))
    keys: list[tuple[float, dict[str, dict]]] = []
    trajectory = []
    prev_q: dict[str, tuple[float, float, float, float]] = {}
    for frame in key_frames:
        t_s = frame / fps
        u = frame / duration_frames if duration_frames > 0 else 0.0
        root_pos = hermite_vec3(p0, v0, p1, v1, duration_s, t_s)
        if turn is None:
            root_quat = blend_quat_hermite(q0, omega_root0, q1, omega_root1, duration_s, t_s)
        else:
            angle = hermite_scalar(0, w0, turn, w1, duration_s, t_s)
            root_quat = quat_mul_xyzw(quat_from_axis_angle_xyzw(axis_vector(up_axis), angle), q0)
        root_scale = _blend_scalar_triple(out_root_scale, in_root_scale, u)
        row: dict[str, dict] = {
            root_bone: root_world_to_basis(rig, root_bone, root_pos, root_quat, scale=root_scale),
        }
        for bone in non_root:
            end_out = out_state["basis"][bone]
            end_in = in_state["basis"][bone]
            row[bone] = {
                "loc": hermite_vec3(end_out["loc"], out_velocity["basis_linear_per_s"][bone],
                                    end_in["loc"], in_velocity["basis_linear_per_s"][bone], duration_s, t_s),
                "quat": blend_quat_hermite(
                    end_out["quat"], basis_omega0.get(bone, (0.0, 0.0, 0.0)),
                    end_in["quat"], basis_omega1.get(bone, (0.0, 0.0, 0.0)),
                    duration_s, t_s,
                ),
                "scale": _blend_scalar_triple(end_out["scale"], end_in["scale"], u),
            }
        for bone, values in row.items():
            q = tuple(float(v) for v in values["quat"])
            previous = prev_q.get(bone)
            if previous is not None and sum(a * b for a, b in zip(previous, q)) < 0.0:
                q = tuple(-v for v in q)
                values["quat"] = q
            prev_q[bone] = q
        keys.append((float(frame), row))
        trajectory.append({
            "frame": round(float(frame), 6),
            "time_s": round(t_s, 6),
            "root_position_m": [round(float(v), 6) for v in root_pos],
            "root_heading_deg": round(heading_deg(root_quat, up_axis), 6),
        })
    info = author_action(rig, action_name, keys, frame_start=0.0, frame_end=duration_frames)
    info["duration_s"] = round(duration_s, 9)
    info["duration_frames"] = round(duration_frames, 6)
    info["key_frames"] = [round(float(f), 6) for f in key_frames]
    info["keys_per_channel"] = len(keys)
    info["interpolation"] = "LINEAR"
    info["blend"] = {
        "rotation_intent": intent,
        "root_translation": "cubic_hermite_boundary_velocities",
        "root_orientation": "shortest_path_quaternion_hermite_boundary_angular_velocity",
        "bone_basis": "shortest_path_quaternion_and_location_hermite_with_linear_scale",
        "constraints": "raw_basis_channels_blended_constraints_evaluated_once",
    }
    if turn is not None:
        info["blend"].update(root_orientation="signed_heading_hermite", requested_heading_deg=round(turn, 6))
    info["alignment"] = alignment
    info["boundary_velocities"] = {
        "outgoing_world_m_s": [round(float(v), 9) for v in v0],
        "incoming_aligned_world_m_s": [round(float(v), 9) for v in v1],
        "outgoing_root_angular_deg_s": [round(float(v), 6) for v in omega_root0],
        "incoming_aligned_root_angular_deg_s": [round(float(v), 6) for v in omega_root1],
        "outgoing_bone_basis_angular_deg_s": {
            bone: [round(float(v), 6) for v in omega] for bone, omega in basis_omega0.items()
        },
        "incoming_bone_basis_angular_deg_s": {
            bone: [round(float(v), 6) for v in omega] for bone, omega in basis_omega1.items()
        },
    }
    info["root_trajectory"] = trajectory
    info["selected_window"] = {
        "out_frame": out_frame, "in_frame": in_frame,
        "out_phase": selected.get("out_phase"), "in_phase": selected.get("in_phase"),
    }
    return info


def _nlerp(q0, q1, u: float):
    from shared.motion_constraints import quat_normalize_xyzw, quat_shortest_xyzw

    a = quat_normalize_xyzw(q0)
    b = quat_shortest_xyzw(q1, ref=a)
    mixed = tuple(a[i] + (b[i] - a[i]) * u for i in range(4))
    return quat_normalize_xyzw(mixed)


def _author_naive_action(rig, spec: dict, bones_ctx: dict, selection: dict, fps: float,
                         name: str) -> dict[str, Any]:
    from shared.transition_blender import author_action, root_world_to_basis

    selected = selection["selected"]
    out_frame = float(selected["out_frame"])
    in_frame = float(selected["in_frame"])
    out_samples = selection["out_samples"]
    in_samples = selection["in_samples"]
    root_bone = bones_ctx["root_bone"]
    non_root = bones_ctx["non_root_bones"]
    out_state = out_samples[out_frame]
    in_state = in_samples[in_frame]
    anchor_state = in_samples[selection["anchor_frame"]]
    alignment = compute_alignment(out_state, anchor_state, spec)
    aligned_in = apply_alignment(in_state, alignment)
    p0 = tuple(float(v) for v in out_state["root_pos"])
    q0 = tuple(float(v) for v in out_state["root_quat"])
    p1 = tuple(float(v) for v in aligned_in["root_pos"])
    q1 = tuple(float(v) for v in aligned_in["root_quat"])
    out_root_scale = out_state.get("root_basis", {}).get("scale", (1.0, 1.0, 1.0))
    in_root_scale = in_state.get("root_basis", {}).get("scale", (1.0, 1.0, 1.0))
    root0 = root_world_to_basis(rig, root_bone, p0, q0, scale=out_root_scale)
    root1 = root_world_to_basis(rig, root_bone, p1, q1, scale=in_root_scale)
    duration_frames = float(spec["duration_s"]) * fps
    rate = float(spec["verification"]["sample_rate_hz"])
    key_frames = grid_frames(0.0, duration_frames, rate, fps)
    keys: list[tuple[float, dict[str, dict]]] = []
    for frame in key_frames:
        u = frame / duration_frames if duration_frames > 0 else 0.0
        row: dict[str, dict] = {
            root_bone: {
                "loc": _blend_scalar_triple(root0["loc"], root1["loc"], u),
                "quat": _nlerp(root0["quat"], root1["quat"], u),
                "scale": _blend_scalar_triple(root0["scale"], root1["scale"], u),
            },
        }
        for bone in non_root:
            end_out = out_state["basis"][bone]
            end_in = in_state["basis"][bone]
            row[bone] = {
                "loc": _blend_scalar_triple(end_out["loc"], end_in["loc"], u),
                "quat": _nlerp(end_out["quat"], end_in["quat"], u),
                "scale": _blend_scalar_triple(end_out["scale"], end_in["scale"], u),
            }
        keys.append((float(frame), row))
    info = author_action(rig, name, keys, frame_start=0.0, frame_end=duration_frames)
    info["method"] = "linear_root_translation_nlerp_basis_without_boundary_velocities"
    info["duration_s"] = round(duration_frames / fps, 9)
    info["keys_per_channel"] = len(keys)
    return info


def _anim_state(rig) -> dict[str, Any]:
    from shared.transition_blender import slot_identifier

    ad = rig.animation_data
    if ad is None:
        return {"present": False}
    slot = ad.action_slot
    return {
        "present": True,
        "action": ad.action.name if ad.action else None,
        "action_slot": slot_identifier(slot) if slot is not None else None,
        "use_nla": bool(ad.use_nla),
    }


def _pose_diff(snapshot_a: dict, snapshot_b: dict) -> float:
    worst = 0.0
    for name, row_a in snapshot_a.items():
        row_b = snapshot_b.get(name)
        if row_b is None:
            return float("inf")
        if row_a.get("mode") != row_b.get("mode"):
            return float("inf")
        for key in ("location", "rotation_quaternion", "rotation_euler", "rotation_axis_angle", "scale"):
            a, b = row_a.get(key), row_b.get(key)
            if a is None or b is None:
                continue
            worst = max(worst, max(abs(float(x) - float(y)) for x, y in zip(a, b)))
    return worst


def _compare_preservation(source_scene: dict, reopened_scene: dict, new_action_name: str,
                          *, source_hash_before: str | None, source_hash_after_save: str | None,
                          source_hash_after: str | None, output_hash: str | None,
                          source_anim: dict, reopened_anim: dict,
                          source_pose: dict, reopened_pose: dict,
                          source_fps: float, reopened_fps: float,
                          strict: bool = False) -> dict[str, Any]:
    failures: list[dict[str, Any]] = []
    unverified: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    def fail(code: str, target: str, measured, threshold, message: str):
        failures.append(failure_record(
            stage="preservation", clip="transition", phase="preservation", frame=None, time_s=None,
            target=target, check="source_preservation", code=code, measured=measured,
            threshold=threshold, units=None, message=message,
        ))

    source_actions = source_scene["actions"]
    reopened_actions = reopened_scene["actions"]
    missing = sorted(name for name in source_actions if name not in reopened_actions)
    modified = sorted(
        name for name in source_actions
        if name in reopened_actions and (
            reopened_actions[name]["digest"] != source_actions[name]["digest"]
            or reopened_actions[name]["frame_range"] != source_actions[name]["frame_range"]
            or reopened_actions[name]["slot_identifiers"] != source_actions[name]["slot_identifiers"]
            or reopened_actions[name]["fcurve_count"] != source_actions[name]["fcurve_count"]
        )
    )
    extra = sorted(set(reopened_actions) - set(source_actions))
    unexpected_extra = [name for name in extra if name != new_action_name]
    for name in missing:
        fail("source_action_missing", name, 0, 1, f"Source action {name!r} is missing from the saved output blend.")
    for name in modified:
        fail("source_action_modified", name, "modified", "identical",
             f"Source action {name!r} changed in the saved output blend.")
    for name in unexpected_extra:
        fail("unexpected_action_added", name, len(extra), 1,
             f"Unexpected action {name!r} was added to the saved output blend.")
    if new_action_name not in reopened_actions:
        fail("missing_transition_action", new_action_name, 0, 1,
             f"Generated transition action {new_action_name!r} is absent after reopening the output blend.")

    nla_ok = reopened_scene["nla_tracks"] == source_scene["nla_tracks"]
    if not nla_ok:
        fail("nla_modified", "nla_tracks", len(reopened_scene["nla_tracks"]), len(source_scene["nla_tracks"]),
             "NLA tracks changed in the saved output blend.")
    constraints_ok = reopened_scene["constraints"] == source_scene["constraints"]
    if not constraints_ok:
        fail("constraints_modified", "constraints", "modified", "identical",
             "Rig constraints changed in the saved output blend.")
    anim_ok = reopened_anim == source_anim
    if not anim_ok:
        fail("rig_animation_modified", "animation_data", reopened_anim, source_anim,
             "Rig active action/slot or NLA evaluation state changed in the saved output blend.")
    pose_delta = _pose_diff(source_pose, reopened_pose)
    pose_ok = pose_delta <= 1e-6
    if not pose_ok:
        fail("rig_pose_modified", "pose", pose_delta, 1e-6,
             f"Rig pose channels changed by {pose_delta:g} in the saved output blend.")
    if source_hash_before is not None:
        source_unchanged = (source_hash_before == source_hash_after_save == source_hash_after)
    else:
        source_unchanged = None
    if source_unchanged is False:
        fail("source_file_modified", "source_blend", "changed", "unchanged",
             "The source .blend file bytes changed while writing the transition output.")
    clock_ok = abs(float(source_fps) - float(reopened_fps)) <= 1e-9
    if not clock_ok:
        fail("clock_changed", "scene_clock", reopened_fps, source_fps,
             "Scene fps changed in the saved output blend.")
    report = stage_result(
        "preservation", failures=failures, warnings=warnings, unverified=unverified, strict=strict,
        source_file_sha256=source_hash_before,
        source_file_sha256_after_save=source_hash_after_save,
        source_file_sha256_after_reopen=source_hash_after,
        output_file_sha256=output_hash,
        source_file_unchanged=source_unchanged,
        source_actions_preserved=not missing and not modified and not unexpected_extra,
        source_action_count=len(source_actions), reopened_action_count=len(reopened_actions),
        added_actions=extra, missing_actions=missing, modified_actions=modified,
        nla_preserved=nla_ok, constraints_preserved=constraints_ok,
        rig_animation_preserved=anim_ok, rig_pose_preserved=pose_ok,
        rig_pose_max_delta=round(pose_delta, 9) if math.isfinite(pose_delta) else None,
        clock_preserved=clock_ok,
        new_action=new_action_name,
    )
    return report


def _preview_timeline(spec: dict, out_frame: float, in_frame: float,
                      out_range: tuple[float, float], in_range: tuple[float, float],
                      fps: float) -> list[dict[str, Any]]:
    cfg = spec["verification"]
    tail_frames = int(round(float(cfg["tail_s"]) * fps))
    head_frames = int(round(float(cfg["head_s"]) * fps))
    tail_frames = max(0, min(tail_frames, int(math.floor(out_frame - out_range[0] + 1e-9))))
    head_frames = max(0, min(head_frames, int(math.floor(in_range[1] - in_frame + 1e-9))))
    duration_frames = float(spec["duration_s"]) * fps
    rows: list[dict[str, Any]] = []
    for step in range(tail_frames, 0, -1):
        native = out_frame - step
        if native < out_range[0] - 1e-6:
            continue
        rows.append({
            "phase": "outgoing", "native_frame": round(float(native), 6),
            "time_s": round(-step / fps, 6),
        })
    # One constant-rate clock even when the second seam lies between frames.
    last = math.floor(duration_frames + 1e-9)
    for stamp in range(last + 1):
        rows.append({
            "phase": "transition", "native_frame": round(stamp, 6),
            "time_s": round(stamp / fps, 6),
        })
    for step in range(1, head_frames + 1):
        native = in_frame + last + step - duration_frames
        if native > in_range[1] + 1e-6:
            continue
        rows.append({
            "phase": "incoming", "native_frame": round(float(native), 6),
            "time_s": round((last + step) / fps, 6),
        })
    for index, row in enumerate(rows):
        row["index"] = index
        row["timeline_frame"] = index
    return rows


def _preview_ground_z(spec: dict) -> float:
    for contact in spec.get("contacts") or []:
        surface = contact["surface"]
        if surface["kind"] == "plane":
            normal = surface["normal"]
            if abs(abs(float(normal[2])) - 1.0) <= 1e-5:
                return float(surface["origin_m"][2])
    return 0.0


def _worst_timeline_index(timeline: list[dict], saved_report: dict) -> int | None:
    if not timeline:
        return None
    instant = saved_report.get("worst_instant") or {}
    time_s = instant.get("time_s")
    if isinstance(time_s, (int, float)):
        return min(range(len(timeline)), key=lambda i: abs(float(timeline[i]["time_s"]) - float(time_s)))
    transition_rows = [i for i, row in enumerate(timeline) if row["phase"] == "transition"]
    if transition_rows:
        return transition_rows[len(transition_rows) // 2]
    return len(timeline) // 2


def _fbx_reference_snapshot(rig, action, slot, *, take_name: str, frame_start: float,
                            frame_end: float, bones: list[str], root_bone: str, fps: float) -> dict[str, Any]:
    from shared.transition_blender import sample_action_states

    start, end = float(frame_start), float(frame_end)
    # Retain the original comparison points and also check within scene frames.
    frames = sorted({*grid_frames(start, end, 4 * fps, fps),
                     *(start + (end - start) * i / 12.0 for i in range(1, 12))})
    samples = sample_action_states(rig, action, slot, frames, bones=bones, root_bone=root_bone)
    tmap = {}
    for frame in frames:
        state = samples[frame]
        tmap[float(frame)] = {
            "heads": {bn: tuple(float(v) for v in state["heads"][bn]) for bn in bones if bn in state["heads"]},
            "local_quats": {
                bn: tuple(float(v) for v in state["local_quats"][bn]) for bn in bones if bn in state["local_quats"]
            },
        }
    return {
        "rest_pos": {bone.name: tuple(float(v) for v in bone.matrix_local.translation) for bone in rig.data.bones},
        "parents": {bone.name: (bone.parent.name if bone.parent else "") for bone in rig.data.bones},
        "samples": {take_name: tmap},
        "source_fps": float(fps),
    }


def _resolve_in_file(action_name: str, slot_selector: str | None, rig_name: str):
    from shared.transition_blender import resolve_action, resolve_action_slot

    action = resolve_action(action_name, rig_name)
    slot = resolve_action_slot(action, slot_selector)
    return action, slot


def run(*, transition_spec: str, out_blend: str, joint_limits: str | None = None,
        preview_dir: str | None = None, out_fbx: str | None = None, strict_warnings: bool = False,
        fbx_basis: str = "file_metadata", skip_baseline: bool = False,
        target: str = "unity") -> dict[str, Any]:
    import bpy

    if not transition_spec:
        return _preflight_error("missing_spec", "Provide --transition-spec.")
    if not out_blend:
        return _preflight_error("missing_output", "Provide --out-blend.")
    if fbx_basis not in ("file_metadata", "blender"):
        return _preflight_error("invalid_fbx_basis", f"Unsupported FBX basis {fbx_basis!r}.")
    try:
        spec = load_transition_spec(transition_spec)
    except (OSError, ValueError) as exc:
        return _preflight_error("invalid_transition_spec", str(exc))
    profile = None
    if joint_limits:
        try:
            from shared.motion_constraints import load_joint_limits

            profile = load_joint_limits(joint_limits)
        except (OSError, ValueError) as exc:
            return _preflight_error("invalid_joint_limits", str(exc))
    scene = bpy.context.scene
    source_blend = bpy.data.filepath or None
    fps = scene_fps(scene)
    if not math.isfinite(fps) or fps <= 0.0:
        return _preflight_error("invalid_clock", f"Scene fps {fps!r} is not positive.")
    out_path = Path(out_blend).expanduser().resolve()
    fbx_path = Path(out_fbx).expanduser().resolve() if out_fbx else None
    preview_path = Path(preview_dir).expanduser().resolve() if preview_dir else None
    spec_path = Path(transition_spec).expanduser().resolve()
    for label, candidate in (("output blend", out_path), ("output FBX", fbx_path)):
        if candidate is not None and candidate.exists():
            return _preflight_error("output_collision", f"{label} already exists: {candidate}.")
    if fbx_path is not None and fbx_path == out_path:
        return _preflight_error("output_collision", "Output blend and output FBX must be different files.")
    if preview_path is not None:
        if skip_baseline:
            return _preflight_error("baseline_required", "Paired previews require the naive baseline.")
        if (preview_path.exists() and (not preview_path.is_dir() or any(preview_path.iterdir()))) or any(
            p and (p == preview_path or preview_path in p.parents or p in preview_path.parents)
            for p in (out_path, fbx_path)
        ):
            return _preflight_error("output_collision", "Use a separate empty preview directory.")
    if source_blend and out_path == Path(source_blend).resolve():
        return _preflight_error("output_collision", "Output blend must not overwrite the source blend.")
    if fbx_path is not None and source_blend and fbx_path == Path(source_blend).resolve():
        return _preflight_error("output_collision", "Output FBX must not overwrite the source blend.")
    if out_path == spec_path:
        return _preflight_error("output_collision", "Output blend must not overwrite the transition spec.")

    from shared.transition_blender import (
        action_summary,
        author_action,
        file_sha256,
        find_armature,
        open_blend,
        restore_animation,
        restore_pose,
        sample_action_states,
        save_output_blend,
        scene_preservation,
        slot_identifier,
        snapshot_animation,
        snapshot_pose,
    )

    try:
        bpy.context.view_layer.update()
        rig = _prepare_rig(spec)
        if profile is not None:
            from shared.motion_constraints import validate_rig_pin

            pin = validate_rig_pin(rig, profile)
            if not pin["passed"]:
                issue = pin["errors"][0]
                return _preflight_error(issue["code"], issue["message"])
        bones_ctx = _prepare_bones(spec, rig)
        out_info = _resolve_action_window(spec, "outgoing", rig)
        in_info = _resolve_action_window(spec, "incoming", rig)
        action_name = _output_action_name(spec)
        if bpy.data.actions.get(action_name) is not None:
            raise TransitionError(
                "output_collision", f"Action name {action_name!r} already exists in the source scene.",
            )
    except TransitionError as exc:
        if exc.code in {"unsupported_animation_channel", "unsupported_alignment",
                        "unsupported_root_constraint", "unsupported_root_parent"}:
            row = failure_record(
                stage="source_selection", clip=None, phase=None, frame=None, time_s=None,
                target=rig.name, check="binding_coverage", code=exc.code, required=True,
                measured=None, threshold=None, units=None, message=exc.message,
            )
            selection = stage_result("source_selection", unverified=[row], selected=None)
            return {"status": "error", "passed": False, "first_failure": row,
                    "first_failing_stage": "source_selection", "failures": [], "warnings": [],
                    "unverified": [row], "selection": selection, "transition_action": None}
        return _preflight_error(exc.code, exc.message)
    rig_name = rig.name
    root_bone = bones_ctx["root_bone"]
    non_root = bones_ctx["non_root_bones"]
    contacts = bones_ctx["contacts"]
    bone_map = bones_ctx["bone_map"]
    out_markers = _resolve_markers(spec, "outgoing", bone_map)
    in_markers = _resolve_markers(spec, "incoming", bone_map)
    for label, markers, info in (("outgoing", out_markers, out_info), ("incoming", in_markers, in_info)):
        lo, hi = info["action_range"]
        outside = [m["frame"] for m in markers if m["frame"] < lo - FRAME_EPS or m["frame"] > hi + FRAME_EPS]
        if outside:
            return _preflight_error(
                "marker_out_of_range",
                f"{label} phase marker frame(s) {', '.join(f'{f:g}' for f in outside)} fall outside "
                f"action {info['action_name']!r} range [{lo:g}, {hi:g}].",
            )
    source_scene = scene_preservation(rig)
    source_anim = _anim_state(rig)
    source_anim_snapshot = snapshot_animation(rig)
    source_pose = snapshot_pose(rig)
    source_frame = scene.frame_current
    source_subframe = float(scene.frame_subframe)
    source_hash_before = file_sha256(source_blend) if source_blend else None
    clock_report = {
        "fps": round(fps, 9), "fps_base": round(float(scene.render.fps_base), 9),
        "fps_int": int(scene.render.fps), "fps_effective": round(fps, 9),
    }

    try:
        selection = _select_windows(spec, rig, out_info, in_info, bones_ctx, out_markers, in_markers, fps)
    except TransitionError as exc:
        return _error_report(exc.code, exc.message, stage="source_selection")
    except ValueError as exc:
        return _preflight_error("invalid_search", str(exc), stage="source_selection")
    selection_report = selection["report"]
    base_report: dict[str, Any] = {
        "spec_id": spec["spec_id"], "target": target, "strict_warnings": strict_warnings,
        "source_blend": source_blend, "output_blend": str(out_path),
        "output_fbx": str(fbx_path) if fbx_path else None, "clock": clock_report,
        "selection": selection_report, "transition_action": None, "saved_result": None,
        "preservation": None, "baseline_comparison": None, "fbx_roundtrip": None,
        "previews": None, "seams": None, "contacts": None,
    }
    if selection["selected"] is None:
        base_report.update({
            "status": "error", "passed": False,
            "first_failure": selection_report["first_failure"],
            "first_failing_stage": "source_selection",
            "failures": selection_report["failures"], "warnings": [], "unverified": [],
            "diagnostics": [],
        })
        return base_report

    try:
        generated = _generate_transition(rig, spec, bones_ctx, selection, out_info, in_info, fps, action_name)
    except TransitionError as exc:
        report = _error_report(exc.code, exc.message, stage="generation", extra=base_report)
        return report
    except Exception as exc:
        report = _error_report(
            "generation_failed", f"{type(exc).__name__}: {exc}", stage="generation", extra=base_report,
        )
        return report
    transition_report = {k: v for k, v in generated.items() if k not in ("action", "slot")}
    base_report["transition_action"] = transition_report

    # Save the output copy with the source scene clock/pose/animation state intact.
    restore_animation(rig, source_anim_snapshot)
    restore_pose(rig, source_pose)
    scene.frame_current = int(source_frame)
    scene.frame_subframe = source_subframe
    try:
        save_output_blend(out_path)
    except Exception as exc:
        report = _error_report("output_write_failed", f"{type(exc).__name__}: {exc}", stage="generation",
                               extra=base_report)
        return report
    source_hash_after_save = file_sha256(source_blend) if source_blend else None
    try:
        open_blend(out_path)
    except Exception as exc:
        report = _error_report("output_open_failed", f"{type(exc).__name__}: {exc}", stage="saved_result",
                               extra=base_report)
        return report

    try:
        rig_out = _prepare_rig(spec)
        out_act, out_slot = _resolve_in_file(
            out_info["action_name"], out_info["slot_identifier"] or spec["outgoing"].get("slot"), rig_out.name,
        )
        in_act, in_slot = _resolve_in_file(
            in_info["action_name"], in_info["slot_identifier"] or spec["incoming"].get("slot"), rig_out.name,
        )
        trans_act, trans_slot = _resolve_in_file(action_name, generated.get("slot_identifier"), rig_out.name)
        bones_out = _prepare_bones(spec, rig_out)
    except TransitionError as exc:
        report = _error_report(exc.code, exc.message, stage="saved_result", extra=base_report)
        return report

    reopened_scene = scene_preservation(rig_out)
    reopened_anim = _anim_state(rig_out)
    reopened_pose = snapshot_pose(rig_out)
    source_hash_after = file_sha256(source_blend) if source_blend else None
    output_hash = file_sha256(out_path)
    reopened_fps = scene_fps(bpy.context.scene)
    preservation_report = _compare_preservation(
        source_scene, reopened_scene, action_name,
        source_hash_before=source_hash_before, source_hash_after_save=source_hash_after_save,
        source_hash_after=source_hash_after, output_hash=output_hash,
        source_anim=source_anim, reopened_anim=reopened_anim,
        source_pose=source_pose, reopened_pose=reopened_pose,
        source_fps=fps, reopened_fps=reopened_fps, strict=strict_warnings,
    )
    base_report["preservation"] = preservation_report

    selected = selection["selected"]
    out_frame = float(selected["out_frame"])
    in_frame = float(selected["in_frame"])
    sample_bones = list(dict.fromkeys([root_bone, *non_root, *bones_ctx["used_bones"]]))
    out_state_re = sample_action_states(
        rig_out, out_act, out_slot, [out_frame], bones=sample_bones, root_bone=root_bone,
    )[out_frame]
    from shared.transition_blender import slot_range
    anchor_frame = slot_range(in_act, in_slot)[0]
    in_needed = sorted({in_frame, anchor_frame})
    in_samples_re = sample_action_states(
        rig_out, in_act, in_slot, in_needed, bones=sample_bones, root_bone=root_bone,
    )
    alignment = compute_alignment(out_state_re, in_samples_re[anchor_frame], spec)

    saved_captures: dict[str, Any] = {}
    try:
        saved_report = verify_timeline(
            rig_out, spec=spec, outgoing_action=out_act, outgoing_slot=out_slot,
            incoming_action=in_act, incoming_slot=in_slot,
            candidate_action=trans_act, candidate_slot=trans_slot,
            out_frame=out_frame, in_frame=in_frame, alignment=alignment,
            source_fps=fps, bones=sample_bones, root_bone=root_bone, contacts=contacts,
            profile=profile, stage="saved_result", strict_warnings=strict_warnings,
            captures=saved_captures, outgoing_markers=out_markers, incoming_markers=in_markers,
        )
    except TransitionError as exc:
        report = _error_report(exc.code, exc.message, stage="saved_result", extra=base_report)
        return report
    _check_saved_heading(saved_report, saved_captures, generated["blend"], root_bone, alignment["up_axis"])
    saved_report["generated_action_digest"] = action_summary(trans_act)["digest"]
    base_report["saved_result"] = saved_report
    base_report["seams"] = saved_report.get("seams")
    base_report["contacts"] = saved_report.get("contacts")

    baseline_report = None
    naive_action = None
    naive_slot = None
    naive_name = f"{action_name}__naive_baseline"
    if not skip_baseline:
        try:
            naive_info = _author_naive_action(rig_out, spec, bones_ctx, selection, fps, naive_name)
            naive_action = naive_info["action"]
            naive_slot = naive_info["slot"]
            naive_report = verify_timeline(
                rig_out, spec=spec, outgoing_action=out_act, outgoing_slot=out_slot,
                incoming_action=in_act, incoming_slot=in_slot,
                candidate_action=naive_action, candidate_slot=naive_slot,
                out_frame=out_frame, in_frame=in_frame, alignment=alignment,
                source_fps=fps, bones=sample_bones, root_bone=root_bone, contacts=contacts,
                profile=profile, stage="naive_baseline", strict_warnings=strict_warnings,
                outgoing_markers=out_markers, incoming_markers=in_markers,
            )
            naive_failures = naive_report.get("failures") or []
            baseline_report = {
                "method": naive_info["method"],
                "identical_tolerances": True,
                "tolerances": dict(saved_report["coverage"]["thresholds"]),
                "generated_passed": bool(saved_report["passed"]),
                "naive_passed": bool(naive_report["passed"]),
                "hypothesis_supported": bool(saved_report["passed"] and naive_failures),
                "naive_first_failure": naive_report.get("first_failure"),
                "naive_failures_total": len(naive_failures),
                "naive_failures": naive_failures[:25],
                "naive_seams": naive_report.get("seams"),
                "naive_worst": naive_report.get("worst"),
                "naive_contacts": naive_report.get("contacts"),
                "naive_coverage": naive_report.get("coverage"),
                "generated_seams": saved_report.get("seams"),
                "generated_worst": saved_report.get("worst"),
                "generated_contacts": saved_report.get("contacts"),
            }
            baseline_report["status"] = "pass"
            baseline_report["passed"] = True
        except TransitionError as exc:
            baseline_report = {
                "status": "unverified", "passed": False, "error": exc.message,
                "code": exc.code, "identical_tolerances": True,
                "unverified": [failure_record(
                    stage="baseline_comparison", clip="transition", phase="baseline", frame=None,
                    time_s=None, target="naive_baseline", check="baseline_comparison",
                    code=exc.code, measured=None, threshold=None, units=None, message=exc.message,
                )],
            }
    base_report["baseline_comparison"] = baseline_report

    previews_report = None
    timeline: list[dict] = []
    if preview_path is not None and naive_action is not None:
        try:
            from shared.transition_preview import render_previews

            timeline = _preview_timeline(spec, out_frame, in_frame, out_info["action_range"],
                                         in_info["action_range"], fps)
            worst_index = _worst_timeline_index(timeline, saved_report)
            metadata = render_previews(
                preview_path, rig_out, spec, timeline=timeline,
                generated_action=trans_act, generated_slot=trans_slot,
                naive_action=naive_action, naive_slot=naive_slot,
                outgoing_action=out_act, outgoing_slot=out_slot,
                incoming_action=in_act, incoming_slot=in_slot,
                alignment=alignment, worst_index=worst_index,
                ground_z=_preview_ground_z(spec),
            )
            preview_failures = []
            for variant in ("generated", "naive"):
                for row in timeline:
                    path = preview_path / variant / f"frame_{row['index']:04d}.png"
                    if not path.is_file() or path.stat().st_size == 0:
                        preview_failures.append(failure_record(
                            stage="previews", clip="transition", phase=row["phase"],
                            frame=row["native_frame"], time_s=row["time_s"], target=variant,
                            check="preview_sequence", code="preview_frame_missing",
                            measured=0, threshold=1, units="files",
                            message=f"Preview frame {path.name} is missing for variant {variant!r}.",
                        ))
            previews_report = stage_result(
                "previews", failures=preview_failures, strict=strict_warnings,
                metadata_path=metadata.get("metadata_path"),
                sequences=metadata.get("sequences"),
                frame_count=len(timeline),
                fps=metadata.get("fps"),
                fps_base=metadata.get("fps_base"),
                width=metadata.get("width"), height=metadata.get("height"),
                samples=metadata.get("samples"), engine=metadata.get("engine"),
                camera=metadata.get("camera"), sheet=metadata.get("sheet"),
                timeline=timeline,
                note="Image QA is not proof of motion quality; compare with numeric report.",
            )
        except Exception as exc:
            previews_report = stage_result(
                "previews",
                failures=[failure_record(
                    stage="previews", clip="transition", phase=None, frame=None, time_s=None,
                    target="preview", check="preview_render", code="preview_render_failed",
                    measured=None, threshold=None, units=None,
                    message=f"{type(exc).__name__}: {exc}",
                )],
                strict=strict_warnings,
            )
    base_report["previews"] = previews_report

    fbx_report = None
    if fbx_path is not None:
        from shared.transition_blender import export_objects, export_take_fbx

        expected_objects = sorted(obj.name for obj in export_objects(rig_out))
        pose_bone_names = [b.name for b in rig_out.pose.bones]
        fbx_snapshot = _fbx_reference_snapshot(
            rig_out, trans_act, trans_slot, take_name=action_name,
            frame_start=0.0, frame_end=float(generated["duration_frames"]),
            bones=pose_bone_names, root_bone=root_bone, fps=fps,
        )
        try:
            export_take_fbx(fbx_path, rig_out, trans_act, trans_slot)
        except TransitionError as exc:
            fbx_report = stage_result(
                "fbx_roundtrip",
                failures=[failure_record(
                    stage="fbx_roundtrip", clip="transition", phase=None, frame=None, time_s=None,
                    target=str(fbx_path), check="fbx_export", code=exc.code,
                    measured=None, threshold=None, units=None, message=exc.message,
                )],
            )
        else:
            from shared.motion_verify import verify_rigged_fbx_actions

            try:
                fbx_report = verify_rigged_fbx_actions(
                    fbx_path=fbx_path,
                    expected_takes={action_name: [0.0, float(generated["duration_frames"])]},
                    armature_name=rig_out.name,
                    expected_bone_count=len(rig_out.data.bones),
                    expected_fittings=None,
                    max_bone_weights=4,
                    check_bones=pose_bone_names,
                    _ref_snapshot=fbx_snapshot,
                    allow_unexpected_actions=False,
                    fbx_basis=fbx_basis,
                    strict_warnings=strict_warnings,
                )
                actual_objects = sorted(bpy.data.objects.keys())
                fbx_report["expected_objects"] = expected_objects
                fbx_report["imported_objects"] = actual_objects
                fbx_report["imported_actions"] = sorted(bpy.data.actions.keys())
                if actual_objects != expected_objects:
                    issue = failure_record(
                        stage="fbx_roundtrip", clip="transition", phase=None, frame=None, time_s=None,
                        target=str(fbx_path), check="fbx_object_inventory", code="object_inventory_mismatch",
                        measured=actual_objects, threshold=expected_objects, units=None,
                        message="Fresh FBX object inventory differs from the selected rig and bound meshes.",
                    )
                    fbx_report["failures"].append(issue)
                    fbx_report.update(status="failed", passed=False,
                                      first_failure=fbx_report.get("first_failure") or issue)
            except Exception as exc:
                fbx_report = stage_result(
                    "fbx_roundtrip",
                    failures=[failure_record(
                        stage="fbx_roundtrip", clip="transition", phase=None, frame=None, time_s=None,
                        target=str(fbx_path), check="fbx_reimport", code="fbx_reimport_failed",
                        measured=None, threshold=None, units=None,
                        message=f"{type(exc).__name__}: {exc}",
                    )],
                )
            fbx_report["fbx_path"] = str(fbx_path)
            fbx_report["expected_takes"] = {action_name: [0.0, round(float(generated["duration_frames"]), 6)]}
    base_report["fbx_roundtrip"] = fbx_report

    stage_order = [("source_selection", selection_report)]
    stage_order.append(("saved_result", saved_report))
    stage_order.append(("preservation", preservation_report))
    if baseline_report and not baseline_report["passed"]:
        stage_order.append(("baseline_comparison", baseline_report))
    if previews_report is not None:
        stage_order.append(("previews", previews_report))
    if fbx_report is not None:
        stage_order.append(("fbx_roundtrip", fbx_report))
    failures: list[dict] = []
    warnings: list[dict] = list(selection_report.get("warnings") or [])
    unverified: list[dict] = list(selection_report.get("unverified") or [])
    diagnostics: list[dict] = list(saved_report.get("diagnostics") or [])
    for _, report in stage_order:
        failures.extend(report.get("failures") or [])
        warnings.extend(report.get("warnings") or [])
        unverified.extend(report.get("unverified") or [])
    blocking_unverified = [row for row in unverified if row.get("required", True)]
    strict_failure = bool(strict_warnings and warnings)
    first_stage = next(((name, report) for name, report in stage_order if not report["passed"]), None)
    passed = (
        not failures and not blocking_unverified and first_stage is None
    )
    from shared.transition_verify import first_issue

    first_failure = (first_stage[1].get("first_failure") if first_stage and first_stage[1].get("first_failure")
                     else first_issue(failures, unverified, warnings if strict_warnings else []))
    base_report.update({
        "status": "ok" if passed else "error",
        "passed": passed,
        "first_failure": first_failure,
        "first_failing_stage": first_stage[0] if first_stage else (first_failure or {}).get("stage"),
        "failures": failures,
        "warnings": warnings,
        "unverified": unverified,
        "diagnostics": diagnostics,
        "stages": {
            name: {
                "status": report["status"], "passed": report["passed"],
                "first_failure": report.get("first_failure"),
                "failure_count": len(report.get("failures") or []),
                "unverified_count": len(report.get("unverified") or []),
            }
            for name, report in stage_order
        },
    })
    if naive_action is not None:
        try:
            bpy.data.actions.remove(naive_action)
        except Exception:
            pass
    return base_report


def cli_main(argv: list[str]) -> dict[str, Any]:
    p = argparse.ArgumentParser(
        description="Select compatible motion windows, generate a root-aligned transition into a separate .blend, "
                    "reopen and verify seams, contacts and optional FBX reimport, and render review previews.",
    )
    p.add_argument("--transition-spec", required=True, help="Declarative transition JSON specification path.")
    p.add_argument("--out-blend", required=True, help="New output .blend path (must not already exist).")
    p.add_argument("--joint-limits", default=None, help="Optional joint_limits.json profile for pose limit checks.")
    p.add_argument("--preview-dir", default=None, help="Directory for synchronized generated/naive preview sequences.")
    p.add_argument("--out-fbx", default=None, help="Optional new FBX path for export plus fresh reimport verification.")
    p.add_argument("--fbx-basis", choices=("file_metadata", "blender"), default="file_metadata",
                   help="FBX import basis for reimport verification.")
    p.add_argument("--skip-baseline", action="store_true", help="Skip the naive-baseline comparison verification.")
    p.add_argument("--strict-warnings", action="store_true", help="Fail if any warning is reported.")
    p.add_argument("--target", default="unity", help="Target engine name for reporting.")
    ns = p.parse_args(argv)
    return run(
        transition_spec=ns.transition_spec,
        out_blend=ns.out_blend,
        joint_limits=ns.joint_limits,
        preview_dir=ns.preview_dir,
        out_fbx=ns.out_fbx,
        strict_warnings=ns.strict_warnings,
        fbx_basis=ns.fbx_basis,
        skip_baseline=ns.skip_baseline,
        target=ns.target,
    )
