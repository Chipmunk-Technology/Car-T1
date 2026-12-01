"""Turn a spoken line into a cockpit skill, or into a Cursor model reply.

Cursor models come from the account's own list. The key stays in a file git ignores.
"""

import os
import sys
import time
from pathlib import Path

KEY_PATH = Path(__file__).resolve().parent.parent / ".voice-cursor-key"
AGENT_DIR = Path(__file__).resolve().parent.parent / ".voice-agent"

import subprocess
import tempfile
import threading
import uuid

CULTURES = {"zh-CN", "en-US", "zh-TW"}

SKILLS = (
    ("disconnect", ("disconnect", "断开", "斷開")),
    ("connect", ("connect", "连接", "連接")),
    ("lights-off", ("lights off", "light off", "关灯", "關燈")),
    ("lights-on", ("lights on", "light on", "开灯", "開燈", "灯", "燈")),
    ("stop", ("stop", "park", "停", "刹车", "剎車")),
    ("forward", ("forward", "ahead", "drive", "go", "前进", "前進", "向前")),
    ("back", ("reverse", "back", "后退", "後退", "倒车", "倒車")),
    ("left", ("left", "左转", "左轉")),
    ("right", ("right", "右转", "右轉")),
    ("center", ("straight", "center", "回正")),
    ("cruise", ("cruise", "巡航")),
    ("slow", ("slow", "慢")),
    ("fast", ("fast", "快")),
    ("status", ("status", "how", "状态", "狀態")),
    ("help", ("help", "技能", "what can you")),
)

HELP = "I can connect, stop, drive, reverse, turn, set the speed, and switch the lights."


def skill_for(text: str) -> str:
    folded = " ".join(str(text or "").lower().split())
    if not folded:
        return "help"
    for skill, phrases in SKILLS:
        if any(phrase in folded for phrase in phrases):
            return skill
    return "unknown"


def answer(text: str, status: dict) -> dict:
    """Reply for one utterance. act is false when the car cannot do that skill yet."""
    skill = skill_for(text)
    name = status.get("model") or "The car"
    linked = bool(status.get("linked"))
    state = "connected" if linked else "not connected"
    reason = str(status.get("reason") or "").strip()
    needs_link = skill in {"forward", "back", "left", "right", "center", "stop", "lights-on", "lights-off", "slow", "cruise", "fast"}
    if skill == "status":
        say = f"{name} is {state}. {reason}".strip()
    elif skill == "help" or skill == "unknown":
        say = HELP if skill == "help" else f"I did not catch a skill. {HELP}"
        skill = "help" if skill == "help" else "unknown"
    elif needs_link and not linked:
        say = f"{name} is not connected, so that will not move it. Say connect."
    else:
        say = {
            "connect": f"Connecting {name}.",
            "disconnect": "Disconnecting.",
            "stop": "Stopping.",
            "forward": "Moving forward.",
            "back": "Reversing.",
            "left": "Turning left.",
            "right": "Turning right.",
            "center": "Steering straight.",
            "lights-on": "Lights on.",
            "lights-off": "Lights off.",
            "slow": "Slow.",
            "cruise": "Cruise.",
            "fast": "Fast.",
        }[skill]
    return {"skill": skill, "say": say, "act": not (needs_link and not linked)}


def culture_for(value: str) -> str:
    return value if value in CULTURES else "zh-CN"


