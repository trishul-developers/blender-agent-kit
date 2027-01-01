# Independent trials and workflow comparisons

[Blender Agent Kit](../README.md) · [All guides](README.md)

## Independently tested — two real 3D asset workflows

**Canonical reproduction:** [`demo/README.md`](../demo/README.md) documents the v0.3.0+ source-bound full/smoke entrypoints. The separate `demos/` tree is retained only as historical v0.2.1 provenance.

A separate agent installed **Blender 5.2.4 LTS** and the **unmodified Blender Agent Kit v0.2.1** release, then authored two new assets from scratch. It recorded installation friction, actual QA failures, output files, real Blender FBX round trips, and an estimated with-kit versus no-kit effort comparison. This is an **agent-authored field trial**, not a controlled benchmark or Unity Editor test.

### SupplyCrate — procedural prop, PBR, QA, LOD and collision

![Independently authored SupplyCrate hero render](../demo/SupplyCrate/showcase/01_hero.webp)

An independently authored weathered wood-and-steel prop with a **2,048² PBR atlas** and LODs of **4,204 → 1,084 → 136 triangles**. The kit's QA caught **two actual production defects** in earlier iterations: a missing common root and a **2.5 mm pivot offset**. The corrected scene reports **0 QA errors**, and all **4/4 FBX exports** passed Blender fresh-import checks.

![Actual collision wireframe overlay over the SupplyCrate](../demo/SupplyCrate/showcase/05_collision_overlay.webp)

<details>
<summary><strong>View SupplyCrate technical proof: PBR → URP, LODs, orthographics, distance grid</strong></summary>

![Five raw PBR maps and four Unity URP packed maps](../demo/SupplyCrate/showcase/06_pbr_to_urp_textures.webp)

![Three SupplyCrate LODs](../demo/SupplyCrate/showcase/03_lod_comparison.webp)

![SupplyCrate orthographic review](../demo/SupplyCrate/showcase/02_orthographic_multiview.webp)

![SupplyCrate LOD versus distance](../demo/SupplyCrate/showcase/04_lod_distance_grid.webp)

</details>

[Independent SupplyCrate source, evidence, and reproduction instructions](../demo/SupplyCrate/README.md)

### Helios Conduit — modular Sci-Fi environment and hierarchy-safe export

![Independently authored Helios Conduit modular corridor](../demo/SciFiKit/showcase/01_hero_assembly.webp)

The agent created **six modular piece types** and an assembled corridor of **21 module instances, 109 objects, and 13,308 triangles**. The representative bulkhead has four LODs (**2,392 / 904 / 336 / 60 triangles**), six directional sockets, a nested hierarchy, and three walkable collision hulls. All **6/6 FBX exports** passed Blender fresh-import parity, including hierarchy and transform checks.

![Sci-Fi bulkhead LOD comparison](../demo/SciFiKit/showcase/03_lod_comparison.webp)

<details>
<summary><strong>View Sci-Fi technical proof: modules, collision/sockets and materials</strong></summary>

![Six-piece Sci-Fi module catalog and technical multiview](../demo/SciFiKit/showcase/02_technical_multiview.webp)

![Bulkhead collision, sockets, hierarchy and round-trip evidence](../demo/SciFiKit/showcase/04_collision_hierarchy_sockets.webp)

![Trim sheet, emissive and Unity URP texture evidence](../demo/SciFiKit/showcase/05_textures_materials.webp)

</details>

[Independent Sci-Fi source, evidence, and reproduction instructions](../demo/SciFiKit/README.md)

### What the independent agent found valuable

| Real-world result | Evidence from the v0.2.1 trial |
| --- | --- |
| **Asset correctness** | QA caught an unrooted scene and 2.5 mm pivot drift; both failures and final passing reports are retained |
| **Hierarchy-safe FBX** | **10/10 exported FBXs** passed Blender fresh-import triangle parity; the bulkhead also passed parent/local-transform verification |
| **Unity URP texture preparation** | 16-bit OpenGL normal preservation and verified smoothness-from-roughness alpha packing; the SupplyCrate comparison contains all **5 source + 4 packed** maps |
| **Agent-readable automation** | Structured `inspect`, `qa`, `pack`, `bundle`, and `review` results fed the agent's technical proof sheets |
| **Review evidence** | Headless orthographic, LOD/range, and wireframe collision views reduced custom rendering work |

### Agent-reported effort savings — estimates, not benchmarks

| Scope | Estimated effort with kit | Estimated without kit | Estimated saving |
| --- | ---: | ---: | ---: |
| Pipeline engineering (setup, packing, QA, review, sheets, export) | 62 min | 238–308 min | **74–80%** |
| Combined end-to-end work (both new demos) | 148 min | 329–399 min | **55–63%** |

The agent estimated the with-kit minutes from its implementation record and estimated the no-kit baseline from required custom Blender/Python work. **These are retrospective estimates, not independently timed measurements, an A/B benchmark, or guaranteed savings.** Geometry authoring remained custom; the agent's strongest benefits were **QA, texture packing, automated rendering, and hierarchy-safe export/round-trip validation**. Its contact-sheet presentation work still required custom scripts and even added some overhead.

