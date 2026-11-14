import asyncio
import base64
import ctypes
import json
import os
import re
import time
from ctypes import wintypes

import psutil
import requests
import simpleobsws


# APICaptureGUI.exe carries this file and runs it on a background thread (settings key "stream_service",
# on by default). OBS port / password / stream key are read from the GUI's APICapture.settings.json
# ("OBS settings..." window) unless the environment variables below are set. Only one thing may control OBS:
# with "Stream to OBS" ticked the GUI's built-in streamer does and this stands by; and a copy of this script
# started by hand stands by while the GUI runs its own copy.
EMBEDDED = False             # set by APICaptureGUI.exe when it runs this inside itself
started_stream = False       # this service started the stream that is live now, so it may stop it on exit
PORT_NUMBER = '4455'         # overridden by env OBS_PORT, else the GUI's saved port
OBS_PASSWORD = None          # overridden by env OBS_PASSWORD, else the GUI's saved (encrypted) password
GUI_EXES = ('apicapturegui.exe', 'apicapture.exe')
SETTINGS_DIRS = (os.path.dirname(os.path.abspath(__file__)),  # beside the program (the .exe, or app\ from source)
                 os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, 'dist'),  # app\ -> ..\dist
                 r'E:\ECRanked\EchoRecorder\dist', os.environ.get('ECRANKED_DIR') or '')
ECHO_EXE = re.compile(r'echovr\d*\.exe', re.IGNORECASE)  # echovr.exe, echovr1.exe, echovr2.exe, ...
DEFAULT_PORT = 6721          # Echo VR's API port when launched without -httpport
API_TIMEOUT = 3              # a loading/hung game accepts the socket but may never answer
POLL_INTERVAL = 5
STOP_DELAY = 90              # keep streaming this long after the last match ends (covers lobby / next match loading)
# A stream that will not start (encoder error, bad key, ...) makes OBS open an error box each time it is asked. Asking
# again every few seconds stacked those boxes until OBS crashed, so failed starts are spaced out instead.
START_CHECK = 8              # seconds after asking OBS to start before deciding whether the stream is really live
START_RETRY = (30, 60, 120)  # waits after the 1st, 2nd, 3rd failed start in a row ...
START_RETRY_LATER = 1800     # ... and after every one from then on

# OBS source (Window Capture or Game Capture) that gets pointed at whichever game is in the match
OBS_CAPTURE_SOURCE = 'Game Capture'
# Mute OBS's Desktop Audio source(s) (which record everything playing on the PC) so the stream only
# has the game's own audio, captured by the source above. Mic sources are left alone.
MUTE_DESKTOP_AUDIO = True
# Twitch stream key. Taken from the TWITCH_STREAM_KEY environment variable so it isn't stored in
# this file. If it's not set, OBS keeps whatever stream service/key is already configured in it.
TWITCH_STREAM_KEY = os.environ.get('TWITCH_STREAM_KEY')
TWITCH_SERVER = 'auto'


# --- Settings shared with APICaptureGUI.exe ----------------------------------------------------

def _dpapi_decrypt(blob):
    """Decrypt a secret the GUI stored with Windows DPAPI (same user, same PC only). None on failure."""
    try:
        data = base64.b64decode(blob)
        class BLOB(ctypes.Structure):
            _fields_ = [('cbData', wintypes.DWORD), ('pbData', ctypes.POINTER(ctypes.c_char))]
        crypt32 = ctypes.WinDLL('crypt32', use_last_error=True)
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        buf = ctypes.create_string_buffer(data, len(data))
        src = BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        out = BLOB()
        if not crypt32.CryptUnprotectData(ctypes.byref(src), None, None, None, None, 0, ctypes.byref(out)):
            return None
        try:
            return ctypes.string_at(out.pbData, out.cbData).decode('utf-8')
        finally:
            kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))
    except Exception:
        return None


def gui_settings():
    for folder in SETTINGS_DIRS:
        path = os.path.join(folder, 'APICapture.settings.json') if folder else ''
        if path and os.path.isfile(path):
            try:
                with open(path, encoding='utf-8-sig') as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return data
            except (OSError, ValueError):
                pass
    return {}


def obs_connection():
    """(port, password) - environment variables first, then what the GUI saved, then the defaults above."""
    settings = gui_settings()
    port = os.environ.get('OBS_PORT') or str(settings.get('obs_port') or PORT_NUMBER)
    password = os.environ.get('OBS_PASSWORD') or OBS_PASSWORD
    if not password and settings.get('obs_password_enc'):
        password = _dpapi_decrypt(settings['obs_password_enc'])
    return port, password


def twitch_key():
    key = TWITCH_STREAM_KEY
    if not key and gui_settings().get('twitch_key_enc'):
        key = _dpapi_decrypt(gui_settings()['twitch_key_enc'])
    return key


