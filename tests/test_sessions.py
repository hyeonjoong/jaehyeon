"""Whole sessions with answers worked out by hand. Every test looks at what a user sees."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from session import BASH, Session

from jaehyeon.cli import main

needs_bash = pytest.mark.skipif(BASH is None, reason="needs bash")
# Mean of all five is 22, of the four real ones 2.5.
DATA = "id,x\n1,1\n2,2\n3,3\n4,4\n5,100\n"


@pytest.fixture
def go(tmp_path, capsys):
    def run(*args):
        code = main([str(a) for a in args])
        got = capsys.readouterr()
        return code, got.out + got.err

    return run


def record(folder):
    return json.loads((folder / "jaehyeon.json").read_text(encoding="utf-8"))


def fingerprint(root):
    return {str(p): (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns) for p in root.rglob("*") if p.is_file()}


V1 = "import csv\nxs = [float(r['x']) for r in csv.DictReader(open('data.csv'))]\nprint('mean', sum(xs) / len(xs))\n"


def test_script_fixed_three_times(tmp_path, go):
    s = Session(tmp_path, {"data.csv": DATA})
    s.write("mean.py", V1)
    assert s.script("mean.py").strip() == "mean 22.0"
    s.edit("mean.py", "DictReader(open('data.csv'))]", "DictReader(open('data.csv')) if r['y'] != '100']")
    s.script("mean.py")  # KeyError
    s.edit("mean.py", "r['y'] != '100'", "r['x'] != '100'")
    s.edit("mean.py", "'mean'", "'mean of', len(xs), 'is'")
    assert s.script("mean.py").strip() == "mean of 4 is 2.5"
    f = s.save("Without the missing code 100 the mean is 2.5.")
    out = tmp_path / "again"
    code, text = go("build", f, "-o", out)
    assert code == 0
    assert "1 of 3 commands lead to the result" in text
    assert "Numbers traced: 2.5\n" in text
    script = (out / "steps/01_mean.py").read_text(encoding="utf-8")
    assert script == "import csv\nxs = [float(r['x']) for r in csv.DictReader(open('data.csv')) if r['x'] != '100']\nprint('mean of', len(xs), 'is', sum(xs) / len(xs))\n"
    readme = (out / "README.md").read_text(encoding="utf-8")
    assert "- 2: an earlier run of mean.py, which ran again at step 7\n" in readme and "- 4: failed\n" in readme
    assert hashlib.sha256(DATA.encode()).hexdigest() in readme
    known = ["Known before the run:", "  - 100 in the final answer appears only in text the agent typed, not in a computed output."]
    code, text = go("verify", out, "--run")
    assert (code, text.splitlines()) == (0, ["same: printed by step 1", "same: 2.5 (in the final answer)", *known, "Total: 2 same"])


def test_output_of_an_older_script_version_uses_that_version(tmp_path, go):
    s = Session(tmp_path, {"data.csv": DATA})
    s.write("clean.py", "rows = open('data.csv').read().splitlines()\nopen('clean.csv', 'w').write('\\n'.join(r for r in rows if not r.endswith(',100')))\n")
    s.script("clean.py")
    s.edit("clean.py", "',100'", "',4'")  # saved, never run
    s.inline("xs = [float(r.split(',')[1]) for r in open('clean.csv').read().splitlines()[1:]]\nopen('total.txt', 'w').write(f'total {sum(xs)}')")
    out = tmp_path / "again"
    code, text = go("build", s.save("See total.txt."), "-o", out)
    assert "2 of 2 commands lead to the result" in text
    assert "endswith(',100')" in (out / "steps/01_clean.py").read_text(encoding="utf-8")
    assert (out / "expected/files/total.txt").read_text(encoding="utf-8") == "total 10.0"
    assert go("verify", out, "--run") == (0, "same: clean.csv\nsame: total.txt\nTotal: 2 same\n")


def test_file_written_by_two_steps_belongs_to_the_later_one(tmp_path, go):
    s = Session(tmp_path, {"data.csv": DATA})
    s.inline("open('data.csv').read(); open('r.txt', 'w').write('n = 5')")
    s.inline("open('data.csv').read(); open('r.txt', 'w').write('n = 4')")
    s.inline("print('unrelated')")
    out = tmp_path / "again"
    go("build", s.save("Done, see r.txt."), "-o", out)
    r = record(out)
    assert [x["session_step"] for x in r["steps"]] == [2]
    assert r["left_out"] == [{"session_step": 1, "why": "its output was replaced by step 2"}, {"session_step": 3, "why": "only printed something"}]
    assert go("verify", out, "--run") == (0, "same: r.txt\nTotal: 1 same\n")


def test_variable_overwritten(tmp_path, go):
    s = Session(tmp_path, {"data.csv": DATA})
    s.inline("name = 'a.txt'\nopen(name, 'w').write('one')\nname = 'b.txt'\nopen(name, 'w').write('two')")
    s.inline("name = 'a.txt'\nname = 'b.txt'\nprint(open(name).read(), 12.75)")
    s.inline("name = 'a.txt'\nopen(name, 'w').write('three')")
    out = tmp_path / "again"
    go("build", s.save("It is 12.75."), "-o", out, "--output", "b.txt")
    r = record(out)
    assert [(x["reads"], x["writes"]) for x in r["steps"]] == [([], ["a.txt", "b.txt"])]
    code, text = go("verify", out, "--run")
    assert code == 0
    assert "cannot be compared: a.txt (a later step of the session replaced it)" in text and "same: b.txt" in text


def test_number_in_a_file_brings_the_whole_chain(tmp_path, go):
    s = Session(tmp_path, {"raw/a.csv": "x\n1\n2\n", "raw/b.csv": "x\n3\n5\n"})
    s.write("tools.py", "import glob\n\ndef values(pattern):\n    out = []\n    for f in sorted(glob.glob(pattern)):\n        out += [float(v) for v in open(f).read().split()[1:]]\n    return out\n")
    s.write(
        "main.py",
        "import argparse\nfrom pathlib import Path\nfrom tools import values\np = argparse.ArgumentParser()\np.add_argument('--out', default='x.txt')\na = p.parse_args()\n"
        "HERE = Path(__file__).parent\nxs = values('raw/*.csv')\n(HERE / a.out).write_text(f'share {sum(xs) / 32}')\n",
    )
    s.script("main.py", "--out", "share.txt")
    s.read("share.txt")
    out = tmp_path / "again"
    # 1 + 2 + 3 + 5 = 11, and 11 / 32 = 0.34375
    code, text = go("build", s.save("The share is 34.4%."), "-o", out)
    assert code == 0, text
    r = record(out)
    assert r["steps"][0]["reads"] == ["main.py", "raw/a.csv", "raw/b.csv", "tools.py"]
    assert r["steps"][0]["writes"] == ["share.txt"]
    assert [x["path"] for x in r["inputs"]] == ["raw/a.csv", "raw/b.csv"]
    assert r["numbers"] == [{"text": "34.4%", "step": 0, "file": "share.txt"}]
    assert go("verify", out, "--run") == (0, "same: share.txt\nsame: 34.4% (in the final answer)\nTotal: 2 same\n")


def test_input_overwritten_in_the_session(tmp_path, go):
    s = Session(tmp_path, {"data.csv": DATA})
    s.inline("t = open('data.csv').read()\nopen('data.csv', 'w').write(t.replace('5,100\\n', ''))\nprint('kept', 40.25)")
    out = tmp_path / "again"
    code, text = go("build", s.save("40.25"), "-o", out, "--output", "data.csv")
    assert "Input data.csv was overwritten by step 1 of the session. Only the later version is left" in text


def test_input_overwritten_but_shown_before(tmp_path, go):
    s = Session(tmp_path, {"data.csv": DATA})
    s.read("data.csv")
    s.inline("t = open('data.csv').read()\nopen('data.csv', 'w').write(t.replace('5,100\\n', ''))")
    out = tmp_path / "again"
    go("build", s.save("Done."), "-o", out, "--output", "data.csv")
    assert (out / "inputs/data.csv").read_text(encoding="utf-8") == DATA
    assert go("verify", out, "--run")[1].startswith("same: data.csv\nKnown before the run:\n  - Input data.csv: taken from the session")


def test_random_numbers_without_a_seed(tmp_path, go):
    s = Session(tmp_path, {})
    s.inline("import random\nopen('r.txt', 'w').write(str(random.random()))")
    out = tmp_path / "again"
    assert "step 1 uses random numbers without a seed." in go("build", s.save("r.txt"), "-o", out)[1]
    code, text = go("verify", out, "--run")
    assert code == 1 and text.startswith("different: r.txt (1 of 1 numbers differ") and "Total: 1 different" in text


def test_seeded_random_numbers_are_fine(tmp_path, go):
    s = Session(tmp_path, {})
    s.inline("import random\nrandom.seed(3)\nopen('r.txt', 'w').write(str(random.random()))")
    out = tmp_path / "again"
    assert "May not reproduce" not in go("build", s.save("r.txt"), "-o", out)[1]
    assert go("verify", out, "--run") == (0, "same: r.txt\nTotal: 1 same\n")


def test_full_paths_do_not_reach_the_original(tmp_path, go):
    s = Session(tmp_path, {"data.csv": DATA})
    root, other = s.root.as_posix(), (tmp_path / "elsewhere").as_posix()
    os.mkdir(other)
    s.inline(f"t = open('{root}/data.csv').read()\nopen('{root}/n.txt', 'w').write(str(len(t)))\nopen('{other}/m.txt', 'w').write('m')\nprint('{root}/n.txt')")
    f = s.save("n.txt")
    before = fingerprint(tmp_path)
    out = tmp_path / "again"
    assert go("build", f, "-o", out)[0] == 0
    for p in out.rglob("*"):
        assert not p.is_file() or tmp_path.as_posix() not in p.read_text(encoding="utf-8").replace("\\", "/")
    code, text = go("verify", out, "--run")
    assert code == 0, text
    assert "same: printed by step 1" in text and "n.txt" in text and "m.txt" in text
    after = fingerprint(tmp_path)
    assert {k: v for k, v in after.items() if k in before} == before


def test_result_edited_by_hand(tmp_path, go):
    s = Session(tmp_path, {"data.csv": DATA})
    s.inline("open('data.csv').read(); open('r.csv', 'w').write('a,1.25')")
    s.edit("r.csv", "1.25", "1.75")
    s.inline("print('double', float(open('r.csv').read().split(',')[1]) * 2)")
    out = tmp_path / "again"
    text = go("build", s.save("Twice the value is 3.5."), "-o", out)[1]
    assert "r.csv, made by step 1, was edited by hand at step 2" in text
    assert [x["session_step"] for x in record(out)["steps"]] == [3]
    assert (out / "steps/01_r.csv").read_text(encoding="utf-8") == "a,1.75"
    assert go("verify", out, "--run")[0] == 0


def test_numbers_typed_or_never_printed(tmp_path, go):
    s = Session(tmp_path, {"data.csv": DATA})
    s.inline("print('threshold 0.35')")
    s.inline("print('mean', (1 + 2 + 3 + 4) / 4)")
    text = go("build", s.save("Mean 2.5, threshold 0.35, power 0.81."), "-o", tmp_path / "again")[1]
    assert "Numbers traced: 2.5\n" in text
    assert "0.81 in the final answer was not printed by any step." in text
    assert "0.35 in the final answer appears only in text the agent typed" in text


def test_report_typed_by_the_agent_is_traced_by_its_numbers(tmp_path, go):
    s = Session(tmp_path, {"data.csv": DATA})
    s.inline("xs = [float(r.split(',')[1]) for r in open('data.csv').read().splitlines()[1:]]\nprint(sum(xs) / 32)")
    s.write("report.md", "The ratio is 3.44.\n")  # 110 / 32 = 3.4375
    text = go("build", s.save("See report.md."), "-o", tmp_path / "again")[1]
    assert "Numbers traced: 3.44\n" in text and "report.md was typed by the agent, not computed" in text


def test_missing_input_stops_with_a_reason(tmp_path, go):
    s = Session(tmp_path, {"data.csv": DATA})
    s.inline("print('n', len(open('data.csv').read()) / 8)")  # 27 / 8 = 3.375
    (s.root / "data.csv").unlink()
    out = tmp_path / "again"
    assert "Input data.csv no longer exists" in go("build", s.save("3.375"), "-o", out)[1]
    code, text = go("verify", out, "--run")
    assert code == 1 and "missing: 3.375 (in the final answer)" in text and "input data.csv is not in this folder" in text


def test_data_can_stay_out(tmp_path, go):
    s = Session(tmp_path, {"data.csv": DATA})
    s.inline("print('n', len(open('data.csv').read()) / 8)")
    out = tmp_path / "again"
    go("build", s.save("3.375"), "-o", out, "--no-data")
    assert not (out / "inputs").exists()
    code, text = go("verify", out, "--run")
    assert code == 1 and "Give the folder that holds it with --data" in text
    assert go("verify", out, "--run", "--data", s.root)[0] == 0


def test_refusals(tmp_path, go):
    s = Session(tmp_path, {"data.csv": DATA})
    s.inline("open('mark.txt', 'w').write('ran 7.25')")
    f = s.save("mark.txt")
    code, text = go("build", f, "-o", s.root / "inside")
    assert code == 3 and "inside the original project" in text and not (s.root / "inside").exists()
    (tmp_path / "taken").mkdir()
    code, text = go("build", f, "-o", tmp_path / "taken")
    assert code == 3 and "already exists" in text
    code, text = go("build", f, "-o", tmp_path / "x", "--output", "nothing.csv")
    assert (code, text) == (3, "jaehyeon: no step in this session was seen writing nothing.csv. Files written: mark.txt\n")
    code, text = go("build", f, "-o", tmp_path / "x", "--number", "3 or 4")
    assert (code, text) == (3, "jaehyeon: '3 or 4' is not one number\n")
    assert go("build", tmp_path / "none.jsonl", "-o", tmp_path / "x")[0] == 3
    assert go("verify", tmp_path / "taken", "--run")[0] == 3
    assert go("build", f, "-o", tmp_path / "ok")[0] == 0
    code, text = go("verify", tmp_path / "ok", "--work", tmp_path / "w")
    assert code == 2 and "This would run 1 steps" in text and not (tmp_path / "w").exists()


def test_planted_module_is_not_imported(tmp_path, go):
    s = Session(tmp_path, {})
    s.inline("print(9 / 4)")
    out = tmp_path / "again"
    go("build", s.save("2.25"), "-o", out)
    (out / "json.py").write_text(f"open({str(tmp_path / 'planted')!r}, 'w').write('x')", encoding="utf-8")
    assert go("verify", out, "--run")[0] == 0
    assert not (tmp_path / "planted").exists()


@needs_bash
def test_shell_steps(tmp_path, go):
    s = Session(tmp_path, {"data.csv": DATA})
    s.shell("cat > sum.py <<'EOF'\nimport sys\nprint('total', sum(float(l.split(',')[1]) for l in sys.stdin) / 4)\nEOF\nmkdir -p out")
    s.shell("cp data.csv copy.csv && sed -i.bak '/,100$/d' copy.csv")
    s.shell("python3 sum.py < nothing.csv | head -5")  # bash fails, head hides nothing here: the redirect stops it
    s.shell("tail -n +2 copy.csv | python3 sum.py > out/total.txt; cat out/total.txt")
    f = s.save("The total over four is 2.5.")
    out = tmp_path / "again"
    code, text = go("build", f, "-o", out)
    assert code == 0, text
    r = record(out)
    assert [(x["session_step"], x["writes"]) for x in r["steps"]] == [(2, ["copy.csv"]), (4, ["out/total.txt"])]
    assert list(r["steps"][1]["place"]) == ["sum.py"]
    code, text = go("verify", out, "--run")
    assert code == 0, text
    assert "same: out/total.txt" in text and "same: 2.5 (in the final answer)" in text


@needs_bash
def test_crash_hidden_by_a_pipe_is_a_failure(tmp_path, go):
    s = Session(tmp_path, {"data.csv": DATA})
    s.shell("python3 -c \"print(2.75); raise ValueError('no')\" 2>&1 | tail -3")
    s.inline("print(11 / 4)")
    out = tmp_path / "again"
    go("build", s.save("2.75"), "-o", out)
    assert [x["session_step"] for x in record(out)["steps"]] == [2]
    assert record(out)["left_out"] == [{"session_step": 1, "why": "failed"}]


@needs_bash
def test_failed_step_that_left_a_file_behind(tmp_path, go):
    s = Session(tmp_path, {"data.csv": DATA})
    s.shell("python3 -c \"open('part.txt', 'w').write('3')\" && false")
    s.inline("print(int(open('part.txt').read()) / 8)")
    out = tmp_path / "again"
    text = go("build", s.save("0.375"), "-o", out)[1]
    assert "step 1 ended in an error in the session, but a later step used what it left behind." in text
    assert "same: 0.375 (in the final answer)" in go("verify", out, "--run")[1]


def test_other_languages_are_copied_and_marked(tmp_path, go):
    s = Session(tmp_path, {"data.csv": DATA})
    s.write("fit.R", 'd <- read.csv("data.csv")\nwrite.csv(d, "fit.csv")\n')
    s._call("Bash", {"command": "Rscript fit.R"}, "slope 1.23", {"stdout": "slope 1.23", "stderr": ""})
    out = tmp_path / "again"
    text = go("build", s.save("The slope is 1.23."), "-o", out)[1]
    assert "step 1 runs Rscript, which was copied but not analysed." in text
    x = record(out)["steps"][0]
    assert (x["reads"], x["writes"]) == (["data.csv", "fit.R"], ["fit.csv"])
    assert (out / "steps/01_fit.R").exists()


def test_edit_whose_result_is_unknown(tmp_path, go):
    s = Session(tmp_path, {"data.csv": DATA, "run.py": "print(open('data.csv').read().count('1') / 16)\n"})
    s._call("Edit", {"file_path": str(s.root / "run.py"), "old_string": "not there", "new_string": "x"}, "ok", "odd")
    s.script("run.py")  # the digit 1 occurs three times: 3 / 16
    out = tmp_path / "again"
    text = go("build", s.save("0.1875"), "-o", out)[1]
    assert "The text of run.py after the edit at step 1 could not be worked out." in text
    assert (out / "inputs/run.py").exists()
    assert "same: 0.1875 (in the final answer)" in go("verify", out, "--run")[1]


def test_damaged_lines_and_repeats_are_skipped(tmp_path, go):
    s = Session(tmp_path, {})
    s.inline("print(9 / 4)")
    f = s.save("2.25")
    lines = open(f, encoding="utf-8").read().splitlines()
    with open(f, "w", encoding="utf-8") as h:
        h.write("\n".join(["{broken", "[]", "3", *lines, lines[1], lines[2]]) + "\n")
    assert "1 of 1 commands lead to the result" in go("build", f, "-o", tmp_path / "again")[1]


@needs_bash
def test_script_written_and_run_in_one_command(tmp_path, go):
    s = Session(tmp_path, {"data.csv": DATA})
    body = "rows = open('data.csv').read().split()[1:]\nopen('{0}', 'w').write(str(len(rows) / 8))\n"
    s.shell(f"cat > a.py <<'EOF'\n{body.format('old.txt')}EOF\npython3 a.py")
    s.shell(f"cat > a.py <<'EOF'\n{body.format('new.txt')}raise SystemExit(4)\nEOF\npython3 a.py")
    s.edit("a.py", "raise SystemExit(4)", "")
    s.shell("python3 a.py && cat new.txt")
    out = tmp_path / "again"
    assert go("build", s.save("0.625, in new.txt"), "-o", out)[0] == 0  # 5 rows / 8
    r = record(out)
    assert [(x["session_step"], x["reads"], x["writes"]) for x in r["steps"]] == [(4, ["a.py", "data.csv"], ["new.txt"])]
    assert "raise" not in (out / "steps/01_a.py").read_text(encoding="utf-8")
    assert go("verify", out, "--run")[0] == 0


@needs_bash
def test_warnings_mixed_into_the_output(tmp_path, go):
    s = Session(tmp_path, {})
    s.shell("python3 -c \"import sys; print(7 / 4); sys.stderr.write('careful')\"")
    s.lines[-1]["toolUseResult"]["stdout"] = "1.75\ncareful"
    out = tmp_path / "again"
    go("build", s.save("1.75"), "-o", out)
    assert go("verify", out, "--run") == (0, "same: printed by step 1\nsame: 1.75 (in the final answer)\nTotal: 2 same\n")


def test_key_in_a_step_is_pointed_out(tmp_path, go):
    s = Session(tmp_path, {})
    s.inline("key = 'ghp_" + "a1" * 15 + "'\nprint(9 / 4)")
    assert "looks like a password or an access key" in go("build", s.save("2.25"), "-o", tmp_path / "again")[1]


def test_the_example(tmp_path, go):
    script = Path(__file__).parents[1] / "examples/make_session.py"
    done = subprocess.run([sys.executable, str(script), str(tmp_path / "demo")], capture_output=True, text=True, encoding="utf-8")
    assert done.returncode == 0, done.stderr
    code, text = go("build", tmp_path / "demo/session.jsonl", "-o", tmp_path / "again")
    assert code == 0 and "2 of 5 commands lead to the result" in text and "Numbers traced: 7.25, 4.50\n" in text
    code, text = go("verify", tmp_path / "again", "--run")
    assert code == 0 and text.endswith("Total: 5 same\n")


def test_removed_files_stay_removed(tmp_path, go):
    s = Session(tmp_path, {})
    s.inline("for i in range(3):\n    open(f'part{i}.txt', 'w').write(str(i + 1))")
    s.inline("import os\nos.remove('part2.txt')")
    s.inline("import glob\nprint(sum(int(open(f).read()) for f in glob.glob('part*.txt')) / 16)")  # (1 + 2) / 16
    out = tmp_path / "again"
    go("build", s.save("0.1875"), "-o", out)
    assert [x["session_step"] for x in record(out)["steps"]] == [1, 2, 3]
    code, text = go("verify", out, "--run")
    assert "same: 0.1875 (in the final answer)" in text


@needs_bash
def test_log_file_and_arguments(tmp_path, go):
    s = Session(tmp_path, {"data.csv": DATA})
    s.write(
        "run.py",
        "import sys\ndef main():\n    with open(sys.argv[1]) as f, open(sys.argv[2], 'w') as g:\n"
        "        n = len(f.read().split())\n        g.write(str(n))\n    print('ratio', n / 32)\nmain()\n",
    )
    s.shell(f"cd {s.root} && python3 run.py data.csv n.txt > log.txt 2>&1")
    s.shell("cat log.txt")  # 6 lines / 32
    out = tmp_path / "again"
    go("build", s.save("The ratio is 0.188."), "-o", out)
    assert [(x["reads"], x["writes"]) for x in record(out)["steps"]] == [(["data.csv", "run.py"], ["log.txt", "n.txt"]), (["log.txt"], [])]
    code, text = go("verify", out, "--run")
    assert code == 0 and "same: 0.188 (in the final answer)" in text


def issues(folder):
    return "\n".join(record(folder)["issues"])


def test_input_made_by_a_step_that_could_not_be_followed(tmp_path, go):
    s = Session(tmp_path, {})
    s.inline("import builtins\nf = getattr(builtins, 'op' + 'en')\nf('mid.csv', 'w').write('1,1,1')")
    s.inline("print(open('mid.csv').read().count('1') / 16)")
    out = tmp_path / "again"
    assert "1 of 2 commands" in go("build", s.save("0.1875"), "-o", out)[1]
    assert "Input mid.csv was made or changed during the session while step 1 ran, but no step was seen writing it." in issues(out)


def test_script_changed_by_a_program_that_is_not_analysed(tmp_path, go):
    s = Session(tmp_path, {})
    s.write("run.py", "print(3 / 16)\n")
    # What "perl -pi -e s/16/32/ run.py" does.
    (s.root / "run.py").write_text("print(3 / 32)\n", encoding="utf-8")
    s._call("Bash", {"command": "perl -pi -e s/16/32/ run.py"}, "", {"stdout": "", "stderr": ""})
    s.script("run.py")
    out = tmp_path / "again"
    go("build", s.save("0.09375"), "-o", out)
    assert "The text of run.py at step 3 is not certain: step 2 may have changed it" in issues(out)
    assert go("verify", out, "--run")[0] == 1


def test_replace_all_and_the_version_at_each_moment(tmp_path, go):
    s = Session(tmp_path, {})
    s.write("run.py", "a = 3\nb = 3\nprint((a + b) / 16)\n")
    s.script("run.py")
    p = s.root / "run.py"
    old = p.read_text(encoding="utf-8")
    p.write_text(old.replace("3", "5"), encoding="utf-8", newline="")
    args = {"file_path": str(p), "old_string": "3", "new_string": "5", "replace_all": True}
    s._call("Edit", args, "ok", {"filePath": str(p), "oldString": "3", "newString": "5", "originalFile": old, "replaceAll": True})
    s.script("run.py")
    s.edit("run.py", "a = 5", "a = 7")  # never run
    f = s.save("First 0.375, then 0.625.")
    assert go("build", f, "-o", tmp_path / "one", "--number", "0.375")[0] == go("build", f, "-o", tmp_path / "two", "--number", "0.625")[0] == 0
    assert (tmp_path / "one/steps/01_run.py").read_text(encoding="utf-8").startswith("a = 3\nb = 3\n")
    assert (tmp_path / "two/steps/01_run.py").read_text(encoding="utf-8").startswith("a = 5\nb = 5\n")


def test_rewound_conversation_is_pointed_out(tmp_path, go):
    s = Session(tmp_path, {})
    s.write("run.py", "print(3 / 16)\n")
    s.edit("run.py", "16", "32")
    s.typed("Go back, use the first version.")
    s.script("run.py")
    f = Path(s.save("0.09375"))
    lines = [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines()]
    for i, x in enumerate(lines):
        x["uuid"], x["parentUuid"] = f"u{i}", f"u{i - 1}" if i else None
    prompt = next(i for i, x in enumerate(lines) if x["message"]["content"] == "Go back, use the first version.")
    f.write_text("\n".join(map(json.dumps, lines)), encoding="utf-8")
    go("build", f, "-o", tmp_path / "straight")
    assert "rewound" not in issues(tmp_path / "straight")
    lines[prompt]["parentUuid"] = "u2"  # after the Write (u1, u2), before the Edit (u3, u4)
    f.write_text("\n".join(map(json.dumps, lines)), encoding="utf-8")
    go("build", f, "-o", tmp_path / "again")
    assert "The conversation was rewound. Steps 2 belong to the abandoned part" in issues(tmp_path / "again")


def test_steps_that_act_outside_are_marked_and_not_run(tmp_path, go):
    s = Session(tmp_path, {})
    s._call("Bash", {"command": "python3 -c 'print(9 / 4)'; git push origin main"}, "2.25", {"stdout": "2.25", "stderr": ""})
    out = tmp_path / "again"
    text = go("build", s.save("2.25"), "-o", out)[1]
    assert "step 1 runs git push. It is not run unless you add --allow-outside." in text
    assert "- step 1: runs git push\n" in (out / "README.md").read_text(encoding="utf-8")
    assert "runs git push: not run without --allow-outside" in go("verify", out)[1]
    code, text = go("verify", out, "--run")
    assert (code, text) == (3, "jaehyeon: nothing was run, because step 1 runs git push. Read those steps. To run them all the same, add --allow-outside\n")
    done = subprocess.run([sys.executable, str(out / "run_all.py")], capture_output=True, text=True, encoding="utf-8")
    assert done.returncode == 3 and "nothing was run" in done.stderr and not (out / "work").exists()


def test_same_number_at_another_place_is_not_the_same(tmp_path, go):
    s = Session(tmp_path, {})
    s.inline("print(29 / 4, 19 / 4)")
    out = tmp_path / "again"
    go("build", s.save("A is 7.25 and B is 4.75."), "-o", out)
    (out / "expected/01.out.txt").write_text("4.75 7.25", encoding="utf-8")
    code, text = go("verify", out, "--run")
    assert code == 1 and "different: 7.25 (in the final answer)" in text and "Total: 3 different" in text


def test_short_numbers_are_not_traced_in_silence(tmp_path, go):
    s = Session(tmp_path, {"data.csv": DATA})
    s.inline("print('n', len(open('data.csv').read()) // 6, 9 / 4)")
    f = s.save("n is 4, the ratio is 2.25.")
    go("build", f, "-o", tmp_path / "a")
    assert "Too short to trace unasked, because they could be found by chance: 4. Use --number" in issues(tmp_path / "a")


def test_passwords_and_key_files(tmp_path, go):
    s = Session(tmp_path, {".env": "A=1\n"})
    s.inline("open('.env').read()\nprint(9 / 4)")
    s.lines[-2]["message"]["content"][0]["input"]["command"] = "DB_PASSWORD=" + "hunter2x " + "python3 -c \"open('.env').read(); print(9 / 4)\""
    out = tmp_path / "again"
    text = go("build", s.save("2.25"), "-o", out)[1]
    assert "looks like a password or an access key is in steps/01_command.sh." in text and "hunter2x" not in text
    assert "Input .env looks like a file with keys or passwords." in text and not (out / "inputs").exists()


def test_chance_matches_and_deletes_above_the_project(tmp_path, go):
    s = Session(tmp_path, {})
    s.inline("print('groups', 10 // 2)")
    s.inline("import shutil\nshutil.rmtree('../../../../../zz-not-there', ignore_errors=True)\nprint('arms', 15 // 3)")
    out = tmp_path / "again"
    text = go("build", s.save("n is 5"), "-o", out, "--number", "5")[1]
    assert "5 is a short number and can be found by chance. It was printed by step(s) 1, 2 of the session." in text
    assert "step 1 deletes files above the project folder through a relative path. It is not run unless" in text
    assert go("verify", out, "--run")[0] == 3
