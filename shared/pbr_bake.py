"""Reusable Cycles GPU PBR material authoring & noiseless canonical channel baker.

Built-in Blender 5.2+ safeguards:
  1. Never double-gamma-encodes BaseColor: Cycles EMIT linear floats stay scene-linear
     when saved to an sRGB PNG (Blender's PNG writer applies IEC 61966-2-1 once) OR written
     via shared.channel_pack.encode_png for exact unpremultiplied 8/16-bit raw outputs.
  2. Preserves polygon material_index across mesh.materials.clear() so non-atlas optical,
     translucent, or emissive materials survive atlas assignment intact.
  3. Routes Metallic/Roughness/BaseColor through temporary Emission shaders during baking so
     metallic surfaces never bake black under Cycles DIFFUSE.
  4. Wires official 'glTF Material Output' Occlusion socket so glTF/GLB preserves baked AO.
"""
from __future__ import annotations

import os
from pathlib import Path

import numpy as np

from shared.channel_pack import encode_png


def new_pbr_material(name: str):
    import bpy

    if name in bpy.data.materials:
        bpy.data.materials.remove(bpy.data.materials[name])
    mat = bpy.data.materials.new(name=name)
    if mat.node_tree is None:
        mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    out.location = (600, 0)
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (250, 0)
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
    return mat, nt, bsdf, out


def _set_mix_rgba(node, factor: float | None = None, a_rgba=None, b_rgba=None) -> None:
    """Safely configure Blender 5.x ShaderNodeMix in RGBA mode using explicit socket indices.

    ShaderNodeMix exposes multiple identically named 'A'/'B'/'Result' sockets (FLOAT=2/3/0,
    VECTOR=4/5/1, RGBA=6/7/2, ROTATION=8/9/3); looking up by string name returns FLOAT!
    """
    node.data_type = "RGBA"
    if factor is not None:
        node.inputs[0].default_value = factor
    if a_rgba is not None:
        node.inputs[6].default_value = a_rgba
    if b_rgba is not None:
        node.inputs[7].default_value = b_rgba


