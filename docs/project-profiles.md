# Project profiles

[Blender Agent Kit](../README.md) · [All guides](README.md)

A project profile is an in-memory overlay over an engine target. It can add:

- QA asset classes and budgets;
- naming rules;
- custom texture packing profiles;
- damage conventions;
- mirror/dimension/UV rules;
- bundle defaults;
- review presets.

The stored base target is never mutated.

The first optional built-in profile is:

```text
plugins/profiles/blender-profile-tactical-vehicle/
```

It demonstrates reusable production conventions:

- heavy/light tracked vehicle LOD budgets;
- ≤ 0.50 reduction per LOD step;
- `Damage_*` permitted only in LOD0/LOD1;
- ground-contact checks;
- optional turret/gun hierarchy checks;
- BaseColor + Normal + Mask packing;
- profile-driven `station`/`kit` zero-root defaults;
- tactical review preset:
  - 1280×720;
  - 12m close-up;
  - 50m, 150m, 400m;
  - LOD0–3;
  - damage views;
  - collision outline.

The second optional built-in profile is:

```text
plugins/profiles/blender-profile-tactical-equipment/
```

It demonstrates reusable small-prop, optics, and modular-weapon conventions without modifying the base Unity target:

- asset classes `held_equipment`, `optical_equipment`, and `modular_weapon` with LOD0–LOD2 budgets, material slot limits, and `max_lod_bounds_drift_m`;
- `tactical_urp` (`BaseColor`, 16-bit OpenGL `Normal`, URP `Mask`) and `gltf_orm` (`BaseColor`, 16-bit `Normal`, `ORM`) texture profiles;
- small-prop review styles `equipment_technical` / `equipment_daylight` and the `equipment` review preset (`min_radius_m: 0.05`, full orthographic elevations, close-up, and LOD range shots);
- shared helpers `shared.cad_primitives`, `shared.pbr_bake`, and `shared.lod_builder` for precision millimetre CAD geometry, canonical PBR baking, and silhouette-preserving LOD chains.

A new hardware device or asset family stays reusable without editing kit code: add a downstream project profile overlay with its own asset class, dimensions, socket table, and `collinearity_checks` / `optical_bore_checks` / `articulation_checks`, then resolve it with `contract` and `qa`. Exact game-specific dimensions, socket inventories, simulation rules, faction/contact knowledge, content IDs, or prefab logic belong in downstream profile files.

## Minimal external profile example

A project-specific profile overlays a target in memory; it does not modify the generic toolkit or Unity target file. Save this as `project-profile.json` alongside your asset:

```json
{
  "name": "example-prop",
  "version": "1.0.0",
  "target_overrides": {
    "unity": {
      "qa": {
        "common": {"lod_exclude_patterns": ["*_COL_*"]},
        "asset_classes": {
          "example_prop": {
            "pivot_rule": "bottom_center_z0",
            "max_material_slots": 2,
            "required_parent_pairs": [
              {"child": "Socket_Front", "parent": "AssetRoot"}
            ]
          }
        }
      }
    }
  },
  "review_presets": {
    "hero": {
      "resolution": [1280, 720],
      "orthographic_views": ["front", "side", "top"],
      "primary_lod": 0,
      "collision_view": true
    }
  }
}
```

Use `--project-profile project-profile.json --asset-class example_prop` for QA, or `--preset hero` for review. Parent relationships use **objects with `child` and `parent` strings**, not positional arrays. The common collider exclusion is now automatic for recognized collision meshes; retaining the explicit example is supported for portability to older toolkit releases.
