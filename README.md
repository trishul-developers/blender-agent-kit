<h1 align="center">Blender Agent Kit</h1>

<p align="center"><strong>Give AI agents a repeatable way to build, animate, check and export Blender assets.</strong></p>

<p align="center">
  <a href="https://github.com/trishul-developers/blender-agent-kit/releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/trishul-developers/blender-agent-kit?color=168579"></a>
  <a href="https://github.com/trishul-developers/blender-agent-kit/actions/workflows/ci.yml"><img alt="CI status" src="https://github.com/trishul-developers/blender-agent-kit/actions/workflows/ci.yml/badge.svg?branch=main"></a>
  <a href="docs/installation.md"><img alt="Blender 5.2 or newer" src="https://img.shields.io/badge/Blender-5.2%2B-e87d0d"></a>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-52627a"></a>
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="https://github.com/trishul-developers/blender-agent-kit/releases/latest">Download</a> ·
  <a href="docs/README.md">Documentation</a> ·
  <a href="demo/README.md">Demos</a> ·
  <a href="RELEASES/v0.5.1.md">What's new</a>
</p>

[![Helios Conduit: a modular sci-fi corridor assembled from reusable Blender assets](docs/media/helios.webp)](demo/SciFiKit/README.md)

Your agent writes Blender Python to create or edit a real `.blend` file. The kit gives it reusable skills and headless commands to check the result, render review images and verify exported files. You get editable scenes, scripts and JSON reports you can inspect or rerun in CI.

## See it in action

