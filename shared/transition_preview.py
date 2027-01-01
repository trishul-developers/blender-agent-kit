"""Synchronized generated-vs-naive preview rendering and worst-frame contact sheet."""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

from shared.motion_clock import scene_fps, set_frame


def _look_at(obj, location, target) -> None:
    from mathutils import Vector

    obj.location = Vector(location)
    direction = Vector(target) - Vector(location)
    obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()


def _configure_engine(scene, samples: int) -> str:
    import bpy

    # On headless Linux, EEVEE/Workbench can abort the process on the first
    # render (not at engine selection) if EGL is unavailable.
    if sys.platform.startswith("linux") and bpy.app.background:
        scene.render.engine = "CYCLES"
        scene.cycles.device = "CPU"
        scene.cycles.samples = max(1, int(samples))
        return scene.render.engine
    for engine in ("BLENDER_EEVEE", "BLENDER_WORKBENCH", "CYCLES"):
        try:
            scene.render.engine = engine
        except Exception:
            continue
        try:
            if engine == "BLENDER_EEVEE":
                eevee = getattr(scene, "eevee", None)
                if eevee is not None and hasattr(eevee, "taa_render_samples"):
                    eevee.taa_render_samples = max(1, int(samples))
                return engine
            if engine == "BLENDER_WORKBENCH":
                scene.display.shading.light = "STUDIO"
                scene.display.shading.color_type = "MATERIAL"
                return engine
            scene.cycles.samples = max(1, int(samples))
            scene.cycles.device = "CPU"
            return engine
        except Exception:
            continue
    return scene.render.engine


def _material(name, color, roughness=0.6):
    import bpy

    mat = bpy.data.materials.get(name)
    if mat is not None:
        return mat
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF") if mat.node_tree else None
    if bsdf is not None:
        bsdf.inputs["Base Color"].default_value = (*color, 1.0)
        if "Roughness" in bsdf.inputs:
            bsdf.inputs["Roughness"].default_value = roughness
    mat.diffuse_color = (*color, 1.0)
    return mat


def _setup_studio(spec: dict, ground_z: float = 0.0) -> dict:
    import bpy

    scene = bpy.context.scene
    preview = spec.get("preview", {})
    camera = bpy.data.objects.get("BAK_TransitionPreviewCamera")
    if camera is None:
        cam_data = bpy.data.cameras.new("BAK_TransitionPreviewCamera")
        camera = bpy.data.objects.new("BAK_TransitionPreviewCamera", cam_data)
        scene.collection.objects.link(camera)
    camera.data.type = "ORTHO"
    camera.data.ortho_scale = float(preview.get("ortho_scale_m", 3.2))
    _look_at(camera, preview.get("camera_location_m", [4.2, -4.8, 2.4]),
             preview.get("camera_target_m", [0.25, 0.0, 0.85]))
    scene.camera = camera

    sun = bpy.data.objects.get("BAK_TransitionPreviewSun")
    if sun is None:
        light_data = bpy.data.lights.new("BAK_TransitionPreviewSun", type="SUN")
        light_data.energy = 3.0
        sun = bpy.data.objects.new("BAK_TransitionPreviewSun", light_data)
        scene.collection.objects.link(sun)
        sun.rotation_euler = (math.radians(48.0), math.radians(12.0), math.radians(35.0))
    world = scene.world
    if world is None:
        world = bpy.data.worlds.new("BAK_TransitionPreviewWorld")
        scene.world = world
    try:
        world.use_nodes = True
        bg = world.node_tree.nodes.get("Background")
        if bg is not None:
            bg.inputs[0].default_value = (0.06, 0.07, 0.09, 1.0)
            bg.inputs[1].default_value = 1.0
    except Exception:
        pass

    if bpy.data.objects.get("BAK_TransitionPreviewGround") is None:
        # Checker ground gives a fixed visual reference for planted-foot drift.
        cells = 16
        size = 8.0
        step = size / cells
        target = preview.get("camera_target_m", [0.25, 0.0, 0.85])
        center_x, center_y = float(target[0]), float(target[1])
        verts, faces, mat_indices = [], [], []
        base_z = float(ground_z) - 0.003
        for ix in range(cells):
            for iy in range(cells):
                x0 = center_x - size / 2 + ix * step
                y0 = center_y - size / 2 + iy * step
                start = len(verts)
                verts.extend([
                    (x0, y0, base_z), (x0 + step, y0, base_z),
                    (x0 + step, y0 + step, base_z), (x0, y0 + step, base_z),
                ])
                faces.append([start, start + 1, start + 2, start + 3])
                mat_indices.append((ix + iy) % 2)
        mesh = bpy.data.meshes.new("BAK_TransitionPreviewGroundMesh")
        mesh.from_pydata(verts, [], faces)
        mesh.materials.append(_material("BAK_PreviewGroundLight", (0.42, 0.44, 0.47), 0.8))
        mesh.materials.append(_material("BAK_PreviewGroundDark", (0.20, 0.22, 0.26), 0.8))
        for poly, index in zip(mesh.polygons, mat_indices):
            poly.material_index = index
        ground = bpy.data.objects.new("BAK_TransitionPreviewGround", mesh)
        scene.collection.objects.link(ground)

    return {
        "camera": camera.name,
        "camera_type": "ORTHO",
        "ortho_scale_m": float(camera.data.ortho_scale),
        "camera_location_m": list(preview.get("camera_location_m", [4.2, -4.8, 2.4])),
        "camera_target_m": list(preview.get("camera_target_m", [0.25, 0.0, 0.85])),
    }


