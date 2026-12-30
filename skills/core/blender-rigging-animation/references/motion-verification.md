# Motion verification and delivery

`motion` is an opt-in Blender 5.2+ audit. It binds the declared action,
evaluates the dependency graph (including constraints and skinning), and does
not save or bake animation. Supply a separately saved bake and an export to
audit those stages independently. No `jsonschema`, network access, or Python
add-ons are required. Read [`motion-check.schema.json`](../../../../schemas/motion-check.schema.json),
[`joint-limits.schema.json`](../../../../schemas/joint-limits.schema.json)
and the [neutral paired example](motion-check.example.md).

```text
python skills/core/blender-core/scripts/run.py motion --blend source.blend --baked-blend bake.blend --fbx take.fbx --motion-spec motion.json --joint-limits limits.json --fixtures fixtures.json --result-json motion.report.json
python skills/core/blender-core/scripts/run.py deliver --blend source.blend --baked-blend bake.blend --motion-spec motion.json --joint-limits limits.json --asset-class skinned_character --rig-type generic --out delivery --result-json delivery.report.json
```

Source, bake and FBX are separate checks. `deliver` uses the bake for ordinary
QA/export when supplied, otherwise uses the source. When motion is opted in, a
delivery that exports needs one supported FBX; non-FBX or bundle deliveries
cannot silently skip reimport. Use `deliver --no-export` for an explicit
source/bake-only diagnostic, or audit a separately built FBX with `motion`.
The Kit exporter records the actual basis and passes it to delivery's reimport.
For standalone `motion --fbx` use `--fbx-basis blender` only if the file was
exported in Blender coordinates with space conversion disabled; default
`file_metadata` honors FBX orientation metadata. This is not a game-engine import.

`--joint-limits` by itself audits the active scene pose, including any defined
rig pin. `--fixtures --joint-limits --fixtures-only` tests quaternion math and
calibrated expectations with no asset claim. With ordinary asset checks, a
missing pinned rig or multiple unnamed candidate rigs blocks verification.

## Declare what is loaded

1. Declare **one named `surface_pair` per contact** (e.g. left pad and bench,
   then right pad and bench). `calibration` identifies a reviewed mapping
   revision. For transfers, use the same logical `item` on both pairs.
2. Use `clip.surface_intervals` to name the pair, action role, phase and
   inclusive `frame_start` / `frame_end`. Start a new interval for a redirected
   support or changed loaded area; list both the releasing and receiving
   contacts over the actual overlap. `transfers` links the donor interval id
   (`from`) to the receiver (`to`) and requires the receiver to be loaded at
   the donor's end. Missing geometric support from either interval fails the
   handover. `release` and `flight` without tolerances explicitly waive contact.
3. Calibrate separate tolerances for loaded intervals (`max_gap_mm`,
   `max_penetration_mm`, `max_drift_mm`, `max_twist_deg`). `clearance` uses
   `min_clearance_mm` and `max_penetration_mm`; either `release` or `flight` can
   also declare both to check clearance. Use `required: false` only for a
   non-gating diagnostic, not to conceal a missing support.

| Geometry | Declaration and checks |
| --- | --- |
| Deformed mesh | `kind: mesh`, named `object`, complete posed triangles. Optionally select by `vertex_group` (weight > 0.5 on every face vertex) or `vertex_indices`. Both region selectors require `topology_sha256`; FBX may need `reimport_object`, a stage pin, or a separately calibrated `reimport_subject` / `reimport_surface`. Non-deform groups can be stripped by FBX. |
| Calibrated rigid patch | `kind: patch`, local `vertices_m` and indexed `triangles`, attached to one scene `object`, one external `track`, or fixed in world space. A patch must be fitted to the real geometry; it is not a bone/wrist/socket proxy. |
| Ground or moving plane | `kind: plane` with `origin_m`, unit `normal` (points out of the forbidden half-space) and perpendicular unit `tangent`. Uses exact signed distances from the subject along the normal. Plane extent is infinite. Use a bounded mesh or patch if edges/holes matter. |

`shared.motion_surfaces.mesh_topology_sha256(mesh)` hashes the compact JSON
array `[vertex_count, ordered_polygon_vertex_indices]` without spaces. An
optional `rest_sha256` hashes local rest coordinates quantized to integer
micrometres (`mesh_rest_sha256`). Re-pin and re-review after topology, skin
weights, vertex-group membership, or fitted shape changes. Topology alone
does not pin skinning or rest positions. Use explicit `reimport_*_sha256`
values if export legitimately changes the local basis or triangulation.

For a separately exported rigid object, `object_tracks.<id>` supplies
translation in metres and a unit XYZW rotation at strictly increasing
clip-relative `time_s`. Translation interpolates linearly and rotation
uses shortest-path SLERP. There is no extrapolation. A track supplies
declared motion, not independent verification of the separate prop export.
Bind companion actions for scene objects with `object_actions` and for
imported objects with `reimport_object_actions` (object name → action
name); independently animated companions must cover each applicable take.
Drivers/constraints that already evaluate with the rig do not need new actions.

