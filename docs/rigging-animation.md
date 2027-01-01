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
