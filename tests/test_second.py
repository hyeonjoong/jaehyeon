"""Cases found by a second look: hand edits, copies into folders, subshells. All sessions are invented."""

import json
import os
import sys
import time

import pytest
from session import Session
from test_sessions import go, needs_bash  # noqa: F401

RAW = "id,arm,score\n1,A,10\n2,A,12\n3,A,999\n4,B,20\n5,B,23\n"
CLEAN = """import csv
rows = [r for r in csv.DictReader(open('raw.csv')) if float(r['score']) < 900]
with open('clean.csv', 'w', newline='') as f:
    w = csv.DictWriter(f, ['id', 'arm', 'score'], lineterminator='\\n')
    w.writeheader()
    w.writerows(rows)
"""
MODEL = """import csv, json
rows = list(csv.DictReader(open('clean.csv')))
out = {}
for arm in 'AB':
    xs = [float(r['score']) for r in rows if r['arm'] == arm]
    out[arm] = sum(xs) / len(xs) * 1.0
    print(arm, f'{out[arm]:.2f}')
json.dump(out, open('means.json', 'w'))
"""
FIGURE = """import json
m = json.load(open('means.json'))
open('fig.svg', 'w').write('<svg>' + ''.join(f'<rect height="{v}"/>' for v in m.values()) + '</svg>')
"""
TABLE = """import json
m = json.load(open('means.json'))
open('table.csv', 'w').write('arm,mean\\n' + ''.join(f'{k},{v:.2f}\\n' for k, v in m.items()))
"""


def by_hand(s, name, old, new):
    """A person saves a file in an editor. The session does not see it."""
    s.clock += 300
    p = s.root / name
    text = p.read_text(encoding="utf-8")
    assert text.count(old) == 1
    p.write_text(text.replace(old, new), encoding="utf-8", newline="")
    os.utime(p, (s.clock, s.clock))
    s.clock += 300


def study(tmp_path, edit=""):
    """Five steps: a csv, two scripts, a figure, a table. Means by hand: A (10 + 12) / 2 = 11, B (20 + 23) / 2 = 21.5."""
    s = Session(tmp_path, {"raw.csv": RAW})
    s.write("clean.py", CLEAN)
    s.script("clean.py")
    if edit == "data":
        by_hand(s, "clean.csv", "2,A,12", "2,A,15")
    s.write("model.py", MODEL)
    if edit == "script":
        by_hand(s, "model.py", "* 1.0", "* 1.5")
    s.script("model.py")
    s.write("figure.py", FIGURE)
    s.script("figure.py")
    s.write("table.py", TABLE)
    s.script("table.py")
    if edit == "table":
        by_hand(s, "table.csv", "11.00", "11.80")
    if edit == "after":
        by_hand(s, "model.py", "* 1.0", "* 2.0")
    a, b = {"script": ("16.50", "32.25"), "data": ("12.50", "21.50")}.get(edit, ("11.00", "21.50"))
    return s.save(f"The mean is {a} in arm A and {b} in arm B. See table.csv and fig.svg.")


@pytest.mark.parametrize("edit", ["", "script", "after"])
def test_the_script_that_ran_is_used_whoever_edited_it(tmp_path, go, edit):  # noqa: F811
    out = tmp_path / "again"
    text = go("build", study(tmp_path, edit), "-o", out)[1]
    assert ("The file model.py was changed after step 3 and before step 4 of the session, not by a recorded edit" in text) == (edit == "script")
    code, text = go("verify", out, "--run")
    assert code == 0
    assert "same: table.csv" in text and "same: fig.svg" in text and "different" not in text
    assert f"same: {'16.50' if edit == 'script' else '11.00'} (in the final answer)" in text


@pytest.mark.parametrize(("edit", "name", "step"), [("data", "clean.csv", 1), ("table", "table.csv", 4)])
def test_a_result_changed_by_hand_is_named(tmp_path, go, edit, name, step):  # noqa: F811
    out = tmp_path / "again"
    said = f"The file {name} was changed after step {step} made it, and no step was seen doing that."
    assert said in go("build", study(tmp_path, edit), "-o", out)[1]
    code, text = go("verify", out, "--run")
    assert said in text and f"cannot be compared: {name}" in text
    assert code == (1 if edit == "data" else 0)


def test_a_built_folder_edited_afterwards_is_named(tmp_path, go):  # noqa: F811
    out = tmp_path / "again"
    go("build", study(tmp_path), "-o", out)
    assert "after this folder was made" not in go("verify", out, "--run")[1]
    p = out / "steps/02_model.py"
    p.write_text(p.read_text(encoding="utf-8").replace("* 1.0", "* 2.0"), encoding="utf-8", newline="")
    code, text = go("verify", out, "--run")
    assert code == 1
    assert "steps/02_model.py was changed after this folder was made" in text
    assert "11.00 was 22.00 in the rerun" in text


A = "xs = [int(x) for x in open('raw.csv').read().split()[1:]]\nopen('a.txt', 'w').write(str(sum(xs) / 4))\n"
B = "t = open('%s').read()\nopen('b.txt', 'w').write(t)\nprint('mean', t)\n"


