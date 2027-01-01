"""Procedural transition fixture: one armature, Idle/Walk/Run actions, NLA tracks and a constraint.

Run inside Blender:
  blender -b --factory-startup --python examples/transition/build_fixture.py -- --out source.blend
"""
from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path

import bpy
from mathutils import Matrix, Quaternion, Vector

FPS = 30.0
RIG_NAME = "TransitionRig"
# name, head, tail, parent, bone length is derived from head/tail.
BONE_SPECS = [
    ("root", (0.0, 0.0, 0.90), (0.0, 0.0, 1.00), None),
    ("spine", (0.0, 0.0, 0.90), (0.0, 0.0, 1.45), "root"),
    ("head", (0.0, 0.0, 1.45), (0.0, 0.0, 1.72), "spine"),
    ("arm.L", (0.22, 0.0, 1.40), (0.32, 0.0, 1.05), "spine"),
    ("arm.R", (-0.22, 0.0, 1.40), (-0.32, 0.0, 1.05), "spine"),
    ("thigh.L", (0.12, 0.0, 0.90), (0.12, 0.04, 0.48), "root"),
    ("shin.L", (0.12, 0.04, 0.48), (0.12, 0.0, 0.10), "thigh.L"),
    ("foot.L", (0.12, 0.0, 0.10), (0.12, 0.16, 0.0), "shin.L"),
    ("thigh.R", (-0.12, 0.0, 0.90), (-0.12, 0.04, 0.48), "root"),
    ("shin.R", (-0.12, 0.04, 0.48), (-0.12, 0.0, 0.10), "thigh.R"),
    ("foot.R", (-0.12, 0.0, 0.10), (-0.12, 0.16, 0.0), "shin.R"),
]
ROOT_HEAD = Vector((0.0, 0.0, 0.90))


def _smooth(s: float) -> float:
    s = max(0.0, min(1.0, s))
    return s * s * (3.0 - 2.0 * s)


def _lerp(a: float, b: float, s: float) -> float:
    return a + (b - a) * s


def _rest_data(rig) -> dict:
    rest = {}
    tails = {}
    for bone in rig.data.bones:
        rest[bone.name] = bone.matrix_local.copy()
        tails[bone.name] = rest[bone.name] @ Vector((0.0, bone.length, 0.0))
    return {"mats": rest, "tails": tails}


def _swing_foot(side: str, y0: float, y1: float, lift: float, pitch_amp_deg: float, s: float):
    """Toe target during swing: C1-smooth arc with zero velocity at both endpoints."""
    s = max(0.0, min(1.0, s))
    x = 0.12 if side == "L" else -0.12
    y = _lerp(y0, y1, _smooth(s))
    sin_pi = math.sin(math.pi * s)
    envelope = sin_pi * sin_pi if 0.0 < s < 1.0 else 0.0
    z = lift * envelope
    # Toe lifts (dorsiflexes) through swing and returns to neutral at touchdown.
    pitch = pitch_amp_deg * envelope
    return (x, y, z), pitch


def _solve_leg(hip: Vector, ankle: Vector, facing: Vector, l1: float, l2: float, label: str) -> Vector:
    dvec = ankle - hip
    d = dvec.length
    if d > l1 + l2 - 1e-3:
        raise ValueError(f"Unreachable {label} leg: distance {d:.4f} > {l1 + l2:.4f}")
    if d < abs(l1 - l2) + 1e-3:
        raise ValueError(f"Degenerate {label} leg: distance {d:.4f} < {abs(l1 - l2):.4f}")
    u = dvec / d
    n = facing - u * facing.dot(u)
    if n.length < 1e-6:
        n = Vector((0.0, 1.0, 0.0))
    n.normalize()
    a = (l1 * l1 - l2 * l2 + d * d) / (2.0 * d)
    h = math.sqrt(max(0.0, l1 * l1 - a * a))
    return hip + u * a + n * h


