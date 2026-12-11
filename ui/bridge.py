"""Python backend bridge API for Iron Log PyWebView GUI."""

import glob
import importlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import webview

from core.models import Log
from core.plan_generator import (
    PlannedExercise,
    PlannedSession,
    build_planned_sessions,
    calculate_gym_stats,
    create_initial_sessions_py,
    days_to_generate,
    detect_cycle,
    write_planned_sessions,
)
from core.profile_manager import Profile, ProfileManager
from core.session_loader import (
    LoadedSessionChain,
    get_chain_deload_dates,
    load_session_chain,
)
from core.standards import EXERCISE_STANDARDS, get_tiered_standards
from core.updater import (
    download_and_install_update,
    get_update_details,
)
from core.version import __version__
from core.xlsx_generator import TrainingLogProcessor
from ui import window_manager
from ui.templates import PLANNER_HTML_TEMPLATE


class WebViewBridgeApi:
    """Python backend bridge API matching 100% of CustomTkinter engine features."""

    def __init__(self) -> None:
        """
        Initialize WebViewBridgeApi with active profile manager and default update state.

        :return: None.
        """
        self.manager = ProfileManager()
        self.last_gen_time = ""
        self._cached_user_mass: Optional[float] = None
        self._cached_user_mass_profile: Optional[str] = None
        self._last_sessions_error: Optional[str] = None
        self.update_status = {
            "state": "idle",
            "downloaded": 0,
            "total": 0,
            "percent": 0.0,
            "error": None,
        }

    def _resolve_sessions_file(self, p: Optional[Profile]) -> Tuple[str, str]:
        """
        Resolve absolute path to sessions.py and its containing directory for a Profile.

        :param p: Target profile instance.
        :return: Tuple of (sessions_file_path, sessions_dir_path).
        """
        if not p or not p.sessions_dir:
            return "", ""
        s = str(p.sessions_dir).strip(" '\"")
        if s.lower().endswith(".py") or os.path.isfile(s):
            return s, os.path.dirname(os.path.abspath(s))
        sessions_file = getattr(p, "sessions_file", None) or os.path.join(s, "sessions.py")
        return sessions_file, s

    def _load_session_chain(self, p: Profile) -> Tuple[Optional[LoadedSessionChain], str]:
        """
        Load active profile's sessions.py and recursively resolve LINKED_SESSIONS.

        :param p: Target user profile instance.
        :return: Tuple containing LoadedSessionChain (or None) and head sessions.py path.
        """
        self._last_sessions_error = None
        if "_load_sessions" in self.__dict__:
            sess, file_path = self._load_sessions(p)
            if not sess:
                return None, file_path
            u_data = dict(getattr(sess, "USER_DATA", {}) or {})
            bm_log = dict(getattr(sess, "BODYMASS_LOG", {}) or {})
            ex_reg = list(getattr(sess, "EXERCISE_REGISTRY", []) or [])
            clin = dict(getattr(sess, "CLINICAL_HISTORY", {}) or {})
            return LoadedSessionChain(
                head_file=file_path,
                head_module=sess,
                ordered_files=[file_path] if file_path else [],
                head_user_data=u_data,
                head_bodymass_log=bm_log,
                merged_user_data=u_data,
                merged_bodymass_log=bm_log,
                merged_exercise_registry=ex_reg,
                merged_clinical_history=clin,
                owner=getattr(sess, "SESSIONS_OWNER", "N/A"),
                sex=getattr(sess, "USER_SEX", "male"),
            ), file_path

        sessions_file, _ = self._resolve_sessions_file(p)
        if not sessions_file or not os.path.exists(sessions_file):
            sys.modules.pop("sessions", None)
            self._last_sessions_error = f"sessions.py not found at {sessions_file}"
            return None, sessions_file
        try:
            chain = load_session_chain(sessions_file)
            return chain, chain.head_file
        except SyntaxError as e:
            sys.modules.pop("sessions", None)
            line_info = f" line {e.lineno}" if e.lineno else ""
            self._last_sessions_error = f"SyntaxError in sessions.py{line_info}: {e.msg}"
            return None, sessions_file
        except Exception as e:
            sys.modules.pop("sessions", None)
            tb = e.__traceback__
            line_info = ""
            while tb:
                if os.path.abspath(tb.tb_frame.f_code.co_filename) == os.path.abspath(sessions_file):
                    line_info = f" line {tb.tb_lineno}"
                tb = tb.tb_next
            exc_name = type(e).__name__
            self._last_sessions_error = f"{exc_name} in sessions.py{line_info}: {e}"
            return None, sessions_file

    def _load_sessions(self, p: Profile) -> Tuple[Optional[Any], str]:
        """Backward-compatible wrapper returning head sessions module and path."""
        chain, file_path = self._load_session_chain(p)
        return (chain.head_module if chain else None), file_path

    def open_planner_window(self) -> Dict[str, Any]:
        """
        Spawn or focus the standalone Dynamic Plan Cycler PyWebView window.

        :return: Dictionary containing success indicator.
        """
        planner_win = window_manager.get_planner_window()
        if planner_win:
            try:
                planner_win.show()
                return {"success": True}
            except Exception:
                window_manager.set_planner_window(None)

        new_planner = webview.create_window(
            title="Iron Log - Plan Next Cycle",
            html=PLANNER_HTML_TEMPLATE,
            js_api=self,
            width=1100,
            height=750,
            min_size=(860, 560),
            background_color="#0A0D14",
        )
        window_manager.set_planner_window(new_planner)
        return {"success": True}

    def get_settings(self) -> Dict[str, Any]:
        """
        Retrieve current application and active profile settings.

        :return: Dictionary containing global and profile-specific preferences.
        """
        p = self.manager.get_active_profile()
        return {
            "auto_login": self.manager.remember_last_user,
            "auto_update": self.manager.auto_check_updates,
            "show_pr": getattr(p, "show_pr", True) if p else True,
            "show_standards": getattr(p, "show_standards", True) if p else True,
            "show_milestones": getattr(p, "show_milestones", True) if p else True,
            "plot_linked_history": getattr(p, "plot_linked_history", True) if p else True,
        }

    def toggle_setting(self, setting_name: str) -> Dict[str, Any]:
        """
        Toggle a boolean application or profile setting and persist changes.

        :param setting_name: Setting attribute identifier to toggle.
        :return: Updated settings dictionary.
        """
        p = self.manager.get_active_profile()
        if setting_name == "auto_login":
            self.manager.remember_last_user = not self.manager.remember_last_user
        elif setting_name == "auto_update":
            self.manager.auto_check_updates = not self.manager.auto_check_updates
        elif p and hasattr(p, setting_name):
            setattr(p, setting_name, not getattr(p, setting_name))
        self.manager.save_profiles()
        return self.get_settings()

    def get_profiles(self) -> Dict[str, Any]:
        """
        Retrieve all user profiles and the active profile index.

        :return: Dictionary containing active index and list of profile dictionaries.
        """
        return {
            "active_index": self.manager.active_profile_index,
            "profiles": [p.to_dict() for p in self.manager.profiles],
        }

    def select_profile(self, index: int) -> Dict[str, Any]:
        """
        Switch the active profile by index.

        :param index: Zero-based index of target profile in profile manager list.
        :return: Dictionary containing success indicator.
        """
        self._cached_user_mass = None
        self._cached_user_mass_profile = None
        self.manager.set_active(index)
        return {"success": True}

    def save_profile(self, profile_data: Dict[str, Any], is_edit: bool = False, index: int = 0) -> Dict[str, Any]:
        """
        Create or update a profile from UI modal form data.

        :param profile_data: Profile fields dictionary containing name, sessions_dir, and sex.
        :param is_edit: True to update existing profile at index, False to append new profile.
        :param index: Target profile index if editing.
        :return: Dictionary with success status and optional error message.
        """
        self._cached_user_mass = None
        self._cached_user_mass_profile = None
        name = profile_data.get("name", "").strip()
        s_dir = profile_data.get("sessions_dir", "").strip(" '\"")
        if s_dir.lower().endswith(".py") or os.path.isfile(s_dir):
            s_dir = os.path.dirname(s_dir)
        sex = profile_data.get("sex", "male")

        if not name:
            return {"success": False, "error": "Profile name cannot be empty."}
        if not s_dir:
            return {"success": False, "error": "Data folder path cannot be empty."}

        sessions_file = os.path.join(s_dir, "sessions.py")
        if not os.path.exists(sessions_file):
            try:
                os.makedirs(s_dir, exist_ok=True)
                create_initial_sessions_py(sessions_file, name, sex, [])
            except Exception as e:
                print(f"Could not auto-create sessions.py: {e}")

        parent_gym = os.path.join(os.path.dirname(os.path.abspath(s_dir)), "gym")
        default_output_dir = parent_gym if os.path.isdir(parent_gym) else os.path.join(s_dir, "gym")

        if is_edit and 0 <= index < len(self.manager.profiles):
            existing = self.manager.profiles[index]
            new_p = Profile(
                name=name,
                sessions_dir=s_dir,
                output_dir=existing.output_dir if (existing.output_dir and os.path.isabs(existing.output_dir)) else default_output_dir,
                age=existing.age,
                sex=sex,
                mass=existing.mass,
                show_pr=existing.show_pr,
                show_standards=existing.show_standards,
                show_milestones=existing.show_milestones,
                plot_linked_history=getattr(existing, "plot_linked_history", True),
            )
            self.manager.update_profile(index, new_p)
        else:
            new_p = Profile(
                name=name,
                sessions_dir=s_dir,
                output_dir=default_output_dir,
                sex=sex,
            )
            self.manager.add_profile(new_p)
            self.manager.set_active(len(self.manager.profiles) - 1)
        return {"success": True}

    def delete_profile(self, index: int) -> Dict[str, Any]:
        """
        Delete a profile by index.

        :param index: Zero-based index of profile to delete.
        :return: Dictionary with success status and optional error message.
        """
        self._cached_user_mass = None
        self._cached_user_mass_profile = None
        if 0 <= index < len(self.manager.profiles):
            self.manager.delete_profile(index)
            return {"success": True}
        return {"success": False, "error": "Invalid profile index"}

    def browse_folder(self) -> str:
        """
        Open a native directory chooser dialog to select a workouts folder.

        :return: Selected absolute directory path, or empty string if cancelled.
        """
        win = window_manager.get_main_window()
        if win:
            try:
                res = win.create_file_dialog(webview.FOLDER_DIALOG)
                if res and len(res) > 0:
                    return res[0]
                return ""
            except Exception:
                pass

        try:
            import tkinter as tk
            from tkinter import filedialog
            r = tk.Tk()
            r.withdraw()
            r.attributes("-topmost", True)
            path = filedialog.askdirectory(parent=r)
            r.destroy()
            return path or ""
        except Exception:
            return ""

    def check_updates(self) -> Dict[str, Any]:
        """
        Check GitHub Releases for an available application update.

        :return: Dictionary containing update status, version tags, URL, and release notes.
        """
        info = get_update_details(__version__)
        return {
            "has_update": info["has_update"],
            "version": info["latest_version"],
            "url": info["download_url"],
            "current": __version__,
            "notes": info["release_notes"],
            "size": info["asset_size"],
        }

    def start_update(self, download_url: str) -> Dict[str, Any]:
        """
        Start worker thread to download the installer and execute silent update.

        :param download_url: Remote asset URL for the installer executable.
        :return: Status dictionary with success flag.
        """
        self.update_status = {
            "state": "downloading",
            "downloaded": 0,
            "total": 0,
            "percent": 0.0,
            "error": None,
        }

        def _worker():
            def _progress(dl: int, total: int, pct: float):
                self.update_status["downloaded"] = dl
                self.update_status["total"] = total
                self.update_status["percent"] = round(pct, 1)

            ok, err = download_and_install_update(download_url, progress_callback=_progress)
            if not ok:
                self.update_status["state"] = "error"
                self.update_status["error"] = err or "Download failed"
                return

            self.update_status["state"] = "installing"
            self.update_status["percent"] = 100.0

            time.sleep(1.2)

            window_manager.destroy_all_windows()
            os._exit(0)

        threading.Thread(target=_worker, daemon=True).start()
        return {"success": True}

    def get_update_status(self) -> Dict[str, Any]:
        """
        Return the current state of the background update process.

        :return: Dictionary containing state, downloaded bytes, total bytes, percent, and error.
        """
        return self.update_status

    def get_active_data(self) -> Dict[str, Any]:
        """
        Load and return recent workout history, split metrics, and attendance stats for active profile.

        :return: Dictionary containing profile name, aggregated stats, and recent sessions list.
        """
        p = self.manager.get_active_profile()
        if not p:
            return {"success": False, "error": "No profile selected"}

        chain, file_path = self._load_session_chain(p)
        if not chain:
            return {"success": False, "error": self._last_sessions_error or f"sessions.py not found at {file_path}"}

        user_data = chain.merged_user_data
        bm_log = chain.merged_bodymass_log
        stats = calculate_gym_stats(user_data, deload_dates=get_chain_deload_dates(chain.ordered_files))

        date_pat = re.compile(r"^\d{4}-\d{2}-\d{2}$")
        sorted_dates = sorted([d for d in user_data.keys() if date_pat.match(d)], reverse=True)
        N, _ = detect_cycle(user_data)
        show_dates = sorted_dates[: N if N else 3]

        recent_sessions = []
        for d_str in reversed(show_dates):
            day_data = user_data[d_str]
            v = day_data.get("day")
            day_obj = v if isinstance(v, (int, str)) else None

            # Resolve mass for date
            mass = None
            if bm_log:
                for d in sorted(bm_log.keys()):
                    if d <= d_str:
                        bm_entry = bm_log[d]
                        mass = bm_entry if isinstance(bm_entry, (int, float)) else bm_entry.get("mass", 0)
                    else:
                        break

            exs = []
            for ex_id, log in day_data.items():
                if not isinstance(log, Log):
                    continue
                info = EXERCISE_STANDARDS.get(ex_id, {})
                display_name = info.get("name", ex_id)

                # Format reps
                n_sets = len(log.reps)
                if len(set(log.reps)) == 1:
                    reps_part = f"{n_sets} × {log.reps[0]}"
                else:
                    reps_part = "-".join(str(r) for r in log.reps)

                # Format mass
                is_weighted = bool(log.mass and max(log.mass) > 0)
                if is_weighted:
                    max_lift = max(log.mass)
                    if len(set(log.mass)) == 1:
                        mass_part = f" @ {log.mass[0]}kg"
                    else:
                        mass_part = f" @ {min(log.mass)}-{max(log.mass)}kg"
                else:
                    mass_part = " (BW)"
                    max_lift = max(log.reps) if log.reps else 0

                summary = f"{reps_part}{mass_part}"
                exs.append({
                    "id": ex_id,
                    "name": display_name,
                    "summary": summary,
                    "max_lift": max_lift,
                    "is_weighted": is_weighted,
                })

            recent_sessions.append({
                "date": d_str,
                "day": day_obj,
                "mass": mass,
                "exercises": exs,
            })

        clean_stats = {
            "total_days": stats.get("total_days", 0),
            "this_year_days": stats.get("this_year_days", 0),
            "this_month_days": stats.get("this_month_days", 0),
            "latest_workout_date": stats.get("latest_workout_date", "N/A"),
            "latest_workout_day": stats.get("latest_workout_day", "N/A"),
            "current_split_weeks": stats.get("current_split_weeks", 0.0),
            "current_split_start": stats.get("current_split_start", "N/A"),
            "cycle_length": stats.get("cycle_length", "N/A"),
            "split_days_exercises": stats.get("split_days_exercises", {}),
            "split_sessions_details": [
                {"date_str": s.get("date_str", ""), "day": s.get("day", ""), "exercises": list(s.get("exercises", []))}
                for s in stats.get("split_sessions_details", [])
            ],
        }

        return {
            "success": True,
            "profile_name": p.name,
            "stats": clean_stats,
            "sessions": recent_sessions,
        }

    def _resolve_user_mass(self, explicit_mass: Optional[float] = None) -> Optional[float]:
        """
        Resolve user body mass from explicit input, workout session logs, or profile.

        :param explicit_mass: Optional direct mass value from session hover.
        :return: Resolved float body mass in kg, or None if unrecorded.
        """
        if explicit_mass is not None and float(explicit_mass) > 0:
            return float(explicit_mass)

        p = self.manager.get_active_profile()
        if not p:
            return None

        if self._cached_user_mass_profile == p.name and self._cached_user_mass is not None:
            return self._cached_user_mass

        mass_val = None
        chain, _ = self._load_session_chain(p)
        if chain:
            bm_log = chain.merged_bodymass_log
            if bm_log:
                for d in sorted(bm_log.keys(), reverse=True):
                    bm_data = bm_log[d]
                    m = bm_data if isinstance(bm_data, (int, float)) else (bm_data.get("mass") or bm_data.get("weight"))
                    if m and float(m) > 0:
                        mass_val = float(m)
                        break

        if mass_val is None:
            prof_mass = getattr(p, "mass", 0.0)
            if prof_mass and float(prof_mass) > 0:
                mass_val = float(prof_mass)

        self._cached_user_mass = mass_val
        self._cached_user_mass_profile = p.name
        return mass_val

    @staticmethod
    def _calculate_target_bm(mass: Optional[float]) -> Optional[int]:
        """
        Calculate target weight class tier using ceiling rounding into 5kg buckets.

        :param mass: User body mass in kg.
        :return: Integer target bodyweight tier in kg, or None.
        """
        if mass is None or mass <= 0:
            return None
        import math
        return int(math.ceil(round(mass, 2) / 5.0) * 5)

    def get_exercise_standards_table(
        self, exercise_id: str, mass: Optional[float] = None, weighted: bool = False
    ) -> Dict[str, Any]:
        """
        Fetch full standards table for an exercise and compute the user's target weight tier.

        :param exercise_id: Canonical slug or display name of the exercise.
        :param mass: Optional explicit session mass in kg.
        :param weighted: Whether to prefer added-weight (1RM kg) standards for dual calisthenics lifts.
        :return: Dictionary containing exercise ID, display name, target bodyweight, and standards dict.
        """
        p = self.manager.get_active_profile()
        sex = getattr(p, "sex", "male") if p else "male"
        resolved_mass = self._resolve_user_mass(mass)
        standards = get_tiered_standards(exercise_id, sex, None, weighted=weighted)
        target_bm = self._calculate_target_bm(resolved_mass)
        info = EXERCISE_STANDARDS.get(exercise_id, {})
        name = info.get("name", exercise_id)
        is_reps = (info.get("unit") == "reps" and not weighted) or (
            info.get("unit") == "reps" and weighted and f"{sex.lower()}_weighted" not in info
        )
        return {
            "exercise_id": exercise_id,
            "name": name,
            "target_bm": target_bm,
            "unit": "reps" if is_reps else "kg",
            "standards": standards or {},
        }

    def generate_excel(self) -> Dict[str, Any]:
        """
        Run the complete Excel generation pipeline for active profile and launch output workbook.

        :return: Dictionary with success status, generation timestamp, or error message.
        """
        p = self.manager.get_active_profile()
        if not p:
            return {"success": False, "error": "No profile"}

        chain, _ = self._load_session_chain(p)
        if not chain:
            return {"success": False, "error": self._last_sessions_error or "Could not load sessions.py"}

        plot_linked = getattr(p, "plot_linked_history", True)
        if plot_linked or not chain.head_user_data:
            plot_user_data = chain.merged_user_data
            plot_bm_log = chain.merged_bodymass_log
            plot_scope = "Full Linked History"
        else:
            plot_user_data = chain.head_user_data
            plot_bm_log = chain.get_scoped_bodymass_log()
            plot_scope = "Current Folder Only (All-Time PRs)"

        processor = None
        try:
            timestamp = datetime.now().strftime("%Y-%m-%d_%H%M")
            filename = os.path.join(p.output_dir, f"Training_Log_{timestamp}.xlsx")
            processor = TrainingLogProcessor(
                filename,
                chain.merged_exercise_registry,
                plot_user_data,
                plot_bm_log,
                p.to_dict(),
                all_time_user_data=chain.merged_user_data,
                all_time_bodymass_log=chain.merged_bodymass_log,
                source_files=chain.ordered_files,
                plot_scope=plot_scope,
            )
            processor.validate_data()
            processor.write_headers()
            processor.process_data(plot_user_data)
            processor.write_calculations()
            processor.generate_charts()
            processor.write_definitions()
            processor.write_personal_records()
            processor.write_user_profile()
            processor.save()

            self.last_gen_time = datetime.now().strftime("%Y-%m-%d %H:%M")
            try:
                if sys.platform == "win32":
                    os.startfile(filename)
                elif sys.platform == "darwin":
                    subprocess.Popen(["open", filename])
                else:
                    subprocess.Popen(["xdg-open", filename])
            except Exception:
                pass

            return {"success": True, "time": self.last_gen_time}
        except Exception as e:
            return {"success": False, "error": str(e)}
        finally:
            if processor:
                try:
                    processor.close()
                except Exception:
                    pass

    def run_scraper(self) -> Dict[str, Any]:
        """
        Launch the strength standards scraper script as an external process.

        :return: Dictionary with success status and optional error message.
        """
        script_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "scripts", "batch_scraper.py"))
        try:
            subprocess.Popen([sys.executable, script_path])
            return {"success": True}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def run_validate_sessions(self) -> Dict[str, Any]:
        """
        Validate active profile sessions.py for set count mismatches and missing body mass records.

        :return: Dictionary with validation results and dates with unrecorded body mass.
        """
        p = self.manager.get_active_profile()
        if not p:
            return {"success": False, "error": "No active profile"}
        chain, _ = self._load_session_chain(p)
        if not chain:
            return {"success": False, "error": self._last_sessions_error or "Could not load sessions.py"}

        dummy_path = os.path.join(tempfile.gettempdir(), "_ironlog_validate_dummy.xlsx")
        processor = None
        try:
            processor = TrainingLogProcessor(
                dummy_path,
                chain.merged_exercise_registry,
                chain.merged_user_data,
                chain.merged_bodymass_log,
                p.to_dict(),
            )
            processor.validate_data()

            date_pattern = re.compile(r"^\d{4}-\d{2}-\d{2}$")
            none_mass_dates = [
                d for d, v in chain.head_bodymass_log.items()
                if date_pattern.match(d) and isinstance(v, dict) and v.get("mass") is None
            ]

            return {
                "success": True,
                "message": "sessions.py is valid! No data mismatches found.",
                "none_mass_dates": none_mass_dates,
            }
        except ValueError as ve:
            return {"success": False, "error": f"Validation Failed: {ve}"}
        except Exception as e:
            return {"success": False, "error": f"Unexpected error: {e}"}
        finally:
            if processor:
                try:
                    processor.close()
                except Exception:
                    pass
            try:
                if os.path.exists(dummy_path):
                    os.remove(dummy_path)
            except Exception:
                pass

    def run_bodymass_prefill(self) -> Dict[str, Any]:
        """
        Pre-fill missing workout dates into BODYMASS_LOG with None mass values.

        :return: Dictionary containing prefilled dates count and date list.
        """
        p = self.manager.get_active_profile()
        if not p:
            return {"success": False, "error": "No active profile"}
        sessions_file, _ = self._resolve_sessions_file(p)
        if not sessions_file or not os.path.exists(sessions_file):
            return {"success": False, "error": f"sessions.py not found at {sessions_file}"}

        chain, _ = self._load_session_chain(p)
        if not chain:
            return {"success": False, "error": self._last_sessions_error or "Could not load sessions.py"}

        date_pattern = re.compile(r"^\d{4}-\d{2}-\d{2}$")
        user_dates = {k for k in chain.head_user_data.keys() if date_pattern.match(k)}
        existing_dates = set(chain.head_bodymass_log.keys())
        missing = sorted(user_dates - existing_dates)

        if not missing:
            return {"success": True, "count": 0, "message": "All workout dates are already present in BODYMASS_LOG."}

        with open(sessions_file, "r", encoding="utf-8") as f:
            lines = f.readlines()

        start_line = next((i for i, ln in enumerate(lines) if ln.startswith("BODYMASS_LOG = {")), -1)
        if start_line == -1:
            return {"success": False, "error": "Could not locate BODYMASS_LOG in sessions.py"}

        insert_text = "".join(f'    "{d}": {{"mass": None}},\n' for d in missing)

        if re.search(r"BODYMASS_LOG\s*=\s*\{\s*\}", lines[start_line]):
            lines[start_line] = f"BODYMASS_LOG = {{\n{insert_text}}}\n"
        else:
            close_line = next((i for i in range(start_line + 1, len(lines)) if lines[i].rstrip("\r\n").strip() == "}"), -1)
            if close_line == -1:
                return {"success": False, "error": "Could not find closing brace of BODYMASS_LOG"}
            lines = lines[:close_line] + [insert_text] + lines[close_line:]

        with open(sessions_file, "w", encoding="utf-8") as f:
            f.writelines(lines)

        self._cached_user_mass = None
        self._cached_user_mass_profile = None

        return {"success": True, "count": len(missing), "dates": missing}

    def get_missing_masses(self) -> Dict[str, Any]:
        """
        Query BODYMASS_LOG for workout dates where mass is currently None.

        :return: Dictionary containing list of date strings needing mass values.
        """
        p = self.manager.get_active_profile()
        if not p:
            return {"success": False, "error": "No active profile"}
        chain, _ = self._load_session_chain(p)
        if not chain:
            return {"success": False, "error": self._last_sessions_error or "Could not load sessions.py"}

        date_pattern = re.compile(r"^\d{4}-\d{2}-\d{2}$")
        none_entries = sorted([
            d for d, v in chain.head_bodymass_log.items()
            if date_pattern.match(d) and isinstance(v, dict) and v.get("mass") is None
        ])
        return {"success": True, "entries": none_entries}

    def save_missing_masses(self, updates: Dict[str, float]) -> Dict[str, Any]:
        """
        Update placeholder None masses in sessions.py with user-provided float values.

        :param updates: Dictionary mapping date strings to filled body mass values.
        :return: Dictionary containing count of updated entries.
        """
        p = self.manager.get_active_profile()
        if not p:
            return {"success": False, "error": "No active profile"}
        sessions_file, _ = self._resolve_sessions_file(p)
        if not sessions_file or not os.path.exists(sessions_file):
            return {"success": False, "error": f"sessions.py not found at {sessions_file}"}

        with open(sessions_file, "r", encoding="utf-8") as f:
            source = f.read()

        count = 0
        date_pattern = re.compile(r"^\d{4}-\d{2}-\d{2}$")
        for date_str, val in updates.items():
            if not date_pattern.match(str(date_str)):
                continue
            try:
                num_val = float(val)
            except (ValueError, TypeError):
                continue

            old = f'"{date_str}": {{"mass": None}}'
            new = f'"{date_str}": {{"mass": {num_val}}}'
            if old in source:
                source = source.replace(old, new, 1)
                count += 1
            else:
                subbed, n = re.subn(
                    rf'("{re.escape(str(date_str))}")\s*:\s*\{{"mass"\s*:\s*None\}}',
                    rf'\1: {{"mass": {num_val}}}',
                    source,
                )
                if n > 0:
                    source = subbed
                    count += n

        with open(sessions_file, "w", encoding="utf-8") as f:
            f.write(source)

        self._cached_user_mass = None
        self._cached_user_mass_profile = None

        return {"success": True, "count": count}

    def get_plan(self) -> Dict[str, Any]:
        """
        Generate suggested workout plan for the upcoming split cycle.

        :return: Dictionary containing planned session list, rationale, or error message.
        """
        p = self.manager.get_active_profile()
        if not p:
            return {"success": False, "error": "No profile"}

        chain, file_path = self._load_session_chain(p)
        if not chain:
            return {"success": False, "error": self._last_sessions_error or "Could not load sessions.py"}

        user_data = chain.merged_user_data
        N, last_day_int = detect_cycle(user_data)
        if N is None:
            return {"success": False, "error": "Could not detect your split cycle yet."}

        day_nums = days_to_generate(N, last_day_int)
        if not day_nums:
            return {"success": False, "error": "All days in current cycle are already planned."}

        try:
            planned = build_planned_sessions(file_path, day_nums)
            why = f"Starting new cycle — all {N} days" if (last_day_int or 0) >= N else f"Completing cycle of {N}"
            serializable_plan = [
                {
                    "day_num": ps.day_number,
                    "date_str": ps.date_str,
                    "exercises": [
                        {
                            "var_name": ex.var_name,
                            "display_name": getattr(ex, "display_name", ex.var_name),
                            "sets": ex.sets,
                            "reps": ex.reps,
                            "mass": ex.mass,
                            "comment": ex.comment,
                        }
                        for ex in ps.exercises
                    ],
                }
                for ps in planned
            ]
            return {"success": True, "planned": serializable_plan, "why": why}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def restore_pre_deload(
        self,
        day_numbers: Optional[List[int]] = None,
        scale_pct: float = 100.0,
        step_kg: float = 2.5,
    ) -> Dict[str, Any]:
        """
        Restore training plan baseline from last clean non-deload cycle scaled by a percentage.

        :param day_numbers: Optional list of cycle day numbers to restore.
        :param scale_pct: Target scaling percentage applied to mass (default: 100.0).
        :param step_kg: Plate increment step in kg for rounding (default: 2.5).
        :return: Dictionary containing restored planned sessions or error message.
        """
        p = self.manager.get_active_profile()
        if not p:
            return {"success": False, "error": "No profile"}

        chain, file_path = self._load_session_chain(p)
        if not chain:
            return {"success": False, "error": self._last_sessions_error or "Could not load sessions.py"}

        user_data = chain.merged_user_data
        N, last_day_int = detect_cycle(user_data)
        if not day_numbers:
            if N is None:
                return {"success": False, "error": "Could not detect split cycle."}
            day_numbers = days_to_generate(N, last_day_int) or list(range(1, N + 1))

        try:
            from core.plan_generator import build_pre_deload_baseline

            planned = build_pre_deload_baseline(file_path, day_numbers, scale_pct, step_kg=step_kg)
            total_exercises = sum(len(ps.exercises) for ps in planned)
            if total_exercises == 0:
                return {
                    "success": False,
                    "error": (
                        "No pre-deload sessions found in sessions.py.\n"
                        "Make sure your normal sessions don't have 'deload' in their comments."
                    ),
                }

            serializable_plan = [
                {
                    "day_num": ps.day_number,
                    "date_str": ps.date_str,
                    "exercises": [
                        {
                            "var_name": ex.var_name,
                            "display_name": getattr(ex, "display_name", ex.var_name),
                            "sets": ex.sets,
                            "reps": ex.reps,
                            "mass": ex.mass,
                            "comment": ex.comment,
                        }
                        for ex in ps.exercises
                    ],
                }
                for ps in planned
            ]
            return {"success": True, "planned": serializable_plan}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def save_plan(self, planned_data: List[Dict[str, Any]]) -> Dict[str, Any]:
        """
        Write confirmed planned sessions into sessions.py and refresh the dashboard.

        :param planned_data: Serialized list of confirmed planned sessions and exercises.
        :return: Dictionary with success status or error message.
        """
        p = self.manager.get_active_profile()
        if not p:
            return {"success": False, "error": "No profile"}

        sessions_file, _ = self._resolve_sessions_file(p)
        try:
            planned_objs = []
            for d in planned_data:
                ex_objs = [
                    PlannedExercise(
                        var_name=e.get("var_name", "exercise"),
                        display_name=e.get("display_name", e.get("var_name", "exercise")),
                        sets=int(e.get("sets", 3)),
                        reps=str(e.get("reps", "5")),
                        mass=str(e.get("mass", "0")),
                        comment=str(e.get("comment", "")),
                    )
                    for e in d.get("exercises", [])
                ]
                planned_objs.append(
                    PlannedSession(day_number=int(d.get("day_num", 1)), date_str=d.get("date_str", ""), exercises=ex_objs)
                )

            if not os.path.exists(sessions_file):
                os.makedirs(os.path.dirname(sessions_file), exist_ok=True)
                create_initial_sessions_py(
                    sessions_file, p.name, getattr(p, "sex", "male"), planned_objs
                )
            else:
                write_planned_sessions(sessions_file, planned_objs)

            # Close standalone planner window if open and reload dashboard
            window_manager.close_planner_window()
            window_manager.reload_main_dashboard()

            return {"success": True}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def search_standards(self, query: str) -> List[Dict[str, Any]]:
        """
        Search strength standards library for exercises matching a query string.

        :param query: Search query matching exercise name or slug.
        :return: List of exercise standards records for the user's weight class.
        """
        p = self.manager.get_active_profile()
        sex = getattr(p, "sex", "male") if p else "male"
        resolved_mass = self._resolve_user_mass()
        target_bm = self._calculate_target_bm(resolved_mass)

        q = (query or "").strip().lower()
        results = []

        for slug, info in EXERCISE_STANDARDS.items():
            name = info.get("name", slug)
            if q and (q not in name.lower() and q not in slug.lower()):
                continue

            has_weighted = f"{sex.lower()}_weighted" in info
            is_reps = info.get("unit") == "reps"

            standards = get_tiered_standards(slug, sex, resolved_mass, weighted=False)
            levels = standards.get(target_bm, {}) if (standards and target_bm) else {}
            unit_tag = " (Reps)" if is_reps else ""

            results.append({
                "slug": slug,
                "name": f"{name}{unit_tag}",
                "beg": levels.get("Beginner", "-"),
                "nov": levels.get("Novice", "-"),
                "int": levels.get("Intermediate", "-"),
                "adv": levels.get("Advanced", "-"),
                "eli": levels.get("Elite", "-"),
            })

            if has_weighted:
                w_standards = get_tiered_standards(slug, sex, resolved_mass, weighted=True)
                w_levels = w_standards.get(target_bm, {}) if (w_standards and target_bm) else {}
                results.append({
                    "slug": slug,
                    "name": f"{name} (Weighted +kg)",
                    "beg": w_levels.get("Beginner", "-"),
                    "nov": w_levels.get("Novice", "-"),
                    "int": w_levels.get("Intermediate", "-"),
                    "adv": w_levels.get("Advanced", "-"),
                    "eli": w_levels.get("Elite", "-"),
                })
        return results

    def copy_clipboard(self, text: str) -> None:
        """
        Copy text string to system clipboard safely.

        :param text: Text string to copy.
        :return: None.
        """
        win = window_manager.get_main_window()
        if win:
            try:
                win.evaluate_js(f"navigator.clipboard.writeText({json.dumps(text)})")
                return
            except Exception:
                pass

        try:
            import tkinter as tk
            r = tk.Tk()
            r.withdraw()
            r.clipboard_clear()
            r.clipboard_append(text)
            r.update()
            r.destroy()
        except Exception:
            pass

    def open_url(self, url: str) -> None:
        """
        Open web URL in user's default external browser.

        :param url: URL string to navigate to.
        :return: None.
        """
        webbrowser.open(url)

    def open_latest_excel(self) -> None:
        """
        Open the most recently generated Excel workbook in active profile's output directory.

        :return: None.
        """
        p = self.manager.get_active_profile()
        if p and p.output_dir and os.path.exists(p.output_dir):
            files = sorted(glob.glob(os.path.join(p.output_dir, "Training_Log_*.xlsx")), reverse=True)
            if files:
                os.startfile(files[0])

    def edit_sessions(self) -> None:
        """
        Open active profile's sessions.py file in the system default text editor.

        :return: None.
        """
        p = self.manager.get_active_profile()
        if not p:
            return
        f, _ = self._resolve_sessions_file(p)
        if f and os.path.exists(f):
            try:
                if sys.platform == "win32":
                    os.startfile(f)
                elif sys.platform == "darwin":
                    subprocess.Popen(["open", f])
                else:
                    subprocess.Popen(["xdg-open", f])
            except Exception as e:
                print(f"Error opening editor for {f}: {e}")

    def open_output(self) -> None:
        """
        Open active profile's Excel output folder in system file explorer.

        :return: None.
        """
        p = self.manager.get_active_profile()
        if p and p.output_dir and os.path.exists(p.output_dir):
            os.startfile(p.output_dir)

    def open_app_data_folder(self) -> None:
        """
        Open application configuration directory in system file explorer.

        :return: None.
        """
        if getattr(sys, "frozen", False):
            path = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "IronLog")
        else:
            path = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        os.makedirs(path, exist_ok=True)
        os.startfile(path)