def chain(tmp_path, go, s):  # noqa: F811
    out = tmp_path / "again"
    text = go("build", s.save("The mean is 18.75, see b.txt."), "-o", out)[1]
    assert "May not reproduce" not in text
    assert go("verify", out, "--run")[0] == 0
    return [x["session_step"] for x in json.loads((out / "jaehyeon.json").read_text(encoding="utf-8"))["steps"]]


@needs_bash
@pytest.mark.parametrize("move", ["cp", "mv"])
def test_copy_into_a_folder_named_without_a_slash(tmp_path, go, move):  # noqa: F811
    s = Session(tmp_path, {"raw.csv": "x\n10\n20\n45\n"})
    s.write("a.py", A)
    s.write("b.py", B % "out/a.txt")
    s.shell(f"python3 a.py && mkdir -p out && {move} a.txt out")
    s.script("b.py")
    assert chain(tmp_path, go, s) == [3, 4]


@needs_bash
def test_a_file_moved_away_by_a_later_step_is_not_called_missing(tmp_path, go):  # noqa: F811
    s = Session(tmp_path, {"raw.csv": "x\n10\n20\n45\n"})
    s.write("a.py", A)
    s.write("b.py", B % "out/a.txt")
    s.script("a.py")
    s.shell("mkdir -p out && mv a.txt out")
    s.script("b.py")
    assert chain(tmp_path, go, s) == [3, 4, 5]


def test_shutil_copy_into_a_folder(tmp_path, go):  # noqa: F811
    s = Session(tmp_path, {"raw.csv": "x\n10\n20\n45\n"})
    s.write("b.py", B % "out/a.txt")
    s.inline(A + "import os, shutil\nos.makedirs('out')\nshutil.copy('a.txt', 'out')")
    s.script("b.py")
    assert chain(tmp_path, go, s) == [2, 3]


@needs_bash
@pytest.mark.parametrize("make", ["mkdir out && python3 b.py", "mkdir -p out && python3 b.py", "mkdir x && mkdir x/y out && python3 b.py"])
def test_a_folder_the_step_makes_itself(tmp_path, go, make):  # noqa: F811
    s = Session(tmp_path, {})
    s.write("b.py", "open('out/b.txt', 'w').write(str(75 / 4))\nprint(75 / 4)\n")
    s.shell(make)
    assert chain(tmp_path, go, s) == [2]


@pytest.mark.parametrize("make", ["os.mkdir('out')", "os.makedirs('out')", "os.makedirs('out', exist_ok=True)", "Path('out').mkdir()"])
def test_a_folder_made_in_python(tmp_path, go, make):  # noqa: F811
    s = Session(tmp_path, {})
    s.inline(f"import os\nfrom pathlib import Path\n{make}\nopen('out/b.txt', 'w').write(str(75 / 4))\nprint(75 / 4)")
    assert chain(tmp_path, go, s) == [1]


@needs_bash
@pytest.mark.parametrize("first", ["(cd sub && true)", "(cd sub && true) && (cd sub && true)", "echo $(cd sub && true)", "bash -c 'cd sub && true'", "python3 z.py"])
def test_a_folder_change_ends_with_its_subshell_or_program(tmp_path, go, first):  # noqa: F811
    s = Session(tmp_path, {"raw.csv": "x\n10\n20\n45\n", "sub/raw.csv": "x\n1\n2\n4\n"})
    s.write("z.py", "import os\nos.chdir('sub')\n")
    s.write("a.py", A)
    s.write("b.py", B % "a.txt")
    s.shell(f"{first} && python3 a.py")
    s.script("b.py")
    assert chain(tmp_path, go, s) == [4, 5]


def test_files_written_in_a_match_statement(tmp_path, go):  # noqa: F811
    s = Session(tmp_path, {})
    s.write("m.py", "import sys\nmatch sys.argv[1]:\n    case 'go':\n        open('a.txt', 'w').write(str(75 / 4))\n")
    s.write("b.py", B % "a.txt")
    s.script("m.py", "go")
    s.script("b.py")
    assert chain(tmp_path, go, s) == [3, 4]


@needs_bash
@pytest.mark.skipif(sys.platform == "win32", reason="process groups")
def test_a_step_that_takes_too_long_leaves_nothing_running(tmp_path, go, monkeypatch):  # noqa: F811
    s = Session(tmp_path, {})
    s.write("b.py", "import os, time\nprint(75 / 4, flush=True)\nif 'MARK' in os.environ:\n    time.sleep(3)\n    open(os.environ['MARK'], 'w').close()\n")
    s.shell("python3 b.py; echo end")
    out, mark = tmp_path / "again", tmp_path / "mark"
    go("build", s.save("The mean is 18.75."), "-o", out)
    monkeypatch.setenv("MARK", str(mark))
    code, text = go("verify", out, "--run", "--timeout", "1")
    assert code == 1 and "step 1 was stopped after 1 seconds" in text
    time.sleep(3.5)
    assert not mark.exists()
