"""Blender-side scene, action, sampling and preservation helpers for `transition`."""
from __future__ import annotations

import hashlib
import json
import math
from contextlib import contextmanager
from pathlib import Path

from shared.motion_clock import FRAME_EPS, scene_fps, set_frame
from shared.motion_constraints import quat_normalize_xyzw
from shared.transition_spec import TransitionError

READONLY_ACTION_SLOT = "selected slot"


def _quat_xyzw(q) -> tuple[float, float, float, float]:
    return (float(q.x), float(q.y), float(q.z), float(q.w))


def _quat_wxyz(q) -> tuple[float, float, float, float]:
    return (float(q[3]), float(q[0]), float(q[1]), float(q[2]))


def _vec(v) -> tuple[float, float, float]:
    return (float(v[0]), float(v[1]), float(v[2]))


def supported_rig_transform(matrix) -> bool:
    columns = list(matrix.to_3x3().col)
    sizes = [col.length for col in columns]
    if min(sizes) <= 1e-8 or max(sizes) / min(sizes) > 1.0001:
        return False
    axes = [c.normalized() for c in columns]
    return (axes[0].cross(axes[1]).dot(axes[2]) > 0.9999 and
            all(abs(axes[i].dot(axes[j])) < 1e-4 for i, j in ((0, 1), (0, 2), (1, 2))))


def alignment_matrix(alignment):
    from mathutils import Matrix, Vector
    return (Matrix.Translation(Vector(alignment["target_pos"]))
            @ Matrix.Rotation(math.radians(alignment["yaw_deg"]), 4, alignment["up_axis"])
            @ Matrix.Translation(-Vector(alignment["anchor_pos"])))


@contextmanager
def isolated_action(rig, action, slot, *, alignment=None):
    """Use the saved pose for channels absent from the selected slot."""
    import bpy

    scene = bpy.context.scene
    frame, subframe = scene.frame_current, scene.frame_subframe
    animation, pose = snapshot_animation(rig), snapshot_pose(rig)
    base = rig.matrix_world.copy()
    expected = alignment_matrix(alignment) @ base if alignment else base
    # A matrix round trip can change equivalent Euler branches and signed scale.
    channels = {p: tuple(getattr(rig, p)) for p in
                ("location", "rotation_euler", "rotation_axis_angle", "rotation_quaternion", "scale")}
    try:
        bind_action(rig, action, slot, use_nla=False)
        restore_pose(rig, pose)
        if alignment:
            rig.matrix_world = expected
        yield expected
    finally:
        if alignment:
            for prop, value in channels.items():
                setattr(rig, prop, value)
        restore_animation(rig, animation)
        scene.frame_set(frame, subframe=subframe)
        restore_pose(rig, pose)
        bpy.context.view_layer.update()


def snapshot_pose(rig) -> dict:
    data = {}
    for pb in rig.pose.bones:
        data[pb.name] = {
            "mode": pb.rotation_mode,
            "location": tuple(pb.location),
            "rotation_quaternion": tuple(pb.rotation_quaternion),
            "rotation_euler": tuple(pb.rotation_euler),
            "rotation_axis_angle": tuple(pb.rotation_axis_angle),
            "scale": tuple(pb.scale),
        }
    return data


def restore_pose(rig, snapshot: dict) -> None:
    for name, row in snapshot.items():
        pb = rig.pose.bones.get(name)
        if pb is None:
            continue
        pb.rotation_mode = row["mode"]
        pb.location = row["location"]
        pb.rotation_quaternion = row["rotation_quaternion"]
        pb.rotation_euler = row["rotation_euler"]
        pb.rotation_axis_angle = row["rotation_axis_angle"]
        pb.scale = row["scale"]


def snapshot_animation(rig) -> dict:
    ad = rig.animation_data
    if ad is None:
        return {"present": False}
    return {
        "present": True,
        "action": ad.action,
        "action_slot": ad.action_slot,
        "use_nla": ad.use_nla,
    }


def restore_animation(rig, snapshot: dict) -> None:
    if not snapshot.get("present"):
        if rig.animation_data is not None:
            rig.animation_data_clear()
        return
    ad = rig.animation_data or rig.animation_data_create()
    ad.use_nla = bool(snapshot["use_nla"])
    ad.action = snapshot["action"]
    if snapshot["action"] is not None and snapshot["action_slot"] is not None:
        try:
            ad.action_slot = snapshot["action_slot"]
        except Exception:
            pass


