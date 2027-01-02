"""Automated motion verification, NLA staging, and rigged FBX round-trip (stdlib at top level)."""
from __future__ import annotations

import argparse
import math
import statistics
from pathlib import Path
from typing import Any

from shared.motion_clock import FRAME_EPS, action_keys, interval_window, reference_frames, sample_schedule, scene_fps, set_frame
from shared.motion_constraints import (
    MissingFingerCalibration,
    Vec3,
    evaluate_armature_pose,
    evaluate_fixtures,
    load_joint_limits,
    quat_angle_deg_xyzw,
    quat_conjugate_xyzw,
    quat_from_axis_angle_xyzw,
    quat_mul_xyzw,
    quat_normalize_xyzw,
    quat_to_mat3,
    quat_to_rotvec_deg_xyzw,
    mat3_vec,
    validate_rig_pin,
    vec3_dist,
    vec3_norm,
    vec3_sub,
)
from shared.motion_schema import read_motion_json
from shared.motion_spec import LOADED, MissingSurfaceEvidence, load_motion_spec
from shared.motion_surfaces import SurfaceSampler


_DEFAULT_TOLERANCES: dict[str, float] = {
    "max_slip_mm": 5.0,
    "max_float_mm": 5.0,
    "max_penetration_mm": 3.0,
    "allow_roll_z_mm": 0.0,
    "max_segment_length_err_mm": 1.5,
    "max_angular_velocity_deg_s": 720.0,
    "max_angular_accel_step_deg_s": 240.0,
    "max_wrap_pose_deg": 2.0,
    "max_wrap_vel_deg_s": 120.0,
    "max_wrap_contact_mm": 5.0,
    "max_entry_pose_deg": 2.0,
    "max_exit_pose_deg": 2.0,
    "max_prefix_pose_deg": 0.5,
    "max_handoff_pose_deg": 10.0,
    "max_roundtrip_err_mm": 2.5,
    "max_roundtrip_angle_deg": 0.5,
    "max_rest_pos_diff_mm": 0.25,
    "min_non_frozen_motion_mm": 0.5,
    "min_non_frozen_angle_deg": 0.5,
}


# ---------------------------------------------------------------------------
# Spec loading & structured reporting helpers
# ---------------------------------------------------------------------------

def _failure_record(
    *,
    stage: str,
    clip: str | None,
    phase: str | None,
    frame: float | None,
    time_s: float | None,
    target: str,
    check: str,
    code: str,
    measured: float | int | str | None,
    threshold: float | int | str | None,
    units: str | None,
    message: str,
) -> dict[str, Any]:
    return {
        "stage": stage,
        "clip": clip,
        "phase": phase,
        "frame": frame,
        "time_s": round(float(time_s), 6) if time_s is not None else None,
        "target": target,
        "check": check,
        "code": code,
        "measured": round(float(measured), 6) if isinstance(measured, (int, float)) else measured,
        "threshold": round(float(threshold), 6) if isinstance(threshold, (int, float)) else threshold,
        "units": units,
        "message": message,
    }


def _merged_tolerances(spec: dict[str, Any], clip: dict[str, Any] | None = None) -> dict[str, float]:
    tol = dict(_DEFAULT_TOLERANCES)
    tol.update({k: float(v) for k, v in (spec.get("defaults") or {}).items()})
    if clip:
        tol.update({k: float(v) for k, v in (clip.get("tolerances") or {}).items()})
    return tol


def _is_intended_impact(
    impacts: list[dict[str, Any]],
    clip_name: str,
    frame: int,
    bone_name: str,
) -> dict[str, Any] | None:
    for win in impacts:
        win_clip = win.get("clip")
        if win_clip is not None and win_clip != clip_name:
            continue
        if win["start_frame"] <= frame <= win["end_frame"]:
            bones = win.get("bones")
            if not bones or bone_name in bones:
                return win
    return None


def _angular_vel_vec(q_prev, q_cur, dt: float) -> Vec3:
    dq = quat_mul_xyzw(q_cur, quat_conjugate_xyzw(q_prev))
    rv = quat_to_rotvec_deg_xyzw(dq)
    inv_dt = 1.0 / dt
    return (rv[0] * inv_dt, rv[1] * inv_dt, rv[2] * inv_dt)


def _median_step_vec3(points: list[Vec3], time_steps: list[float]) -> Vec3:
    if not points or len(points) < 2:
        return (0.0, 0.0, 0.0)
    vx, vy, vz = [], [], []
    for i in range(len(points) - 1):
        df = time_steps[i]
        vx.append((points[i + 1][0] - points[i][0]) / df)
        vy.append((points[i + 1][1] - points[i][1]) / df)
        vz.append((points[i + 1][2] - points[i][2]) / df)
    return (statistics.median(vx), statistics.median(vy), statistics.median(vz))


def _wxyz_to_xyzw(q) -> tuple[float, float, float, float]:
    return (float(q[1]), float(q[2]), float(q[3]), float(q[0]))


# ---------------------------------------------------------------------------
# Blender 5.2 slotted-action staging & sampling helpers (lazy bpy imports)
# ---------------------------------------------------------------------------

def stage_nla_actions_safe(rig_obj: Any, actions: list[Any]) -> None:
    """Stage actions onto NLA tracks with Blender 5.2 ``strip.action_slot`` assignment."""
    if rig_obj.animation_data is None:
        rig_obj.animation_data_create()
    ad = rig_obj.animation_data
    ad.action = None
    ad.use_nla = True
    for tr in list(ad.nla_tracks):
        ad.nla_tracks.remove(tr)
    for act in actions:
        tr = ad.nla_tracks.new()
        tr.name = act.name
        start = int(round(act.frame_range[0]))
        strip = tr.strips.new(act.name, start, act)
        strip.action_frame_start = act.frame_range[0]
        strip.action_frame_end = act.frame_range[1]
        if act.frame_range[1] > act.frame_range[0]:
            strip.frame_start = act.frame_range[0]
            strip.frame_end = act.frame_range[1]
        slots = getattr(act, "slots", None)
        if slots:
            strip.action_slot = slots[0]
        tr.mute = False


def _bind_action_safe(rig_obj: Any, act: Any) -> None:
    if rig_obj.animation_data is None:
        rig_obj.animation_data_create()
    ad = rig_obj.animation_data
    ad.use_nla = False
    ad.action = act
    slots = getattr(act, "slots", None)
    if slots and ad.action_slot is None and len(slots) == 1:
        ad.action_slot = slots[0]


def _find_armature(armature_name: str | None = None):
    import bpy

    if armature_name:
        obj = bpy.context.view_layer.objects.get(armature_name)
        return obj if obj is not None and obj.type == "ARMATURE" else None
    armatures = [o for o in bpy.context.view_layer.objects if o.type == "ARMATURE"]
    return armatures[0] if len(armatures) == 1 else None


def _resolve_action(action_name: str, rig_name: str | None = None):
    import bpy

    direct = bpy.data.actions.get(action_name)
    if direct is not None:
        return direct
    matches = []
    for act in bpy.data.actions:
        if "|" in act.name:
            prefix, stripped = act.name.split("|", 1)
            if stripped == action_name and (rig_name is None or prefix == rig_name):
                matches.append(act)
    return matches[0] if len(matches) == 1 else None


def _sample_contact_world_pos(rig_obj, contact_def: dict[str, Any], depsgraph) -> Vec3:
    import bpy

    z_off = float(contact_def.get("z_offset_m", 0.0))
    source_type = contact_def["source_type"]
    if source_type == "bone":
        bone_name = contact_def["bone"]
        pb = rig_obj.pose.bones[bone_name]
        pt_mode = contact_def.get("bone_point", "head")
        head = rig_obj.matrix_world @ pb.head
        tail = rig_obj.matrix_world @ pb.tail
        if pt_mode == "tail":
            p = tail
        elif pt_mode == "midpoint":
            p = (head + tail) * 0.5
        else:
            p = head
        return (float(p.x), float(p.y), float(p.z) + z_off)

    if source_type == "mesh_vertex_group":
        group_name = contact_def["vertex_group"]
        mesh_name = contact_def.get("mesh_name")
        if mesh_name:
            candidates = [bpy.data.objects[mesh_name]]
        else:
            candidates = [o for o in bpy.data.objects if o.type == "MESH" and group_name in o.vertex_groups]
        if not candidates:
            raise KeyError(f"No mesh found containing vertex group '{group_name}'")
        world_pts: list[Vec3] = []
        for mesh_obj in candidates:
            vg = mesh_obj.vertex_groups.get(group_name)
            if vg is None:
                continue
            eval_obj = mesh_obj.evaluated_get(depsgraph)
            eval_mesh = eval_obj.to_mesh()
            try:
                mw = eval_obj.matrix_world
                vg_idx = vg.index
                for v in eval_mesh.vertices:
                    if any(g.group == vg_idx and g.weight > 1e-4 for g in v.groups):
                        wp = mw @ v.co
                        world_pts.append((float(wp.x), float(wp.y), float(wp.z)))
            finally:
                eval_obj.to_mesh_clear()
        if not world_pts:
            raise ValueError(f"Vertex group '{group_name}' contains no weighted vertices")
        if contact_def.get("sample_mode", "lowest_z") == "centroid":
            inv = 1.0 / len(world_pts)
            return (
                sum(p[0] for p in world_pts) * inv,
                sum(p[1] for p in world_pts) * inv,
                sum(p[2] for p in world_pts) * inv + z_off,
            )
        min_z = min(p[2] for p in world_pts)
        sole_pts = [p for p in world_pts if p[2] <= min_z + 0.002]
        inv = 1.0 / len(sole_pts)
        return (
            sum(p[0] for p in sole_pts) * inv,
            sum(p[1] for p in sole_pts) * inv,
            min_z + z_off,
        )

    raise ValueError(f"Unsupported contact source_type '{source_type}'")


def _sample_clip_state(
    rig_obj,
    action,
    clip_spec: dict[str, Any],
    contact_defs: dict[str, dict[str, Any]],
    profile: dict[str, Any] | None,
    spec: dict[str, Any],
    stage: str,
    refs: set,
    source_fps: float,
    imported_start: float | None = None,
    companion_names: set | None = None,
) -> dict[str, Any]:
    import bpy

    scene = bpy.context.scene
    f0, f1 = clip_spec["frame_start"], clip_spec["frame_end"]
    fps = scene_fps(scene)
    sample_rate = clip_spec.get("sample_rate_hz", spec.get("sample_rate_hz", source_fps))
    _bind_action_safe(rig_obj, action)
    to_scene = lambda f: f if imported_start is None else imported_start + (f - f0) * fps / source_fps
    to_source = lambda f: f if imported_start is None else f0 + (f - imported_start) * source_fps / fps
    keys = action_keys(rig_obj, action)
    frame_range = action.frame_range
    if (not keys or to_scene(f0) < frame_range[0] - FRAME_EPS or to_scene(f1) > frame_range[1] + FRAME_EPS):
        return {"error": "action_range_unverified", "message": f"Action {action.name!r} has no usable slot or does not cover the clip range."}
    actions_cfg = "reimport_object_actions" if stage == "fbx_roundtrip" else "object_actions"
    invalid_actions = (companion_names or set()) - clip_spec.get(actions_cfg, {}).keys()
    for name, action_name in clip_spec.get(actions_cfg, {}).items():
        obj = bpy.context.view_layer.objects.get(name)
        act = _resolve_action(action_name, name)
        if obj is None or act is None or obj == rig_obj:
            invalid_actions.add(name)
            continue
        _bind_action_safe(obj, act)
        object_keys = action_keys(obj, act)
        if (not object_keys or to_scene(f0) < act.frame_range[0] - FRAME_EPS
            or to_scene(f1) > act.frame_range[1] + FRAME_EPS):
            invalid_actions.add(name)
        else:
            keys.extend(object_keys)
    track_keys = [
        f0 + k["time_s"] * source_fps for track in clip_spec.get("object_tracks", {}).values() for k in track
    ]
    frames = sample_schedule(clip_spec, source_fps, sample_rate, [to_source(f) for f in keys],
                             set(refs) | set(track_keys))
    surfaces = SurfaceSampler(spec, clip_spec, stage)

    bone_names = list(rig_obj.pose.bones.keys())
    clip_contact_ids = {c["contact_id"] for c in (clip_spec.get("contacts") or [])}
    pivot_bones = {
        c["pivot_point_bone"]
        for c in (clip_spec.get("contacts") or [])
        if c.get("pivot_point_bone")
    } | {
        contact_defs[cid]["pivot_point_bone"]
        for cid in clip_contact_ids
        if cid in contact_defs and contact_defs[cid].get("pivot_point_bone")
    }

    frame_data: dict[float, dict[str, Any]] = {}
    joint_cfg = spec.get("joint_limits_checks", {})
    req_joints = list(dict.fromkeys(joint_cfg.get("requested_joints", []) + clip_spec.get("requested_joints", []))) or None
    for f in frames:
        set_frame(scene, to_scene(f))
        bpy.context.view_layer.update()
        depsgraph = bpy.context.evaluated_depsgraph_get()
        evaluated = rig_obj.evaluated_get(depsgraph)
        mw = evaluated.matrix_world
        if not _supported_rig_transform(mw):
            return {"error": "unsupported_rig_transform",
                    "message": f"Rig has a singular, reflected, nonuniform or sheared world transform at frame {f:g}."}
        heads: dict[str, Vec3] = {}
        tails: dict[str, Vec3] = {}
        local_heads, local_tails, world_quats = {}, {}, {}
        local_quats: dict[str, tuple[float, float, float, float]] = {}
        for bn in bone_names:
            pb = evaluated.pose.bones[bn]
            wh = mw @ pb.head
            wt = mw @ pb.tail
            heads[bn] = (float(wh.x), float(wh.y), float(wh.z))
            tails[bn] = (float(wt.x), float(wt.y), float(wt.z))
            local_heads[bn], local_tails[bn] = tuple(pb.head), tuple(pb.tail)
            if pb.parent is None or bn == clip_spec.get("root_bone"):
                world_quats[bn] = _wxyz_to_xyzw((mw @ pb.matrix).to_quaternion())
            if pb.parent is not None:
                rp = pb.parent.matrix.to_3x3().copy()
                rp.normalize()
                rc = pb.matrix.to_3x3().copy()
                rc.normalize()
                q_local = (rp.transposed() @ rc).to_quaternion()
            else:
                r0 = pb.matrix.to_3x3().copy()
                r0.normalize()
                q_local = r0.to_quaternion()
            local_quats[bn] = quat_normalize_xyzw(_wxyz_to_xyzw(q_local))

        contacts: dict[str, Vec3] = {}
        contact_errors = {}
        for cid in clip_contact_ids:
            if cid in contact_defs:
                try:
                    contacts[cid] = _sample_contact_world_pos(evaluated, contact_defs[cid], depsgraph)
                except (KeyError, ValueError, AttributeError) as exc:
                    contact_errors[cid] = str(exc)
        for pbn in pivot_bones:
            if pbn in heads:
                contacts[f"__pivot_bone__:{pbn}"] = heads[pbn]

        joint_eval = (
            evaluate_armature_pose(evaluated, profile, requested_joints=req_joints)
            if profile is not None and joint_cfg.get("enabled", True)
            else None
        )
        frame_data[f] = {
            "time_s": (f - f0) / source_fps,
            "heads": heads,
            "tails": tails,
            "local_quats": local_quats,
            "contacts": contacts,
            "contact_errors": contact_errors,
            "local_heads": local_heads,
            "local_tails": local_tails,
            "world_quats": world_quats,
            "joint_eval": joint_eval,
            "surfaces": surfaces.sample(f, (f - f0) / source_fps, depsgraph, invalid_actions),
        }

    return {
        "clip": clip_spec["name"],
        "action_name": action.name,
        "frames": frames,
        "sample_rate_hz": sample_rate,
        "source_fps": source_fps,
        "finger_caps": resolve_finger_rotation_caps(clip_spec, profile, req_joints)
                       if joint_cfg.get("enabled", True) else {},
        "frame_data": frame_data,
    }


