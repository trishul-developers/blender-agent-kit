# Render image QA example

`image-qa.example.json` is a neutral v1.0 specification for `run.py image-qa`.
It demonstrates deterministic checks over rendered review images:

- `image_sanity`: resolution, non-flat luminance, clipping, Canny edge density,
  foreground coverage and frame margin.
- `image_diff`: pixel change between two images with the same dimensions, for
  example a base render and a collision-overlay render.
- `silhouette_similarity`: foreground-mask IoU between two images, for example
  adjacent LOD views or a reference and an exported-asset render.

The image paths above are illustrative. Put a copy of the spec beside real
review output or pass `--base-dir`, and calibrate every threshold against
accepted and deliberately broken control renders in the project profile or
spec. The Kit does not ship asset-specific thresholds.

## Setup

`image-qa` is a host-only command and needs the optional OpenCV dependency:

```bash
python -m pip install opencv-python-headless
```

The rest of the host command surface stays stdlib-only. If OpenCV is missing,
`image-qa` exits nonzero with `error_type: MissingDependency` and
`first_failure.code: missing_dependency`; it never passes an unchecked spec.

## Run

```bash
python skills/core/blender-core/scripts/run.py image-qa \
  --spec image-qa.json \
  --artifacts-dir review/image_qa \
  --sheet review/image_qa/flagged_sheet.jpg \
  --result-json review/image_qa/report.json
```

Pass `--base-dir <dir>` when image paths should resolve from somewhere other
than the spec directory. `--max-preview-px` (64-2048, default 960) bounds
annotated evidence; it never changes the metrics computed on the source image.

For gated delivery, pass the spec to `deliver`:

```bash
python skills/core/blender-core/scripts/run.py deliver \
  --blend asset.blend --target unity --asset-class solid_prop \
  --image-qa-spec image-qa.json --out delivery/
```

`deliver` runs `image_qa` after review and before export. A failed or
unverified check blocks export and returns `image_qa_gate`. On a flag it
writes annotated previews and one contact sheet under
`delivery/image_qa/`; when all checks pass no evidence files are written.

## Read the compact report first

Inspect `status`, `passed`, `summary`, `first_failure` and each check's
`metrics`/`failures` before opening any image. A passing run has
`checks[].status == "pass"` and no previews. Only open the returned
`artifacts.sheet` (or an individual `artifacts.previews` entry) when a check is
flagged, and inspect the original full-resolution render only when the
annotated evidence is insufficient.

Each check is one of `pass`, `fail`, or `unverified`. A missing file, unreadable
image, missing alpha channel for an alpha foreground rule, unsupported depth or
dimension mismatch is `unverified`; a threshold breach is `fail`. Both are
blocking. Thresholds live in the spec (`thresholds` is echoed per check).

Foreground rules:

- `alpha`: pixels with alpha above `alpha_threshold`.
- `color`: pixels whose maximum RGB channel difference from `rgb` exceeds
  `tolerance`.
- `border`: estimates background RGB as the channel-wise median of a
  `border_px` band, then applies `tolerance`. The subject must not cover the
  border for this estimate to be meaningful; prefer `alpha` or `color` when it
  may, and calibrate `tolerance`.

For `silhouette_similarity`, `reference_foreground` and `candidate_foreground`
can override `foreground` per image, for example when one side has an alpha
channel and the other is opaque RGB.

## Limits

- Metrics are deterministic pixel proxies: 8-bit display scale (16-bit images
  are reduced to their high byte), BT.601 luma, fixed Canny thresholds
  (50/150), maximum channel delta for changes/foreground, and mask IoU.
- Images over 50,000,000 pixels are refused as unverified to bound host memory.
- The checks cannot judge aesthetics, material intent, pose plausibility,
  weight transfer, style, or whether a game engine renders identically. Keep
  targeted visual review for those.
- The `border` background estimate and every threshold are only as good as
  their calibration. Keep true controls passing and genuine violations failing
  when adopting a spec.
- This command does not launch Blender and does not verify Unity playback,
  continuous collision or motion.