def _render_frame(scene, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    scene.render.filepath = str(path)
    bpy_render = __import__("bpy").ops.render
    bpy_render.render(write_still=True)


def _signal(world):
    w = (world - 0.20) / 0.60
    if w <= 0.0:
        return 0.0
    if w >= 1.0:
        return 1.0
    return w * w * (3.0 - 2.0 * w)


def build_contact_sheet(sheet_path: Path, columns: list[Path], *, rows: list[list[Path]],
                        layout: dict) -> dict:
    import bpy

    images = [[bpy.data.images.load(str(p), check_existing=False) for p in row] for row in rows]
    try:
        tile_w, tile_h = images[0][0].size
        n_cols = len(rows[0])
        n_rows = len(rows)
        sheet_w, sheet_h = tile_w * n_cols, tile_h * n_rows
        try:
            import numpy as np

            sheet = np.zeros((sheet_h, sheet_w, 4), dtype=np.float32)
            sheet[..., 3] = 1.0
            for r, row in enumerate(rows):
                dest_row = n_rows - 1 - r  # row 0 is the top visual row
                for c, img in enumerate(images[r]):
                    arr = np.empty(tile_w * tile_h * 4, dtype=np.float32)
                    img.pixels.foreach_get(arr)
                    arr = arr.reshape(tile_h, tile_w, 4)
                    y0 = dest_row * tile_h
                    sheet[y0:y0 + tile_h, c * tile_w:(c + 1) * tile_w, :] = arr
            flattened = sheet.reshape(-1)
            out_img = bpy.data.images.new("BAK_TransitionWorstSheet", width=sheet_w, height=sheet_h, alpha=True)
            out_img.pixels.foreach_set(flattened)
        except Exception:
            from array import array

            sheet_pixels = array("f", [0.0]) * (sheet_w * sheet_h * 4)
            for i in range(3, len(sheet_pixels), 4):
                sheet_pixels[i] = 1.0
            for r, row in enumerate(images):
                dest_row = n_rows - 1 - r
                for c, img in enumerate(row):
                    src = array("f", [0.0]) * (tile_w * tile_h * 4)
                    img.pixels.foreach_get(src)
                    for y in range(tile_h):
                        src_off = y * tile_w * 4
                        dst_off = ((dest_row * tile_h + y) * sheet_w + c * tile_w) * 4
                        sheet_pixels[dst_off:dst_off + tile_w * 4] = src[src_off:src_off + tile_w * 4]
            out_img = bpy.data.images.new("BAK_TransitionWorstSheet", width=sheet_w, height=sheet_h, alpha=True)
            out_img.pixels.foreach_set(sheet_pixels)
        sheet_path.parent.mkdir(parents=True, exist_ok=True)
        out_img.filepath_raw = str(sheet_path)
        out_img.file_format = "PNG"
        out_img.save()
        bpy.data.images.remove(out_img)
    finally:
        for row in images:
            for img in row:
                bpy.data.images.remove(img)
    return {"path": str(sheet_path), "width": int(sheet_w), "height": int(sheet_h),
            "rows": n_rows, "columns": n_cols, **layout}


def render_previews(
    out_dir: str | Path,
    rig,
    spec: dict,
    *,
    timeline: list[dict],
    generated_action,
    generated_slot,
    naive_action,
    naive_slot,
    outgoing_action,
    outgoing_slot,
    incoming_action,
    incoming_slot,
    alignment: dict,
    worst_index: int | None = None,
    ground_z: float = 0.0,
) -> dict:
    """Render identical-camera numbered sequences for generated and naive blends."""
    import bpy

    from shared.transition_blender import (
        alignment_matrix,
        bind_action,
        restore_animation,
        restore_pose,
        snapshot_animation,
        snapshot_pose,
    )

    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    generated_dir = out_path / "generated"
    naive_dir = out_path / "naive"
    generated_dir.mkdir(parents=True, exist_ok=True)
    naive_dir.mkdir(parents=True, exist_ok=True)

    scene = bpy.context.scene
    preview_cfg = spec.get("preview", {})
    scene.render.resolution_x = int(preview_cfg.get("width", 480))
    scene.render.resolution_y = int(preview_cfg.get("height", 360))
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    scene.render.film_transparent = False
    engine = _configure_engine(scene, int(preview_cfg.get("samples", 8)))
    studio = _setup_studio(spec, ground_z=ground_z)

    anim_snap = snapshot_animation(rig)
    pose_snap = snapshot_pose(rig)
    initial_frame, initial_subframe = scene.frame_current, scene.frame_subframe
    base_matrix = rig.matrix_world.copy()
    pad = alignment_matrix(alignment)
    timeline = list(timeline)
    records = []
    try:
        for variant, action_pair, out_dir_variant in (
            ("generated", (generated_action, generated_slot), generated_dir),
            ("naive", (naive_action, naive_slot), naive_dir),
        ):
            for index, row in enumerate(timeline):
                phase = row["phase"]
                restore_pose(rig, pose_snap)
                rig.matrix_world = base_matrix
                if phase == "outgoing":
                    bind_action(rig, outgoing_action, outgoing_slot, use_nla=False)
                    set_frame(scene, float(row["native_frame"]))
                elif phase == "incoming":
                    bind_action(rig, incoming_action, incoming_slot, use_nla=False)
                    rig.matrix_world = pad @ base_matrix
                    set_frame(scene, float(row["native_frame"]))
                else:
                    bind_action(rig, action_pair[0], action_pair[1], use_nla=False)
                    set_frame(scene, float(row["native_frame"]))
                bpy.context.view_layer.update()
                _render_frame(scene, out_dir_variant / f"frame_{index:04d}.png")
                if variant == "generated":
                    records.append({
                        "index": index,
                        "filename": f"frame_{index:04d}.png",
                        "phase": phase,
                        "native_frame": round(float(row["native_frame"]), 6),
                        "time_s": round(float(row["time_s"]), 6),
                        "timeline_frame": round(float(row.get("timeline_frame", row["time_s"] * scene_fps(scene))), 6),
                    })
    finally:
        rig.matrix_world = base_matrix
        restore_animation(rig, anim_snap)
        scene.frame_set(initial_frame, subframe=initial_subframe)
        restore_pose(rig, pose_snap)

    # Restore the rig transform for contact sheet metadata usage.
    rig.matrix_world = base_matrix
    fps_value = scene_fps(scene)
    metadata = {
        "engine": engine,
        "camera": studio,
        "width": int(preview_cfg.get("width", 480)),
        "height": int(preview_cfg.get("height", 360)),
        "samples": int(preview_cfg.get("samples", 8)),
        "fps": round(fps_value, 9),
        "fps_base": round(float(scene.render.fps % scene.render.fps_base or scene.render.fps_base), 9),
        "fps_effective": round(fps_value, 9),
        "frame_step": 1.0,
        "frame_count": len(timeline),
        "sequences": {
            "generated": str(generated_dir),
            "naive": str(naive_dir),
        },
        "frames": records,
        "sheet": None,
    }
    metadata["fps_base"] = round(float(scene.render.fps_base), 9)
    metadata["fps_int"] = int(scene.render.fps)

    sheet_info = None
    if timeline:
        if worst_index is None:
            worst_index = len(timeline) // 2
        worst_index = max(0, min(len(timeline) - 1, int(worst_index)))
        radius = int(preview_cfg.get("sheet_radius_frames", 2))
        indices = [i for i in range(worst_index - radius, worst_index + radius + 1) if 0 <= i < len(timeline)]
        rows = [
            [generated_dir / f"frame_{i:04d}.png" for i in indices],
            [naive_dir / f"frame_{i:04d}.png" for i in indices],
        ]
        sheet_path = out_path / "worst_sheet.png"
        layout = {
            "worst_index": worst_index,
            "worst_phase": timeline[worst_index]["phase"],
            "indices": indices,
            "time_s": [records[i]["time_s"] for i in indices],
            "rows": ["generated", "naive"],
            "note": "Image QA is not proof of motion quality; compare with numeric report.",
        }
        sheet_info = build_contact_sheet(sheet_path, [], rows=rows, layout=layout)
        metadata["sheet"] = sheet_info

    (out_path / "preview.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    metadata["metadata_path"] = str(out_path / "preview.json")
    return metadata