def _aim_matrix(rest_mat: Matrix, head: Vector, tail: Vector) -> Matrix:
    rest_dir = (rest_mat.to_3x3() @ Vector((0.0, 1.0, 0.0))).normalized()
    new_dir = (tail - head).normalized()
    delta = rest_dir.rotation_difference(new_dir)
    rot = delta.to_matrix() @ rest_mat.to_3x3()
    return Matrix.Translation(head) @ rot.to_4x4()


def _build_pose_matrices(rest: dict, *, root_t, root_yaw_deg: float,
                         toe_l, pitch_l: float, toe_r, pitch_r: float,
                         spine_lean_deg: float, head_nod_deg: float,
                         arm_swing_l_deg: float, arm_swing_r_deg: float) -> dict[str, Matrix]:
    mats = rest["mats"]
    tails = rest["tails"]
    rz = Matrix.Rotation(math.radians(root_yaw_deg), 4, "Z")
    rz3 = rz.to_3x3()
    root_head = ROOT_HEAD + Vector(root_t)
    root_rot = rz3 @ mats["root"].to_3x3()
    poses: dict[str, Matrix] = {"root": Matrix.Translation(root_head) @ root_rot.to_4x4()}
    facing = (rz3 @ Vector((0.0, 1.0, 0.0))).normalized()

    for side, toe, pitch in (("L", toe_l, pitch_l), ("R", toe_r, pitch_r)):
        rest_head = mats[f"foot.{side}"].translation
        rest_vec = tails[f"foot.{side}"] - rest_head
        pitch_rot = Matrix.Rotation(math.radians(pitch), 3, "X")
        foot_rot = pitch_rot @ mats[f"foot.{side}"].to_3x3()
        ankle = Vector(toe) - pitch_rot @ rest_vec
        hip_rest = mats[f"thigh.{side}"].translation
        hip = root_head + rz3 @ (hip_rest - ROOT_HEAD)
        l1 = (tails[f"thigh.{side}"] - mats[f"thigh.{side}"].translation).length
        l2 = (tails[f"shin.{side}"] - mats[f"shin.{side}"].translation).length
        knee = _solve_leg(hip, ankle, facing, l1, l2, side)
        poses[f"thigh.{side}"] = _aim_matrix(mats[f"thigh.{side}"], hip, knee)
        poses[f"shin.{side}"] = _aim_matrix(mats[f"shin.{side}"], knee, ankle)
        poses[f"foot.{side}"] = Matrix.Translation(ankle) @ foot_rot.to_4x4()

    spine_head_rest = mats["spine"].translation
    spine_delta = rz3 @ Matrix.Rotation(math.radians(-spine_lean_deg), 3, "X")
    spine_head = root_head + rz3 @ (spine_head_rest - ROOT_HEAD)
    spine_rot = spine_delta @ mats["spine"].to_3x3()
    poses["spine"] = Matrix.Translation(spine_head) @ spine_rot.to_4x4()

    head_rest = mats["head"].translation
    head_head = spine_head + spine_delta @ (head_rest - spine_head_rest)
    head_delta = rz3 @ Matrix.Rotation(math.radians(-(spine_lean_deg + head_nod_deg)), 3, "X")
    head_rot = head_delta @ mats["head"].to_3x3()
    poses["head"] = Matrix.Translation(head_head) @ head_rot.to_4x4()

    for side, swing in (("L", arm_swing_l_deg), ("R", arm_swing_r_deg)):
        arm_rest = mats[f"arm.{side}"].translation
        shoulder = spine_head + spine_delta @ (arm_rest - spine_head_rest)
        arm_delta = rz3 @ Matrix.Rotation(math.radians(swing), 3, "X")
        arm_rot = arm_delta @ mats[f"arm.{side}"].to_3x3()
        poses[f"arm.{side}"] = Matrix.Translation(shoulder) @ arm_rot.to_4x4()
    return poses


