"""Tier 1 host-side tests for the tactical-equipment profile, PBR helpers, and installer."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import numpy as np

from shared.contract import build_contract
from shared.pbr_bake import linear_to_srgb
from shared.profile_loader import load_profiled_target, load_project_profile
from shared.target_loader import load_target
from tools.install import install_skills, resolve_dest_roots

KIT_ROOT = Path(__file__).resolve().parent.parent


class TestTacticalEquipmentProfile(unittest.TestCase):
    def test_profile_loads_and_remains_optional_overlay(self) -> None:
        base, _, _ = load_target("unity", kit_root=KIT_ROOT)
        self.assertNotIn("tactical_urp", base["textures"]["profiles"])
        self.assertNotIn("gltf_orm", base["textures"]["profiles"])

        data, path = load_project_profile("tactical-equipment", kit_root=KIT_ROOT)
        self.assertTrue(path.is_file())
        self.assertEqual(data["name"], "tactical-equipment")

        profiled_urp, tex_prof, _, _, _ = load_profiled_target(
            "unity",
            texture_profile="tactical_urp",
            project_profile="tactical-equipment",
            kit_root=KIT_ROOT,
        )
        self.assertEqual(tex_prof, "tactical_urp")
        self.assertIn("Mask", profiled_urp["textures"]["profiles"]["tactical_urp"]["maps"])
        self.assertIn("optical_equipment", profiled_urp["qa"]["asset_classes"])
        self.assertIn("modular_weapon", profiled_urp["qa"]["asset_classes"])
        self.assertIn("held_equipment", profiled_urp["qa"]["asset_classes"])

        profiled_orm, orm_prof, _, _, _ = load_profiled_target(
            "unity",
            texture_profile="gltf_orm",
            project_profile="tactical-equipment",
            kit_root=KIT_ROOT,
        )
        self.assertEqual(orm_prof, "gltf_orm")
        self.assertEqual(
            profiled_orm["textures"]["profiles"]["gltf_orm"]["maps"]["ORM"]["channels"],
            ["ao", "roughness", "metallic"],
        )

    def test_contract_resolves_optical_and_weapon_classes_without_polluting_default(self) -> None:
        default_contract = build_contract(target="unity", asset_class="solid_prop")
        self.assertEqual(default_contract["review"]["available_styles"], ["showcase", "technical"])

        optical = build_contract(
            target="unity",
            project_profile="tactical-equipment",
            asset_class="optical_equipment",
            texture_profile="tactical_urp",
            preset="equipment",
        )
        self.assertEqual(optical["status"], "ok")
        self.assertEqual(optical["qa"]["lod"]["max_tris"]["lod0"], 20000)
        self.assertEqual(optical["review"]["selected_style"], "equipment_technical")
        self.assertEqual(optical["review"]["selected_preset"], "equipment")
        self.assertEqual(optical["review"]["style_settings"]["min_radius_m"], 0.05)
        self.assertEqual(
            optical["review"]["settings"]["orthographic_views"],
            ["hero", "right", "left", "top", "bottom"],
        )

        weapon = build_contract(
            target="unity",
            project_profile="tactical-equipment",
            asset_class="modular_weapon",
            texture_profile="gltf_orm",
        )
        self.assertEqual(weapon["qa"]["lod"]["max_tris"]["lod0"], 35000)
        self.assertEqual(weapon["qa"]["materials"]["max_slots"], 8)
        self.assertIn("ORM", weapon["textures"]["maps"])


class TestPbrBakeHelpers(unittest.TestCase):
    def test_linear_to_srgb_exact_transfer(self) -> None:
        arr = np.array([0.0, 0.001, 0.18, 0.5, 1.0], dtype=np.float32)
        out = linear_to_srgb(arr)
        self.assertAlmostEqual(float(out[0]), 0.0, places=6)
        self.assertAlmostEqual(float(out[1]), 0.01292, places=5)
        self.assertAlmostEqual(float(out[2]), 0.461356, places=4)
        self.assertAlmostEqual(float(out[3]), 0.735357, places=4)
        self.assertAlmostEqual(float(out[4]), 1.0, places=6)


class TestInstallerAgentPaths(unittest.TestCase):
    def test_global_and_project_agent_destinations(self) -> None:
        home = Path.home()
        self.assertEqual(
            resolve_dest_roots("antigravity", project_dir=None),
            [home / ".gemini/config/skills"],
        )
        self.assertEqual(
            resolve_dest_roots("codex", project_dir=None),
            [home / ".codex/skills"],
        )
        self.assertEqual(
            resolve_dest_roots("opencode", project_dir=None),
            [home / ".config/opencode/skills"],
        )
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "repo"
            manifest = Path(tmp) / "cfg" / "manifest.json"
            self.assertEqual(
                resolve_dest_roots("antigravity", project_dir=proj),
                [proj.resolve() / ".agents/skills"],
            )
            res = install_skills(
                agent="antigravity",
                targets=["unity"],
                packs=["profiles"],
                project_dir=proj,
                copy_mode=True,
                kit_root=KIT_ROOT,
                manifest_path=manifest,
            )
            self.assertEqual(res["status"], "ok")
            self.assertTrue((proj / ".agents/skills/blender-profile-tactical-equipment/profile.json").is_file())


if __name__ == "__main__":
    unittest.main()