def bind_action(rig, action, slot, *, use_nla: bool = False) -> None:
    ad = rig.animation_data or rig.animation_data_create()
    ad.use_nla = bool(use_nla)
    ad.action = action
    if action is None:
        return
    if slot is not None:
        try:
            ad.action_slot = slot
        except Exception as exc:
            raise TransitionError("ambiguous_binding", f"Cannot bind slot to action {action.name!r}: {exc}") from exc
    else:
        slots = list(getattr(action, "slots", []) or [])
        if len(slots) == 1:
            ad.action_slot = slots[0]


def slot_fcurves(action, slot) -> list:
    curves = []
    for layer in action.layers:
        for strip in layer.strips:
            try:
                bag = strip.channelbag(slot)
            except Exception:
                bag = None
            if bag is not None:
                curves.extend(list(bag.fcurves))
    return curves


def slot_range(action, slot):
    """An authored playback range is explicit; an inferred one is slot-local."""
    if action.use_frame_range:
        return tuple(map(float, action.frame_range))
    spans = [curve.range() for curve in slot_fcurves(action, slot)
             if curve.keyframe_points or curve.sampled_points]
    if not spans:
        raise TransitionError("missing_slot", f"No sampled or keyed range for {action.name!r}.")
    return min(s[0] for s in spans), max(s[1] for s in spans)


def validate_pose_channels(rig, action, slot):
    """Only evaluate paths that can be isolated, restored and authored."""
    paths = {pb.path_from_id(prop) for pb in rig.pose.bones
             for prop in ("location", "scale", "rotation_euler", "rotation_quaternion", "rotation_axis_angle")}
    for curve in slot_fcurves(action, slot):
        if curve.data_path not in paths:
            raise TransitionError(
                "unsupported_animation_channel",
                f"{action.name!r} slot {slot_identifier(slot)!r} animates {curve.data_path!r}; "
                "cannot isolate and reproduce non-pose channels in the transition.",
            )


def slot_identifier(slot) -> str:
    return str(getattr(slot, "identifier", "") or "")


def slot_display_name(slot) -> str:
    for attr in ("name_display", "name", "identifier"):
        value = getattr(slot, attr, None)
        if value:
            return str(value)
    return ""


def resolve_action(action_name: str, rig_name: str | None = None):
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
    if len(matches) > 1:
        raise TransitionError(
            "ambiguous_action_binding",
            f"Action name {action_name!r} matches multiple prefixed actions: {', '.join(a.name for a in matches)}.",
        )
    if len(matches) == 1:
        return matches[0]
    raise TransitionError("missing_action", f"Action {action_name!r} was not found in the scene.")


def resolve_action_slot(action, requested: str | None):
    slots = list(getattr(action, "slots", []) or [])
    counts = {slot: len(slot_fcurves(action, slot)) for slot in slots}
    usable = [slot for slot in slots if counts[slot] > 0]
    if requested is not None:
        matches = [
            slot for slot in slots
            if slot_identifier(slot) == requested or slot_display_name(slot) == requested
            or slot_identifier(slot).endswith(f".{requested}")
        ]
        matches = list(dict.fromkeys(matches))
        if not matches:
            raise TransitionError(
                "missing_slot",
                f"Action {action.name!r} has no slot named {requested!r}; available: "
                f"{', '.join(slot_identifier(s) for s in slots) or '<none>'}.",
            )
        if len(matches) > 1:
            raise TransitionError(
                "ambiguous_slot_binding",
                f"Slot selector {requested!r} matches multiple slots on {action.name!r}: "
                f"{', '.join(slot_identifier(s) for s in matches)}.",
            )
        slot = matches[0]
        if counts[slot] <= 0:
            raise TransitionError("missing_slot", f"Slot {requested!r} on {action.name!r} has no F-curves.")
        return slot
    if len(usable) == 0:
        raise TransitionError(
            "missing_slot",
            f"Action {action.name!r} has no slot with animation channels (slots: "
            f"{', '.join(slot_identifier(s) for s in slots) or '<none>'}).",
        )
    if len(usable) > 1:
        raise TransitionError(
            "ambiguous_slot_binding",
            f"Action {action.name!r} has {len(usable)} animated slots; declare outgoing.slot or "
            f"incoming.slot explicitly ({', '.join(slot_identifier(s) for s in usable)}).",
        )
    return usable[0]


