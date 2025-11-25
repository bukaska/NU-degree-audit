from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from transcript_parser import Course, Transcript

GRADE_ORDER = [
    "F",
    "D-",
    "D",
    "D+",
    "C-",
    "C",
    "C+",
    "B-",
    "B",
    "B+",
    "A-",
    "A",
]
GRADE_RANK = {g: i for i, g in enumerate(GRADE_ORDER)}


@dataclass
class Requirement:
    course_id: str
    course_code: str
    course_name: str
    credits_need: float
    min_grade: str
    comments: str
    options: List[str]
    except_list: str


@dataclass
class RequirementResult:
    requirement: Requirement
    status: str  # "Satisfied" or "Pending"
    used_courses: List[str]  # strings with course code and credits consumed
    credits_applied: float
    credits_remaining: float
    note: str


def normalize_grade(grade: str) -> str:
    cleaned = grade.strip().upper()
    if cleaned in {"PASS", "FAIL", "P", "F"}:
        return "PASS" if cleaned in {"PASS", "P"} else "FAIL"
    cleaned = re.sub(r"[^A-Z+-]", "", cleaned)
    return cleaned or grade.upper()


def format_credit(value) -> str:
    """Render credits without trailing .0 for whole numbers."""
    if value is None:
        return ""
    try:
        v = float(value)
    except Exception:
        return str(value)
    if abs(v - round(v)) < 1e-9:
        return str(int(round(v)))
    return f"{v:.2f}".rstrip("0").rstrip(".")


def grade_meets(grade: str, min_grade: str) -> bool:
    g = normalize_grade(grade)
    req = normalize_grade(min_grade or "D")

    # Handle PASS/FAIL semantics.
    if g == "PASS":
        # Passing counts for any min grade threshold.
        return True
    if g == "FAIL":
        return False
    if req == "PASS":
        # Only explicit pass or letter at/above D counts.
        if g in {"PASS", "FAIL"}:
            return g == "PASS"
        req = "D"
    if g not in GRADE_RANK or req not in GRADE_RANK:
        # Fall back to direct equality if we cannot rank
        return g == req
    return GRADE_RANK[g] >= GRADE_RANK[req]


