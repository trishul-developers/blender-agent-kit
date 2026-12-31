"""Host-only, optional OpenCV render/image QA with compact evidence.

The core Kit remains stdlib-only at import time.  Image checks require the
optional ``opencv-python-headless`` host dependency; a missing dependency,
missing image, or unusable image evidence is reported as ``unverified`` and
blocks the gate rather than passing vacuously.
"""
from __future__ import annotations

import argparse
from pathlib import Path

from shared.portable_schema import load_schema_instance

_SCHEMA_PATH = Path(__file__).resolve().parents[1] / "schemas" / "image-qa.schema.json"
_OPENCV_INSTALL_HINT = "python -m pip install opencv-python-headless"
MAX_IMAGE_PIXELS = 50_000_000
MAX_SHEET_TILES = 6
_MIN_PREVIEW_PX = 64
_MAX_PREVIEW_PX = 2048
_DEFAULT_PREVIEW_PX = 960


class ImageEvidenceError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _import_opencv():
    import cv2
    import numpy as np

    return cv2, np


def _validate_spec_semantics(spec: dict) -> None:
    seen: set[str] = set()
    for check in spec["checks"]:
        cid = check["id"]
        if cid in seen:
            raise ValueError(f"Image QA spec: duplicate check id {cid!r}")
        seen.add(cid)
        kind = check["kind"]
        if kind == "image_sanity":
            gates = (
                "expected_size", "min_width", "min_height", "min_std_luma",
                "max_white_clip_fraction", "max_black_clip_fraction",
                "min_coverage", "max_coverage", "min_margin_px", "min_edge_density",
            )
            if not any(key in check for key in gates):
                raise ValueError(
                    f"Image QA spec: check {cid!r} must declare at least one image_sanity gate"
                )
            if any(key in check for key in ("min_coverage", "max_coverage", "min_margin_px")) and "foreground" not in check:
                raise ValueError(
                    f"Image QA spec: check {cid!r} needs a foreground rule for foreground gates"
                )
            if "min_coverage" in check and "max_coverage" in check and check["min_coverage"] > check["max_coverage"]:
                raise ValueError(
                    f"Image QA spec: check {cid!r} has min_coverage greater than max_coverage"
                )
            white = check.get("white_clip_threshold", 250)
            black = check.get("black_clip_threshold", 5)
            if black >= white:
                raise ValueError(
                    f"Image QA spec: check {cid!r} requires black_clip_threshold below white_clip_threshold"
                )
        elif kind == "image_diff":
            gates = ("max_mean_abs_diff", "max_changed_fraction", "min_changed_fraction")
            if not any(key in check for key in gates):
                raise ValueError(
                    f"Image QA spec: check {cid!r} must declare at least one image_diff gate"
                )
            if (
                "min_changed_fraction" in check
                and "max_changed_fraction" in check
                and check["min_changed_fraction"] > check["max_changed_fraction"]
            ):
                raise ValueError(
                    f"Image QA spec: check {cid!r} has min_changed_fraction greater than max_changed_fraction"
                )
        elif kind == "silhouette_similarity":
            if "foreground" not in check and not (
                "reference_foreground" in check and "candidate_foreground" in check
            ):
                raise ValueError(
                    f"Image QA spec: check {cid!r} needs a foreground rule (or both reference_foreground and candidate_foreground)"
                )


def load_image_qa_spec(path) -> dict:
    """Load and validate the exact shipped image-qa schema without optional deps."""
    spec_path = Path(path).expanduser()
    if not spec_path.is_file():
        raise FileNotFoundError(f"Image QA spec not found: {spec_path}")
    spec = load_schema_instance(spec_path, _SCHEMA_PATH, "Image QA spec")
    _validate_spec_semantics(spec)
    return spec


def _round(value, digits: int = 6):
    if value is None:
        return None
    result = round(float(value), digits)
    return 0.0 if result == 0 else result


def _clean(value):
    if isinstance(value, float):
        return _round(value, 6)
    return value


def _failure(code: str, metric: str, measured, operator: str, threshold, units: str, message: str) -> dict:
    return {
        "code": code,
        "metric": metric,
        "measured": _clean(measured),
        "operator": operator,
        "threshold": _clean(threshold),
        "units": units,
        "message": message,
    }


def _paths_for(check: dict, base_dir: Path) -> dict:
    if check["kind"] == "image_sanity":
        return {"image": str(_resolve_path(base_dir, check["image"]))}
    return {
        "reference": str(_resolve_path(base_dir, check["reference"])),
        "candidate": str(_resolve_path(base_dir, check["candidate"])),
    }


def _resolve_path(base_dir: Path, raw: str) -> Path:
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = base_dir / path
    return path.resolve()