def _pose_to_basis(rest: dict, poses: dict[str, Matrix]) -> dict[str, tuple[Vector, Quaternion, Vector]]:
    mats = rest["mats"]
    out = {}
    for name, _head, _tail, parent in BONE_SPECS:
        pose = poses[name]
        if parent is not None:
            base = poses[parent] @ mats[parent].inverted() @ mats[name]
            basis = base.inverted() @ pose
        else:
            basis = mats[name].inverted() @ pose
        loc, quat, scale = basis.decompose()
        out[name] = (loc, quat, scale)
    return out


def _set_fcurve_interpolation(action, interpolation: str = "LINEAR") -> None:
    for layer in action.layers:
        for strip in layer.strips:
            for slot in action.slots:
                bag = strip.channelbag(slot)
                if bag is None:
                    continue
                for fc in bag.fcurves:
                    for kp in fc.keyframe_points:
                        kp.interpolation = interpolation


def _author_action(rig, rest: dict, name: str, frame_end: int, pose_fn) -> object:
    action = bpy.data.actions.new(name)
    action.use_fake_user = True
    slot = None
    if hasattr(action, "slots"):
        slot = action.slots.new(id_type="OBJECT", name=rig.name)
    ad = rig.animation_data or rig.animation_data_create()
    ad.use_nla = False
    ad.action = action
    if slot is not None:
        ad.action_slot = slot
    prev_quats: dict[str, Quaternion] = {}
    for frame in range(0, int(frame_end) + 1):
        cfg = pose_fn(frame / FPS)
        poses = _build_pose_matrices(rest, **cfg)
        basis = _pose_to_basis(rest, poses)
        for bone_name, (loc, quat, scale) in basis.items():
            pb = rig.pose.bones[bone_name]
            pb.rotation_mode = "QUATERNION"
            previous = prev_quats.get(bone_name)
            if previous is not None and quat.dot(previous) < 0.0:
                quat = Quaternion((-quat.w, -quat.x, -quat.y, -quat.z))
            prev_quats[bone_name] = quat.copy()
            pb.location = loc
            pb.rotation_quaternion = quat
            pb.scale = scale
            pb.keyframe_insert(data_path="location", frame=float(frame))
            pb.keyframe_insert(data_path="rotation_quaternion", frame=float(frame))
            pb.keyframe_insert(data_path="scale", frame=float(frame))
    _set_fcurve_interpolation(action, "LINEAR")
    action.use_frame_range = True
    action.frame_start = 0.0
    action.frame_end = float(frame_end)
    return action


# ---------------------------------------------------------------------------
# Actions
# ---------------------------------------------------------------------------

def _idle_pose(t_s: float) -> dict:
    w = 2.0 * math.pi * t_s / 2.0
    return {
        "root_t": (0.0, 0.0, -0.12), "root_yaw_deg": 0.0,
        # Staggered stance matches the Walk double-support start pose: left foot
        # forward, right foot back. Idle tail therefore blends cleanly into Walk frame 0.
        "toe_l": (0.12, 0.16, 0.0), "pitch_l": 0.0,
        "toe_r": (-0.12, -0.14, 0.0), "pitch_r": 0.0,
        "spine_lean_deg": 2.0 + 1.5 * math.sin(w),
        "head_nod_deg": 9.0 * math.sin(w),
        "arm_swing_l_deg": 5.0 * math.sin(w),
        "arm_swing_r_deg": -5.0 * math.sin(w),
    }


WALK_SPEED = 0.60
WALK_FRAMES = 60
WALK_PLANT_L = [(0.0, 0.5, 0.16), (1.0, 1.5, 0.76)]
WALK_PLANT_R = [(0.5, 1.0, 0.46), (1.5, 2.0, 1.06)]
WALK_SWING_L = [(0.5, 1.0, 0.16, 0.76), (1.5, 2.0, 0.76, 1.36)]
WALK_SWING_R = [(0.0, 0.5, -0.14, 0.46), (1.0, 1.5, 0.46, 1.06)]