def load_requirements(path: Path) -> List[Requirement]:
    rows: List[Requirement] = []
    with path.open(newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for raw in reader:
            lowered = {k.lower(): v for k, v in raw.items()}
            course_code = (lowered.get("course_code") or "").strip()
            if not course_code:
                continue
            option_cols = [k for k in raw.keys() if k and k.lower().startswith("option")]
            option_cols.sort(key=lambda c: int("".join(filter(str.isdigit, c)) or 0))
            options = [(raw.get(col) or "").strip() for col in option_cols if (raw.get(col) or "").strip()]
            rows.append(
                Requirement(
                    course_id=(lowered.get("course_id") or "").strip(),
                    course_code=course_code,
                    course_name=(lowered.get("course_name") or "").strip(),
                    credits_need=float(lowered.get("credits_need") or 0) if lowered.get("credits_need") else 0.0,
                    min_grade=(lowered.get("grade") or "D").strip(),
                    comments=(lowered.get("comments") or "").strip(),
                    options=options,
                    except_list=(lowered.get("except") or "").strip(),
                )
            )
    return rows


def _normalized_code(code: str) -> str:
    return re.sub(r"\s+", " ", code.strip().upper())


def _parse_course_parts(code: str) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """Return (dept, number, suffix) or (None, None, None) if it doesn't look like a code."""
    m = re.match(r"^([A-Z]+)\s*(\d{3}|XXX|X{3}|[0-9]XX)\s*([A-Z]*)$", _normalized_code(code))
    if not m:
        return None, None, None
    return m.group(1), m.group(2), m.group(3)


def course_matches_pattern(course_code: str, pattern: str) -> bool:
    pat_dept, pat_num, pat_suffix = _parse_course_parts(pattern)
    if not pat_dept or not pat_num:
        return False
    if pat_dept == "ANY":
        return True

    for part in course_code.split("/"):
        course_dept, course_num, course_suffix = _parse_course_parts(part.strip())
        if not course_dept or not course_num:
            continue
        if course_dept != pat_dept:
            continue

        # Exact numeric course
        if pat_num.isdigit() and len(pat_num) == 3:
            if course_num != pat_num:
                continue
            if pat_suffix:
                if course_suffix == pat_suffix:
                    return True
            else:
                if course_suffix == pat_suffix or not course_suffix:
                    return True
            continue

        # Department-wide buckets
        if pat_num in {"XXX", "X{3}"}:
            return True

        # Level buckets like 3XX / 4XX
        if pat_num.endswith("XX") and pat_num[0].isdigit():
            level = int(pat_num[0])
            if course_num and course_num.isdigit() and int(course_num[0]) == level:
                return True

    return False


def _split_alternative_group(cell: str) -> List[str]:
    """Split a requirement cell into AND components, preserving slash-separated aliases."""
    return [part.strip() for part in cell.split(",") if part.strip()]


def _candidate_courses(
    courses: List[Course],
    remaining: List[float],
    blocked_indices: set,
    pattern: str,
    min_grade: str,
    prefer_latest: bool = True,
) -> List[int]:
    candidates: List[int] = []
    for idx, course in enumerate(courses):
        if idx in blocked_indices:
            continue
        if remaining[idx] <= 0:
            continue
        if not grade_meets(course.grade, min_grade):
            continue
        if course_matches_pattern(course.code, pattern):
            candidates.append(idx)
    candidates.sort(reverse=prefer_latest)
    return candidates


def _match_group(
    courses: List[Course],
    remaining: List[float],
    used_indices: set,
    patterns: Sequence[str],
    credits_needed: float,
    min_grade: str,
) -> Tuple[bool, List[Tuple[int, float]], float, str]:
    """Try to satisfy an AND-group of patterns, consuming courses if successful."""
    temp_used: List[Tuple[int, float]] = []
    total_credits = 0.0
    patterns = list(patterns)

    def _is_bucket(p: str) -> bool:
        up = p.strip().upper()
        return "XX" in up or "XXX" in up

    # Bucket requirement like BIOL 3XX 18 credits: single pattern with XX and credit need.
    if len(patterns) == 1 and ("XX" in patterns[0] or "XXX" in patterns[0]) and credits_needed > 0:
        pat = patterns[0]
        candidates = _candidate_courses(
            courses,
            remaining,
            used_indices,
            pat,
            min_grade,
            prefer_latest=not pat.strip().upper().startswith("ANY"),
        )
        for idx in candidates:
            available = remaining[idx]
            consume = min(available, credits_needed - total_credits)
            if consume <= 0:
                continue
            temp_used.append((idx, consume))
            total_credits += consume
            if total_credits >= credits_needed:
                break
        if total_credits >= credits_needed:
            return True, temp_used, total_credits, ""
        return False, temp_used, total_credits, "Not enough credits in bucket"

    # Multi-pattern bucket (OR across patterns) e.g., "SOC XXX, ECON XXX, ANT XXX" with a credit target.
    if credits_needed > 0 and all(_is_bucket(pat) for pat in patterns):
        seen = set()
        combined_candidates: List[int] = []
        for pat in patterns:
            cand = _candidate_courses(
                courses,
                remaining,
                used_indices,
                pat,
                min_grade,
                prefer_latest=not pat.strip().upper().startswith("ANY"),
            )
            for idx in cand:
                if idx not in seen:
                    seen.add(idx)
                    combined_candidates.append(idx)
        for idx in combined_candidates:
            available = remaining[idx]
            consume = min(available, credits_needed - total_credits)
            if consume <= 0:
                continue
            temp_used.append((idx, consume))
            total_credits += consume
            if total_credits >= credits_needed:
                break
        if total_credits >= credits_needed:
            return True, temp_used, total_credits, ""
        return False, temp_used, total_credits, "Not enough credits in bucket"

    # Standard AND group
    for pat in patterns:
        # Handle slash-separated aliases (OR within a component)
        aliases = [p.strip() for p in pat.split("/") if p.strip()]
        matched_idx: Optional[int] = None
        for alias in aliases:
            cand = _candidate_courses(
                courses,
                remaining,
                used_indices.union({idx for idx, _ in temp_used}),
                alias,
                min_grade,
                prefer_latest=not alias.strip().upper().startswith("ANY"),
            )
            if cand:
                matched_idx = cand[0]
                break
        if matched_idx is None:
            return False, [], total_credits, f"Missing {pat}"
        available = remaining[matched_idx]
        consume = min(available, credits_needed - total_credits) if credits_needed > 0 else available
        temp_used.append((matched_idx, consume))
        total_credits += consume

    # If credits_needed is specified for fixed-course groups, ensure threshold.
    if credits_needed and total_credits < credits_needed:
        return False, [], total_credits, "Insufficient credits"

    return True, temp_used, total_credits, ""


def audit_transcript(transcript: Transcript, requirements: List[Requirement], expected_major: str) -> List[RequirementResult]:
    primary_major = transcript.metadata.get("Primary major", "").lower()
    if expected_major.lower() not in primary_major:
        raise ValueError(f"Transcript major '{primary_major}' does not match expected '{expected_major}'.")

    def pattern_priority(pattern: str) -> Tuple[int, int]:
        pat = pattern.strip().upper()
        if pat.startswith("ANY"):
            return (1, 0)
        return (0, 0)

    def requirement_priority(req: Requirement, original_index: int) -> Tuple[int, int, int]:
        primary_source = req.options[0] if req.options else req.course_code
        primary_patterns = _split_alternative_group(primary_source) if primary_source else []
        primary = primary_patterns[0] if primary_patterns else ""
        pri = pattern_priority(primary)
        return (pri[0], pri[1], original_index)

    ordered_reqs = [r for r in requirements if r.course_code.strip()]  # keep only with course codes
    ordered_reqs = [
        r
        for _, r in sorted(
            [(requirement_priority(r, idx), r) for idx, r in enumerate(ordered_reqs)],
            key=lambda x: x[0],
        )
    ]

    # Keep only last attempt per course code.
    all_courses: List[Course] = []
    for sem in transcript.semesters:
        all_courses.extend(sem.courses)
    latest_index: Dict[str, int] = {}
    for idx, course in enumerate(all_courses):
        latest_index[_normalized_code(course.code)] = idx
    courses: List[Course] = [c for idx, c in enumerate(all_courses) if latest_index[_normalized_code(c.code)] == idx]

    remaining_credits = [c.credits for c in courses]
    used_indices: set = set()
    results: List[RequirementResult] = []

    for req in ordered_reqs:
        # Build alternatives. For credit buckets with only bucket-style patterns, pool them into one OR-bucket.
        options_split = [_split_alternative_group(opt) for opt in req.options] if req.options else []
        def is_bucket_pattern(pat: str) -> bool:
            up = pat.upper()
            return "XX" in up or "XXX" in up
        if req.credits_need > 0 and options_split and all(is_bucket_pattern(p) for group in options_split for p in group):
            alternatives: List[List[str]] = [[p for group in options_split for p in group]]
        else:
            alternatives = options_split if options_split else []
            if not alternatives and req.course_code:
                alternatives.append(_split_alternative_group(req.course_code))

        matched = False
        best_used: List[Tuple[int, float]] = []
        credits_applied = 0.0
        best_partial_used: List[Tuple[int, float]] = []
        best_partial_credits = 0.0
        note = ""
        is_any_bucket = req.course_code.strip().upper().startswith("ANY")

        for alt in alternatives:
            ok, temp_used, creds, alt_note = _match_group(
                courses,
                remaining_credits,
                used_indices,
                alt,
                req.credits_need,
                req.min_grade,
            )
            if ok:
                matched = True
                best_used = temp_used
                credits_applied = creds
                note = "Satisfied via option" if alt != alternatives[0] else ""
                break
            else:
                if creds > best_partial_credits:
                    best_partial_credits = creds
                    best_partial_used = temp_used
                if not note:
                    note = alt_note

        if matched:
            for idx, consume in best_used:
                remaining_credits[idx] -= consume
                if remaining_credits[idx] <= 0:
                    used_indices.add(idx)
            status = "Satisfied"
            credits_remaining = max(req.credits_need - credits_applied, 0.0)
        else:
            status = "Pending"
            credits_applied = best_partial_credits
            best_used = best_partial_used
            credits_remaining = max(req.credits_need - credits_applied, 0.0)
            for idx, consume in best_used:
                remaining_credits[idx] -= consume
                if remaining_credits[idx] <= 0:
                    used_indices.add(idx)

        used_codes = [f"{courses[i].code} ({format_credit(consumed)} credits)" for i, consumed in best_used]
        results.append(
            RequirementResult(
                requirement=req,
                status=status,
                used_courses=used_codes,
                credits_applied=credits_applied,
                credits_remaining=credits_remaining,
                note=note,
            )
        )

    return results


def write_audit_csv(results: Iterable[RequirementResult], path: Path) -> None:
    fieldnames = [
        "course_code",
        "course_name",
        "credits_required",
        "min_grade",
        "status",
        "used_courses",
        "credits_applied",
        "credits_remaining",
        "note",
    ]
    status_order = {"Satisfied": 0, "Pending": 1}
    ordered = sorted(
        enumerate(results),
        key=lambda pair: (status_order.get(pair[1].status, 99), pair[0]),
    )
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for _, res in ordered:
            writer.writerow(
                {
                    "course_code": res.requirement.course_code,
                    "course_name": res.requirement.course_name,
                    "credits_required": res.requirement.credits_need,
                    "min_grade": res.requirement.min_grade,
                    "status": res.status,
                    "used_courses": "; ".join(res.used_courses),
                    "credits_applied": res.credits_applied,
                    "credits_remaining": res.credits_remaining,
                    "note": res.note or res.requirement.comments,
                }
            )


def audit_results_to_csv_string(results: Iterable[RequirementResult]) -> str:
    """Serialize audit results to a CSV string (same ordering as write_audit_csv)."""
    fieldnames = [
        "course_code",
        "course_name",
        "credits_required",
        "min_grade",
        "status",
        "used_courses",
        "credits_applied",
        "credits_remaining",
        "note",
    ]
    status_order = {"Satisfied": 0, "Pending": 1}
    ordered = sorted(
        enumerate(results),
        key=lambda pair: (status_order.get(pair[1].status, 99), pair[0]),
    )
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fieldnames)
    writer.writeheader()
    for _, res in ordered:
        writer.writerow(
            {
                "course_code": res.requirement.course_code,
                "course_name": res.requirement.course_name,
                "credits_required": format_credit(res.requirement.credits_need),
                "min_grade": res.requirement.min_grade,
                "status": res.status,
                "used_courses": "; ".join(res.used_courses),
                "credits_applied": format_credit(res.credits_applied),
                "credits_remaining": format_credit(res.credits_remaining),
                "note": res.note or res.requirement.comments,
            }
        )
    return buf.getvalue()
