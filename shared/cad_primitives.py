"""Reusable precision 1:1 metric BMesh CAD primitives for Blender 5.2+ asset builders.

Coordinate Convention (1 Blender Unit = 1 metre, generic +Z up / -Y forward):
  Design coordinates (fwd_mm, right_mm, up_mm):
    - fwd_mm   : longitudinal mm forward -> Blender -Y
    - right_mm : lateral mm right        -> Blender -X
    - up_mm    : vertical mm up          -> Blender +Z

Use `CoordFrame(origin_mm=(of, or_, ou))` to anchor any asset's root origin (0, 0, 0)
cleanly at its primary grip, mount, or bottom-center reference point.
"""
from __future__ import annotations

import math

MM = 0.001


class CoordFrame:
    """Parameterized mm-to-Blender-metres coordinate frame."""

    def __init__(self, origin_mm: tuple[float, float, float] = (0.0, 0.0, 0.0)):
        self.origin_mm = (float(origin_mm[0]), float(origin_mm[1]), float(origin_mm[2]))

    def pt(self, fwd_mm: float, right_mm: float, up_mm: float, origin_mm=None):
        from mathutils import Vector

        of, or_, ou = self.origin_mm if origin_mm is None else origin_mm
        return Vector((
            -(right_mm - or_) * MM,
            -(fwd_mm - of) * MM,
            (up_mm - ou) * MM,
        ))

    def vec(self, dfwd_mm: float, dright_mm: float, dup_mm: float):
        from mathutils import Vector

        return Vector((-dright_mm * MM, -dfwd_mm * MM, dup_mm * MM))


DEFAULT_FRAME = CoordFrame((0.0, 0.0, 0.0))


def _to_pt(fwd_mm: float, right_mm: float, up_mm: float, origin_mm=None, frame: CoordFrame | None = None):
    fr = frame if frame is not None else DEFAULT_FRAME
    return fr.pt(fwd_mm, right_mm, up_mm, origin_mm=origin_mm)


def ensure_collection(name: str, parent=None):
    import bpy

    if name in bpy.data.collections:
        return bpy.data.collections[name]
    col = bpy.data.collections.new(name)
    if parent is None:
        bpy.context.scene.collection.children.link(col)
    else:
        parent.children.link(col)
    return col


def set_faces_mat(faces, mat_idx: int) -> None:
    for f in faces:
        f.material_index = mat_idx
        f.smooth = True


def add_box_mm(
    bm,
    f0: float, f1: float,
    r0: float, r1: float,
    u0: float, u1: float,
    origin_mm=None,
    frame: CoordFrame | None = None,
    bevel_mm: float = 0.0,
    segs: int = 2,
    mat_idx: int = 0,
):
    """Add a solid watertight box in mm coordinates with optional clamped edge bevel."""
    import bmesh

    if f0 > f1:
        f0, f1 = f1, f0
    if r0 > r1:
        r0, r1 = r1, r0
    if u0 > u1:
        u0, u1 = u1, u0
    pts = [
        _to_pt(f0, r0, u0, origin_mm, frame),
        _to_pt(f1, r0, u0, origin_mm, frame),
        _to_pt(f1, r1, u0, origin_mm, frame),
        _to_pt(f0, r1, u0, origin_mm, frame),
        _to_pt(f0, r0, u1, origin_mm, frame),
        _to_pt(f1, r0, u1, origin_mm, frame),
        _to_pt(f1, r1, u1, origin_mm, frame),
        _to_pt(f0, r1, u1, origin_mm, frame),
    ]
    before_faces = set(bm.faces)
    verts = [bm.verts.new(p) for p in pts]
    quads = [
        (0, 3, 2, 1), (4, 5, 6, 7),
        (0, 1, 5, 4), (2, 3, 7, 6),
        (0, 4, 7, 3), (1, 2, 6, 5),
    ]
    faces = [bm.faces.new([verts[i] for i in q]) for q in quads]
    bmesh.ops.recalc_face_normals(bm, faces=faces)
    set_faces_mat(faces, mat_idx)

    if bevel_mm > 0.0:
        edges = list({e for f in faces for e in f.edges})
        max_b = min(f1 - f0, r1 - r0, u1 - u0) * 0.42
        bmesh.ops.bevel(
            bm, geom=edges, offset=min(bevel_mm, max_b) * MM,
            offset_type="OFFSET", segments=segs, profile=0.5,
            affect="EDGES", clamp_overlap=True,
        )
        faces = [f for f in bm.faces if f not in before_faces]
        bmesh.ops.recalc_face_normals(bm, faces=faces)

    set_faces_mat(faces, mat_idx)
    return faces


