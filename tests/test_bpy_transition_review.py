"""Public CLI regressions with an independent, direct Blender playback oracle."""
from __future__ import annotations

import hashlib
import json
import math
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "skills/core/blender-core/scripts/run.py"


def scene_for(case, path):
    import bpy

    if case.startswith("F06"):
        from examples.transition.build_fixture import build_scene

        build_scene(path / "base.blend")
        bpy.ops.mesh.primitive_cube_add(location=(100, 0, 0))
        bpy.context.object.name = "UnrelatedProp"
        if case.endswith("rig"):
            bpy.ops.object.armature_add(location=(-100, 0, 0))
            bpy.context.object.name = "OtherRig"
        spec = json.loads((ROOT / "examples/transition/specs/idle_to_walk.json").read_text())
        if case == "F06fraction":
            spec["duration_s"] = .49
        if case == "F06base":
            bpy.context.scene.render.fps_base = 1.001
        if case == "F06hidden":
            bpy.data.objects["TransitionBody"].hide_set(True)
        return spec

    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.render.fps = 30
    scene.render.fps_base = 1.001 if case.endswith("base") else 1
    bpy.ops.object.armature_add(enter_editmode=True)
    rig = bpy.context.object
    root = rig.data.edit_bones[0]
    root.name = "root"
    hand = rig.data.edit_bones.new("hand")
    hand.head, hand.tail, hand.parent = (0, 0, 1), (0, 0, 2), root
    hand.use_connect = False
    bpy.ops.object.mode_set(mode="OBJECT")
    hand = rig.pose.bones["hand"]
    hand.rotation_mode = "AXIS_ANGLE" if case.endswith("axis") else "XYZ"
    ad = rig.animation_data_create()
    for i, name in enumerate(("before", "after")):
        act = bpy.data.actions.new(name)
        act.use_fake_user = True
        ad.action = act
        for frame in (0, 30):
            if case.startswith("F01"):
                angle = math.radians(170 + 20*i)
                if case.endswith("axis"):
                    hand.rotation_axis_angle = (angle, 0, 0, 1)
                    hand.keyframe_insert("rotation_axis_angle", frame=frame)
                else:
                    hand.rotation_euler.z = angle
                    hand.keyframe_insert("rotation_euler", frame=frame)
            else:
                hand.location.x = i * .5 if case == "F04" else 0
                hand.keyframe_insert("location", frame=frame, index=0)
        if case.startswith("F03support") and not i:
            hand.location.x = .3
            hand.keyframe_insert("location", index=0, frame=30)
            if case.endswith("extra"):
                hand.keyframe_insert("location", index=2, frame=9.101)
        elif case == "F03bezier" and not i:
            for f in (9.1, 9.2):
                hand.keyframe_insert("location", index=0, frame=f)
            curve = act.layers[0].strips[0].channelbag(ad.action_slot).fcurves[0]
            a, b = curve.keyframe_points[1:3]
            a.handle_right_type = b.handle_left_type = "FREE"
            a.handle_right, b.handle_left = (9.13333, 1), (9.16667, 1)
            curve.update()
        elif case == "F03sampled" and not i:
            for frame, x in ((8, 0), (9, 1), (10, 0)):
                hand.location.x = x
                hand.keyframe_insert("location", index=0, frame=frame)
            curve = act.layers[0].strips[0].channelbag(ad.action_slot).fcurves[0]
            curve.convert_to_samples(start=0, end=31)
        elif case.startswith("F03") and not i:
            for frame, x in ((9, 0), (9.25, 1), (9.5, 0)):
                hand.location.x = x
                hand.keyframe_insert("location", index=0, frame=frame)
        if case == "F02constraint" and not i:
            con = hand.constraints.new("LIMIT_LOCATION")
            con.use_min_x = True
            con.owner_space = "LOCAL"
            con.min_x = .6
            for f in (0, 30):
                con.keyframe_insert("min_x", frame=f)
        if case.startswith("F05slot"):
            other = act.slots.new(id_type="OBJECT", name="Other")
            bag = act.layers[0].strips[0].channelbag(other, ensure=True)
            curve = bag.fcurves.new("location", index=2)
            for frame in (-10, 40):
                curve.keyframe_points.insert(frame, 0)
    ad.action = None
    if case == "F02constraint":
        con.min_x = 0
    if case == "F02":
        rig.pose.bones["root"].location.x = .2
        hand.location.y = .125
    scene.frame_set(1)
    spec = {
        "schema_version": "1.0", "spec_id": "demo",
        "root": {"bone": "root"}, "bone_map": {"hand": "hand"},
        "outgoing": {"action": "before", "window": {"frame_start": 15, "frame_end": 15}},
        "incoming": {"action": "after", "window": {"frame_start": 0, "frame_end": 0}},
        "duration_s": .5, "tolerances": {},
    }
    if case == "F01":
        spec.update(duration_s=.4, verification={"sample_rate_hz": 15})
    if case == "F03sampled":
        spec["outgoing"]["window"] = {"frame_start": 16, "frame_end": 16}
        spec["verification"] = {"sample_rate_hz": 15, "tail_s": .4}
    if case.startswith("F03support"):
        # Only the midpoint of the 0.1-frame support episode reveals drift.
        spec["outgoing"]["phase_markers"] = [
            {"frame": 9.1, "phase": "hold", "support": ["hand"]},
            {"frame": 9.2, "phase": "release"},
            {"frame": 15, "phase": "hold", "support": ["hand"]},
        ]
        spec["incoming"]["phase_markers"] = [{"frame": 0, "phase": "hold", "support": ["hand"]}]
        spec["contacts"] = [{
            "id": "brief", "bone": "hand", "point": "head", "scope": ["outgoing_tail"],
            "require_support_phase": True,
            "surface": {"kind": "plane", "origin_m": [0, 0, 1], "normal": [0, 0, 1], "tangent": [1, 0, 0]},
            "tolerances": {"max_gap_mm": 1, "max_penetration_mm": 1, "max_drift_mm": .1, "max_twist_deg": 1},
        }]
    if case.startswith("F05"):
        if case.startswith("F05slot"):
            spec["outgoing"]["slot"] = spec["incoming"]["slot"] = "OBArmature"
        if case.endswith("end"):
            spec["incoming"]["window"] = {"frame_start": 30, "frame_end": 30}
        elif case.endswith("head"):
            spec["incoming"]["window"] = {"frame_start": 29, "frame_end": 30}
        else:
            spec["outgoing"]["window"]["frame_start"] = 0
            if case.endswith("cap"):
                spec["search"] = {"max_window_pairs": 1}
    return spec


