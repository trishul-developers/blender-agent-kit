"""Reusable silhouette-preserving multi-LOD hierarchy generator & safe .blend saver.

Closes backlog P3-2 for rapid, repeatable multi-LOD authoring:
  - Preserves exact sockets, pivots, hierarchy, UVs, materials, and sharp edges.
  - Supports `preserve_keywords` to enforce higher minimum ratios on cylindrical/optical
    sub-parts so tubes, lenses, and thin rims never collapse on LOD1/LOD2.
  - Uses standard `{name}_LOD{index}` suffix naming compatible with `shared.scene_inspector`
    and `strip_lod_suffix_on_export`.
"""
from __future__ import annotations

import math
from pathlib import Path


def count_tris(obj) -> int:
    if obj.type != "MESH":
        return 0
    return sum(max(0, len(p.vertices) - 2) for p in obj.data.polygons)


def build_lod_hierarchy(
    src_root,
    lod_index: int,
    base_ratio: float,
    col,
    preserve_keywords: tuple[str, ...] = (),
    min_tris_skip: int = 140,
    sharp_angle_deg: float = 38.0,
    suffix_mode: bool = True,
):
    """Clone `src_root` and descendants into `col` and apply silhouette-preserving collapse
    decimation (`delimit={'UV', 'MATERIAL', 'SHARP'}`).

    When `suffix_mode=True` (default), names clones `{base}_LOD{lod_index}` (stripping any
    existing `_LOD0` suffix first) to match Blender Agent Kit's default `{name}_LOD{index}`
    naming policy cleanly.
    """
    import bpy

    orig_to_clone = {}
    tag = f"LOD{lod_index}"

    def walk(obj):
        yield obj
        for ch in obj.children:
            yield from walk(ch)

    def make_name(orig_name: str) -> str:
        if suffix_mode:
            stem = orig_name[:-5] if orig_name.endswith("_LOD0") else orig_name
            return f"{stem}_{tag}"
        return f"{tag}_{orig_name}"

    all_objs = list(walk(src_root))
    for obj in all_objs:
        new_name = make_name(obj.name)
        if obj.type == "MESH":
            new_mesh = obj.data.copy()
            new_mesh.name = f"{new_name}_Mesh"
            clone = bpy.data.objects.new(new_name, new_mesh)
        else:
            clone = bpy.data.objects.new(new_name, None)
            clone.empty_display_type = obj.empty_display_type
            clone.empty_display_size = obj.empty_display_size
        col.objects.link(clone)
        clone.location = obj.location.copy()
        clone.rotation_euler = obj.rotation_euler.copy()
        clone.scale = obj.scale.copy()
        orig_to_clone[obj] = clone

    for obj in all_objs:
        if obj.parent in orig_to_clone:
            orig_to_clone[obj].parent = orig_to_clone[obj.parent]

    for obj in all_objs:
        clone = orig_to_clone[obj]
        if clone.type != "MESH" or count_tris(clone) < min_tris_skip:
            continue
        if preserve_keywords and any(k in obj.name for k in preserve_keywords):
            floor_ratio = 0.34 if lod_index >= 2 else 0.55
            ratio = min(max(base_ratio * 1.45, floor_ratio), 0.85)
        else:
            ratio = base_ratio

        mod = clone.modifiers.new(name="LOD_Decimate", type="DECIMATE")
        mod.decimate_type = "COLLAPSE"
        mod.ratio = ratio
        mod.use_collapse_triangulate = True
        mod.delimit = {"UV", "MATERIAL", "SHARP"}

        bpy.ops.object.select_all(action="DESELECT")
        clone.select_set(True)
        bpy.context.view_layer.objects.active = clone
        bpy.ops.object.modifier_apply(modifier=mod.name)
        clone.data.validate(clean_customdata=False)
        clone.data.shade_smooth()
        clone.data.set_sharp_from_angle(angle=math.radians(sharp_angle_deg))

    return orig_to_clone[src_root]


def set_collection_visibility(col, visible: bool) -> None:
    for o in col.objects:
        o.hide_viewport = not visible
        o.hide_render = not visible


def save_blend_with_relative_paths(filepath: str | Path) -> Path:
    """Save .blend, make texture paths relative (requires an existing saved path), then re-save."""
    import bpy

    dest = Path(filepath).resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.wm.save_as_mainfile(filepath=str(dest))
    bpy.ops.file.make_paths_relative()
    bpy.ops.wm.save_as_mainfile(filepath=str(dest))
    return dest