def _load_image(cv2, np, path: Path) -> dict:
    if not path.is_file():
        raise ImageEvidenceError("image_missing", f"Image file not found: {path}")
    try:
        data = np.fromfile(str(path), dtype=np.uint8)
        image = cv2.imdecode(data, cv2.IMREAD_UNCHANGED) if data.size else None
    except Exception as exc:
        raise ImageEvidenceError("image_unreadable", f"Could not read image {path}: {type(exc).__name__}: {exc}") from exc
    if image is None:
        raise ImageEvidenceError("image_unreadable", f"Could not decode image: {path}")
    source_dtype = str(image.dtype)
    if image.dtype == np.uint8:
        arr = image
        bit_depth = 8
    elif image.dtype == np.uint16:
        arr = (image >> 8).astype(np.uint8)
        bit_depth = 16
    else:
        raise ImageEvidenceError(
            "image_unsupported_depth",
            f"Unsupported image depth {source_dtype} in {path}; expected 8-bit or 16-bit.",
        )
    if arr.ndim < 2 or arr.shape[0] == 0 or arr.shape[1] == 0:
        raise ImageEvidenceError("image_unreadable", f"Image has invalid dimensions: {path}")
    height, width = arr.shape[:2]
    if height * width > MAX_IMAGE_PIXELS:
        raise ImageEvidenceError(
            "image_too_large",
            f"Image {path} is {width}x{height}; limit is {MAX_IMAGE_PIXELS} pixels.",
        )
    channels = 1 if arr.ndim == 2 else int(arr.shape[2])
    try:
        if channels == 1:
            rgb = cv2.cvtColor(arr, cv2.COLOR_GRAY2RGB)
            alpha = None
        elif channels == 3:
            rgb = cv2.cvtColor(arr, cv2.COLOR_BGR2RGB)
            alpha = None
        elif channels == 4:
            rgb = cv2.cvtColor(arr, cv2.COLOR_BGRA2RGB)
            alpha = arr[..., 3].copy()
        else:
            raise ImageEvidenceError(
                "image_unsupported_channels",
                f"Unsupported channel count {channels} in {path}; expected grayscale, RGB or RGBA.",
            )
    except ImageEvidenceError:
        raise
    except Exception as exc:
        raise ImageEvidenceError("image_unreadable", f"Could not convert image {path}: {exc}") from exc
    return {
        "rgb": rgb,
        "alpha": alpha,
        "width": width,
        "height": height,
        "source_channels": channels,
        "bit_depth": bit_depth,
        "source_dtype": source_dtype,
    }


def _luma(cv2, rgb):
    return cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)


def _max_channel_delta(np, rgb, background: list[int]):
    delta = np.zeros(rgb.shape[:2], dtype=np.int16)
    for index in range(3):
        channel = rgb[..., index].astype(np.int16)
        np.maximum(delta, np.abs(channel - int(background[index])), out=delta)
    return delta


def _sample_border_background(np, rgb, border_px: int) -> list[int]:
    height, width = rgb.shape[:2]
    if border_px * 2 >= height or border_px * 2 >= width:
        raise ImageEvidenceError(
            "invalid_border_region",
            f"border_px={border_px} leaves no usable interior in a {width}x{height} image.",
        )
    bands = np.concatenate([
        rgb[:border_px, :, :].reshape(-1, 3),
        rgb[height - border_px:, :, :].reshape(-1, 3),
        rgb[:, :border_px, :].reshape(-1, 3),
        rgb[:, width - border_px:, :].reshape(-1, 3),
    ], axis=0)
    median = np.median(bands.astype(np.float32), axis=0)
    return [int(round(float(value))) for value in median]


def _foreground_mask(cv2, np, loaded: dict, rule: dict):
    mode = rule["mode"]
    rgb = loaded["rgb"]
    if mode == "alpha":
        if loaded["alpha"] is None:
            raise ImageEvidenceError(
                "missing_alpha_channel",
                "Foreground mode 'alpha' requires an image with an alpha channel.",
            )
        threshold = int(rule.get("alpha_threshold", 8))
        mask = loaded["alpha"] > threshold
        return mask, {"mode": "alpha", "alpha_threshold": threshold}
    if mode == "color":
        background = [int(value) for value in rule["rgb"]]
        tolerance = int(rule.get("tolerance", 24))
        delta = _max_channel_delta(np, rgb, background)
        return delta > tolerance, {
            "mode": "color",
            "background_rgb": background,
            "tolerance": tolerance,
        }
    if mode == "border":
        tolerance = int(rule.get("tolerance", 24))
        border_px = int(rule.get("border_px", 1))
        background = _sample_border_background(np, rgb, border_px)
        delta = _max_channel_delta(np, rgb, background)
        return delta > tolerance, {
            "mode": "border",
            "background_rgb": background,
            "tolerance": tolerance,
            "border_px": border_px,
        }
    raise ImageEvidenceError("unsupported_foreground_mode", f"Unsupported foreground mode: {mode}")


def _mask_metrics(np, mask) -> dict:
    height, width = mask.shape[:2]
    count = int(np.count_nonzero(mask))
    coverage = count / float(height * width) if height and width else 0.0
    if count == 0:
        return {
            "coverage_fraction": 0.0,
            "bbox_px": None,
            "margin_px": None,
            "centroid_px": None,
        }
    xs = np.flatnonzero(np.any(mask, axis=0))
    ys = np.flatnonzero(np.any(mask, axis=1))
    x0, x1 = int(xs[0]), int(xs[-1])
    y0, y1 = int(ys[0]), int(ys[-1])
    bbox = [x0, y0, x1 - x0 + 1, y1 - y0 + 1]
    margin = min(x0, y0, width - 1 - x1, height - 1 - y1)
    col_counts = np.count_nonzero(mask, axis=0)
    row_counts = np.count_nonzero(mask, axis=1)
    cx = float((np.arange(width, dtype=np.float64) * col_counts).sum()) / count
    cy = float((np.arange(height, dtype=np.float64) * row_counts).sum()) / count
    return {
        "coverage_fraction": _round(coverage, 6),
        "bbox_px": bbox,
        "margin_px": int(margin),
        "centroid_px": [_round(cx, 3), _round(cy, 3)],
    }


