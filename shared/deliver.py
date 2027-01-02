"""QA-gated host orchestration for a source-ready Blender asset."""
from __future__ import annotations

import argparse
import math
import time
from pathlib import Path

from shared import image_qa
from shared.paths import resolve_kit_root
from shared.runner import run_blender_module


def _append(args: list[str], flag: str, value) -> None:
    if value is not None:
        args.extend([flag, str(value)])


def _stage(
    name: str,
    module: str,
    module_args: list[str],
    *,
    blend_file: str | None,
    blender_exe: str | None,
    addons: list[str] | None,
    kit_root: Path,
    timeout_sec: int,
) -> dict:
    started = time.perf_counter()
    result = run_blender_module(
        module,
        module_args=module_args,
        blend_file=blend_file,
        addons=addons,
        blender_exe=blender_exe,
        kit_root=kit_root,
        timeout_sec=timeout_sec,
    )
    elapsed_ms = round((time.perf_counter() - started) * 1000.0, 3)
    return {
        "name": name,
        "status": "ok" if result.get("status") == "ok" else "error",
        "duration_ms": elapsed_ms,
        "result": result,
    }


def _check_motion_evidence(result, spec_path, profile_path, *, baked, exported):
    """Do not accept a success flag in place of measurements from the requested stages."""
    from shared.motion_verify import LOADED, load_joint_limits, load_motion_spec, resolve_finger_rotation_caps, surface_checks

    spec = load_motion_spec(spec_path)
    profile = load_joint_limits(profile_path) if profile_path else {}
    limits = spec.get("joint_limits_checks", {})
    pairs = {p["id"]: p for p in spec.get("surface_pairs", [])}
    stages = {"source_blend": result["source_report"]}
    if baked:
        stages["baked_blend"] = result["baked_report"]
    if exported:
        stages["fbx_roundtrip"] = result["fbx_roundtrip"]["motion_report"]
    for clip in spec["clips"]:
        requested = limits.get("requested_joints", []) + clip.get("requested_joints", [])
        caps = resolve_finger_rotation_caps(clip, profile, requested or None) if limits.get("enabled", True) else {}
        for stage, report in stages.items():
            label = f"{stage}: {clip['name']}"
            row = report["clips"][clip["name"]]
            frames = row["frames_evaluated"]
            if row["passed"] is not True or type(frames) is not int or frames < 1:
                raise ValueError(f"{label}: missing clip measurements")
            for joint, cap in caps.items():
                data = row["finger_continuity"]["joints"][joint]
                if (frames < 2 or data["pairs_checked"] != frames - 1 or data["frames_covered"] != frames
                        or not math.isfinite(data["max_deg_per_tick"])
                        or data["max_deg_per_tick"] > cap["max_deg_per_tick"] + 1e-4):
                    raise ValueError(f"{label}: incomplete finger evidence for {joint}")
            for interval in clip.get("surface_intervals", []):
                if not interval.get("required", True) or not interval.get("tolerances"):
                    continue
                surface = row["surface_intervals"][interval["id"]]
                coverage = surface["coverage"]
                for metric, threshold, *_ in surface_checks(interval, pairs[interval["pair"]]):
                    loaded = interval["role"] in LOADED and metric in ("gap_mm", "drift_mm", "twist_deg")
                    expected = coverage["declared_samples" if loaded else "scheduled"]
                    worst = surface["worst"][metric]
                    if (surface["status"] != "pass" or not coverage["boundaries_sampled"]
                            or not 0 < expected <= frames or coverage["measured"][metric] != expected
                            or worst["violated"] or not math.isfinite(worst["measured"])
                            or worst["threshold"] != round(float(interval["tolerances"][threshold]), 6)):
                        raise ValueError(f"{label}: incomplete {metric} evidence for {interval['id']}")


