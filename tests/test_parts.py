import time

import pytest

from jaehyeon import numbers, shell
from jaehyeon.paths import absolute, climbs
from jaehyeon.trace import Trace, World
from jaehyeon.verify import DIFFERENT, MISSING, NEAR, SAME, UNKNOWN, compare_number, compare_text


def values(text):
    return [float(n.value) for n in numbers.find(text)]


def test_reading_numbers():
    assert values("3만 명, -$1,200, 1,000 and 12%") == [30000, -1200, 1000, 12]
    assert values("p = 1.2e-05; range 3-5; x=-4.5") == [1.2e-05, 3, 5, -4.5]
    assert values("on 2026-12-30 at 10:22:31 with Python 3.12.1") == []
    assert values("/tmp/run/501/x9/12.csv, /srv/501/12.5/a.csv, out/44.csv and 45.csv") == []
    assert values("H2O, v2, 5mg, 1,23") == []
    assert values("mean 5.21.") == [5.21]


@pytest.mark.parametrize(
    "quoted,printed,ok",
    [
        ("12.3", "12.34", True),
        ("12.3", "12.36", False),
        ("12.35", "12.3", False),
        ("45.1%", "0.4512", True),
        ("45.1%", "45.12", True),
        ("45.1", "0.4512", False),
        ("48", "48", True),
        ("48", "48.2", False),
        ("1,200", "1200.0", True),
        ("5.2", "-5.2", True),
        ("-5.2", "5.2", False),
        ("3.2만", "31870", True),
        ("3.2만", "32900", False),
    ],
)
def test_backing(quoted, printed, ok):
    assert numbers.shown_in(numbers.find(quoted)[0], f"value: {printed}\n") is ok


def test_numbers_between_commas():
    row = "A,28,-5.09,2.39,100,200\n"
    for quoted in ("28", "-5.09", "2.4", "100", "200"):
        assert numbers.shown_in(numbers.find(quoted)[0], row), quoted
    assert values("1,234,567 of 12,345") == [1234567, 12345]
    assert compare_text("100,200,300", "100,200,301", 1e-6)[0] == DIFFERENT


def test_compare():
    assert compare_text("a 1.0000001 b", "a 1.0000002 b", 1e-6)[0] == NEAR
    assert compare_text("a 1.0 b", "a 1.1 b", 1e-6) == (DIFFERENT, "1 of 1 numbers differ, most: 1.0 was 1.1 in the rerun")
    assert compare_text("a 0 b", "a 1e-20 b", 1e-6)[0] == DIFFERENT
    assert compare_text("n = 5\r\n", "n = 5", 0) == (SAME, "")
    assert compare_text("x\ny", "x\nz", 1)[1] == "first difference in line 2"


def trace(command, files=None):
    files = {f"/p/{k}": v for k, v in (files or {}).items()}
    t = Trace(World(files.get, files.__contains__, lambda g: [f for f in files if f.endswith(g.rsplit("*", 1)[-1])]), "/p")
    t.run_shell(command)
    return t


def py(code):
    return trace(f"python3 - <<'EOF'\n{code}\nEOF")


def names(paths):
    return [p.removeprefix("/p/") for p in paths]


@pytest.mark.parametrize(
    "command,reads,writes",
    [
        ("sort a.txt | uniq > b.txt", ["a.txt"], ["b.txt"]),
        ("cat a.txt | tee c.txt 2>/dev/null", ["a.txt"], ["c.txt"]),
        ("echo 'x > y.txt' # > z.txt", [], []),
        ("F=out.csv; echo hi > $F", [], ["out.csv"]),
        ("for f in a.txt; do cp $f copy_$f; done", ["a.txt"], ["copy_a.txt"]),
        ("mv a.txt b.txt", ["a.txt"], ["b.txt"]),
        ("cd sub && echo 1 > x.txt", [], ["sub/x.txt"]),
        ("echo 1 >> a.txt", ["a.txt"], ["a.txt"]),
        ("N=$(cat a.txt) && echo $N > n.txt", ["a.txt"], ["n.txt"]),
        ("bash -c 'cat a.txt > q.txt'", ["a.txt"], ["q.txt"]),
        ('python3 -c "import pandas as pd; pd.read_csv(\'a.txt\').to_csv(\'d.csv\')"', ["a.txt"], ["d.csv"]),
    ],
)
def test_shell_files(command, reads, writes):
    t = trace(command, {"a.txt": "1"})
    assert (names(t.reads), names(t.writes)) == (reads, writes)


