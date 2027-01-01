# Generate and check a transition

Use Blender 5.2+ and two actions on the same rig. From the repository root, build the [procedural fixture](../../../../examples/transition/README.md) first. This minimal spec uses its actual bone names. Save it as `minimal.json`:

```json
{
  "schema_version": "1.0", "spec_id": "start_walk",
  "armature_name": "TransitionRig", "root": {"bone": "root"},
  "bone_map": {
    "back": "spine", "head": "head", "armL": "arm.L", "armR": "arm.R",
    "legL": "thigh.L", "legR": "thigh.R", "shinL": "shin.L", "shinR": "shin.R",
    "footL": "foot.L", "footR": "foot.R"
  },
  "outgoing": {"action": "Idle", "window": {"frame_start": 45, "frame_end": 45}},
  "incoming": {"action": "Walk", "window": {"frame_start": 0, "frame_end": 0}},
  "duration_s": 0.5, "tolerances": {}
}
```

```sh
python skills/core/blender-core/scripts/run.py transition --blend examples/transition/out/source.blend --transition-spec minimal.json --out-blend start.blend --result-json start.json
```

This checks continuity, **not** contact or anatomical limits. For production:

1. Use the [schema](../../../../schemas/transition.schema.json). Name the armature if ambiguous and specify each action's `slot` identifier for multi-slot actions. Use a parentless, unconstrained root on a stationary armature object. Map every other bone or explicitly exclude it via `verification.allowed_unmapped_bones`. Only mapped channels are authored. Use meters and scene frames, including fractions. `duration_s`, `verification.tail_s` and `head_s` are seconds; `sample_rate_hz` controls density, not playback.
2. Supply `--joint-limits limits.json` for calibrated joint checks. Declare contact probes and tolerances separately. A plane probe measures a bone point, not a whole sole or weight distribution. `scope` controls which phases count. With `require_support_phase`, markers hold until the next marker, omitted support means flight, and both boundary supports must agree for transition coverage. A release resets the drift anchor. Never omit a required phase just to pass.
3. Inspect `selection.selected`, `ranked_top`, `rejected_candidates` and `candidates.truncated`. A capped search samples pairs deterministically, not exhaustively. The lowest compatible weighted score wins; it is not proof of continuity. Narrow the windows or adjust the step if needed. Preserve room for both source tails.
4. The output retains the source animation binding. For playback use the outgoing action through `out_frame`, the new action from 0 to `duration_frames`, then the incoming action from `in_frame`. Apply `transition_action.alignment` to the incoming **armature object before evaluating the frame**: left-multiply its original world matrix by `T(target_pos) · R(up_axis, yaw_deg) · T(-anchor_pos)`. Leave independent world targets in place. Moving evaluated probes afterwards gives incorrect results with world-space constraints. The anchor is the incoming slot's start, not the selected entry. Do not layer the source NLA over the generated pose.
5. Require `passed`, inspect `saved_result.coverage`, `seams`, `contacts`, `worst_instant`, `preservation` and any `first_failure`. Missing required evidence blocks success. Failed outputs can remain for diagnosis; retry with new paths. Compare `baseline_comparison.naive_seams` under identical thresholds. `--skip-baseline` precludes paired previews. `--out-fbx` checks the generated take in a fresh Blender scene, not engine playback or a second full contact audit. Use the separate [motion and delivery gates](motion-verification.md) for downstream requirements.

## Root rotation intent

`root.rotation_intent` defaults to `shortest_path`. This blends endpoint orientations with boundary velocities. A full turn and no turn have equivalent endpoints; a 270° incoming turn can blend as −90°. Use this default for ordinary pose changes.

For an intentional spin, set `"root": {"bone":"root","heading_axis":"Z","rotation_intent":"preserve_heading"}`. Author the signed direction with intermediate poses and select the entry **after** the turn. The generator unwraps evaluated world rotation from the incoming anchor to entry, then blends the net signed angle with a cubic matching boundary speeds. It retains root travel, not the exact timing of the source or intermediate reversals. Quaternion signs alone never specify turns. Inspect `transition_action.blend.requested_heading_deg` and `saved_result.rotation_intent.measured_heading_deg`; the reopened action must agree within 0.01°. The naive comparison remains an endpoint blend.

This option requires resolved heading-only motion about the declared axis, compatible root tilt and heading-only boundary velocities. Ambiguous angular jumps or unsupported tilt block as `unsupported_rotation_intent`, not a shortest-path fallback. Include enough keys to make the direction observable. The ordinary velocity, contact and seam gates still apply: allow sufficient duration for multiple turns.

## Playback and evidence boundaries

- Save the desired base pose before running. Each isolated source binding starts from those saved channels, **not** an identity pose or the previous clip's last evaluated frame. When manually switching sparse actions restore that same base first. The generator keys mapped transforms in their existing rotation modes, choosing continuous Euler and axis-angle equivalents. Local location channels use endpoint velocities; constraints still evaluate during playback.
- Only pose-bone transform curves are supported in the selected slots. Animated constraints, custom properties and object transforms block as `unsupported_animation_channel` before binding; static constraints are retained. Use a separate pose-channel bake when those channels would otherwise be needed.
- Incoming world-space limits and static external copy/IK targets are evaluated by Blender on the aligned rig, including during window scoring. Object constraints, unresolved target or pole bones, external targets with independent actions, NLA, drivers or object constraints, IK chains controlling the root and overrides of the required world transform block as `unsupported_alignment`. A passing result does not bake external targets into a portable rig.
- A usable exit must have time before it and a usable entry must have time after it. Unless an explicit playback range is set, only the selected slot defines the available time, not keys in unrelated slots. Look for `insufficient_transition_samples` in the rejection reasons. If no compatible pair survives, no action is written.
- Verification merges the regular grid with bound-slot keys, baked F-curve samples and phase events. It checks each curve's interval midpoints, short support interiors and playback between generated keys after reopening. Coverage is discrete, not a proof about every possible instant. The merged limit is 200,001 samples per phase; reduce the window or duration if exceeded.
- In each seam, `linear_velocity_step` is the root vector change. `bone_linear_velocity_step` identifies the largest mapped non-root bone-head vector change. Both use `max_seam_linear_velocity_step_m_s`. Matching poses alone do not establish matching velocities.
- Transition FBX scope is the selected armature, meshes with an Armature modifier referencing it and rigid bone-parented meshes. Other rigs, free props and unrelated scene objects stay in the saved `.blend`. Compare `fbx_roundtrip.expected_objects`, `imported_objects`, `imported_actions` and `takes`. This is not a general scene export.
- The export-only scene uses an integer clock for fractional `fps_base` and rescales the generated keys to keep seconds unchanged. Compare duration in seconds, not raw frame numbers. Fractional endpoints are included in the FBX bake. The saved `.blend` retains its original clock.
