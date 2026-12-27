"""Tier 2 headless Blender tests for CAD primitives, PBR baking, LODs, equipment QA, and review views."""
from __future__ import annotations

import json
import math
import tempfile
from pathlib import Path

from shared.cad_primitives import (
    CoordFrame,
    add_box_mm,
    add_knurled_cylinder_fwd,
    add_picatinny_rail,
    add_rounded_rod_path,
    add_stepped_cylinder_fwd,
    add_stepped_tube_fwd,
    add_strap_catmull,
    create_socket,
    finalize_mesh_object,
    uv_unwrap_and_pack,
)
from shared.lod_builder import build_lod_hierarchy, set_collection_visibility
from shared.pbr_bake import (
    bake_atlas_and_assign,
    create_coated_lens_material,
    create_material_presets,
)
from shared.qa_checks import run as run_qa
from shared.review_shots import _configure_view, _ensure_camera, _review_light_scale, run as run_review
from shared.scene_inspector import inspect_scene


def _make_uv_cube(name: str, location=(0.0, 0.0, 0.0), size: float = 0.2):
    import bpy

    bpy.ops.mesh.primitive_cube_add(size=size, location=location)
    obj = bpy.context.object
    obj.name = name
    bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)
    if not obj.data.uv_layers:
        obj.data.uv_layers.new(name="UVMap")
    return obj


def _make_empty(name: str, parent=None, location=(0.0, 0.0, 0.0)):
    import bpy

    obj = bpy.data.objects.new(name, None)
    bpy.context.scene.collection.objects.link(obj)
    obj.parent = parent
    obj.location = location
    return obj


