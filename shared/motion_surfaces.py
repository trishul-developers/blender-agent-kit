"""Sample posed surfaces, isolated from the motion clock and acceptance policy."""
from __future__ import annotations

import bisect
import hashlib
import json
import math
from dataclasses import dataclass

from shared.motion_clock import interval_window
from shared.motion_constraints import quat_slerp_xyzw


_EPS = 1e-7  # metres; BVH and mathutils use single precision
_PARALLEL_SIN_EPS = 1e-6  # unit normals; below this the planes are not transverse
_CROSSING_SEGMENT_EPS = 1e-6  # metres; shortest interior overlap counted as a crossing


class SurfaceUnavailable(Exception):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def mesh_topology_sha256(mesh):
    """Pin vertex ordering and winding by hashing count and ordered polygon indices."""
    payload = [len(mesh.vertices), [list(p.vertices) for p in mesh.polygons]]
    return hashlib.sha256(json.dumps(payload, separators=(",", ":")).encode("ascii")).hexdigest()


def mesh_rest_sha256(mesh):
    """Optional per-stage pin of rest positions (local m, quantized to micrometres)."""
    payload = [[round(c * 1_000_000) for c in v.co] for v in mesh.vertices]
    return hashlib.sha256(json.dumps(payload, separators=(",", ":")).encode("ascii")).hexdigest()


def _basis(matrix):
    from mathutils import Matrix

    axes = matrix.to_3x3().col
    if min(v.length for v in axes) <= _EPS:
        raise SurfaceUnavailable("unsupported_surface_transform", "Surface frame has a singular transform.")
    axes = [v.normalized() for v in axes]
    if (max(abs(axes[i].dot(axes[j])) for i, j in ((0, 1), (0, 2), (1, 2))) > 1e-4
        or axes[0].cross(axes[1]).dot(axes[2]) < 0.999):
        raise SurfaceUnavailable("unsupported_surface_transform", "Surface frame has shear or a reflection.")
    return Matrix(axes).transposed().to_quaternion().normalized()


@dataclass
class _Triangles:
    points: list
    triangles: list
    ids: set
    matrix: object
    tree: object
    label: str
    solid_checked: bool = False

    def samples(self):
        """Vertices plus face centroids and unique edge midpoints for signed depth."""
        yield from (self.points[i] for i in sorted(self.ids))
        edges = set()
        for i, j, k in self.triangles:
            yield (self.points[i] + self.points[j] + self.points[k]) / 3
            for u, v in ((i, j), (j, k), (k, i)):
                edge = (min(u, v), max(u, v))
                if edge not in edges:
                    edges.add(edge)
                    yield (self.points[u] + self.points[v]) / 2


@dataclass
class _Plane:
    origin: object
    normal: object
    tangent: object
    matrix: object


def _build_triangles(points, triangles, matrix, label):
    from mathutils.bvhtree import BVHTree

    for i, j, k in triangles:
        if (points[j] - points[i]).cross(points[k] - points[i]).length <= _EPS ** 2:
            raise SurfaceUnavailable("unsupported_surface_geometry", f"Degenerate triangle in {label}.")
    ids = {i for face in triangles for i in face}
    if not ids or not all(math.isfinite(c) for i in ids for c in points[i]):
        raise SurfaceUnavailable("unsupported_surface_geometry", f"No finite triangles in {label}.")
    return _Triangles(points, triangles, ids, matrix,
                      BVHTree.FromPolygons(points, triangles, all_triangles=True), label)


def _track_pose(clip, name, time):
    from mathutils import Matrix, Quaternion, Vector

    keys = clip.get("object_tracks", {}).get(name)
    if not keys or time < keys[0]["time_s"] - 1e-8 or time > keys[-1]["time_s"] + 1e-8:
        raise SurfaceUnavailable("missing_surface_track", f"Track {name!r} has no coverage at {time:.6f} s.")
    i = bisect.bisect_right(keys, time, key=lambda k: k["time_s"])
    a, b = keys[max(0, i - 1)], keys[min(i, len(keys) - 1)]
    alpha = (time - a["time_s"]) / (b["time_s"] - a["time_s"]) if b is not a else 0.0
    p = Vector(a["translation_m"]).lerp(Vector(b["translation_m"]), alpha)
    x, y, z, w = quat_slerp_xyzw(a["rotation_xyzw"], b["rotation_xyzw"], alpha)
    return Matrix.Translation(p) @ Quaternion((w, x, y, z)).to_matrix().to_4x4()