def _supported_rig_transform(matrix):
    columns = list(matrix.to_3x3().col)
    sizes = [col.length for col in columns]
    if min(sizes) <= 1e-8 or max(sizes) / min(sizes) > 1.0001:
        return False
    axes = [c.normalized() for c in columns]
    return (axes[0].cross(axes[1]).dot(axes[2]) > 0.9999 and
            all(abs(axes[i].dot(axes[j])) < 1e-4 for i, j in ((0, 1), (0, 2), (1, 2))))


def _sample_stage(rig, spec, profile, stage, source_fps, *, actions=None, seeds=None, take_ranges=None,
                  strict_warnings=False):
    """Sample the same source-frame declarations in one scene or imported takes."""
    import bpy

    defs = {c["id"]: c for c in spec.get("contacts", [])}
    refs = reference_frames(spec["clips"])
    table = {c["name"]: c for c in spec["clips"]}
    selected = {}
    imported = stage == "fbx_roundtrip"
    fps = scene_fps(bpy.context.scene)
    potential_frames = {}
    object_cfg = "reimport_object_actions" if imported else "object_actions"
    companions = {name for c in spec["clips"] for name in c.get(object_cfg, {})}
    saved = {}
    for name in companions:
        obj = bpy.context.view_layer.objects.get(name)
        if obj is not None and obj != rig:
            ad = obj.animation_data
            saved[obj] = (ad.action, ad.action_slot, ad.use_nla) if ad else None

    def restore_companions():
        for obj, entry in saved.items():
            if entry is None:
                obj.animation_data_clear()
            else:
                ad = obj.animation_data
                ad.action, ad.action_slot, ad.use_nla = entry

    def import_start(c, action):
        take_lo = take_ranges[c.get("action_name", c["name"])][0]
        return float(action.frame_range[0]) + (c["frame_start"] - take_lo) * fps / source_fps

    for clip in spec["clips"]:
        name = clip["name"]
        action_name = clip.get("action_name", name)
        act = actions.get(action_name) if actions is not None else _resolve_action(action_name, rig.name)
        if act is None:
            continue
        selected[name] = act
        _bind_action_safe(rig, act)
        keys = action_keys(rig, act)
        for obj_name, act_name in clip.get(object_cfg, {}).items():
            obj, other = bpy.context.view_layer.objects.get(obj_name), _resolve_action(act_name, obj_name)
            if obj is not None and other is not None and obj != rig:
                _bind_action_safe(obj, other)
                keys.extend(action_keys(obj, other))
        lo = clip["frame_start"]
        if imported:
            keys = [lo + (f - import_start(clip, act)) * source_fps / fps for f in keys]
        for track in clip.get("object_tracks", {}).values():
            refs[name].update(lo + row["time_s"] * source_fps for row in track)
        refs[name].update((seeds or {}).get(name, []))
        potential_frames[name] = sample_schedule(
            clip, source_fps, clip.get("sample_rate_hz", spec.get("sample_rate_hz", source_fps)), keys, refs[name]
        )
    for name, frames in potential_frames.items():
        c = table[name]
        pm = c.get("prefix_match")
        if pm and pm["primary_clip"] in selected:
            primary = pm["primary_clip"]
            offset = table[primary]["frame_start"] - c["frame_start"]
            refs[primary].update(f + offset for f in frames if f <= pm["interrupt_frame"])
    samples = {}
    try:
        for name, act in selected.items():
            restore_companions()
            samples[name] = _sample_clip_state(
                rig, act, table[name], defs, profile, spec, stage, refs[name], source_fps,
                import_start(table[name], act) if imported else None, companions,
            )
    finally:
        restore_companions()
    root_bones = [b.name for b in rig.data.bones if b.parent is None]
    report = _evaluate_sampled_motion(
        stage=stage, spec=spec, samples_by_clip=samples, bind_segments=_bind_segment_lengths(rig, spec.get("segments")),
        contact_defs=defs, root_bone_default=root_bones[0] if len(root_bones) == 1 else None,
        strict_warnings=strict_warnings,
    )
    return report, samples


