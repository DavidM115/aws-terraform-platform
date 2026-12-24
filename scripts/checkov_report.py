import json
import sys
from pathlib import Path


def load(path):
    with Path(path).open("r", encoding="utf-8") as file:
        data = json.load(file)
    return data[0] if isinstance(data, list) else data


def failed_rows(report):
    rows = []
    for check in report["results"]["failed_checks"]:
        start, end = check["file_line_range"]
        rows.append(
            [check["check_id"], check["resource"], check["file_path"], f"{start}-{end}"]
        )
    return rows


def skipped_rows(report):
    rows = []
    for check in report["results"].get("skipped_checks", []):
        reason = check["check_result"].get("suppress_comment") or "(no reason)"
        rows.append([check["check_id"], check["resource"], check["file_path"], reason])
    return rows


def to_table(headers, rows):
    if not rows:
        return "_none_"
    lines = ["| " + " | ".join(headers) + " |", "|" + " --- |" * len(headers)]
    for row in rows:
        lines.append("| " + " | ".join(str(cell) for cell in row) + " |")
    return "\n".join(lines)


def main():
    if len(sys.argv) != 2:
        sys.exit("Usage: python scripts/checkov_report.py checkov.json")

    report = load(sys.argv[1])

    print("## Failed\n")
    print(to_table(["Check ID", "Resource", "File", "Lines"], failed_rows(report)))

    print("\n## Skipped\n")
    print(to_table(["Check ID", "Resource", "File", "Reason"], skipped_rows(report)))


if __name__ == "__main__":
    main()