def playback(file, bindings):
    """No kit binding/reset, scheduling, generation or verification code."""
    import bpy

    bpy.ops.wm.open_mainfile(filepath=str(file), load_ui=False, use_scripts=False)
    rig = bpy.data.objects["Armature"]
    ad = rig.animation_data_create()
    rows = []
    for name, frames in bindings:
        ad.action = bpy.data.actions[name]
        ad.action_slot = ad.action.slots[0]
        ad.use_nla = False
        for f in frames:
            bpy.context.scene.frame_set(math.floor(f), subframe=f-math.floor(f))
            bones = rig.evaluated_get(bpy.context.evaluated_depsgraph_get()).pose.bones
            mat = bones["root"].matrix.inverted() @ bones["hand"].matrix
            rows.append([f, bones["root"].head.x, bones["hand"].head.x,
                         bones["hand"].head.z, math.degrees(mat.to_euler("XYZ").z)])
    return rows


def exercise(case, path):
    import bpy

    path.mkdir()
    src, out, spec, report, fbx = [path / n for n in
                                  ("source.blend", "saved.blend", "spec.json", "report.json", "take.fbx")]
    doc = scene_for(case, path)
    bpy.ops.wm.save_as_mainfile(filepath=str(src))
    digest = hashlib.sha256(src.read_bytes()).digest()
    spec.write_text(json.dumps(doc), encoding="utf-8")
    cmd = [sys.executable, str(CLI), "transition", "--blender", bpy.app.binary_path, "--blend", str(src),
           "--transition-spec", str(spec), "--out-blend", str(out), "--result-json", str(report)]
    if case.startswith("F06"):
        cmd.extend(["--out-fbx", str(fbx)])
    proc = subprocess.run(cmd, capture_output=True, timeout=120)
    (path / "command.txt").write_text(subprocess.list2cmdline(cmd) + f"\nexit={proc.returncode}\n")
    assert report.exists(), proc.stderr[-1500:]
    r = json.loads(report.read_text(encoding="utf-8"))
    assert hashlib.sha256(src.read_bytes()).digest() == digest
    selected = (r.get("selection") or {}).get("selected") or {}
    evidence = {"exit": proc.returncode, "passed": r["passed"], "first": r["first_failure"],
                "exit_frame": selected.get("out_frame"), "entry_frame": selected.get("in_frame")}
    name = "demo_transition"
    if case.startswith("F01"):
        frames = [6, 7, 8] if case == "F01" else [7.5, 7.75, 8]
        evidence["degrees"] = [row[4] for row in playback(out, [(name, frames)])]
        if case == "F01":
            # Restore the defect on a disposable copy: subtract one whole turn
            # after the crossing, without changing any keyed orientation.
            from tests.test_bpy_transition import _verify_preauthored

            action = bpy.data.actions[name]
            curves = action.layers[0].strips[0].channelbag(action.slots[0]).fcurves
            z = next(fc for fc in curves if fc.data_path == 'pose.bones["hand"].rotation_euler'
                     and fc.array_index == 2)
            for key in z.keyframe_points:
                if key.co.x > 6:
                    key.co.y -= math.tau
            z.update()
            bad = path / "reversal.blend"
            bpy.ops.wm.save_as_mainfile(filepath=str(bad))
            evidence["bad_degrees"] = [row[4] for row in playback(bad, [(name, frames)])]
            gate = _verify_preauthored(bad, spec, name)
            evidence["bad_first"] = gate["first_failure"]
            assert not gate["passed"] and any(f["target"] == "hand" and f["frame"] == 7
                                              for f in gate["failures"]), gate["first_failure"]
    elif case == "F02":
        pair = [("before", [15]), (name, [0]), ("after", [0])]
        evidence["offsets"] = [row[1:4] for order in (pair, pair[::-1]) for row in playback(out, order)]
    elif case == "F02constraint":
        evidence["incoming_x"] = [playback(file, [("after", [0])])[0][2]
                                  for file in (src, out) if file.exists()]
    elif case.startswith("F03support") or case == "F03bezier":
        evidence["hand_x"] = [row[2] for row in playback(src, [("before", [9.1, 9.15, 9.2])])]
    elif case == "F03sampled":
        for file in (src, out):
            positions = [row[2] for row in playback(file, [("before", [8, 9, 10])])]
            assert positions == [0, 1, 0], positions
        evidence["hand_x"] = positions
    elif case.startswith("F03"):
        evidence["hand_x"] = [row[2] for row in playback(src, [("before", [9, 9.25, 9.5])])]
    elif case == "F04":
        xs = [row[2] for row in playback(out, [(name, [0, .5, 14.5, 15])])]
        evidence["steps"] = [(xs[1]-xs[0])*60, (xs[3]-xs[2])*60]
        evidence["baseline"] = r["baseline_comparison"]["naive_failures"]
    elif case.startswith("F06"):
        bpy.ops.wm.open_mainfile(filepath=str(out), load_ui=False, use_scripts=False)
        evidence["saved"] = sorted(bpy.data.objects.keys())
        clock = bpy.context.scene.render
        evidence["saved_fps_base"] = clock.fps_base
        evidence["saved_duration_s"] = bpy.data.actions["Idle_to_Walk"].frame_range[1] * clock.fps_base / clock.fps
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.import_scene.fbx(filepath=str(fbx), anim_offset=0)
        evidence["objects"] = sorted(bpy.data.objects.keys())
        evidence["actions"] = sorted(bpy.data.actions.keys())
        clock = bpy.context.scene.render
        start, end = bpy.data.actions["TransitionRig|Idle_to_Walk"].frame_range
        evidence["duration_s"] = (end - start) * clock.fps_base / clock.fps
    print("PLAYBACK", case, json.dumps(evidence))
    return evidence, r


