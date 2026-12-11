import json
import os
import shutil
import sys
import tempfile
import unittest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from core.profile_manager import Profile, ProfileManager


class TestProfileManager(unittest.TestCase):
    """Unit test suite for athlete profile management and persistence."""

    def setUp(self) -> None:
        """
        Create temporary directory and mock file paths for profiles.

        :return: None
        """
        self.temp_dir = tempfile.mkdtemp()
        self.profiles_path = os.path.join(self.temp_dir, "profiles.json")
        self.legacy_path = os.path.join(self.temp_dir, "config.json")

    def tearDown(self) -> None:
        """
        Remove temporary test directory.

        :return: None
        """
        shutil.rmtree(self.temp_dir)

    def test_profile_to_dict(self) -> None:
        """
        Verify Profile dataclass serializes cleanly into dictionary representation.

        :return: None
        """
        p = Profile(
            name="Alice",
            sessions_dir="/path/to/sessions",
            output_dir="/path/to/output",
            age=28,
            sex="female",
            mass=65.0,
            show_pr=True,
            show_standards=False,
            show_milestones=True,
        )
        data = p.to_dict()
        self.assertEqual(data["name"], "Alice")
        self.assertEqual(data["sex"], "female")
        self.assertEqual(data["mass"], 65.0)
        self.assertFalse(data["show_standards"])

    def test_profile_manager_persistence(self) -> None:
        """
        Verify CRUD lifecycle and disk persistence across ProfileManager instances.

        :return: None
        """
        import core.profile_manager

        orig_file = core.profile_manager.PROFILES_FILE
        orig_legacy = core.profile_manager.LEGACY_CONFIG
        orig_root = core.profile_manager.ROOT_PROFILES_FILE
        core.profile_manager.PROFILES_FILE = self.profiles_path
        core.profile_manager.LEGACY_CONFIG = self.legacy_path
        core.profile_manager.ROOT_PROFILES_FILE = os.path.join(self.temp_dir, "nonexistent_root_profiles.json")

        try:
            pm = ProfileManager()
            self.assertEqual(len(pm.profiles), 0)

            # Add profiles
            p1 = Profile(name="User1", sessions_dir="/s1", output_dir="/o1")
            p2 = Profile(name="User2", sessions_dir="/s2", output_dir="/o2")
            pm.add_profile(p1)
            pm.add_profile(p2)
            pm.set_active(1)

            # Reload fresh instance
            pm2 = ProfileManager()
            self.assertEqual(len(pm2.profiles), 2)
            self.assertEqual(pm2.active_profile_index, 1)
            active = pm2.get_active_profile()
            self.assertIsNotNone(active)
            self.assertEqual(active.name, "User2")

            # Update profile
            p2_updated = Profile(
                name="User2-Edited", sessions_dir="/s2_new", output_dir="/o2_new"
            )
            pm2.update_profile(1, p2_updated)
            self.assertEqual(pm2.get_active_profile().name, "User2-Edited")

            # Delete profile
            pm2.delete_profile(0)
            self.assertEqual(len(pm2.profiles), 1)
            self.assertEqual(pm2.profiles[0].name, "User2-Edited")
        finally:
            core.profile_manager.PROFILES_FILE = orig_file
            core.profile_manager.LEGACY_CONFIG = orig_legacy
            core.profile_manager.ROOT_PROFILES_FILE = orig_root

    def test_plot_linked_history_default_and_serialization(self) -> None:
        """Verify plot_linked_history defaults to True and serializes cleanly."""
        p = Profile(
            name="Athlete",
            sessions_dir=r"C:\Training\HEALTH\2025-2026",
            output_dir=r"C:\Training\HEALTH\gym",
        )
        self.assertTrue(p.plot_linked_history)
        self.assertTrue(p.to_dict()["plot_linked_history"])


if __name__ == "__main__":
    unittest.main()

