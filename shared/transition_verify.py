"""Saved-result verification for generated, naive and pre-authored transition actions."""
from __future__ import annotations

import math

from shared.motion_clock import FRAME_EPS, scene_fps, set_frame
from shared.motion_constraints import (
    quat_from_axis_angle_xyzw,
    quat_mul_xyzw,
)
from shared.transition_math import (
    active_support,
    angular_velocity_vec_deg_s,
    axis_vector,
    evaluate_transition_motion,
    rotate_about_axis,
    wrap_deg,
)
from shared.transition_spec import TransitionError


def failure_record(
    *,
    stage: str,
    clip: str | None,
    phase: str | None,
    frame: float | None,
    time_s: float | None,
    target: str,
    check: str,
    code: str,
    measured,
    threshold,
    units,
    message: str,
    **extra,
) -> dict:
    row = {
        "stage": stage,
        "clip": clip,
        "phase": phase,
        "frame": round(float(frame), 6) if frame is not None else None,
        "time_s": round(float(time_s), 6) if time_s is not None else None,
        "target": target,
        "check": check,
        "code": code,
        "measured": round(float(measured), 6) if isinstance(measured, (int, float)) else measured,
        "threshold": round(float(threshold), 6) if isinstance(threshold, (int, float)) else threshold,
        "units": units,
        "message": message,
    }
    row.update(extra)
    return row


def blocking(rows: list[dict]) -> list[dict]:
    return [row for row in rows if row.get("required", True)]


def first_issue(failures, unverified, warnings=()):
    return min(
        [*failures, *blocking(unverified), *warnings],
        key=lambda row: (row.get("time_s") is not None, row.get("time_s") or 0.0),
        default=None,
    )


def stage_result(stage: str, *, failures=(), warnings=(), unverified=(), strict: bool = False, **fields) -> dict:
    failures, warnings, unverified = list(failures), list(warnings), list(unverified)
    status = "fail" if failures or (strict and warnings) else "unverified" if blocking(unverified) else "pass"
    return {
        "stage": stage,
        "status": status,
        "passed": status == "pass",
        "first_failure": first_issue(failures, unverified, warnings if strict else []),
        "failures": failures,
        "warnings": warnings,
        "unverified": unverified,
        **fields,
    }


def compute_alignment(out_state: dict, anchor_state: dict, spec: dict) -> dict:
    up_axis = spec["root"].get("heading_axis", "Z")
    from shared.transition_math import heading_deg

    h_out = heading_deg(out_state["root_quat"], up_axis)
    h_anchor = heading_deg(anchor_state["root_quat"], up_axis)
    yaw = wrap_deg(h_out - h_anchor)
    return {
        "up_axis": up_axis,
        "yaw_deg": round(yaw, 9),
        "target_pos": [round(v, 9) for v in out_state["root_pos"]],
        "anchor_pos": [round(v, 9) for v in anchor_state["root_pos"]],
        "target_heading_deg": round(h_out, 9),
        "anchor_heading_deg": round(h_anchor, 9),
    }


def _transform_point(point, alignment: dict):
    delta = tuple(float(point[i]) - float(alignment["anchor_pos"][i]) for i in range(3))
    rotated = rotate_about_axis(delta, alignment["up_axis"], float(alignment["yaw_deg"]))
    return tuple(float(alignment["target_pos"][i]) + rotated[i] for i in range(3))


def apply_alignment(state: dict, alignment: dict) -> dict:
    """Transform only the unconstrained root for authoring, never evaluated children."""
    up_axis = alignment["up_axis"]
    yaw = float(alignment["yaw_deg"])
    yq = quat_from_axis_angle_xyzw(axis_vector(up_axis), yaw)
    return {"root_pos": _transform_point(state["root_pos"], alignment),
            "root_quat": quat_mul_xyzw(yq, state["root_quat"])}


def grid_frames(start: float, end: float, rate_hz: float, fps: float) -> list[float]:
    start, end = float(start), float(end)
    if end < start - FRAME_EPS:
        raise TransitionError("invalid_timeline_range", f"Timeline range [{start:g}, {end:g}] is reversed.")
    span_s = (end - start) / fps
    if span_s <= 1e-9:
        return [start]
    intervals = max(2, int(math.ceil(span_s * rate_hz - 1e-9)))
    return [start + (end - start) * i / intervals for i in range(intervals + 1)]


