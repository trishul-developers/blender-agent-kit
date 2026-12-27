"""Tier 1 host tests: fresh-device installation, portability, and reusable device profiles."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from shared.capabilities import build_capabilities
from shared.contract import build_contract
from shared.version import KIT_VERSION
from tools.install import (
    AGENT_GLOBAL_DEST_MAP,
    AGENT_PROJECT_DEST_MAP,
    resolve_dest_roots,
)

KIT_ROOT = Path(__file__).resolve().parent.parent


class FreshDeviceInstallTests(unittest.TestCase):
    def test_destination_tables_cover_every_supported_agent(self) -> None:
        expected_agents = {
            "agents", "antigravity", "claude", "codex",
            "cursor", "gemini", "copilot", "opencode",
        }
        self.assertEqual(set(AGENT_PROJECT_DEST_MAP), expected_agents)
        self.assertEqual(set(AGENT_GLOBAL_DEST_MAP), expected_agents)

        home = Path.home()
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            self.assertEqual(
                resolve_dest_roots("all", project_dir=project),
                [
                    project.resolve() / ".agents/skills",
                    project.resolve() / ".claude/skills",
                ],
            )
            for agent, rel in AGENT_PROJECT_DEST_MAP.items():
                self.assertEqual(
                    resolve_dest_roots(agent, project_dir=project),
                    [project.resolve() / rel],
                    agent,
                )
        for agent, rel in AGENT_GLOBAL_DEST_MAP.items():
            self.assertEqual(resolve_dest_roots(agent), [home / rel], agent)
        self.assertEqual(
            resolve_dest_roots("all"),
            [home / ".agents/skills", home / ".claude/skills"],
        )

    def test_clean_device_install_and_offline_discovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            project = tmp / "new-device-project"
            config_root = tmp / "config-root"
            env = os.environ.copy()
            env.pop("BLENDER_AGENT_KIT_ROOT", None)
            env.pop("PYTHONPATH", None)
            env["XDG_CONFIG_HOME"] = str(config_root)
            env["LOCALAPPDATA"] = str(config_root)
            env["HOME"] = str(tmp / "home")
            env["USERPROFILE"] = str(tmp / "home")

            proc = subprocess.run(
                [
                    sys.executable,
                    str(KIT_ROOT / "tools" / "install.py"),
                    "--agent", "all",
                    "--targets", "unity",
                    "--packs", "profiles",
                    "--project", str(project),
                    "--copy",
                ],
                cwd=str(tmp),
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)

            for skills_root in (project / ".agents" / "skills", project / ".claude" / "skills"):
                self.assertTrue((skills_root / "blender-core" / "SKILL.md").is_file())
                self.assertTrue((skills_root / "blender-target-unity" / "SKILL.md").is_file())
                self.assertTrue(
                    (skills_root / "blender-profile-tactical-equipment" / "profile.json").is_file()
                )
                self.assertTrue(
                    (skills_root / "blender-profile-tactical-vehicle" / "profile.json").is_file()
                )

            manifest_path = config_root / "blender-agent-kit" / "manifest.json"
            self.assertTrue(manifest_path.is_file())
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(Path(manifest["kit_root"]), KIT_ROOT.resolve())
            self.assertEqual(manifest["targets"], ["unity"])

            copied_entry = project / ".agents" / "skills" / "blender-core" / "scripts" / "run.py"
            disc = subprocess.run(
                [sys.executable, str(copied_entry), "capabilities", "--json"],
                cwd=str(tmp),
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(disc.returncode, 0, disc.stderr or disc.stdout)
            payload = json.loads(disc.stdout)
            self.assertEqual(payload["status"], "ok")
            self.assertEqual(payload["kit_version"], KIT_VERSION)
            profiles = {row["name"] for row in payload["project_profiles"]}
            self.assertIn("tactical-equipment", profiles)
            self.assertIn("tactical-vehicle", profiles)
            skill_rows = {row["name"]: row for row in payload["skills"]}
            self.assertEqual(
                skill_rows["blender-profile-tactical-equipment"]["execution"],
                "configuration",
            )
            self.assertNotIn("guidance-only until", payload["notes"]["batch"])


class NewDeviceProfileReuseTests(unittest.TestCase):
    def test_new_device_profile_reuses_kit_rules_without_code_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            profile = Path(tmp_dir) / "new-device-profile.json"
            profile.write_text(json.dumps({
                "name": "new-device",
                "version": "1.0.0",
                "target_overrides": {
                    "unity": {
                        "qa": {
                            "asset_classes": {
                                "rangefinder": {
                                    "reject_boundary_edges": False,
                                    "require_non_overlapping_uv1": False,
                                    "pivot_rule": "none",
                                    "max_tris": {"lod0": 12000},
                                    "max_lod_bounds_drift_m": 0.003,
                                    "collinearity_checks": [{
                                        "id": "optical-axis",
                                        "sockets": ["Socket_Eye", "Socket_Front"],
                                        "axes": ["X", "Z"],
                                        "tolerance_m": 0.0005,
                                    }],
                                    "optical_bore_checks": [{
                                        "id": "bore",
                                        "mesh": "Body_LOD0",
                                        "eye_socket": "Socket_Eye",
                                        "axis": "Y",
                                        "tube_half_length_m": 0.03,
                                        "aperture_radius_m": 0.012,
                                    }],
                                    "articulation_checks": [{
                                        "id": "hinge",
                                        "pivot": "Pivot_Hinge",
                                        "delta_rotation_deg": [0.0, 0.0, 90.0],
                                        "clearance_object": "Arm_LOD0",
                                        "clearance_axis": "X",
                                        "min_coord_m": -0.2,
                                    }],
                                }
                            }
                        }
                    }
                },
                "review_presets": {
                    "device": {
                        "orthographic_views": ["right", "left", "top", "bottom"],
                        "eye_views": [{"id": "ocular", "eye_socket": "Socket_Eye"}],
                    }
                },
            }), encoding="utf-8")

            contract = build_contract(
                target="unity",
                project_profile=str(profile),
                asset_class="rangefinder",
                preset="device",
            )
            self.assertEqual(contract["project_profile"], "new-device")
            self.assertEqual(contract["qa"]["lod"]["max_bounds_drift_m"], 0.003)
            self.assertEqual(contract["qa"]["collinearity_checks"][0]["id"], "optical-axis")
            self.assertEqual(contract["qa"]["optical_bore_checks"][0]["mesh"], "Body_LOD0")
            self.assertEqual(contract["qa"]["articulation_checks"][0]["pivot"], "Pivot_Hinge")
            self.assertEqual(
                contract["review"]["effective_settings"]["eye_views"][0]["id"],
                "ocular",
            )

            built_in = build_contract(
                target="unity",
                project_profile="tactical-equipment",
                asset_class="optical_equipment",
                preset="equipment",
            )
            self.assertEqual(built_in["qa"]["lod"]["max_bounds_drift_m"], 0.004)
            self.assertEqual(
                built_in["review"]["effective_settings"]["orthographic_views"],
                ["hero", "right", "left", "top", "bottom"],
            )
            self.assertEqual(
                built_in["review"]["effective_settings"]["min_radius_m"],
                0.05,
            )

    def test_capabilities_reports_release_version_and_profiles(self) -> None:
        payload = build_capabilities(KIT_ROOT)
        self.assertEqual(payload["kit_version"], KIT_VERSION)
        self.assertEqual(KIT_VERSION, "0.3.0")
        self.assertEqual(
            {row["name"] for row in payload["project_profiles"]},
            {"tactical-equipment", "tactical-vehicle"},
        )


if __name__ == "__main__":
    unittest.main()
