"""Single source of truth for the public run.py command surface."""
from __future__ import annotations

COMMANDS = {
    "batch": {
        "module": "shared.batch",
        "mode": "host",
        "skill": "blender-batch",
        "purpose": "Run bounded folder-scale QA/pack/export/bundle/deliver jobs with subprocess isolation, safe cache skips, and measured telemetry.",
        "evidence": ["batch_report", "cache_identity", "per_asset_timings"],
        "host_options": ["blender", "addons"],
    },
    "capabilities": {
        "module": "shared.capabilities",
        "mode": "host",
        "skill": "blender-core",
        "purpose": "Discover executable commands, installed targets/policies/profiles, and guidance-only skills.",
        "evidence": ["capability_inventory"],
    },
    "contract": {
        "module": "shared.contract",
        "mode": "host",
        "skill": "blender-core",
        "purpose": "Resolve target + production policy + optional project profile into one production contract.",
        "evidence": ["resolved_contract"],
    },
    "deliver": {
        "module": "shared.deliver",
        "mode": "host",
        "skill": "blender-core",
        "purpose": "Run inspect -> QA -> optional pack, review, image QA, export/bundle and motion gates.",
        "evidence": ["delivery_report", "stage_timings", "qa_gate", "image_qa_gate", "motion_gate"],
        "host_options": ["blend", "blender", "addons"],
    },
    "doctor": {
        "module": "tools.doctor_blender",
        "mode": "blender",
        "skill": "blender-core",
        "purpose": "Verify Blender version/device/runtime readiness.",
        "evidence": ["blender_version", "device"],
    },
    "image-qa": {
        "module": "shared.image_qa",
        "mode": "host",
        "skill": "blender-asset-qa",
        "purpose": "Run optional OpenCV render/image QA with compact metrics and failure-only annotated previews/sheets.",
        "evidence": ["image_qa_report", "check_metrics", "first_failure", "artifacts"],
        "host_options": [],
    },
    "inspect": {
        "module": "shared.scene_inspector",
        "mode": "blender",
        "skill": "blender-asset-qa",
        "purpose": "Inventory scene hierarchy, geometry, LODs, colliders, UVs, materials, and bounds.",
        "evidence": ["scene_inventory"],
    },
    "qa": {
        "module": "shared.qa_checks",
        "mode": "blender",
        "skill": "blender-asset-qa",
        "purpose": "Validate an asset against the resolved production contract.",
        "evidence": ["errors", "warnings", "qa_evidence", "scene_inventory"],
    },
    "pack": {
        "module": "shared.channel_pack",
        "mode": "blender",
        "skill": "blender-core",
        "purpose": "Pack canonical raw maps into a target texture profile.",
        "evidence": ["packed_textures", "texture_metadata"],
    },
    "export": {
        "module": "shared.exporter",
        "mode": "blender",
        "skill": "blender-core",
        "purpose": "Export one asset with target semantics and optional fresh-import verification.",
        "evidence": ["asset_manifest", "roundtrip", "scene_inventory"],
    },
    "bundle": {
        "module": "shared.bundle_exporter",
        "mode": "blender",
        "skill": "blender-bundle",
        "purpose": "Export a logical asset as multiple semantic parts with per-part verification.",
        "evidence": ["bundle_manifest", "part_inventories", "roundtrip"],
    },
    "review": {
        "module": "shared.review_shots",
        "mode": "blender",
        "skill": "blender-core",
        "purpose": "Render deterministic technical/review evidence from the resolved contract.",
        "evidence": ["review_images", "scene_inventory"],
    },
    "motion": {
        "module": "shared.motion_verify",
        "mode": "blender",
        "skill": "blender-rigging-animation",
        "purpose": "Verify anatomical limits, posed surface contacts, motion continuity and fresh rigged FBX reimport.",
        "evidence": ["first_failure", "fixtures", "clips", "surface_summary", "baked_report", "fbx_roundtrip", "stage_comparison"],
    },
    "transition": {
        "module": "shared.transition",
        "mode": "blender",
        "skill": "blender-rigging-animation",
        "purpose": "Select compatible motion windows, generate a root-aligned blend into a separate .blend, reopen and verify both seams, contacts and optional FBX reimport, and render synchronized review previews.",
        "evidence": ["first_failure", "selection", "transition_action", "seams", "contacts", "preservation", "baseline_comparison", "fbx_roundtrip", "previews"],
    },
}

SUBCOMMAND_TO_MODULE = {name: spec["module"] for name, spec in COMMANDS.items()}
HOST_SUBCOMMANDS = {name for name, spec in COMMANDS.items() if spec["mode"] == "host"}
BLENDER_SUBCOMMANDS = {name for name, spec in COMMANDS.items() if spec["mode"] == "blender"}