def build_procedural_source_mat(
    name: str,
    base_rgb: tuple[float, float, float],
    edge_rgb: tuple[float, float, float],
    metallic: float,
    rough_lo: float,
    rough_hi: float,
    noise_scale: float = 280.0,
    noise_detail: float = 8.0,
    bump_strength: float = 0.12,
    bump_dist: float = 0.0005,
    bevel_rad: float = 0.0007,
    aniso_stretch: tuple[float, float, float] = (1.0, 1.0, 1.0),
    pattern: str = "noise",  # 'noise', 'stipple', 'pebble_rubber', 'weave', 'brushed'
    ao_dark: float = 0.74,
    edge_wear_amt: float = 0.35,
):
    """Create a 3D procedural Cycles source material exposing canonical bake tap nodes."""
    mat, nt, bsdf, _ = new_pbr_material(name)
    tc = nt.nodes.new("ShaderNodeTexCoord")
    mp = nt.nodes.new("ShaderNodeMapping")
    mp.inputs["Scale"].default_value = aniso_stretch
    nt.links.new(tc.outputs["Object"], mp.inputs["Vector"])

    if pattern in ("stipple", "pebble_rubber"):
        vor = nt.nodes.new("ShaderNodeTexVoronoi")
        vor.feature = "F1"
        vor.inputs["Scale"].default_value = noise_scale
        vor.inputs["Randomness"].default_value = 0.76 if pattern == "stipple" else 0.85
        nt.links.new(mp.outputs["Vector"], vor.inputs["Vector"])
        micro_out = vor.outputs["Distance"]
    elif pattern == "weave":
        w1 = nt.nodes.new("ShaderNodeTexWave")
        w1.wave_type = "BANDS"
        w1.bands_direction = "DIAGONAL"
        w1.inputs["Scale"].default_value = noise_scale
        w1.inputs["Distortion"].default_value = 0.6
        w1.inputs["Detail"].default_value = 2.0
        nt.links.new(mp.outputs["Vector"], w1.inputs["Vector"])
        w2 = nt.nodes.new("ShaderNodeTexWave")
        w2.wave_type = "BANDS"
        w2.bands_direction = "X"
        w2.inputs["Scale"].default_value = noise_scale * 1.4
        w2.inputs["Distortion"].default_value = 0.3
        nt.links.new(mp.outputs["Vector"], w2.inputs["Vector"])
        mix_w = nt.nodes.new("ShaderNodeMix")
        mix_w.data_type = "FLOAT"
        mix_w.inputs[0].default_value = 0.45
        nt.links.new(w1.outputs["Fac"], mix_w.inputs[2])
        nt.links.new(w2.outputs["Fac"], mix_w.inputs[3])
        micro_out = mix_w.outputs[0]
    else:
        nf = nt.nodes.new("ShaderNodeTexNoise")
        nf.inputs["Scale"].default_value = noise_scale
        nf.inputs["Detail"].default_value = noise_detail
        nf.inputs["Roughness"].default_value = 0.65
        nt.links.new(mp.outputs["Vector"], nf.inputs["Vector"])
        micro_out = nf.outputs["Fac"]

    n_macro = nt.nodes.new("ShaderNodeTexNoise")
    n_macro.inputs["Scale"].default_value = 16.0
    n_macro.inputs["Detail"].default_value = 5.0
    n_macro.inputs["Roughness"].default_value = 0.55
    nt.links.new(tc.outputs["Object"], n_macro.inputs["Vector"])

    geom = nt.nodes.new("ShaderNodeNewGeometry")
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].position = 0.515
    ramp.color_ramp.elements[0].color = (0.0, 0.0, 0.0, 1.0)
    ramp.color_ramp.elements[1].position = 0.585
    ramp.color_ramp.elements[1].color = (1.0, 1.0, 1.0, 1.0)
    nt.links.new(geom.outputs["Pointiness"], ramp.inputs["Fac"])

    m_wear = nt.nodes.new("ShaderNodeMath")
    m_wear.operation = "MULTIPLY"
    m_wear.use_clamp = True
    nt.links.new(ramp.outputs["Color"], m_wear.inputs[0])
    m_wear.inputs[1].default_value = edge_wear_amt

    col_var = nt.nodes.new("ShaderNodeMix")
    _set_mix_rgba(
        col_var,
        a_rgba=(*base_rgb, 1.0),
        b_rgba=(
            min(1.0, base_rgb[0] * 1.18 + 0.005),
            min(1.0, base_rgb[1] * 1.18 + 0.005),
            min(1.0, base_rgb[2] * 1.18 + 0.005),
            1.0,
        ),
    )
    nt.links.new(n_macro.outputs["Fac"], col_var.inputs[0])

    col_edge = nt.nodes.new("ShaderNodeMix")
    _set_mix_rgba(col_edge, b_rgba=(*edge_rgb, 1.0))
    nt.links.new(m_wear.outputs["Value"], col_edge.inputs[0])
    nt.links.new(col_var.outputs[2], col_edge.inputs[6])

    ao = nt.nodes.new("ShaderNodeAmbientOcclusion")
    ao.samples = 8
    ao.inputs["Distance"].default_value = 0.032
    ao.only_local = True

    ao_mix = nt.nodes.new("ShaderNodeMix")
    ao_mix.name = "BAKE_ALBEDO_OUT"
    _set_mix_rgba(ao_mix, factor=1.0 - ao_dark)
    ao_mix.blend_type = "MULTIPLY"
    nt.links.new(col_edge.outputs[2], ao_mix.inputs[6])
    nt.links.new(ao.outputs["Color"], ao_mix.inputs[7])
    nt.links.new(ao_mix.outputs[2], bsdf.inputs["Base Color"])

    map_r = nt.nodes.new("ShaderNodeMapRange")
    map_r.inputs["From Min"].default_value = 0.25
    map_r.inputs["From Max"].default_value = 0.78
    map_r.inputs["To Min"].default_value = rough_lo
    map_r.inputs["To Max"].default_value = rough_hi
    nt.links.new(n_macro.outputs["Fac"], map_r.inputs["Value"])

    r_edge = nt.nodes.new("ShaderNodeMix")
    r_edge.name = "BAKE_ROUGH_OUT"
    r_edge.data_type = "FLOAT"
    r_edge.inputs[3].default_value = max(0.16, rough_lo * 0.65)
    nt.links.new(m_wear.outputs["Value"], r_edge.inputs[0])
    nt.links.new(map_r.outputs["Result"], r_edge.inputs[2])
    nt.links.new(r_edge.outputs[0], bsdf.inputs["Roughness"])

    m_val = nt.nodes.new("ShaderNodeValue")
    m_val.name = "BAKE_METALLIC_VAL"
    m_val.outputs[0].default_value = metallic
    nt.links.new(m_val.outputs[0], bsdf.inputs["Metallic"])

    bevel = nt.nodes.new("ShaderNodeBevel")
    bevel.samples = 4
    bevel.inputs["Radius"].default_value = bevel_rad

    bump = nt.nodes.new("ShaderNodeBump")
    bump.inputs["Strength"].default_value = bump_strength
    bump.inputs["Distance"].default_value = bump_dist
    nt.links.new(micro_out, bump.inputs["Height"])
    nt.links.new(bevel.outputs["Normal"], bump.inputs["Normal"])
    nt.links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])
    return mat


