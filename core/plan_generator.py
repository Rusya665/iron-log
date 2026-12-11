"""Plan generator — cycle-aware session planning.

Public API
----------
detect_cycle(user_data)         -> (N, last_day) | (None, None)
days_to_generate(N, last_day)   -> list[int]
build_planned_sessions(path, day_numbers) -> list[PlannedSession]
write_planned_sessions(path, sessions)
create_initial_sessions_py(path, owner_name, sex, sessions)
"""

import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Set, Tuple

from core.session_loader import (
    get_chain_deload_dates,
    get_deload_dates_for_file,
    load_session_chain,
)

# ---------------------------------------------------------------------------
# Pre-compiled Regex Patterns for Performance
# ---------------------------------------------------------------------------
_NON_ALPHANUM_RE = re.compile(r"\W+")
_ASSIGNMENT_RE = re.compile(r"^([a-zA-Z_]\w*)\s*=", re.MULTILINE)


# ---------------------------------------------------------------------------
# Data structures returned to the UI
# ---------------------------------------------------------------------------


@dataclass
class PlannedExercise:
    var_name: str  # Python variable name in sessions.py (e.g. "squat")
    display_name: str  # Human-readable (e.g. "Squat")
    sets: int
    reps: str  # comma-separated reps, e.g. "6" or "6, 6, 6" or "10, 8, 6"
    mass: str  # comma-separated mass, e.g. "100.0" or "100.0, 97.5"
    comment: str = ""  # optional user comment (written as # "text")


@dataclass
class PlannedSession:
    day_number: int  # e.g. 3
    date_str: str  # "YYYY-MM-DD" placeholder or suggested date
    exercises: List[PlannedExercise] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Cycle detection
# ---------------------------------------------------------------------------


def detect_cycle(user_data: Dict[str, Any]) -> Tuple[Optional[int], Optional[int]]:
    """
    Scan user workout data for Day session markers and determine split cycle length.

    :param user_data: Dictionary mapping workout date strings to session log mappings.
    :return: Tuple of (cycle_length, last_day_number), or (None, None) if insufficient data.
    """
    int_days: List[int] = []
    for date_str in sorted(user_data.keys()):
        val = user_data[date_str].get("day")
        if isinstance(val, int):
            int_days.append(val)

    if len(int_days) < 2:
        res = int_days[-1] if int_days else None
        return res, res

    last_day = int_days[-1]

    for i in range(len(int_days) - 1, 0, -1):
        if int_days[i - 1] > int_days[i]:
            return int_days[i - 1], last_day  # (N, last_day)

    # All ascending — no cycle boundary found yet.
    # Return max day as a guessed N so the user can still plan the next cycle.
    return int_days[-1], last_day


def days_to_generate(cycle_length: int, last_day: int) -> List[int]:
    """
    Determine upcoming day numbers to plan based on cycle length and last completed day.

    :param cycle_length: Split cycle length N.
    :param last_day: Most recently completed day number.
    :return: List of upcoming day numbers to plan.
    """
    if last_day >= cycle_length:
        return list(range(1, cycle_length + 1))
    return list(range(last_day + 1, cycle_length + 1))


# ---------------------------------------------------------------------------
# Get last planned / session date
# ---------------------------------------------------------------------------


def _next_date_after(user_data: Dict[str, Any], n_sessions: int) -> List[str]:
    """
    Generate placeholder dates starting two days after the last recorded session.

    :param user_data: Dictionary mapping workout date strings to session entries.
    :param n_sessions: Number of sequential session dates to generate.
    :return: List of ISO date strings (YYYY-MM-DD).
    """
    date_pat = re.compile(r"^\d{4}-\d{2}-\d{2}$")
    valid_dates = [k for k in user_data.keys() if date_pat.match(str(k))]
    if not valid_dates:
        base = datetime.today()
    else:
        last = max(valid_dates)
        try:
            base = datetime.strptime(last, "%Y-%m-%d")
        except ValueError:
            base = datetime.today()

    dates = []
    candidate = base + timedelta(days=2)
    while len(dates) < n_sessions:
        dates.append(candidate.strftime("%Y-%m-%d"))
        candidate += timedelta(days=2)
    return dates


# ---------------------------------------------------------------------------
# Parse sessions.py to build PlannedSession objects (no file write)
# ---------------------------------------------------------------------------


