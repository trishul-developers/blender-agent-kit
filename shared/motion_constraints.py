"""Reusable anatomical joint constraints and solver helpers (stdlib-only at top level).

All JSON quaternions use ``[x, y, z, w]`` ordering to match UnityEngine.Quaternion.
Blender ``mathutils.Quaternion`` uses ``(w, x, y, z)`` and is converted only inside
lazy Blender-only functions.
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from shared.motion_schema import load_schema_instance

OPT_IN_CONSTRAINT_PREFIX = "BAK_LIMIT_"
CONVENTION_EQUIVALENCE_TOL_DEG = 1e-4
_FLEXION_THRESHOLD_TOL_DEG = 1e-4
_IDENTITY_QUAT = (0.0, 0.0, 0.0, 1.0)
_JOINT_LIMITS_SCHEMA_PATH = Path(__file__).resolve().parents[1] / "schemas" / "joint-limits.schema.json"

_STATUS_RANK = {
    "pass": 0,
    "unverified": 1,
    "warning": 2,
    "fail": 3,
}

# Proximal-to-distal phalanx order for finger_chains (thumb uses mcp -> ip).
FINGER_ROLE_ORDER = ("mcp", "pip", "dip", "ip")

QuatXYZW = tuple[float, float, float, float]
Vec3 = tuple[float, float, float]
Mat3 = tuple[Vec3, Vec3, Vec3]


# ---------------------------------------------------------------------------
# Pure Python 3D vector, 3x3 matrix, and xyzw quaternion algebra
# ---------------------------------------------------------------------------

def vec3_add(a: Vec3 | list[float], b: Vec3 | list[float]) -> Vec3:
    return (float(a[0]) + float(b[0]), float(a[1]) + float(b[1]), float(a[2]) + float(b[2]))


def vec3_sub(a: Vec3 | list[float], b: Vec3 | list[float]) -> Vec3:
    return (float(a[0]) - float(b[0]), float(a[1]) - float(b[1]), float(a[2]) - float(b[2]))


def vec3_scale(v: Vec3 | list[float], s: float) -> Vec3:
    fs = float(s)
    return (float(v[0]) * fs, float(v[1]) * fs, float(v[2]) * fs)


def vec3_dot(a: Vec3 | list[float], b: Vec3 | list[float]) -> float:
    return float(a[0]) * float(b[0]) + float(a[1]) * float(b[1]) + float(a[2]) * float(b[2])


def vec3_cross(a: Vec3 | list[float], b: Vec3 | list[float]) -> Vec3:
    ax, ay, az = float(a[0]), float(a[1]), float(a[2])
    bx, by, bz = float(b[0]), float(b[1]), float(b[2])
    return (ay * bz - az * by, az * bx - ax * bz, ax * by - ay * bx)


def vec3_norm(v: Vec3 | list[float]) -> float:
    return math.sqrt(vec3_dot(v, v))


def vec3_dist(a: Vec3 | list[float], b: Vec3 | list[float]) -> float:
    return vec3_norm(vec3_sub(a, b))


def vec3_normalize(v: Vec3 | list[float], fallback: Vec3 = (0.0, 0.0, 0.0)) -> Vec3:
    n = vec3_norm(v)
    if n < 1e-12:
        return fallback
    inv = 1.0 / n
    return (float(v[0]) * inv, float(v[1]) * inv, float(v[2]) * inv)


def mat3_transpose(m: Mat3 | list[list[float]]) -> Mat3:
    return (
        (float(m[0][0]), float(m[1][0]), float(m[2][0])),
        (float(m[0][1]), float(m[1][1]), float(m[2][1])),
        (float(m[0][2]), float(m[1][2]), float(m[2][2])),
    )


def mat3_mul(a: Mat3 | list[list[float]], b: Mat3 | list[list[float]]) -> Mat3:
    return tuple(  # type: ignore[return-value]
        tuple(
            sum(float(a[r][k]) * float(b[k][c]) for k in range(3))
            for c in range(3)
        )
        for r in range(3)
    )


def mat3_vec(m: Mat3 | list[list[float]], v: Vec3 | list[float]) -> Vec3:
    return (
        float(m[0][0]) * float(v[0]) + float(m[0][1]) * float(v[1]) + float(m[0][2]) * float(v[2]),
        float(m[1][0]) * float(v[0]) + float(m[1][1]) * float(v[1]) + float(m[1][2]) * float(v[2]),
        float(m[2][0]) * float(v[0]) + float(m[2][1]) * float(v[1]) + float(m[2][2]) * float(v[2]),
    )


def quat_normalize_xyzw(q: QuatXYZW | list[float]) -> QuatXYZW:
    qx, qy, qz, qw = float(q[0]), float(q[1]), float(q[2]), float(q[3])
    n = math.sqrt(qx * qx + qy * qy + qz * qz + qw * qw)
    if n < 1e-12:
        return _IDENTITY_QUAT
    inv = 1.0 / n
    return (qx * inv, qy * inv, qz * inv, qw * inv)


def quat_conjugate_xyzw(q: QuatXYZW | list[float]) -> QuatXYZW:
    return (-float(q[0]), -float(q[1]), -float(q[2]), float(q[3]))


def quat_dot_xyzw(a: QuatXYZW | list[float], b: QuatXYZW | list[float]) -> float:
    return (
        float(a[0]) * float(b[0])
        + float(a[1]) * float(b[1])
        + float(a[2]) * float(b[2])
        + float(a[3]) * float(b[3])
    )


def quat_shortest_xyzw(q: QuatXYZW | list[float], ref: QuatXYZW | list[float] = _IDENTITY_QUAT) -> QuatXYZW:
    nq = quat_normalize_xyzw(q)
    if quat_dot_xyzw(nq, ref) < 0.0:
        return (-nq[0], -nq[1], -nq[2], -nq[3])
    return nq


def quat_mul_xyzw(a: QuatXYZW | list[float], b: QuatXYZW | list[float]) -> QuatXYZW:
    ax, ay, az, aw = float(a[0]), float(a[1]), float(a[2]), float(a[3])
    bx, by, bz, bw = float(b[0]), float(b[1]), float(b[2]), float(b[3])
    return (
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
        aw * bw - ax * bx - ay * by - az * bz,
    )


def quat_from_axis_angle_xyzw(axis: Vec3 | list[float], angle_deg: float) -> QuatXYZW:
    u = vec3_normalize(axis, fallback=(0.0, 1.0, 0.0))
    half = math.radians(float(angle_deg)) * 0.5
    s = math.sin(half)
    c = math.cos(half)
    return quat_normalize_xyzw((u[0] * s, u[1] * s, u[2] * s, c))


def quat_to_rotvec_deg_xyzw(q: QuatXYZW | list[float]) -> Vec3:
    nq = quat_shortest_xyzw(q)
    v_norm = math.sqrt(nq[0] * nq[0] + nq[1] * nq[1] + nq[2] * nq[2])
    if v_norm < 1e-12:
        return (0.0, 0.0, 0.0)
    ang = 2.0 * math.degrees(math.atan2(v_norm, nq[3]))
    scale = ang / v_norm
    return (nq[0] * scale, nq[1] * scale, nq[2] * scale)


def quat_angle_deg_xyzw(a: QuatXYZW | list[float], b: QuatXYZW | list[float]) -> float:
    na = quat_normalize_xyzw(a)
    nb = quat_normalize_xyzw(b)
    diff = quat_mul_xyzw(quat_conjugate_xyzw(na), nb)
    v_norm = math.sqrt(diff[0] * diff[0] + diff[1] * diff[1] + diff[2] * diff[2])
    return 2.0 * math.degrees(math.atan2(v_norm, abs(diff[3])))


def quat_slerp_xyzw(a: QuatXYZW | list[float], b: QuatXYZW | list[float], t: float) -> QuatXYZW:
    na = quat_normalize_xyzw(a)
    nb = quat_shortest_xyzw(b, ref=na)
    dot = max(-1.0, min(1.0, quat_dot_xyzw(na, nb)))
    ft = float(t)
    if dot > 0.9995:
        return quat_normalize_xyzw((
            na[0] + ft * (nb[0] - na[0]),
            na[1] + ft * (nb[1] - na[1]),
            na[2] + ft * (nb[2] - na[2]),
            na[3] + ft * (nb[3] - na[3]),
        ))
    theta = math.acos(dot)
    sin_theta = math.sin(theta)
    w0 = math.sin((1.0 - ft) * theta) / sin_theta
    w1 = math.sin(ft * theta) / sin_theta
    return quat_normalize_xyzw((
        w0 * na[0] + w1 * nb[0],
        w0 * na[1] + w1 * nb[1],
        w0 * na[2] + w1 * nb[2],
        w0 * na[3] + w1 * nb[3],
    ))


def quat_to_mat3(q: QuatXYZW | list[float]) -> Mat3:
    x, y, z, w = quat_normalize_xyzw(q)
    xx, yy, zz = x * x, y * y, z * z
    xy, xz, yz = x * y, x * z, y * z
    wx, wy, wz = w * x, w * y, w * z
    return (
        (1.0 - 2.0 * (yy + zz), 2.0 * (xy - wz), 2.0 * (xz + wy)),
        (2.0 * (xy + wz), 1.0 - 2.0 * (xx + zz), 2.0 * (yz - wx)),
        (2.0 * (xz - wy), 2.0 * (yz + wx), 1.0 - 2.0 * (xx + yy)),
    )


def mat3_to_quat_xyzw(m: Mat3 | list[list[float]]) -> QuatXYZW:
    m00, m01, m02 = float(m[0][0]), float(m[0][1]), float(m[0][2])
    m10, m11, m12 = float(m[1][0]), float(m[1][1]), float(m[1][2])
    m20, m21, m22 = float(m[2][0]), float(m[2][1]), float(m[2][2])
    trace = m00 + m11 + m22
    if trace > 0.0:
        s = math.sqrt(trace + 1.0) * 2.0
        w = 0.25 * s
        x = (m21 - m12) / s
        y = (m02 - m20) / s
        z = (m10 - m01) / s
    elif m00 > m11 and m00 > m22:
        s = math.sqrt(1.0 + m00 - m11 - m22) * 2.0
        w = (m21 - m12) / s
        x = 0.25 * s
        y = (m01 + m10) / s
        z = (m02 + m20) / s
    elif m11 > m22:
        s = math.sqrt(1.0 + m11 - m00 - m22) * 2.0
        w = (m02 - m20) / s
        x = (m01 + m10) / s
        y = 0.25 * s
        z = (m12 + m21) / s
    else:
        s = math.sqrt(1.0 + m22 - m00 - m11) * 2.0
        w = (m10 - m01) / s
        x = (m02 + m20) / s
        y = (m12 + m21) / s
        z = 0.25 * s
    return quat_normalize_xyzw((x, y, z, w))


def q_blender_to_unity_xyzw(q_xyzw: QuatXYZW | list[float]) -> QuatXYZW:
    """Convert a Blender RH local quaternion (xyzw) to Unity LH local quaternion (xyzw)."""
    return (float(q_xyzw[0]), -float(q_xyzw[1]), -float(q_xyzw[2]), float(q_xyzw[3]))


def q_unity_to_blender_xyzw(q_xyzw: QuatXYZW | list[float]) -> QuatXYZW:
    """Exact involution converting a Unity LH local quaternion (xyzw) back to Blender RH."""
    return (float(q_xyzw[0]), -float(q_xyzw[1]), -float(q_xyzw[2]), float(q_xyzw[3]))


def axis_blender_to_unity(ax: Vec3 | list[float]) -> Vec3:
    """Convert a Blender RH axial rotation axis to the corresponding Unity LH axis."""
    return (float(ax[0]), -float(ax[1]), -float(ax[2]))


def swing_twist_y_deg(q_xyzw: QuatXYZW | list[float]) -> dict[str, float]:
    """Decompose ``q = q_swing * q_twist`` around local bone ``+Y`` into signed degrees."""
    q = quat_shortest_xyzw(q_xyzw)
    twist_norm = math.hypot(q[1], q[3])
    if twist_norm < 1e-12:
        q_twist = _IDENTITY_QUAT
    else:
        q_twist = (0.0, q[1] / twist_norm, 0.0, q[3] / twist_norm)
    q_swing = quat_shortest_xyzw(quat_mul_xyzw(q, quat_conjugate_xyzw(q_twist)))
    twist_y_deg = 2.0 * math.degrees(math.atan2(q_twist[1], q_twist[3]))
    swing_norm = math.hypot(q_swing[0], q_swing[2])
    if swing_norm < 1e-12:
        swing_x_deg = 0.0
        swing_z_deg = 0.0
        swing_cone_deg = 0.0
    else:
        swing_cone_deg = 2.0 * math.degrees(math.atan2(swing_norm, q_swing[3]))
        swing_x_deg = swing_cone_deg * (q_swing[0] / swing_norm)
        swing_z_deg = swing_cone_deg * (q_swing[2] / swing_norm)
    return {
        "swing_x_deg": swing_x_deg,
        "swing_z_deg": swing_z_deg,
        "twist_y_deg": twist_y_deg,
        "swing_cone_deg": swing_cone_deg,
    }


def _ellipse_radius(a: float, b: float, semi_axes: dict[str, float]) -> float:
    sa = float(semi_axes["a_pos"] if a >= 0.0 else semi_axes["a_neg"])
    sb = float(semi_axes["b_pos"] if b >= 0.0 else semi_axes["b_neg"])
    if sa <= 0.0 or sb <= 0.0:
        raise ValueError("Ellipse semi-axes must be strictly positive")
    return math.hypot(float(a) / sa, float(b) / sb)


def _worst_status(current: str, candidate: str) -> str:
    return candidate if _STATUS_RANK[candidate] > _STATUS_RANK[current] else current


# ---------------------------------------------------------------------------
# Profile loading & rig pin validation
# ---------------------------------------------------------------------------

class MissingFingerCalibration(ValueError):
    """A required chain member has no usable joint calibration."""


def load_joint_limits(path: str | Path) -> dict[str, Any]:
    """Load and validate a declarative ``joint_limits.json`` profile."""
    data = load_schema_instance(path, _JOINT_LIMITS_SCHEMA_PATH, "Joint limits profile")
    conversion = data["coordinate_conversion"]
    canonical = {
        "world_pos_matrix_C": [[-1, 0, 0], [0, 0, 1], [0, -1, 0]],
        "bone_local_polar_matrix_S": [[-1, 0, 0], [0, 1, 0], [0, 0, 1]],
        "bone_local_axial_matrix_negS": [[1, 0, 0], [0, -1, 0], [0, 0, -1]],
        "blender_world_axes": {"left": "+X", "forward": "-Y", "up": "+Z"},
        "unity_world_axes": {"right": "+X", "up": "+Y", "forward": "+Z"},
    }
    for name, value in canonical.items():
        if conversion[name] != value:
            raise ValueError(f"Unsupported coordinate_conversion.{name}; use the canonical Blender/Unity mapping")
    if not data["evaluation_rules"]["shortest_path_quaternions"]:
        raise ValueError("Only shortest_path_quaternions=true is supported")
    for name, joint in data["joints"].items():
        def reject(message):
            raise ValueError(f"Joint {name!r}: {message}")

        mode = _neutral_mode(joint)
        qb = joint.get("neutral_quat_blender_xyzw")
        qu = joint.get("neutral_quat_unity_xyzw")
        for q in (qb, qu):
            if q is not None and abs(math.hypot(*q) - 1) > 1e-4:
                reject("neutral quaternion must be unit length")
        if qu is not None and (qb is None or quat_angle_deg_xyzw(q_blender_to_unity_xyzw(qb), qu) > 0.001):
            reject("contradictory Blender and Unity neutral quaternions")
        if mode == "explicit_quat" and qb is None:
            reject("explicit_quat requires neutral_quat_blender_xyzw")
        if mode == "straight_limb" and (
            joint["measure_type"] != "hinge_from_straight" or
            (qb is not None and quat_angle_deg_xyzw(qb, _IDENTITY_QUAT) > 0.001)
        ):
            reject("straight_limb requires a hinge with identity neutral")
        if "bind_pose_flexion_deg" in joint and joint["measure_type"] != "hinge_from_straight":
            reject("bind_pose_flexion_deg describes hinge bind geometry only")
        if joint["calibration_status"] != "calibrated":
            continue
        axes = joint.get("axes", [])
        if not joint.get("parent_bone") or not joint.get("child_bone") or not axes:
            reject("calibrated joint requires parent_bone, child_bone and axes")
        if len({a["name"] for a in axes}) != len(axes):
            reject("duplicate axis name")
        for axis in axes:
            lo, hi = axis["working_range_deg"]
            outer_lo, outer_hi = axis["outer_bound_deg"]
            if not outer_lo <= lo <= hi <= outer_hi:
                reject(f"invalid nested bounds on {axis['name']!r}")
            sign = axis.get("sign", 1)
            if sign not in (-1, 1):
                reject(f"unsupported axis sign on {axis['name']!r}")
            expected = {
                "swing_x": (sign, 0, 0), "swing_z": (0, 0, sign),
                "twist_y": (0, sign, 0), "twist_y_distributed": (0, sign, 0),
            }.get(axis["component"])
            if expected is not None:
                for key, want in (("axis_blender", expected), ("axis_unity", axis_blender_to_unity(expected))):
                    if key in axis and vec3_dist(axis[key], want) > 1e-4:
                        reject(f"{key} contradicts component/sign on {axis['name']!r}")
        if joint["measure_type"] in ("distributed_twist_y", "swing_twist_distributed"):
            twist = joint.get("twist_bones") or joint.get("chain_bones") or []
            if not twist or len(set(twist)) != len(twist):
                reject("distributed twist requires a unique bone chain")
            if joint.get("chain_bones") and joint.get("twist_bones") and joint["chain_bones"] != joint["twist_bones"]:
                reject("conflicting twist_bones and chain_bones")
            if joint["measure_type"] == "distributed_twist_y" and (
                mode != "bind_pose" or (qb is not None and quat_angle_deg_xyzw(qb, _IDENTITY_QUAT) > 0.001)
                or any(a["component"] != "twist_y_distributed" for a in axes)
            ):
                reject("pure distributed twist uses each segment's bind rotation, with identity aggregate neutral")
        envelope = joint.get("coupled_envelope")
        if joint["measure_type"] == "swing_twist_coupled_ellipse" and not envelope:
            reject("coupled joint requires an envelope")
        if envelope:
            ax = {envelope["axis_a"], envelope["axis_b"]}
            if len(ax) != 2 or not ax <= {a["name"] for a in axes}:
                reject("coupled envelope references missing or duplicate axes")
            if any(v > envelope["outer_semi_axes_deg"][k] for k, v in envelope["working_semi_axes_deg"].items()):
                reject("working envelope exceeds the outer envelope")
        for key, work, outer in (("swing_cone_deg", "working_max_deg", "outer_max_deg"),
                                 ("max_single_segment_twist_deg", "working", "outer")):
            if key in joint and joint[key][work] > joint[key][outer]:
                reject(f"{key}: working bound exceeds outer bound")
    chained: set[str] = set()
    for chain_id, chain in (data.get("finger_chains") or {}).items():
        def reject_chain(message, chain_id=chain_id):
            raise ValueError(f"Finger chain {chain_id!r}: {message}")

        if not chain_id.strip():
            reject_chain("blank chain id")
        members = chain.get("joints") or {}
        if len(members) < 2:
            reject_chain("needs at least two phalanx members")
        unknown_roles = set(members) - set(FINGER_ROLE_ORDER)
        if unknown_roles:
            reject_chain(f"unknown phalanx role(s): {', '.join(sorted(unknown_roles))}")
        if len(set(members.values())) != len(members):
            reject_chain("duplicate member joint")
        flexion_axis = chain.get("flexion_axis", "flexion")
        for role, joint_name in members.items():
            if joint_name in chained:
                reject_chain(f"joint {joint_name!r} already belongs to another finger chain")
            chained.add(joint_name)
            member = data["joints"].get(joint_name)
            if member is None:
                reject_chain(f"member joint {joint_name!r} ({role}) is absent from the profile")
            if member.get("calibration_status") != "calibrated":
                raise MissingFingerCalibration(f"Finger chain {chain_id!r}: member joint {joint_name!r} ({role}) must be calibrated")
            if flexion_axis not in {a["name"] for a in member.get("axes") or []}:
                reject_chain(f"member joint {joint_name!r} ({role}) has no flexion axis {flexion_axis!r}")
    return data


def _neutral_mode(joint):
    if "neutral_mode" in joint:
        return joint["neutral_mode"]
    if joint["measure_type"] == "hinge_from_straight":
        return "straight_limb"
    return "explicit_quat" if joint.get("neutral_quat_blender_xyzw") else "bind_pose"


def validate_rig_pin(rig_obj: Any, profile: dict[str, Any], tolerance_m: float = 1e-3) -> dict[str, Any]:
    """Validate optional ``rig_pin`` identity metadata against a Blender armature object."""
    pin = profile.get("rig_pin")
    if not pin:
        return {"checked": False, "passed": True, "errors": []}

    errors: list[dict[str, Any]] = []
    if rig_obj is None:
        return {
            "checked": True,
            "passed": False,
            "errors": [{"code": "missing_armature", "message": "Expected armature object, got None"}],
        }

    bones = {b.name: b for b in rig_obj.data.bones}
    expected_name = pin.get("armature_name")
    if expected_name and rig_obj.name != expected_name:
        errors.append({
            "code": "armature_name_mismatch",
            "expected": expected_name,
            "actual": rig_obj.name,
            "message": f"Armature name '{rig_obj.name}' does not match rig_pin '{expected_name}'",
        })

    expected_count = pin.get("bone_count")
    if expected_count is not None and len(bones) != int(expected_count):
        errors.append({
            "code": "bone_count_mismatch",
            "expected": int(expected_count),
            "actual": len(bones),
            "message": f"Bone count {len(bones)} does not match rig_pin {int(expected_count)}",
        })

    expected_parents = pin.get("bone_parents") or {}
    for bone_name, exp_parent in expected_parents.items():
        if bone_name not in bones:
            errors.append({
                "code": "missing_bone",
                "bone": bone_name,
                "message": f"Pinned bone '{bone_name}' missing from armature '{rig_obj.name}'",
            })
            continue
        act_parent = bones[bone_name].parent.name if bones[bone_name].parent else None
        if act_parent != exp_parent:
            errors.append({
                "code": "bone_parent_mismatch",
                "bone": bone_name,
                "expected": exp_parent,
                "actual": act_parent,
                "message": f"Bone '{bone_name}' parent '{act_parent}' != pinned '{exp_parent}'",
            })

    expected_lengths = pin.get("rest_lengths_m") or {}
    for bone_name, exp_len in expected_lengths.items():
        if bone_name not in bones:
            errors.append({
                "code": "missing_bone",
                "bone": bone_name,
                "message": f"Pinned bone '{bone_name}' missing for rest-length check",
            })
            continue
        bone = bones[bone_name]
        head = bone.head_local
        tail = bone.tail_local
        act_len = vec3_dist((head[0], head[1], head[2]), (tail[0], tail[1], tail[2]))
        if abs(act_len - float(exp_len)) > tolerance_m:
            errors.append({
                "code": "rest_length_mismatch",
                "bone": bone_name,
                "expected_m": float(exp_len),
                "actual_m": round(act_len, 6),
                "message": f"Bone '{bone_name}' rest length {act_len:.5f}m != pinned {float(exp_len):.5f}m",
            })

    expected_fittings = pin.get("fittings") or []
    if expected_fittings:
        try:
            import bpy
            present_names = {o.name for o in bpy.data.objects}
        except ImportError:
            present_names = None
        if present_names is not None:
            missing_fittings = [name for name in expected_fittings if name not in present_names]
            if missing_fittings:
                errors.append({
                    "code": "missing_fittings",
                    "missing": missing_fittings,
                    "message": f"Missing pinned fitting objects: {', '.join(missing_fittings)}",
                })

    return {
        "checked": True,
        "passed": not errors,
        "armature_name": rig_obj.name,
        "bone_count": len(bones),
        "errors": errors,
    }


# ---------------------------------------------------------------------------
# Joint evaluation (quaternion & Blender armature pose)
# ---------------------------------------------------------------------------

def _to_canonical_blender_quat(q_xyzw: QuatXYZW | list[float], convention: str) -> QuatXYZW:
    if convention == "blender":
        return quat_normalize_xyzw(q_xyzw)
    if convention == "unity":
        return quat_normalize_xyzw(q_unity_to_blender_xyzw(q_xyzw))
    raise ValueError(f"Unsupported quaternion convention '{convention}' (expected 'blender' or 'unity')")


def _extract_twist_list(extra_twist_quats: Any, convention: str) -> list[QuatXYZW]:
    if not extra_twist_quats:
        return []
    if isinstance(extra_twist_quats, dict):
        items = list(extra_twist_quats.values())
    else:
        items = list(extra_twist_quats)
    return [_to_canonical_blender_quat(q, convention) for q in items]


def evaluate_joint_from_quats(
    joint_def: dict[str, Any],
    delta_q_xyzw: QuatXYZW | list[float],
    extra_twist_quats: list[QuatXYZW | list[float]] | dict[str, QuatXYZW | list[float]] | None = None,
    convention: str = "blender",
    *,
    evaluation_rules: dict | None = None,
) -> dict[str, Any]:
    """Evaluate a single declarative joint definition from quaternion delta(s).

    Supports both ``"blender"`` (RH) and ``"unity"`` (LH) inputs and returns signed
    angles that agree to machine precision (< 0.0001 deg).
    """
    if convention not in ("blender", "unity"):
        raise ValueError(f"Unsupported quaternion convention '{convention}'")

    measure_type = joint_def.get("measure_type", "swing_twist_y")
    calibration_status = joint_def.get("calibration_status", "uncalibrated")
    if calibration_status != "calibrated":
        msg = f"Joint calibration status is '{calibration_status}'; cannot silently pass."
        return {
            "status": "unverified",
            "code": "uncalibrated_joint",
            "convention": convention,
            "measure_type": measure_type,
            "angles_deg": {},
            "delta_q_xyzw": None,
            "rotation_deg": None,
            "segment_twists_deg": [],
            "coupled_envelope": None,
            "findings": [{
                "severity": "unverified",
                "code": "uncalibrated_joint",
                "axis": None,
                "measured": None,
                "threshold": None,
                "units": None,
                "message": msg,
            }],
        }

    q_canon = _to_canonical_blender_quat(delta_q_xyzw, convention)
    decomp = swing_twist_y_deg(q_canon)

    twist_quats = _extract_twist_list(extra_twist_quats, convention)
    if twist_quats:
        raw_seg_twists = [swing_twist_y_deg(tq)["twist_y_deg"] for tq in twist_quats]
    else:
        raw_seg_twists = [decomp["twist_y_deg"]]
    raw_dist_twist = sum(raw_seg_twists)

    axes = list(joint_def.get("axes") or [])
    angles_deg: dict[str, float] = {}
    findings: list[dict[str, Any]] = []
    status = "pass"
    twist_sign = 1.0

    for idx, axis_spec in enumerate(axes):
        name = axis_spec["name"]
        comp = axis_spec["component"]
        sign = float(axis_spec.get("sign", 1.0))
        if comp == "swing_x":
            raw_val = decomp["swing_x_deg"]
        elif comp == "swing_z":
            raw_val = decomp["swing_z_deg"]
        elif comp == "twist_y":
            raw_val = decomp["twist_y_deg"]
        elif comp == "twist_y_distributed":
            raw_val = raw_dist_twist
            twist_sign = sign
        elif comp == "swing_cone":
            raw_val = decomp["swing_cone_deg"]
        else:
            raise ValueError(f"Unsupported axis component '{comp}' on axis '{name}'")

        val = raw_val * sign
        angles_deg[name] = val

        work_lo, work_hi = float(axis_spec["working_range_deg"][0]), float(axis_spec["working_range_deg"][1])
        outer_lo, outer_hi = float(axis_spec["outer_bound_deg"][0]), float(axis_spec["outer_bound_deg"][1])
        is_primary_hinge = measure_type == "hinge_from_straight" and (
            name == "flexion" or (idx == 0 and all(a.get("name") != "flexion" for a in axes))
        )

        if is_primary_hinge and val < outer_lo:
            status = _worst_status(status, "fail")
            findings.append({
                "severity": "fail",
                "code": "reversed_hinge",
                "axis": name,
                "measured": val,
                "threshold": outer_lo,
                "units": "deg",
                "message": f"Hinge flexion {val:.3f} deg < outer lower bound {outer_lo:.3f} deg (reversed hinge).",
            })
        elif val < outer_lo:
            status = _worst_status(status, "fail")
            findings.append({
                "severity": "fail",
                "code": "outer_bound_exceeded",
                "axis": name,
                "measured": val,
                "threshold": outer_lo,
                "units": "deg",
                "message": f"Axis '{name}' {val:.3f} deg < outer lower bound {outer_lo:.3f} deg.",
            })
        elif val > outer_hi:
            status = _worst_status(status, "fail")
            findings.append({
                "severity": "fail",
                "code": "outer_bound_exceeded",
                "axis": name,
                "measured": val,
                "threshold": outer_hi,
                "units": "deg",
                "message": f"Axis '{name}' {val:.3f} deg > outer upper bound {outer_hi:.3f} deg.",
            })
        elif val < work_lo:
            status = _worst_status(status, "warning")
            findings.append({
                "severity": "warning",
                "code": "working_range_exceeded",
                "axis": name,
                "measured": val,
                "threshold": work_lo,
                "units": "deg",
                "message": f"Axis '{name}' {val:.3f} deg < working lower limit {work_lo:.3f} deg.",
            })
        elif val > work_hi:
            status = _worst_status(status, "warning")
            findings.append({
                "severity": "warning",
                "code": "working_range_exceeded",
                "axis": name,
                "measured": val,
                "threshold": work_hi,
                "units": "deg",
                "message": f"Axis '{name}' {val:.3f} deg > working upper limit {work_hi:.3f} deg.",
            })

    signed_seg_twists = [t * twist_sign for t in raw_seg_twists]

    cone_cfg = joint_def.get("swing_cone_deg")
    if cone_cfg:
        cone_val = decomp["swing_cone_deg"]
        outer_cone = float(cone_cfg["outer_max_deg"])
        work_cone = float(cone_cfg["working_max_deg"])
        if cone_val > outer_cone:
            status = _worst_status(status, "fail")
            findings.append({
                "severity": "fail",
                "code": "swing_cone_exceeded",
                "axis": "swing_cone",
                "measured": cone_val,
                "threshold": outer_cone,
                "units": "deg",
                "message": f"Swing cone {cone_val:.3f} deg > outer max {outer_cone:.3f} deg.",
            })
        elif cone_val > work_cone:
            status = _worst_status(status, "warning")
            findings.append({
                "severity": "warning",
                "code": "swing_cone_working_exceeded",
                "axis": "swing_cone",
                "measured": cone_val,
                "threshold": work_cone,
                "units": "deg",
                "message": f"Swing cone {cone_val:.3f} deg > working max {work_cone:.3f} deg.",
            })

    seg_cfg = joint_def.get("max_single_segment_twist_deg")
    if seg_cfg and signed_seg_twists:
        max_seg = max(abs(v) for v in signed_seg_twists)
        outer_seg = float(seg_cfg["outer"])
        work_seg = float(seg_cfg["working"])
        if max_seg > outer_seg:
            status = _worst_status(status, "fail")
            findings.append({
                "severity": "fail",
                "code": "segment_twist_exceeded",
                "axis": "single_segment_twist",
                "measured": max_seg,
                "threshold": outer_seg,
                "units": "deg",
                "message": f"Single twist segment {max_seg:.3f} deg > outer max {outer_seg:.3f} deg.",
            })
        elif max_seg > work_seg:
            status = _worst_status(status, "warning")
            findings.append({
                "severity": "warning",
                "code": "segment_twist_working_exceeded",
                "axis": "single_segment_twist",
                "measured": max_seg,
                "threshold": work_seg,
                "units": "deg",
                "message": f"Single twist segment {max_seg:.3f} deg > working max {work_seg:.3f} deg.",
            })

    env_result = None
    env = joint_def.get("coupled_envelope")
    if env and (measure_type == "swing_twist_coupled_ellipse" or env.get("type") == "elliptic_2d"):
        axis_a = env["axis_a"]
        axis_b = env["axis_b"]
        a_val = angles_deg.get(axis_a, 0.0)
        b_val = angles_deg.get(axis_b, 0.0)
        r_work = _ellipse_radius(a_val, b_val, env["working_semi_axes_deg"])
        r_outer = _ellipse_radius(a_val, b_val, env["outer_semi_axes_deg"])
        env_result = {
            "axis_a": axis_a,
            "axis_b": axis_b,
            "a_deg": a_val,
            "b_deg": b_val,
            "r_working": r_work,
            "r_outer": r_outer,
        }
        if r_outer > 1.0:
            status = _worst_status(status, "fail")
            findings.append({
                "severity": "fail",
                "code": "coupled_envelope_breach",
                "axis": f"{axis_a}+{axis_b}",
                "measured": r_outer,
                "threshold": 1.0,
                "units": "ratio",
                "message": (
                    f"Coupled ellipse outer breach r={r_outer:.4f} > 1.0 "
                    f"({axis_a}={a_val:.2f} deg, {axis_b}={b_val:.2f} deg)."
                ),
            })
        elif r_work > 1.0:
            status = _worst_status(status, "warning")
            findings.append({
                "severity": "warning",
                "code": "coupled_envelope_working_breach",
                "axis": f"{axis_a}+{axis_b}",
                "measured": r_work,
                "threshold": 1.0,
                "units": "ratio",
                "message": (
                    f"Coupled ellipse working breach r={r_work:.4f} > 1.0 "
                    f"({axis_a}={a_val:.2f} deg, {axis_b}={b_val:.2f} deg)."
                ),
            })

    # The checks above categorize the physical bound; the profile controls its severity.
    rules = evaluation_rules or {}
    for finding in findings:
        key = "working_breach_severity" if finding["severity"] == "warning" else "outer_breach_severity"
        finding["severity"] = rules.get(key, finding["severity"])
    status = max(("pass", *(f["severity"] for f in findings)), key=_STATUS_RANK.__getitem__)
    code = "ok"
    if findings:
        best = max(findings, key=lambda item: _STATUS_RANK[item["severity"]])
        code = best["code"]

    return {
        "status": status,
        "code": code,
        "convention": convention,
        "measure_type": measure_type,
        "angles_deg": angles_deg,
        "delta_q_xyzw": list(q_canon),
        "rotation_deg": quat_angle_deg_xyzw(q_canon, _IDENTITY_QUAT),
        "segment_twists_deg": signed_seg_twists,
        "swing_twist_raw_deg": decomp,
        "coupled_envelope": env_result,
        "findings": findings,
    }


def _wxyz_to_xyzw(q) -> QuatXYZW:
    return (float(q[1]), float(q[2]), float(q[3]), float(q[0]))


def _xyzw_to_wxyz(q: QuatXYZW | list[float]) -> tuple[float, float, float, float]:
    return (float(q[3]), float(q[0]), float(q[1]), float(q[2]))


def _normalized_rot3(mat):
    rot = mat.to_3x3().copy()
    rot.normalize()
    return rot


def _finger_flexion_deg(joint_def: dict[str, Any], entry: dict[str, Any], flexion_axis: str) -> float | None:
    """Absolute flexion for one phalanx entry, or None when it cannot be measured.

    ``angles_deg`` measures rotation relative to the joint's declared neutral.
    Bind-pose joints therefore add their calibrated bind flexion, while explicit
    and straight-limb neutrals add the neutral's own flexion (zero for the
    identity neutral). Non-identity explicit neutrals are evaluated against the
    reconstructed current relative rotation when the delta quaternion is present.
    """
    angles = entry.get("angles_deg") or {}
    if flexion_axis not in angles:
        return None
    value = float(angles[flexion_axis])
    mode = _neutral_mode(joint_def)
    if mode == "explicit_quat":
        neutral = joint_def["neutral_quat_blender_xyzw"]
        if quat_angle_deg_xyzw(neutral, _IDENTITY_QUAT) < 1e-8:
            return value
        delta = entry.get("delta_q_xyzw")
        if delta is None:
            return None
        axis = next(a for a in joint_def["axes"] if a["name"] == flexion_axis)
        absolute = swing_twist_y_deg(quat_mul_xyzw(neutral, delta))
        component = axis["component"] + "_deg"
        return absolute[component] * axis.get("sign", 1) if component in absolute else None
    if mode == "bind_pose" and "bind_pose_flexion_deg" in joint_def:
        value += float(joint_def["bind_pose_flexion_deg"])
    return value


def _apply_finger_cap_metadata(
    entry: dict[str, Any],
    joint_def: dict[str, Any],
    chain: dict[str, Any] | None,
    rules: dict[str, Any],
) -> None:
    """Attach effective per-tick cap metadata even when a joint is unmeasurable."""
    if "max_rotation_per_tick_deg" in joint_def:
        cap = joint_def["max_rotation_per_tick_deg"]
    else:
        cap = (chain or {}).get("max_rotation_per_tick_deg")
    if cap is not None:
        entry["max_rotation_per_tick_deg"] = float(cap)
    if "tick_rate_hz" in joint_def:
        tick = joint_def["tick_rate_hz"]
    elif chain is not None and "tick_rate_hz" in chain:
        tick = chain["tick_rate_hz"]
    else:
        tick = rules.get("finger_tick_rate_hz")
    if tick is not None:
        entry["tick_rate_hz"] = float(tick)


def evaluate_finger_chains(profile: dict[str, Any], results: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Check declared ``finger_chains`` flexion curves against evaluated joint entries.

    Pure and Blender-free so host tests can drive it with fabricated entries.
    Annotates member entries with ``finger_chain_id``, ``phalanx_role``,
    ``flexion_deg`` and effective per-tick caps, appends chain findings to each
    member entry, and returns finding rows keyed by chain id for the caller to
    merge into its failure/warning/unverified lists. Chains whose members were
    not all evaluated (e.g. excluded via ``requested_joints``) are skipped.
    """
    rules = profile.get("evaluation_rules") or {}
    joints = profile.get("joints") or {}
    rows: list[dict[str, Any]] = []
    for chain_id, chain in (profile.get("finger_chains") or {}).items():
        members = [(role, chain["joints"][role]) for role in FINGER_ROLE_ORDER
                   if role in (chain.get("joints") or {})]
        if not members or any(name not in results for _, name in members):
            continue
        flexion_axis = chain.get("flexion_axis", "flexion")
        flexions: list[tuple[str, str, float]] = []
        missing = False
        for role, name in members:
            entry = results[name]
            jdef = joints.get(name) or {}
            entry["finger_chain_id"] = chain_id
            entry["phalanx_role"] = role
            _apply_finger_cap_metadata(entry, jdef, chain, rules)
            value = _finger_flexion_deg(jdef, entry, flexion_axis)
            if value is None:
                missing = True
            else:
                entry["flexion_deg"] = value
                flexions.append((role, name, value))

        findings: list[dict[str, Any]] = []
        if missing or len(flexions) != len(members):
            findings.append({
                "severity": "unverified", "code": "finger_chain_unverified", "axis": flexion_axis,
                "measured": None, "threshold": None, "units": None, "required": True,
                "message": f"Finger chain {chain_id!r} has a member without a measurable {flexion_axis!r} angle.",
            })
        else:
            detail = ", ".join(f"{role}={value:.2f}" for role, _, value in flexions)
            total = sum(value for _, _, value in flexions)
            min_total = chain.get("min_total_flexion_deg")
            if min_total is not None and total + _FLEXION_THRESHOLD_TOL_DEG < float(min_total):
                findings.append({
                    "severity": "fail", "code": "finger_hyperstraight", "axis": flexion_axis,
                    "measured": total, "threshold": float(min_total), "units": "deg",
                    "message": f"Finger chain {chain_id!r} total flexion {total:.2f} deg < {float(min_total):g} deg ({detail}).",
                })
            ratio = chain.get("min_ratio_to_proximal")
            if ratio is not None:
                activation = float(chain.get("ratio_activation_deg", 1.0))
                for (prole, _, pval), (drole, _, dval) in zip(flexions, flexions[1:]):
                    if pval > activation + _FLEXION_THRESHOLD_TOL_DEG and dval + _FLEXION_THRESHOLD_TOL_DEG < float(ratio) * pval:
                        findings.append({
                            "severity": "fail", "code": "finger_flexion_ratio_breach", "axis": flexion_axis,
                            "measured": dval, "threshold": float(ratio) * pval, "units": "deg",
                            "message": (
                                f"Finger chain {chain_id!r}: distal {drole} flexion {dval:.2f} deg is below "
                                f"{float(ratio):g} x proximal {prole} {pval:.2f} deg ({detail})."
                            ),
                        })
            if chain.get("require_distal_non_decreasing"):
                tolerance = float(chain.get("monotonic_tolerance_deg", 0.0))
                for (prole, _, pval), (drole, _, dval) in zip(flexions, flexions[1:]):
                    if dval + _FLEXION_THRESHOLD_TOL_DEG < pval - tolerance:
                        findings.append({
                            "severity": "fail", "code": "finger_flexion_curve_breach", "axis": flexion_axis,
                            "measured": dval, "threshold": pval - tolerance, "units": "deg",
                            "message": (
                                f"Finger chain {chain_id!r}: distal {drole} flexion {dval:.2f} deg is below "
                                f"proximal {prole} {pval:.2f} deg ({detail})."
                            ),
                        })

        for finding in findings:
            if finding["severity"] == "fail":
                finding["severity"] = rules.get("outer_breach_severity", "fail")
            rows.append({"joint": chain_id, **finding})
            for _, name in members:
                entry = results[name]
                entry.setdefault("findings", []).append(
                    {k: finding[k] for k in ("severity", "code", "axis", "measured", "threshold", "units", "message")})
                if _STATUS_RANK[finding["severity"]] >= _STATUS_RANK.get(entry.get("status", "pass"), 0):
                    entry["status"] = finding["severity"]
                    entry["code"] = finding["code"]
    return rows


