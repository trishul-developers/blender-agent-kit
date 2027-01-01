"""Pure-Python transition selection, blending and continuity math (no Blender imports)."""
from __future__ import annotations

import math
from typing import Any

from shared.motion_constraints import (
    quat_angle_deg_xyzw,
    quat_conjugate_xyzw,
    quat_dot_xyzw,
    quat_from_axis_angle_xyzw,
    quat_mul_xyzw,
    quat_normalize_xyzw,
    quat_shortest_xyzw,
    quat_slerp_xyzw,
    quat_to_rotvec_deg_xyzw,
    vec3_add,
    vec3_dist,
    vec3_norm,
    vec3_scale,
    vec3_sub,
)

Vec3 = tuple[float, float, float]
Quat = tuple[float, float, float, float]
IDENTITY_QUAT: Quat = (0.0, 0.0, 0.0, 1.0)
_AXES = {"X": (1.0, 0.0, 0.0), "Y": (0.0, 1.0, 0.0), "Z": (0.0, 0.0, 1.0)}


def wrap_deg(angle: float) -> float:
    """Wrap an angle in degrees to (-180, 180]."""
    value = (float(angle) + 180.0) % 360.0 - 180.0
    return 180.0 if value == -180.0 else value


def axis_vector(name: str) -> Vec3:
    return _AXES[name]


def rotate_about_axis(vector, axis: str, angle_deg: float) -> Vec3:
    q = quat_from_axis_angle_xyzw(axis_vector(axis), angle_deg)
    return rotate_vec_by_quat(vector, q)


def rotate_vec_by_quat(vector, q) -> Vec3:
    qn = quat_normalize_xyzw(q)
    x, y, z, w = qn
    vx, vy, vz = float(vector[0]), float(vector[1]), float(vector[2])
    # q * (v, 0) * conj(q)
    tx = 2.0 * (y * vz - z * vy)
    ty = 2.0 * (z * vx - x * vz)
    tz = 2.0 * (x * vy - y * vx)
    return (
        vx + w * tx + (y * tz - z * ty),
        vy + w * ty + (z * tx - x * tz),
        vz + w * tz + (x * ty - y * tx),
    )


def heading_deg(q, heading_axis: str = "Z") -> float:
    """Signed twist around the declared up axis for an XYZW quaternion."""
    qn = quat_shortest_xyzw(q)
    axis = axis_vector(heading_axis)
    proj = qn[0] * axis[0] + qn[1] * axis[1] + qn[2] * axis[2]
    return wrap_deg(math.degrees(2.0 * math.atan2(proj, qn[3])))


def quat_angle_deg(a, b) -> float:
    return quat_angle_deg_xyzw(a, b)


def angular_velocity_vec_deg_s(q_prev, q_cur, dt: float) -> Vec3:
    if dt <= 0.0:
        raise ValueError("dt must be positive")
    prev = quat_normalize_xyzw(q_prev)
    cur = quat_shortest_xyzw(q_cur, ref=prev)
    delta = quat_mul_xyzw(cur, quat_conjugate_xyzw(prev))
    rv = quat_to_rotvec_deg_xyzw(delta)
    return (rv[0] / dt, rv[1] / dt, rv[2] / dt)


def linear_velocity_vec(p_prev, p_cur, dt: float) -> Vec3:
    if dt <= 0.0:
        raise ValueError("dt must be positive")
    return (
        (float(p_cur[0]) - float(p_prev[0])) / dt,
        (float(p_cur[1]) - float(p_prev[1])) / dt,
        (float(p_cur[2]) - float(p_prev[2])) / dt,
    )


def hermite_scalar(p0: float, v0: float, p1: float, v1: float, duration: float, t: float) -> float:
    if duration <= 0.0:
        raise ValueError("duration must be positive")
    s = float(t) / float(duration)
    s2, s3 = s * s, s * s * s
    return (
        (2.0 * s3 - 3.0 * s2 + 1.0) * float(p0)
        + (s3 - 2.0 * s2 + s) * float(duration) * float(v0)
        + (-2.0 * s3 + 3.0 * s2) * float(p1)
        + (s3 - s2) * float(duration) * float(v1)
    )


