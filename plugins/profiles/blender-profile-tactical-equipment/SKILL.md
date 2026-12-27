---
name: blender-profile-tactical-equipment
description: Optional reusable production profile for handheld tactical equipment, optics (binoculars, scopes, rangefinders), and modular weapons. Use contract discovery for budgets, texture profiles, QA checks, and small-prop review presets.
---

# Tactical Equipment Project Profile

This is an optional reusable overlay for handheld/modular equipment and optical devices, not a Unity-global contract.

Discover its effective rules instead of copying values from prose:

```bash
python <blender-core>/scripts/run.py contract --target unity --project-profile tactical-equipment --asset-class optical_equipment --profile tactical_urp
python <blender-core>/scripts/run.py contract --target unity --project-profile tactical-equipment --asset-class modular_weapon --profile gltf_orm
```

The profile provides:
- Asset classes: `held_equipment`, `optical_equipment`, and `modular_weapon` with LOD0–LOD2 triangle budgets, material slot limits, and `max_lod_bounds_drift_m` silhouette parity checks.
- Texture profiles: `tactical_urp` (`BaseColor`, 16-bit OpenGL `Normal`, URP `Mask`) and `gltf_orm` (`BaseColor`, 16-bit `Normal`, `ORM`).
- Small-prop review styles (`equipment_technical`, `equipment_daylight`) and the `equipment` review preset (`min_radius_m: 0.05`, full orthographic elevations, close-up, and LOD range shots).

Reusable authoring helpers live in `shared.cad_primitives`, `shared.pbr_bake`, and `shared.lod_builder`. Exact asset dimensions, socket tables, articulation rules (`collinearity_checks`, `optical_bore_checks`, `articulation_checks`), and gameplay semantics remain in downstream project specs.

To reuse this profile for a new hardware device, do not edit kit code: add a downstream project profile overlay with that device's asset class, dimensions, sockets, and check values, then resolve it with `contract --project-profile <path>` and validate with `qa`. Review presets can add `eye_views` (ocular/socket camera shots) alongside `min_radius_m` small-prop framing.