def _foot_walk(side: str, t_s: float):
    plants = WALK_PLANT_L if side == "L" else WALK_PLANT_R
    swings = WALK_SWING_L if side == "L" else WALK_SWING_R
    x = 0.12 if side == "L" else -0.12
    for a, b, y in plants:
        if a - 1e-9 <= t_s <= b + 1e-9:
            return (x, y, 0.0), 0.0
    for a, b, y0, y1 in swings:
        if a - 1e-9 <= t_s <= b + 1e-9:
            return _swing_foot(side, y0, y1, 0.07, 14.0, (t_s - a) / (b - a))
    raise ValueError(f"Walk foot {side} undefined at t={t_s}")


WALK_RAMP_S = 0.5


def _walk_root_y(t_s: float) -> float:
    """Ease into steady walking speed so frame 0 matches an idle start (v=0)."""
    if t_s <= WALK_RAMP_S:
        s = max(0.0, t_s / WALK_RAMP_S)
        return WALK_SPEED * WALK_RAMP_S * (s ** 3 - 0.5 * s ** 4)
    return WALK_SPEED * t_s - 0.5 * WALK_SPEED * WALK_RAMP_S


def _walk_pose(t_s: float) -> dict:
    toe_l, pitch_l = _foot_walk("L", t_s)
    toe_r, pitch_r = _foot_walk("R", t_s)
    phase = 2.0 * math.pi * (t_s % 1.0)
    return {
        "root_t": (0.0, _walk_root_y(t_s), -0.12), "root_yaw_deg": 0.0,
        "toe_l": toe_l, "pitch_l": pitch_l, "toe_r": toe_r, "pitch_r": pitch_r,
        "spine_lean_deg": 4.0 + 1.5 * math.sin(2.0 * phase),
        "head_nod_deg": 8.0 * math.sin(2.0 * phase),
        "arm_swing_l_deg": -20.0 * math.cos(phase),
        "arm_swing_r_deg": 20.0 * math.cos(phase),
    }


RUN_SPEED = 1.20
RUN_FRAMES = 24
# 0.6 s cycle (18 frames) at 1.2 m/s -> 0.72 m stride; 0.2 s stance, 0.1 s flight.
# Stance/swing boundaries sit on whole 30 fps frames.
RUN_PLANT_L = [(0.0, 0.2, 0.16), (0.6, 0.8, 0.88)]
RUN_PLANT_R = [(0.3, 0.5, 0.52)]
RUN_SWING_L = [(0.2, 0.6, 0.16, 0.88)]
RUN_SWING_R = [(-0.1, 0.3, -0.20, 0.52), (0.5, 0.9, 0.52, 1.24)]


def _foot_run(side: str, t_s: float):
    plants = RUN_PLANT_L if side == "L" else RUN_PLANT_R
    swings = RUN_SWING_L if side == "L" else RUN_SWING_R
    x = 0.12 if side == "L" else -0.12
    for a, b, y in plants:
        if a - 1e-9 <= t_s <= b + 1e-9:
            return (x, y, 0.0), 0.0
    for a, b, y0, y1 in swings:
        if a - 1e-9 <= t_s <= b + 1e-9:
            return _swing_foot(side, y0, y1, 0.16, 22.0, (t_s - a) / (b - a))
    raise ValueError(f"Run foot {side} undefined at t={t_s}")


def _run_pose(t_s: float) -> dict:
    toe_l, pitch_l = _foot_run("L", t_s)
    toe_r, pitch_r = _foot_run("R", t_s)
    phase = 2.0 * math.pi * (t_s / 0.6)
    return {
        "root_t": (0.0, RUN_SPEED * t_s, -0.12), "root_yaw_deg": 0.0,
        "toe_l": toe_l, "pitch_l": pitch_l, "toe_r": toe_r, "pitch_r": pitch_r,
        "spine_lean_deg": 10.0 + 2.0 * math.sin(2.0 * phase),
        "head_nod_deg": -8.0 * math.sin(2.0 * phase),
        "arm_swing_l_deg": -38.0 * math.cos(phase),
        "arm_swing_r_deg": 38.0 * math.cos(phase),
    }