def gui_owns_obs():
    """True while something inside APICaptureGUI controls OBS instead of this copy: its built-in streamer
    ('Stream to OBS' on), or, for a copy started by hand, the service it runs itself."""
    running = any((p.info['name'] or '').lower() in GUI_EXES for p in psutil.process_iter(['name']))
    settings = gui_settings()
    builtIn = bool(settings.get('obs_stream', True))
    return running and (builtIn or (not EMBEDDED and bool(settings.get('stream_service', True))))


# Echo VR's built-in HTTP server is not strictly HTTP-compliant. aiohttp's strict parser
# rejects its responses (raising errors that crashed this script whenever the game was
# running), so use requests, which handles it fine, in a worker thread.
_http = requests.Session()


# --- Finding the game that's in a match ------------------------------------------------------

def _process_ports(proc):
    """The API port(s) one echovr.exe could be serving on."""
    ports = set()
    try:
        args = [a.lower() for a in proc.cmdline()]
        for i, arg in enumerate(args):
            if arg == '-httpport' and i + 1 < len(args) and args[i + 1].isdigit():
                ports.add(int(args[i + 1]))
    except psutil.Error:
        pass
    if not ports:
        # No -httpport on the command line (or it couldn't be read): use whatever the game listens on
        try:
            ports = {c.laddr.port for c in proc.net_connections(kind='tcp')
                     if c.status == psutil.CONN_LISTEN}
        except psutil.Error:
            pass
    return ports or {DEFAULT_PORT}


def echo_games():
    """(pid, exe name, port) for every API port of every running echovrN.exe."""
    games = []
    for proc in psutil.process_iter(['name']):
        name = proc.info['name'] or ''
        if ECHO_EXE.fullmatch(name):
            games += [(proc.pid, name, port) for port in sorted(_process_ports(proc))]
    return games


def _in_match_on(port):
    try:
        r = _http.get(f"http://127.0.0.1:{port}/session", timeout=API_TIMEOUT)
        return r.status_code == 200
    except requests.exceptions.RequestException:
        return False


def _games_in_match():
    """Games whose API says they're in a match (200), as (pid, exe name, port)."""
    return [g for g in echo_games() if _in_match_on(g[2])]


async def games_in_match():
    return await asyncio.to_thread(_games_in_match)


# --- Finding that game's window (for the OBS capture source) ---------------------------------

_user32 = ctypes.WinDLL('user32', use_last_error=True)
_EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_user32.EnumWindows.argtypes = [_EnumWindowsProc, wintypes.LPARAM]
_user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.IsWindowVisible.argtypes = [wintypes.HWND]


def _obs_escape(text):
    # OBS stores the window as "title:class:exe" and escapes ':' and '#' inside each part
    return text.replace('#', '#22').replace(':', '#3A')


def obs_window_for(pid, exe):
    """OBS 'window' setting ("title:class:exe") for the main visible window of a process, or None."""
    found = []

    def callback(hwnd, _):
        owner = wintypes.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and _user32.IsWindowVisible(hwnd):
            title, cls = ctypes.create_unicode_buffer(512), ctypes.create_unicode_buffer(256)
            _user32.GetWindowTextW(hwnd, title, 512)
            _user32.GetClassNameW(hwnd, cls, 256)
            if title.value:
                found.append((title.value, cls.value))
                return False  # stop at the first titled window
        return True

    _user32.EnumWindows(_EnumWindowsProc(callback), 0)
    if not found:
        return None
    title, cls = found[0]
    return f"{_obs_escape(title)}:{_obs_escape(cls)}:{_obs_escape(exe)}"


# --- OBS --------------------------------------------------------------------------------------

class OBS:
    """One persistent obs-websocket connection, reconnected on demand."""

    def __init__(self):
        self.ws = None

    async def _connect(self):
        port, password = obs_connection()
        ws = simpleobsws.WebSocketClient(url=f"ws://localhost:{port}", password=password)
        await ws.connect()
        if not await ws.wait_until_identified():
            await ws.disconnect()
            raise ConnectionError("Could not identify with obs-websocket (wrong password?)")
        self.ws = ws

    async def call(self, request_type, data=None):
        if self.ws is None or not self.ws.is_identified():
            await self._connect()
        resp = await self.ws.call(simpleobsws.Request(request_type, data))
        if not resp.ok():
            raise RuntimeError(f"OBS {request_type} failed: {resp.requestStatus.comment}")
        return resp

    async def drop(self):
        if self.ws is not None:
            try:
                await self.ws.disconnect()
            except Exception:
                pass
        self.ws = None