def _read_basis(pb) -> dict:
    from mathutils import Quaternion

    mode = pb.rotation_mode
    if mode == "QUATERNION":
        # Blender pose channels store quaternions as (w, x, y, z).
        w, x, y, z = pb.rotation_quaternion
        q = Quaternion((w, x, y, z))
    elif mode == "AXIS_ANGLE":
        a = pb.rotation_axis_angle
        q = Quaternion((a[1], a[2], a[3]), a[0])
    else:
        q = pb.rotation_euler.to_quaternion()
    q.normalize()
    return {
        "loc": tuple(float(x) for x in pb.location),
        "quat": _quat_xyzw(q),
        "scale": tuple(float(x) for x in pb.scale),
    }


def _evaluated_local_quat(pb) -> tuple[float, float, float, float]:
    if pb.parent is not None:
        rp = pb.parent.matrix.to_3x3().copy()
        rp.normalize()
        rc = pb.matrix.to_3x3().copy()
        rc.normalize()
        q = (rp.transposed() @ rc).to_quaternion()
    else:
        r0 = pb.matrix.to_3x3().copy()
        r0.normalize()
        q = r0.to_quaternion()
    q.normalize()
    return _quat_xyzw(q)


def capture_evaluated_state(
    rig,
    evaluated,
    frame: float,
    *,
    bones: list[str],
    root_bone: str,
    contacts: list[dict] | None = None,
    profile: dict | None = None,
) -> dict:
    """Capture one evaluated pose plus raw (pre-constraint) channels."""
    mw = evaluated.matrix_world
    if not supported_rig_transform(mw):
        raise TransitionError(
            "unsupported_rig_transform",
            f"Rig has a singular, reflected, nonuniform or sheared world transform at frame {frame:g}.",
        )
    heads, tails, local_quats, basis = {}, {}, {}, {}
    for bn in bones:
        pb_e = evaluated.pose.bones.get(bn)
        if pb_e is None:
            raise TransitionError("missing_bone", f"Bone {bn!r} is missing from the evaluated rig.")
        wh = mw @ pb_e.head
        wt = mw @ pb_e.tail
        heads[bn] = _vec(wh)
        tails[bn] = _vec(wt)
        local_quats[bn] = _evaluated_local_quat(pb_e)
        basis[bn] = _read_basis(rig.pose.bones[bn])
    root_pb = evaluated.pose.bones.get(root_bone)
    if root_pb is None:
        raise TransitionError("missing_root_bone", f"Root bone {root_bone!r} is missing from the rig.")
    root_world_quat = _quat_xyzw((mw @ root_pb.matrix).to_quaternion().normalized())
    root_basis = _read_basis(rig.pose.bones[root_bone])
    probes = {}
    for contact in contacts or []:
        bn = contact["bone"]
        point = contact.get("point", "tail")
        if point == "head":
            pw = heads[bn]
        elif point == "midpoint":
            pw = tuple((heads[bn][i] + tails[bn][i]) * 0.5 for i in range(3))
        else:
            pw = tails[bn]
        pb_e = evaluated.pose.bones[bn]
        q_world = (mw @ pb_e.matrix).to_quaternion().normalized()
        from mathutils import Vector

        tangent = q_world @ Vector((1.0, 0.0, 0.0))
        probes[contact["id"]] = {
            "point": tuple(float(x) for x in pw),
            "tangent": _vec(tangent),
        }
    joint_eval = None
    if profile is not None:
        from shared.motion_constraints import evaluate_armature_pose

        joint_eval = evaluate_armature_pose(evaluated, profile)
    return {
        "frame": float(frame),
        "root_pos": heads[root_bone],
        "root_quat": root_world_quat,
        "heads": heads,
        "tails": tails,
        "local_quats": local_quats,
        "basis": basis,
        "root_basis": root_basis,
        "probes": probes,
        "joint_eval": joint_eval,
        "rig_rotation": _quat_xyzw(mw.to_quaternion().normalized()),
    }


