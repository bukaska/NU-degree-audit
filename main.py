import argparse
import json
from pathlib import Path
import sys

from transcript_parser import (
    parse_transcript,
    transcript_courses_rows,
    transcript_to_dict,
)
from degree_audit import audit_transcript, load_requirements, write_audit_csv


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
        default="requirements/Biological sciences.csv",
        help="Path to degree requirements CSV for audit mode.",
    )
    parser.add_argument(
        "--major",
        default="Biological Sciences",
        help="Expected major name to validate against transcript metadata (audit mode).",
    )
    args = parser.parse_args()

    transcript = parse_transcript(Path(args.pdf))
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
    reqs = load_requirements(Path(args.requirements))
    results = audit_transcript(transcript, reqs, expected_major=args.major)
    out_path = Path(args.output or "audit_results1.csv")
    write_audit_csv(results, out_path)
    if not args.output:
        print(f"Wrote audit CSV to {out_path}")


if __name__ == "__main__":
    main()