async def capture_game(obs, pid, exe):
    """Point the OBS capture source at this game's window. True on success."""
    window = await asyncio.to_thread(obs_window_for, pid, exe)
    if window is None:
        print(f'No window found for {exe} (pid {pid}) yet')
        return False
    try:
        # 'window' is used by both Window Capture and Game Capture; Game Capture also needs
        # capture_mode set to 'window' to capture a specific window (Window Capture ignores it).
        # priority 2 = "Match executable": every Echo VR window has the same title, so matching
        # by title could grab the wrong instance - the exe name (echovr2.exe etc.) is unique.
        await obs.call('SetInputSettings', {
            'inputName': OBS_CAPTURE_SOURCE,
            # capture_audio (OBS 28+) records only the hooked process's audio, so the stream gets
            # sound from this echovr instance and not every app on the PC.
            'inputSettings': {'window': window, 'capture_mode': 'window', 'priority': 2,
                              'capture_audio': True},
        })
    except RuntimeError as e:
        print(f'Could not switch OBS source "{OBS_CAPTURE_SOURCE}" to {exe}: {e}')
        return False
    print(f'OBS source "{OBS_CAPTURE_SOURCE}" now capturing {exe} (pid {pid})')
    if MUTE_DESKTOP_AUDIO:
        await mute_desktop_audio(obs)
    return True


async def mute_desktop_audio(obs):
    """Mute every Desktop Audio (speaker output) source, so only the game's own audio is streamed."""
    inputs = (await obs.call('GetInputList', {'inputKind': 'wasapi_output_capture'})).responseData['inputs']
    for inp in inputs:
        name = inp['inputName']
        if not (await obs.call('GetInputMute', {'inputName': name})).responseData['inputMuted']:
            await obs.call('SetInputMute', {'inputName': name, 'inputMuted': True})
            print(f'Muted OBS desktop audio source "{name}"')


async def use_twitch(obs):
    key = twitch_key()
    if not key:
        return
    await obs.call('SetStreamServiceSettings', {
        'streamServiceType': 'rtmp_common',
        'streamServiceSettings': {'service': 'Twitch', 'server': TWITCH_SERVER, 'key': key},
    })


async def stop_started_stream():
    """The program is closing: stop the stream if this service started it, so it doesn't run on with nothing
    managing it. A stream that was already live when this started isn't touched."""
    global started_stream
    if started_stream:
        obs = OBS()
        await obs.call('StopStream')
        started_stream = False
        print('Stream stopped')
        await obs.drop()


# --- Main loop --------------------------------------------------------------------------------

async def echo_obs_start():
    global started_stream
    if not twitch_key():
        print('TWITCH_STREAM_KEY not set - streaming to whatever service OBS is already set up for')
    obs = OBS()
    last_in_match = time.monotonic()  # a stream already live at startup also gets the full grace period
    captured_pid = None               # the game the capture source is currently pointed at
    standing_by = False
    last_error = None
    start_failures = 0                # stream starts in a row that did not leave OBS streaming
    next_start = 0.0                  # time.monotonic() before which no new start is asked for
    while True:
        await asyncio.sleep(POLL_INTERVAL)
        if gui_owns_obs():
            if not standing_by:
                print('APICaptureGUI is streaming to OBS itself - standing by')
                standing_by = True
            await obs.drop()
            captured_pid = None
            continue
        if standing_by:
            print('APICaptureGUI is not managing OBS - taking control')
            standing_by = False
            last_in_match = time.monotonic()
        try:
            matches = await games_in_match()
            if matches:
                last_in_match = time.monotonic()
                # Stay on the game we're already showing while it's still in a match,
                # otherwise switch to the first game that is
                pids = [pid for pid, _, _ in matches]
                if captured_pid not in pids:
                    pid, exe, port = matches[0]
                    print(f'Active match on {exe} (port {port})')
                    if await capture_game(obs, pid, exe):
                        captured_pid = pid
            idle = time.monotonic() - last_in_match
            streaming = (await obs.call('GetStreamStatus')).responseData['outputActive']
            if streaming:
                start_failures = 0
            if matches and not streaming and time.monotonic() >= next_start:
                print('Starting Twitch stream')
                wait = START_RETRY[start_failures] if start_failures < len(START_RETRY) else START_RETRY_LATER
                next_start = time.monotonic() + wait  # also covers a start request that raises
                start_failures += 1
                await use_twitch(obs)
                await obs.call('StartStream')
                await asyncio.sleep(START_CHECK)
                if (await obs.call('GetStreamStatus')).responseData['outputActive']:
                    started_stream = True
                    start_failures = 0
                    next_start = 0.0
                else:
                    print(f'OBS did not start streaming (failed start {start_failures} in a row; see the OBS log) - '
                          f'trying again in {wait}s')
            elif not matches and streaming:
                if idle >= STOP_DELAY:
                    print(f'No Echo VR match for {idle:.0f}s - stopping stream')
                    await obs.call('StopStream')
                    started_stream = False
                    captured_pid = None
                else:
                    print(f'No Echo VR match - stopping stream in {STOP_DELAY - idle:.0f}s unless a match starts')
            last_error = None
        except Exception as e:
            if repr(e) != last_error:  # OBS not running is normal: say it once, keep retrying quietly
                print('OBS error:', repr(e), '(will keep retrying)')
                last_error = repr(e)
            await obs.drop()
            captured_pid = None  # re-apply the capture source after reconnecting


if __name__ == '__main__':
    asyncio.run(echo_obs_start())
