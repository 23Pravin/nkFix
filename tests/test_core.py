"""Tests for nkFix_core. Run from the nkFix folder:  python -m unittest discover tests"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import nkFix_core as core  # noqa: E402

HEAD = """#! /usr/local/Nuke15.1v2/Nuke15.1 -nx
version 15.1 v2
Root {
 inputs 0
 name demo.nk
}
"""
READ = """Read {
 inputs 0
 file_type exr
 name Read1
 xpos 0
 ypos 0
}
"""
BLUR = """Blur {
 size {{curve x1 0 x10 5}}
 name Blur1
 xpos 0
 ypos 50
}
"""
SWITCH = """Switch {
 inputs 1
 which 1
 addUserKnob {20 User}
 addUserKnob {3 pick l "Pick {one}"}
 name Switch1
 xpos 0
 ypos 100
}
"""
TAIL = """Grade {
 white 1.2
 name Grade1
 xpos 0
 ypos 150
}
Write {
 file /tmp/out.exr
 name Write1
 xpos 0
 ypos 200
}
"""


def scan(text):
    script = core.NkScript(text=text)
    return script, core.analyse(script)


def fixed(text):
    """Apply the default fixes and return (text, issues left after re-scanning)."""
    script, issues = scan(text)
    out = core.Repairer(script).build(issues)[0]
    return out, scan(out)[1]


def scenarios(issues):
    return [i.scenario for i in issues]


class MissingBrace(unittest.TestCase):
    def test_healthy_script_is_clean(self):
        self.assertEqual(scan(HEAD + READ + BLUR + SWITCH + TAIL)[1], [])

    def test_node_without_closing_brace_keeps_later_nodes(self):
        good = HEAD + READ + BLUR + SWITCH + TAIL
        bad = HEAD + READ + BLUR + SWITCH[:-2] + TAIL
        self.assertEqual(scenarios(scan(bad)[1]), ["missing_brace"])
        out, left = fixed(bad)
        self.assertEqual(out, good)
        self.assertEqual(left, [])

    def test_knob_without_closing_brace_keeps_later_nodes(self):
        bad = HEAD + READ + BLUR + SWITCH.replace("{20 User}", "{20 User") + TAIL
        self.assertEqual(scenarios(scan(bad)[1]), ["missing_brace"])
        out, left = fixed(bad)
        self.assertIn("name Grade1", out)
        self.assertIn("name Write1", out)
        self.assertNotIn("truncated", scenarios(left))
        self.assertNotIn("missing_brace", scenarios(left))

    def test_two_nodes_without_closing_brace(self):
        good = HEAD + READ + BLUR + SWITCH + TAIL
        bad = HEAD + READ + BLUR[:-2] + SWITCH[:-2] + TAIL
        self.assertEqual(scenarios(scan(bad)[1]), ["missing_brace", "missing_brace"])
        out, left = fixed(bad)
        self.assertEqual(out, good)
        self.assertEqual(left, [])

    def test_inside_group(self):
        def group(body):
            return HEAD + READ + "Group {\n name Group1\n}\nInput {\n inputs 0\n name Input1\n}\n" \
                + body + "Output {\n name Output1\n}\nend_group\n" + TAIL
        bad = group(BLUR[:-2])
        self.assertEqual(scenarios(scan(bad)[1]), ["missing_brace"])
        out, left = fixed(bad)
        self.assertEqual(out, group(BLUR))
        self.assertEqual(left, [])

    def test_real_truncation_still_cuts(self):
        bad = HEAD + READ + BLUR + "Switch {\n inputs 1\n whi"
        self.assertEqual(scenarios(scan(bad)[1]), ["truncated"])
        self.assertEqual(fixed(bad)[0].strip(), (HEAD + READ + BLUR).strip())

    def test_truncated_after_missing_brace(self):
        bad = HEAD + READ + BLUR[:-2] + TAIL + "Switch {\n inputs 1\n whi"
        self.assertEqual(sorted(scenarios(scan(bad)[1])), ["missing_brace", "truncated"])
        out, left = fixed(bad)
        self.assertEqual(out.strip(), (HEAD + READ + BLUR + TAIL).strip())
        self.assertEqual(left, [])

    def test_code_in_a_multiline_knob_is_not_a_node(self):
        code = 'NoOp {\n knobChanged "\nBlur {\n name Fake\n}\n"\n name Py1\n whi'
        issues = scan(HEAD + READ + code)[1]
        self.assertEqual(scenarios(issues), ["truncated"])

    def test_missing_quote_does_not_cut_intact_nodes_by_default(self):
        bad = HEAD + READ + BLUR.replace(" name Blur1", ' label "oops\n name Blur1') + TAIL
        issues = scan(bad)[1]
        self.assertEqual(scenarios(issues), ["truncated"])
        self.assertIsNone(issues[0].chosen)
        self.assertIn("name Write1", fixed(bad)[0])

    def test_unclear_place_falls_back_to_passthrough(self):
        # two knobs of the same node each lost a brace
        bad = HEAD + READ + SWITCH.replace("{20 User}", "{20 User").replace('{one}"}', '{one}"') + TAIL
        issues = scan(bad)[1]
        self.assertEqual(scenarios(issues), ["missing_brace"])
        self.assertEqual(issues[0].chosen.kind, "passthrough")
        out, left = fixed(bad)
        self.assertIn("name Switch1_PASSTHRU1", out)
        self.assertIn("name Write1", out)
        self.assertEqual(left, [])


def blink(source):
    return HEAD + READ + 'BlinkScript {\n kernelSource "%s"\n rebuild ""\n name BlinkScript1\n}\n' % source + TAIL


class BlinkAbs(unittest.TestCase):
    def test_abs_is_reported_but_not_changed(self):
        text = blink("kernel K : ImageComputationKernel<ePixelWise> \\{\\n  dst() = abs(src());\\n\\};")
        _, issues = scan(text)
        self.assertEqual(scenarios(issues), ["blink_abs"])
        self.assertFalse(issues[0].fixable)
        self.assertEqual(fixed(text)[0], text)

    def test_fabs_comments_and_other_nodes_are_ignored(self):
        self.assertEqual(scan(blink("  dst() = fabs(src()) + my_abs(1); // abs(x)\\n"))[1], [])
        expr = 'Expression {\n expr0 "abs(r)"\n name Expression1\n}\n'
        self.assertEqual(scan(HEAD + READ + expr + TAIL)[1], [])


def group(body, cls="Group", name="Group1", indent=""):
    """A group with an Input, the given body and an Output, optionally indented like a gizmo file."""
    inner = "Input {\n inputs 0\n name Input1\n}\n" + body + "Output {\n name Output1\n}\n"
    inner = "".join(indent + line for line in inner.splitlines(True))
    return "%s {\n name %s\n}\n%send_group\n" % (cls, name, inner)


ORPHAN = "clone $Cdead {\n xpos 5\n ypos 60\n}\n"


class IndentedGroups(unittest.TestCase):
    def test_nodes_are_read_like_the_unindented_form(self):
        flat = HEAD + READ + group(BLUR + ORPHAN) + TAIL
        deep = HEAD + READ + group(BLUR + ORPHAN, indent=" ") + TAIL
        (s1, i1), (s2, i2) = scan(flat), scan(deep)
        self.assertEqual([(n.label, n.group) for n in s1.nodes()], [(n.label, n.group) for n in s2.nodes()])
        self.assertEqual([(i.scenario, i.line, i.title) for i in i1], [(i.scenario, i.line, i.title) for i in i2])
        self.assertEqual(scenarios(i2), ["orphan_clone"])

    def test_repairs_work_inside(self):
        out, left = fixed(HEAD + READ + group(BLUR + ORPHAN, indent=" ") + TAIL)
        self.assertEqual(left, [])
        self.assertIn("\n Blur {\n  size {{curve x1 0 x10 5}}\n name Blur1_declone1\n", out)

    def test_nested(self):
        inner = group(BLUR, name="Inner", indent=" ")
        script, issues = scan(HEAD + READ + group(inner, indent=" ") + TAIL)
        self.assertEqual(issues, [])
        self.assertIn(("Blur Blur1", ("Group1", "Inner")), [(n.label, n.group) for n in script.nodes()])

    def test_missing_brace_inside(self):
        good = HEAD + READ + group(BLUR + SWITCH, indent=" ") + TAIL
        bad = good.replace("  ypos 50\n }\n", "  ypos 50\n")
        self.assertEqual(scenarios(scan(bad)[1]), ["missing_brace"])
        self.assertEqual(fixed(bad), (good, []))

    def test_missing_brace_on_the_group_itself(self):
        good = HEAD + READ + group(BLUR, indent=" ") + TAIL
        bad = good.replace(" name Group1\n}\n", " name Group1\n")
        self.assertEqual(scenarios(scan(bad)[1]), ["missing_brace"])
        self.assertEqual(fixed(bad), (good, []))


class LiveGroups(unittest.TestCase):
    EMPTY = 'LiveGroup {\n name LiveGroup1\n file /show/live.nk\n}\n'

    def check_healthy(self, text):
        script, issues = scan(text)
        self.assertEqual(issues, [])
        self.assertEqual(fixed(text)[0], text)
        return {n.name: n.group for n in script.nodes()}

    def test_without_contents(self):
        self.check_healthy(HEAD + READ + self.EMPTY + TAIL)
        groups = self.check_healthy(HEAD + READ + group(self.EMPTY + BLUR) + TAIL)
        self.assertEqual(groups["Blur1"], ("Group1",))

    def test_with_contents(self):
        for indent in ("", " "):
            live = group(BLUR, "LiveGroup", "Live1", indent)
            groups = self.check_healthy(HEAD + READ + live + TAIL)
            self.assertEqual(groups["Blur1"], ("Live1",))
            self.assertEqual(groups["Write1"], ())

    def test_with_contents_inside_a_group(self):
        for indent in ("", " "):
            live = group(BLUR, "LiveGroup", "Live1", indent)
            groups = self.check_healthy(HEAD + READ + group(live + SWITCH, indent=indent) + TAIL)
            self.assertEqual(groups["Blur1"], ("Group1", "Live1"))
            self.assertEqual(groups["Switch1"], ("Group1",))

    def test_empty_one_inside_a_full_one(self):
        for indent in ("", " "):
            live = group(self.EMPTY + BLUR, "LiveGroup", "Live1", indent)
            groups = self.check_healthy(HEAD + READ + live + TAIL)
            self.assertEqual(groups["Blur1"], ("Live1",))

    def test_links_into_contents_that_are_not_in_the_file(self):
        link = " addUserKnob {41 size T Blur1.size}\n"
        self.check_healthy(HEAD + READ + self.EMPTY.replace(" file", link + " file") + TAIL)

    def test_problems_inside_are_found(self):
        live = group(BLUR + ORPHAN, "LiveGroup", "Live1")
        self.assertEqual(scenarios(scan(HEAD + READ + live + TAIL)[1]), ["orphan_clone"])

    def test_stray_end_group_is_still_found(self):
        live = group(BLUR, "LiveGroup", "Live1")
        bad = HEAD + READ + live + TAIL + "end_group\n"
        self.assertEqual(scenarios(scan(bad)[1]), ["group_balance"])
        self.assertEqual(fixed(bad), (HEAD + READ + live + TAIL, []))

    def test_truncated_inside(self):
        live = group(BLUR, "LiveGroup", "Live1")
        bad = HEAD + READ + live[:live.index("Output")] + "Switch {\n inp"
        out, left = fixed(bad)
        self.assertTrue(out.rstrip().endswith("end_group"))
        self.assertEqual(left, [])


class OfxNodes(unittest.TestCase):
    KEYLIGHT = "OFXuk.co.thefoundry.keylight.keylight_v201 {\n name Keylight1\n}\n"

    def test_keylight_is_a_built_in_node(self):
        script, issues = scan(HEAD + READ + self.KEYLIGHT + TAIL)
        self.assertEqual(issues, [])
        self.assertIn("Keylight1", [n.name for n in script.nodes()])

    def test_other_plugins_are_reported(self):
        node = "OFXcom.absoft.neatvideo5_v5 {\n name Neat1\n}\n"
        issues = scan(HEAD + READ + node + TAIL)[1]
        self.assertEqual(scenarios(issues), ["unknown_class"])
        self.assertIn("OFX plugin", issues[0].title)

    def test_missing_input_is_found(self):
        self.assertEqual(scenarios(scan(HEAD + self.KEYLIGHT)[1]), ["stack_underflow"])

    def test_clone_master(self):
        master = "clone node7f12|OFXuk.co.thefoundry.keylight.keylight_v201|42 " + self.KEYLIGHT
        text = HEAD + READ + master + "set C1 [stack 0]\nclone $C1 {\n}\n" + TAIL
        self.assertEqual(scan(text)[1], [])


if __name__ == "__main__":
    unittest.main()
