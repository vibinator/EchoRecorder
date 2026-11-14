"""Where saved replays and match reports are looked for by camera_test.py, camera_sim.py and the build scripts.

The ECRanked recorder has a fuller module of this name; this is the part those scripts use. The data folder is the
ECRANKED_DIR environment variable, or the folder "data" next to this file:

    <data>/Replays/<dyson|combustion|fission|surge>/*.echoreplay      saved replays (zip files of /session frames)
    <data>/matches/*.json                                             the recorder's match reports (optional)
"""
import os

APP_DIR = os.path.dirname(os.path.abspath(__file__))


def data_root():
    return os.environ.get("ECRANKED_DIR") or os.path.join(APP_DIR, "data")


def subdir(name):
    return os.path.join(data_root(), name)
