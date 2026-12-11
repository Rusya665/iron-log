import statistics
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

import xlsxwriter

from core.models import Exercise, Log
from core.standards import get_exercise_standard


@dataclass
class Metric:
    name: str
    func: Callable[[Log], float]
    fmt_str: str = "0.0"
    is_plottable: bool = False
    is_helper: bool = False


def calc_vol(d: Log) -> float:
    """
    Calculate total volume for a single exercise log entry.

    :param d: Exercise log entry containing reps and mass lists.
    :return: Calculated total volume in kg.
    """
    return sum(r * m for r, m in zip(d.reps, d.mass))


def calc_avg_mass(d: Log) -> float:
    """
    Calculate average mass across all sets in an exercise log entry.

    :param d: Exercise log entry containing reps and mass lists.
    :return: Mean mass lifted across sets, or 0.0 if empty.
    """
    return statistics.mean(d.mass) if d.mass else 0.0


def calc_stdev(d: Log) -> float:
    """
    Calculate standard deviation of mass across sets in an exercise log entry.

    :param d: Exercise log entry containing reps and mass lists.
    :return: Standard deviation of set masses, or 0.0 if fewer than 2 sets.
    """
    return statistics.stdev(d.mass) if len(d.mass) > 1 else 0.0


def calc_brzycki(d: Log) -> float:
    """
    Calculate estimated 1RM using the Brzycki formula across all sets in a log entry.

    :param d: Exercise log entry containing reps and mass lists.
    :return: Highest estimated 1RM among sets in the log entry.
    """
    if not d.reps:
        return 0.0
    if d.mass and max(d.mass) == 0:
        valid_reps = [r for r in d.reps if r > 0]
        return float(max(valid_reps)) if valid_reps else 0.0

    one_rms = [
        m * (36 / (37 - r)) if r < 37 else m
        for r, m in zip(d.reps, d.mass)
        if r > 0
    ]
    return float(max(one_rms)) if one_rms else 0.0


METRICS_CONFIG: List[Metric] = [
    Metric("Avg Reps", lambda d: statistics.mean(d.reps) if d.reps else 0, "0.00"),
    Metric("Avg Mass", calc_avg_mass, "0.00"),
    Metric("Volume", calc_vol, "#,##0"),
    Metric("Est 1RM", calc_brzycki, "0.00"),
    Metric("Stdev Mass", calc_stdev, "0.00", is_helper=True),
    Metric(
        "Stdev Reps",
        lambda d: statistics.stdev(d.reps) if len(d.reps) > 1 else 0,
        "0.00",
        is_helper=True,
    ),
    Metric("Std (Beg)", lambda d: 0, "0.00", is_helper=True),
    Metric("Std (Nov)", lambda d: 0, "0.00", is_helper=True),
    Metric("Std (Int)", lambda d: 0, "0.00", is_helper=True),
    Metric("Std (Adv)", lambda d: 0, "0.00", is_helper=True),
    Metric("Std (Eli)", lambda d: 0, "0.00", is_helper=True),
    Metric("Bg (Unt)", lambda d: 0, "0", is_helper=True),
    Metric("Bg (Beg)", lambda d: 0, "0", is_helper=True),
    Metric("Bg (Nov)", lambda d: 0, "0", is_helper=True),
    Metric("Bg (Int)", lambda d: 0, "0", is_helper=True),
    Metric("Bg (Adv)", lambda d: 0, "0", is_helper=True),
    Metric("Bg (Eli)", lambda d: 0, "0", is_helper=True),
]

CHART_CONFIG = {
    "summary": {"width": 1000, "height": 500},
    "pie": {"width": 600, "height": 450},
    "column": {"width": 600, "height": 350},
    "individual": {"width": 800, "height": 450},
}


