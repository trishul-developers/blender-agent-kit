"""Host-only tests for anatomical joint constraints, motion schemas, and CLI discovery."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import math
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from shared import deliver, motion_constraints as mc, motion_verify as mv
from shared.capabilities import build_capabilities
from shared.cli_help import render_subcommand_help
from shared.command_registry import COMMANDS, HOST_SUBCOMMANDS
from tools.validate_skills import validate_json_instance, validate_schema_document

ROOT = Path(__file__).resolve().parents[1]
ENTRY = ROOT / "skills/core/blender-core/scripts/run.py"


def _synthetic_profile() -> dict:
    return {
        "schema_version": "1.0",
        "profile_id": "synthetic_test_rig_limits",
        "units": {
            "length": "m",
            "time": "s",
            "angle": "deg",
            "angular_velocity": "deg/s",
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
            "hinge_joint": {
                "parent_bone": "upper_limb",
                "child_bone": "lower_limb",
                "measure_type": "hinge_from_straight",
                "neutral_mode": "straight_limb",
                "calibration_status": "calibrated",
                "axes": [
                    {
                        "name": "flexion",
                        "component": "swing_z",
                        "sign": 1.0,
                        "axis_blender": [0.0, 0.0, 1.0],
                        "axis_unity": [0.0, 0.0, -1.0],
                        "working_range_deg": [4.0, 138.0],
                        "outer_bound_deg": [0.0, 150.0],
                    }
                ],
            },
            "ball_joint": {
                "parent_bone": "trunk",
                "child_bone": "upper_limb",
                "measure_type": "swing_twist_y",
                "neutral_mode": "bind_pose",
                "calibration_status": "calibrated",
                "axes": [
                    {
                        "name": "flexion",
                        "component": "swing_z",
                        "sign": 1.0,
                        "working_range_deg": [-60.0, 120.0],
                        "outer_bound_deg": [-80.0, 145.0],
                    },
                    {
                        "name": "abduction",
                        "component": "swing_x",
                        "sign": 1.0,
                        "working_range_deg": [-60.0, 90.0],
                        "outer_bound_deg": [-80.0, 115.0],
                    },
                    {
                        "name": "twist",
                        "component": "twist_y",
                        "sign": 1.0,
                        "working_range_deg": [-75.0, 75.0],
                        "outer_bound_deg": [-95.0, 95.0],
                    },
                ],
                "swing_cone_deg": {
                    "working_max_deg": 125.0,
                    "outer_max_deg": 150.0,
                },
            },
            "dist_ball": {
                "parent_bone": "trunk",
                "child_bone": "seg_a",
                "twist_bones": ["seg_a", "seg_b"],
                "measure_type": "swing_twist_distributed",
                "neutral_mode": "bind_pose",
                "calibration_status": "calibrated",
                "axes": [
                    {
                        "name": "swing_flex",
                        "component": "swing_z",
                        "sign": 1.0,
                        "working_range_deg": [-60.0, 120.0],
                        "outer_bound_deg": [-80.0, 140.0],
                    },
                    {
                        "name": "dist_twist",
                        "component": "twist_y_distributed",
                        "sign": 1.0,
                        "working_range_deg": [-80.0, 80.0],
                        "outer_bound_deg": [-100.0, 100.0],
                    },
                ],
            },
            "twist_chain": {
                "parent_bone": "upper_limb",
                "child_bone": "seg_b",
                "twist_bones": ["seg_a", "seg_b"],
                "recommended_split_ratio": [0.45, 0.55],
                "measure_type": "distributed_twist_y",
                "neutral_mode": "bind_pose",
                "calibration_status": "calibrated",
                "axes": [
                    {
                        "name": "roll",
                        "component": "twist_y_distributed",
                        "sign": 1.0,
                        "working_range_deg": [-80.0, 80.0],
                        "outer_bound_deg": [-95.0, 95.0],
                    }
                ],
                "max_single_segment_twist_deg": {
                    "working": 55.0,
                    "outer": 65.0,
                },
            },
            "coupled_joint": {
                "parent_bone": "seg_b",
                "child_bone": "end_effector",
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
            "pending_joint": {
                "parent_bone": "root",
                "child_bone": "extra",
                "measure_type": "swing_twist_y",
                "calibration_status": "uncalibrated",
                "pose_dependencies": ["Requires rig-specific neutral calibration."],
            },
        },
    }


def _synthetic_motion_spec() -> dict:
    return {
        "schema_version": "1.0",
        "spec_id": "synthetic_motion_spec",
        "sample_rate_hz": 30.0,
        "surface_z": 0.0,
        "defaults": {
            "max_slip_mm": 5.0,
            "max_float_mm": 5.0,
            "max_penetration_mm": 3.0,
            "max_segment_length_err_mm": 1.5,
            "max_angular_velocity_deg_s": 720.0,
            "max_angular_accel_step_deg_s": 240.0,
        },
        "contacts": [
            {
                "id": "left_pad",
                "source_type": "bone",
                "bone": "foot_L",
                "bone_point": "tail",
                "allow_roll_z_mm": 2.0,
            }
        ],
        "intended_impacts": [
            {"clip": "strike", "start_frame": 9, "end_frame": 11, "bones": ["upper_limb"], "reason": "recoil"}
        ],
        "clips": [
            {
                "name": "walk_loop",
                "type": "loop",
                "phase": "locomotion",
                "frame_start": 0,
                "frame_end": 24,
                "contacts": [
                    {"contact_id": "left_pad", "loaded_intervals": [[0, 12]]}
                ],
            },
            {
                "name": "strike",
                "type": "one_shot",
                "phase": "action",
                "frame_start": 0,
                "frame_end": 20,
                "prefix_match": {
                    "primary_clip": "walk_loop",
                    "interrupt_frame": 6,
                    "max_prefix_pose_deg": 0.5,
                },
            },
        ],
        "fbx_roundtrip": {
            "expected_takes": {"walk_loop": [0, 24], "strike": [0, 20]},
            "expected_fittings": ["FIT_Mount"],
            "max_bone_weights": 4,
        },
    }


class MotionSchemaAndMathTests(unittest.TestCase):
    def test_schemas_and_instances_validate(self):
        jl_schema = json.loads((ROOT / "schemas/joint-limits.schema.json").read_text(encoding="utf-8"))
        mc_schema = json.loads((ROOT / "schemas/motion-check.schema.json").read_text(encoding="utf-8"))
        self.assertEqual(jl_schema["type"], "object")
        self.assertEqual(mc_schema["type"], "object")
        try:
            import jsonschema  # noqa: F401
        except ImportError:
            self.skipTest("jsonschema optional outside strict CI")
        self.assertEqual(validate_schema_document(jl_schema, "joint-limits", require_jsonschema=True), [])
        self.assertEqual(validate_schema_document(mc_schema, "motion-check", require_jsonschema=True), [])
        self.assertEqual(
            validate_json_instance(_synthetic_profile(), jl_schema, "synthetic_profile", require_jsonschema=True),
            [],
        )
        self.assertEqual(
            validate_json_instance(_synthetic_motion_spec(), mc_schema, "synthetic_spec", require_jsonschema=True),
            [],
        )
        example = ROOT / "skills/core/blender-rigging-animation/references/motion-check.example.json"
        spec = mv.load_motion_spec(example)
        self.assertEqual(validate_json_instance(spec, mc_schema, "surface_example", require_jsonschema=True), [])

    def test_portable_loader_rejects_nested_and_semantic_errors(self):
        from copy import deepcopy

        with tempfile.TemporaryDirectory() as tmpdir:
            dest = Path(tmpdir) / "input.json"
            profile = _synthetic_profile()
            profile["coordinate_conversion"]["bone_local_axial_matrix_negS"][1][1] = 1
            dest.write_text(json.dumps(profile), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "coordinate_conversion"):
                mc.load_joint_limits(dest)
            example = ROOT / "skills/core/blender-rigging-animation/references/motion-check.example.json"
            spec = mv.load_motion_spec(example)
            for field, data, text in (
                ("frame_end", 0.9, "invalid hold range"),
                ("tolerances", {"max_gap_mm": -1}, "outside allowed bounds"),
                ("allowed_motion", {"mode": "pivot", "orientation_vertices": [0, 1]}, "anchor_vertex"),
            ):
                broken = deepcopy(spec)
                broken["clips"][0]["surface_intervals"][0][field] = data
                dest.write_text(json.dumps(broken), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, text):
                    mv.load_motion_spec(dest)
            for body, text in (('{"clips": [], "clips": []}', "Duplicate JSON key"),
                               ('{"sample_rate_hz":1e999}', "Non-finite JSON number")):
                dest.write_text(body, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, text):
                    mv.load_motion_spec(dest)

    def test_quaternion_conversions_and_algebra(self):
        q_b = mc.quat_from_axis_angle_xyzw((0.2, -0.7, 0.5), 42.5)
        q_u = mc.q_blender_to_unity_xyzw(q_b)
        self.assertEqual(mc.q_unity_to_blender_xyzw(q_u), q_b)
        self.assertLess(mc.quat_angle_deg_xyzw(q_b, mc.q_unity_to_blender_xyzw(q_u)), 1e-10)

        # Direct rotation-vector projection in Unity LH space matches Blender RH.
        axis_b = mc.vec3_normalize((0.2, -0.7, 0.5))
        axis_u = mc.axis_blender_to_unity(axis_b)
        ang_b = mc.vec3_dot(mc.quat_to_rotvec_deg_xyzw(q_b), axis_b)
        ang_u = mc.vec3_dot(mc.quat_to_rotvec_deg_xyzw(q_u), axis_u)
        self.assertLess(abs(ang_b - ang_u), 1e-5)

        # Round-trip matrix <-> quaternion and slerp midpoint.
        q_rt = mc.mat3_to_quat_xyzw(mc.quat_to_mat3(q_b))
        self.assertLess(mc.quat_angle_deg_xyzw(q_b, q_rt), 1e-6)
        q_mid = mc.quat_slerp_xyzw((0.0, 0.0, 0.0, 1.0), mc.quat_from_axis_angle_xyzw((0, 0, 1), 60.0), 0.5)
        self.assertLess(abs(mc.quat_angle_deg_xyzw((0.0, 0.0, 0.0, 1.0), q_mid) - 30.0), 1e-5)
        # Antipodal shortest-path slerp stays on short arc.
        q_neg = tuple(-x for x in q_b)
        self.assertLess(mc.quat_angle_deg_xyzw(q_b, q_neg), 1e-10)
        self.assertAlmostEqual(abs(mc.quat_dot_xyzw(q_b, q_neg)), 1.0, places=9)

    def test_swing_twist_y_decomposition(self):
        q_x = mc.quat_from_axis_angle_xyzw((1, 0, 0), 25.0)
        q_y = mc.quat_from_axis_angle_xyzw((0, 1, 0), -35.0)
        q_comp = mc.quat_mul_xyzw(q_x, q_y)
        decomp = mc.swing_twist_y_deg(q_comp)
        self.assertAlmostEqual(decomp["swing_x_deg"], 25.0, places=5)
        self.assertAlmostEqual(decomp["swing_z_deg"], 0.0, places=5)
        self.assertAlmostEqual(decomp["twist_y_deg"], -35.0, places=5)
        self.assertAlmostEqual(decomp["swing_cone_deg"], 25.0, places=5)

    def test_joint_evaluators_and_cross_convention_equivalence(self):
        profile = _synthetic_profile()
        joints = profile["joints"]

        # Hinge: neutral (0 deg -> warning below 4 deg working), working, near-limit warning, reversed fail.
        for deg, exp_status, exp_code in [
            (0.0, "warning", "working_range_exceeded"),
            (60.0, "pass", "ok"),
            (142.0, "warning", "working_range_exceeded"),
            (-8.0, "fail", "reversed_hinge"),
        ]:
            qb = mc.quat_from_axis_angle_xyzw((0, 0, 1), deg)
            qu = mc.q_blender_to_unity_xyzw(qb)
            rb = mc.evaluate_joint_from_quats(joints["hinge_joint"], qb, convention="blender")
            ru = mc.evaluate_joint_from_quats(joints["hinge_joint"], qu, convention="unity")
            self.assertEqual((rb["status"], rb["code"]), (exp_status, exp_code))
            self.assertEqual((ru["status"], ru["code"]), (exp_status, exp_code))
            self.assertLess(abs(rb["angles_deg"]["flexion"] - deg), 1e-5)
            self.assertLess(abs(rb["angles_deg"]["flexion"] - ru["angles_deg"]["flexion"]), 1e-5)

        # Swing-twist ball joint.
        qb = mc.quat_mul_xyzw(
            mc.quat_from_axis_angle_xyzw((0, 0, 1), 40.0),
            mc.quat_from_axis_angle_xyzw((0, 1, 0), 30.0),
        )
        r_ball = mc.evaluate_joint_from_quats(joints["ball_joint"], qb)
        self.assertEqual(r_ball["status"], "pass")
        self.assertAlmostEqual(r_ball["angles_deg"]["flexion"], 40.0, places=4)
        self.assertAlmostEqual(r_ball["angles_deg"]["twist"], 30.0, places=4)

        # Distributed swing + twist.
        t_a = mc.quat_from_axis_angle_xyzw((0, 1, 0), 40.0)
        t_b = mc.quat_from_axis_angle_xyzw((0, 1, 0), 50.0)
        r_dist = mc.evaluate_joint_from_quats(joints["dist_ball"], qb, extra_twist_quats=[t_a, t_b])
        self.assertEqual(r_dist["status"], "warning")
        self.assertAlmostEqual(r_dist["angles_deg"]["dist_twist"], 90.0, places=4)

        # Distributed twist-only: valid vs excess total vs excess single segment.
        r_ok = mc.evaluate_joint_from_quats(
            joints["twist_chain"],
            (0, 0, 0, 1),
            extra_twist_quats=[
                mc.quat_from_axis_angle_xyzw((0, 1, 0), 30.0),
                mc.quat_from_axis_angle_xyzw((0, 1, 0), 35.0),
            ],
        )
        self.assertEqual(r_ok["status"], "pass")
        r_seg = mc.evaluate_joint_from_quats(
            joints["twist_chain"],
            (0, 0, 0, 1),
            extra_twist_quats=[
                mc.quat_from_axis_angle_xyzw((0, 1, 0), 70.0),
                mc.quat_from_axis_angle_xyzw((0, 1, 0), 10.0),
            ],
        )
        self.assertEqual((r_seg["status"], r_seg["code"]), ("fail", "segment_twist_exceeded"))

        # Coupled ellipse: pure XZ swing with flexion=60 (in [-80,80]), deviation=40 (in [-30,45]),
        # yet r_outer = sqrt((60/80)^2 + (40/45)^2) = 1.163 > 1.0 -> fail!
        q_ok = mc.quat_from_axis_angle_xyzw((1, 0, 0), 20.0)
        self.assertEqual(mc.evaluate_joint_from_quats(joints["coupled_joint"], q_ok)["status"], "pass")
        q_bad = mc.quat_from_axis_angle_xyzw((60.0, 0.0, 40.0), math.hypot(60.0, 40.0))
        r_bad_b = mc.evaluate_joint_from_quats(joints["coupled_joint"], q_bad, convention="blender")
        r_bad_u = mc.evaluate_joint_from_quats(
            joints["coupled_joint"], mc.q_blender_to_unity_xyzw(q_bad), convention="unity"
        )
        self.assertEqual((r_bad_b["status"], r_bad_b["code"]), ("fail", "coupled_envelope_breach"))
        self.assertEqual((r_bad_u["status"], r_bad_u["code"]), ("fail", "coupled_envelope_breach"))
        self.assertGreater(r_bad_b["coupled_envelope"]["r_outer"], 1.0)
        self.assertLess(abs(r_bad_b["angles_deg"]["flexion"] - r_bad_u["angles_deg"]["flexion"]), 1e-5)

        # Uncalibrated joint -> explicit unverified (never silent pass).
        r_unc = mc.evaluate_joint_from_quats(joints["pending_joint"], (0, 0, 0, 1))
        self.assertEqual((r_unc["status"], r_unc["code"]), ("unverified", "uncalibrated_joint"))

    def test_solver_and_authoring_helpers(self):
        # Soft clamp: untouched inside, C1 at boundary, bounded outside.
        self.assertEqual(mc.soft_clamp_angle(45.0, 0.0, 120.0, -10.0, 140.0), 45.0)
        eps = 1e-6
        slope = (mc.soft_clamp_angle(120.0 + eps, 0.0, 120.0, -10.0, 140.0) - 120.0) / eps
        self.assertAlmostEqual(slope, 1.0, places=4)
        self.assertLessEqual(mc.soft_clamp_angle(500.0, 0.0, 120.0, -10.0, 140.0), 140.0)
        self.assertGreaterEqual(mc.soft_clamp_angle(-500.0, 0.0, 120.0, -10.0, 140.0), -10.0)

        # Coupled ellipse projection brings combined corner inside outer boundary.
        work_semi = {"a_neg": 65.0, "a_pos": 65.0, "b_neg": 22.0, "b_pos": 35.0}
        outer_semi = {"a_neg": 80.0, "a_pos": 80.0, "b_neg": 30.0, "b_pos": 45.0}
        self.assertEqual(mc.project_coupled_ellipse(10.0, 5.0, work_semi, outer_semi), (10.0, 5.0))
        pa, pb = mc.project_coupled_ellipse(70.0, 42.0, work_semi, outer_semi)
        r_outer = math.hypot(pa / outer_semi["a_pos"], pb / outer_semi["b_pos"])
        self.assertLessEqual(r_outer, 1.0)

        # Distributed twist unwraps across +-180, clamps, splits, and respects seg_max_deg.
        res = mc.distribute_axial_twist(
            total_twist_deg=-260.0,
            ratios=[0.45, 0.55],
            work_range=[-80.0, 80.0],
            outer_range=[-95.0, 95.0],
            prev_twist_deg=90.0,
            seg_max_deg=50.0,
        )
        self.assertAlmostEqual(res["unwrapped_deg"], 100.0, places=5)
        self.assertLessEqual(res["total_twist_deg"], 95.0)
        self.assertTrue(all(abs(s) <= 50.0 + 1e-9 for s in res["shares_deg"]))

        # Two-bone IK preserves exact lengths even on unreachable targets and never locks/reverses.
        for target in [(0.0, 0.0, 0.7), (0.0, 0.0, 0.995), (0.0, 0.0, 3.0), (0.0, 0.0, 0.01)]:
            ik = mc.solve_bounded_two_bone_ik(
                shoulder_xyz=(0.0, 0.0, 0.0),
                target_xyz=target,
                pole_xyz=(0.0, 1.0, 0.5),
                len_upper=0.5,
                len_lower=0.5,
                min_flex_deg=4.0,
                max_flex_deg=145.0,
            )
            self.assertAlmostEqual(ik["len_upper_actual"], 0.5, places=9)
            self.assertAlmostEqual(ik["len_lower_actual"], 0.5, places=9)
            self.assertGreaterEqual(ik["flex_deg"], 4.0 - 1e-5)
            self.assertLessEqual(ik["flex_deg"], 145.0 + 1e-5)

    def test_evaluate_fixtures_and_before_after(self):
        profile = _synthetic_profile()
        q_bad = mc.quat_from_axis_angle_xyzw((60.0, 0.0, 40.0), math.hypot(60.0, 40.0))
        q_good = mc.quat_from_axis_angle_xyzw((1, 0, 0), 25.0)
        fixtures = {
            "cases": [
                {
                    "id": "hinge_reverse",
                    "joint": "hinge_joint",
                    "delta_q_blender_xyzw": list(mc.quat_from_axis_angle_xyzw((0, 0, 1), -10.0)),
                    "expected_angles_deg": {"flexion": -10.0},
                    "tolerance_deg": 0.01,
                    "expected_status": "fail",
                    "expected_code": "reversed_hinge",
                },
                {
                    "id": "ellipse_correction",
                    "joint": "coupled_joint",
                    "before_correction": {
                        "delta_q_blender_xyzw": list(q_bad),
                        "expected_status": "fail",
                        "expected_code": "coupled_envelope_breach",
                    },
                    "after_correction": {
                        "delta_q_unity_xyzw": list(mc.q_blender_to_unity_xyzw(q_good)),
                        "expected_status": "pass",
                        "expected_code": "ok",
                    },
                },
                {
                    "id": "uncalibrated_stub",
                    "joint": "pending_joint",
                    "delta_q_blender_xyzw": [0.0, 0.0, 0.0, 1.0],
                    "expected_status": "unverified",
                    "expected_code": "uncalibrated_joint",
                },
            ]
        }
        report = mc.evaluate_fixtures(profile, fixtures)
        self.assertTrue(report["passed"], report)
        self.assertEqual(report["total"], 3)

    def test_finger_chain_loader_and_evaluation(self):
        from copy import deepcopy

        profile = deepcopy(_synthetic_profile())
        parents = {"finger_mcp": ("wrist_L", "phalanx1_L"), "finger_pip": ("phalanx1_L", "phalanx2_L"),
                   "finger_dip": ("phalanx2_L", "phalanx3_L")}
        for name, (parent, child) in parents.items():
            profile["joints"][name] = {
                "parent_bone": parent,
                "child_bone": child,
                "measure_type": "hinge_from_straight",
                "neutral_mode": "straight_limb",
                "calibration_status": "calibrated",
                "axes": [{"name": "flexion", "component": "swing_x", "sign": 1.0,
                          "working_range_deg": [0.0, 120.0], "outer_bound_deg": [0.0, 140.0]}],
            }
        profile["joints"]["finger_mcp"]["max_rotation_per_tick_deg"] = 18.0
        profile["joints"]["finger_mcp"]["tick_rate_hz"] = 90.0
        profile["finger_chains"] = {"index_L": {
            "joints": {"mcp": "finger_mcp", "pip": "finger_pip", "dip": "finger_dip"},
            "min_total_flexion_deg": 20.0,
            "min_ratio_to_proximal": 0.3,
            "require_distal_non_decreasing": True,
        }}

        try:
            import jsonschema  # noqa: F401
        except ImportError:
            pass
        else:
            jl_schema = json.loads((ROOT / "schemas/joint-limits.schema.json").read_text(encoding="utf-8"))
            self.assertEqual(
                validate_json_instance(profile, jl_schema, "finger_profile", require_jsonschema=True), [])

        def entry(flexion):
            return {"status": "pass", "code": "ok", "angles_deg": {"flexion": flexion}, "findings": []}

        with tempfile.TemporaryDirectory() as tmpdir:
            dest = Path(tmpdir) / "limits.json"

            def load(obj):
                dest.write_text(json.dumps(obj), encoding="utf-8")
                return mc.load_joint_limits(dest)

            self.assertEqual(load(profile)["profile_id"], "synthetic_test_rig_limits")
            broken = deepcopy(profile)
            broken["finger_chains"]["index_L"]["joints"]["dip"] = "finger_missing"
            dest.write_text(json.dumps(broken), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "absent from the profile"):
                mc.load_joint_limits(dest)
            broken = deepcopy(profile)
            broken["joints"]["finger_dip"]["calibration_status"] = "draft"
            dest.write_text(json.dumps(broken), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "must be calibrated"):
                mc.load_joint_limits(dest)
            broken = deepcopy(profile)
            broken["finger_chains"]["index_L"]["flexion_axis"] = "missing_axis"
            dest.write_text(json.dumps(broken), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "has no flexion axis"):
                mc.load_joint_limits(dest)
            broken = deepcopy(profile)
            broken["finger_chains"]["thumb_L"] = {"joints": {"mcp": "finger_mcp", "ip": "finger_pip"}}
            dest.write_text(json.dumps(broken), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "already belongs"):
                mc.load_joint_limits(dest)

        # Hyper-straight: 0/2/4 deg curls fail the total-flexion curve.
        results = {"finger_mcp": entry(0.0), "finger_pip": entry(2.0), "finger_dip": entry(4.0)}
        rows = mc.evaluate_finger_chains(profile, results)
        self.assertIn("finger_hyperstraight", [r["code"] for r in rows])
        self.assertEqual(results["finger_mcp"]["flexion_deg"], 0.0)
        self.assertEqual(results["finger_mcp"]["max_rotation_per_tick_deg"], 18.0)
        self.assertEqual(results["finger_mcp"]["tick_rate_hz"], 90.0)
        self.assertEqual(results["finger_mcp"]["finger_chain_id"], "index_L")
        self.assertEqual(results["finger_pip"]["phalanx_role"], "pip")

        # Distal lag: PIP far below its MCP-scaled share breaches the ratio curve.
        results = {"finger_mcp": entry(80.0), "finger_pip": entry(10.0), "finger_dip": entry(50.0)}
        rows = mc.evaluate_finger_chains(profile, results)
        self.assertIn("finger_flexion_ratio_breach", [r["code"] for r in rows])

        # Natural pocket curl 24/52/74 passes every curve rule.
        results = {"finger_mcp": entry(24.0), "finger_pip": entry(52.0), "finger_dip": entry(74.0)}
        self.assertEqual(mc.evaluate_finger_chains(profile, results), [])

        # Per-tick caps ride on the calibrated delta quaternion.
        q = mc.quat_from_axis_angle_xyzw((1, 0, 0), 48.0)
        res = mc.evaluate_joint_from_quats(profile["joints"]["finger_mcp"], q)
        self.assertAlmostEqual(res["rotation_deg"], 48.0, places=5)
        self.assertAlmostEqual(mc.quat_angle_deg_xyzw(res["delta_q_xyzw"], (0.0, 0.0, 0.0, 1.0)), 48.0, places=5)

    def test_finger_neutral_and_thresholds(self):
        axis = (1, 0, 0)
        chain = {"joints": {"mcp": "a", "pip": "b"}, "min_total_flexion_deg": 40}
        for neutral, current, minimum in [(0, 5, 40), (10, 5, 40), (0, 15, 30)]:
            chain["min_total_flexion_deg"] = minimum
            joint = {"neutral_mode": "explicit_quat", "bind_pose_flexion_deg": 25,
                     "neutral_quat_blender_xyzw": mc.quat_from_axis_angle_xyzw(axis, neutral),
                     "axes": [{"name": "flexion", "component": "swing_x"}]}
            profile = {"joints": dict.fromkeys("ab", joint), "finger_chains": {"index": chain}}
            q = mc.quat_from_axis_angle_xyzw(axis, current - neutral)
            results = {j: {"status": "pass", "angles_deg": {"flexion": mc.swing_twist_y_deg(q)["swing_x_deg"]},
                           "delta_q_xyzw": q} for j in "ab"}
            rows = mc.evaluate_finger_chains(profile, results)
            self.assertAlmostEqual(results["a"]["flexion_deg"], current)
            self.assertEqual([r["code"] for r in rows], ["finger_hyperstraight"] if current == 5 else [])

    def test_finger_endpoints_elapsed_time_and_independent_coverage(self):
        clip = {"name": "Curl", "finger_rotation_limits": {"a": 45, "b": 45}}
        caps = mv.resolve_finger_rotation_caps(clip, {"joints": {"a": {}, "b": {}}})
        q = mc.quat_from_axis_angle_xyzw((1, 0, 0), 45)
        data = {i: {"time_s": i / 30, "joint_eval": {"joints": {j: {"delta_q_xyzw": v} for j in "ab"}}}
                for i, v in enumerate([(0, 0, 0, 1), q, tuple(-x for x in q)])}
        sample = {"frames": list(data), "frame_data": data, "finger_caps": caps, "source_fps": 30}
        failures, missing = [], []
        report = mv._finger_continuity("test", clip, sample, failures, missing)
        self.assertEqual((failures, missing, report["pairs_checked"]), ([], [], 4))
        self.assertAlmostEqual(report["max_deg_per_tick"], 45)
        del data[2]["joint_eval"]["joints"]["b"]
        data[2]["joint_eval"]["joints"]["a"]["delta_q_xyzw"] = (0, 0, 0, 1)
        data[2]["time_s"] = 1.5 / 30
        mv._finger_continuity("test", clip, sample, failures, missing)
        self.assertEqual((failures[0]["target"], failures[0]["frame"], failures[0]["measured"]), ("a", 2, 90))
        self.assertEqual((missing[0]["target"], missing[0]["code"]), ("b", "finger_check_incomplete"))

    def test_motion_buffer_sleeve_proxy_loader_and_schedule(self):
        from copy import deepcopy

        from shared.motion_clock import interval_window, sample_schedule

        self.assertEqual(
            interval_window({"frame_start": 10, "frame_end": 100},
                            {"frame_start": 27, "frame_end": 64, "buffer_ticks": 5}), (22, 69))
        self.assertEqual(
            interval_window({"frame_start": 10, "frame_end": 100},
                            {"frame_start": 12, "frame_end": 95, "buffer_ticks": 5}), (10, 100))
        clip = {"name": "c", "frame_start": 1, "frame_end": 100,
                "surface_intervals": [{"id": "i", "frame_start": 27, "frame_end": 64, "buffer_ticks": 5}]}
        frames = sample_schedule(clip, 90.0, 90.0, [], set())
        self.assertIn(22, frames)
        self.assertIn(69, frames)
        self.assertIn(27, frames)  # declared endpoints stay planned under buffering
        self.assertIn(64, frames)

        example = ROOT / "skills/core/blender-rigging-animation/references/motion-check.example.json"
        base = mv.load_motion_spec(example)
        with tempfile.TemporaryDirectory() as tmpdir:
            dest = Path(tmpdir) / "motion.json"

            def load(obj):
                dest.write_text(json.dumps(obj), encoding="utf-8")
                return mv.load_motion_spec(dest)

            buffered = deepcopy(base)
            buffered["clips"][0]["surface_intervals"][0]["buffer_ticks"] = 5
            self.assertEqual(load(buffered)["spec_id"], "neutral_contact")

            released = deepcopy(base)
            released["clips"][0]["surface_intervals"][2]["buffer_ticks"] = 5
            dest.write_text(json.dumps(released), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "buffer_ticks"):
                mv.load_motion_spec(dest)

            sleeve = deepcopy(base)
            sleeve["clips"][0]["surface_intervals"][3]["rigid_sleeve"] = True
            dest.write_text(json.dumps(sleeve), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "bidirectional"):
                mv.load_motion_spec(dest)
            sleeve["surface_pairs"][0]["penetration"] = "both"
            self.assertEqual(load(sleeve)["spec_id"], "neutral_contact")

            proxied = deepcopy(base)
            proxied["surface_pairs"][0]["proxy_surface"] = deepcopy(base["surface_pairs"][0]["surface"])
            self.assertEqual(load(proxied)["spec_id"], "neutral_contact")

            broken = deepcopy(base)
            broken["surface_pairs"][0]["proxy_surface"] = {
                "kind": "patch",
                "vertices_m": [[0, 0, 0], [1, 0, 0], [0, 1, 0]],
                "triangles": [[0, 1, 3]]}
            dest.write_text(json.dumps(broken), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "outside the patch"):
                mv.load_motion_spec(dest)

            broken = deepcopy(base)
            broken["surface_pairs"][1]["proxy_surface"] = deepcopy(base["surface_pairs"][0]["surface"])
            dest.write_text(json.dumps(broken), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "takes no proxy_surface"):
                mv.load_motion_spec(dest)

            broken = deepcopy(base)
            broken["surface_pairs"][0]["reimport_proxy_surface"] = deepcopy(base["surface_pairs"][0]["surface"])
            dest.write_text(json.dumps(broken), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "requires proxy_surface"):
                mv.load_motion_spec(dest)

    def test_crossing_none_and_action_finger_limits_loader(self):
        from copy import deepcopy

        example = ROOT / "skills/core/blender-rigging-animation/references/motion-check.example.json"
        base = mv.load_motion_spec(example)
        with tempfile.TemporaryDirectory() as tmpdir:
            dest = Path(tmpdir) / "motion.json"

            def load(obj):
                dest.write_text(json.dumps(obj), encoding="utf-8")
                return mv.load_motion_spec(dest)

            def rejects(obj, text):
                dest.write_text(json.dumps(obj), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, text):
                    mv.load_motion_spec(dest)

            # Crossing tolerance is optional on loaded and clearance intervals.
            crossed = deepcopy(base)
            crossed["clips"][0]["surface_intervals"][0]["tolerances"]["max_crossings"] = 0
            crossed["clips"][0]["surface_intervals"][3]["tolerances"]["max_crossings"] = 2
            crossed["surface_pairs"][0]["side"] = "left"
            self.assertEqual(load(crossed)["spec_id"], "neutral_contact")

            # Plane pairs cannot declare crossings.
            plane = deepcopy(base)
            plane["clips"][0]["surface_intervals"][1]["tolerances"]["max_crossings"] = 0
            rejects(plane, "finite surfaces")

            # Penetration "none": no depth tolerance required, proxy forbidden.
            open_pair = deepcopy(base)
            open_pair["surface_pairs"][0]["penetration"] = "none"
            open_pair["clips"][0]["surface_intervals"][3]["tolerances"] = {
                "min_clearance_mm": 0, "max_crossings": 0}
            # The buffered grip has no depth solid now. It needs its own
            # boundary check; clearance on another interval does not cover it.
            rejects(open_pair, "buffer_ticks")
            open_pair["clips"][0]["surface_intervals"][0]["tolerances"]["max_crossings"] = 0
            self.assertEqual(load(open_pair)["spec_id"], "neutral_contact")
            open_pair["surface_pairs"][0]["proxy_surface"] = deepcopy(base["surface_pairs"][0]["surface"])
            rejects(open_pair, "no depth solid")

            # Action-specific finger caps validate per clip.
            capped = deepcopy(base)
            capped["clips"][0]["finger_rotation_limits"] = {"finger_mcp": 18.0}
            capped["clips"][0]["max_finger_rotation_per_tick_deg"] = 20.0
            self.assertEqual(load(capped)["spec_id"], "neutral_contact")
            capped["clips"][0]["finger_rotation_limits"] = {"": 18.0}
            rejects(capped, "finger_rotation_limits")
            capped["clips"][0]["finger_rotation_limits"] = {}
            rejects(capped, "finger_rotation_limits")
            capped = deepcopy(base)
            capped["clips"][0]["max_finger_rotation_per_tick_deg"] = -1
            rejects(capped, "max_finger_rotation_per_tick_deg")

        # Shortest-path rotation is sign-equivalent (q == -q).
        q = mc.quat_from_axis_angle_xyzw((0.3, -0.8, 0.52), 37.0)
        self.assertLess(mc.quat_angle_deg_xyzw(q, tuple(-v for v in q)), 1e-9)

    def test_discovery_cli_help_and_deliver_opt_in_without_blender(self):
        self.assertEqual(HOST_SUBCOMMANDS, {"batch", "capabilities", "contract", "deliver", "image-qa"})
        self.assertEqual(COMMANDS["motion"]["mode"], "blender")
        caps = build_capabilities(ROOT)
        self.assertIn("motion", {c["name"] for c in caps["commands"]})

        help_text = render_subcommand_help(ROOT, "motion", "shared.motion_verify", mode="blender")
        for flag in ("--joint-limits", "--fixtures", "--motion-spec", "--fbx", "--target", "--strict-warnings"):
            self.assertIn(flag, help_text)

        spec = importlib.util.spec_from_file_location("bak_motion_entry", ENTRY)
        entry = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(entry)
        with patch("shared.runner.run_blender_module", side_effect=AssertionError("Blender forbidden")):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = entry.main(["motion", "--help"])
            self.assertEqual(rc, 0)
            self.assertIn("--motion-spec", buf.getvalue())

        # Verify deliver.py runs motion stage only when opted in and passes exported FBX.
        with tempfile.TemporaryDirectory() as tmpdir:
            blend = Path(tmpdir) / "rig.blend"
            blend.write_bytes(b"placeholder")
            limits = Path(tmpdir) / "limits.json"
            limits.write_text(json.dumps(_synthetic_profile()), encoding="utf-8")
            motion = Path(tmpdir) / "motion.json"
            motion.write_text(json.dumps({"schema_version": "1.1", "spec_id": "test", "clips": [
                {"name": "Walk", "type": "one_shot", "frame_start": 1, "frame_end": 2}]}), encoding="utf-8")
            calls = []

            def fake(module_name, **kwargs):
                calls.append((module_name, list(kwargs.get("module_args") or [])))
                if module_name == "shared.scene_inspector":
                    return {"status": "ok", "inventory": {}}
                if module_name == "shared.qa_checks":
                    return {"status": "ok", "passed": True}
                if module_name == "shared.exporter":
                    return {"status": "ok", "artifacts": {"export": str(Path(tmpdir) / "rig.fbx")}}
                if module_name == "shared.motion_verify":
                    report = {"clips": {"Walk": {"passed": True, "frames_evaluated": 2}}}
                    return {"status": "ok", "passed": True, "first_failure": None,
                            "source_report": report, "fbx_roundtrip": {"motion_report": report}}
                raise AssertionError(module_name)

            with patch.object(deliver, "run_blender_module", side_effect=fake):
                out = deliver.run(
                    blend_file=str(blend),
                    out_dir=str(Path(tmpdir) / "out"),
                    no_review=True,
                    joint_limits=str(limits),
                    motion_spec=str(motion),
                    kit_root=ROOT,
                )
            self.assertEqual(out["status"], "ok")
            self.assertEqual([c[0] for c in calls], [
                "shared.scene_inspector", "shared.qa_checks", "shared.exporter", "shared.motion_verify"
            ])
            motion_args = calls[-1][1]
            self.assertIn("--joint-limits", motion_args)
            self.assertIn("--motion-spec", motion_args)
            self.assertIn("--fbx", motion_args)

        # Verify load_motion_spec / load_joint_limits validate on disk.
        with tempfile.TemporaryDirectory() as tmpdir:
            p_path = Path(tmpdir) / "limits.json"
            s_path = Path(tmpdir) / "motion.json"
            p_path.write_text(json.dumps(_synthetic_profile()), encoding="utf-8")
            s_path.write_text(json.dumps(_synthetic_motion_spec()), encoding="utf-8")
            self.assertEqual(mc.load_joint_limits(p_path)["profile_id"], "synthetic_test_rig_limits")
            self.assertEqual(mv.load_motion_spec(s_path)["spec_id"], "synthetic_motion_spec")


if __name__ == "__main__":
    unittest.main()