def _geometry(cfg, clip, stage, time, depsgraph, pin_cache):
    from mathutils import Matrix, Vector

    imported = stage == "fbx_roundtrip"
    name = (cfg.get("reimport_object") if imported else None) or cfg.get("object")
    obj = depsgraph.objects.get(name) if name else None
    if name and obj is None:
        raise SurfaceUnavailable("missing_surface_object", f"Evaluated object {name!r} is absent.")
    track = cfg.get("track")
    matrix = _track_pose(clip, track, time) if track else (
        obj.matrix_world.copy() if obj is not None else Matrix.Identity(4)
    )
    kind = cfg["kind"]
    if kind == "plane":
        normal = (matrix.to_3x3().inverted_safe().transposed() @ Vector(cfg["normal"])).normalized()
        tangent = (matrix.to_3x3() @ Vector(cfg["tangent"])).normalized()
        _basis(matrix)
        return _Plane(matrix @ Vector(cfg["origin_m"]), normal, tangent, matrix)
    if kind == "patch":
        points = [matrix @ Vector(v) for v in cfg["vertices_m"]]
        return _build_triangles(points, [tuple(x) for x in cfg["triangles"]], matrix, track or name or "world patch")
    if obj is None or obj.type != "MESH":
        raise SurfaceUnavailable("unsupported_surface_geometry", f"{name!r} is not an evaluated mesh.")
    mesh = obj.to_mesh()
    try:
        if mesh is None:
            raise SurfaceUnavailable("unsupported_surface_geometry", f"Cannot evaluate mesh {name!r}.")
        pin = (cfg.get("reimport_topology_sha256") if imported else None) or cfg.get("topology_sha256")
        rest_pin = (cfg.get("reimport_rest_sha256") if imported else None) or cfg.get("rest_sha256")
        if pin and mesh_topology_sha256(mesh) != pin:
            raise SurfaceUnavailable("stale_surface_mapping", f"Evaluated topology pin differs on {name!r}.")
        if rest_pin:
            if name not in pin_cache:
                pin_cache[name] = mesh_rest_sha256(obj.original.data)
            if pin_cache[name] != rest_pin:
                raise SurfaceUnavailable("stale_surface_mapping", f"Rest geometry pin differs on {name!r}.")
        group = cfg.get("vertex_group")
        selected = cfg.get("vertex_indices")
        if group:
            vg = obj.vertex_groups.get(group)
            if vg is None:
                raise SurfaceUnavailable("stale_surface_mapping", f"Group {group!r} is absent on {name!r}.")
            selected = [v.index for v in mesh.vertices if any(g.group == vg.index and g.weight > 0.5 for g in v.groups)]
        if selected is not None:
            selected = set(selected)
            if not selected or max(selected) >= len(mesh.vertices):
                raise SurfaceUnavailable("stale_surface_mapping", f"Empty or out-of-range region on {name!r}.")
        mesh.calc_loop_triangles()
        triangles = [tuple(t.vertices) for t in mesh.loop_triangles
                     if selected is None or all(i in selected for i in t.vertices)]
        if selected is not None and selected != {i for t in triangles for i in t}:
            raise SurfaceUnavailable("stale_surface_mapping", f"Some mapped vertices on {name!r} have no complete region face.")
        return _build_triangles([matrix @ v.co for v in mesh.vertices], triangles, matrix, name)
    finally:
        obj.to_mesh_clear()


def _triangle_closest(a, b):
    """Closest points for two triangles (face crossings, vertices and edges)."""
    from mathutils.geometry import closest_point_on_tri, intersect_line_line, intersect_ray_tri

    best = (math.inf, None, None)
    edges = ((0, 1), (1, 2), (2, 0))

    def offer(p, q):
        nonlocal best
        d = (p - q).length_squared
        if d < best[0]:
            best = (d, p, q)

    for left, right in ((a, b), (b, a)):
        for i, j in edges:
            s = left[j] - left[i]
            h = intersect_ray_tri(*right, s, left[i], True)
            if h is not None and -_EPS <= s.dot(h - left[i]) / s.length_squared <= 1 + _EPS:
                return 0.0, h, h
    for p in a:
        offer(p, closest_point_on_tri(p, *b))
    for q in b:
        offer(closest_point_on_tri(q, *a), q)
    for i, j in edges:
        u = a[j] - a[i]
        for k, l in edges:
            v = b[l] - b[k]
            closest = intersect_line_line(a[i], a[j], b[k], b[l])
            if closest is not None:
                p, q = closest
                if (0 <= (p - a[i]).dot(u) <= u.length_squared
                    and 0 <= (q - b[k]).dot(v) <= v.length_squared):
                    offer(p, q)
    return best