def evaluate_armature_pose(
    rig_obj: Any,
    profile: dict[str, Any],
    requested_joints: list[str] | None = None,
) -> dict[str, Any]:
    """Evaluate actual Blender deform bones on ``rig_obj`` against ``profile``."""
    from mathutils import Quaternion

    joints = profile.get("joints") or {}
    rules = profile.get("evaluation_rules") or {}
    names = list(requested_joints) if requested_joints is not None else list(joints.keys())
    results: dict[str, dict[str, Any]] = {}
    overall = "pass"
    warnings: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    unverified: list[dict[str, Any]] = []

    pose_bones = rig_obj.pose.bones
    data_bones = rig_obj.data.bones

    for jname in names:
        if jname not in joints:
            entry = {
                "status": "unverified",
                "code": "uncalibrated_joint",
                "measure_type": None,
                "angles_deg": {},
                "findings": [{
                    "severity": "unverified",
                    "code": "uncalibrated_joint",
                    "axis": None,
                    "measured": None,
                    "threshold": None,
                    "units": None,
                    "message": f"Joint '{jname}' is absent from profile '{profile.get('profile_id')}'.",
                }],
            }
            results[jname] = entry
            overall = _worst_status(overall, "unverified")
            unverified.append({"joint": jname, "required": True, **entry["findings"][0]})
            continue

        jdef = joints[jname]
        if jdef.get("calibration_status") != "calibrated":
            entry = evaluate_joint_from_quats(jdef, _IDENTITY_QUAT, convention="blender")
            results[jname] = entry
            overall = _worst_status(overall, entry["status"])
            unverified.append({
                "joint": jname, "required": requested_joints is not None or rules.get("uncalibrated_policy") == "error",
                **entry["findings"][0],
            })
            continue

        parent_name = jdef.get("parent_bone")
        child_name = jdef.get("child_bone")
        if not parent_name or not child_name or parent_name not in pose_bones or child_name not in pose_bones:
            missing = [n for n in (parent_name, child_name) if not n or n not in pose_bones]
            msg = f"Missing deform bone(s) for joint '{jname}': {', '.join(str(x) for x in missing)}"
            entry = {
                "status": "unverified",
                "code": "missing_bone",
                "measure_type": jdef.get("measure_type"),
                "angles_deg": {},
                "findings": [{
                    "severity": "unverified",
                    "code": "missing_bone",
                    "axis": None,
                    "measured": None,
                    "threshold": None,
                    "units": None,
                    "message": msg,
                }],
            }
            results[jname] = entry
            overall = _worst_status(overall, "unverified")
            unverified.append({"joint": jname, "required": True, **entry["findings"][0]})
            continue

        r_parent_cur = _normalized_rot3(pose_bones[parent_name].matrix)
        r_child_cur = _normalized_rot3(pose_bones[child_name].matrix)
        q_rel_cur = (r_parent_cur.transposed() @ r_child_cur).to_quaternion()

        measure_type = jdef.get("measure_type", "swing_twist_y")
        neutral_mode = _neutral_mode(jdef)
        r_parent_bind = _normalized_rot3(data_bones[parent_name].matrix_local)
        r_child_bind = _normalized_rot3(data_bones[child_name].matrix_local)
        bind_relative = (r_parent_bind.transposed() @ r_child_bind).to_quaternion()

        if neutral_mode == "straight_limb":
            q_neutral = Quaternion((1.0, 0.0, 0.0, 0.0))
        elif jdef.get("neutral_quat_blender_xyzw"):
            q_neutral = Quaternion(_xyzw_to_wxyz(jdef["neutral_quat_blender_xyzw"])).normalized()
        else:
            q_neutral = bind_relative

        bind_error = None
        units = "deg"
        bound = 0.25  # Serialized rest calibration may be rounded.
        if neutral_mode == "bind_pose" and measure_type != "distributed_twist_y" and "neutral_quat_blender_xyzw" in jdef:
            bind_error = quat_angle_deg_xyzw(_wxyz_to_xyzw(bind_relative), _wxyz_to_xyzw(q_neutral))
        if "bind_pose_flexion_deg" in jdef:
            axis = next((a for a in jdef["axes"] if a["name"] == "flexion"), jdef["axes"][0])
            flexion = swing_twist_y_deg(_wxyz_to_xyzw(bind_relative))[axis["component"] + "_deg"] * axis.get("sign", 1)
            bind_error = abs(flexion - jdef["bind_pose_flexion_deg"])
        if bind_error is not None and bind_error > bound:
            finding = {"severity": "unverified", "code": "joint_bind_calibration_mismatch", "axis": None,
                       "measured": bind_error, "threshold": bound, "units": units,
                       "message": "The rig rest pose differs from the declared bind calibration."}
            results[jname] = {"status": "unverified", "code": finding["code"], "findings": [finding], "angles_deg": {}}
            overall = _worst_status(overall, "unverified")
            unverified.append({"joint": jname, "required": True, **finding})
            continue

        q_delta = q_neutral.inverted() @ q_rel_cur
        q_delta_xyzw = _wxyz_to_xyzw(q_delta)

        extra_twists: list[QuatXYZW] = []
        twist_bones = jdef.get("twist_bones") or jdef.get("chain_bones") or []
        if twist_bones and measure_type in ("swing_twist_distributed", "distributed_twist_y"):
            missing = [b for b in twist_bones if b not in pose_bones or b not in data_bones]
            if missing:
                finding = {"severity": "unverified", "code": "missing_twist_bone", "axis": None,
                           "measured": len(missing), "threshold": 0, "units": "count",
                           "message": f"Missing distributed twist bones: {', '.join(missing)}"}
                results[jname] = {"status": "unverified", "code": finding["code"], "findings": [finding], "angles_deg": {}}
                overall = _worst_status(overall, "unverified")
                unverified.append({"joint": jname, "required": True, **finding})
                continue
            for tb_name in twist_bones:
                pb_t = pose_bones[tb_name]
                db_t = data_bones[tb_name]
                if pb_t.parent is not None and db_t.parent is not None:
                    r_cur_t = _normalized_rot3(pb_t.parent.matrix).transposed() @ _normalized_rot3(pb_t.matrix)
                    r_bind_t = _normalized_rot3(db_t.parent.matrix_local).transposed() @ _normalized_rot3(db_t.matrix_local)
                else:
                    r_cur_t = _normalized_rot3(pb_t.matrix)
                    r_bind_t = _normalized_rot3(db_t.matrix_local)
                q_t = (r_bind_t.transposed() @ r_cur_t).to_quaternion()
                extra_twists.append(_wxyz_to_xyzw(q_t))

        entry = evaluate_joint_from_quats(
            jdef,
            q_delta_xyzw,
            extra_twist_quats=extra_twists if extra_twists else None,
            convention="blender",
            evaluation_rules=rules,
        )
        results[jname] = entry
        overall = _worst_status(overall, entry["status"])
        for finding in entry["findings"]:
            row = {"joint": jname, **finding}
            if finding["severity"] == "fail":
                failures.append(row)
            elif finding["severity"] == "warning":
                warnings.append(row)
            elif finding["severity"] == "unverified":
                unverified.append(row)

    # Temporal per-tick caps ride on each entry for cross-frame checks in
    # motion_verify; chain flexion curves are evaluated here, once per pose.
    for jname, entry in results.items():
        _apply_finger_cap_metadata(entry, joints.get(jname) or {}, None, rules)
    for row in evaluate_finger_chains(profile, results):
        overall = _worst_status(overall, row["severity"])
        if row["severity"] == "fail":
            failures.append(row)
        elif row["severity"] == "warning":
            warnings.append(row)
        elif row["severity"] == "unverified":
            unverified.append(row)

    return {
        "status": overall,
        "joints": results,
        "failures": failures,
        "warnings": warnings,
        "unverified": unverified,
    }


