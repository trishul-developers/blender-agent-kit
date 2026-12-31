"""Host-only tests for optional OpenCV render/image QA and its delivery gate."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from shared import deliver, image_qa
from shared.channel_pack import encode_png
from shared.portable_schema import read_json, validate_schema
from tools.validate_skills import validate_json_instance, validate_schema_document

ROOT = Path(__file__).resolve().parents[1]
ENTRY = ROOT / "skills/core/blender-core/scripts/run.py"
EXAMPLE = ROOT / "skills/core/blender-asset-qa/references/image-qa.example.json"
HAS_CV2 = importlib.util.find_spec("cv2") is not None

BG = (0.12, 0.14, 0.18)
SUBJECT = (0.72, 0.55, 0.22)


def _write_png(path: Path, array, bit_depth: int = 8) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encode_png(np.asarray(array, dtype=np.float32), bit_depth))


def _textured_block(block, color=SUBJECT):
    block[:] = color
    block[::6, :, :] *= 0.55
    block[:, ::8, :] *= 0.8
    height, width = block.shape[:2]
    block[height // 2:height // 2 + 8, width // 2:width // 2 + 8] = (0.95, 0.9, 0.7)
    return block


def _scene(width=160, height=100, box=(40, 20, 80, 60), background=BG):
    array = np.empty((height, width, 3), dtype=np.float32)
    array[:] = background
    x, y, bw, bh = box
    if bw > 0 and bh > 0:
        _textured_block(array[y:y + bh, x:x + bw])
    return array


def _cutout(width=100, height=80, box=(20, 15, 40, 50)):
    array = np.zeros((height, width, 4), dtype=np.float32)
    x, y, bw, bh = box
    _textured_block(array[y:y + bh, x:x + bw, :3])
    array[y:y + bh, x:x + bw, 3] = 1.0
    return array


def _write_spec(root: Path, checks, filename: str = "image-qa.json", **extra) -> Path:
    path = root / filename
    path.write_text(json.dumps({
        "schema_version": "1.0",
        **extra,
        "checks": checks,
    }), encoding="utf-8")
    return path


def _sanity_check(cid: str, image: str, **extra) -> dict:
    return {"id": cid, "kind": "image_sanity", "image": image, **extra}


def _entrypoint():
    spec = importlib.util.spec_from_file_location("bak_image_qa_entry", ENTRY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ImageQASchemaTests(unittest.TestCase):
    def test_schema_example_and_portable_validation(self):
        schema = read_json(ROOT / "schemas/image-qa.schema.json")
        self.assertEqual(validate_schema_document(schema, "image-qa", require_jsonschema=False), [])
        try:
            import jsonschema  # noqa: F401
        except ImportError:
            pass
        else:
            self.assertEqual(validate_schema_document(schema, "image-qa", require_jsonschema=True), [])
            example = read_json(EXAMPLE)
            self.assertEqual(
                validate_json_instance(example, schema, "image-qa example", require_jsonschema=True),
                [],
            )
        validate_schema(read_json(EXAMPLE), schema)
        loaded = image_qa.load_image_qa_spec(EXAMPLE)
        self.assertEqual(loaded["schema_version"], "1.0")
        self.assertEqual(
            [check["kind"] for check in loaded["checks"]],
            ["image_sanity", "image_sanity", "image_diff", "silhouette_similarity"],
        )

    def test_portable_validator_rejects_bad_specs_without_optional_deps(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad_version = _write_spec(root, [_sanity_check("a", "a.png", min_width=2)])
            raw = json.loads(bad_version.read_text(encoding="utf-8"))
            raw["schema_version"] = "2.0"
            bad_version.write_text(json.dumps(raw), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "expected '1.0'"):
                image_qa.load_image_qa_spec(bad_version)

            unknown_kind = _write_spec(root, [{"id": "a", "kind": "histogram", "image": "a.png"}])
            with self.assertRaises(ValueError):
                image_qa.load_image_qa_spec(unknown_kind)

            nested = _write_spec(root, [_sanity_check("a", "a.png", min_coverage="lots", foreground={"mode": "alpha"})])
            with self.assertRaisesRegex(ValueError, r"min_coverage"):
                image_qa.load_image_qa_spec(nested)

            extra_property = _write_spec(root, [_sanity_check("a", "a.png", min_width=2, surprise=True)])
            with self.assertRaisesRegex(ValueError, "not permitted"):
                image_qa.load_image_qa_spec(extra_property)

            duplicate = root / "duplicate.json"
            duplicate.write_text('{"schema_version":"1.0","schema_version":"1.0","checks":[]}', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Duplicate JSON key"):
                image_qa.load_image_qa_spec(duplicate)

            nonfinite = root / "nonfinite.json"
            nonfinite.write_text(
                '{"schema_version":"1.0","checks":[{"id":"a","kind":"image_sanity","image":"a.png","min_std_luma":NaN}]}',
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "Non-finite"):
                image_qa.load_image_qa_spec(nonfinite)

    def test_semantic_validation_fails_closed(self):
        cases = [
            ([], "minItems|item count"),
            ([_sanity_check("dup", "a.png", min_width=1), _sanity_check("dup", "b.png", min_width=1)], "duplicate check id"),
            ([_sanity_check("a", "a.png")], "at least one image_sanity gate"),
            ([_sanity_check("a", "a.png", min_coverage=0.1)], "needs a foreground rule"),
            ([_sanity_check("a", "a.png", min_coverage=0.5, max_coverage=0.2, foreground={"mode": "alpha"})], "min_coverage greater"),
            ([_sanity_check("a", "a.png", min_std_luma=1, black_clip_threshold=250, white_clip_threshold=250)], "black_clip_threshold below"),
            ([{"id": "a", "kind": "image_diff", "reference": "a.png", "candidate": "b.png"}], "at least one image_diff gate"),
            ([{"id": "a", "kind": "image_diff", "reference": "a.png", "candidate": "b.png", "min_changed_fraction": 0.5, "max_changed_fraction": 0.1}], "min_changed_fraction greater"),
            ([{"id": "a", "kind": "silhouette_similarity", "reference": "a.png", "candidate": "b.png", "min_iou": 0.5}], "needs a foreground rule"),
            ([{"id": "a", "kind": "silhouette_similarity", "reference": "a.png", "candidate": "b.png", "foreground": {"mode": "alpha"}, "min_iou": 0}], "outside allowed bounds"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for index, (checks, pattern) in enumerate(cases):
                with self.subTest(index=index, pattern=pattern):
                    spec = root / f"bad-{index}.json"
                    spec.write_text(json.dumps({"schema_version": "1.0", "checks": checks}), encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, pattern):
                        image_qa.load_image_qa_spec(spec)

    def test_missing_spec_and_dependency_are_structured_errors(self):
        missing = image_qa.run("does-not-exist-image-qa.json")
        self.assertEqual(missing["status"], "error")
        self.assertFalse(missing["passed"])
        self.assertEqual(missing["error_type"], "FileNotFoundError")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_png(root / "good.png", _scene())
            spec = _write_spec(root, [_sanity_check("good", "good.png", min_std_luma=5)])
            with patch.object(image_qa, "_import_opencv", side_effect=ImportError("cv2 unavailable")):
                result = image_qa.run(spec)
            self.assertEqual(result["status"], "error")
            self.assertFalse(result["passed"])
            self.assertEqual(result["error_type"], "MissingDependency")
            self.assertEqual(result["first_failure"]["status"], "unverified")
            self.assertEqual(result["first_failure"]["code"], "missing_dependency")
            self.assertIn("opencv-python-headless", result["error"])
            self.assertEqual(result["summary"], {"total": 1, "passed": 0, "failed": 0, "unverified": 1})


    def test_missing_opencv_in_subprocess_blocks_image_qa_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shadow = root / "shadow"
            shadow.mkdir()
            (shadow / "cv2.py").write_text(
                "raise ImportError('blocked cv2 for test')\n", encoding="utf-8"
            )
            spec = _write_spec(root, [_sanity_check("x", "x.png", min_std_luma=1.0)])
            env = dict(os.environ)
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            env["PYTHONPATH"] = os.pathsep.join(
                [str(shadow)] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else [])
            )
            failed = subprocess.run(
                [sys.executable, "-B", str(ENTRY), "image-qa", "--spec", str(spec)],
                cwd=ROOT, env=env, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(failed.returncode, 1, failed.stderr)
            result = json.loads(failed.stdout)
            self.assertEqual(result["status"], "error")
            self.assertFalse(result["passed"])
            self.assertEqual(result["error_type"], "MissingDependency")
            self.assertEqual(result["first_failure"]["status"], "unverified")
            self.assertEqual(result["first_failure"]["code"], "missing_dependency")
            self.assertIn("opencv-python-headless", result["error"])

            discovery = subprocess.run(
                [sys.executable, "-B", str(ENTRY), "capabilities", "--json"],
                cwd=ROOT, env=env, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(discovery.returncode, 0, discovery.stderr)
            payload = json.loads(discovery.stdout)
            self.assertEqual(payload["status"], "ok")
            self.assertIn("image-qa", {row["name"] for row in payload["commands"]})
            self.assertIn("opencv-python-headless", payload["notes"]["image_qa"])


@unittest.skipUnless(HAS_CV2, "opencv-python-headless is required for functional image QA tests")
class ImageQAFunctionalTests(unittest.TestCase):
    def test_sanity_pass_metrics_and_no_artifacts_for_passing_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_png(root / "hero.png", _scene())
            spec = _write_spec(root, [_sanity_check(
                "hero", "hero.png",
                expected_size=[160, 100],
                min_std_luma=5.0,
                max_white_clip_fraction=0.01,
                max_black_clip_fraction=0.05,
                min_edge_density=0.001,
                foreground={"mode": "border", "tolerance": 24, "border_px": 2},
                min_coverage=0.05,
                max_coverage=0.8,
                min_margin_px=8,
            )])
            artifacts = root / "artifacts"
            sheet = root / "flagged.jpg"
            report = image_qa.run(spec, artifacts_dir=artifacts, sheet=sheet)
            self.assertEqual(report["status"], "ok", report)
            self.assertTrue(report["passed"])
            self.assertIsNone(report["first_failure"])
            self.assertEqual(report["summary"], {"total": 1, "passed": 1, "failed": 0, "unverified": 0})
            check = report["checks"][0]
            self.assertEqual(check["status"], "pass")
            self.assertTrue(check["passed"])
            self.assertEqual(check["metrics"]["width"], 160)
            self.assertEqual(check["metrics"]["height"], 100)
            self.assertEqual(check["metrics"]["foreground"]["mode"], "border")
            self.assertEqual(check["metrics"]["foreground"]["margin_px"], 20)
            self.assertAlmostEqual(check["metrics"]["foreground"]["coverage_fraction"], 0.3, places=2)
            self.assertGreater(check["metrics"]["std_luma"], 5.0)
            self.assertEqual(report["artifacts"]["previews"], [])
            self.assertIsNone(report["artifacts"]["sheet"])
            self.assertIsNone(report["artifacts"]["directory"])
            self.assertFalse(artifacts.exists())
            self.assertFalse(sheet.exists())
            json.dumps(report)

    def test_sanity_failures_and_unverified_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_png(root / "blank.png", np.full((40, 40, 3), 0.5, dtype=np.float32))
            _write_png(root / "white.png", np.ones((30, 30, 3), dtype=np.float32))
            _write_png(root / "black.png", np.zeros((30, 30, 3), dtype=np.float32))
            _write_png(root / "cropped.png", _scene(box=(0, 20, 80, 60)))
            _write_png(root / "small_subject.png", _scene(box=(70, 45, 8, 8)))
            _write_png(root / "tiny.png", np.full((2, 2, 3), 0.5, dtype=np.float32))
            (root / "broken.png").write_bytes(b"not an image")
            varied_bg = _scene(box=(0, 0, 0, 0))
            varied_bg += np.linspace(0.0, 0.02, 160, dtype=np.float32)[None, :, None]
            _write_png(root / "empty_foreground.png", varied_bg)

            def check_result(checks, **kwargs):
                spec = _write_spec(root, checks)
                return image_qa.run(spec, **kwargs)

            flat = check_result([_sanity_check("flat", "blank.png", min_std_luma=5.0)])
            self.assertEqual(flat["status"], "error")
            self.assertEqual(flat["checks"][0]["status"], "fail")
            self.assertEqual(flat["first_failure"]["code"], "image_flat")
            self.assertEqual(flat["first_failure"]["measured"], 0.0)

            mismatch = check_result([_sanity_check("size", "cropped.png", expected_size=[160, 101], min_width=161, min_height=101)])
            codes = [failure["code"] for failure in mismatch["checks"][0]["failures"]]
            self.assertEqual(codes, ["image_size_mismatch", "image_too_narrow", "image_too_short"])

            clipped = check_result([
                _sanity_check("white", "white.png", max_white_clip_fraction=0.1),
                _sanity_check("black", "black.png", max_black_clip_fraction=0.1),
            ])
            self.assertEqual([check["status"] for check in clipped["checks"]], ["fail", "fail"])
            self.assertEqual(clipped["checks"][0]["failures"][0]["code"], "white_clipped")
            self.assertEqual(clipped["checks"][1]["failures"][0]["code"], "black_clipped")

            framing = check_result([
                _sanity_check("low", "small_subject.png", foreground={"mode": "border", "tolerance": 24, "border_px": 1}, min_coverage=0.1),
                _sanity_check("high", "cropped.png", foreground={"mode": "border", "tolerance": 24, "border_px": 1}, max_coverage=0.2),
                _sanity_check("crop", "cropped.png", foreground={"mode": "border", "tolerance": 24, "border_px": 1}, min_margin_px=8),
                _sanity_check("empty", "empty_foreground.png", foreground={"mode": "color", "rgb": [31, 36, 46], "tolerance": 24}, min_margin_px=0),
            ])
            self.assertEqual(
                [check["failures"][0]["code"] for check in framing["checks"]],
                ["coverage_low", "coverage_high", "subject_cropped", "empty_foreground"],
            )

            missing = check_result([_sanity_check("missing", "missing.png", min_std_luma=1)])
            self.assertEqual(missing["checks"][0]["status"], "unverified")
            self.assertEqual(missing["first_failure"]["code"], "image_missing")
            self.assertEqual(missing["checks"][0]["evidence_error"]["code"], "image_missing")

            corrupt = check_result([_sanity_check("broken", "broken.png", min_std_luma=1)])
            self.assertEqual(corrupt["checks"][0]["status"], "unverified")
            self.assertEqual(corrupt["first_failure"]["code"], "image_unreadable")

            no_alpha = check_result([_sanity_check("rgb", "cropped.png", foreground={"mode": "alpha", "alpha_threshold": 8}, min_coverage=0.1)])
            self.assertEqual(no_alpha["checks"][0]["status"], "unverified")
            self.assertEqual(no_alpha["first_failure"]["code"], "missing_alpha_channel")

            tiny = check_result([_sanity_check("tiny", "tiny.png", foreground={"mode": "border", "border_px": 1}, min_coverage=0.1)])
            self.assertEqual(tiny["checks"][0]["status"], "unverified")
            self.assertEqual(tiny["first_failure"]["code"], "invalid_border_region")

    def test_16bit_and_grayscale_images_are_read_safely(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_png(root / "deep.png", _scene(), bit_depth=16)
            gray = _scene()[..., 0]
            _write_png(root / "gray.png", gray)
            spec = _write_spec(root, [
                _sanity_check("deep", "deep.png", min_std_luma=5.0, foreground={"mode": "border", "border_px": 2}, min_coverage=0.05),
                _sanity_check("gray", "gray.png", min_std_luma=5.0),
            ])
            report = image_qa.run(spec)
            self.assertEqual(report["status"], "ok", report)
            self.assertEqual(report["checks"][0]["metrics"]["bit_depth"], 16)
            self.assertEqual(report["checks"][1]["metrics"]["source_channels"], 1)

    def test_image_diff_gates_similarity_and_mismatches(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            reference = _scene()
            changed = reference.copy()
            changed[10:30, 10:40] = (0.95, 0.25, 0.15)
            _write_png(root / "reference.png", reference)
            _write_png(root / "changed.png", changed)
            _write_png(root / "wide.png", _scene(width=161))

            spec = _write_spec(root, [
                {"id": "same", "kind": "image_diff", "reference": "reference.png", "candidate": "reference.png",
                 "max_mean_abs_diff": 0.0, "max_changed_fraction": 0.0},
            ])
            same = image_qa.run(spec)
            self.assertEqual(same["status"], "ok", same)
            self.assertEqual(same["checks"][0]["metrics"]["changed_fraction"], 0.0)

            similar = _write_spec(root, [
                {"id": "must_differ", "kind": "image_diff", "reference": "reference.png", "candidate": "reference.png",
                 "min_changed_fraction": 0.01},
            ])
            too_similar = image_qa.run(similar)
            self.assertEqual(too_similar["checks"][0]["status"], "fail")
            self.assertEqual(too_similar["first_failure"]["code"], "image_diff_too_similar")

            diff_spec = _write_spec(root, [
                {"id": "delta", "kind": "image_diff", "reference": "reference.png", "candidate": "changed.png",
                 "channel_threshold": 12, "max_changed_fraction": 0.01, "max_mean_abs_diff": 0.5},
                {"id": "width", "kind": "image_diff", "reference": "reference.png", "candidate": "wide.png",
                 "max_changed_fraction": 1.0},
                {"id": "no_ref", "kind": "image_diff", "reference": "missing.png", "candidate": "changed.png",
                 "max_changed_fraction": 1.0},
                {"id": "no_cand", "kind": "image_diff", "reference": "reference.png", "candidate": "missing.png",
                 "max_changed_fraction": 1.0},
            ])
            report = image_qa.run(diff_spec)
            delta = report["checks"][0]
            self.assertEqual(delta["status"], "fail")
            self.assertEqual(
                [failure["code"] for failure in delta["failures"]],
                ["image_diff_mean_exceeded", "image_diff_changed_exceeded"],
            )
            self.assertAlmostEqual(delta["metrics"]["changed_fraction"], 600 / 16000, places=5)
            self.assertEqual(report["checks"][1]["status"], "unverified")
            self.assertEqual(report["checks"][1]["evidence_error"]["code"], "dimension_mismatch")
            self.assertEqual(report["checks"][2]["status"], "unverified")
            self.assertIn("reference:", report["checks"][2]["evidence_error"]["message"])
            self.assertEqual(report["checks"][3]["status"], "unverified")
            self.assertIn("candidate:", report["checks"][3]["evidence_error"]["message"])

    def test_silhouette_modes_iou_and_fail_closed_cases(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ref = _scene(box=(40, 20, 80, 60))
            narrow = _scene(box=(40, 20, 64, 60))
            _write_png(root / "ref.png", ref)
            _write_png(root / "narrow.png", narrow)
            _write_png(root / "wide.png", _scene(width=161))
            _write_png(root / "cut_ref.png", _cutout(box=(20, 15, 40, 50)))
            _write_png(root / "cut_empty.png", _cutout(box=(20, 15, 0, 0)))
            candidate_rgb = np.empty((80, 100, 3), dtype=np.float32)
            candidate_rgb[:] = BG
            _textured_block(candidate_rgb[15:65, 20:60])
            _write_png(root / "candidate_rgb.png", candidate_rgb)

            border = {"mode": "border", "tolerance": 24, "border_px": 2}
            spec = _write_spec(root, [
                {"id": "same", "kind": "silhouette_similarity", "reference": "ref.png", "candidate": "ref.png",
                 "foreground": border, "min_iou": 0.99},
                {"id": "narrow_fail", "kind": "silhouette_similarity", "reference": "ref.png", "candidate": "narrow.png",
                 "foreground": border, "min_iou": 0.85},
                {"id": "narrow_pass", "kind": "silhouette_similarity", "reference": "ref.png", "candidate": "narrow.png",
                 "foreground": border, "min_iou": 0.75},
                {"id": "alpha_match", "kind": "silhouette_similarity", "reference": "cut_ref.png", "candidate": "cut_ref.png",
                 "foreground": {"mode": "alpha", "alpha_threshold": 8}, "min_iou": 0.99},
                {"id": "empty", "kind": "silhouette_similarity", "reference": "cut_empty.png", "candidate": "cut_empty.png",
                 "foreground": {"mode": "alpha"}, "min_iou": 0.5},
                {"id": "one_empty", "kind": "silhouette_similarity", "reference": "cut_ref.png", "candidate": "cut_empty.png",
                 "foreground": {"mode": "alpha"}, "min_iou": 0.5},
                {"id": "mismatch", "kind": "silhouette_similarity", "reference": "ref.png", "candidate": "wide.png",
                 "foreground": border, "min_iou": 0.5},
                {"id": "no_alpha", "kind": "silhouette_similarity", "reference": "ref.png", "candidate": "ref.png",
                 "foreground": {"mode": "alpha"}, "min_iou": 0.5},
                {"id": "overrides", "kind": "silhouette_similarity", "reference": "cut_ref.png", "candidate": "candidate_rgb.png",
                 "reference_foreground": {"mode": "alpha", "alpha_threshold": 8},
                 "candidate_foreground": {"mode": "color", "rgb": [31, 36, 46], "tolerance": 24},
                 "min_iou": 0.99},
            ])
            report = image_qa.run(spec)
            statuses = {check["id"]: check["status"] for check in report["checks"]}
            self.assertEqual(statuses["same"], "pass")
            self.assertEqual(statuses["narrow_fail"], "fail")
            self.assertEqual(report["checks"][1]["first_failure"]["code"] if "first_failure" in report["checks"][1] else report["checks"][1]["failures"][0]["code"], "silhouette_iou_low")
            self.assertAlmostEqual(report["checks"][1]["metrics"]["iou"], 0.8, places=3)
            self.assertEqual(statuses["narrow_pass"], "pass")
            self.assertEqual(statuses["alpha_match"], "pass")
            self.assertEqual(statuses["empty"], "fail")
            self.assertEqual(report["checks"][4]["failures"][0]["code"], "empty_silhouette")
            self.assertEqual(statuses["one_empty"], "fail")
            self.assertEqual(report["checks"][5]["failures"][0]["code"], "silhouette_iou_low")
            self.assertEqual(report["checks"][5]["metrics"]["iou"], 0.0)
            self.assertEqual(statuses["mismatch"], "unverified")
            self.assertEqual(report["checks"][6]["evidence_error"]["code"], "dimension_mismatch")
            self.assertEqual(statuses["no_alpha"], "unverified")
            self.assertEqual(report["checks"][7]["evidence_error"]["code"], "missing_alpha_channel")
            self.assertEqual(statuses["overrides"], "pass", report["checks"][8])

    def test_artifacts_and_sheet_only_for_nonpassing_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_png(root / "good.png", _scene())
            _write_png(root / "blank.png", np.full((160, 100, 3), 0.5, dtype=np.float32))
            reference = _scene()
            changed = reference.copy()
            changed[10:30, 10:40] = (0.95, 0.25, 0.15)
            _write_png(root / "reference.png", reference)
            _write_png(root / "changed.png", changed)
            checks = [
                _sanity_check("good", "good.png", min_std_luma=5.0),
                _sanity_check("blank", "blank.png", min_std_luma=5.0, foreground={"mode": "border"}, min_coverage=0.05),
                {"id": "diff", "kind": "image_diff", "reference": "reference.png", "candidate": "changed.png",
                 "channel_threshold": 12, "max_changed_fraction": 0.005},
                _sanity_check("missing", "missing.png", min_std_luma=5.0),
            ]
            spec = _write_spec(root, checks)
            artifacts = root / "artifacts"
            sheet = artifacts / "flagged.jpg"
            report = image_qa.run(spec, artifacts_dir=artifacts, sheet=sheet, max_preview_px=320)
            self.assertEqual(report["summary"], {"total": 4, "passed": 1, "failed": 2, "unverified": 1})
            self.assertEqual([entry["check_id"] for entry in report["artifacts"]["previews"]], ["blank", "diff"])
            self.assertEqual(report["artifacts"]["sheet_tiles"], 2)
            self.assertEqual(report["artifacts"]["sheet_omitted"], 0)
            self.assertEqual(report["artifacts"]["sheet"], str(sheet.resolve()))
            self.assertTrue(sheet.is_file())
            for entry in report["artifacts"]["previews"]:
                preview_path = Path(entry["path"])
                self.assertTrue(preview_path.is_file())
                self.assertGreater(preview_path.stat().st_size, 100)
            blank_check = report["checks"][1]
            self.assertEqual(blank_check["artifacts"], [str((artifacts / "01_blank.jpg").resolve())])
            self.assertNotIn("artifacts", report["checks"][0])
            self.assertNotIn("artifacts", report["checks"][3])
            self.assertEqual(report["first_failure"]["check_id"], "blank")
            self.assertEqual(report["first_failure"]["status"], "fail")
            json.dumps(report)

    def test_sheet_is_bounded_and_omits_excess_tiles(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_png(root / "blank.png", np.full((60, 60, 3), 0.4, dtype=np.float32))
            checks = [_sanity_check(f"blank_{index}", "blank.png", min_std_luma=3.0) for index in range(7)]
            spec = _write_spec(root, checks)
            sheet = root / "sheet.png"
            report = image_qa.run(spec, sheet=sheet, max_preview_px=200)
            self.assertEqual(report["summary"]["failed"], 7)
            self.assertEqual(report["artifacts"]["previews"], [])
            self.assertEqual(report["artifacts"]["sheet_tiles"], image_qa.MAX_SHEET_TILES)
            self.assertEqual(report["artifacts"]["sheet_omitted"], 1)
            self.assertTrue(sheet.is_file())
            image = image_qa._import_opencv()[0].imdecode(
                np.frombuffer(sheet.read_bytes(), dtype=np.uint8), image_qa._import_opencv()[0].IMREAD_COLOR
            )
            self.assertIsNotNone(image)
            self.assertLessEqual(image.shape[1], 2 * 200 + 30 + 20)
            self.assertGreater(int(image.std()), 0)

    def test_preflight_option_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_png(root / "good.png", _scene())
            spec = _write_spec(root, [_sanity_check("good", "good.png", min_std_luma=5.0)])
            self.assertEqual(image_qa.run(spec, max_preview_px=10)["status"], "error")
            self.assertEqual(image_qa.run(spec, sheet=root / "sheet.bmp")["status"], "error")
            blocker = root / "file.bin"
            blocker.write_bytes(b"x")
            self.assertEqual(image_qa.run(spec, artifacts_dir=blocker)["status"], "error")

    def test_run_py_cli_and_result_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_png(root / "good.png", _scene())
            good_spec = _write_spec(root, [_sanity_check("good", "good.png", min_std_luma=5.0)])
            dest = root / "report.json"
            entry = _entrypoint()
            stream = io.StringIO()
            with patch("shared.runner.find_blender", side_effect=AssertionError("image-qa is host-only")):
                with contextlib.redirect_stdout(stream):
                    rc = entry.main(["image-qa", "--spec", str(good_spec), "--result-json", str(dest)])
            self.assertEqual(rc, 0)
            payload = json.loads(stream.getvalue())
            self.assertEqual(payload["status"], "ok")
            self.assertEqual(payload, json.loads(dest.read_text(encoding="utf-8")))
            self.assertIn("image-qa", {row["name"] for row in __import__("shared.capabilities", fromlist=["build_capabilities"]).build_capabilities(ROOT)["commands"]})

            bad_spec = _write_spec(root, [_sanity_check("missing", "missing.png", min_std_luma=5.0)])
            stream = io.StringIO()
            with contextlib.redirect_stdout(stream):
                rc = entry.main(["image-qa", "--spec", str(bad_spec)])
            self.assertEqual(rc, 1)
            self.assertEqual(json.loads(stream.getvalue())["first_failure"]["code"], "image_missing")

            help_text = __import__("shared.cli_help", fromlist=["render_subcommand_help"]).render_subcommand_help(
                ROOT, "image-qa", "shared.image_qa", mode="host"
            )
            self.assertIn("--spec", help_text)
            self.assertIn("--sheet", help_text)

    def test_deliver_image_qa_gate_blocks_before_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            blend = root / "asset.blend"
            blend.write_bytes(b"placeholder")
            _write_png(root / "good.png", _scene())
            _write_png(root / "blank.png", np.full((160, 100, 3), 0.5, dtype=np.float32))
            good_spec = _write_spec(root, [_sanity_check("good", "good.png", min_std_luma=5.0)], filename="good-spec.json")
            bad_spec = _write_spec(root, [_sanity_check("blank", "blank.png", min_std_luma=5.0)], filename="bad-spec.json")
            calls: list[str] = []

            def fake(module_name, **kwargs):
                calls.append(module_name)
                if module_name == "shared.scene_inspector":
                    return {"status": "ok", "inventory": {}}
                if module_name == "shared.qa_checks":
                    return {"status": "ok", "passed": True}
                if module_name == "shared.review_shots":
                    return {"status": "ok", "artifacts": {"hero": "hero.png"}}
                if module_name == "shared.exporter":
                    return {"status": "ok", "roundtrip": {"passed": True}}
                raise AssertionError(module_name)

            with patch.object(deliver, "run_blender_module", side_effect=fake):
                good = deliver.run(
                    blend_file=str(blend), out_dir=str(root / "out-good"),
                    image_qa_spec=str(good_spec), kit_root=ROOT,
                )
            self.assertEqual(good["status"], "ok", good)
            self.assertEqual(
                [stage["name"] for stage in good["stages"]],
                ["inspect", "qa", "review", "image_qa", "export"],
            )
            self.assertTrue(good["image_qa_gate"]["passed"])
            self.assertEqual(calls, ["shared.scene_inspector", "shared.qa_checks", "shared.review_shots", "shared.exporter"])
            self.assertFalse((root / "out-good" / "image_qa").exists())
            try:
                import jsonschema  # noqa: F401
            except ImportError:
                pass
            else:
                schema = json.loads((ROOT / "schemas/delivery.schema.json").read_text(encoding="utf-8"))
                self.assertEqual(
                    validate_json_instance(good, schema, "delivery-image-qa-good", require_jsonschema=True),
                    [],
                )

            calls.clear()
            with patch.object(deliver, "run_blender_module", side_effect=fake):
                bad = deliver.run(
                    blend_file=str(blend), out_dir=str(root / "out-bad"),
                    image_qa_spec=str(bad_spec), kit_root=ROOT,
                )
            self.assertEqual(bad["status"], "error")
            self.assertEqual(bad["failed_stage"], "image_qa")
            self.assertFalse(bad["image_qa_gate"]["passed"])
            self.assertEqual(bad["image_qa_gate"]["first_failure"]["code"], "image_flat")
            self.assertEqual(
                [stage["name"] for stage in bad["stages"]],
                ["inspect", "qa", "review", "image_qa"],
            )
            self.assertEqual(calls, ["shared.scene_inspector", "shared.qa_checks", "shared.review_shots"])
            self.assertTrue((root / "out-bad" / "image_qa" / "flagged_sheet.jpg").is_file())
            self.assertTrue((root / "out-bad" / "image_qa" / "00_blank.jpg").is_file())
            self.assertTrue(bad["stages"][-1]["gate_passed"] is False)
            try:
                import jsonschema  # noqa: F401
            except ImportError:
                pass
            else:
                schema = json.loads((ROOT / "schemas/delivery.schema.json").read_text(encoding="utf-8"))
                self.assertEqual(
                    validate_json_instance(bad, schema, "delivery-image-qa-bad", require_jsonschema=True),
                    [],
                )

            calls.clear()
            with patch.object(deliver, "run_blender_module", side_effect=fake):
                missing = deliver.run(
                    blend_file=str(blend), out_dir=str(root / "out-missing"),
                    image_qa_spec=str(root / "missing-spec.json"), kit_root=ROOT,
                )
            self.assertEqual(missing["status"], "error")
            self.assertEqual(missing["failed_stage"], "preflight")
            self.assertEqual(calls, [])

    def test_deliver_image_qa_blocks_when_opencv_dependency_is_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            blend = root / "asset.blend"
            blend.write_bytes(b"placeholder")
            good_spec = _write_spec(root, [_sanity_check("good", "good.png", min_std_luma=5.0)])

            def fake(module_name, **kwargs):
                if module_name == "shared.scene_inspector":
                    return {"status": "ok", "inventory": {}}
                if module_name == "shared.qa_checks":
                    return {"status": "ok", "passed": True}
                if module_name in ("shared.review_shots", "shared.exporter"):
                    raise AssertionError(f"must not run after missing-dependency gate: {module_name}")
                raise AssertionError(module_name)

            with patch.object(deliver, "run_blender_module", side_effect=fake), patch.object(
                image_qa, "_import_opencv", side_effect=ImportError("cv2 unavailable")
            ):
                result = deliver.run(
                    blend_file=str(blend), out_dir=str(root / "out"),
                    image_qa_spec=str(good_spec), no_review=True, kit_root=ROOT,
                )
            self.assertEqual(result["status"], "error")
            self.assertEqual(result["failed_stage"], "image_qa")
            self.assertFalse(result["image_qa_gate"]["passed"])
            self.assertEqual(result["image_qa_gate"]["first_failure"]["status"], "unverified")
            self.assertEqual(result["image_qa_gate"]["first_failure"]["code"], "missing_dependency")
            stage = result["stages"][-1]
            self.assertEqual(stage["name"], "image_qa")
            self.assertEqual(stage["result"]["error_type"], "MissingDependency")
            self.assertFalse((root / "out" / "export").exists())

    def test_deliver_image_qa_blocks_unverified_and_can_skip_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            blend = root / "asset.blend"
            blend.write_bytes(b"placeholder")
            missing_spec = _write_spec(root, [_sanity_check("gone", "gone.png", min_std_luma=5.0)])

            def fake(module_name, **kwargs):
                if module_name == "shared.scene_inspector":
                    return {"status": "ok", "inventory": {}}
                if module_name == "shared.qa_checks":
                    return {"status": "ok", "passed": True}
                if module_name in ("shared.review_shots", "shared.exporter"):
                    raise AssertionError(f"must not run after image-qa gate: {module_name}")
                raise AssertionError(module_name)

            with patch.object(deliver, "run_blender_module", side_effect=fake):
                result = deliver.run(
                    blend_file=str(blend), out_dir=str(root / "out"),
                    image_qa_spec=str(missing_spec), no_review=True, kit_root=ROOT,
                )
            self.assertEqual(result["status"], "error")
            self.assertEqual(result["failed_stage"], "image_qa")
            self.assertEqual(result["image_qa_gate"]["first_failure"]["status"], "unverified")
            self.assertEqual(result["image_qa_gate"]["first_failure"]["code"], "image_missing")
            self.assertEqual([stage["name"] for stage in result["stages"]], ["inspect", "qa", "image_qa"])


if __name__ == "__main__":
    unittest.main()