def _barycentric(p, a, b, c):
    u, v, w = b - a, c - a, p - a
    d00, d01, d11 = u.dot(u), u.dot(v), v.dot(v)
    denom = d00 * d11 - d01 * d01
    if denom <= _EPS ** 4:
        raise SurfaceUnavailable("unsupported_surface_geometry", "Contact triangle has no stable barycentric coordinates.")
    x = (d11 * w.dot(u) - d01 * w.dot(v)) / denom
    y = (d00 * w.dot(v) - d01 * w.dot(u)) / denom
    return 1 - x - y, x, y


def _closest(subject, target):
    if isinstance(target, _Plane):
        best = None
        for face in subject.triangles:
            values = [(target.normal.dot(subject.points[i] - target.origin), i) for i in face]
            w, i = min(values)
            if best is None or (w, i) < best:
                best = (w, i)
        h, i = best
        return max(0.0, h), ((i,), (1.0,)), target.normal
    # A verified nearest point is an upper bound for broad-phase triangle pruning.
    seed = subject.points[min(subject.ids)]
    best = target.tree.find_nearest(seed)[3] + _EPS
    hit = None
    for face in subject.triangles:
        points = [subject.points[i] for i in face]
        center = sum(points[1:], points[0]) / 3
        radius = max((p - center).length for p in points)
        for _, normal, index, _ in target.tree.find_nearest_range(center, best + radius + _EPS):
            other = [target.points[i] for i in target.triangles[index]]
            d2, p, _ = _triangle_closest(points, other)
            if d2 <= best * best:
                best = math.sqrt(d2)
                hit = (best, (face, _barycentric(p, *points)), normal)
        if best <= _EPS:
            break
    if hit is None:
        raise SurfaceUnavailable("unsupported_surface_geometry", "No usable closest surface witness.")
    return hit


def _plane_section(tri, signed, axis):
    """Endpoints of the triangle's section through a transverse plane, ordered along the cut line."""
    points = [p for p, d in zip(tri, signed) if abs(d) <= _EPS]
    for i in range(3):
        j = (i + 1) % 3
        di, dj = signed[i], signed[j]
        if (di < -_EPS and dj > _EPS) or (di > _EPS and dj < -_EPS):
            points.append(tri[i] + (tri[j] - tri[i]) * (di / (di - dj)))
    if len(points) < 2:
        return None
    lo = min(points, key=lambda p: axis.dot(p))
    hi = max(points, key=lambda p: axis.dot(p))
    if lo is hi or (hi - lo).length <= _EPS:
        return None
    return lo, hi


def _straddles(geometry, face, signed, origin, normal, adjacency):
    if min(signed) < -_EPS and max(signed) > _EPS:
        return True
    # A cut can follow an internal tessellation edge. It is a crossing only
    # if the adjacent face continues on the opposite side, not a free edge
    # or a fold touching the other sheet and turning back.
    on = [i for i, d in enumerate(signed) if abs(d) <= _EPS]
    if len(on) != 2:
        return False
    if not adjacency:
        for tri in geometry.triangles:
            for i, opposite in enumerate(tri):
                key = tuple(sorted((tri[i - 1], tri[i - 2])))
                adjacency.setdefault(key, []).append(opposite)
    edge = tuple(sorted(face[i] for i in on))
    opposite = adjacency[edge]
    if len(opposite) != 2:
        return False
    distances = [normal.dot(geometry.points[i] - origin) for i in opposite]
    return min(distances) < -_EPS and max(distances) > _EPS


