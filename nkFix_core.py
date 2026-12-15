"""
nkFix_core - scan and repair Nuke (.nk) scripts that refuse to open.

Pure Python (3.10+), no Qt and no Nuke needed: the file is read as text, so it
works on scripts Nuke itself cannot load. Used by the nkFix UI
(nkFix.py) and from the command line.

Scenarios covered (see SCENARIOS below for the full write-ups):
  orphan_clone     clone $Cxxx refers to a clone master that no longer exists
  undefined_var    push $Nxxx refers to a node variable that was never set
  line_endings     Windows CRLF line endings
  bad_bytes        NUL / control bytes inside the file
  truncated        the file ends in the middle of a node (crash / disk full)
  missing_brace    a node or knob lost its closing brace; later nodes are intact
  group_balance    Group without end_group, or a stray end_group
  stack_underflow  a node expects more inputs than are on the stack
  link_knob        a group's linked knob points to a node that does not exist
  unknown_class    node type is not built into Nuke (plugin / gizmo needed)
  duplicate_name   two nodes with the same name in one group
  blink_abs        BlinkScript kernel uses abs(), which can make scripts unopenable
  nuke_break       Nuke itself stops loading at this node (from the bisect)
  pipeline         the file loads in plain Nuke: the failure is in startup code
  manual           a node you chose to replace with a pass-through
"""
from __future__ import annotations

import collections
import json
import os
import re
from dataclasses import dataclass, field

VERSION = "1.3.0"

# --------------------------------------------------------------------------
# Scenario catalogue (shown in the UI and in reports)
# --------------------------------------------------------------------------
SCENARIOS = collections.OrderedDict([
    ("orphan_clone", dict(
        title="Orphaned clones (clone master missing)",
        symptom='Nuke shows an empty "blank error message" popup and the script stops loading '
                'partway (nodes before the group appear, the rest do not).',
        cause="A clone copy is saved as  clone $C1234 {...}  and points to a master that is saved as "
              "clone node...|Class|... {...} followed by  set C1234 [stack 0]. A known Nuke bug "
              "(Foundry ID 361035, 'Cloned nodes can delete nodes and cause corruptions') can lose the "
              "master's definition while its copies remain, so the copies reference a variable that does "
              "not exist (Foundry ID 600654: a 'blank error message' occurs when a variable that does not "
              "exist is referenced inside a Group). Foundry lists 361035 as fixed in Nuke 15.2v1.",
        seen_in="Two production comp scripts (Nuke 15.1): 25 clones inside a DefocusPlus gizmo group, "
                "and 15 clones inside three QC groups.",
        fix="Rebuild every copy as an independent node with the master's settings (de-clone), choosing "
            "the master from the ranked candidates; or replace the copies with pass-through nodes. "
            "Afterwards, avoid clones in versions before Nuke 15.2v1: use plain copies or expression links.")),
    ("undefined_var", dict(
        title="Reference to a node that was never defined",
        symptom='"blank error message" or "unknown variable" while loading; connections missing.',
        cause="push $N1234 connects the next node to a node saved earlier under that variable. If that "
              "node was lost (bad save, bad hand edit, partial copy/paste) the variable does not exist.",
        seen_in="Typical after hand-editing or merging scripts.",
        fix="Replace the reference with  push 0  (an empty input). The node loads with that input "
            "disconnected; reconnect it by hand.")),
    ("line_endings", dict(
        title="Windows (CRLF) line endings",
        symptom="Script was edited or transferred on Windows; can confuse Nuke on Linux and pipeline "
                "tools that parse the file.",
        cause="Nuke writes LF line endings. CRLF usually comes from a Windows text editor, a zip/ftp "
              "transfer or a sync tool.",
        seen_in="A production comp script that had been copied through Windows.",
        fix="Convert to LF line endings.")),
    ("bad_bytes", dict(
        title="NUL or control bytes in the file",
        symptom="Load fails with an empty or garbled error; often only part of the file is read.",
        cause="Crash or network/storage error during save, leaving binary garbage in the text.",
        seen_in="Typical after a crash while saving to a network share.",
        fix="Remove the bytes. Check the surrounding nodes afterwards.")),
    ("truncated", dict(
        title="Truncated file (ends in the middle of a node)",
        symptom="Script loads partially or not at all; the end of the file is cut off.",
        cause="Nuke crashed, the disk/quota filled up, or the network dropped while saving.",
        seen_in="Typical with a full disk or a crash during autosave.",
        fix="Keep everything up to the last complete node and close any open groups. Anything after "
            "the cut is lost: recover it from the previous version or the autosave (.autosave).")),
    ("missing_brace", dict(
        title="Missing closing brace",
        symptom='Nuke reports a "missing close brace" error and loads only part of the script, or nothing.',
        cause="A node or one of its knobs lost its closing }, so everything after it is read as part of "
              "that node. Foundry ID 216719 describes Nuke saving a Switch node this way; a hand edit or a "
              "bad merge can do it too.",
        seen_in="Foundry bug report; typical after hand-editing.",
        fix="Add the missing brace and keep every node after it. If the exact place is unclear, replace "
            "only the broken node with a pass-through.")),
    ("group_balance", dict(
        title="Unclosed Group or stray end_group",
        symptom="Nodes end up in the wrong group, or loading stops with an error.",
        cause="Every Group { } is followed by its contents and an end_group line. A missing or extra "
              "end_group (hand edit, bad merge, truncation) breaks the structure.",
        seen_in="Typical after hand-editing.",
        fix="Add the missing end_group at the end, or remove the stray one.")),
    ("stack_underflow", dict(
        title="Node expects more inputs than exist",
        symptom="Error while loading or wrong connections.",
        cause="Nodes take their inputs from a stack built by the preceding lines. If nodes or push lines "
              "were lost, a node asks for more inputs than are available.",
        seen_in="Typical after hand-editing or partial corruption.",
        fix="Insert empty inputs (push 0) so the node loads; reconnect by hand.")),
    ("link_knob", dict(
        title="Linked knob points to a missing node",
        symptom="Error about a missing knob, or a dead control on a group.",
        cause="Group controls are often links (addUserKnob {41 ... T Node.knob}). If that inner node was "
              "deleted or renamed the link is dangling.",
        seen_in="Edited gizmos and groups.",
        fix="Remove the dangling link line (the control disappears from the group's panel).")),
    ("unknown_class", dict(
        title="Node type is not built into Nuke (plugin or gizmo)",
        symptom='"unknown command" or the node loads as a red error node; on a machine without the '
                "plugin the script may stop loading.",
        cause="Gizmos (for example L_AlphaClean_v03, L_Fuse_v06) and compiled plugins (for example "
              "LD_3DE_Classic_LD_Model) must be installed on every machine and farm node that opens the "
              "script. This check uses a built-in list, so treat it as a hint.",
        seen_in="Production comp scripts using Luma gizmos and 3DEqualizer lens distortion nodes.",
        fix="Install the plugin/gizmo in NUKE_PATH, or replace the nodes with pass-throughs.")),
    ("duplicate_name", dict(
        title="Two nodes with the same name",
        symptom="Nuke silently renames one; expressions that use the name may point at the wrong node.",
        cause="Hand edits or merging scripts.",
        seen_in="Rare.",
        fix="Informational: check expressions that reference the name.")),
    ("blink_abs", dict(
        title="BlinkScript kernel uses abs()",
        symptom="The script saves normally but cannot be opened again.",
        cause="Foundry ID 602582: in some Nuke 15.1 and 15.2 releases, certain BlinkScript nodes that use "
              "abs() can make the saved script unopenable.",
        seen_in="Foundry bug report.",
        fix="Report only. Foundry's workaround is to use fabs() instead of abs() in the kernel. Check "
            "each use by hand: fabs() is for floats, so it can change integer maths.")),
    ("nuke_break", dict(
        title="Nuke stops loading at this node",
        symptom="Found by running the script through Nuke in terminal mode, loading larger and larger "
                "parts of it until it fails.",
        cause="Something in this node (or a gizmo/plugin it needs) makes Nuke reject it. The error Nuke "
              "printed is shown below.",
        seen_in="Use this when the text checks find nothing or the fixes are not enough.",
        fix="Replace the node with a pass-through (rebuild it by hand afterwards) and test again.")),
    ("pipeline", dict(
        title="Script loads in plain Nuke: the failure is in startup code",
        symptom="The bisect could load the whole file, but opening it in the GUI fails.",
        cause="A callback in menu.py/init.py or a pipeline (AYON, studio tools) runs while the script "
              "opens and fails, for example onScriptLoad, knobChanged or a workfile hook.",
        seen_in="Suspect this when many artists' scripts show the same popup.",
        fix="Open the file in a Nuke started without the pipeline (for example with --safe), "
            "then check the startup scripts and the pipeline logs.")),
    ("manual", dict(
        title="Node isolated by hand",
        symptom="You chose to remove this node to test whether it is the cause.",
        cause="-",
        seen_in="-",
        fix="Replace the node with a red pass-through NoOp/Switch that keeps all connections.")),
])