def hermite_vec3(p0, v0, p1, v1, duration: float, t: float) -> Vec3:
    return tuple(
        hermite_scalar(p0[i], v0[i], p1[i], v1[i], duration, t) for i in range(3)
    )  # type: ignore[return-value]


def blend_quat(q0, q1, t: float) -> Quat:
    return quat_slerp_xyzw(q0, q1, float(t))


def blend_quat_hermite(q0, omega0_deg_s, q1, omega1_deg_s, duration_s: float, t_s: float) -> Quat:
    """Cubic Hermite on the shortest quaternion hemisphere with boundary angular velocities.

    Matches q(0)=q0, q(T)=q1 and angular velocity (deg/s, spatial frame of the
    quaternion) at both endpoints. The result is normalized at every instant.
    """
    duration = float(duration_s)
    if duration <= 0.0:
        raise ValueError("duration must be positive")
    a = quat_normalize_xyzw(q0)
    b = quat_shortest_xyzw(q1, ref=a)

    def tangent(q, omega_deg_s):
        scale = 0.5 * duration * math.pi / 180.0
        pure = (float(omega_deg_s[0]) * scale, float(omega_deg_s[1]) * scale,
                float(omega_deg_s[2]) * scale, 0.0)
        return quat_mul_xyzw(pure, q)

    m0 = tangent(a, omega0_deg_s)
    m1 = tangent(b, omega1_deg_s)
    s = max(0.0, min(1.0, float(t_s) / duration))
    s2 = s * s
    s3 = s2 * s
    h00 = 2.0 * s3 - 3.0 * s2 + 1.0
    h10 = s3 - 2.0 * s2 + s
    h01 = -2.0 * s3 + 3.0 * s2
    h11 = s3 - s2
    q = tuple(h00 * a[i] + h10 * m0[i] + h01 * b[i] + h11 * m1[i] for i in range(4))
    if sum(v * v for v in q) <= 1e-24:
        return a
    return quat_normalize_xyzw(q)


def enumerate_candidate_frames(start: float, end: float, step: float) -> list[float]:
    start, end, step = float(start), float(end), float(step)
    if step <= 0.0:
        raise ValueError("candidate step must be positive")
    if not (math.isfinite(start) and math.isfinite(end) and math.isfinite(step)) or start > end:
        raise ValueError("invalid candidate frame window")
    if (end - start) / step > 100_000:
        raise ValueError("candidate window exceeds 100,000 steps; increase the frame step")
    values = {round(start, 9), round(end, 9)}
    count = int(math.floor((end - start) / step + 1e-9))
    for i in range(1, count + 1):
        value = start + i * step
        if value < end - 1e-9:
            values.add(round(value, 9))
    # Include a terminal grid point that lands on the window boundary exactly.
    value = start + (count + 1) * step
    if abs(value - end) <= 1e-9:
        values.add(round(end, 9))
    return sorted(values)


def phase_at_frame(markers: list[dict] | None, frame: float) -> dict | None:
    active = None
    for marker in sorted(markers or [], key=lambda m: float(m["frame"])):
        if float(marker["frame"]) <= float(frame) + 1e-9:
            active = marker
        else:
            break
    return active


def active_support(markers: list[dict] | None, frame: float, bone_map: dict | None = None) -> set[str]:
    marker = phase_at_frame(markers, frame)
    if not marker or "support" not in marker:
        return set()
    bm = bone_map or {}
    return {bm.get(name, name) for name in marker["support"]}


def contact_compatibility(
    contact: dict,
    outgoing_markers: list[dict] | None,
    incoming_markers: list[dict] | None,
    out_frame: float,
    in_frame: float,
    bone_map: dict | None = None,
) -> tuple[bool, list[str]]:
    if not contact.get("required", True) or not contact.get("require_support_phase", False):
        return True, []
    bm = bone_map or {}
    bone = bm.get(contact["bone"], contact["bone"])
    scope = set(contact.get("scope") or ["outgoing_tail", "transition", "incoming_head"])
    reasons: list[str] = []
    if scope & {"outgoing_tail", "transition"}:
        out_support = active_support(outgoing_markers, out_frame, bm)
        if bone not in out_support:
            reasons.append(f"outgoing phase does not support {bone!r} at frame {out_frame:g}")
    if scope & {"incoming_head", "transition"}:
        in_support = active_support(incoming_markers, in_frame, bm)
        if bone not in in_support:
            reasons.append(f"incoming phase does not support {bone!r} at frame {in_frame:g}")
    return (not reasons), reasons


