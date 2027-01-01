"""Host-only tests for motion-transition specs, numerical core, help and discovery."""
from __future__ import annotations

import copy
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

from shared import transition_math as tm
from shared.capabilities import build_capabilities
from shared.cli_help import render_subcommand_help
from shared.command_registry import COMMANDS, SUBCOMMAND_TO_MODULE
from shared.motion_constraints import quat_from_axis_angle_xyzw
from shared.transition_spec import (
    DEFAULT_PREVIEW,
    DEFAULT_SEARCH,
    DEFAULT_TOLERANCES,
    DEFAULT_VERIFICATION,
    load_transition_spec,
    resolve_bone,
)
from tools.validate_skills import validate_json_instance, validate_schema_document

ROOT = Path(__file__).resolve().parents[1]
SPECS = ROOT / "examples/transition/specs"
SCHEMA = ROOT / "schemas/transition.schema.json"
IDENT = (0.0, 0.0, 0.0, 1.0)


def _base_spec() -> dict:
    return json.loads((SPECS / "idle_to_walk.json").read_text(encoding="utf-8"))


def _load(spec: dict):
    with tempfile.TemporaryDirectory() as tmpdir:
        path = Path(tmpdir) / "spec.json"
        path.write_text(json.dumps(spec), encoding="utf-8")
        return load_transition_spec(path)


def _state(root_pos=(0.2, 1.0, 0.9), yaw_deg=20.0, foot_deg=10.0):
    root_q = quat_from_axis_angle_xyzw((0.0, 0.0, 1.0), yaw_deg)
    foot_q = quat_from_axis_angle_xyzw((1.0, 0.0, 0.0), foot_deg)
    return {
        "root_pos": list(root_pos),
        "root_quat": list(root_q),
        "heads": {
            "root": list(root_pos),
            "foot.L": [root_pos[0] + 0.12, root_pos[1] + 0.16, 0.0],
        },
        "local_quats": {"root": list(root_q), "foot.L": list(foot_q)},
    }


def _velocity(linear=(0.1, 0.6, 0.0), yaw_rate=5.0, foot_omega=(1.0, 2.0, 3.0)):
    return {
        "root_linear_m_s": list(linear),
        "root_angular_deg_s": [0.0, 0.0, float(yaw_rate)],
        "local_angular_deg_s": {"foot.L": list(foot_omega)},
    }


def _rotate(vector, angle_deg):
    return list(tm.rotate_about_axis(vector, "Z", angle_deg))


def _constant_samples(frames, root_x=0.0, count=3):
    samples = {}
    for phase, (t0, dt) in frames.items():
        rows = []
        for index in range(count):
            pos = [root_x, 0.0, 0.9]
            rows.append({
                "frame": float(index),
                "t": t0 + index * dt,
                "root_pos": list(pos),
                "root_quat": list(IDENT),
                "heads": {"root": list(pos), "foot.L": [root_x + 0.12, 0.16, 0.0]},
                "local_quats": {"root": list(IDENT), "foot.L": list(IDENT)},
            })
        samples[phase] = rows
    return samples


def _motion_tolerances():
    tolerances = dict(DEFAULT_TOLERANCES)
    tolerances["max_seam_angular_velocity_step_deg_s"] = 180.0
    tolerances["max_seam_linear_velocity_step_m_s"] = 0.25
    tolerances["max_angular_velocity_deg_s"] = 720.0
    tolerances["max_angular_accel_step_deg_s"] = 240.0
    tolerances["max_linear_velocity_m_s"] = 5.0
    tolerances["max_linear_velocity_step_m_s"] = 2.5
    return tolerances