Read the [complete independent report](../demo/REPORT.md), [capability evaluation](../demo/KIT_EVALUATION.md), [effort methodology](../demo/EFFORT_ANALYSIS.md), and [improvement backlog](../demo/IMPROVEMENT_BACKLOG.md). No Unity Editor import was performed; the proof is based on Blender validation and documented texture checks.

## Blind-subagent workflow comparison — 0.48 m quadcopter

A **second, separately conducted experiment** assigned a matching 0.48 m quadcopter brief to **two fresh, reportedly isolated subagents**: Arm A used plain Blender Python (`bpy`) without being told about Blender Agent Kit or the comparison; Arm B was explicitly given the kit's skills and CLI. Both produced original Blender scenes and scripts. Afterward, the evaluator ran **the same Blender Agent Kit `solid_prop` production policy resolved for the Unity target on both scenes**, including the baseline. This is stronger isolation than the **earlier same-session exploratory experiment**, which is **not** the data shown below.

The supplied ZIP contains both Python builders, both `.blend` scenes, original renders, exported FBX files, separate audit JSON, and the kit's final QA/export reports. The plain-`bpy` builder has **no kit imports/CLI references**; the kit-guided builder contains explicit kit integration. **Fresh-subagent prompt isolation is described by the experiment report, but raw subagent prompts/transcripts or independent execution-attestation logs were not included in the submitted ZIP**, so complete absence of contextual leakage cannot be proven from these files alone.

| Observed result | Arm A: blind plain `bpy` | Arm B: Blender Agent Kit |
| --- | ---: | ---: |
| Agent turns | **8** | **13** (includes skill discovery and QA fixes) |
| Recorded Blender compute across actual runs | **376.12 s** (4 executions) | **56.49 s** (8 CLI executions) |
| Reported end-to-end elapsed time | **~15 min** | **~7.5 min** |
| Custom studio/render/export boilerplate | **150 lines** | **0 lines** (agent-classified) |
| Uniform kit `solid_prop` policy errors (Unity target) | **90 — FAIL** | **0 — PASS** |
| QA warnings | **0** | **43 `uv1_overlap_unverified`** |
| Final mesh count / triangles | **81 / 23,746** | **43 / 10,240** |
| Materials | **23** | **2** |
| Blender FBX verification | Custom round-trip reported as passed; no kit manifest | Kit fresh-import **PASS: 10,240 → 10,240 triangles** plus manifest |
| Skill reading | No explicit kit skill reads reported | Six skill documents + internal kit references; **~2,648 tokens estimated from characters**, not metered |

### Findings and trade-offs

- **QA and export readiness:** The independent uniform audit recorded **81 missing UV1**, **6 boundary-edge**, **1 triangle-budget**, **1 material-budget**, and **1 pivot-rule** error in Arm A (90 total). Arm B's initial QA found a **20-edge non-manifold GPS mast dome**; the agent fixed it, producing **zero final errors**, 43 watertight meshes and Blender FBX parity. The **43 final UV1-overlap-unverified warnings** are an explicit remaining validation limitation.
- **Execution efficiency:** The observed Blender compute total was **319.63 s (85.0%) lower**, or approximately **6.7× less**, in Arm B; the report also gives **~2× lower overall elapsed time**. The tasks shared an asset brief but **did not execute equivalent rendering or verification workloads**. Arm A invested in longer CPU Cycles studio renders, while Arm B used quicker four-view technical review rendering. This is an **observed workflow difference, not an isolated library-speed or token-efficiency benchmark**.
- **Boilerplate and agent effort:** The evaluator classified **150 lines of render/export/QA plumbing** in Arm A versus **none in Arm B**, whose script delegated these stages to kit commands. Arm B nevertheless needed **5 more agent turns** (13 vs 8) to read skills, inspect kit internals and remediate QA findings. The script-length and token figures are not model-billing measurements.
- **Presentation-quality trade-off:** Arm A's custom studio renders were reported as brighter and more presentation-ready. Arm B's fast automated review views had **darker backgrounds and less effective framing** for carbon/anodized surfaces—an actionable improvement area for review presets.
- **Different final models:** Arm A retained 23,746 triangles, 23 materials and studio objects in its source scene; Arm B produced a 10,240-triangle, two-material, single-root asset. Despite the matching brief and shared evaluation policy, this is **one pair of independent implementations**, not a repeated statistical trial or a comparison of geometrically identical assets.

**Bottom line:** In the supplied two-subagent comparison, the kit-guided arm produced a **Blender Agent Kit policy-QA-passing Blender asset for the Unity target, with structured export evidence** with less recorded Blender compute and less custom pipeline code, at the cost of more agent turns and less polished default presentation renders. These are **single-run observed outcomes**, not universally guaranteed percentage savings. The earlier independent SupplyCrate/Sci-Fi **74–80% pipeline / 55–63% end-to-end** figures remain separate *retrospective estimates*.

*Evidence provenance:* the supplied [HTML benchmark report](../demo/blind_a_b_benchmark_quadcopter_assembly_in_blender_plain_bpy_vs_blender_agent_kit.html) and [asset archive](../demo/quadcopter-blind-ab-assets.zip) are now published under `demo/`. The source archive contains `arm_a_no_skill/`, `arm_b_with_skill/` and `audit/` with raw scenes, code, renders and structured checks. This guide describes that submitted evidence, **not** a maintainer rerun.
