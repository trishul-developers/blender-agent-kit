# Neutral surface-contact example (motion-check 1.1)

`motion-check.example.json` is a synthetic interchange example. No project model or rig is needed to implement the measurements. To reproduce the scene, use a 24 fps right-handed Blender scene (+Z up, one unit = one metre), an armature `ExampleRig` with action `Placement`, and the triangular `Pad` (world vertices below, indexed in order). Skin the pad to a deform bone with no other weights. Bake the listed poses on the action's source clock. In another engine convert both geometry and transforms consistently before measuring; do not interpret the listed coordinates as engine-local axes.

| Element | Geometry and motion |
| --- | --- |
| `Pad` | Triangle with XY coordinates `(-.02,-.02), (.02,-.02), (0,.02)`, at Z `.1` through frame `2.2`. Lift to Z `.12` at frame `3` and hold to `4.2`. |
| `box` | Closed outward-facing rigid patch in the spec. Track gives its local-to-world pose, XYZ metres and normalized XYZW quaternion. Its top is Z `.1`; base is Z `0`. |
| Bench | Infinite plane, origin `[0,0,0]`, positive side along its normal `[0,0,1]`, tangent `[1,0,0]`. |

All windows are inclusive in **source frames**. Time is `(frame − 1)/24` seconds, including at the fractional endpoint `4.2` (duration `0.133333… s`). Requested grid is 120 Hz; sample interval endpoints, the handover, and the interior of short windows. Do not change the scene clock to the sampling rate. Transfer overlap is frames `2…2.2`; both declared contacts must hold in the overlap.

| Change | Expected result |
| --- | --- |
| As declared | `hold` and `receive` pass: gap, depth, drift and twist approximately zero. `hold` carries `buffer_ticks: 1`, so penetration is also gated on frames `2.2…3.2` while its distance checks stay inside `1…2.2`. `release` is deliberately exempt. `clear` passes: 20 mm clearance from frame `3`. |
| Raise all of `Pad` 35 mm during hold | `surface_gap`: 35 mm vs 2 mm. |
| Lower only the first pad vertex by 20 mm during hold | Two vertices still touch (`gap_mm` ≈ 0); `surface_penetration`: at least 20 mm vs 1 mm. |
| Translate `Pad` along X by 10 mm during hold without moving the box | `surface_drift`: 10 mm vs 3 mm despite near-zero gap. |
| Remove `box` track or truncate it before hold ends | `missing_surface_track` (unverified); required coverage blocks the action. |
| Raise the bench pair's base 10 mm during transfer | `surface_gap` on `box_on_bench`; `pad_on_box` cannot clear the receiving pair. |

Evidence identifies the stage (`source_blend`, `baked_blend` when supplied, or `fbx_roundtrip`), clip, phase, interval, pair, source frame and elapsed seconds; metrics use mm and degrees. Interval statuses: `pass`, `fail`, `unverified`, `exempt`. Optional (`required: false`) results are diagnostic, not acceptance gates. Reports of geometric plausibility do not certify force, balance, weight distribution, or in-engine playback.