def _slip_pose(u: float) -> dict:
    """Pre-authored bad blend: matches Idle@45 and Walk@0 at the seams but slides both feet mid-blend."""
    u = max(0.0, min(1.0, u))
    envelope = math.sin(math.pi * u) ** 2
    slide = 0.08 * envelope
    return {
        "root_t": (0.0, 0.0, -0.12), "root_yaw_deg": 0.0,
        "toe_l": (0.12, 0.16 + slide, 0.0), "pitch_l": 0.0,
        "toe_r": (-0.12, -0.14 + slide, 0.0), "pitch_r": 0.0,
        "spine_lean_deg": _lerp(0.5, 4.0, u),
        "head_nod_deg": _lerp(-9.0, 0.0, u),
        "arm_swing_l_deg": _lerp(-5.0, -20.0, u),
        "arm_swing_r_deg": _lerp(5.0, 20.0, u),
    }


BODY_PARTS = {
    "root": (0.11, 0.09, "torso"),
    "spine": (0.15, 0.10, "torso"),
    "head": (0.09, 0.09, "head"),
    "arm.L": (0.045, 0.045, "left"),
    "arm.R": (0.045, 0.045, "right"),
    "thigh.L": (0.065, 0.065, "left"),
    "shin.L": (0.05, 0.05, "left"),
    "foot.L": (0.05, 0.04, "left"),
    "thigh.R": (0.065, 0.065, "right"),
    "shin.R": (0.05, 0.05, "right"),
    "foot.R": (0.05, 0.04, "right"),
}


def _body_material(name: str, color):
    mat = bpy.data.materials.get(name)
    if mat is not None:
        return mat
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF") if mat.node_tree else None
    if bsdf is not None:
        bsdf.inputs["Base Color"].default_value = (*color, 1.0)
        if "Roughness" in bsdf.inputs:
            bsdf.inputs["Roughness"].default_value = 0.55
    mat.diffuse_color = (*color, 1.0)
    return mat


def _build_body_mesh(rig, rest: dict):
    """Simple rigid-part skinned character so previews render a visible body and FBX carries a skin."""
    verts, faces, mat_indices, bone_of_face = [], [], [], []
    mats = rest["mats"]
    lengths = {b.name: float(b.length) for b in rig.data.bones}
    for name, _head, _tail, _parent in BONE_SPECS:
        rx, rz, _ = BODY_PARTS[name]
        length = lengths[name]
        basis = mats[name]
        corners = [
            (-rx, 0.0, -rz), (rx, 0.0, -rz), (rx, 0.0, rz), (-rx, 0.0, rz),
            (-rx, length, -rz), (rx, length, -rz), (rx, length, rz), (-rx, length, rz),
        ]
        start = len(verts)
        for c in corners:
            world = basis @ Vector(c)
            verts.append((float(world.x), float(world.y), float(world.z)))
        quads = [
            (0, 1, 2, 3), (4, 7, 6, 5), (0, 4, 5, 1),
            (1, 5, 6, 2), (2, 6, 7, 3), (3, 7, 4, 0),
        ]
        for quad in quads:
            faces.append(tuple(start + i for i in quad))
            bone_of_face.append(name)
            kind = BODY_PARTS[name][2]
            mat_indices.append({"torso": 0, "head": 0, "left": 1, "right": 2}[kind])
    mesh = bpy.data.meshes.new("TransitionBodyMesh")
    mesh.from_pydata(verts, [], faces)
    mesh.materials.append(_body_material("BAK_BodyTorso", (0.55, 0.58, 0.62)))
    mesh.materials.append(_body_material("BAK_BodyLeft", (0.85, 0.45, 0.20)))
    mesh.materials.append(_body_material("BAK_BodyRight", (0.20, 0.50, 0.85)))
    for poly, index in zip(mesh.polygons, mat_indices):
        poly.material_index = index
    body = bpy.data.objects.new("TransitionBody", mesh)
    bpy.context.scene.collection.objects.link(body)
    body.parent = rig
    body.matrix_parent_inverse = Matrix.Identity(4)
    groups = {name: body.vertex_groups.new(name=name) for name, *_ in BONE_SPECS}
    for index, bone_name in enumerate(bone_of_face):
        groups[bone_name].add(list(faces[index]), 1.0, "REPLACE")
    modifier = body.modifiers.new("Armature", "ARMATURE")
    modifier.object = rig
    return body


