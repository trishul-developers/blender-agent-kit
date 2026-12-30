"""Tier 2 headless Blender 5.2 tests for motion validation and rigged FBX round-trip.

Uses a 100% synthetic procedural articulated rig built in memory (zero private asset data).
"""
from __future__ import annotations

import json
import math
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from shared import motion_constraints as mc, motion_verify as mv

KIT_ROOT = Path(__file__).resolve().parents[1]
ENTRY_SCRIPT = KIT_ROOT / "skills" / "core" / "blender-core" / "scripts" / "run.py"


def _build_synthetic_rig_and_mesh():
    import bpy

    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.render.fps = 30
    scene.render.fps_base = 1.0

    arm_data = bpy.data.armatures.new("SyntheticRig_Data")
    rig = bpy.data.objects.new("SyntheticRig", arm_data)
    scene.collection.objects.link(rig)
    bpy.context.view_layer.objects.active = rig
    rig.select_set(True)

    bpy.ops.object.mode_set(mode="EDIT")
    eb = arm_data.edit_bones

    def add_bone(name, head, tail, parent=None, connected=False):
        b = eb.new(name)
        b.head = head
        b.tail = tail
        b.roll = 0.0
        if parent is not None:
            b.parent = parent
            b.use_connect = connected
        return b

    pelvis = add_bone("pelvis", (0.0, 0.0, 1.0), (0.0, 0.0, 1.2))
    upper_arm = add_bone("upper_arm", (0.2, 0.0, 1.0), (0.5, 0.0, 1.0), pelvis)
    forearm_a = add_bone("forearm_a", (0.5, 0.0, 1.0), (0.65, 0.0, 1.0), upper_arm, connected=True)
    forearm_b = add_bone("forearm_b", (0.65, 0.0, 1.0), (0.8, 0.0, 1.0), forearm_a, connected=True)
    add_bone("hand", (0.8, 0.0, 1.0), (0.95, 0.0, 1.0), forearm_b, connected=True)
    thigh_l = add_bone("thigh_L", (0.1, 0.0, 1.0), (0.1, 0.0, 0.5), pelvis)
    shin_l = add_bone("shin_L", (0.1, 0.0, 0.5), (0.1, 0.0, 0.05), thigh_l, connected=True)
    add_bone("foot_L", (0.1, 0.0, 0.05), (0.1, -0.15, 0.0), shin_l, connected=True)
    bpy.ops.object.mode_set(mode="OBJECT")

    for pb in rig.pose.bones:
        pb.rotation_mode = "QUATERNION"

    # Generic fitting empty parented to armature object (matching FBX fitting check).
    fit = bpy.data.objects.new("FIT_Mount", None)
    scene.collection.objects.link(fit)
    fit.parent = rig

    # Simple skinned mesh (max 2 bone weights per vertex <= 4).
    bpy.ops.mesh.primitive_cube_add(size=0.2, location=(0.1, 0.0, 0.1))
    mesh_obj = bpy.context.object
    mesh_obj.name = "SyntheticBody"
    vg_pelvis = mesh_obj.vertex_groups.new(name="pelvis")
    vg_foot = mesh_obj.vertex_groups.new(name="foot_L")
    for v in mesh_obj.data.vertices:
        vg_pelvis.add([v.index], 0.3, "REPLACE")
        vg_foot.add([v.index], 0.7, "REPLACE")
    mod = mesh_obj.modifiers.new(name="Armature", type="ARMATURE")
    mod.object = rig
    mesh_obj.parent = rig

    return rig