def create_material_presets(prefix: str = "Src_") -> dict:
    """Calibrated scene-linear physically-based material presets for hard-surface & equipment assets."""
    return {
        "steel_parkerized": build_procedural_source_mat(
            f"{prefix}Steel_Parkerized", (0.044, 0.049, 0.058), (0.20, 0.22, 0.25),
            metallic=0.86, rough_lo=0.36, rough_hi=0.52, noise_scale=380.0,
            bump_strength=0.10, bump_dist=0.0004, bevel_rad=0.0007, ao_dark=0.72, edge_wear_amt=0.48,
        ),
        "steel_machined": build_procedural_source_mat(
            f"{prefix}Steel_Machined", (0.095, 0.104, 0.120), (0.30, 0.32, 0.36),
            metallic=0.92, rough_lo=0.24, rough_hi=0.38, noise_scale=280.0,
            bump_strength=0.07, bump_dist=0.0003, bevel_rad=0.0005, aniso_stretch=(4.5, 1.0, 1.0),
            pattern="brushed", ao_dark=0.76, edge_wear_amt=0.52,
        ),
        "anodized_black": build_procedural_source_mat(
            f"{prefix}Anodized_Black", (0.026, 0.029, 0.035), (0.135, 0.148, 0.170),
            metallic=0.80, rough_lo=0.32, rough_hi=0.44, noise_scale=500.0,
            bump_strength=0.06, bump_dist=0.0003, bevel_rad=0.0006, ao_dark=0.76, edge_wear_amt=0.45,
        ),
        "polymer_black": build_procedural_source_mat(
            f"{prefix}Polymer_Black", (0.0085, 0.0090, 0.0102), (0.032, 0.034, 0.038),
            metallic=0.0, rough_lo=0.58, rough_hi=0.74, noise_scale=460.0,
            bump_strength=0.15, bump_dist=0.00045, bevel_rad=0.0009, ao_dark=0.70, edge_wear_amt=0.36,
        ),
        "polymer_stippled": build_procedural_source_mat(
            f"{prefix}Polymer_Stippled", (0.0062, 0.0066, 0.0074), (0.025, 0.027, 0.030),
            metallic=0.0, rough_lo=0.68, rough_hi=0.84, noise_scale=820.0,
            bump_strength=0.36, bump_dist=0.0008, bevel_rad=0.0006, pattern="stipple",
            ao_dark=0.68, edge_wear_amt=0.26,
        ),
        "rubber_black": build_procedural_source_mat(
            f"{prefix}Rubber_Black", (0.0052, 0.0055, 0.0062), (0.020, 0.021, 0.024),
            metallic=0.0, rough_lo=0.82, rough_hi=0.92, noise_scale=340.0,
            bump_strength=0.18, bump_dist=0.0005, bevel_rad=0.0010, pattern="pebble_rubber",
            ao_dark=0.72, edge_wear_amt=0.18,
        ),
        "rubber_olive_armor": build_procedural_source_mat(
            f"{prefix}Rubber_OliveArmor", (0.036, 0.044, 0.023), (0.072, 0.082, 0.048),
            metallic=0.0, rough_lo=0.72, rough_hi=0.86, noise_scale=420.0,
            bump_strength=0.24, bump_dist=0.0006, bevel_rad=0.0010, pattern="pebble_rubber",
            ao_dark=0.72, edge_wear_amt=0.22,
        ),
        "nylon_olive": build_procedural_source_mat(
            f"{prefix}Nylon_Olive", (0.048, 0.058, 0.030), (0.085, 0.098, 0.056),
            metallic=0.0, rough_lo=0.84, rough_hi=0.94, noise_scale=120.0,
            bump_strength=0.40, bump_dist=0.0010, bevel_rad=0.0005, pattern="weave",
            ao_dark=0.72, edge_wear_amt=0.20,
        ),
        "cordura_khaki": build_procedural_source_mat(
            f"{prefix}Cordura_Khaki", (0.105, 0.094, 0.062), (0.165, 0.148, 0.102),
            metallic=0.0, rough_lo=0.86, rough_hi=0.95, noise_scale=180.0,
            bump_strength=0.35, bump_dist=0.0008, bevel_rad=0.0008, pattern="weave",
            ao_dark=0.72, edge_wear_amt=0.20,
        ),
        "brass": build_procedural_source_mat(
            f"{prefix}Brass", (0.56, 0.40, 0.13), (0.78, 0.62, 0.28),
            metallic=0.92, rough_lo=0.22, rough_hi=0.34, noise_scale=300.0,
            bump_strength=0.04, bump_dist=0.0002, bevel_rad=0.0003, ao_dark=0.84, edge_wear_amt=0.30,
        ),
        "copper": build_procedural_source_mat(
            f"{prefix}Copper", (0.50, 0.21, 0.09), (0.72, 0.36, 0.20),
            metallic=0.90, rough_lo=0.24, rough_hi=0.36, noise_scale=300.0,
            bump_strength=0.04, bump_dist=0.0002, bevel_rad=0.0003, ao_dark=0.84, edge_wear_amt=0.25,
        ),
    }