def run(
    *,
    blend_file: str,
    target: str = "unity",
    asset_class: str = "solid_prop",
    texture_profile: str | None = None,
    project_profile: str | None = None,
    out_dir: str = "delivery",
    blender_exe: str | None = None,
    addons: list[str] | None = None,
    device: str = "auto",
    review_style: str = "technical",
    review_preset: str | None = None,
    reference_fbx: str | None = None,
    bundle_spec: str | None = None,
    asset_id: str | None = None,
    export_category: str | None = None,
    rig_type: str = "none",
    uv1_source: str = "blender",
    pack_input_dir: str | None = None,
    material: str | None = None,
    pack_size: int | None = None,
    detect_normal_y: bool = False,
    no_review: bool = False,
    no_export: bool = False,
    joint_limits: str | None = None,
    motion_spec: str | None = None,
    fixtures: str | None = None,
    baked_blend: str | None = None,
    image_qa_spec: str | None = None,
    strict_warnings: bool = False,
    continue_on_qa_error: bool = False,
    timeout_sec: int = 600,
    kit_root: Path | None = None,
) -> dict:
    root = (kit_root or resolve_kit_root()).resolve()
    blend = Path(blend_file).expanduser().resolve()
    if not blend.is_file():
        return {
            "status": "error",
            "failed_stage": "preflight",
            "error": f"Blend file not found: {blend}",
            "stages": [],
        }
    baked = Path(baked_blend).expanduser().resolve() if baked_blend else None
    if baked and (not motion_spec or not baked.is_file()) or fixtures and not joint_limits:
        return {"status": "error", "failed_stage": "preflight", "stages": [],
                "error": "--baked-blend requires an existing bake and --motion-spec; --fixtures requires --joint-limits."}
    image_qa_path = Path(image_qa_spec).expanduser().resolve() if image_qa_spec else None
    if image_qa_path is not None and not image_qa_path.is_file():
        return {"status": "error", "failed_stage": "preflight", "stages": [],
                "error": f"Image QA spec not found: {image_qa_path}"}
    asset_blend = str(baked or blend)

    output = Path(out_dir).expanduser().resolve()
    output.mkdir(parents=True, exist_ok=True)
    stages: list[dict] = []
    total_started = time.perf_counter()

    common = ["--target", target]
    if project_profile:
        common += ["--project-profile", project_profile]

    inspect_stage = _stage(
        "inspect", "shared.scene_inspector", common,
        blend_file=asset_blend, blender_exe=blender_exe, addons=addons,
        kit_root=root, timeout_sec=timeout_sec,
    )
    stages.append(inspect_stage)
    if inspect_stage["status"] != "ok":
        return _failed("inspect", stages, total_started)

    qa_args = [*common, "--asset-class", asset_class]
    qa_stage = _stage(
        "qa", "shared.qa_checks", qa_args,
        blend_file=asset_blend, blender_exe=blender_exe, addons=addons,
        kit_root=root, timeout_sec=timeout_sec,
    )
    qa_passed = bool(qa_stage["result"].get("passed", False))
    qa_stage["gate_passed"] = qa_passed
    if not qa_passed:
        qa_stage["status"] = "error"
    stages.append(qa_stage)
    if not qa_passed and not continue_on_qa_error:
        result = _failed("qa", stages, total_started)
        result["qa_gate"] = {
            "passed": False,
            "override_used": False,
            "expensive_stages_skipped": True,
        }
        result["retry"] = {
            "recommended_from": "inspect",
            "message": "Fix QA findings, then rerun deliver. Inspect and QA are intentionally re-executed.",
        }
        return result

    if pack_input_dir:
        if not asset_id or not material:
            return _preflight_after_stages(
                "pack",
                "pack_input_dir requires both --asset-id and --material",
                stages,
                total_started,
            )
        pack_args = [
            "--target", target,
            "--asset-id", asset_id,
            "--material", material,
            "--input-dir", pack_input_dir,
            "--out", str(output / "packed"),
        ]
        if texture_profile:
            pack_args += ["--profile", texture_profile]
        if project_profile:
            pack_args += ["--project-profile", project_profile]
        if pack_size is not None:
            pack_args += ["--size", str(pack_size)]
        if detect_normal_y:
            pack_args.append("--detect-normal-y")
        pack_stage = _stage(
            "pack", "shared.channel_pack", pack_args,
            blend_file=None, blender_exe=blender_exe, addons=addons,
            kit_root=root, timeout_sec=timeout_sec,
        )
        stages.append(pack_stage)
        if pack_stage["status"] != "ok":
            return _failed("pack", stages, total_started)

    if not no_review:
        review_args = [
            "--target", target,
            "--style", review_style,
            "--device", device,
            "--out", str(output / "review"),
        ]
        if project_profile:
            review_args += ["--project-profile", project_profile]
        if review_preset:
            review_args += ["--preset", review_preset]
        if reference_fbx:
            review_args += ["--reference-fbx", reference_fbx]
        review_stage = _stage(
            "review", "shared.review_shots", review_args,
            blend_file=asset_blend, blender_exe=blender_exe, addons=addons,
            kit_root=root, timeout_sec=timeout_sec,
        )
        stages.append(review_stage)
        if review_stage["status"] != "ok":
            return _failed("review", stages, total_started)

    image_qa_gate = None
    if image_qa_path is not None:
        started = time.perf_counter()
        qa_artifacts = output / "image_qa"
        qa_result = image_qa.run(
            image_qa_path,
            artifacts_dir=qa_artifacts,
            sheet=qa_artifacts / "flagged_sheet.jpg",
        )
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 3)
        qa_passed = qa_result.get("status") == "ok" and qa_result.get("passed") is True
        qa_stage = {
            "name": "image_qa",
            "status": "ok" if qa_passed else "error",
            "duration_ms": elapsed_ms,
            "gate_passed": qa_passed,
            "result": qa_result,
        }
        stages.append(qa_stage)
        image_qa_gate = {
            "passed": qa_passed,
            "first_failure": qa_result.get("first_failure"),
            "summary": qa_result.get("summary"),
            "artifacts": qa_result.get("artifacts"),
        }
        if not qa_passed:
            result = _failed("image_qa", stages, total_started)
            result["image_qa_gate"] = image_qa_gate
            return result

    if not no_export:
        export_dir = output / "export"
        if bundle_spec:
            export_args = [
                "--spec", bundle_spec,
                "--target", target,
                "--out", str(export_dir),
            ]
            if texture_profile:
                export_args += ["--profile", texture_profile]
            if project_profile:
                export_args += ["--project-profile", project_profile]
            export_stage = _stage(
                "bundle", "shared.bundle_exporter", export_args,
                blend_file=asset_blend, blender_exe=blender_exe, addons=addons,
                kit_root=root, timeout_sec=timeout_sec,
            )
        else:
            export_args = ["--target", target, "--out", str(export_dir)]
            if texture_profile:
                export_args += ["--profile", texture_profile]
            if project_profile:
                export_args += ["--project-profile", project_profile]
            if asset_id:
                export_args += ["--asset-id", asset_id]
            export_args += [
                "--category", export_category or asset_class,
                "--rig-type", rig_type,
                "--uv1-source", uv1_source,
            ]
            export_stage = _stage(
                "export", "shared.exporter", export_args,
                blend_file=asset_blend, blender_exe=blender_exe, addons=addons,
                kit_root=root, timeout_sec=timeout_sec,
            )
        stages.append(export_stage)
        if export_stage["status"] != "ok":
            result = _failed(export_stage["name"], stages, total_started)
            if image_qa_gate is not None:
                result["image_qa_gate"] = image_qa_gate
            return result

    motion_gate = None
    if joint_limits or motion_spec:
        motion_args = ["--target", target]
        _append(motion_args, "--joint-limits", joint_limits)
        _append(motion_args, "--motion-spec", motion_spec)
        _append(motion_args, "--fixtures", fixtures)
        _append(motion_args, "--baked-blend", baked)
        if strict_warnings:
            motion_args.append("--strict-warnings")
        if not no_export and stages:
            motion_args.append("--require-fbx")
            export_result = stages[-1].get("result") or {}
            export_artifact = export_result.get("artifacts", {}).get("export")
            if export_artifact and str(export_artifact).lower().endswith(".fbx"):
                _append(motion_args, "--fbx", export_artifact)
                _append(motion_args, "--fbx-basis", export_result.get("fbx_basis"))
        motion_stage = _stage(
            "motion", "shared.motion_verify", motion_args,
            blend_file=str(blend), blender_exe=blender_exe, addons=addons,
            kit_root=root, timeout_sec=timeout_sec,
        )
        result = motion_stage["result"]
        motion_passed = result.get("passed") is True and motion_stage["status"] == "ok"
        if motion_passed and motion_spec:
            try:
                _check_motion_evidence(result, motion_spec, joint_limits, baked=bool(baked), exported=not no_export)
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
                motion_passed = False
                issue = {"code": "incomplete_motion_evidence", "stage": "delivery", "required": True,
                         "message": f"Cannot verify requested motion evidence: {exc}"}
                result.update(status="error", passed=False, first_failure=issue,
                              first_failing_stage="delivery", unverified=[issue])
        motion_gate = {"passed": motion_passed, "first_failure": result.get("first_failure"),
                       "first_failing_stage": result.get("first_failing_stage")}
        motion_stage["gate_passed"] = motion_passed
        if not motion_passed:
            motion_stage["status"] = "error"
        stages.append(motion_stage)
        if motion_stage["status"] != "ok":
            result = {**_failed("motion", stages, total_started), "motion_gate": motion_gate}
            if image_qa_gate is not None:
                result["image_qa_gate"] = image_qa_gate
            return result

    total_ms = round((time.perf_counter() - total_started) * 1000.0, 3)
    return {
        "status": "ok",
        "qa_gate": {
            "passed": qa_passed,
            "override_used": bool(continue_on_qa_error and not qa_passed),
            "expensive_stages_skipped": False,
        },
        "duration_ms": total_ms,
        "stages": stages,
        **({"motion_gate": motion_gate} if motion_gate else {}),
        **({"image_qa_gate": image_qa_gate} if image_qa_gate is not None else {}),
        "artifacts_root": str(output),
        "retry": {
            "recommended_from": "inspect",
            "message": "Reruns intentionally repeat inspect+QA before expensive stages.",
        },
    }