def _add_nla_track(rig, action, name: str) -> None:
    ad = rig.animation_data or rig.animation_data_create()
    track = ad.nla_tracks.new()
    track.name = name
    start = int(round(float(action.frame_range[0])))
    strip = track.strips.new(name, start, action)
    strip.action_frame_start = float(action.frame_range[0])
    strip.action_frame_end = float(action.frame_range[1])
    strip.frame_start = float(action.frame_range[0])
    strip.frame_end = float(action.frame_range[1])
    slots = getattr(action, "slots", None)
    if slots:
        strip.action_slot = slots[0]
    track.mute = False


def build_scene(out_path: str | Path) -> dict:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.render.fps = int(FPS)
    scene.render.fps_base = 1.0
    scene.frame_start = 0
    scene.frame_end = 60

    armature = bpy.data.armatures.new(RIG_NAME + "Data")
    rig = bpy.data.objects.new(RIG_NAME, armature)
    scene.collection.objects.link(rig)
    bpy.context.view_layer.objects.active = rig
    rig.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    edit_bones = {}
    for name, head, tail, parent in BONE_SPECS:
        eb = armature.edit_bones.new(name)
        eb.head = Vector(head)
        eb.tail = Vector(tail)
        if parent is not None:
            eb.parent = edit_bones[parent]
            eb.use_connect = False
        edit_bones[name] = eb
    bpy.ops.object.mode_set(mode="OBJECT")
    for pb in rig.pose.bones:
        pb.rotation_mode = "QUATERNION"

    rest = _rest_data(rig)
    idle = _author_action(rig, rest, "Idle", 60, _idle_pose)
    walk = _author_action(rig, rest, "Walk", WALK_FRAMES, _walk_pose)
    run = _author_action(rig, rest, "Run", RUN_FRAMES, _run_pose)
    # Deliberately bad blend (source fixture for the mid-blend slip regression).
    _author_action(rig, rest, "SlipBlend", 15, lambda t_s: _slip_pose(t_s / 0.5))

    # NLA tracks must be preserved untouched by the transition command.
    ad = rig.animation_data
    ad.action = None
    ad.use_nla = True
    _add_nla_track(rig, walk, "WalkTrack")
    _add_nla_track(rig, run, "RunTrack")

    # Constraint on a non-root bone: the verifier must preserve it and evaluate it once.
    con = rig.pose.bones["head"].constraints.new("LIMIT_ROTATION")
    con.name = "HeadLimitX"
    con.owner_space = "LOCAL"
    con.use_limit_x = True
    con.min_x = math.radians(-5.0)
    con.max_x = math.radians(5.0)
    con.influence = 1.0

    _build_body_mesh(rig, rest)

    # Leave an active Idle action on top of the NLA stack, as a working file might.
    idle_slot = idle.slots[0] if getattr(idle, "slots", None) else None
    ad.action = idle
    if idle_slot is not None:
        ad.action_slot = idle_slot
    ad.use_nla = False
    scene.frame_set(0)

    out = Path(out_path).expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.wm.save_as_mainfile(filepath=str(out), compress=False)
    return {"blend": str(out), "rig": rig.name, "fps": FPS}


def main() -> int:
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True)
    ns = parser.parse_args(argv)
    info = build_scene(ns.out)
    print("FIXTURE_OK", info)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
