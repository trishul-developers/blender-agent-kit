"""Direct depsgraph playback independent of the production transition helpers."""
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from tests.test_bpy_transition_review import CLI, scene_for


def degrees(case):
    if case == "F08fast":
        return 720
    if case == "F08short":
        return 270
    return int(case[4:]) if case.startswith("F08_") else 360


def heading_offset(case):
    return 45 if case in ("F07rotation", "F07copy", "F07ik") else 0


def fixture(case, path):
    import bpy
    spec = scene_for("F05", path)
    spec["outgoing"]["window"]["frame_start"] = 15
    rig = bpy.data.objects["Armature"]
    root, hand = rig.pose.bones["root"], rig.pose.bones["hand"]
    ad = rig.animation_data
    turn = case.startswith("F08")
    if turn:
        spec["incoming"]["window"] = {"frame_start": 24, "frame_end": 24}
        spec["duration_s"] = 2 if abs(degrees(case)) == 720 and case != "F08fast" else 1
        if case not in ("F08", "F08short"):
            spec["root"]["rotation_intent"] = "preserve_heading"
    else:
        if case in ("F07copy", "F07ik", "F07badik", "F07missing", "F07notail", "F07bone", "F07pole", "F07moving"):
            target = bpy.data.objects.new("WorldTarget", None)
            bpy.context.collection.objects.link(target)
            if case in ("F07copy", "F07missing", "F07bone", "F07moving"):
                target.location = (.35, 0, 1)
                if case == "F07moving":
                    for f, x in ((9, .35), (9.0625, 1.35), (9.125, .35)):
                        target.location.x = x
                        target.keyframe_insert("location", index=0, frame=f)
                con = hand.constraints.new("COPY_TRANSFORMS")
                con.owner_space = con.target_space = "WORLD"
            else:
                target.location = (.2, 0, 2)
                con = hand.constraints.new("IK")
                con.chain_count = 2 if case == "F07badik" else 1
                con.use_tail = case != "F07notail"
            if case != "F07missing":
                con.target = target
            if case in ("F07bone", "F07pole"):
                spec["armature_name"] = rig.name
                other = bpy.data.objects.new("OtherRig", rig.data.copy())
                bpy.context.collection.objects.link(other)
                if case == "F07bone":
                    con.target = other
                    con.subtarget = "MISSING"
                else:
                    con.pole_target = other
                    con.pole_subtarget = "MISSING"
        elif case == "F07rotation":
            con = hand.constraints.new("LIMIT_ROTATION")
            con.owner_space = "WORLD"
            con.use_limit_z = True
            con.min_z, con.max_z = 0, math.pi/2
        else:
            con = hand.constraints.new("LIMIT_LOCATION")
            con.owner_space = "WORLD"
            con.use_min_x = True
            con.min_x = 0
        spec["contacts"] = [{
            "id": "plant", "bone": "hand", "point": "head", "scope": ["incoming_head"],
            "surface": {"kind": "plane", "origin_m": [0, 0, 1], "normal": [0, 0, 1], "tangent": [1, 0, 0]},
            "tolerances": {"max_gap_mm": 1, "max_penetration_mm": 1, "max_drift_mm": 10, "max_twist_deg": 1},
        }]
        if case == "F07ik":
            spec["contacts"][0]["point"] = "tail"
            spec["contacts"][0]["surface"]["origin_m"][2] = 2
    root.rotation_mode = "QUATERNION" if case in ("F08sign", "F08alias") else "XYZ"
    for name in ("before", "after"):
        ad.action = bpy.data.actions[name]
        ad.action_slot = ad.action.slots[0]
        frames = (0, 6, 12, 18, 24, 30) if turn else (0, 15, 30)
        if abs(degrees(case)) == 720:
            frames = (*range(0, 25, 3), 30)
        for f in frames:
            incoming = name == "after"
            root.location.x = 0 if incoming else .2
            angle = 0 if incoming else heading_offset(case)
            if turn:
                angle = degrees(case)*min(f/24, 1) if incoming else 0
                root.location.x = .4*min(f/24, 1) if incoming and case == "F08travel" else 0
            elif incoming and case in ("F07", "F07copy"):
                root.location.x = -.1*min(f/15, 1)
            elif incoming and case == "F07rotation":
                angle = -30*min(f/15, 1)
            root.keyframe_insert("location", frame=f)
            if root.rotation_mode == "QUATERNION":
                if case == "F08alias":
                    angle = 358 if incoming and f else 0
                a = math.radians(angle)/2
                sign = -1 if incoming else 1
                root.rotation_quaternion = (sign*math.cos(a), 0, sign*math.sin(a), 0)
                root.keyframe_insert("rotation_quaternion", frame=f)
            else:
                root.rotation_euler.y = math.radians(angle)
                root.rotation_euler.x = .2 if case == "F08tilt" and incoming and f == 12 else 0
                root.keyframe_insert("rotation_euler", frame=f)
        if case == "F08alias" and incoming:
            for curve in ad.action.layers[0].strips[0].channelbag(ad.action_slot).fcurves:
                for key in curve.keyframe_points:
                    key.interpolation = "QUAD"
                    key.easing = "EASE_IN"
    ad.action = None
    root.location.x = root.rotation_euler.y = 0
    bpy.context.scene.frame_set(1)
    return spec