def add_extruded_profile_r(
    bm, profile_fu, r0: float, r1: float,
    origin_mm=None, frame: CoordFrame | None = None,
    bevel_mm: float = 0.0, segs: int = 1, mat_idx: int = 0,
):
    """Extrude a 2D (fwd_mm, up_mm) closed polygon cleanly across right_mm in [r0, r1]."""
    import bmesh

    if r0 > r1:
        r0, r1 = r1, r0
    before_faces = set(bm.faces)
    n = len(profile_fu)
    v_a = [bm.verts.new(_to_pt(f, r0, u, origin_mm, frame)) for (f, u) in profile_fu]
    v_b = [bm.verts.new(_to_pt(f, r1, u, origin_mm, frame)) for (f, u) in profile_fu]
    faces = [bm.faces.new((v_a[i], v_a[(i + 1) % n], v_b[(i + 1) % n], v_b[i])) for i in range(n)]
    f_a = bm.faces.new(v_a)
    f_b = bm.faces.new(list(reversed(v_b)))
    faces.extend([f_a, f_b])
    bmesh.ops.recalc_face_normals(bm, faces=faces)
    set_faces_mat(faces, mat_idx)

    if bevel_mm > 0.0:
        cap_edges = list(set(f_a.edges) | set(f_b.edges))
        bmesh.ops.bevel(
            bm, geom=cap_edges, offset=bevel_mm * MM, offset_type="OFFSET",
            segments=segs, profile=0.5, affect="EDGES", clamp_overlap=True,
        )
        faces = [f for f in bm.faces if f not in before_faces]
        bmesh.ops.recalc_face_normals(bm, faces=faces)

    set_faces_mat(faces, mat_idx)
    return faces


def add_extruded_profile_f(
    bm, profile_ru, f0: float, f1: float,
    origin_mm=None, frame: CoordFrame | None = None,
    bevel_mm: float = 0.0, segs: int = 1, mat_idx: int = 0,
):
    """Extrude a 2D (right_mm, up_mm) closed polygon cleanly across fwd_mm in [f0, f1]."""
    import bmesh

    if f0 > f1:
        f0, f1 = f1, f0
    before_faces = set(bm.faces)
    n = len(profile_ru)
    v_a = [bm.verts.new(_to_pt(f0, r, u, origin_mm, frame)) for (r, u) in profile_ru]
    v_b = [bm.verts.new(_to_pt(f1, r, u, origin_mm, frame)) for (r, u) in profile_ru]
    faces = [bm.faces.new((v_a[i], v_a[(i + 1) % n], v_b[(i + 1) % n], v_b[i])) for i in range(n)]
    f_a = bm.faces.new(v_a)
    f_b = bm.faces.new(list(reversed(v_b)))
    faces.extend([f_a, f_b])
    bmesh.ops.recalc_face_normals(bm, faces=faces)
    set_faces_mat(faces, mat_idx)

    if bevel_mm > 0.0:
        cap_edges = list(set(f_a.edges) | set(f_b.edges))
        bmesh.ops.bevel(
            bm, geom=cap_edges, offset=bevel_mm * MM, offset_type="OFFSET",
            segments=segs, profile=0.5, affect="EDGES", clamp_overlap=True,
        )
        faces = [f for f in bm.faces if f not in before_faces]
        bmesh.ops.recalc_face_normals(bm, faces=faces)

    set_faces_mat(faces, mat_idx)
    return faces


