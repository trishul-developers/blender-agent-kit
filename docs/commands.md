# Command reference

[Blender Agent Kit](../README.md) · [All guides](README.md)

Run these commands from the kit root. Replace placeholder files with your own inputs. Use `--help` on any command for its arguments.

## Agent-first discovery

Before reading target/profile internals, an agent can discover the installed executable surface and resolve the production rules it must satisfy:

```bash
# Host-only: does not locate or launch Blender
python skills/core/blender-core/scripts/run.py capabilities --json

# Host-only: target -> default production policy -> optional project profile
python skills/core/blender-core/scripts/run.py contract \
  --target unity --asset-class solid_prop

# Add project/profile context only when needed
python skills/core/blender-core/scripts/run.py contract \
  --target unity --project-profile tactical-vehicle \
  --asset-class heavy_tracked_vehicle --profile tactical_urp
```

`capabilities` explicitly separates executable commands, configuration plugins, and guidance-only skills. `contract` returns units, naming/classifiers, QA/LOD/material/pivot/UV requirements, texture layout, export/round-trip behavior, and available review presets in one JSON response. This is the preferred source of truth for agent decisions; `SKILL.md` files retain only specialist guardrails that are not usefully expressed as configuration.

## Command surface

The host-facing command surface is intentionally small:

```bash
python skills/core/blender-core/scripts/run.py capabilities --json
python skills/core/blender-core/scripts/run.py contract --target unity --asset-class solid_prop
python skills/core/blender-core/scripts/run.py deliver --blend asset.blend --target unity --asset-class solid_prop --out delivery/
python skills/core/blender-core/scripts/run.py batch --operation qa --input-dir assets --target unity --asset-class solid_prop --out batch-build/
python skills/core/blender-core/scripts/run.py doctor --device auto
python skills/core/blender-core/scripts/run.py inspect --blend asset.blend
python skills/core/blender-core/scripts/run.py qa --blend asset.blend --target unity --asset-class solid_prop
python skills/core/blender-core/scripts/run.py pack --target unity --profile urp --asset-id Prop01 --material Body --input-dir raw/ --out build/
python skills/core/blender-core/scripts/run.py export --blend asset.blend --target unity --profile urp --out build/
python skills/core/blender-core/scripts/run.py bundle --blend asset.blend --spec bundle.json --target unity --out build/
python skills/core/blender-core/scripts/run.py review --blend asset.blend --device auto --out review/
python skills/core/blender-core/scripts/run.py image-qa --spec image-qa.json --artifacts-dir review/image_qa
python skills/core/blender-core/scripts/run.py motion --blend rig.blend --motion-spec motion.json --fbx rig.fbx
python skills/core/blender-core/scripts/run.py transition --blend rig.blend --transition-spec transition.json --out-blend transition.blend --result-json transition.report.json
# Optional public JSON report on any subcommand:
python skills/core/blender-core/scripts/run.py pack --target unity --profile urp --asset-id Prop01 --material Body --input-dir raw/ --out build/ --result-json build/pack.report.json
```

Asset **creation itself is performed by the agent through Blender/Python**, using the modeling and specialist skills. The commands above provide the stable runtime around creation: discovery, inspection, QA, packing, export, bundle delivery, and review evidence.

## Single agent entrypoint

```bash
python skills/core/blender-core/scripts/run.py doctor --device auto

python skills/core/blender-core/scripts/run.py inspect \
  --blend asset.blend

python skills/core/blender-core/scripts/run.py qa \
  --blend asset.blend --target unity --asset-class solid_prop

python skills/core/blender-core/scripts/run.py pack \
  --target unity --profile urp \
  --asset-id Prop01 --material Body \
  --input-dir raw/ --size 2048 --detect-normal-y \
  --out build/

python skills/core/blender-core/scripts/run.py export \
  --blend asset.blend --target unity --profile urp --out build/

python skills/core/blender-core/scripts/run.py bundle \
  --blend vehicle.blend --spec bundle.json --target unity --out build/

python skills/core/blender-core/scripts/run.py review \
  --blend asset.blend --device auto --out review/
```
