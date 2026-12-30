"""Make an invented study and the record of an invented session about it, to try jaehyeon on.

    python examples/make_session.py demo
    jaehyeon build demo/session.jsonl -o demo-again
    jaehyeon verify demo-again --run
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
from session import Session  # noqa: E402

if len(sys.argv) != 2 or Path(sys.argv[1]).exists():
    raise SystemExit("usage: python examples/make_session.py NEW_FOLDER")
folder = Path(sys.argv[1]).resolve()
folder.mkdir(parents=True)

s = Session(folder, {"visits.csv": "id,arm,change\n1,A,6\n2,A,8.5\n3,A,999\n4,B,4\n5,B,5\n"})
# First try: 999 is a code for "missing", so the mean of A is wrong.
s.inline("import csv\nrows = list(csv.DictReader(open('visits.csv')))\nfor arm in 'AB':\n    xs = [float(r['change']) for r in rows if r['arm'] == arm]\n    print(arm, round(sum(xs) / len(xs), 2))")
s.write("clean.py", "rows = open('visits.csv').read().splitlines()\nopen('clean.csv', 'w').write('\\n'.join(r for r in rows if '999' not in r) + '\\n')\n")
s.script("clean.py")
s.write(
    "means.py",
    "import csv\nrows = list(csv.DictReader(open('clean.csv')))\nfor arm in 'AB':\n"
    "    xs = [float(r['chnage']) for r in rows if r['arm'] == arm]\n    print(arm, f'{sum(xs) / len(xs):.2f}')\n",
)
s.script("means.py")  # stops: a typing error in the column name
s.edit("means.py", "chnage", "change")
s.script("means.py")
s.edit("means.py", "import csv\n", "import csv\nout = open('means.csv', 'w')\n")
s.edit("means.py", "    print(", "    print(arm, f'{sum(xs) / len(xs):.2f}', sep=',', file=out)\n    print(")
s.script("means.py")
s.save("The mean change is 7.25 in arm A and 4.50 in arm B. The table is in means.csv.")
print(f"made {folder / 'session.jsonl'}")