def add_lofted_rings(
    bm, rings_mm, cap_start: bool = True, cap_end: bool = True,
    origin_mm=None, frame: CoordFrame | None = None, mat_idx: int = 0,
):
    """Loft equal-length closed rings of (fwd, right, up) mm tuples into watertight quads."""
    import bmesh

    n_rings = len(rings_mm)
    n_pts = len(rings_mm[0])
    v_rings = [
        [bm.verts.new(_to_pt(f, r, u, origin_mm, frame)) for (f, r, u) in ring]
        for ring in rings_mm
    ]
    faces = []
    for k in range(n_rings - 1):
        ra, rb = v_rings[k], v_rings[k + 1]
        for i in range(n_pts):
            j = (i + 1) % n_pts
            faces.append(bm.faces.new((ra[i], ra[j], rb[j], rb[i])))
    if cap_start:
        faces.append(bm.faces.new(v_rings[0]))
    if cap_end:
        faces.append(bm.faces.new(list(reversed(v_rings[-1]))))
    bmesh.ops.recalc_face_normals(bm, faces=faces)
    set_faces_mat(faces, mat_idx)
    return faces


def add_stepped_cylinder_fwd(
    bm, stations, r_c: float, u_c: float, segs: int = 24,
    origin_mm=None, frame: CoordFrame | None = None, mat_idx: int = 0,
):
    """Continuous watertight solid stepped cylinder along fwd axis (0 internal seams)."""
    rings = [
        [
            (f, r_c + rad * math.cos(2.0 * math.pi * i / segs),
             u_c + rad * math.sin(2.0 * math.pi * i / segs))
            for i in range(segs)
        ]
        for (f, rad) in stations
    ]
    return add_lofted_rings(bm, rings, cap_start=True, cap_end=True,
                            origin_mm=origin_mm, frame=frame, mat_idx=mat_idx)


def add_stepped_tube_fwd(
    bm, stations, r_c: float, u_c: float, segs: int = 24,
    origin_mm=None, frame: CoordFrame | None = None, mat_idx: int = 0,
):
    """Continuous watertight hollow stepped tube along fwd axis.
    stations: [(fwd_mm, rad_out_mm, rad_in_mm), ...]. Guaranteed 0 non-manifold cap seams.
    """
    import bmesh

    if len(stations) < 2:
        raise ValueError("add_stepped_tube_fwd requires at least 2 stations")
    v_out, v_in = [], []
    for (f, ro, ri) in stations:
        ro_r, ri_r = [], []
        for i in range(segs):
            a = 2.0 * math.pi * i / segs
            ca, sa = math.cos(a), math.sin(a)
            ro_r.append(bm.verts.new(_to_pt(f, r_c + ro * ca, u_c + ro * sa, origin_mm, frame)))
            ri_r.append(bm.verts.new(_to_pt(f, r_c + ri * ca, u_c + ri * sa, origin_mm, frame)))
        v_out.append(ro_r)
        v_in.append(ri_r)

    faces = []
    for k in range(len(stations) - 1):
        for i in range(segs):
            j = (i + 1) % segs
            faces.append(bm.faces.new((v_out[k][i], v_out[k][j], v_out[k + 1][j], v_out[k + 1][i])))
            faces.append(bm.faces.new((v_in[k][j], v_in[k][i], v_in[k + 1][i], v_in[k + 1][j])))
    for i in range(segs):
        j = (i + 1) % segs
        faces.append(bm.faces.new((v_out[0][j], v_out[0][i], v_in[0][i], v_in[0][j])))
        faces.append(bm.faces.new((v_out[-1][i], v_out[-1][j], v_in[-1][j], v_in[-1][i])))

    bmesh.ops.recalc_face_normals(bm, faces=faces)
    set_faces_mat(faces, mat_idx)
    return faces


def add_cylinder_fwd(bm, f0, f1, r_c, u_c, rad0, rad1=None, segs=24, origin_mm=None, frame=None, mat_idx=0):
    return add_stepped_cylinder_fwd(
        bm, [(f0, rad0), (f1, rad0 if rad1 is None else rad1)],
        r_c, u_c, segs=segs, origin_mm=origin_mm, frame=frame, mat_idx=mat_idx,
    )


def add_tube_fwd(bm, f0, f1, r_c, u_c, rad_out0, rad_in0, rad_out1=None, rad_in1=None,
                 segs=24, origin_mm=None, frame=None, mat_idx=0):
    return add_stepped_tube_fwd(
        bm,
        [(f0, rad_out0, rad_in0),
         (f1, rad_out0 if rad_out1 is None else rad_out1, rad_in0 if rad_in1 is None else rad_in1)],
        r_c, u_c, segs=segs, origin_mm=origin_mm, frame=frame, mat_idx=mat_idx,
    )