@pytest.mark.parametrize(
    "code,reads,writes",
    [
        ("import pandas as pd\nd='in'\npd.read_excel(f'{d}/a.xlsx').to_csv('b.csv')", ["in/a.xlsx"], ["b.csv"]),
        ("import os\nD=os.path.join('x','y')\nwith open(os.path.join(D,'f.txt'),'w') as f: f.write('1')", [], ["x/y/f.txt"]),
        ("from pathlib import Path\nP=Path('q')\nfor n in ['a','b']:\n    (P/f'{n}.txt').write_text('1')", [], ["q/a.txt", "q/b.txt"]),
        ("def save(p, k=2):\n    open(p,'w')\nsave('m.txt')\nsave(p='n.txt')", [], ["m.txt", "n.txt"]),
        ("import json\nd=json.load(open('c.json'))\njson.dump(d, open('e.json','w'))", ["c.json"], ["e.json"]),
        ("import matplotlib.pyplot as plt\nplt.savefig('p.png', dpi=300)", [], ["p.png"]),
        ("open('t.txt','w')\nopen('t.txt')", [], ["t.txt"]),
        ("import subprocess\nsubprocess.run(['cp','a','b'])", ["a"], ["b"]),
        ("if input():\n    p='1.txt'\nelse:\n    p='2.txt'\nopen(p)", ["1.txt", "2.txt"], []),
        ("cfg={'out':'k.csv'}\nimport pandas as pd\npd.DataFrame().to_csv(cfg['out'])", [], ["k.csv"]),
        ("import os\nos.rename('a','b')", ["a"], ["b"]),
        ("import pandas as pd\ns = pd.DataFrame().to_csv()", [], []),
    ],
)
def test_python_files(code, reads, writes):
    t = py(code)
    assert (names(t.reads), names(t.writes)) == (reads, writes)
    assert not t.unclear_reads and not t.unclear_writes


def test_python_notes():
    assert py("import numpy as np\nnp.random.normal(size=3)").issues == ["uses random numbers without a seed"]
    assert py("import numpy as np\nr = np.random.default_rng(1)\nr.normal()").issues == []
    assert py("import numpy as np\nr = np.random.default_rng()").issues == ["uses random numbers without a seed"]
    assert py("from sklearn.model_selection import train_test_split\ntrain_test_split([1])").issues == ["uses random numbers without a seed"]
    assert py("import requests\nrequests.get('http://x')").issues == ["uses the network"]
    assert py("import pandas as pd\npd.read_csv('https://x.org/a.csv')").issues == ["uses the network"]
    assert py("x = input('name')").issues == ["waits for a person to type (input)"]
    assert py("import sys\nopen(sys.stdin.read())").unclear_reads
    assert py("import sklearn.svm, os, numpy").imports == {"sklearn", "numpy"}


def test_shell_errors_are_reported():
    with pytest.raises(shell.ShellError):
        shell.parse("echo 'open")
    assert "could not be read" in trace("echo 'open").issues[0]


@pytest.mark.parametrize(
    "command,outside",
    [
        ("git -C x push", ["runs git push"]),
        ("git status", []),
        ("curl -s https://x.org/a.csv -o a.csv", []),
        ("curl -F f=@a.csv https://x.org", ["may send data with curl"]),
        ("curl -XPOST https://x.org", ["may send data with curl"]),
        ("scp a.csv host:", ["runs scp"]),
        ("rm -rf $OUT/x", ["deletes files whose names could not be worked out"]),
        ("rm a.txt", []),
        ("find . -name '*.csv' -delete", ["deletes or changes files that find or xargs picks"]),
        ("pip install pandas", ["installs or removes software"]),
        ("pip list", []),
        ("sudo ls", ["uses sudo"]),
        ("bash unknown.sh", ["runs a shell script whose text is not known"]),
        ("python3 -c \"import requests; requests.post('http://x', data='a')\"", ["may send data or messages over the network"]),
        ("python3 -c \"import requests; requests.get('http://x')\"", []),
        ("python3 -c \"import shutil; shutil.rmtree(input())\"", ["deletes files whose names could not be worked out"]),
    ],
)
def test_what_acts_outside(command, outside):
    assert trace(command, {"a.txt": "1", "a.csv": "1"}).outside == outside


def test_numbers_at_their_place():
    q = numbers.find("5")[0]
    assert compare_number(q, "n 5 of 9", "n 5 of 8", False)[0] == SAME
    assert compare_number(q, "n 5 of 9", "n 9 of 5", False)[0] == DIFFERENT
    assert compare_number(q, "n 5 of 9", "n 7 of 9 or 5", False)[0] == UNKNOWN
    assert compare_number(q, "n 5 of 5", "n 5 of 6", False)[0] == UNKNOWN
    assert compare_number(q, "n 5", "n 6", False)[0] == MISSING
    assert compare_number(q, "n 5", "n 5", True)[0] == UNKNOWN


def test_long_lines_do_not_hang():
    start = time.perf_counter()
    for text in ("a" * 200_000, "a/" * 100_000, "/" * 200_000, "-" * 200_000, "1/" * 100_000):
        numbers.find(text)
    shell.parse("# x\n" * 50_000)
    assert time.perf_counter() - start < 10
    assert compare_text("5e9999999 a", "6e-9999999 a", 1e-6)[0] == DIFFERENT


@pytest.mark.parametrize("root", ["C:\\Users\\me\\AppData\\Local\\Temp\\a\\study", "/home/me/deep/down/a/study"])
def test_deletes_above_the_project_on_any_system(root):
    base = absolute(root, "/")
    for up in ("../x", "../../../x", "../" * 20 + "x"):
        assert climbs(absolute(up, root), base, [f"rm -r {up}"])
    assert not climbs(absolute("out/../x", root), base, ["rm -r out/../x"])
    if root[1] == ":":
        assert climbs(absolute("..\\..\\x", root), base, ["del ..\\..\\x"])
        assert climbs(absolute("D:\\x", root), base, [])
        assert not climbs(absolute("C:\\Users\\me\\x", root), base, ["del C:\\Users\\me\\x"])
