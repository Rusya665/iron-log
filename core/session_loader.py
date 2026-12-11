"""Recursive loader and merger for linked multi-folder sessions.py chains."""

import importlib
import importlib.util
import os
import re
import sys
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Set, Tuple

from core.models import Exercise

_DATE_KEY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_BLOCK_DATE_RE = re.compile(r'^\s*"(\d{4}-\d{2}-\d{2})"\s*:\s*\{')
_DELOAD_RE = re.compile(r"#.*deload", re.IGNORECASE)


@dataclass
class LoadedSessionChain:
    """Resolved multi-file sessions.py chain with separated head and merged views."""

    head_file: str
    head_module: Any
    ordered_files: List[str]
    head_user_data: Dict[str, Any]
    head_bodymass_log: Dict[str, Any]
    merged_user_data: Dict[str, Any]
    merged_bodymass_log: Dict[str, Any]
    merged_exercise_registry: List[Exercise]
    merged_clinical_history: Dict[str, Any]
    owner: str
    sex: str

    def get_scoped_bodymass_log(self) -> Dict[str, Any]:
        """
        Return body mass entries scoped to the active head folder's date range.

        If head_user_data has workouts but no bodymass entry exists on or before
        the earliest head workout date, carry forward the latest ancestor mass
        entry at that earliest date so strength standards remain accurate.

        :return: Sorted body mass dictionary scoped to the head folder.
        """
        head_dates = [k for k in self.head_user_data.keys() if _DATE_KEY_RE.match(str(k))]
        if not head_dates:
            return dict(self.merged_bodymass_log)

        min_head_date = min(head_dates)
        scoped: Dict[str, Any] = {
            d: v for d, v in self.merged_bodymass_log.items() if str(d) >= min_head_date
        }

        has_prior_or_equal = any(str(d) <= min_head_date for d in scoped.keys())
        if not has_prior_or_equal:
            prior_dates = sorted(
                d for d in self.merged_bodymass_log.keys() if str(d) <= min_head_date
            )
            for d in reversed(prior_dates):
                entry = self.merged_bodymass_log[d]
                mass_val = (
                    entry
                    if isinstance(entry, (int, float))
                    else (entry.get("mass") or entry.get("weight") if isinstance(entry, dict) else None)
                )
                if mass_val is not None and float(mass_val) > 0:
                    scoped[min_head_date] = float(mass_val)
                    break

        return {d: scoped[d] for d in sorted(scoped.keys())}


def _resolve_sessions_file_path(sessions_path_or_dir: str) -> str:
    cleaned = str(sessions_path_or_dir).strip(" '\"")
    if os.path.isdir(cleaned) or (not cleaned.lower().endswith(".py") and not os.path.isfile(cleaned)):
        return os.path.join(cleaned, "sessions.py")
    return cleaned