def _failed(stage: str, stages: list[dict], started: float) -> dict:
    return {
        "status": "error",
        "failed_stage": stage,
        "duration_ms": round((time.perf_counter() - started) * 1000.0, 3),
        "stages": stages,
    }


def _preflight_after_stages(
    stage: str,
    error: str,
    stages: list[dict],
    started: float,
) -> dict:
    result = _failed(stage, stages, started)
    result["error"] = error
    return result


def cli_main(argv: list[str]) -> dict:
    p = argparse.ArgumentParser(description="QA-gated Blender Agent Kit delivery orchestration.")
    p.add_argument("--blend", required=True)
    p.add_argument("--blender", default=None)
    p.add_argument("--addons", default=None)
    p.add_argument("--target", default="unity")
    p.add_argument("--asset-class", default="solid_prop")
    p.add_argument("--profile", default=None)
    p.add_argument("--project-profile", default=None)
    p.add_argument("--out", default="delivery")
    p.add_argument("--device", choices=["auto", "gpu", "cpu"], default="auto")
    p.add_argument("--review-style", default="technical")
    p.add_argument("--review-preset", default=None)
    p.add_argument("--reference-fbx", default=None)
    p.add_argument("--bundle-spec", default=None)
    p.add_argument("--asset-id", default=None)
    p.add_argument("--export-category", default=None)
    p.add_argument("--rig-type", default="none")
    p.add_argument("--uv1-source", default="blender")
    p.add_argument("--pack-input-dir", default=None)
    p.add_argument("--material", default=None)
    p.add_argument("--pack-size", type=int, default=None)
    p.add_argument("--detect-normal-y", action="store_true")
    p.add_argument("--no-review", action="store_true")
    p.add_argument("--no-export", action="store_true")
    p.add_argument("--joint-limits", default=None)
    p.add_argument("--motion-spec", default=None)
    p.add_argument("--fixtures", default=None, help="Optional joint-limit fixtures to gate along with motion.")
    p.add_argument("--baked-blend", default=None, help="Use this bake for QA/export and verify source, bake and fresh import.")
    p.add_argument("--image-qa-spec", default=None, help="Optional host image-qa JSON spec run after review; blocks export on fail or unverified.")
    p.add_argument("--strict-warnings", action="store_true", help="Promote motion warnings to delivery blockers.")
    p.add_argument("--continue-on-qa-error", action="store_true")
    p.add_argument("--timeout-sec", type=int, default=600)
    ns = p.parse_args(argv)
    addons = [v.strip() for v in ns.addons.split(",") if v.strip()] if ns.addons else None
    return run(
        blend_file=ns.blend,
        target=ns.target,
        asset_class=ns.asset_class,
        texture_profile=ns.profile,
        project_profile=ns.project_profile,
        out_dir=ns.out,
        blender_exe=ns.blender,
        addons=addons,
        device=ns.device,
        review_style=ns.review_style,
        review_preset=ns.review_preset,
        reference_fbx=ns.reference_fbx,
        bundle_spec=ns.bundle_spec,
        asset_id=ns.asset_id,
        export_category=ns.export_category,
        rig_type=ns.rig_type,
        uv1_source=ns.uv1_source,
        pack_input_dir=ns.pack_input_dir,
        material=ns.material,
        pack_size=ns.pack_size,
        detect_normal_y=ns.detect_normal_y,
        no_review=ns.no_review,
        no_export=ns.no_export,
        joint_limits=ns.joint_limits,
        motion_spec=ns.motion_spec,
        fixtures=ns.fixtures,
        baked_blend=ns.baked_blend,
        image_qa_spec=ns.image_qa_spec,
        strict_warnings=ns.strict_warnings,
        continue_on_qa_error=ns.continue_on_qa_error,
        timeout_sec=ns.timeout_sec,
    )