def _bind_segment_lengths(rig_obj, spec_segments: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    data_bones = rig_obj.data.bones
    segments: list[dict[str, Any]] = []
    if spec_segments:
        for seg in spec_segments:
            if seg.get("start_bone") and seg.get("end_bone"):
                sb = data_bones.get(seg["start_bone"])
                eb = data_bones.get(seg["end_bone"])
                bind_len = vec3_dist(tuple(sb.head_local), tuple(eb.head_local)) if sb and eb else None
                segments.append({
                    "id": seg["id"],
                    "start_bone": seg["start_bone"],
                    "end_bone": seg["end_bone"],
                    "mode": "pair",
                    "bind_len": bind_len,
                    "max_length_err_mm": seg.get("max_length_err_mm"),
                })
            elif seg.get("bone"):
                b = data_bones.get(seg["bone"])
                bind_len = vec3_dist(tuple(b.head_local), tuple(b.tail_local)) if b else None
                segments.append({
                    "id": seg["id"],
                    "bone": seg["bone"],
                    "mode": "bone",
                    "bind_len": bind_len,
                    "max_length_err_mm": seg.get("max_length_err_mm"),
                })
        return segments

    for b in data_bones:
        bind_len = vec3_dist(tuple(b.head_local), tuple(b.tail_local))
        if bind_len > 1e-4:
            segments.append({
                "id": b.name,
                "bone": b.name,
                "mode": "bone",
                "bind_len": bind_len,
                "max_length_err_mm": None,
            })
    return segments


# ---------------------------------------------------------------------------
# Pure Python evaluation of sampled clips
# ---------------------------------------------------------------------------

def _blocking(rows):
    return [r for r in rows if r.get("required", True)]


def _first_issue(failures, unverified, warnings=()):
    return min(
        [*failures, *_blocking(unverified), *warnings],
        key=lambda row: (row.get("time_s") is not None, row.get("time_s") or 0.0),
        default=None,
    )


def surface_checks(interval, pair):
    """Measurement, tolerance, finding code, units and minimum/maximum direction."""
    thresholds = interval.get("tolerances", {})
    rules = [
        ("gap_mm", "max_gap_mm", "surface_gap", "mm", False),
        ("gap_mm", "min_clearance_mm", "surface_clearance", "mm", True),
        ("penetration_mm", "max_penetration_mm", "surface_penetration", "mm", False),
        ("drift_mm", "max_drift_mm", "surface_drift", "mm", False),
        ("twist_deg", "max_twist_deg", "surface_twist", "deg", False),
        ("crossing_count", "max_crossings", "surface_crossing", "count", False),
    ]
    return [r for r in rules if r[1] in thresholds and
            not (r[0] == "penetration_mm" and pair.get("penetration") == "none")]


def _surface_reports(stage, clip, frames, data, pairs=None):
    pairs = pairs or {}
    intervals, pair_reports = {}, {}
    failures, unverified, diagnostics = [], [], []
    for idx, interval in enumerate(clip.get("surface_intervals", [])):
        name, pair = interval["id"], interval["pair"]
        required = interval.get("required", True)
        role = interval["role"]
        lo, hi = interval["frame_start"], interval["frame_end"]
        thresholds = interval.get("tolerances", {})
        buffer = interval.get("buffer_ticks", 0) or 0
        eff_lo, eff_hi = interval_window(clip, interval)
        checks = surface_checks(interval, pairs.get(pair, {}))
        scheduled = [f for f in frames if eff_lo <= f <= eff_hi]
        worst, issues = {}, {}
        covered = {key: 0 for key, *_ in checks}

        def record(f, code, measured=None, threshold=None, units=None, message=""):
            return {
                **_failure_record(stage=stage, clip=clip["name"], phase=interval["phase"], frame=f,
                                  time_s=data[f]["time_s"] if f in data else None,
                                  target=pair, check="surface_contact", code=code, measured=measured,
                                  threshold=threshold, units=units, message=message),
                "pair": pair, "interval": name, "role": role, "required": required,
                "item": pairs.get(pair, {}).get("item"), "side": pairs.get(pair, {}).get("side"),
            }

        if checks and not (eff_lo in scheduled and eff_hi in scheduled):
            issues["surface_interval_uncovered"] = record(
                None, "surface_interval_uncovered", len(scheduled), None, "samples",
                "Required surface interval endpoints were not sampled.")
        for f in scheduled if checks else []:
            row = data[f].get("surfaces", {}).get(idx, {})
            for issue in row.get("issues", []):
                code = issue["code"]
                issues.setdefault(code, record(f, code, message=issue["message"]))
            for key, threshold_key, code, units, minimum in checks:
                if not lo <= f <= hi and (key in ("drift_mm", "twist_deg")
                                          or (key == "gap_mm" and role in LOADED)):
                    continue  # Buffer: penetration/crossing/clearance always gate.
                value = row.get("metrics", {}).get(key)
                if value is None or not math.isfinite(value):
                    if not row.get("issues"):
                        issue_code = "surface_measurement_unavailable"
                        issues.setdefault(issue_code, record(f, issue_code, message=f"No usable {key} measurement."))
                    continue
                covered[key] += 1
                threshold = thresholds[threshold_key]
                excess = (threshold - value) if minimum else (value - threshold)
                if key not in worst or excess > worst[key]["excess"]:
                    worst[key] = {
                        **record(f, code, value, threshold, units, f"{key}: {value:.4f} {units} vs {threshold:g} {units}."),
                        "excess": excess, "violated": excess > (1e-4 if units == "mm" else 1e-5),
                    }
        coverage = {"scheduled": len(scheduled), "measured": covered,
                    "declared_samples": sum(lo <= f <= hi for f in scheduled),
                    "boundaries_sampled": eff_lo in scheduled and eff_hi in scheduled,
                    "frame_range": [eff_lo, eff_hi], "declared_frame_range": [lo, hi],
                    "buffer_ticks": buffer,
                    "buffer_clamped": bool(buffer) and (eff_lo > lo - buffer or eff_hi < hi + buffer)}
        breached = [r for r in worst.values() if r["violated"]]
        for row in [*worst.values(), *issues.values()]:
            row["coverage"] = coverage
        status = ("fail" if breached else "unverified" if issues else "pass") if checks else "exempt"
        report = {"status": status, "required": required, "pair": pair, "phase": interval["phase"],
                  "side": (pairs.get(pair) or {}).get("side"), "item": (pairs.get(pair) or {}).get("item"),
                  "role": role, "buffer_ticks": buffer,
                  "rigid_sleeve": bool(interval.get("rigid_sleeve", False)),
                  "coverage": coverage, "worst": worst, "unverified": list(issues.values())}
        intervals[name] = report
        summary = pair_reports.setdefault(pair, {"status": "exempt", "passed": True, "intervals": [], "worst": {}})
        summary["intervals"].append(name)
        if required and status in ("fail", "unverified"):
            summary["passed"] = False
        ranks = {"exempt": 0, "pass": 1, "unverified": 2, "fail": 3}
        if ranks[status] > ranks[summary["status"]]:
            summary["status"] = status
        for check, row in worst.items():
            old = summary["worst"].get(row["code"])
            if old is None or row["excess"] > old["excess"]:
                summary["worst"][row["code"]] = row
        if required:
            failures.extend(breached)
        else:
            diagnostics.extend(breached)
        unverified.extend(issues.values())
    transfers = [
        {**t, "status": "pass" if all(intervals[t[k]]["status"] == "pass" for k in ("from", "to")) else
         "fail" if any(intervals[t[k]]["status"] == "fail" for k in ("from", "to")) else "unverified"}
        for t in clip.get("transfers", [])
    ]
    return intervals, pair_reports, transfers, failures, unverified, diagnostics


def _shot_continuity(stage, clip, frames, data, bones, samples, tol, failures, unverified):
    metrics = {}
    name, first, last = clip["name"], frames[0], frames[-1]

    def missing(target, message, f=None):
        unverified.append(_failure_record(stage=stage, clip=name, phase=clip.get("phase"),
            frame=f, time_s=data[f]["time_s"] if f in data else None, target=target,
            check="one_shot_continuity", code="continuity_reference_unverified",
            measured=None, threshold=None, units=None, message=message))

    def frame_data(clip_name, f):
        fd = samples.get(clip_name, {}).get("frame_data", {})
        if f in fd:
            return fd[f]
        return next((row for k, row in fd.items() if abs(k - f) <= FRAME_EPS), None)

    def compare(a, b, threshold, code, target, f):
        if a is None or b is None:
            missing(target, f"Required comparison {target} is missing a sampled endpoint.", f)
            return None
        missing_bones = [bn for bn in bones if bn not in a["local_quats"] or bn not in b["local_quats"]]
        if missing_bones:
            missing(target, f"Required comparison {target} has missing channels: {', '.join(missing_bones)}.", f)
            return None
        maximum = 0.0
        for bn in bones:
            err = quat_angle_deg_xyzw(a["local_quats"][bn], b["local_quats"][bn])
            maximum = max(maximum, err)
            if err > threshold:
                failures.append(_failure_record(stage=stage, clip=name, phase=clip.get("phase"),
                    frame=f, time_s=data[f]["time_s"], target=bn,
                    check="one_shot_continuity", code=code, measured=err, threshold=threshold,
                    units="deg", message=f"{bn!r} differs from {target} by {err:.3f} deg."))
        return maximum

    for key, f in (("entry", first), ("exit", last)):
        ref = clip.get(f"{key}_ref")
        if ref:
            target = f"{key}_ref:{ref['clip']}@{ref['frame']}"
            peak = compare(data[f], frame_data(ref["clip"], ref["frame"]),
                           ref.get("max_pose_deg", tol[f"max_{key}_pose_deg"]),
                           f"{key}_pose_mismatch", target, f)
            metrics[f"max_{key}_pose_deg"] = peak
    pm = clip.get("prefix_match")
    if pm:
        primary, interrupt = pm["primary_clip"], pm["interrupt_frame"]
        primary_frames = samples.get(primary, {}).get("frames")
        overlap = [f for f in frames if f <= interrupt]
        if not primary_frames or interrupt not in data or len(overlap) < 2:
            missing(f"prefix_match:{primary}", "Required prefix comparison has no positive sampled overlap at the interrupt.")
        else:
            peaks = []
            for f in overlap:
                other_f = primary_frames[0] + f - first
                peak = compare(data[f], frame_data(primary, other_f),
                               pm.get("max_prefix_pose_deg", tol["max_prefix_pose_deg"]),
                               "prefix_match_mismatch", f"prefix_match:{primary}@{other_f}", f)
                if peak is None:
                    break
                peaks.append(peak)
            metrics["max_prefix_pose_deg"] = max(peaks, default=None)
        handoff = pm.get("handoff_clip", name)
        handoff_frame = pm.get("handoff_frame", interrupt + 1)
        peak = compare(data.get(interrupt), frame_data(handoff, handoff_frame),
                       pm.get("max_handoff_pose_deg", tol["max_handoff_pose_deg"]),
                       "handoff_continuity", f"handoff:{handoff}@{handoff_frame}", interrupt)
        metrics["max_handoff_pose_deg"] = peak
    return metrics


def resolve_finger_rotation_caps(clip_spec, profile, requested_joints=None):
    """Resolve the expected checks from declarations, not successful pose samples."""
    profile = profile or {}
    joints = profile.get("joints", {})
    chains = {j: chain for chain in profile.get("finger_chains", {}).values() for j in chain["joints"].values()}
    overrides = clip_spec.get("finger_rotation_limits", {})
    default = clip_spec.get("max_finger_rotation_per_tick_deg")
    selected = set(requested_joints or joints)
    if chains.keys() - selected:
        raise ValueError(f"Missing finger chain joints: {', '.join(sorted(chains.keys() - selected))}")
    missing = overrides.keys() - (selected & joints.keys())
    if missing:
        raise ValueError(f"Unknown or unselected finger joints: {', '.join(sorted(missing))}")
    result = {}
    has_profile_cap = False
    for name, joint in joints.items():
        chain = chains.get(name, {})
        base = joint.get("max_rotation_per_tick_deg", chain.get("max_rotation_per_tick_deg"))
        if base is None and name not in overrides:
            continue
        if name not in selected:
            raise ValueError(f"Required capped joint {name!r} was not selected")
        has_profile_cap |= base is not None
        tick_rate = joint.get("tick_rate_hz", chain.get("tick_rate_hz", profile.get("evaluation_rules", {}).get("finger_tick_rate_hz")))
        result[name] = {"max_deg_per_tick": overrides.get(name, default if default is not None else base),
                        "tick_rate_hz": tick_rate}
    if default is not None and not has_profile_cap:
        raise ValueError("A clip-wide finger limit needs at least one profile-capped joint")
    return result


def _finger_continuity(stage, clip, sample, failures, unverified):
    frames, data = sample["frames"], sample["frame_data"]
    caps = sample.get("finger_caps")
    if caps is None:
        # Pure evaluation callers can supply sampled joint entries without a profile.
        entries = {name: entry for f in frames for name, entry in
                   (data[f].get("joint_eval") or {}).get("joints", {}).items()
                   if "max_rotation_per_tick_deg" in entry}
        for name in clip.get("finger_rotation_limits", {}):
            entries.setdefault(name, {})
        caps = resolve_finger_rotation_caps(clip, {"joints": entries})
    if not caps:
        return None
    joints = {}
    for name, limit in caps.items():
        cap = limit["max_deg_per_tick"]
        hz = limit["tick_rate_hz"] or sample.get("source_fps") or sample["sample_rate_hz"]
        quats = {f: ((data[f].get("joint_eval") or {}).get("joints", {}).get(name) or {}).get("delta_q_xyzw")
                 for f in frames}
        pairs, peak, worst = 0, None, None
        for prev, cur in zip(frames, frames[1:]):
            ticks = (data[cur]["time_s"] - data[prev]["time_s"]) * hz
            if ticks <= 0 or quats[prev] is None or quats[cur] is None:
                continue
            speed = quat_angle_deg_xyzw(quats[prev], quats[cur]) / ticks
            pairs += 1
            if peak is None or speed > peak:
                peak, worst = speed, cur
            if speed > cap + 1e-4:
                failures.append(_failure_record(
                    stage=stage, clip=clip["name"], phase=clip.get("phase"), frame=cur, time_s=data[cur]["time_s"],
                    target=name, check="finger_continuity", code="finger_rotation_per_tick_exceeded",
                    measured=speed, threshold=cap, units="deg/tick",
                    message=f"Joint {name!r} rotated {speed:.2f} deg/tick > {cap:g} deg/tick."))
        expected = max(1, len(frames) - 1)
        if pairs != expected:
            missing = next((f for f in frames if quats[f] is None), frames[0])
            unverified.append(_failure_record(
                stage=stage, clip=clip["name"], phase=clip.get("phase"), frame=missing, time_s=data[missing]["time_s"],
                target=name, check="finger_continuity", code="finger_check_incomplete", measured=pairs,
                threshold=expected, units="pairs", message=f"Joint {name!r}: measured {pairs} of {expected} required pairs."))
        joints[name] = {"pairs_checked": pairs, "expected_pairs": expected,
                        "frames_covered": sum(q is not None for q in quats.values()), "expected_frames": len(frames),
                        "max_deg_per_tick": peak, "worst_frame": worst, "threshold": cap, "tick_rate_hz": hz}
    worst = max(joints, key=lambda j: joints[j]["max_deg_per_tick"] if joints[j]["pairs_checked"] else -1)
    return {"joints": joints, "pairs_checked": sum(j["pairs_checked"] for j in joints.values()),
            "max_deg_per_tick": joints[worst]["max_deg_per_tick"],
            "worst_joint": worst if joints[worst]["pairs_checked"] else None, "worst_frame": joints[worst]["worst_frame"]}


def _evaluate_sampled_motion(
    *,
    stage: str,
    spec: dict[str, Any],
    samples_by_clip: dict[str, dict[str, Any]],
    bind_segments: list[dict[str, Any]],
    contact_defs: dict[str, dict[str, Any]],
    root_bone_default: str | None,
    strict_warnings: bool = False,
) -> dict[str, Any]:
    failures: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    unverified: list[dict[str, Any]] = []
    intended_events: list[dict[str, Any]] = []
    diagnostics: list[dict[str, Any]] = []
    clip_reports: dict[str, dict[str, Any]] = {}

    global_impacts = list(spec.get("intended_impacts") or [])
    global_surface_z = float(spec.get("surface_z", 0.0))

    for clip_spec in spec["clips"]:
        cname = clip_spec["name"]
        sample = samples_by_clip.get(cname, {})
        if not sample.get("frames"):
            code = sample.get("error", "missing_action")
            unverified.append(_failure_record(
                stage=stage,
                clip=cname,
                phase=clip_spec.get("phase"),
                frame=None,
                time_s=None,
                target=clip_spec.get("action_name", cname),
                check="action_presence",
                code=code,
                measured=0,
                threshold=1,
                units="count",
                message=sample.get("message", f"Expected action '{clip_spec.get('action_name', cname)}' for clip '{cname}' not found."),
            ))
            clip_reports[cname] = {"passed": False, "status": "unverified", "error": code, "frames_evaluated": 0,
                                   "first_failure": unverified[-1]}
            continue

        frames = sample["frames"]
        fdata = sample["frame_data"]
        rate = sample["sample_rate_hz"]
        f0 = frames[0]
        phase = clip_spec.get("phase")
        tol = _merged_tolerances(spec, clip_spec)
        surface_z = float(clip_spec.get("surface_z", global_surface_z))
        impacts = global_impacts + list(clip_spec.get("intended_impacts") or [])
        clip_fail_start = len(failures)
        clip_warn_start = len(warnings)
        clip_unverified_start = len(unverified)
        seen_unverified: set[tuple[str, str]] = set()
        pair_index = {p["id"]: p for p in spec.get("surface_pairs", [])}
        intervals, pairs, transfers, bad, unknown, optional = _surface_reports(stage, clip_spec, frames, fdata, pair_index)
        failures.extend(bad)
        unverified.extend(unknown)
        diagnostics.extend(optional)

        # 1. Support Contacts (slip, float, penetration)
        contact_metrics: dict[str, dict[str, float]] = {}
        for c_cfg in clip_spec.get("contacts") or []:
            cid = c_cfg["contact_id"]
            cdef = contact_defs.get(cid)
            if cdef is None:
                failures.append(_failure_record(
                    stage=stage, clip=cname, phase=phase, frame=f0, time_s=0.0,
                    target=cid, check="support_contact", code="undefined_contact",
                    measured=None, threshold=None, units=None,
                    message=f"Contact '{cid}' referenced by clip '{cname}' is not defined in spec.contacts.",
                ))
                continue
            c_phase = c_cfg.get("phase", phase)
            c_surface_z = float(c_cfg.get("surface_z", surface_z))
            allow_pivot = bool(c_cfg.get("allow_pivot", cdef.get("allow_pivot", False)))
            pivot_bone = c_cfg.get("pivot_point_bone", cdef.get("pivot_point_bone"))
            allow_roll_z_mm = float(c_cfg.get("allow_roll_z_mm", cdef.get("allow_roll_z_mm", tol["allow_roll_z_mm"])))
            max_slip = float(c_cfg.get("max_slip_mm", tol["max_slip_mm"]))
            max_float = float(c_cfg.get("max_float_mm", tol["max_float_mm"]))
            max_pen = float(c_cfg.get("max_penetration_mm", tol["max_penetration_mm"]))

            peak_slip = 0.0
            peak_float = 0.0
            peak_pen = 0.0
            measured_samples = 0
            for span in c_cfg.get("loaded_intervals") or []:
                lo, hi = span
                loaded_frames = [f for f in frames if lo <= f <= hi]
                key = f"__pivot_bone__:{pivot_bone}" if allow_pivot and pivot_bone else cid
                missing_frames = [f for f in loaded_frames if cid not in fdata[f]["contacts"] or key not in fdata[f]["contacts"]]
                if lo not in loaded_frames or hi not in loaded_frames or missing_frames:
                    missing = missing_frames[0] if missing_frames else None
                    unverified.append({
                        **_failure_record(stage=stage, clip=cname, phase=c_phase, frame=missing,
                            time_s=fdata[missing]["time_s"] if missing is not None else None,
                            target=cid, check="support_contact", code="contact_interval_unverified",
                            measured=len(loaded_frames) - len(missing_frames), threshold=None, units="samples",
                            message=f"Missing boundary, contact or pivot evidence in required window [{lo}, {hi}]."),
                        "required": c_cfg.get("required", True),
                    })
                    continue
                anchor_f = loaded_frames[0]
                anchor_pt = fdata[anchor_f]["contacts"][key]
                findings = failures if c_cfg.get("required", True) else diagnostics

                for f in loaded_frames:
                    measured_samples += 1
                    pos = fdata[f]["contacts"][cid]
                    t_s = fdata[f]["time_s"]
                    pcur = fdata[f]["contacts"][key]
                    slip_mm = math.hypot(pcur[0] - anchor_pt[0], pcur[1] - anchor_pt[1]) * 1000.0

                    height_mm = (pos[2] - c_surface_z) * 1000.0
                    float_mm = max(0.0, height_mm)
                    pen_mm = max(0.0, -height_mm)
                    peak_slip = max(peak_slip, slip_mm)
                    peak_float = max(peak_float, float_mm)
                    peak_pen = max(peak_pen, pen_mm)

                    if slip_mm > max_slip:
                        findings.append(_failure_record(
                            stage=stage, clip=cname, phase=c_phase, frame=f, time_s=t_s,
                            target=cid, check="support_slip", code="contact_slip",
                            measured=slip_mm, threshold=max_slip, units="mm",
                            message=f"Contact '{cid}' slipped {slip_mm:.2f} mm > {max_slip:.2f} mm (anchor frame {anchor_f}).",
                        ))
                    if float_mm > max_float + allow_roll_z_mm:
                        findings.append(_failure_record(
                            stage=stage, clip=cname, phase=c_phase, frame=f, time_s=t_s,
                            target=cid, check="support_float", code="contact_float",
                            measured=float_mm, threshold=max_float + allow_roll_z_mm, units="mm",
                            message=f"Contact '{cid}' floated {float_mm:.2f} mm > {max_float + allow_roll_z_mm:.2f} mm.",
                        ))
                    if pen_mm > max_pen:
                        findings.append(_failure_record(
                            stage=stage, clip=cname, phase=c_phase, frame=f, time_s=t_s,
                            target=cid, check="support_penetration", code="contact_penetration",
                            measured=pen_mm, threshold=max_pen, units="mm",
                            message=f"Contact '{cid}' penetrated {pen_mm:.2f} mm > {max_pen:.2f} mm.",
                        ))
            contact_metrics[cid] = {
                "max_slip_mm": round(peak_slip, 4) if measured_samples else None,
                "max_float_mm": round(peak_float, 4) if measured_samples else None,
                "max_penetration_mm": round(peak_pen, 4) if measured_samples else None,
                "samples_measured": measured_samples,
            }

        # 2a. Segment length drift
        max_len_err_overall = 0.0
        for seg in (s for s in bind_segments if s["bind_len"] is None):
            unverified.append(_failure_record(stage=stage, clip=cname, phase=phase, frame=None, time_s=None,
                target=seg["id"], check="segment_length", code="missing_segment_bone",
                measured=None, threshold=None, units=None, message="A required segment bone is missing."))
        checked_segments = [s for s in bind_segments if s["bind_len"] is not None]
        for f in frames:
            t_s = fdata[f]["time_s"]
            heads = fdata[f].get("local_heads", fdata[f]["heads"])
            tails = fdata[f].get("local_tails", fdata[f]["tails"])
            for seg in checked_segments:
                if seg["mode"] == "pair":
                    cur_len = vec3_dist(heads[seg["start_bone"]], heads[seg["end_bone"]])
                else:
                    cur_len = vec3_dist(heads[seg["bone"]], tails[seg["bone"]])
                err_mm = abs(cur_len - seg["bind_len"]) * 1000.0
                max_len_err_overall = max(max_len_err_overall, err_mm)
                thresh = float(seg["max_length_err_mm"]) if seg["max_length_err_mm"] is not None else tol["max_segment_length_err_mm"]
                if err_mm > thresh:
                    failures.append(_failure_record(
                        stage=stage, clip=cname, phase=phase, frame=f, time_s=t_s,
                        target=seg["id"], check="segment_length", code="segment_length_drift",
                        measured=err_mm, threshold=thresh, units="mm",
                        message=f"Segment '{seg['id']}' length drifted {err_mm:.3f} mm > {thresh:.3f} mm.",
                    ))

        # 2b. Signed anatomical joint angles
        for f in frames:
            t_s = fdata[f]["time_s"]
            je = fdata[f].get("joint_eval")
            if not je:
                continue
            for item in je["failures"]:
                failures.append(_failure_record(
                    stage=stage, clip=cname, phase=phase, frame=f, time_s=t_s,
                    target=item["joint"], check="joint_angle", code=item["code"],
                    measured=item["measured"], threshold=item["threshold"], units=item["units"],
                    message=item["message"],
                ))
            for item in je["warnings"]:
                warnings.append(_failure_record(
                    stage=stage, clip=cname, phase=phase, frame=f, time_s=t_s,
                    target=item["joint"], check="joint_angle", code=item["code"],
                    measured=item["measured"], threshold=item["threshold"], units=item["units"],
                    message=item["message"],
                ))
            for item in je["unverified"]:
                key = (item["joint"], item["code"])
                if key not in seen_unverified:
                    seen_unverified.add(key)
                    unverified.append({**_failure_record(
                        stage=stage, clip=cname, phase=phase, frame=f, time_s=t_s,
                        target=item["joint"], check="joint_angle", code=item["code"],
                        measured=item["measured"], threshold=item["threshold"], units=item["units"],
                        message=item["message"],
                    ), "required": item.get("required", True)})

        finger_report = _finger_continuity(stage, clip_spec, sample, failures, unverified)

        # 2c. Velocity and vector step changes on the actual elapsed clock
        motion_bones = clip_spec.get("motion_bones") or list(fdata[f0]["local_quats"].keys())
        linear_bones = clip_spec.get("linear_motion_bones") or motion_bones
        explicit_bones = set(motion_bones) | set(linear_bones)
        missing_bones = sorted(explicit_bones - fdata[f0]["local_quats"].keys())
        if missing_bones:
            unverified.append(_failure_record(stage=stage, clip=cname, phase=phase, frame=f0, time_s=0.0,
                target=", ".join(missing_bones), check="motion_channels", code="missing_motion_bone",
                measured=len(missing_bones), threshold=0, units="count", message="Required motion bones are absent."))
        prev_omega: dict[str, Vec3] = {}
        prev_linear: dict[str, Vec3] = {}
        peak_omega = 0.0
        peak_accel_step = 0.0
        peak_linear = peak_linear_step = 0.0
        for idx in range(1, len(frames)):
            fp, fc = frames[idx - 1], frames[idx]
            t_s = fdata[fc]["time_s"]
            dt = t_s - fdata[fp]["time_s"]
            for bn in motion_bones:
                qp = fdata[fp]["local_quats"].get(bn)
                qc = fdata[fc]["local_quats"].get(bn)
                if qp is None or qc is None:
                    continue
                omega_vec = _angular_vel_vec(qp, qc, dt)
                omega = vec3_norm(omega_vec)
                previous = prev_omega.get(bn)
                delta_w = vec3_dist(omega_vec, previous) if previous is not None else 0.0
                prev_omega[bn] = omega_vec
                peak_omega = max(peak_omega, omega)
                peak_accel_step = max(peak_accel_step, delta_w)
                impact_win = _is_intended_impact(impacts, cname, fc, bn)
                if impact_win is not None:
                    if omega > tol["max_angular_velocity_deg_s"] or delta_w > tol["max_angular_accel_step_deg_s"]:
                        intended_events.append({
                            "stage": stage, "clip": cname, "frame": fc, "time_s": round(t_s, 6),
                            "bone": bn, "omega_deg_s": round(omega, 3),
                            "reason": impact_win.get("reason", "intended_impact"),
                        })
                    continue
                if omega > tol["max_angular_velocity_deg_s"]:
                    failures.append(_failure_record(
                        stage=stage, clip=cname, phase=phase, frame=fc, time_s=t_s,
                        target=bn, check="joint_snap", code="angular_velocity_exceeded",
                        measured=omega, threshold=tol["max_angular_velocity_deg_s"], units="deg/s",
                        message=f"Bone '{bn}' angular velocity {omega:.2f} deg/s > {tol['max_angular_velocity_deg_s']:.2f} deg/s.",
                    ))
                if delta_w > tol["max_angular_accel_step_deg_s"]:
                    failures.append(_failure_record(
                        stage=stage, clip=cname, phase=phase, frame=fc, time_s=t_s,
                        target=bn, check="joint_snap", code="angular_velocity_step",
                        measured=delta_w, threshold=tol["max_angular_accel_step_deg_s"], units="deg/s",
                        message=f"Bone '{bn}' changes angular velocity by {delta_w:.2f} deg/s.",
                    ))
            for bn in linear_bones:
                a, b = fdata[fp]["heads"].get(bn), fdata[fc]["heads"].get(bn)
                if a is None or b is None:
                    continue
                v = tuple((end - start) / dt for start, end in zip(a, b))
                speed = vec3_norm(v)
                dv = vec3_dist(v, prev_linear[bn]) if bn in prev_linear else 0.0
                prev_linear[bn] = v
                peak_linear, peak_linear_step = max(peak_linear, speed), max(peak_linear_step, dv)
                for key, code, value, out in (
                    ("max_linear_velocity_m_s", "linear_velocity_exceeded", speed, failures),
                    ("max_linear_velocity_step_m_s", "linear_velocity_step", dv, failures),
                    ("review_linear_velocity_m_s", "review_abrupt_linear_motion", speed, warnings),
                ):
                    bound = tol.get(key)
                    if bound is None or value <= bound:
                        continue
                    impact = _is_intended_impact(impacts, cname, fc, bn)
                    if impact:
                        intended_events.append({"stage": stage, "clip": cname, "frame": fc, "time_s": round(t_s, 6),
                            "bone": bn, "velocity_m_s": round(value, 6), "reason": impact.get("reason", "intended_impact")})
                        continue
                    out.append(_failure_record(stage=stage, clip=cname, phase=phase, frame=fc, time_s=t_s,
                        target=bn, check="linear_motion", code=code, measured=value, threshold=bound, units="m/s",
                        message=f"Bone {bn!r} linear motion exceeds its calibrated {key}."))
        if clip_spec.get("require_non_frozen"):
            initial = fdata[f0]
            displacement = max((vec3_dist(p, initial["heads"][bn]) for f in frames for bn, p in fdata[f]["heads"].items()
                                if bn in motion_bones), default=0.0) * 1000.0
            rotation = max((quat_angle_deg_xyzw(q, initial["local_quats"][bn])
                            for f in frames for bn, q in fdata[f]["local_quats"].items() if bn in motion_bones), default=0.0)
            if displacement <= tol["min_non_frozen_motion_mm"] and rotation <= tol["min_non_frozen_angle_deg"]:
                failures.append(_failure_record(stage=stage, clip=cname, phase=phase, frame=f0, time_s=0.0,
                    target=sample.get("action_name", cname), check="motion_activity", code="frozen_action",
                    measured=displacement, threshold=tol["min_non_frozen_motion_mm"], units="mm",
                    message=f"Action is stationary within both motion bounds ({displacement:.3f} mm, {rotation:.3f} deg)."))

        # 3. Continuity (loop or one_shot)
        continuity_metrics: dict[str, Any] = {"type": clip_spec["type"]}
        root_bone = clip_spec.get("root_bone") or root_bone_default
        if clip_spec["type"] == "loop" and len(frames) >= 2:
            f_end = frames[-1]
            t_end = fdata[f_end]["time_s"]
            total_dt = t_end - fdata[f0]["time_s"]
            if root_bone and root_bone in fdata[f0]["heads"]:
                r_pts = [fdata[f]["heads"][root_bone] for f in frames]
                d_times = [fdata[b]["time_s"] - fdata[a]["time_s"] for a, b in zip(frames, frames[1:])]
                if clip_spec.get("travel_m") is not None:
                    exp_travel = tuple(float(v) for v in clip_spec["travel_m"])
                elif clip_spec.get("infer_root_travel", True):
                    med_step = _median_step_vec3(r_pts, d_times)
                    exp_travel = tuple(v * total_dt for v in med_step)
                else:
                    exp_travel = (0.0, 0.0, 0.0)

                raw_dp = vec3_sub(fdata[f_end]["heads"][root_bone], fdata[f0]["heads"][root_bone])
                root_pos_err_mm = vec3_norm(vec3_sub(raw_dp, exp_travel)) * 1000.0
                continuity_metrics["expected_travel_m"] = [round(v, 5) for v in exp_travel]
                continuity_metrics["root_wrap_pos_err_mm"] = round(root_pos_err_mm, 4)
                if root_pos_err_mm > tol["max_wrap_contact_mm"]:
                    failures.append(_failure_record(
                        stage=stage, clip=cname, phase=phase, frame=f_end, time_s=t_end,
                        target=root_bone, check="loop_continuity", code="loop_wrap_root_position",
                        measured=root_pos_err_mm, threshold=tol["max_wrap_contact_mm"], units="mm",
                        message=f"Loop wrap root position error {root_pos_err_mm:.2f} mm > {tol['max_wrap_contact_mm']:.2f} mm.",
                    ))
            else:
                exp_travel = (0.0, 0.0, 0.0)
                unverified.append(_failure_record(stage=stage, clip=cname, phase=phase, frame=f0, time_s=0.0,
                    target=root_bone or "<root>", check="loop_continuity", code="loop_root_unverified",
                    measured=None, threshold=None, units=None, message="Loop root bone is absent or ambiguous."))

            def loop_q(f, bone):
                row = fdata[f]
                return (row.get("world_quats", {}).get(bone) if bone == root_bone else None) or row["local_quats"].get(bone)

            turn_deg = clip_spec.get("turn_deg")
            if turn_deg is None and clip_spec.get("infer_root_turn") and loop_q(f0, root_bone) and loop_q(f_end, root_bone):
                delta = quat_mul_xyzw(loop_q(f_end, root_bone), quat_conjugate_xyzw(loop_q(f0, root_bone)))
                if math.hypot(delta[2], delta[3]) < 1e-6:
                    unverified.append(_failure_record(stage=stage, clip=cname, phase=phase, frame=f_end, time_s=t_end,
                        target=root_bone, check="loop_continuity", code="loop_turn_unverified",
                        measured=None, threshold=None, units=None, message="World-Z twist is undefined for this root swing."))
                else:
                    turn_deg = (math.degrees(2 * math.atan2(delta[2], delta[3])) + 180) % 360 - 180
            turn_deg = turn_deg or 0.0
            yaw_remove_q = quat_from_axis_angle_xyzw((0.0, 0.0, 1.0), -turn_deg)
            continuity_metrics["expected_turn_deg"] = round(turn_deg, 5)

            max_wrap_pose = 0.0
            worst_pose_bone = ""
            loop_bones = list(dict.fromkeys([*motion_bones, *([root_bone] if root_bone else [])]))
            for bn in loop_bones:
                q0 = loop_q(f0, bn)
                q1 = loop_q(f_end, bn)
                if q0 is None or q1 is None:
                    continue
                q1_adj = quat_mul_xyzw(yaw_remove_q, q1) if bn == root_bone else q1
                err_deg = quat_angle_deg_xyzw(q0, q1_adj)
                if err_deg > max_wrap_pose:
                    max_wrap_pose = err_deg
                    worst_pose_bone = bn
                if err_deg > tol["max_wrap_pose_deg"]:
                    failures.append(_failure_record(
                        stage=stage, clip=cname, phase=phase, frame=f_end, time_s=t_end,
                        target=bn, check="loop_continuity", code="loop_wrap_pose",
                        measured=err_deg, threshold=tol["max_wrap_pose_deg"], units="deg",
                        message=f"Loop wrap pose error on '{bn}' is {err_deg:.3f} deg > {tol['max_wrap_pose_deg']:.3f} deg.",
                    ))
            continuity_metrics["max_wrap_pose_deg"] = round(max_wrap_pose, 4)
            continuity_metrics["worst_wrap_bone"] = worst_pose_bone

            max_wrap_vel = 0.0
            max_wrap_linear = 0.0
            if len(frames) >= 3:
                dt_start = fdata[frames[1]]["time_s"] - fdata[frames[0]]["time_s"]
                dt_end = fdata[frames[-1]]["time_s"] - fdata[frames[-2]]["time_s"]
                for bn in loop_bones:
                    qa0, qa1 = loop_q(frames[0], bn), loop_q(frames[1], bn)
                    qb0, qb1 = loop_q(frames[-2], bn), loop_q(frames[-1], bn)
                    if None in (qa0, qa1, qb0, qb1):
                        continue
                    v_start = _angular_vel_vec(qa0, qa1, dt_start)
                    v_end = _angular_vel_vec(qb0, qb1, dt_end)
                    if bn == root_bone:
                        v_end = mat3_vec(quat_to_mat3(yaw_remove_q), v_end)
                    vel_err = vec3_norm(vec3_sub(v_end, v_start))
                    max_wrap_vel = max(max_wrap_vel, vel_err)
                    if vel_err > tol["max_wrap_vel_deg_s"]:
                        failures.append(_failure_record(
                            stage=stage, clip=cname, phase=phase, frame=f_end, time_s=t_end,
                            target=bn, check="loop_continuity", code="loop_wrap_velocity",
                            measured=vel_err, threshold=tol["max_wrap_vel_deg_s"], units="deg/s",
                            message=f"Loop wrap velocity seam error on '{bn}' is {vel_err:.2f} deg/s > {tol['max_wrap_vel_deg_s']:.2f} deg/s.",
                        ))
                for bn in linear_bones:
                    samples = [fdata[f]["heads"].get(bn) for f in (frames[0], frames[1], frames[-2], frames[-1])]
                    if any(p is None for p in samples):
                        continue
                    a, b, c, d = samples
                    v_start = tuple((q - p) / dt_start for p, q in zip(a, b))
                    v_end = tuple((q - p) / dt_end for p, q in zip(c, d))
                    err = vec3_dist(v_start, mat3_vec(quat_to_mat3(yaw_remove_q), v_end))
                    max_wrap_linear = max(max_wrap_linear, err)
                    limit = tol.get("max_wrap_linear_vel_m_s")
                    if limit is not None and err > limit:
                        failures.append(_failure_record(stage=stage, clip=cname, phase=phase, frame=f_end, time_s=t_end,
                            target=bn, check="loop_continuity", code="loop_wrap_linear_velocity",
                            measured=err, threshold=limit, units="m/s", message="Linear seam speed differs after removing the turn."))
            elif "max_wrap_linear_vel_m_s" in tol:
                unverified.append(_failure_record(stage=stage, clip=cname, phase=phase, frame=f_end, time_s=t_end,
                    target=root_bone or "<root>", check="loop_continuity", code="loop_velocity_coverage_unverified",
                    measured=len(frames), threshold=3, units="samples", message="Velocity seam needs an interior sample."))
            continuity_metrics["max_wrap_vel_deg_s"] = round(max_wrap_vel, 3)
            continuity_metrics["max_wrap_linear_vel_m_s"] = round(max_wrap_linear, 6)

            max_wrap_contact = 0.0
            for c_cfg in clip_spec.get("contacts") or []:
                cid = c_cfg["contact_id"]
                if cid not in fdata[f0]["contacts"] or cid not in fdata[f_end]["contacts"]:
                    continue
                p0 = fdata[f0]["contacts"][cid]
                p1 = fdata[f_end]["contacts"][cid]
                # Legacy single-point checks retain their calibrated vertical seam metric.
                dz_mm = abs((p1[2] - exp_travel[2]) - p0[2]) * 1000.0
                max_wrap_contact = max(max_wrap_contact, dz_mm)
                if dz_mm > tol["max_wrap_contact_mm"]:
                    failures.append(_failure_record(
                        stage=stage, clip=cname, phase=phase, frame=f_end, time_s=t_end,
                        target=cid, check="loop_continuity", code="loop_wrap_contact",
                        measured=dz_mm, threshold=tol["max_wrap_contact_mm"], units="mm",
                        message=f"Loop wrap contact height mismatch on '{cid}' is {dz_mm:.2f} mm > {tol['max_wrap_contact_mm']:.2f} mm.",
                    ))
            continuity_metrics["max_wrap_contact_mm"] = round(max_wrap_contact, 4)
            def required_contacts_at(f):
                return {i["pair"] for i in clip_spec.get("surface_intervals", [])
                        if i.get("required", True) and i["role"] in LOADED and i["frame_start"] <= f <= i["frame_end"]}
            for cid in sorted(required_contacts_at(f0) ^ required_contacts_at(f_end)):
                failures.append(_failure_record(stage=stage, clip=cname, phase=phase, frame=f_end, time_s=t_end,
                    target=cid, check="loop_continuity", code="loop_surface_phase_mismatch",
                    measured=None, threshold=None, units=None, message="The declared loaded surface changes across the loop seam."))

        elif clip_spec["type"] == "one_shot":
            continuity_metrics.update(_shot_continuity(
                stage, clip_spec, frames, fdata, motion_bones, samples_by_clip, tol, failures, unverified
            ))

        c_fail, c_missing, c_warn = failures[clip_fail_start:], unverified[clip_unverified_start:], warnings[clip_warn_start:]
        c_first = _first_issue(c_fail, c_missing, c_warn if strict_warnings else [])
        c_status = "fail" if c_fail or strict_warnings and c_warn else "unverified" if _blocking(c_missing) else "pass"
        clip_reports[cname] = {
            "passed": c_status == "pass",
            "status": c_status,
            "first_failure": c_first,
            "warnings_count": len(c_warn),
            "frames_evaluated": len(frames),
            "sample_rate_hz": rate,
            "source_fps": sample.get("source_fps"),
            "duration_s": round(fdata[frames[-1]]["time_s"] - fdata[f0]["time_s"], 9),
            "contacts": contact_metrics,
            "surface_intervals": intervals,
            "surface_pairs": pairs,
            "transfers": transfers,
            "max_segment_length_err_mm": round(max_len_err_overall, 4),
            "max_angular_velocity_deg_s": round(peak_omega, 3),
            "max_angular_accel_step_deg_s": round(peak_accel_step, 3),
            "max_linear_velocity_m_s": round(peak_linear, 6),
            "max_linear_velocity_step_m_s": round(peak_linear_step, 6),
            "continuity": continuity_metrics,
        }
        if finger_report:
            clip_reports[cname]["finger_continuity"] = finger_report

    status = "fail" if failures or strict_warnings and warnings else "unverified" if _blocking(unverified) else "pass"
    return {
        "stage": stage,
        "status": status,
        "passed": status == "pass",
        "first_failure": _first_issue(failures, unverified, warnings if strict_warnings else []),
        "clips": clip_reports,
        "failures": failures,
        "warnings": warnings,
        "unverified": unverified,
        "diagnostics": diagnostics,
        "intended_impact_events": intended_events,
    }


# ---------------------------------------------------------------------------
# Rigged FBX round-trip & stage-to-stage comparison
# ---------------------------------------------------------------------------

def _comparison_frames(start, end):
    return sorted({start, end, *(start + (end - start) * i / 12 for i in range(1, 12))})


def _skin_influence_check(rig, limit, stage):
    import bpy

    max_weights, failures, unverified = 0, [], []
    deform = {b.name for b in rig.data.bones if b.use_deform}
    for obj in bpy.context.view_layer.objects:
        if obj.type != "MESH":
            continue
        for modifier in obj.modifiers:
            if modifier.type != "ARMATURE" or modifier.object != rig or not modifier.show_viewport:
                continue
            if modifier.use_bone_envelopes:
                unverified.append(_failure_record(stage=stage, clip=None, phase=None, frame=None, time_s=None,
                    target=obj.name, check="skin_weights", code="skin_envelope_unverified",
                    measured=None, threshold=limit, units="influences",
                    message="Envelope influences cannot be counted as vertex-group skin weights."))
            if not modifier.use_vertex_groups:
                continue
            groups = {g.index for g in obj.vertex_groups if g.name in deform}
            mask = obj.vertex_groups.get(modifier.vertex_group) if modifier.vertex_group else None
            worst_index, worst = None, 0
            for v in obj.data.vertices:
                if mask is not None:
                    weight = next((g.weight for g in v.groups if g.group == mask.index), 0.0)
                    if (1.0 - weight if modifier.invert_vertex_group else weight) <= 1e-5:
                        continue
                count = sum(g.group in groups and g.weight > 1e-5 for g in v.groups)
                if count > worst:
                    worst_index, worst = v.index, count
            max_weights = max(max_weights, worst)
            if worst > limit:
                failures.append(_failure_record(stage=stage, clip=None, phase=None, frame=None, time_s=None,
                    target=obj.name, check="skin_weights", code="max_bone_weights_exceeded",
                    measured=worst, threshold=limit, units="influences",
                    message=f"Vertex {worst_index} has {worst} effective bone groups; limit is {limit}."))
    return max_weights, failures, unverified


def verify_rigged_fbx_actions(
    fbx_path: Path,
    expected_takes: dict[str, list[float]],
    armature_name: str | None = None,
    expected_bone_count: int | None = None,
    expected_fittings: list[str] | None = None,
    max_bone_weights: int = 4,
    ref_blend_path: Path | None = None,
    check_bones: list[str] | None = None,
    max_roundtrip_err_mm: float = 2.5,
    max_roundtrip_angle_deg: float = 0.5,
    max_rest_pos_diff_mm: float = 0.25,
    min_non_frozen_motion_mm: float = 0.5,
    min_non_frozen_angle_deg: float = 0.5,
    allow_unexpected_actions: bool = False,
    _ref_snapshot: dict[str, Any] | None = None,
    motion_spec: dict[str, Any] | None = None,
    profile: dict[str, Any] | None = None,
    strict_warnings: bool = False,
    fbx_basis: str = "file_metadata",
) -> dict[str, Any]:
    """Fresh-scene FBX reimport verifier with stage-to-stage source comparison."""
    import bpy

    ref_rest_pos: dict[str, Vec3] = {}
    ref_parents: dict[str, str] = {}
    ref_samples: dict[str, dict[float, dict[str, Any]]] = {}
    source_fps = scene_fps(bpy.context.scene)

    if _ref_snapshot is not None:
        ref_rest_pos = _ref_snapshot["rest_pos"]
        ref_parents = _ref_snapshot["parents"]
        ref_samples = _ref_snapshot["samples"]
        source_fps = _ref_snapshot.get("source_fps", source_fps)
    elif ref_blend_path is not None and ref_blend_path.is_file():
        bpy.ops.wm.open_mainfile(filepath=str(ref_blend_path), use_scripts=False)
        source_fps = scene_fps(bpy.context.scene)
        ref_rig = _find_armature(armature_name)
        if ref_rig is not None:
            ref_rest_pos = {
                b.name: (float(b.matrix_local.translation.x), float(b.matrix_local.translation.y), float(b.matrix_local.translation.z))
                for b in ref_rig.data.bones
            }
            ref_parents = {b.name: (b.parent.name if b.parent else "") for b in ref_rig.data.bones}
            bones_to_check = check_bones or list(ref_rig.pose.bones.keys())
            for tname, span in expected_takes.items():
                f0, f1 = span
                act = _resolve_action(tname, ref_rig.name)
                if act is None:
                    continue
                _bind_action_safe(ref_rig, act)
                frames = _comparison_frames(f0, f1)
                tmap: dict[float, dict[str, Any]] = {}
                for f in frames:
                    set_frame(bpy.context.scene, f)
                    bpy.context.view_layer.update()
                    mw = ref_rig.matrix_world
                    heads = {}
                    quats = {}
                    for bn in bones_to_check:
                        if bn not in ref_rig.pose.bones:
                            continue
                        pb = ref_rig.pose.bones[bn]
                        wh = mw @ pb.head
                        heads[bn] = (float(wh.x), float(wh.y), float(wh.z))
                        if pb.parent is not None:
                            rp = pb.parent.matrix.to_3x3().copy()
                            rp.normalize()
                            rc = pb.matrix.to_3x3().copy()
                            rc.normalize()
                            ql = (rp.transposed() @ rc).to_quaternion()
                        else:
                            r0 = pb.matrix.to_3x3().copy()
                            r0.normalize()
                            ql = r0.to_quaternion()
                        quats[bn] = quat_normalize_xyzw(_wxyz_to_xyzw(ql))
                    tmap[f] = {"heads": heads, "local_quats": quats}
                ref_samples[tname] = tmap

    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    # FBX key times are stored in seconds. Import with a matching scene clock.
    scene.render.fps = int(max(1, min(32767, round(source_fps))))
    scene.render.fps_base = scene.render.fps / source_fps
    min_exp_start = min((span[0] for span in expected_takes.values()), default=1)
    fbx_anim_offset = 0.0 if min_exp_start == 0 else 1.0
    import_axes = ({"use_manual_orientation": True, "axis_forward": "Y", "axis_up": "Z"}
                   if fbx_basis == "blender" else {})
    bpy.ops.import_scene.fbx(filepath=str(fbx_path), anim_offset=fbx_anim_offset, **import_axes)
    bpy.context.view_layer.update()

    armatures = [o for o in bpy.data.objects if o.type == "ARMATURE"]
    if len(armatures) != 1:
        fail = _failure_record(
            stage="fbx_roundtrip", clip=None, phase=None, frame=None, time_s=None,
            target=str(fbx_path), check="fbx_armature_count", code="armature_count_mismatch",
            measured=len(armatures), threshold=1, units="count",
            message=f"Expected 1 armature in imported FBX, found {len(armatures)}.",
        )
        return {"status": "error", "passed": False, "first_failure": fail, "failures": [fail]}

    rig = armatures[0]
    if armature_name and rig.name != armature_name:
        fail = _failure_record(stage="fbx_roundtrip", clip=None, phase=None, frame=None, time_s=None,
            target=armature_name, check="armature_presence", code="armature_name_mismatch",
            measured=rig.name, threshold=armature_name, units=None, message="Imported rig does not match its declared identity.")
        return {"status": "error", "passed": False, "first_failure": fail, "failures": [fail], "unverified": []}
    scale_ok = all(abs(float(s) - 1.0) < 1e-4 for s in rig.scale)
    fbx_bones = {b.name: b for b in rig.data.bones}
    bone_count_ok = expected_bone_count is None or len(fbx_bones) == int(expected_bone_count)

    failures: list[dict[str, Any]] = []
    unverified: list[dict[str, Any]] = []
    if not scale_ok:
        failures.append(_failure_record(
            stage="fbx_roundtrip", clip=None, phase=None, frame=None, time_s=None,
            target=rig.name, check="fbx_scale", code="non_unit_armature_scale",
            measured=max(abs(float(s) - 1.0) for s in rig.scale), threshold=1e-4, units="ratio",
            message=f"Imported armature scale {tuple(round(float(s), 5) for s in rig.scale)} is not unit (1, 1, 1).",
        ))
    if not bone_count_ok:
        failures.append(_failure_record(
            stage="fbx_roundtrip", clip=None, phase=None, frame=None, time_s=None,
            target=rig.name, check="fbx_bone_count", code="bone_count_mismatch",
            measured=len(fbx_bones), threshold=int(expected_bone_count), units="count",
            message=f"Imported bone count {len(fbx_bones)} != expected {int(expected_bone_count)}.",
        ))

    max_rest_diff_mm = 0.0
    parent_diffs: list[dict[str, str]] = []
    for bn, rp in ref_rest_pos.items():
        if bn not in fbx_bones:
            parent_diffs.append({"bone": bn, "expected": ref_parents.get(bn, ""), "actual": "<missing>"})
            continue
        fb = fbx_bones[bn]
        p_actual = fb.parent.name if fb.parent else ""
        if p_actual != ref_parents.get(bn, ""):
            parent_diffs.append({"bone": bn, "expected": ref_parents.get(bn, ""), "actual": p_actual})
        t = fb.matrix_local.translation
        d_mm = vec3_dist((float(t.x), float(t.y), float(t.z)), rp) * 1000.0
        max_rest_diff_mm = max(max_rest_diff_mm, d_mm)

    if parent_diffs:
        first_p = parent_diffs[0]
        failures.append(_failure_record(
            stage="fbx_roundtrip", clip=None, phase=None, frame=None, time_s=None,
            target=first_p["bone"], check="fbx_hierarchy", code="parent_mismatch",
            measured=first_p["actual"], threshold=first_p["expected"], units=None,
            message=f"Imported bone '{first_p['bone']}' parent '{first_p['actual']}' != source '{first_p['expected']}'.",
        ))
    if max_rest_diff_mm > max_rest_pos_diff_mm:
        failures.append(_failure_record(
            stage="fbx_roundtrip", clip=None, phase=None, frame=None, time_s=None,
            target=rig.name, check="fbx_rest_pose", code="rest_position_drift",
            measured=max_rest_diff_mm, threshold=max_rest_pos_diff_mm, units="mm",
            message=f"Imported rest bone position drift {max_rest_diff_mm:.4f} mm > {max_rest_pos_diff_mm:.4f} mm.",
        ))

    present_objs = {o.name for o in bpy.data.objects}
    missing_fittings = [name for name in (expected_fittings or []) if name not in present_objs]
    if missing_fittings:
        failures.append(_failure_record(
            stage="fbx_roundtrip", clip=None, phase=None, frame=None, time_s=None,
            target=missing_fittings[0], check="fbx_fittings", code="missing_fitting",
            measured=len(missing_fittings), threshold=0, units="count",
            message=f"Missing expected fitting objects in imported FBX: {', '.join(missing_fittings)}.",
        ))

    observed_max_weights, weight_findings, unknown_weights = _skin_influence_check(rig, max_bone_weights, "fbx_roundtrip")
    failures.extend(weight_findings)
    unverified.extend(unknown_weights)

    allowed_prefixes = {rig.name} | set(expected_fittings or [])
    companion_actions = {action for c in (motion_spec or {}).get("clips", [])
                         for action in c.get("reimport_object_actions", {}).values()}
    companion_actions |= {f"{obj}|{action}" for c in (motion_spec or {}).get("clips", [])
                          for obj, action in c.get("reimport_object_actions", {}).items()}
    matched: dict[str, list[Any]] = {k: [] for k in expected_takes}
    unexpected: list[str] = []
    for act in bpy.data.actions:
        prefix, stripped = act.name.split("|", 1) if "|" in act.name else (rig.name, act.name)
        if stripped in matched and prefix in allowed_prefixes:
            if prefix == rig.name:
                matched[stripped].append(act)
        elif act.name not in companion_actions:
            unexpected.append(act.name)
    if unexpected and not allow_unexpected_actions:
        failures.append(_failure_record(
            stage="fbx_roundtrip", clip=unexpected[0], phase=None, frame=None, time_s=None,
            target=unexpected[0], check="fbx_action_inventory", code="unexpected_action",
            measured=len(unexpected), threshold=0, units="count",
            message=f"Unexpected imported actions: {', '.join(unexpected)}.",
        ))

    take_results: dict[str, dict[str, Any]] = {}
    bones_to_check = check_bones or list(rig.pose.bones.keys())
    for tname, span in expected_takes.items():
        exp_f0, exp_f1 = span
        hits = matched[tname]
        if len(hits) != 1:
            msg = f"Expected 1 armature clip for '{tname}', got {len(hits)}"
            take_results[tname] = {"count": len(hits), "pass": False, "error": msg}
            failures.append(_failure_record(
                stage="fbx_roundtrip", clip=tname, phase=None, frame=None, time_s=None,
                target=tname, check="fbx_action_inventory", code="take_count_mismatch",
                measured=len(hits), threshold=1, units="count", message=msg,
            ))
            continue

        act = hits[0]
        fr0, fr1 = map(float, act.frame_range)
        fps = scene_fps(bpy.context.scene)
        original_duration = (exp_f1 - exp_f0) / source_fps
        imported_duration = (fr1 - fr0) / fps
        span_ok = abs(original_duration - imported_duration) <= FRAME_EPS / min(source_fps, fps)
        if not span_ok:
            failures.append(_failure_record(
                stage="fbx_roundtrip", clip=tname, phase=None, frame=fr0, time_s=0.0,
                target=act.name, check="fbx_frame_span", code="frame_span_mismatch",
                measured=imported_duration, threshold=original_duration, units="s",
                message=f"Imported take {tname!r} duration differs from its declared source duration.",
            ))

        _bind_action_safe(rig, act)
        eval_frames = (
            sorted(ref_samples[tname].keys())
            if tname in ref_samples
            else _comparison_frames(exp_f0, exp_f1)
        )

        set_frame(scene, fr0 + (eval_frames[0] - exp_f0) * fps / source_fps)
        bpy.context.view_layer.update()
        first_pts: dict[str, Vec3] = {}
        first_quats: dict[str, tuple[float, float, float, float]] = {}
        for bn in bones_to_check:
            if bn not in rig.pose.bones:
                continue
            pb = rig.pose.bones[bn]
            wh = rig.matrix_world @ pb.head
            first_pts[bn] = (float(wh.x), float(wh.y), float(wh.z))
            if pb.parent is not None:
                rp = pb.parent.matrix.to_3x3().copy()
                rp.normalize()
                rc = pb.matrix.to_3x3().copy()
                rc.normalize()
                ql = (rp.transposed() @ rc).to_quaternion()
            else:
                r0 = pb.matrix.to_3x3().copy()
                r0.normalize()
                ql = r0.to_quaternion()
            first_quats[bn] = quat_normalize_xyzw(_wxyz_to_xyzw(ql))

        max_motion_mm = 0.0
        max_motion_deg = 0.0
        max_err_mm = 0.0
        max_err_deg = 0.0
        for bn in set(bones_to_check) - first_pts.keys():
            unverified.append(_failure_record(stage="fbx_roundtrip", clip=tname, phase=None, frame=exp_f0,
                time_s=0.0, target=bn, check="stage_divergence", code="missing_roundtrip_bone",
                measured=None, threshold=None, units=None, message="Requested comparison bone is absent after import."))
        for f in eval_frames:
            if not span_ok and (f - exp_f0) / source_fps > imported_duration + FRAME_EPS / fps:
                continue
            set_frame(scene, fr0 + (f - exp_f0) * fps / source_fps)
            bpy.context.view_layer.update()
            t_s = (f - exp_f0) / source_fps
            for bn in first_pts:
                pb = rig.pose.bones[bn]
                wh = rig.matrix_world @ pb.head
                cur_p = (float(wh.x), float(wh.y), float(wh.z))
                if pb.parent is not None:
                    rp = pb.parent.matrix.to_3x3().copy()
                    rp.normalize()
                    rc = pb.matrix.to_3x3().copy()
                    rc.normalize()
                    ql = (rp.transposed() @ rc).to_quaternion()
                else:
                    r0 = pb.matrix.to_3x3().copy()
                    r0.normalize()
                    ql = r0.to_quaternion()
                cur_q = quat_normalize_xyzw(_wxyz_to_xyzw(ql))

                max_motion_mm = max(max_motion_mm, vec3_dist(cur_p, first_pts[bn]) * 1000.0)
                max_motion_deg = max(max_motion_deg, quat_angle_deg_xyzw(cur_q, first_quats[bn]))

                if tname in ref_samples and f in ref_samples[tname]:
                    ref_f = ref_samples[tname][f]
                    if bn in ref_f["heads"]:
                        err_mm = vec3_dist(cur_p, ref_f["heads"][bn]) * 1000.0
                        max_err_mm = max(max_err_mm, err_mm)
                        if err_mm > max_roundtrip_err_mm:
                            failures.append(_failure_record(
                                stage="fbx_roundtrip", clip=tname, phase=None, frame=f, time_s=t_s,
                                target=bn, check="stage_divergence", code="roundtrip_position_err",
                                measured=err_mm, threshold=max_roundtrip_err_mm, units="mm",
                                message=f"FBX bone '{bn}' position diverged {err_mm:.3f} mm > {max_roundtrip_err_mm:.3f} mm vs source.",
                            ))
                    if bn in ref_f["local_quats"]:
                        err_deg = quat_angle_deg_xyzw(cur_q, ref_f["local_quats"][bn])
                        max_err_deg = max(max_err_deg, err_deg)
                        if err_deg > max_roundtrip_angle_deg:
                            failures.append(_failure_record(
                                stage="fbx_roundtrip", clip=tname, phase=None, frame=f, time_s=t_s,
                                target=bn, check="stage_divergence", code="roundtrip_angle_err",
                                measured=err_deg, threshold=max_roundtrip_angle_deg, units="deg",
                                message=f"FBX bone '{bn}' rotation diverged {err_deg:.3f} deg > {max_roundtrip_angle_deg:.3f} deg vs source.",
                            ))

        not_frozen = (max_motion_mm > min_non_frozen_motion_mm) or (max_motion_deg > min_non_frozen_angle_deg)
        take_clips = [c for c in (motion_spec or {}).get("clips", []) if c.get("action_name", c["name"]) == tname]
        require_motion = not take_clips or any(c.get("require_non_frozen", True) for c in take_clips)
        if require_motion and not not_frozen:
            failures.append(_failure_record(
                stage="fbx_roundtrip", clip=tname, phase=None, frame=exp_f0, time_s=0.0,
                target=act.name, check="fbx_frozen_motion", code="frozen_action",
                measured=max_motion_deg, threshold=min_non_frozen_angle_deg, units="deg",
                message=f"Imported take '{tname}' appears frozen (motion {max_motion_mm:.3f} mm, {max_motion_deg:.3f} deg).",
            ))
        err_ok = (tname not in ref_samples) or (
            max_err_mm <= max_roundtrip_err_mm and max_err_deg <= max_roundtrip_angle_deg
        )
        take_results[tname] = {
            "imported_name": act.name,
            "count": 1,
            "frame_range": [fr0, fr1],
            "expected_range": [exp_f0, exp_f1],
            "span_ok": span_ok,
            "expected_duration_s": round(original_duration, 9),
            "duration_s": round(imported_duration, 9),
            "max_motion_mm": round(max_motion_mm, 3),
            "max_motion_deg": round(max_motion_deg, 3),
            "not_frozen": not_frozen,
            "require_non_frozen": require_motion,
            "max_roundtrip_err_mm": round(max_err_mm, 4) if tname in ref_samples else None,
            "max_roundtrip_angle_deg": round(max_err_deg, 4) if tname in ref_samples else None,
            "pass": span_ok and (not require_motion or not_frozen) and err_ok,
        }

    fbx_motion_report = None
    if motion_spec is not None:
        actions = {take: hits[0] for take, hits in matched.items() if len(hits) == 1}
        seeds = {c["name"]: sorted(ref_samples.get(c.get("action_name", c["name"]), {})) for c in motion_spec["clips"]}
        fbx_motion_report, _ = _sample_stage(
            rig, motion_spec, profile, "fbx_roundtrip", source_fps, actions=actions, seeds=seeds, take_ranges=expected_takes,
            strict_warnings=strict_warnings,
        )
        failures.extend(fbx_motion_report["failures"])
        unverified.extend(fbx_motion_report["unverified"])

    fbx_warnings = (fbx_motion_report or {}).get("warnings", []) if strict_warnings else []
    ok = not failures and not _blocking(unverified) and not fbx_warnings
    return {
        "status": "ok" if ok else "failed" if failures or fbx_warnings else "unverified",
        "passed": ok,
        "fbx_path": str(fbx_path),
        "fbx_basis": fbx_basis,
        "armature_name": rig.name,
        "scale_ok": scale_ok,
        "bone_count": len(fbx_bones),
        "max_rest_pos_diff_mm": round(max_rest_diff_mm, 4),
        "parent_diffs": parent_diffs,
        "missing_fittings": missing_fittings,
        "max_bone_weights_per_vertex": observed_max_weights,
        "unexpected_actions": unexpected,
        "takes": take_results,
        "motion_report": fbx_motion_report,
        "failures": failures,
        "unverified": unverified,
        "first_failure": _first_issue(failures, unverified, fbx_warnings),
    }


# ---------------------------------------------------------------------------
# Public run() and cli_main() entrypoints
# ---------------------------------------------------------------------------

def _stage_result(stage, *, failures=(), warnings=(), unverified=(), strict=False, **fields):
    status = "fail" if failures or strict and warnings else "unverified" if _blocking(unverified) else "pass"
    return {"stage": stage, "status": status, "passed": status == "pass",
            "first_failure": _first_issue(failures, unverified, warnings if strict else []),
            "failures": list(failures), "warnings": list(warnings), "unverified": list(unverified), **fields}


def _scene_report(stage, spec, profile, name, source_fps, strict, *, require_seed_fps=False):
    import bpy

    bpy.context.view_layer.update()
    rig = _find_armature(name)
    unknown, warnings, failures = [], [], []
    rig_pin = {"checked": False, "passed": False, "errors": []}

    def issue(target, check, code, message, measured=None, threshold=None, units=None, at_pose=False):
        return _failure_record(stage=stage, clip=None, phase=None,
            frame=bpy.context.scene.frame_current_final if at_pose else None, time_s=None,
            target=target, check=check, code=code, measured=measured,
            threshold=threshold, units=units, message=message)

    if rig is None:
        ambiguous = not name and sum(o.type == "ARMATURE" for o in bpy.context.view_layer.objects) > 1
        unknown.append(issue(name or "<armature>", "armature_presence",
            "ambiguous_armature" if ambiguous else "missing_armature",
            "Select a unique armature by name." if ambiguous else "The requested armature is not in the evaluated scene."))
    elif require_seed_fps and abs(scene_fps(bpy.context.scene) / source_fps - 1) > 1e-6:
        unknown.append(issue(rig.name, "motion_clock", "bake_clock_mismatch",
                             "Baked blend must use the source frame clock.", scene_fps(bpy.context.scene), source_fps, "Hz"))
    elif not _supported_rig_transform(rig.matrix_world):
        unknown.append(issue(rig.name, "rig_transform", "unsupported_rig_transform",
                             "Rig has a singular, reflected, nonuniform or sheared world transform."))
    if unknown:
        clips = {c["name"]: {"status": "unverified", "passed": False, "frames_evaluated": 0,
                              "first_failure": {**unknown[0], "clip": c["name"], "phase": c.get("phase")}}
                 for c in (spec or {}).get("clips", [])}
        return _stage_result(stage, unverified=unknown, rig_pin=rig_pin, clips=clips), {}, rig
    if profile:
        rig_pin = validate_rig_pin(rig, profile)
        if not rig_pin["passed"]:
            for row in rig_pin["errors"]:
                failures.append(issue(row.get("bone", rig.name), "rig_pin", row["code"], row["message"],
                                      row.get("actual", row.get("actual_m")), row.get("expected", row.get("expected_m"))))
        limit = profile.get("rig_pin", {}).get("max_bone_weights")
        if limit is not None:
            _, too_many, unavailable = _skin_influence_check(rig, int(limit), stage)
            failures.extend(too_many)
            unknown.extend(unavailable)
    if spec:
        for bn in (spec.get("fbx_roundtrip") or {}).get("check_bones", []):
            if bn not in rig.pose.bones:
                unknown.append(issue(bn, "stage_divergence", "missing_roundtrip_bone",
                                     "Requested comparison bone is absent from the source stage."))
        report, samples = _sample_stage(rig, spec, profile, stage, source_fps, strict_warnings=strict)
        extra = _stage_result(stage, failures=[*failures, *report["failures"]],
                              warnings=report["warnings"], unverified=[*unknown, *report["unverified"]], strict=strict)
        return {**report, **extra, "rig_pin": rig_pin}, samples, rig

    pose = evaluate_armature_pose(rig.evaluated_get(bpy.context.evaluated_depsgraph_get()), profile)
    for severity, sink in (("failures", failures), ("warnings", warnings), ("unverified", unknown)):
        for row in pose[severity]:
            sink.append({**issue(row["joint"], "joint_angle", row["code"], row["message"],
                                 row["measured"], row["threshold"], row["units"], at_pose=True),
                         "required": row.get("required", True)})
    return _stage_result(stage, failures=failures, warnings=warnings, unverified=unknown, strict=strict,
                         rig_pin=rig_pin, pose=pose), {}, rig


def _snapshot(rig, spec, samples, source_fps, bones):
    clips = {c["name"]: c for c in spec["clips"]}
    take_samples = {}
    for name, sample in samples.items():
        action_name = clips[name].get("action_name", name)
        target = take_samples.setdefault(action_name, {})
        for f, row in sample.get("frame_data", {}).items():
            target[f] = {key: {bn: row[key][bn] for bn in bones if bn in row[key]}
                         for key in ("heads", "local_quats")}
    return {"rest_pos": {b.name: tuple(b.matrix_local.translation) for b in rig.data.bones},
            "parents": {b.name: b.parent.name if b.parent else "" for b in rig.data.bones},
            "samples": take_samples, "source_fps": source_fps}


def _take_ranges(spec, override):
    spans = {}
    for clip in (spec or {}).get("clips", []):
        name = clip.get("action_name", clip["name"])
        lo, hi = clip["frame_start"], clip["frame_end"]
        if name in spans:
            spans[name] = [min(lo, spans[name][0]), max(hi, spans[name][1])]
        else:
            spans[name] = [lo, hi]
    for name, (lo, hi) in (override or {}).items():
        if name in spans and not lo <= spans[name][0] <= spans[name][1] <= hi:
            raise ValueError(f"Expected FBX range for {name!r} does not cover its declared clips.")
        spans[name] = [lo, hi]
    return spans


def _preflight_error(code, message):
    row = _failure_record(stage="preflight", clip=None, phase=None, frame=None, time_s=None,
                          target="motion", check="preflight", code=code, message=message,
                          measured=None, threshold=None, units=None)
    missing = code in {"finger_check_incomplete", "incomplete_finger_check", "missing_joint_profile"}
    return {"status": "error", "passed": False, "error": message,
            "first_failure": row, "first_failing_stage": "preflight",
            "failures": [] if missing else [row], "warnings": [], "unverified": [row] if missing else []}


def run(
    *,
    joint_limits: str | None = None,
    fixtures: str | None = None,
    motion_spec: str | None = None,
    fbx: str | None = None,
    baked_blend: str | None = None,
    fixtures_only: bool = False,
    require_fbx: bool = False,
    fbx_basis: str = "file_metadata",
    target: str = "unity",
    strict_warnings: bool = False,
) -> dict[str, Any]:
    """Run opt-in anatomical constraint, fixture, motion, and rigged FBX round-trip checks."""
    import bpy

    if not any((joint_limits, motion_spec, fbx)):
        return _preflight_error("no_inputs", "Provide --joint-limits, --motion-spec, or --fbx.")
    if (fixtures and not joint_limits or fixtures_only and
        (not fixtures or not joint_limits or any((motion_spec, fbx, baked_blend, require_fbx)))):
        return _preflight_error("invalid_fixture_mode", "--fixtures requires --joint-limits; --fixtures-only excludes asset checks.")
    if baked_blend and not motion_spec:
        return _preflight_error("invalid_bake_mode", "--baked-blend requires --motion-spec.")
    if fbx_basis not in ("file_metadata", "blender"):
        return _preflight_error("invalid_fbx_basis", f"Unsupported FBX basis {fbx_basis!r}.")
    try:
        profile = load_joint_limits(joint_limits) if joint_limits else None
        spec = load_motion_spec(motion_spec) if motion_spec else None
        fixture_data = read_motion_json(fixtures) if fixtures else None
    except MissingFingerCalibration as exc:
        return _preflight_error("incomplete_finger_check", str(exc))
    except MissingSurfaceEvidence as exc:
        result = _preflight_error("missing_surface_" + exc.field, str(exc))
        row = result["first_failure"]
        row.update({key: exc.pair.get(key) for key in ("item", "side")})
        row.update(pair=exc.pair.get("id"), target=exc.pair.get("id"), required=True, check="surface_contact")
        rows = [dict(row, clip=name, phase=i.get("phase"), interval=i.get("id"), role=i.get("role"))
                for name, i in exc.references] or [row]
        result.update(failures=[], unverified=rows, first_failure=rows[0])
        return result
    except (OSError, ValueError) as exc:
        return _preflight_error("invalid_motion_input", str(exc))
    source_blend = bpy.data.filepath or None
    source_fps = scene_fps(bpy.context.scene)

    pin = (profile or {}).get("rig_pin") or {}
    limits = (spec or {}).get("joint_limits_checks", {})
    requested = any("requested_joints" in c for c in (spec or {}).get("clips", [])) or "requested_joints" in limits
    requested |= any("finger_rotation_limits" in c or "max_finger_rotation_per_tick_deg" in c
                     for c in (spec or {}).get("clips", []))
    requested |= bool(profile and (profile.get("finger_chains") or resolve_finger_rotation_caps({}, profile)))
    if requested and not limits.get("enabled", True):
        return _preflight_error("conflicting_joint_checks", "Requested joints conflict with joint_limits_checks.enabled=false.")
    if not profile and (limits.get("enabled") is True or requested):
        return _preflight_error("missing_joint_profile", "Requested joint checks require --joint-limits.")
    if profile and not spec and not fixtures_only and resolve_finger_rotation_caps({}, profile):
        return _preflight_error("finger_check_incomplete", "Rotation caps require a motion spec with sampled clips.")
    if profile and spec and limits.get("enabled", True):
        for c in spec["clips"]:
            req = limits.get("requested_joints", []) + c.get("requested_joints", [])
            try:
                resolve_finger_rotation_caps(c, profile, req or None)
            except ValueError as exc:
                return _preflight_error("incomplete_finger_check", f"Clip {c['name']!r}: {exc}")
    selectors = {name for name in ((spec or {}).get("armature_name"), pin.get("armature_name")) if name}
    if len(selectors) > 1:
        return _preflight_error("conflicting_armatures", "Motion spec and rig pin select different source armatures.")
    armature_name = next(iter(selectors), None)

    failures: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    unverified: list[dict[str, Any]] = []
    rig_pin_report: dict[str, Any] = {"checked": False, "passed": None, "errors": []}
    fixtures_report: dict[str, Any] | None = None
    source_report: dict[str, Any] | None = None
    baked_report: dict[str, Any] | None = None
    fbx_report: dict[str, Any] | None = None
    stage_comparison: dict[str, Any] | None = None

    if fixtures:
        try:
            fixtures_report = evaluate_fixtures(profile, fixture_data)
        except (TypeError, KeyError, ValueError, AttributeError) as exc:
            return _preflight_error("invalid_fixtures", str(exc))
        for bad in fixtures_report["failures"]:
            failures.append(_failure_record(
                stage="fixtures", clip=None, phase=None, frame=None, time_s=None,
                target=str(bad.get("joint") or bad.get("id")), check="fixture",
                code="fixture_mismatch", measured="mismatch", threshold="match", units=None,
                message="; ".join(bad.get("errors") or [bad.get("error", "fixture failed")]),
            ))

    ref_snapshot: dict[str, Any] | None = None
    rt_cfg = (spec or {}).get("fbx_roundtrip") or {}
    try:
        expected_takes = _take_ranges(spec, rt_cfg.get("expected_takes"))
    except ValueError as exc:
        return _preflight_error("invalid_fbx_range", str(exc))
    if not fixtures_only and (spec or profile):
        source_report, samples, rig = _scene_report("source_blend", spec, profile, armature_name, source_fps, strict_warnings)
        rig_pin_report = source_report["rig_pin"]
        if rig and fbx and spec:
            ref_snapshot = _snapshot(rig, spec, samples, source_fps, rt_cfg.get("check_bones") or list(rig.pose.bones.keys()))
    if baked_blend:
        try:
            bpy.ops.wm.open_mainfile(filepath=str(Path(baked_blend).expanduser().resolve()), load_ui=False, use_scripts=False)
        except RuntimeError as exc:
            baked_report = _stage_result("baked_blend", unverified=[_failure_record(
                stage="baked_blend", clip=None, phase=None, frame=None, time_s=None, target="bake",
                check="bake_presence", code="baked_blend_unavailable", measured=None, threshold=None, units=None, message=str(exc)
            )])
        else:
            baked_report, _, _ = _scene_report("baked_blend", spec, profile, armature_name, source_fps,
                                              strict_warnings, require_seed_fps=True)

    if fbx or require_fbx:
        fbx_path = Path(fbx).expanduser().resolve() if fbx else None
        if fbx_path is None or not fbx_path.is_file():
            fbx_report = _stage_result("fbx_roundtrip", unverified=[_failure_record(
                stage="fbx_roundtrip", clip=None, phase=None, frame=None, time_s=None,
                target=str(fbx_path or "<export>"), check="fbx_presence", code="missing_fbx",
                measured=0, threshold=1, units="count",
                message="No supported single FBX export is available for required reimport verification.",
            )])
        else:
            tol = _merged_tolerances(spec or {})
            fbx_report = verify_rigged_fbx_actions(
                fbx_path=fbx_path,
                expected_takes=expected_takes,
                armature_name=rt_cfg.get("armature_name") or armature_name,
                expected_bone_count=rt_cfg.get("expected_bone_count", pin.get("bone_count")),
                expected_fittings=rt_cfg.get("expected_fittings", pin.get("fittings")),
                max_bone_weights=int(rt_cfg.get("max_bone_weights", pin.get("max_bone_weights", 4))),
                check_bones=rt_cfg.get("check_bones"),
                max_roundtrip_err_mm=float(rt_cfg.get("max_roundtrip_err_mm", tol["max_roundtrip_err_mm"])),
                max_roundtrip_angle_deg=float(rt_cfg.get("max_roundtrip_angle_deg", tol["max_roundtrip_angle_deg"])),
                max_rest_pos_diff_mm=float(rt_cfg.get("max_rest_pos_diff_mm", tol["max_rest_pos_diff_mm"])),
                min_non_frozen_motion_mm=float(rt_cfg.get("min_non_frozen_motion_mm", tol["min_non_frozen_motion_mm"])),
                min_non_frozen_angle_deg=float(rt_cfg.get("min_non_frozen_angle_deg", tol["min_non_frozen_angle_deg"])),
                allow_unexpected_actions=bool(rt_cfg.get("allow_unexpected_actions", False)),
                _ref_snapshot=ref_snapshot,
                motion_spec=spec,
                profile=profile,
                strict_warnings=strict_warnings,
                fbx_basis=fbx_basis,
            )
    stage_reports = [(name, report) for name, report in (
        ("source_blend", source_report), ("baked_blend", baked_report), ("fbx_roundtrip", fbx_report)) if report]
    diagnostics = []
    surface_summary = {}
    for stage_name, report in stage_reports:
        motion_report = report.get("motion_report") or report
        failures.extend(report["failures"])
        warnings.extend(motion_report.get("warnings", []))
        unverified.extend(report.get("unverified", []))
        diagnostics.extend(motion_report.get("diagnostics", []))
        for clip, row in motion_report.get("clips", {}).items():
            for pair, measures in row.get("surface_pairs", {}).items():
                entry = surface_summary.setdefault(clip, {}).setdefault(pair, {
                    "first_failing_stage": None, "stage_statuses": {},
                })
                entry["stage_statuses"][stage_name] = measures["status"]
                if not measures["passed"] and entry["first_failing_stage"] is None:
                    entry["first_failing_stage"] = stage_name
    first_stage = next(((name, report) for name, report in stage_reports if not report["passed"]), None)
    if len(stage_reports) > 1:
        stage_comparison = {
            **{f"{name}_passed": report["passed"] for name, report in stage_reports},
            "diverged": first_stage is not None and stage_reports[0][0] != first_stage[0],
            "first_diverging_stage": first_stage[0] if first_stage else None,
            "first_failure": first_stage[1]["first_failure"] if first_stage else None,
        }
    passed = not failures and not _blocking(unverified) and (not strict_warnings or not warnings)
    fixture_failure = next((r for r in failures if r["stage"] == "fixtures"), None)
    first_failure = fixture_failure or (first_stage[1]["first_failure"] if first_stage else None)

    return {
        "status": "ok" if passed else "error",
        "passed": passed,
        "target": target,
        "strict_warnings": strict_warnings,
        "verification_mode": "fixtures_only" if fixtures_only else "asset",
        "source_blend": source_blend,
        "joint_limits_profile": profile.get("profile_id") if profile else None,
        "motion_spec_id": spec.get("spec_id") if spec else None,
        "rig_pin": rig_pin_report,
        "fixtures": fixtures_report,
        "source_report": source_report,
        "baked_report": baked_report,
        "fbx_roundtrip": fbx_report,
        "stage_comparison": stage_comparison,
        "clips": (source_report or {}).get("clips") or ((fbx_report or {}).get("motion_report") or {}).get("clips") or {},
        "surface_summary": surface_summary,
        "intended_impact_events": (source_report or {}).get("intended_impact_events") or [],
        "first_failure": first_failure,
        "first_failing_stage": first_failure["stage"] if first_failure else None,
        "failures": failures,
        "warnings": warnings,
        "unverified": unverified,
        "diagnostics": diagnostics,
    }


def cli_main(argv: list[str]) -> dict[str, Any]:
    p = argparse.ArgumentParser(description="Validate anatomical joint limits, motion quality, and rigged FBX round-trip.")
    p.add_argument("--joint-limits", default=None, help="Optional declarative joint_limits.json profile path.")
    p.add_argument("--fixtures", default=None, help="Optional joint fixture JSON file to validate against --joint-limits.")
    p.add_argument("--motion-spec", default=None, help="Optional declarative motion-check JSON specification path.")
    p.add_argument("--fbx", default=None, help="Optional exported rigged FBX to reimport and compare against --blend.")
    p.add_argument("--baked-blend", default=None, help="Check a separate baked .blend on the same clock, before FBX reimport.")
    p.add_argument("--fixtures-only", action="store_true", help="Run fixture math, without verifying any scene or rig.")
    p.add_argument("--require-fbx", action="store_true", help="Block when fresh FBX verification is requested but no FBX is available.")
    p.add_argument("--fbx-basis", choices=("file_metadata", "blender"), default="file_metadata",
                   help="Use Blender basis for files exported with no space conversion; otherwise honor FBX metadata.")
    p.add_argument("--target", default="unity", help="Target engine name.")
    p.add_argument("--strict-warnings", action="store_true", help="Fail if any working-range or motion warnings occur.")
    ns = p.parse_args(argv)
    return run(
        joint_limits=ns.joint_limits,
        fixtures=ns.fixtures,
        motion_spec=ns.motion_spec,
        fbx=ns.fbx,
        baked_blend=ns.baked_blend,
        fixtures_only=ns.fixtures_only,
        require_fbx=ns.require_fbx,
        fbx_basis=ns.fbx_basis,
        target=ns.target,
        strict_warnings=ns.strict_warnings,
    )