def add_cylinder_right(bm, r0, r1, f_c, u_c, rad0, rad1=None, segs=16, origin_mm=None, frame=None, mat_idx=0):
    if rad1 is None:
        rad1 = rad0
    ring0 = [(f_c + rad0 * math.cos(2.0 * math.pi * i / segs), r0,
              u_c + rad0 * math.sin(2.0 * math.pi * i / segs)) for i in range(segs)]
    ring1 = [(f_c + rad1 * math.cos(2.0 * math.pi * i / segs), r1,
              u_c + rad1 * math.sin(2.0 * math.pi * i / segs)) for i in range(segs)]
    return add_lofted_rings(bm, [ring0, ring1], cap_start=True, cap_end=True,
                            origin_mm=origin_mm, frame=frame, mat_idx=mat_idx)


def add_cylinder_up(bm, u0, u1, f_c, r_c, rad0, rad1=None, segs=16, origin_mm=None, frame=None, mat_idx=0):
    if rad1 is None:
        rad1 = rad0
    ring0 = [(f_c + rad0 * math.cos(2.0 * math.pi * i / segs),
              r_c + rad0 * math.sin(2.0 * math.pi * i / segs), u0) for i in range(segs)]
    ring1 = [(f_c + rad1 * math.cos(2.0 * math.pi * i / segs),
              r_c + rad1 * math.sin(2.0 * math.pi * i / segs), u1) for i in range(segs)]
    return add_lofted_rings(bm, [ring0, ring1], cap_start=True, cap_end=True,
                            origin_mm=origin_mm, frame=frame, mat_idx=mat_idx)


def add_knurled_cylinder_fwd(bm, f0, f1, r_c, u_c, rad_base, flute_count=20, flute_depth=0.6,
                             origin_mm=None, frame=None, mat_idx=0, rad_inner: float | None = None):
    """Tactile ribbed/knurled wheel or hollow collar ring along fwd axis.

    Pass `rad_inner` (mm) to build a hollow knurled ring (e.g. diopter / focus collar around
    an optical bore) instead of a solid capped cylinder.
    """
    import bmesh

    segs = flute_count * 2
    if rad_inner is None:
        ring0, ring1 = [], []
        for i in range(segs):
            a = 2.0 * math.pi * i / segs
            rad = rad_base + (flute_depth if (i % 2 == 0) else 0.0)
            ca, sa = math.cos(a), math.sin(a)
            ring0.append((f0, r_c + rad * ca, u_c + rad * sa))
            ring1.append((f1, r_c + rad * ca, u_c + rad * sa))
        return add_lofted_rings(bm, [ring0, ring1], cap_start=True, cap_end=True,
                                origin_mm=origin_mm, frame=frame, mat_idx=mat_idx)

    # Hollow watertight knurled ring (0 internal bore obstruction!)
    v_o0, v_o1, v_i0, v_i1 = [], [], [], []
    for i in range(segs):
        a = 2.0 * math.pi * i / segs
        ro = rad_base + (flute_depth if (i % 2 == 0) else 0.0)
        ca, sa = math.cos(a), math.sin(a)
        v_o0.append(bm.verts.new(_to_pt(f0, r_c + ro * ca, u_c + ro * sa, origin_mm, frame)))
        v_o1.append(bm.verts.new(_to_pt(f1, r_c + ro * ca, u_c + ro * sa, origin_mm, frame)))
        v_i0.append(bm.verts.new(_to_pt(f0, r_c + rad_inner * ca, u_c + rad_inner * sa, origin_mm, frame)))
        v_i1.append(bm.verts.new(_to_pt(f1, r_c + rad_inner * ca, u_c + rad_inner * sa, origin_mm, frame)))
    faces = []
    for i in range(segs):
        j = (i + 1) % segs
        faces.append(bm.faces.new((v_o0[i], v_o0[j], v_o1[j], v_o1[i])))
        faces.append(bm.faces.new((v_i0[j], v_i0[i], v_i1[i], v_i1[j])))
        faces.append(bm.faces.new((v_o0[j], v_o0[i], v_i0[i], v_i0[j])))
        faces.append(bm.faces.new((v_o1[i], v_o1[j], v_i1[j], v_i1[i])))
    bmesh.ops.recalc_face_normals(bm, faces=faces)
    set_faces_mat(faces, mat_idx)
    return faces


