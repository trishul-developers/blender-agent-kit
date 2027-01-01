# Review renders and contact sheets

[Blender Agent Kit](../README.md) · [All guides](README.md)

## Review rendering

Review behavior is now split into reusable **styles** and project-specific **presets**.

The default `realtime-default` production policy provides:

- **`technical`** — headless-safe low-sample Cycles, bright neutral background, high-contrast deterministic lighting, tighter framing, and fast inspection-oriented output;
- **`showcase`** — higher-sample Cycles with presentation-oriented background, lighting, lens, and framing.

Render engine, samples, background, hero distance/lens, orthographic scale, and light placement/energy are policy/configuration values rather than hidden code constants. Eevee can be selected by a custom style where a graphics/EGL stack is available, but the default technical style remains Cycles for reliable headless CI.

A project profile can overlay either style with a `review_preset` containing asset/project-specific views, LODs, ranges, damage/exclusion rules, collision views, and reference FBX.

```bash
# Fast technical evidence
python skills/core/blender-core/scripts/run.py review \
  --blend asset.blend --target unity --style technical --out review/

# Higher-quality presentation render
python skills/core/blender-core/scripts/run.py review \
  --blend asset.blend --target unity --style showcase --out showcase/
```

The resolved review contract is discoverable without Blender:

```bash
python skills/core/blender-core/scripts/run.py contract \
  --target unity --asset-class solid_prop --style technical
```

## Generic review contact sheets

Use the separate, host-side `tools/review_compose.py` after rendering; this stage uses Pillow and does **not** require starting Blender. A data-driven specification can compose a multi-view sheet, LOD strip, distance grid, or collision comparison without hardcoded prop/vehicle/game assumptions.

```json
{
  "schema_version": "1.0",
  "columns": 2,
  "tile_size": [480, 270],
  "tiles": [
    {"path": "review_hero.png", "label": "Hero"},
    {"path": "review_front.png", "label": "Front"},
    {"path": "review_lod0_3m.png", "label": "LOD0", "evidence": "Triangles: supply from QA"},
    {"path": "review_collision_outline.png", "label": "Collision overlay"}
  ]
}
```

```bash
python tools/review_compose.py --spec review/sheet.json --out review/contact.webp
```

Labels and counts are supplied by the caller; the compositor never invents geometry or QA metrics. Missing or completely flat input images fail by default. Pillow is an optional host dependency for this step.