def playback_frames(action, slot, start, end, rate, fps, markers=(), *, interkeys=False):
    """Plan from the bound slot on disk, independently of the author's key list."""
    from shared.motion_clock import sample_schedule
    from shared.transition_blender import slot_fcurves

    if end - start <= FRAME_EPS:
        return [start]
    limit = 200_001
    keys = set()
    interior = set()
    for curve in slot_fcurves(action, slot):
        previous = start
        # Blender stores baked samples instead of Bezier keys, not alongside them.
        for key in curve.keyframe_points or curve.sampled_points:
            f = float(key.co.x)
            if start < f < end:
                keys.add(f)
                # Per-curve, not union-of-keys: a key on an unrelated axis
                # cannot substitute for a sample inside this Bezier segment.
                if f - previous > 2 * FRAME_EPS:
                    interior.add((previous + f) / 2)
                previous = f
                if max(len(keys), len(interior)) > limit:
                    raise TransitionError("sample_budget_exceeded", "Too many distinct slot samples.")
        if end - previous > 2 * FRAME_EPS:
            interior.add((previous + end) / 2)
    events = sorted({start, end, *(float(m["frame"]) for m in markers or []
                                    if start < m["frame"] < end)})
    if len(events) > limit:
        raise TransitionError("sample_budget_exceeded", "Too many phase markers.")
    # Always retain a witness inside each declared phase, even if an
    # irrelevant key happens to fall very near its leading boundary.
    interior.update((a+b)/2 for a, b in zip(events, events[1:]) if b-a > 2 * FRAME_EPS)
    # Match the existing evenly divided verification grid; preserve event
    # boundaries ahead of approximate float32 key times and regular grid points.
    intervals = max(2, math.ceil((end-start) * rate / fps - 1e-9))
    clip = {"name": action.name, "frame_start": start, "frame_end": end,
            "contacts": [{"loaded_intervals": list(zip(events, events[1:]))}]}
    try:
        frames = sample_schedule(clip, fps, intervals * fps / (end-start), (), keys | interior)
    except ValueError as exc:
        raise TransitionError("sample_budget_exceeded", str(exc)) from exc
    if interkeys:
        # A correct keyed orientation says nothing about native channel playback.
        frames = sorted(frames + [(a+b)/2 for a, b in zip(frames, frames[1:]) if b-a > 2*FRAME_EPS])
    if len(frames) > limit:
        raise TransitionError("sample_budget_exceeded", "Merged verification schedule exceeds 200,001 samples.")
    return frames