def _extract_fixture_quats(
    joint_name: str,
    joint_def: dict[str, Any],
    sample: dict[str, Any],
) -> tuple[QuatXYZW | None, QuatXYZW | None, list[QuatXYZW] | dict[str, QuatXYZW] | None, list[QuatXYZW] | dict[str, QuatXYZW] | None]:
    """Extract Blender & Unity delta quaternions from either flat keys or per-bone `transforms`."""
    qb = sample.get("delta_q_blender_xyzw") or sample.get("delta_quat_blender_xyzw")
    qu = sample.get("delta_q_unity_xyzw") or sample.get("delta_quat_unity_xyzw")
    tb = sample.get("extra_twist_quats_blender_xyzw")
    tu = sample.get("extra_twist_quats_unity_xyzw")

    transforms = sample.get("transforms")
    if isinstance(transforms, dict):
        child_bone = joint_def.get("child_bone")
        twist_bones = list(joint_def.get("twist_bones") or [])
        measure_type = joint_def.get("measure_type")
        if qb is None and qu is None:
            entry = transforms.get(child_bone) if child_bone else None
            if entry is None and joint_name in transforms:
                entry = transforms[joint_name]
            if entry is None and len(transforms) == 1:
                entry = next(iter(transforms.values()))
            if isinstance(entry, dict):
                qb = entry.get("delta_q_blender_xyzw") or entry.get("delta_quat_blender_xyzw")
                qu = entry.get("delta_q_unity_xyzw") or entry.get("delta_quat_unity_xyzw")
        if tb is None and tu is None and twist_bones and measure_type in ("swing_twist_distributed", "distributed_twist_y"):
            tb_list: list[QuatXYZW] = []
            tu_list: list[QuatXYZW] = []
            for bone_name in twist_bones:
                b_entry = transforms.get(bone_name)
                if not isinstance(b_entry, dict):
                    continue
                b_qb = b_entry.get("delta_q_blender_xyzw") or b_entry.get("delta_quat_blender_xyzw")
                b_qu = b_entry.get("delta_q_unity_xyzw") or b_entry.get("delta_quat_unity_xyzw")
                if b_qb is not None:
                    tb_list.append(b_qb)
                if b_qu is not None:
                    tu_list.append(b_qu)
            if tb_list:
                tb = tb_list
            if tu_list:
                tu = tu_list
    return qb, qu, tb, tu


