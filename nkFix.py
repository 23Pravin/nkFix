"""
nkFix - find and repair Nuke scripts that refuse to open.

Works in Nuke 15 (PySide2) and Nuke 16/17 (PySide6), or standalone with
PySide2/PySide6 installed. The script is read as text, so it does not need to
open in Nuke.

Inside Nuke (menu.py):
    import nkFix
    nuke.menu("Nuke").addCommand("Pipeline/nkFix...", nkFix.show)

Standalone:
    python nkFix.py [script.nk]          UI
    python nkFix.py --scan script.nk      print the report
    python nkFix.py --fix script.nk [-o out.nk]   apply the default fixes
    python nkFix.py --compare older.nk script.nk  list the nodes missing since an older version
Inside Nuke's terminal mode (used by the UI's "Find breaking node" tab):
    Nuke15.1 -t nkFix.py --bisect script.nk
"""
from __future__ import annotations

import argparse
import glob
import html
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import nkFix_core as core  # noqa: E402

THIS_FILE = os.path.abspath(__file__)


# --------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------
def _cli(argv):
    ap = argparse.ArgumentParser(prog="nkFix", description="Find and repair broken Nuke scripts.")
    ap.add_argument("script", nargs="?", help=".nk file")
    ap.add_argument("--scan", action="store_true", help="print a report and exit")
    ap.add_argument("--fix", action="store_true", help="write a repaired copy with the default fixes")
    ap.add_argument("--compare", metavar="OLDER", help="list the nodes that are in OLDER but not in the script")
    ap.add_argument("-o", "--output", help="repaired file path (default: <name>_repaired.nk)")
    ap.add_argument("--bisect", action="store_true", help="run inside Nuke -t to find the breaking node")
    args = ap.parse_args(argv)

    if args.bisect:
        core.run_bisect(args.script, emit=lambda s: print(s, flush=True))
        return 0
    if args.compare:
        if not args.script:
            ap.error("give the older script, then the newer one")
        result = core.compare(core.NkScript(args.compare), core.NkScript(args.script))
        print(core.comparison_text(result))
        return 1 if result.missing else 0
    if args.scan or args.fix:
        if not args.script:
            ap.error("a script is required")
        script = core.NkScript(args.script)
        issues = core.analyse(script)
        print(core.report_text(script, issues))
        if args.fix:
            out = args.output or default_output(args.script)
            print(core.repair(script, issues, out))
        return 1 if any(i.severity == "error" for i in issues) else 0
    return run_standalone(args.script)


def default_output(path):
    root, ext = os.path.splitext(path)
    return root + "_repaired" + (ext or ".nk")


def guess_nuke_executable(script_path=None):
    """Nuke executable: the running Nuke, then the one named in the script header, then a search."""
    try:
        import nuke
        if getattr(nuke, "EXE_PATH", ""):
            return nuke.EXE_PATH
    except ImportError:
        pass
    if script_path and os.path.isfile(script_path):
        with open(script_path, "rb") as f:
            first = f.readline().decode("utf-8", "replace")
        m = re.search(r"#!\s*(\S+)/lib[nN]uke-(\d+\.\d+)", first)
        if m:
            cand = os.path.join(m.group(1), "Nuke" + m.group(2))
            for c in (cand, cand + ".exe"):
                if os.path.isfile(c):
                    return c
    patterns = ["/usr/local/Nuke*/Nuke*", "/opt/Nuke*/Nuke*", "/opt/Foundry/Nuke*/Nuke*",
                "C:/Program Files/Nuke*/Nuke*.exe",
                "/Applications/Nuke*/Nuke*.app/Contents/MacOS/Nuke*"]
    found = []
    for pat in patterns:
        for p in glob.glob(pat):
            if os.path.isfile(p) and re.match(r"^Nuke\d+\.\d+(\.exe)?$", os.path.basename(p)):
                found.append(p)
    found.sort(key=lambda p: [int(x) for x in re.findall(r"\d+", os.path.basename(p))])
    return found[-1] if found else ""


# --------------------------------------------------------------------------
# UI
# --------------------------------------------------------------------------
def _import_qt():
    try:
        from PySide6 import QtCore, QtGui, QtWidgets
    except ImportError:
        from PySide2 import QtCore, QtGui, QtWidgets
    return QtCore, QtGui, QtWidgets