def sample_phase(
    rig,
    action,
    slot,
    frames: list[float],
    *,
    phase: str,
    time_fn,
    fps: float,
    root_bone: str,
    bones: list[str],
    contacts: list[dict],
    profile: dict | None,
    tracker,
    alignment: dict | None = None,
    stage: str = "saved_result",
    support_fn=None,
) -> tuple[list[dict], list[dict], list[dict], list[dict]]:
    """Bind one action, sample its frames and evaluate contacts/joint limits."""
    import bpy

    from shared.transition_blender import capture_evaluated_state, isolated_action

    scene = bpy.context.scene
    rows: list[dict] = []
    failures: list[dict] = []
    warnings: list[dict] = []
    unverified: list[dict] = []
    original_rotation = rig.matrix_world.to_quaternion().inverted()
    with isolated_action(rig, action, slot, alignment=alignment) as expected:
        for frame in frames:
            set_frame(scene, float(frame))
            bpy.context.view_layer.update()
            depsgraph = bpy.context.evaluated_depsgraph_get()
            evaluated = rig.evaluated_get(depsgraph)
            if any(abs(a-b) > 1e-5 for row, ref in zip(evaluated.matrix_world, expected)
                   for a, b in zip(row, ref)):
                raise TransitionError("unsupported_alignment",
                                      f"Armature world transform overridden at {phase} frame {frame:g}.")
            state = capture_evaluated_state(
                rig, evaluated, frame, bones=list(dict.fromkeys([*bones, root_bone])),
                root_bone=root_bone, contacts=contacts, profile=profile,
            )
            t_s = float(time_fn(frame))
            if alignment is not None:
                # Compare root orientation in the *original* armature coordinates.
                # All descendants, joint limits and probes already see the aligned rig.
                q = original_rotation @ (evaluated.matrix_world @ evaluated.pose.bones[root_bone].matrix).to_quaternion()
                state["local_quats"][root_bone] = (q.x, q.y, q.z, q.w)
            probes = state.get("probes", {})
            support = support_fn(phase, frame) if support_fn is not None else None
            readings = tracker.update(probes, phase, frame, t_s, depsgraph, support=support)
            state["t"] = t_s
            state["phase"] = phase
            state["contacts"] = readings
            rows.append(state)
            joint_eval = state.get("joint_eval")
            if joint_eval:
                for severity, sink in (("failures", failures), ("warnings", warnings),
                                       ("unverified", unverified)):
                    for issue in joint_eval.get(severity, []):
                        unit_row = failure_record(
                            stage=stage, clip="transition", phase=phase, frame=frame, time_s=t_s,
                            target=str(issue.get("joint") or issue.get("target") or "joint"),
                            check="joint_limits", code=issue.get("code", "joint_limit"),
                            measured=issue.get("measured"), threshold=issue.get("threshold"),
                            units=issue.get("units"), message=issue.get("message", ""),
                            required=issue.get("required", True), joint=issue.get("joint"),
                            axis=issue.get("axis"),
                        )
                        sink.append(unit_row)
    return rows, failures, warnings, unverified


def _adapt_motion_row(row: dict, stage: str) -> dict:
    out = {
        "stage": stage,
        "clip": "transition",
        "phase": row.get("phase"),
        "frame": row.get("frame"),
        "time_s": row.get("time_s"),
        "target": row.get("target"),
        "check": row.get("check"),
        "code": row.get("code"),
        "measured": row.get("measured"),
        "threshold": row.get("threshold"),
        "units": row.get("units"),
        "message": row.get("message", ""),
    }
    if row.get("seam"):
        out["seam"] = row["seam"]
    return out


def _worst_instant(failures: list[dict], worst: dict,
                   extra_rows: list[dict] | None = None) -> dict | None:
    # Worst instant is the peak measured severity across every tracked metric
    # (including metrics that only crossed their threshold later than the first
    # deduplicated failure row for the same contact/check pair).
    candidates = [row for row in worst.values() if isinstance(row, dict)]
    candidates.extend(row for row in (extra_rows or []) if isinstance(row, dict))
    candidates.extend(failures)

    def ratio(row):
        measured = row.get("measured")
        threshold = row.get("threshold")
        if not isinstance(measured, (int, float)):
            return -1.0
        if not isinstance(threshold, (int, float)):
            return -1.0
        return abs(float(measured)) / max(abs(float(threshold)), 1e-9)

    if not candidates:
        return None
    best = max(candidates, key=ratio)
    return {
        "stage": best.get("stage"),
        "phase": best.get("phase"),
        "frame": best.get("frame"),
        "time_s": best.get("time_s"),
        "target": best.get("target"),
        "code": best.get("code"),
        "measured": best.get("measured"),
        "threshold": best.get("threshold"),
        "units": best.get("units"),
        "ratio": round(ratio(best), 6),
        "message": best.get("message"),
    }


def _seam_summary(worst: dict) -> dict:
    seams = {}
    seam_ids = {"outgoing_to_transition", "transition_to_incoming"}
    for key, row in worst.items():
        seam_id, _, metric = key.partition(".")
        if row.get("seam") not in seam_ids and seam_id not in seam_ids:
            continue
        if not metric:
            metric = key
        seams.setdefault(seam_id, {})[metric] = {
            "measured": row.get("measured"),
            "threshold": row.get("threshold"),
            "units": row.get("units"),
            "frame": row.get("frame"),
            "time_s": row.get("time_s"),
            "phase": row.get("phase"),
            "target": row.get("target"),
            "violated": bool(row.get("violated")),
        }
    return seams