def add_picatinny_rail(bm, f0, f1, orientation="top", r_center=0.0, u_base=45.0,
                       origin_mm=None, frame=None, mat_idx=0):
    """MIL-STD-1913 Picatinny rail (21.2 mm dovetail, 5.23 mm cross-slots, 10.01 mm pitch)."""
    w_top, w_flat, w_neck = 10.6, 8.4, 7.84
    h_neck, h_mid, h_top = 1.6, 3.0, 4.5
    pitch, lug_len = 10.01, 4.78

    base_2d = [(-w_neck, 0.0), (w_neck, 0.0), (w_neck, h_neck + 0.1), (-w_neck, h_neck + 0.1)]
    lug_2d = [(-w_neck, h_neck - 0.15), (w_neck, h_neck - 0.15),
              (w_top, h_mid), (w_flat, h_top), (-w_flat, h_top), (-w_top, h_mid)]

    def map_2d(lat, nrm):
        if orientation == "top":
            return (r_center + lat, u_base + nrm)
        if orientation == "bottom":
            return (r_center - lat, u_base - nrm)
        if orientation == "right":
            return (r_center + nrm, u_base + lat)
        if orientation == "left":
            return (r_center - nrm, u_base - lat)
        raise ValueError(f"Unknown orientation: {orientation}")

    faces = add_extruded_profile_f(
        bm, [map_2d(l, n) for (l, n) in base_2d], f0, f1,
        origin_mm=origin_mm, frame=frame, mat_idx=mat_idx,
    )
    prof_lug = [map_2d(l, n) for (l, n) in lug_2d]
    cur = f0 + 1.2
    while cur + lug_len <= f1 - 0.8:
        faces.extend(add_extruded_profile_f(
            bm, prof_lug, cur, cur + lug_len, origin_mm=origin_mm, frame=frame,
            bevel_mm=0.25, segs=1, mat_idx=mat_idx,
        ))
        cur += pitch
    return faces


def rounded_rect_2d(cx: float, cy: float, hx: float, hy: float, r_corner: float, corner_segs: int = 3):
    r = min(r_corner, hx * 0.9, hy * 0.9)
    pts = []
    corners = [
        (cx + hx - r, cy + hy - r, 0.0, math.pi * 0.5),
        (cx - hx + r, cy + hy - r, math.pi * 0.5, math.pi),
        (cx - hx + r, cy - hy + r, math.pi, math.pi * 1.5),
        (cx + hx - r, cy - hy + r, math.pi * 1.5, math.pi * 2.0),
    ]
    for (kx, ky, a0, a1) in corners:
        for s in range(corner_segs + 1):
            a = a0 + (a1 - a0) * (s / corner_segs)
            pts.append((kx + r * math.cos(a), ky + r * math.sin(a)))
    return pts


