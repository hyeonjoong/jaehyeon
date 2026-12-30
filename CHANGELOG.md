# Changelog

## 0.1.2 (2026-12-30)

- A step that deletes files above the project folder through a relative path was not always named, and `verify` then ran it without asking. This happened when the project lies deep in the disk, as it often does on Windows. The same happened when the path led to the top folder of the disk. Now such steps are named and not run unless you allow it.

## 0.1.1 (2026-12-30)

Fixes for wrong or unexplained results:

- A script that a person or a formatter changed between two steps, outside the session, was rebuilt in its older version, without a warning. The numbers then came out different. Now the text on disk is used when its time stamp shows that it is what ran, and `build` says so.
- A result or intermediate file changed by hand after the step that made it was not named by `build`. Now it is.
- A step with a plain `mkdir out` or `os.makedirs('out')` failed in the rerun with "File exists", because the folder had been made for it.
- `cp a.csv out` and `shutil.copy('a.csv', 'out')` into a folder were read as writing a file named `out`, so the steps that computed the file were left out.
- A `cd` inside `( )`, `$( )`, `bash -c` or a script, and `os.chdir`, also moved the commands after it. Scripts were then looked for in the wrong folder. A folder that a step only enters now exists in the rerun.
- A file that a later step moved or removed was reported as missing after a correct rerun.
- Files written inside a Python `match` statement were not seen.

Also:

- `verify` names the steps and expected results that were edited after the folder was built.
- A step stopped by `--timeout` or Ctrl-C no longer leaves programs running (macOS and Linux).

## 0.1.0 (2026-12-30)

First release: `steps` lists the commands of a Claude Code session with their files, `build` writes the shortest chain of steps to a result as a folder that can be run again, `verify` runs it in a fresh copy and compares.
