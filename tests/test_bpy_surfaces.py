"""Synthetic posed, baked and reimported surface-contact integration cases."""
from __future__ import annotations

import copy
import json
import math
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from shared import motion_verify as mv
from shared.motion_surfaces import mesh_topology_sha256

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "skills/core/blender-rigging-animation/references/motion-check.example.json"
RUN = ROOT / "skills/core/blender-core/scripts/run.py"


def _write(path, spec):
    path.write_text(json.dumps(spec), encoding="utf-8")
    return str(path)


def _scene(points, faces, poses, *, name="Placement", fps=24, uniform=1.0):
    import bpy
    from mathutils import Quaternion

    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.render.fps = fps
    data = bpy.data.armatures.new("ExampleSkeleton")
    rig = bpy.data.objects.new("ExampleRig", data)
    scene.collection.objects.link(rig)
    bpy.context.view_layer.objects.active = rig
    rig.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    bone = data.edit_bones.new("driver")
    bone.head, bone.tail = (0, 0, 0), (0, 1, 0)
    bpy.ops.object.mode_set(mode="OBJECT")
    rig.scale = (uniform,) * 3
    pb = rig.pose.bones["driver"]
    pb.rotation_mode = "QUATERNION"
    for frame, position, axis, radians in poses:
        pb.location = position
        pb.rotation_quaternion = Quaternion(axis, radians)
        pb.keyframe_insert("location", frame=frame)
        pb.keyframe_insert("rotation_quaternion", frame=frame)
    act = rig.animation_data.action
    act.name = name
    for curve in act.layers[0].strips[0].channelbag(rig.animation_data.action_slot).fcurves:
        for key in curve.keyframe_points:
            key.interpolation = "LINEAR"
    mesh = bpy.data.meshes.new("PadMesh")
    mesh.from_pydata(points, [], faces)
    for p in mesh.polygons:
        p.use_smooth = True
    mesh.uv_layers.new(name="UVMap")
    pad = bpy.data.objects.new("Pad", mesh)
    scene.collection.objects.link(pad)
    vg = pad.vertex_groups.new(name="driver")
    vg.add(list(range(len(points))), 1.0, "REPLACE")
    mod = pad.modifiers.new("Skin", "ARMATURE")
    mod.object = rig
    pad.parent = rig
    return scene, rig, pad


def _pose(frame, p=(0, 0, 0), axis=(0, 0, 1), angle=0):
    return frame, p, axis, angle


def _example_scene(*, integer=False):
    start, held, release, end = (1, 2, 3, 5) if integer else (1, 2.2, 3, 4.2)
    return _scene(
        [(-.02, -.02, .1), (.02, -.02, .1), (0, .02, .1)], [(0, 1, 2)],
        [_pose(start), _pose(held), _pose(release, (0, 0, .02)), _pose(end, (0, 0, .02))],
    )


def _example(integer=False):
    spec = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    # Release speed is measured independently of the surface outcome.
    if integer:
        clip = spec["clips"][0]
        clip["frame_end"] = 5
        clip["surface_intervals"][0]["frame_end"] = 2
        clip["surface_intervals"][1]["frame_end"] = 5
        clip["surface_intervals"][2]["frame_start"] = 2
        clip["surface_intervals"][3]["frame_end"] = 5
        clip["object_tracks"]["box"][-1]["time_s"] = 4 / 24
    return spec


def _evaluate(path, spec, **kwargs):
    return mv.run(motion_spec=_write(path, spec), **kwargs)


def _interval(report, name):
    return report["clips"]["Placement"]["surface_intervals"][name]


def _bench_spec(t0=1, t1=3, mode="locked"):
    spec = _example()
    spec["surface_pairs"] = [spec["surface_pairs"][1]]
    pair = spec["surface_pairs"][0]
    pair["id"] = "pad_on_plane"
    pair["subject"] = {"kind": "mesh", "object": "Pad"}
    interval = {"id": "plant", "pair": "pad_on_plane", "phase": "plant", "role": "support",
                "frame_start": t0, "frame_end": t1,
                "allowed_motion": {"mode": mode, "orientation_vertices": [0, 1]},
                "tolerances": {"max_gap_mm": 2, "max_penetration_mm": 1, "max_drift_mm": 3, "max_twist_deg": 4}}
    spec["clips"] = [{"name": "Placement", "type": "one_shot", "frame_start": t0, "frame_end": t1,
                      "surface_intervals": [interval]}]
    return spec, pair, interval


def _hollow_ring():
    """Watertight material around an open through bore; no artificial caps."""
    vertices = []
    for z, r in ((-.04, .10), (-.04, .04), (.04, .10), (.04, .04)):
        vertices.extend([[-r, -r, z], [r, -r, z], [r, r, z], [-r, r, z]])
    faces = []
    for i in range(4):
        j = (i + 1) % 4
        for a, b, c, d in ((i,j,j+8,i+8), (i+4,i+12,j+12,j+4), (i+8,j+8,j+12,i+12), (i,i+4,j+4,j)):
            faces.extend([[a, b, c], [a, c, d]])
    return {"kind": "patch", "vertices_m": vertices, "triangles": faces}