def _thresholds_view(check: dict) -> dict:
    omit = {"id", "kind", "description", "image", "reference", "candidate"}
    return {key: value for key, value in check.items() if key not in omit}


def _make_result(
    check: dict,
    status: str,
    *,
    paths: dict,
    metrics: dict,
    failures: list[dict] | None = None,
    evidence_error: ImageEvidenceError | None = None,
) -> dict:
    result = {
        "id": check["id"],
        "kind": check["kind"],
        "status": status,
        "passed": status == "pass",
        "paths": paths,
        "metrics": metrics,
        "thresholds": _thresholds_view(check),
        "failures": failures or [],
    }
    if "description" in check:
        result["description"] = check["description"]
    if evidence_error is not None:
        result["evidence_error"] = {"code": evidence_error.code, "message": evidence_error.message}
        result["message"] = evidence_error.message
    elif failures:
        result["message"] = failures[0]["message"]
    return result


def _unverified(check: dict, paths: dict, error: ImageEvidenceError, metrics: dict | None = None) -> dict:
    return _make_result(
        check,
        "unverified",
        paths=paths,
        metrics=metrics or {},
        evidence_error=error,
    )


def _fit_image(cv2, array, max_px: int, *, mask: bool = False):
    height, width = array.shape[:2]
    if max(height, width) <= max_px:
        return array
    scale = max_px / float(max(height, width))
    target = (max(1, int(round(width * scale))), max(1, int(round(height * scale))))
    interpolation = cv2.INTER_NEAREST if mask else cv2.INTER_AREA
    return cv2.resize(array, target, interpolation=interpolation)


def _failure_line(failure: dict) -> str:
    code = str(failure.get("code", "fail"))
    measured = failure.get("measured")
    threshold = failure.get("threshold")
    operator = failure.get("operator", "")
    units = failure.get("units", "")
    if isinstance(measured, (int, float)) and isinstance(threshold, (int, float)):
        unit = f" {units}" if units else ""
        return f"{code}: {measured}{unit} (need {operator} {threshold})"
    return f"{code}: {failure.get('message', 'failed')}"


def _add_banner(cv2, np, image_bgr, lines: list[str]):
    height, width = image_bgr.shape[:2]
    line_height = 22
    padding = 8
    banner_height = padding * 2 + line_height * len(lines)
    canvas = np.full((height + banner_height, width, 3), (31, 27, 24), dtype=np.uint8)
    max_chars = max(24, int(width / 7.5))
    for index, text in enumerate(lines):
        label = str(text)
        if len(label) > max_chars:
            label = label[:max_chars - 3] + "..."
        y = padding + 16 + index * line_height
        cv2.putText(
            canvas, label, (8, y), cv2.FONT_HERSHEY_SIMPLEX, 0.46,
            (238, 240, 244), 1, cv2.LINE_AA,
        )
    canvas[banner_height:, :width] = image_bgr
    return canvas


def _resize_to_fit(cv2, image, max_width: int, max_height: int):
    height, width = image.shape[:2]
    scale = min(1.0, max_width / float(width), max_height / float(height))
    if scale >= 1.0:
        return image
    target = (max(1, int(round(width * scale))), max(1, int(round(height * scale))))
    return cv2.resize(image, target, interpolation=cv2.INTER_AREA)