class TrainingLogProcessor:
    def __init__(
        self,
        output_path: str,
        exercises: List[Exercise],
        user_data: Dict[str, Dict[str, Log]],
        bodymass_log: Dict[str, Any],
        user_profile: Optional[Dict[str, Any]] = None,
        all_time_user_data: Optional[Dict[str, Dict[str, Log]]] = None,
        all_time_bodymass_log: Optional[Dict[str, Any]] = None,
        source_files: Optional[List[str]] = None,
        plot_scope: Optional[str] = None,
    ) -> None:
        """
        Initialize the TrainingLogProcessor with session datasets and formatting configs.

        :param output_path: Destination path for the generated Excel workbook.
        :param exercises: Registered exercise definitions.
        :param user_data: User workout logs keyed by date.
        :param bodymass_log: Historical body mass and measurement logs keyed by date.
        :param user_profile: User profile dictionary containing metadata and preferences.
        :param all_time_user_data: Optional full-history workout logs for PRs and milestone tiers.
        :param all_time_bodymass_log: Optional full-history body mass log for PRs and milestone tiers.
        :param source_files: Optional ordered list of sessions.py file paths used to build this log.
        :param plot_scope: Optional label describing the active history scope.
        :return: None.
        """
        self.output_path = output_path
        self.exercises = exercises
        self.user_data = user_data
        self.bodymass_log = bodymass_log
        self.all_time_user_data = all_time_user_data if all_time_user_data is not None else user_data
        self.all_time_bodymass_log = (
            all_time_bodymass_log if all_time_bodymass_log is not None else bodymass_log
        )
        self.source_files = list(source_files) if source_files else []
        self.plot_scope = plot_scope
        self.user_profile = user_profile or {}
        self.metrics = METRICS_CONFIG

        if not self.bodymass_log:
            raise ValueError("CRITICAL ERROR: 'BODYMASS_LOG' is empty.")

        self.wb = xlsxwriter.Workbook(self.output_path)
        self.ws_charts = self.wb.add_worksheet("Progress_Charts")
        self.ws_data = self.wb.add_worksheet("Data_Log")
        self.ws_definitions = self.wb.add_worksheet("Definitions")
        self.ws_calculations = self.wb.add_worksheet("Calculations")
        self.ws_user_profile = self.wb.add_worksheet("User_Profile")
        self.ws_personal_records = self.wb.add_worksheet("Personal_Records")

        self.row_cursor = 0
        self.chart_row_cursor = 0
        self.col_map: Dict[str, Dict[str, int]] = {}
        self.exercise_volumes = {ex.id: 0.0 for ex in self.exercises}
        self.weekly_sessions: Dict[str, int] = {}

        self.bw_rows = 0
        self.measurement_cols = 0

        self.levels = [
            ("Beginner", "Beg", "#0d0887"),
            ("Novice", "Nov", "#7e03a8"),
            ("Intermediate", "Int", "#cb4679"),
            ("Advanced", "Adv", "#f89441"),
            ("Elite", "Eli", "#f0f921"),
        ]
        self.bg_levels = [
            ("Bg (Unt)", "#E8E8E8", 95),  # Light grey, near-invisible for untrained
            ("Bg (Beg)", "#0d0887", 90),
            ("Bg (Nov)", "#7e03a8", 90),
            ("Bg (Int)", "#cb4679", 90),
            ("Bg (Adv)", "#f89441", 90),
            ("Bg (Eli)", "#f0f921", 90),
        ]

        self._init_styles()

    def close(self) -> None:
        """Close the xlsxwriter workbook file handle if open."""
        if getattr(self, "wb", None):
            try:
                self.wb.close()
            except Exception:
                pass
            finally:
                self.wb = None

    def __enter__(self) -> "TrainingLogProcessor":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def _init_styles(self) -> None:
        """
        Initialize cell formatting styles, fonts, borders, and color fills for workbook generation.

        :return: None.
        """
        self.style_percent = self.wb.add_format(
            {"num_format": "0%", "border": 1, "align": "center"}
        )
        self.style_header_main = self.wb.add_format(
            {
                "bold": True,
                "align": "center",
                "valign": "vcenter",
                "bg_color": "#D7E4BC",
                "border": 1,
            }
        )
        self.style_header_sub = self.wb.add_format(
            {
                "bold": True,
                "align": "center",
                "bg_color": "#DAEEF3",
                "border": 1,
                "font_size": 9,
            }
        )
        self.style_center_across = self.wb.add_format(
            {
                "bold": True,
                "align": "center",
                "valign": "vcenter",
                "bg_color": "#D7E4BC",
                "border": 1,
            }
        )
        self.style_center_across.set_center_across()
        self.style_def_header = self.wb.add_format(
            {"bold": True, "font_size": 12, "bottom": 2}
        )
        self.style_def_text = self.wb.add_format(
            {"text_wrap": True, "align": "left", "valign": "top"}
        )
        self.style_date = self.wb.add_format(
            {"num_format": "yyyy-mm-dd", "border": 1, "align": "left"}
        )

        self.num_styles = {}
        for m in self.metrics:
            self.num_styles[m.name] = self.wb.add_format(
                {"num_format": m.fmt_str, "border": 1, "align": "center"}
            )

        self.level_styles = {
            "Untrained": self.wb.add_format({"align": "left"}),
            "Beginner": self.wb.add_format(
                {"bg_color": "#0d0887", "font_color": "#FFFFFF", "align": "left"}
            ),
            "Novice": self.wb.add_format(
                {"bg_color": "#7e03a8", "font_color": "#FFFFFF", "align": "left"}
            ),
            "Intermediate": self.wb.add_format(
                {"bg_color": "#cb4679", "font_color": "#FFFFFF", "align": "left"}
            ),
            "Advanced": self.wb.add_format({"bg_color": "#f89441", "align": "left"}),
            "Elite": self.wb.add_format({"bg_color": "#f0f921", "align": "left"}),
        }

    def validate_data(self) -> None:
        """
        Verify that rep and mass list lengths match across all logged workout sets.

        :raises ValueError: If a mismatch between reps and masses is encountered.
        :return: None.
        """
        for date_str, exercises in self.user_data.items():
            for ex_id, log in exercises.items():
                if not isinstance(log, Log):  # skip Day and any future metadata
                    continue
                if len(log.reps) != len(log.mass):
                    ex_name = next(
                        (e.display_name for e in self.exercises if e.id == ex_id), ex_id
                    )
                    raise ValueError(
                        f"Data Error on {date_str} ({ex_name}):\n"
                        f"Found {len(log.reps)} reps but {len(log.mass)} masses.\n"
                        f"Each set must have both a rep count and a mass value."
                    )

    # ------------------------------------------------------------------
    @staticmethod
    def _get_session_day(day_data: Dict[str, Any]) -> Optional[Any]:
        """
        Extract raw day value from a session dictionary if present.

        :param day_data: Session log dictionary.
        :return: Integer or string day marker, or None if absent.
        """
        val = day_data.get("day")
        return val if isinstance(val, (int, str)) else None

    def write_headers(self) -> None:
        """
        Write worksheet column headers, exercise section titles, and freeze panes for Data_Log.

        :return: None.
        """
        self.ws_data.write(0, 0, "Date", self.style_header_main)
        self.ws_data.write(1, 0, "", self.style_header_main)
        self.ws_data.set_column(0, 0, 12)

        self.ws_data.write(0, 1, "Daily Summary", self.style_center_across)
        self.ws_data.write_blank(0, 2, "", self.style_center_across)
        self.ws_data.write_blank(0, 3, "", self.style_center_across)

        self.ws_data.write(1, 1, "Volume", self.style_header_sub)
        self.ws_data.write(1, 2, "Reps", self.style_header_sub)
        self.ws_data.write(1, 3, "Intensity", self.style_header_sub)

        self.ws_data.set_column(1, 1, 10)
        self.ws_data.set_column(2, 2, 8)
        self.ws_data.set_column(3, 3, 9)

        current_col = 4
        for ex in self.exercises:
            self.col_map[ex.id] = {}
            self.ws_data.write(
                0, current_col, ex.display_name, self.style_center_across
            )
            for i in range(1, len(self.metrics)):
                self.ws_data.write_blank(
                    0, current_col + i, "", self.style_center_across
                )

            for m in self.metrics:
                self.ws_data.write(1, current_col, m.name, self.style_header_sub)
                self.ws_data.set_column(
                    current_col, current_col, 10 if not m.is_helper else 2
                )
                self.col_map[ex.id][m.name] = current_col
                current_col += 1

        self.ws_data.freeze_panes(2, 1)
        self.row_cursor = 2

    def write_definitions(self) -> None:
        """
        Populate the Definitions worksheet with descriptions of all calculated metrics.

        :return: None.
        """
        self.ws_definitions.set_column(0, 0, 25)
        self.ws_definitions.set_column(1, 1, 80)

        self.ws_definitions.write(0, 0, "Metric", self.style_def_header)
        self.ws_definitions.write(0, 1, "Description", self.style_def_header)

        definitions = [
            (
                "Est 1RM",
                "Estimated 1 Rep Max using Brzycki formula: Mass * (36 / (37 - Reps)). Represents the theoretical maximum mass you could lift for one rep based on the set performed. For body mass exercises (0 mass), this calculates 'Max Reps' instead.",
            ),
            (
                "Daily Volume",
                "Total tonnage lifted during the workout. Calculated as the sum of (Reps * Mass) for every set performed that day.",
            ),
            (
                "Daily Reps",
                "Total number of repetitions performed across all exercises during the workout.",
            ),
            (
                "Daily Intensity",
                "Daily Average Relative Intensity. This measures the average 'effort' of your sets relative to your daily capacity. For mass-based exercises, it is (Set Mass / Daily Est 1RM). For body mass exercises, it is (Set Reps / Daily Max Reps). A value of 100% means every set was a max effort set. 70-85% is typical for hypertrophy training.",
            ),
            (
                "Weekly Consistency",
                "Number of training sessions recorded in a given calendar week.",
            ),
            (
                "Total Volume Distribution",
                "A breakdown of which exercises account for the most total volume (tonnage) lifted over the entire logged period.",
            ),
            (
                "Avg Mass",
                "The average mass used across all sets for a specific exercise in a session.",
            ),
            (
                "Avg Reps",
                "The average number of reps performed per set for a specific exercise in a session.",
            ),
        ]

        for i, (metric, desc) in enumerate(definitions, start=1):
            self.ws_definitions.write(i, 0, metric, self.style_def_text)
            self.ws_definitions.write(i, 1, desc, self.style_def_text)

    def process_data(self, data: Dict[str, Dict[str, Log]]) -> None:
        """
        Process chronological workout logs and populate rows in the Data_Log worksheet.

        :param data: Dictionary mapping date strings to exercise log entries.
        :return: None.
        """
        if not data:
            return

        import re as _re
        date_pattern = _re.compile(r"^\d{4}-\d{2}-\d{2}$")
        valid_dates = [k for k in data.keys() if date_pattern.match(str(k))]
        if not valid_dates:
            return

        sorted_dates = sorted(valid_dates)

        significant_dates = set(self.bodymass_log.keys())
        if sorted_dates:
            significant_dates.add(sorted_dates[0])
            significant_dates.add(sorted_dates[-1])

        # Fill missing calendar dates to ensure color background transitions are vertical
        min_date_dt = datetime.strptime(sorted_dates[0], "%Y-%m-%d")
        max_date_dt = datetime.strptime(sorted_dates[-1], "%Y-%m-%d")

        all_dates = []
        curr = min_date_dt
        while curr <= max_date_dt:
            all_dates.append(curr.strftime("%Y-%m-%d"))
            curr += timedelta(days=1)

        LEVEL_MAP = {
            -1: "Bg (Unt)",
            0: "Bg (Beg)",
            1: "Bg (Nov)",
            2: "Bg (Int)",
            3: "Bg (Adv)",
            4: "Bg (Eli)",
        }
        sex = self.user_profile.get("sex", "male")

        # Pre-compute each exercise's final achieved milestone level across ALL dates.
        # This allows the background to retroactively fill the whole chart with the
        # highest level ever achieved, rather than only showing it from the date achieved.
        is_weighted_ex = {
            ex.id: any(
                day_data.get(ex.id) and day_data[ex.id].mass and max(day_data[ex.id].mass) > 0
                for day_data in self.all_time_user_data.values()
            )
            for ex in self.exercises
        }

        final_level = {ex.id: -1 for ex in self.exercises}
        for ex in self.exercises:
            weighted_mode = is_weighted_ex[ex.id]
            for date_str_pre, day_data_pre in self.all_time_user_data.items():
                if ex.id not in day_data_pre:
                    continue
                log_pre = day_data_pre[ex.id]
                if not (log_pre.reps and log_pre.mass and sum(log_pre.reps) > 0):
                    continue
                is_bw_pre = max(log_pre.mass) == 0
                if weighted_mode and is_bw_pre:
                    continue
                cap_pre = max(log_pre.reps) if is_bw_pre else calc_brzycki(log_pre)
                _, lv = self._resolve_strength_tier(
                    ex.id,
                    date_str_pre,
                    cap_pre,
                    sex,
                    weighted=weighted_mode,
                    bodymass_log=self.all_time_bodymass_log,
                )
                if lv > final_level[ex.id]:
                    final_level[ex.id] = lv

        for date_str in all_dates:
            self.ws_data.write(self.row_cursor, 0, date_str, self.style_date)

            day_data = data.get(date_str, {})
            is_workout_day = bool(day_data)

            if is_workout_day:
                dt = datetime.strptime(date_str, "%Y-%m-%d")
                year, week_num, _ = dt.isocalendar()
                week_key = f"{year}-W{week_num:02d}"
                self.weekly_sessions[week_key] = (
                    self.weekly_sessions.get(week_key, 0) + 1
                )

                daily_vol = 0
                daily_reps = 0
                intensity_ratios = []

                for ex_id, log in day_data.items():
                    if not isinstance(log, Log):  # skip Day metadata
                        continue
                    if not (log.reps and log.mass):
                        continue

                    vol = sum(r * m for r, m in zip(log.reps, log.mass))
                    daily_vol += vol
                    daily_reps += sum(log.reps)

                    if ex_id in self.exercise_volumes:
                        self.exercise_volumes[ex_id] += vol

                    capacity = 0
                    is_bodyweight = False
                    if max(log.mass) == 0:
                        is_bodyweight = True
                        capacity = max(log.reps)
                    else:
                        capacity = calc_brzycki(log)

                    if capacity > 0:
                        for r, m in zip(log.reps, log.mass):
                            ratio = r / capacity if is_bodyweight else m / capacity
                            intensity_ratios.append(ratio)

                daily_intensity = (
                    statistics.mean(intensity_ratios) if intensity_ratios else 0
                )
                self.ws_data.write(
                    self.row_cursor, 1, daily_vol, self.num_styles["Volume"]
                )
                self.ws_data.write(
                    self.row_cursor, 2, daily_reps, self.num_styles["Avg Mass"]
                )
                self.ws_data.write(
                    self.row_cursor,
                    3,
                    daily_intensity,
                    self.style_percent,
                )

            for ex in self.exercises:
                has_data = (
                    is_workout_day
                    and ex.id in day_data
                    and sum(day_data[ex.id].reps) > 0
                )
                raw_input = day_data.get(ex.id) if has_data else None

                # Use the pre-computed final level for the background so it fills the whole chart
                active_bg_level = LEVEL_MAP[final_level[ex.id]]

                for m in self.metrics:
                    col_idx = self.col_map[ex.id][m.name]
                    val = None

                    if m.name.startswith("Bg ("):
                        # Plot an absurdly high number so it shoots past any visible Y-axis constraint
                        # creating a near-perfect vertical boundary line and endless height filling
                        val = 1000000 if m.name == active_bg_level else 0
                    elif m.name.startswith("Std ("):
                        if date_str in significant_dates:
                            level_str = m.name[5:8]
                            map_std = {
                                "Beg": "Beginner",
                                "Nov": "Novice",
                                "Int": "Intermediate",
                                "Adv": "Advanced",
                                "Eli": "Elite",
                            }
                            weighted_mode = is_weighted_ex[ex.id]
                            eli_val = get_exercise_standard(
                                ex.id,
                                date_str,
                                self.bodymass_log,
                                "Elite",
                                sex=sex,
                                weighted=weighted_mode,
                            )
                            if eli_val == 0:
                                val = None
                            else:
                                val = get_exercise_standard(
                                    ex.id,
                                    date_str,
                                    self.bodymass_log,
                                    map_std.get(level_str),
                                    sex=sex,
                                    weighted=weighted_mode,
                                )
                                if val <= 0 and level_str != "Beg":
                                    val = None
                    elif has_data:
                        val = m.func(raw_input)

                    if val is not None:
                        self.ws_data.write(
                            self.row_cursor, col_idx, val, self.num_styles[m.name]
                        )
            self.row_cursor += 1

    def write_calculations(self) -> None:
        """
        Populate the Calculations worksheet with volume rankings, weekly totals, and measurements.

        :return: None.
        """
        self.ws_calculations.write(0, 0, "Exercise", self.style_header_sub)
        self.ws_calculations.write(0, 1, "Total Volume", self.style_header_sub)

        row = 1
        sorted_vols = sorted(
            self.exercise_volumes.items(), key=lambda x: x[1], reverse=True
        )
        self.calc_vol_rows = len(sorted_vols)

        for ex_id, vol in sorted_vols:
            display = ex_id
            for ex in self.exercises:
                if ex.id == ex_id:
                    display = ex.display_name
                    break
            self.ws_calculations.write(row, 0, display)
            self.ws_calculations.write(row, 1, vol)
            row += 1

        self.ws_calculations.write(0, 3, "Week", self.style_header_sub)
        self.ws_calculations.write(0, 4, "Sessions", self.style_header_sub)

        row = 1
        sorted_weeks = sorted(self.weekly_sessions.items())
        self.calc_week_rows = len(sorted_weeks)

        for week, count in sorted_weeks:
            self.ws_calculations.write(row, 3, week)
            self.ws_calculations.write(row, 4, count)
            row += 1

        self.ws_calculations.write(0, 6, "Date", self.style_header_sub)
        self.ws_calculations.write(0, 7, "Mass (kg)", self.style_header_sub)

        measurement_keys = set()
        for data in self.bodymass_log.values():
            if isinstance(data, dict):
                measurement_keys.update(
                    [k for k in data.keys() if k.lower() not in ("mass", "weight")]
                )

        m_keys = sorted(list(measurement_keys))
        for i, k in enumerate(m_keys):
            self.ws_calculations.write(
                0, 8 + i, f"{k.capitalize()} (cm)", self.style_header_sub
            )

        row = 1
        sorted_dates = sorted(self.bodymass_log.keys())
        self.bw_rows = len(sorted_dates)
        self.measurement_cols = len(m_keys)

        for d_str in sorted_dates:
            data = self.bodymass_log[d_str]
            mass = (
                data
                if isinstance(data, (int, float))
                else data.get("mass", data.get("weight", None))
            )

            self.ws_calculations.write(row, 6, d_str)
            if mass is not None:
                self.ws_calculations.write(row, 7, mass)

            if isinstance(data, dict):
                for i, k in enumerate(m_keys):
                    val = data.get(k)
                    if val is not None:
                        self.ws_calculations.write(row, 8 + i, val)
            row += 1

        # Training Day log — cols P, Q (indices 15, 16)
        td_col_date = 15
        td_col_day = 16
        self.ws_calculations.write(0, td_col_date, "Date", self.style_header_sub)
        self.ws_calculations.write(0, td_col_day, "Training Day", self.style_header_sub)
        self.ws_calculations.set_column(td_col_date, td_col_date, 12)
        self.ws_calculations.set_column(td_col_day, td_col_day, 13)

        td_row = 1
        self.td_rows = 0  # integer-day sessions (for chart)
        self.pr_rows_range = []  # (row_idx,) for PR sessions

        for d_str in sorted(self.user_data.keys()):
            session_day = self._get_session_day(self.user_data[d_str])
            if session_day is None:
                continue
            self.ws_calculations.write(td_row, td_col_date, d_str)
            self.ws_calculations.write(td_row, td_col_day, session_day)
            if isinstance(session_day, int):
                self.td_rows += 1
            td_row += 1
        self.td_total_rows = td_row - 1  # total rows written in training-day table

    def _resolve_strength_tier(
        self,
        ex_id: str,
        date_str: str,
        score: float,
        sex: Optional[str],
        weighted: bool,
        bodymass_log: Optional[Dict[str, Any]] = None,
    ) -> Tuple[str, int]:
        """Resolve highest achieved tier label and 0-based index (or ('Untrained', -1))."""
        bm_log = bodymass_log if bodymass_log is not None else self.bodymass_log
        eli_val = get_exercise_standard(
            ex_id, date_str, bm_log, "Elite", sex=sex, weighted=weighted
        )
        if eli_val == 0:
            return "Untrained", -1

        for idx, (lvl_name, _, _) in reversed(list(enumerate(self.levels))):
            std_val = get_exercise_standard(
                ex_id, date_str, bm_log, lvl_name, sex=sex, weighted=weighted
            )
            if (std_val > 0 or idx == 0) and score >= std_val:
                return lvl_name, idx
        return "Untrained", -1

    def write_personal_records(self) -> None:
        """
        Write Training PRs and PR-session bests side-by-side into Personal_Records worksheet.

        :return: None.
        """
        from core.standards import get_exercise_standard

        def _find_pr(exercises: List[Exercise], filter_fn: Callable[[Optional[Any]], bool]) -> Dict[str, Tuple[float, str]]:
            """Return {ex_id: (max_mass, date)} filtered by filter_fn(session_day)."""
            result = {}
            for ex in exercises:
                max_mass = 0
                pr_date = None
                for date_str, day_data in self.all_time_user_data.items():
                    if ex.id not in day_data:
                        continue
                    session_day = self._get_session_day(day_data)
                    if not filter_fn(session_day):
                        continue
                    log = day_data[ex.id]
                    if not isinstance(log, Log) or not log.mass:
                        continue
                    current_max = max(log.mass)
                    if current_max > max_mass:
                        max_mass = current_max
                        pr_date = date_str
                if pr_date:
                    result[ex.id] = (max_mass, pr_date)
            return result

        # Training PRs: Day(int) sessions OR sessions with no day metadata (legacy)
        training_prs = _find_pr(
            self.exercises, lambda d: d is None or isinstance(d, int)
        )
        # PR-session bests: only sessions where day value is the string "PR"
        pr_session_bests = _find_pr(
            self.exercises, lambda d: isinstance(d, str) and d.upper() == "PR"
        )

        def _write_table(ws: Any, col_offset: int, title: str, prs_dict: Dict[str, Tuple[float, str]]) -> None:
            ws.set_column(col_offset, col_offset, 25)
            ws.set_column(col_offset + 1, col_offset + 1, 14)
            ws.set_column(col_offset + 2, col_offset + 2, 14)
            ws.set_column(col_offset + 3, col_offset + 3, 16)
            ws.write(0, col_offset, title, self.style_header_main)
            ws.write(0, col_offset + 1, "PR Mass (kg)", self.style_header_main)
            ws.write(0, col_offset + 2, "Date Achieved", self.style_header_main)
            ws.write(0, col_offset + 3, "Strength Level", self.style_header_main)
            row = 1
            for ex in self.exercises:
                if ex.id not in prs_dict:
                    continue
                max_mass, pr_date = prs_dict[ex.id]
                reached_level, _ = self._resolve_strength_tier(
                    ex.id,
                    pr_date,
                    max_mass,
                    self.user_profile.get("sex"),
                    weighted=max_mass > 0,
                    bodymass_log=self.all_time_bodymass_log,
                )
                ws.write(row, col_offset, ex.display_name)
                ws.write(row, col_offset + 1, max_mass)
                ws.write(row, col_offset + 2, pr_date)
                style = self.level_styles.get(reached_level, self.style_def_text)
                ws.write(row, col_offset + 3, reached_level, style)
                row += 1

        _write_table(self.ws_personal_records, 0, "Training PRs", training_prs)
        _write_table(self.ws_personal_records, 5, "PR Session Bests", pr_session_bests)

    def _create_summary_chart(
        self, metric_key: str, chart_title: str, y_axis_label: str, cell_position: str
    ) -> None:
        """
        Build and insert a multi-exercise summary line chart into Progress_Charts.

        :param metric_key: Metric identifier matching column mappings (e.g. 'Est 1RM').
        :param chart_title: Title string displayed on chart header.
        :param y_axis_label: Label displayed on the Y-axis.
        :param cell_position: Top-left cell coordinate string for placement (e.g. 'B2').
        :return: None.
        """
        width = CHART_CONFIG["summary"]["width"]
        height = CHART_CONFIG["summary"]["height"]

        chart = self.wb.add_chart({"type": "line"})
        chart.set_title({"name": chart_title})
        chart.set_size({"width": width, "height": height})
        chart.set_x_axis({"date_axis": True})
        chart.set_y_axis({"name": y_axis_label, "major_gridlines": {"visible": True}})
        chart.show_blanks_as("span")

        for ex in self.exercises:
            if metric_key in self.col_map[ex.id]:
                col_idx = self.col_map[ex.id][metric_key]
                chart.add_series(
                    {
                        "name": ex.display_name,
                        "categories": ["Data_Log", 2, 0, self.row_cursor - 1, 0],
                        "values": [
                            "Data_Log",
                            2,
                            col_idx,
                            self.row_cursor - 1,
                            col_idx,
                        ],
                        "marker": {"type": "none"},
                        "line": {"width": 2},
                    }
                )

        self.ws_charts.insert_chart(cell_position, chart)

    def _create_body_comp_chart(self, cell_position: str) -> int:
        """
        Build and insert body composition trend chart with primary and secondary axes.

        :param cell_position: Top-left cell coordinate string for chart placement.
        :return: Total row height consumed by the inserted chart.
        """
        if self.bw_rows == 0:
            return 0

        chart = self.wb.add_chart({"type": "line"})
        chart.set_title({"name": "Body Composition Progression"})
        chart.set_size(
            {
                "width": CHART_CONFIG["summary"]["width"],
                "height": CHART_CONFIG["summary"]["height"],
            }
        )
        chart.set_x_axis({"name": "Date", "date_axis": True})
        chart.set_y_axis({"name": "Mass (kg)", "major_gridlines": {"visible": True}})

        chart.add_series(
            {
                "name": "Body Mass",
                "categories": ["Calculations", 1, 6, self.bw_rows, 6],
                "values": ["Calculations", 1, 7, self.bw_rows, 7],
                "line": {"color": "#000000", "width": 2.5},
                "marker": {"type": "none"},
            }
        )

        if self.measurement_cols > 0:
            chart.set_y2_axis({"name": "Measurements (cm)"})
            colors = ["#FF5733", "#33FF57", "#3357FF", "#F333FF"]
            for i in range(self.measurement_cols):
                chart.add_series(
                    {
                        "name": ["Calculations", 0, 8 + i],
                        "categories": ["Calculations", 1, 6, self.bw_rows, 6],
                        "values": ["Calculations", 1, 8 + i, self.bw_rows, 8 + i],
                        "y2_axis": True,
                        "line": {
                            "color": colors[i % len(colors)],
                            "width": 2,
                            "dash_type": "dash",
                        },
                        "marker": {"type": "none"},
                    }
                )

        chart.show_blanks_as("span")
        self.ws_charts.insert_chart(cell_position, chart)
        return self._pixels_to_rows(CHART_CONFIG["summary"]["height"]) + 2

    def _pixels_to_rows(self, pixels: int) -> int:
        """
        Convert pixel dimension to approximate Excel row count.

        :param pixels: Pixel height.
        :return: Number of Excel rows.
        """
        return int(pixels / 20) + 1

    def _pixels_to_cols(self, pixels: int) -> int:
        """
        Convert pixel dimension to approximate Excel column count.

        :param pixels: Pixel width.
        :return: Number of Excel columns.
        """
        return int(round(pixels / 64))

    def generate_charts(self) -> None:
        """
        Generate and insert all progress charts, breakdowns, and progression curves into Progress_Charts.

        :return: None.
        """
        w_summary = CHART_CONFIG["summary"]["width"]
        h_summary = CHART_CONFIG["summary"]["height"]
        w_pie = CHART_CONFIG["pie"]["width"]
        h_pie = CHART_CONFIG["pie"]["height"]
        w_col = CHART_CONFIG["column"]["width"]
        h_col = CHART_CONFIG["column"]["height"]
        w_indiv = CHART_CONFIG["individual"]["width"]
        h_indiv = CHART_CONFIG["individual"]["height"]

        left_col_idx = 1
        left_col_letter = xlsxwriter.utility.xl_col_to_name(left_col_idx)
        cursor_left = 1

        right_col_idx = left_col_idx + self._pixels_to_cols(w_summary) + 0
        right_col_letter = xlsxwriter.utility.xl_col_to_name(right_col_idx)
        cursor_right = 1

        cursor_left += self._create_body_comp_chart(
            f"{left_col_letter}{cursor_left + 1}"
        )

        self._create_summary_chart(
            "Est 1RM",
            "Total Strength Overview (Est. 1RM)",
            "1RM (kg)",
            f"{left_col_letter}{cursor_left + 1}",
        )
        cursor_left += self._pixels_to_rows(h_summary) + 2

        self._create_summary_chart(
            "Avg Mass",
            "Average Mass Overview",
            "Mass (kg)",
            f"{left_col_letter}{cursor_left + 1}",
        )
        cursor_left += self._pixels_to_rows(h_summary) + 2

        self._create_summary_chart(
            "Avg Reps",
            "Average Reps Overview",
            "Reps",
            f"{left_col_letter}{cursor_left + 1}",
        )
        cursor_left += self._pixels_to_rows(h_summary) + 2

        pie_chart = self.wb.add_chart({"type": "pie"})
        pie_chart.set_title({"name": "Total Volume Distribution"})
        pie_chart.set_size({"width": w_pie, "height": h_pie})
        if self.calc_vol_rows > 0:
            pie_chart.add_series(
                {
                    "name": "Volume",
                    "categories": ["Calculations", 1, 0, self.calc_vol_rows, 0],
                    "values": ["Calculations", 1, 1, self.calc_vol_rows, 1],
                    "data_labels": {"percentage": True},
                }
            )
        self.ws_charts.insert_chart(f"{right_col_letter}{cursor_right + 1}", pie_chart)
        cursor_right += self._pixels_to_rows(h_pie) + 2

        col_chart = self.wb.add_chart({"type": "column"})
        col_chart.set_title({"name": "Weekly Consistency (Sessions)"})
        col_chart.set_size({"width": w_col, "height": h_col})
        col_chart.set_y_axis(
            {"name": "Sessions", "major_gridlines": {"visible": True}, "min": 0}
        )
        col_chart.set_legend({"none": True})
        if self.calc_week_rows > 0:
            col_chart.add_series(
                {
                    "name": "Sessions",
                    "categories": ["Calculations", 1, 3, self.calc_week_rows, 3],
                    "values": ["Calculations", 1, 4, self.calc_week_rows, 4],
                    "fill": {"color": "#9BBB59"},
                }
            )
        self.ws_charts.insert_chart(f"{right_col_letter}{cursor_right + 1}", col_chart)
        cursor_right += self._pixels_to_rows(h_col) + 2

        # Training Day pattern chart placed directly below Weekly Consistency in the right column
        if getattr(self, "td_total_rows", 0) > 0:
            td_chart = self.wb.add_chart(
                {"type": "scatter", "subtype": "straight_with_markers"}
            )
            td_chart.set_title({"name": "Training Day Pattern"})
            td_chart.set_size(
                {
                    "width": CHART_CONFIG["summary"]["width"],
                    "height": CHART_CONFIG["column"]["height"],
                }
            )
            td_chart.set_x_axis({"date_axis": True, "name": "Date"})
            td_chart.set_y_axis(
                {"name": "Day", "major_gridlines": {"visible": True}, "min": 0}
            )
            td_chart.add_series(
                {
                    "name": "Training Day",
                    "categories": ["Calculations", 1, 15, self.td_total_rows, 15],
                    "values": ["Calculations", 1, 16, self.td_total_rows, 16],
                    "marker": {
                        "type": "circle",
                        "size": 6,
                        "fill": {"color": "#1565C0"},
                        "border": {"color": "#1565C0"},
                    },
                    "line": {"color": "#90CAF9", "width": 1.5},
                }
            )
            self.ws_charts.insert_chart(
                f"{right_col_letter}{cursor_right + 1}", td_chart
            )
            cursor_right += self._pixels_to_rows(CHART_CONFIG["column"]["height"]) + 2

        vol_chart = self.wb.add_chart({"type": "line"})
        vol_chart.set_title({"name": "Daily Total Volume"})
        vol_chart.set_size({"width": w_summary, "height": h_summary})
        vol_chart.set_x_axis({"date_axis": True})
        vol_chart.set_y_axis({"name": "Volume", "major_gridlines": {"visible": True}})
        vol_chart.show_blanks_as("span")
        vol_chart.add_series(
            {
                "name": "Daily Volume",
                "categories": ["Data_Log", 2, 0, self.row_cursor - 1, 0],
                "values": ["Data_Log", 2, 1, self.row_cursor - 1, 1],
                "line": {"color": "#4F81BD", "width": 2.25},
                "marker": {"type": "none"},
            }
        )
        self.ws_charts.insert_chart(f"{right_col_letter}{cursor_right + 1}", vol_chart)
        cursor_right += self._pixels_to_rows(h_summary) + 2

        int_chart = self.wb.add_chart({"type": "line"})
        int_chart.set_title({"name": "Daily Relative Intensity (Avg Effort)"})
        int_chart.set_size({"width": w_summary, "height": h_summary})
        int_chart.set_x_axis({"date_axis": True})
        int_chart.set_y_axis(
            {
                "name": "Intensity (%)",
                "major_gridlines": {"visible": True},
                "min": 0,
                "max": 1.0,
            }
        )
        int_chart.show_blanks_as("span")
        int_chart.add_series(
            {
                "name": "Daily Intensity",
                "categories": ["Data_Log", 2, 0, self.row_cursor - 1, 0],
                "values": ["Data_Log", 2, 3, self.row_cursor - 1, 3],
                "line": {"color": "#C0504D", "width": 2.25},
                "marker": {"type": "none"},
            }
        )
        self.ws_charts.insert_chart(f"{right_col_letter}{cursor_right + 1}", int_chart)
        cursor_right += self._pixels_to_rows(h_summary) + 2

        chart_pos_y = max(cursor_left, cursor_right) + 5

        for ex in self.exercises:
            is_bodyweight = True
            for d_data in self.user_data.values():
                if ex.id in d_data:
                    log_entry = d_data[ex.id]
                    if log_entry.mass and max(log_entry.mass) > 0:
                        is_bodyweight = False
                        break

            # We must calculate Y-axis max early so we can strictly bind the primary axis.
            all_mass_vals = []
            col_mass = self.col_map[ex.id]["Avg Mass"]
            col_1rm = self.col_map[ex.id]["Est 1RM"]

            for d_data in self.user_data.values():
                if ex.id in d_data:
                    log = d_data[ex.id]
                    if log.mass and sum(log.mass) > 0:
                        m_mean = statistics.mean(log.mass)
                        m_stdev = statistics.stdev(log.mass) if len(log.mass) > 1 else 0
                        # Include both Avg Mass (with error) and Est 1RM in bounds calculation
                        all_mass_vals.append(m_mean - m_stdev)
                        all_mass_vals.append(m_mean + m_stdev)

                        # Use calc_brzycki logic to ensure we account for the PR line in zoom
                        m_1rm = calc_brzycki(log)
                        if m_1rm > 0:
                            all_mass_vals.append(m_1rm)

            if all_mass_vals:
                min_mass = min(all_mass_vals)
                max_mass = max(all_mass_vals)
                y_min = max(0, int(min_mass * 0.9))
                y_max = int(max_mass * 1.15)
                # Also ensure the next target standard tier is visible in the chart
                # Find the last bodymass date to get current standard values
                sex = self.user_profile.get("sex", "male")
                last_date = sorted(self.user_data.keys())[-1] if self.user_data else None
                std_levels_ordered = [
                    "Beginner",
                    "Novice",
                    "Intermediate",
                    "Advanced",
                    "Elite",
                ]
                if last_date:
                    for lvl_name in std_levels_ordered:
                        std_val = get_exercise_standard(
                            ex.id,
                            last_date,
                            self.bodymass_log,
                            lvl_name,
                            sex=sex,
                            weighted=not is_bodyweight,
                        )
                        if std_val and std_val > max_mass:
                            # Show the first tier above max performance with 10% margin
                            y_max = max(y_max, int(std_val * 1.10))
                            break
                if y_max <= y_min:
                    y_max = y_min + 10
            else:
                y_min = 0
                y_max = 10

            series_2_name = "Max Reps" if is_bodyweight else "Est 1RM"
            y_axis_name = "Max Reps" if is_bodyweight else "Mass (kg)"

            show_milestones = self.user_profile.get("show_milestones", True)

            # 1. CREATE LINE CHART (Always has performance data)
            mass_chart = self.wb.add_chart({"type": "line"})
            mass_chart.set_x_axis({"date_axis": True, "num_font": {"rotation": -45}})
            mass_chart.show_blanks_as(
                "span"
            )  # Connect sparse standard lines across blank dates

            col_mass = self.col_map[ex.id]["Avg Mass"]
            col_1rm = self.col_map[ex.id]["Est 1RM"]
            col_mass_err = self.col_map[ex.id]["Stdev Mass"]

            start_cell = xlsxwriter.utility.xl_rowcol_to_cell(
                2, col_mass_err, row_abs=True, col_abs=True
            )
            end_cell = xlsxwriter.utility.xl_rowcol_to_cell(
                self.row_cursor - 1, col_mass_err, row_abs=True, col_abs=True
            )
            mass_err_ref = f"='Data_Log'!{start_cell}:{end_cell}"

            mass_chart.add_series(
                {
                    "name": f"{ex.display_name} Avg Mass",
                    "categories": ["Data_Log", 2, 0, self.row_cursor - 1, 0],
                    "values": ["Data_Log", 2, col_mass, self.row_cursor - 1, col_mass],
                    "line": {"color": "#203764", "width": 2.25},
                    "marker": {
                        "type": "circle",
                        "size": 5,
                        "fill": {"color": "#203764"},
                        "border": {"color": "#203764"},
                    },
                    "y_error_bars": {
                        "type": "custom",
                        "plus_values": mass_err_ref,
                        "minus_values": mass_err_ref,
                        "direction": "both",
                        "end_style": "end",
                        "line": {"color": "#B4C6E7", "width": 1.5},
                    },
                }
            )

            if self.user_profile.get("show_pr", True):
                mass_chart.add_series(
                    {
                        "name": series_2_name,
                        "categories": ["Data_Log", 2, 0, self.row_cursor - 1, 0],
                        "values": [
                            "Data_Log",
                            2,
                            col_1rm,
                            self.row_cursor - 1,
                            col_1rm,
                        ],
                        "line": {"color": "#C0504D", "width": 1.5, "dash_type": "dash"},
                        "marker": {"type": "none"},
                    }
                )

            if self.user_profile.get("show_standards", True):
                for m_key, m_label, m_color in self.levels:
                    std_key = f"Std ({m_label})"
                    if std_key in self.col_map[ex.id]:
                        col_std = self.col_map[ex.id][std_key]
                        mass_chart.add_series(
                            {
                                "name": m_label,
                                "categories": [
                                    "Data_Log",
                                    2,
                                    0,
                                    self.row_cursor - 1,
                                    0,
                                ],
                                "values": [
                                    "Data_Log",
                                    2,
                                    col_std,
                                    self.row_cursor - 1,
                                    col_std,
                                ],
                                "line": {"color": m_color, "width": 1.25},
                                "marker": {"type": "none"},
                            }
                        )

            # 2. OPTIONALLY CREATE AREA BACKGROUND CHART AND COMBINE
            if show_milestones:
                bg_chart = self.wb.add_chart({"type": "area", "subtype": "stacked"})
                bg_chart.set_x_axis({"date_axis": True, "num_font": {"rotation": -45}})
                bg_chart.show_blanks_as("span")
                for bg_key, bg_color, trans in self.bg_levels:
                    if bg_key in self.col_map[ex.id]:
                        col_bg = self.col_map[ex.id][bg_key]
                        bg_chart.add_series(
                            {
                                "name": bg_key,
                                "categories": [
                                    "Data_Log",
                                    2,
                                    0,
                                    self.row_cursor - 1,
                                    0,
                                ],
                                "values": [
                                    "Data_Log",
                                    2,
                                    col_bg,
                                    self.row_cursor - 1,
                                    col_bg,
                                ],
                                "fill": {"color": bg_color, "transparency": trans},
                                "line": {"none": True},
                            }
                        )
                bg_chart.combine(mass_chart)
                primary_chart = bg_chart
                primary_chart.set_legend({"position": "bottom", "delete_series": [0, 1, 2, 3, 4, 5]})
            else:
                primary_chart = mass_chart
                primary_chart.set_legend({"position": "bottom"})

            primary_chart.set_y_axis(
                {
                    "name": y_axis_name,
                    "major_gridlines": {"visible": True},
                    "min": y_min,
                    "max": y_max,
                }
            )
            primary_chart.set_title(
                {"name": f"{ex.display_name} - Progress ({y_axis_name})"}
            )
            primary_chart.set_size({"width": w_indiv, "height": h_indiv})

            self.ws_charts.insert_chart(f"{left_col_letter}{chart_pos_y}", primary_chart)

            col_reps = self.col_map[ex.id]["Avg Reps"]
            col_reps_err = self.col_map[ex.id]["Stdev Reps"]
            reps_col_idx = 1 + self._pixels_to_cols(w_indiv) + 1
            reps_col_letter = xlsxwriter.utility.xl_col_to_name(reps_col_idx)

            start_cell_reps = xlsxwriter.utility.xl_rowcol_to_cell(
                2, col_reps_err, row_abs=True, col_abs=True
            )
            end_cell_reps = xlsxwriter.utility.xl_rowcol_to_cell(
                self.row_cursor - 1, col_reps_err, row_abs=True, col_abs=True
            )
            reps_err_ref = f"='Data_Log'!{start_cell_reps}:{end_cell_reps}"

            reps_chart = self.wb.add_chart({"type": "line"})
            reps_chart.set_x_axis({"date_axis": True, "num_font": {"rotation": -45}})
            reps_chart.show_blanks_as("span")
            reps_chart.set_legend({"position": "bottom"})

            reps_chart.add_series(
                {
                    "name": "Avg Reps",
                    "categories": ["Data_Log", 2, 0, self.row_cursor - 1, 0],
                    "values": ["Data_Log", 2, col_reps, self.row_cursor - 1, col_reps],
                    "line": {"color": "#8064A2", "width": 2},
                    "marker": {
                        "type": "circle",
                        "size": 5,
                        "fill": {"color": "#8064A2"},
                        "border": {"color": "#8064A2"},
                    },
                    "y_error_bars": {
                        "type": "custom",
                        "plus_values": reps_err_ref,
                        "minus_values": reps_err_ref,
                        "direction": "both",
                        "end_style": "end",
                        "line": {"color": "#CCC0DA", "width": 1.5},
                    },
                }
            )

            reps_chart.set_title({"name": f"{ex.display_name} - Reps Consistency"})
            reps_chart.set_size({"width": w_indiv, "height": h_indiv})

            all_reps_vals = []
            for d_data in self.user_data.values():
                if ex.id in d_data:
                    log = d_data[ex.id]
                    if log.reps and sum(log.reps) > 0:
                        r_mean = statistics.mean(log.reps)
                        r_stdev = statistics.stdev(log.reps) if len(log.reps) > 1 else 0
                        all_reps_vals.append(r_mean - r_stdev)

            if all_reps_vals:
                min_reps = min(all_reps_vals)
                y_min_reps = max(0, int(min_reps * 0.8))
            else:
                y_min_reps = 0

            reps_chart.set_y_axis(
                {
                    "name": "Reps",
                    "major_gridlines": {"visible": True},
                    "min": y_min_reps,
                }
            )
            self.ws_charts.insert_chart(f"{reps_col_letter}{chart_pos_y}", reps_chart)

            chart_pos_y += self._pixels_to_rows(h_indiv) + 2

    def write_user_profile(self) -> None:
        """
        Populate the User_Profile worksheet with athlete demographics and overall gym statistics.

        :return: None.
        """
        self.ws_user_profile.set_column(0, 0, 25)
        self.ws_user_profile.set_column(1, 1, 65)

        self.ws_user_profile.write(0, 0, "Personal Data", self.style_def_header)
        self.ws_user_profile.write(0, 1, "", self.style_def_header)

        latest_mass = self.user_profile.get("mass", 0)
        if (latest_mass == 0 or latest_mass is None) and self.bodymass_log:
            sorted_dates = sorted(self.bodymass_log.keys(), reverse=True)
            for d in sorted_dates:
                entry = self.bodymass_log[d]
                m = (
                    entry
                    if isinstance(entry, (int, float))
                    else entry.get("mass", entry.get("weight"))
                )
                if m is not None:
                    latest_mass = m
                    break

        fields = [
            ("Name", self.user_profile.get("name", "N/A")),
            ("Age", self.user_profile.get("age", "N/A") or "N/A"),
            ("Sex", self.user_profile.get("sex", "N/A")),
            ("Last Known Mass", f"{latest_mass} kg"),
            ("Report Date", datetime.now().strftime("%Y-%m-%d")),
        ]

        for i, (label, value) in enumerate(fields, start=1):
            self.ws_user_profile.write(i, 0, label, self.style_def_text)
            self.ws_user_profile.write(i, 1, value, self.style_def_text)

        # Gym stats
        from core.plan_generator import calculate_gym_stats
        stats = calculate_gym_stats(self.user_data)

        start_row = len(fields) + 3
        self.ws_user_profile.write(start_row, 0, "Gym Statistics", self.style_def_header)
        self.ws_user_profile.write(start_row, 1, "", self.style_def_header)

        gym_fields = [
            ("Total Gym Days", stats["total_days"]),
            ("Gym Days (This Year)", stats["this_year_days"]),
            ("Gym Days (This Month)", stats["this_month_days"]),
            ("Current Split Duration", f"{stats['current_split_weeks']:.1f} Weeks"),
            ("Current Split Start", stats["current_split_start"]),
            ("Current Split Cycle", f"{stats['cycle_length'] or 'N/A'}-Day Split"),
        ]

        for j, (label, value) in enumerate(gym_fields, start=start_row + 1):
            self.ws_user_profile.write(j, 0, label, self.style_def_text)
            self.ws_user_profile.write(j, 1, value, self.style_def_text)

        src_start = start_row + len(gym_fields) + 3
        self.ws_user_profile.write(src_start, 0, "Source Files", self.style_def_header)
        self.ws_user_profile.write(src_start, 1, "", self.style_def_header)

        src_fields: List[Tuple[str, str]] = [
            ("Plot Scope", self.plot_scope or "Standard"),
            ("Active File (Head)", self.source_files[-1] if self.source_files else "N/A"),
        ]
        ancestors = self.source_files[:-1] if len(self.source_files) > 1 else []
        if ancestors:
            for idx, anc in enumerate(ancestors, start=1):
                src_fields.append((f"Linked File {idx}", anc))
        else:
            src_fields.append(("Linked Files", "None"))

        for k, (label, value) in enumerate(src_fields, start=src_start + 1):
            self.ws_user_profile.write(k, 0, label, self.style_def_text)
            self.ws_user_profile.write(k, 1, value, self.style_def_text)

    def save(self) -> None:
        """
        Finalize, close, and commit the generated Excel workbook file to disk.

        :return: None.
        """
        if not getattr(self, "wb", None):
            return
        try:
            self.wb.close()
            print(f"Log generated: {self.output_path}")
        except Exception as e:
            print(f"Error saving: {e}")
        finally:
            self.wb = None