def create_coated_lens_material(name: str, tint=(0.06, 0.28, 0.24), coat_tint=(0.24, 0.85, 0.68), alpha: float = 0.18):
    """Non-atlas multi-coated anti-reflective optical lens material."""
    mat, _, bsdf, _ = new_pbr_material(name)
    bsdf.inputs["Base Color"].default_value = (*tint, 1.0)
    bsdf.inputs["Metallic"].default_value = 0.06
    bsdf.inputs["Roughness"].default_value = 0.04
    bsdf.inputs["Alpha"].default_value = alpha
    bsdf.inputs["IOR"].default_value = 1.52
    bsdf.inputs["Coat Weight"].default_value = 0.78
    bsdf.inputs["Coat Roughness"].default_value = 0.04
    bsdf.inputs["Coat Tint"].default_value = (*coat_tint, 1.0)
    return mat


def create_smoked_window_material(name: str, tint=(0.16, 0.12, 0.06), alpha: float = 0.34):
    mat, _, bsdf, _ = new_pbr_material(name)
    bsdf.inputs["Base Color"].default_value = (*tint, 1.0)
    bsdf.inputs["Metallic"].default_value = 0.0
    bsdf.inputs["Roughness"].default_value = 0.16
    bsdf.inputs["Alpha"].default_value = alpha
    bsdf.inputs["IOR"].default_value = 1.49
    bsdf.inputs["Coat Weight"].default_value = 0.45
    bsdf.inputs["Coat Roughness"].default_value = 0.10
    return mat