def _exec_sessions_module(file_path: str, module_name: str) -> Any:
    sessions_dir = os.path.dirname(os.path.abspath(file_path))
    if sessions_dir and sessions_dir not in sys.path:
        sys.path.insert(0, sessions_dir)

    importlib.invalidate_caches()
    spec = importlib.util.spec_from_file_location(module_name, file_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not create module spec for {file_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    try:
        spec.loader.exec_module(mod)
        return mod
    except Exception:
        sys.modules.pop(module_name, None)
        raise


def _extract_positive_mass(entry: Any) -> Optional[float]:
    if isinstance(entry, (int, float)):
        return float(entry) if float(entry) > 0 else None
    if isinstance(entry, dict):
        val = entry.get("mass") if entry.get("mass") is not None else entry.get("weight")
        if isinstance(val, (int, float)) and float(val) > 0:
            return float(val)
    return None


def load_session_chain(sessions_path_or_dir: str) -> LoadedSessionChain:
    """
    Load a sessions.py file and recursively resolve any LINKED_SESSIONS ancestors.

    :param sessions_path_or_dir: Path to head sessions.py or its parent directory.
    :return: LoadedSessionChain with ordered files, head dictionaries, and merged views.
    :raises FileNotFoundError: If head or any linked sessions.py does not exist.
    :raises ValueError: If duplicate workout dates exist across distinct files.
    """
    head_file = _resolve_sessions_file_path(sessions_path_or_dir)
    if not os.path.exists(head_file):
        raise FileNotFoundError(f"sessions.py not found at {head_file}")

    visited_realpaths: Set[str] = set()
    visiting_stack: Set[str] = set()
    loaded_modules: List[Tuple[str, Any]] = []

    def _visit(file_path: str, parent_file: Optional[str]) -> None:
        real = os.path.realpath(file_path)
        if real in visiting_stack or real in visited_realpaths:
            return
        if not os.path.exists(file_path):
            if parent_file:
                raise FileNotFoundError(
                    f"Linked sessions.py not found: {file_path} (referenced from {parent_file})"
                )
            raise FileNotFoundError(f"sessions.py not found at {file_path}")

        visiting_stack.add(real)
        try:
            synth_name = f"_ironlog_sessions_{len(loaded_modules)}_{abs(hash(real))}"
            mod = _exec_sessions_module(file_path, synth_name)
            linked = getattr(mod, "LINKED_SESSIONS", []) or []
            if isinstance(linked, (str, bytes)):
                linked = [linked]
            base_dir = os.path.dirname(os.path.abspath(file_path))
            for rel_or_abs in linked:
                raw_target = str(rel_or_abs).strip(" '\"")
                target = (
                    raw_target
                    if os.path.isabs(raw_target)
                    else os.path.normpath(os.path.join(base_dir, raw_target))
                )
                if os.path.isdir(target) or (
                    not target.lower().endswith(".py") and not os.path.isfile(target)
                ):
                    target = os.path.join(target, "sessions.py")
                _visit(target, file_path)
        finally:
            visiting_stack.discard(real)

        visited_realpaths.add(real)
        loaded_modules.append((file_path, mod))

    _visit(head_file, None)

    ordered_files = [fp for fp, _ in loaded_modules]
    head_path, head_mod = loaded_modules[-1]
    sys.modules["sessions"] = head_mod

    merged_user_data: Dict[str, Any] = {}
    date_owner: Dict[str, str] = {}
    merged_bodymass: Dict[str, Any] = {}
    merged_registry: List[Exercise] = []
    seen_ex_ids: Set[str] = set()
    merged_clinical: Dict[str, Any] = {}

    for fp, mod in loaded_modules:
        u_data = getattr(mod, "USER_DATA", {}) or {}
        for d_key, val in u_data.items():
            if d_key in date_owner:
                raise ValueError(
                    f"Duplicate workout date '{d_key}' in both {date_owner[d_key]} and {fp}"
                )
            date_owner[d_key] = fp
            merged_user_data[d_key] = val

        bm_data = getattr(mod, "BODYMASS_LOG", {}) or {}
        for d_key, entry in bm_data.items():
            if d_key in merged_bodymass:
                existing_pos = _extract_positive_mass(merged_bodymass[d_key])
                incoming_pos = _extract_positive_mass(entry)
                if incoming_pos is None and existing_pos is not None:
                    continue
            merged_bodymass[d_key] = entry

        reg = getattr(mod, "EXERCISE_REGISTRY", []) or []
        for ex in reg:
            if isinstance(ex, Exercise) and ex.id not in seen_ex_ids:
                seen_ex_ids.add(ex.id)
                merged_registry.append(ex)

        clin = getattr(mod, "CLINICAL_HISTORY", {}) or {}
        if isinstance(clin, dict):
            merged_clinical.update(clin)

    sorted_user_data = {d: merged_user_data[d] for d in sorted(merged_user_data.keys())}
    sorted_bodymass = {d: merged_bodymass[d] for d in sorted(merged_bodymass.keys())}

    head_user_data = dict(getattr(head_mod, "USER_DATA", {}) or {})
    head_bodymass_log = dict(getattr(head_mod, "BODYMASS_LOG", {}) or {})
    owner = getattr(head_mod, "SESSIONS_OWNER", "N/A")
    sex = getattr(head_mod, "USER_SEX", "male")

    return LoadedSessionChain(
        head_file=head_path,
        head_module=head_mod,
        ordered_files=ordered_files,
        head_user_data=head_user_data,
        head_bodymass_log=head_bodymass_log,
        merged_user_data=sorted_user_data,
        merged_bodymass_log=sorted_bodymass,
        merged_exercise_registry=merged_registry,
        merged_clinical_history=merged_clinical,
        owner=owner,
        sex=sex,
    )


def get_deload_dates_for_file(sessions_file_path: str) -> Set[str]:
    """
    Scan a single sessions.py file for dates of sessions containing deload comments.

    :param sessions_file_path: Path to sessions.py file.
    :return: Set of date strings (YYYY-MM-DD).
    """
    if not sessions_file_path or not os.path.exists(sessions_file_path):
        return set()

    deload_dates: Set[str] = set()
    current_date: Optional[str] = None
    try:
        with open(sessions_file_path, "r", encoding="utf-8") as f:
            for line in f:
                match = _BLOCK_DATE_RE.match(line)
                if match:
                    current_date = match.group(1)
                    if _DELOAD_RE.search(line):
                        deload_dates.add(current_date)
                elif current_date:
                    if _DELOAD_RE.search(line):
                        deload_dates.add(current_date)
                    if line.strip() in ("},", "}"):
                        current_date = None
    except Exception:
        pass
    return deload_dates


def get_chain_deload_dates(ordered_files: List[str]) -> Set[str]:
    """
    Compute union of deload workout dates across all files in a session chain.

    :param ordered_files: Ordered list of sessions.py paths.
    :return: Combined set of deload date strings.
    """
    combined: Set[str] = set()
    for fp in ordered_files:
        combined.update(get_deload_dates_for_file(fp))
    return combined


def extract_chain_comments(ordered_files: List[str]) -> Dict[str, Dict[str, str]]:
    """
    Parse inline exercise comments across all sessions.py files in a chain.

    :param ordered_files: Ordered list of sessions.py paths (oldest to head).
    :return: Nested mapping {date_str: {var_name: comment_text}}.
    """
    comments_by_date_ex: Dict[str, Dict[str, str]] = {}
    log_var_re = re.compile(r'(?:["\']([^"\']+)["\']|([a-zA-Z_]\w*))\s*:\s*Log\(')

    for fp in ordered_files:
        if not fp or not os.path.exists(fp):
            continue
        with open(fp, "r", encoding="utf-8", errors="ignore") as f:
            current_date: Optional[str] = None
            for line in f:
                match = _BLOCK_DATE_RE.match(line)
                if match:
                    current_date = match.group(1)
                    continue
                if current_date:
                    line_clean = line.strip()
                    if "#" in line_clean:
                        code_part, comment_part = line_clean.split("#", 1)
                        comment_text = comment_part.strip().strip('"').strip("'")
                        m = log_var_re.search(code_part)
                        if m and comment_text:
                            var_key = m.group(1) or m.group(2)
                            comments_by_date_ex.setdefault(current_date, {})[var_key] = comment_text
                    if line_clean in ("},", "}"):
                        current_date = None

    return comments_by_date_ex
