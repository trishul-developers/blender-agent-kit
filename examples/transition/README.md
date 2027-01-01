# Reproduce the transition checks

From the repository root in PowerShell, set `$b` to Blender 5.2+ and `$py` to Python 3.10+. Use an unused `$out` for each run. The fixture is procedural and needs no downloaded assets.

```powershell
$b = 'C:\Program Files\Blender Foundation\Blender 5.2\blender.exe'
$py = Join-Path (Split-Path $b) '5.2\python\bin\python.exe'
$run = 'skills/core/blender-core/scripts/run.py'
$ex = 'examples/transition'
$out = "$ex/out"
& $b -b --factory-startup --python-exit-code 1 -P "$ex/build_fixture.py" -- --out "$out/source.blend"
foreach ($name in 'idle_to_walk','walk_to_run') {
    $dir = "$out/$name"
    & $py $run transition --blender $b --blend "$out/source.blend" --transition-spec "$ex/specs/$name.json" --out-blend "$dir/take.blend" --out-fbx "$dir/take.fbx" --preview-dir "$dir/previews" --result-json "$dir/result.json"
    if ($LASTEXITCODE) { throw "$name failed" }
}
```

Expect exit 0 and `saved_result.passed`, `preservation.passed` and `fbx_roundtrip.passed`. Idle → Walk checks the left toe through the blend; the naive version can also pass. Walk → Run checks right stance on the outgoing and incoming clips **only**. It does not certify a plant across the blend. Its naive version should fail seam velocity while the generated version passes.

Load `previews/naive/frame_0000.png` and `previews/generated/frame_0000.png` as numbered sequences at `preview.json`'s `fps_effective` (30 here). Compare side by side at 1× through both seams for pops, sliding and weight shifts. `worst_sheet.png` puts generated above naive around the generated result's worst sample. Still images cannot establish motion quality.

Both negative controls below should exit **1**. Verify the failure codes rather than treating any nonzero exit as success:

```powershell
& $b -b --factory-startup --python-exit-code 1 -P "$ex/verify_slip_demo.py" -- --blend "$out/source.blend" --spec "$ex/specs/slip_bad_blend.json" --result "$out/slip_bad_blend/result.json"
& $py $run transition --blender $b --blend "$out/source.blend" --transition-spec "$ex/specs/missing_surface.json" --out-blend "$out/missing_surface/take.blend" --result-json "$out/missing_surface/result.json"
```

The first checks the unchanged `SlipBlend`, not a newly generated replacement. Both endpoint **poses** match. The first failure is interior `surface_drift` above 20 mm. Checking all mapped head velocities also exposes a `shin.R` velocity discontinuity at the incoming seam (about 0.350 m/s vs 0.25 m/s). Do not hide it. The separate `tests/test_bpy_transition.py` interior-only control injects slip away from both ends of a passing transition and requires drift to be the **only** failure. The second CLI control must be `unverified` at `saved_result` with `missing_surface_object`. See the [minimal spec and agent guide](../../skills/core/blender-rigging-animation/references/motion-transitions.md).
