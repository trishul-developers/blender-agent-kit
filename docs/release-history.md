# Release history

[Blender Agent Kit](../README.md) · [All guides](README.md)

See [v0.5.1](../RELEASES/v0.5.1.md) for handovers, open-surface crossings and finger continuity.

## Earlier releases

- [v0.5.0](../RELEASES/v0.5.0.md) added motion transitions, signed turns and verification after reopening.

- [v0.4.1](../RELEASES/v0.4.1.md) added optional OpenCV image checks for render quality, visual differences and silhouettes.
- [v0.4.0](../RELEASES/v0.4.0.md) added motion verification, surface-contact checks and an opt-in delivery gate.

### Equipment authoring and portability in v0.3.0

v0.3.0 adds a **reusable small-prop, optics, and modular-weapon equipment pipeline** plus stronger declarative QA/review evidence and fresh-device install portability:

- **Tactical-equipment project profile:** optional overlay with `held_equipment`, `optical_equipment`, and `modular_weapon` asset classes, `tactical_urp` / `gltf_orm` texture profiles, small-prop review styles, and the `equipment` review preset.
- **Reusable authoring helpers:** `shared.cad_primitives` (watertight millimetre-to-metre BMesh CAD primitives), `shared.pbr_bake` (emission/normal/AO baking to exact BaseColor/Normal/ORM/URP_Mask maps with material-slot preservation), and `shared.lod_builder` (silhouette-preserving LOD chains plus relative-path `.blend` saving).
- **Declarative equipment QA:** `collinearity_checks`, `optical_bore_checks`, `articulation_checks`, and `max_lod_bounds_drift_m` are schema-defined, resolved by `contract`, and reported in QA evidence.
- **Hidden-LOD and review fixes:** scene inspection evaluates hidden LOD collections accurately; review adds `left`/`right`/`bottom` orthographic views, `eye_views`, `min_radius_m` small-prop scaling, decimal-safe range-shot labels, and collection-visibility restoration.
- **Fresh-device portability:** per-agent global/project install destinations (`agents`, `antigravity`, `codex`, `cursor`, `gemini`, `copilot`, `opencode`, `claude`), documented clean-device setup, portable release archives, and host tests that simulate a clean install and offline discovery.
- **Published blind A/B evidence:** the quadcopter comparison HTML report and asset archive now live under `demo/`.

See [v0.3.0 release notes](../RELEASES/v0.3.0.md) for details, evidence, compatibility notes, and limits. Previous release: [v0.2.3 notes](../RELEASES/v0.2.3.md).

### Production capabilities in v0.2.x

Compared with v0.1, v0.2 adds:

- strict Blender 5.2+ discovery and doctor behavior;
- strict Draft 2020-12 JSON Schema checks in CI;
- generic scene inventory shared by QA/export/evidence;
- fail-closed QA for empty scenes and malformed geometry;
- aggregate LOD/material budgets and LOD reduction ratios;
- intact-vs-`Damage_*` triangle accounting with configurable allowed LODs;
- configurable L/R mirror checks using triangle counts, mirrored bounds, and signed-volume magnitudes;
- configurable semantic dimension boxes, including optional LOD scoping and exclude patterns;
- profile-driven LOD aggregation exclusions for variant/collision hierarchies in multi-LOD authoring scenes;
- configurable UV-range/V-scroll checks, including per-face U-band selection for merged atlases;
- safe 8/16-bit channel packing plus Lanczos resizing via `--size`;
- optional normal-Y convention reporting, explicitly marked heuristic;
- hierarchy-safe static FBX Y-up prebaking for nested pivots and directional socket empties;
- optional temporary LOD-suffix stripping for multi-LOD authoring scenes, with collision-safe name stashing/restoration;
- zero-root export for selected compound parts;
- FBX embedded-image magic-header checks;
- semantic multi-file bundle export with authoring and export-coordinate inventories;
- stronger Blender fresh-import comparison;
- deterministic build hashes including tool/config identity;
- profile-driven review presets with close-up, 50/150/400m shots, per-LOD views, damage views, collision outline, and reference-FBX silhouette comparison;
- optional `tactical-vehicle` profile demonstrating reusable tracked-vehicle conventions without modifying the base Unity target;
- declarative socket collinearity, hollow optical-bore, articulation/clearance, and LOD bounds-parity QA (v0.3.0);
- reusable CAD/PBR/LOD authoring helpers and optional `tactical-equipment` profile (v0.3.0);
- per-agent project/global skill destinations, `eye_views` review shots, and portable release archives (v0.3.0).