| [Build a game prop](demo/SupplyCrate/README.md) | [Connect two actions](docs/motion-transitions.md) |
| :--- | :--- |
| [![Weathered timber supply crate with steel fittings](docs/media/crate.webp)](demo/SupplyCrate/README.md) | [![A rigged figure blends from walking to running](docs/media/walk-run.gif)](docs/motion-transitions.md) |
| **SupplyCrate** · One PBR atlas, collision geometry and three levels of detail: 4,204 → 1,084 → 136 triangles. | **Walk → Run** · Select compatible frames, create an editable transition and verify both seams after reopening. |
| [![Side view and graph showing 79.1 mm of left toe drift against a 20 mm limit](docs/media/foot-drift.gif)](docs/motion-transitions.md#catch-a-sliding-foot) | [![The LOD 0 and LOD 2 crate renders alternate with a red overlay of changed pixels](docs/media/image-diff.gif)](docs/quality-assurance.md#try-an-image-comparison) |
| **Catch foot slip** · The endpoint poses match, but the toe slides **79.1 mm** in the middle. The example fails its 20 mm limit. | **Compare renders** · Image QA highlights changed pixels in red. This example deliberately uses a strict threshold to show a failure. |

The [Helios Conduit corridor](demo/SciFiKit/README.md) above uses six modular pieces. Explore the [module catalog](demo/SciFiKit/showcase/02_technical_multiview.webp), [sockets and collision](demo/SciFiKit/showcase/04_collision_hierarchy_sockets.webp) or [texture maps](demo/SciFiKit/showcase/05_textures_materials.webp).

## Quick start

Use **Python 3.10+** for host commands and **Blender 5.2 LTS+** for scene operations. [Download and extract the kit](https://github.com/trishul-developers/blender-agent-kit/releases/latest) or clone this repository. Run the commands below from the kit root.

**1. Discover the available commands and check Blender.**

```bash
python skills/core/blender-core/scripts/run.py capabilities --json
python tools/doctor.py --device auto
```

Discovery works without Blender. If the doctor cannot find it, set `BLENDER_EXECUTABLE` to the Blender executable's full path.

**2. Install the skills for your agent.** This example installs the core skills, Unity target and optional profiles for Codex:

```bash
python tools/install.py --agent codex --targets unity --packs profiles
```

Replace `codex` with `claude`, `cursor`, `opencode`, `gemini`, `antigravity`, `copilot` or `agents`. Add `--project .` for a project install. [Installation paths and copy mode](docs/installation.md)

**3. Try a real scene.** Inspect the supplied crate without modifying it:

```bash
python skills/core/blender-core/scripts/run.py inspect --blend demo/SupplyCrate/scenes/SupplyCrate.blend
```

Next, [rebuild the demos from source](demo/README.md) or [generate a transition](examples/transition/README.md). The examples include expected results so you can tell a successful check from a failed one.

## What can your agent do?

| Workflow | What the agent can produce | Guide |
| :--- | :--- | :--- |
| Modeling | Procedural props, modular environments and precision parts built from dimensions | [Modeling](skills/core/blender-modeling/SKILL.md) |
| UVs and materials | UV sets, baked PBR maps and packed URP, HDRP or glTF textures | [UVs and baking](skills/core/blender-uv-baking/SKILL.md) |
| Runtime geometry | Reduced-detail meshes, collision proxies and triangle budgets by LOD | [LODs and collision](skills/core/blender-lod-collision/SKILL.md) |
| Rigging | Armatures, staged clips, calibrated joint checks and surface-contact reports | [Rigging and animation](docs/rigging-animation.md) |
| Transitions | Editable blends, signed turns, paired previews and seam measurements | [Motion transitions](docs/motion-transitions.md) |
| Quality checks | Mesh, UV, pivot, hierarchy, symmetry and render comparisons | [QA](docs/quality-assurance.md) |
| Review | Orthographic views, close-ups, distance grids and contact sheets | [Rendering](docs/rendering.md) |
| Delivery | FBX, GLB, glTF, multi-file bundles, manifests and Blender reimport checks | [Asset pipeline](docs/asset-pipeline.md) |
| Batch processing | Folder jobs, cache hits and misses, per-asset timings and failure reports | [Batch jobs](docs/batch-processing.md) |

## Give your agent a brief

Tell the agent what to build, what must stay unchanged and what evidence you want back.

**Create a modular prop**

> Build a one-metre industrial cabinet with a separate hinged door. Give it a bottom-center pivot, three LODs and simple collision. Check the Unity solid-prop rules before exporting. Show me front, side and collision views.

**Audit an existing scene**

> Inspect `vehicle.blend` without editing it. Check the left and right socket pairs against my project profile. Report each mismatch in millimetres and identify anything you couldn't verify.

**Blend animation clips**

> Connect the Walk and Run actions on my rig. Save a new `.blend`, keep the original actions and NLA tracks, and compare both seams against a naive blend. Report the worst change in bone velocity.

**Process a folder**

> Run QA on the `.blend` files in `assets/`. Group failures by rule, list the affected objects and show which files were served from cache. Don't export failed assets.

## Motion checks and transitions

Use `motion` to check existing animation. In [v0.5.1](docs/rigging-animation.md#check-a-handover), verify that a hand keeps its grip while the same object clears a strap, and catch finger snaps during the exchange. Use `transition` to **author a new action** on the same rig.

<p align="center">
  <a href="docs/motion-transitions.md"><img src="docs/media/compare.gif" width="644" alt="Synchronized Walk to Run playback: naive blend on the left and generated blend on the right"></a>
</p>

The comparison plays at one-third speed. The teal segment marks the blend. In this fixture, the largest angular velocity change at a seam dropped from **252.6°/s to 47.1°/s**. Review the original at normal speed before accepting it.

| Rotation intent | When to use it |
| :--- | :--- |
| `shortest_path` (default) | Blend between endpoint orientations. A +270° turn can take the −90° route. |
| `preserve_heading` | Keep the signed turn from the incoming clip's anchor to entry, including a full spin. Speed limits still apply. |

The kit detects sliding; it does not repair it. See the [transition guide](docs/motion-transitions.md), [JSON schema](schemas/transition.schema.json) and [four reproducible cases](examples/transition/README.md).

This release updates `blender-core` and `blender-rigging-animation`. **No new skill or mandatory dependency** is needed. Linked installs follow the checkout. For copies or a relocated kit, [rerun the installer](docs/installation.md#upgrading).

## Why use a kit alongside Blender Python?

Blender Python gives you control over the scene. The kit lets multiple agents and CI jobs apply the same production rules without each writing a new validator, render setup or export checker.

| Instead of… | Ask the agent to… |
| :--- | :--- |
| Guessing budgets, names or axes | Resolve the target and project rules with `contract` before modeling. |
| Trusting a finished script | Run `qa` and report the objects and measurements behind each failure. |
| Inspecting every render manually | Flag pixel or silhouette changes with `image-qa`, then review the flagged views. |
| Assuming an exported FBX is correct | Reimport it into Blender and compare the result against the source. |

In the [independent asset trial](docs/benchmarks.md), QA caught a missing common root and **2.5 mm of pivot drift** on the crate. After corrections, all ten FBX files across both demos passed Blender triangle-count checks. The [quadcopter comparison](docs/benchmarks.md#blind-subagent-workflow-comparison--048-m-quadcopter) also records trade-offs in agent effort, render quality and unresolved UV checks.

## How delivery works

```mermaid
flowchart LR
    A[Inspect scene] --> B{QA passes?}
    B -->|No| C[Report failures]
    B -->|Yes| D[Pack and review]
    D --> E{Requested checks pass?}
    E -->|No| C
    E -->|Yes| F[Export or bundle]
    F --> G[Verify and report]
```

By default, failed geometry QA stops delivery before review and export. Packing, motion checks and image checks are opt-in. Missing required evidence blocks success. [Delivery commands and options](docs/asset-pipeline.md#qa-gated-delivery)

The core handles Blender operations. The **Unity target** defines engine conventions. A **project profile** supplies rules such as socket positions and material budgets. Keep game-specific prefab setup and runtime behavior in your project.

## Documentation

| Start here | Go deeper |
| :--- | :--- |
| [Installation and upgrades](docs/installation.md) | [Agent skills and capabilities](docs/capabilities.md) |
| [CLI reference](docs/commands.md) | [Batch processing](docs/batch-processing.md) |
| [Asset pipeline](docs/asset-pipeline.md) | [Project profiles](docs/project-profiles.md) · [Unity integration](docs/unity-integration.md) |
| [Rigging and animation](docs/rigging-animation.md) | [Motion transitions](docs/motion-transitions.md) |
| [Quality assurance](docs/quality-assurance.md) | [Review renders](docs/rendering.md) |
| [Examples and evidence](docs/benchmarks.md) | [Architecture](DESIGN.md) · [Release history](docs/release-history.md) |

## Limits and roadmap

The kit operates on Blender scenes and scripts. It is not a neural text-to-3D model. Image checks measure pixels, not artistic quality. Blender reimport is not a Unity Editor or game-runtime test.

Open areas include geometric UV-overlap detection, texel-density checks and collider convexity checks. See [remaining work](DESIGN.md#15-remaining-work) for the design backlog.

## Support and license

For custom Blender-to-Unity pipelines, automated asset QA or agent workflows, see [engineering services](https://www.trishul-dev.com/hire) or contact [sumit.dhaka@trishul-dev.com](mailto:sumit.dhaka@trishul-dev.com).

Released under the [MIT License](LICENSE).