def sample_action_states(
    rig,
    action,
    slot,
    frames: list[float],
    *,
    bones: list[str],
    root_bone: str,
    contacts: list[dict] | None = None,
    profile: dict | None = None,
    alignment: dict | None = None,
) -> dict[float, dict]:
    """Sample evaluated poses and raw (pre-constraint) channels at exact scene frames."""
    import bpy

    scene = bpy.context.scene
    samples: dict[float, dict] = {}
    with isolated_action(rig, action, slot, alignment=alignment):
        for frame in frames:
            set_frame(scene, float(frame))
            bpy.context.view_layer.update()
            depsgraph = bpy.context.evaluated_depsgraph_get()
            evaluated = rig.evaluated_get(depsgraph)
            samples[float(frame)] = capture_evaluated_state(
                rig, evaluated, frame, bones=bones, root_bone=root_bone,
                contacts=contacts, profile=profile,
            )
    return samples


def root_world_to_basis(rig, root_bone: str, world_pos, world_quat_xyzw, scale=(1.0, 1.0, 1.0)) -> dict:
    """Convert a desired world root pose to root pose-bone basis channels (parentless root)."""
    from mathutils import Matrix, Quaternion, Vector

    rest = rig.data.bones[root_bone].matrix_local.copy()
    x, y, z, w = (float(v) for v in world_quat_xyzw)
    rot = Quaternion((w, x, y, z)).normalized().to_matrix().to_4x4()
    world_matrix = Matrix.Translation(Vector(world_pos)) @ rot
    armature_matrix = rig.matrix_world.inverted() @ world_matrix
    basis = rest.inverted() @ armature_matrix
    loc, quat, _sc = basis.decompose()
    q = quat.normalized()
    return {
        "loc": tuple(float(v) for v in loc),
        "quat": _quat_xyzw(q),
        "scale": tuple(float(v) for v in scale),
    }


def _compatible_axis_angle(q, previous):
    """Keep equivalent axis/angle channels on one branch across pi and identity."""
    axis, angle = q.to_axis_angle()
    if previous is not None:
        old_angle, old_axis = previous
        if abs(math.sin(angle / 2)) < 1e-7:
            axis = old_axis.copy()
        elif axis.dot(old_axis) < 0:
            axis.negate()
            angle = -angle
        angle += math.tau * round((old_angle - angle) / math.tau)
    return angle, axis


def author_action(
    rig,
    action_name: str,
    keys: list[tuple[float, dict[str, dict]]],
    *,
    frame_start: float,
    frame_end: float,
) -> dict:
    """Create an editable action from pre-computed basis channel keys (editable, linear keys)."""
    import bpy

    if bpy.data.actions.get(action_name) is not None:
        raise TransitionError("output_collision", f"Action name {action_name!r} already exists in the scene.")
    action = bpy.data.actions.new(action_name)
    action.use_fake_user = True
    slot = None
    slots_attr = getattr(action, "slots", None)
    if slots_attr is not None:
        try:
            slot = slots_attr.new(id_type="OBJECT", name=action_name)
        except TypeError:
            slot = slots_attr.new("OBJECT", action_name)
    rotations = {}
    with isolated_action(rig, action, slot):
        for frame, values in keys:
            for bone, row in values.items():
                pb = rig.pose.bones.get(bone)
                if pb is None:
                    raise TransitionError("missing_bone", f"Bone {bone!r} is missing from the rig.")
                pb.location = row["loc"]
                pb.scale = row["scale"]
                q = row["quat"]
                qx, qy, qz, qw = (float(v) for v in q)
                mode = pb.rotation_mode
                if mode == "QUATERNION":
                    pb.rotation_quaternion = (qw, qx, qy, qz)
                    rot_path = "rotation_quaternion"
                elif mode == "AXIS_ANGLE":
                    from mathutils import Quaternion

                    angle, axis = _compatible_axis_angle(Quaternion((qw, qx, qy, qz)), rotations.get(bone))
                    rotations[bone] = (angle, axis)
                    pb.rotation_axis_angle = (angle, axis.x, axis.y, axis.z)
                    rot_path = "rotation_axis_angle"
                else:
                    from mathutils import Quaternion

                    quat = Quaternion((qw, qx, qy, qz))
                    euler = quat.to_euler(mode, rotations[bone]) if bone in rotations else quat.to_euler(mode)
                    rotations[bone] = euler
                    pb.rotation_euler = euler
                    rot_path = "rotation_euler"
                pb.keyframe_insert(data_path="location", frame=float(frame))
                pb.keyframe_insert(data_path=rot_path, frame=float(frame))
                pb.keyframe_insert(data_path="scale", frame=float(frame))

    action.use_frame_range = True
    action.frame_start = float(frame_start)
    action.frame_end = float(frame_end)
    key_count = 0
    curve_count = 0
    for s in getattr(action, "slots", []) or []:
        for fc in slot_fcurves(action, s):
            curve_count += 1
            for kp in fc.keyframe_points:
                kp.interpolation = "LINEAR"
                key_count += 1
    return {
        "action": action,
        "slot": slot if slot is not None else (list(getattr(action, "slots", []) or []) or [None])[0],
        "action_name": action.name,
        "slot_identifier": slot_identifier(slot) if slot is not None else None,
        "frame_start": float(frame_start),
        "frame_end": float(frame_end),
        "key_count": int(key_count),
        "fcurve_count": int(curve_count),
        "keys_per_channel": len(keys),
    }