def _cli(args, artifact):
    import bpy

    # The embedded interpreter is not an ordinary Blender-side Python executable.
    import shutil
    host = shutil.which("python3") or sys.executable
    cmd = [host, str(RUN), *args, "--blender", bpy.app.binary_path, "--result-json", str(artifact)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    assert artifact.is_file(), (proc.returncode, proc.stderr, proc.stdout[-3000:])
    return proc.returncode, json.loads(artifact.read_text(encoding="utf-8"))


def _export(path, rig):
    import bpy

    bpy.ops.object.select_all(action="SELECT")
    bpy.context.view_layer.objects.active = rig
    bpy.ops.export_scene.fbx(filepath=str(path), use_selection=True, add_leaf_bones=False, bake_anim=True,
                            bake_anim_use_nla_strips=True, bake_anim_use_all_actions=False,
                            bake_anim_simplify_factor=0, axis_forward="-Z", axis_up="Y")


def run():
    import bpy

    passed = 0
    with tempfile.TemporaryDirectory(prefix="bak_surfaces_") as temp:
        path = Path(temp)
        doc = path / "motion.json"
        scene, rig, pad = _example_scene()
        spec = _example()
        good = _evaluate(doc, spec)
        assert good["passed"], good
        assert _interval(good, "hold")["status"] == "pass", good
        assert abs(_interval(good, "clear")["worst"]["gap_mm"]["measured"] - 20) < 0.001
        assert _interval(good, "release")["status"] == "exempt" and good["clips"]["Placement"]["transfers"][0]["status"] == "pass"
        assert good["clips"]["Placement"]["duration_s"] == round(3.2 / 24, 9)
        passed += 1

        # The same box is supported by two pairs at the handover. A third
        # pair must stay clear, including the tick before its declared phase.
        trial = copy.deepcopy(spec)
        clip = trial["clips"][0]
        clip.update(sample_rate_hz=24, sample_step=4)
        trial["surface_pairs"].append({
            "id": "strap_box", "item": "box", "side": "left", "calibration": "strap-r1",
            "subject": {"kind": "patch", "track": "strap",
                        "vertices_m": [[0, -.02, .08], [0, .02, .08], [0, 0, .13]],
                        "triangles": [[0, 1, 2]]},
            "surface": copy.deepcopy(trial["surface_pairs"][0]["surface"]),
            "reference_space": "surface", "penetration": "none"})
        clip["surface_intervals"].append({
            "id": "strap", "pair": "strap_box", "phase": "receive", "role": "clearance",
            "frame_start": 3, "frame_end": 4.2, "buffer_ticks": 2, "tolerances": {"max_crossings": 0}})
        clip["object_tracks"]["strap"] = [
            {"time_s": t / 24, "translation_m": [x, 0, 0], "rotation_xyzw": [0, 0, 0, 1]}
            for t, x in [(0, -.4), (3.2, -.2)]]
        clean = _evaluate(doc, trial)
        assert clean["passed"], clean
        _write(path / "clean_transfer.json", clean)
        clip["object_tracks"]["strap"][1]["translation_m"][0] = .88
        crossed = _evaluate(doc, trial)
        assert not crossed["passed"] and crossed["clips"]["Placement"]["transfers"][0]["status"] == "pass"
        hit = crossed["first_failure"]
        assert (hit["pair"], hit["item"], hit["side"], hit["phase"]) == ("strap_box", "box", "left", "receive"), hit
        assert hit["frame"] == 2 and abs(hit["time_s"] - 1 / 24) < 1e-6, hit
        assert hit["measured"] > hit["threshold"] == 0 and hit["units"] == "count", hit
        _write(path / "strap_crossing.json", crossed)
        # Remove the coincident receiver boundary to isolate source-tick scheduling.
        clip["surface_intervals"][1]["frame_start"] = 2.1
        assert _evaluate(doc, trial)["first_failure"]["frame"] == 2
        del trial["surface_pairs"][-1]["calibration"]
        unknown = _evaluate(doc, trial)
        assert not unknown["passed"] and unknown["unverified"][0]["code"] == "missing_surface_calibration"
        _write(path / "missing_calibration.json", unknown)
        sleeve = copy.deepcopy(spec)
        sleeve["surface_pairs"][0]["penetration"] = "both"
        sleeve["clips"][0]["surface_intervals"][2].update(role="flight", rigid_sleeve=True)
        assert _evaluate(doc, sleeve)["first_failure"]["code"] == "invalid_motion_input"
        passed += 1

        for v in pad.data.vertices:
            v.co.z += .035
        pad.data.update()
        detached = _evaluate(doc, spec)
        assert not detached["passed"] and detached["first_failure"]["code"] == "surface_gap", detached
        assert _interval(detached, "hold")["worst"]["gap_mm"]["measured"] > 34.99, detached
        for v in pad.data.vertices:
            v.co.z -= .035
        pad.data.vertices[0].co.z -= .02
        pad.data.update()
        embedded = _evaluate(doc, spec)
        assert not embedded["passed"] and embedded["first_failure"]["code"] == "surface_penetration", embedded
        hold = _interval(embedded, "hold")
        assert hold["worst"]["gap_mm"]["measured"] < 0.001 and hold["worst"]["penetration_mm"]["measured"] > 19.99
        passed += 1

        _example_scene()
        missing = copy.deepcopy(spec)
        del missing["clips"][0]["object_tracks"]["box"]
        bad = _evaluate(doc, missing)
        assert not bad["passed"] and bad["first_failure"]["code"] == "missing_surface_track", bad
        for interval in missing["clips"][0]["surface_intervals"]:
            interval["required"] = False
        missing["clips"][0].pop("transfers")
        optional = _evaluate(doc, missing, strict_warnings=True)
        assert optional["passed"] and optional["unverified"] and not optional["warnings"], optional
        open_shell = copy.deepcopy(spec)
        open_shell["surface_pairs"][0]["surface"]["triangles"] = [[4, 5, 6], [4, 6, 7]]
        bad = _evaluate(doc, open_shell)
        assert not bad["passed"] and bad["first_failure"]["code"] == "unreliable_signed_depth", bad
        passed += 1

        _scene([(-.015, -.015, 0), (.015, -.015, 0), (0, .015, 0)], [(0, 1, 2)], [_pose(1), _pose(3)])
        bore, pair, rule = _bench_spec()
        pair.update(surface=_hollow_ring(), penetration="subject_in_surface")
        del rule["allowed_motion"]
        rule.update(role="clearance", tolerances={"min_clearance_mm": 20, "max_penetration_mm": 1})
        cavity = _evaluate(doc, bore)
        assert cavity["passed"] and _interval(cavity, "plant")["worst"]["gap_mm"]["measured"] > 24.99, cavity["first_failure"]
        passed += 1

        # Receiver loses contact only during an abbreviated/redirected take.
        _example_scene()
        interrupted = copy.deepcopy(spec)
        interrupted["surface_pairs"][1]["surface"]["origin_m"][2] = -.04
        interrupted["clips"][0]["surface_intervals"][1].update(phase="interrupted_transfer", frame_end=2.2)
        bad = _evaluate(doc, interrupted)
        assert not bad["passed"] and bad["first_failure"]["target"] == "box_on_bench", bad
        assert _interval(bad, "hold")["status"] == "pass" and _interval(bad, "receive")["status"] == "fail", bad
        passed += 1

        # A different required support stays unverified or fails; a planted toe cannot clear it.
        scene, rig, toe = _scene([(0, 0, 0), (.05, 0, 0), (0, .04, 0)], [(0, 1, 2)], [_pose(1), _pose(3)])
        knee = toe.copy()
        knee.name, knee.location.z = "KneePad", .03
        scene.collection.objects.link(knee)
        separate, pair, rule = _bench_spec()
        separate["surface_pairs"].append({**pair, "id": "knee_on_plane", "subject": {"kind": "mesh", "object": knee.name}})
        separate["clips"][0]["surface_intervals"].append({**rule, "id": "knee", "pair": "knee_on_plane"})
        bad = _evaluate(doc, separate)
        assert _interval(bad, "plant")["status"] == "pass" and bad["first_failure"]["target"] == "knee_on_plane", bad
        stale = copy.deepcopy(separate)
        mapping = stale["surface_pairs"][0]["subject"]
        mapping.update(vertex_indices=[0, 1, 2], topology_sha256="0" * 64)
        bad = _evaluate(doc, stale)
        assert any(row["code"] == "stale_surface_mapping" for row in bad["unverified"])
        mapping["topology_sha256"] = mesh_topology_sha256(toe.data)
        stale["clips"][0]["surface_intervals"].pop()
        assert _evaluate(doc, stale)["passed"]
        passed += 1

        for translation, mode, expect in ((.05, "locked", "surface_drift"), (0, "locked", "surface_twist"),
                                           (0, "pivot", None), (.05, "pivot", "surface_drift")):
            _scene([(0, 0, 0), (.05, 0, 0), (0, .03, 0)], [(0, 1, 2)],
                   [_pose(1), _pose(3, (translation, 0, 0), angle=math.radians(20))])
            pivot, _, rule = _bench_spec(mode=mode)
            if mode == "pivot":
                rule["allowed_motion"]["anchor_vertex"] = 0
                rule["tolerances"]["max_twist_deg"] = 22
            elif translation:
                rule["tolerances"]["max_twist_deg"] = 22
            out = _evaluate(doc, pivot)
            assert (out["first_failure"] or {}).get("code") == expect and out["passed"] == (expect is None), out
        passed += 1

        # A faceted wheel rolls around Y on Z=0 with matched arc travel.
        radius, n, turn = .05, 64, math.pi / 4
        wheel = [(radius * math.sin(i * math.tau / n), y, radius * (1 - math.cos(i * math.tau / n)))
                 for i in range(n) for y in (-.01, .01)]
        faces = [(2*i, 2*i+1, 2*((i+1) % n)+1, 2*((i+1) % n)) for i in range(n)]
        # The rotation center is the geometry center; a translated bone-space mesh achieves this pivot.
        relative = [(x, y, z - radius) for x, y, z in wheel]
        for travel, expected in ((radius * turn, True), (0, False)):
            _scene(relative, faces,
                   [_pose(1, (0, 0, radius)), _pose(13, (travel, 0, radius), axis=(0, 1, 0), angle=turn)])
            roll, _, rule = _bench_spec(1, 13, "roll")
            out = _evaluate(doc, roll)
            assert out["passed"] == expected, out
            if not expected:
                assert out["first_failure"]["code"] == "surface_drift", out
        passed += 1

        # Rigid frame moves and rotates while the loaded patch stays on a sloped plane.
        _example_scene()
        moving, pair, _ = _bench_spec()
        pair["subject"] = {"kind": "patch", "track": "lift", "vertices_m": [[0,0,0],[.03,0,0],[0,.03,0]],
                           "triangles": [[0,1,2]]}
        pair["surface"]["track"] = "lift"
        moving["clips"][0]["object_tracks"] = {"lift": [
            {"time_s": 0, "translation_m": [0,0,0], "rotation_xyzw": [0, 0, 0, 1]},
            {"time_s": 2/24, "translation_m": [.15,.08,.1], "rotation_xyzw": [0, .2588190451, 0, .9659258263]},
        ]}
        good = _evaluate(doc, moving)
        assert good["passed"], good
        pair["reference_space"] = "world"
        bad = _evaluate(doc, moving)
        assert not bad["passed"] and bad["first_failure"]["code"] == "surface_drift", bad
        passed += 1

        # Open real shell + watertight proxy: signed depth comes from the proxy,
        # gap still measures the real patch, and embedding still fails closed.
        _, _, pad = _example_scene()
        proxied = copy.deepcopy(spec)
        proxied["surface_pairs"][0]["surface"]["triangles"] = [[4, 5, 6], [4, 6, 7]]
        proxied["surface_pairs"][0]["proxy_surface"] = copy.deepcopy(_example()["surface_pairs"][0]["surface"])
        good = _evaluate(doc, proxied)
        assert good["passed"], good
        pad.data.vertices[0].co.z -= .02
        pad.data.update()
        bad = _evaluate(doc, proxied)
        assert not bad["passed"] and bad["first_failure"]["code"] == "surface_penetration", bad
        passed += 1

        # Handover buffer: penetration on a buffer frame fails, distance there does not.
        for z_off, expected in ((-0.02, "surface_penetration"), (0.05, None)):
            _scene([(0, 0, 0), (.05, 0, 0), (0, .04, 0)], [(0, 1, 2)],
                   [_pose(1, (0, 0, z_off)), _pose(2), _pose(3), _pose(4)])
            buffered, _, rule = _bench_spec(2, 3)
            buffered["clips"][0]["frame_start"] = 1
            rule["buffer_ticks"] = 1
            out = _evaluate(doc, buffered)
            assert (out["first_failure"] or {}).get("code") == expected and out["passed"] == (expected is None), out
            if expected is None:
                coverage = _interval(out, "plant")["coverage"]
                assert coverage["declared_frame_range"] == [2, 3] and coverage["frame_range"] == [1, 3], coverage
                assert coverage["buffer_ticks"] == 1 and coverage["buffer_clamped"], coverage
        passed += 1

        # Clearance distance is not blanket-excluded in the buffer either.
        _scene([(0, 0, 0), (.05, 0, 0), (0, .04, 0)], [(0, 1, 2)],
               [_pose(1, (0, 0, 0.005)), _pose(2, (0, 0, 0.03)), _pose(3, (0, 0, 0.03))])
        clearance_buffered, _, rule = _bench_spec(2, 3)
        clearance_buffered["clips"][0]["frame_start"] = 1
        del rule["allowed_motion"]
        rule.update(role="clearance", buffer_ticks=1,
                    tolerances={"min_clearance_mm": 20, "max_penetration_mm": 1})
        out = _evaluate(doc, clearance_buffered)
        assert not out["passed"] and out["first_failure"]["code"] == "surface_clearance", out
        assert abs(out["first_failure"]["measured"] - 5) < 0.01, out
        _scene([(0, 0, 0), (.05, 0, 0), (0, .04, 0)], [(0, 1, 2)],
               [_pose(1, (0, 0, 0.005)), _pose(2, (0, 0, 0.03)), _pose(3, (0, 0, 0.03))])
        clearance_buffered["clips"][0]["surface_intervals"][0].pop("buffer_ticks")
        assert _evaluate(doc, clearance_buffered)["passed"]
        passed += 1

        # Rigid sleeve: glove sheet vs open sleeve shell, bidirectional depth via proxies.
        def _box_patch(x0, x1, y0, y1, z0, z1, open_top=False):
            tris = [[0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7],
                    [0, 1, 5], [0, 5, 4], [1, 2, 6], [1, 6, 5],
                    [2, 3, 7], [2, 7, 6], [3, 0, 4], [3, 4, 7]]
            if open_top:
                tris = tris[:2] + tris[4:]
            return {"kind": "patch",
                    "vertices_m": [[x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
                                   [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]],
                    "triangles": tris}

        for glove_z, expected_pass in ((0.05, True), (0.02, False)):
            _, rig, _pad = _scene([(-.02, -.02, 0), (.02, -.02, 0), (0, .02, 0)], [(0, 1, 2)],
                                  [_pose(1, (0, 0, glove_z)), _pose(3, (0, 0, glove_z))])
            proxy_mesh = bpy.data.meshes.new("GloveProxyMesh")
            proxy_mesh.from_pydata(
                [[-.025, -.025, -.002], [.025, -.025, -.002], [.025, .025, -.002], [-.025, .025, -.002],
                 [-.025, -.025, .002], [.025, -.025, .002], [.025, .025, .002], [-.025, .025, .002]],
                [], [[0, 3, 2, 1], [4, 5, 6, 7], [0, 1, 5, 4], [1, 2, 6, 5], [2, 3, 7, 6], [3, 0, 4, 7]])
            glove_proxy = bpy.data.objects.new("GloveProxy", proxy_mesh)
            bpy.context.scene.collection.objects.link(glove_proxy)
            proxy_vg = glove_proxy.vertex_groups.new(name="driver")
            proxy_vg.add(list(range(8)), 1.0, "REPLACE")
            proxy_mod = glove_proxy.modifiers.new("Skin", "ARMATURE")
            proxy_mod.object = rig
            glove_proxy.parent = rig
            sleeve, pair, rule = _bench_spec(1, 3)
            pair.update(surface=_box_patch(-.03, .03, -.03, .03, 0, .04, open_top=True),
                        proxy_surface=_box_patch(-.03, .03, -.03, .03, 0, .04),
                        proxy_subject={"kind": "mesh", "object": "GloveProxy"},
                        penetration="both")
            del rule["allowed_motion"]
            rule.update(role="clearance", rigid_sleeve=True,
                        tolerances={"min_clearance_mm": 0, "max_penetration_mm": 1})
            out = _evaluate(doc, sleeve)
            assert out["passed"] == expected_pass, out
            if not expected_pass:
                assert out["first_failure"]["code"] == "surface_penetration", out
        passed += 1

        # Finger phalanx chain: per-tick cap and MCP/PIP/DIP flexion curves gate motion.
        def _finger_scene(poses):
            from mathutils import Quaternion

            bpy.ops.wm.read_factory_settings(use_empty=True)
            scene = bpy.context.scene
            scene.render.fps = 90
            data = bpy.data.armatures.new("FingerSkeleton")
            rig = bpy.data.objects.new("FingerRig", data)
            scene.collection.objects.link(rig)
            bpy.context.view_layer.objects.active = rig
            rig.select_set(True)
            bpy.ops.object.mode_set(mode="EDIT")
            bones = {}
            for name, head, tail, parent in (
                    ("hand", (0, 0, 0), (0, .05, 0), None),
                    ("finger3-1.L", (0, .05, 0), (0, .09, 0), "hand"),
                    ("finger3-2.L", (0, .09, 0), (0, .12, 0), "finger3-1.L"),
                    ("finger3-3.L", (0, .12, 0), (0, .14, 0), "finger3-2.L")):
                bone = data.edit_bones.new(name)
                bone.head, bone.tail = head, tail
                bones[name] = bone
            bones["finger3-1.L"].parent = bones["hand"]
            bones["finger3-2.L"].parent = bones["finger3-1.L"]
            bones["finger3-3.L"].parent = bones["finger3-2.L"]
            bpy.ops.object.mode_set(mode="OBJECT")
            for frame, flex in poses:
                for bone_name, deg in zip(("finger3-1.L", "finger3-2.L", "finger3-3.L"), flex):
                    pb = rig.pose.bones[bone_name]
                    pb.rotation_mode = "QUATERNION"
                    pb.rotation_quaternion = Quaternion((1, 0, 0), math.radians(deg))
                    pb.keyframe_insert("rotation_quaternion", frame=frame)
            act = rig.animation_data.action
            act.name = "FingerTest"
            for curve in act.layers[0].strips[0].channelbag(rig.animation_data.action_slot).fcurves:
                for key in curve.keyframe_points:
                    key.interpolation = "LINEAR"
            return rig

        def _finger_joint(parent, child, cap=False):
            joint = {
                "parent_bone": parent, "child_bone": child, "measure_type": "hinge_from_straight",
                "neutral_mode": "straight_limb", "calibration_status": "calibrated",
                "axes": [{"name": "flexion", "component": "swing_x", "sign": 1.0,
                          "axis_blender": [1.0, 0.0, 0.0], "axis_unity": [1.0, 0.0, 0.0],
                          "working_range_deg": [0.0, 120.0], "outer_bound_deg": [0.0, 140.0]}],
            }
            if cap:
                joint.update(max_rotation_per_tick_deg=18.0, tick_rate_hz=90.0)
            return joint

        finger_profile_path = _write(path / "finger_limits.json", {
            "schema_version": "1.0", "profile_id": "finger_test_limits",
            "units": {"length": "m", "time": "s", "angle": "deg", "angular_velocity": "deg/s"},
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
                "uncalibrated_policy": "report_unverified", "shortest_path_quaternions": True,
                "working_breach_severity": "warning", "outer_breach_severity": "fail",
            },
            "joints": {
                "finger_mcp": _finger_joint("hand", "finger3-1.L", cap=True),
                "finger_pip": _finger_joint("finger3-1.L", "finger3-2.L"),
                "finger_dip": _finger_joint("finger3-2.L", "finger3-3.L"),
            },
            "finger_chains": {"middle_L": {
                "joints": {"mcp": "finger_mcp", "pip": "finger_pip", "dip": "finger_dip"},
                "min_total_flexion_deg": 80.0, "min_ratio_to_proximal": 0.3}},
        })
        finger_spec = {
            "schema_version": "1.1", "spec_id": "finger_test", "armature_name": "FingerRig",
            "sample_rate_hz": 90.0,
            "defaults": {"max_angular_velocity_deg_s": 100000.0, "max_angular_accel_step_deg_s": 100000.0},
            "clips": [{"name": "FingerTest", "type": "one_shot", "frame_start": 1, "frame_end": 3,
                       "requested_joints": ["finger_mcp", "finger_pip", "finger_dip"]}],
        }

        def _finger_run(poses):
            _finger_scene(poses)
            return mv.run(motion_spec=_write(doc, finger_spec), joint_limits=finger_profile_path)

        good = _finger_run([(1, (20, 40, 50)), (3, (20, 40, 50))])
        assert good["passed"], good
        assert good["clips"]["FingerTest"]["finger_continuity"]["max_deg_per_tick"] < 0.001, good
        bad = _finger_run([(1, (0, 2, 4)), (3, (0, 2, 4))])
        assert not bad["passed"] and any(r["code"] == "finger_hyperstraight" for r in bad["failures"]), bad
        bad = _finger_run([(1, (20, 40, 50)), (2, (68, 40, 50)), (3, (68, 40, 50))])
        assert not bad["passed"] and bad["first_failure"]["code"] == "finger_rotation_per_tick_exceeded", bad
        assert bad["clips"]["FingerTest"]["finger_continuity"]["worst_joint"] == "finger_mcp", bad
        _write(path / "finger_snap.json", bad)
        # The same snap passes under an action-specific clip cap (60 deg/tick).
        override_spec = copy.deepcopy(finger_spec)
        override_spec["clips"][0]["finger_rotation_limits"] = {"finger_mcp": 60.0}
        _finger_scene([(1, (20, 40, 50)), (2, (68, 40, 50)), (3, (68, 40, 50))])
        assert mv.run(motion_spec=_write(doc, override_spec), joint_limits=finger_profile_path)["passed"]
        # The same 48-degree rotation spread over four ticks is 12 deg/tick by
        # elapsed time and passes: the cap measures time, not sample count.
        spread = _finger_run([(1, (20, 40, 50)), (5, (68, 40, 50))])
        assert spread["passed"], spread
        assert abs(spread["clips"]["FingerTest"]["finger_continuity"]["max_deg_per_tick"] - 12) < 0.25, spread
        capped = copy.deepcopy(finger_spec)
        clip = capped["clips"][0]
        del clip["requested_joints"]
        clip["finger_rotation_limits"] = {"finger_mcp": 18}
        assert _evaluate(doc, capped)["first_failure"]["code"] == "missing_joint_profile"
        clip["finger_rotation_limits"] = {"typo": 18}
        assert _evaluate(doc, capped, joint_limits=finger_profile_path)["first_failure"]["code"] == "incomplete_finger_check"
        clip["finger_rotation_limits"] = {"finger_mcp": 18}
        capped["joint_limits_checks"] = {"enabled": False}
        assert _evaluate(doc, capped, joint_limits=finger_profile_path)["first_failure"]["code"] == "conflicting_joint_checks"
        del capped["joint_limits_checks"]
        clip["requested_joints"] = ["finger_pip"]
        assert _evaluate(doc, capped, joint_limits=finger_profile_path)["first_failure"]["code"] == "incomplete_finger_check"
        del clip["requested_joints"]
        clip["frame_end"] = 1
        empty = _evaluate(doc, capped, joint_limits=finger_profile_path)
        assert not empty["passed"] and any(r["code"] == "finger_check_incomplete" for r in empty["unverified"]), empty
        assert not mv.run(joint_limits=finger_profile_path)["passed"]
        bad = _finger_run([(1, (80, 10, 50)), (3, (80, 10, 50))])
        assert not bad["passed"] and any(r["code"] == "finger_flexion_ratio_breach" for r in bad["failures"]), bad
        passed += 1

        # Open strap crossing a carrier patch during transfer: crossing is
        # distinct from penetration depth (penetration "none", no solid).
        def _strap_spec(crossing):
            strap_spec, pair, rule = _bench_spec(1, 3)
            pair.update(
                subject={"kind": "patch", "track": "strap",
                         "vertices_m": [[0, -.02, -.02], [0, .02, -.02], [0, 0, .03]],
                         "triangles": [[0, 1, 2]]},
                surface={"kind": "patch",
                         "vertices_m": [[-.03, -.03, .01], [.03, -.03, .01], [0, .03, .01]],
                         "triangles": [[0, 1, 2]]},
                penetration="none")
            pair["side"] = "left"
            del rule["allowed_motion"]
            rule.update(role="clearance", phase="transfer",
                        tolerances={"min_clearance_mm": 0, "max_crossings": 0})
            strap_spec["clips"][0]["object_tracks"] = {"strap": [
                {"time_s": 0, "translation_m": [-0.06, 0, 0], "rotation_xyzw": [0, 0, 0, 1]},
                {"time_s": 2 / 24, "translation_m": [0.06 if crossing else -0.05, 0, 0],
                 "rotation_xyzw": [0, 0, 0, 1]}]}
            return strap_spec

        _example_scene()
        # Cross the diagonals of both triangulated squares at the same point.
        # Edge contact at the outer boundary and coplanar overlap are not cuts.
        squares = _strap_spec(False)
        pair = squares["surface_pairs"][0]
        squares["clips"][0]["surface_intervals"][0]["tolerances"] = {"max_crossings": 0}
        triangles = [[0, 1, 2], [0, 2, 3]]
        pair["surface"] = {"kind": "patch", "vertices_m": [[-1,-1,0], [1,-1,0], [1,1,0], [-1,1,0]],
                           "triangles": triangles}
        for x, depth, expected in [(0, "none", False), (.001, "both", False), (1, "none", True)]:
            pair["penetration"] = depth
            pair["subject"] = {"kind": "patch", "vertices_m": [[x,-1,-1], [x,1,-1], [x,1,1], [x,-1,1]],
                               "triangles": triangles}
            result = _evaluate(doc, squares)
            assert result["passed"] == expected, result["first_failure"]
            if not expected:
                assert result["first_failure"]["code"] == "surface_crossing", result["first_failure"]
        pair["subject"] = pair["surface"]
        assert _evaluate(doc, squares)["passed"]
        pair["subject"] = {"kind": "patch", "vertices_m": [[0,-1,-1], [0,1,-1], [0,1,1], [0,-1,1]],
                           "triangles": triangles}
        pair["surface"] = {"kind": "patch",
                           "vertices_m": [[x, y, 0] for y in (-1, 1) for x in (-1, 0, 1)],
                           "triangles": [[0,1,4], [0,4,3], [1,2,5], [1,5,4]]}
        assert _evaluate(doc, squares)["first_failure"]["code"] == "surface_crossing"
        passed += 1
        clean = _evaluate(doc, _strap_spec(False))
        assert clean["passed"], clean
        crossed = _evaluate(doc, _strap_spec(True))
        assert not crossed["passed"] and crossed["first_failure"]["code"] == "surface_crossing", crossed
        assert crossed["first_failure"]["measured"] >= 1 and crossed["first_failure"]["threshold"] == 0, crossed
        assert crossed["first_failure"]["pair"] == "pad_on_plane" and crossed["first_failure"]["phase"] == "transfer", crossed
        strap_interval = _interval(crossed, "plant")
        assert strap_interval["side"] == "left" and "penetration_mm" not in strap_interval["worst"], strap_interval
        # Missing required evidence stays unverified, never a pass.
        missing_spec = _strap_spec(False)
        del missing_spec["clips"][0]["object_tracks"]["strap"]
        missing = _evaluate(doc, missing_spec)
        assert not missing["passed"] and any(
            r["code"] == "missing_surface_track" for r in missing["unverified"]), missing
        passed += 1

        # Simultaneous declarations: the grip holds while the strap crosses in
        # the same transfer phase; each pair is judged on its own relation.
        _scene([(-.02, -.02, 0), (.02, -.02, 0), (0, .02, 0)], [(0, 1, 2)], [_pose(1), _pose(3)])
        combo, _, _ = _bench_spec(1, 3)
        combo["surface_pairs"].append({
            "id": "strap_on_carrier", "item": "strap_item", "side": "left",
            "calibration": "generic-strap-r1",
            "subject": {"kind": "patch", "track": "strap",
                        "vertices_m": [[0, -.02, -.02], [0, .02, -.02], [0, 0, .03]],
                        "triangles": [[0, 1, 2]]},
            "surface": {"kind": "patch",
                        "vertices_m": [[-.03, -.03, .01], [.03, -.03, .01], [0, .03, .01]],
                        "triangles": [[0, 1, 2]]},
            "reference_space": "surface", "penetration": "none"})
        combo["clips"][0]["surface_intervals"].append({
            "id": "strap", "pair": "strap_on_carrier", "phase": "transfer", "role": "clearance",
            "frame_start": 1, "frame_end": 3,
            "tolerances": {"min_clearance_mm": 0, "max_crossings": 0}})
        combo["clips"][0]["object_tracks"] = {"strap": [
            {"time_s": 0, "translation_m": [-0.06, 0, 0], "rotation_xyzw": [0, 0, 0, 1]},
            {"time_s": 2 / 24, "translation_m": [0.06, 0, 0], "rotation_xyzw": [0, 0, 0, 1]}]}
        simultaneous = _evaluate(doc, combo)
        assert not simultaneous["passed"], simultaneous
        assert _interval(simultaneous, "plant")["status"] == "pass", simultaneous
        assert _interval(simultaneous, "strap")["status"] == "fail", simultaneous
        assert simultaneous["first_failure"]["code"] == "surface_crossing", simultaneous
        assert simultaneous["first_failure"]["pair"] == "strap_on_carrier", simultaneous
        assert simultaneous["first_failure"]["phase"] == "transfer", simultaneous
        passed += 1

        # Source via CLI, then fresh FBX import. Only the export contains the defective pad.
        _, rig, pad = _example_scene(integer=True)
        spec_rt = _example(integer=True)
        blend, bake = path / "placement.blend", path / "baked.blend"
        clean_fbx, bad_fbx = path / "good.fbx", path / "bad.fbx"
        mv.stage_nla_actions_safe(rig, [rig.animation_data.action])
        bpy.ops.wm.save_as_mainfile(filepath=str(blend))
        bpy.ops.wm.save_as_mainfile(filepath=str(bake))
        _export(clean_fbx, rig)
        for v in pad.data.vertices:
            v.co.z += .04
        pad.data.update()
        _export(bad_fbx, rig)
        common = ["--blend", str(blend), "--motion-spec", _write(doc, spec_rt), "--baked-blend", str(bake)]
        rc, control = _cli(["motion", *common, "--fbx", str(clean_fbx)], path / "motion_good.json")
        assert rc == 0 and control["passed"] and control["fbx_roundtrip"]["passed"], control.get("first_failure")
        rc, bad = _cli(["motion", *common, "--fbx", str(bad_fbx)], path / "motion_bad.json")
        assert rc == 1 and not bad["passed"] and bad["source_report"]["passed"] and bad["baked_report"]["passed"], bad
        assert bad["first_failing_stage"] == "fbx_roundtrip" and bad["first_failure"]["code"] == "surface_gap", bad
        assert bad["surface_summary"]["Placement"]["pad_on_box"]["first_failing_stage"] == "fbx_roundtrip"
        passed += 1

        # Deliver executes Blender inspect, QA, export and the motion result gate.
        args = ["deliver", *common, "--out", str(path / "delivery"), "--no-review",
                "--asset-class", "open_sheet", "--rig-type", "generic"]
        rc, delivered = _cli(args, path / "deliver_good.json")
        assert rc == 0 and delivered["qa_gate"]["passed"] and delivered["motion_gate"]["passed"], delivered.get("motion_gate")
        assert delivered["stages"][-1]["result"]["fbx_roundtrip"]["passed"], delivered
        del spec_rt["clips"][0]["object_tracks"]["box"]
        _write(doc, spec_rt)
        rc, blocked = _cli(args, path / "deliver_bad.json")
        assert rc == 1 and blocked["failed_stage"] == "motion" and not blocked["motion_gate"]["passed"], blocked
        assert blocked["motion_gate"]["first_failure"]["code"] == "missing_surface_track", blocked
        passed += 1
        if out := os.environ.get("BAK_SURFACE_TEST_EVIDENCE"):
            root = Path(out)
            root.mkdir(parents=True, exist_ok=True)
            for file in ("motion_good.json", "motion_bad.json", "deliver_good.json", "deliver_bad.json",
                         "clean_transfer.json", "strap_crossing.json", "missing_calibration.json", "finger_snap.json"):
                (root / file).write_bytes((path / file).read_bytes())
    return {"status": "ok", "tests_passed": passed}
