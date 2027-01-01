---
name: blender-rigging-animation
description: Use for skinned or articulated assets and animation staging. Rig type, bone-weight limits, export settings, and verification requirements come from the resolved contract.
---

# Blender Rigging & Animation

Read `run.py contract` before rigging.

- Use a bind/rest pose appropriate to the asset and downstream rig contract; do not assume every rig is a biped or T-pose.
- Keep armature and skinned-mesh transforms consistent with the contract.
- Enforce the configured maximum vertex influences and normalize weights.
- Stage clips so the target exporter emits each intended action once; honor resolved NLA/action settings.
- Keep control/helper-bone export behavior target-driven.
- Verify exported armature scale, hierarchy, transforms, and animation inventory with the available round-trip/engine-side checks.

## Opt-In Anatomical Constraints & Motion Validation (`run.py motion`)

To connect two actions, use [transition](references/motion-transitions.md) with a fresh output path. Inspect both seams, interior contact coverage and preservation before accepting. Keep `motion` read-only; never clear the artist's NLA tracks to stage an export.

All motion profiles and validation rules are declarative, rig-agnostic JSON (zero hard-coded character rigs or game data):

- **Joint limits profile** (`schemas/joint-limits.schema.json`): declares units (`m`, `s`, `deg`, `deg/s`), optional `rig_pin`, Blender RH ↔ Unity LH `coordinate_conversion`, and per-joint limits supporting `hinge_from_straight`, `swing_twist_y`, `swing_twist_distributed`, `distributed_twist_y`, and `swing_twist_coupled_ellipse`. Uncalibrated joints report `unverified` (`code: "uncalibrated_joint"`), never silent pass.
- **Motion check spec** (`schemas/motion-check.schema.json`): declares named posed surface pairs and calibrated grip, support, transfer, release and clearance intervals; also covers segment length, anatomical angles, linear/angular motion, and loop/one-shot continuity. Legacy single-point contacts are diagnostics for alignment, not proof of fit. See [motion verification](references/motion-verification.md) and the [neutral example](references/motion-check.example.md).
- **Authoring & solver helpers** (`shared.motion_constraints`): `soft_clamp_angle`, `project_coupled_ellipse`, `distribute_axial_twist`, `solve_bounded_two_bone_ik`, `apply_opt_in_bone_limits`, and `clear_opt_in_bone_limits`.
- **NLA & FBX round-trip** (`shared.motion_verify`): `stage_nla_actions_safe` handles Blender 5.2 slotted actions (`strip.action_slot` + `use_nla = True`), and passing `--fbx` reimports in a fresh factory scene for stage-to-stage comparison against `--blend` with structured `first_failure`.

```text
python skills/core/blender-core/scripts/run.py motion --blend rig.blend --joint-limits limits.json --motion-spec motion.json --fbx exported.fbx --target unity
```

Pass `--fixtures fixtures.json` to verify pose fixture math across both conventions, `--baked-blend baked.blend` to check a distinct bake, or `--strict-warnings` to promote warnings to errors. `run.py deliver` can gate release on the same checks. Required unverified evidence blocks even without strict warnings. Review weight shift and balance visually at normal speed.

Do not infer engine-specific weight limits or skeleton conventions from this core skill.
