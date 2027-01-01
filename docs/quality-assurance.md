# Geometry and image QA

[Blender Agent Kit](../README.md) · [All guides](README.md)

## QA

Implemented generic checks include:

- at least one mesh;
- applied/negative scale;
- non-manifold and boundary edges;
- inward closed-mesh winding using signed volume;
- UV0 and requested UV1 presence;
- aggregate per-LOD triangle/material budgets;
- monotonic LOD counts and maximum ratios;
- separate intact/damage triangle evidence;
- configurable damage-prefix and allowed-damage-LOD policy;
- required nodes and parent relationships;
- ground-axis contact tolerance;
- maximum vertex-group influences;
- simple bottom-center pivots;
- configurable mirror-pair checks;
- configurable semantic dimension boxes;
- configurable per-object/per-LOD UV bounds and V-span checks.

QA returns structured `evidence.symmetry`, `evidence.dimensions`, and `evidence.uv` data so downstream delivery tools do not need to parse prose.

### Explicit limitations

The pipeline does **not** yet prove:

- geometric UV-island non-overlap;
- texel density;
- collider convexity/decomposition quality;
- complete engine-side prefab/LODGroup construction.

When non-overlapping UV1 is requested, UV1 presence is enforced and the limitation is emitted as `uv1_overlap_unverified`.

## Opt-in render/image QA

Use `image-qa` for deterministic pixel-proxy checks on rendered review images after `review` (or any existing images): `image_sanity`, `image_diff`, and `silhouette_similarity`. Reports are compact: inspect `summary`, `first_failure`, and per-check metrics first; annotated previews and a bounded contact sheet are optional and written only for non-passing checks with visual evidence.

```bash
python -m pip install opencv-python-headless
python skills/core/blender-core/scripts/run.py image-qa \
  --spec image-qa.json --artifacts-dir review/image_qa \
  --sheet review/image_qa/flagged.jpg --result-json review/image_qa/report.json
python skills/core/blender-core/scripts/run.py deliver \
  --blend asset.blend --target unity --asset-class solid_prop \
  --image-qa-spec image-qa.json --out delivery/
```

`deliver --image-qa-spec` runs after review and before export; a failed or unverified check blocks export and returns `image_qa_gate`. Checks fail closed: `unverified` covers a missing OpenCV dependency (`MissingDependency`), missing or unreadable images, missing alpha, dimension mismatch, unsupported depth/channels, and oversized images. Thresholds and foreground rules live in the spec and must be calibrated against accepted and deliberately broken project renders; they do not prove aesthetics, pose quality, continuous visual correctness, or game-engine playback. The rest of the host command surface remains stdlib-only.

See the [image QA example](../skills/core/blender-asset-qa/references/image-qa.example.md), [neutral spec](../skills/core/blender-asset-qa/references/image-qa.example.json), [schema](../schemas/image-qa.schema.json), and [v0.4.1 notes](../RELEASES/v0.4.1.md).

## Try an image comparison

![Two crate detail levels followed by the image QA changed-pixel overlay](media/image-diff.gif)

This example uses the existing [LOD 0](../demo/SupplyCrate/renders/tiles/review_lod0_2m.png) and [LOD 2](../demo/SupplyCrate/renders/tiles/review_lod2_2m.png) renders at 2 m. It needs OpenCV, not Blender. From the kit root:

```bash
python skills/core/blender-core/scripts/run.py image-qa \
  --spec docs/qa-lod-example.json \
  --artifacts-dir build/qa-lod \
  --result-json build/qa-lod/report.json
```

**Expected exit: 1.** In the [example spec](qa-lod-example.json), the channel threshold is 12 and the allowed changed fraction is deliberately low at 1%. The comparison marks 238,814 of 518,400 pixels (46.07%) as changed and reports `image_diff_changed_exceeded`. The animation alternates the two renders and the actual flagged overlay, with simplified labels.

This illustrates a measurable difference, not a defective model. For a production regression check, compare a new render with an approved baseline at the same detail level and calibrate the threshold. If the report says `unverified`, check the dependency and input paths before interpreting the result.