class TransitionSpecTests(unittest.TestCase):
    def test_rotation_intent_policy(self):
        spec = _base_spec()
        self.assertEqual(_load(spec)["root"]["rotation_intent"], "shortest_path")
        spec["root"]["rotation_intent"] = "preserve_heading"
        self.assertEqual(_load(spec)["root"]["rotation_intent"], "preserve_heading")
        spec["root"]["rotation_intent"] = "guess"
        with self.assertRaises(ValueError):
            _load(spec)

    def test_example_specs_validate_with_portable_and_json_schema(self):
        schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
        self.assertEqual(validate_schema_document(schema, "transition.schema.json"), [])
        specs = sorted(SPECS.glob("*.json"))
        self.assertGreaterEqual(len(specs), 4)
        for path in specs:
            with self.subTest(spec=path.name):
                raw = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(validate_json_instance(raw, schema, path.name), [])
                loaded = load_transition_spec(path)
                self.assertEqual(loaded["schema_version"], "1.0")
                self.assertEqual(resolve_bone(loaded, loaded["root"]["bone"]), loaded["root"]["bone"])

    def test_loader_fills_declared_defaults_without_mutating_source(self):
        spec = _base_spec()
        for optional in ("search", "verification", "preview", "output"):
            spec.pop(optional)
        spec["root"].pop("heading_axis")
        loaded = _load(spec)
        for key, value in DEFAULT_TOLERANCES.items():
            self.assertEqual(loaded["tolerances"][key], value)
        for key, value in DEFAULT_SEARCH.items():
            if key != "weights":
                self.assertEqual(loaded["search"][key], value)
        for key, value in DEFAULT_SEARCH["weights"].items():
            self.assertEqual(loaded["search"]["weights"][key], value)
        for key, value in DEFAULT_VERIFICATION.items():
            self.assertEqual(loaded["verification"][key], value)
        for key, value in DEFAULT_PREVIEW.items():
            self.assertEqual(loaded["preview"][key], value)
        self.assertEqual(spec["root"].get("heading_axis"), None)
        self.assertEqual(loaded["root"]["heading_axis"], "Z")

        example = _base_spec()
        loaded_example = _load(example)
        self.assertEqual(loaded_example["preview"]["width"], example["preview"]["width"])
        self.assertEqual(loaded_example["preview"]["samples"], example["preview"]["samples"])
        self.assertEqual(loaded_example["verification"]["tail_s"], example["verification"]["tail_s"])

    def test_spec_rejects_schema_and_semantic_errors(self):
        base = _base_spec()
        missing = copy.deepcopy(base)
        missing.pop("tolerances")
        with self.assertRaises(ValueError):
            _load(missing)

        bad_version = copy.deepcopy(base)
        bad_version["schema_version"] = "2.0"
        with self.assertRaises(ValueError):
            _load(bad_version)

        cases = []
        root_remap = copy.deepcopy(base)
        root_remap["bone_map"]["root"] = "spine"
        cases.append((root_remap, "root bone cannot be remapped"))

        duplicate_target = copy.deepcopy(base)
        duplicate_target["bone_map"]["spine"] = "root"
        cases.append((duplicate_target, "multiple names to the same rig bone"))

        duplicate_contact = copy.deepcopy(base)
        duplicate_contact["contacts"].append(copy.deepcopy(duplicate_contact["contacts"][0]))
        cases.append((duplicate_contact, "duplicate contact id"))

        unit_normal = copy.deepcopy(base)
        unit_normal["contacts"][0]["surface"]["normal"] = [0.0, 0.0, 2.0]
        cases.append((unit_normal, "unit vectors"))

        perp_tangent = copy.deepcopy(base)
        perp_tangent["contacts"][0]["surface"]["tangent"] = [0.6, 0.0, 0.8]
        cases.append((perp_tangent, "perpendicular"))

        mismatch = copy.deepcopy(base)
        mismatch["contacts"][0]["penetration"] = "subject_in_surface"
        cases.append((mismatch, "plane geometry and plane penetration"))

        patch = copy.deepcopy(base)
        patch["contacts"][0]["surface"] = {
            "kind": "patch",
            "vertices_m": [[0, 0, 0], [1, 0, 0], [0, 1, 0]],
            "triangles": [[0, 1, 3]],
        }
        patch["contacts"][0]["penetration"] = "subject_in_surface"
        cases.append((patch, "outside the patch"))

        mesh_pin = copy.deepcopy(base)
        mesh_pin["contacts"][0]["surface"] = {"kind": "mesh", "object": "Floor", "vertex_group": "g"}
        mesh_pin["contacts"][0]["penetration"] = "subject_in_surface"
        cases.append((mesh_pin, "topology_sha256"))

        duplicate_marker = copy.deepcopy(base)
        duplicate_marker["outgoing"]["phase_markers"].append({"frame": 0, "phase": "again"})
        cases.append((duplicate_marker, "duplicate phase marker"))

        empty_support = copy.deepcopy(base)
        empty_support["outgoing"]["phase_markers"][0]["support"] = []
        cases.append((empty_support, "support list cannot be empty"))

        no_markers = copy.deepcopy(base)
        no_markers["incoming"].pop("phase_markers")
        cases.append((no_markers, "needs incoming phase markers with support"))

        bad_window = copy.deepcopy(base)
        bad_window["outgoing"]["window"] = {"frame_start": 60, "frame_end": 40}
        cases.append((bad_window, "invalid outgoing window"))

        for index, (spec, message) in enumerate(cases):
            with self.subTest(case=index, message=message):
                with self.assertRaisesRegex(ValueError, message):
                    _load(spec)