def direct(file, action, frames, aligned=False, yaw=0, tail=False):
    import bpy
    from mathutils import Matrix
    if file.suffix == ".fbx":
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.import_scene.fbx(filepath=str(file), anim_offset=0)
    else:
        bpy.ops.wm.open_mainfile(filepath=str(file), load_ui=False, use_scripts=False)
    rig = bpy.data.objects["Armature"]
    ad = rig.animation_data
    ad.action = bpy.data.actions[action]
    ad.action_slot = ad.action.slots[0]
    ad.use_nla = False
    if aligned:
        rig.matrix_world = Matrix.Translation((.2, 0, 0)) @ Matrix.Rotation(math.radians(yaw), 4, "Z")
    rows = []
    for f in frames:
        bpy.context.scene.frame_set(math.floor(f), subframe=f % 1)
        ev = rig.evaluated_get(bpy.context.evaluated_depsgraph_get())
        root, hand = [ev.matrix_world @ ev.pose.bones[b].matrix for b in ("root", "hand")]
        point = ev.matrix_world @ ev.pose.bones["hand"].tail if tail else hand.translation
        rows.append((math.degrees(math.atan2(root[1][0], root[0][0])), list(point),
                     math.degrees(math.atan2(hand[1][0], hand[0][0])), list(root.translation)))
    return rows


def winding(rows):
    return sum((b[0]-a[0]+180) % 360-180 for a, b in zip(rows, rows[1:]))


def check_alignment_state(src):
    """Exercise the actual scope on both normal return and an interrupted evaluation."""
    import bpy
    from shared.transition_verify import sample_phase
    bpy.ops.wm.open_mainfile(filepath=str(src), load_ui=False, use_scripts=False)
    rig = bpy.data.objects["Armature"]
    scene, ad = bpy.context.scene, rig.animation_data
    ad.action = bpy.data.actions["before"]
    ad.action_slot = ad.action.slots[0]
    ad.use_nla = True
    rig.rotation_euler.z = math.tau
    scene.frame_set(4, subframe=.375)
    con = rig.pose.bones["hand"].constraints[0]

    def snapshot():
        return (scene.frame_current, scene.frame_subframe, ad.action, ad.action_slot, ad.use_nla,
                tuple(rig.location), tuple(rig.rotation_euler), tuple(rig.scale),
                tuple(tuple(row) for row in rig.matrix_world),
                tuple(tuple(x for row in pb.matrix_basis for x in row) for pb in rig.pose.bones),
                con.owner_space, con.min_z, con.max_z, con.mute, con.influence)

    class Tracker:
        def update(self, *args, **kwargs):
            if interrupt:
                raise InterruptedError()
            return {}

    incoming = bpy.data.actions["after"]
    original = snapshot()
    for interrupt in (False, True):
        try:
            sample_phase(rig, incoming, incoming.slots[0], [0, 15], phase="incoming",
                         time_fn=lambda f: f/30, fps=30, root_bone="root", bones=["hand"],
                         contacts=[], profile=None, tracker=Tracker(),
                         alignment=dict(up_axis="Z", yaw_deg=45, target_pos=[.2, 0, 0], anchor_pos=[0]*3))
            assert not interrupt
        except InterruptedError:
            assert interrupt
        assert snapshot() == original, (snapshot(), original)