def run() -> dict:
    import bmesh
    import bpy

    passed = 0
    frame = CoordFrame()

    # 1. CAD primitives produce watertight (0 non-manifold) UV-unwrapped equipment meshes.
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bm = bmesh.new()
    add_stepped_tube_fwd(
        bm,
        [(0.0, 18.0, 14.0), (40.0, 18.0, 14.0), (55.0, 21.0, 16.0), (95.0, 21.0, 16.0)],
        r_c=0.0,
        u_c=0.0,
        segs=24,
        frame=frame,
    )
    add_stepped_cylinder_fwd(bm, [(100.0, 6.0), (120.0, 8.0)], r_c=0.0, u_c=0.0, segs=20, frame=frame)
    add_knurled_cylinder_fwd(bm, 15.0, 32.0, 0.0, 0.0, 18.8, flute_count=20, flute_depth=0.6, rad_inner=15.0, frame=frame)
    add_picatinny_rail(bm, 10.0, 80.0, orientation="top", r_center=0.0, u_base=21.0, frame=frame)
    add_rounded_rod_path(bm, [(0.0, -30.0, 0.0), (30.0, -30.0, 10.0), (60.0, -20.0, 10.0)], 2.0, frame=frame)
    add_strap_catmull(
        bm,
        [(0.0, 25.0, 0.0, 0.0), (40.0, 35.0, -10.0, 0.2), (80.0, 25.0, 0.0, 0.0)],
        width_mm=12.0,
        thick_mm=1.5,
        frame=frame,
    )
    tube_obj = finalize_mesh_object("OpticTube_LOD0", bm, collection=bpy.context.scene.collection)
    uv_unwrap_and_pack([tube_obj])

    # Verify beveled boxes preserve mat_idx across ALL faces (bevel strips + replaced inset faces!)
    bm_bev = bmesh.new()
    add_box_mm(bm_bev, -10.0, 10.0, -10.0, 10.0, -10.0, 10.0, bevel_mm=1.5, segs=2, mat_idx=2, frame=frame)
    assert len(bm_bev.faces) > 6 and all(f.material_index == 2 for f in bm_bev.faces), "bevel dropped mat_idx!"
    bm_bev.free()

    inv = inspect_scene(lod_pattern="{name}_LOD{index}")
    tube_entry = next(o for o in inv["objects"] if o["name"] == "OpticTube_LOD0")
    assert tube_entry["non_manifold_edges"] == 0, tube_entry
    assert len(tube_entry["uv_layers"]) >= 1, tube_entry
    passed += 1

    # 2. LOD builder + hidden-LOD bounds parity via scene_inspector & qa_checks.
    bpy.ops.wm.read_factory_settings(use_empty=True)
    col0 = bpy.data.collections.new("Equip_LOD0")
    col1 = bpy.data.collections.new("Equip_LOD1")
    col2 = bpy.data.collections.new("Equip_LOD2")
    for c in (col0, col1, col2):
        bpy.context.scene.collection.children.link(c)

    root0 = bpy.data.objects.new("Binocular_Root", None)
    col0.objects.link(root0)
    root0.location = (0.0, -0.25, 0.12)

    bm_body = bmesh.new()
    add_stepped_tube_fwd(
        bm_body,
        [(0.0, 22.0, 15.0), (40.0, 23.0, 15.0), (80.0, 25.0, 17.0), (140.0, 26.0, 18.0)],
        r_c=0.0,
        u_c=0.0,
        segs=36,
        frame=frame,
    )
    add_knurled_cylinder_fwd(bm_body, 20.0, 65.0, 0.0, 0.0, 24.0, flute_count=28, flute_depth=0.7, frame=frame)
    body0 = finalize_mesh_object("Bino_Housing_LOD0", bm_body, parent=root0, collection=col0)

    bm_lens = bmesh.new()
    add_stepped_tube_fwd(
        bm_lens,
        [(138.0, 27.0, 19.0), (150.0, 27.0, 19.0)],
        r_c=0.0,
        u_c=0.0,
        segs=24,
        frame=frame,
    )
    lens0 = finalize_mesh_object("Bino_LensRing_LOD0", bm_lens, parent=root0, collection=col0)
    uv_unwrap_and_pack([body0, lens0])
    create_socket("Socket_Eye", 0.0, 0.0, 0.0, parent=root0, collection=col0, frame=frame)

    build_lod_hierarchy(root0, 1, 0.42, col1, preserve_keywords=("Lens",))
    build_lod_hierarchy(root0, 2, 0.22, col2, preserve_keywords=("Lens",))
    set_collection_visibility(col1, False)
    set_collection_visibility(col2, False)
    col1.hide_viewport = True
    col1.hide_render = True
    col2.hide_viewport = True
    col2.hide_render = True

    inv = inspect_scene(lod_pattern="{name}_LOD{index}")
    assert col1.hide_viewport is True and col2.hide_viewport is True
    assert inv["lods"]["0"]["tri_count"] > inv["lods"]["1"]["tri_count"] > inv["lods"]["2"]["tri_count"]
    by_name = {o["name"]: o for o in inv["objects"]}
    assert by_name["Bino_LensRing_LOD1"]["tri_count"] >= by_name["Bino_LensRing_LOD0"]["tri_count"] * 0.55
    b0 = inv["lods"]["0"]["bounds"]["size"]
    b1 = inv["lods"]["1"]["bounds"]["size"]
    b2 = inv["lods"]["2"]["bounds"]["size"]
    assert max(abs(b1[i] - b0[i]) for i in range(3)) < 0.004, (b0, b1)
    assert max(abs(b2[i] - b0[i]) for i in range(3)) < 0.004, (b0, b2)

    qa_res = run_qa(
        target="unity",
        asset_class="optical_equipment",
        project_profile="tactical-equipment",
    )
    assert qa_res["passed"], qa_res["errors"]
    assert qa_res["evidence"]["lod_bounds"], qa_res["evidence"]
    passed += 1

    # 3. Declarative equipment QA checks: collinearity, optical_bore, articulation, lod_bounds_drift.
    bpy.ops.wm.read_factory_settings(use_empty=True)
    root = _make_empty("Weapon_Root")
    bm = bmesh.new()
    add_stepped_tube_fwd(
        bm,
        [(-40.0, 18.0, 14.0), (40.0, 18.0, 14.0)],
        r_c=0.0,
        u_c=0.0,
        segs=24,
        frame=frame,
    )
    presets = create_material_presets("Test_")
    m_body = presets["anodized_black"]
    m_lens = create_coated_lens_material("OpticGlass")
    optic = finalize_mesh_object(
        "Optic_LOD0", bm, parent=root, materials=[m_body, m_lens], collection=bpy.context.scene.collection
    )
    uv_unwrap_and_pack([optic])

    _make_empty("Socket_Rear", parent=root, location=(0.0, 0.1, 0.0))
    _make_empty("Socket_Eye", parent=root, location=(0.0, 0.0, 0.0))
    s3 = _make_empty("Socket_Front", parent=root, location=(0.0, -0.2, 0.0))

    hinge = _make_empty("Pivot_Hinge", parent=root, location=(0.02, 0.05, 0.0))
    arm = _make_uv_cube("Arm_LOD0", location=(0.0, 0.10, 0.0), size=0.04)
    arm.parent = hinge

    with tempfile.TemporaryDirectory(prefix="bak_equip_qa_") as tmp:
        prof = Path(tmp) / "equip_qa_profile.json"
        base_rules = {
            "reject_boundary_edges": False,
            "require_non_overlapping_uv1": False,
            "pivot_rule": "none",
            "max_lod_bounds_drift_m": 0.005,
            "collinearity_checks": [{
                "id": "sight_line",
                "sockets": ["Socket_Rear", "Socket_Eye", "Socket_Front"],
                "axes": ["X", "Z"],
                "tolerance_m": 0.0005,
            }],
            "optical_bore_checks": [{
                "id": "main_bore",
                "mesh": "Optic_LOD0",
                "eye_socket": "Socket_Eye",
                "axis": "Y",
                "tube_half_length_m": 0.035,
                "aperture_radius_m": 0.011,
                "ignore_materials": ["OpticGlass"],
            }],
            "articulation_checks": [{
                "id": "fold_left",
                "pivot": "Pivot_Hinge",
                "delta_rotation_deg": [0.0, 0.0, 90.0],
                "clearance_object": "Arm_LOD0",
                "clearance_axis": "X",
                "min_coord_m": -0.15,
            }],
        }
        prof.write_text(json.dumps({
            "name": "equip-qa-test",
            "version": "0.1.0",
            "target_overrides": {
                "unity": {
                    "qa": {
                        "common": {"require_monotonic_lod_tris": False},
                        "asset_classes": {"equip_test": base_rules},
                    }
                }
            },
        }), encoding="utf-8")

        ok_res = run_qa(target="unity", asset_class="equip_test", project_profile=str(prof))
        assert ok_res["passed"], ok_res["errors"]
        assert abs(hinge.rotation_euler.z) < 1e-6, "Articulation check must restore pivot rotation"
        assert ok_res["evidence"]["alignment"][0]["passed"]
        assert ok_res["evidence"]["optical_bores"][0]["passed"]
        assert ok_res["evidence"]["articulation"][0]["passed"]

        # Inject failures: misalign socket, obstruct optical bore, drift LOD1.
        s3.location.x = 0.004
        bm_bad = bmesh.new()
        bm_bad.from_mesh(optic.data)
        add_box_mm(bm_bad, -5.0, 5.0, -4.0, 4.0, -4.0, 4.0, frame=frame)
        bm_bad.to_mesh(optic.data)
        bm_bad.free()
        oversized_lod1 = _make_uv_cube("Optic_LOD1", location=(0.0, 0.0, 0.0), size=0.50)
        oversized_lod1.parent = root

        bad_res = run_qa(target="unity", asset_class="equip_test", project_profile=str(prof))
        codes = {e["code"] for e in bad_res["errors"]}
        assert "collinearity_error" in codes, bad_res["errors"]
        assert "optical_bore_obstruction" in codes, bad_res["errors"]
        assert "lod_bounds_drift" in codes, bad_res["errors"]
        assert abs(hinge.rotation_euler.z) < 1e-6

        # Mark intruding box faces as ignored glass material -> bore check passes again.
        for poly in optic.data.polygons:
            if abs(poly.center.x) < 0.008 and abs(poly.center.z) < 0.008:
                poly.material_index = 1
        s3.location.x = 0.0
        bpy.data.objects.remove(oversized_lod1, do_unlink=True)
        glass_res = run_qa(target="unity", asset_class="equip_test", project_profile=str(prof))
        assert glass_res["passed"], glass_res["errors"]
    passed += 1

    # 4. PBR bake preserves secondary material slot indices and outputs exact atlas + raw maps.
    bpy.ops.wm.read_factory_settings(use_empty=True)
    presets = create_material_presets("BakeSrc_")
    lens_mat = create_coated_lens_material("FrontLens")
    bm = bmesh.new()
    add_box_mm(bm, -20.0, 20.0, -20.0, 20.0, -20.0, 20.0, mat_idx=0, frame=frame)
    add_box_mm(bm, 25.0, 35.0, -10.0, 10.0, -10.0, 10.0, mat_idx=1, frame=frame)
    bake_obj = finalize_mesh_object(
        "BakePart_LOD0",
        bm,
        materials=[presets["rubber_olive_armor"], lens_mat],
        collection=bpy.context.scene.collection,
    )
    uv_unwrap_and_pack([bake_obj])
    orig_lens_polys = sum(1 for p in bake_obj.data.polygons if p.material_index == 1)
    assert orig_lens_polys > 0

    with tempfile.TemporaryDirectory(prefix="bak_pbr_bake_") as tmp:
        tex_dir = Path(tmp) / "Textures"
        raw_dir = Path(tmp) / "Raw"
        out = bake_atlas_and_assign(
            atlas_name="TestEquip",
            objs=[bake_obj],
            size=64,
            tex_dir=tex_dir,
            skip_mat_names={"FrontLens"},
            write_canonical_raw_dir=raw_dir,
            device="cpu",
        )
        assert Path(out["base_color"]).is_file()
        assert Path(out["normal"]).is_file()
        assert Path(out["orm"]).is_file()
        assert Path(out["urp_mask"]).is_file()
        assert (raw_dir / "base_color.png").is_file()
        assert (raw_dir / "normal.png").is_file()
        assert (raw_dir / "roughness.png").is_file()
        assert (raw_dir / "metallic.png").is_file()
        assert (raw_dir / "ao.png").is_file()
        assert bake_obj.data.materials[0].name == "Mat_TestEquip"
        assert len(bake_obj.data.materials) == 2
        assert bake_obj.data.materials[1].name == "FrontLens"
        kept_lens_polys = sum(1 for p in bake_obj.data.polygons if p.material_index == 1)
        assert kept_lens_polys == orig_lens_polys, (orig_lens_polys, kept_lens_polys)

        # Verify ShaderNodeMix RGBA wiring baked dark olive armor (not unlinked 0.5 mid-gray!).
        import numpy as np
        img_bc = bpy.data.images.load(out["base_color"])
        pix = np.empty(img_bc.size[0] * img_bc.size[1] * 4, dtype=np.float32)
        img_bc.pixels.foreach_get(pix)
        rgb = pix.reshape((-1, 4))[:, :3]
        lit = rgb[rgb.max(axis=1) > 0.02]
        assert len(lit) > 10
        mean_rgb = lit.mean(axis=0)
        assert mean_rgb[1] > mean_rgb[2], f"Expected olive green > blue, got {mean_rgb}"
        assert mean_rgb[0] < 0.35, f"Expected dark olive armor (not unlinked 0.5 gray), got {mean_rgb}"
        bpy.data.images.remove(img_bc)
    passed += 1

    # 5. Review shots: small-prop lighting scale, non-degenerate top/bottom/left/right views, eye_views.
    bpy.ops.wm.read_factory_settings(use_empty=True)
    assert abs(_review_light_scale(0.10, reference_radius=1.0, min_radius=0.05) - 0.01) < 1e-9
    cam = _ensure_camera(bpy.context.scene)
    for view_name in ("hero", "front", "rear", "side", "left", "right", "top", "bottom"):
        _configure_view(cam, view_name, [0.0, 0.0, 0.0], 0.15, {"hero_min_distance_m": 0.2})
        assert all(math.isfinite(v) for v in cam.rotation_euler), (view_name, cam.rotation_euler)

    col0 = bpy.data.collections.new("Rev_LOD0")
    col1 = bpy.data.collections.new("Rev_LOD1")
    bpy.context.scene.collection.children.link(col0)
    bpy.context.scene.collection.children.link(col1)
    m0 = _make_uv_cube("MiniOptic_LOD0", location=(0.0, 0.0, 0.0), size=0.12)
    bpy.context.scene.collection.objects.unlink(m0)
    col0.objects.link(m0)
    m1 = _make_uv_cube("MiniOptic_LOD1", location=(0.0, 0.0, 0.0), size=0.12)
    bpy.context.scene.collection.objects.unlink(m1)
    col1.objects.link(m1)
    col1.hide_render = True
    col1.hide_viewport = True
    eye_sock = _make_empty("Socket_Ocular", location=(0.0, 0.08, 0.0))

    with tempfile.TemporaryDirectory(prefix="bak_equip_rev_") as tmp:
        prof = Path(tmp) / "rev_prof.json"
        prof.write_text(json.dumps({
            "name": "eye-rev-test",
            "version": "0.1.0",
            "target_overrides": {"unity": {}},
            "review_presets": {
                "eye_test": {
                    "resolution": [64, 64],
                    "orthographic_views": ["right", "top", "bottom"],
                    "range_shots_m": [1.0],
                    "lods": [0, 1],
                    "min_radius_m": 0.05,
                    "eye_views": [{
                        "id": "ocular",
                        "eye_socket": eye_sock.name,
                        "eye_offset_m": [0.0, 0.15, 0.0],
                        "look_offset_m": [0.0, -0.5, 0.0],
                        "lens_mm": 75.0,
                    }],
                }
            },
        }), encoding="utf-8")
        rev = run_review(
            out_dir=str(Path(tmp) / "out"),
            device="cpu",
            samples=2,
            target="unity",
            project_profile=str(prof),
            preset="eye_test",
        )
        assert rev["status"] == "ok", rev
        assert Path(rev["artifacts"]["right"]).is_file()
        assert Path(rev["artifacts"]["top"]).is_file()
        assert Path(rev["artifacts"]["bottom"]).is_file()
        assert len(rev["artifacts"]["ranges"]) == 2
        assert Path(rev["artifacts"]["eye_views"][0]["path"]).is_file()
        assert col1.hide_render is True and col1.hide_viewport is True
    passed += 1

    return {"status": "ok", "tests_passed": passed}