class TransitionMathTests(unittest.TestCase):
    def test_angles_headings_and_quaternion_sign_equivalence(self):
        self.assertEqual(tm.wrap_deg(190.0), -170.0)
        self.assertEqual(tm.wrap_deg(-190.0), 170.0)
        self.assertEqual(tm.wrap_deg(-180.0), 180.0)
        self.assertEqual(tm.wrap_deg(540.0), 180.0)

        q = quat_from_axis_angle_xyzw((0.0, 0.0, 1.0), 30.0)
        self.assertAlmostEqual(tm.heading_deg(q), 30.0, places=9)
        self.assertAlmostEqual(tm.heading_deg(q, "Z"), 30.0, places=9)
        self.assertAlmostEqual(tm.heading_deg([-v for v in q]), 30.0, places=9)
        qx = quat_from_axis_angle_xyzw((1.0, 0.0, 0.0), -42.0)
        self.assertAlmostEqual(tm.heading_deg(qx, "X"), -42.0, places=9)

        self.assertAlmostEqual(tm.quat_angle_deg(q, [-v for v in q]), 0.0, places=9)
        omega = tm.angular_velocity_vec_deg_s(IDENT, [-v for v in q], 0.5)
        self.assertAlmostEqual(omega[0], 0.0, places=9)
        self.assertAlmostEqual(omega[1], 0.0, places=9)
        self.assertAlmostEqual(omega[2], 60.0, places=9)
        self.assertAlmostEqual(tm.quat_angle_deg(q, IDENT), 30.0, places=9)

    def test_hermite_scalar_and_vector_match_endpoints_and_derivatives(self):
        p0, v0, p1, v1, duration = 2.0, 3.0, 10.0, -1.5, 2.0
        self.assertAlmostEqual(tm.hermite_scalar(p0, v0, p1, v1, duration, 0.0), p0)
        self.assertAlmostEqual(tm.hermite_scalar(p0, v0, p1, v1, duration, duration), p1)
        h = 1e-5
        start_slope = (tm.hermite_scalar(p0, v0, p1, v1, duration, h) - p0) / h
        end_slope = (p1 - tm.hermite_scalar(p0, v0, p1, v1, duration, duration - h)) / h
        self.assertAlmostEqual(start_slope, v0, places=3)
        self.assertAlmostEqual(end_slope, v1, places=3)
        vec = tm.hermite_vec3((1, 2, 3), (0.5, -1, 2), (4, 1, 0), (-1, 2, 0.25), 1.0, 0.5)
        self.assertEqual(len(vec), 3)
        for i, value in enumerate(vec):
            self.assertAlmostEqual(
                value,
                tm.hermite_scalar((1, 2, 3)[i], (0.5, -1, 2)[i], (4, 1, 0)[i], (-1, 2, 0.25)[i], 1.0, 0.5),
            )
        with self.assertRaises(ValueError):
            tm.hermite_scalar(0, 0, 1, 0, 0.0, 0.0)

    def test_quaternion_hermite_boundary_pose_velocity_and_sign(self):
        q0 = IDENT
        q1 = quat_from_axis_angle_xyzw((0.0, 0.0, 1.0), 90.0)
        omega0 = (0.0, 0.0, 40.0)
        omega1 = (0.0, 0.0, 100.0)
        duration = 0.6
        self.assertLess(tm.quat_angle_deg(tm.blend_quat_hermite(q0, omega0, q1, omega1, duration, 0.0), q0), 1e-9)
        self.assertLess(tm.quat_angle_deg(tm.blend_quat_hermite(q0, omega0, q1, omega1, duration, duration), q1), 1e-9)
        h = 1e-5
        start = tm.angular_velocity_vec_deg_s(
            tm.blend_quat_hermite(q0, omega0, q1, omega1, duration, 0.0),
            tm.blend_quat_hermite(q0, omega0, q1, omega1, duration, h), h,
        )
        end = tm.angular_velocity_vec_deg_s(
            tm.blend_quat_hermite(q0, omega0, q1, omega1, duration, duration - h),
            tm.blend_quat_hermite(q0, omega0, q1, omega1, duration, duration), h,
        )
        for got, want in ((start, omega0), (end, omega1)):
            for axis in range(3):
                self.assertAlmostEqual(got[axis], want[axis], delta=0.1)
        for t in (0.0, 0.15, 0.3, 0.45, duration):
            q = tm.blend_quat_hermite(q0, omega0, q1, omega1, duration, t)
            self.assertAlmostEqual(math.sqrt(sum(v * v for v in q)), 1.0, places=9)
        neg0 = tuple(-v for v in q0)
        neg1 = tuple(-v for v in q1)
        for t in (0.0, 0.2, 0.4, duration):
            q = tm.blend_quat_hermite(q0, omega0, q1, omega1, duration, t)
            neg = tm.blend_quat_hermite(neg0, omega0, neg1, omega1, duration, t)
            self.assertLess(tm.quat_angle_deg(q, neg), 1e-9)
            for a, b in zip(q, neg):
                self.assertAlmostEqual(a, -b, places=9)
        with self.assertRaises(ValueError):
            tm.blend_quat_hermite(q0, omega0, q1, omega1, 0.0, 0.0)

    def test_candidate_enumerator_bounds_and_validation(self):
        with self.assertRaisesRegex(ValueError, "100,000"):
            tm.enumerate_candidate_frames(0, 60, 1e-12)
        from shared.transition import _preview_timeline
        spec = _base_spec()
        rows = _preview_timeline(spec, 45, 0, (0, 60), (0, 60), 30 / 1.001)
        for a, b in zip(rows, rows[1:]):
            self.assertAlmostEqual(b["time_s"] - a["time_s"], 1.001 / 30, delta=1e-6)
        self.assertEqual(tm.enumerate_candidate_frames(0.0, 10.0, 2.5), [0.0, 2.5, 5.0, 7.5, 10.0])
        self.assertEqual(
            tm.enumerate_candidate_frames(0.5, 2.5, 0.75),
            [0.5, 1.25, 2.0, 2.5],
        )
        self.assertEqual(tm.enumerate_candidate_frames(3.0, 3.0, 1.0), [3.0])
        for args in ((0.0, 1.0, 0.0), (0.0, 1.0, -1.0), (2.0, 1.0, 0.5)):
            with self.assertRaises(ValueError):
                tm.enumerate_candidate_frames(*args)

    def test_phase_markers_support_gating_and_compatibility(self):
        markers = [
            {"frame": 0.0, "phase": "left", "support": ["foot.L"]},
            {"frame": 15.0, "phase": "right", "support": ["foot.R"]},
        ]
        self.assertIsNone(tm.phase_at_frame(markers, -1.0))
        self.assertEqual(tm.phase_at_frame(markers, 14.5)["phase"], "left")
        self.assertEqual(tm.active_support(markers, 15.0), {"foot.R"})
        self.assertEqual(tm.active_support(markers, 15.0, {"foot.R": "foot.R"}), {"foot.R"})
        self.assertEqual(tm.active_support(markers, 0.0, {"foot.L": "foot_left"}), {"foot_left"})
        self.assertEqual(tm.active_support(None, 0.0), set())
        self.assertEqual(tm.active_support([{"frame": 0, "phase": "flight"}], 0.0), set())

        out = [{"frame": 0, "phase": "idle", "support": ["foot.L", "foot.R"]}]
        inc = [
            {"frame": 0, "phase": "walk_left", "support": ["foot.L"]},
            {"frame": 15, "phase": "walk_right", "support": ["foot.R"]},
        ]
        contact = {
            "id": "plant", "bone": "foot.L", "required": True,
            "require_support_phase": True, "scope": ["outgoing_tail", "transition", "incoming_head"],
        }
        ok, reasons = tm.contact_compatibility(contact, out, inc, 45.0, 0.0)
        self.assertTrue(ok)
        self.assertEqual(reasons, [])
        ok, reasons = tm.contact_compatibility(contact, out, inc, 45.0, 15.0)
        self.assertFalse(ok)
        self.assertTrue(any("incoming phase does not support" in r for r in reasons))
        gated = dict(contact, scope=["incoming_head"])
        self.assertFalse(tm.contact_compatibility(gated, out, inc, 45.0, 15.0)[0])
        ungated = dict(contact, require_support_phase=False)
        self.assertTrue(tm.contact_compatibility(ungated, out, inc, 45.0, 15.0)[0])
        optional = dict(contact, required=False)
        self.assertTrue(tm.contact_compatibility(optional, out, inc, 45.0, 15.0)[0])

        self.assertEqual(tm.window_phase_score(out, inc, 45.0, 0.0), 1.0)
        self.assertEqual(tm.window_phase_score(out, inc, 45.0, 15.0), 1.0)
        disjoint = [{"frame": 0, "phase": "arm", "support": ["arm.L"]}]
        self.assertEqual(tm.window_phase_score(disjoint, inc, 45.0, 15.0), 2.0)
        same_support = [{"frame": 0, "phase": "other", "support": ["foot.L"]}]
        self.assertEqual(tm.window_phase_score(same_support, inc, 45.0, 0.0), 0.0)
        self.assertEqual(tm.window_phase_score(
            out, [{"frame": 0, "phase": "idle", "support": ["foot.R", "foot.L"]}], 45.0, 0.0,
        ), 0.0)
        self.assertEqual(tm.window_phase_score(None, inc, 45.0, 0.0), 0.0)

    def test_compare_window_states_is_root_alignment_invariant(self):
        state_out = _state()
        state_in = _state()
        velocity_out = _velocity()
        velocity_in = _velocity()
        bones = ["root", "foot.L"]
        base = tm.compare_window_states(
            state_out=state_out, velocity_out=velocity_out, state_in=state_in,
            velocity_in=velocity_in, bones=bones, root_bone="root", up_axis="Z",
        )
        for key in ("pose_deg", "aligned_position_mm", "linear_velocity_m_s", "angular_velocity_deg_s"):
            self.assertAlmostEqual(base[key], 0.0, places=6)
        self.assertAlmostEqual(base["heading_delta_deg"], 0.0, places=6)

        delta = 40.0
        rotated_in = copy.deepcopy(state_in)
        rotated_in["root_quat"] = list(quat_from_axis_angle_xyzw((0.0, 0.0, 1.0), 20.0 + delta))
        rotated_in["local_quats"]["root"] = list(rotated_in["root_quat"])
        rotated_in["root_pos"] = _rotate(rotated_in["root_pos"], delta)
        for bone, head in rotated_in["heads"].items():
            rotated_in["heads"][bone] = _rotate(head, delta)
        rotated_vel = copy.deepcopy(velocity_in)
        rotated_vel["root_linear_m_s"] = _rotate(velocity_in["root_linear_m_s"], delta)
        rotated_vel["root_angular_deg_s"] = _rotate(velocity_in["root_angular_deg_s"], delta)
        aligned = tm.compare_window_states(
            state_out=state_out, velocity_out=velocity_out, state_in=rotated_in,
            velocity_in=rotated_vel, bones=bones, root_bone="root", up_axis="Z",
        )
        self.assertAlmostEqual(aligned["heading_delta_deg"], delta, places=6)
        for key in ("pose_deg", "aligned_position_mm", "linear_velocity_m_s", "angular_velocity_deg_s"):
            self.assertAlmostEqual(aligned[key], 0.0, places=6)

        faster_in = copy.deepcopy(state_in)
        faster_vel = _velocity(linear=(0.2, 0.6, 0.0), yaw_rate=9.0, foot_omega=(1.0, 2.0, 10.0))
        diff = tm.compare_window_states(
            state_out=state_out, velocity_out=velocity_out, state_in=faster_in,
            velocity_in=faster_vel, bones=bones, root_bone="root", up_axis="Z",
        )
        self.assertAlmostEqual(diff["linear_velocity_m_s"], 0.1, places=6)
        self.assertAlmostEqual(diff["root_yaw_rate_diff_deg_s"], 4.0, places=6)
        self.assertAlmostEqual(diff["max_bone_angular_velocity_diff_deg_s"], math.sqrt(49.0), places=6)
        self.assertAlmostEqual(diff["angular_velocity_deg_s"], math.sqrt(49.0), places=6)

        translated_in = copy.deepcopy(state_in)
        translated_in["root_pos"] = [0.2 + 2.5, 1.0 - 1.25, 0.9 + 0.5]
        translated_in["heads"]["root"] = list(translated_in["root_pos"])
        translated_in["heads"]["foot.L"][0] += 2.5
        translated_in["heads"]["foot.L"][1] -= 1.25
        translated_in["heads"]["foot.L"][2] += 0.5
        translated = tm.compare_window_states(
            state_out=state_out, velocity_out=velocity_out, state_in=translated_in,
            velocity_in=velocity_in, bones=bones, root_bone="root", up_axis="Z",
        )
        self.assertAlmostEqual(translated["aligned_position_mm"], 0.0, places=4)

        moved_in = copy.deepcopy(state_in)
        moved_in["heads"]["foot.L"][0] += 0.01
        moved = tm.compare_window_states(
            state_out=state_out, velocity_out=velocity_out, state_in=moved_in,
            velocity_in=velocity_in, bones=bones, root_bone="root", up_axis="Z",
        )
        self.assertAlmostEqual(moved["aligned_position_mm"], 10.0, places=4)
        self.assertAlmostEqual(moved["pose_deg"], 0.0, places=6)

    def test_rank_candidates_tie_break_rejections_and_determinism(self):
        search = copy.deepcopy(DEFAULT_SEARCH)
        search["max_reported_rejections"] = 1
        entry = {
            "out_frame": 10.0, "in_frame": 2.0, "phase_score": 0.0, "pose_deg": 5.0,
            "aligned_position_mm": 0.0, "linear_velocity_m_s": 0.0, "angular_velocity_deg_s": 0.0,
            "compatible": True, "rejection_reasons": [],
        }
        tie_late = dict(entry, out_frame=12.0, in_frame=0.0)
        tie_early = dict(entry, out_frame=9.0, in_frame=4.0)
        tie_second = dict(entry, out_frame=9.0, in_frame=3.0)
        rejected_a = dict(entry, out_frame=1.0, in_frame=1.0, compatible=False,
                          rejection_reasons=["plant: unsupported"])
        rejected_b = dict(entry, out_frame=2.0, in_frame=1.0, compatible=False,
                          rejection_reasons=["plant: unsupported"])
        entries = [entry, tie_late, rejected_b, tie_second, rejected_a, tie_early]
        first = tm.rank_candidates(entries, search)
        second = tm.rank_candidates(list(reversed(entries)), search)
        self.assertEqual(first["selected"]["out_frame"], 9.0)
        self.assertEqual(first["selected"]["in_frame"], 3.0)
        self.assertEqual(
            [(r["out_frame"], r["in_frame"]) for r in first["ranked"]],
            [(9.0, 3.0), (9.0, 4.0), (10.0, 2.0), (12.0, 0.0)],
        )
        self.assertEqual(first["selected"], second["selected"])
        self.assertEqual(first["rejected_total"], 2)
        self.assertEqual(len(first["rejected_candidates"]), 1)
        self.assertEqual(first["rejected_trimmed"], 1)
        self.assertEqual(first["rejected_candidates"][0]["out_frame"], 1.0)
        self.assertEqual(first["candidates_evaluated"], 6)
        self.assertEqual(first["compatible_candidates"], 4)

        only_rejected = tm.rank_candidates([rejected_a], search)
        self.assertIsNone(only_rejected["selected"])
        self.assertEqual(only_rejected["ranked"], [])

    def test_evaluate_transition_motion_seams_negation_and_interior(self):
        frames = {"outgoing": (-0.1, 0.05), "transition": (0.0, 0.05), "incoming": (0.1, 0.05)}
        samples = _constant_samples(frames)
        tolerances = _motion_tolerances()
        report = tm.evaluate_transition_motion(
            samples=samples, bones=["foot.L"], root_bone="root", heading_axis="Z",
            tolerances=tolerances,
        )
        self.assertEqual(report["failures"], [])
        self.assertEqual(report["unverified"], [])
        self.assertEqual(report["coverage"]["seam_checks"], 2)
        self.assertEqual(report["coverage"]["samples"], {"outgoing": 3, "transition": 3, "incoming": 3})
        self.assertEqual(report["coverage"]["thresholds"], tolerances)
        self.assertIn("outgoing_to_transition.angular_velocity_step", report["worst"])
        self.assertIn("transition_to_incoming.linear_velocity_step", report["worst"])
        self.assertFalse(report["worst"]["outgoing_to_transition.pose"]["violated"])

        negated = copy.deepcopy(samples)
        for row in negated["incoming"]:
            for key in ("root_quat",):
                row[key] = [-v for v in row[key]]
            for store in ("local_quats",):
                for bone in list(row[store]):
                    row[store][bone] = [-v for v in row[store][bone]]
        # Outgoing stays untouched; transition/incoming seam sign flips must be equivalent.
        negated_report = tm.evaluate_transition_motion(
            samples=negated, bones=["foot.L"], root_bone="root", heading_axis="Z",
            tolerances=tolerances,
        )
        self.assertEqual(negated_report["failures"], [])

        bumped_frames = {"outgoing": (-0.3, 0.05), "transition": (0.0, 0.05), "incoming": (0.25, 0.05)}
        bumped = _constant_samples(bumped_frames, count=5)
        mid = bumped["transition"][2]
        mid["root_pos"] = [0.6, 0.0, 0.9]
        mid["heads"]["root"] = [0.6, 0.0, 0.9]
        mid["heads"]["foot.L"] = [0.72, 0.16, 0.0]
        bumped_report = tm.evaluate_transition_motion(
            samples=bumped, bones=["foot.L"], root_bone="root", heading_axis="Z",
            tolerances=tolerances, frames_by_phase={
                "outgoing": [-1.0, -0.5, 0.0, 0.5, 1.0],
                "transition": [0.0, 0.5, 1.0, 1.5, 2.0],
                "incoming": [2.0, 2.5, 3.0, 3.5, 4.0],
            },
        )
        codes = {row["code"] for row in bumped_report["failures"]}
        self.assertIn("linear_velocity_exceeded", codes)
        self.assertIn("linear_velocity_step", codes)
        self.assertFalse(any(code.startswith("seam_") for code in codes))
        self.assertTrue(all(row["phase"] == "transition" for row in bumped_report["failures"]))
        self.assertEqual(bumped_report["unverified"], [])
        self.assertTrue(all(isinstance(row["measured"], (int, float)) for row in bumped_report["failures"]))
        self.assertTrue(all(row["threshold"] is not None and row["units"] for row in bumped_report["failures"]))
        self.assertAlmostEqual(bumped_report["failures"][0]["time_s"], 0.1, places=6)

        sparse = copy.deepcopy(samples)
        sparse["incoming"][1]["t"] = sparse["incoming"][0]["t"]
        invalid = tm.evaluate_transition_motion(samples=sparse, bones=["foot.L"], root_bone="root",
                                                heading_axis="Z", tolerances=tolerances)
        self.assertEqual(invalid["unverified"][0]["code"], "non_monotonic_transition_samples")
        sparse = copy.deepcopy(samples)
        sparse["transition"] = sparse["transition"][:1]
        sparse_report = tm.evaluate_transition_motion(
            samples=sparse, bones=["foot.L"], root_bone="root", heading_axis="Z",
            tolerances=tolerances,
        )
        self.assertEqual(sparse_report["failures"], [])
        self.assertEqual(
            [row["code"] for row in sparse_report["unverified"]],
            ["insufficient_transition_samples"],
        )
        missing = copy.deepcopy(samples)
        del missing["outgoing"][0]["heads"]["foot.L"]
        missing["outgoing"][1]["heads"].pop("foot.L")
        missing["outgoing"][2]["heads"].pop("foot.L")
        missing_report = tm.evaluate_transition_motion(
            samples=missing, bones=["foot.L"], root_bone="root", heading_axis="Z",
            tolerances=tolerances,
        )
        self.assertIn("missing_transition_bone", {row["code"] for row in missing_report["unverified"]})