def add_rounded_rod_path(bm, pts_mm, radius_mm: float, segs: int = 12, cap_ends: bool = True,
                         origin_mm=None, frame: CoordFrame | None = None, mat_idx: int = 0):
    """Sweep a circular rod/wire/lanyard along a 3D mm polyline."""
    import bmesh
    from mathutils import Vector

    bpts = [_to_pt(f, r, u, origin_mm, frame) for (f, r, u) in pts_mm]
    n = len(bpts)
    rings, rad, prev_n = [], radius_mm * MM, None
    for idx, p in enumerate(bpts):
        if idx == 0:
            t = (bpts[1] - bpts[0]).normalized()
        elif idx == n - 1:
            t = (bpts[-1] - bpts[-2]).normalized()
        else:
            t = ((bpts[idx + 1] - bpts[idx]).normalized() + (bpts[idx] - bpts[idx - 1]).normalized()).normalized()
        if prev_n is None:
            ref = Vector((0, 0, 1)) if abs(t.z) < 0.9 else Vector((1, 0, 0))
            n1 = t.cross(ref).normalized()
        else:
            n1 = prev_n - t * prev_n.dot(t)
            if n1.length < 1e-6:
                ref = Vector((0, 0, 1)) if abs(t.z) < 0.9 else Vector((1, 0, 0))
                n1 = t.cross(ref).normalized()
            else:
                n1.normalize()
        prev_n = n1
        n2 = t.cross(n1).normalized()
        rings.append([
            p + (n1 * math.cos(2.0 * math.pi * s / segs) + n2 * math.sin(2.0 * math.pi * s / segs)) * rad
            for s in range(segs)
        ])

    v_rings = [[bm.verts.new(v) for v in ring] for ring in rings]
    faces = []
    for k in range(n - 1):
        ra, rb = v_rings[k], v_rings[k + 1]
        for i in range(segs):
            j = (i + 1) % segs
            faces.append(bm.faces.new((ra[i], ra[j], rb[j], rb[i])))
    if cap_ends:
        faces.append(bm.faces.new(v_rings[0]))
        faces.append(bm.faces.new(list(reversed(v_rings[-1]))))
    bmesh.ops.recalc_face_normals(bm, faces=faces)
    set_faces_mat(faces, mat_idx)
    return faces


def add_strap_catmull(bm, ctrl_pts_f_r_u_twist, width_mm: float = 24.0, thick_mm: float = 2.6,
                      sub: int = 4, origin_mm=None, frame: CoordFrame | None = None, mat_idx: int = 0):
    """Sweep a flat woven webbing strap along Catmull-Rom control points (fwd, right, up, twist_rad)."""
    from mathutils import Vector

    def catmull(p0, p1, p2, p3, t):
        t2, t3 = t * t, t * t * t
        return 0.5 * (
            (2.0 * p1) + (-p0 + p2) * t +
            (2.0 * p0 - 5.0 * p1 + 4.0 * p2 - p3) * t2 +
            (-p0 + 3.0 * p1 - 3.0 * p2 + p3) * t3
        )

    dense = []
    n_c = len(ctrl_pts_f_r_u_twist)
    for i in range(n_c - 1):
        p0, p1 = ctrl_pts_f_r_u_twist[max(0, i - 1)], ctrl_pts_f_r_u_twist[i]
        p2, p3 = ctrl_pts_f_r_u_twist[i + 1], ctrl_pts_f_r_u_twist[min(n_c - 1, i + 2)]
        steps = sub if i < n_c - 2 else sub + 1
        for s in range(steps):
            t = s / float(sub)
            dense.append(tuple(catmull(p0[k], p1[k], p2[k], p3[k], t) for k in range(4)))

    hw, ht = width_mm * 0.5, thick_mm * 0.5
    cross = [(-hw, -ht), (hw, -ht), (hw + 0.4, 0.0), (hw, ht), (-hw, ht), (-hw - 0.4, 0.0)]
    rings = []
    n_d = len(dense)
    for i, (f, r, u, tw) in enumerate(dense):
        pp, pn = dense[max(0, i - 1)], dense[min(n_d - 1, i + 1)]
        tvec = Vector((pn[0] - pp[0], pn[1] - pp[1], pn[2] - pp[2])).normalized()
        n_lat = Vector((0.0, math.cos(tw), math.sin(tw)))
        n_lat = n_lat - tvec * n_lat.dot(tvec)
        if n_lat.length < 1e-5:
            n_lat = Vector((1.0, 0.0, 0.0))
            n_lat = n_lat - tvec * n_lat.dot(tvec)
        n_lat.normalize()
        b_wid = tvec.cross(n_lat).normalized()
        rings.append([
            (f + b_wid.x * cw + n_lat.x * ct,
             r + b_wid.y * cw + n_lat.y * ct,
             u + b_wid.z * cw + n_lat.z * ct)
            for (cw, ct) in cross
        ])
    return add_lofted_rings(bm, rings, cap_start=True, cap_end=True,
                            origin_mm=origin_mm, frame=frame, mat_idx=mat_idx)


