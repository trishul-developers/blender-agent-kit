# Motion transitions

[Blender Agent Kit](../README.md) · [All guides](README.md) · [Agent reference](../skills/core/blender-rigging-animation/references/motion-transitions.md)

`transition` generates an editable action between two existing actions on one rig. Use [motion](rigging-animation.md) instead if you only want to check an existing clip.

## Try Walk → Run

Run from the kit root with Blender on your `PATH`. If needed, replace `blender` with its full path and pass the same executable to `run.py` with `--blender`.

```bash
blender -b --factory-startup --python-exit-code 1 \
  -P examples/transition/build_fixture.py -- --out build/walk-run/source.blend

python skills/core/blender-core/scripts/run.py transition \
  --blend build/walk-run/source.blend \
  --transition-spec examples/transition/specs/walk_to_run.json \
  --out-blend build/walk-run/take.blend \
  --out-fbx build/walk-run/take.fbx \
  --preview-dir build/walk-run/previews \
  --result-json build/walk-run/report.json
```

Use a fresh output folder each time. For PowerShell, see the [full reproduction instructions](../examples/transition/README.md).

![Naive and generated Walk to Run blends shown together, with a teal bar marking the transition](media/compare.gif)

The GIF uses all 37 synchronized frame pairs at one-third speed. The labels and timeline are presentation overlays. The original preview sequences play at 30 fps. Inspect them at normal speed as well.

### Read the report

| Field | What to look for in this example |
| --- | --- |
| `selection.selected` | Exit Walk at frame 48 and enter Run at frame 10. |
| `seams` | The maximum angular velocity step across the two seams is about 47.1°/s. Compare with about 252.6°/s in `baseline_comparison.naive_seams`. |
| `contacts` | Right-foot support is declared before and after the blend, **not during it**. A pass does not certify a continuous plant. |
| `preservation` | The source file, action inventory, animation binding, pose, clock, constraints and NLA are checked. |
| `fbx_roundtrip` | Inspect the take, inventory and errors after import into a fresh Blender scene. This is not an engine test. |

These are reference results from Blender 5.2.2 LTS. Check `passed` and the required evidence on your own run. A saved file may remain for diagnosis after a failed check.

## Choose the rotation intent

Use the default `shortest_path` when only the destination orientation matters. To keep a deliberate turn, set this `root` block in a [transition spec](../schemas/transition.schema.json):

```json
{
  "root": {
    "bone": "root",
    "heading_axis": "Z",
    "rotation_intent": "preserve_heading"
  }
}
```

Choose the incoming entry **after** the turn. The kit measures signed net heading from the incoming slot's start to that entry. Intermediate poses establish direction; changing quaternion signs alone does not. A two-turn clip still needs enough time to meet the speed limits.

Compare `transition_action.blend.requested_heading_deg` with `saved_result.rotation_intent.measured_heading_deg`. Ambiguous interpolation or incompatible tilt blocks verification. For world-space constraints, apply alignment to the incoming armature **before** evaluating playback. See [playback and evidence boundaries](../skills/core/blender-rigging-animation/references/motion-transitions.md#playback-and-evidence-boundaries).

## Catch a sliding foot

![Evaluated left leg and toe drift during the SlipBlend negative control](media/foot-drift.gif)

The diagram plots the evaluated left leg and the horizontal displacement of the left toe from its starting point. It uses half-frame samples of the supplied `SlipBlend` action. The loop slows playback and holds the peak for readability.

The endpoint poses match, yet the toe exceeds the 20 mm limit at frame 2.5 and reaches **79.1 mm at frame 7**. The incoming right shin also exceeds its seam velocity limit. The kit reports the failures; it does not reposition the foot.

Run the [two negative controls](../examples/transition/README.md) to distinguish a measured `surface_drift` failure from a required `missing_surface_object` check that could not be verified. Both should exit 1.