def _load_sessions_module(sessions_file_path: str) -> Any:
    """
    Dynamically load a sessions.py file as a module using file location spec.

    :param sessions_file_path: Absolute or relative path to sessions.py.
    :return: Loaded module object.
    """
    import importlib
    import importlib.util
    import sys

    sessions_file_path = str(sessions_file_path).strip(" '\"")
    if os.path.isdir(sessions_file_path):
        sessions_file_path = os.path.join(sessions_file_path, "sessions.py")

    sessions_dir = os.path.dirname(os.path.abspath(sessions_file_path))
    if sessions_dir not in sys.path:
        sys.path.insert(0, sessions_dir)

    importlib.invalidate_caches()
    spec = importlib.util.spec_from_file_location("sessions", sessions_file_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not load module spec for {sessions_file_path}")
    sess_mod = importlib.util.module_from_spec(spec)
    sys.modules["sessions"] = sess_mod
    try:
        spec.loader.exec_module(sess_mod)
        return sess_mod
    except Exception:
        sys.modules.pop("sessions", None)
        raise


def _extract_user_data_day_items(
    day_data: Dict[str, Any],
    var_to_id: Dict[str, str],
    id_to_name: Dict[str, str],
) -> List[Tuple[str, str, str, List[float], List[float]]]:
    """Extract ordered (norm_key, var_name, display_name, reps, mass) tuples from a USER_DATA session."""
    from core.models import Log

    items: List[Tuple[str, str, str, List[float], List[float]]] = []
    for key, val in day_data.items():
        if not isinstance(val, Log):
            continue
        norm_key = key.lower().replace("-", "_")
        matches = [
            v for v, eid in var_to_id.items()
            if eid.lower().replace("-", "_") == norm_key
        ]
        var_name = norm_key
        if matches:
            lower_matches = [m for m in matches if m.islower()]
            var_name = lower_matches[0] if lower_matches else matches[0]

        display = (
            id_to_name.get(key)
            or id_to_name.get(key.lower())
            or id_to_name.get(key.lower().replace("_", "-"))
            or var_name.replace("_", " ").title()
        )
        items.append((norm_key, var_name, display, list(val.reps), list(val.mass)))
    return items


def _resolve_alternating_items(
    split_history: List[List[Tuple[str, str, str, List[float], List[float]]]]
) -> List[Tuple[str, str, str, List[float], List[float]]]:
    """
    Detect alternating Week A / Week B exercises in the same workout slot and
    rotate to the alternate exercise using its last logged sets/reps/mass.

    :param split_history: Non-empty list of compatible sessions ordered newest-first.
    :return: Ordered exercise tuples for the upcoming session.
    """
    if not split_history:
        return []
    latest = split_history[0]
    if len(split_history) < 2:
        return latest

    prev = split_history[1]
    latest_keys = {item[0] for item in latest}
    prev_keys = {item[0] for item in prev}
    only_latest = latest_keys - prev_keys
    only_prev = prev_keys - latest_keys
    if not only_latest or not only_prev:
        return latest

    pos_latest = {
        item[0]: idx / max(1, len(latest) - 1) if len(latest) > 1 else 0.5
        for idx, item in enumerate(latest)
    }
    pos_prev = {
        item[0]: idx / max(1, len(prev) - 1) if len(prev) > 1 else 0.5
        for idx, item in enumerate(prev)
    }
    prev_by_key = {item[0]: item for item in prev}
    session_key_sets = [{item[0] for item in s} for s in split_history]

    # Build candidate pairs (dist, k0, k1) where k0 and k1 never co-occur in this split
    # Require k1 to account for >= 30% of the slot appearances so a true A/B rotation
    # (which is >= 33.3% from week 2 onward) swaps cleanly, a 1-off sub recovers back to
    # the primary, and a rare 1-off sub doesn't hijack an established primary.
    candidates: List[Tuple[float, str, str]] = []
    for k0 in only_latest:
        c0 = sum(1 for ks in session_key_sets if k0 in ks)
        for k1 in only_prev:
            c1 = sum(1 for ks in session_key_sets if k1 in ks)
            if (c1 / (c0 + c1)) < 0.30:
                continue
            co_occur = sum(1 for ks in session_key_sets if k0 in ks and k1 in ks)
            if co_occur == 0:
                dist = abs(pos_latest[k0] - pos_prev[k1])
                if dist < 0.35:
                    candidates.append((dist, k0, k1))

    candidates.sort(key=lambda t: t[0])
    swap_map: Dict[str, Tuple[str, str, str, List[float], List[float]]] = {}
    used_prev: Set[str] = set()
    for _, k0, k1 in candidates:
        if k0 not in swap_map and k1 not in used_prev:
            swap_map[k0] = prev_by_key[k1]
            used_prev.add(k1)

    return [swap_map.get(item[0], item) for item in latest]


def _collect_chain_var_to_id(ordered_files: List[str], head_mod: Any) -> Dict[str, str]:
    """Build variable-name to exercise-ID lookup across all modules in a session chain."""
    import sys

    var_to_id: Dict[str, str] = {}
    for mod_path in ordered_files:
        try:
            m_obj = _load_sessions_module(mod_path)
        except Exception:
            continue
        for attr in dir(m_obj):
            val = getattr(m_obj, attr)
            if (
                isinstance(val, str)
                and attr not in ("SESSIONS_OWNER", "USER_SEX", "day")
                and not attr.startswith("_")
            ):
                var_to_id[attr] = val
    sys.modules["sessions"] = head_mod
    return var_to_id


def build_planned_sessions(
    sessions_file_path: str, day_numbers: List[int]
) -> List[PlannedSession]:
    """
    Read sessions.py and construct PlannedSession instances for specified day numbers.

    :param sessions_file_path: Path to sessions.py source file.
    :param day_numbers: Target day numbers to plan.
    :return: List of PlannedSession objects populated with baseline progression values.
    """
    from core.standards import EXERCISE_STANDARDS

    chain = load_session_chain(sessions_file_path)
    sess_mod = chain.head_module

    # Build display-name lookup from EXERCISE_STANDARDS
    id_to_name = {
        slug: info.get("name", slug) for slug, info in EXERCISE_STANDARDS.items()
    }

    # Build var_name -> exercise_id lookup across all modules in the chain
    var_to_id = _collect_chain_var_to_id(chain.ordered_files, sess_mod)

    # Collect per-day history within the current split (stopping at deload or split boundary)
    deload_dates = get_chain_deload_dates(chain.ordered_files)
    sorted_dates = sorted(chain.merged_user_data.keys(), reverse=True)
    day_histories: dict[int, List[List[Tuple[str, str, str, List[float], List[float]]]]] = {}
    day_ref_sets: dict[int, Set[str]] = {}
    stopped_days: Set[int] = set()

    for date_str in sorted_dates:
        day_data = chain.merged_user_data[date_str]
        day_obj = day_data.get("day")
        is_deload = date_str in deload_dates

        if is_deload:
            # Once a day has a newer non-deload session, stop scanning before older deloads
            for existing_dn in list(day_histories.keys()):
                stopped_days.add(existing_dn)

        if not isinstance(day_obj, int):
            continue
        dn = day_obj
        if dn not in day_numbers or dn in stopped_days:
            continue

        items = _extract_user_data_day_items(day_data, var_to_id, id_to_name)
        if not items:
            continue
        ex_set = {it[0] for it in items}

        if dn not in day_histories:
            day_histories[dn] = [items]
            day_ref_sets[dn] = ex_set
            if is_deload:
                stopped_days.add(dn)
        else:
            ref_set = day_ref_sets[dn]
            union_len = len(ref_set.union(ex_set))
            similarity = (len(ref_set.intersection(ex_set)) / union_len) if union_len else 0.0
            if similarity < 0.50:
                stopped_days.add(dn)
            else:
                day_histories[dn].append(items)

    baseline: dict[int, Any] = {
        dn: _resolve_alternating_items(hist)
        for dn, hist in day_histories.items()
    }

    if len(baseline) < len(day_numbers):
        # Only match uncommented block openers — commented-out sessions are
        # intentionally excluded.  detect_cycle() already derives N from
        # USER_DATA (which never contains commented entries), so the cycle
        # length is always inferred from real, active sessions.
        pattern = re.compile(
            r'^([ \t]*)"(\d{4})-[^"]+"\s*:\s*\{[^{]*#\s*[Dd]ay\s*(\d+)'
        )
        parsed_blocks: dict[int, list] = {}
        last_seen_year: dict[int, str] = {}
        for fp in chain.ordered_files:
            if not os.path.exists(fp):
                continue
            with open(fp, "r", encoding="utf-8") as f:
                lines = f.read().splitlines()
            line_idx = 0
            while line_idx < len(lines):
                line = lines[line_idx]
                match = pattern.match(line)
                if match:
                    indent = match.group(1)
                    year = match.group(2)
                    dn = int(match.group(3))
                    block_lines = []
                    idx2 = line_idx + 1
                    while idx2 < len(lines):
                        l2 = lines[idx2]
                        if l2.startswith(indent + "}") or l2.strip() == "},":
                            parsed_blocks[dn] = block_lines
                            last_seen_year[dn] = year
                            break
                        else:
                            stripped = l2.split("#")[0].rstrip()
                            if stripped.strip() and not l2.strip().startswith("#"):
                                block_lines.append(stripped)
                        idx2 += 1
                    line_idx = idx2
                else:
                    line_idx += 1

        for dn in day_numbers:
            if dn not in baseline and dn in parsed_blocks:
                baseline[dn] = {"_raw_lines": parsed_blocks[dn]}

    suggested_dates = _next_date_after(chain.merged_user_data, len(day_numbers))

    planned: List[PlannedSession] = []
    for idx, dn in enumerate(day_numbers):
        session = PlannedSession(
            day_number=dn,
            date_str=suggested_dates[idx],
        )
        day_data = baseline.get(dn, [])

        if isinstance(day_data, dict) and "_raw_lines" in day_data:
            # Legacy parsing path: parse raw "    var: Log([r], [m])," strings
            log_pat = re.compile(
                r"\s*(\w+)\s*:\s*Log\(\s*\[([^\]]+)\]\s*,\s*\[([^\]]+)\]\s*\)"
            )
            for raw_line in day_data["_raw_lines"]:
                m = log_pat.match(raw_line)
                if not m:
                    continue
                var_name = m.group(1)
                reps_list = [float(x.strip()) for x in m.group(2).split(",")]
                mass_list = [float(x.strip()) for x in m.group(3).split(",")]
                ex_id = var_to_id.get(var_name, var_name)
                display = id_to_name.get(ex_id, var_name.replace("_", " ").title())
                progression = _suggest_progression(reps_list, mass_list)
                session.exercises.append(
                    PlannedExercise(
                        var_name=var_name,
                        display_name=display,
                        **progression,
                    )
                )
        else:
            for _, var_name, display, reps_list, mass_list in day_data:
                progression = _suggest_progression(reps_list, mass_list)
                session.exercises.append(
                    PlannedExercise(
                        var_name=var_name,
                        display_name=display,
                        **progression,
                    )
                )

        planned.append(session)

    return planned


def _suggest_progression(reps: List[float], mass: List[float]) -> Dict[str, Any]:
    """
    Format previous session sets, reps, and masses into input strings for plan dialogs.

    :param reps: Repetition counts from previous session sets.
    :param mass: Mass values from previous session sets.
    :return: Dictionary containing set count, formatted reps string, and mass string.
    """
    n_sets = len(reps)

    def _fmt_rep(r: float) -> str:
        """Format a rep value: whole-number floats become ints (6.0 -> 6)."""
        if isinstance(r, float) and r.is_integer():
            return str(int(r))
        return str(r)

    reps_str = ", ".join(_fmt_rep(r) for r in reps)
    mass_str = ", ".join(f"{m:g}" if m > 0 else "0" for m in mass)

    # Simplify to single number if all sets are identical
    if len(set(reps)) == 1:
        reps_str = _fmt_rep(reps[0])
    if len(set(mass)) == 1:
        mass_str = f"{mass[0]:g}" if mass[0] > 0 else "0"

    return {"sets": n_sets, "reps": reps_str, "mass": mass_str}


# ---------------------------------------------------------------------------
# Pre-deload baseline: skip deload sessions and read the last clean cycle
# ---------------------------------------------------------------------------

_DELOAD_COMMENT_RE = re.compile(r"#.*deload", re.IGNORECASE)
_LOG_LINE_RE = re.compile(
    r"\s*(\w+)\s*:\s*Log\(\s*\[([^\]]+)\]\s*,\s*\[([^\]]+)\]\s*\)"
)
# Matches the opening line of a session block:  "2026-05-05": {  # Day 1
_BLOCK_OPEN_RE = re.compile(
    r'^([ \t]*)"(\d{4}-\d{2}-[^"]+)"\s*:\s*\{[^{]*#\s*[Dd]ay\s*(\d+)'
)


def _is_deload_block(block_lines: List[str]) -> bool:
    """
    Check if a session block contains deload markers in comments.

    :param block_lines: Raw source code lines belonging to a session block.
    :return: True if a deload marker is detected, False otherwise.
    """
    return any(_DELOAD_COMMENT_RE.search(ln) for ln in block_lines)


def _round_to_plate(mass_kg: float, step_kg: float = 2.5) -> float:
    """
    Round a positive mass to the nearest available plate increment (e.g. 2.5 or 1.0 kg).

    :param mass_kg: Target scaled mass in kilograms.
    :param step_kg: Minimum weight jump supported by the user's plates.
    :return: Rounded mass in kilograms (0.0 preserved for bodyweight exercises).
    """
    if mass_kg <= 0:
        return 0.0
    step = step_kg if step_kg > 0 else 2.5
    scaled = round(mass_kg / step) * step
    if scaled == 0:
        scaled = round(mass_kg * 2) / 2
    return round(scaled, 2)


def build_pre_deload_baseline(
    sessions_file_path: str,
    day_numbers: List[int],
    scale_pct: float,
    step_kg: float = 2.5,
) -> List[PlannedSession]:
    """
    Construct PlannedSession instances from the most recent non-deload cycle scaled by a percentage.

    :param sessions_file_path: Path to sessions.py file.
    :param day_numbers: Day numbers to plan (e.g. [1, 2, 3]).
    :param scale_pct: Target percentage of previous max mass (e.g. 85.0).
    :param step_kg: Plate increment step in kg for rounding (default: 2.5; e.g. 1.0 for 0.5 kg fractional plates).
    :return: List of PlannedSession objects scaled to target intensity.
    """
    from core.standards import EXERCISE_STANDARDS

    chain = load_session_chain(sessions_file_path)
    sess_mod = chain.head_module

    id_to_name = {
        slug: info.get("name", slug) for slug, info in EXERCISE_STANDARDS.items()
    }
    var_to_id = _collect_chain_var_to_id(chain.ordered_files, sess_mod)

    # -- parse raw blocks in chronological order across chain, then reverse ---
    # Each entry: (date_str, day_number, raw_block_lines)
    all_blocks: list[tuple[str, int, list[str]]] = []

    for fp in chain.ordered_files:
        if not os.path.exists(fp):
            continue
        with open(fp, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
        line_idx = 0
        while line_idx < len(lines):
            line = lines[line_idx]
            m = _BLOCK_OPEN_RE.match(line)
            if m:
                indent = m.group(1)
                date_str = m.group(2)
                dn = int(m.group(3))
                block_lines: list[str] = []
                idx2 = line_idx + 1
                while idx2 < len(lines):
                    l2 = lines[idx2]
                    if l2.startswith(indent + "}") or l2.strip() == "},":
                        all_blocks.append((date_str, dn, block_lines))
                        break
                    block_lines.append(l2)
                    idx2 += 1
                line_idx = idx2
            else:
                line_idx += 1

    # Walk newest-first, collecting compatible non-deload history per day
    all_blocks_rev = list(reversed(all_blocks))
    day_histories: dict[int, List[List[Tuple[str, str, str, List[float], List[float]]]]] = {}
    day_ref_sets: dict[int, Set[str]] = {}
    stopped_days: Set[int] = set()

    for _, dn, block_lines in all_blocks_rev:
        if _is_deload_block(block_lines):
            for existing_dn in list(day_histories.keys()):
                stopped_days.add(existing_dn)
            continue

        if dn not in day_numbers or dn in stopped_days:
            continue

        items: List[Tuple[str, str, str, List[float], List[float]]] = []
        for raw_ln in block_lines:
            lm = _LOG_LINE_RE.match(raw_ln)
            if not lm:
                continue
            var_name = lm.group(1)
            if var_name == "day":
                continue
            reps_list = [float(x.strip()) for x in lm.group(2).split(",")]
            mass_list = [float(x.strip()) for x in lm.group(3).split(",")]
            ex_id = var_to_id.get(var_name, var_name)
            display = id_to_name.get(ex_id, var_name.replace("_", " ").title())
            norm_key = str(ex_id).lower().replace("-", "_")
            items.append((norm_key, var_name, display, reps_list, mass_list))

        if not items:
            continue
        ex_set = {it[0] for it in items}

        if dn not in day_histories:
            day_histories[dn] = [items]
            day_ref_sets[dn] = ex_set
        else:
            ref_set = day_ref_sets[dn]
            union_len = len(ref_set.union(ex_set))
            similarity = (len(ref_set.intersection(ex_set)) / union_len) if union_len else 0.0
            if similarity < 0.50:
                stopped_days.add(dn)
            else:
                day_histories[dn].append(items)

    suggested_dates = _next_date_after(chain.merged_user_data, len(day_numbers))
    label = "restored" if scale_pct == 100.0 else f"{scale_pct:g}% of pre-deload"
    factor = scale_pct / 100.0

    planned: List[PlannedSession] = []
    for idx, dn in enumerate(day_numbers):
        session = PlannedSession(
            day_number=dn,
            date_str=suggested_dates[idx],
        )
        resolved_items = _resolve_alternating_items(day_histories.get(dn, []))
        for _, var_name, display, reps_list, mass_list in resolved_items:
            # Scale + round to nearest available plate increment (keep 0 as 0)
            scaled_mass = [
                _round_to_plate(m * factor, step_kg) if m > 0 else 0.0
                for m in mass_list
            ]
            prog = _suggest_progression(reps_list, scaled_mass)

            session.exercises.append(
                PlannedExercise(
                    var_name=var_name,
                    display_name=display,
                    comment=label,
                    **prog,
                )
            )
        planned.append(session)

    return planned


# ---------------------------------------------------------------------------
# Exercise variable resolution & missing exercise check
# ---------------------------------------------------------------------------


def resolve_exercise_vars(
    sessions_file_path: str, raw_names: List[str]
) -> Tuple[Dict[str, str], List[str]]:
    """
    Resolve raw exercise display names against defined variables in sessions.py.

    :param sessions_file_path: Path to sessions.py file.
    :param raw_names: Raw exercise name strings entered in UI.
    :return: Tuple containing resolved variable map and list of missing exercise slugs.
    """
    import os

    var_to_id: Dict[str, str] = {}
    defined_vars: Set[str] = set()

    try:
        sess_mod = _load_sessions_module(sessions_file_path)
        for attr in dir(sess_mod):
            val = getattr(sess_mod, attr)
            if (
                isinstance(val, str)
                and attr not in ("SESSIONS_OWNER", "USER_SEX")
                and not attr.startswith("_")
            ):
                var_to_id[attr] = val
                defined_vars.add(attr)
    except Exception:
        pass

    if os.path.exists(sessions_file_path):
        with open(sessions_file_path, "r", encoding="utf-8") as f:
            content = f.read()
        for match in _ASSIGNMENT_RE.finditer(content):
            vname = match.group(1)
            if vname not in (
                "USER_DATA",
                "BODYMASS_LOG",
                "EXERCISE_REGISTRY",
                "SESSIONS_OWNER",
                "USER_SEX",
                "day",
            ):
                defined_vars.add(vname)

    resolved_map: Dict[str, str] = {}
    missing_slugs: List[str] = []
    seen_missing: Set[str] = set()

    for raw in raw_names:
        raw_trimmed = raw.strip()
        if not raw_trimmed:
            continue

        slug = _NON_ALPHANUM_RE.sub("_", raw_trimmed.lower()).strip("_")
        if not slug:
            slug = "exercise"
        if slug[0].isdigit():
            slug = "_" + slug

        # 1. Exact match with defined variable (e.g. "squat")
        if raw_trimmed in defined_vars:
            resolved_map[raw] = raw_trimmed
            continue

        # 2. Case-insensitive / slug match with defined variable (e.g. "Shoulder Press" -> "shoulder_press")
        match_var = None
        for dvar in defined_vars:
            if dvar.lower() == slug:
                match_var = dvar
                break

        if match_var:
            resolved_map[raw] = match_var
            continue

        # 3. Match via var_to_id (e.g. raw "pull_up" matches defined var "pull_ups")
        for dvar, ex_id in var_to_id.items():
            ex_id_slug = re.sub(r"\W+", "_", str(ex_id).lower()).strip("_")
            if slug == ex_id_slug or slug + "s" == ex_id_slug or slug == ex_id_slug + "s":
                match_var = dvar
                break

        if match_var:
            resolved_map[raw] = match_var
            continue

        # 4. Singular/plural match against defined_vars (e.g. "pull_up" matching "pull_ups")
        for dvar in defined_vars:
            dl = dvar.lower()
            if slug == dl + "s" or slug + "s" == dl:
                match_var = dvar
                break

        if match_var:
            resolved_map[raw] = match_var
            continue

        # If not matched to any existing variable:
        resolved_map[raw] = slug
        if slug not in seen_missing and slug not in [v.lower() for v in defined_vars]:
            seen_missing.add(slug)
            missing_slugs.append(slug)

    return resolved_map, missing_slugs


def get_genuinely_new_exercises(
    sessions_file_path: str, planned: List[PlannedSession]
) -> List[str]:
    """
    Identify exercise variables in planned sessions not defined in sessions.py.

    :param sessions_file_path: Path to sessions.py file.
    :param planned: List of PlannedSession instances.
    :return: List of missing exercise slugs.
    """
    all_raw = [
        ex.var_name
        for ps in planned
        for ex in ps.exercises
        if ex.var_name and ex.var_name.strip()
    ]
    _, missing = resolve_exercise_vars(sessions_file_path, all_raw)
    return missing


# ---------------------------------------------------------------------------
# Write planned sessions back into sessions.py
# ---------------------------------------------------------------------------


def write_planned_sessions(
    sessions_file_path: str, planned: List[PlannedSession]
) -> None:
    """
    Append planned sessions into sessions.py and register any missing exercise variables.

    :param sessions_file_path: Path to sessions.py file.
    :param planned: List of PlannedSession instances to write.
    :return: None.
    """
    import os

    with open(sessions_file_path, "r", encoding="utf-8") as f:
        file_content = f.read()
        lines = file_content.splitlines()

    all_raw = [
        ex.var_name
        for ps in planned
        for ex in ps.exercises
        if ex.var_name and ex.var_name.strip()
    ]
    resolved_map, missing_exercises = resolve_exercise_vars(
        sessions_file_path, all_raw
    )

    # If missing, we inject definitions just before USER_DATA
    if missing_exercises:
        user_data_start = next(
            (i for i, l in enumerate(lines) if l.startswith("USER_DATA")), -1
        )
        if user_data_start != -1:
            defs = []
            has_header = any(
                "# Automatically added exercises:" in line for line in lines
            )
            if not has_header:
                defs.append("# Automatically added exercises:")

            for mx in missing_exercises:
                slug = re.sub(r"\W+", "_", mx.lower()).strip("_")
                if not slug:
                    slug = "exercise"
                if slug[0].isdigit():
                    slug = "_" + slug
                defs.append(f'{slug} = "{slug}"')

            if not has_header:
                defs.append("")

            # Now insert into EXERCISE_REGISTRY
            reg_end = next(
                (i for i in range(user_data_start - 1, -1, -1) if "]" in lines[i]), -1
            )
            if reg_end != -1:
                # Find REGISTRY start
                reg_start = next(
                    (
                        i
                        for i in range(reg_end, -1, -1)
                        if lines[i].startswith("EXERCISE_REGISTRY")
                    ),
                    -1,
                )
                if reg_start != -1:
                    # Insert constant defs before EXERCISE_REGISTRY
                    lines[reg_start:reg_start] = defs
                    # Recalculate reg_end after inserting defs
                    reg_end += len(defs)

                reg_entries = []
                for mx in missing_exercises:
                    slug = re.sub(r"\W+", "_", mx.lower()).strip("_")
                    reg_entries.append(f"    Exercise({slug}),")
                lines[reg_end:reg_end] = reg_entries
            else:
                lines[user_data_start:user_data_start] = defs

    def _sanitize_comment(c: str) -> str:
        return re.sub(r"[\r\n]+", " ", c or "").strip()

    def _sanitize_numeric_list(val: Any, count: int) -> str:
        tokens = [x.strip() for x in str(val).split(",")] if "," in str(val) else [str(val).strip()] * count
        clean = []
        for t in tokens:
            try:
                num = float(t)
                clean.append(f"{int(num)}" if num.is_integer() else f"{num}")
            except (ValueError, TypeError):
                clean.append("0")
        return ", ".join(clean)

    injection_lines: List[str] = []
    for ps in planned:
        date_str = str(ps.date_str).strip()
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", date_str):
            raise ValueError(f"Invalid date format: {date_str}")

        reps_mass_comment = []
        for ex in ps.exercises:
            var_to_use = resolved_map.get(ex.var_name)
            if not var_to_use:
                var_to_use = re.sub(r"\W+", "_", ex.var_name.lower()).strip("_")
                if not var_to_use:
                    var_to_use = "exercise"
                if var_to_use[0].isdigit():
                    var_to_use = "_" + var_to_use

            r_str = _sanitize_numeric_list(ex.reps, ex.sets)
            m_str = _sanitize_numeric_list(ex.mass, ex.sets)
            clean_comm = _sanitize_comment(ex.comment)
            comment_part = f"  # {clean_comm}" if clean_comm else "  #"
            reps_mass_comment.append(
                f"        {var_to_use}: Log([{r_str}], [{m_str}]),{comment_part}"
            )

        injection_lines.append("")
        injection_lines.append(f'    "{date_str}": {{  # Day {ps.day_number}')
        injection_lines.append(f"        day: {ps.day_number},")
        injection_lines.extend(reps_mass_comment)
        injection_lines.append("    },")

    # Proceed to find USER_DATA closing
    user_data_start = next(
        (i for i, l in enumerate(lines) if l.startswith("USER_DATA = {")), -1
    )
    if user_data_start == -1:
        raise ValueError("Could not find 'USER_DATA = {' in sessions.py")

    user_data_end = next(
        (i for i in range(user_data_start + 1, len(lines)) if lines[i].strip().startswith("}")),
        -1,
    )
    if user_data_end == -1:
        raise ValueError("Could not find closing '}' for USER_DATA")

    lines[user_data_end:user_data_end] = injection_lines

    with open(sessions_file_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def create_initial_sessions_py(
    sessions_file_path: str, owner_name: str, sex: str, planned: List[PlannedSession]
) -> None:
    """
    Generate a new sessions.py file containing user metadata, registries, and initial cycle.

    :param sessions_file_path: Destination path for new sessions.py.
    :param owner_name: Profile owner display name.
    :param sex: Biological sex ("male" or "female").
    :param planned: Initial PlannedSession instances.
    :return: None.
    """
    import os

    owner_clean = repr(str(owner_name).replace("\r", "").replace("\n", ""))[1:-1]
    sex_clean = "female" if str(sex).strip().lower() == "female" else "male"

    lines = [
        "from core.models import Exercise, Log",
        "from core.standards import *",
        "",
        f'SESSIONS_OWNER = "{owner_clean}"',
        f'USER_SEX = "{sex_clean}"',
        "",
        "BODYMASS_LOG = {",
        "}",
        "",
        "day = 'day'",
        "",
        "# Dynamically imported exercises:",
    ]

    # Collect unique exercises across all planned sessions
    exercises = []
    exercise_ids = set()
    for ps in planned:
        for ex in ps.exercises:
            slug = re.sub(r"\W+", "_", ex.var_name.lower()).strip("_")
            if not slug:
                slug = "exercise"
            if slug[0].isdigit():
                slug = "_" + slug

            if slug not in exercise_ids:
                exercises.append(slug)
                exercise_ids.add(slug)

    # Write constants for them (assuming default to slug format uppercase or just string)
    for ex in exercises:
        lines.append(f'{ex} = "{ex}"')

    lines.append("")
    lines.append("EXERCISE_REGISTRY = [")
    for ex in exercises:
        lines.append(f"    Exercise({ex}),")
    lines.append("]")
    lines.append("")

    lines.append("USER_DATA = {")

    def _sanitize_comment(c: str) -> str:
        return re.sub(r"[\r\n]+", " ", c or "").strip()

    def _sanitize_numeric_list(val: Any, count: int) -> str:
        tokens = [x.strip() for x in str(val).split(",")] if "," in str(val) else [str(val).strip()] * count
        clean = []
        for t in tokens:
            try:
                num = float(t)
                clean.append(f"{int(num)}" if num.is_integer() else f"{num}")
            except (ValueError, TypeError):
                clean.append("0")
        return ", ".join(clean)

    # Write the planned sessions
    for ps in planned:
        date_str = str(ps.date_str).strip()
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", date_str):
            continue
        lines.append(f'    "{date_str}": {{  # Day {ps.day_number}')
        lines.append(f"        day: {ps.day_number},")
        for ex in ps.exercises:
            slug = re.sub(r"\W+", "_", ex.var_name.lower()).strip("_")
            if not slug:
                slug = "exercise"
            if slug[0].isdigit():
                slug = "_" + slug

            r_str = _sanitize_numeric_list(ex.reps, ex.sets)
            m_str = _sanitize_numeric_list(ex.mass, ex.sets)
            clean_comm = _sanitize_comment(ex.comment)
            comment = f"  # {clean_comm}" if clean_comm else "  #"
            lines.append(f"        {slug}: Log([{r_str}], [{m_str}]),{comment}")
        lines.append("    },")

    lines.append("}")

    os.makedirs(os.path.dirname(os.path.abspath(sessions_file_path)), exist_ok=True)
    with open(sessions_file_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def detect_sessions_owner(file_path: str) -> Optional[str]:
    """
    Extract SESSIONS_OWNER value from a sessions.py file without importing.

    :param file_path: Path to sessions.py file.
    :return: Owner name string if found, None otherwise.
    """
    if not os.path.exists(file_path):
        return None
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            content = f.read()
            match = re.search(
                r'^SESSIONS_OWNER\s*=\s*[\'"](.*?)[\'"]', content, re.MULTILINE
            )
            if match:
                return match.group(1)
    except Exception:
        pass
    return None


def get_deload_dates(sessions_file_path: str) -> Set[str]:
    """
    Scan sessions.py for dates of sessions containing deload comments.

    :param sessions_file_path: Path to sessions.py file.
    :return: Set of date strings (YYYY-MM-DD).
    """
    return get_deload_dates_for_file(sessions_file_path)


def calculate_gym_stats(
    user_data: Dict[str, Any],
    deload_dates: Optional[Set[str]] = None,
) -> Dict[str, Any]:
    """
    Calculate workout attendance totals, active split duration, and session breakdowns.

    :param user_data: Dictionary mapping workout date strings to session log mappings.
    :param deload_dates: Optional pre-computed set of deload date strings across linked files.
    :return: Dictionary containing attendance counts and active split metadata.
    """
    import sys
    from core.models import Log

    # Parse deload dates if not explicitly provided
    if deload_dates is None:
        deload_dates = set()
        if "sessions" in sys.modules:
            sessions_file = getattr(sys.modules["sessions"], "__file__", None)
            if sessions_file:
                deload_dates = get_deload_dates(sessions_file)

    date_pattern = re.compile(r"^\d{4}-\d{2}-\d{2}$")
    sorted_dates = sorted([k for k in user_data.keys() if date_pattern.match(k)])

    total_days = len(sorted_dates)

    now = datetime.now()
    curr_year_str = f"{now.year:04d}"
    curr_month_str = f"{now.year:04d}-{now.month:02d}"

    this_year_days = sum(1 for d in sorted_dates if d.startswith(curr_year_str))
    this_month_days = sum(1 for d in sorted_dates if d.startswith(curr_month_str))

    latest_workout_date = sorted_dates[-1] if sorted_dates else "N/A"
    latest_workout_day = user_data[latest_workout_date].get("day", "N/A") if sorted_dates else "N/A"

    training_sessions = []
    for d_str in sorted_dates:
        day_data = user_data[d_str]
        v = day_data.get("day")
        if isinstance(v, int):
            exercises = {ex_id for ex_id, val in day_data.items() if isinstance(val, Log)}
            training_sessions.append({
                "date": datetime.strptime(d_str, "%Y-%m-%d"),
                "date_str": d_str,
                "day": v,
                "exercises": exercises
            })

    current_split_weeks = 0.0
    current_split_start = "N/A"
    cycle_length = None
    split_days_exercises: Dict[int, List[str]] = {}
    split_sessions_details: List[Dict[str, Any]] = []

    if training_sessions:
        # Detect cycle length for current split
        N, _ = detect_cycle(user_data)
        cycle_length = N

        # Build reference map from latest sessions of this block
        ref_map: Dict[int, Set[str]] = {}
        i = len(training_sessions) - 1
        scan_idx = i
        detected_days = []
        while scan_idx >= 0:
            s = training_sessions[scan_idx]
            d = s["day"]
            if d not in ref_map:
                ref_map[d] = s["exercises"]
                detected_days.append(d)
            else:
                if d in detected_days:
                    break
            scan_idx -= 1

        def jaccard_similarity(set1: Set[str], set2: Set[str]) -> float:
            if not set1 or not set2:
                return 0.0
            return len(set1.intersection(set2)) / len(set1.union(set2))

        split_start_idx = i
        while i >= 0:
            s = training_sessions[i]
            d_str = s["date_str"]
            if d_str in deload_dates:
                # Stop if we hit a deload session
                break
            d = s["day"]
            if d not in ref_map:
                break
            similarity = jaccard_similarity(s["exercises"], ref_map[d])
            if similarity < 0.50:
                break
            split_start_idx = i
            i -= 1

        split_start_session = training_sessions[split_start_idx]
        split_end_session = training_sessions[-1]

        duration_days = (split_end_session["date"] - split_start_session["date"]).days
        current_split_weeks = max(0.0, duration_days / 7.0)
        current_split_start = split_start_session["date_str"]

        # Populate exercise structure and sessions details for the GUI detail popup
        from core.standards import EXERCISE_STANDARDS
        id_to_name = {slug: info.get("name", slug) for slug, info in EXERCISE_STANDARDS.items()}

        raw_split_days_ex: Dict[int, Set[str]] = {}
        for s in training_sessions[split_start_idx:]:
            d = s["day"]
            raw_split_days_ex.setdefault(d, set()).update(s["exercises"])

        for d, ex_set in raw_split_days_ex.items():
            split_days_exercises[d] = sorted([id_to_name.get(ex, ex) for ex in ex_set])

        split_sessions_details = [
            {
                "date": s["date_str"],
                "date_str": s["date_str"],
                "day": s["day"],
                "exercises": sorted([id_to_name.get(ex, ex) for ex in s["exercises"]]),
            }
            for s in training_sessions[split_start_idx:]
        ]

    return {
        "total_days": total_days,
        "this_year_days": this_year_days,
        "this_month_days": this_month_days,
        "current_split_weeks": current_split_weeks,
        "current_split_start": current_split_start,
        "cycle_length": cycle_length,
        "latest_workout_date": latest_workout_date,
        "latest_workout_day": latest_workout_day,
        "split_days_exercises": split_days_exercises,
        "split_sessions_dates": split_sessions_details,
        "split_sessions_details": split_sessions_details,
    }