SEVERITY_ORDER = {"error": 0, "warning": 1, "info": 2}

# Built-in node classes of Nuke 15-17 (not exhaustive: used only for a hint).
NATIVE_CLASSES = set("""
AddChannels AddMix AddTimeCode AdjBBox AmbientOcclusion Anaglyph AppendClip ApplyMaterial Assert Axis Axis2
Axis3 Axis4 BackdropNode BasicMaterial Bezier BlackOutside Blend BlinkScript Blur BokehBlur Card Card2 Card3D
CameraTracker CameraTrackerPointCloud Camera Camera2 Camera3 Camera4 ChannelMerge CheckerBoard2 Clamp
ClipTest ColorBars ColorCorrect ColorLookup ColorMatrix ColorTransfer ColorWheel Colorspace CompareMetaData
Constant ContactSheet Convolve Convolve2 Copy CopyBBox CopyCat CopyMetaData CopyRectangle CornerPin2D
Crop CrosstalkGeo Cryptomatte Cube CurveTool Cylinder DeepColorCorrect DeepColorCorrect2 DeepCrop
DeepExpression DeepFromFrames DeepFromImage DeepHoldout DeepHoldout2 DeepMerge DeepMerge2 DeepRead
DeepRecolor DeepReformat DeepSample DeepToImage DeepToImage2 DeepToPoints DeepTransform DeepWrite
Defocus DegrainBlue DegrainSimple Denoise2 DepthGenerator DepthToPoints DepthToPosition Diffuse Difference
Dilate DirectLight DiskCache DisplaceGeo Dissolve Dot DropShadow DustBust EXPTool EdgeBlur EdgeDetect
EdgeDetectWrapper EditGeo Emboss Emission Encryptomatte Environment Erode Expression FillMat FilterErode
Flare FloodFill FrameBlend FrameHold FrameRange Gamma GeoSelect Glint Glow Glow2 GodRays Grade Grain2
Grid GridWarp3 GridWarpTracker Group HSVTool Histogram HueCorrect HueKeyer HueShift IBKColourV3 IBKGizmoV3
IDistort Inference Inpaint Inpaint2 Input Invert JoinViews Keyer Keylight Keymix Kronos Laplacian
LayerContactSheet LensDistortion LensDistortion2 LevelSet Light Light2 Light3 Light4 LightWrap LiveGroup
Log2Lin LogGeo LookupGeo Matrix Median Merge Merge2 MergeExpression MergeGeo MergeMat Mirror Mirror2
MixViews ModelBuilder ModifyMetaData MotionBlur MotionBlur2D MotionBlur3D Multiply NoOp NoTimeBlur Noise
Normals OCIOCDLTransform OCIOColorSpace OCIODisplay OCIOFileTransform OCIOLogConvert OCIOLookTransform
OCIONamedTransform OFlow OFlow2 OneView Output ParticleEmitter PerspDistort Phong PlanarTracker PointCloudGenerator
PointsTo3D Position PositionToPoints PositionToPoints2 PostageStamp Posterize Precomp Premult PrmanRender
Primatte Primatte3 ProcGeo Project3D Project3D2 Radial RadialDistort Ramp RayRender Read ReadGeo ReadGeo2
Reconcile3D Rectangle Reflection Refraction Reformat Relight Remove Retime Root Roto RotoPaint STMap Sampler
Saturation ScanlineRender ScanlineRender2 ScannedGrain Scene Sharpen Shuffle Shuffle1 Shuffle2 ShuffleCopy
ShuffleViews SideBySide SmartVector Soften Specular Sphere SphericalTransform SphericalTransform2 Spotlight
SplineWarp3 Stabilize2D StickyNote Switch Switch3D TemporalMedian Text Text2 Tile TimeBlur TimeClip
TimeDissolve TimeEcho TimeOffset TimeWarp Toe2 Tracker3 Tracker4 Transform TransformGeo TransformMasked
Transmission Trilinear UVProject UVTile2 Ultimatte Unpremult Upscale VectorBlur VectorBlur2 VectorCornerPin
VectorDistort VectorGenerator VectorToMotion ViewMetaData Viewer Wireframe Write WriteGeo ZBlur ZDefocus2
ZMerge ZSlice
GeoScene GeoBind GeoCamera GeoCard GeoCube GeoCylinder GeoSphere GeoTransform GeoMerge GeoImport
GeoExport GeoReference GeoPrune GeoIsolate GeoDisplace GeoNormals GeoProject GeoUVProject GeoCollection
GeoDrawMode GeoPointsToMesh GeoVisibility GeoLight GeoDirectLight GeoPointLight GeoSpotLight
GeoEnvironmentLight GeoAxis GeoMaterial GeoBindMaterial GeoPreviewSurface GeoConstrain
GeoRender GeoSelect GeoEdit GeoAssign GeoLookAt GeoMergeLayers GeoAnimation GeoInstancer
""".split())

NATIVE_OFX = ("OFXuk.co.thefoundry.keylight.",)   # OFX plugins that ship with Nuke
GROUP_CLASSES = ("Group", "Gizmo", "LiveGroup")
NOT_CLONE_MASTERS = {"Dot", "Input", "Output", "BackdropNode", "StickyNote", "Viewer", "Root",
                     "Group", "Gizmo", "LiveGroup"}
NO_STACK_CLASSES = {"BackdropNode", "StickyNote"}  # neither consume nor produce stack entries

CLONE_USE = re.compile(r"^clone \$(\S+) \{")
CLONE_MASTER = re.compile(r"^clone (node\S+) ([A-Za-z_][\w.]*) \{")   # dots: OFXuk.co.thefoundry...
NODE_START = re.compile(r"^([A-Za-z_][\w.]*) \{")
SET_RE = re.compile(r"^set (\S+) \[stack 0\]\s*$")
LINK_RE = re.compile(r"^addUserKnob \{41 \S+.*? T ([A-Za-z_][\w]*)\.([\w.]+)")
_TOKENS = re.compile(r'\\.|[{}"]', re.S)
# A line that starts a new statement. Group contents can be indented, so compare the indentation too.
STMT_START = re.compile(r"^(?:push (?:\$\S+|0)\s*$|set \S+ \[stack 0\]\s*$|end_group\s*$"
                        r"|clone \S+ (?:\S+ )?\{\s*$|[A-Za-z_][\w.]* \{\s*$)")