def action_summary(action) -> dict:
    digest_payload = {"frame_range": [round(float(x), 6) for x in action.frame_range], "slots": []}
    curve_count = key_count = 0
    for slot in getattr(action, "slots", []) or []:
        curves = []
        for fc in sorted(slot_fcurves(action, slot), key=lambda c: (c.data_path, c.array_index)):
            keys = [[round(float(k.co.x), 6), round(float(k.co.y), 7)] for k in fc.keyframe_points]
            curve_count += 1
            key_count += len(keys)
            curves.append([fc.data_path, int(fc.array_index), fc.extrapolation, keys])
            if fc.sampled_points:
                curves[-1].append([[float(p.co.x), float(p.co.y)] for p in fc.sampled_points])
        digest_payload["slots"].append({
            "identifier": slot_identifier(slot),
            "name": slot_display_name(slot),
            "curves": curves,
        })
    digest = hashlib.sha256(
        json.dumps(digest_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return {
        "name": action.name,
        "digest": digest,
        "frame_range": [round(float(x), 6) for x in action.frame_range],
        "use_frame_range": bool(getattr(action, "use_frame_range", False)),
        "slot_identifiers": [slot_identifier(s) for s in getattr(action, "slots", []) or []],
        "fcurve_count": curve_count,
        "key_count": key_count,
    }


def nla_summary(rig) -> list[dict]:
    ad = rig.animation_data
    if ad is None:
        return []
    tracks = []
    for track in ad.nla_tracks:
        strips = []
        for strip in track.strips:
            slot = getattr(strip, "action_slot", None)
            strips.append({
                "name": strip.name,
                "action": strip.action.name if strip.action else None,
                "action_slot": slot_identifier(slot) if slot else None,
                "frame_start": round(float(strip.frame_start), 6),
                "frame_end": round(float(strip.frame_end), 6),
            })
        tracks.append({"name": track.name, "mute": bool(track.mute), "strips": strips})
    return tracks


def constraints_summary(rig) -> dict[str, list[dict]]:
    out = {}
    for pb in rig.pose.bones:
        rows = []
        for con in pb.constraints:
            rows.append({
                "name": con.name,
                "type": con.type,
                "mute": bool(con.mute),
                "influence": round(float(getattr(con, "influence", 1.0)), 6),
            })
        if rows:
            out[pb.name] = rows
    return out


def action_inventory() -> dict[str, dict]:
    import bpy

    return {act.name: action_summary(act) for act in sorted(bpy.data.actions, key=lambda a: a.name)}


def scene_preservation(rig) -> dict:
    return {
        "actions": action_inventory(),
        "nla_tracks": nla_summary(rig),
        "constraints": constraints_summary(rig),
    }


def file_sha256(path: str | Path) -> str | None:
    p = Path(path)
    if not p.is_file():
        return None
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def save_output_blend(out_blend: str | Path) -> None:
    import bpy

    path = Path(out_blend)
    path.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.wm.save_as_mainfile(filepath=str(path), copy=True, compress=False)
    if not path.is_file():
        raise TransitionError("output_write_failed", f"Failed to write output blend {path}.")


def open_blend(path: str | Path) -> None:
    import bpy

    bpy.ops.wm.open_mainfile(filepath=str(Path(path).resolve()), load_ui=False, use_scripts=False)


def find_armature(armature_name: str | None):
    import bpy

    if armature_name:
        obj = bpy.context.view_layer.objects.get(armature_name)
        return obj if obj is not None and obj.type == "ARMATURE" else None
    armatures = [o for o in bpy.context.view_layer.objects if o.type == "ARMATURE"]
    if len(armatures) == 1:
        return armatures[0]
    return None


def _stage_export_take(rig, action, slot):
    """Prepare one take on an in-memory export copy (never called on the source rig)."""
    ad = rig.animation_data or rig.animation_data_create()
    ad.action = None
    ad.use_nla = True
    for track in list(ad.nla_tracks):
        ad.nla_tracks.remove(track)
    track = ad.nla_tracks.new()
    track.name = action.name
    start = int(math.floor(float(action.frame_range[0])))
    strip = track.strips.new(action.name, start, action)
    strip.action_frame_start = float(action.frame_range[0])
    strip.action_frame_end = float(action.frame_range[1])
    strip.frame_start = float(action.frame_range[0])
    strip.frame_end = float(action.frame_range[1])
    if slot is not None:
        strip.action_slot = slot
    track.mute = False
    return strip


def export_objects(rig):
    """Only deform-bound and rigid bone-bound meshes belong to this take."""
    import bpy

    yield rig
    for obj in bpy.context.scene.objects:
        if obj.type != "MESH":
            continue
        rigid = obj.parent == rig and obj.parent_type == "BONE"
        if rigid or any(mod.type == "ARMATURE" and mod.object == rig for mod in obj.modifiers):
            yield obj


def export_take_fbx(out_fbx: str | Path, rig, action, slot) -> str:
    """Export a single transition take from the current in-memory output scene."""
    import bpy

    path = Path(out_fbx)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raise TransitionError("output_collision", f"Output FBX already exists: {path}.")
    scene = bpy.context.scene
    if scene.render.fps_base != 1.0:
        # Blender 5.2's importer maps FBX seconds to integer render.fps
        # rather than fps/fps_base. Export at an integer clock, rescaling
        # only the disposable take's linear keys to preserve seconds.
        source_rate = scene_fps(scene)
        export_rate = max(1, round(source_rate))
        ratio = export_rate / source_rate
        for curve in slot_fcurves(action, slot):
            for key in curve.keyframe_points:
                key.co.x *= ratio
            curve.update()
        action.frame_end *= ratio
        scene.render.fps = export_rate
        scene.render.fps_base = 1.0
    strip = _stage_export_take(rig, action, slot)
    if not any(obj.type == "MESH" for obj in export_objects(rig)):
        # Without a skin bind pose Blender imports the static FBX node transforms
        # as rest. Do not let the user's current frame become a new bind pose.
        strip.extrapolation = "NOTHING"
        scene.frame_set(math.floor(action.frame_range[0]) - 1)
        from mathutils import Matrix
        keyed = {curve.data_path for curve in slot_fcurves(action, slot)}
        for pb in rig.pose.bones:
            if pb.path_from_id("location") in keyed:
                pb.matrix_basis = Matrix.Identity(4)
        bpy.context.view_layer.update()
    if scene.animation_data is not None:
        scene.animation_data.action = None
    # A scene-wide export creates extra FBX takes even for static props.
    for obj in list(bpy.context.selected_objects):
        obj.select_set(False)
    for obj in export_objects(rig):
        if obj.name not in bpy.context.view_layer.objects:
            raise TransitionError("missing_export_object", f"Bound object {obj.name!r} is outside the view layer.")
        # Only the in-memory export copy is modified.
        obj.hide_viewport = False
        obj.hide_select = False
        obj.hide_set(False)
        obj.select_set(True)
    bpy.context.view_layer.objects.active = rig
    # Blender's exporter steps from the first frame, without appending the
    # last. A power-of-two subdivision preserves the float32 endpoint exactly.
    span = float(action.frame_range[1] - action.frame_range[0])
    subdivisions = 1 << max(0, math.ceil(math.log2(span * 2))) if span > 0 else 1
    step = span / subdivisions
    if step < .01:
        raise TransitionError("unsupported_fbx_span", "Take is shorter than the FBX minimum bake step.")
    bpy.ops.export_scene.fbx(
        filepath=str(path),
        use_selection=True,
        object_types={"ARMATURE", "MESH"},
        axis_forward="-Z",
        axis_up="Y",
        use_space_transform=True,
        bake_space_transform=False,
        add_leaf_bones=False,
        bake_anim=True,
        bake_anim_step=step,
        bake_anim_use_nla_strips=True,
        bake_anim_use_all_actions=False,
        bake_anim_simplify_factor=0.0,
    )
    if not path.is_file():
        raise TransitionError("fbx_export_failed", f"Failed to export transition FBX {path}.")
    return str(path)