## Measurements and limits

- Gap and signed depth are independent. A touching finger does not excuse a
  deeper palm intersection. `penetration` says which direction needs a solid:
  `subject_in_surface`, `surface_in_subject`, `both`, or `plane`. Use
  `penetration_subject` / `penetration_surface` for broader intrusion probes
  than the intended contact patches. Explicitly choose the necessary
  direction(s) for the calibrated fit; one direction is not containment
  evidence for the other. Closed, consistently wound material can contain
  genuine cavities; the checker does not cap openings. Open or inconsistent
  signed targets and unresolved inside/depth queries are **unverified**. Supply
  a carefully fitted, closed material proxy when an open sheet is not enough.
- For `allowed_motion.mode: locked` the initial subject material witness is
  tracked; `pivot` tracks its explicit `anchor_vertex` and still checks
  translation. `roll` tracks the changing loaded material witness and integrates
  tangent slip across consecutive samples. `orientation_vertices` is the pair
  of subject vertex ids defining a trackable tangent direction. Calibrate
  angular allowance even for an intentional pivot. Use multiple pairs if one
  contact/heading is insufficient. Relative drift and twist use the target's
  moving rigid transform when `reference_space` is `surface` (prefer this);
  `world` is an explicit stationary frame. The initial contact normal is held
  in that frame. Rolling over a sharp edge, travelling across a large change
  of normal, or deforming terrain with no calibrated rigid reference needs
  separate intervals/review. These are sampled geometric checks, not
  continuous collision detection, dynamics, or a weight distribution solver.
- Coordinates use Blender RH XYZ, +Z up, one Blender unit per metre. The
  clock is `(source frame - clip.frame_start) / scene FPS`, including
  `fps_base`, subframes and exact ends. The requested sampling rate is density
  on that clock: grid spacing is `scene FPS / sample_rate_hz * sample_step`;
  actual keys, referenced frames, window edges and brief interiors are added.
  Keep the bake on the same source clock. FBX comparison uses elapsed seconds
  from the imported take start, not matching integer frame numbers. An export
  that truncates or rounds off a fractional duration is rejected. Choose an
  export bake clock/step that preserves the take rather than widening limits.
- For loops declare `travel_m` and `turn_deg` where known. Explicit values
  take precedence over inference; `infer_root_turn` uses relative world-Z
  twist. Loop wrap removes intentional root travel/turn and compares pose,
  angular velocities and declared loaded surface phase. A one-shot can
  require entry/exit/prefix/handoff comparisons, including fractional reference
  frames. Use `require_non_frozen: false` for deliberate FBX holds.
  `linear_motion_bones` can select e.g. torso/head landmarks; limits
  `max_linear_velocity_m_s` / `max_linear_velocity_step_m_s` gate speed and
  vector velocity changes, `max_wrap_linear_vel_m_s` gates the loop seam,
  and `review_linear_velocity_m_s` flags for review.
  `intended_impacts` waives configured motion spikes only in the named windows.
- Segment length and rig-pin rest positions are measured in armature data/pose
  space, consistently at uniform object scale. Singular, reflected, sheared
  or nonuniform armature world transforms are unsupported. FBX skin counts
  include actual deform bone groups on bound meshes; a source mask is not a
  bone influence, but a group that has become a genuine FBX skin cluster is.
  Blender/unit render and game/runtime physics are outside this audit.

## Migration and evidence

Existing motion `1.0` files remain point/anatomy specs. Migrate a surface-aware
file to `1.1`, keeping joint limits and continuity bounds. Replace wrist/bone
offset proxies for loaded acceptance with a pair and phase intervals. Old
point pivot without a named anchor uses ordinary drift; a declared but missing
anchor is unverified. Update any old spec that used `sample_rate_hz` to simulate
a different scene clock: keep the real authored frame values and set density
independently. Declared joint channels, valid referenced comparisons and
required coverage are no longer skipped. `report_unverified` leaves unrequested
uncalibrated profiles diagnostic; explicitly requested joints and
`uncalibrated_policy: error` are required. Joint limit profiles use the single
documented Blender/Unity mapping and shortest-path quaternions.

Machine evidence lives under `clips.<name>.surface_intervals` and
`surface_pairs` within each stage. Status is `pass`, `fail`, `unverified`,
or `exempt`. Findings identify pair, phase, frame, elapsed seconds, measured
value, threshold, unit and coverage. `worst` keeps an instant per measurement;
`first_failure` and `first_failing_stage` select the stage to fix first.
`surface_summary` also lists the first blocking stage for each pair.
With `deliver`, read `motion_gate` and `stages[].result`. Nonzero exit blocks the
asset. `--strict-warnings` promotes working-range and review warnings; optional
surface diagnostics stay separate. Compare corrected clips on the same
timeline at normal speed for balance, load shift and visual plausibility.
