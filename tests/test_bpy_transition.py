"""Blender-side integration tests for the motion transition workflow."""
from __future__ import annotations

import copy
import json
import math
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPECS = ROOT / "examples/transition/specs"
RUN = ROOT / "skills/core/blender-core/scripts/run.py"


def _write_spec(path: Path, spec: dict) -> Path:
    path.write_text(json.dumps(spec, indent=2), encoding="utf-8")
    return path


def _load_spec(name: str) -> dict:
    return json.loads((SPECS / name).read_text(encoding="utf-8"))


def _sha(path: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _open(path: Path) -> None:
    from shared.transition_blender import open_blend

    open_blend(path)


def _run_open(spec_path: Path, out_blend: Path, **options) -> dict:
    from shared.transition import run

    return run(transition_spec=str(spec_path), out_blend=str(out_blend), **options)


def _run(source: Path, spec_path: Path, out_blend: Path, **options) -> dict:
    _open(source)
    return _run_open(spec_path, out_blend, **options)


def _preflight(source: Path, spec: dict, tmp: Path, name: str, **overrides) -> dict:
    spec_path = _write_spec(tmp / f"{name}.json", spec)
    out_blend = tmp / f"{name}_out.blend"
    return _run(source, spec_path, out_blend, skip_baseline=True, **overrides)


def _verify_preauthored(source: Path, spec_path: Path, action_name: str) -> dict:
    from shared.motion_clock import scene_fps
    from shared.transition import (
        _prepare_bones,
        _prepare_rig,
        _resolve_action_window,
        _resolve_markers,
    )
    from shared.transition_blender import resolve_action, resolve_action_slot, sample_action_states
    from shared.transition_spec import load_transition_spec
    from shared.transition_verify import compute_alignment, verify_timeline

    import bpy

    _open(source)
    spec = load_transition_spec(spec_path)
    rig = _prepare_rig(spec)
    bones_ctx = _prepare_bones(spec, rig)
    out_info = _resolve_action_window(spec, "outgoing", rig)
    in_info = _resolve_action_window(spec, "incoming", rig)
    root_bone = bones_ctx["root_bone"]
    sample_bones = list(dict.fromkeys([root_bone, *bones_ctx["non_root_bones"], *bones_ctx["used_bones"]]))
    out_markers = _resolve_markers(spec, "outgoing", bones_ctx["bone_map"])
    in_markers = _resolve_markers(spec, "incoming", bones_ctx["bone_map"])
    out_frame = float(out_info["window"][0])
    in_frame = float(in_info["window"][0])
    out_state = sample_action_states(
        rig, out_info["action"], out_info["slot"], [out_frame],
        bones=sample_bones, root_bone=root_bone,
    )[out_frame]
    anchor_frame = float(in_info["action_range"][0])
    in_samples = sample_action_states(
        rig, in_info["action"], in_info["slot"], sorted({in_frame, anchor_frame}),
        bones=sample_bones, root_bone=root_bone,
    )
    alignment = compute_alignment(out_state, in_samples[anchor_frame], spec)
    action = resolve_action(action_name, rig.name)
    slot = resolve_action_slot(action, None)
    report = verify_timeline(
        rig, spec=spec,
        outgoing_action=out_info["action"], outgoing_slot=out_info["slot"],
        incoming_action=in_info["action"], incoming_slot=in_info["slot"],
        candidate_action=action, candidate_slot=slot,
        out_frame=out_frame, in_frame=in_frame, alignment=alignment,
        source_fps=scene_fps(bpy.context.scene), bones=sample_bones, root_bone=root_bone,
        contacts=bones_ctx["contacts"], profile=None, stage="saved_result",
        outgoing_markers=out_markers, incoming_markers=in_markers,
    )
    report["candidate_action"] = action.name
    report["seam_failures"] = [
        row for row in report["failures"]
        if str(row.get("seam") or "").startswith(("outgoing_to_transition", "transition_to_incoming"))
    ]
    report["interior_contact_failures"] = [
        row for row in report["failures"]
        if row.get("phase") == "transition" and row.get("check") == "surface_contact"
    ]
    return report


def _test_idle_to_walk(source: Path, tmp: Path) -> int:
    import bpy

    from shared.transition_blender import action_summary, slot_fcurves  # noqa: F401

    sha_before = _sha(source)
    spec = _load_spec("idle_to_walk.json")
    spec_path = _write_spec(tmp / "idle_to_walk.json", spec)
    out_blend = tmp / "idle_walk.blend"
    out_fbx = tmp / "idle_walk.fbx"
    preview_dir = tmp / "idle_walk_previews"
    report = _run(
        source, spec_path, out_blend,
        preview_dir=str(preview_dir), out_fbx=str(out_fbx), strict_warnings=True,
    )
    assert report["status"] == "ok" and report["passed"], report["first_failure"]
    assert report["first_failing_stage"] is None
    assert report["failures"] == [] and report["unverified"] == [] and report["warnings"] == []
    assert set(report["stages"]) == {"source_selection", "saved_result", "preservation", "previews", "fbx_roundtrip"}

    selection = report["selection"]
    assert selection["status"] == "pass" and selection["passed"]
    assert selection["selected"]["out_frame"] == 45.0 and selection["selected"]["in_frame"] == 0.0
    assert selection["selected"]["out_phase"] == "idle"
    assert selection["selected"]["in_phase"] == "walk_left_stance"
    assert selection["candidates_evaluated"] > 0
    assert selection["ranked_top"] and selection["rejected_candidates"] == []
    selected = selection["selected"]
    for key in ("phase_score", "pose_deg", "aligned_position_mm", "linear_velocity_m_s", "angular_velocity_deg_s"):
        assert isinstance(selected[key], (int, float)), (key, selected[key])
    assert selected["total_score"] > 0

    saved = report["saved_result"]
    assert saved["status"] == "pass" and saved["passed"]
    assert saved["failures"] == [] and saved["unverified"] == [] and saved["warnings"] == []
    assert saved["generated_action_digest"]
    for seam_name in ("outgoing_to_transition", "transition_to_incoming"):
        seam = saved["seams"][seam_name]
        assert set(seam) == {"root_jump", "heading", "pose", "position", "angular_velocity_step",
                             "linear_velocity_step", "bone_linear_velocity_step"}
        for metric, row in seam.items():
            assert row["violated"] is False, (seam_name, metric, row)
            assert isinstance(row["measured"], (int, float)) and row["units"] and row["threshold"]
        assert seam["root_jump"]["measured"] <= 1.0
        assert seam["heading"]["measured"] <= 0.5
        assert seam["angular_velocity_step"]["measured"] <= 180.0
        assert seam["linear_velocity_step"]["measured"] <= 0.25
    assert saved["worst_instant"] is None or saved["worst_instant"]["ratio"] <= 1.0
    loaded = json.loads(spec_path.read_text())
    for key, value in saved["coverage"]["thresholds"].items():
        assert value == spec["tolerances"].get(key, value)
        assert value == loaded["tolerances"].get(key, value)
    contact = saved["contacts"]["left_foot_plant"]
    assert contact["status"] == "pass" and contact["passed"]
    assert contact["coverage"]["samples"] > 0
    assert contact["coverage"]["missing_samples"] == 0
    assert contact["worst"]["drift_mm"]["measured"] < 20.0
    assert contact["worst"]["gap_mm"]["measured"] < 5.0
    assert contact["worst"]["penetration_mm"]["measured"] < 3.0
    assert saved["joint_limits"]["checked"] is False

    action_info = report["transition_action"]
    assert action_info["action_name"] == "Idle_to_Walk"
    assert action_info["duration_s"] == 0.5 and action_info["duration_frames"] == 15.0
    assert action_info["interpolation"] == "LINEAR"
    assert action_info["key_frames"][0] == 0.0 and action_info["key_frames"][-1] == 15.0
    assert len(action_info["root_trajectory"]) == action_info["keys_per_channel"] == len(action_info["key_frames"])
    assert action_info["root_trajectory"][0]["root_heading_deg"] == 0.0
    boundary = action_info["boundary_velocities"]
    assert "outgoing_world_m_s" in boundary and "incoming_aligned_world_m_s" in boundary
    assert "outgoing_bone_basis_angular_deg_s" in boundary and "incoming_bone_basis_angular_deg_s" in boundary
    assert action_info["blend"]["constraints"] == "raw_basis_channels_blended_constraints_evaluated_once"

    preservation = report["preservation"]
    assert preservation["status"] == "pass" and preservation["passed"]
    assert preservation["source_file_unchanged"] is True
    assert preservation["source_file_sha256"] == sha_before
    assert preservation["source_file_sha256_after_save"] == sha_before
    assert preservation["source_file_sha256_after_reopen"] == sha_before
    assert _sha(source) == sha_before
    assert preservation["source_actions_preserved"] is True
    assert preservation["source_action_count"] == 4
    assert preservation["added_actions"] == ["Idle_to_Walk"]
    assert preservation["missing_actions"] == [] and preservation["modified_actions"] == []
    assert preservation["nla_preserved"] is True and preservation["constraints_preserved"] is True
    assert preservation["clock_preserved"] is True

    # Reopen the saved output blend and inspect preserved tracks, constraints and action.
    _open(out_blend)
    assert bpy.data.filepath == str(out_blend.resolve())
    action_names = {a.name for a in bpy.data.actions}
    assert {"Idle", "Walk", "Run", "SlipBlend", "Idle_to_Walk"} <= action_names
    rig = bpy.data.objects["TransitionRig"]
    assert [t.name for t in rig.animation_data.nla_tracks] == ["WalkTrack", "RunTrack"]
    assert [s.action.name for t in rig.animation_data.nla_tracks for s in t.strips] == ["Walk", "Run"]
    constraint = rig.pose.bones["head"].constraints.get("HeadLimitX")
    assert constraint is not None and constraint.type == "LIMIT_ROTATION"
    assert constraint.use_limit_x and abs(constraint.min_x - math.radians(-5.0)) < 1e-6
    assert abs(constraint.max_x - math.radians(5.0)) < 1e-6
    assert not [o for o in bpy.data.objects if o.name.startswith("BAK_TransitionPreview")]
    output_action = bpy.data.actions["Idle_to_Walk"]
    assert action_summary(output_action)["digest"] == saved["generated_action_digest"]
    assert output_action.use_frame_range and output_action.frame_start == 0.0 and output_action.frame_end == 15.0
    curves = [fc for slot in output_action.slots for fc in slot_fcurves(output_action, slot)]
    assert curves and all(kp.interpolation == "LINEAR" for fc in curves for kp in fc.keyframe_points)
    # Raw pre-constraint basis channels are keyed, not constrained evaluated output, so the
    # HeadLimitX constraint is not applied twice on the generated action.
    head_bones = [fc for fc in curves if 'pose.bones["head"].rotation_quaternion' in fc.data_path]
    assert len(head_bones) == 4
    assert all(abs(kp.co.y) <= 1.0 + 1e-6 for fc in head_bones for kp in fc.keyframe_points)

    previews = report["previews"]
    assert previews["status"] == "pass" and previews["passed"]
    meta_path = Path(previews["metadata_path"])
    assert meta_path.is_file()
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta["fps"] == 30.0 and meta["fps_base"] == 1.0 and meta["fps_effective"] == 30.0
    assert meta["width"] == spec["preview"]["width"] and meta["height"] == spec["preview"]["height"]
    assert meta["samples"] == spec["preview"]["samples"]
    if sys.platform.startswith("linux") and bpy.app.background:
        assert meta["engine"] == "CYCLES"
    assert meta["camera"]["camera_type"] == "ORTHO"
    assert meta["camera"]["camera_location_m"] == spec["preview"]["camera_location_m"]
    assert meta["camera"]["camera_target_m"] == spec["preview"]["camera_target_m"]
    assert meta["camera"]["ortho_scale_m"] == spec["preview"]["ortho_scale_m"]
    assert meta["frame_count"] == len(meta["frames"]) == previews["frame_count"]
    phases = {row["phase"] for row in meta["frames"]}
    assert {"outgoing", "transition", "incoming"} <= phases
    for i, row in enumerate(meta["frames"]):
        assert row["index"] == i and row["filename"] == f"frame_{i:04d}.png"
        for variant in ("generated", "naive"):
            frame_path = Path(meta["sequences"][variant]) / row["filename"]
            assert frame_path.is_file() and frame_path.stat().st_size > 0, frame_path
        if i:
            delta = row["time_s"] - meta["frames"][i - 1]["time_s"]
            assert abs(delta - 1.0 / 30.0) < 1e-5, (i, delta)
    sheet = Path(meta["sheet"]["path"])
    assert sheet.is_file() and sheet.stat().st_size > 0
    assert meta["sheet"]["rows"] == ["generated", "naive"] and meta["sheet"]["columns"] == 4
    assert 0 <= meta["sheet"]["worst_index"] < meta["frame_count"]
    assert "not proof of motion quality" in meta["sheet"]["note"]

    fbx = report["fbx_roundtrip"]
    assert fbx["status"] == "ok" and fbx["passed"]
    assert fbx["failures"] == [] and fbx["unverified"] == []
    assert fbx["max_rest_pos_diff_mm"] <= 0.25
    assert fbx["scale_ok"] is True and fbx["bone_count"] == 11
    assert "Idle_to_Walk" in fbx["takes"]
    take = fbx["takes"]["Idle_to_Walk"]
    assert take["imported_name"] == "TransitionRig|Idle_to_Walk"
    assert take["frame_range"] == [0.0, 15.0] and take["expected_range"] == [0.0, 15.0]
    assert take["span_ok"] is True and take["not_frozen"] is True and take["pass"] is True
    assert take["max_roundtrip_err_mm"] <= 2.5 and take["max_roundtrip_angle_deg"] <= 0.5
    assert Path(fbx["fbx_path"]).is_file()

    # Deterministic repeat run without previews/FBX/baseline.
    repeat_blend = tmp / "idle_walk_repeat.blend"
    repeat = _run(source, spec_path, repeat_blend, skip_baseline=True, strict_warnings=True)
    assert repeat["status"] == "ok" and repeat["passed"], repeat["first_failure"]
    assert repeat["selection"]["selected"] == selection["selected"]
    assert repeat["selection"]["ranked_top"] == selection["ranked_top"]
    assert repeat["transition_action"]["root_trajectory"] == action_info["root_trajectory"]
    assert repeat["saved_result"]["generated_action_digest"] == saved["generated_action_digest"]
    assert repeat["baseline_comparison"] is None and repeat["previews"] is None and repeat["fbx_roundtrip"] is None
    return 1


def _test_walk_to_run_and_quaternion_sign(source: Path, tmp: Path) -> int:
    import bpy

    from shared.transition_blender import resolve_action_slot, slot_fcurves

    spec = _load_spec("walk_to_run.json")
    spec_path = _write_spec(tmp / "walk_to_run.json", spec)
    out_blend = tmp / "walk_run.blend"
    report = _run(source, spec_path, out_blend, strict_warnings=True)
    assert report["status"] == "ok" and report["passed"], report["first_failure"]
    assert report["failures"] == [] and report["unverified"] == []
    selection = report["selection"]
    assert selection["selected"]["out_frame"] == 48.0 and selection["selected"]["in_frame"] == 10.0
    assert selection["selected"]["out_phase"] == "walk_right_stance"
    assert selection["selected"]["in_phase"] == "run_right_stance"
    assert selection["rejected_total"] == 224 and selection["compatible_candidates"] == 32
    assert selection["rejected_candidates"]
    assert all(any("does not support" in r for r in row["reasons"])
               for row in selection["rejected_candidates"])

    saved = report["saved_result"]
    assert saved["status"] == "pass" and saved["passed"]
    assert saved["failures"] == [] and saved["unverified"] == []
    for seam_name in ("outgoing_to_transition", "transition_to_incoming"):
        for metric, row in saved["seams"][seam_name].items():
            assert row["violated"] is False, (seam_name, metric, row)
    for cid in ("walk_right_plant", "run_right_plant"):
        assert saved["contacts"][cid]["status"] == "pass" and saved["contacts"][cid]["passed"]
    assert saved["contacts"]["run_right_plant"]["coverage"]["samples"] > 0

    baseline = report["baseline_comparison"]
    assert baseline["status"] == "pass" and baseline["passed"]
    assert baseline["identical_tolerances"] is True
    assert baseline["generated_passed"] is True
    assert baseline["naive_passed"] is False
    assert baseline["hypothesis_supported"] is True
    assert baseline["naive_failures_total"] >= 1
    assert baseline["naive_first_failure"]["code"] == "seam_linear_velocity_step"
    assert baseline["naive_first_failure"]["stage"] == "naive_baseline"
    assert baseline["tolerances"] == saved["coverage"]["thresholds"]
    naive_seams = baseline["naive_seams"]
    gen_seams = saved["seams"]
    assert naive_seams["outgoing_to_transition"]["linear_velocity_step"]["violated"] is True
    assert gen_seams["outgoing_to_transition"]["linear_velocity_step"]["violated"] is False
    assert (gen_seams["outgoing_to_transition"]["linear_velocity_step"]["measured"]
            < naive_seams["outgoing_to_transition"]["linear_velocity_step"]["measured"])
    assert (gen_seams["transition_to_incoming"]["angular_velocity_step"]["measured"]
            < naive_seams["transition_to_incoming"]["angular_velocity_step"]["measured"])
    assert baseline["naive_coverage"]["thresholds"] == saved["coverage"]["thresholds"]

    preservation = report["preservation"]
    assert preservation["passed"] and preservation["source_file_unchanged"]
    assert preservation["nla_preserved"] and preservation["constraints_preserved"]
    assert preservation["added_actions"] == ["Walk_to_Run"]

    # Same transition with equivalent q / -q rotations keyed on source quaternion curves.
    _open(source)
    rig = bpy.data.objects["TransitionRig"]
    walk = bpy.data.actions["Walk"]
    slot = resolve_action_slot(walk, None)
    flipped = 0
    for fc in slot_fcurves(walk, slot):
        if fc.data_path in (
            'pose.bones["spine"].rotation_quaternion',
            'pose.bones["arm.L"].rotation_quaternion',
        ):
            for kp in fc.keyframe_points:
                kp.co.y = -kp.co.y
                kp.handle_left.y = -kp.handle_left.y
                kp.handle_right.y = -kp.handle_right.y
            fc.update()
            flipped += 1
    assert flipped == 8, flipped
    q_source = tmp / "source_qflip.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(q_source), compress=False)
    q_blend = tmp / "walk_run_qflip.blend"
    q_report = _run(q_source, spec_path, q_blend, skip_baseline=True, strict_warnings=True)
    assert q_report["status"] == "ok" and q_report["passed"], q_report["first_failure"]
    q_selected = q_report["selection"]["selected"]
    assert q_selected["out_frame"] == selection["selected"]["out_frame"]
    assert q_selected["in_frame"] == selection["selected"]["in_frame"]
    assert abs(q_selected["total_score"] - selection["selected"]["total_score"]) < 1e-4
    assert q_report["transition_action"]["root_trajectory"] == report["transition_action"]["root_trajectory"]
    return 1


def _test_slip_and_missing_surface(source: Path, tmp: Path) -> int:
    slip_spec = _write_spec(tmp / "slip.json", _load_spec("slip_bad_blend.json"))
    slip = _verify_preauthored(source, slip_spec, "SlipBlend")
    assert slip["status"] == "fail" and slip["passed"] is False
    # The original fixture has matching endpoint poses but its right shin
    # reverses velocity at handoff. F04 must not hide this extra failure.
    assert [(f["seam"], f["target"], f["code"]) for f in slip["seam_failures"]] == [
        ("transition_to_incoming", "shin.R", "seam_linear_velocity_step")]
    assert .34 < slip["seam_failures"][0]["measured"] < .36
    assert [row["code"] for row in slip["interior_contact_failures"]] == ["surface_drift"]
    first = slip["first_failure"]
    assert first["code"] == "surface_drift" and first["check"] == "surface_contact"
    assert first["phase"] == "transition" and first["target"] == "left_foot_plant"
    assert first["measured"] > first["threshold"] == 20.0 and first["units"] == "mm"
    worst = slip["worst_instant"]
    assert worst["code"] == "surface_drift" and worst["measured"] > worst["threshold"] == 20.0
    assert worst["ratio"] > 1.0 and worst["phase"] == "transition"
    for seam_name, metrics in slip["seams"].items():
        for metric, row in metrics.items():
            if seam_name == "transition_to_incoming" and metric == "bone_linear_velocity_step":
                assert row["violated"] and row["threshold"] == .25
                continue
            assert row["violated"] is False, (seam_name, metric, row)
            assert row["measured"] <= row["threshold"], (seam_name, metric, row)

    # Separately isolate contact slip with *all* seam velocities intact.
    import bpy

    clean = tmp / "slip_control.blend"
    assert _run(source, slip_spec, clean, skip_baseline=True)["passed"]
    _open(clean)
    action = bpy.data.actions["slip_bad_blend_transition"]
    bag = action.layers[0].strips[0].channelbag(action.slots[0])
    lateral = next(fc for fc in bag.fcurves
                   if fc.data_path == 'pose.bones["foot.L"].location' and fc.array_index == 0)
    for key in lateral.keyframe_points:
        if 2 < key.co.x < 13:
            key.co.y += .08 * math.sin(math.pi * (key.co.x - 2) / 11)**2
    lateral.update()
    isolated = tmp / "interior_only.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(isolated))
    interior = _verify_preauthored(isolated, slip_spec, "slip_bad_blend_transition")
    assert not interior["seam_failures"] and not interior["unverified"]
    assert [f["code"] for f in interior["failures"]] == ["surface_drift"], interior["failures"]
    assert interior["worst_instant"]["measured"] > 79

    missing_spec = _write_spec(tmp / "missing_surface.json", _load_spec("missing_surface.json"))
    missing = _run(source, missing_spec, tmp / "missing_surface.blend")
    assert missing["status"] == "error" and missing["passed"] is False
    assert missing["first_failing_stage"] == "saved_result"
    assert missing["first_failure"]["code"] == "missing_surface_object"
    saved = missing["saved_result"]
    assert saved["status"] == "unverified" and saved["passed"] is False
    assert saved["failures"] == []
    assert missing["stages"]["saved_result"]["status"] == "unverified"
    assert missing["stages"]["source_selection"]["status"] == "pass"
    blocking = [row for row in saved["unverified"] if row["code"] == "missing_surface_object"]
    assert len(blocking) == 1 and blocking[0]["required"] is True
    assert any(row["code"] == "missing_surface_object" and row["required"] is True
               for row in missing["unverified"])
    assert "MissingContactFloor" in missing["first_failure"]["message"]
    assert missing["baseline_comparison"]["naive_passed"] is False
    assert missing["baseline_comparison"]["naive_first_failure"]["code"] == "missing_surface_object"
    stale = _load_spec("missing_surface.json")
    stale["contacts"][0]["surface"].update(object="TransitionBody", topology_sha256="0" * 64,
                                           vertex_indices=[0, 1, 2])
    result = _preflight(source, stale, tmp, "stale_mesh")
    assert result["saved_result"]["status"] == "unverified", result.get("first_failure")
    assert result["first_failure"]["code"] == "stale_surface_mapping"
    short = _load_spec("idle_to_walk.json")
    short["outgoing"]["window"] = {"frame_start": 0, "frame_end": 0}
    result = _preflight(source, short, tmp, "no_tail")
    assert result["first_failing_stage"] == "source_selection" and not result["saved_result"]
    assert result["first_failure"]["code"] == "no_compatible_window"
    assert "insufficient_transition_samples" in result["selection"]["rejected_candidates"][0]["reasons"][0]
    assert not (tmp / "no_tail_out.blend").exists()
    return 1


def _test_fractional_clock(source: Path, tmp: Path) -> int:
    import bpy

    _open(source)
    scene = bpy.context.scene
    scene.render.fps = 30
    scene.render.fps_base = 1.001
    frac_source = tmp / "source_frac.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(frac_source), compress=False)

    spec = _load_spec("idle_to_walk.json")
    spec["spec_id"] = "idle_to_walk_fractional"
    spec["outgoing"]["window"] = {"frame_start": 40.5, "frame_end": 45.5}
    spec["incoming"]["window"] = {"frame_start": 0.0, "frame_end": 5.5}
    spec["search"] = {"outgoing_step_frames": 0.5, "incoming_step_frames": 0.5, "max_window_pairs": 256}
    spec["duration_s"] = 0.5
    spec["output"] = {"action_name": "Idle_to_Walk_Frac"}
    spec_path = _write_spec(tmp / "idle_to_walk_frac.json", spec)
    report = _run(frac_source, spec_path, tmp / "idle_walk_frac.blend",
                  skip_baseline=True, strict_warnings=True)
    assert report["status"] == "ok" and report["passed"], report["first_failure"]
    effective = 30.0 / 1.001
    assert report["clock"]["fps_int"] == 30
    assert abs(report["clock"]["fps_base"] - 1.001) < 1e-6
    assert abs(report["clock"]["fps_effective"] - effective) < 1e-5
    expected_frames = 0.5 * effective
    action_info = report["transition_action"]
    assert abs(action_info["duration_frames"] - expected_frames) < 1e-5
    assert abs(action_info["duration_s"] - 0.5) < 1e-8
    key_frames = action_info["key_frames"]
    assert abs(key_frames[-1] - expected_frames) < 1e-4
    assert any(abs(f - round(f)) > 1e-4 for f in key_frames[1:-1]), key_frames[:4]
    selection = report["selection"]
    assert selection["candidates"]["outgoing_frames"] == 11
    assert selection["candidates"]["incoming_frames"] == 12
    assert selection["candidates"]["total_pairs"] == 132
    assert selection["candidates"]["evaluated_pairs"] == 132
    assert selection["candidates"]["truncated"] is False
    selected = selection["selected"]
    assert abs(selected["out_frame"] * 2.0 - round(selected["out_frame"] * 2.0)) < 1e-6
    assert 40.5 <= selected["out_frame"] <= 45.5
    assert 0.0 <= selected["in_frame"] <= 5.5
    saved = report["saved_result"]
    assert saved["passed"] and saved["status"] == "pass"
    assert abs(saved["clock"]["fps_base"] - 1.001) < 1e-6
    assert abs(saved["clock"]["fps_effective"] - effective) < 1e-5
    assert abs(saved["clock"]["duration_s"] - 0.5) < 1e-8
    assert saved["seams"]["outgoing_to_transition"]["root_jump"]["measured"] <= 1.0
    assert saved["seams"]["transition_to_incoming"]["root_jump"]["measured"] <= 1.0
    assert saved["contacts"]["left_foot_plant"]["passed"] is True
    return 1


def _test_turn_and_travel_alignment(source: Path, tmp: Path) -> int:
    import bpy

    from shared.motion_constraints import quat_from_axis_angle_xyzw, quat_mul_xyzw
    from shared.transition_blender import (
        author_action,
        resolve_action_slot,
        root_world_to_basis,
        sample_action_states,
    )
    from shared.transition_math import rotate_about_axis, wrap_deg

    _open(source)
    rig = bpy.data.objects["TransitionRig"]
    walk = bpy.data.actions["Walk"]
    slot = resolve_action_slot(walk, None)
    bones = [pb.name for pb in rig.pose.bones]
    frames = [float(i) for i in range(31)]
    walk_states = sample_action_states(
        rig, walk, slot, frames, bones=bones, root_bone="root",
    )
    global_yaw = 25.0
    offset_target = (1.5, -0.75, 0.2)
    keys = []
    for frame in frames:
        st = walk_states[frame]
        rel_yaw = 2.0 * frame
        extra_pos = (0.03 * frame, 0.01 * frame, 0.0)
        q_rel = quat_mul_xyzw(quat_from_axis_angle_xyzw((0.0, 0.0, 1.0), rel_yaw), st["root_quat"])
        p_rel = tuple(st["root_pos"][k] + extra_pos[k] for k in range(3))
        q_global = quat_mul_xyzw(
            quat_from_axis_angle_xyzw((0.0, 0.0, 1.0), global_yaw), q_rel,
        )
        rotated = rotate_about_axis(p_rel, "Z", global_yaw)
        p_global = tuple(offset_target[k] + rotated[k] for k in range(3))
        row = {"root": root_world_to_basis(
            rig, "root", p_global, q_global, scale=st["root_basis"]["scale"],
        )}
        for bone in bones:
            if bone != "root":
                row[bone] = st["basis"][bone]
        keys.append((frame, row))
    authored = author_action(rig, "WalkTurn", keys, frame_start=0.0, frame_end=30.0)
    assert authored["action_name"] == "WalkTurn" and authored["keys_per_channel"] == 31

    spec = _load_spec("idle_to_walk.json")
    spec["spec_id"] = "idle_to_turn"
    spec["contacts"] = []
    spec["incoming"]["action"] = "WalkTurn"
    spec["incoming"]["window"] = {"frame_start": 5, "frame_end": 10}
    spec["incoming"]["phase_markers"] = [
        {"frame": 0, "phase": "turn_start"},
        {"frame": 5, "phase": "turn_mid"},
        {"frame": 10, "phase": "turn_end"},
        {"frame": 20, "phase": "turn_late"},
        {"frame": 30, "phase": "turn_end"},
    ]
    spec["duration_s"] = 0.5
    spec["output"] = {"action_name": "Idle_to_TurnWalk"}
    spec_path = _write_spec(tmp / "idle_to_turn.json", spec)
    turn_source = tmp / "source_turn.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(turn_source), compress=False)
    report = _run(turn_source, spec_path, tmp / "idle_turn.blend", skip_baseline=True)
    assert report["status"] == "ok" and report["passed"], report["first_failure"]
    selection = report["selection"]["selected"]
    sel_in = selection["in_frame"]
    sel_out = selection["out_frame"]
    assert 5.0 <= sel_in <= 10.0 and 40.0 <= sel_out <= 60.0
    assert abs(wrap_deg(selection["heading_delta_deg"] - (global_yaw + 2.0 * sel_in))) < 1e-3
    alignment = report["transition_action"]["alignment"]
    assert abs(wrap_deg(alignment["yaw_deg"] - (-global_yaw))) < 1e-4
    assert abs(wrap_deg(alignment["anchor_heading_deg"] - global_yaw)) < 1e-4
    assert abs(wrap_deg(alignment["target_heading_deg"] - 0.0)) < 1e-4
    trajectory = report["transition_action"]["root_trajectory"]
    start = trajectory[0]
    end = trajectory[-1]
    expected_heading = wrap_deg(2.0 * sel_in)
    assert abs(wrap_deg(end["root_heading_deg"] - expected_heading)) < 0.01, (end, expected_heading)
    p_walk_anchor = walk_states[0.0]["root_pos"]
    p_walk_sel = walk_states[sel_in]["root_pos"]
    expected_end = [
        start["root_position_m"][k]
        + (p_walk_sel[k] - p_walk_anchor[k])
        + (0.03 * sel_in if k == 0 else 0.01 * sel_in if k == 1 else 0.0)
        for k in range(3)
    ]
    for k in range(3):
        assert abs(end["root_position_m"][k] - expected_end[k]) < 2e-4, (k, end, expected_end)
    saved = report["saved_result"]
    assert saved["passed"] and saved["status"] == "pass"
    assert saved["seams"]["outgoing_to_transition"]["heading"]["measured"] <= 0.5
    assert saved["seams"]["transition_to_incoming"]["heading"]["measured"] <= 0.5
    assert saved["seams"]["outgoing_to_transition"]["root_jump"]["measured"] <= 1.0
    assert saved["seams"]["transition_to_incoming"]["root_jump"]["measured"] <= 1.0
    return 1


def _test_preflight_and_collisions(source: Path, tmp: Path) -> int:
    import bpy

    base = _load_spec("idle_to_walk.json")
    cases = []

    spec = copy.deepcopy(base)
    spec["armature_name"] = "NoSuchRig"
    cases.append(("missing_armature", spec, "missing_armature"))
    spec = copy.deepcopy(base)
    spec["outgoing"]["action"] = "NoSuchAction"
    cases.append(("missing_action", spec, "missing_action"))
    spec = copy.deepcopy(base)
    spec["outgoing"]["slot"] = "NoSuchSlot"
    cases.append(("missing_slot", spec, "missing_slot"))
    spec = copy.deepcopy(base)
    spec["bone_map"].pop("head")
    cases.append(("unmapped_bones", spec, "unmapped_bones"))
    spec = copy.deepcopy(base)
    spec["outgoing"]["window"] = {"frame_start": 0, "frame_end": 99}
    cases.append(("window_out_of_range", spec, "window_out_of_range"))
    spec = copy.deepcopy(base)
    spec["incoming"]["phase_markers"][-1]["frame"] = 99
    cases.append(("marker_out_of_range", spec, "marker_out_of_range"))
    spec = copy.deepcopy(base)
    spec["output"] = {"action_name": "Idle"}
    cases.append(("existing_action_name", spec, "output_collision"))
    for name, spec, code in cases:
        report = _preflight(source, spec, tmp, name)
        assert report["status"] == "error" and not report["passed"], (name, report)
        assert report["first_failure"]["code"] == code, (name, report["first_failure"])
        assert report["first_failing_stage"] == "preflight", (name, report["first_failing_stage"])

    # Ambiguous armature without an explicit name.
    _open(source)
    extra_rig = bpy.data.objects.new("ExtraRig", bpy.data.armatures.new("ExtraRigData"))
    bpy.context.scene.collection.objects.link(extra_rig)
    spec = copy.deepcopy(base)
    spec.pop("armature_name")
    report = _run_open(_write_spec(tmp / "ambiguous_armature.json", spec),
                       tmp / "ambiguous_armature_out.blend", skip_baseline=True)
    assert report["first_failure"]["code"] == "ambiguous_armature", report["first_failure"]
    assert not (tmp / "ambiguous_armature_out.blend").exists()

    # Active constraint on the root cannot be evaluated without double evaluation.
    _open(source)
    rig = bpy.data.objects["TransitionRig"]
    con = rig.pose.bones["root"].constraints.new("LIMIT_LOCATION")
    con.influence = 1.0
    root_spec_path = _write_spec(tmp / "root_constraint.json", copy.deepcopy(base))
    report = _run_open(root_spec_path, tmp / "root_constraint_out.blend", skip_baseline=True)
    assert report["first_failure"]["code"] == "unsupported_root_constraint", report["first_failure"]

    # Output collisions: existing output, source overwrite, fbx/blend aliasing.
    _open(source)
    existing = tmp / "already_there.blend"
    existing.write_text("occupied", encoding="utf-8")
    spec_path = _write_spec(tmp / "collision_spec.json", base)
    report = _run(source, spec_path, existing, skip_baseline=True)
    assert report["first_failure"]["code"] == "output_collision", report["first_failure"]
    report = _run(source, spec_path, source, skip_baseline=True)
    assert report["first_failure"]["code"] == "output_collision", report["first_failure"]
    same = tmp / "same_output.blend"
    report = _run(source, spec_path, same, skip_baseline=True, out_fbx=str(same))
    assert report["first_failure"]["code"] == "output_collision", report["first_failure"]
    assert not same.exists()
    preview = tmp / "occupied_preview"
    preview.mkdir()
    sentinel = preview / "preview.json"
    sentinel.write_text("keep", encoding="utf-8")
    report = _run(source, spec_path, same, preview_dir=str(preview))
    assert report["first_failure"]["code"] == "output_collision"
    assert sentinel.read_text() == "keep" and not same.exists()
    report = _run(source, spec_path, same, preview_dir=str(preview), skip_baseline=True)
    assert report["first_failure"]["code"] == "baseline_required"
    from tests.test_bpy_motion import _synthetic_profile

    profile = _synthetic_profile()
    limits = tmp / "limits.json"
    report = _run(source, spec_path, same, joint_limits=str(_write_spec(limits, profile)))
    assert report["first_failure"]["code"] == "armature_name_mismatch"
    profile["rig_pin"] = {"armature_name": "TransitionRig", "bone_count": 11}
    knee = profile["joints"]["knee_L"]
    knee.update(parent_bone="thigh.L", child_bone="shin.L")
    knee["axes"][0].update(component="swing_x", sign=-1.0, working_range_deg=[0, 1], outer_bound_deg=[0, 2])
    profile["joints"] = {"knee_L": knee}
    report = _run(source, spec_path, same, joint_limits=str(_write_spec(limits, profile)))
    assert not report["passed"] and report["saved_result"]["joint_limits"]["failures"], report.get("first_failure")
    assert report["first_failure"]["code"] == "outer_bound_exceeded", report["first_failure"]

    # Required contact whose bone is never in the declared support phases is impossible.
    spec = _load_spec("idle_to_walk.json")
    spec["spec_id"] = "impossible_support"
    for marker in spec["incoming"]["phase_markers"]:
        marker["support"] = ["foot.R"]
    spec_path = _write_spec(tmp / "impossible_support.json", spec)
    no_support_out = tmp / "impossible_out.blend"
    report = _run(source, spec_path, no_support_out, skip_baseline=True)
    assert report["status"] == "error" and not report["passed"]
    assert report["first_failing_stage"] == "source_selection"
    assert report["first_failure"]["code"] == "no_compatible_window", report["first_failure"]
    assert report["selection"]["selected"] is None
    assert report["selection"]["compatible_candidates"] == 0
    assert report["selection"]["rejected_total"] > 0
    assert not no_support_out.exists()
    assert bpy.app.version >= (5, 2)
    return 1


def _test_cli_smoke(source: Path, tmp: Path) -> int:
    import bpy

    spec_path = _write_spec(tmp / "cli_idle_walk.json", _load_spec("idle_to_walk.json"))
    out_blend = tmp / "cli_idle_walk.blend"
    artifact = tmp / "cli_idle_walk_result.json"
    host = shutil.which("python3") or sys.executable
    cmd = [
        host, str(RUN), "transition",
        "--blend", str(source),
        "--blender", bpy.app.binary_path,
        "--transition-spec", str(spec_path),
        "--out-blend", str(out_blend),
        "--skip-baseline",
        "--result-json", str(artifact),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    assert artifact.is_file(), (proc.returncode, proc.stderr, proc.stdout[-3000:])
    report = json.loads(artifact.read_text(encoding="utf-8"))
    assert proc.returncode == 0, (proc.returncode, report.get("first_failure"), proc.stderr[-2000:])
    assert report["status"] == "ok" and report["passed"], report.get("first_failure")
    assert report["selection"]["selected"]["out_frame"] == 45.0
    assert report["selection"]["selected"]["in_frame"] == 0.0
    assert out_blend.is_file() and out_blend.stat().st_size > 0
    before = _sha(source)
    collision = subprocess.run([*cmd[:-1], str(source)], capture_output=True, text=True, timeout=30)
    assert collision.returncode == 2 and "new --result-json" in collision.stderr
    assert _sha(source) == before
    return 1


def run():
    from examples.transition.build_fixture import build_scene

    passed = 0
    with tempfile.TemporaryDirectory(prefix="bak_transition_") as folder:
        tmp = Path(folder)
        source = tmp / "source.blend"
        info = build_scene(source)
        assert info["rig"] == "TransitionRig"
        passed += _test_idle_to_walk(source, tmp)
        passed += _test_walk_to_run_and_quaternion_sign(source, tmp)
        passed += _test_slip_and_missing_surface(source, tmp)
        passed += _test_fractional_clock(source, tmp)
        passed += _test_turn_and_travel_alignment(source, tmp)
        passed += _test_preflight_and_collisions(source, tmp)
        passed += _test_cli_smoke(source, tmp)
    return {"status": "ok", "tests_passed": passed}
