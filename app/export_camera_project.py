"""Writes the standalone spectator camera project from the recorder's own camera code.

    python export_camera_project.py [target folder]
                 (default: the folder "EchoCombat-Spectator-Camera" beside the EchoRecorder folder)

The camera lives in the recorder: the constants under "--- Camera ---" and the section "Camera" of APICapture.py,
camera_director.py, map_geometry.py and map_free.py. The program needs those and nothing else: no replays and no
files of the recorder's (the map data is inside map_geometry.py and map_free.py). The standalone project (github: EchoCombat-Spectator-Camera) is that same
code with a small program around it that directs one spectator game without recording anything. It is generated, so
the two cannot drift apart: change the camera here, run camera_test.py, run this, then commit the project.

    camera_project/head.py, tail.py     what goes before and after the recorder's camera code in spectator_camera.py
    camera_project/README.md            the project's README
    camera_project/ecranked_paths.py    where its test scripts look for replays (the recorder has a fuller one)
    camera_project/live_test.py         its test of the program itself: spectator_camera.py run against a stand-in
                                        for a game (the part of it that is not the recorder's code - run it after
                                        an export:  python live_test.py  in the project folder)
    camera_project/gitignore.txt        its .gitignore
    camera_project/gitattributes.txt    its .gitattributes (line endings as this script writes them)

It refuses to write a project that could not work: a module that uses a name it does not define, or camera code that
uses a field of a recording slot which the standalone program's stand-in for a slot (Game in tail.py) does not have.

Nothing outside the target folder is written, and nothing in it but the files listed at the end is touched (a .git
folder there stays as it is).
"""
import ast
import builtins
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PARTS = os.path.join(HERE, "camera_project")
COPIED = ("camera_director.py", "map_geometry.py", "map_free.py", "camera_test.py", "camera_sim.py", "build_static_cameras.py",
          "build_map_geometry.py", "build_map_free.py")
# What the program needs to run: these modules and nothing else - no replays, no files of the recorder's (the map data
# is in map_geometry.py and map_free.py; the replays are only for the tests' whole-match checks and the build_ scripts).
NEEDED = ("spectator_camera.py", "camera_director.py", "map_geometry.py", "map_free.py")
BAR = "# " + "=" * 77


def between(text, start, end):
    """The part of `text` from `start` (which must be there exactly once) up to `end`."""
    if text.count(start) != 1:
        raise SystemExit(f"{text.count(start)} matches for {start[:50]!r} in APICapture.py - expected one")
    a = text.index(start)
    return text[a:text.index(end, a)]


def undefined_names(source):
    """Names the module uses that nothing in it defines: the camera code must not have come to lean on something
    in the recorder that is not part of what is taken out here."""
    tree = ast.parse(source)
    defined = set(dir(builtins)) | {"__file__", "__name__", "__doc__"}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.ClassDef, ast.AsyncFunctionDef)):
            defined.add(node.name)
            if not isinstance(node, ast.ClassDef):
                a = node.args
                defined.update(x.arg for x in a.posonlyargs + a.args + a.kwonlyargs)
                defined.update(x.arg for x in (a.vararg, a.kwarg) if x is not None)
        elif isinstance(node, ast.Lambda):
            defined.update(x.arg for x in node.args.args)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            defined.update((n.asname or n.name).split(".")[0] for n in node.names)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            defined.add(node.id)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            defined.add(node.name)
        elif isinstance(node, ast.Global):
            defined.update(node.names)
    used = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)}
    return sorted(used - defined)


def missing_fields(section, tail):
    """Fields of a recording slot that the camera code uses and the standalone program's stand-in for a slot (the
    class Game in tail.py) does not have. The camera code keeps what it knows about a game in the slot it is given;
    a field added in the recorder and forgotten there would only show as an AttributeError in the middle of a match,
    on whatever path uses it (the celebration room, say)."""
    used = set()
    for node in ast.walk(ast.parse(section)):
        if isinstance(node, ast.Attribute):
            owner = node.value
            if (isinstance(owner, ast.Name) and owner.id == "slot") or (
                    isinstance(owner, ast.Attribute) and owner.attr == "slot"
                    and isinstance(owner.value, ast.Name) and owner.value.id == "self"):
                used.add(node.attr)
    game = next(node for node in ast.walk(ast.parse(tail)) if isinstance(node, ast.ClassDef) and node.name == "Game")
    has = set()
    for node in ast.walk(game):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            has.add(node.name)
        elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store) \
                and isinstance(node.value, ast.Name) and node.value.id == "self":
            has.add(node.attr)
    for node in game.body:  # (what the class itself gives every game: index = 0)
        if isinstance(node, ast.Assign):
            has.update(t.id for t in node.targets if isinstance(t, ast.Name))
    return sorted(used - has)


def main():
    target = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.join(
        os.path.dirname(os.path.dirname(HERE)), "EchoCombat-Spectator-Camera")
    with open(os.path.join(HERE, "APICapture.py"), encoding="utf-8") as f:
        recorder = f.read()
    constants = between(recorder, "# --- Camera ---", "DEFAULT_TIMINGS = {")
    section = between(recorder, BAR + "\n# Camera\n" + BAR + "\n", "def record(slot, t, r):")
    with open(os.path.join(PARTS, "head.py"), encoding="utf-8") as f:
        head = f.read()
    with open(os.path.join(PARTS, "tail.py"), encoding="utf-8") as f:
        tail = f.read()
    module = head + constants.rstrip() + "\n\n\n" + section.rstrip() + "\n" + tail
    compile(module, "spectator_camera.py", "exec")
    missing = undefined_names(module)
    if missing:
        raise SystemExit("spectator_camera.py would use names it does not define: " + ", ".join(missing)
                         + "\n(the camera code in APICapture.py uses something outside its two parts: move it into "
                           "them, or give camera_project/head.py a stand-in)")
    missing = missing_fields(section, tail)
    if missing:
        raise SystemExit("the camera code uses fields of a recording slot that the class Game in camera_project/"
                         "tail.py does not have: " + ", ".join(missing) + "\n(give Game.__init__ or Game.new_match "
                         "the same fields as the recorder's Slot)")
    for name in COPIED:
        with open(os.path.join(HERE, name), encoding="utf-8") as f:
            text = f.read()
        if name in NEEDED:
            # what the program runs on must not read files: its data is in the modules themselves
            for tree_node in ast.walk(ast.parse(text)):
                if isinstance(tree_node, ast.Call) and getattr(tree_node.func, "id", None) == "open":
                    raise SystemExit(f"{name} opens a file - the standalone program must run on its own modules alone")
    os.makedirs(target, exist_ok=True)
    written = []

    def write(name, text):
        with open(os.path.join(target, name), "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        written.append(name)

    write("spectator_camera.py", module)
    for name in COPIED:
        shutil.copyfile(os.path.join(HERE, name), os.path.join(target, name))
        written.append(name)
    for name, source in (("README.md", "README.md"), ("ecranked_paths.py", "ecranked_paths.py"),
                         ("live_test.py", "live_test.py"), (".gitignore", "gitignore.txt"),
                         (".gitattributes", "gitattributes.txt")):
        with open(os.path.join(PARTS, source), encoding="utf-8") as f:
            write(name, f.read())
    print(f"wrote {target}:")
    for name in written:
        print(f"   {name:26s} {os.path.getsize(os.path.join(target, name)):8d} bytes")


if __name__ == "__main__":
    main()