GROUP_START = re.compile(r"^(?:%s) \{" % "|".join(GROUP_CLASSES))
FIRST_IN_GROUP = re.compile(r"^[A-Z][\w.]* \{\s*$")
BLINK_COMMENTS = re.compile(r"//[^\n]*|/\*.*?\*/", re.S)
BLINK_ABS = re.compile(r"(?<![\w.])abs\s*\(")


# --------------------------------------------------------------------------
# Data model
# --------------------------------------------------------------------------
@dataclass
class Stmt:
    """One top-level statement of the script (a node, push, set, end_group...)."""
    idx: int
    kind: str                 # header root node clone push set end_group other
    start: int                # 0-based first line
    end: int                  # 0-based last line (inclusive)
    group: tuple = ()         # names of the enclosing groups
    cls: str = ""
    name: str = ""
    inputs: int = 1
    inputs_text: str = ""
    xpos: float | None = None
    ypos: float | None = None
    var: str = ""
    knob_lines: list = field(default_factory=list)   # 0-based line idx of top-level knob lines
    group_end: int = -1       # Group nodes: line index of their end_group

    @property
    def label(self):
        if self.kind in ("node", "clone"):
            n = self.name or ("$" + self.var if self.var else "?")
            return "%s %s" % (self.cls or "clone", n)
        return self.kind


@dataclass
class FixOption:
    label: str
    kind: str
    params: dict = field(default_factory=dict)


@dataclass
class Issue:
    key: str
    scenario: str
    severity: str
    line: int                 # 1-based
    title: str
    detail: str = ""
    fixes: list = field(default_factory=list)   # [FixOption]
    choice: int = -1          # index into fixes; -1 = do not fix
    group: tuple = ()

    @property
    def fixable(self):
        return bool(self.fixes)

    @property
    def chosen(self):
        return self.fixes[self.choice] if 0 <= self.choice < len(self.fixes) else None


@dataclass
class BrokenBlock:
    """A statement that lost one or more closing braces."""
    end: int                  # 0-based last line of the statement
    line: int                 # 0-based line to look at (where the brace is missing)
    knob_lines: list
    fixed: list | None        # the statement's lines with the braces added, None if unclear


# --------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------
def _indent(s):
    return len(s) - len(s.lstrip())


def _advance(s, depth, in_quote):
    """Read one line. Returns the new (depth, in_quote); stops when depth reaches 0.

    Quotes start a quoted word only at the beginning of a word, like Tcl.
    """
    for m in _TOKENS.finditer(s):
        t = m.group()
        if t[0] == "\\":
            continue
        if in_quote:
            if t == '"':
                in_quote = False
            continue
        if t == '"':
            p = m.start()
            if depth >= 1 and (p == 0 or s[p - 1] in " \t{"):
                in_quote = True
            continue
        if t == "{":
            depth += 1
        else:
            depth -= 1
            if depth == 0:
                break
    return depth, in_quote


def scan_block(lines, start):
    """Find the end of the {...} block opened on lines[start].

    Returns (end_line, knob_lines) or (None, knob_lines) if the file ends first.
    knob_lines are the lines that start at the node's own level (its knobs).
    """
    depth = 0
    in_quote = False
    knobs = []
    for k in range(start, len(lines)):
        s = lines[k]
        if k > start and depth == 1 and not in_quote:
            knobs.append(k)
        if not in_quote and "{" not in s and "}" not in s and '"' not in s:
            continue
        depth, in_quote = _advance(s, depth, in_quote)
        if depth == 0:
            return k, knobs
    return None, knobs


def find_missing_brace(lines, start):
    """Explain a block that never closes although other statements follow it.

    Returns a BrokenBlock, or None if nothing follows (the file is truncated) or
    the block is inside an open quote, where a "node" may just be script text.
    """
    depth, in_quote = _advance(lines[start], 0, False)
    knob = None       # last line that began at the node's own level
    level = _indent(lines[start])
    is_group = GROUP_START.match(lines[start].lstrip())
    for stop in range(start + 1, len(lines)):
        if not in_quote:
            s = lines[stop].lstrip()
            if STMT_START.match(s):
                extra = _indent(lines[stop]) - level
                if extra <= 0 or (is_group and extra == 1 and FIRST_IN_GROUP.match(s)):
                    break
            if depth == 1:
                knob = stop
        depth, in_quote = _advance(lines[stop], depth, in_quote)
    else:
        return None
    end = stop - 1
    while end > start and not lines[end].strip():
        end -= 1

    # A final "}" line means the node itself was closed, so a knob lost its brace.
    close = lines[start][:level] + "}"
    closed = end > start and lines[end].rstrip() == close
    in_knob = depth if closed else depth - 1
    fixed = list(lines[start:end + 1])
    if not closed:
        fixed.append(close)
    if in_knob and knob is not None:
        fixed[knob - start] += "}" * in_knob
    fixed_end, fixed_knobs = scan_block(fixed, 0)
    if fixed_end == len(fixed) - 1:
        knobs = [start + k for k in fixed_knobs if start + k <= end]
    else:
        fixed = None
        knobs = list(range(start + 1, end + 1))
    return BrokenBlock(end, knob if in_knob and knob is not None else end, knobs, fixed)


def has_complete_node_after(lines, start):
    """True if a complete, named node appears somewhere after lines[start]."""
    for k in range(start + 1, len(lines)):
        s = lines[k].lstrip()
        if NODE_START.match(s) and STMT_START.match(s):
            end, knobs = scan_block(lines, k)
            if end is not None and any(lines[n].lstrip().startswith("name ") for n in knobs):
                return True
    return False


def _inputs_value(text):
    try:
        return sum(int(x) for x in text.split("+"))
    except ValueError:
        return 1


def _num(text):
    try:
        return float(text)
    except ValueError:
        return None


