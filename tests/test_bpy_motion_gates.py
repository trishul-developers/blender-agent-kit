"""Fail-closed motion audit regressions through the supported runner."""
from __future__ import annotations

import copy
import math
import tempfile
from pathlib import Path

from shared import motion_verify as mv
from tests.test_bpy_motion import _build_synthetic_rig_and_mesh, _ensure_clip_action, _synthetic_profile
from tests.test_bpy_surfaces import _cli, _export, _pose, _scene, _write


def _spec(**clip):
    return {
        "schema_version": "1.0", "spec_id": "audit_fixture",
        "clips": [{"name": "Placement", "type": "one_shot", "frame_start": 1, "frame_end": 3, **clip}],
    }


def run():
    import bpy
    from mathutils import Quaternion

    count = 0
    with tempfile.TemporaryDirectory(prefix="bak_motion_gates_") as folder:
        path = Path(folder)
        motion_file = path / "motion.json"
        profile_file = path / "limits.json"
        profile = _synthetic_profile()
        _write(profile_file, profile)

        def evaluate(spec, **kwargs):
            return mv.run(motion_spec=_write(motion_file, spec), **kwargs)

        def check_code(report, code):
            first = report["first_failure"]
            assert not report["passed"] and first["code"] == code, first

        bpy.ops.wm.read_factory_settings(use_empty=True)
        rc, report = _cli(["motion", "--joint-limits", str(profile_file), "--strict-warnings"], path / "empty.json")
        assert rc == 1
        check_code(report, "missing_armature")
        fixture = _write(path / "fixtures.json", {"cases": [
            {"joint": "knee_L", "delta_q_blender_xyzw": [0, 0, 0, 1], "expected_status": "pass"}
        ]})
        rc, report = _cli(["motion", "--joint-limits", str(profile_file), "--fixtures", fixture, "--fixtures-only"],
                          path / "fixture.json")
        assert rc == 0 and report["verification_mode"] == "fixtures_only" and report["source_report"] is None, report
        for key, value in (("sample_step", "bad"), ("sample_rate_hz", False), ("frame_end", 0)):
            bad = evaluate(_spec(**{key: value}))
            check_code(bad, "invalid_motion_input")
        broken = copy.deepcopy(profile)
        broken["evaluation_rules"]["uncalibrated_policy"] = "bad"
        bad = mv.run(joint_limits=_write(path / "bad_profile.json", broken))
        check_code(bad, "invalid_motion_input")
        count += 1

        points = [(0, 0, 0), (.1, 0, 0), (0, .1, 0)]
        faces = [(0, 1, 2)]
        scene, rig, _ = _scene(points, faces, [_pose(1), _pose(3)])
        check_code(mv.run(joint_limits=str(profile_file)), "missing_armature")
        other = bpy.data.objects.new("OtherRig", rig.data.copy())
        scene.collection.objects.link(other)
        check_code(evaluate(_spec()), "ambiguous_armature")
        scene.collection.objects.unlink(other)
        spec = _spec()
        spec["armature_name"] = rig.name
        check_code(evaluate(spec, joint_limits=str(profile_file)), "conflicting_armatures")
        check_code(evaluate(_spec(require_non_frozen=True)), "frozen_action")
        assert evaluate(_spec(require_non_frozen=False))["passed"]
        for opts in (
            {"entry_ref": {"clip": "missing", "frame": 1}},
            {"exit_ref": {"clip": "Placement", "frame": 3.01}},
            {"prefix_match": {"primary_clip": "missing", "interrupt_frame": 2}},
            {"prefix_match": {"primary_clip": "Placement", "interrupt_frame": 1, "handoff_frame": 2}},
            {"prefix_match": {"primary_clip": "Placement", "interrupt_frame": 2, "handoff_clip": "missing"}},
        ):
            bad = evaluate(_spec(**opts), strict_warnings=True)
            check_code(bad, "continuity_reference_unverified")
            assert bad["clips"]["Placement"]["status"] == "unverified"
        ref = _spec(entry_ref={"clip": "Placement", "frame": 1.125}, sample_step=2)
        assert evaluate(ref)["passed"]
        count += 1

        # Coarse grid would have previously skipped the entire loaded window.
        _scene(points, faces, [_pose(1), _pose(1.125, (0, 0, .04)), _pose(1.25, (0, 0, .04)), _pose(3)])
        spec = _spec(sample_step=2, contacts=[{"contact_id": "plant", "loaded_intervals": [[1.13, 1.14]]}])
        spec["contacts"] = [{"id": "plant", "source_type": "bone", "bone": "driver"}]
        check_code(evaluate(spec), "contact_float")
        spec["clips"][0]["contacts"][0]["loaded_intervals"] = [[4, 5]]
        check_code(evaluate(spec), "invalid_motion_input")
        _scene(points, faces, [_pose(1), _pose(3, (.05, 0, 0))])
        spec["clips"][0]["contacts"][0].update(loaded_intervals=[[1, 3]], allow_pivot=True)
        check_code(evaluate(spec), "contact_slip")
        spec["clips"][0]["contacts"][0]["pivot_point_bone"] = "absent"
        check_code(evaluate(spec), "contact_interval_unverified")
        count += 1

        # Real 120 Hz keys with unchanged 24 fps scene and endpoint 28.2.
        poses = [_pose(1 + i / 5, (i * .008, 0, 0), angle=i * math.pi / 272) for i in range(137)]
        _scene(points, faces, poses, uniform=2)
        spec = _spec(frame_end=28.2, sample_rate_hz=120, type="loop", travel_m=[2.176, 0, 0],
                     infer_root_turn=True, require_non_frozen=True)
        report = evaluate(spec)
        c = report["clips"]["Placement"]
        assert report["passed"] and c["frames_evaluated"] == 137 and c["duration_s"] == round(136 / 120, 9), report["first_failure"]
        assert abs(c["continuity"]["expected_turn_deg"] - 90) < 1e-4
        spec["clips"][0]["turn_deg"] = 0
        check_code(evaluate(spec), "loop_wrap_pose")
        count += 1

        # Equal speed in opposite directions is a velocity discontinuity.
        _scene(points, faces, [_pose(1), _pose(2, (.04, 0, 0)), _pose(3)])
        spec = _spec(tolerances={"max_linear_velocity_step_m_s": 1.4})
        check_code(evaluate(spec), "linear_velocity_step")
        spec["clips"][0]["tolerances"] = {"review_linear_velocity_m_s": .5}
        assert evaluate(spec)["passed"]
        check_code(evaluate(spec, strict_warnings=True), "review_abrupt_linear_motion")
        rig = bpy.data.objects["ExampleRig"]
        bone = rig.pose.bones["driver"]
        bone.scale = (1, 2, 1)
        for frame in (1, 3):
            bone.keyframe_insert("scale", frame=frame)
        check_code(evaluate(_spec()), "segment_length_drift")
        rig.scale = (2, 1, 1)
        bpy.context.view_layer.update()
        check_code(evaluate(_spec()), "unsupported_rig_transform")
        count += 1

        rig = _build_synthetic_rig_and_mesh()
        bpy.context.scene.render.fps = 30
        def set_hinge(degrees):
            return lambda r, _: setattr(r.pose.bones["shin_L"], "rotation_quaternion",
                                        Quaternion((0, 0, 1), math.radians(degrees)))

        _ensure_clip_action(rig, "Placement", 1, 3, set_hinge(45))
        profile["joints"]["knee_L"]["axes"][0]["working_range_deg"] = [4, 138]
        _write(profile_file, profile)
        assert evaluate(_spec(), joint_limits=str(profile_file), strict_warnings=True)["passed"]
        check_code(evaluate(_spec(requested_joints=["absent"]), joint_limits=str(profile_file)), "uncalibrated_joint")
        top = _spec()
        top["joint_limits_checks"] = {"enabled": True, "requested_joints": ["absent"]}
        check_code(evaluate(top, joint_limits=str(profile_file)), "uncalibrated_joint")
        top["joint_limits_checks"]["enabled"] = False
        check_code(evaluate(top, joint_limits=str(profile_file)), "conflicting_joint_checks")
        pending = copy.deepcopy(profile)
        pending["joints"]["knee_L"]["calibration_status"] = "uncalibrated"
        assert evaluate(_spec(), joint_limits=_write(profile_file, pending), strict_warnings=True)["passed"]
        pending["evaluation_rules"]["uncalibrated_policy"] = "error"
        check_code(evaluate(_spec(), joint_limits=_write(profile_file, pending)), "uncalibrated_joint")
        for frame in (1, 2, 3):
            set_hinge(142)(rig, frame)
            rig.pose.bones["shin_L"].keyframe_insert("rotation_quaternion", frame=frame)
        p = copy.deepcopy(profile)
        p["evaluation_rules"]["working_breach_severity"] = "fail"
        check_code(evaluate(_spec(), joint_limits=_write(profile_file, p)), "working_range_exceeded")
        for frame in (1, 2, 3):
            set_hinge(158)(rig, frame)
            rig.pose.bones["shin_L"].keyframe_insert("rotation_quaternion", frame=frame)
        check_code(evaluate(_spec(), joint_limits=_write(profile_file, profile)), "outer_bound_exceeded")
        p = copy.deepcopy(profile)
        p["evaluation_rules"]["outer_breach_severity"] = "warning"
        assert evaluate(_spec(), joint_limits=_write(profile_file, p))["passed"]
        check_code(evaluate(_spec(), joint_limits=str(profile_file), strict_warnings=True), "outer_bound_exceeded")
        p = copy.deepcopy(profile)
        p["joints"]["knee_L"].update(neutral_mode="explicit_quat",
            neutral_quat_blender_xyzw=[0, 0, math.sin(math.radians(50)), math.cos(math.radians(50))])
        assert evaluate(_spec(), joint_limits=_write(profile_file, p))["passed"]
        count += 1

        # Original and freshly imported skin weights ignore mask and nondeforming groups,
        # but not a genuinely over-budget vertex. Intentional holds survive reimport.
        rig = _build_synthetic_rig_and_mesh()
        a = _ensure_clip_action(rig, "Placement", 1, 3, set_hinge(45))
        mv.stage_nla_actions_safe(rig, [a])
        obj = bpy.data.objects["SyntheticBody"]
        rig.data.bones["hand"].use_deform = False
        for name in ("Mask", "hand"):
            obj.vertex_groups.new(name=name).add([0], 1, "REPLACE")
        obj.modifiers[0].vertex_group = "Mask"
        profile["rig_pin"]["max_bone_weights"] = 2
        assert mv.run(joint_limits=_write(profile_file, profile))["passed"]
        # Standard FBX does not preserve the authored non-deform flag. Do not
        # export this unrelated group as a real FBX skin cluster.
        obj.vertex_groups.remove(obj.vertex_groups["hand"])
        blend, fbx = path / "weight.blend", path / "weight.fbx"
        bpy.ops.wm.save_as_mainfile(filepath=str(blend))
        _export(fbx, rig)
        spec = _spec(require_non_frozen=False)
        spec["fbx_roundtrip"] = {"max_bone_weights": 2, "expected_fittings": ["FIT_Mount"]}
        rc, control = _cli(["motion", "--blend", str(blend), "--motion-spec", _write(motion_file, spec), "--fbx", str(fbx)],
                           path / "weight_ok.json")
        assert rc == 0 and control["fbx_roundtrip"]["max_bone_weights_per_vertex"] == 2, control["first_failure"]
        obj.vertex_groups.new(name="upper_arm").add([0], .1, "REPLACE")
        _export(fbx, rig)
        rc, bad = _cli(["motion", "--blend", str(blend), "--motion-spec", str(motion_file), "--fbx", str(fbx)],
                      path / "weight_bad.json")
        assert rc == 1
        check_code(bad, "max_bone_weights_exceeded")
        count += 1
    return {"status": "ok", "tests_passed": count}