def verify_timeline(
    rig,
    *,
    spec: dict,
    outgoing_action,
    outgoing_slot,
    incoming_action,
    incoming_slot,
    candidate_action,
    candidate_slot,
    out_frame: float,
    in_frame: float,
    alignment: dict,
    source_fps: float,
    bones: list[str],
    root_bone: str,
    contacts: list[dict],
    profile: dict | None,
    stage: str = "saved_result",
    strict_warnings: bool = False,
    captures: dict | None = None,
    outgoing_markers: list[dict] | None = None,
    incoming_markers: list[dict] | None = None,
) -> dict:
    """Sample outgoing tail, candidate interval and aligned incoming head together."""
    import bpy

    from shared.transition_contacts import ContactTracker
    from shared.transition_math import compare_window_states  # noqa: F401 (re-exported context)

    scene = bpy.context.scene
    fps = scene_fps(scene)
    cfg = spec["verification"]
    rate = float(cfg["sample_rate_hz"])
    tail_s = float(cfg["tail_s"])
    head_s = float(cfg["head_s"])
    tolerances = {k: float(v) for k, v in spec["tolerances"].items()}
    heading_axis = spec["root"].get("heading_axis", "Z")
    duration_frames = float(spec["duration_s"]) * fps
    duration_s = duration_frames / fps

    from shared.transition_blender import slot_range
    out_range = slot_range(outgoing_action, outgoing_slot)
    in_range = slot_range(incoming_action, incoming_slot)
    tail_start = max(float(out_range[0]), out_frame - tail_s * fps)
    tail_span = out_frame - tail_start
    if tail_span <= FRAME_EPS:
        out_frames = [out_frame]
    else:
        out_frames = playback_frames(outgoing_action, outgoing_slot, tail_start, out_frame, rate, fps,
                                     outgoing_markers)
    trans_frames = playback_frames(candidate_action, candidate_slot, 0.0, duration_frames, rate, fps,
                                   interkeys=True)
    head_end = min(float(in_range[1]), in_frame + head_s * fps)
    head_span = head_end - in_frame
    if head_span <= FRAME_EPS:
        in_frames = [in_frame]
    else:
        in_frames = playback_frames(incoming_action, incoming_slot, in_frame, head_end, rate, fps,
                                    incoming_markers)

    tracker = ContactTracker(contacts, stage=stage)
    non_root_bones = [b for b in bones if b != root_bone]

    transition_support: set[str] | None = None
    if outgoing_markers or incoming_markers:
        out_supported = (active_support(outgoing_markers, out_frame)
                         if outgoing_markers else set())
        in_supported = (active_support(incoming_markers, in_frame)
                        if incoming_markers else set())
        transition_support = out_supported & in_supported

    def support_fn(phase: str, frame: float):
        if phase == "outgoing":
            return active_support(outgoing_markers, frame) if outgoing_markers else None
        if phase == "incoming":
            return active_support(incoming_markers, frame) if incoming_markers else None
        return transition_support

    out_rows, jf_out, jw_out, ju_out = sample_phase(
        rig, outgoing_action, outgoing_slot, out_frames, phase="outgoing",
        time_fn=lambda f: (float(f) - out_frame) / fps, fps=fps,
        root_bone=root_bone, bones=non_root_bones, contacts=contacts, profile=profile,
        tracker=tracker, stage=stage, support_fn=support_fn,
    )
    tr_rows, jf_tr, jw_tr, ju_tr = sample_phase(
        rig, candidate_action, candidate_slot, trans_frames, phase="transition",
        time_fn=lambda f: float(f) / fps, fps=fps,
        root_bone=root_bone, bones=non_root_bones, contacts=contacts, profile=profile,
        tracker=tracker, stage=stage, support_fn=support_fn,
    )
    in_rows, jf_in, jw_in, ju_in = sample_phase(
        rig, incoming_action, incoming_slot, in_frames, phase="incoming",
        time_fn=lambda f: duration_s + (float(f) - in_frame) / fps, fps=fps,
        root_bone=root_bone, bones=non_root_bones, contacts=contacts, profile=profile,
        tracker=tracker, alignment=alignment, stage=stage, support_fn=support_fn,
    )

    samples = {"outgoing": out_rows, "transition": tr_rows, "incoming": in_rows}
    frames_by_phase = {"outgoing": out_frames, "transition": trans_frames, "incoming": in_frames}
    motion = evaluate_transition_motion(
        samples=samples, bones=non_root_bones, root_bone=root_bone,
        heading_axis=heading_axis, tolerances=tolerances, frames_by_phase=frames_by_phase,
    )
    motion_failures = [_adapt_motion_row(r, stage) for r in motion["failures"]]
    motion_unverified = [_adapt_motion_row(r, stage) for r in motion["unverified"]]
    worst = {
        key: {**row, "stage": stage, "clip": "transition"}
        for key, row in motion["worst"].items()
    }
    contact_summary = tracker.summarize()
    contact_worst = [
        row
        for contact in contact_summary["contacts"].values()
        for row in (contact.get("worst") or {}).values()
        if isinstance(row, dict)
    ]
    failures = [*jf_out, *jf_tr, *jf_in, *motion_failures, *contact_summary["failures"]]
    warnings = [*jw_out, *jw_tr, *jw_in]
    unverified = [*ju_out, *ju_tr, *ju_in, *motion_unverified, *contact_summary["unverified"]]
    coverage = {
        **motion["coverage"],
        "sample_rate_hz": rate,
        "phases": {
            "outgoing": {
                "action": outgoing_action.name, "samples": len(out_rows),
                "frame_range": [round(f, 6) for f in (out_frames[0], out_frames[-1])],
                "duration_s": round(max(0.0, tail_span) / fps, 9),
                "time_range_s": [round(out_rows[0]["t"], 9), round(out_rows[-1]["t"], 9)],
            },
            "transition": {
                "action": candidate_action.name, "samples": len(tr_rows),
                "frame_range": [round(f, 6) for f in (trans_frames[0], trans_frames[-1])],
                "duration_s": round(duration_s, 9),
                "time_range_s": [0.0, round(duration_s, 9)],
            },
            "incoming": {
                "action": incoming_action.name, "samples": len(in_rows),
                "frame_range": [round(f, 6) for f in (in_frames[0], in_frames[-1])],
                "duration_s": round(max(0.0, head_span) / fps, 9),
                "time_range_s": [round(in_rows[0]["t"], 9), round(in_rows[-1]["t"], 9)],
            },
        },
        "combined_time_s": [
            round(out_rows[0]["t"], 9),
            round(in_rows[-1]["t"], 9),
        ],
        "bones": [root_bone, *non_root_bones],
        "thresholds": tolerances,
    }
    joint_summary = {"checked": profile is not None,
                     "failures": len([*jf_out, *jf_tr, *jf_in]),
                     "warnings": len(warnings),
                     "unverified": len([*ju_out, *ju_tr, *ju_in])}
    report = stage_result(
        stage, failures=failures, warnings=warnings, unverified=unverified, strict=strict_warnings,
        alignment=alignment,
        coverage=coverage,
        seams=_seam_summary(worst),
        worst=worst,
        worst_instant=_worst_instant(failures, worst, contact_worst),
        contacts=contact_summary["contacts"],
        contact_failures=contact_summary["failures"],
        contact_diagnostics=contact_summary["diagnostics"],
        joint_limits=joint_summary,
        diagnostics=contact_summary["diagnostics"],
        support_gating={"enabled": bool(outgoing_markers or incoming_markers),
                        "transition_support": sorted(transition_support or [])},
        fbx_source_fps=round(source_fps, 9),
        clock={"fps": round(fps, 9), "fps_base": round(float(scene.render.fps_base), 9),
               "fps_effective": round(fps, 9), "duration_s": round(duration_s, 9),
               "duration_frames": round(duration_frames, 6)},
    )
    if captures is not None:
        captures.update({
            "phases": samples,
            "frames_by_phase": frames_by_phase,
            "contact_samples": contact_summary["samples"],
        })
    return report
