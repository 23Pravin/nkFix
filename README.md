# nkFix

Finds and repairs Nuke scripts that refuse to open, such as the scripts that show the empty
"blank error message" popup. It reads the `.nk` file as text, so the script does not need
to open in Nuke.

Works in **Nuke 15** (PySide2, Python 3.10) and **Nuke 16/17** (PySide6, Python 3.11+).
You can also run it outside Nuke if PySide2 or PySide6 is installed.

![nkFix scanning a script: orphaned clones, an undefined node reference, Windows line endings and a missing gizmo](docs/problems.png)

*All screenshots use a made-up demo script.*

> 🤖 **Built with [Claude](https://claude.ai) by Anthropic.** See [How it was made](#how-it-was-made).

## Install

Copy the `nkFix` folder to a shared location and add it to `NUKE_PATH`, for example
in the studio `init.py`:

```python
nuke.pluginAddPath("/studio/tools/nkFix")
```

The bundled `menu.py` adds **Nuke ▸ Pipeline ▸ nkFix...**. Any Nuke session can open
it, even an empty one, because broken scripts don't need to be open.

## Use

1. **Browse** to the broken script (or drag it onto the window) and press **Scan**.
2. **Problems** tab: every issue found, with what it looks like in Nuke, why it happens
   and a suggested fix. Untick a problem to leave it alone, or pick another fix from the
   **Fix** list. The **In the file** pane shows the lines involved. For orphaned clones
   it also shows the chosen master node, so you can check it before saving.
3. **Save repaired copy...** writes `<name>_repaired.nk`. The original is never changed.
   The copy is checked again automatically, and you can open it in nkFix straight away.
4. If Nuke still fails, go to **Find breaking node (Nuke)** and press **Find breaking
   node**. It runs the script through `Nuke -t`, loading larger and larger parts until it
   fails, and reports the exact node and Nuke's real error text. That result becomes a
   problem with a pass-through fix. Tick **Safe mode** to run Nuke without startup
   scripts, plugins and gizmos. If the script fails normally but loads in safe mode, the
   cause is the pipeline or a plugin, not the file. This step uses a Nuke licence.

   ![Find breaking node: the run log narrowing down to the node that stops loading](docs/find-breaking-node.png)

   ![The result added as a problem, with a pass-through fix](docs/breaking-node-result.png)

   *Illustrative run: a stand-in for `Nuke -t` set to fail at the orphaned clone.*

5. **Nodes** tab: browse every node by group. **Replace selected with pass-through**
   swaps a node or a whole group for a red NoOp/Switch that keeps its connections.
   Use it to test whether a node is the culprit.
6. **Scenarios** tab: the full list of failure scenarios.

## Scenarios detected

| Scenario | Repair |
|---|---|
| Orphaned clones (`clone $C…` whose master is missing). Found in two broken production scripts (a DefocusPlus group, QC groups) | Rebuild the copies from the master (ranked suggestions) or replace them with pass-throughs |
| `push $N…` that refers to a node that was never defined | `push 0` (empty input) |
| Windows CRLF line endings (found in a production script) | Convert to LF |
| NUL or control bytes | Removed |
| Truncated file (crash or full disk while saving) | Cut at the last complete node and close open groups |
| Unclosed Group or stray `end_group` | Add or remove `end_group` |
| A node expects more inputs than exist | Insert empty inputs |
| A group's linked knob points to a missing node | Remove the link |
| Node type that isn't built into Nuke (gizmo or plugin) | Install it, or replace with pass-throughs |
| Duplicate node names | Report only |
| Nuke stops loading at a node (found by the bisect) | Pass-through |
| Script loads in plain Nuke but not in the GUI | Points at startup scripts or the pipeline |

## Command line

```bash
python nkFix.py script.nk                 # open the UI with a script
python nkFix.py --scan script.nk          # print the report (exit code 1 if errors)
python nkFix.py --fix script.nk -o out.nk # apply the default fixes
Nuke15.1 -t nkFix.py --bisect script.nk   # find the breaking node in a terminal
```

`--scan` and `--fix` only need Python 3.10 or newer, with no Qt and no Nuke, so they can
run in batch over a whole show.

## Notes

- The suggested clone master is a heuristic: a node in the same group, written before the
  copies, with the same number of inputs, and closest to them in the node graph. It
  matched the manual analysis in both scripts, but check it in the **In the file** pane.
- Decloned copies are independent nodes. Group controls that were linked to the master
  (for example DefocusPlus *Use GPU* and *Post Upres Filter*) now change only the master.
- Avoid clones in production scripts (Foundry bug ID 361035). Use copies or expression
  links instead.

## How it was made

nkFix was built by 23Pravin together with [Claude](https://claude.ai), Anthropic's AI
assistant, working in Claude Code.

It started with two production comp scripts that Nuke refused to open with a "blank error
message". Claude read the broken `.nk` files as text and found orphaned clones in both of
them, plus Windows line endings in one. From those findings we turned
the investigation into this tool: the parser, the checks, the repair engine, the Qt UI
for Nuke 15 and 17, and the bisect mode. Along the way we tested it on the real scripts
and on scripts broken on purpose.