def _ps(script: str) -> subprocess.Popen:
    path = Path(tempfile.gettempdir()) / f"rccar-voice-{uuid.uuid4().hex}.ps1"
    path.write_text(script, encoding="utf-8-sig")
    return subprocess.Popen(
        ["powershell", "-NoProfile", "-File", str(path)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


_ear = {"proc": None, "cancel": False}
_mouth = {"proc": None}


def stop_listen() -> None:
    _ear["cancel"] = True
    proc = _ear.get("proc")
    if proc is not None and proc.poll() is None:
        proc.kill()


def listen(culture: str, seconds: int = 8) -> str:
    """Hear one phrase on this computer's microphone.

    Empty when nobody spoke. None when Talk was pressed again to cancel.
    """
    stop_listen()
    _ear["cancel"] = False
    culture = culture_for(culture)
    seconds = max(2, min(12, int(seconds)))
    out = Path(tempfile.gettempdir()) / f"rccar-heard-{uuid.uuid4().hex}.txt"
    script = f"""
Add-Type -AssemblyName System.Speech
$info = [System.Speech.Recognition.SpeechRecognitionEngine]::InstalledRecognizers() | Where-Object {{ $_.Culture.Name -eq '{culture}' }} | Select-Object -First 1
if (-not $info) {{ throw 'No speech recognizer is installed for {culture}.' }}
$engine = New-Object System.Speech.Recognition.SpeechRecognitionEngine($info)
$engine.SetInputToDefaultAudioDevice()
$engine.LoadGrammar((New-Object System.Speech.Recognition.DictationGrammar))
$heard = $engine.Recognize([TimeSpan]::FromSeconds({seconds}))
$engine.Dispose()
$text = ''
if ($heard) {{ $text = $heard.Text }}
[IO.File]::WriteAllText('{out}', $text, (New-Object System.Text.UTF8Encoding $false))
"""
    proc = _ps(script)
    _ear["proc"] = proc
    try:
        proc.wait(timeout=seconds + 8)
    except subprocess.TimeoutExpired:
        proc.kill()
    if _ear["cancel"]:
        return None
    if proc.returncode not in (0, None) or not out.exists():
        raise RuntimeError("The microphone did not start.")
    return out.read_text(encoding="utf-8").strip()


def speak(text: str, culture: str = "zh-CN") -> None:
    """Say one sentence on this computer's speakers, in the language being used."""
    spoken = " ".join(str(text or "").split())[:400]
    if not spoken:
        return
    proc = _mouth.get("proc")
    if proc is not None and proc.poll() is None:
        proc.kill()
    culture = culture_for(culture)
    safe = spoken.replace("'", "''")
    script = f"""
Add-Type -AssemblyName System.Speech
$voice = New-Object System.Speech.Synthesis.SpeechSynthesizer
$match = $voice.GetInstalledVoices() | Where-Object {{ $_.VoiceInfo.Culture.Name -eq '{culture}' }} | Select-Object -First 1
if ($match) {{ $voice.SelectVoice($match.VoiceInfo.Name) }}
$voice.Speak('{safe}')
"""
    _mouth["proc"] = _ps(script)


def speak_later(text: str, culture: str = "zh-CN") -> None:
    threading.Thread(target=speak, args=(text, culture), daemon=True).start()


def _windows_bridge_can_start() -> None:
    """The SDK waits on the bridge pipe with select(), which Windows rejects."""
    if sys.platform != "win32":
        return
    import cursor_sdk._bridge as bridge

    if getattr(bridge._read_discovery, "_windows_poll", False):
        return

    def _read_discovery(process, timeout, lines=None):
        if process.stderr is None:
            raise bridge.CursorSDKError("Bridge process stderr is unavailable")
        buffered = lines if lines is not None else bridge.StderrLines()
        stderr_fd = process.stderr.fileno()
        os.set_blocking(stderr_fd, False)
        deadline = time.monotonic() + timeout
        stderr_lines: list[str] = []

        def drain():
            while True:
                try:
                    chunk = os.read(stderr_fd, 8192)
                except BlockingIOError:
                    return None
                if not chunk:
                    last = buffered.finish()
                    if last is not None:
                        stderr_lines.append(last)
                        return bridge.parse_discovery_line(last)
                    return None
                buffered.feed(chunk)
                while (line := buffered.pop_line()) is not None:
                    stderr_lines.append(line)
                    found = bridge.parse_discovery_line(line)
                    if found is not None:
                        return found

        try:
            while time.monotonic() < deadline:
                found = drain()
                if found is not None:
                    return found
                if process.poll() is not None:
                    found = drain()
                    if found is not None:
                        return found
                    raise bridge.CursorSDKError(
                        f"Bridge exited before discovery with status {process.returncode}: "
                        + "".join(stderr_lines)
                    )
                time.sleep(0.05)
            raise bridge.CursorSDKError("Timed out waiting for bridge discovery")
        finally:
            os.set_blocking(stderr_fd, True)

    _read_discovery._windows_poll = True
    bridge._read_discovery = _read_discovery


def _public_error(exc: Exception, key: str) -> str:
    text = str(exc).replace(key, "the key") if key else str(exc)
    return " ".join(text.split())[:240]


def cursor_key() -> str:
    env = os.environ.get("CURSOR_API_KEY", "").strip()
    if env:
        return env
    if KEY_PATH.is_file():
        return KEY_PATH.read_text(encoding="utf-8").strip()
    return ""


def save_cursor_key(value: str) -> None:
    text = str(value or "").strip()
    if not text:
        if KEY_PATH.exists():
            KEY_PATH.unlink()
        return
    KEY_PATH.write_text(text, encoding="utf-8")


def cursor_models() -> dict:
    """Models this Cursor account can run. Empty until a key is saved."""
    key = cursor_key()
    if not key:
        return {
            "connected": False,
            "models": [],
            "reason": "Paste a Cursor API key, then press Load models.",
        }
    _windows_bridge_can_start()
    try:
        from cursor_sdk import AuthenticationError, Cursor
        from cursor_sdk import CursorAgentError

        found = Cursor.models.list(api_key=key)
    except AuthenticationError:
        return {
            "connected": False,
            "models": [],
            "reason": "Cursor rejected that key. Create one under Dashboard, Integrations.",
        }
    except CursorAgentError as exc:
        return {"connected": False, "models": [], "reason": _public_error(exc, key)}
    except Exception as exc:
        return {"connected": False, "models": [], "reason": _public_error(exc, key)}
    models = []
    for model in found:
        if model.variants:
            for variant in model.variants:
                models.append({
                    "id": model.id,
                    "name": variant.display_name or model.display_name or model.id,
                    "params": [{"id": item.id, "value": item.value} for item in variant.params],
                })
        else:
            models.append({
                "id": model.id,
                "name": model.display_name or model.id,
                "params": [],
            })
    return {"connected": True, "models": models, "reason": "Cursor connected."}


def ask_cursor(model_id: str, text: str, status: dict, params: list | None = None) -> str:
    """One spoken reply from a Cursor model. The agent gets no tools."""
    from cursor_sdk import Agent, AgentOptions, LocalAgentOptions, ModelParameterValue, ModelSelection

    _windows_bridge_can_start()
    key = cursor_key()
    if not key:
        raise RuntimeError("Cursor is not connected. Paste an API key first.")
    AGENT_DIR.mkdir(exist_ok=True)
    selection = ModelSelection(
        id=str(model_id),
        params=tuple(
            ModelParameterValue(id=str(item.get("id", "")), value=str(item.get("value", "")))
            for item in (params or [])
            if item.get("id")
        ),
    )
    name = status.get("model") or "the car"
    prompt = (
        "You are speaking out loud to the driver. Reply with one or two short sentences only. "
        "Do not use tools, edit files, or run commands.\n"
        f"Car {name}. Connected: {bool(status.get('linked'))}. "
        f"Mode: {status.get('driveMode') or 'unknown'}. {status.get('reason') or ''}\n"
        f"Driver said: {text}"
    )
    result = Agent.prompt(
        prompt,
        AgentOptions(
            api_key=key,
            model=selection,
            tools=[],
            local=LocalAgentOptions(cwd=AGENT_DIR),
        ),
    )
    if result.status != "finished":
        raise RuntimeError(result.error_message or "Cursor did not answer.")
    reply = " ".join((result.result or "").split())
    return reply[:500] or "Cursor returned an empty reply."
