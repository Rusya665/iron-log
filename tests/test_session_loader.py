import os
import shutil
import sys
import tempfile
import unittest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from core.session_loader import (
    extract_chain_comments,
    get_chain_deload_dates,
    load_session_chain,
)


def _write_sessions(path: str, content: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)


class TestSessionLoader(unittest.TestCase):
    """Tests for multi-folder LINKED_SESSIONS resolution and merge isolation."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.mkdtemp()

    def tearDown(self) -> None:
        shutil.rmtree(self.temp_dir)

    def test_single_file_load_without_links(self) -> None:
        s_path = os.path.join(self.temp_dir, "2025-2026", "sessions.py")
        _write_sessions(
            s_path,
            """
from core.models import Exercise, Log
SESSIONS_OWNER = "Athlete"
USER_SEX = "male"
EXERCISE_REGISTRY = [Exercise("squat", "Squat")]
BODYMASS_LOG = {"2026-12-01": 85.0}
USER_DATA = {
    "2026-12-01": {"day": 1, "squat": Log([5, 5], [100, 100])},
}
""",
        )
        chain = load_session_chain(s_path)
        self.assertEqual(len(chain.ordered_files), 1)
        self.assertEqual(chain.owner, "Athlete")
        self.assertEqual(chain.sex, "male")
        self.assertIn("2026-12-01", chain.merged_user_data)
        self.assertIn("2026-12-01", chain.head_user_data)

    def test_three_file_relative_chain_merges_chronologically(self) -> None:
        f26 = os.path.join(self.temp_dir, "2025-2026", "sessions.py")
        f27 = os.path.join(self.temp_dir, "2027", "sessions.py")
        f28 = os.path.join(self.temp_dir, "2028", "sessions.py")

        _write_sessions(
            f26,
            """
from core.models import Exercise, Log
SESSIONS_OWNER = "Athlete"
USER_SEX = "male"
CLINICAL_HISTORY = {"2026-01-10": {"event": "Checkup"}}
EXERCISE_REGISTRY = [Exercise("squat", "Squat")]
BODYMASS_LOG = {"2026-12-20": 86.0}
USER_DATA = {
    "2026-12-20": {  # deload
        "day": 1,
        "squat": Log([5], [80]),
    },
}
""",
        )
        _write_sessions(
            f27,
            """
from core.models import Exercise, Log
LINKED_SESSIONS = ["../2025-2026/sessions.py"]
SESSIONS_OWNER = "Athlete"
USER_SEX = "male"
CLINICAL_HISTORY = {"2027-03-01": {"event": "Follow-up"}}
EXERCISE_REGISTRY = [Exercise("squat", "Squat"), Exercise("bench-press", "Bench Press")]
BODYMASS_LOG = {"2027-01-05": 86.5}
USER_DATA = {
    "2027-01-05": {
        "day": 2,
        "bench-press": Log([5], [90]),  # +2.5kg
    },
}
""",
        )
        _write_sessions(
            f28,
            """
from core.models import Exercise, Log
LINKED_SESSIONS = ["../2027/sessions.py"]
SESSIONS_OWNER = "Athlete"
USER_SEX = "male"
EXERCISE_REGISTRY = [Exercise("deadlift", "Deadlift")]
BODYMASS_LOG = {"2028-01-02": 87.0}
USER_DATA = {
    "2028-01-02": {
        "day": 3,
        "deadlift": Log([5], [150]),
    },
}
""",
        )

        chain = load_session_chain(f28)
        self.assertEqual(
            [os.path.realpath(p) for p in chain.ordered_files],
            [os.path.realpath(f26), os.path.realpath(f27), os.path.realpath(f28)],
        )
        self.assertEqual(
            list(chain.merged_user_data.keys()),
            ["2026-12-20", "2027-01-05", "2028-01-02"],
        )
        self.assertEqual(
            [e.id for e in chain.merged_exercise_registry],
            ["squat", "bench-press", "deadlift"],
        )
        self.assertEqual(
            sorted(chain.merged_clinical_history.keys()),
            ["2026-01-10", "2027-03-01"],
        )
        self.assertIn("2026-12-20", get_chain_deload_dates(chain.ordered_files))
        comments = extract_chain_comments(chain.ordered_files)
        self.assertEqual(comments["2027-01-05"]["bench-press"], "+2.5kg")

        # Write isolation: head_* contains only f28
        self.assertEqual(list(chain.head_user_data.keys()), ["2028-01-02"])
        self.assertEqual(list(chain.head_bodymass_log.keys()), ["2028-01-02"])

    def test_cycle_and_diamond_deduplication(self) -> None:
        fa = os.path.join(self.temp_dir, "A", "sessions.py")
        fb = os.path.join(self.temp_dir, "B", "sessions.py")
        fc = os.path.join(self.temp_dir, "C", "sessions.py")
        fd = os.path.join(self.temp_dir, "D", "sessions.py")

        _write_sessions(
            fa,
            """
