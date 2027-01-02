# Rigging and motion verification

[Blender Agent Kit](../README.md) · [All guides](README.md)

Use the [rigging and animation skill](../skills/core/blender-rigging-animation/SKILL.md) to guide armature setup and action staging. The two commands below have different responsibilities:

| Goal | Command | Inputs |
| --- | --- | --- |
| Audit the clip already on disk | `motion` | Scene, [motion spec](../skills/core/blender-rigging-animation/references/motion-check.example.json) and optional FBX |
| Build and check a new blend between actions | `transition` | Scene, [transition spec](../schemas/transition.schema.json) and new output paths |

## Prepare the rig

1. Identify the armature, actions and slots. Check units, frame rate, bone names and the saved pose before sampling sparse animation.
2. Declare the bone mapping and the contacts that matter. Choose probe points and support intervals that match the movement.
3. Calibrate anatomical axes and limits for the actual rig using the [joint limits schema](../schemas/joint-limits.schema.json). A missing calibration is not evidence that a joint is within limits.
4. Review both measured failures and required checks that could not be verified. Keep the original scene for comparison.

See the [walk-through with synchronized previews](motion-transitions.md) for a runnable example that needs no downloaded character asset.

## Opt-in motion and surface contact

Use `transition` to **create a new action**. Start with the [example specs](../examples/transition/specs/) and choose fresh output paths for every run. Inspect `passed`, `seams`, `contacts` and `preservation` in the JSON report. The command detects slip; it does not correct it. The [agent guide](../skills/core/blender-rigging-animation/references/motion-transitions.md) covers alignment, constraints and unsupported inputs.

Use `motion` to validate posed and skinned geometry, anatomical limits, motion continuity and a fresh rigged FBX reimport. `deliver --motion-spec motion.json` makes missing required evidence or a failed check block delivery. Static workflows do not run this gate unless opted in. Surface evidence establishes plausible contact, not how weight is distributed; review the motion at normal speed.

See the [motion guide](../skills/core/blender-rigging-animation/references/motion-verification.md), [neutral spec](../skills/core/blender-rigging-animation/references/motion-check.example.json), and [v0.4.0 notes](../RELEASES/v0.4.0.md).

## Check a handover

Kit **0.5.1** supports Blender **5.2 LTS+** and host Python **3.10+**. Start with the neutral spec above. Give each pair a calibration revision, item and side. Declare when the donor grips the item and the receiver supports it. Link the intervals with `transfers`. Add a separate `clearance` interval for the same item against an open strap, with `penetration: "none"` on the pair and `max_crossings: 0` in the interval tolerances.

Keep geometry, action ranges and limits in your input files. A joint profile supplies the calibrated axes and tick rate; a clip can override the cap with `finger_rotation_limits`. Run from the Kit root, substituting your own paths:

```sh
python skills/core/blender-core/scripts/run.py motion --blend source.blend --motion-spec motion.json --joint-limits limits.json --result-json motion.report.json
```

For a reproducible check without your own assets, run the existing surface tests from PowerShell with Blender on `PATH` or `BLENDER_EXECUTABLE` set:

```powershell
$env:BAK_SURFACE_TEST_EVIDENCE = Join-Path $env:TEMP 'bak-handover'
python -c "from shared.runner import run_blender_module; r=run_blender_module('tests.test_bpy_surfaces'); print(r); raise SystemExit(r['status']!='ok')"
```

The command succeeds when the clean case passes **and** the negative controls are rejected. Inspect the JSON files in `$env:BAK_SURFACE_TEST_EVIDENCE`:

| Report | Expected result |
| --- | --- |
| `clean_transfer.json` | Grip, support exchange and strap clearance pass. |
| `strap_crossing.json` | Transfer still passes; `surface_crossing` identifies the strap pair, side, phase, time, count and threshold. |
| `finger_snap.json` | `finger_rotation_per_tick_exceeded` identifies the joint and measured rotation per tick. |
| `missing_calibration.json` | Required evidence is unverified, not a pass. |

`deliver --motion-spec motion.json --joint-limits limits.json` checks the requested stages. A missing measurement blocks delivery. These are sampled Blender checks, not continuous collision detection or an engine playback test.
