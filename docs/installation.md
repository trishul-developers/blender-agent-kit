# Installation and upgrades

[Blender Agent Kit](../README.md) · [All guides](README.md)

## Quick start: fresh device

**Requirements:** Python 3.10+ for host commands (the host core is stdlib-only; optional `numpy`/`jsonschema`/`Pillow` are needed for development tests and review contact sheets, and `opencv-python-headless` is needed for host `image-qa` and `deliver --image-qa-spec`) and **Blender 5.2 LTS+** for Blender-backed commands. Host discovery does not require Blender.

Extract the portable release archive or clone the repository, then from the kit root:

```bash
# Generic core + Unity target + optional profile skills (global agent destinations)
python tools/install.py --agent all --targets unity --packs profiles

# One specific agent:
python tools/install.py --agent codex --targets unity --packs profiles

# Install into one project instead of the user profile:
python tools/install.py --agent claude --targets unity --packs profiles --project .

# Filesystem without symlink/junction support (copy mode):
python tools/install.py --agent antigravity --targets unity --packs profiles --project . --copy
```

On Windows the wrapper `powershell -ExecutionPolicy Bypass -File .\install\install.ps1 ...` is equivalent; on Linux/macOS use `bash install/install.sh ...` (invokes `python3`). `--agent` accepts `all`, `agents`, `antigravity`, `claude`, `codex`, `cursor`, `gemini`, `copilot`, or `opencode`.

| Agent | Global install root | Project install root (`--project`) |
| --- | --- | --- |
| `claude` | `~/.claude/skills` | `<project>/.claude/skills` |
| `codex` | `~/.codex/skills` | `<project>/.agents/skills` |
| `cursor` | `~/.cursor/skills` | `<project>/.agents/skills` |
| `opencode` | `~/.config/opencode/skills` | `<project>/.agents/skills` |
| `antigravity`, `gemini` | `~/.gemini/config/skills` | `<project>/.agents/skills` |
| `agents`, `copilot` | `~/.agents/skills` | `<project>/.agents/skills` |
| `all` | `~/.agents/skills` and `~/.claude/skills` | `<project>/.agents/skills` and `<project>/.claude/skills` |

The installer writes a kit-root pointer manifest (`%LOCALAPPDATA%\blender-agent-kit\manifest.json` on Windows; `$XDG_CONFIG_HOME/blender-agent-kit/manifest.json` or `~/.config/blender-agent-kit/manifest.json` elsewhere). Installed skill links and copied entries resolve the kit through that manifest, so after extracting or moving the kit on a new device, re-run the installer once.

Verify the fresh device without launching Blender, then check Blender/GPU readiness:

```bash
python skills/core/blender-core/scripts/run.py capabilities --json
python skills/core/blender-core/scripts/run.py contract \
  --target unity --project-profile tactical-equipment \
  --asset-class optical_equipment --profile tactical_urp
python tools/doctor.py --device auto   # or --blender <path>, or set BLENDER_EXECUTABLE
python tools/run_tests.py --suite host
```

Then run the Blender-backed suites (using discovered Blender or `--blender`):

```bash
python tools/run_tests.py --suite core
python tools/run_tests.py --suite targets
```

Release archives (`blender-agent-kit-<version>.tar.gz`/`.zip` plus SHA256) are attached to GitHub Releases so a new device can start from one extracted directory with no Git history or machine state.

## Upgrading

The v0.5.0 transition command extends the existing `blender-core` and `blender-rigging-animation` skills. You do not need to install a separate transition skill.

- **Linked checkout:** update the checkout in place. Symlinks and Windows junctions still point to the same folders.
- **Copied skills or a new kit location:** rerun `tools/install.py` with the same agent, targets, packs, project path and copy option. Back up any local edits to installed skill folders first; the installer replaces those entries.
- **Agent still using old instructions:** open a fresh session. Run `python skills/core/blender-core/scripts/run.py capabilities --json` and check `kit_version` and the `transition` command.

For Linux/macOS, use `python3` if `python` is not on `PATH`. If Blender was extracted to a nonstandard directory, set `BLENDER_EXECUTABLE=/absolute/path/to/blender` before invoking doctor or a subcommand. Run `run.py qa --help`, `run.py pack --help`, and similar commands to discover the exact accepted flags without starting Blender.