def window_phase_score(
    outgoing_markers: list[dict] | None,
    incoming_markers: list[dict] | None,
    out_frame: float,
    in_frame: float,
) -> float:
    out_marker = phase_at_frame(outgoing_markers, out_frame)
    in_marker = phase_at_frame(incoming_markers, in_frame)
    if out_marker is None or in_marker is None:
        return 0.0
    if out_marker.get("phase") == in_marker.get("phase"):
        return 0.0
    out_support = set(out_marker.get("support", []))
    in_support = set(in_marker.get("support", []))
    if out_support and in_support:
        return 0.0 if out_support == in_support else 1.0 if out_support & in_support else 2.0
    return 1.0


def _local_coords(point, root_pos, root_quat, up_axis: str) -> Vec3:
    rel = vec3_sub(point, root_pos)
    h = heading_deg(root_quat, up_axis)
    return rotate_about_axis(rel, up_axis, -h)


def compare_window_states(
    *,
    state_out: dict,
    velocity_out: dict,
    state_in: dict,
    velocity_in: dict,
    bones: list[str],
    root_bone: str,
    up_axis: str = "Z",
) -> dict[str, Any]:
    """Score two window poses/velocities after aligning roots by position and heading."""
    h_out = heading_deg(state_out["root_quat"], up_axis)
    h_in = heading_deg(state_in["root_quat"], up_axis)
    heading_delta = wrap_deg(h_in - h_out)

    pose_peaks = []
    for bone in bones:
        if bone == root_bone:
            continue
        q_out = state_out["local_quats"].get(bone)
        q_in = state_in["local_quats"].get(bone)
        if q_out is None or q_in is None:
            continue
        pose_peaks.append(quat_angle_deg(q_out, q_in))
    pose_deg = max(pose_peaks, default=0.0)

    aligned_peaks = []
    for bone in set(bones) | {root_bone}:
        p_out = state_out["heads"].get(bone)
        p_in = state_in["heads"].get(bone)
        if p_out is None or p_in is None:
            continue
        a = _local_coords(p_out, state_out["root_pos"], state_out["root_quat"], up_axis)
        b = _local_coords(p_in, state_in["root_pos"], state_in["root_quat"], up_axis)
        aligned_peaks.append(vec3_dist(a, b) * 1000.0)
    aligned_position_mm = max(aligned_peaks, default=0.0)

    v_out = velocity_out["root_linear_m_s"]
    v_in_aligned = rotate_about_axis(velocity_in["root_linear_m_s"], up_axis, h_out - h_in)
    linear_velocity_m_s = vec3_dist(v_out, v_in_aligned)

    bone_omega_diffs = []
    for bone in bones:
        if bone == root_bone:
            continue
        o_out = velocity_out["local_angular_deg_s"].get(bone)
        o_in = velocity_in["local_angular_deg_s"].get(bone)
        if o_out is None or o_in is None:
            continue
        bone_omega_diffs.append(vec3_dist(o_out, o_in))
    max_bone_omega_diff = max(bone_omega_diffs, default=0.0)

    axis = axis_vector(up_axis)
    yaw_out = sum(a * b for a, b in zip(velocity_out["root_angular_deg_s"], axis))
    yaw_in = sum(a * b for a, b in zip(velocity_in["root_angular_deg_s"], axis))
    yaw_diff = abs(yaw_out - yaw_in)
    angular_velocity_deg_s = max(max_bone_omega_diff, yaw_diff)

    return {
        "heading_delta_deg": round(heading_delta, 6),
        "pose_deg": round(pose_deg, 6),
        "aligned_position_mm": round(aligned_position_mm, 6),
        "linear_velocity_m_s": round(linear_velocity_m_s, 6),
        "angular_velocity_deg_s": round(angular_velocity_deg_s, 6),
        "root_yaw_rate_diff_deg_s": round(yaw_diff, 6),
        "max_bone_angular_velocity_diff_deg_s": round(max_bone_omega_diff, 6),
    }