def _eval_single_fixture_sample(
    case_id: str,
    joint_name: str,
    joint_def: dict[str, Any],
    sample: dict[str, Any],
    default_tol_deg: float = 0.01,
    evaluation_rules: dict | None = None,
) -> dict[str, Any]:
    tol_deg = float(sample.get("tolerance_deg", default_tol_deg))
    qb, qu, tb, tu = _extract_fixture_quats(joint_name, joint_def, sample)
    if qb is None and qu is None:
        return {
            "id": case_id,
            "joint": joint_name,
            "passed": False,
            "error": "Fixture requires delta_q_blender_xyzw or delta_q_unity_xyzw",
        }
    if qb is None:
        qb = q_unity_to_blender_xyzw(qu)
    if qu is None:
        qu = q_blender_to_unity_xyzw(qb)

    if tb is None and tu is not None:
        tb = (
            {k: q_unity_to_blender_xyzw(v) for k, v in tu.items()}
            if isinstance(tu, dict)
            else [q_unity_to_blender_xyzw(v) for v in tu]
        )
    if tu is None and tb is not None:
        tu = (
            {k: q_blender_to_unity_xyzw(v) for k, v in tb.items()}
            if isinstance(tb, dict)
            else [q_blender_to_unity_xyzw(v) for v in tb]
        )

    res_b = evaluate_joint_from_quats(joint_def, qb, extra_twist_quats=tb, convention="blender",
                                      evaluation_rules=evaluation_rules)
    res_u = evaluate_joint_from_quats(joint_def, qu, extra_twist_quats=tu, convention="unity",
                                      evaluation_rules=evaluation_rules)

    errors: list[str] = []
    max_conv_diff = 0.0
    for key in set(res_b["angles_deg"]) | set(res_u["angles_deg"]):
        diff = abs(float(res_b["angles_deg"].get(key, 0.0)) - float(res_u["angles_deg"].get(key, 0.0)))
        max_conv_diff = max(max_conv_diff, diff)
    if max_conv_diff >= CONVENTION_EQUIVALENCE_TOL_DEG:
        errors.append(
            f"Blender/Unity angle mismatch {max_conv_diff:.6f} deg >= {CONVENTION_EQUIVALENCE_TOL_DEG} deg"
        )
    if res_b["status"] != res_u["status"] or res_b["code"] != res_u["code"]:
        errors.append(
            f"Blender/Unity status mismatch: blender=({res_b['status']}, {res_b['code']}) "
            f"vs unity=({res_u['status']}, {res_u['code']})"
        )

    expected_angles = sample.get("expected_angles_deg") or {}
    prefix = f"{joint_name}."
    for raw_key, exp_deg in expected_angles.items():
        if "." in raw_key:
            if not raw_key.startswith(prefix):
                continue
            axis_name = raw_key[len(prefix):]
        else:
            axis_name = raw_key
        if axis_name not in res_b["angles_deg"]:
            errors.append(f"Expected angle '{axis_name}' missing from evaluation")
            continue
        act_deg = res_b["angles_deg"][axis_name]
        if abs(act_deg - float(exp_deg)) > tol_deg:
            errors.append(
                f"Angle '{axis_name}' measured {act_deg:.4f} deg != expected {float(exp_deg):.4f} deg (tol {tol_deg})"
            )

    expected_status = sample.get("expected_status")
    if expected_status is not None and res_b["status"] != expected_status:
        errors.append(f"Status '{res_b['status']}' != expected '{expected_status}'")

    expected_code = sample.get("expected_code")
    if expected_code is not None and res_b["code"] != expected_code:
        errors.append(f"Code '{res_b['code']}' != expected '{expected_code}'")

    return {
        "id": case_id,
        "joint": joint_name,
        "passed": not errors,
        "max_convention_diff_deg": max_conv_diff,
        "blender": res_b,
        "unity": res_u,
        "errors": errors,
    }