SEV_COLOURS = {"error": "#e0524c", "warning": "#e0a23a", "info": "#7f9cc4"}


def _exec(obj):
    return (getattr(obj, "exec", None) or getattr(obj, "exec_"))()


def build_window_class():
    QtCore, QtGui, QtWidgets = _import_qt()
    Qt = QtCore.Qt

    class NkFixWindow(QtWidgets.QWidget):
        def __init__(self, parent=None):
            super().__init__(parent)
            self.setWindowFlags(Qt.Window)
            self.setWindowTitle("nkFix %s - Nuke script repair" % core.VERSION)
            self.resize(1280, 820)
            self.setAcceptDrops(True)
            self.script = None
            self.issues = []
            self.comparison = None
            self.suggested_older = ""
            self.proc = None
            self.proc_buffer = ""
            self.result = None
            self.mono = QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.FixedFont)
            self._build()

        # ---- layout --------------------------------------------------
        def _build(self):
            W = QtWidgets
            root = W.QVBoxLayout(self)

            top = W.QHBoxLayout()
            top.addWidget(W.QLabel("Script:"))
            self.path_edit = W.QLineEdit()
            self.path_edit.setPlaceholderText("Choose or drop a .nk file (it does not need to open in Nuke)")
            self.path_edit.returnPressed.connect(self.scan)
            top.addWidget(self.path_edit, 1)
            b = W.QPushButton("Browse...")
            b.clicked.connect(self.browse)
            top.addWidget(b)
            self.scan_btn = W.QPushButton("Scan")
            self.scan_btn.clicked.connect(self.scan)
            top.addWidget(self.scan_btn)
            root.addLayout(top)

            self.summary = W.QLabel("No script loaded.")
            self.summary.setTextFormat(Qt.RichText)
            root.addWidget(self.summary)

            self.tabs = W.QTabWidget()
            root.addWidget(self.tabs, 1)
            self.tabs.addTab(self._build_problems_tab(), "Problems")
            self.tabs.addTab(self._build_nodes_tab(), "Nodes")
            self.tabs.addTab(self._build_compare_tab(), "Compare versions")
            self.tabs.addTab(self._build_bisect_tab(), "Find breaking node (Nuke)")
            self.tabs.addTab(self._build_scenarios_tab(), "Scenarios")

            bottom = W.QHBoxLayout()
            self.status = W.QLabel("")
            bottom.addWidget(self.status, 1)
            self.report_btn = W.QPushButton("Export report...")
            self.report_btn.clicked.connect(self.export_report)
            bottom.addWidget(self.report_btn)
            self.save_btn = W.QPushButton("Save repaired copy...")
            self.save_btn.setDefault(True)
            self.save_btn.clicked.connect(self.save_repaired)
            bottom.addWidget(self.save_btn)
            root.addLayout(bottom)
            self._set_loaded(False)

        def _build_problems_tab(self):
            W = QtWidgets
            split = W.QSplitter(Qt.Horizontal)
            self.issue_tree = W.QTreeWidget()
            self.issue_tree.setHeaderLabels(["Fix", "Severity", "Line", "Problem"])
            self.issue_tree.setRootIsDecorated(False)
            self.issue_tree.setAlternatingRowColors(True)
            self.issue_tree.header().setStretchLastSection(True)
            self.issue_tree.currentItemChanged.connect(self._issue_selected)
            self.issue_tree.itemChanged.connect(self._issue_checked)
            split.addWidget(self.issue_tree)

            right = W.QWidget()
            rl = W.QVBoxLayout(right)
            rl.setContentsMargins(0, 0, 0, 0)
            self.details = W.QTextBrowser()
            self.details.setOpenExternalLinks(False)
            rl.addWidget(self.details, 3)
            fx = W.QHBoxLayout()
            fx.addWidget(W.QLabel("Fix:"))
            self.fix_combo = W.QComboBox()
            self.fix_combo.currentIndexChanged.connect(self._fix_changed)
            fx.addWidget(self.fix_combo, 1)
            rl.addLayout(fx)
            rl.addWidget(W.QLabel("In the file:"))
            self.context = W.QPlainTextEdit()
            self.context.setReadOnly(True)
            self.context.setFont(self.mono)
            self.context.setLineWrapMode(W.QPlainTextEdit.NoWrap)
            rl.addWidget(self.context, 4)
            split.addWidget(right)
            split.setSizes([560, 720])
            return split

        def _build_nodes_tab(self):
            W = QtWidgets
            w = W.QWidget()
            l = W.QVBoxLayout(w)
            row = W.QHBoxLayout()
            self.node_filter = W.QLineEdit()
            self.node_filter.setPlaceholderText("Filter by name or class")
            self.node_filter.textChanged.connect(self._filter_nodes)
            row.addWidget(self.node_filter, 1)
            b = W.QPushButton("Replace selected with pass-through")
            b.setToolTip("Adds a change that swaps the node (or whole group) for a red NoOp/Switch "
                         "keeping its connections: use it to test whether a node is the culprit.")
            b.clicked.connect(self._isolate_selected)
            row.addWidget(b)
            l.addLayout(row)
            self.node_tree = W.QTreeWidget()
            self.node_tree.setHeaderLabels(["Name", "Class", "Line", "Inputs"])
            self.node_tree.setSelectionMode(W.QAbstractItemView.ExtendedSelection)
            self.node_tree.itemDoubleClicked.connect(self._node_context)
            l.addWidget(self.node_tree, 1)
            self.node_ctx = W.QPlainTextEdit()
            self.node_ctx.setReadOnly(True)
            self.node_ctx.setFont(self.mono)
            self.node_ctx.setLineWrapMode(W.QPlainTextEdit.NoWrap)
            self.node_ctx.setMaximumHeight(220)
            l.addWidget(self.node_ctx)
            return w

        def _build_compare_tab(self):
            W = QtWidgets
            w = W.QWidget()
            l = W.QVBoxLayout(w)
            intro = W.QLabel(
                "Lists the nodes that are in an older version but not in the script above: use it when a "
                "script opens but nodes have disappeared. Neither file is changed.")
            intro.setWordWrap(True)
            l.addWidget(intro)
            row = W.QHBoxLayout()
            row.addWidget(W.QLabel("Older version:"))
            self.older_edit = W.QLineEdit()
            self.older_edit.setPlaceholderText("An earlier version, backup or autosave of the same script")
            self.older_edit.returnPressed.connect(self.run_compare)
            row.addWidget(self.older_edit, 1)
            b = W.QPushButton("Browse...")
            b.clicked.connect(self._browse_older)
            row.addWidget(b)
            self.compare_btn = W.QPushButton("Compare")
            self.compare_btn.clicked.connect(self.run_compare)
            row.addWidget(self.compare_btn)
            l.addLayout(row)
            self.compare_summary = W.QLabel("")
            self.compare_summary.setTextFormat(Qt.RichText)
            self.compare_summary.setWordWrap(True)
            l.addWidget(self.compare_summary)
            split = W.QSplitter(Qt.Vertical)
            self.compare_tree = W.QTreeWidget()
            self.compare_tree.setHeaderLabels(["Node", "Group", "Line", "Details"])
            self.compare_tree.currentItemChanged.connect(self._compare_selected)
            split.addWidget(self.compare_tree)
            self.compare_ctx = W.QPlainTextEdit()
            self.compare_ctx.setReadOnly(True)
            self.compare_ctx.setFont(self.mono)
            self.compare_ctx.setLineWrapMode(W.QPlainTextEdit.NoWrap)
            split.addWidget(self.compare_ctx)
            split.setSizes([420, 220])
            l.addWidget(split, 1)
            return w

        def _build_bisect_tab(self):
            W = QtWidgets
            w = W.QWidget()
            l = W.QVBoxLayout(w)
            intro = W.QLabel(
                "Runs the script through Nuke in terminal mode (no popups) and loads larger and larger parts "
                "of it until it fails, to find the exact node that breaks loading and the real error text. "
                "It uses a Nuke licence while running. The original file is not changed.<br>"
                "Tip: run it on a repaired copy (save, then scan the copy) to find the next problem.")
            intro.setWordWrap(True)
            intro.setTextFormat(Qt.RichText)
            l.addWidget(intro)
            row = W.QHBoxLayout()
            row.addWidget(W.QLabel("Nuke executable:"))
            self.nuke_edit = W.QLineEdit(guess_nuke_executable())
            row.addWidget(self.nuke_edit, 1)
            b = W.QPushButton("Browse...")
            b.clicked.connect(self._browse_nuke)
            row.addWidget(b)
            l.addLayout(row)
            row2 = W.QHBoxLayout()
            self.safe_check = W.QCheckBox("Safe mode (--safe: no startup scripts, plugins or gizmos)")
            self.safe_check.setToolTip("If the script breaks normally but loads in safe mode, the problem is in "
                                       "a startup script, plugin or gizmo rather than in the file.")
            row2.addWidget(self.safe_check)
            row2.addStretch(1)
            self.run_btn = W.QPushButton("Find breaking node")
            self.run_btn.clicked.connect(self.run_bisect)
            row2.addWidget(self.run_btn)
            self.stop_btn = W.QPushButton("Stop")
            self.stop_btn.setEnabled(False)
            self.stop_btn.clicked.connect(self._stop_bisect)
            row2.addWidget(self.stop_btn)
            l.addLayout(row2)
            self.log = W.QPlainTextEdit()
            self.log.setReadOnly(True)
            self.log.setFont(self.mono)
            l.addWidget(self.log, 1)
            return w

        def _build_scenarios_tab(self):
            b = QtWidgets.QTextBrowser()
            parts = ["<h2>How .nk scripts break</h2><p>Every scenario nkFix checks for, what it looks "
                     "like in Nuke, why it happens and how it is repaired.</p>"]
            for key, sc in core.SCENARIOS.items():
                if key == "manual":
                    continue
                parts.append(self._scenario_html(sc, level=3))
            b.setHtml("".join(parts))
            return b

        @staticmethod
        def _scenario_html(sc, level=3):
            e = html.escape
            return ("<h%d>%s</h%d><p><b>What you see:</b> %s</p><p><b>Why:</b> %s</p>"
                    "<p><b>Seen in:</b> %s</p><p><b>Repair:</b> %s</p>" % (
                        level, e(sc["title"]), level, e(sc["symptom"]), e(sc["cause"]),
                        e(sc["seen_in"]), e(sc["fix"])))

        # ---- loading ---------------------------------------------------
        def dragEnterEvent(self, ev):
            if ev.mimeData().hasUrls():
                ev.acceptProposedAction()

        def dropEvent(self, ev):
            urls = [u.toLocalFile() for u in ev.mimeData().urls() if u.toLocalFile()]
            if urls:
                self.path_edit.setText(urls[0])
                self.scan()

        def browse(self):
            p, _ = QtWidgets.QFileDialog.getOpenFileName(
                self, "Choose a Nuke script", os.path.dirname(self.path_edit.text()),
                "Nuke scripts (*.nk *.nk~ *.autosave);;All files (*)")
            if p:
                self.path_edit.setText(p)
                self.scan()

        def load(self, path):
            self.path_edit.setText(path)
            self.scan()

        def scan(self):
            path = self.path_edit.text().strip()
            if not path or not os.path.isfile(path):
                self._warn("File not found:\n%s" % path)
                return
            QtWidgets.QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                self.script = core.NkScript(path)
                self.issues = core.analyse(self.script)
            except Exception as e:  # show any parse failure instead of dying
                QtWidgets.QApplication.restoreOverrideCursor()
                self._warn("Could not read the script:\n%s" % e)
                return
            QtWidgets.QApplication.restoreOverrideCursor()
            guess = guess_nuke_executable(path)
            if guess and not self.nuke_edit.text():
                self.nuke_edit.setText(guess)
            self.log.clear()
            self._reset_compare(path)
            self._set_loaded(True)
            self._refresh_issues()
            self._fill_nodes()
            self.tabs.setCurrentIndex(0)

        def _set_loaded(self, ok):
            for w in (self.save_btn, self.report_btn, self.run_btn, self.compare_btn):
                w.setEnabled(ok)

        # ---- problems tab ------------------------------------------------
        def _refresh_issues(self, select_key=None):
            S = self.script
            counts = {k: sum(1 for i in self.issues if i.severity == k) for k in ("error", "warning", "info")}
            parts = ["<b>%s</b>" % html.escape(os.path.basename(S.path)),
                     "Nuke %s" % html.escape(S.version or "?"),
                     "%d nodes" % len(S.nodes())]
            for k in ("error", "warning", "info"):
                parts.append('<span style="color:%s">%d %s%s</span>' % (
                    SEV_COLOURS[k], counts[k], k, "" if counts[k] == 1 else "s"))
            if not self.issues:
                parts.append("No problems found by the text checks. If Nuke still fails, use "
                             "<i>Find breaking node</i>.")
            self.summary.setText(" &nbsp;&middot;&nbsp; ".join(parts))

            t = self.issue_tree
            t.blockSignals(True)
            t.clear()
            sel = None
            for iss in self.issues:
                it = QtWidgets.QTreeWidgetItem(["", iss.severity, str(iss.line), iss.title])
                it.setData(0, Qt.UserRole, iss.key)
                if iss.fixable:
                    it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
                    it.setCheckState(0, Qt.Checked if iss.choice >= 0 else Qt.Unchecked)
                it.setForeground(1, QtGui.QBrush(QtGui.QColor(SEV_COLOURS[iss.severity])))
                it.setToolTip(3, core.SCENARIOS[iss.scenario]["title"])
                t.addTopLevelItem(it)
                if iss.key == select_key:
                    sel = it
            for c in range(3):
                t.resizeColumnToContents(c)
            t.blockSignals(False)
            if t.topLevelItemCount():
                t.setCurrentItem(sel or t.topLevelItem(0))
            else:
                self.details.setHtml("<p>No problems found.</p>")
                self.context.clear()
                self.fix_combo.clear()
            self._update_status()

        def _issue_by_key(self, key):
            return next((i for i in self.issues if i.key == key), None)

        def _current_issue(self):
            it = self.issue_tree.currentItem()
            return self._issue_by_key(it.data(0, Qt.UserRole)) if it else None

        def _issue_selected(self, cur, _prev=None):
            iss = self._issue_by_key(cur.data(0, Qt.UserRole)) if cur else None
            if not iss:
                return
            sc = core.SCENARIOS[iss.scenario]
            e = html.escape
            self.details.setHtml(
                '<h3 style="color:%s">%s</h3><p>%s</p>%s' % (
                    SEV_COLOURS[iss.severity], e(iss.title),
                    e(iss.detail).replace("\n", "<br>") if iss.detail else "",
                    self._scenario_html(sc, level=4)))
            self.fix_combo.blockSignals(True)
            self.fix_combo.clear()
            self.fix_combo.addItem("(do not fix)")
            for f in iss.fixes:
                self.fix_combo.addItem(f.label)
            self.fix_combo.setCurrentIndex(iss.choice + 1)
            self.fix_combo.setEnabled(iss.fixable)
            self.fix_combo.blockSignals(False)
            self._show_context(iss)

        def _show_context(self, iss):
            S = self.script
            blocks = [("Line %d" % iss.line, iss.line - 1)]
            opt = iss.chosen
            if opt and opt.kind == "declone":
                m = S.stmts[opt.params["master"]]
                blocks.append(("Chosen master: %s %s, line %d (its settings are copied into every copy)"
                               % (m.cls, m.name, m.start + 1), m.start))
            if opt and opt.kind == "passthrough":
                st = S.stmts[opt.params["stmt"]]
                blocks.append(("Node to replace: %s, line %d" % (st.label, st.start + 1), st.start))
            out = []
            for title, line0 in blocks:
                out.append("---- %s" % title)
                for n, text, hit in S.context(line0, before=4, after=16):
                    out.append("%s%7d  %s" % (">>" if hit else "  ", n, text))
                out.append("")
            self.context.setPlainText("\n".join(out))

        def _fix_changed(self, idx):
            iss = self._current_issue()
            if not iss:
                return
            iss.choice = idx - 1
            it = self.issue_tree.currentItem()
            if iss.fixable:
                self.issue_tree.blockSignals(True)
                it.setCheckState(0, Qt.Checked if iss.choice >= 0 else Qt.Unchecked)
                self.issue_tree.blockSignals(False)
            self._show_context(iss)
            self._update_status()

        def _issue_checked(self, item, col):
            if col != 0:
                return
            iss = self._issue_by_key(item.data(0, Qt.UserRole))
            if not iss or not iss.fixable:
                return
            if item.checkState(0) == Qt.Checked:
                iss.choice = max(iss.choice, 0)
            else:
                iss.choice = -1
            if item is self.issue_tree.currentItem():
                self.fix_combo.blockSignals(True)
                self.fix_combo.setCurrentIndex(iss.choice + 1)
                self.fix_combo.blockSignals(False)
                self._show_context(iss)
            self._update_status()

        def _update_status(self):
            n = sum(1 for i in self.issues if i.chosen)
            self.status.setText("%d fix(es) selected" % n if self.script else "")

        # ---- nodes tab ---------------------------------------------------
        def _fill_nodes(self):
            t = self.node_tree
            t.clear()
            parents = {(): t.invisibleRootItem()}
            for st in self.script.stmts:
                if st.kind not in ("node", "clone"):
                    continue
                parent = parents.get(st.group)
                if parent is None:
                    parent = t.invisibleRootItem()
                cls = st.cls if st.kind == "node" else "clone $" + st.var
                it = QtWidgets.QTreeWidgetItem([st.name or "-", cls, str(st.start + 1), st.inputs_text or "1"])
                it.setData(0, Qt.UserRole, st.idx)
                parent.addChild(it)
                if st.cls in core.GROUP_CLASSES:
                    parents[st.group + (st.name,)] = it
            for c in range(4):
                t.resizeColumnToContents(c)

        def _filter_nodes(self, text):
            text = text.lower().strip()

            def visit(item):
                any_child = False
                for k in range(item.childCount()):
                    any_child |= visit(item.child(k))
                me = not text or text in item.text(0).lower() or text in item.text(1).lower()
                item.setHidden(not (me or any_child))
                if text and any_child:
                    item.setExpanded(True)
                return me or any_child

            root = self.node_tree.invisibleRootItem()
            for k in range(root.childCount()):
                visit(root.child(k))

        def _node_context(self, item, _col=0):
            st = self.script.stmts[item.data(0, Qt.UserRole)]
            self.node_ctx.setPlainText("\n".join(
                "%s%7d  %s" % (">>" if hit else "  ", n, t)
                for n, t, hit in self.script.context(st.start, before=2, after=25)))

        def _isolate_selected(self):
            items = self.node_tree.selectedItems()
            if not items:
                self._warn("Select one or more nodes first.")
                return
            key = None
            for it in items:
                st = self.script.stmts[it.data(0, Qt.UserRole)]
                iss = core.manual_issue(self.script, st)
                if not self._issue_by_key(iss.key):
                    self.issues.append(iss)
                key = iss.key
            self._refresh_issues(select_key=key)
            self.tabs.setCurrentIndex(0)

        # ---- compare tab -------------------------------------------------
        def _reset_compare(self, path):
            self.comparison = None
            self.compare_tree.clear()
            self.compare_ctx.clear()
            self.compare_summary.setText("")
            if self.older_edit.text() == self.suggested_older:     # keep a file the user chose
                self.suggested_older = core.find_older_version(path)
                self.older_edit.setText(self.suggested_older)

        def _browse_older(self):
            start = self.older_edit.text() or self.path_edit.text()
            p, _ = QtWidgets.QFileDialog.getOpenFileName(
                self, "Choose an older version", os.path.dirname(start),
                "Nuke scripts (*.nk *.nk~ *.autosave);;All files (*)")
            if p:
                self.older_edit.setText(p)
                self.run_compare()

        def run_compare(self):
            if not self.script:
                self._warn("Scan a script first.")
                return
            path = self.older_edit.text().strip()
            if not path or not os.path.isfile(path):
                self._warn("Choose the older version to compare with.")
                return
            if os.path.abspath(path) == os.path.abspath(self.script.path):
                self._warn("Both files are the same. Choose an older version.")
                return
            QtWidgets.QApplication.setOverrideCursor(Qt.WaitCursor)
            error = None
            try:
                self.comparison = core.compare(core.NkScript(path), self.script)
            except Exception as e:  # show any parse failure instead of dying
                error = e
            finally:
                QtWidgets.QApplication.restoreOverrideCursor()
            if error is not None:
                self._warn("Could not compare the scripts:\n%s" % error)
                return
            self._show_comparison()

        def _show_comparison(self):
            c = self.comparison
            colour = SEV_COLOURS["error"] if c.missing else SEV_COLOURS["info"]
            text = '<span style="color:%s"><b>%d missing</b></span>, %d renamed, %d moved, %d added.' % (
                colour, len(c.missing), len(c.renamed), len(c.moved), len(c.added))
            if c.unrelated:
                text += (' <span style="color:%s">Very few nodes match: are these versions of the same '
                         "script?</span>" % SEV_COLOURS["warning"])
            elif c.missing:
                text += (" A missing node may have been deleted on purpose. To get one back, open the older "
                         "script and copy it across.")
            self.compare_summary.setText(text)

            t = self.compare_tree
            t.blockSignals(True)
            t.clear()
            parents = {}

            def section(title, count):
                it = QtWidgets.QTreeWidgetItem(["%s (%d)" % (title, count)])
                t.addTopLevelItem(it)
                return it

            def row(parent, side, st, title, details):
                it = QtWidgets.QTreeWidgetItem([title, core.group_text(st.group), str(st.start + 1), details])
                it.setData(0, Qt.UserRole, side)
                it.setData(1, Qt.UserRole, st.idx)
                parent.addChild(it)
                return it

            top = section("Missing", len(c.missing))
            for m in c.missing:
                details = m.note
                if m.inside:
                    details = "; ".join(x for x in ("%d node(s) inside are missing too" % m.inside, details) if x)
                it = row(parents.get(m.old.group, top), "old", m.old, m.title, details)
                it.setForeground(0, QtGui.QBrush(QtGui.QColor(SEV_COLOURS["error"])))
                if m.inside:
                    parents[m.old.group + (m.old.name,)] = it
            top.setExpanded(True)
            if c.renamed:
                top = section("Renamed (probably)", len(c.renamed))
                for m in c.renamed:
                    row(top, "old", m.old, m.title, "now %s, line %d" % (m.new.name, m.new.start + 1))
            if c.moved:
                top = section("Moved to another group", len(c.moved))
                for m in c.moved:
                    row(top, "old", m.old, m.title, "now in %s" % core.group_text(m.new.group))
            if c.added:
                top = section("Added", len(c.added))
                for st in c.added:
                    row(top, "new", st, st.label, "")
            for k in range(4):
                t.resizeColumnToContents(k)
            t.blockSignals(False)
            self.compare_ctx.clear()
            if c.missing:
                t.setCurrentItem(t.topLevelItem(0).child(0))

        def _compare_selected(self, item, _prev=None):
            side = item.data(0, Qt.UserRole) if item else None
            if not side:
                self.compare_ctx.clear()
                return
            script = self.comparison.old if side == "old" else self.comparison.new
            st = script.stmts[item.data(1, Qt.UserRole)]
            lines = ["---- In the %s script" % ("older" if side == "old" else "newer")]
            lines += ["%s%7d  %s" % (">>" if hit else "  ", n, text)
                      for n, text, hit in script.context(st.start, before=2, after=25)]
            self.compare_ctx.setPlainText("\n".join(lines))

        # ---- bisect tab --------------------------------------------------
        def _browse_nuke(self):
            p, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Nuke executable",
                                                         os.path.dirname(self.nuke_edit.text()))
            if p:
                self.nuke_edit.setText(p)

        def run_bisect(self):
            exe = self.nuke_edit.text().strip()
            if not exe or not os.path.isfile(exe):
                self._warn("Set the Nuke executable first (for example /usr/local/Nuke15.1v2/Nuke15.1).")
                return
            if self.proc is not None:
                return
            self.log.clear()
            args = ["-t"] + (["--safe"] if self.safe_check.isChecked() else []) + [
                THIS_FILE, "--bisect", self.script.path]
            self.log.appendPlainText("$ %s %s\n" % (exe, " ".join(args)))
            self.proc = QtCore.QProcess(self)
            self.proc.setProcessChannelMode(QtCore.QProcess.MergedChannels)
            self.proc.readyReadStandardOutput.connect(self._proc_output)
            self.proc.finished.connect(self._proc_finished)
            self.proc_buffer = ""
            self.result = None
            self.run_btn.setEnabled(False)
            self.stop_btn.setEnabled(True)
            self.proc.start(exe, args)

        def _stop_bisect(self):
            if self.proc is not None:
                self.proc.kill()

        def _proc_output(self):
            data = bytes(self.proc.readAllStandardOutput()).decode("utf-8", "replace")
            self.proc_buffer += data
            while "\n" in self.proc_buffer:
                line, self.proc_buffer = self.proc_buffer.split("\n", 1)
                if line.startswith(core.RESULT_TAG):
                    try:
                        self.result = json.loads(line[len(core.RESULT_TAG):])
                    except ValueError:
                        pass
                self.log.appendPlainText(line.rstrip("\r"))

        def _proc_finished(self, *args):
            self._proc_output()
            if self.proc_buffer.strip():
                self.log.appendPlainText(self.proc_buffer)
            self.proc = None
            self.run_btn.setEnabled(True)
            self.stop_btn.setEnabled(False)
            if not self.result:
                self.log.appendPlainText("\nNuke finished without a result (see the output above).")
                return
            iss = core.bisect_issue(self.script, self.result)
            if self.safe_check.isChecked():
                iss.title += " (safe mode)"
            self.issues = [i for i in self.issues if i.key != "bisect"] + [iss]
            self._refresh_issues(select_key="bisect")
            self.tabs.setCurrentIndex(0)

        # ---- output --------------------------------------------------------
        def save_repaired(self):
            if not self.script:
                return
            if not any(i.chosen for i in self.issues) and not self.script.bad_byte_count:
                self._warn("No fixes are selected.")
                return
            out, _ = QtWidgets.QFileDialog.getSaveFileName(
                self, "Save repaired copy", default_output(self.script.path), "Nuke scripts (*.nk)")
            if not out:
                return
            try:
                msg = core.repair(self.script, self.issues, out)
            except Exception as e:
                self._warn(str(e))
                return
            check = core.analyse(core.NkScript(out))
            left = [i for i in check if i.severity == "error"]
            msg += "\n\nRe-check of the repaired copy: %s." % (
                "no errors left" if not left else "%d error(s) left" % len(left))
            msg += "\n\nScan the repaired copy now? (Do this before running Find breaking node again.)"
            box = QtWidgets.QMessageBox(self)
            box.setWindowTitle("nkFix")
            box.setText(msg)
            box.setStandardButtons(QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No)
            if _exec(box) == QtWidgets.QMessageBox.Yes:
                self.load(out)

        def export_report(self):
            if not self.script:
                return
            out, _ = QtWidgets.QFileDialog.getSaveFileName(
                self, "Export report", os.path.splitext(self.script.path)[0] + "_nkfix.txt",
                "Text (*.txt)")
            if out:
                with open(out, "w", encoding="utf-8") as f:
                    f.write(core.report_text(self.script, self.issues))
                    if self.comparison:
                        f.write("\n\n" + core.comparison_text(self.comparison))
                    if self.log.toPlainText().strip():
                        f.write("\n\nNuke bisect output:\n" + self.log.toPlainText())
                self.status.setText("Report written to %s" % out)

        def _warn(self, text):
            QtWidgets.QMessageBox.warning(self, "nkFix", text)

        def closeEvent(self, ev):
            if self.proc is not None:
                self.proc.kill()
            super().closeEvent(ev)

    return NkFixWindow