def candidate_total(entry: dict, weights: dict) -> float:
    return (
        float(weights.get("phase", 0.0)) * float(entry["phase_score"])
        + float(weights.get("pose_deg", 0.0)) * float(entry["pose_deg"])
        + float(weights.get("pose_position_mm", 0.0)) * float(entry["aligned_position_mm"])
        + float(weights.get("linear_velocity_m_s", 0.0)) * float(entry["linear_velocity_m_s"])
        + float(weights.get("angular_velocity_deg_s", 0.0)) * float(entry["angular_velocity_deg_s"])
    )


def rank_candidates(
    entries: list[dict[str, Any]],
    search_cfg: dict[str, Any],
) -> dict[str, Any]:
    """Deterministically select the lowest-scoring compatible pair."""
    weights = search_cfg.get("weights", {})
    cap = int(search_cfg.get("max_reported_rejections", 32))
    scored, rejected = [], []
    for entry in entries:
        row = dict(entry)
        row["total_score"] = round(candidate_total(row, weights), 9)
        if row.get("compatible", True):
            scored.append(row)
        else:
            rejected.append(row)
    scored.sort(key=lambda r: (
        r["total_score"],
        round(float(r["out_frame"]), 9),
        round(float(r["in_frame"]), 9),
    ))
    rejected.sort(key=lambda r: (
        round(float(r["out_frame"]), 9),
        round(float(r["in_frame"]), 9),
        tuple(r.get("rejection_reasons", [])),
    ))
    selected = scored[0] if scored else None
    return {
        "selected": selected,
        "ranked": scored,
        "rejected_total": len(rejected),
        "rejected_candidates": [
            {
                "out_frame": round(float(r["out_frame"]), 6),
                "in_frame": round(float(r["in_frame"]), 6),
                "reasons": list(r.get("rejection_reasons", [])),
                "phase_score": r.get("phase_score"),
                "pose_deg": r.get("pose_deg"),
                "aligned_position_mm": r.get("aligned_position_mm"),
                "linear_velocity_m_s": r.get("linear_velocity_m_s"),
                "angular_velocity_deg_s": r.get("angular_velocity_deg_s"),
                "total_score": r.get("total_score"),
            }
            for r in rejected[:cap]
        ],
        "rejected_trimmed": max(0, len(rejected) - cap),
        "candidates_evaluated": len(entries),
        "compatible_candidates": len(scored),
    }


def _record(
    *,
    phase: str,
    frame: float | None,
    time_s: float | None,
    target: str,
    check: str,
    code: str,
    measured: float,
    threshold: float,
    units: str,
    message: str,
    seam: str | None = None,
) -> dict[str, Any]:
    return {
        "phase": phase,
        "frame": round(float(frame), 6) if frame is not None else None,
        "time_s": round(float(time_s), 6) if time_s is not None else None,
        "target": target,
        "check": check,
        "code": code,
        "measured": round(float(measured), 6),
        "threshold": threshold,
        "units": units,
        "message": message,
        "seam": seam,
    }


class _Collector:
    def __init__(self):
        self.failures: list[dict] = []
        self.worst: dict[str, dict] = {}

    def note(self, key: str, row: dict, *, violated: bool):
        previous = self.worst.get(key)
        if previous is None or row["measured"] > previous["measured"]:
            self.worst[key] = {**row, "violated": violated}
        if violated:
            self.failures.append(row)


def _check_metric(
    collector: _Collector,
    key: str,
    measured: float,
    threshold: float,
    *,
    phase: str,
    frame: float | None,
    time_s: float | None,
    target: str,
    check: str,
    code: str,
    units: str,
    message: str,
    seam: str | None = None,
    epsilon: float = 1e-9,
) -> None:
    row = _record(
        phase=phase,
        frame=frame,
        time_s=time_s,
        target=target,
        check=check,
        code=code,
        measured=measured,
        threshold=float(threshold),
        units=units,
        message=message.format(measured=measured, threshold=threshold),
        seam=seam,
    )
    violated = measured > float(threshold) + epsilon
    if not violated:
        row["message"] = f"{code}: {measured:.6g} {units} within limit {threshold:.6g} {units}."
    collector.note(key, row, violated=violated)