def _sanity_preview(cv2, np, loaded: dict, mask, check: dict, failures: list[dict], max_px: int):
    preview = _fit_image(cv2, loaded["rgb"], max_px)
    image = cv2.cvtColor(preview, cv2.COLOR_RGB2BGR).copy()
    if mask is not None and np.count_nonzero(mask):
        small_mask = _fit_image(cv2, mask.astype(np.uint8) * 255, max_px, mask=True)
        contours, _ = cv2.findContours(small_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        cv2.drawContours(image, contours, -1, (0, 220, 80), 1, cv2.LINE_AA)
        x, y, width, height = cv2.boundingRect(small_mask)
        cv2.rectangle(image, (x, y), (x + width - 1, y + height - 1), (255, 200, 0), 1)
    return _add_banner(cv2, np, image, [
        f"FAIL {check['id']} | image_sanity",
        _failure_line(failures[0]),
    ])


def _diff_preview(cv2, np, loaded: dict, changed_mask, check: dict, failures: list[dict], max_px: int):
    preview = _fit_image(cv2, loaded["rgb"], max_px)
    image = cv2.cvtColor(preview, cv2.COLOR_RGB2BGR)
    small_mask = _fit_image(cv2, changed_mask.astype(np.uint8) * 255, max_px, mask=True) > 0
    overlay = image.copy()
    overlay[small_mask] = (0, 0, 255)
    image = cv2.addWeighted(image, 0.45, overlay, 0.55, 0)
    return _add_banner(cv2, np, image, [
        f"FAIL {check['id']} | image_diff",
        _failure_line(failures[0]),
    ])


def _silhouette_preview(cv2, np, ref_mask, cand_mask, check: dict, failures: list[dict], max_px: int):
    ref_small = _fit_image(cv2, ref_mask.astype(np.uint8) * 255, max_px, mask=True) > 0
    cand_small = _fit_image(cv2, cand_mask.astype(np.uint8) * 255, max_px, mask=True) > 0
    height, width = ref_small.shape[:2]
    image = np.zeros((height, width, 3), dtype=np.uint8)
    image[ref_small & cand_small] = (225, 225, 225)
    image[ref_small & ~cand_small] = (255, 140, 40)
    image[~ref_small & cand_small] = (40, 60, 255)
    return _add_banner(cv2, np, image, [
        f"FAIL {check['id']} | silhouette_similarity",
        _failure_line(failures[0]) + " | gray=match blue=reference-only red=candidate-only",
    ])


def _eval_sanity(cv2, np, check: dict, base_dir: Path, context: dict):
    path = _resolve_path(base_dir, check["image"])
    paths = {"image": str(path)}
    try:
        loaded = _load_image(cv2, np, path)
    except ImageEvidenceError as exc:
        return _unverified(check, paths, exc), None
    width, height = loaded["width"], loaded["height"]
    luma = _luma(cv2, loaded["rgb"])
    pixel_count = int(luma.size)
    white_threshold = int(check.get("white_clip_threshold", 250))
    black_threshold = int(check.get("black_clip_threshold", 5))
    edges = cv2.Canny(luma, 50, 150)
    metrics = {
        "width": width,
        "height": height,
        "bit_depth": loaded["bit_depth"],
        "source_channels": loaded["source_channels"],
        "has_alpha": loaded["alpha"] is not None,
        "mean_luma": _round(float(luma.mean()), 4),
        "std_luma": _round(float(luma.std()), 4),
        "white_clip_threshold": white_threshold,
        "black_clip_threshold": black_threshold,
        "white_clip_fraction": _round(float(np.count_nonzero(luma >= white_threshold)) / pixel_count, 6),
        "black_clip_fraction": _round(float(np.count_nonzero(luma <= black_threshold)) / pixel_count, 6),
        "edge_density": _round(float(np.count_nonzero(edges)) / pixel_count, 6),
    }
    failures: list[dict] = []
    if "expected_size" in check and [width, height] != list(check["expected_size"]):
        failures.append({
            "code": "image_size_mismatch",
            "metric": "size",
            "measured": [width, height],
            "operator": "==",
            "threshold": list(check["expected_size"]),
            "units": "px",
            "message": f"Image is {width}x{height}; expected {check['expected_size'][0]}x{check['expected_size'][1]}.",
        })
    if "min_width" in check and width < int(check["min_width"]):
        failures.append(_failure(
            "image_too_narrow", "width", width, ">=", int(check["min_width"]), "px",
            f"Width {width} px is below minimum {check['min_width']} px.",
        ))
    if "min_height" in check and height < int(check["min_height"]):
        failures.append(_failure(
            "image_too_short", "height", height, ">=", int(check["min_height"]), "px",
            f"Height {height} px is below minimum {check['min_height']} px.",
        ))
    if "min_std_luma" in check and float(luma.std()) < float(check["min_std_luma"]):
        failures.append(_failure(
            "image_flat", "std_luma", float(luma.std()), ">=", float(check["min_std_luma"]), "luma_sd",
            f"Luminance standard deviation {float(luma.std()):.4f} is below {check['min_std_luma']}; image is flat.",
        ))
    if "max_white_clip_fraction" in check:
        fraction = float(np.count_nonzero(luma >= white_threshold)) / pixel_count
        if fraction > float(check["max_white_clip_fraction"]):
            failures.append(_failure(
                "white_clipped", "white_clip_fraction", fraction, "<=", float(check["max_white_clip_fraction"]), "fraction",
                f"White-clipped fraction {fraction:.6f} exceeds {check['max_white_clip_fraction']}.",
            ))
    if "max_black_clip_fraction" in check:
        fraction = float(np.count_nonzero(luma <= black_threshold)) / pixel_count
        if fraction > float(check["max_black_clip_fraction"]):
            failures.append(_failure(
                "black_clipped", "black_clip_fraction", fraction, "<=", float(check["max_black_clip_fraction"]), "fraction",
                f"Black-clipped fraction {fraction:.6f} exceeds {check['max_black_clip_fraction']}.",
            ))
    mask = None
    if "foreground" in check:
        try:
            mask, foreground_info = _foreground_mask(cv2, np, loaded, check["foreground"])
        except ImageEvidenceError as exc:
            return _unverified(check, paths, exc, metrics=metrics), None
        mask_stats = _mask_metrics(np, mask)
        metrics["foreground"] = {**foreground_info, **mask_stats}
        coverage = mask_stats["coverage_fraction"]
        if "min_coverage" in check and coverage < float(check["min_coverage"]):
            failures.append(_failure(
                "coverage_low", "coverage_fraction", coverage, ">=", float(check["min_coverage"]), "fraction",
                f"Foreground coverage {coverage:.6f} is below {check['min_coverage']}.",
            ))
        if "max_coverage" in check and coverage > float(check["max_coverage"]):
            failures.append(_failure(
                "coverage_high", "coverage_fraction", coverage, "<=", float(check["max_coverage"]), "fraction",
                f"Foreground coverage {coverage:.6f} exceeds {check['max_coverage']}.",
            ))
        if "min_margin_px" in check:
            margin = mask_stats["margin_px"]
            if margin is None:
                failures.append({
                    "code": "empty_foreground",
                    "metric": "margin_px",
                    "measured": None,
                    "operator": ">=",
                    "threshold": int(check["min_margin_px"]),
                    "units": "px",
                    "message": "No foreground pixels found; framing margin cannot satisfy min_margin_px.",
                })
            elif margin < int(check["min_margin_px"]):
                failures.append(_failure(
                    "subject_cropped", "margin_px", margin, ">=", int(check["min_margin_px"]), "px",
                    f"Foreground margin {margin} px is below {check['min_margin_px']} px.",
                ))
    if "min_edge_density" in check:
        density = float(np.count_nonzero(edges)) / pixel_count
        if density < float(check["min_edge_density"]):
            failures.append(_failure(
                "image_low_detail", "edge_density", density, ">=", float(check["min_edge_density"]), "fraction",
                f"Canny edge density {density:.6f} is below {check['min_edge_density']}.",
            ))
    result = _make_result(check, "fail" if failures else "pass", paths=paths, metrics=metrics, failures=failures)
    preview = None
    if failures and context.get("want_preview"):
        preview = _sanity_preview(cv2, np, loaded, mask, check, failures, context["max_preview_px"])
    return result, preview


def _eval_diff(cv2, np, check: dict, base_dir: Path, context: dict):
    reference_path = _resolve_path(base_dir, check["reference"])
    candidate_path = _resolve_path(base_dir, check["candidate"])
    paths = {"reference": str(reference_path), "candidate": str(candidate_path)}
    try:
        reference = _load_image(cv2, np, reference_path)
    except ImageEvidenceError as exc:
        return _unverified(check, paths, ImageEvidenceError(exc.code, f"reference: {exc.message}")), None
    try:
        candidate = _load_image(cv2, np, candidate_path)
    except ImageEvidenceError as exc:
        return _unverified(check, paths, ImageEvidenceError(exc.code, f"candidate: {exc.message}")), None
    if (reference["width"], reference["height"]) != (candidate["width"], candidate["height"]):
        error = ImageEvidenceError(
            "dimension_mismatch",
            f"Reference {reference['width']}x{reference['height']} differs from candidate "
            f"{candidate['width']}x{candidate['height']}; cannot compare pixels.",
        )
        return _unverified(check, paths, error, metrics={
            "reference_size": [reference["width"], reference["height"]],
            "candidate_size": [candidate["width"], candidate["height"]],
        }), None
    threshold = int(check.get("channel_threshold", 8))
    diff = cv2.absdiff(reference["rgb"], candidate["rgb"])
    max_diff = diff.max(axis=2)
    changed_mask = max_diff > threshold
    pixel_count = int(max_diff.size)
    mean_abs = float(diff.mean())
    changed_fraction = float(np.count_nonzero(changed_mask)) / pixel_count
    metrics = {
        "width": reference["width"],
        "height": reference["height"],
        "channel_threshold": threshold,
        "mean_abs_diff": _round(mean_abs, 4),
        "max_abs_diff": int(max_diff.max()) if pixel_count else 0,
        "changed_fraction": _round(changed_fraction, 6),
        "changed_pixels": int(np.count_nonzero(changed_mask)),
    }
    failures: list[dict] = []
    if "max_mean_abs_diff" in check and mean_abs > float(check["max_mean_abs_diff"]):
        failures.append(_failure(
            "image_diff_mean_exceeded", "mean_abs_diff", mean_abs, "<=", float(check["max_mean_abs_diff"]),
            "rgb_levels_0_255",
            f"Mean absolute RGB difference {mean_abs:.4f} exceeds {check['max_mean_abs_diff']}.",
        ))
    if "max_changed_fraction" in check and changed_fraction > float(check["max_changed_fraction"]):
        failures.append(_failure(
            "image_diff_changed_exceeded", "changed_fraction", changed_fraction, "<=",
            float(check["max_changed_fraction"]), "fraction",
            f"Changed fraction {changed_fraction:.6f} exceeds {check['max_changed_fraction']} at channel_threshold {threshold}.",
        ))
    if "min_changed_fraction" in check and changed_fraction < float(check["min_changed_fraction"]):
        failures.append(_failure(
            "image_diff_too_similar", "changed_fraction", changed_fraction, ">=",
            float(check["min_changed_fraction"]), "fraction",
            f"Changed fraction {changed_fraction:.6f} is below the required difference {check['min_changed_fraction']}.",
        ))
    result = _make_result(check, "fail" if failures else "pass", paths=paths, metrics=metrics, failures=failures)
    preview = None
    if failures and context.get("want_preview"):
        preview = _diff_preview(cv2, np, candidate, changed_mask, check, failures, context["max_preview_px"])
    return result, preview


def _eval_silhouette(cv2, np, check: dict, base_dir: Path, context: dict):
    reference_path = _resolve_path(base_dir, check["reference"])
    candidate_path = _resolve_path(base_dir, check["candidate"])
    paths = {"reference": str(reference_path), "candidate": str(candidate_path)}
    try:
        reference = _load_image(cv2, np, reference_path)
    except ImageEvidenceError as exc:
        return _unverified(check, paths, ImageEvidenceError(exc.code, f"reference: {exc.message}")), None
    try:
        candidate = _load_image(cv2, np, candidate_path)
    except ImageEvidenceError as exc:
        return _unverified(check, paths, ImageEvidenceError(exc.code, f"candidate: {exc.message}")), None
    if (reference["width"], reference["height"]) != (candidate["width"], candidate["height"]):
        error = ImageEvidenceError(
            "dimension_mismatch",
            f"Reference {reference['width']}x{reference['height']} differs from candidate "
            f"{candidate['width']}x{candidate['height']}; cannot compare silhouettes.",
        )
        return _unverified(check, paths, error, metrics={
            "reference_size": [reference["width"], reference["height"]],
            "candidate_size": [candidate["width"], candidate["height"]],
        }), None
    reference_rule = check.get("reference_foreground", check.get("foreground"))
    candidate_rule = check.get("candidate_foreground", check.get("foreground"))
    try:
        reference_mask, reference_info = _foreground_mask(cv2, np, reference, reference_rule)
    except ImageEvidenceError as exc:
        return _unverified(check, paths, ImageEvidenceError(exc.code, f"reference: {exc.message}")), None
    try:
        candidate_mask, candidate_info = _foreground_mask(cv2, np, candidate, candidate_rule)
    except ImageEvidenceError as exc:
        return _unverified(check, paths, ImageEvidenceError(exc.code, f"candidate: {exc.message}")), None
    reference_stats = _mask_metrics(np, reference_mask)
    candidate_stats = _mask_metrics(np, candidate_mask)
    reference_area = int(np.count_nonzero(reference_mask))
    candidate_area = int(np.count_nonzero(candidate_mask))
    intersection = int(np.count_nonzero(reference_mask & candidate_mask))
    union = int(np.count_nonzero(reference_mask | candidate_mask))
    pixel_count = int(reference_mask.size)
    min_iou = float(check["min_iou"])
    failures: list[dict] = []
    if union == 0:
        iou = None
        failures.append({
            "code": "empty_silhouette",
            "metric": "iou",
            "measured": None,
            "operator": ">=",
            "threshold": _round(min_iou, 6),
            "units": "iou",
            "message": "Neither image contains foreground pixels; silhouette similarity is not established.",
        })
    else:
        iou = intersection / float(union)
        if iou < min_iou:
            failures.append(_failure(
                "silhouette_iou_low", "iou", iou, ">=", min_iou, "iou",
                f"Silhouette IoU {iou:.6f} is below {min_iou}.",
            ))
    area_ratio = (candidate_area / float(reference_area)) if reference_area else None
    shift = None
    if reference_stats["centroid_px"] is not None and candidate_stats["centroid_px"] is not None:
        dx = candidate_stats["centroid_px"][0] - reference_stats["centroid_px"][0]
        dy = candidate_stats["centroid_px"][1] - reference_stats["centroid_px"][1]
        shift = (dx * dx + dy * dy) ** 0.5
    metrics = {
        "width": reference["width"],
        "height": reference["height"],
        "iou": _round(iou, 6) if iou is not None else None,
        "reference_coverage": _round(reference_area / float(pixel_count), 6),
        "candidate_coverage": _round(candidate_area / float(pixel_count), 6),
        "intersection_px": intersection,
        "union_px": union,
        "area_ratio": _round(area_ratio, 6) if area_ratio is not None else None,
        "centroid_shift_px": _round(shift, 3) if shift is not None else None,
        "foreground": {
            "reference": {**reference_info, **reference_stats},
            "candidate": {**candidate_info, **candidate_stats},
        },
    }
    result = _make_result(check, "fail" if failures else "pass", paths=paths, metrics=metrics, failures=failures)
    preview = None
    if failures and context.get("want_preview"):
        preview = _silhouette_preview(cv2, np, reference_mask, candidate_mask, check, failures, context["max_preview_px"])
    return result, preview


def _evaluate_check(cv2, np, check: dict, base_dir: Path, context: dict):
    kind = check["kind"]
    if kind == "image_sanity":
        return _eval_sanity(cv2, np, check, base_dir, context)
    if kind == "image_diff":
        return _eval_diff(cv2, np, check, base_dir, context)
    if kind == "silhouette_similarity":
        return _eval_silhouette(cv2, np, check, base_dir, context)
    raise ValueError(f"Unsupported image QA check kind: {kind}")


def _write_image(cv2, path: Path, image, *, quality: int = 88) -> None:
    suffix = path.suffix.lower()
    if suffix in (".jpg", ".jpeg"):
        extension = ".jpg"
        params = [cv2.IMWRITE_JPEG_QUALITY, int(quality)]
    elif suffix == ".png":
        extension = ".png"
        params = [cv2.IMWRITE_PNG_COMPRESSION, 6]
    else:
        raise ValueError(f"Image output must end with .jpg, .jpeg or .png: {path}")
    ok, encoded = cv2.imencode(extension, image, params)
    if not ok:
        raise RuntimeError(f"OpenCV could not encode image: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encoded.tobytes())


def _compose_sheet(cv2, np, items: list[tuple[dict, dict, object]], max_preview_px: int):
    columns = 2
    tile_width = min(480, max_preview_px)
    tile_height = min(320, max_preview_px)
    gap = 10
    header_height = 34
    rows = (len(items) + columns - 1) // columns
    width = columns * tile_width + (columns + 1) * gap
    height = header_height + rows * (tile_height + gap) + gap
    sheet = np.full((height, width, 3), (31, 27, 24), dtype=np.uint8)
    cv2.putText(
        sheet, f"Image QA flagged checks: {len(items)}",
        (gap, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (238, 240, 244), 1, cv2.LINE_AA,
    )
    for index, (_check, _result, preview) in enumerate(items):
        fitted = _resize_to_fit(cv2, preview, tile_width, tile_height)
        x = gap + (index % columns) * (tile_width + gap)
        y = header_height + gap + (index // columns) * (tile_height + gap)
        px = x + (tile_width - fitted.shape[1]) // 2
        py = y + (tile_height - fitted.shape[0]) // 2
        sheet[py:py + fitted.shape[0], px:px + fitted.shape[1]] = fitted
    return sheet


def _preflight_error(error_type: str, message: str, spec: str | None = None) -> dict:
    return {
        "status": "error",
        "passed": False,
        "error_type": error_type,
        "error": message,
        "spec": spec,
        "summary": {"total": 0, "passed": 0, "failed": 0, "unverified": 0},
        "checks": [],
        "first_failure": {
            "check_id": None,
            "kind": None,
            "status": "unverified",
            "code": "invalid_spec",
            "message": message,
        },
        "artifacts": {"directory": None, "previews": [], "sheet": None, "sheet_tiles": 0, "sheet_omitted": 0},
    }


def _dependency_error(spec_path: Path, planned: int, exc: Exception) -> dict:
    message = (
        "image-qa requires the optional host dependency 'opencv-python-headless' (with numpy). "
        f"Install it with: {_OPENCV_INSTALL_HINT}. Import error: {type(exc).__name__}: {exc}"
    )
    return {
        "status": "error",
        "passed": False,
        "error_type": "MissingDependency",
        "error": message,
        "spec": str(spec_path),
        "backend": {"name": "opencv", "available": False, "error": f"{type(exc).__name__}: {exc}"},
        "summary": {"total": planned, "passed": 0, "failed": 0, "unverified": planned},
        "checks": [],
        "first_failure": {
            "check_id": None,
            "kind": None,
            "status": "unverified",
            "code": "missing_dependency",
            "message": message,
        },
        "artifacts": {"directory": None, "previews": [], "sheet": None, "sheet_tiles": 0, "sheet_omitted": 0},
    }


def _first_failure(check: dict | None) -> dict | None:
    if check is None:
        return None
    base = {"check_id": check["id"], "kind": check["kind"], "status": check["status"]}
    if check["status"] == "fail" and check.get("failures"):
        failure = check["failures"][0]
        return {
            **base,
            "code": failure.get("code"),
            "metric": failure.get("metric"),
            "measured": failure.get("measured"),
            "operator": failure.get("operator"),
            "threshold": failure.get("threshold"),
            "units": failure.get("units"),
            "message": failure.get("message"),
        }
    error = check.get("evidence_error") or {}
    return {
        **base,
        "code": error.get("code", "unverified"),
        "message": error.get("message") or check.get("message"),
    }


def run(
    spec_path,
    *,
    base_dir=None,
    artifacts_dir=None,
    sheet=None,
    max_preview_px: int = _DEFAULT_PREVIEW_PX,
) -> dict:
    """Run declared image checks and return a compact, fail-closed report."""
    spec_file = Path(spec_path).expanduser().resolve()
    if not isinstance(max_preview_px, int) or isinstance(max_preview_px, bool) or not (
        _MIN_PREVIEW_PX <= max_preview_px <= _MAX_PREVIEW_PX
    ):
        return _preflight_error(
            "ValueError",
            f"--max-preview-px must be an integer between {_MIN_PREVIEW_PX} and {_MAX_PREVIEW_PX}.",
            spec=str(spec_file),
        )
    sheet_path = Path(sheet).expanduser().resolve() if sheet else None
    if sheet_path is not None and sheet_path.suffix.lower() not in (".jpg", ".jpeg", ".png"):
        return _preflight_error("ValueError", "Sheet output must end with .jpg, .jpeg or .png.", spec=str(spec_file))
    if artifacts_dir is not None and Path(artifacts_dir).expanduser().resolve().exists() and not Path(artifacts_dir).expanduser().resolve().is_dir():
        return _preflight_error("ValueError", "Artifacts output path exists and is not a directory.", spec=str(spec_file))
    try:
        spec = load_image_qa_spec(spec_file)
    except Exception as exc:
        return _preflight_error(type(exc).__name__, str(exc), spec=str(spec_file))
    base = Path(base_dir).expanduser().resolve() if base_dir is not None else spec_file.parent
    try:
        cv2, np = _import_opencv()
    except Exception as exc:
        return _dependency_error(spec_file, len(spec["checks"]), exc)
    backend = {
        "name": "opencv",
        "available": True,
        "version": str(getattr(cv2, "__version__", "unknown")),
        "numpy_version": str(getattr(np, "__version__", "unknown")),
    }
    artifacts_root = Path(artifacts_dir).expanduser().resolve() if artifacts_dir is not None else None
    want_preview = artifacts_root is not None or sheet_path is not None
    context = {"want_preview": want_preview, "max_preview_px": int(max_preview_px)}
    checks_out: list[dict] = []
    preview_entries: list[dict] = []
    preview_items: list[tuple[dict, dict, object]] = []
    for index, check in enumerate(spec["checks"]):
        try:
            result, preview = _evaluate_check(cv2, np, check, base, context)
        except Exception as exc:
            result = _unverified(
                check,
                _paths_for(check, base),
                ImageEvidenceError("check_error", f"Internal image QA error: {type(exc).__name__}: {exc}"),
            )
            preview = None
        if result["status"] != "pass" and preview is not None:
            if artifacts_root is not None:
                preview_path = artifacts_root / f"{index:02d}_{check['id']}.jpg"
                try:
                    _write_image(cv2, preview_path, preview)
                    result["artifacts"] = [str(preview_path)]
                    preview_entries.append({
                        "check_id": check["id"],
                        "kind": check["kind"],
                        "status": result["status"],
                        "path": str(preview_path),
                    })
                except Exception as exc:
                    result["preview_error"] = f"{type(exc).__name__}: {exc}"
            preview_items.append((check, result, preview))
        checks_out.append(result)

    sheet_written = None
    sheet_tiles = 0
    sheet_omitted = 0
    sheet_error = None
    if sheet_path is not None and preview_items:
        used = preview_items[:MAX_SHEET_TILES]
        omitted = len(preview_items) - len(used)
        try:
            sheet_image = used[0][2] if len(used) == 1 else _compose_sheet(cv2, np, used, max_preview_px)
            _write_image(cv2, sheet_path, sheet_image)
            sheet_written = str(sheet_path)
            sheet_tiles = len(used)
            sheet_omitted = omitted
        except Exception as exc:
            sheet_error = f"{type(exc).__name__}: {exc}"

    total = len(checks_out)
    passed_count = sum(1 for item in checks_out if item["status"] == "pass")
    failed_count = sum(1 for item in checks_out if item["status"] == "fail")
    unverified_count = sum(1 for item in checks_out if item["status"] == "unverified")
    passed = total > 0 and passed_count == total and failed_count == 0 and unverified_count == 0
    artifacts = {
        "directory": str(artifacts_root) if preview_entries and artifacts_root is not None else None,
        "previews": preview_entries,
        "sheet": sheet_written,
        "sheet_tiles": sheet_tiles,
        "sheet_omitted": sheet_omitted,
    }
    if sheet_error is not None:
        artifacts["sheet_error"] = sheet_error
    if sheet_path is not None and sheet_written is None and sheet_error is None:
        artifacts["sheet_note"] = "No visual evidence for non-passing checks; sheet not written."
    first_non_pass = next((item for item in checks_out if item["status"] != "pass"), None)
    return {
        "status": "ok" if passed else "error",
        "passed": passed,
        "spec": str(spec_file),
        "base_dir": str(base),
        "backend": backend,
        "summary": {
            "total": total,
            "passed": passed_count,
            "failed": failed_count,
            "unverified": unverified_count,
        },
        "checks": checks_out,
        "first_failure": _first_failure(first_non_pass),
        "artifacts": artifacts,
    }


def cli_main(argv: list[str]) -> dict:
    p = argparse.ArgumentParser(
        description="Run optional OpenCV-backed render/image QA from a declarative spec."
    )
    p.add_argument("--spec", required=True, help="Image QA JSON specification path.")
    p.add_argument("--base-dir", default=None, help="Base directory for relative image paths (default: spec directory).")
    p.add_argument("--artifacts-dir", default=None, help="Directory for downscaled annotated previews of failing checks.")
    p.add_argument("--sheet", default=None, help="Optional .jpg/.png contact sheet of flagged checks (written only when needed).")
    p.add_argument("--max-preview-px", type=int, default=_DEFAULT_PREVIEW_PX, help="Maximum preview dimension in pixels (64-2048).")
    ns = p.parse_args(argv)
    return run(
        ns.spec,
        base_dir=ns.base_dir,
        artifacts_dir=ns.artifacts_dir,
        sheet=ns.sheet,
        max_preview_px=ns.max_preview_px,
    )