def _synthetic_profile() -> dict:
    return {
        "schema_version": "1.0",
        "profile_id": "synthetic_bpy_limits",
        "units": {"length": "m", "time": "s", "angle": "deg", "angular_velocity": "deg/s"},
        "rig_pin": {
            "armature_name": "SyntheticRig",
            "bone_count": 8,
            "fittings": ["FIT_Mount"],
            "max_bone_weights": 4,
        },
        "coordinate_conversion": {
            "blender_handedness": "right_handed",
            "blender_world_axes": {"left": "+X", "forward": "-Y", "up": "+Z"},
            "unity_handedness": "left_handed",
            "unity_world_axes": {"right": "+X", "up": "+Y", "forward": "+Z"},
            "quaternion_order": "xyzw",
            "world_pos_matrix_C": [[-1, 0, 0], [0, 0, 1], [0, -1, 0]],
            "bone_local_polar_matrix_S": [[-1, 0, 0], [0, 1, 0], [0, 0, 1]],
            "bone_local_axial_matrix_negS": [[1, 0, 0], [0, -1, 0], [0, 0, -1]],
        },
        "evaluation_rules": {
            "uncalibrated_policy": "report_unverified",
            "shortest_path_quaternions": True,
            "working_breach_severity": "warning",
            "outer_breach_severity": "fail",
        },
        "joints": {
            "knee_L": {
                "parent_bone": "thigh_L",
                "child_bone": "shin_L",
                "measure_type": "hinge_from_straight",
                "neutral_mode": "straight_limb",
                "calibration_status": "calibrated",
                "axes": [
                    {
                        "name": "flexion",
                        "component": "swing_z",
                        "sign": 1.0,
                        "working_range_deg": [0.0, 135.0],
                        "outer_bound_deg": [0.0, 150.0],
                    }
                ],
            },
            "forearm_twist": {
                "parent_bone": "upper_arm",
                "child_bone": "forearm_b",
                "twist_bones": ["forearm_a", "forearm_b"],
                "measure_type": "distributed_twist_y",
                "neutral_mode": "bind_pose",
                "calibration_status": "calibrated",
                "axes": [
                    {
                        "name": "pronation",
                        "component": "twist_y_distributed",
                        "sign": 1.0,
                        "working_range_deg": [-80.0, 80.0],
                        "outer_bound_deg": [-95.0, 95.0],
                    }
                ],
                "max_single_segment_twist_deg": {"working": 55.0, "outer": 65.0},
            },
            "wrist": {
                "parent_bone": "forearm_b",
                "child_bone": "hand",
                "measure_type": "swing_twist_coupled_ellipse",
                "neutral_mode": "bind_pose",
                "calibration_status": "calibrated",
                "axes": [
                    {
                        "name": "flexion",
                        "component": "swing_x",
                        "sign": 1.0,
                        "working_range_deg": [-65.0, 65.0],
                        "outer_bound_deg": [-80.0, 80.0],
                    },
                    {
                        "name": "deviation",
                        "component": "swing_z",
                        "sign": 1.0,
                        "working_range_deg": [-22.0, 35.0],
                        "outer_bound_deg": [-30.0, 45.0],
                    },
                ],
                "coupled_envelope": {
                    "type": "elliptic_2d",
                    "axis_a": "flexion",
                    "axis_b": "deviation",
                    "working_semi_axes_deg": {"a_neg": 65.0, "a_pos": 65.0, "b_neg": 22.0, "b_pos": 35.0},
                    "outer_semi_axes_deg": {"a_neg": 80.0, "a_pos": 80.0, "b_neg": 30.0, "b_pos": 45.0},
                },
            },
        },
    }


def _new_action(rig, name: str):
    import bpy

    act = bpy.data.actions.new(name=name)
    act.use_fake_user = True
    if rig.animation_data is None:
        rig.animation_data_create()
    rig.animation_data.use_nla = False
    rig.animation_data.action = act
    return act


def _reset_pose(rig):
    for pb in rig.pose.bones:
        pb.location = (0.0, 0.0, 0.0)
        pb.rotation_quaternion = (1.0, 0.0, 0.0, 0.0)
        pb.scale = (1.0, 1.0, 1.0)


def _key_all(rig, frame: int):
    for pb in rig.pose.bones:
        pb.keyframe_insert(data_path="location", frame=frame)
        pb.keyframe_insert(data_path="rotation_quaternion", frame=frame)


def _quat_axis_wxyz(axis, deg: float):
    from mathutils import Quaternion

    return Quaternion(axis, math.radians(deg))


def _base_motion_spec(clips: list[dict], **extra) -> dict:
    spec = {
        "schema_version": "1.0",
        "spec_id": "synthetic_bpy_motion",
        "armature_name": "SyntheticRig",
        "sample_rate_hz": 30.0,
        "surface_z": 0.0,
        "defaults": {
            "max_slip_mm": 5.0,
            "max_float_mm": 5.0,
            "max_penetration_mm": 3.0,
            "max_segment_length_err_mm": 1.5,
            "max_angular_velocity_deg_s": 720.0,
            "max_angular_accel_step_deg_s": 240.0,
            "max_wrap_pose_deg": 2.0,
            "max_wrap_vel_deg_s": 120.0,
            "max_wrap_contact_mm": 5.0,
        },
        "contacts": [
            {"id": "foot_l_sole", "source_type": "bone", "bone": "foot_L", "bone_point": "tail"}
        ],
        "clips": clips,
    }
    spec.update(extra)
    return spec