def evaluate_fixtures(profile: dict[str, Any], fixtures: list[dict[str, Any]] | dict[str, Any]) -> dict[str, Any]:
    """Validate declarative joint fixture cases in both Blender and Unity conventions."""
    if isinstance(fixtures, dict):
        cases = list(fixtures.get("cases") or fixtures.get("fixtures") or [])
    else:
        cases = list(fixtures)
    if not cases:
        raise ValueError("Joint fixtures must contain at least one case")

    joints = profile.get("joints") or {}
    rules = profile.get("evaluation_rules")
    results: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []

    for idx, case in enumerate(cases):
        case_id = str(case.get("id") or case.get("name") or f"case_{idx:03d}")
        joint_name = case.get("joint")
        case_tol = float(case.get("tolerance_deg", 0.01))
        if joint_name not in joints:
            if case.get("expected_status") != "unverified" or "before_correction" in case or "after_correction" in case:
                entry = {"id": case_id, "joint": joint_name, "passed": False, "error": "Fixture joint is absent from profile"}
                results.append(entry)
                failures.append(entry)
                continue
            # A deliberately unprofiled joint is a valid negative math fixture.
            joint_def = {"measure_type": "swing_twist_y", "calibration_status": "uncalibrated"}
        else:
            joint_def = joints[joint_name]

        if "before_correction" in case or "after_correction" in case:
            sub_results = {}
            sub_ok = True
            secondary_joint = case.get("secondary_joint")
            for phase_key in ("before_correction", "after_correction"):
                if phase_key not in case:
                    continue
                phase_sample = case[phase_key]
                sub = _eval_single_fixture_sample(
                    f"{case_id}.{phase_key}", str(joint_name), joint_def, phase_sample,
                    default_tol_deg=case_tol, evaluation_rules=rules,
                )
                sub_results[phase_key] = sub
                if not sub["passed"]:
                    sub_ok = False
                    failures.append(sub)
                if secondary_joint and secondary_joint in joints:
                    sec_sub = _eval_single_fixture_sample(
                        f"{case_id}.{phase_key}.{secondary_joint}",
                        str(secondary_joint),
                        joints[secondary_joint],
                        phase_sample,
                        default_tol_deg=case_tol,
                        evaluation_rules=rules,
                    )
                    sub_results[f"{phase_key}_secondary"] = sec_sub
                    if not sec_sub["passed"]:
                        sub_ok = False
                        failures.append(sec_sub)
            results.append({
                "id": case_id,
                "joint": joint_name,
                "passed": sub_ok,
                **sub_results,
            })
        else:
            entry = _eval_single_fixture_sample(case_id, str(joint_name), joint_def, case,
                                                default_tol_deg=case_tol, evaluation_rules=rules)
            results.append(entry)
            if not entry["passed"]:
                failures.append(entry)

    return {
        "passed": not failures,
        "total": len(results),
        "failed_count": len(failures),
        "failures": failures,
        "cases": results,
    }


