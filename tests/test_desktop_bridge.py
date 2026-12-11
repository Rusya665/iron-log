import os
import sys
import unittest
from unittest.mock import MagicMock, patch

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from ui.desktop import WebViewBridgeApi  # noqa: E402


class TestDesktopBridge(unittest.TestCase):
    """Unit test suite for the pywebview desktop bridge interface."""

    def setUp(self) -> None:
        """
        Initialize the bridge API instance.

        :return: None
        """
        self.api = WebViewBridgeApi()

    def test_get_and_toggle_settings(self) -> None:
        """
        Verify retrieving settings dictionary and toggling boolean setting values.

        :return: None
        """
        settings = self.api.get_settings()
        self.assertIn("auto_login", settings)
        self.assertIn("show_pr", settings)

        orig_auto_login = settings["auto_login"]
        new_settings = self.api.toggle_setting("auto_login")
        self.assertEqual(new_settings["auto_login"], not orig_auto_login)

        # Toggle back
        restored_settings = self.api.toggle_setting("auto_login")
        self.assertEqual(restored_settings["auto_login"], orig_auto_login)

    def test_search_standards(self) -> None:
        """
        Verify fuzzy standard search returns matching tier records.

        :return: None
        """
        results = self.api.search_standards("bench")
        self.assertIsInstance(results, list)
        self.assertGreater(len(results), 0)
        first = results[0]
        self.assertIn("name", first)
        self.assertIn("beg", first)
        self.assertIn("int", first)

    def test_restore_pre_deload_no_profile(self) -> None:
        """
        Verify restore_pre_deload fails gracefully when no profile is active.

        :return: None
        """
        self.api.manager.get_active_profile = MagicMock(return_value=None)
        res = self.api.restore_pre_deload()
        self.assertFalse(res["success"])
        self.assertIn("error", res)

    @patch("ui.bridge.get_update_details")
    def test_check_updates(self, mock_details: MagicMock) -> None:
        """
        Verify check_updates formats update metadata response.

        :param mock_details: Mocked get_update_details function.
        :return: None
        """
        mock_details.return_value = {
            "has_update": True,
            "current_version": "2.0.0",
            "latest_version": "2.1.0",
            "download_url": "https://example.com/IronLog_Setup.exe",
            "release_notes": "Awesome features",
            "asset_size": 123456,
        }
        res = self.api.check_updates()
        self.assertTrue(res["has_update"])
        self.assertEqual(res["version"], "2.1.0")
        self.assertEqual(res["url"], "https://example.com/IronLog_Setup.exe")
        self.assertEqual(res["notes"], "Awesome features")

    def test_update_status_initial(self) -> None:
        """
        Verify initial update status payload structure.

        :return: None
        """
        status = self.api.get_update_status()
        self.assertIn("state", status)
        self.assertIn("percent", status)

    def test_linked_chain_write_isolation_and_profile_gym_preservation(self) -> None:
        """Verify prefill/missing masses only touch head file and profile edit preserves HEALTH\\gym."""
        import shutil
        import tempfile
        import core.profile_manager
        from core.profile_manager import Profile, ProfileManager

        temp_dir = tempfile.mkdtemp()
        try:
            health_dir = os.path.join(temp_dir, "HEALTH")
            gym_dir = os.path.join(health_dir, "gym")
            dir_26 = os.path.join(health_dir, "2025-2026")
            dir_27 = os.path.join(health_dir, "2027")
            os.makedirs(gym_dir, exist_ok=True)
            os.makedirs(dir_26, exist_ok=True)
            os.makedirs(dir_27, exist_ok=True)

            f26 = os.path.join(dir_26, "sessions.py")
            f27 = os.path.join(dir_27, "sessions.py")
            with open(f26, "w", encoding="utf-8") as f:
                f.write("""from core.models import Exercise, Log
SESSIONS_OWNER = "Athlete"
USER_SEX = "male"
BODYMASS_LOG = {}
EXERCISE_REGISTRY = [Exercise("squat", "Squat")]
USER_DATA = {
    "2026-12-20": {"day": 1, "squat": Log([5], [100])},
}
""")
            with open(f27, "w", encoding="utf-8") as f:
                f.write("""from core.models import Exercise, Log
LINKED_SESSIONS = ["../2025-2026/sessions.py"]
SESSIONS_OWNER = "Athlete"
USER_SEX = "male"
BODYMASS_LOG = {
}
EXERCISE_REGISTRY = [Exercise("squat", "Squat")]
USER_DATA = {
    "2027-01-02": {"day": 2, "squat": Log([5], [102.5])},
}
""")
            orig_profiles = core.profile_manager.PROFILES_FILE
            core.profile_manager.PROFILES_FILE = os.path.join(temp_dir, "profiles.json")
            try:
                api = WebViewBridgeApi()
                api.manager.profiles = [Profile("Athlete", dir_26, gym_dir, sex="male")]
                api.manager.active_profile_index = 0

                # Edit sessions_dir to 2027 -> output_dir must stay HEALTH\gym
                res = api.save_profile({"name": "Athlete", "sessions_dir": dir_27, "sex": "male"}, is_edit=True, index=0)
                self.assertTrue(res["success"])
                self.assertEqual(api.manager.get_active_profile().output_dir, gym_dir)

                # Toggle plot_linked_history
                s0 = api.get_settings()
                self.assertTrue(s0["plot_linked_history"])
                s1 = api.toggle_setting("plot_linked_history")
                self.assertFalse(s1["plot_linked_history"])

                # Prefill must only add 2027-01-02, NOT 2026-12-20
                pref = api.run_bodymass_prefill()
                self.assertTrue(pref["success"])
                self.assertEqual(pref["dates"], ["2027-01-02"])

                miss = api.get_missing_masses()
                self.assertEqual(miss["entries"], ["2027-01-02"])
            finally:
                core.profile_manager.PROFILES_FILE = orig_profiles
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()