def finalize_mesh_object(
    name: str, bm, parent=None, origin_mm=None, parent_origin_mm=None,
    frame: CoordFrame | None = None, materials=None, sharp_angle_deg: float = 36.0,
    collection=None,
):
    """Clean doubles/n-gons/degenerates, apply Blender 5.2 sharp-angle smooth shading,
    assign materials, and parent cleanly with exact scale (1, 1, 1).
    """
    import bmesh
    import bpy
    from mathutils import Euler, Vector

    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=0.00004)
    ngons = [f for f in bm.faces if len(f.verts) > 4]
    if ngons:
        bmesh.ops.triangulate(bm, faces=ngons, quad_method="BEAUTY", ngon_method="BEAUTY")
    bad_faces = [f for f in bm.faces if f.calc_area() < 1e-11]
    if bad_faces:
        bmesh.ops.delete(bm, geom=bad_faces, context="FACES")
    loose_edges = [e for e in bm.edges if len(e.link_faces) == 0]
    if loose_edges:
        bmesh.ops.delete(bm, geom=loose_edges, context="EDGES")
    loose_verts = [v for v in bm.verts if len(v.link_edges) == 0]
    if loose_verts:
        bmesh.ops.delete(bm, geom=loose_verts, context="VERTS")

    mesh = bpy.data.meshes.new(f"{name}_Mesh")
    bm.to_mesh(mesh)
    bm.free()

    mesh.shade_smooth()
    mesh.set_sharp_from_angle(angle=math.radians(sharp_angle_deg))

    if materials:
        for m in materials:
            mesh.materials.append(m)

    obj = bpy.data.objects.new(name, mesh)
    (collection or bpy.context.scene.collection).objects.link(obj)
    if parent is not None:
        obj.parent = parent

    fr = frame if frame is not None else DEFAULT_FRAME
    if origin_mm is not None:
        p_orig = parent_origin_mm if parent_origin_mm is not None else fr.origin_mm
        obj.location = fr.pt(origin_mm[0], origin_mm[1], origin_mm[2], origin_mm=p_orig)
    else:
        obj.location = Vector((0.0, 0.0, 0.0))
    obj.rotation_euler = Euler((0.0, 0.0, 0.0), "XYZ")
    obj.scale = Vector((1.0, 1.0, 1.0))
    return obj


def create_socket(
    name: str, fwd_mm: float, right_mm: float, up_mm: float, parent,
    parent_origin_mm=None, frame: CoordFrame | None = None,
    rot_euler_rad=(0.0, 0.0, 0.0), display_size: float = 0.022, collection=None,
):
    """Create a named functional socket or articulation pivot Empty."""
    import bpy
    from mathutils import Euler, Vector

    empty = bpy.data.objects.new(name, None)
    empty.empty_display_type = "ARROWS"
    empty.empty_display_size = display_size
    (collection or bpy.context.scene.collection).objects.link(empty)
    empty.parent = parent
    fr = frame if frame is not None else DEFAULT_FRAME
    p_orig = parent_origin_mm if parent_origin_mm is not None else fr.origin_mm
    empty.location = fr.pt(fwd_mm, right_mm, up_mm, origin_mm=p_orig)
    empty.rotation_euler = Euler(rot_euler_rad, "XYZ")
    empty.scale = Vector((1.0, 1.0, 1.0))
    return empty


def uv_unwrap_and_pack(objects, island_margin: float = 0.006, uv_layer_name: str = "UVMap") -> None:
    """Deterministic multi-object Smart UV Project & non-overlapping [0, 1] pack."""
    import bpy

    bpy.ops.object.select_all(action="DESELECT")
    valid = [o for o in objects if o.type == "MESH" and len(o.data.polygons) > 0]
    if not valid:
        return
    for o in valid:
        if uv_layer_name not in o.data.uv_layers:
            o.data.uv_layers.new(name=uv_layer_name)
        o.data.uv_layers.active = o.data.uv_layers[uv_layer_name]
        o.select_set(True)
    bpy.context.view_layer.objects.active = valid[0]
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.uv.smart_project(
        angle_limit=math.radians(58.0),
        island_margin=island_margin,
        area_weight=0.0,
        correct_aspect=True,
        scale_to_bounds=False,
    )
    bpy.ops.uv.pack_islands(margin=island_margin, rotate=True, scale=True)
    bpy.ops.object.mode_set(mode="OBJECT")
    bpy.ops.object.select_all(action="DESELECT")