def _triangles_cross(subject, surface, i, j, adjacency):
    """True when two non-coplanar triangles cross transversely through both interiors.

    Both triangles must straddle the other's plane, which excludes coplanar,
    parallel, vertex-touching and edge-touching contacts. Their plane-cut
    sections are then compared along the planes' common line: a positive-length
    overlap is a genuine interior crossing, even when both section endpoints
    land on edges (as with coincident triangulation diagonals).
    """
    face_a, face_b = subject.triangles[i], surface.triangles[j]
    a = [subject.points[v] for v in face_a]
    b = [surface.points[v] for v in face_b]
    normal_a = (a[1] - a[0]).cross(a[2] - a[0])
    normal_b = (b[1] - b[0]).cross(b[2] - b[0])
    length_a, length_b = normal_a.length, normal_b.length
    if length_a <= _EPS ** 2 or length_b <= _EPS ** 2:
        return False
    normal_a /= length_a
    normal_b /= length_b
    axis = normal_a.cross(normal_b)
    if axis.length <= _PARALLEL_SIN_EPS:
        return False
    axis.normalize()

    signed_a = [normal_b.dot(p - b[0]) for p in a]
    signed_b = [normal_a.dot(p - a[0]) for p in b]
    if not _straddles(subject, face_a, signed_a, b[0], normal_b, adjacency[0]):
        return False
    if not _straddles(surface, face_b, signed_b, a[0], normal_a, adjacency[1]):
        return False

    cut_a = _plane_section(a, signed_a, axis)
    cut_b = _plane_section(b, signed_b, axis)
    if cut_a is None or cut_b is None:
        return False
    a_lo, a_hi = cut_a
    b_lo, b_hi = cut_b
    overlap = min(axis.dot(a_hi), axis.dot(b_hi)) - max(axis.dot(a_lo), axis.dot(b_lo))
    return overlap > _CROSSING_SEGMENT_EPS


def _crossing_count(subject, surface):
    """Count piercing triangle pairs; BVH overlap only prunes candidates."""
    if isinstance(subject, _Plane) or isinstance(surface, _Plane):
        return 0
    count = 0
    adjacency = ({}, {})
    for i, j in subject.tree.overlap(surface.tree):
        if _triangles_cross(subject, surface, i, j, adjacency):
            count += 1
    return count


def _require_solid(surface):
    if surface.solid_checked:
        return
    edges = {}
    faces = set()
    for a, b, c in surface.triangles:
        key = tuple(sorted((a, b, c)))
        if key in faces:
            raise SurfaceUnavailable("unreliable_signed_depth", f"{surface.label}: overlapping duplicate triangles.")
        faces.add(key)
        for i, j in ((a, b), (b, c), (c, a)):
            edges.setdefault((min(i, j), max(i, j)), []).append(i < j)
    if any(len(w) != 2 or w[0] == w[1] for w in edges.values()):
        raise SurfaceUnavailable("unreliable_signed_depth",
                                 f"{surface.label}: signed depth needs a closed, consistently wound shell.")
    # Non-neighboring self-crossings invalidate parity. Adjacent faces can
    # touch at their common edges/vertices; those contacts are not crossings.
    for i, j in surface.tree.overlap(surface.tree):
        if i >= j:
            continue
        a, b = surface.triangles[i], surface.triangles[j]
        if not set(a).intersection(b) and _triangle_closest(
            [surface.points[v] for v in a], [surface.points[v] for v in b]
        )[0] <= _EPS ** 2:
            raise SurfaceUnavailable("unreliable_signed_depth", f"{surface.label}: self-intersecting shell.")
    surface.solid_checked = True


def _signed_depth(subject, target, limit):
    from mathutils import Vector

    _require_solid(target)
    lo = [min(target.points[i][j] for i in target.ids) for j in range(3)]
    hi = [max(target.points[i][j] for i in target.ids) for j in range(3)]
    dirs = [Vector(v).normalized() for v in ((1, .317, .159), (-.236, 1, .478), (.378, -.517, 1))]
    def signed(p):
        depth = target.tree.find_nearest(p)[3]
        if depth <= _EPS:
            return 0.0
        classifications = set()
        for axis in dirs:
            start, count = p, 0
            while True:
                hit = target.tree.ray_cast(start, axis)[0]
                if hit is None:
                    break
                start = hit + axis * (4 * _EPS)
                count += 1
                if count > len(target.triangles):
                    raise SurfaceUnavailable("unreliable_signed_depth", "Cannot resolve repeated shell crossings.")
            classifications.add(count % 2)
        if len(classifications) != 1:
            raise SurfaceUnavailable("unreliable_signed_depth", f"{target.label}: inside tests disagree.")
        return depth if 1 in classifications else -depth

    peak = 0.0
    for p in subject.samples():
        if all(lo[j] - _EPS <= p[j] <= hi[j] + _EPS for j in range(3)):
            peak = max(peak, signed(p))
    if peak > limit + _EPS:
        return peak

    # Signed distance to a closed boundary is 1-Lipschitz. Prove that
    # unprobed triangle interiors do not exceed the calibrated limit, or
    # fail closed when a narrow crossing cannot be resolved within budget.
    budget = 30_000
    bound = limit + _EPS
    for face in subject.triangles:
        todo = [tuple(subject.points[i] for i in face)]
        while todo:
            a, b, c = todo.pop()
            if any(max(a[j], b[j], c[j]) < lo[j] + limit or min(a[j], b[j], c[j]) > hi[j] - limit for j in range(3)):
                continue
            budget -= 1
            if budget < 0:
                raise SurfaceUnavailable("surface_depth_resolution_unverified",
                                         f"{target.label}: unresolved triangle interior at the calibrated depth limit.")
            center = (a + b + c) / 3
            dist = signed(center)
            peak = max(peak, dist)
            if dist > bound:
                return peak
            radius = max((v - center).length for v in (a, b, c))
            if dist + radius * 1.00001 <= bound:
                continue
            if radius <= 4 * _EPS:
                raise SurfaceUnavailable("surface_depth_resolution_unverified",
                                         f"{target.label}: penetration threshold is within numerical resolution.")
            ab, bc, ca = (a+b)/2, (b+c)/2, (c+a)/2
            todo.extend(((a, ab, ca), (ab, b, bc), (ca, bc, c), (ab, bc, ca)))
    return peak