def create_emissive_reticle_material(name: str, color=(1.0, 0.04, 0.02), strength: float = 8.0):
    mat, _, bsdf, _ = new_pbr_material(name)
    bsdf.inputs["Base Color"].default_value = (*color, 1.0)
    bsdf.inputs["Roughness"].default_value = 0.10
    bsdf.inputs["Emission Color"].default_value = (*color, 1.0)
    bsdf.inputs["Emission Strength"].default_value = strength
    return mat


def linear_to_srgb(arr: np.ndarray) -> np.ndarray:
    lin = np.clip(arr, 0.0, 1.0)
    return np.where(lin <= 0.0031308, lin * 12.92, 1.055 * np.power(lin, 1.0 / 2.4) - 0.055)


def _img_to_np(img) -> np.ndarray:
    w, h = img.size[0], img.size[1]
    buf = np.empty(w * h * 4, dtype=np.float32)
    img.pixels.foreach_get(buf)
    # Blender stores bottom-to-top; flip vertically for standard top-down PNG encoding
    return buf.reshape((h, w, 4))[::-1, :, :].copy()


def _ensure_gltf_ao_group():
    import bpy

    gname = "glTF Material Output"
    if gname in bpy.data.node_groups:
        return bpy.data.node_groups[gname]
    ng = bpy.data.node_groups.new(gname, "ShaderNodeTree")
    ng.interface.new_socket(name="Occlusion", in_out="INPUT", socket_type="NodeSocketFloat")
    return ng


def _bake_pass(objs, atlas_name: str, size: int, bake_type: str, colorspace: str,
               emit_source: str | None, skip_mats: set[str], margin: int = 8, samples: int = 12) -> np.ndarray:
    import bpy

    scene = bpy.context.scene
    prev_samples = scene.cycles.samples
    scene.cycles.samples = samples
    scene.render.bake.margin = margin
    scene.render.bake.margin_type = "ADJACENT_FACES"
    scene.render.bake.use_clear = True
    scene.render.bake.use_selected_to_active = False

    img = bpy.data.images.new(
        f"__bake_{atlas_name}_{bake_type}__", width=size, height=size, alpha=False, float_buffer=True
    )
    img.colorspace_settings.name = colorspace

    touched, saved_links = [], {}
    for o in objs:
        for slot in o.material_slots:
            m = slot.material
            if m and m.name not in skip_mats and m not in touched:
                touched.append(m)

    for m in touched:
        nt = m.node_tree
        tn = nt.nodes.new("ShaderNodeTexImage")
        tn.name = "__BAKE_TARGET__"
        tn.image = img
        for n in nt.nodes:
            n.select = False
        tn.select = True
        nt.nodes.active = tn
        if emit_source is not None:
            out = next(n for n in nt.nodes if n.type == "OUTPUT_MATERIAL")
            saved_links[m.name] = out.inputs["Surface"].links[0].from_socket
            em = nt.nodes.new("ShaderNodeEmission")
            em.name = "__BAKE_EMIT__"
            if emit_source == "ALBEDO":
                src = nt.nodes.get("BAKE_ALBEDO_OUT")
                nt.links.new(src.outputs[2], em.inputs["Color"])
            elif emit_source == "ROUGH":
                src = nt.nodes.get("BAKE_ROUGH_OUT")
                nt.links.new(src.outputs[0], em.inputs["Color"])
            elif emit_source == "METALLIC":
                src = nt.nodes.get("BAKE_METALLIC_VAL")
                nt.links.new(src.outputs[0], em.inputs["Color"])
            nt.links.new(em.outputs["Emission"], out.inputs["Surface"])

    bpy.ops.object.select_all(action="DESELECT")
    for o in objs:
        o.hide_viewport = False
        o.hide_render = False
        o.select_set(True)
    bpy.context.view_layer.objects.active = objs[0]

    if bake_type == "NORMAL":
        scene.render.bake.normal_space = "TANGENT"
        scene.render.bake.normal_r = "POS_X"
        scene.render.bake.normal_g = "POS_Y"
        scene.render.bake.normal_b = "POS_Z"
        bpy.ops.object.bake(type="NORMAL")
    elif bake_type == "AO":
        bpy.ops.object.bake(type="AO")
    else:
        bpy.ops.object.bake(type="EMIT")

    arr = _img_to_np(img)

    for m in touched:
        nt = m.node_tree
        if m.name in saved_links:
            out = next(n for n in nt.nodes if n.type == "OUTPUT_MATERIAL")
            nt.links.new(saved_links[m.name], out.inputs["Surface"])
            em = nt.nodes.get("__BAKE_EMIT__")
            if em:
                nt.nodes.remove(em)
        tn = nt.nodes.get("__BAKE_TARGET__")
        if tn:
            nt.nodes.remove(tn)

    bpy.data.images.remove(img)
    scene.cycles.samples = prev_samples
    bpy.ops.object.select_all(action="DESELECT")
    return arr