_window = None


def show(path=None):
    """Open nkFix (call from a Nuke menu). Keeps one window alive."""
    global _window
    QtCore, QtGui, QtWidgets = _import_qt()
    if _window is None:
        parent = QtWidgets.QApplication.activeWindow()
        _window = build_window_class()(parent)
    if path:
        _window.load(path)
    _window.show()
    _window.raise_()
    _window.activateWindow()
    return _window


def _dark_palette(app, QtGui):
    app.setStyle("Fusion")
    p = QtGui.QPalette()
    c = QtGui.QColor
    roles = QtGui.QPalette
    for role, col in [(roles.Window, c(50, 50, 50)), (roles.WindowText, c(220, 220, 220)),
                      (roles.Base, c(38, 38, 38)), (roles.AlternateBase, c(45, 45, 45)),
                      (roles.Text, c(220, 220, 220)), (roles.Button, c(58, 58, 58)),
                      (roles.ButtonText, c(220, 220, 220)), (roles.Highlight, c(247, 147, 30)),
                      (roles.HighlightedText, c(20, 20, 20)), (roles.ToolTipBase, c(60, 60, 60)),
                      (roles.ToolTipText, c(230, 230, 230)), (roles.Link, c(247, 147, 30))]:
        p.setColor(role, col)
    app.setPalette(p)


def run_standalone(path=None):
    QtCore, QtGui, QtWidgets = _import_qt()
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
    _dark_palette(app, QtGui)
    w = build_window_class()()
    w.show()
    if path:
        w.load(path)
    return _exec(app)


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))