def check(case, e, report):
    negative = case.startswith("F03") or case.endswith("end") or case == "F02constraint"
    assert e["exit"] == int(negative) and e["passed"] == (not negative), e
    if case.startswith("F01"):
        angles = [a % 360 for a in e["degrees"]]
        assert 179.99 <= angles[0] <= 180.01 and angles[0] < angles[1] < angles[2] <= 190.01, e
        info = report["transition_action"]
        assert report["saved_result"]["coverage"]["samples"]["transition"] >= 2*info["keys_per_channel"]-1
        if case == "F01":
            assert abs(e["bad_degrees"][1]) < 3 and e["bad_first"]["target"] == "hand"
    elif case == "F02":
        assert all(abs(x-.2)<1e-6 and abs(hx-.2)<1e-6 and abs(hz-1.125)<1e-6
                   for x, hx, hz in e["offsets"]), e
    elif case == "F02constraint":
        assert e["incoming_x"] == [0] and e["first"]["code"] == "unsupported_animation_channel", e
        assert report["unverified"] and report["unverified"][0]["required"]
    elif case == "F03bezier":
        assert abs(e["hand_x"][1] - .75) < .001
        assert any(f["target"] == "hand" and abs(f["frame"]-9.15) < .0001 and f["measured"] > 440
                   for f in report["failures"] if f["code"] == "linear_velocity_exceeded"), e
    elif case.startswith("F03support"):
        assert e["first"]["code"] == "surface_drift" and e["first"]["frame"] == 9.15, e
        assert abs(e["first"]["measured"] - 1000*(e["hand_x"][1]-e["hand_x"][0])) < .001
    elif case == "F03sampled":
        assert any(f["target"] == "hand" and f["code"] == "linear_velocity_exceeded"
                   and f["frame"] == 9 and abs(f["measured"]-30) < .001 for f in report["failures"]), e
    elif case.startswith("F03"):
        assert e["hand_x"] == [0, 1, 0], e
        assert any(f["target"] == "hand" and f["code"] == "linear_velocity_exceeded"
                   and 9 < f["frame"] <= 9.25 and f["measured"] > 100 for f in report["failures"]), e
    elif case == "F04":
        assert max(map(abs, e["steps"])) < .25, e
        assert {f["seam"] for f in e["baseline"] if f["target"] == "hand"
                and abs(f["measured"]-1)<.001 and f["code"] == "seam_linear_velocity_step"} == {
                    "outgoing_to_transition", "transition_to_incoming"}, e
    elif case.startswith("F05"):
        if not case.endswith("cap"):
            assert "insufficient_transition_samples" in report["selection"]["rejected_candidates"][0]["reasons"][0]
        if negative:
            assert e["first"]["code"] == "no_compatible_window" and not report["transition_action"]
        elif case.endswith("head"):
            assert e["entry_frame"] == 29 and report["selection"]["compatible_candidates"] == 1
        else:
            assert e["exit_frame"] == 1, e
    elif case.startswith("F06"):
        assert "UnrelatedProp" in e["saved"] and (not case.endswith("rig") or "OtherRig" in e["saved"])
        assert e["objects"] == ["TransitionBody", "TransitionRig"], e
        assert e["actions"] == ["TransitionRig|Idle_to_Walk"], e
        assert report["fbx_roundtrip"]["imported_objects"] == e["objects"]
        assert report["fbx_roundtrip"]["imported_actions"] == e["actions"]
        assert abs(e["saved_fps_base"] - (1.001 if case == "F06base" else 1)) < 1e-6
        assert abs(e["saved_duration_s"] - e["duration_s"]) < 1e-6
        assert abs(e["duration_s"] - (.49 if case == "F06fraction" else .5)) < 1e-6


def run():
    cases = ("F01", "F01default", "F01axis", "F02", "F02constraint",
             "F03", "F03base", "F03support", "F03supportextra", "F03bezier", "F03sampled",
             "F04", "F05", "F05end", "F05head", "F05cap", "F05slot", "F05slotend",
             "F06", "F06rig", "F06fraction", "F06base", "F06hidden")
    with tempfile.TemporaryDirectory(prefix="bak_review_") as tmp:
        folder = Path(os.environ.get("BAK_TRANSITION_EVIDENCE", tmp)).resolve()
        folder.mkdir(parents=True, exist_ok=True)
        results = {case: exercise(case, folder / case) for case in cases}
        (folder / "playback.json").write_text(json.dumps({c: e for c, (e, _) in results.items()}, indent=2))
        for case, result in results.items():
            check(case, *result)
    return {"status": "ok", "tests_passed": len(cases)}
