"""Copy the driving-theory questions (licence B) into data/lai-xe-b.json and the 60 "điểm liệt"
reference answers into tests/fixtures/diem_liet_60.json. Safe to re-run; it only reads the sources.

Usage: python scripts/import_lai_xe.py [--questions PATH] [--diem-liet-md PATH]

- Questions: data/cau_hoi.json of the dau-ly-thuyet-lai-xe-b repo (600 questions, schema n/ch/liet/de/da/img).
  Only questions without images are kept: the X3 EPUB has no images, and the public repo keeps less content.
- Reference: the vault note 60-cau-diem-liet.md (section B, "**Câu N.** ... → **answer**"). The tests compare
  it with data/lai-xe-b.json, so a wrong answer or a wrong "điểm liệt" flag fails the build of the data.
"""
import argparse
import json
import re
import subprocess
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_QUESTIONS = Path(r"D:\02_Workspace\dau-ly-thuyet-lai-xe-b\data\cau_hoi.json")
DEFAULT_MD = Path(r"D:\01_System_Profiles\My Drive\SoTay\10-Projects\hoc-lai-xe-b\60-cau-diem-liet.md")
OUT_DATA = ROOT / "data" / "lai-xe-b.json"
OUT_REF = ROOT / "tests" / "fixtures" / "diem_liet_60.json"

SOURCE = ("Bộ 600 câu hỏi sát hạch lái xe cơ giới đường bộ, Cục Cảnh sát giao thông, ban hành theo "
          "Công văn 2262/CSGT-P5 ngày 07/5/2025 (áp dụng từ 01/6/2025). Đáp án đúng = phần gạch chân. "
          "Danh sách 60 câu điểm liệt: Phụ lục III Công văn 2262. Nội dung thuộc Cục CSGT, không thuộc giấy phép MIT.")
MD_LINE = re.compile(r"^- \*\*Câu (\d+)\.\*\* .*?→ \*\*(.+?)\*\*")


def parse_md(text):
    """Return [{"n": int, "answer": str}] from section B of the note, in file order."""
    return [{"n": int(m.group(1)), "answer": m.group(2).strip()}
            for m in map(MD_LINE.match, text.splitlines()) if m]


def _commit(path):
    try:
        r = subprocess.run(["git", "-C", str(path.parent), "log", "-1", "--format=%h %cs", "--", path.name],
                           capture_output=True, text=True, encoding="utf-8")
        return r.stdout.strip() or None
    except OSError:
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--questions", type=Path, default=DEFAULT_QUESTIONS)
    ap.add_argument("--diem-liet-md", type=Path, default=DEFAULT_MD)
    args = ap.parse_args()

    allq = json.loads(args.questions.read_text(encoding="utf-8"))
    kept = [{k: q[k] for k in ("n", "ch", "liet", "de", "da")} for q in allq if not q["img"]]
    meta = {"nguon": SOURCE, "chep_tu": "dau-ly-thuyet-lai-xe-b/data/cau_hoi.json",
            "commit_nguon": _commit(args.questions), "ngay_chep": date.today().isoformat(),
            "so_cau_goc": len(allq), "so_cau": len(kept), "loc": "chỉ câu không có hình"}
    lines = ",\n".join(json.dumps(q, ensure_ascii=False) for q in kept)
    OUT_DATA.write_text('{"meta": %s,\n"questions": [\n%s\n]}\n' % (json.dumps(meta, ensure_ascii=False), lines),
                        encoding="utf-8")

    ref = parse_md(args.diem_liet_md.read_text(encoding="utf-8"))
    OUT_REF.write_text(json.dumps({
        "nguon": "Vault SoTay 10-Projects/hoc-lai-xe-b/60-cau-diem-liet.md, mục B (trích từ PDF 600 câu "
                 "của Cục CSGT, đối chiếu 2 bản, 60/60 khớp; danh sách số câu theo Phụ lục III Công văn 2262).",
        "ngay_chep": date.today().isoformat(), "cau": ref}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print("questions: %d of %d kept (%d diem liet); reference: %d"
          % (len(kept), len(allq), sum(q["liet"] for q in kept), len(ref)))


if __name__ == "__main__":
    main()
