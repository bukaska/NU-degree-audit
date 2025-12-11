import argparse
import json
from pathlib import Path
import sys

from transcript_parser import (
    parse_transcript,
    transcript_courses_rows,
    transcript_to_dict,
)
from degree_audit import (
    audit_transcript,
    load_requirements,
    write_audit_csv,
    compute_credit_summary,
    discover_requirements_by_year,
    requirement_for_major_year,
)


REQ_CATALOG = discover_requirements_by_year()
DEFAULT_YEAR = sorted(REQ_CATALOG.keys())[-1] if REQ_CATALOG else ""
DEFAULT_MAJOR_NAME = next(iter(REQ_CATALOG.get(DEFAULT_YEAR, {})), "")
DEFAULT_REQ_PATH = REQ_CATALOG.get(DEFAULT_YEAR, {}).get(DEFAULT_MAJOR_NAME)


def main() -> None:
    parser = argparse.ArgumentParser(description="Parse a student transcript PDF.")
    parser.add_argument("pdf", nargs="?", default="student_transcript-6.pdf", help="Transcript PDF to parse")
    parser.add_argument(
        "--format",
        choices=["json", "csv", "audit"],
        default="json",
        help="Output format: json (parsed transcript), csv (course rows), audit (degree audit CSV).",
    )
    parser.add_argument(
        "--output",
        "-o",
        help="Optional output path. For CSV defaults to transcript.csv; for audit defaults to audit_results.csv; JSON prints to stdout unless set.",
    )
    parser.add_argument(
        "--requirements",
        help="Path to degree requirements CSV for audit mode. If omitted, selects by --major and --year.",
    )
    parser.add_argument(
        "--year",
        default=DEFAULT_YEAR,
        help="Admission year used to pick the requirement table (audit mode). Ignored if --requirements is set.",
    )
    parser.add_argument(
        "--major",
        default=DEFAULT_MAJOR_NAME,
        help="Major name to choose requirements (audit mode). Ignored if --requirements is set.",
    )
    args = parser.parse_args()

    transcript = parse_transcript(Path(args.pdf))
    has_transfer_credit = any(
        (c.grade or "").strip().upper().replace("*", "") == "TC"
        for sem in transcript.semesters
        for c in sem.courses
    )
    if has_transfer_credit:
        print("Warning: Transfer credit detected. Degree audit results may be incomplete.", file=sys.stderr)

    if args.format == "json":
        payload = json.dumps(transcript_to_dict(transcript), indent=2, ensure_ascii=False)
        if args.output:
            Path(args.output).write_text(payload, encoding="utf-8")
        else:
            print(payload)
        return

    if args.format == "csv":
        rows = transcript_courses_rows(transcript)
        if not rows:
            return
        out_path = Path(args.output or "transcript.csv")
        import csv

        with out_path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(
                f,
                fieldnames=[
                    "semester",
                    "course_code",
                    "course_title",
                    "grade",
                    "credits",
                    "grade_points",
                    "semester_gpa",
                    "semester_credits_enrolled",
                    "semester_credits_earned",
                ],
            )
            writer.writeheader()
            writer.writerows(rows)
        if not args.output:
            print(f"Wrote CSV to {out_path}")
        return

    # Audit mode
    req_path: Path | None = Path(args.requirements) if args.requirements else None
    if req_path is None:
        req_path = requirement_for_major_year(args.major, args.year, REQ_CATALOG)
    if not req_path or not Path(req_path).exists():
        print("Could not locate requirements CSV for the given major/year. Provide --requirements to override.", file=sys.stderr)
        sys.exit(1)

    reqs = load_requirements(Path(req_path), special_dir=Path("requirements/additional_tables"), admission_year=args.year)
    results = audit_transcript(transcript, reqs, expected_major=args.major)
    summary = compute_credit_summary(transcript, reqs, results)
    default_out = f"audit_results_{args.year or 'plan'}.csv"
    out_path = Path(args.output or default_out)
    write_audit_csv(results, out_path, summary=summary)
    if not args.output:
        print(f"Wrote audit CSV to {out_path}")


if __name__ == "__main__":
    main()