def _create_baked_material(mat_name: str, base_path: str, normal_path: str, orm_path: str):
    import bpy

    mat, nt, bsdf, _ = new_pbr_material(mat_name)
    img_base = bpy.data.images.load(base_path, check_existing=True)
    img_base.colorspace_settings.name = "sRGB"
    img_norm = bpy.data.images.load(normal_path, check_existing=True)
    img_norm.colorspace_settings.name = "Non-Color"
    img_orm = bpy.data.images.load(orm_path, check_existing=True)
    img_orm.colorspace_settings.name = "Non-Color"

    t_base = nt.nodes.new("ShaderNodeTexImage")
    t_base.image = img_base
    t_base.location = (-350, 260)
    nt.links.new(t_base.outputs["Color"], bsdf.inputs["Base Color"])

    t_orm = nt.nodes.new("ShaderNodeTexImage")
    t_orm.image = img_orm
    t_orm.location = (-350, -40)
    sep = nt.nodes.new("ShaderNodeSeparateColor")
    sep.location = (-40, -40)
    nt.links.new(t_orm.outputs["Color"], sep.inputs["Color"])
    nt.links.new(sep.outputs["Green"], bsdf.inputs["Roughness"])
    nt.links.new(sep.outputs["Blue"], bsdf.inputs["Metallic"])

    gltf_out = nt.nodes.new("ShaderNodeGroup")
    gltf_out.node_tree = _ensure_gltf_ao_group()
    gltf_out.location = (250, -320)
    nt.links.new(sep.outputs["Red"], gltf_out.inputs["Occlusion"])

    t_norm = nt.nodes.new("ShaderNodeTexImage")
    t_norm.image = img_norm
    t_norm.location = (-350, -360)
    nmap = nt.nodes.new("ShaderNodeNormalMap")
    nmap.location = (-40, -360)
    nmap.inputs["Strength"].default_value = 1.0
    nt.links.new(t_norm.outputs["Color"], nmap.inputs["Color"])
    nt.links.new(nmap.outputs["Normal"], bsdf.inputs["Normal"])
    return mat