def _material(points, witness):
    ids, weights = witness
    if any(i not in points for i in ids):
        raise SurfaceUnavailable("stale_surface_mapping", "Contact material landmarks changed during the interval.")
    return sum((points[i] * w for i, w in zip(ids[1:], weights[1:])), points[ids[0]] * weights[0])


def _tangent(vector, normal):
    return vector - normal * vector.dot(normal)


class SurfaceSampler:
    """Measure one clip on the caller's source clock. No policy or file I/O."""
    def __init__(self, spec, clip, stage):
        self.pairs = {p["id"]: p for p in spec.get("surface_pairs", [])}
        self.clip = clip
        self.stage = stage
        self.state = {}
        self.pin_cache = {}

    def sample(self, frame, time_s, depsgraph, invalid_actions=()):
        rows, cache = {}, {}
        for i, rule in enumerate(self.clip.get("surface_intervals", [])):
            eff_lo, eff_hi = interval_window(self.clip, rule)
            if not eff_lo <= frame <= eff_hi:
                continue
            in_declared = rule["frame_start"] <= frame <= rule["frame_end"]
            role = rule["role"]
            tolerances = rule.get("tolerances", {})
            if role in ("release", "flight") and "min_clearance_mm" not in tolerances and "max_crossings" not in tolerances:
                continue
            pair = self.pairs[rule["pair"]]
            metrics, issues = {}, []
            rows[i] = {"metrics": metrics, "issues": issues}

            def issue(exc):
                issues.append({"code": exc.code, "message": str(exc)})

            def resolve(key):
                cfg = pair.get(f"reimport_{key}", pair[key]) if self.stage == "fbx_roundtrip" else pair[key]
                name = (cfg.get("reimport_object") if self.stage == "fbx_roundtrip" else None) or cfg.get("object")
                if name and invalid_actions:
                    obj = depsgraph.objects.get(name)
                    while obj is not None:
                        if obj.name in invalid_actions:
                            raise SurfaceUnavailable("missing_surface_action", f"Object action for {obj.name!r} could not be bound.")
                        obj = obj.parent
                key = json.dumps(cfg, sort_keys=True)
                if key not in cache:
                    cache[key] = _geometry(cfg, self.clip, self.stage, time_s, depsgraph, self.pin_cache)
                return cache[key]

            try:
                a, b = resolve("subject"), resolve("surface")
                gap, witness, n_world = _closest(a, b)
                # Buffer frames are never blanket-excluded: penetration and
                # crossings gate everywhere, and clearance distance gates
                # everywhere too. Only loaded-role gap/drift/twist stay
                # declared-window checks (approach distance is legitimate);
                # loaded buffer gap remains a diagnostic.
                keep_gap = in_declared or role == "clearance" or "min_clearance_mm" in tolerances
                metrics["gap_mm" if keep_gap else "buffer_gap_mm"] = gap * 1000
                if "max_crossings" in tolerances:
                    metrics["crossing_count"] = float(_crossing_count(a, b))
            except SurfaceUnavailable as exc:
                issue(exc)
                continue
            try:
                # Crossing-only intervals need no depth solid; resolving or
                # measuring penetration would fabricate an unrequested check.
                depth = None
                if "max_penetration_mm" in tolerances:
                    pa = resolve("penetration_subject") if "penetration_subject" in pair else a
                    pb = resolve("penetration_surface") if "penetration_surface" in pair else b
                    direction = pair["penetration"]
                    if direction == "plane":
                        depth = max(0.0, -min(b.normal.dot(pa.points[j] - b.origin) for j in pa.ids))
                    elif direction == "none":
                        depth = None  # No depth solid declared; gap/crossing only.
                    else:
                        limit = tolerances["max_penetration_mm"] / 1000
                        depths, errors = [0.0], []
                        # A declared watertight proxy replaces only the solid a
                        # side is tested against; probe samples and gap above
                        # still come from the real geometry. Resolve each proxy
                        # lazily: an unused direction must not fail the interval.
                        for subject, fallback, proxy_key, needed in (
                            (pa, pb, "proxy_surface", direction in ("both", "subject_in_surface")),
                            (pb, pa, "proxy_subject", direction in ("both", "surface_in_subject")),
                        ):
                            if needed:
                                try:
                                    solid = resolve(proxy_key) if proxy_key in pair else fallback
                                    depths.append(_signed_depth(subject, solid, limit))
                                except SurfaceUnavailable as exc:
                                    errors.append(exc)
                        for exc in errors:
                            issue(exc)
                        depth = max(depths)
                        if errors and depth <= limit + _EPS:
                            depth = None
                if depth is not None:
                    metrics["penetration_mm"] = depth * 1000
            except SurfaceUnavailable as exc:
                issue(exc)
            if "allowed_motion" not in rule or not in_declared:
                continue
            try:
                self._track(i, rule, pair, a, b, witness, n_world, metrics)
            except SurfaceUnavailable as exc:
                issue(exc)
        return rows

    def _track(self, index, rule, pair, subject, surface, witness, normal_world, metrics):
        from mathutils import Quaternion, Vector

        cfg = rule["allowed_motion"]
        if pair["reference_space"] == "surface":
            rot = _basis(surface.matrix).inverted()
            origin = surface.matrix.translation
        else:
            rot = Quaternion()
            origin = Vector((0, 0, 0))
        normal = (rot @ normal_world).normalized()
        if normal.length < 0.99:
            raise SurfaceUnavailable("unsupported_surface_frame", "No stable contact normal.")
        points = {i: rot @ (subject.points[i] - origin) for i in subject.ids}
        mode = cfg["mode"]
        if mode == "pivot":
            anchor = cfg["anchor_vertex"]
            if anchor not in points:
                raise SurfaceUnavailable("missing_surface_anchor", "Pivot anchor is not on the mapped patch.")
            p = subject.points[anchor]
            dist = abs(surface.normal.dot(p - surface.origin)) if isinstance(surface, _Plane) else surface.tree.find_nearest(p)[3]
            tolerances = rule["tolerances"]
            if dist * 1000 > max(tolerances["max_gap_mm"], tolerances["max_penetration_mm"]) + _EPS * 1000:
                raise SurfaceUnavailable("missing_surface_anchor", "Pivot anchor is not within the loaded contact tolerance.")
            witness = ((anchor,), (1.0,))
        state = self.state.get(index)
        if state is None:
            state = self.state[index] = {"witness": witness, "anchor": _material(points, witness), "normal": normal,
                                         "roll": Vector((0, 0, 0)), "heading": None, "previous": None}
        # Fixed normal in the declared reference frame; roll follows material
        # transitions, not a centroid or the movement of the geometric contact locus.
        n = state["normal"]
        if mode == "roll":
            prev = state["previous"]
            if prev is not None:
                old_points, old_witness = prev
                deltas = [_material(points, w) - _material(old_points, w) for w in (old_witness, witness)]
                state["roll"] += _tangent((deltas[0] + deltas[1]) / 2, n)
            state["previous"] = (points, witness)
            drift = state["roll"].length
        else:
            drift = _tangent(_material(points, state["witness"]) - state["anchor"], n).length
        metrics["drift_mm"] = 1000 * drift
        i, j = cfg["orientation_vertices"]
        if i not in points or j not in points:
            raise SurfaceUnavailable("missing_surface_orientation", "Twist landmarks are not on the mapped patch.")
        heading = _tangent(points[j] - points[i], n)
        if heading.length <= _EPS:
            raise SurfaceUnavailable("missing_surface_orientation", "Twist landmarks project to a vanishing tangent.")
        heading.normalize()
        if state["heading"] is None:
            state["heading"] = heading
        before = state["heading"]
        metrics["twist_deg"] = abs(math.degrees(math.atan2(n.dot(before.cross(heading)), before.dot(heading))))