def exercise(case, path):
    import bpy
    path.mkdir()
    src, out, doc, report = [path / n for n in ("source.blend", "saved.blend", "spec.json", "report.json")]
    spec = fixture(case, path)
    bpy.ops.wm.save_as_mainfile(filepath=str(src))
    digest = hashlib.sha256(src.read_bytes()).digest()
    doc.write_text(json.dumps(spec))
    cmd = [sys.executable, str(CLI), "transition", "--blender", bpy.app.binary_path, "--blend", str(src),
           "--transition-spec", str(doc), "--out-blend", str(out), "--result-json", str(report)]
    if case == "F08travel":
        cmd.extend(["--out-fbx", str(path/"turn.fbx")])
    proc = subprocess.run(cmd, capture_output=True, timeout=120)
    (path / "command.txt").write_text(subprocess.list2cmdline(cmd) + f"\nexit={proc.returncode}\n")
    assert hashlib.sha256(src.read_bytes()).digest() == digest and report.exists(), proc.stderr[-1000:]
    r = json.loads(report.read_text())
    evidence = dict(exit=proc.returncode, passed=r["passed"], first=r["first_failure"])
    if case.startswith("F07"):
        frames = [9, 9.0625] if case == "F07moving" else [0, 15]
        rows = direct(src, "after", frames, True, heading_offset(case), case == "F07ik")
        evidence.update(hand=[x[1] for x in rows], drift_mm=1000*math.dist(rows[0][1], rows[-1][1]))
        evidence["rotation"] = [x[2] for x in rows]
        if out.exists():
            assert rows == direct(out, "after", frames, True, heading_offset(case), case == "F07ik")
        if case == "F07rotation":
            check_alignment_state(src)
    else:
        density = 128 if case == "F08alias" else 4
        evidence["source"] = winding(direct(src, "after", [i/density for i in range(24*density+1)]))
        if out.exists():
            rows = direct(out, "demo_transition", [i/4 for i in range(120*spec["duration_s"]+1)])
            evidence["generated"] = winding(rows)
            evidence["end_x"] = rows[-1][3][0]
            if case == "F08travel":
                imported = direct(path/"turn.fbx", "Armature|demo_transition", [i/4 for i in range(121)])
                evidence["fbx"] = winding(imported)
    print(case, evidence)
    (path / "playback.json").write_text(json.dumps(evidence, indent=2))
    return evidence, r


def check(case, e, r):
    if case in ("F07badik", "F07missing", "F07notail", "F07bone", "F07pole", "F07moving", "F08tilt", "F08alias"):
        if case == "F07moving":
            assert abs(e["drift_mm"]-1000) < .01
        if case == "F08alias":
            assert abs(e["source"]-358) < .01
        assert e["exit"] == 1 and not e["passed"] and r["unverified"][0]["required"], e
        assert e["first"]["code"] == ("unsupported_alignment" if case.startswith("F07")
                                     else "unsupported_rotation_intent"), e
        return
    assert r["preservation"]["passed"], e
    if case in ("F07", "F07rotation"):
        assert e["exit"] == 1 and not e["passed"], e
        metric = "drift_mm" if case == "F07" else "twist_deg"
        actual = e["drift_mm"] if case == "F07" else abs(e["rotation"][0]-e["rotation"][1])
        assert abs(actual - (100 if case == "F07" else 30)) < .01, e
        worst = r["contacts"]["plant"]["worst"][metric]
        assert worst["violated"] and abs(worst["measured"]-actual) < .01, worst
        return
    if case == "F08fast":
        assert e["exit"] == 1 and not e["passed"] and abs(e["generated"]-720) < .01, e
        assert any(f["code"] == "angular_velocity_exceeded" and f["measured"] > 720
                   for f in r["failures"])
        return
    assert e["exit"] == 0 and e["passed"], e
    if case.startswith("F07"):
        assert r["selection"]["selected"]["pose_deg"] < .001
        assert r["selection"]["selected"]["aligned_position_mm"] < .01
        assert abs(r["saved_result"]["alignment"]["yaw_deg"]-45) < .001
        assert r["contacts"]["plant"]["worst"]["drift_mm"]["measured"] < .01
        if case == "F07copy":
            assert all(abs(p[0]-.35) < 1e-5 for p in e["hand"])
        if case == "F07ik":
            assert all(math.dist(p, (.2, 0, 2)) < 1e-5 for p in e["hand"])
    elif case in ("F08", "F08short"):
        assert abs(e["source"]-degrees(case)) < .01 and abs(e["generated"]-(degrees(case)-360)) < .01
        assert r["transition_action"]["blend"]["rotation_intent"] == "shortest_path"
    else:
        assert abs(e["source"]-degrees(case)) < .01 and abs(e["generated"]-degrees(case)) < .01, e
        assert abs(r["saved_result"]["rotation_intent"]["measured_heading_deg"]-e["generated"]) < .01
        if case == "F08travel":
            assert abs(e["end_x"]-.4) < 1e-5 and abs(e["fbx"]-360) < .01


CASES = ("F07", "F07rotation", "F07copy", "F07ik", "F07badik", "F08",
         "F08_180", "F08_-180", "F08_270", "F08_-270", "F08_360", "F08_-360",
         "F08_720", "F08_-720", "F08travel", "F08sign", "F08tilt", "F08short", "F08fast", "F07missing",
         "F07notail", "F07bone", "F07pole", "F08alias", "F07moving")


def run():
    with tempfile.TemporaryDirectory(prefix="bak_intent_") as tmp:
        folder = Path(os.environ.get("BAK_INTENT_EVIDENCE", tmp)).resolve()
        folder.mkdir(parents=True, exist_ok=True)
        for case in CASES:
            check(case, *exercise(case, folder / case))
    return {"status": "ok", "tests_passed": len(CASES)}
