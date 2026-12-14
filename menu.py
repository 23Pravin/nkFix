# nkFix menu entry. Either put this folder in NUKE_PATH (this menu.py is
# then picked up automatically) or copy these lines into an existing menu.py.
import nuke
import nkFix

nuke.menu("Nuke").addCommand("Pipeline/nkFix...", nkFix.show)
