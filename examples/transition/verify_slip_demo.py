"""Verify the pre-authored SlipBlend action and write a machine-readable report.

Run inside Blender:
  blender -b --factory-startup --python examples/transition/verify_slip_demo.py -- \
      --blend examples/transition/out/source.blend \
      --spec examples/transition/specs/slip_bad_blend.json \
      --result examples/transition/out/slip_bad_blend/result.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    parser = argparse.ArgumentParser()
    parser.add_argument("--blend", required=True)
    parser.add_argument("--spec", required=True)
    parser.add_argument("--result", required=True)
    parser.add_argument("--action", default="SlipBlend")
    ns = parser.parse_args(argv)

    import bpy

    from shared.motion_clock import scene_fps
    from shared.transition import (
        _prepare_bones,
        _prepare_rig,
        _resolve_action_window,
        _resolve_markers,
    )
    from shared.transition_blender import (
        open_blend,
        resolve_action,
        resolve_action_slot,
        sample_action_states,
    )
    from shared.transition_spec import load_transition_spec
    from shared.transition_verify import compute_alignment, verify_timeline

    bpy.ops.wm.open_mainfile(filepath=str(Path(ns.blend).resolve()), load_ui=False, use_scripts=False)
    spec = load_transition_spec(ns.spec)
    rig = _prepare_rig(spec)
    bones_ctx = _prepare_bones(spec, rig)
    out_info = _resolve_action_window(spec, "outgoing", rig)
    in_info = _resolve_action_window(spec, "incoming", rig)
    root_bone = bones_ctx["root_bone"]
    non_root = bones_ctx["non_root_bones"]
    sample_bones = list(dict.fromkeys([root_bone, *non_root, *bones_ctx["used_bones"]]))
    out_markers = _resolve_markers(spec, "outgoing", bones_ctx["bone_map"])
    in_markers = _resolve_markers(spec, "incoming", bones_ctx["bone_map"])
    out_frame = float(out_info["window"][0])
    in_frame = float(in_info["window"][0])
    out_state = sample_action_states(
        rig, out_info["action"], out_info["slot"], [out_frame],
        bones=sample_bones, root_bone=root_bone,
    )[out_frame]
    anchor_frame = float(in_info["action_range"][0])
    in_samples = sample_action_states(
        rig, in_info["action"], in_info["slot"], sorted({in_frame, anchor_frame}),
        bones=sample_bones, root_bone=root_bone,
    )
    alignment = compute_alignment(out_state, in_samples[anchor_frame], spec)
    action = resolve_action(ns.action, rig.name)
    slot = resolve_action_slot(action, None)
    fps = scene_fps(bpy.context.scene)
    report = verify_timeline(
        rig, spec=spec,
        outgoing_action=out_info["action"], outgoing_slot=out_info["slot"],
        incoming_action=in_info["action"], incoming_slot=in_info["slot"],
        candidate_action=action, candidate_slot=slot,
        out_frame=out_frame, in_frame=in_frame, alignment=alignment,
        source_fps=fps, bones=sample_bones, root_bone=root_bone,
        contacts=bones_ctx["contacts"], profile=None, stage="saved_result",
        outgoing_markers=out_markers, incoming_markers=in_markers,
    )
    report["candidate_action"] = action.name
    report["seam_failures"] = [
        row for row in report["failures"] if str(row.get("seam") or "").startswith(("outgoing_to_transition", "transition_to_incoming"))
    ]
    report["interior_contact_failures"] = [
        row for row in report["failures"]
        if row.get("phase") == "transition" and row.get("check") == "surface_contact"
    ]
    out_path = Path(ns.result)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "status": report["status"],
        "seam_failures": len(report["seam_failures"]),
        "interior_contact_failures": [r["code"] for r in report["interior_contact_failures"]],
        "first_failure": report["first_failure"],
        "result": str(out_path),
    }, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