# ---------------------------------------------------------------------------
# Opt-in authoring & solver helpers
# ---------------------------------------------------------------------------

def soft_clamp_angle(
    val: float,
    work_lo: float,
    work_hi: float,
    outer_lo: float,
    outer_hi: float,
) -> float:
    """C1-smoothly ease ``val`` from the working range into the outer bound.

    Inside ``[work_lo, work_hi]`` the value is untouched. Outside, a ``tanh`` ease
    preserves slope ``1.0`` at the working boundary and never exceeds ``[outer_lo, outer_hi]``.
    """
    v = float(val)
    w_lo, w_hi = float(work_lo), float(work_hi)
    o_lo, o_hi = float(outer_lo), float(outer_hi)
    if w_lo > w_hi:
        raise ValueError("work_lo must be <= work_hi")
    if o_lo > w_lo or o_hi < w_hi:
        raise ValueError("outer bounds must enclose working range")
    if v > w_hi:
        span = o_hi - w_hi
        if span <= 1e-12:
            return w_hi
        return min(o_hi, w_hi + span * math.tanh((v - w_hi) / span))
    if v < w_lo:
        span = w_lo - o_lo
        if span <= 1e-12:
            return w_lo
        return max(o_lo, w_lo - span * math.tanh((w_lo - v) / span))
    return v


