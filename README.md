# nkFix

Finds and repairs Nuke scripts that refuse to open, such as the scripts that show the empty
"blank error message" popup. It reads the `.nk` file as text, so the script does not need
to open in Nuke.

Works in **Nuke 15** (PySide2, Python 3.10) and **Nuke 16/17** (PySide6, Python 3.11+).
You can also run it outside Nuke if PySide2 or PySide6 is installed.

![nkFix scanning a script: orphaned clones, an undefined node reference, Windows line endings and a missing gizmo](docs/problems.png)

*All screenshots use a made-up demo script.*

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
6. **Compare versions** tab: for a script that opens but has lost nodes. Choose an older
   version and press **Compare** to list the nodes that are missing from the newer one,
   and the ones that were renamed, moved to another group or added. nkFix suggests the
   previous version number, or the `.nk~` backup, if it is in the same folder.
7. **Scenarios** tab: the full list of failure scenarios.

## Scenarios detected

| Scenario | Repair |
|---|---|
| Orphaned clones (`clone $C…` whose master is missing). Found in two broken production scripts (a DefocusPlus group, QC groups) | Rebuild the copies from the master (ranked suggestions) or replace them with pass-throughs |
| `push $N…` that refers to a node that was never defined | `push 0` (empty input) |
| Windows CRLF line endings (found in a production script) | Convert to LF |
| NUL or control bytes | Removed |
| Truncated file (crash or full disk while saving) | Cut at the last complete node and close open groups |
| Missing closing brace in a node or knob (Foundry bug ID 216719, hand edits) | Add the brace and keep every node after it, or replace only that node with a pass-through |
| Unclosed Group or stray `end_group` | Add or remove `end_group` |
| A node expects more inputs than exist | Insert empty inputs |
| A group's linked knob points to a missing node | Remove the link |
| Node type that isn't built into Nuke (gizmo or plugin) | Install it, or replace with pass-throughs |
| Duplicate node names | Report only |
| BlinkScript kernel that uses `abs()` (Foundry bug ID 602582, some Nuke 15.1 and 15.2 releases) | Report only: change to `fabs()` by hand where the value is a float |
| Nuke stops loading at a node (found by the bisect) | Pass-through |
| Script loads in plain Nuke but not in the GUI | Points at startup scripts or the pipeline |

Nodes inside groups are checked too, whether or not their lines are indented. A LiveGroup is
checked inside when its contents are saved in the script; otherwise only the node itself is.

## Command line

```bash
python nkFix.py script.nk                 # open the UI with a script
python nkFix.py --scan script.nk          # print the report (exit code 1 if errors)
python nkFix.py --fix script.nk -o out.nk # apply the default fixes
python nkFix.py --compare old.nk new.nk   # list nodes missing from new.nk (exit code 1 if any)
Nuke15.1 -t nkFix.py --bisect script.nk   # find the breaking node in a terminal
```

`--scan`, `--fix` and `--compare` only need Python 3.10 or newer, with no Qt and no Nuke, so they can
run in batch over a whole show.

## Notes

- **Compare versions** cannot tell a lost node from one that was deleted on purpose. A
  missing node marked "still mentioned on line ..." is more likely to be a loss. nkFix does
  not restore nodes: open the older script and copy them across.
- The suggested clone master is a heuristic: a node in the same group, written before the
  copies, with the same number of inputs, and closest to them in the node graph. It
  matched the manual analysis in both scripts, but check it in the **In the file** pane.
- Decloned copies are independent nodes. Group controls that were linked to the master
  (for example DefocusPlus *Use GPU* and *Post Upres Filter*) now change only the master.
- Cloned nodes can corrupt a script and delete nodes from it
  ([Foundry bug ID 361035](https://support.foundry.com/hc/en-us/articles/360000465220-ID-361035-Cloned-nodes-can-delete-nodes-and-cause-corruptions-within-Nuke-scripts),
  Foundry login needed). Foundry lists it as fixed in Nuke 15.2v1. In earlier versions,
  avoid clones in production scripts: use copies or expression links instead.
