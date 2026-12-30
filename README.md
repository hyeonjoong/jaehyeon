# jaehyeon

Turn the data analysis in a Claude Code session into a folder that can be run again and checked.

An agent analysed your data in a long conversation: dozens of inline scripts, some of them wrong, files edited in between. The numbers are in your report, but nobody can run the analysis again. A 2026 evaluation of research agents, by the authors of one of them, concluded that "full rerunnability" remained weak in every system they tested ([arXiv 2609.15096](https://arxiv.org/abs/2609.15096)). Asking the agent again is no substitute: repeated runs of the same prompt on the same data gave considerably different results ([arXiv 2602.14349](https://arxiv.org/abs/2602.14349)).

jaehyeon (Korean for reproducing a result) reads the session file, finds the steps that lead to the final numbers, and writes them to a new folder as numbered scripts, each in the version that ran at that moment. Then it can run them in a fresh copy and compare.

[Korean guide](https://github.com/hyeonjoong/jaehyeon/blob/main/README.ko.md) | [Design notes (Korean)](https://github.com/hyeonjoong/jaehyeon/blob/main/docs/planning.ko.md)

## What it looks like

This is the invented session made by `python examples/make_session.py demo` in a clone of this repository: a wrong first mean, a script that crashed, two fixes.

```
$ jaehyeon build demo/session.jsonl -o demo-again
2 of 5 commands lead to the result. Written to demo-again
  1. python clean.py  makes clean.csv
  2. python means.py  makes means.csv
Files traced: means.csv
Numbers traced: 7.25, 4.50
Nothing was run. Read the steps, then: jaehyeon verify demo-again --run

$ jaehyeon verify demo-again --run
same: printed by step 2
same: clean.csv
same: means.csv
same: 7.25 (in the final answer)
same: 4.50 (in the final answer)
Total: 5 same
```

## Start

```bash
pip install git+https://github.com/hyeonjoong/jaehyeon
```

Session files are in `~/.claude/projects/`, one `.jsonl` file per session.

```bash
jaehyeon steps SESSION.jsonl
jaehyeon build SESSION.jsonl -o NEW_FOLDER
jaehyeon verify NEW_FOLDER --run
```

- `steps` lists every command with the files it read and wrote.
- `build` writes the folder and runs nothing. Without further options it traces the files and numbers that the final answer names. That includes a wrong first result if the answer mentions it. `--output means.csv` or `--number 7.25` traces only that.
- `verify` without `--run` only lists what it would run. With `--run` it runs the code of the session, with the rights of your account, in a new temporary folder. If a kept step pushes with git, uploads, sends messages, installs software, uses sudo or deletes files it does not name, nothing is run unless you add `--allow-outside`. `--python .venv/bin/python` uses the Python of your project, which it needs when the steps import packages such as pandas.

The exit code of `verify` is 0 when nothing is different or missing, 1 otherwise, 2 without `--run` and 3 when nothing could be run, for example because of a step that needs `--allow-outside`.

## The folder

| file | content |
|---|---|
| `run_all.py` | runs all steps. Needs only Python, not jaehyeon |
| `steps/` | the numbered scripts and shell commands |
| `inputs/` | copies of the input files up to 20 MB each. `--no-data` leaves them out |
| `expected/` | what the session printed and the files it made |
| `jaehyeon.json` | the record: steps, checksums, versions seen in the session, steps left out and why |
| `README.md` | the same for people, with a list of what may not reproduce |

## How it works

1. It replays the session on paper. Writes, edits and here-documents give the text of each script at every moment. If you edited a script after its last run, you still get the version that ran. If a script was changed outside the session between two steps, the time stamp of the file shows it, and the text on disk is used from there on.
2. It works out the inputs and outputs of each step from the shell line and the syntax tree of the Python code: variables, f-strings, pathlib, loops, functions, argparse defaults, glob, local modules, calls to other programs.
3. For a number, it looks for a step that printed it, also rounded ("34.4%" for 0.34375). A number that stands in the code that printed it does not count as computed, and you are told.
4. From there it goes back through the files. Failed, replaced and unrelated steps are left out, each with the reason.
5. Full paths into your project are replaced, so that the rerun works in its own folder.

`verify` compares every printed output, every file and every traced number, and says: same, different within tolerance (relative, 1e-6, change it with `--tolerance`), different, missing, or cannot be compared. A traced number is the same only when it stands at the same place in the output as in the session. If you edited steps or expected results in the folder after it was built, it names them.

## What it warns about

Steps that act outside the folder, files that changed during the session without a known step (a step is then probably missing), scripts that a formatter or another program may have changed, parts of the conversation that were rewound, short numbers such as 5 or 0.04 (not traced unless you ask with `--number`), random numbers without a seed, use of the clock or the network, waiting for input, installs, inputs that are gone, overwritten or changed since, results edited by hand, in the session or outside it, scripts changed between two recorded steps, file names it could not work out, programs it cannot analyse, work given to other agents, and numbers in the answer that no step printed.

## What was tested

- 121 tests, many of them on invented sessions whose steps really run, with results worked out by hand: a script fixed three times, an output from an older script version, a reused variable, an input overwritten in place, a crash hidden by a pipe, a hand-edited result, a script edited by a person between two steps.
- One invented session of two steps with pandas (read, group, save, read again), run by hand: output, table and number were the same.
- Two real sessions with a small agent (Claude Haiku) on invented data. In the first, the agent took a wrong turn on purpose (a missing code of 999 in the mean). Asked for `summary.csv`, jaehyeon kept 2 of 6 commands, and the rerun gave the same files and output.
- In the second, the agent overwrote a file in place and computed a bootstrap without a seed. jaehyeon kept 6 of 13 commands and warned about the seed. The rerun gave the same means, and different bootstrap intervals, as it should.

These are two small sessions, not a measurement of how often it works.

## Limits

- Python and shell are analysed. R, Julia, Node and other programs are copied and marked, and their files are guessed from names in the text. Notebooks edited by the agent are not followed.
- The analysis is static. File names that come from data or from the network are not known. You get a warning, and a step may be missing.
- `verify` is not a sandbox. The code can do what your account can do, and a path put together from pieces can still point to the original project. Read the steps first.
- A step is a whole command. If one command did three things, all three are kept.
- Only versions that the session showed are recorded. Packages are not installed for you.
- If you went back to an earlier point of the conversation, the abandoned steps are still read as if they counted. You get a warning, because a script may then not be the version that ran.
- The marks for steps that act outside the folder come from a list of known programs and Python modules. A program that is not on it is run.
- A change made outside the session is found by the time stamp of the file. If the file was changed again later, the version in between is lost.
- Shell steps need bash.
- The new folder can hold your data and anything that stood in the commands. It names the files with things that look like keys or passwords, and does not copy files such as `.env`. It does not remove keys from the steps and will miss some, so look through the folder before you share it.

## Related tools

The search for this tool found converters that turn sessions into readable pages (claude-code-transcripts, claude-code-log), research systems that turn agent logs into provenance graphs ([AgentTrails](https://arxiv.org/abs/2607.18816)) or record provenance while the agent runs ([PROV-AGENT](https://arxiv.org/abs/2508.02866)), and tools that record a run as it happens ([ReproZip](https://github.com/VIDA-NYU/reprozip), [noWorkflow](https://github.com/gems-uff/noworkflow)). If you can plan ahead, recording is more exact than working it out afterwards.

## Development

```bash
pip install -e ".[test]" ruff
pytest -n 3
ruff check .
```

MIT license.