def project_coupled_ellipse(
    a: float,
    b: float,
    work_semi: dict[str, float],
    outer_semi: dict[str, float],
) -> tuple[float, float]:
    """Smoothly project 2D joint angles ``(a, b)`` inside the coupled elliptic envelope."""
    fa, fb = float(a), float(b)
    r_work = _ellipse_radius(fa, fb, work_semi)
    if r_work <= 1.0:
        return (fa, fb)
    r_outer = _ellipse_radius(fa, fb, outer_semi)
    outer_limit_in_work_units = r_work / r_outer if r_outer > 1e-12 else 1.0
    if outer_limit_in_work_units <= 1.0:
        scale = 1.0 / r_work
    else:
        r_clamped = soft_clamp_angle(r_work, 0.0, 1.0, 0.0, outer_limit_in_work_units)
        scale = r_clamped / r_work
    pa, pb = fa * scale, fb * scale
    final_r_outer = _ellipse_radius(pa, pb, outer_semi)
    if final_r_outer > 1.0:
        shrink = (1.0 - 1e-9) / final_r_outer
        pa *= shrink
        pb *= shrink
    return (pa, pb)


def distribute_axial_twist(
    total_twist_deg: float,
    ratios: list[float],
    work_range: tuple[float, float] | list[float],
    outer_range: tuple[float, float] | list[float],
    prev_twist_deg: float | None = None,
    seg_max_deg: float | None = None,
) -> dict[str, Any]:
    """Unwrap, soft-clamp, and split axial twist across twist bones."""
    if not ratios:
        raise ValueError("ratios must be a non-empty sequence")
    ratio_sum = sum(float(r) for r in ratios)
    if ratio_sum <= 0.0 or any(float(r) < 0.0 for r in ratios):
        raise ValueError("ratios must be non-negative with strictly positive sum")

    twist = float(total_twist_deg)
    if prev_twist_deg is not None:
        prev = float(prev_twist_deg)
        while twist - prev > 180.0:
            twist -= 360.0
        while twist - prev < -180.0:
            twist += 360.0

    clamped = soft_clamp_angle(
        twist,
        float(work_range[0]),
        float(work_range[1]),
        float(outer_range[0]),
        float(outer_range[1]),
    )
    norm_ratios = [float(r) / ratio_sum for r in ratios]
    shares = [clamped * r for r in norm_ratios]

    if seg_max_deg is not None:
        limit = float(seg_max_deg)
        if limit <= 0.0:
            raise ValueError("seg_max_deg must be positive")
        capped = [False] * len(shares)
        for _ in range(len(shares)):
            excess = 0.0
            for idx, val in enumerate(shares):
                if val > limit:
                    excess += val - limit
                    shares[idx] = limit
                    capped[idx] = True
                elif val < -limit:
                    excess += val + limit
                    shares[idx] = -limit
                    capped[idx] = True
            if abs(excess) <= 1e-12:
                break
            open_indices = [i for i, is_cap in enumerate(capped) if not is_cap]
            if not open_indices:
                break
            open_weight = sum(norm_ratios[i] for i in open_indices)
            if open_weight <= 1e-12:
                break
            for i in open_indices:
                shares[i] += excess * (norm_ratios[i] / open_weight)

    return {
        "unwrapped_deg": twist,
        "clamped_input_deg": clamped,
        "total_twist_deg": sum(shares),
        "shares_deg": shares,
    }


