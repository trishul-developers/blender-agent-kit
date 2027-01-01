# Blender Agent Kit guides

[Project overview](../README.md) · [Download](https://github.com/trishul-developers/blender-agent-kit/releases/latest) · [Release history](release-history.md)

Run commands from the repository root, not from `docs/`. The host commands use Python 3.10+. Scene operations require Blender 5.2 LTS or newer.

## Choose a workflow

| I want to… | Start with | Then try |
| --- | --- | --- |
| Set up a new machine | [Installation](installation.md) | [Discover commands and target rules](commands.md) |
| Decide what to ask an agent to do | [Skills and capabilities](capabilities.md) | [Example briefs](../README.md#give-your-agent-a-brief) |
| Build and deliver a prop | [Asset pipeline](asset-pipeline.md) | [SupplyCrate](../demo/SupplyCrate/README.md) |
| Build a modular environment | [Project profiles](project-profiles.md) | [Helios Conduit](../demo/SciFiKit/README.md) |
| Check an existing animation | [Rigging and animation](rigging-animation.md) | [Motion check spec](../skills/core/blender-rigging-animation/references/motion-check.example.json) |
| Connect two actions | [Motion transitions](motion-transitions.md) | [Reproduce the four cases](../examples/transition/README.md) |
| Diagnose a visual change | [Review rendering](rendering.md) | [Run a known image comparison](quality-assurance.md#try-an-image-comparison) |
| Check many scenes | [Quality assurance](quality-assurance.md) | [Batch processing and caching](batch-processing.md) |
| Export for Unity | [Unity integration](unity-integration.md) | [Target conventions](../plugins/targets/blender-target-unity/SKILL.md) |

## Evidence and design

- [Independent asset trials and quadcopter comparison](benchmarks.md) — source files, actual QA findings, retrospective estimates and limitations.
- [Canonical demo rebuilds](../demo/README.md) — smoke tests and full rebuilds from the original scripts.
- [Architecture and remaining work](../DESIGN.md) — where engine conventions end and project rules begin.
- [JSON schemas](../schemas/) — machine-readable contracts for inputs.