class TransitionDiscoveryTests(unittest.TestCase):
    def test_registry_help_capabilities_and_host_import(self):
        self.assertEqual(SUBCOMMAND_TO_MODULE["transition"], "shared.transition")
        entry = COMMANDS["transition"]
        self.assertEqual(entry["mode"], "blender")
        self.assertEqual(entry["skill"], "blender-rigging-animation")
        for item in ("first_failure", "selection", "transition_action", "seams", "contacts",
                     "preservation", "baseline_comparison", "fbx_roundtrip", "previews"):
            self.assertIn(item, entry["evidence"])
        output = render_subcommand_help(ROOT, "transition", "shared.transition", mode="blender")
        for flag in ("--transition-spec", "--out-blend", "--preview-dir", "--out-fbx",
                     "--skip-baseline", "--fbx-basis", "--joint-limits", "--result-json"):
            self.assertIn(flag, output)
        self.assertIn("Execution mode: blender", output)

        caps = build_capabilities(ROOT)
        row = next(item for item in caps["commands"] if item["name"] == "transition")
        self.assertEqual(row["mode"], "blender")
        self.assertIn("fbx_roundtrip", row["evidence"])
        skill = next(item for item in caps["skills"] if item["name"] == "blender-rigging-animation")
        self.assertIn("transition", skill["commands"])
        self.assertEqual(skill["execution"], "executable")
        self.assertNotIn("bpy", sys.modules)


if __name__ == "__main__":
    unittest.main()