def _write_json(path: Path, data: dict) -> str:
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return str(path)


def _ensure_clip_action(rig, name: str, f0: int, f1: int, pose_fn):
    import bpy

    act = _new_action(rig, name)
    for f in range(f0, f1 + 1):
        _reset_pose(rig)
        pose_fn(rig, f)
        _key_all(rig, f)
    # Assign slot cleanly if Blender 5.2 slotted action exists.
    if getattr(act, "slots", None):
        rig.animation_data.action_slot = act.slots[0]
    bpy.context.view_layer.update()
    return act


def run() -> dict:
    import bpy

    passed = 0
    profile = _synthetic_profile()

    with tempfile.TemporaryDirectory(prefix="bak_motion_test_") as tmp:
        tmp_dir = Path(tmp)
        profile_path = _write_json(tmp_dir / "limits.json", profile)

        # ------------------------------------------------------------------
        # Scenario 1: Planted contact slide (25 mm slip during loaded frames)
        # ------------------------------------------------------------------
        rig = _build_synthetic_rig_and_mesh()

        def slide_pose(r, f):
            # Pelvis translates 25 mm along X across frames 0..12 while foot_L is declared loaded.
            # Notice pelvis local +X matches world +X only when mapped; use inverse world delta via matrix.
            dx = 0.025 * (f / 12.0)
            pb = r.pose.bones["pelvis"]
            # pelvis local Y points up (+Z), local X points +X, local Z points -Y.
            pb.location = (dx, 0.0, 0.0)

        _ensure_clip_action(rig, "SlideClip", 0, 12, slide_pose)
        spec_slide = _base_motion_spec([
            {
                "name": "SlideClip",
                "type": "one_shot",
                "phase": "stance",
                "frame_start": 0,
                "frame_end": 12,
                "contacts": [{"contact_id": "foot_l_sole", "loaded_intervals": [[0, 12]]}],
            }
        ])
        res = mv.run(motion_spec=_write_json(tmp_dir / "slide.json", spec_slide), joint_limits=profile_path)
        assert not res["passed"], res
        ff = res["first_failure"]
        assert ff["check"] == "support_slip", ff
        assert ff["clip"] == "SlideClip" and ff["phase"] == "stance", ff
        assert ff["target"] == "foot_l_sole" and ff["units"] == "mm", ff
        assert ff["measured"] > ff["threshold"] == 5.0, ff
        assert ff["frame"] is not None and ff["time_s"] is not None, ff
        passed += 1

        # ------------------------------------------------------------------
        # Scenario 2: Snap (and intended_impacts waiver), reversed hinge,
        #             coupled wrist ellipse breach, excess distributed twist
        # ------------------------------------------------------------------
        # 2a. Snap caught vs intended_impacts waived
        rig = _build_synthetic_rig_and_mesh()

        def snap_pose(r, f):
            deg = 2.0 * f + (15.0 if f >= 10 else 0.0)
            r.pose.bones["upper_arm"].rotation_quaternion = _quat_axis_wxyz((0, 0, 1), deg)

        _ensure_clip_action(rig, "SnapClip", 0, 20, snap_pose)
        spec_snap = _base_motion_spec([
            {"name": "SnapClip", "type": "one_shot", "phase": "swing", "frame_start": 0, "frame_end": 20}
        ])
        res_snap = mv.run(motion_spec=_write_json(tmp_dir / "snap.json", spec_snap))
        assert not res_snap["passed"], res_snap
        assert res_snap["first_failure"]["check"] == "joint_snap", res_snap["first_failure"]
        assert res_snap["first_failure"]["frame"] == 10, res_snap["first_failure"]

        spec_snap_ok = _base_motion_spec(
            [{"name": "SnapClip", "type": "one_shot", "phase": "swing", "frame_start": 0, "frame_end": 20}],
            intended_impacts=[
                {"clip": "SnapClip", "start_frame": 10, "end_frame": 11, "bones": ["upper_arm"], "reason": "strike"}
            ],
        )
        res_waived = mv.run(motion_spec=_write_json(tmp_dir / "snap_ok.json", spec_snap_ok))
        assert res_waived["passed"], res_waived
        assert len(res_waived["intended_impact_events"]) >= 1, res_waived
        passed += 1

        # 2b. Reversed hinge
        rig = _build_synthetic_rig_and_mesh()
        _ensure_clip_action(
            rig,
            "ReverseHinge",
            0,
            6,
            lambda r, f: setattr(r.pose.bones["shin_L"], "rotation_quaternion", _quat_axis_wxyz((0, 0, 1), -12.0)),
        )
        res_rev = mv.run(
            joint_limits=profile_path,
            motion_spec=_write_json(
                tmp_dir / "rev.json",
                _base_motion_spec([{"name": "ReverseHinge", "type": "one_shot", "frame_start": 0, "frame_end": 6}]),
            ),
        )
        assert not res_rev["passed"], res_rev
        assert res_rev["first_failure"]["check"] == "joint_angle", res_rev["first_failure"]
        assert res_rev["first_failure"]["code"] == "reversed_hinge", res_rev["first_failure"]
        passed += 1

        # 2c. Combined wrist ellipse breach (pure XZ swing: flexion=60, deviation=40 -> r_outer=1.163 > 1.0)
        rig = _build_synthetic_rig_and_mesh()
        q_wrist = _quat_axis_wxyz((60.0, 0.0, 40.0), math.hypot(60.0, 40.0))
        _ensure_clip_action(
            rig,
            "WristBreach",
            0,
            6,
            lambda r, f: setattr(r.pose.bones["hand"], "rotation_quaternion", q_wrist),
        )
        res_wrist = mv.run(
            joint_limits=profile_path,
            motion_spec=_write_json(
                tmp_dir / "wrist.json",
                _base_motion_spec([{"name": "WristBreach", "type": "one_shot", "frame_start": 0, "frame_end": 6}]),
            ),
        )
        assert not res_wrist["passed"], res_wrist
        assert res_wrist["first_failure"]["check"] == "joint_angle", res_wrist["first_failure"]
        assert res_wrist["first_failure"]["code"] == "coupled_envelope_breach", res_wrist["first_failure"]
        passed += 1

        # 2d. Excess distributed twist (total > 95 deg AND single segment > 65 deg)
        rig = _build_synthetic_rig_and_mesh()

        def twist_total_pose(r, f):
            r.pose.bones["forearm_a"].rotation_quaternion = _quat_axis_wxyz((0, 1, 0), 55.0)
            r.pose.bones["forearm_b"].rotation_quaternion = _quat_axis_wxyz((0, 1, 0), 55.0)

        _ensure_clip_action(rig, "TwistTotal", 0, 6, twist_total_pose)
        res_twist = mv.run(
            joint_limits=profile_path,
            motion_spec=_write_json(
                tmp_dir / "twist.json",
                _base_motion_spec([{"name": "TwistTotal", "type": "one_shot", "frame_start": 0, "frame_end": 6}]),
            ),
        )
        assert not res_twist["passed"], res_twist
        assert res_twist["first_failure"]["code"] == "outer_bound_exceeded", res_twist["first_failure"]
        assert res_twist["first_failure"]["target"] == "forearm_twist", res_twist["first_failure"]

        def twist_seg_pose(r, f):
            r.pose.bones["forearm_a"].rotation_quaternion = _quat_axis_wxyz((0, 1, 0), 70.0)
            r.pose.bones["forearm_b"].rotation_quaternion = _quat_axis_wxyz((0, 1, 0), 10.0)

        _ensure_clip_action(rig, "TwistSeg", 0, 6, twist_seg_pose)
        res_seg = mv.run(
            joint_limits=profile_path,
            motion_spec=_write_json(
                tmp_dir / "twist_seg.json",
                _base_motion_spec([{"name": "TwistSeg", "type": "one_shot", "frame_start": 0, "frame_end": 6}]),
            ),
        )
        assert not res_seg["passed"], res_seg
        assert res_seg["first_failure"]["code"] == "segment_twist_exceeded", res_seg["first_failure"]
        passed += 1

        # ------------------------------------------------------------------
        # Scenario 3: Bad loop seam (18 deg jump across wrap after travel removed)
        # ------------------------------------------------------------------
        rig = _build_synthetic_rig_and_mesh()

        def bad_loop_pose(r, f):
            # Constant root travel along pelvis local +Z (world -Y).
            # Smooth 18 deg drift across the clip avoids intra-clip snap and isolates the 24 -> 0 wrap seam.
            r.pose.bones["pelvis"].location = (0.0, 0.0, 0.04 * f)
            ang = 12.0 * math.sin(2.0 * math.pi * f / 24.0) + 18.0 * (f / 24.0)
            r.pose.bones["upper_arm"].rotation_quaternion = _quat_axis_wxyz((0, 0, 1), ang)

        _ensure_clip_action(rig, "BadLoop", 0, 24, bad_loop_pose)
        spec_bad_loop = _base_motion_spec([
            {"name": "BadLoop", "type": "loop", "phase": "locomotion", "frame_start": 0, "frame_end": 24, "root_bone": "pelvis"}
        ])
        res_bad_loop = mv.run(motion_spec=_write_json(tmp_dir / "bad_loop.json", spec_bad_loop))
        assert not res_bad_loop["passed"], res_bad_loop
        assert res_bad_loop["first_failure"]["check"] == "loop_continuity", res_bad_loop["first_failure"]
        assert res_bad_loop["first_failure"]["code"] == "loop_wrap_pose", res_bad_loop["first_failure"]
        passed += 1

        # ------------------------------------------------------------------
        # Scenario 4: Valid control clips (loop + one-shot with prefix_match),
        # opt-in bone limits, Blender 5.2 NLA staging, FBX export, and full
        # end-to-end invocation via `run.py motion`.
        # ------------------------------------------------------------------
        rig = _build_synthetic_rig_and_mesh()

        # Verify opt-in bone limits apply & clear cleanly without leftovers.
        lim_applied = mc.apply_opt_in_bone_limits(rig, profile, mode="working")
        assert "knee_L" in lim_applied["applied"], lim_applied
        assert any(c.name.startswith(mc.OPT_IN_CONSTRAINT_PREFIX) for c in rig.pose.bones["shin_L"].constraints)
        lim_cleared = mc.clear_opt_in_bone_limits(rig)
        assert lim_cleared["removed_count"] == len(lim_applied["applied"]), lim_cleared
        assert not any(c.name.startswith(mc.OPT_IN_CONSTRAINT_PREFIX) for c in rig.pose.bones["shin_L"].constraints)
        passed += 1

        def good_loop_pose(r, f):
            r.pose.bones["pelvis"].location = (0.0, 0.0, 0.04 * f)
            ang = 10.0 * math.sin(2.0 * math.pi * f / 24.0)
            knee_deg = 20.0 + 10.0 * math.sin(2.0 * math.pi * f / 24.0)
            r.pose.bones["upper_arm"].rotation_quaternion = _quat_axis_wxyz((0, 0, 1), ang)
            r.pose.bones["shin_L"].rotation_quaternion = _quat_axis_wxyz((0, 0, 1), knee_deg)
            r.pose.bones["forearm_a"].rotation_quaternion = _quat_axis_wxyz((0, 1, 0), 15.0)
            r.pose.bones["forearm_b"].rotation_quaternion = _quat_axis_wxyz((0, 1, 0), 15.0)
            r.pose.bones["hand"].rotation_quaternion = _quat_axis_wxyz((1, 0, 0), 12.0)

        def good_oneshot_pose(r, f):
            # Matches GoodLoop exactly on frames 0..6, then diverges smoothly into a one-shot pose.
            if f <= 6:
                good_loop_pose(r, f)
            else:
                t = (f - 6) / 14.0
                r.pose.bones["pelvis"].location = (0.0, 0.0, 0.04 * 6)
                base_ang = 10.0 * math.sin(2.0 * math.pi * 6 / 24.0)
                r.pose.bones["upper_arm"].rotation_quaternion = _quat_axis_wxyz((0, 0, 1), base_ang + 18.0 * t)
                base_knee = 20.0 + 10.0 * math.sin(2.0 * math.pi * 6 / 24.0)
                r.pose.bones["shin_L"].rotation_quaternion = _quat_axis_wxyz((0, 0, 1), base_knee + 12.0 * t)
                r.pose.bones["forearm_a"].rotation_quaternion = _quat_axis_wxyz((0, 1, 0), 15.0 + 10.0 * t)
                r.pose.bones["forearm_b"].rotation_quaternion = _quat_axis_wxyz((0, 1, 0), 15.0 + 10.0 * t)
                r.pose.bones["hand"].rotation_quaternion = _quat_axis_wxyz((1, 0, 0), 12.0)

        act_loop = _ensure_clip_action(rig, "GoodLoop", 0, 24, good_loop_pose)
        act_shot = _ensure_clip_action(rig, "GoodOneShot", 0, 20, good_oneshot_pose)

        mv.stage_nla_actions_safe(rig, [act_loop, act_shot])
        assert rig.animation_data.use_nla is True
        assert rig.animation_data.action is None
        assert len(rig.animation_data.nla_tracks) == 2
        if getattr(act_loop, "slots", None):
            assert rig.animation_data.nla_tracks[0].strips[0].action_slot == act_loop.slots[0]

        blend_path = tmp_dir / "control.blend"
        fbx_path = tmp_dir / "control.fbx"
        bpy.ops.wm.save_as_mainfile(filepath=str(blend_path))

        bpy.ops.object.select_all(action="DESELECT")
        for obj in bpy.data.objects:
            if obj.type in ("ARMATURE", "MESH", "EMPTY"):
                obj.select_set(True)
        bpy.context.view_layer.objects.active = rig
        bpy.ops.export_scene.fbx(
            filepath=str(fbx_path),
            use_selection=True,
            object_types={"ARMATURE", "MESH", "EMPTY"},
            axis_forward="-Z",
            axis_up="Y",
            use_space_transform=True,
            bake_space_transform=False,
            add_leaf_bones=False,
            bake_anim=True,
            bake_anim_use_nla_strips=True,
            bake_anim_use_all_actions=False,
            bake_anim_simplify_factor=0.0,
        )

        spec_valid = _base_motion_spec(
            [
                {
                    "name": "GoodLoop",
                    "type": "loop",
                    "phase": "locomotion",
                    "frame_start": 0,
                    "frame_end": 24,
                    "root_bone": "pelvis",
                },
                {
                    "name": "GoodOneShot",
                    "type": "one_shot",
                    "phase": "transition",
                    "frame_start": 0,
                    "frame_end": 20,
                    "prefix_match": {
                        "primary_clip": "GoodLoop",
                        "interrupt_frame": 6,
                        "max_prefix_pose_deg": 0.5,
                        "max_handoff_pose_deg": 10.0,
                    },
                },
            ],
            fbx_roundtrip={
                "expected_takes": {"GoodLoop": [0, 24], "GoodOneShot": [0, 20]},
                "armature_name": "SyntheticRig",
                "expected_bone_count": 8,
                "expected_fittings": ["FIT_Mount"],
                "max_bone_weights": 4,
                "max_roundtrip_err_mm": 2.5,
                "max_roundtrip_angle_deg": 0.5,
            },
        )
        valid_spec_path = _write_json(tmp_dir / "valid_motion.json", spec_valid)

        host_py = shutil.which("python3") or sys.executable
        result_json = tmp_dir / "cli_result.json"
        cmd = [
            host_py,
            str(ENTRY_SCRIPT),
            "motion",
            "--blend", str(blend_path),
            "--blender", bpy.app.binary_path,
            "--joint-limits", profile_path,
            "--motion-spec", valid_spec_path,
            "--fbx", str(fbx_path),
            "--target", "unity",
            "--result-json", str(result_json),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=180)
        assert proc.returncode == 0, f"run.py motion failed ({proc.returncode}): {proc.stdout}\n{proc.stderr}"
        cli_payload = json.loads(result_json.read_text(encoding="utf-8"))
        assert cli_payload["status"] == "ok", cli_payload
        assert cli_payload["passed"] is True, cli_payload
        assert cli_payload["first_failure"] is None, cli_payload
        assert cli_payload["fbx_roundtrip"]["passed"] is True, cli_payload["fbx_roundtrip"]
        assert cli_payload["stage_comparison"]["diverged"] is False, cli_payload["stage_comparison"]
        passed += 1

    return {"status": "ok", "tests_passed": passed}