from core.models import Exercise, Log
LINKED_SESSIONS = ["../B/sessions.py"]  # cycle back to B
EXERCISE_REGISTRY = [Exercise("squat", "Squat")]
BODYMASS_LOG = {"2026-01-01": 80.0}
USER_DATA = {"2026-01-01": {"day": 1, "squat": Log([5], [80])}}
""",
        )
        _write_sessions(
            fb,
            """
from core.models import Exercise, Log
LINKED_SESSIONS = ["../A/sessions.py"]
EXERCISE_REGISTRY = [Exercise("squat", "Squat")]
BODYMASS_LOG = {"2026-02-01": 81.0}
USER_DATA = {"2026-02-01": {"day": 2, "squat": Log([5], [85])}}
""",
        )
        _write_sessions(
            fc,
            """
from core.models import Exercise, Log
LINKED_SESSIONS = ["../A/sessions.py"]
EXERCISE_REGISTRY = [Exercise("squat", "Squat")]
BODYMASS_LOG = {"2026-03-01": 82.0}
USER_DATA = {"2026-03-01": {"day": 3, "squat": Log([5], [90])}}
""",
        )
        _write_sessions(
            fd,
            """
from core.models import Exercise, Log
LINKED_SESSIONS = ["../B/sessions.py", "../C/sessions.py"]
EXERCISE_REGISTRY = [Exercise("squat", "Squat")]
BODYMASS_LOG = {"2026-04-01": 83.0}
USER_DATA = {"2026-04-01": {"day": 1, "squat": Log([5], [95])}}
""",
        )

        chain = load_session_chain(fd)
        self.assertEqual(len(chain.ordered_files), 4)
        self.assertEqual(len(chain.merged_user_data), 4)

    def test_duplicate_workout_date_raises(self) -> None:
        f1 = os.path.join(self.temp_dir, "2026", "sessions.py")
        f2 = os.path.join(self.temp_dir, "2027", "sessions.py")
        _write_sessions(
            f1,
            """
from core.models import Exercise, Log
EXERCISE_REGISTRY = [Exercise("squat", "Squat")]
BODYMASS_LOG = {"2026-12-31": 85.0}
USER_DATA = {"2026-12-31": {"day": 1, "squat": Log([5], [100])}}
""",
        )
        _write_sessions(
            f2,
            """
from core.models import Exercise, Log
LINKED_SESSIONS = ["../2026/sessions.py"]
EXERCISE_REGISTRY = [Exercise("squat", "Squat")]
BODYMASS_LOG = {"2026-12-31": 85.0}
USER_DATA = {"2026-12-31": {"day": 2, "squat": Log([5], [105])}}
""",
        )
        with self.assertRaises(ValueError) as ctx:
            load_session_chain(f2)
        msg = str(ctx.exception)
        self.assertIn("2026-12-31", msg)
        self.assertIn("2026", msg)
        self.assertIn("2027", msg)

    def test_missing_linked_file_raises(self) -> None:
        f2 = os.path.join(self.temp_dir, "2027", "sessions.py")
        _write_sessions(
            f2,
            """
from core.models import Exercise, Log
LINKED_SESSIONS = ["../2026/sessions.py"]
EXERCISE_REGISTRY = []
BODYMASS_LOG = {}
USER_DATA = {}
""",
        )
        with self.assertRaises(FileNotFoundError) as ctx:
            load_session_chain(f2)
        msg = str(ctx.exception)
        self.assertIn("2026", msg)
        self.assertIn("2027", msg)

    def test_scoped_bodymass_carry_forward(self) -> None:
        f26 = os.path.join(self.temp_dir, "2025-2026", "sessions.py")
        f27 = os.path.join(self.temp_dir, "2027", "sessions.py")
        _write_sessions(
            f26,
            """
from core.models import Exercise, Log
EXERCISE_REGISTRY = [Exercise("squat", "Squat")]
BODYMASS_LOG = {"2026-12-15": 85.0, "2026-12-28": {"mass": 86.5, "waist": 84.0}}
USER_DATA = {"2026-12-28": {"day": 1, "squat": Log([5], [100])}}
""",
        )
        _write_sessions(
            f27,
            """
from core.models import Exercise, Log
LINKED_SESSIONS = ["../2025-2026/sessions.py"]
EXERCISE_REGISTRY = [Exercise("squat", "Squat")]
BODYMASS_LOG = {}
USER_DATA = {"2027-01-02": {"day": 2, "squat": Log([5], [102.5])}}
""",
        )
        chain = load_session_chain(f27)
        scoped = chain.get_scoped_bodymass_log()
        self.assertEqual(scoped, {"2027-01-02": 86.5})


if __name__ == "__main__":
    unittest.main()
