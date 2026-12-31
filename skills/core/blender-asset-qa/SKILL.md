---
name: blender-asset-qa
description: Use to inspect and validate Blender assets against the resolved target, production policy, and optional project profile, returning structured evidence.
---

# Blender Asset QA

Discover the effective requirements first:

```bash
python <blender-core>/scripts/run.py contract --target unity --asset-class solid_prop
python <blender-core>/scripts/run.py inspect --blend asset.blend --target unity
python <blender-core>/scripts/run.py qa --blend asset.blend --target unity --asset-class solid_prop
```

QA can cover transforms, topology/winding, UV presence/bounds, LOD/material budgets, LOD silhouette bounds drift (`max_lod_bounds_drift_m`), hierarchy, pivots/ground contact, symmetry/dimensions, socket collinearity (`collinearity_checks`), hollow optical apertures (`optical_bore_checks`), hinge/slide articulation (`articulation_checks`), damage accounting, and vertex-influence limits when configured.

Treat warnings as evidence, not success claims. In particular, requested UV1 currently proves presence but not geometric island non-overlap; `uv1_overlap_unverified` must remain visible.

Project-specific asset classes belong in project profiles.

## Opt-in render/image QA

For rendered review images (after `review`, or any existing images), use the host-only optional OpenCV check:

```bash
python -m pip install opencv-python-headless
python <blender-core>/scripts/run.py image-qa --spec image-qa.json --artifacts-dir review/image_qa
python <blender-core>/scripts/run.py deliver --blend asset.blend --target unity --asset-class solid_prop --image-qa-spec image-qa.json --out delivery/
```

`image-qa` reads a versioned spec with `image_sanity`, `image_diff`, and `silhouette_similarity` checks; see the [example](references/image-qa.example.md), [neutral spec](references/image-qa.example.json), and [schema](../../../schemas/image-qa.schema.json). Read the compact report (`summary`, `first_failure`, per-check `metrics`) before opening any image. Previews and the flagged contact sheet are written only for non-passing checks with visual evidence.

Each check is `pass`, `fail`, or `unverified`. Missing OpenCV, missing or unreadable images, missing alpha, dimension mismatch, unsupported depth/channels, and oversized images are `unverified` and block `deliver --image-qa-spec` before export. Calibrate thresholds and foreground rules against accepted and deliberately broken project renders; these pixel proxies do not prove aesthetics, pose plausibility, continuous visual correctness, or game-engine playback.
