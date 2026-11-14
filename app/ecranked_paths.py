"""Where the app keeps its data. Default root: E:\\ECRanked  (override with the ECRANKED_DIR environment variable).

    <root>\\Replays        the match replays (APICapture)
    <root>\\matches        one JSON per match, every player's stats by userid          (match_report.py)
    <root>\\events         decoded game events per match                                (decode_events.py)
    <root>\\combat_stats   per-player stats files in the upload format                  (APICapture)
    <root>\\discoveries    registry + log of anything new the recorder has seen         (discoveries.py)

If the drive of the root does not exist (another PC), the app's own folder is used instead. Data that older versions
left next to the app is moved into the new folders the first time they are used (files already there are not touched).
Logs, settings and the reference tables stay next to the app.
"""
import fnmatch
import glob
import gzip
import os
import shutil
import time
import zipfile

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_ROOT = r"E:\ECRanked"
IDLE_SECONDS = 600  # a file touched more recently than this may still be written by a running program: leave it
CLOCK_LINE_NAME = "_clock"  # raw event log line that records real time for the run; not a network message


def replay_parts(session, replay_path):
    """Every saved replay of a match, oldest first. A recorder restart mid match splits it into several files.
    replay_path sits in <root>/<map>/. Old folders also hold copies of one capture under different names and names
    without a time, so order comes from the frames: of parts that overlap in time, only the one with most frames is kept."""
    replay_path = os.path.abspath(replay_path)
    root = os.path.dirname(os.path.dirname(replay_path))
    found = glob.glob(os.path.join(glob.escape(root), "*", "*" + session + "*.echoreplay")) + [replay_path]
    found = list({os.path.normcase(p): p for p in found}.values())
    if len(found) == 1:
        return found
    spans = []  # (first frame time, last frame time, frames, path)
    for path in found:
        span = _replay_span(path)
        if span:
            spans.append(span + (path,))
    kept = []
    for span in sorted(spans):
        if kept and span[0] <= kept[-1][1]:  # overlaps the previous part
            if span[2] > kept[-1][2]:
                kept[-1] = span
        else:
            kept.append(span)
    return [span[3] for span in kept] or [replay_path]


def _replay_span(path):
    """(first frame time text, last frame time text, frames) of a saved replay, or None if it can't be read."""
    first, last, frames = None, None, 0
    try:
        with zipfile.ZipFile(path) as z:
            with z.open(z.namelist()[0]) as fh:
                for line in fh:
                    stamp, _, body = line.partition(b"\t")
                    if body.strip():
                        last = stamp.strip()
                        first = first or last
                        frames += 1
    except (OSError, zipfile.BadZipFile, IndexError, EOFError):
        return None
    return (first, last, frames) if frames else None


def data_root():
    root = os.environ.get("ECRANKED_DIR") or DEFAULT_ROOT
    drive = os.path.splitdrive(root)[0]
    if drive and not os.path.exists(drive + os.sep):
        return APP_DIR
    return root


def open_event_log(path):
    """Open a raw event log for reading in binary: events-<pid>.jsonl, or events-<pid>.jsonl.gz once compressed."""
    return gzip.open(path, "rb") if path.endswith(".gz") else open(path, "rb")


def _adopt(old, new, pattern):
    """Move files from a folder an older version used into the new one; never overwrite, never delete data."""
    if not os.path.isdir(old) or os.path.abspath(old) == os.path.abspath(new):
        return
    for dirpath, _, files in os.walk(old):
        for name in files:
            if not fnmatch.fnmatch(name, pattern):
                continue
            src = os.path.join(dirpath, name)
            try:
                if time.time() - os.path.getmtime(src) < IDLE_SECONDS:
                    continue
            except OSError:
                continue
            dst = os.path.join(new, os.path.relpath(src, old))
            if os.path.exists(dst):
                continue
            try:
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                os.replace(src, dst) if os.path.splitdrive(src)[0].lower() == os.path.splitdrive(dst)[0].lower() else _copy_then_delete(src, dst)
            except OSError:
                pass
    for dirpath, dirs, files in os.walk(old, topdown=False):  # remove folders that are now empty
        try:
            os.rmdir(dirpath)
        except OSError:
            pass


def _copy_then_delete(src, dst):
    """Cross-drive move that cannot lose data: the copy is only kept when the source did not change while copying and
    could be removed; otherwise the copy is dropped and the source stays where it is."""
    part = dst + ".part"
    before = (os.path.getsize(src), os.path.getmtime(src))
    try:
        shutil.copy2(src, part)
        if (os.path.getsize(src), os.path.getmtime(src)) != before or os.path.getsize(part) != before[0]:
            raise OSError("source changed while copying")
        os.remove(src)
        os.replace(part, dst)
    except OSError:
        try:
            os.remove(part)
        except OSError:
            pass


def subdir(name, legacy=None, pattern="*"):
    """<root>\\<name>, created; adopts data from the old location (default: <app folder>\\<name>)."""
    new = os.path.join(data_root(), name)
    try:
        os.makedirs(new, exist_ok=True)
    except OSError:
        new = os.path.join(APP_DIR, name)
        os.makedirs(new, exist_ok=True)
    _adopt(legacy or os.path.join(APP_DIR, name), new, pattern)
    return new