class NkScript:
    """A parsed .nk file."""

    def __init__(self, path=None, text=None):
        self.path = path
        if text is None:
            with open(path, "rb") as f:
                raw = f.read()
            text = raw.decode("utf-8", errors="replace")
        self.crlf_count = text.count("\r\n")
        self.bad_byte_count = len(re.findall(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", text))
        clean = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text.replace("\r\n", "\n").replace("\r", "\n"))
        self.bad_byte_lines = []
        if self.bad_byte_count:
            for n, l in enumerate(text.replace("\r\n", "\n").split("\n"), 1):
                if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", l):
                    self.bad_byte_lines.append(n)
        self.lines = clean.split("\n")
        self.trailing_newline = clean.endswith("\n")
        if self.trailing_newline:
            self.lines.pop()
        self.stmts = []
        self.truncated_at = None      # Stmt where parsing hit EOF inside a block
        self.missing_braces = []      # (Stmt, BrokenBlock)
        self.stray_end_groups = []    # Stmt
        self.open_groups_at_eof = []  # Stmt (Group nodes never closed)
        self.version = ""
        self._parse()

    # ---- parsing -------------------------------------------------------
    def _parse(self):
        """Read the statements, working out which LiveGroups have their contents in the file.

        A LiveGroup can be saved with its contents and an end_group, or as a lone node. An
        end_group that is left over belongs to a LiveGroup that was first read as a lone node.
        """
        blocks = {}        # start line -> scan_block result, so a second pass is cheap
        with_contents = set()
        while True:
            self._read_statements(blocks, with_contents)
            owner = self._livegroup_of_stray_end()
            if owner is None:
                return
            with_contents.add(owner.start)

    def _livegroup_of_stray_end(self):
        for stray in self.stray_end_groups:
            lone = [s for s in self.stmts[:stray.idx] if s.cls == "LiveGroup" and s.group_end < 0]
            # Prefer one that is directly followed by an Input: those only exist inside groups.
            sure = [s for s in lone if self.stmts[s.idx + 1].cls == "Input"]
            if lone:
                return (sure or lone)[-1]
        return None

    def _starts_contents(self, st, at_root):
        """True if the line after this LiveGroup can only be the start of its contents."""
        for k in range(st.end + 1, len(self.lines)):
            s = self.lines[k]
            if s.strip():
                return (_indent(s) > _indent(self.lines[st.start])
                        or (at_root and s.lstrip().startswith("Input {")))
        return False

    def _read_statements(self, blocks, with_contents):
        self.stmts = []
        self.truncated_at = None
        self.missing_braces = []
        self.stray_end_groups = []
        L = self.lines
        i = 0
        group_stack = []   # Stmt of open groups
        while i < len(L):
            s = L[i].lstrip()      # the contents of a group can be indented
            path = tuple(g.name for g in group_stack)
            st = None
            if not s or s.startswith("#"):
                i += 1
                continue
            if s != L[i] and not STMT_START.match(s):
                st = Stmt(len(self.stmts), "other", i, i, path)
            elif s.startswith("version "):
                self.version = s[8:].strip()
                st = Stmt(len(self.stmts), "other", i, i, path)
            elif s.startswith("push "):
                v = s[5:].strip()
                st = Stmt(len(self.stmts), "push", i, i, path, var=v[1:] if v.startswith("$") else v)
            elif SET_RE.match(s):
                st = Stmt(len(self.stmts), "set", i, i, path, var=SET_RE.match(s).group(1))
            elif s.strip() == "end_group":
                st = Stmt(len(self.stmts), "end_group", i, i, path)
                if group_stack:
                    g = group_stack.pop()
                    g.group_end = i
                else:
                    self.stray_end_groups.append(st)
            else:
                m_use = CLONE_USE.match(s)
                m_master = CLONE_MASTER.match(s)
                m_node = NODE_START.match(s)
                if m_use or m_master or m_node:
                    if i not in blocks:
                        blocks[i] = scan_block(L, i)
                    end, knobs = blocks[i]
                    if m_use:
                        st = Stmt(len(self.stmts), "clone", i, i, path, var=m_use.group(1))
                    else:
                        cls = m_master.group(2) if m_master else m_node.group(1)
                        kind = {"define_window_layout_xml": "header", "Root": "root",
                                "add_layer": "other"}.get(cls, "node")
                        st = Stmt(len(self.stmts), kind, i, i, path, cls=cls)
                    broken = find_missing_brace(L, i) if end is None else None
                    if broken is not None:
                        end, knobs = broken.end, broken.knob_lines
                        self.missing_braces.append((st, broken))
                    if end is None:
                        st.end = len(L) - 1
                        self.truncated_at = st
                        self.stmts.append(st)
                        break
                    st.end = end
                    st.knob_lines = knobs
                    self._read_knobs(st)
                    if st.kind == "node" and st.cls in GROUP_CLASSES and (
                            st.cls != "LiveGroup" or i in with_contents
                            or self._starts_contents(st, not group_stack)):
                        group_stack.append(st)
                else:
                    st = Stmt(len(self.stmts), "other", i, i, path)
            self.stmts.append(st)
            i = st.end + 1
        self.open_groups_at_eof = list(group_stack)

    def _read_knobs(self, st):
        for k in st.knob_lines:
            line = self.lines[k].lstrip()
            if line.startswith("name ") and not st.name:
                st.name = line[5:].strip().strip('"')
            elif line.startswith("inputs ") and not st.inputs_text:
                st.inputs_text = line[7:].strip()
                st.inputs = _inputs_value(st.inputs_text)
            elif line.startswith("xpos ") and st.xpos is None:
                st.xpos = _num(line[5:].strip())
            elif line.startswith("ypos ") and st.ypos is None:
                st.ypos = _num(line[5:].strip())

    # ---- helpers -------------------------------------------------------
    def nodes(self):
        return [s for s in self.stmts if s.kind in ("node", "clone")]

    def stmt_at_line(self, line0):
        for s in self.stmts:
            if s.start <= line0 <= s.end:
                return s
        return None

    def names_in_group(self, path):
        return {s.name for s in self.stmts if s.kind == "node" and s.group == tuple(path) and s.name}

    def context(self, line0, before=3, after=12, width=200):
        out = []
        for k in range(max(0, line0 - before), min(len(self.lines), line0 + after + 1)):
            t = self.lines[k]
            if len(t) > width:
                t = t[:width] + " ..."
            out.append((k + 1, t, k == line0))
        return out


# --------------------------------------------------------------------------
# Checks
# --------------------------------------------------------------------------
def rank_clone_masters(script, path, uses):
    """Rank candidate masters for orphaned clone copies.

    Nuke writes a clone's master before its copies and, being a clone, it has
    the same number of inputs. Among those, the master usually sits closest in
    the node graph to its copies. Returns [(score, Stmt)] best first.
    """
    first = min(u.start for u in uses)
    n_in = collections.Counter(u.inputs for u in uses).most_common(1)[0][0]
    cands = []
    for s in script.stmts:
        if (s.kind != "node" or s.group != path or s.start >= first or s.cls in NOT_CLONE_MASTERS
                or s.inputs != n_in):
            continue
        best = None
        for u in uses:
            if None in (s.xpos, s.ypos, u.xpos, u.ypos):
                continue
            d = abs(s.ypos - u.ypos) + 0.25 * abs(s.xpos - u.xpos)
            best = d if best is None else min(best, d)
        if best is None:
            best = 1e6 + (first - s.start)
        cands.append((best, s))
    cands.sort(key=lambda c: c[0])
    return cands


def analyse(script):
    """Run every check. Returns a list of Issue."""
    issues = []
    S = script

    if S.crlf_count:
        issues.append(Issue("eol", "line_endings", "warning", 1,
                            "File has Windows line endings (%d lines)" % S.crlf_count,
                            fixes=[FixOption("Convert to LF line endings", "normalize_eol")], choice=0))
    if S.bad_byte_count:
        issues.append(Issue("badbytes", "bad_bytes", "error", S.bad_byte_lines[0] if S.bad_byte_lines else 1,
                            "%d NUL/control bytes on line(s) %s" % (
                                S.bad_byte_count, ", ".join(map(str, S.bad_byte_lines[:10]))),
                            detail="These bytes are always removed from the repaired copy.",
                            fixes=[FixOption("Remove them (always applied)", "noop")], choice=0))
    if S.truncated_at is not None:
        t = S.truncated_at
        # Never cut by default if that would throw away nodes that look intact.
        intact = has_complete_node_after(S.lines, t.start)
        detail = "Everything from line %d on is incomplete." % (t.start + 1)
        if intact:
            detail = ("Text that looks like complete nodes follows line %d, so this may be a missing quote "
                      "rather than a truncated file. Cutting would remove those nodes, so it is not "
                      "selected: check the node by hand first." % (t.start + 1))
        issues.append(Issue("trunc", "truncated", "error", t.start + 1,
                            "File ends inside %s (line %d): it is truncated" % (t.label, t.start + 1),
                            detail=detail,
                            fixes=[FixOption("Cut at the last complete node and close open groups",
                                             "truncate", {"stmt": t.idx})], choice=-1 if intact else 0,
                            group=t.group))
    for st, broken in S.missing_braces:
        fixes = []
        if broken.fixed is not None:
            fixes.append(FixOption("Add the missing brace and keep everything after it", "replace_block",
                                   {"start": st.start, "end": st.end, "lines": broken.fixed}))
        if st.kind in ("node", "clone"):
            fixes.append(FixOption("Replace %s with a pass-through" % st.label, "passthrough", {"stmt": st.idx}))
        issues.append(Issue("brace%d" % st.start, "missing_brace", "error", broken.line + 1,
                            "%s (line %d) is missing a closing brace" % (st.label, st.start + 1),
                            detail="The brace is missing at or near line %d. The nodes after it are kept. Check "
                                   "this node's settings after the repair." % (broken.line + 1),
                            fixes=fixes, choice=0 if fixes else -1, group=st.group))
    if S.open_groups_at_eof and S.truncated_at is None:
        names = ", ".join(g.name for g in S.open_groups_at_eof)
        issues.append(Issue("opengroups", "group_balance", "error", S.open_groups_at_eof[-1].start + 1,
                            "%d group(s) never closed: %s" % (len(S.open_groups_at_eof), names),
                            fixes=[FixOption("Append the missing end_group lines", "close_groups",
                                             {"count": len(S.open_groups_at_eof)})], choice=0))
    for st in S.stray_end_groups:
        issues.append(Issue("stray%d" % st.start, "group_balance", "error", st.start + 1,
                            "end_group with no open group",
                            fixes=[FixOption("Remove this line", "remove_lines", {"start": st.start, "end": st.start})],
                            choice=0))

    # ---- variables, clones and the node stack -----------------------
    scopes = [dict(vars=set(), stack=[], names=collections.Counter())]
    orphan = collections.OrderedDict()   # (path, var) -> [Stmt]
    for st in S.stmts:
        sc = scopes[-1]
        if st.kind == "set":
            sc["vars"].add(st.var)
        elif st.kind == "push":
            if st.var != "0" and st.var not in sc["vars"]:
                issues.append(Issue("push%d" % st.start, "undefined_var", "error", st.start + 1,
                                    "push $%s: variable never defined%s" % (
                                        st.var, " in group " + "/".join(st.group) if st.group else ""),
                                    fixes=[FixOption("Replace with push 0 (empty input)", "replace_line",
                                                     {"line": st.start, "text": "push 0"})],
                                    choice=0, group=st.group))
            sc["stack"].append(st.var)
        elif st.kind == "end_group":
            if len(scopes) > 1:
                scopes.pop()
        elif st.kind in ("node", "clone"):
            if st.kind == "clone" and st.var not in sc["vars"]:
                orphan.setdefault((st.group, st.var), []).append(st)
            if st.cls in NO_STACK_CLASSES:
                continue
            need = st.inputs
            have = len(sc["stack"])
            if need > have and st.cls != "Viewer":
                issues.append(Issue("under%d" % st.start, "stack_underflow", "error", st.start + 1,
                                    "%s needs %d input(s) but only %d are available" % (st.label, need, have),
                                    fixes=[FixOption("Insert %d empty input(s) (push 0)" % (need - have),
                                                     "insert_before", {"line": st.start,
                                                                       "lines": ["push 0"] * (need - have)})],
                                    choice=0, group=st.group))
            del sc["stack"][max(0, have - need):]
            if st.cls != "Viewer":
                sc["stack"].append(st.name)
            if st.name:
                sc["names"][st.name] += 1
            if st.kind == "node" and st.cls in GROUP_CLASSES and st.group_end >= 0:
                scopes.append(dict(vars=set(), stack=[], names=collections.Counter()))

    for (path, var), uses in orphan.items():
        where = "/".join(path) or "root"
        ranked = rank_clone_masters(S, path, uses)
        fixes = []
        for score, m in ranked[:8]:
            fixes.append(FixOption("De-clone from %s %s (line %d, distance %.0f)" % (
                m.cls, m.name, m.start + 1, score), "declone", {"var": var, "group": path, "master": m.idx}))
        fixes.append(FixOption("Replace the copies with pass-through nodes", "passthrough_clones",
                               {"var": var, "group": path}))
        detail = ("%d copies of clone $%s inside %s reference a master that does not exist "
                  "(lines %s).\n\nThe ranked candidates are nodes in the same group, written before the "
                  "first copy, with the same number of inputs (%d), ordered by distance in the node graph. "
                  "Check the suggestion against the context before saving." % (
                      len(uses), var, where, ", ".join(str(u.start + 1) for u in uses[:12]) +
                      (" ..." if len(uses) > 12 else ""), uses[0].inputs))
        issues.append(Issue("clone:%s:%s" % (where, var), "orphan_clone", "error", uses[0].start + 1,
                            "%d orphaned clone(s) of $%s in %s" % (len(uses), var, where),
                            detail=detail, fixes=fixes, choice=0, group=path))

    # ---- duplicate names -------------------------------------------
    seen = collections.defaultdict(list)
    for st in S.nodes():
        if st.name:
            seen[(st.group, st.name)].append(st)
    for (path, name), sts in seen.items():
        if len(sts) > 1:
            issues.append(Issue("dup:%s:%s" % ("/".join(path), name), "duplicate_name", "info",
                                sts[1].start + 1, "Name %s used %d times in %s" % (
                                    name, len(sts), "/".join(path) or "root"), group=path))

    # ---- linked knobs ------------------------------------------------
    names_by_group = collections.defaultdict(set)
    for st in S.nodes():
        if st.name:
            names_by_group[st.group].add(st.name)
    for st in S.nodes():
        if st.cls == "LiveGroup" and st.group_end < 0:
            continue    # its contents are in another file
        scope = st.group + (st.name,) if st.cls in GROUP_CLASSES else st.group
        for k in st.knob_lines:
            m = LINK_RE.match(S.lines[k].lstrip())
            if not m:
                continue
            target = m.group(1)
            if target in ("root", "parent", "this", "input0", "input1", "input"):
                continue
            if target not in names_by_group.get(scope, set()):
                issues.append(Issue("link%d" % k, "link_knob", "warning", k + 1,
                                    "%s: linked knob points to missing node %s" % (st.label, target),
                                    fixes=[FixOption("Remove this link knob line", "remove_lines",
                                                     {"start": k, "end": k})], choice=-1, group=st.group))

    # ---- BlinkScript kernels -------------------------------------------
    for st in S.nodes():
        if st.cls != "BlinkScript":
            continue
        for k, nxt in zip(st.knob_lines, st.knob_lines[1:] + [st.end]):
            if not S.lines[k].lstrip().startswith("kernelSource "):
                continue
            source = "\n".join(S.lines[k:max(nxt, k + 1)]).replace("\\n", "\n")
            count = len(BLINK_ABS.findall(BLINK_COMMENTS.sub(" ", source)))
            if count:
                issues.append(Issue("abs%d" % st.start, "blink_abs", "warning", k + 1,
                                    "%s: kernel uses abs() %d time(s)" % (st.label, count),
                                    detail="Not changed automatically. Replace abs() with fabs() by hand where "
                                           "the value is a float.", group=st.group))

    # ---- node classes ------------------------------------------------
    unknown = collections.OrderedDict()
    for st in S.stmts:
        if st.kind == "node" and st.cls not in NATIVE_CLASSES and not st.cls.startswith(NATIVE_OFX):
            unknown.setdefault(st.cls, []).append(st)
    for cls, sts in unknown.items():
        plugin = "OFX plugin" if cls.startswith("OFX") else "plugin or gizmo"
        issues.append(Issue("class:%s" % cls, "unknown_class", "info", sts[0].start + 1,
                            "%s: not a built-in node (%s), %d in script" % (cls, plugin, len(sts)),
                            detail="Nodes: " + ", ".join("%s (line %d)" % (s.name, s.start + 1) for s in sts[:20]),
                            fixes=[FixOption("Replace all %s nodes with pass-throughs" % cls,
                                             "passthrough_class", {"cls": cls})], choice=-1))

    issues.sort(key=lambda i: (SEVERITY_ORDER[i.severity], i.line))
    return issues


def bisect_issue(script, result):
    """Turn a bisect result (dict printed by run_bisect) into an Issue."""
    status = result.get("status")
    if status == "loads":
        return Issue("bisect", "pipeline", "warning", 1,
                     "Nuke loaded the whole script in terminal mode",
                     detail="Error output: %s" % (result.get("error") or "none"))
    if status == "root":
        return Issue("bisect", "nuke_break", "error", 1, "Nuke fails on the project settings (Root) block",
                     detail="Error: %s\nCheck the OCIO config, formats and colorspaces in Root."
                            % result.get("error", ""))
    if status != "break":
        return Issue("bisect", "nuke_break", "warning", 1, "Bisect did not finish: %s" % result.get("error", ""))
    line0 = int(result["line"]) - 1
    st = script.stmt_at_line(line0)
    fixes = []
    if st is not None and st.kind in ("node", "clone"):
        fixes.append(FixOption("Replace %s with a pass-through" % st.label, "passthrough", {"stmt": st.idx}))
    return Issue("bisect", "nuke_break", "error", line0 + 1,
                 "Nuke stops loading at %s" % (st.label if st else "line %d" % (line0 + 1)),
                 detail="Statement: %s\nError from Nuke: %s" % (result.get("desc", ""), result.get("error") or "(empty)"),
                 fixes=fixes, choice=0 if fixes else -1, group=st.group if st else ())


def manual_issue(script, st):
    return Issue("manual:%d" % st.start, "manual", "warning", st.start + 1,
                 "Replace %s with a pass-through (manual)" % st.label,
                 fixes=[FixOption("Replace with a pass-through", "passthrough", {"stmt": st.idx})],
                 choice=0, group=st.group)


# --------------------------------------------------------------------------
# Repair
# --------------------------------------------------------------------------
@dataclass
class Edit:
    start: int      # first line replaced (0-based)
    end: int        # last line replaced (inclusive); end = start - 1 means pure insertion
    new: list
    why: str


class Repairer:
    def __init__(self, script):
        self.S = script
        self.used_names = collections.defaultdict(set)
        for st in script.nodes():
            if st.name:
                self.used_names[st.group].add(st.name)
        self.log = []

    def _unique(self, group, base):
        n = 1
        while "%s%d" % (base, n) in self.used_names[group]:
            n += 1
        name = "%s%d" % (base, n)
        self.used_names[group].add(name)
        return name

    def _body(self, st, drop=("name", "xpos", "ypos", "selected", "inputs")):
        out = []
        knob_set = set(st.knob_lines)
        for k in range(st.start + 1, st.end):
            line = self.S.lines[k]
            if k in knob_set and line.lstrip().split(" ", 1)[0] in drop:
                continue
            out.append(line)
        return out

    def _margin(self, st):
        line = self.S.lines[st.start]
        return line[:_indent(line)]

    def _passthrough(self, st, why):
        n = st.inputs
        if st.kind == "node" and st.cls in GROUP_CLASSES:
            end = st.group_end if st.group_end >= 0 else st.end
        else:
            end = st.end
        if n <= 1:
            new = ["NoOp {"] + (["inputs 0"] if n == 0 else [])
        else:
            new = ["Switch {", "inputs %s" % (st.inputs_text or n), "which 0"]
        base = re.sub(r"\W", "_", st.name or st.cls or "node") + "_PASSTHRU"
        name = self._unique(st.group, base)
        label = "nkFix: replaced %s %s. Rebuild it." % (st.cls or "clone", st.name or ("$" + st.var))
        new += ["name %s" % name, "tile_color 0xff0000ff", 'label "%s"' % label.replace('"', "'")]
        if st.xpos is not None:
            new.append("xpos %g" % st.xpos)
        if st.ypos is not None:
            new.append("ypos %g" % st.ypos)
        new.append("}")
        indent = self._margin(st)
        return Edit(st.start, end, [indent + x for x in new], why)

    def edits_for(self, issue):
        opt = issue.chosen
        if opt is None:
            return []
        p = opt.params
        S = self.S
        why = issue.title
        if opt.kind in ("noop", "normalize_eol"):
            return []
        if opt.kind == "replace_line":
            return [Edit(p["line"], p["line"], [p["text"]], why)]
        if opt.kind == "replace_block":
            return [Edit(p["start"], p["end"], list(p["lines"]), why)]
        if opt.kind == "remove_lines":
            return [Edit(p["start"], p["end"], [], why)]
        if opt.kind == "insert_before":
            return [Edit(p["line"], p["line"] - 1, list(p["lines"]), why)]
        if opt.kind == "close_groups":
            n = len(S.lines)
            return [Edit(n, n - 1, ["end_group"] * p["count"], why)]
        if opt.kind == "truncate":
            st = S.stmts[p["stmt"]]
            return [Edit(st.start, len(S.lines) - 1, ["end_group"] * len(st.group), why)]
        if opt.kind == "passthrough":
            return [self._passthrough(S.stmts[p["stmt"]], why)]
        if opt.kind == "passthrough_class":
            return [self._passthrough(st, why) for st in S.stmts
                    if st.kind == "node" and st.cls == p["cls"]]
        uses = [st for st in S.stmts if st.kind == "clone" and st.var == p.get("var")
                and st.group == tuple(p.get("group", ()))]
        if opt.kind == "passthrough_clones":
            return [self._passthrough(u, why) for u in uses]
        if opt.kind == "declone":
            master = S.stmts[p["master"]]
            body = self._body(master)
            base = re.sub(r"\W", "_", master.name or master.cls) + "_declone"
            out = []
            for u in uses:
                extra = [S.lines[k] for k in range(u.start + 1, u.end)]
                inputs = [x for x in extra if x.lstrip().startswith("inputs ")]
                rest = [x for x in extra if not x.lstrip().startswith("inputs ")]
                name = self._unique(u.group, base)
                indent = self._margin(u)
                out.append(Edit(u.start, u.end, [indent + "%s {" % master.cls] + inputs + body
                                + [indent + "name %s" % name] + rest + [indent + "}"], why))
            return out
        raise ValueError("unknown fix kind %s" % opt.kind)

    def build(self, issues, line_endings="lf"):
        """Apply the chosen fixes. Returns (text, applied_edits, skipped_edits)."""
        edits = []
        for iss in issues:
            edits.extend(self.edits_for(iss))
        # keep the widest edit when ranges overlap
        edits.sort(key=lambda e: (e.start, -(e.end - e.start)))
        kept, skipped = [], []
        last_end = -1
        for e in edits:
            is_insert = e.end < e.start
            if (not is_insert and e.start <= last_end) or (is_insert and e.start <= last_end):
                skipped.append(e)
                continue
            kept.append(e)
            if not is_insert:
                last_end = e.end
        out = []
        pos = 0
        for e in kept:
            out.extend(self.S.lines[pos:e.start])
            out.extend(e.new)
            pos = max(pos, e.end + 1, e.start)
        out.extend(self.S.lines[pos:])
        nl = "\r\n" if line_endings == "crlf" else "\n"
        text = nl.join(out) + (nl if self.S.trailing_newline else "")
        return text, kept, skipped


def repair(script, issues, out_path):
    """Write a repaired copy. Returns a short summary string."""
    keep_crlf = any(i.scenario == "line_endings" and i.choice < 0 for i in issues)
    text, kept, skipped = Repairer(script).build(issues, "crlf" if keep_crlf else "lf")
    if os.path.abspath(out_path) == os.path.abspath(script.path or ""):
        raise ValueError("Refusing to overwrite the original file; choose another name.")
    with open(out_path, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    msg = "Wrote %s: %d change(s)" % (out_path, len(kept))
    if skipped:
        msg += ", %d skipped because they overlap a larger change" % len(skipped)
    return msg


# --------------------------------------------------------------------------
# Report
# --------------------------------------------------------------------------
def report_text(script, issues):
    out = ["nkFix %s report" % VERSION, "File: %s" % script.path,
           "Nuke version in file: %s" % (script.version or "?"),
           "Lines: %d   Nodes: %d" % (len(script.lines), len(script.nodes())), ""]
    if not issues:
        out.append("No problems found by the text checks. If Nuke still fails, run the bisect "
                   "(Find breaking node with Nuke).")
    for iss in issues:
        sc = SCENARIOS[iss.scenario]
        out.append("[%s] line %d  %s" % (iss.severity.upper(), iss.line, iss.title))
        out.append("    scenario: %s" % sc["title"])
        if iss.detail:
            for dl in iss.detail.split("\n"):
                out.append("    " + dl)
        if iss.chosen:
            out.append("    fix: %s" % iss.chosen.label)
        out.append("")
    return "\n".join(out)


# --------------------------------------------------------------------------
# Compare with an older version
# --------------------------------------------------------------------------
LAYOUT_KNOBS = {"name", "xpos", "ypos", "selected"}
VERSION_IN_NAME = re.compile(r"(?<=[vV])\d+(?!.*[vV]\d)")
MENTION = re.compile(r"(?<![\w/\\])([A-Za-z_]\w*)\.[A-Za-z_]")


@dataclass
class Change:
    """One node of the older script that is missing, renamed or moved in the newer one."""
    old: Stmt
    title: str                # "Blur Blur1" or "clone of Blur1"
    new: Stmt | None = None
    inside: int = 0           # missing groups: how many of the nodes inside are missing too
    note: str = ""


@dataclass
class Comparison:
    old: NkScript
    new: NkScript
    missing: list = field(default_factory=list)   # [Change], groups before their contents
    renamed: list = field(default_factory=list)   # [Change]
    moved: list = field(default_factory=list)     # [Change]
    added: list = field(default_factory=list)     # [Stmt]
    kept: int = 0

    @property
    def unrelated(self):
        """True if so little matches that these are probably different scripts."""
        return self.kept * 5 < min(len(self.old.nodes()), len(self.new.nodes()))


class _Side:
    """Lookups for one of the two scripts."""

    def __init__(self, script):
        self.S = script
        self.children = collections.defaultdict(list)
        masters = {}          # variable -> name of the node it was set from
        group_at_end = {s.group_end: s for s in script.stmts if s.group_end >= 0}
        self.master = {}      # idx of a clone copy -> name of its master, "" if it is lost
        prev = None
        for st in script.stmts:
            if st.kind == "set" and prev is not None:
                masters[st.var] = self.master.get(prev.idx) or prev.name
            elif st.kind == "end_group":
                prev = group_at_end.get(st.start)
                continue
            if st.kind == "clone":
                self.master[st.idx] = masters.get(st.var, "")
            if st.kind in ("node", "clone"):
                self.children[st.group].append(st)
                prev = st
            elif st.kind != "set":
                prev = None

    def key(self, st):
        """What identifies a node inside its group. Variables change on every save, so they do not count."""
        if st.name:
            return st.name
        return "clone of %s" % self.master[st.idx] if st.kind == "clone" else "unnamed %s" % st.cls

    def title(self, st):
        if st.kind == "clone" and not st.name:
            return "clone of %s" % (self.master[st.idx] or "a lost master")
        return st.label

    def orphan(self, st):
        return st.kind == "clone" and not self.master[st.idx]

    def settings(self, st):
        """The node's knobs without its name and position, plus the names inside a group."""
        knobs = set(st.knob_lines)
        out = []
        for k in range(st.start + 1, st.end):
            line = self.S.lines[k].strip()
            if not (k in knobs and line.split(" ", 1)[0] in LAYOUT_KNOBS):
                out.append(line)
        if st.group_end >= 0:
            out.extend(c.name for c in self.children[st.group + (st.name,)])
        return tuple(out)

    def with_contents(self, st):
        out = [st]
        if st.kind == "node" and st.cls in GROUP_CLASSES:
            for c in self.children[st.group + (st.name,)]:
                out.extend(self.with_contents(c))
        return out


def _base_class(st):
    """Merge2 -> Merge: Nuke upgrades node types when it saves."""
    return st.cls.rstrip("0123456789") if st.kind == "node" else "clone"


def compare(old, new):
    """Find the nodes of the older script that are gone from the newer one. Returns a Comparison."""
    result = Comparison(old, new)
    A, B = _Side(old), _Side(new)
    gone, extra = [], []      # unmatched Stmt of each side, including the contents of groups
    notes = {}                # idx of an old node -> note
    todo = [((), ())]         # (group in old, group in new) pairs whose direct contents are compared

    def matched(a, b):
        result.kept += 1
        if a.kind == b.kind == "node" and a.cls in GROUP_CLASSES and b.cls in GROUP_CLASSES:
            if any(s.cls == "LiveGroup" and s.group_end < 0 for s in (a, b)):
                return        # the contents are in another file on one side
            todo.append((a.group + (a.name,), b.group + (b.name,)))

    while todo:
        path_a, path_b = todo.pop()
        by_key = collections.defaultdict(list)
        for b in B.children[path_b]:
            by_key[B.key(b)].append(b)
        left = []
        for a in A.children[path_a]:
            same = by_key[A.key(a)]
            hit = next((b for b in same if _base_class(a) == _base_class(b)), None)
            if hit is not None:
                same.remove(hit)
                matched(a, hit)
            else:
                if same:
                    notes[a.idx] = "a different node, %s, has this name now" % same[0].cls
                left.append(a)
        spare = [b for b in B.children[path_b] if any(b is x for x in by_key[B.key(b)])]

        # Clone copies that lost their master are still there: do not call them missing.
        orphans = [b for b in spare if B.orphan(b)]
        for a in [a for a in left if a.kind == "clone"]:
            if not orphans:
                break
            hit = next((b for b in orphans if (b.xpos, b.ypos) == (a.xpos, a.ypos)), orphans[0])
            orphans.remove(hit)
            spare.remove(hit)
            left.remove(a)
            result.kept += 1

        # Renamed: the same type with the same settings, or at exactly the same place.
        settings = collections.defaultdict(list)
        places = collections.defaultdict(list)
        for b in spare:
            if b.kind == "node":
                settings[(_base_class(b), B.settings(b))].append(b)
                if b.xpos is not None and b.ypos is not None:
                    places[(_base_class(b), b.xpos, b.ypos)].append(b)
        used = set()
        for a in left:
            hit = None
            if a.kind == "node":
                knobs = A.settings(a)
                options = list(places[(_base_class(a), a.xpos, a.ypos)])
                if any(not k.startswith("inputs ") for k in knobs):
                    options += settings[(_base_class(a), knobs)]
                hit = next((b for b in options if b.idx not in used), None)
            if hit is None:
                gone.extend(A.with_contents(a))
            else:
                used.add(hit.idx)
                result.renamed.append(Change(a, A.title(a), hit))
                matched(a, hit)
        for b in spare:
            if b.idx not in used:
                extra.extend(B.with_contents(b))

    # Moved: the same name, type and settings in another group.
    elsewhere = collections.defaultdict(list)
    for b in extra:
        elsewhere[(B.key(b), _base_class(b), B.settings(b))].append(b)
    moved_old, moved_new, missing = set(), set(), []
    for a in gone:
        options = elsewhere[(A.key(a), _base_class(a), A.settings(a))]
        hit = next((b for b in options if b.group != a.group), None) if a.name else None
        if hit is None:
            missing.append(a)
            continue
        options.remove(hit)
        result.kept += 1
        moved_new.add(hit.idx)
        moved_old.add(a.group + (a.name,))
        if a.group not in moved_old:      # moved along with its group: listed once
            result.moved.append(Change(a, A.title(a), hit))
    result.added = sorted((b for b in extra if b.idx not in moved_new), key=lambda s: s.start)

    # A missing node that something still refers to was probably not deleted on purpose.
    present = {s.name for s in new.nodes()}
    wanted = {a.name for a in missing if a.name and a.name not in present}
    mentions = {}
    if wanted:
        for n, line in enumerate(new.lines, 1):
            if "." in line:
                for name in MENTION.findall(line):
                    if name in wanted:
                        mentions.setdefault(name, n)
    for a in sorted(missing, key=lambda s: s.start):
        path = a.group + (a.name,)
        inside = sum(1 for m in missing if m.group[:len(path)] == path) \
            if a.kind == "node" and a.cls in GROUP_CLASSES else 0
        note = [notes[a.idx]] if a.idx in notes else []
        if a.name in mentions:
            note.append("still mentioned on line %d of the newer script" % mentions[a.name])
        result.missing.append(Change(a, A.title(a), inside=inside, note="; ".join(note)))
    result.renamed.sort(key=lambda c: c.old.start)
    result.moved.sort(key=lambda c: c.old.start)
    return result


def find_older_version(path):
    """The previous numbered version next to the script, else its backup (script.nk~), else ""."""
    folder, base = os.path.split(os.path.abspath(path))
    m = VERSION_IN_NAME.search(base)
    best = None
    if m and os.path.isdir(folder):
        same = re.compile(re.escape(base[:m.start()]) + r"(\d+)" + re.escape(base[m.end():]) + r"$")
        for other in os.listdir(folder):
            o = same.match(other)
            if o and int(o.group(1)) < int(m.group()) and (best is None or int(o.group(1)) > best[0]):
                best = (int(o.group(1)), other)
    if best:
        return os.path.join(folder, best[1])
    backup = os.path.join(folder, base + "~")
    return backup if os.path.isfile(backup) else ""


def group_text(path):
    return "/".join(path) or "main graph"


def comparison_text(c):
    """The comparison as plain text."""
    out = ["nkFix %s comparison" % VERSION,
           "Older: %s (%d nodes)" % (c.old.path, len(c.old.nodes())),
           "Newer: %s (%d nodes)" % (c.new.path, len(c.new.nodes())), ""]
    if c.unrelated:
        out += ["WARNING: very few nodes match. Are these versions of the same script?", ""]
    if not c.missing:
        out += ["No nodes are missing from the newer script.", ""]
    else:
        out.append("MISSING from the newer script: %d" % len(c.missing))
        groups = {m.old.group + (m.old.name,) for m in c.missing if m.inside}
        for m in c.missing:
            if m.old.group in groups:
                continue          # counted with its group
            line = "  %s, in %s (older script, line %d)" % (m.title, group_text(m.old.group), m.old.start + 1)
            if m.inside:
                line += ", with %d node(s) inside" % m.inside
            out.append(line)
            if m.note:
                out.append("      %s" % m.note)
        out += ["", "nkFix cannot tell a lost node from one that was deleted on purpose: check the list.",
                "To get a node back, open the older script and copy it across.", ""]
    for title, changes, text in (
            ("RENAMED (probably)", c.renamed, lambda m: "%s is now %s" % (m.title, m.new.name)),
            ("MOVED to another group", c.moved,
             lambda m: "%s: %s to %s" % (m.title, group_text(m.old.group), group_text(m.new.group)))):
        if changes:
            out.append("%s: %d" % (title, len(changes)))
            out += ["  " + text(m) for m in changes] + [""]
    out.append("Added since the older script: %d" % len(c.added))
    return "\n".join(out)


# --------------------------------------------------------------------------
# Bisect (runs inside Nuke: Nuke -t nkFix.py --bisect file.nk)
# --------------------------------------------------------------------------
RESULT_TAG = "NKFIX_RESULT "


def run_bisect(path, emit=print):
    import tempfile
    import nuke  # only available inside Nuke

    script = NkScript(path)
    L = script.lines
    root = next((s for s in script.stmts if s.kind == "root"), None)
    if root is None:
        emit(RESULT_TAG + json.dumps({"status": "error", "error": "no Root block found"}))
        return
    cuts = [s for s in script.stmts if s.idx > root.idx and s.kind not in ("other",)]
    tmpdir = tempfile.mkdtemp(prefix="nkfix_")

    def prefix(n):
        if n >= len(cuts):
            return "\n".join(L) + "\n"
        st = cuts[n]
        return "\n".join(L[:st.start] + ["end_group"] * len(st.group)) + "\n"

    def load(n, tag):
        p = os.path.join(tmpdir, "probe_%s.nk" % tag)
        with open(p, "w", encoding="utf-8") as f:
            f.write(prefix(n))
        nuke.scriptClear()
        try:
            nuke.scriptSource(p)
            return True, ""
        except Exception as e:  # Nuke raises RuntimeError on load errors
            return False, str(e)

    ok, err = load(len(cuts), "full")
    emit("full script: %s %s" % ("OK" if ok else "FAIL", err))
    if ok:
        emit(RESULT_TAG + json.dumps({"status": "loads", "error": err}))
        return
    ok0, err0 = load(0, "root")
    emit("project settings only: %s %s" % ("OK" if ok0 else "FAIL", err0))
    if not ok0:
        emit(RESULT_TAG + json.dumps({"status": "root", "error": err0}))
        return
    lo, hi = 0, len(cuts)
    while hi - lo > 1:
        mid = (lo + hi) // 2
        ok, _ = load(mid, str(mid))
        emit("first %d of %d statements: %s" % (mid, len(cuts), "OK" if ok else "FAIL"))
        if ok:
            lo = mid
        else:
            hi = mid
    st = cuts[lo]
    _, err = load(hi, "final")
    desc = "%s at line %d inside %s" % (st.label, st.start + 1, "/".join(st.group) or "root")
    emit("breaks at: " + desc)
    emit("error: %r" % err)
    emit(RESULT_TAG + json.dumps({"status": "break", "line": st.start + 1, "desc": desc, "error": err}))