def evaluate_transition_motion(
    *,
    samples: dict[str, list[dict[str, Any]]],
    bones: list[str],
    root_bone: str,
    heading_axis: str,
    tolerances: dict[str, float],
    frames_by_phase: dict[str, list[float]] | None = None,
) -> dict[str, Any]:
    """Measure both seams, the interior and coverage on combined timeline samples."""
    collector = _Collector()
    unverified: list[dict[str, Any]] = []
    phases = ("outgoing", "transition", "incoming")
    quat_bones = list(dict.fromkeys([*bones, root_bone]))
    coverage: dict[str, Any] = {
        "samples": {name: len(samples.get(name, [])) for name in phases},
        "expected_segments": list(phases),
        "bones": len(bones),
        "seam_checks": 0,
        "thresholds": dict(tolerances),
    }

    missing = [name for name in phases if len(samples.get(name, [])) < 2]
    if missing:
        for name in missing:
            unverified.append(_record(
                phase=name, frame=None, time_s=None, target="samples",
                check="transition_coverage", code="insufficient_transition_samples",
                measured=len(samples.get(name, [])), threshold=2, units="samples",
                message=f"Phase {name!r} needs at least two samples for seam and velocity checks.",
            ))
    for bone in [root_bone, *bones]:
        for name in phases:
            seq = samples.get(name, [])
            missing_row = next((r for r in seq if bone not in r.get("local_quats", {})
                                or bone not in r.get("heads", {})), None)
            if missing_row is not None:
                unverified.append(_record(
                    phase=name, frame=missing_row.get("frame"),
                    time_s=missing_row.get("t"), target=bone,
                    check="transition_coverage", code="missing_transition_bone",
                    measured=0, threshold=1, units="count",
                    message=f"Required bone {bone!r} is missing from {name} samples.",
                ))

    for name in phases:
        seq = samples.get(name, [])
        for before, after in zip(seq, seq[1:]):
            dt = float(after["t"]) - float(before["t"])
            if not math.isfinite(dt) or dt <= 0:
                unverified.append(_record(
                    phase=name, frame=after.get("frame"), time_s=after["t"], target="clock",
                    check="transition_coverage", code="non_monotonic_transition_samples",
                    measured=dt, threshold=0.0, units="s",
                    message="Transition samples must advance monotonically in time.",
                ))
                break
    if unverified:
        return {
            "failures": collector.failures,
            "unverified": unverified,
            "worst": collector.worst,
            "coverage": coverage,
        }

    # Seam pose/root continuity and velocity-step checks.
    seam_specs = (
        ("outgoing_to_transition", "outgoing", "transition", 0.0, "seam_outgoing_to_transition"),
        ("transition_to_incoming", "transition", "incoming", None, "seam_transition_to_incoming"),
    )
    for seam_id, prev_name, next_name, seam_time, phase_label in seam_specs:
        prev_seq, next_seq = samples[prev_name], samples[next_name]
        a, b = prev_seq[-1], next_seq[0]
        seam_time = float(a["t"]) if seam_time is None else seam_time
        seam_frames = {
            "outgoing_to_transition": (frames_by_phase or {}).get("outgoing", [a.get("frame")])[-1],
            "transition_to_incoming": (frames_by_phase or {}).get("transition", [a.get("frame")])[-1],
        }
        seam_frame = seam_frames[seam_id]
        coverage["seam_checks"] += 1
        root_jump_mm = vec3_dist(a["root_pos"], b["root_pos"]) * 1000.0
        _check_metric(
            collector, f"{seam_id}.root_jump", root_jump_mm, tolerances["max_root_jump_mm"],
            phase=phase_label, frame=seam_frame, time_s=seam_time, target=root_bone,
            check="seam_continuity", code="seam_root_jump", units="mm",
            message="Root jumps {measured:.4f} mm > {threshold:.4f} mm at seam.",
            seam=seam_id,
        )
        heading_diff = abs(wrap_deg(
            heading_deg(b["root_quat"], heading_axis) - heading_deg(a["root_quat"], heading_axis)
        ))
        _check_metric(
            collector, f"{seam_id}.heading", heading_diff, tolerances["max_seam_heading_deg"],
            phase=phase_label, frame=seam_frame, time_s=seam_time, target=root_bone,
            check="seam_continuity", code="seam_heading_mismatch", units="deg",
            message="Root heading differs {measured:.4f} deg > {threshold:.4f} deg at seam.",
            seam=seam_id,
        )
        pose_peaks = []
        for bone in quat_bones:
            qa, qb = a["local_quats"].get(bone), b["local_quats"].get(bone)
            if qa is None or qb is None:
                continue
            pose_peaks.append((quat_angle_deg(qa, qb), bone))
        if pose_peaks:
            worst_pose, worst_bone = max(pose_peaks, key=lambda item: item[0])
            _check_metric(
                collector, f"{seam_id}.pose", worst_pose, tolerances["max_seam_pose_deg"],
                phase=phase_label, frame=seam_frame, time_s=seam_time, target=worst_bone,
                check="seam_continuity", code="seam_pose_mismatch", units="deg",
                message="Bone local pose differs {measured:.4f} deg > {threshold:.4f} deg at seam.",
                seam=seam_id,
            )
        position_peak = (0.0, root_bone)
        for bone in set(bones) | {root_bone}:
            pa, pb = a["heads"].get(bone), b["heads"].get(bone)
            if pa is None or pb is None:
                continue
            value = vec3_dist(pa, pb) * 1000.0
            if value > position_peak[0]:
                position_peak = (value, bone)
        _check_metric(
            collector, f"{seam_id}.position", position_peak[0], tolerances["max_seam_position_mm"],
            phase=phase_label, frame=seam_frame, time_s=seam_time, target=position_peak[1],
            check="seam_continuity", code="seam_position_mismatch", units="mm",
            message="Bone head position differs {measured:.4f} mm > {threshold:.4f} mm at seam.",
            seam=seam_id,
        )

        prev_prev = prev_seq[-2]
        next_next = next_seq[1]
        dt_before = float(a["t"]) - float(prev_prev["t"])
        dt_after = float(next_next["t"]) - float(b["t"])
        omega_step_peak = (0.0, root_bone)
        for bone in quat_bones:
            q0, q1 = prev_prev["local_quats"].get(bone), a["local_quats"].get(bone)
            q2, q3 = b["local_quats"].get(bone), next_next["local_quats"].get(bone)
            if None in (q0, q1, q2, q3):
                continue
            w_before = angular_velocity_vec_deg_s(q0, q1, dt_before)
            w_after = angular_velocity_vec_deg_s(q2, q3, dt_after)
            diff = vec3_dist(w_before, w_after)
            if diff > omega_step_peak[0]:
                omega_step_peak = (diff, bone)
        _check_metric(
            collector, f"{seam_id}.angular_velocity_step", omega_step_peak[0],
            tolerances["max_seam_angular_velocity_step_deg_s"],
            phase=phase_label, frame=seam_frame, time_s=seam_time, target=omega_step_peak[1],
            check="seam_velocity", code="seam_angular_velocity_step", units="deg/s",
            message="Angular velocity changes {measured:.2f} deg/s > {threshold:.2f} deg/s at seam.",
            seam=seam_id,
        )
        v_before = linear_velocity_vec(prev_prev["root_pos"], a["root_pos"], dt_before)
        v_after = linear_velocity_vec(b["root_pos"], next_next["root_pos"], dt_after)
        _check_metric(
            collector, f"{seam_id}.linear_velocity_step", vec3_dist(v_before, v_after),
            tolerances["max_seam_linear_velocity_step_m_s"],
            phase=phase_label, frame=seam_frame, time_s=seam_time, target=root_bone,
            check="seam_velocity", code="seam_linear_velocity_step", units="m/s",
            message="Root linear velocity changes {measured:.4f} m/s > {threshold:.4f} m/s at seam.",
            seam=seam_id,
        )
        if bones:
            peak = (-1.0, None)
            for bone in bones:
                before_v = linear_velocity_vec(prev_prev["heads"][bone], a["heads"][bone], dt_before)
                after_v = linear_velocity_vec(b["heads"][bone], next_next["heads"][bone], dt_after)
                step = vec3_dist(before_v, after_v)
                if step > peak[0]:
                    peak = (step, bone)
            _check_metric(
                collector, f"{seam_id}.bone_linear_velocity_step", peak[0],
                tolerances["max_seam_linear_velocity_step_m_s"],
                phase=phase_label, frame=seam_frame, time_s=seam_time, target=peak[1],
                check="seam_velocity", code="seam_linear_velocity_step", units="m/s",
                message="Bone head velocity changes {measured:.4f} m/s > {threshold:.4f} m/s at seam.",
                seam=seam_id,
            )

    # Interior of each segment: speed and step-change checks on the sampled clock.
    for phase in phases:
        seq = samples[phase]
        frames = (frames_by_phase or {}).get(phase, [row.get("frame") for row in seq])
        prev_omega: dict[str, Vec3] = {}
        prev_linear: dict[str, Vec3] = {}
        for index in range(1, len(seq)):
            before, after = seq[index - 1], seq[index]
            dt = float(after["t"]) - float(before["t"])
            t_s = float(after["t"])
            frame = frames[index] if index < len(frames) else after.get("frame")
            for bone in quat_bones:
                q0, q1 = before["local_quats"].get(bone), after["local_quats"].get(bone)
                if q0 is None or q1 is None:
                    continue
                omega = angular_velocity_vec_deg_s(q0, q1, dt)
                speed = vec3_norm(omega)
                _check_metric(
                    collector, f"interior.{phase}.angular_velocity", speed,
                    tolerances["max_angular_velocity_deg_s"],
                    phase=phase, frame=frame, time_s=t_s, target=bone,
                    check="transition_velocity", code="angular_velocity_exceeded", units="deg/s",
                    message="Bone angular velocity {measured:.2f} deg/s > {threshold:.2f} deg/s.",
                )
                previous = prev_omega.get(bone)
                if previous is not None:
                    step = vec3_dist(omega, previous)
                    _check_metric(
                        collector, f"interior.{phase}.angular_velocity_step", step,
                        tolerances["max_angular_accel_step_deg_s"],
                        phase=phase, frame=frame, time_s=t_s, target=bone,
                        check="transition_velocity", code="angular_velocity_step", units="deg/s",
                        message="Bone angular velocity changes {measured:.2f} deg/s > {threshold:.2f} deg/s.",
                    )
                prev_omega[bone] = omega
            for bone in set(bones) | {root_bone}:
                p0, p1 = before["heads"].get(bone), after["heads"].get(bone)
                if p0 is None or p1 is None:
                    continue
                velocity = linear_velocity_vec(p0, p1, dt)
                speed = vec3_norm(velocity)
                _check_metric(
                    collector, f"interior.{phase}.linear_velocity", speed,
                    tolerances["max_linear_velocity_m_s"],
                    phase=phase, frame=frame, time_s=t_s, target=bone,
                    check="transition_velocity", code="linear_velocity_exceeded", units="m/s",
                    message="Bone head speed {measured:.4f} m/s > {threshold:.4f} m/s.",
                )
                previous_v = prev_linear.get(bone)
                if previous_v is not None:
                    step = vec3_dist(velocity, previous_v)
                    _check_metric(
                        collector, f"interior.{phase}.linear_velocity_step", step,
                        tolerances["max_linear_velocity_step_m_s"],
                        phase=phase, frame=frame, time_s=t_s, target=bone,
                        check="transition_velocity", code="linear_velocity_step", units="m/s",
                        message="Bone head velocity changes {measured:.4f} m/s > {threshold:.4f} m/s.",
                    )
                prev_linear[bone] = velocity

    failures = sorted(collector.failures, key=lambda r: (
        r.get("time_s") is not None, r.get("time_s") or 0.0,
    ))
    return {
        "failures": failures,
        "unverified": unverified,
        "worst": collector.worst,
        "coverage": coverage,
    }