def bake_atlas_and_assign(
    atlas_name: str,
    objs: list,
    size: int,
    tex_dir: str | Path,
    skip_mat_names: set[str] | None = None,
    margin: int = 8,
    write_canonical_raw_dir: str | Path | None = None,
    normal_bit_depth: int = 16,
    device: str = "auto",
) -> dict:
    """Bake BaseColor, 16-bit OpenGL Normal, glTF ORM, and Unity URP_Mask PNGs via
    shared.channel_pack.encode_png (unpremultiplied, exact single sRGB transfer, zero
    view-transform corruption) and safely reassign opaque material slots while preserving
    all non-atlas optical/translucent/emissive polygon material indices.
    """
    import bpy
    from shared.review_shots import configure_cycles_device

    configure_cycles_device(bpy.context.scene, device=device)
    out_dir = Path(tex_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    skip = set(skip_mat_names or ())

    albedo_lin = _bake_pass(objs, atlas_name, size, "EMIT", "Linear Rec.709", "ALBEDO", skip, margin, 8)
    rough_arr = _bake_pass(objs, atlas_name, size, "EMIT", "Non-Color", "ROUGH", skip, margin, 4)
    metal_arr = _bake_pass(objs, atlas_name, size, "EMIT", "Non-Color", "METALLIC", skip, margin, 4)
    ao_arr = _bake_pass(objs, atlas_name, size, "AO", "Non-Color", None, skip, margin, 16)
    norm_arr = _bake_pass(objs, atlas_name, size, "NORMAL", "Non-Color", None, skip, margin, 12)

    base_srgb = linear_to_srgb(albedo_lin[:, :, :3])
    ao_ch = np.clip(ao_arr[:, :, 0], 0.18, 1.0)
    rough_ch = np.clip(rough_arr[:, :, 0], 0.05, 0.98)
    metal_ch = np.clip(metal_arr[:, :, 0], 0.0, 1.0)
    norm_rgb = np.clip(norm_arr[:, :, :3], 0.0, 1.0)

    orm_rgb = np.stack([ao_ch, rough_ch, metal_ch], axis=-1)
    urp_rgba = np.stack([metal_ch, ao_ch, np.zeros_like(metal_ch), 1.0 - rough_ch], axis=-1)

    base_path = out_dir / f"{atlas_name}_BaseColor.png"
    norm_path = out_dir / f"{atlas_name}_Normal.png"
    orm_path = out_dir / f"{atlas_name}_ORM.png"
    urp_path = out_dir / f"{atlas_name}_URP_Mask.png"

    base_path.write_bytes(encode_png(base_srgb, bit_depth=8))
    norm_path.write_bytes(encode_png(norm_rgb, bit_depth=normal_bit_depth))
    orm_path.write_bytes(encode_png(orm_rgb, bit_depth=8))
    urp_path.write_bytes(encode_png(urp_rgba, bit_depth=8))

    # Optional canonical raw maps folder compatible directly with `run.py pack --input-dir`!
    if write_canonical_raw_dir is not None:
        raw_dir = Path(write_canonical_raw_dir)
        raw_dir.mkdir(parents=True, exist_ok=True)
        (raw_dir / "base_color.png").write_bytes(encode_png(base_srgb, bit_depth=8))
        (raw_dir / "normal.png").write_bytes(encode_png(norm_rgb, bit_depth=normal_bit_depth))
        (raw_dir / "metallic.png").write_bytes(encode_png(metal_ch, bit_depth=8))
        (raw_dir / "roughness.png").write_bytes(encode_png(rough_ch, bit_depth=8))
        (raw_dir / "ao.png").write_bytes(encode_png(ao_ch, bit_depth=8))

    baked_mat = _create_baked_material(f"Mat_{atlas_name}", str(base_path), str(norm_path), str(orm_path))

    # Preserve polygon material indices BEFORE clearing mesh.materials!
    for o in objs:
        mesh = o.data
        old_mats = [m for m in mesh.materials]
        old_poly_indices = [p.material_index for p in mesh.polygons]
        kept, remap, baked_idx = [], {}, None
        for idx, m in enumerate(old_mats):
            if m and m.name in skip:
                remap[idx] = len(kept)
                kept.append(m)
            else:
                if baked_idx is None:
                    baked_idx = len(kept)
                    kept.append(baked_mat)
                remap[idx] = baked_idx
        mesh.materials.clear()
        for km in kept:
            mesh.materials.append(km)
        for poly, old_i in zip(mesh.polygons, old_poly_indices):
            poly.material_index = remap.get(old_i, 0)

    return {
        "material": baked_mat,
        "base_color": str(base_path),
        "normal": str(norm_path),
        "orm": str(orm_path),
        "urp_mask": str(urp_path),
    }


def purge_unused_source_materials(prefix: str = "Src_") -> int:
    import bpy

    removed = 0
    for m in list(bpy.data.materials):
        if m.name.startswith(prefix) and m.users == 0:
            bpy.data.materials.remove(m)
            removed += 1
    return removed