def solve_bounded_two_bone_ik(
    shoulder_xyz: Vec3 | list[float],
    target_xyz: Vec3 | list[float],
    pole_xyz: Vec3 | list[float],
    len_upper: float,
    len_lower: float,
    min_flex_deg: float = 4.0,
    max_flex_deg: float = 145.0,
) -> dict[str, Any]:
    """Analytical 2-bone IK preserving exact bone lengths while preventing hinge reversal/lock."""
    l1 = float(len_upper)
    l2 = float(len_lower)
    if l1 <= 0.0 or l2 <= 0.0:
        raise ValueError("Bone lengths must be strictly positive")
    if min_flex_deg < 0.0 or max_flex_deg >= 180.0 or min_flex_deg >= max_flex_deg:
        raise ValueError("Invalid flexion bounds: require 0 <= min_flex_deg < max_flex_deg < 180")

    s = (float(shoulder_xyz[0]), float(shoulder_xyz[1]), float(shoulder_xyz[2]))
    t = (float(target_xyz[0]), float(target_xyz[1]), float(target_xyz[2]))
    p = (float(pole_xyz[0]), float(pole_xyz[1]), float(pole_xyz[2]))

    d_min = math.sqrt(max(1e-12, l1 * l1 + l2 * l2 + 2.0 * l1 * l2 * math.cos(math.radians(max_flex_deg))))
    d_max = math.sqrt(max(1e-12, l1 * l1 + l2 * l2 + 2.0 * l1 * l2 * math.cos(math.radians(min_flex_deg))))

    delta = vec3_sub(t, s)
    raw_dist = vec3_norm(delta)
    target_dir = vec3_normalize(delta, fallback=(0.0, 0.0, -1.0))

    # C1 soft saturation across the final 0.5% before straight-limb min_flex_deg.
    soft_span = min(0.005 * (l1 + l2), 0.25 * max(0.0, d_max - d_min))
    work_hi = d_max - soft_span
    if raw_dist > work_hi:
        clamped_dist = soft_clamp_angle(raw_dist, d_min, work_hi, d_min, d_max)
    elif raw_dist < d_min:
        clamped_dist = d_min
    else:
        clamped_dist = raw_dist
    clamped_dist = max(d_min, min(d_max, clamped_dist))

    pole_rel = vec3_sub(p, s)
    proj = vec3_dot(pole_rel, target_dir)
    ortho = vec3_sub(pole_rel, vec3_scale(target_dir, proj))
    if vec3_norm(ortho) < 1e-9:
        fallback = (0.0, 1.0, 0.0) if abs(target_dir[1]) < 0.9 else (1.0, 0.0, 0.0)
        ortho = vec3_cross(target_dir, fallback)
    bend_dir = vec3_normalize(ortho)

    cos_shoulder = (l1 * l1 + clamped_dist * clamped_dist - l2 * l2) / (2.0 * l1 * clamped_dist)
    cos_shoulder = max(-1.0, min(1.0, cos_shoulder))
    sin_shoulder = math.sqrt(max(0.0, 1.0 - cos_shoulder * cos_shoulder))

    elbow = vec3_add(
        s,
        vec3_add(vec3_scale(target_dir, l1 * cos_shoulder), vec3_scale(bend_dir, l1 * sin_shoulder)),
    )
    wrist = vec3_add(s, vec3_scale(target_dir, clamped_dist))

    v_upper = vec3_normalize(vec3_sub(elbow, s))
    v_lower = vec3_normalize(vec3_sub(wrist, elbow))
    flex_deg = math.degrees(math.acos(max(-1.0, min(1.0, vec3_dot(v_upper, v_lower)))))

    return {
        "shoulder": s,
        "elbow": elbow,
        "wrist": wrist,
        "len_upper_actual": vec3_dist(s, elbow),
        "len_lower_actual": vec3_dist(elbow, wrist),
        "requested_distance": raw_dist,
        "clamped_distance": clamped_dist,
        "min_distance": d_min,
        "max_distance": d_max,
        "flex_deg": flex_deg,
        "bounded": abs(clamped_dist - raw_dist) > 1e-9,
    }


def clear_opt_in_bone_limits(rig_obj: Any, prefix: str = OPT_IN_CONSTRAINT_PREFIX) -> dict[str, Any]:
    """Remove non-destructive opt-in rotation-limit constraints tagged with ``prefix``."""
    removed: list[dict[str, str]] = []
    for pb in rig_obj.pose.bones:
        for con in list(pb.constraints):
            if con.name.startswith(prefix):
                removed.append({"bone": pb.name, "constraint": con.name})
                pb.constraints.remove(con)
    return {"removed_count": len(removed), "removed": removed, "prefix": prefix}


def apply_opt_in_bone_limits(
    rig_obj: Any,
    profile: dict[str, Any],
    mode: str = "working",
    prefix: str = OPT_IN_CONSTRAINT_PREFIX,
) -> dict[str, Any]:
    """Attach optional Blender ``LIMIT_ROTATION`` constraints matching ``profile``."""
    if mode not in ("working", "outer"):
        raise ValueError(f"Unsupported limit mode '{mode}' (expected 'working' or 'outer')")

    clear_opt_in_bone_limits(rig_obj, prefix=prefix)
    range_key = "working_range_deg" if mode == "working" else "outer_bound_deg"
    applied: list[str] = []
    skipped: list[dict[str, str]] = []

    for jname, jdef in (profile.get("joints") or {}).items():
        if jdef.get("calibration_status") != "calibrated":
            skipped.append({"joint": jname, "reason": "uncalibrated"})
            continue
        child_name = jdef.get("child_bone")
        if not child_name or child_name not in rig_obj.pose.bones:
            skipped.append({"joint": jname, "reason": f"missing_bone:{child_name}"})
            continue
        pb = rig_obj.pose.bones[child_name]
        con = pb.constraints.new(type="LIMIT_ROTATION")
        con.name = f"{prefix}{jname}"
        con.owner_space = "LOCAL"
        con.use_transform_limit = True
        con.use_limit_x = False
        con.use_limit_y = False
        con.use_limit_z = False

        for axis_spec in jdef.get("axes") or []:
            comp = axis_spec.get("component")
            sign = float(axis_spec.get("sign", 1.0))
            lo_deg, hi_deg = float(axis_spec[range_key][0]), float(axis_spec[range_key][1])
            if sign < 0.0:
                lo_deg, hi_deg = -hi_deg, -lo_deg
            lo_rad = math.radians(lo_deg)
            hi_rad = math.radians(hi_deg)
            if comp == "swing_x":
                con.use_limit_x = True
                con.min_x = lo_rad
                con.max_x = hi_rad
            elif comp in ("twist_y", "twist_y_distributed"):
                con.use_limit_y = True
                con.min_y = lo_rad
                con.max_y = hi_rad
            elif comp == "swing_z":
                con.use_limit_z = True
                con.min_z = lo_rad
                con.max_z = hi_rad
        applied.append(jname)

    return {"mode": mode, "prefix": prefix, "applied": applied, "skipped": skipped}
