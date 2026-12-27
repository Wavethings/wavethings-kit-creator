#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Wavethings
"""
Wavethings Kit Creator - local (browser) interface for mpc_kit_creator.py
Usage:  python3 kit_creator_gui.py     (keep mpc_kit_creator.py in the same folder)
Quit with Ctrl+C in the Terminal. The interface language (English / Español) can be
switched inside the app; it starts in your browser's language.
"""
import json, os, random, re, secrets, shutil, subprocess, sys, threading, time, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import mpc_kit_creator as kc
import mpc_send

HERE = Path(__file__).resolve().parent


def default_data_dir():
    """Per-user folder for settings and presets (never inside the project folder)."""
    env = os.environ.get("KITCREATOR_DATA")
    if env:
        return Path(env)
    home = Path.home()
    if sys.platform == "darwin":
        base = home / "Library" / "Application Support"
    elif sys.platform.startswith("win"):
        base = Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming")
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    return base / "Wavethings Kit Creator"


DATA = default_data_dir()
DATA.mkdir(parents=True, exist_ok=True)
STATE_FILE = DATA / "kit_creator_state.json"
PAL_FILE = DATA / "mpc_palette.json"
PRESETS_FILE = DATA / "mpc_presets.json"
GROUPS_FILE = DATA / "keyword_groups.txt"
GROUP_COLORS_FILE = DATA / "group_colors.json"
LAYOUTS_FILE = DATA / "layout_templates.json"
for _name in ("kit_creator_state.json", "mpc_palette.json"):   # v1.0/1.1 kept them next to the script
    _old = HERE / _name
    if DATA != HERE and _old.is_file() and not (DATA / _name).exists():
        try:
            shutil.copy2(_old, DATA / _name)
        except OSError:
            pass
AUTOQUIT = bool(os.environ.get("KITCREATOR_AUTOQUIT")) or "--auto-quit" in sys.argv
SEEN = {"last": time.time(), "bye": 0.0}
TOKEN = secrets.token_hex(16)

# MPC pad colors: (R<<16)|(G<<8)|B with 7-bit channels (0-127), as the classic .xpm format stores
# them. Names are keys translated in the page. The 25 colors below are the MPC's own pad colors
# as saved by the MPC 3.x software (8-bit values, halved by kc.mpc3_color_to_classic), in the
# order the MPC offers them; "petrol" was seen in a classic MPC 2.x kit.
_MPC3_COLORS = [
    ("red", 0xFF0000), ("orange", 0xFF6D17), ("red_orange", 0xFF4400), ("amber", 0xFF8800),
    ("mustard", 0xECEC24), ("gold", 0xFFD500), ("chartreuse", 0xE6FF00), ("lime", 0xA2FF00),
    ("light_green", 0x55FF00), ("green", 0x11FF00), ("spring", 0x00FF33), ("mint", 0x00FF80),
    ("turquoise", 0x00FFC4), ("cyan", 0x00F7FF), ("sky", 0x00AAFF), ("azure", 0x0066FF),
    ("grey", 0xA2A9AD), ("blue", 0x0022FF), ("indigo", 0x5200FF), ("violet", 0x6F00FF),
    ("purple", 0xB200FF), ("magenta", 0xFF00FF), ("pink", 0xFF00BB), ("rose", 0xFF0077),
    ("jade", 0x29B574),
]
DEFAULT_PALETTE = [(n, kc.mpc3_color_to_classic(v), True) for n, v in _MPC3_COLORS] + [
    ("petrol", 0x114F68, True),
]
JOB = {"log": [], "done": True, "error": None, "progress": None}
LAST = {"kits": [], "flat": False}     # the kits of the last generation, for sending to the MPC

PROMPTS = {  # native macOS dialog titles
    "en": {"folders": "Choose one or several folders (Cmd-click for several)",
           "folder": "Choose a samples folder", "out": "Choose the output folder",
           "xpm": "Choose an .xpm file"},
    "es": {"folders": "Elige una o varias carpetas (Cmd-clic para varias)",
           "folder": "Elige una carpeta de samples", "out": "Elige la carpeta de salida",
           "xpm": "Elige un archivo .xpm"},
}
SRV = {  # Terminal messages
    "en": {"up": "Wavethings Kit Creator at {url}  (Ctrl+C to quit)", "bye": "\nBye", "closing": "Closing Wavethings Kit Creator",
           "ports": "No free ports"},
    "es": {"up": "Wavethings Kit Creator en {url}  (Ctrl+C para salir)", "bye": "\nAdiós", "closing": "Cerrando Wavethings Kit Creator",
           "ports": "No hay puertos libres"},
}


def srv(key, **kw):
    return SRV.get(kc.LANG, SRV["en"])[key].format(**kw)


def load_presets():
    try:
        d = json.loads(PRESETS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def store_presets(d):
    tmp = PRESETS_FILE.with_suffix(".tmp")      # write then swap: never leaves a half-written file
    tmp.write_text(json.dumps(d, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, PRESETS_FILE)


THEMES = ("dark", "light", "mpc")


def groups_header():
    """The comment lines at the top of the default groups file (they document the syntax)."""
    out = []
    for line in kc.DEFAULT_KEYWORD_GROUPS_TEXT.splitlines():
        if line.startswith("#") or not line.strip():
            out.append(line)
        else:
            break
    return "\n".join(out).rstrip() + "\n\n"


def save_groups(items):
    """Writes the keyword-groups file from the in-app editor. `items` = [{"name", "keywords"}].
    Returns (groups dict, error key or None). Names must be unique and cannot contain ':'."""
    groups = {}
    for it in items:
        name = str(it.get("name", "")).strip()
        kws = it.get("keywords", [])
        if isinstance(kws, str):
            kws = kws.split(",")
        kws = [str(k).strip() for k in kws if str(k).strip()]
        if not name and not kws:
            continue                      # an empty row is just dropped
        if not name or ":" in name or name.startswith("#"):
            return None, "bad_name"
        if name.lower() in {n.lower() for n in groups}:
            return None, "dup_name"
        if not kws:
            return None, "no_keywords"
        groups[name] = kws
    if not groups:
        return None, "no_groups"
    text = groups_header() + "\n".join(f"{n}: {', '.join(k)}" for n, k in groups.items()) + "\n"
    tmp = GROUPS_FILE.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, GROUPS_FILE)
    return groups, None


def load_groups():
    """Reads the person's keyword-groups file (an ordered {name: [keywords]} dict), creating
    it with the built-in starting groups the first time it's needed. Re-read fresh on every
    call (cheap, small file) so an edit just needs a page reload to take effect."""
    if not GROUPS_FILE.is_file():
        GROUPS_FILE.write_text(kc.DEFAULT_KEYWORD_GROUPS_TEXT, encoding="utf-8")
    else:       # an untouched file from versions 1.7-1.9.1 is upgraded to the current defaults
        try:
            if kc.load_keyword_groups(GROUPS_FILE.read_text(encoding="utf-8")) in (
                    kc.LEGACY_DEFAULT_GROUPS, kc.LEGACY_DEFAULT_GROUPS_192):
                shutil.copy2(GROUPS_FILE, GROUPS_FILE.with_name(GROUPS_FILE.name + ".bak"))
                GROUPS_FILE.write_text(kc.DEFAULT_KEYWORD_GROUPS_TEXT, encoding="utf-8")
        except OSError:
            pass
    try:
        return kc.load_keyword_groups(GROUPS_FILE.read_text(encoding="utf-8"))
    except OSError:
        return kc.load_keyword_groups(kc.DEFAULT_KEYWORD_GROUPS_TEXT)


def load_group_colors():
    """{group name: MPC color int} for groups the person has given their own color, overriding
    the color of whichever folder supplies that pad. Unset groups just aren't in this dict (no
    entry = use the folder's own color)."""
    try:
        d = json.loads(GROUP_COLORS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): int(v) for k, v in d.items() if isinstance(d, dict)} if isinstance(d, dict) else {}


def store_group_colors(d):
    tmp = GROUP_COLORS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=1), encoding="utf-8")
    os.replace(tmp, GROUP_COLORS_FILE)


def open_in_editor(path):
    """Opens a text file in the person's editor: TextEdit on macOS (as asked), the system
    default association on Windows, and xdg-open (the desktop's default) on Linux."""
    if sys.platform == "darwin":
        subprocess.run(["open", "-a", "TextEdit", str(path)], check=False)
    elif sys.platform.startswith("win"):
        os.startfile(str(path))  # noqa: S606 - Windows-only API, this branch is Windows-only
    else:
        subprocess.run(["xdg-open", str(path)], check=False)


def clean_padmap_entry(e):
    """A padmap entry is either a folder id (string) or, in pack/keyword mode, {"id":..,
    "group": name}, where name refers to a group in the person's keyword-groups file (resolved
    to actual keywords at generation time, so editing that file updates existing assignments
    automatically). Keeps only that shape, dropping anything a tampered or old state file
    might contain."""
    if isinstance(e, dict) and e.get("id"):
        group = str(e.get("group") or "").strip()
        return {"id": str(e["id"]), "group": group} if group else str(e["id"])
    return str(e)


def clean_locks(d):
    """{pad: Path} from the page's locked samples; anything that isn't a pad number -> path is dropped."""
    out = {}
    if isinstance(d, dict):
        for k, v in d.items():
            try:
                if int(k) >= 1 and isinstance(v, str) and v:
                    out[int(k)] = Path(v)
            except (TypeError, ValueError):
                pass
    return out


def clean_volume_db(v):
    """The default pad volume from the page: a number of dB between -24 and 0 (anything else = 0)."""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return 0.0
    return v if -24 <= v <= 0 else 0.0


def clean_pad_chokes(d):
    """{pad number (str): choke 0-32} from the page state / a preset; anything else is dropped.
    0 means "no choke" (overriding the folder's own), a missing pad means "use the folder's"."""
    out = {}
    if isinstance(d, dict):
        for k, v in d.items():
            try:
                n = int(v)
                if str(int(k)) == str(k).strip() and int(k) >= 1 and 0 <= n <= 32:
                    out[str(int(k))] = n
            except (TypeError, ValueError):
                pass
    return out


# The options a preset remembers: how the kit sounds and how it is written out (volume, Warp,
# key, sample numbering, one folder per kit). Not what depends on the computer (output folder,
# MPC address) or on the day (number of kits, names).
PRESET_OPTION_KEYS = ("padVolume", "matchLevel", "warpBpm", "matchKey", "transposeKey", "padNumbering", "flatOutput")


def clean_preset(p):
    """Keeps only what a preset stores: folders (path, color, mute group, pack flag), pad
    assignments (including each pad's keywords, in pack/keyword mode), each pad's choke and, when
    the preset has them, the options in PRESET_OPTION_KEYS (older presets have none and leave the
    current options alone when loaded)."""
    folders = [{"id": str(f["id"]), "path": str(f["path"]), "color": int(f.get("color") or 0),
                "mute": int(f.get("mute") or 0), "pack": bool(f.get("pack"))} for f in p["folders"]]
    padmap = {str(k): [clean_padmap_entry(e) for e in (v if isinstance(v, list) else [v])]
             for k, v in p["padmap"].items()}
    out = {"folders": folders, "padmap": padmap, "padChoke": clean_pad_chokes(p.get("padChoke"))}
    if isinstance(p.get("options"), dict):
        opts = persistent_settings(p["options"])
        out["options"] = {k: v for k, v in opts.items() if k in PRESET_OPTION_KEYS}
    return out


def palette():
    pal = [{"name": n, "value": v, "ok": ok} for n, v, ok in DEFAULT_PALETTE]
    try:
        for e in json.loads(PAL_FILE.read_text()):
            if all(p["value"] != e["value"] for p in pal):
                pal.append(e)
    except (OSError, ValueError):
        pass
    return pal


# ---------------------------------------------------------------- pad layout templates
# A template says which keyword group goes on each of the 16 pads of a bank (pad 1 = bottom-left)
# and which pads choke each other, independently of any folder: applied to a Pack folder, it fills
# a bank in one click. The built-ins use the default group names; a group that doesn't exist in the
# person's file is simply skipped (and reported) when applying.
def _grid(*rows):
    """rows are listed bottom row first, 4 groups each -> {pad: group}"""
    return {str(i + 1): g for i, g in enumerate(x for r in rows for x in r)}


BUILTIN_LAYOUTS = {
    "drums": {"names": {"en": "Drum kit", "es": "Kit de batería"},
              "pads": _grid(("Kick", "Snare", "Closed Hihat", "Open Hihat"),
                            ("Kick", "Clap", "Closed Hihat", "Percusion"),
                            ("Percusion", "Percusion", "Fill", "FX"),
                            ("Percusion", "Percusion", "FX", "Vocal")),
              "choke": {"3": 1, "4": 1, "7": 1}},
    "drums_synth": {"names": {"en": "Drums + synths", "es": "Batería + sintes"},
                    "pads": _grid(("Kick", "Snare", "Closed Hihat", "Open Hihat"),
                                  ("Kick", "Clap", "Closed Hihat", "Percusion"),
                                  ("Bass", "Bass", "Lead", "Pluck"),
                                  ("Chord", "Stab", "Pad", "FX")),
                    "choke": {"3": 1, "4": 1, "7": 1}},
    "melodic": {"names": {"en": "Melodic palette", "es": "Paleta melódica"},
                "pads": _grid(("Bass", "Bass", "Lead", "Lead"),
                              ("Pluck", "Pluck", "Chord", "Chord"),
                              ("Stab", "Pad", "Arp", "Keys"),
                              ("Acid", "FX", "Vocal", "Fill")),
                "choke": {}},
    "loops": {"names": {"en": "Loops", "es": "Loops"},
              "pads": _grid(("Loop Drums",) * 4, ("Loop Bass",) * 4, ("Loop Synth",) * 4,
                            ("Loop Vocal", "Loop FX", "Loop FX", "Loop")),
              "choke": {}},
}


def load_layouts():
    """User-saved templates: {name: {"pads": {"1": group}, "choke": {"2": n}}}."""
    try:
        d = json.loads(LAYOUTS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): clean_layout(v) for k, v in d.items()} if isinstance(d, dict) else {}


def clean_layout(v):
    """Keeps only pads 1-16 -> non-empty group name and chokes 0-32 for those pads."""
    pads, choke = {}, {}
    if isinstance(v, dict):
        for k, g in (v.get("pads") or {}).items():
            if str(k).isdigit() and 1 <= int(k) <= 16 and isinstance(g, str) and g.strip():
                pads[str(int(k))] = g.strip()
        for k, c in (v.get("choke") or {}).items():
            try:
                if str(k).isdigit() and 1 <= int(k) <= 16 and 0 <= int(c) <= 32 and int(c):
                    choke[str(int(k))] = int(c)
            except (TypeError, ValueError):
                pass
    return {"pads": pads, "choke": choke}


def store_layouts(d):
    tmp = LAYOUTS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, LAYOUTS_FILE)


# ---------------------------------------------------------------- pad preview (listen, re-roll, lock)
MATCH_CACHE = {}          # keyword-match results kept between previews (cleared on a rescan)
PREVIEW_OK = set()      # files /api/audio may serve: only ones the preview itself has handed out


def preview_kit(st):
    """Picks one sample per assigned pad, the way a generated kit would, for the page to show and
    play. st is the page state plus: `current` {pad: path} (the kit being edited), `only` [pads]
    (re-roll just these, keeping the other current picks), `key` (the kit's key, kept on re-rolls).
    Locked pads (st["locks"]) always keep their sample."""
    pads, _colors, _mutes = build_job_pads(st)
    if len(MATCH_CACHE) > 400:
        MATCH_CACHE.clear()
    if not pads:
        return {"picks": {}, "key": None, "unmatched": []}
    transpose = bool(st.get("transposeKey"))
    want_key = st.get("matchKey") or None
    src = kc.prepare_sources(pads, bool(st.get("recursive", True)), want_key)
    match_key = src["match_key"]
    target = None
    if match_key:
        keep = st.get("key")
        if keep in src["available_keys"]:
            target = keep
        elif match_key in (True, "random"):
            target = random.choice(src["available_keys"])
        else:
            target = match_key
    locks = clean_locks(st.get("locks"))
    only = {int(p) for p in (st.get("only") or []) if str(p).isdigit()}
    fixed = {p: f for p, f in clean_locks(st.get("current")).items() if p not in only}
    fixed.update({p: f for p, f in locks.items() if p not in only})
    unmatched, fallback, tonal = [], [], set()
    chosen = kc.pick_samples(pads, src["cache"], random.Random(), target, src["folder_keys"],
                             src["tonal_folders"], fallback, unmatched, MATCH_CACHE,
                             transpose=bool(transpose and target), tonal_pads=tonal, fixed=fixed)
    picks = {}
    for pad, f in chosen.items():
        k = kc.parse_key(f.name)
        shift = kc.key_shift(k, target) if (transpose and target and pad in tonal and k) else 0
        try:
            PREVIEW_OK.add(str(f.resolve()))
        except OSError:
            continue
        picks[str(pad)] = {"path": str(f), "name": f.name, "shift": shift,
                           "loop": bool(kc.looks_like_loop(f) or kc._is_loop_pad(pads.get(pad, []))),
                           "key": k}
    return {"picks": picks, "key": target, "unmatched": sorted(set(unmatched))}


def aiff_to_wav(path):
    """WAV bytes for a PCM .aif(f) file (browsers rarely play AIFF), or None if it isn't plain PCM."""
    raw = Path(path).read_bytes()
    if raw[:4] != b"FORM" or raw[8:12] not in (b"AIFF", b"AIFC"):
        return None
    pos, comm, ssnd = 12, None, None
    while pos + 8 <= len(raw):
        cid, size = raw[pos:pos + 4], int.from_bytes(raw[pos + 4:pos + 8], "big")
        body = raw[pos + 8:pos + 8 + size]
        if cid == b"COMM":
            comm = body
        elif cid == b"SSND":
            ssnd = body[8:]
        pos += 8 + size + (size & 1)
    if comm is None or ssnd is None:
        return None
    if raw[8:12] == b"AIFC" and comm[18:22] != b"NONE":
        return None
    chans, bits = int.from_bytes(comm[0:2], "big"), int.from_bytes(comm[6:8], "big")
    exp = int.from_bytes(comm[8:10], "big") & 0x7FFF
    rate = int(int.from_bytes(comm[10:18], "big") * 2 ** (exp - 16383 - 63))
    width = (bits + 7) // 8
    if bits not in (8, 16, 24, 32) or not chans or not rate:
        return None
    if width == 1:
        data = bytes((b + 128) & 255 for b in ssnd)          # AIFF 8-bit is signed, WAV's is unsigned
    else:
        out = bytearray(len(ssnd))
        for i in range(width):
            out[i::width] = ssnd[width - 1 - i::width]        # big-endian -> little-endian
        data = bytes(out)
    fmt = (1).to_bytes(2, "little") + chans.to_bytes(2, "little") + rate.to_bytes(4, "little") + \
        (rate * chans * width).to_bytes(4, "little") + (chans * width).to_bytes(2, "little") + bits.to_bytes(2, "little")
    body = b"WAVE" + b"fmt " + (16).to_bytes(4, "little") + fmt + b"data" + len(data).to_bytes(4, "little") + data
    return b"RIFF" + len(body).to_bytes(4, "little") + body


PICKER = None   # set by the desktop app: a function (kind, lang) -> (path | list | None, error)


# What survives from one launch to the next: the interface choices and the options (everything but
# the folders, pad assignments, locks and the seed, which start from scratch each time).
PERSIST_KEYS = ("lang", "theme", "template", "output", "kits", "name", "recursive", "clear", "hardlink",
                "matchKey", "transposeKey", "padNumbering", "flatOutput", "warpBpm", "padVolume", "matchLevel",
                "mpcHost", "mpcDrive", "mpcDest", "mpcAuto")


def persistent_settings(old):
    """Picks the savable settings out of an old state dict, checking each one's type/range."""
    keep = {}
    if not isinstance(old, dict):
        return keep
    for k in PERSIST_KEYS:
        if k not in old:
            continue
        v = old[k]
        if k == "lang":
            ok = v in kc.MSG
        elif k == "theme":
            ok = v in THEMES
        elif k in ("template", "output", "name", "matchKey", "mpcHost", "mpcDrive", "mpcDest"):
            ok = isinstance(v, str) and len(v) < 1000
        elif k == "kits":
            ok = isinstance(v, (int, str)) and not isinstance(v, bool) and len(str(v)) < 6
        elif k == "padVolume":
            ok = isinstance(v, (int, float)) and not isinstance(v, bool) and -24 <= v <= 0
        else:
            ok = isinstance(v, bool)
        if ok:
            keep[k] = v
    return keep


def fresh_session():
    """Forget the previous session: the page starts empty (no folders, no pad assignments), so the
    person picks a preset or adds folders from scratch. Only the settings in PERSIST_KEYS are kept (language, theme and options).
    Presets, keyword groups and colors are untouched. Reloading the page during a session keeps
    that session's own state, since this only runs when the app starts."""
    try:
        keep = persistent_settings(json.loads(STATE_FILE.read_text()))
    except (OSError, ValueError):
        keep = {}
    try:
        STATE_FILE.write_text(json.dumps(keep, indent=1))
    except OSError:
        pass


def pick(kind, lang="en"):
    """Native dialog. Returns (path or list of paths, error)."""
    if PICKER is not None:
        return PICKER(kind, lang)
    if sys.platform != "darwin":
        return None, "nodialog"
    prompts = PROMPTS.get(lang, PROMPTS["en"])
    if kind == "folders":  # multiple selection (Cmd-click)
        lines = [f'set fs to choose folder with prompt "{prompts["folders"]}" with multiple selections allowed',
                 'set out to ""', 'repeat with f in fs',
                 'set out to out & POSIX path of f & linefeed', 'end repeat', 'return out']
        cmd = ["osascript"] + [x for l in lines for x in ("-e", l)]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            return [], None
        return [x.rstrip("/") or "/" for x in r.stdout.splitlines() if x.strip()], None
    verb = "choose file" if kind == "xpm" else "choose folder"
    r = subprocess.run(["osascript", "-e", f'POSIX path of ({verb} with prompt "{prompts[kind]}")'],
                       capture_output=True, text=True)
    if r.returncode != 0:
        return None, None  # cancelled
    p = r.stdout.strip()
    return (p.rstrip("/") or "/"), None


def build_job_pads(st, log=lambda m: None):
    """Turns the page state into what the engine takes: ({pad: [folder or (folder, keywords, context)]},
    {pad: color}, {pad: choke}). Used by both the generator and the pad preview."""
    folders = {f["id"]: f for f in st["folders"]}
    groups = load_groups()
    group_colors = load_group_colors()
    pads, colors, mutes = {}, {}, {}
    pad_chokes = clean_pad_chokes(st.get("padChoke"))
    ctx = tuple(tuple(v) for v in groups.values())     # all groups, so overlaps are resolved
    for pad, entries in st["padmap"].items():
        entries = entries if isinstance(entries, list) else [entries]
        items, used_folders, used_groups = [], [], []
        for e in entries:
            fid = e["id"] if isinstance(e, dict) else e
            f = folders.get(fid)
            if not f:
                continue
            path = Path(f["path"]).expanduser()
            group = e.get("group") if isinstance(e, dict) else None
            kw = groups.get(group) if group else None
            if group and not kw:        # never fall back to "the whole pack" for a typo/rename
                log(kc.msg("group_missing", pad=pad, group=group))
                continue
            items.append((path, kw, ctx) if kw else path)
            used_folders.append(f)
            used_groups.append(group)
        if items:   # the pad's color and mute group are those of its first folder, unless
                    # that entry's keyword group has its own color (see load_group_colors)
            pads[int(pad)] = items
            override = group_colors.get(used_groups[0]) if used_groups[0] else None
            colors[int(pad)] = int(override if override else (used_folders[0].get("color") or 0))
            mutes[int(pad)] = int(used_folders[0].get("mute") or 0)
            pc = pad_chokes.get(str(pad))       # a choke set on the pad itself wins over its folder's
            if pc is not None:
                mutes[int(pad)] = pc
    return pads, colors, mutes


def mpc_send_job(st, kits, flat, log):
    """Uploads `kits` to the MPC chosen in the state (host, drive, folder)."""
    JOB["progress"] = [0, len(kits)]
    transport, sftp = mpc_send.connect(st.get("mpcHost"))
    try:
        mpc_send.send_kits(sftp, kits, st.get("mpcDrive"), st.get("mpcDest"), flat=flat, log=log,
                           progress=lambda d, t: JOB.update(progress=[d, t]))
    finally:
        transport.close()


def run_send(st):
    """Sends the kits of the last generation (the 'Send to MPC' button)."""
    JOB.update(log=[], done=False, error=None, progress=None)
    log = JOB["log"].append
    if st.get("lang") in kc.MSG:
        kc.LANG = st["lang"]
    try:
        if not LAST["kits"]:
            raise mpc_send.SendError("nokits")
        mpc_send_job(st, LAST["kits"], LAST["flat"], log)
    except mpc_send.SendError as e:
        JOB["error"] = e.text()
    except Exception as e:
        JOB["error"] = f"{type(e).__name__}: {e}"
    JOB["done"] = True


def run_job(st):
    JOB.update(log=[], done=False, error=None, progress=None)
    log = JOB["log"].append
    if st.get("lang") in kc.MSG:
        kc.LANG = st["lang"]          # log lines and errors follow the interface language
    try:
        tpl = (st.get("template") or "").strip()
        template = Path(tpl).expanduser().read_text(encoding="utf-8") if tpl else kc.default_template()
        pads, colors, mutes = build_job_pads(st, log)
        if not pads:
            raise ValueError(kc.msg("no_pads"))
        seed = int(st["seed"]) if str(st.get("seed", "")).strip() else None
        match_key = st.get("matchKey") or None      # "" (off), "random", or a canonical key
        kits = kc.generate_kits(template, st["output"], int(st["kits"]), st["name"] or "Kit {n:03d}", pads,
                         colors=colors, clear_others=bool(st["clear"]), recursive=bool(st["recursive"]),
                         hardlink=bool(st["hardlink"]), seed=seed, log=log, mutegroups=mutes,
                         match_key=match_key, pad_numbering=bool(st.get("padNumbering")),
                         flat_output=bool(st.get("flatOutput")),
                         warp_bpm=bool(st.get("warpBpm", True)), transpose_key=bool(st.get("transposeKey")),
                         pad_volume_db=clean_volume_db(st.get("padVolume")),
                         match_level=bool(st.get("matchLevel")), locked=clean_locks(st.get("locks")))
        LAST.update(kits=kits or [], flat=bool(st.get("flatOutput")))
        if st.get("mpcAuto") and kits:
            mpc_send_job(st, kits, bool(st.get("flatOutput")), log)
    except mpc_send.SendError as e:     # the kits are made; only the sending failed
        JOB["error"] = e.text()
    except Exception as e:  # show any error in the interface
        JOB["error"] = f"{type(e).__name__}: {e}"
    JOB["done"] = True


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, obj, code=200, ctype="application/json"):
        body = obj.encode() if isinstance(obj, str) else json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def authed(self):
        SEEN["last"] = time.time()
        q = parse_qs(urlparse(self.path).query)
        if self.headers.get("X-Token") != TOKEN and q.get("t", [""])[0] != TOKEN:
            self.send({"error": "token"}, 403)
            return False
        return True

    def serve_audio(self, raw_path):
        q = parse_qs(urlparse(raw_path).query)
        if q.get("t", [""])[0] != TOKEN:
            return self.send({"error": "token"}, 403)
        SEEN["last"] = time.time()
        want = (q.get("p") or [""])[0]
        try:
            f = Path(want).resolve()
        except (OSError, ValueError):
            return self.send({"error": "404"}, 404)
        if str(f) not in PREVIEW_OK or not f.is_file():          # only files the preview handed out
            return self.send({"error": "404"}, 404)
        try:
            if f.suffix.lower() in (".aif", ".aiff"):
                data = aiff_to_wav(f)
                if data is None:
                    return self.send({"error": "format"}, 415)
            else:
                data = f.read_bytes()
        except OSError:
            return self.send({"error": "404"}, 404)
        total, start, end, code = len(data), 0, len(data) - 1, 200
        m = re.match(r"bytes=(\d*)-(\d*)$", self.headers.get("Range", ""))
        if m and (m.group(1) or m.group(2)):                    # Safari/WebKit insist on byte ranges
            if m.group(1):
                start = int(m.group(1))
                end = min(int(m.group(2)), total - 1) if m.group(2) else total - 1
            else:
                start = max(0, total - int(m.group(2)))
            if start > end or start >= total:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{total}")
                self.end_headers()
                return
            code = 206
        chunk = data[start:end + 1]
        self.send_response(code)
        self.send_header("Content-Type", "audio/wav" if f.suffix.lower() in (".wav", ".aif", ".aiff") else "application/octet-stream")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(len(chunk)))
        if code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
        self.end_headers()
        try:
            self.wfile.write(chunk)
        except OSError:
            pass

    def do_GET(self):
        raw = self.path
        self.path = urlparse(self.path).path
        if self.path == "/api/audio":
            return self.serve_audio(raw)
        if self.path == "/":
            return self.send(PAGE.replace("__TOKEN__", TOKEN).replace("__VERSION__", kc.__version__),
                             ctype="text/html")
        if not self.authed():
            return
        if self.path == "/api/state":
            try:
                st = json.loads(STATE_FILE.read_text())
            except (OSError, ValueError):
                st = None
            return self.send({"state": st, "palette": palette(), "presets": load_presets(),
                              "keywordGroups": load_groups(), "groupColors": load_group_colors(),
                              "layouts": {"builtin": BUILTIN_LAYOUTS, "user": load_layouts()},
                              "mac": sys.platform == "darwin"})
        if self.path == "/api/job":
            return self.send(JOB)
        if self.path == "/api/ping":
            return self.send({"ok": True})
        self.send({"error": "404"}, 404)

    def do_POST(self):
        if not self.authed():
            return
        self.path = urlparse(self.path).path
        data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        if self.path == "/api/bye":      # the tab was closed
            SEEN["bye"] = time.time()
            return self.send({"ok": True})
        if self.path == "/api/state":
            STATE_FILE.write_text(json.dumps(data, indent=1))
            return self.send({"ok": True})
        if self.path == "/api/pick":
            path, err = pick(data["kind"], data.get("lang", "en"))
            return self.send({"path": path, "error": err})
        if self.path == "/api/presets":
            presets = load_presets()
            name = str(data.get("name", "")).strip()[:60]
            try:
                if data.get("action") == "save":
                    if not name:
                        raise ValueError
                    presets[name] = clean_preset(data["preset"])
                elif data.get("action") == "delete":
                    presets.pop(name, None)
                else:
                    raise ValueError
            except (KeyError, TypeError, ValueError, AttributeError):
                return self.send({"error": "invalid"})
            store_presets(presets)
            return self.send({"presets": presets})
        if self.path == "/api/group_color":
            name = str(data.get("name", "")).strip()
            if not name:
                return self.send({"error": "invalid"})
            try:
                color = int(data.get("color") or 0)
            except (TypeError, ValueError):
                return self.send({"error": "invalid"})
            colors = load_group_colors()
            if color:
                colors[name] = color
            else:
                colors.pop(name, None)   # 0 / missing = no override, use the folder's color
            store_group_colors(colors)
            return self.send({"groupColors": colors})
        if self.path == "/api/groups":
            action = data.get("action")
            if action == "reset":
                if GROUPS_FILE.is_file():
                    shutil.copy2(GROUPS_FILE, GROUPS_FILE.with_name(GROUPS_FILE.name + ".bak"))
                GROUPS_FILE.write_text(kc.DEFAULT_KEYWORD_GROUPS_TEXT, encoding="utf-8")
            elif action == "save":
                groups, err = save_groups(data.get("groups") or [])
                if err:
                    return self.send({"error": err})
                colors = load_group_colors()      # a renamed group keeps its color
                renames = data.get("renames") or {}
                changed = False
                for old, new in renames.items():
                    if old in colors and new in groups and old != new:
                        colors[new] = colors.pop(old)
                        changed = True
                for name in [n for n in colors if n not in groups]:
                    colors.pop(name)              # a deleted group's color is dropped
                    changed = True
                if changed:
                    store_group_colors(colors)
            elif action != "get":
                return self.send({"error": "invalid"})
            return self.send({"groups": load_groups(), "groupColors": load_group_colors()})
        if self.path == "/api/preview":
            if not isinstance(data, dict) or not isinstance(data.get("padmap"), dict):
                return self.send({"error": "invalid"})
            try:
                return self.send(preview_kit(data))
            except FileNotFoundError as e:
                return self.send({"error": str(e)})
            except (KeyError, TypeError, ValueError) as e:
                return self.send({"error": f"{type(e).__name__}: {e}"})
        if self.path == "/api/layouts":
            user = load_layouts()
            name = str(data.get("name", "")).strip()[:60]
            if data.get("action") == "save":
                lay = clean_layout(data)
                if not name or not lay["pads"]:
                    return self.send({"error": "invalid"})
                user[name] = lay
            elif data.get("action") == "delete":
                user.pop(name, None)
            else:
                return self.send({"error": "invalid"})
            store_layouts(user)
            return self.send({"layouts": {"builtin": BUILTIN_LAYOUTS, "user": user}})
        if self.path == "/api/edit_groups":
            load_groups()      # make sure the file exists with real content before opening it
            try:
                open_in_editor(GROUPS_FILE)
            except OSError as e:
                return self.send({"error": str(e)})
            return self.send({"ok": True})
        if self.path == "/api/subfolders":
            d = Path(data["path"]).expanduser()
            subs = sorted((str(x) for x in d.iterdir() if x.is_dir() and not x.name.startswith(".")),
                          key=str.lower) if d.is_dir() else []
            return self.send({"paths": subs})
        if self.path == "/api/scan":
            MATCH_CACHE.clear()        # the folder may have changed: forget earlier keyword matches
            d = Path(data["path"]).expanduser()
            rec = True if data.get("pack") else data.get("recursive", True)
            files = []
            for attempt in range(3):     # a drive that is still waking up can list empty at first
                try:
                    files = kc.scan_folder(d, rec) if d.is_dir() else []
                except OSError:
                    files = []
                if files or not d.is_dir():
                    break
                time.sleep(0.4)
            keys = {k: len(v) for k, v in kc.index_by_key(files).items()} if files else {}
            counts = {}
            if data.get("pack") and files:     # how many samples each keyword group would find
                draft = data.get("groups")     # the in-app editor asks about groups it hasn't saved yet
                if isinstance(draft, dict) and draft:
                    draft = {str(k): [str(w).strip() for w in v if str(w).strip()]
                             for k, v in draft.items() if isinstance(v, list)}
                counts = kc.group_match_counts(d, files, draft or load_groups())
            return self.send({"count": len(files) if d.is_dir() else -1, "keys": keys,
                              "groupCounts": counts})
        if self.path == "/api/import_colors":
            try:
                vals = kc.read_color_file(Path(data["path"]).expanduser())
            except (OSError, ValueError, EOFError) as e:
                return self.send({"error": str(e)})
            try:
                cur = json.loads(PAL_FILE.read_text())
            except (OSError, ValueError):
                cur = []
            known = {p["value"] for p in palette()}
            for v in vals:
                if v not in known:
                    cur.append({"name": f"Imported {len(cur) + 1}", "value": v, "ok": True})
            PAL_FILE.write_text(json.dumps(cur))
            return self.send({"palette": palette(), "found": len(vals)})
        if self.path == "/api/mpc_test":
            if data.get("lang") in kc.MSG:
                kc.LANG = data["lang"]
            try:
                transport, sftp = mpc_send.connect(data.get("host"))
                try:
                    drives = mpc_send.list_drives(sftp)
                finally:
                    transport.close()
                return self.send({"drives": drives})
            except mpc_send.SendError as e:
                return self.send({"error": e.text()})
            except Exception as e:
                return self.send({"error": f"{type(e).__name__}: {e}"})
        if self.path == "/api/mpc_send":
            if not JOB["done"]:
                return self.send({"error": "busy"})
            threading.Thread(target=run_send, args=(data,), daemon=True).start()
            return self.send({"ok": True})
        if self.path == "/api/generate":
            if not JOB["done"]:
                return self.send({"error": "busy"})
            threading.Thread(target=run_job, args=(data,), daemon=True).start()
            return self.send({"ok": True})
        self.send({"error": "404"}, 404)


PAGE = r'''<!doctype html><html lang="en"><meta charset="utf-8"><title>Wavethings Kit Creator</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
:root,html[data-theme=dark]{color-scheme:dark;--bg:#0D0E11;--panel:#15171C;--panel2:#1C1F26;--line:#2A2E37;--text:#ECEEF2;--muted:#A0A7B4;
 --ac:#FF7A1A;--acink:#FF9A4D;--actext:#1A0E05;--acsoft:rgba(255,122,26,.12);--pad:#22252D;--padhi:#2E323C;--deck:#0F1115;
 --lcd:#0E1C15;--lcdtx:#7CFFB2;--hl:rgba(255,122,26,.10);--shine:rgba(255,255,255,.10);--warn:#FF8A80}
html[data-theme=light]{color-scheme:light;--bg:#ECEEF2;--panel:#FFFFFF;--panel2:#F4F5F8;--line:#D9DDE4;--text:#14161B;--muted:#565E6C;
 --ac:#D9480F;--acink:#B23C0C;--actext:#FFFFFF;--acsoft:rgba(217,72,15,.08);--pad:#DDE1E8;--padhi:#F6F7FA;--deck:#E2E5EA;
 --lcd:#E3F1E8;--lcdtx:#1D6440;--hl:rgba(217,72,15,.07);--shine:rgba(255,255,255,.9);--warn:#B3261E}
html[data-theme=mpc]{color-scheme:light;--bg:#CFC8B6;--panel:#E6E0D0;--panel2:#DAD3C1;--line:#B3AB96;--text:#26231E;--muted:#4F493D;
 --ac:#B3122B;--acink:#8E0E22;--actext:#FFFFFF;--acsoft:rgba(179,18,43,.08);--pad:#B9B2A0;--padhi:#D6D0C0;--deck:#3A3833;
 --lcd:#B7C496;--lcdtx:#26301A;--hl:rgba(179,18,43,.08);--shine:rgba(255,255,255,.55);--warn:#8E0E22}
:root{--sans:Inter,-apple-system,"Segoe UI",system-ui,sans-serif;--display:"Space Grotesk",Inter,-apple-system,"Segoe UI",system-ui,sans-serif;
 --mono:"JetBrains Mono",ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:flex;flex-direction:column;background:var(--bg);color:var(--text);font:14px var(--sans)}
:focus-visible{outline:2px solid var(--ac);outline-offset:2px}
.vh{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
button,select,input{font-family:inherit}
button{cursor:pointer;min-height:40px;padding:0 14px;border-radius:10px;font-size:13px;font-weight:600;background:var(--panel2);color:var(--text);border:1px solid var(--line);display:inline-flex;align-items:center;justify-content:center;gap:8px}
button:hover:not(:disabled){border-color:var(--muted)}
button:disabled{cursor:default;opacity:.45}
button.ghost{background:transparent}
button.sm{min-height:32px;padding:0 10px;font-size:12px;border-radius:8px}
button.pri{background:var(--ac);color:var(--actext);border-color:transparent;font-weight:700}
button.pri:hover:not(:disabled){filter:brightness(1.08);border-color:transparent}
button.soft{background:var(--acsoft);border-color:var(--ac)}
button svg{flex:none}
select,input[type=text],input[type=number]{min-height:40px;padding:0 10px;border-radius:10px;font-size:13px;background:var(--panel2);color:var(--text);border:1px solid var(--line);min-width:0}
input[type=text],input[type=number]{width:100%}
option{background:var(--panel);color:var(--text)}
input[type=checkbox]{flex:none;width:18px;height:18px;margin:0;accent-color:var(--ac)}
h2,h3,h4{margin:0}
header{display:flex;flex-wrap:wrap;align-items:center;gap:12px 20px;padding:14px 28px;border-bottom:1px solid var(--line);background:var(--panel)}
.brand{display:flex;align-items:center;gap:12px;margin-right:auto}
.logo{width:40px;height:40px;border-radius:10px;display:flex;align-items:center;justify-content:center;background:var(--ac)}
.logo svg{stroke:var(--actext)}
.bt{display:flex;flex-direction:column;gap:2px}.bn{font-family:var(--display);font-weight:700;font-size:20px;letter-spacing:-.01em}.bs{font-size:12px;color:var(--muted)}
.seg{display:flex;padding:4px;gap:4px;border-radius:12px;background:var(--panel2);border:1px solid var(--line)}
.seg button{min-height:36px;padding:0 14px;border:0;border-radius:9px;font-size:13px;font-weight:500;background:transparent;color:var(--muted)}
#langSeg button{min-width:44px;padding:0 10px;font-weight:600}
.seg button[aria-pressed=true]{background:var(--panel);color:var(--text);box-shadow:0 1px 3px rgba(0,0,0,.25)}
.sd{width:10px;height:10px;border-radius:50%;box-shadow:0 0 0 1px var(--line)}
main{flex:1;display:flex;flex-wrap:wrap;gap:20px;padding:20px 28px;align-items:flex-start;width:100%;max-width:1800px;margin:0 auto}
.col{min-width:0;border-radius:16px;padding:18px;display:flex;flex-direction:column;gap:14px;background:var(--panel);border:1px solid var(--line)}
.c1{flex:1 1 320px;max-width:400px}.c2{flex:999 1 600px;padding:18px 22px 22px}.c3{flex:1 1 300px;max-width:380px}
.col h2{font-family:var(--display);font-size:17px;font-weight:600}
.ct{display:flex;flex-direction:column;gap:2px}
.sm,.hint{font-size:12px;color:var(--muted)}
.hint{line-height:1.5;margin:0}
.row{display:flex;gap:8px;align-items:center}.row.wrap{flex-wrap:wrap}.grow{flex:1}
.fl{font-size:12px;font-weight:500;color:var(--muted)}
.field{display:flex;flex-direction:column;gap:6px}
.box{display:flex;flex-wrap:wrap;align-items:center;gap:6px;min-height:44px;padding:6px 6px 6px 12px;border-radius:10px;background:var(--panel2);border:1px solid var(--line)}
.box>span{flex:1 1 120px;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-size:13px}
.box .pth{font-family:var(--mono);font-size:12px;direction:rtl;text-align:left}
.pre{display:flex;flex-direction:column;gap:6px;padding:10px;border-radius:12px;background:var(--panel2)}
.pre .row{flex-wrap:wrap}.pre select{flex:1 1 100%;background:var(--panel);min-height:36px}
.flist{display:flex;flex-direction:column;gap:6px}
.empty{margin:0;padding:24px 12px;text-align:center;font-size:13px;color:var(--muted);border-radius:12px;border:1px dashed var(--line)}
.fcard{border-radius:12px;padding:8px 8px 8px 10px;display:flex;flex-direction:column;gap:6px;background:var(--panel2);border:1px solid transparent}
.fcard.on{background:var(--hl);border-color:var(--ac)}
.fr{display:flex;align-items:center;gap:10px}
.fcard .swb{flex:none;width:28px;height:28px;min-height:0;padding:0;border-radius:8px;border:1px solid var(--line)}
.fcard .fname{flex:1;min-width:0;min-height:40px;padding:0;border:0;background:transparent;text-align:left;display:flex;flex-direction:column;align-items:flex-start;justify-content:center;gap:2px;font-weight:400}
.fname b{font-size:14px;font-weight:600;display:flex;align-items:center;gap:6px;max-width:100%}
.fname b span:first-child{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.fname i{font-style:normal;font-family:var(--mono);font-size:11px;color:var(--muted);max-width:100%;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.fname i.bad{color:var(--warn)}
.tag{font-size:10px;font-weight:600;letter-spacing:.06em;padding:2px 6px;border-radius:5px;background:var(--ac);color:var(--actext)}
.fx{flex:none;width:32px;min-height:32px;height:32px;padding:0;border:0;background:transparent;color:var(--muted);border-radius:8px}
.fr2{display:flex;align-items:center;gap:6px;padding-left:38px}
.fr2 span{font-family:var(--mono);font-size:11px;color:var(--muted);margin-right:auto}
.fr2 button{min-height:28px;padding:0 10px;border-radius:7px;font-size:11px;background:transparent;color:var(--muted)}
.fr2 button[aria-pressed=true]{background:var(--ac);color:var(--actext);border-color:transparent}
.kbadge{padding-left:38px;font-size:11px;color:var(--muted)}
.lcd{font-family:var(--mono);font-size:12px;padding:5px 10px;border-radius:6px;background:var(--lcd);color:var(--lcdtx);letter-spacing:.04em;text-transform:uppercase}
.ph{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:12px}
.ph>div:first-child{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.tabs{display:flex;gap:4px;flex-wrap:wrap}
.tabs button{position:relative;width:40px;padding:0;font-family:var(--mono);font-weight:500}
.tabs button[aria-selected=true]{background:var(--ac);color:var(--actext);border-color:transparent}
.tabs i{position:absolute;top:5px;right:5px;width:5px;height:5px;border-radius:50%;background:var(--ac)}
.tabs button[aria-selected=true] i{background:var(--actext)}
.bar{display:flex;flex-wrap:wrap;align-items:center;gap:8px}
.mixl{margin-left:auto;display:flex;align-items:center;gap:8px;font-size:13px;color:var(--muted)}
.deck{padding:16px;border-radius:18px;background:var(--deck);box-shadow:inset 0 2px 12px rgba(0,0,0,.28)}
.grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px}
.pad{min-height:176px;border-radius:14px;padding:8px 10px 10px;display:flex;flex-direction:column;gap:6px;color:var(--muted);transition:box-shadow .15s ease;
 background:linear-gradient(180deg,var(--padhi) 0%,var(--pad) 100%);box-shadow:inset 0 1px 0 var(--shine),0 3px 0 rgba(0,0,0,.30)}
.pad.on{color:var(--text)}
.pad.playing{outline:2px solid var(--ac);outline-offset:2px}
.pad[draggable=true]{cursor:grab}
.pad.dragging{opacity:.45}
.pad.dropt,#tabs button.dropt{outline:2px dashed var(--ac);outline-offset:2px}
.ph1{display:flex;align-items:center;gap:6px;min-height:18px}
.pn{font-family:var(--mono);font-size:11px;color:var(--muted)}
.led{margin-left:auto;width:18px;height:4px;border-radius:2px;background:var(--line)}
.gdot{flex:none;width:14px;height:14px;min-height:0;padding:0;border-radius:50%;border:2px solid var(--text);box-shadow:0 0 0 1px rgba(0,0,0,.5)}
.padmain{flex:1;min-height:44px;padding:0;border:0;background:transparent;color:inherit;text-align:left;display:flex;flex-direction:column;align-items:flex-start;justify-content:flex-end;gap:3px;font-weight:400;border-radius:6px}
.padmain b{font-size:13px;font-weight:600;line-height:1.2;max-width:100%;overflow-wrap:anywhere}
.padmain i{font-style:normal;font-family:var(--mono);font-size:10px;line-height:1.3;opacity:.85;word-break:break-all}
.pad select{width:100%;min-height:28px;padding:0 6px;border-radius:7px;font-size:11px;background:rgba(0,0,0,.22);color:var(--text);border:1px solid rgba(255,255,255,.18)}
.pad select.pchoke.set{font-weight:700}
.pacts{display:flex;gap:4px}
.pb{flex:1;height:30px;min-height:0;padding:0;border:0;border-radius:7px;background:rgba(0,0,0,.22);color:var(--text)}
.pb[aria-pressed=true]{background:var(--ac);color:var(--actext)}
.tools{display:flex;flex-wrap:wrap;align-items:center;gap:8px}
.tools .sep{width:1px;height:24px;background:var(--line)}
.tools label{display:flex;align-items:center;gap:6px;font-size:13px;color:var(--muted)}
.lay{display:flex;flex-wrap:wrap;align-items:center;gap:8px;padding:12px;border-radius:12px;background:var(--panel2)}
.lay label{display:flex;align-items:center;gap:6px;font-size:13px;font-weight:600}
.lay select{background:var(--panel);font-weight:400}
.lay .hint{flex:1 1 220px}
.stepper{display:flex;align-items:center;min-height:44px;border-radius:10px;overflow:hidden;background:var(--panel2);border:1px solid var(--line)}
.stepper button{width:40px;min-height:44px;padding:0;border:0;border-radius:0;font-size:18px;background:transparent}
.stepper input{flex:1;text-align:center;border:0;background:transparent;font-family:var(--mono);font-size:15px;font-weight:500;padding:0;min-height:44px;-moz-appearance:textfield}
.stepper input::-webkit-outer-spin-button,.stepper input::-webkit-inner-spin-button{-webkit-appearance:none;margin:0}
.two{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
.field input[type=text]{min-height:44px;font-size:13px}
#name{font-family:var(--mono)}
.chks{display:flex;flex-direction:column;gap:10px}
.chks label{display:flex;align-items:flex-start;gap:10px;font-size:13px;line-height:1.35}.chks input{margin-top:1px}
.optbtn{min-height:48px;padding:6px 12px;border-radius:12px;justify-content:flex-start;text-align:left}
.optbtn span{display:flex;flex-direction:column;gap:2px;flex:1;min-width:0}
.optbtn small{font-size:11px;font-weight:400;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
#go{min-height:56px;border:0;border-radius:14px;font-family:var(--display);font-size:17px;font-weight:700;gap:10px;background:var(--ac);color:var(--actext);box-shadow:0 10px 30px -10px var(--ac)}
#go:hover:not(:disabled){filter:brightness(1.08)}
.mpc{border:1px solid var(--line);border-radius:10px;background:var(--panel2);padding:0 12px}
.mpc summary{cursor:pointer;min-height:44px;display:flex;align-items:center;font-size:13px;font-weight:600}
.mpc[open]{padding-bottom:12px}
.mpcbody{display:flex;flex-direction:column;gap:12px}
.mpc .hint{margin:0;font-size:12px;line-height:1.5;color:var(--muted)}
.mpc .box input{flex:1 1 120px;min-width:0;min-height:30px;padding:0;border:0;background:transparent;color:var(--text);font:13px var(--mono);outline-offset:0}
.mpc #mpcSend{width:100%}
.mpc .field>input{min-height:40px;font-size:13px}
.prog{display:flex;flex-direction:column;gap:8px}
.track{height:6px;border-radius:3px;overflow:hidden;background:var(--panel2)}
#bar{height:6px;width:0;border-radius:3px;background:var(--ac);transition:width .12s linear}
#genStatus{font-size:12px;color:var(--muted)}#genStatus.err{color:var(--warn)}
pre{margin:0;border-radius:10px;padding:10px 12px;max-height:220px;overflow:auto;font:11px/1.5 var(--mono);background:var(--lcd);color:var(--lcdtx);white-space:pre-wrap}
footer{position:sticky;bottom:0;z-index:5;display:flex;flex-wrap:wrap;gap:8px 24px;align-items:center;padding:10px 28px;font-family:var(--mono);font-size:12px;border-top:1px solid var(--line);background:var(--panel);color:var(--muted)}
#msg{display:flex;align-items:center;gap:8px;min-width:0}
#msg::before{content:"";flex:none;width:8px;height:8px;border-radius:50%;background:var(--lcdtx)}
#msg.err{color:var(--warn)}#msg.err::before{background:var(--warn)}
#msg:empty::after{content:attr(data-idle)}
footer .end{margin-left:auto}
.ovl{position:fixed;inset:0;background:rgba(0,0,0,.55);display:none;justify-content:center;align-items:flex-start;padding:min(90px,8vh) 16px 16px;z-index:30;overflow:auto}
.ovl>div{width:560px;max-width:100%;border-radius:16px;padding:22px;display:flex;flex-direction:column;gap:14px;background:var(--panel);border:1px solid var(--line);box-shadow:0 30px 80px rgba(0,0,0,.45);max-height:calc(100vh - min(90px,8vh) - 16px)}
#dlg{align-items:center;z-index:40}#dlg>div{width:420px}
#dlgMsg{margin:0;white-space:pre-wrap;line-height:1.4}
#pal>div{width:420px}
.mh{display:flex;align-items:flex-start;justify-content:space-between;gap:12px}
.mh h3{font-family:var(--display);font-size:20px;font-weight:600}
.mf{display:flex;flex-wrap:wrap;gap:8px;align-items:center;justify-content:flex-end}.mf .sp{flex:1}
.swg{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:8px}
.swg button{aspect-ratio:1/1;min-height:0;padding:0;border-radius:10px;position:relative;border:1px solid var(--line)}
.swg button.sel{border:0;box-shadow:0 0 0 2px var(--panel),0 0 0 4px var(--text)}
.swg button.est::after{content:"?";position:absolute;right:3px;top:1px;font-size:11px;font-weight:700;color:rgba(0,0,0,.6)}
#optBody{overflow:auto;flex:1;min-height:0;display:flex;flex-direction:column;gap:12px;padding-right:4px}
#optBody h4{font-size:12px;letter-spacing:.08em;text-transform:uppercase;color:var(--acink);margin-top:2px}
#optBody hr{border:0;height:1px;background:var(--line);margin:4px 0;width:100%}
.opt{display:flex;align-items:flex-start;gap:10px;font-size:13px}
.opt input[type=checkbox]{margin-top:2px}
.opt.sel{align-items:center;justify-content:space-between;gap:12px}
.ot{display:flex;flex-direction:column;gap:2px;flex:1;min-width:0}.ot b{font-weight:600}
.ot small{font-size:12px;line-height:1.45;color:var(--muted)}
.opt.sub{margin-left:28px}
.note{margin:0;font-size:12px;line-height:1.5;color:var(--muted);padding:10px 12px;border-radius:10px;background:var(--panel2)}
#kw>div{width:860px}
#kwHelp{padding:12px;border-radius:10px;font-size:12px;line-height:1.6;white-space:pre-line;background:var(--panel2)}
.kwbar{display:flex;align-items:center;gap:8px;font-size:13px;color:var(--muted);flex-wrap:wrap}.kwbar select{min-height:36px;min-width:200px;max-width:360px}
#kwRows{overflow:auto;flex:1;min-height:120px;max-height:420px;padding-right:4px}
.kwr{display:grid;grid-template-columns:30px 180px minmax(0,1fr) 64px 34px;gap:8px;align-items:center;margin-bottom:6px}
.kwr input{min-height:38px;border-radius:9px}
.kwr input:first-of-type{font-weight:600}
.kwr input:nth-of-type(2){font-family:var(--mono);font-size:12px}
.kwr input.bad{border-color:var(--warn)}
.kwr .cnt{font-family:var(--mono);font-size:12px;text-align:right}.kwr .cnt.zero{color:var(--warn);font-weight:700}
.kwr .grip{cursor:grab;display:flex;align-items:center;justify-content:center;color:var(--muted);user-select:none;touch-action:none;height:34px;min-height:34px;width:100%;padding:0;border:0;background:transparent;border-radius:6px}
.kwr .grip:hover,.kwr .grip:focus-visible{background:var(--panel2);color:var(--text)}
.kwr .del{width:34px;min-height:34px;height:34px;padding:0;border-radius:8px;background:transparent}
.kwr.dragging{background:var(--hl);border-radius:8px;box-shadow:0 6px 18px rgba(0,0,0,.4);position:relative;z-index:2}.kwr.dragging .grip{cursor:grabbing}
.kwr.hd{font-size:11px;font-weight:600;letter-spacing:.06em;text-transform:uppercase;color:var(--muted);margin:0 0 2px}
#kwMsg{font-size:13px;min-height:18px;color:var(--warn)}
@media(max-width:640px){header,main,footer{padding-left:16px;padding-right:16px}.grid{gap:8px}.deck{padding:10px}.kwr{grid-template-columns:26px minmax(0,1fr) 44px 34px}.kwr input:nth-of-type(2){grid-column:1/5;grid-row:2}.kwr.hd{display:none}}
</style>
<header>
 <div class="brand"><div class="logo"><svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke-width="2.2" stroke-linecap="round" aria-hidden="true"><path d="M3 12h2M7 8v8M11 4v16M15 7v10M19 10v4"/></svg></div>
  <div class="bt"><span class="bn">Kit Creator</span><span class="bs" data-i18n="hdr_sub"></span></div></div>
 <div class="seg" id="themeSeg" role="group"></div>
 <div class="seg" id="langSeg" role="group"></div>
</header>
<main>
<section class="col c1" aria-labelledby="h-src">
 <div class="ct"><h2 id="h-src" data-i18n="sec_folders"></h2><span class="sm" id="folderSummary"></span></div>
 <div class="pre"><span class="fl" data-i18n="sec_presets"></span>
  <div class="row"><select id="presetSel" aria-label="Presets"></select><button class="sm" id="btnPload" onclick="loadPreset()" data-i18n="btn_pload"></button><button class="sm" id="btnPsave" onclick="savePreset()" data-i18n="btn_psave"></button><button class="sm ghost" id="btnPdel" onclick="deletePreset()" data-i18n="btn_pdel"></button></div>
  <p class="hint" data-i18n="hint_presets"></p></div>
 <div class="row wrap"><button class="grow" onclick="addFolder()" data-i18n="btn_add"></button><button class="grow ghost" onclick="addSubfolders()" data-i18n="btn_addsub" data-title="title_addsub"></button></div>
 <div class="flist" id="folders"></div>
 <div class="row wrap"><button class="sm ghost" id="btnRescan" onclick="rescanAll(true)" data-i18n="btn_rescan" data-title="title_rescan"></button><button class="sm ghost" id="btnClear" onclick="clearFolders()" data-i18n="btn_clear" data-title="title_clear"></button></div>
 <button class="ghost" onclick="kwOpen()" data-title="title_editgroups"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="8" cy="15" r="4"/><path d="M11 12l9-9M17 6l3 3M14 9l2 2"/></svg><span data-i18n="btn_editgroups"></span></button>
 <span class="hint" id="groupsInfo"></span>
 <p class="hint" data-i18n="hint_folders"></p>
</section>
<section class="col c2" aria-labelledby="h-pads">
 <div class="ph"><div><h2 id="h-pads" data-i18n="sec_pads"></h2><span class="lcd" id="lcd"></span></div><div class="tabs" id="tabs" role="tablist"></div></div>
 <div class="bar">
  <button class="soft" id="btnPreview" onclick="doPreview()" data-title="title_preview"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="4"/><circle cx="8.5" cy="8.5" r="1.2" fill="currentColor"/><circle cx="15.5" cy="15.5" r="1.2" fill="currentColor"/><circle cx="12" cy="12" r="1.2" fill="currentColor"/></svg><span data-i18n="btn_preview"></span></button>
  <button class="ghost" id="btnLockAll" onclick="lockAll()" data-i18n="btn_lockall"></button><button class="ghost" id="btnUnlockAll" onclick="unlockAll()" data-i18n="btn_unlockall"></button>
  <label class="mixl"><input type="checkbox" id="mix"><span data-i18n="chk_mix"></span></label>
 </div>
 <div class="deck"><div class="grid" id="pads"></div></div>
 <div class="tools">
  <button id="btnFill" onclick="fillBank()"></button><button class="ghost" onclick="clearBank()" data-i18n="btn_clearbank"></button>
  <span class="sep" aria-hidden="true"></span>
  <label><span data-i18n="lbl_copy"></span><select id="copyTo" onchange="copyTarget=this.value"></select></label><button class="ghost" onclick="copyBank()" data-i18n="btn_copy"></button>
 </div>
 <div class="lay">
  <label><span data-i18n="lbl_layout"></span><select id="layoutSel"></select></label>
  <button id="btnLayApply" onclick="applyLayout()" data-i18n="btn_layapply"></button><button class="ghost" id="btnLaySave" onclick="saveLayout()" data-i18n="btn_laysave"></button><button class="ghost" id="btnLayDel" onclick="deleteLayout()" data-i18n="btn_laydel"></button>
  <span class="hint" data-i18n="hint_layout"></span>
 </div>
 <p class="hint" data-i18n="hint_pads"></p>
 <p class="hint" data-i18n="hint_preview"></p>
</section>
<section class="col c3" aria-labelledby="h-out">
 <h2 id="h-out" data-i18n="sec_output"></h2>
 <div class="field"><span class="fl" data-i18n="lbl_template"></span>
  <div class="box"><span id="tpl"></span><button class="sm ghost" onclick="pickTo('template','xpm')" data-i18n="btn_othertpl"></button><button class="sm ghost" onclick="S.template='';render();save()" data-i18n="btn_builtin" data-title="title_builtin" id="btnBuiltin"></button></div></div>
 <div class="field"><span class="fl" data-i18n="lbl_folder"></span>
  <div class="box"><span class="pth" id="out"></span><button class="sm ghost" onclick="pickTo('output','out')" data-i18n="btn_choose"></button></div></div>
 <div class="two">
  <div class="field"><span class="fl" data-i18n="lbl_kits"></span><div class="stepper"><button type="button" onclick="stepKits(-1)" aria-label="−">−</button><input type="number" min="1" max="999" id="kits" aria-label="Kits"><button type="button" onclick="stepKits(1)" aria-label="+">+</button></div></div>
  <label class="field"><span class="fl" data-i18n="lbl_name"></span><input type="text" id="name" data-ph="ph_name"></label>
 </div>
 <label class="field"><span class="fl" data-i18n="lbl_seed"></span><input type="text" id="seed" data-ph="ph_seed"></label>
 <div class="chks">
  <label><input type="checkbox" id="recursive"><span data-i18n="chk_recursive"></span></label>
  <label><input type="checkbox" id="clear"><span data-i18n="chk_clear"></span></label>
  <label data-title="hint_hardlink"><input type="checkbox" id="hardlink"><span data-i18n="chk_hardlink"></span></label>
 </div>
 <details class="mpc" id="mpcBox"><summary data-i18n="sec_mpc"></summary><div class="mpcbody">
  <p class="hint" data-i18n="hint_mpc"></p>
  <div class="field"><span class="fl" data-i18n="lbl_mpc_host"></span>
   <div class="box"><input type="text" id="mpcHost" data-ph="ph_mpc_host" autocomplete="off" spellcheck="false"><button class="sm ghost" id="mpcTest" onclick="mpcTest()" data-i18n="btn_mpc_test"></button></div></div>
  <div class="two">
   <label class="field"><span class="fl" data-i18n="lbl_mpc_drive"></span><input type="text" id="mpcDrive" list="mpcDrives" autocomplete="off" spellcheck="false"><datalist id="mpcDrives"></datalist></label>
   <label class="field"><span class="fl" data-i18n="lbl_mpc_dest"></span><input type="text" id="mpcDest" autocomplete="off" spellcheck="false"></label>
  </div>
  <div class="chks"><label><input type="checkbox" id="mpcAuto"><span data-i18n="chk_mpc_auto"></span></label></div>
  <button class="sm" id="mpcSend" onclick="mpcSend()" data-i18n="btn_mpc_send"></button></div>
 </details>
 <button class="optbtn" onclick="openOpts()"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M4.2 4.2l2.1 2.1M17.7 17.7l2.1 2.1M2 12h3M19 12h3M4.2 19.8l2.1-2.1M17.7 6.3l2.1-2.1"/></svg><span><b data-i18n="btn_options"></b><small id="optSum"></small></span></button>
 <button id="go" onclick="generate()"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 4l14 8-14 8z"/></svg><span id="goLbl"></span></button>
 <div class="prog"><div class="track"><div id="bar"></div></div><span id="genStatus" role="status"></span></div>
 <pre id="log" style="display:none"></pre>
</section>
</main>
<footer><span id="msg" role="status"></span><span id="footFolders"></span><span id="footPads"></span><span class="end"><span data-i18n="footer"></span> · v__VERSION__</span></footer>
<div id="dlg" class="ovl"><div role="dialog" aria-modal="true"><p id="dlgMsg"></p><input type="text" id="dlgIn"><div class="mf"><button class="ghost" id="dlgNo"></button><button class="pri" id="dlgOk"></button></div></div></div>
<div id="pal" class="ovl" onclick="if(event.target===this)this.style.display='none'"><div role="dialog" aria-modal="true" aria-labelledby="palTitle">
 <div class="mh"><h3 id="palTitle"></h3><button class="sm ghost" onclick="$('pal').style.display='none'" aria-label="×">×</button></div>
 <div class="swg" id="sw"></div>
 <div class="row wrap"><button class="ghost" id="btnNocolor" onclick="setColor(0)"></button><button class="ghost" id="btnImport" onclick="importColors()" data-i18n="btn_import"></button></div>
 <p class="hint" id="palHint"></p>
</div></div>
<div id="opt" class="ovl" onclick="if(event.target===this)closeOpts()"><div role="dialog" aria-modal="true" aria-labelledby="optT">
 <div class="mh"><h3 id="optT" data-i18n="opt_title"></h3><span class="sm" data-i18n="opt_remembered"></span></div>
 <div id="optBody">
  <h4 data-i18n="opt_sec_samples"></h4>
  <div class="opt sel"><span class="ot"><b data-i18n="lbl_padvol"></b><small data-i18n="hint_padvol"></small></span><select id="padVolume" aria-label="dB"></select></div>
  <label class="opt"><input type="checkbox" id="matchLevel"><span class="ot"><b data-i18n="chk_level"></b><small data-i18n="hint_level"></small></span></label>
  <label class="opt"><input type="checkbox" id="warpBpm"><span class="ot"><b data-i18n="chk_warp"></b><small data-i18n="hint_warp"></small></span></label>
  <p class="note" data-i18n="hint_longsamples"></p>
  <hr>
  <h4 data-i18n="opt_sec_key"></h4>
  <label class="opt"><input type="checkbox" id="matchKeyOn"><span class="ot"><b data-i18n="chk_matchkey"></b><small id="matchKeyHint"></small></span></label>
  <div class="opt sel sub" id="matchKeyRow"><span class="ot"><b data-i18n="lbl_matchkey"></b></span><select id="matchKeySel" aria-label="Key"></select></div>
  <label class="opt sub" id="transposeRow"><input type="checkbox" id="transposeKey"><span class="ot"><b data-i18n="chk_transpose"></b><small data-i18n="hint_transpose"></small></span></label>
  <hr>
  <h4 data-i18n="opt_sec_output"></h4>
  <label class="opt"><input type="checkbox" id="flatOutput"><span class="ot"><b data-i18n="chk_flat"></b><small data-i18n="hint_flat"></small></span></label>
  <label class="opt"><input type="checkbox" id="padNumbering"><span class="ot"><b data-i18n="chk_padnum"></b><small data-i18n="hint_padnum"></small></span></label>
 </div>
 <div class="mf"><button class="pri" onclick="closeOpts()" data-i18n="opt_close"></button></div>
</div></div>
<div id="kw" class="ovl"><div role="dialog" aria-modal="true" aria-labelledby="kwT">
 <div class="mh"><div style="display:flex;flex-direction:column;gap:4px"><h3 id="kwT" data-i18n="kw_title"></h3><span class="sm" data-i18n="kw_sub"></span></div>
  <button class="sm ghost" onclick="$('kwHelp').style.display=$('kwHelp').style.display==='none'?'block':'none'" data-i18n="kw_help_btn"></button></div>
 <div id="kwHelp" style="display:none" data-i18n="kw_help"></div>
 <label class="kwbar"><span id="kwTestLbl" data-i18n="kw_test"></span><select id="kwTest"></select></label>
 <div id="kwRows"></div>
 <div id="kwMsg"></div>
 <div class="mf"><button onclick="kwAdd()" data-i18n="kw_add"></button><button class="ghost" onclick="kwReset()" data-i18n="kw_reset"></button><button class="ghost" onclick="editGroupsFile()" data-title="title_editgroups" data-i18n="kw_openfile"></button><span class="sp"></span><button class="ghost" onclick="kwClose()" data-i18n="dlg_cancel"></button><button class="pri" onclick="kwSave()" data-i18n="kw_save"></button></div>
</div></div>
<script>
const TOKEN="__TOKEN__";
const I18N={
en:{drag_hint:"drag it onto another pad to move or swap it",pads_swapped:"Pads {0} and {1} swapped",pad_moved:"Pad {0} moved to pad {1}",sec_mpc:"Send to the MPC (wifi)",hint_mpc:"Sends the kits over your network to the MPC's drive, with no need for controller mode. Needs MPC firmware 3.10.1 or later with Developer Mode on (Preferences › Enhancements; it is experimental, so use it only on a network you trust). Enter the MPC's IP address, press Test to see its drives, pick one and the folder to use. Nothing on the MPC is ever overwritten.",lbl_mpc_host:"MPC address",ph_mpc_host:"e.g. 192.168.1.50",btn_mpc_test:"Test connection",lbl_mpc_drive:"Drive",lbl_mpc_dest:"Folder on the drive",chk_mpc_auto:"Send automatically after generating",btn_mpc_send:"Send last kits to the MPC",mpc_testing:"Connecting to the MPC…",mpc_drives:"Connected. Drives: {0}",mpc_sending_msg:"Sending to the MPC…",mpc_progress:"Sending kit {0} of {1}",mpc_done:"✔ Sent to the MPC",need_mpc_host:"Enter the MPC's address first.",need_mpc_drive:"Choose the MPC drive first (press Test connection).",hdr_sub:"by Wavethings · .xpm drum kit generator for MPC",chk_mix:"Mix: add the folder to the pad instead of replacing it",lbl_theme:"Theme",lbl_lang:"Language",st_ready:"Ready",folder_summary:"{0} folder(s) · {1} samples",foot_folders:"{0} folder(s)",foot_pads:"{0} pad(s) assigned",lcd_bank:"Bank {0} · {1}/16 pads",pad_empty:"Empty",pad_random:"one picked at random per kit",pad_aria:"Pad {0}: {1}. Click to assign the active folder",pad_group_aria:"Keyword group of pad {0} ({1})",choke_opt:"Choke {0}",choke_opt_none:"No choke",btn_go1:"Generate 1 kit",btn_goN:"Generate {0} kits",gen_progress:"Kit {0} of {1}",done_n:"✔ Done: {0} kit(s) in {1}",opt_remembered:"Remembered between sessions",remove_folder:"Remove {0}",kw_col_count:"Samples",btn_options:"Options…",btn_editgroups:"Edit keyword groups",btn_fill:"Whole bank → {0}",fill_none:"active folder",btn_preview:"Preview kit",btn_lockall:"Lock all",btn_unlockall:"Unlock all",title_preview:"Pick a sample for every assigned pad, like a generated kit would — then listen to it, pick another for one pad, or lock it",hint_preview:"“Preview kit” picks a sample for each pad. On a pad, the play button listens to it (a transposed sample plays pitched), the shuffle button picks another sample for that pad only, and the padlock locks it: a locked pad keeps that exact sample in every kit you generate, while the other pads stay random — handy to look for combinations around a few sounds. To export exactly the kit you hear, lock all pads and generate 1 kit.",hint_folders:"1) Add folders (⌘-click to pick several, or a parent folder to add all its subfolders) · 2) select one · 3) click the pads to assign it. The folder's color is applied to its pads on the MPC. “Pack” marks an unsorted pack: its pads pick a keyword group.",hint_pads:"Layout matches the MPC: pad 1 is bottom-left. Pads with several folders show diagonal stripes: for each kit one folder is picked at random (equal probability for all) and then a sample from it. The pad's color comes from its first folder. Shift+click does the opposite of “Mix”. Every pad has its own choke (mute group): pads with the same number cut each other off, e.g. closed and open hi-hat. A pad linked to a Pack folder shows a dropdown to pick a keyword group for it — leave it on “— whole pack —” to use every sample in the pack instead.",hint_warp:"Every loop gets Warp switched on, so it follows the project's tempo. A sample is a loop when its name or folder says “loop”, or when its pad uses a Loop keyword group. The tempo is taken from the name (“128bpm”, or a bare number like “DPT_A#_138_Bass_Loop” if it fits the loop's length); if there is none, it is estimated from the loop's length (whole 4/4 bars, 90–180 BPM). One-shots are never warped.",hint_longsamples:"Long samples are never cut: any sample longer than 300,000 frames (about 6.8 s at 44.1 kHz) gets its end marker set to its real end. This always happens, with or without Warp.",hint_hardlink:"Hard links make the kits take no extra space. They only work when the samples and the output folder are on the same drive and the drive supports them (not across drives, not on exFAT/FAT cards); otherwise the samples are copied and the log says why.",chk_hardlink:"Link samples instead of copying (same drive only)",hint_matchkey:"Reads the root note from file names (e.g. \"Bass_C1\", \"Synth_Dm\", \"Lead - F#3\") and, when a folder has that information, keeps every kit's samples in one key. Folders without a detected key (drums, for example) are never filtered. Detection is best-effort and may miss or misread some names; add {key} to the kit name to show each kit's key. Filterable folders show a ♪ badge.",hint_transpose:"Instead of skipping samples in other keys, they are pitched to the kit's key by the shortest way (−6 to +5 semitones). Only the root note in the file name counts: Bm to E is +5. The log lists each transposed pad. Drums are not touched.",key_badge:"♪ {0}/{1} tagged · {2}",
 sec_presets:"Presets",btn_pload:"Load",btn_psave:"Save…",btn_pdel:"Delete",preset_none:"(no presets yet)",preset_choose:"Choose a preset…",
 hint_presets:"A preset remembers your folders, pad assignments, choke groups and colors, plus the kit options: volume, Warp, key, sample numbering and one folder per kit. Folder paths are saved as they are on this computer.",
 preset_name:"Preset name:",preset_overwrite:"A preset called “{0}” already exists. Overwrite it?",preset_saved:"Preset “{0}” saved",
 preset_load_confirm:"Replace the current folders, pad assignments and kit options with preset “{0}”?",preset_loaded:"Preset “{0}” loaded",
 preset_missing:" · {0} folder(s) not found (is a drive disconnected?)",preset_delete_confirm:"Delete preset “{0}”?",preset_need_folders:"Add at least one folder first",
 footer:"© 2026 Wavethings · Open source (MIT License)",sec_folders:"Sample folders",btn_rescan:"↻ Rescan",title_rescan:"Read the folders again (also happens automatically when you come back to this window)",rescanned:"{0} folder(s) rescanned",dlg_ok:"OK",dlg_cancel:"Cancel",btn_add:"＋ Add folders",btn_addsub:"＋ Add subfolders of…",btn_clear:"Clear all",title_clear:"Remove every folder and its pad assignments",confirm_clear:"Remove all {0} folders and their pad assignments?",cleared:"All folders removed",
 title_addsub:"Adds each subfolder of a parent folder as a separate folder",
 sec_output:"Output",lbl_template:"Template",btn_othertpl:"Use another .xpm…",btn_builtin:"Built-in",title_builtin:"Back to the built-in template",
 lbl_folder:"Folder",btn_choose:"Choose…",lbl_kits:"No. of kits",lbl_name:"Name",ph_name:"e.g. Trance (numbered automatically)",lbl_seed:"Seed",ph_seed:"(optional) same seed = same kits",
 chk_recursive:"Include subfolders",chk_clear:"Empty and uncolor unassigned pads",lbl_padvol:"Default pad volume",hint_padvol:"Lowers every assigned pad by this amount (0 dB = unchanged). Samples taken straight from a pack are usually mastered hot, so −3 to −6 dB leaves room on the MPC's master.",opt_vol:"{0} dB",
 pv_play:"Listen",pv_reroll:"Pick another sample for this pad",pv_lock:"Lock: this pad keeps this sample in every generated kit",pv_unlock:"Unlock",
 pv_none:"Assign some pads first",pv_working:"Picking samples…",pv_unmatched:"No sample found for pad(s): {0}",pv_cant_play:"This file can't be played here",pv_key:"Kit key: {0}",pv_locked:"{0} locked pad(s)",
 lbl_layout:"Layout:",btn_layapply:"Apply to bank",btn_laysave:"Save bank…",btn_laydel:"Delete",layout_none:"— choose a layout —",
 lay_builtin:"Built-in",lay_user:"Mine",
 hint_layout:"A layout puts a keyword group on each pad of the bank (and the choke for hi-hats), for the Pack folder selected on the left — switch to another pack and apply it again, no need to start over.",
 lay_need_pack:"Select a Pack folder on the left first (or tick “Pack” on one)",lay_packify:"“{0}” is not marked as a Pack. Mark it and apply the layout?",
 lay_replace:"Replace the pads of bank {0} with layout “{1}”?",lay_applied:"Layout “{0}” applied to bank {1}: {2} pad(s)",lay_skipped:" · {0} skipped (group not found: {1})",
 lay_name:"Layout name:",lay_overwrite:"A layout called “{0}” already exists. Overwrite it?",lay_saved:"Layout “{0}” saved ({1} pad(s))",lay_nothing:"This bank has no pads using a keyword group, so there is nothing to save",
 lay_delete_confirm:"Delete layout “{0}”?",
 chk_level:"Even out the volume of the pads",hint_level:"Measures each sample (its loudest 100 ms) and corrects the pad volumes toward the kit's median loudness, within −9 dB / +3 dB. It adds to the default volume below. Loops and one-shots are treated alike.",
 opt_level:"even levels",
 opt_title:"Options",opt_close:"Done",opt_sec_samples:"Samples",opt_sec_key:"Key",opt_sec_output:"Output",
 opt_sum_none:"Default options",opt_warp:"Warp loops",opt_key:"key {0}",opt_transpose:"transposing",opt_flat:"one folder",opt_link:"linking",opt_padnum:"pad numbering",opt_norec:"no subfolders",opt_keep:"keep other pads",
 chk_warp:"Warp loops (follow the project's tempo)",
 chk_transpose:"Transpose samples in other keys to the kit's key instead of skipping them",
 chk_flat:"All kits and samples in one folder",
 hint_flat:"Instead of one folder per kit, every .xpm and all samples go straight into the output folder. Easier to browse on the MPC, whose file browser can filter to show only kits. A sample that is already there with identical content is shared by the kits; a different file with the same name gets a numeric suffix. Nothing existing is overwritten.",
 chk_padnum:"Number samples by pad (for Maschine and others)",
 hint_padnum:"Prefixes every output sample with its pad number (e.g. \"001_Kick.wav\"), so sorting the kit folder by name also sorts it by pad. Lets samplers with no .xpm support of their own import the kit too: select a bank's 16 files together in Finder/Explorer (already in order) and drop them onto the sampler's first pad — Maschine, Battery and most hardware samplers auto-assign one file per pad from there.",
 chk_matchkey:"Give each kit one key",lbl_matchkey:"Key",key_random:"Random per kit",
 hint_matchkey_off:"No folder has a detected key yet — add \"C1\", \"Dm\", \"F#\" and the like to your file names to use this filter.",
 pack_toggle:"Pack",pack_toggle_title:"Unsorted pack: pads linked to it show a dropdown to pick a keyword group instead of using the whole folder",
 kw_whole:"— whole pack —",
 sec_pads:"Pads",bank:"Bank {0}",
 btn_clearbank:"Clear bank",lbl_copy:"Copy this bank to",btn_copy:"Copy",opt_all:"all the others",
 pal_title:"Folder color",btn_nocolor:"No color",btn_import:"Import colors from an .xpm",
 pal_title_group:"Color for group “{0}”",btn_usefolder:"Use the folder's color",
 hint_pal_group:"This color is used on every pad set to this group, wherever it's assigned, instead of its folder's color.",
 group_color_title:"Set a color for every pad using “{0}”",
 title_editgroups:"Edit the keyword groups here, or open keyword_groups.txt in a text editor",
 theme_dark:"Dark",theme_light:"Light",theme_mpc:"Classic MPC",
 kw_title:"Keyword groups",kw_sub:"Each group is a pad type for Pack mode. Separate keywords with commas. Drag ⠿ to reorder.",
 kw_help_btn:"Syntax help",kw_help:"word  → the sample's folder or file name contains it (case-insensitive).\n-word  → exclusion: a sample containing it never goes in this group (“-loop” keeps loops out of one-shot groups).\n+word  → requirement: it must contain it (“Loop Bass: +loop, bass, sub” = loops that also say bass or sub).\nShort words (up to 3-4 letters, like sd, cp, hh) only match as whole words. The order here is the order of the pad dropdown.",
 kw_test:"Count samples in:",kw_test_none:"(no Pack folder)",kw_add:"＋ Add group",kw_reset:"Restore defaults",kw_openfile:"Open as text file",kw_save:"Save groups",
 kw_col_name:"Group",kw_col_words:"Keywords",kw_name_ph:"Group name",kw_words_ph:"kick, kik, bd, -loop",kw_del:"Delete group",
 kw_drag:"Drag to reorder (or Alt+↑/↓)",
 choke_title:"Choke (mute group) of pad {0}",kw_reset_confirm:"Replace all your groups with the built-in defaults? Your current file is kept as keyword_groups.txt.bak.",
 kw_used_confirm:"{0} pad assignment(s) use groups you deleted or renamed to something unknown. They will go back to “whole pack”. Continue?",
 kw_saved:"{0} keyword group(s) saved",
 err_bad_name:"Every group needs a name (it cannot contain “:”).",err_dup_name:"Two groups have the same name.",err_no_keywords:"Every group needs at least one keyword.",err_no_groups:"Add at least one group.",
 groups_count:"{0} keyword group(s) loaded",
 hint_pal:"These are the MPC's own pad colors. If you need one that isn't here, import an .xpm where you painted pads with it (classic format or the one saved by MPC 3.x) and it will be added.",
 not_found:"⚠ folder not found",n_samples:"{0} samples",pads_lbl:"pads",none:"none",chg_color:"Change color",no_folders:"No folders yet.",tpl_builtin:"Built-in (128 empty pads)",not_chosen:"(not chosen)",
 pick_first:"Select a folder first",added:"{0} folder(s) added",added_sub:"{0} subfolder(s) added",skipped:" ({0} skipped: empty or already added)",
 copied:"Bank {0} copied to {1}",need_out:"Missing output folder",need_pads:"Assign a folder to at least one pad",generating:"Generating…",done:"✔ Done",
 busy:"A generation is already running",found:"{0} colors found in the file.",ask_path:"Full path:",ask_paths:"Folder paths separated by ;",
 "col.red_orange":"Red-orange","col.amber":"Amber","col.mustard":"Mustard","col.gold":"Gold","col.chartreuse":"Chartreuse","col.light_green":"Light green","col.spring":"Spring green","col.mint":"Mint","col.sky":"Sky blue","col.azure":"Azure","col.indigo":"Indigo","col.purple":"Purple","col.rose":"Rose","col.jade":"Jade","col.red":"Red","col.orange":"Orange","col.yellow":"Yellow","col.green":"Green","col.petrol":"Petrol blue","col.lime":"Lime","col.turquoise":"Turquoise","col.cyan":"Cyan","col.blue":"Blue","col.violet":"Violet","col.magenta":"Magenta","col.pink":"Pink","col.white":"White","col.grey":"Grey","col.imported":"Imported"},
es:{drag_hint:"arrástralo a otro pad para moverlo o intercambiarlo",pads_swapped:"Pads {0} y {1} intercambiados",pad_moved:"Pad {0} movido al pad {1}",sec_mpc:"Enviar a la MPC (wifi)",hint_mpc:"Envía los kits por tu red al disco de la MPC, sin pasar por modo controlador. Requiere firmware 3.10.1 o superior con el Modo Desarrollador activado (Preferences › Enhancements; es experimental, úsalo solo en una red de confianza). Escribe la IP de la MPC, pulsa Probar para ver sus discos, elige uno y la carpeta. Nunca se sobrescribe nada de la MPC.",lbl_mpc_host:"Dirección de la MPC",ph_mpc_host:"p. ej. 192.168.1.50",btn_mpc_test:"Probar conexión",lbl_mpc_drive:"Disco",lbl_mpc_dest:"Carpeta en el disco",chk_mpc_auto:"Enviar automáticamente al generar",btn_mpc_send:"Enviar los últimos kits a la MPC",mpc_testing:"Conectando con la MPC…",mpc_drives:"Conectado. Discos: {0}",mpc_sending_msg:"Enviando a la MPC…",mpc_progress:"Enviando kit {0} de {1}",mpc_done:"✔ Enviado a la MPC",need_mpc_host:"Escribe primero la dirección de la MPC.",need_mpc_drive:"Elige primero el disco de la MPC (pulsa Probar conexión).",hdr_sub:"by Wavethings · generador de kits .xpm para MPC",chk_mix:"Mezclar: añadir la carpeta al pad en vez de reemplazarla",lbl_theme:"Tema",lbl_lang:"Idioma",st_ready:"Preparado",folder_summary:"{0} carpeta(s) · {1} samples",foot_folders:"{0} carpeta(s)",foot_pads:"{0} pad(s) asignados",lcd_bank:"Banco {0} · {1}/16 pads",pad_empty:"Vacío",pad_random:"una al azar por kit",pad_aria:"Pad {0}: {1}. Pulsa para asignar la carpeta activa",pad_group_aria:"Grupo de palabras clave del pad {0} ({1})",choke_opt:"Choke {0}",choke_opt_none:"Sin choke",btn_go1:"Generar 1 kit",btn_goN:"Generar {0} kits",gen_progress:"Kit {0} de {1}",done_n:"✔ Terminado: {0} kit(s) en {1}",opt_remembered:"Se recuerdan entre sesiones",remove_folder:"Quitar {0}",kw_col_count:"Muestras",btn_options:"Opciones…",btn_editgroups:"Editar grupos de palabras clave",btn_fill:"Banco completo → {0}",fill_none:"carpeta activa",btn_preview:"Previsualizar kit",btn_lockall:"Bloquear todo",btn_unlockall:"Desbloquear todo",title_preview:"Elige una muestra para cada pad asignado, como haría un kit generado — y luego escúchala, elige otra para un pad o bloquéalo",hint_preview:"«Previsualizar kit» elige una muestra para cada pad. En cada pad, el botón de play la escucha (una muestra transpuesta suena ya cambiada de tono), el de barajar elige otra muestra solo para ese pad, y el candado lo bloquea: un pad bloqueado conserva exactamente esa muestra en todos los kits que generes, mientras los demás pads siguen al azar — ideal para buscar combinaciones alrededor de unos pocos sonidos. Para exportar justo el kit que oyes, bloquea todos los pads y genera 1 kit.",hint_folders:"1) Añade carpetas (⌘-clic para elegir varias, o una carpeta madre para añadir todas sus subcarpetas) · 2) selecciona una · 3) pulsa los pads para asignársela. El color de la carpeta se aplica a sus pads en la MPC. «Pack» marca un pack sin ordenar: sus pads eligen un grupo de palabras clave.",hint_pads:"Disposición igual que la MPC: el pad 1 es el de abajo a la izquierda. Los pads con varias carpetas se ven con franjas diagonales: en cada kit se elige una carpeta al azar (todas con la misma probabilidad) y una muestra de ella. El color del pad es el de su primera carpeta. Mayús+clic hace lo contrario de «Mezclar». Cada pad tiene su propio choke (grupo de silencio): los pads con el mismo número se cortan entre sí, p. ej. hi-hat cerrado y abierto. Un pad vinculado a una carpeta Pack muestra un desplegable para elegir su grupo de palabras clave — déjalo en «— todo el pack —» para usar todas las muestras del pack.",hint_warp:"Todos los loops reciben Warp activado, así siguen el tempo del proyecto. Un sample es un loop si su nombre o su carpeta dice «loop», o si su pad usa un grupo de palabras clave de Loop. El tempo se toma del nombre («128bpm», o un número suelto como «DPT_A#_138_Bass_Loop» si encaja con la duración del loop); si no hay, se estima por la duración del loop (compases de 4/4 enteros, 90–180 BPM). Los one-shots nunca llevan Warp.",hint_longsamples:"Los samples largos nunca se cortan: a todo sample de más de 300.000 frames (unos 6,8 s a 44,1 kHz) se le pone el marcador de final en su final real. Ocurre siempre, con o sin Warp.",hint_hardlink:"Los enlaces duros hacen que los kits no ocupen espacio extra. Solo funcionan si los samples y la carpeta de salida están en el mismo disco y este los admite (no entre discos distintos, ni en tarjetas exFAT/FAT); si no, se copian y el registro dice por qué.",chk_hardlink:"Enlazar samples en vez de copiar (solo en el mismo disco)",hint_matchkey:"Lee la nota raíz en el nombre del archivo (p. ej. \"Bass_C1\", \"Synth_Dm\", \"Lead - F#3\") y, cuando una carpeta tiene esa información, usa siempre la misma tonalidad dentro de cada kit. Las carpetas sin tonalidad detectada (batería, por ejemplo) nunca se filtran. La detección es aproximada y puede fallar con algunos nombres; añade {key} al nombre del kit para mostrar la tonalidad de cada kit. Las carpetas filtrables llevan una insignia ♪.",hint_transpose:"En vez de descartar los samples de otras tonalidades, se suben o bajan de tono a la del kit por el camino más corto (de −6 a +5 semitonos). Solo cuenta la nota raíz del nombre del archivo: Bm a E son +5. El registro lista cada pad transpuesto. Los drums no se tocan.",key_badge:"♪ {0}/{1} con tonalidad · {2}",
 sec_presets:"Presets",btn_pload:"Cargar",btn_psave:"Guardar…",btn_pdel:"Borrar",preset_none:"(aún no hay presets)",preset_choose:"Elige un preset…",
 hint_presets:"Un preset recuerda tus carpetas, asignaciones de pads, grupos de choque y colores, y las opciones del kit: volumen, Warp, tonalidad, numerar samples y una carpeta por kit. Las rutas se guardan tal como están en este equipo.",
 preset_name:"Nombre del preset:",preset_overwrite:"Ya existe un preset llamado «{0}». ¿Sobrescribirlo?",preset_saved:"Preset «{0}» guardado",
 preset_load_confirm:"¿Reemplazar las carpetas, asignaciones y opciones del kit actuales por el preset «{0}»?",preset_loaded:"Preset «{0}» cargado",
 preset_missing:" · {0} carpeta(s) no encontrada(s) (¿hay un disco desconectado?)",preset_delete_confirm:"¿Borrar el preset «{0}»?",preset_need_folders:"Añade primero alguna carpeta",
 footer:"© 2026 Wavethings · Código abierto (Licencia MIT)",sec_folders:"Carpetas de samples",btn_rescan:"↻ Reescanear",title_rescan:"Vuelve a leer las carpetas (también ocurre solo al volver a esta ventana)",rescanned:"{0} carpeta(s) reescaneadas",dlg_ok:"Aceptar",dlg_cancel:"Cancelar",btn_add:"＋ Añadir carpetas",btn_addsub:"＋ Añadir subcarpetas de…",btn_clear:"Quitar todas",title_clear:"Quita todas las carpetas y sus asignaciones de pads",confirm_clear:"¿Quitar las {0} carpetas y sus asignaciones de pads?",cleared:"Carpetas quitadas",
 title_addsub:"Añade cada subcarpeta de una carpeta madre como carpeta independiente",
 sec_output:"Salida",lbl_template:"Plantilla",btn_othertpl:"Usar otro .xpm…",btn_builtin:"Integrada",title_builtin:"Volver a la plantilla integrada",
 lbl_folder:"Carpeta",btn_choose:"Elegir…",lbl_kits:"Nº de kits",lbl_name:"Nombre",ph_name:"p. ej. Trance (se numera solo)",lbl_seed:"Semilla",ph_seed:"(opcional) misma semilla = mismos kits",
 chk_recursive:"Incluir subcarpetas",chk_clear:"Vaciar y sin color en pads sin asignar",lbl_padvol:"Volumen por defecto de los pads",hint_padvol:"Baja todos los pads asignados esta cantidad (0 dB = sin cambios). Los samples de un pack suelen venir masterizados muy fuertes, así que de −3 a −6 dB deja margen en el master de la MPC.",opt_vol:"{0} dB",
 pv_play:"Escuchar",pv_reroll:"Elegir otra muestra solo para este pad",pv_lock:"Bloquear: este pad conserva esta muestra en todos los kits generados",pv_unlock:"Desbloquear",
 pv_none:"Asigna primero algún pad",pv_working:"Eligiendo muestras…",pv_unmatched:"No hay muestras para el/los pad(s): {0}",pv_cant_play:"Este archivo no se puede reproducir aquí",pv_key:"Tonalidad del kit: {0}",pv_locked:"{0} pad(s) bloqueados",
 lbl_layout:"Disposición:",btn_layapply:"Aplicar al banco",btn_laysave:"Guardar banco…",btn_laydel:"Borrar",layout_none:"— elige una disposición —",
 lay_builtin:"Incluidas",lay_user:"Mías",
 hint_layout:"Una disposición pone un grupo de palabras clave en cada pad del banco (y el choke de los hi-hats), para la carpeta Pack seleccionada a la izquierda — cambia de pack y vuelve a aplicarla, sin empezar de cero.",
 lay_need_pack:"Selecciona primero una carpeta Pack a la izquierda (o marca «Pack» en una)",lay_packify:"«{0}» no está marcada como Pack. ¿Marcarla y aplicar la disposición?",
 lay_replace:"¿Sustituir los pads del banco {0} por la disposición «{1}»?",lay_applied:"Disposición «{0}» aplicada al banco {1}: {2} pad(s)",lay_skipped:" · {0} omitidos (grupo no encontrado: {1})",
 lay_name:"Nombre de la disposición:",lay_overwrite:"Ya existe una disposición llamada «{0}». ¿Sobrescribirla?",lay_saved:"Disposición «{0}» guardada ({1} pad(s))",lay_nothing:"Este banco no tiene pads con un grupo de palabras clave, así que no hay nada que guardar",
 lay_delete_confirm:"¿Borrar la disposición «{0}»?",
 chk_level:"Igualar el volumen de los pads",hint_level:"Mide cada muestra (sus 100 ms más fuertes) y corrige el volumen de los pads hacia la sonoridad mediana del kit, entre −9 dB y +3 dB. Se suma al volumen por defecto de abajo. Loops y one-shots se tratan igual.",
 opt_level:"volúmenes igualados",
 opt_title:"Opciones",opt_close:"Hecho",opt_sec_samples:"Samples",opt_sec_key:"Tonalidad",opt_sec_output:"Salida",
 opt_sum_none:"Opciones por defecto",opt_warp:"Warp en loops",opt_key:"tonalidad {0}",opt_transpose:"transponiendo",opt_flat:"una carpeta",opt_link:"enlazando",opt_padnum:"numeración de pads",opt_norec:"sin subcarpetas",opt_keep:"conservar otros pads",
 chk_warp:"Warp en los loops (siguen el tempo del proyecto)",
 chk_transpose:"Transponer a la tonalidad del kit los samples de otras tonalidades en vez de descartarlos",
 chk_flat:"Todos los kits y samples en una sola carpeta",
 hint_flat:"En lugar de una carpeta por kit, todos los .xpm y los samples van directamente a la carpeta de salida. Más cómodo en la MPC, cuyo navegador puede filtrar para mostrar solo kits. Un sample que ya esté allí con el mismo contenido se comparte entre kits; un archivo distinto con el mismo nombre recibe un sufijo numérico. No se sobrescribe nada existente.",
 chk_padnum:"Numerar samples por pad (para Maschine y otros)",
 hint_padnum:"Añade el número de pad delante de cada muestra de salida (p. ej. \"001_Kick.wav\"), para que ordenar la carpeta del kit por nombre también la ordene por pad. Así, un sampler sin soporte propio de .xpm puede importar el kit igualmente: selecciona juntos los 16 archivos de un banco en el Finder/Explorador (ya están en orden) y suéltalos sobre el primer pad del sampler — Maschine, Battery y la mayoría de samplers hardware asignan uno por pad a partir de ahí.",
 chk_matchkey:"Dar una tonalidad a cada kit",lbl_matchkey:"Tonalidad",key_random:"Aleatoria por kit",
 hint_matchkey_off:"Ninguna carpeta tiene tonalidad detectada todavía — añade \"C1\", \"Dm\", \"F#\" o similar a los nombres de archivo para usar este filtro.",
 pack_toggle:"Pack",pack_toggle_title:"Pack sin ordenar: los pads vinculados a él muestran un desplegable para elegir un grupo de palabras clave en vez de usar la carpeta entera",
 kw_whole:"— todo el pack —",
 sec_pads:"Pads",bank:"Banco {0}",
 btn_clearbank:"Vaciar banco",lbl_copy:"Copiar este banco a",btn_copy:"Copiar",opt_all:"todos los demás",
 pal_title:"Color de la carpeta",btn_nocolor:"Sin color",btn_import:"Importar colores de un .xpm",
 pal_title_group:"Color del grupo «{0}»",btn_usefolder:"Usar el color de la carpeta",
 hint_pal_group:"Este color se usa en todos los pads con este grupo, dondequiera que estén asignados, en vez del color de su carpeta.",
 group_color_title:"Fija un color para todos los pads que usan «{0}»",
 title_editgroups:"Edita los grupos aquí, o abre keyword_groups.txt en un editor de texto",
 theme_dark:"Oscuro",theme_light:"Claro",theme_mpc:"MPC clásico",
 kw_title:"Grupos de palabras clave",kw_sub:"Cada grupo es un tipo de pad para el modo Pack. Separa las palabras con comas. Arrastra ⠿ para reordenar.",
 kw_help_btn:"Ayuda de sintaxis",kw_help:"palabra  → el nombre de la carpeta o del archivo la contiene (sin distinguir mayúsculas).\n-palabra  → exclusión: una muestra que la contenga nunca entra en este grupo («-loop» deja los loops fuera de los grupos de one-shots).\n+palabra  → requisito: debe contenerla («Loop Bass: +loop, bass, sub» = loops que además dicen bass o sub).\nLas palabras cortas (hasta 3-4 letras, como sd, cp, hh) solo coinciden como palabra completa. El orden de aquí es el del desplegable de los pads.",
 kw_test:"Contar muestras en:",kw_test_none:"(sin carpeta Pack)",kw_add:"＋ Añadir grupo",kw_reset:"Restaurar valores",kw_openfile:"Abrir como archivo de texto",kw_save:"Guardar grupos",
 kw_col_name:"Grupo",kw_col_words:"Palabras clave",kw_name_ph:"Nombre del grupo",kw_words_ph:"kick, kik, bd, -loop",kw_del:"Borrar grupo",
 kw_drag:"Arrastra para reordenar (o Alt+↑/↓)",
 choke_title:"Choke (grupo de silencio) del pad {0}",kw_reset_confirm:"¿Sustituir todos tus grupos por los predeterminados? Tu archivo actual se guarda como keyword_groups.txt.bak.",
 kw_used_confirm:"{0} asignación(es) de pads usan grupos que has borrado o renombrado a algo desconocido. Volverán a «todo el pack». ¿Continuar?",
 kw_saved:"{0} grupo(s) de palabras clave guardados",
 err_bad_name:"Cada grupo necesita un nombre (no puede contener «:»).",err_dup_name:"Hay dos grupos con el mismo nombre.",err_no_keywords:"Cada grupo necesita al menos una palabra clave.",err_no_groups:"Añade al menos un grupo.",
 groups_count:"{0} grupo(s) de palabras clave cargados",
 hint_pal:"Estos son los colores de pad propios de la MPC. Si necesitas otro que no esté, importa un .xpm donde hayas pintado pads con él (formato clásico o el que guarda la MPC 3.x) y se añadirá.",
 not_found:"⚠ carpeta no encontrada",n_samples:"{0} samples",pads_lbl:"pads",none:"ninguno",chg_color:"Cambiar color",no_folders:"Aún no hay carpetas.",tpl_builtin:"Integrada (128 pads vacíos)",not_chosen:"(sin elegir)",
 pick_first:"Selecciona primero una carpeta",added:"{0} carpeta(s) añadida(s)",added_sub:"{0} subcarpeta(s) añadida(s)",skipped:" ({0} omitidas: vacías o ya añadidas)",
 copied:"Banco {0} copiado a {1}",need_out:"Falta la carpeta de salida",need_pads:"Asigna alguna carpeta a algún pad",generating:"Generando…",done:"✔ Terminado",
 busy:"Ya hay una generación en curso",found:"{0} colores encontrados en el archivo.",ask_path:"Ruta completa:",ask_paths:"Rutas de carpetas separadas por ;",
 "col.red_orange":"Rojo anaranjado","col.amber":"Ámbar","col.mustard":"Mostaza","col.gold":"Dorado","col.chartreuse":"Chartreuse","col.light_green":"Verde claro","col.spring":"Verde primavera","col.mint":"Menta","col.sky":"Azul cielo","col.azure":"Azur","col.indigo":"Índigo","col.purple":"Púrpura","col.rose":"Rosa fuerte","col.jade":"Jade","col.red":"Rojo","col.orange":"Naranja","col.yellow":"Amarillo","col.green":"Verde","col.petrol":"Azul petróleo","col.lime":"Lima","col.turquoise":"Turquesa","col.cyan":"Cian","col.blue":"Azul","col.violet":"Violeta","col.magenta":"Magenta","col.pink":"Rosa","col.white":"Blanco","col.grey":"Gris","col.imported":"Importado"}};
let LANG="en";
const t=(k,...a)=>{let s=(I18N[LANG]&&I18N[LANG][k])??I18N.en[k]??k;a.forEach((v,i)=>s=s.split("{"+i+"}").join(v));return s};
function applyStatic(){
  document.querySelectorAll("[data-i18n]").forEach(e=>e.textContent=t(e.dataset.i18n));
  document.querySelectorAll("[data-ph]").forEach(e=>e.placeholder=t(e.dataset.ph));
  document.querySelectorAll("[data-title]").forEach(e=>e.title=t(e.dataset.title));
  $("themeSeg").setAttribute("aria-label",t("lbl_theme"));$("langSeg").setAttribute("aria-label",t("lbl_lang"));
  $("msg").dataset.idle=t("st_ready");renderHeader();
  document.documentElement.lang=LANG}
const THEME_SW={dark:"#15171C",light:"#FFFFFF",mpc:"#B3122B"};
let curTheme="dark",busy=false;
function renderHeader(){
  $("themeSeg").innerHTML=["dark","light","mpc"].map(k=>`<button type="button" aria-pressed="${curTheme===k}" onclick="setTheme('${k}')"><span class="sd" style="background:${THEME_SW[k]}"></span>${esc(t(`theme_${k}`))}</button>`).join("");
  $("langSeg").innerHTML=[["es","ES","Español"],["en","EN","English"]].map(([k,l,n])=>`<button type="button" aria-pressed="${LANG===k}" title="${n}" onclick="setLang('${k}')">${l}</button>`).join("")}
function setTheme(k){S.theme=k;applyTheme();save()}
function setLang(k){LANG=S.lang=k;$("msg").textContent="";applyStatic();render();save()}
const colName=c=>{const m=/^Import(?:ed|ado) (\d+)$/.exec(c.name);return m?t("col.imported")+" "+m[1]:(I18N[LANG]["col."+c.name]||c.name)};
const S={template:"",output:"",kits:10,name:"Kit {n:03d}",seed:"",recursive:true,clear:true,hardlink:false,mix:false,matchKey:"",padNumbering:false,flatOutput:false,lang:"",theme:"",preset:"",folders:[],padmap:{},padChoke:{},warpBpm:true,transposeKey:false,padVolume:0,matchLevel:false,mpcHost:"",mpcDrive:"",mpcDest:"Kits",mpcAuto:false,locks:{},lockSig:{},preview:{},previewKey:null};
let PAL=[],PRESETS={},GROUPS={},GROUPNAMES=[],GROUPCOLORS={},active=null,bank=0,palFor=null,palType="folder",MAC=true,saveT=null,copyTarget="all";
const $=id=>document.getElementById(id), BANKS="ABCDEFGH";
const esc=s=>String(s).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const jsq=s=>String(s).replace(/\\/g,"\\\\").replace(/'/g,"\\'");
const entryColor=(e,f)=>{const g=entryGroup(e);return(g&&GROUPCOLORS[g])?GROUPCOLORS[g]:f.color};
const css=v=>v?`rgb(${((v>>16)&127)*2},${((v>>8)&127)*2},${(v&127)*2})`:"#3a3d44";
async function api(path,body){const r=await fetch(path,{method:body?"POST":"GET",headers:{"X-Token":TOKEN,"Content-Type":"application/json"},body:body?JSON.stringify(body):undefined});return r.json()}
function save(){clearTimeout(saveT);saveT=setTimeout(()=>api("/api/state",S),300)}
const entryId=e=>typeof e==="string"?e:e.id;
const entryGroup=e=>typeof e==="string"?null:(e.group||null);
function folderPads(id){return Object.keys(S.padmap).filter(p=>(S.padmap[p]||[]).some(e=>entryId(e)===id)).map(Number).sort((a,b)=>a-b)}
function rangeText(a){const o=[];for(let i=0;i<a.length;){let j=i;while(a[j+1]===a[j]+1)j++;o.push(j>i+1?a[i]+"-"+a[j]:a.slice(i,j+1).join(", "));i=j+1}return o.join(", ")}
function dlg(msg,o){o=o||{};return new Promise(res=>{
  const d=$("dlg"),i=$("dlgIn");$("dlgMsg").textContent=msg;i.style.display=o.input?"":"none";i.value=o.def||"";
  $("dlgNo").style.display=o.cancel===false?"none":"";$("dlgOk").textContent=t("dlg_ok");$("dlgNo").textContent=t("dlg_cancel");
  const done=v=>{d.style.display="none";document.removeEventListener("keydown",key,true);res(v)};
  const key=e=>{if(e.key==="Escape"){e.preventDefault();done(o.input?null:false)}else if(e.key==="Enter"){e.preventDefault();done(o.input?i.value:true)}};
  document.addEventListener("keydown",key,true);
  $("dlgOk").onclick=()=>done(o.input?i.value:true);$("dlgNo").onclick=()=>done(o.input?null:false);
  d.style.display="flex";if(o.input){i.focus();i.select()}else $("dlgOk").focus()})}
const uiConfirm=m=>dlg(m),uiPrompt=(m,d)=>dlg(m,{input:true,def:d}),uiAlert=m=>dlg(m,{cancel:false});
async function pathFrom(kind){const r=await api("/api/pick",{kind,lang:LANG});if(r.error==="nodialog"){return(await uiPrompt(t("ask_path")))||null}return r.path}
async function pickTo(key,kind){const p=await pathFrom(kind);if(p){S[key]=p;render();save()}}
async function addPaths(paths,skipEmpty){
  const have=new Set(S.folders.map(f=>f.path));let added=0,first=null;
  for(const p of paths){if(have.has(p))continue;
    const used=new Set(S.folders.map(f=>f.color));
    const c=(PAL.find(x=>!used.has(x.value))||PAL[S.folders.length%PAL.length]).value;
    const f={id:"f"+Date.now()+"_"+added,path:p,color:c,count:0,pack:false};await scan(f);
    if(skipEmpty&&f.count<=0)continue;
    S.folders.push(f);have.add(p);added++;first=first||f.id}
  if(first)active=first;render();save();return added}
async function addFolder(){
  const r=await api("/api/pick",{kind:"folders",lang:LANG});
  const ps=r.error==="nodialog"?((await uiPrompt(t("ask_paths")))||"").split(";").map(x=>x.trim()).filter(Boolean):(r.path||[]);
  if(ps.length){const n=await addPaths(ps);$("msg").textContent=t("added",n)}}
async function addSubfolders(){
  const p=await pathFrom("folder");if(!p)return;
  const r=await api("/api/subfolders",{path:p});const n=await addPaths(r.paths,true);
  $("msg").textContent=t("added_sub",n)+(r.paths.length>n?t("skipped",r.paths.length-n):"")}
async function clearFolders(){
  if(!S.folders.length||!(await uiConfirm(t("confirm_clear",S.folders.length))))return;
  S.folders=[];S.padmap={};active=null;$("msg").textContent=t("cleared");render();save()}
const PRESET_OPTS=["padVolume","matchLevel","warpBpm","matchKey","transposeKey","padNumbering","flatOutput"];
async function savePreset(){
  if(!S.folders.length){$("msg").textContent=t("preset_need_folders");return}
  const name=((await uiPrompt(t("preset_name"),S.preset||""))||"").trim().slice(0,60);if(!name)return;
  if(PRESETS[name]&&!(await uiConfirm(t("preset_overwrite",name))))return;
  const preset={folders:S.folders.map(f=>({id:f.id,path:f.path,color:f.color||0,pack:!!f.pack})),padmap:S.padmap,padChoke:S.padChoke,options:Object.fromEntries(PRESET_OPTS.map(k=>[k,S[k]]))};
  const r=await api("/api/presets",{action:"save",name,preset});if(r.error)return;
  PRESETS=r.presets;S.preset=name;$("msg").textContent=t("preset_saved",name);render();save()}
async function loadPreset(){
  const name=$("presetSel").value,p=PRESETS[name];if(!p)return;
  if(S.folders.length&&!(await uiConfirm(t("preset_load_confirm",name))))return;
  S.folders=p.folders.map(f=>({...f,count:0}));S.padmap=JSON.parse(JSON.stringify(p.padmap));S.padChoke={...(p.padChoke||{})};migrateChoke();
  if(p.options)for(const k of PRESET_OPTS)if(k in p.options)S[k]=p.options[k];
  active=S.folders.length?S.folders[0].id:null;S.preset=name;
  for(const f of S.folders)await scan(f);
  const missing=S.folders.filter(f=>f.count<0).length;
  $("msg").textContent=t("preset_loaded",name)+(missing?t("preset_missing",missing):"");render();save()}
async function deletePreset(){
  const name=$("presetSel").value;if(!PRESETS[name]||!(await uiConfirm(t("preset_delete_confirm",name))))return;
  const r=await api("/api/presets",{action:"delete",name});if(r.error)return;
  PRESETS=r.presets;if(S.preset===name)S.preset="";render();save()}
async function scan(f){
  try{const r=await api("/api/scan",{path:f.path,recursive:S.recursive||f.pack,pack:!!f.pack});
    f.count=typeof r.count==="number"?r.count:-1;f.keys=r.keys||{};f.groupCounts=r.groupCounts||{}}
  catch(e){f.count=-1;f.keys={};f.groupCounts={}}}
let lastScan=Date.now(),scanning=false;
async function rescanAll(manual){
  if(scanning)return;scanning=true;
  try{for(const f of S.folders)await scan(f);lastScan=Date.now();render();if(manual)$("msg").textContent=t("rescanned",S.folders.length)}
  finally{scanning=false}}
addEventListener("focus",()=>{if(Date.now()-lastScan>15000)rescanAll()});
document.addEventListener("visibilitychange",()=>{if(!document.hidden&&Date.now()-lastScan>15000)rescanAll()});
const KEY_ORDER=["C","C#","D","D#","E","F","F#","G","G#","A","A#","B"];
const keySort=(a,b)=>{const ba=a.replace("m",""),bb=b.replace("m","");return KEY_ORDER.indexOf(ba)-KEY_ORDER.indexOf(bb)||a.length-b.length};
function allKeys(){const s=new Set();for(const f of S.folders)for(const k in (f.keys||{}))s.add(k);return[...s].sort(keySort)}
function keyBadge(f){const ks=Object.entries(f.keys||{});if(!ks.length)return"";
  const total=ks.reduce((s,[,n])=>s+n,0);
  const top=[...ks].sort((a,b)=>b[1]-a[1]).slice(0,4).map(([k])=>k).sort(keySort).join(", ")+(ks.length>4?"…":"");
  return t("key_badge",total,f.count,top)}
function rm(id){S.folders=S.folders.filter(f=>f.id!==id);for(const p in S.padmap){const r=S.padmap[p].filter(e=>entryId(e)!==id);if(r.length)S.padmap[p]=r;else delete S.padmap[p]}if(active===id)active=null;render();save()}
function assign(n,add){const cur=S.padmap[n]||[];
  if(cur.some(e=>entryId(e)===active)){const r=cur.filter(e=>entryId(e)!==active);if(r.length)S.padmap[n]=r;else delete S.padmap[n]}
  else S.padmap[n]=add?[...cur,active]:[active]}
function padClick(n,ev){if(!active){$("msg").textContent=t("pick_first");return}
  assign(n,S.mix!==!!(ev&&ev.shiftKey));$("msg").textContent="";render();save()}
function fillBank(){if(!active)return;for(let i=1;i<=16;i++){const n=bank*16+i,cur=S.padmap[n]||[];
  if(!cur.some(e=>entryId(e)===active))S.padmap[n]=S.mix?[...cur,active]:[active]}render();save()}
async function togglePack(id){const f=S.folders.find(x=>x.id===id);f.pack=!f.pack;await scan(f);render();save()}
function setGroup(n,fid,group){
  S.padmap[n]=(S.padmap[n]||[]).map(e=>entryId(e)===fid?(group?{id:fid,group}:fid):e);
  render();save()}
function copyBank(){const src=[];for(let i=1;i<=16;i++)src.push(S.padmap[bank*16+i]);
  const ts=copyTarget==="all"?[0,1,2,3,4,5,6,7].filter(b=>b!==bank):[+copyTarget];
  const srcC=[];for(let i=1;i<=16;i++)srcC.push(S.padChoke[bank*16+i]);
  for(const b of ts)for(let i=1;i<=16;i++){const v=src[i-1],n=b*16+i;if(v)S.padmap[n]=[...v];else delete S.padmap[n];if(v&&srcC[i-1]!==undefined)S.padChoke[n]=srcC[i-1];else delete S.padChoke[n]}
  $("msg").textContent=t("copied",BANKS[bank],ts.map(b=>BANKS[b]).join(", "));render();save()}
function clearBank(){for(let i=1;i<=16;i++)delete S.padmap[bank*16+i];render();save()}
function swatchHtml(cur){return PAL.map(c=>`<button type="button" class="${c.ok?"":"est"}${cur===c.value?" sel":""}" title="${esc(colName(c))}" aria-label="${esc(colName(c))}" style="background:${css(c.value)}" onclick="setColor(${c.value})"></button>`).join("")}
function openPal(id){palFor=id;palType="folder";const f=S.folders.find(x=>x.id===id);
  $("sw").innerHTML=swatchHtml(f.color);
  $("palTitle").textContent=t("pal_title");$("btnNocolor").textContent=t("btn_nocolor");
  $("btnImport").style.display="";$("palHint").textContent=t("hint_pal");
  $("pal").style.display="flex"}
function openPalGroup(name){palFor=name;palType="group";const cur=GROUPCOLORS[name]||0;
  $("sw").innerHTML=swatchHtml(cur);
  $("palTitle").textContent=t("pal_title_group",name);$("btnNocolor").textContent=t("btn_usefolder");
  $("btnImport").style.display="none";$("palHint").textContent=t("hint_pal_group");
  $("pal").style.display="flex"}
async function setColor(v){
  if(palType==="group"){const r=await api("/api/group_color",{name:palFor,color:v});if(!r.error)GROUPCOLORS=r.groupColors}
  else{const f=S.folders.find(x=>x.id===palFor);if(f)f.color=v}
  $("pal").style.display="none";render();save()}
async function importColors(){const p=await pathFrom("xpm");if(!p)return;const r=await api("/api/import_colors",{path:p});
  if(r.error){await uiAlert(r.error);return}PAL=r.palette;await uiAlert(t("found",r.found));openPal(palFor)}
function applyTheme(){const th=["dark","light","mpc"].includes(S.theme)?S.theme:(matchMedia&&matchMedia("(prefers-color-scheme: light)").matches?"light":"dark");
  curTheme=th;document.documentElement.dataset.theme=th;renderHeader()}
const lumOf=v=>{const r=((v>>16)&127)*2,g=((v>>8)&127)*2,b=(v&127)*2;return(.299*r+.587*g+.114*b)/255};
let KW=[],kwT=null,kwSeq=0;
async function kwOpen(){
  const r=await api("/api/groups",{action:"get"});if(r.error)return;
  KW=Object.entries(r.groups).map(([n,k])=>({id:++kwSeq,orig:n,name:n,kw:k.join(", ")}));
  $("kwMsg").textContent="";
  const packs=S.folders.filter(f=>f.pack&&f.count>0);
  $("kwTest").innerHTML=packs.length?packs.map(f=>`<option value="${esc(f.id)}">${esc(f.path.split(/[\\/]/).pop()||f.path)}</option>`).join(""):`<option value="">${esc(t("kw_test_none"))}</option>`;
  $("kwTest").disabled=!packs.length;
  kwRender();$("kw").style.display="flex";kwCounts()}
function kwClose(){$("kw").style.display="none"}
const GRIP='<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><circle cx="9" cy="6" r="1.6"/><circle cx="15" cy="6" r="1.6"/><circle cx="9" cy="12" r="1.6"/><circle cx="15" cy="12" r="1.6"/><circle cx="9" cy="18" r="1.6"/><circle cx="15" cy="18" r="1.6"/></svg>';
const TRASH='<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/></svg>';
function kwRender(){
  $("kwRows").innerHTML=`<div class="kwr hd"><span></span><span>${esc(t("kw_col_name"))}</span><span>${esc(t("kw_col_words"))}</span><span style="text-align:right">${esc(t("kw_col_count"))}</span><span></span></div>`+
   KW.map((g,i)=>`<div class="kwr" data-id="${g.id}">
    <button type="button" class="grip" title="${esc(t("kw_drag"))}" aria-label="${esc(t("kw_drag"))}" onpointerdown="kwDrag(event,${g.id})" onkeydown="kwKey(event,${i})">${GRIP}</button>
    <input type="text" value="${esc(g.name)}" aria-label="${esc(t("kw_col_name"))}" placeholder="${esc(t("kw_name_ph"))}" oninput="kwEdit(${g.id},'name',this.value)">
    <input type="text" value="${esc(g.kw)}" aria-label="${esc(t("kw_col_words"))}" placeholder="${esc(t("kw_words_ph"))}" oninput="kwEdit(${g.id},'kw',this.value)">
    <span class="cnt" id="kc${g.id}"></span>
    <button type="button" class="del" title="${esc(t("kw_del"))}" aria-label="${esc(t("kw_del"))}" onclick="kwDel(${g.id})">${TRASH}</button></div>`).join("")}
function kwEdit(id,k,v){const g=KW.find(x=>x.id===id);g[k]=v;clearTimeout(kwT);kwT=setTimeout(kwCounts,500)}
function kwDrag(e,id){
  if(e.button!==undefined&&e.button!==0)return;e.preventDefault();
  const box=$("kwRows"),row=box.querySelector(`.kwr[data-id="${id}"]`);row.classList.add("dragging");
  let y=e.clientY,raf=0;
  const place=()=>{const others=[...box.querySelectorAll(".kwr:not(.hd):not(.dragging)")];
    const next=others.find(r=>{const b=r.getBoundingClientRect();return y<b.top+b.height/2});
    if(next)box.insertBefore(row,next);else box.appendChild(row)};
  const tick=()=>{const b=box.getBoundingClientRect();     // scroll the list while dragging near its edges
    if(y<b.top+30)box.scrollTop-=12;else if(y>b.bottom-30)box.scrollTop+=12;place();raf=requestAnimationFrame(tick)};
  const mv=ev=>{y=ev.clientY;place()};
  const up=()=>{removeEventListener("pointermove",mv);removeEventListener("pointerup",up);removeEventListener("pointercancel",up);
    cancelAnimationFrame(raf);row.classList.remove("dragging");
    const order=[...box.querySelectorAll(".kwr:not(.hd)")].map(r=>+r.dataset.id);
    KW.sort((a,b)=>order.indexOf(a.id)-order.indexOf(b.id));kwRender();kwCounts()};
  addEventListener("pointermove",mv);addEventListener("pointerup",up);addEventListener("pointercancel",up);raf=requestAnimationFrame(tick)}
function kwKey(e,i){if(!e.altKey&&!e.shiftKey)return;if(e.key==="ArrowUp"||e.key==="ArrowDown"){e.preventDefault();kwMove(i,e.key==="ArrowUp"?-1:1);
  const r=$("kwRows").querySelectorAll(".kwr:not(.hd) .grip")[Math.max(0,Math.min(KW.length-1,i+(e.key==="ArrowUp"?-1:1)))];if(r)r.focus()}}
function kwMove(i,d){const j=i+d;if(j<0||j>=KW.length)return;[KW[i],KW[j]]=[KW[j],KW[i]];kwRender();kwCounts()}
function kwDel(id){KW=KW.filter(g=>g.id!==id);kwRender();kwCounts()}
function kwAdd(){KW.push({id:++kwSeq,orig:"",name:"",kw:""});kwRender();kwCounts();
  const rows=$("kwRows");rows.scrollTop=1e9;const ins=rows.querySelectorAll(".kwr:last-child input");if(ins[0])ins[0].focus()}
const kwWords=g=>g.kw.split(",").map(x=>x.trim()).filter(Boolean);
async function kwCounts(){
  const f=S.folders.find(x=>x.id===$("kwTest").value);
  for(const g of KW){const e=$("kc"+g.id);if(e){e.textContent="";e.className="cnt"}}
  if(!f)return;
  const groups={};KW.forEach(g=>{if(g.name.trim()&&kwWords(g).length)groups[g.name.trim()]=kwWords(g)});
  const r=await api("/api/scan",{path:f.path,recursive:true,pack:true,groups});
  for(const g of KW){const n=(r.groupCounts||{})[g.name.trim()],e=$("kc"+g.id);if(e&&n!==undefined){e.textContent=n;e.className="cnt"+(n===0?" zero":"")}}}
$("kwTest").onchange=kwCounts;
async function kwSave(){
  const items=KW.filter(g=>g.name.trim()||g.kw.trim());
  const rows=[...$("kwRows").querySelectorAll(".kwr:not(.hd)")];
  rows.forEach(r=>r.querySelectorAll("input").forEach(i=>i.classList.remove("bad")));
  const names=items.map(g=>g.name.trim().toLowerCase());
  const bad=(g,why)=>{const r=$("kwRows").querySelector(`.kwr[data-id="${g.id}"]`);if(r)r.querySelectorAll("input")[why==="name"?0:1].classList.add("bad");return why};
  for(const g of items){
    if(!g.name.trim()||g.name.includes(":")||g.name.trim().startsWith("#")){bad(g,"name");$("kwMsg").textContent=t("err_bad_name");return}
    if(names.indexOf(g.name.trim().toLowerCase())!==names.lastIndexOf(g.name.trim().toLowerCase())){bad(g,"name");$("kwMsg").textContent=t("err_dup_name");return}
    if(!kwWords(g).length){bad(g,"kw");$("kwMsg").textContent=t("err_no_keywords");return}}
  if(!items.length){$("kwMsg").textContent=t("err_no_groups");return}
  $("kwMsg").textContent="";
  const renames={};items.forEach(g=>{if(g.orig&&g.orig!==g.name.trim())renames[g.orig]=g.name.trim()});
  const newNames=new Set(items.map(g=>g.name.trim()));
  // pad entries that point at a group that will no longer exist (after applying renames)
  const mapName=n=>renames[n]||n;
  let orphan=0;for(const p in S.padmap)for(const e of S.padmap[p]){const g=entryGroup(e);if(g&&!newNames.has(mapName(g)))orphan++}
  if(orphan&&!(await uiConfirm(t("kw_used_confirm",orphan))))return;
  const r=await api("/api/groups",{action:"save",groups:items.map(g=>({name:g.name.trim(),keywords:kwWords(g)})),renames});
  if(r.error){$("kwMsg").textContent=t(`err_${r.error}`);return}
  applyGroups(r,renames);kwClose();$("msg").textContent=t("kw_saved",GROUPNAMES.length);rescanAll()}
function applyGroups(r,renames){
  GROUPS=r.groups;GROUPNAMES=Object.keys(GROUPS);GROUPCOLORS=r.groupColors||{};
  for(const p in S.padmap)S.padmap[p]=S.padmap[p].map(e=>{const g=entryGroup(e);if(!g)return e;
    const n=(renames&&renames[g])||g;return GROUPS[n]?{id:entryId(e),group:n}:entryId(e)});
  render();save()}
async function kwReset(){
  if(!(await uiConfirm(t("kw_reset_confirm"))))return;
  const r=await api("/api/groups",{action:"reset"});if(r.error)return;
  applyGroups(r,{});KW=Object.entries(r.groups).map(([n,k])=>({id:++kwSeq,orig:n,name:n,kw:k.join(", ")}));kwRender();kwCounts();rescanAll()}
addEventListener("keydown",e=>{if(e.key!=="Escape"||$("dlg").style.display==="flex")return;if($("pal").style.display==="flex")$("pal").style.display="none";else if($("opt").style.display==="flex")closeOpts();else if($("kw").style.display==="flex")kwClose()});
async function editGroupsFile(){const r=await api("/api/edit_groups",{});if(r.error)await uiAlert(r.error)}
const padChokeOf=n=>+S.padChoke[n]||0;
// ---- drag a pad onto another one to move it; if the other one has data, the two swap
let dragPad=null;
function swapPads(a,b){
  if(a===b||!(S.padmap[a]||[]).length)return;
  for(const k of["padmap","padChoke","locks","lockSig","preview"]){
    const va=S[k][a],vb=S[k][b];
    if(vb===undefined)delete S[k][a];else S[k][a]=vb;
    if(va===undefined)delete S[k][b];else S[k][b]=va}
  for(const n of[a,b]){if(n in S.lockSig)S.lockSig[n]=padSig(n);if(S.preview[n])S.preview[n].sig=padSig(n)}
  if(audioPad===a||audioPad===b)stopAudio();
  const m=$("msg");m.className="";m.textContent=(S.padmap[a]||[]).length?t("pads_swapped",a,b):t("pad_moved",a,b);
  render();save()}
const padOf=e=>{const el=e.target.closest&&e.target.closest(".pad");return el?+el.dataset.n:null};
const tabOf=e=>{const b=e.target.closest&&e.target.closest("#tabs button");return b?[...$("tabs").children].indexOf(b):-1};
function clearDrop(){document.querySelectorAll(".dropt,.dragging").forEach(e=>e.classList.remove("dropt","dragging"))}
$("pads").addEventListener("dragstart",e=>{const n=padOf(e);if(n===null||!(S.padmap[n]||[]).length){e.preventDefault();return}
  dragPad=n;e.dataTransfer.effectAllowed="move";e.dataTransfer.setData("text/plain",String(n));e.target.closest(".pad").classList.add("dragging")});
$("pads").addEventListener("dragover",e=>{if(dragPad===null)return;const n=padOf(e);if(n===null)return;
  e.preventDefault();e.dataTransfer.dropEffect="move";document.querySelectorAll(".pad.dropt").forEach(x=>x.classList.remove("dropt"));
  if(n!==dragPad)e.target.closest(".pad").classList.add("dropt")});
$("pads").addEventListener("drop",e=>{if(dragPad===null)return;e.preventDefault();const n=padOf(e),a=dragPad;dragPad=null;clearDrop();if(n!==null)swapPads(a,n)});
// dropping a pad on a bank tab sends it to the same position in that bank
$("tabs").addEventListener("dragover",e=>{if(dragPad===null||tabOf(e)<0)return;e.preventDefault();clearDrop();e.target.closest("button").classList.add("dropt")});
$("tabs").addEventListener("drop",e=>{const i=tabOf(e);if(dragPad===null||i<0)return;e.preventDefault();const a=dragPad;dragPad=null;clearDrop();swapPads(a,i*16+((a-1)%16)+1)});
document.addEventListener("dragend",()=>{dragPad=null;clearDrop()});
function setPadChoke(n,v){v=+v||0;if(v)S.padChoke[n]=v;else delete S.padChoke[n];render();save()}
// older states and presets kept the choke on the folder: move it onto its pads (once)
function migrateChoke(){
  if(!S.padChoke||typeof S.padChoke!=="object")S.padChoke={};
  for(const n in S.padmap){
    if(n in S.padChoke){if(!S.padChoke[n])delete S.padChoke[n];continue}
    const e=(S.padmap[n]||[])[0],f=e&&S.folders.find(x=>x.id===entryId(e));
    if(f&&f.mute>0)S.padChoke[n]=f.mute}
  for(const f of S.folders)delete f.mute}
// ---- preview: listen, re-roll, lock
const padSig=n=>JSON.stringify(S.padmap[n]||[]);
function prunePreview(){
  for(const n in S.preview)if(S.preview[n].sig!==padSig(n))delete S.preview[n];
  for(const n in S.locks)if(S.lockSig[n]!==padSig(n)){delete S.locks[n];delete S.lockSig[n]}}
async function doPreview(only){
  const m=$("msg");m.className="";
  if(!Object.keys(S.padmap).length){m.textContent=t("pv_none");return}
  m.textContent=t("pv_working");stopAudio();
  const cur={};for(const n in S.preview)cur[n]=S.preview[n].path;
  const r=await api("/api/preview",{...S,preview:undefined,current:cur,only:only||[],key:S.previewKey});
  if(r.error){m.className="err";m.textContent=r.error;return}
  m.textContent=r.unmatched&&r.unmatched.length?t("pv_unmatched",r.unmatched.join(", ")):"";
  for(const n in r.picks){const pk=r.picks[n];if(only&&!only.includes(+n)&&S.preview[n])continue;S.preview[n]={...pk,sig:padSig(n)}}
  for(const n in S.preview)if(!r.picks[n])delete S.preview[n];
  S.previewKey=r.key;render();save()}
function rerollPad(n){if(S.locks[n]){delete S.locks[n];delete S.lockSig[n]}doPreview([n])}
function toggleLock(n){const pv=S.preview[n];if(!pv)return;
  if(S.locks[n]){delete S.locks[n];delete S.lockSig[n]}else{S.locks[n]=pv.path;S.lockSig[n]=padSig(n)}render();save()}
function lockAll(){for(const n in S.preview){S.locks[n]=S.preview[n].path;S.lockSig[n]=padSig(n)}render();save()}
function unlockAll(){S.locks={};S.lockSig={};render();save()}
async function playOrPick(n){if(!S.preview[n]){await doPreview([n]);if(!S.preview[n])return}playPad(n)}
async function lockPad(n){if(!S.preview[n]){await doPreview([n]);if(!S.preview[n])return}toggleLock(n)}
let audioEl=null,audioPad=null;
function stopAudio(){if(audioEl){audioEl.pause();audioEl=null}if(audioPad!==null){audioPad=null;document.querySelectorAll(".pad.playing").forEach(e=>e.classList.remove("playing"))}}
function playPad(n){const pv=S.preview[n];if(!pv)return;const same=audioPad===n;stopAudio();if(same)return;
  const a=new Audio(`/api/audio?t=${TOKEN}&p=${encodeURIComponent(pv.path)}`);
  a.preservesPitch=a.mozPreservesPitch=a.webkitPreservesPitch=false;a.playbackRate=Math.pow(2,(pv.shift||0)/12);
  audioEl=a;audioPad=n;const pad=document.querySelector(`.pad[data-n="${n}"]`);if(pad)pad.classList.add("playing");
  a.onended=()=>{if(audioEl===a)stopAudio()};a.onerror=()=>{if(audioEl===a){stopAudio();$("msg").textContent=t("pv_cant_play")}};
  a.play().catch(()=>{if(audioEl===a){stopAudio();$("msg").textContent=t("pv_cant_play")}})}
// ---- layouts
let LAYOUTS={builtin:{},user:{}};
const layName=(k,b)=>b?((LAYOUTS.builtin[k].names||{})[LANG]||(LAYOUTS.builtin[k].names||{}).en||k):k;
function layoutSelHtml(){const sel=$("layoutSel").value;
  return `<option value="">${esc(t("layout_none"))}</option>`+
   `<optgroup label="${esc(t("lay_builtin"))}">${Object.keys(LAYOUTS.builtin).map(k=>`<option value="b:${k}" ${sel==="b:"+k?"selected":""}>${esc(layName(k,true))}</option>`).join("")}</optgroup>`+
   (Object.keys(LAYOUTS.user).length?`<optgroup label="${esc(t("lay_user"))}">${Object.keys(LAYOUTS.user).sort((a,b)=>a.localeCompare(b)).map(k=>`<option value="u:${esc(k)}" ${sel==="u:"+k?"selected":""}>${esc(k)}</option>`).join("")}</optgroup>`:"")}
function layoutFor(v){if(!v)return null;const k=v.slice(2);return v[0]==="b"?{name:layName(k,true),...LAYOUTS.builtin[k]}:{name:k,...LAYOUTS.user[k]}}
async function applyLayout(){
  const lay=layoutFor($("layoutSel").value);if(!lay)return;
  let f=S.folders.find(x=>x.id===active);
  if(!f||!f.pack){const packs=S.folders.filter(x=>x.pack);
    if(!f&&packs.length===1)f=packs[0];
    else if(f&&!f.pack){if(!(await uiConfirm(t("lay_packify",f.path.split(/[\\/]/).pop()||f.path))))return;f.pack=true;await scan(f)}
    else if(!f){$("msg").textContent=t("lay_need_pack");return}}
  const base=bank*16,filled=[...Array(16).keys()].some(i=>(S.padmap[base+i+1]||[]).length);
  if(filled&&!(await uiConfirm(t("lay_replace",BANKS[bank],lay.name))))return;
  let n=0;const missing=new Set();
  for(let i=1;i<=16;i++){const pad=base+i;delete S.padmap[pad];delete S.padChoke[pad];
    const g=(lay.pads||{})[i];if(!g)continue;
    if(!GROUPS[g]){missing.add(g);continue}
    S.padmap[pad]=[{id:f.id,group:g}];n++;
    const c=(lay.choke||{})[i];if(c)S.padChoke[pad]=c}
  active=f.id;$("msg").textContent=t("lay_applied",lay.name,BANKS[bank],n)+(missing.size?t("lay_skipped",missing.size,[...missing].join(", ")):"");
  render();save()}
async function saveLayout(){
  const pads={},choke={};
  for(let i=1;i<=16;i++){const pad=bank*16+i,e=(S.padmap[pad]||[]).find(x=>entryGroup(x));if(!e)continue;
    pads[i]=entryGroup(e);const c=padChokeOf(pad);if(c)choke[i]=c}
  if(!Object.keys(pads).length){await uiAlert(t("lay_nothing"));return}
  const cur=$("layoutSel").value;
  const name=((await uiPrompt(t("lay_name"),cur[0]==="u"?cur.slice(2):""))||"").trim().slice(0,60);if(!name)return;
  if(LAYOUTS.user[name]&&!(await uiConfirm(t("lay_overwrite",name))))return;
  const r=await api("/api/layouts",{action:"save",name,pads,choke});if(r.error)return;
  LAYOUTS=r.layouts;$("layoutSel").innerHTML=layoutSelHtml();$("layoutSel").value="u:"+name;
  $("msg").textContent=t("lay_saved",name,Object.keys(pads).length);render()}
async function deleteLayout(){
  const v=$("layoutSel").value;if(!v||v[0]!=="u")return;const name=v.slice(2);
  if(!(await uiConfirm(t("lay_delete_confirm",name))))return;
  const r=await api("/api/layouts",{action:"delete",name});if(r.error)return;
  LAYOUTS=r.layouts;$("layoutSel").value="";render()}
function openOpts(){$("opt").style.display="flex"}
function closeOpts(){$("opt").style.display="none"}
function optSummary(){const o=[];if(S.matchLevel)o.push(t("opt_level"));if(+S.padVolume)o.push(t("opt_vol",(+S.padVolume).toString().replace("-","−")));if(S.warpBpm)o.push(t("opt_warp"));
  if(S.matchKey){o.push(t("opt_key",S.matchKey==="random"?t("key_random").toLowerCase():S.matchKey));if(S.transposeKey)o.push(t("opt_transpose"))}
  if(S.flatOutput)o.push(t("opt_flat"));if(S.hardlink)o.push(t("opt_link"));if(S.padNumbering)o.push(t("opt_padnum"));
  if(!S.recursive)o.push(t("opt_norec"));if(!S.clear)o.push(t("opt_keep"));return o.join(" · ")||t("opt_sum_none")}
const ICON_PLAY='<svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M7 4l13 8-13 8z"/></svg>';
const ICON_ROLL='<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M16 3h5v5M4 20L21 3M21 16v5h-5M15 15l6 6M4 4l5 5"/></svg>';
const ICON_LOCK=l=>`<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><rect x="5" y="11" width="14" height="10" rx="2"/><path d="${l?"M8 11V8a4 4 0 0 1 8 0v3":"M8 11V8a4 4 0 0 1 7.5-2"}"/></svg>`;
const ICON_X='<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg>';
const rgba=(v,a)=>{const r=v?((v>>16)&127)*2:120,g=v?((v>>8)&127)*2:126,b=v?(v&127)*2:138;return`rgba(${r},${g},${b},${a})`};
const base1=p=>p.split(/[\\/]/).pop()||p;
const chokeOpts=cur=>`<option value="0">${esc(t("choke_opt_none"))}</option>`+Array.from({length:32},(_,i)=>`<option value="${i+1}" ${cur===i+1?"selected":""}>${esc(t("choke_opt",i+1))}</option>`).join("");
function render(){
  prunePreview();
  if(!S.padChoke||typeof S.padChoke!=="object")S.padChoke={};
  for(const k in S.padChoke)if(!(S.padmap[k]||[]).length)delete S.padChoke[k];
  $("optSum").textContent=optSummary();
  $("layoutSel").innerHTML=layoutSelHtml();
  $("btnLayDel").disabled=!($("layoutSel").value||"").startsWith("u:");
  $("btnPreview").disabled=!Object.keys(S.padmap).length;
  const nl=Object.keys(S.locks).length,pvKeys=Object.keys(S.preview);
  $("btnLockAll").disabled=!pvKeys.length||pvKeys.every(n=>S.locks[n]);
  $("btnUnlockAll").disabled=!nl;
  if(!$("padVolume").options.length)$("padVolume").innerHTML=[0,-1,-2,-3,-4,-5,-6].map(v=>`<option value="${v}">${v===0?"0 dB":v.toString().replace("-","−")+" dB"}</option>`).join("");
  $("padVolume").value=String(+S.padVolume||0);
  $("btnClear").disabled=$("btnRescan").disabled=!S.folders.length;
  $("btnBuiltin").style.display=S.template?"":"none";
  $("groupsInfo").textContent=t("groups_count",GROUPNAMES.length);
  const pn=Object.keys(PRESETS).sort((a,b)=>a.localeCompare(b));
  $("presetSel").innerHTML=pn.length?`<option value="">${esc(t("preset_choose"))}</option>`+pn.map(n=>`<option value="${esc(n)}" ${n===S.preset?"selected":""}>${esc(n)}</option>`).join(""):`<option value="">${esc(t("preset_none"))}</option>`;
  $("btnPload").disabled=$("btnPdel").disabled=!pn.length;$("btnPsave").disabled=!S.folders.length;
  const total=S.folders.reduce((a,f)=>a+Math.max(0,f.count||0),0),act=S.folders.find(f=>f.id===active);
  $("folderSummary").textContent=t("folder_summary",S.folders.length,total.toLocaleString(LANG));
  $("folders").innerHTML=S.folders.map(f=>{const pd=folderPads(f.id),nm=base1(f.path),miss=f.count<0;
   return `<div class="fcard${f.id===active?" on":""}"><div class="fr">
    <button type="button" class="swb" style="background:${css(f.color)};box-shadow:0 0 12px ${rgba(f.color,.45)}" aria-label="${esc(t("chg_color"))}: ${esc(nm)}" title="${esc(t("chg_color"))}" onclick="openPal('${f.id}')"></button>
    <button type="button" class="fname" aria-pressed="${f.id===active}" title="${esc(f.path)}" onclick="active='${f.id}';render()"><b><span>${esc(nm)}</span>${f.pack?'<span class="tag">PACK</span>':""}</b><i class="${miss?"bad":""}">${esc(miss?t("not_found"):f.path)}</i></button>
    <button type="button" class="fx" aria-label="${esc(t("remove_folder",nm))}" title="${esc(t("remove_folder",nm))}" onclick="rm('${f.id}')">${ICON_X}</button></div>
    <div class="fr2"><span>${esc(t("n_samples",miss?0:(f.count||0))+" · "+t("pads_lbl")+": "+(pd.length?rangeText(pd):t("none")))}</span><button type="button" aria-pressed="${!!f.pack}" title="${esc(t("pack_toggle_title"))}" onclick="togglePack('${f.id}')">${esc(t("pack_toggle"))}</button></div>
    ${keyBadge(f)?`<div class="kbadge">${esc(keyBadge(f))}</div>`:""}</div>`}).join("")||`<p class="empty">${esc(t("no_folders"))}</p>`;
  $("btnFill").textContent=t("btn_fill",act?base1(act.path):t("fill_none"));$("btnFill").disabled=!act;
  $("tabs").innerHTML=[...BANKS].map((b,i)=>{let used=false;for(let n=i*16+1;n<=i*16+16;n++)if((S.padmap[n]||[]).length){used=true;break}
   return `<button type="button" role="tab" aria-selected="${i===bank}" aria-label="${esc(t("bank",b))}" onclick="bank=${i};render()">${b}${used?"<i></i>":""}</button>`}).join("");
  const groupOpts=(sel,f)=>`<option value="">${esc(t("kw_whole"))}</option>`+GROUPNAMES.map(g=>{const n=f&&f.groupCounts?f.groupCounts[g]:undefined;
    const lbl=n===undefined?g:`${g} (${n})${n===0?" ⚠":""}`;return `<option value="${esc(g)}" ${sel===g?"selected":""}>${esc(lbl)}</option>`}).join("");
  let h="",inBank=0;
  for(let r=3;r>=0;r--)for(let c=0;c<4;c++){const n=bank*16+r*4+c+1,entries=S.padmap[n]||[],
   pairs=entries.map(e=>({e,f:S.folders.find(x=>x.id===entryId(e))})).filter(x=>x.f),f=pairs[0]&&pairs[0].f;
   if(f)inBank++;
   const lk=!!S.locks[n],pv=f&&S.preview[n],cols=pairs.map(x=>entryColor(x.e,x.f)),eff=padChokeOf(n);
   let style="";
   if(f&&pairs.length===1)style=`background:linear-gradient(180deg,${rgba(cols[0],.27)} 0%,var(--pad) 78%);box-shadow:inset 0 1px 0 var(--shine),inset 0 0 0 ${lk?2:1}px ${lk?css(cols[0]):rgba(cols[0],.44)},0 12px 28px -12px ${css(cols[0])}`;
   else if(f){const st=[];cols.forEach((cc,j)=>st.push(`${rgba(cc,.33)} ${j*14}px`,`${rgba(cc,.33)} ${(j+1)*14}px`));
     style=`background:repeating-linear-gradient(135deg,${st.join(",")}),var(--pad);box-shadow:inset 0 1px 0 var(--shine),inset 0 0 0 ${lk?2:1}px ${lk?css(cols[0]):rgba(cols[0],.5)},0 12px 28px -14px ${css(cols[0])}`}
   const label=f?pairs.map(x=>base1(x.f.path)).join(" / "):t("pad_empty");
   const sub=pv?pv.name.replace(/\.[^.]+$/,"")+(pv.shift?` · ${pv.shift>0?"+":"−"}${Math.abs(pv.shift)}`:""):(pairs.length>1?t("pad_random"):"");
   const titleTxt=pairs.map(({e,f})=>base1(f.path)+(f.pack?` (${entryGroup(e)||t("kw_whole")})`:"")).join(" + ");
   const sels=pairs.filter(x=>x.f.pack).map(({e,f})=>`<select aria-label="${esc(t("pad_group_aria",n,base1(f.path)))}" onchange="setGroup(${n},'${f.id}',this.value)">${groupOpts(entryGroup(e),f)}</select>`).join("");
   const dots=pairs.filter(({e,f})=>f.pack&&entryGroup(e)).map(({e,f})=>{const g=entryGroup(e);
     return `<button type="button" class="gdot" style="background:${css(entryColor(e,f))}" onclick="openPalGroup('${jsq(g)}')" title="${esc(t("group_color_title",g))}" aria-label="${esc(t("group_color_title",g))}"></button>`}).join("");
   const chk=f?`<select class="pchoke${eff?" set":""}" aria-label="${esc(t("choke_title",n))}" title="${esc(t("choke_title",n))}" onchange="setPadChoke(${n},this.value)">${chokeOpts(eff)}</select>`:"";
   const acts=f?`<div class="pacts"><button type="button" class="pb" title="${esc(t("pv_play"))}" aria-label="${esc(t("pv_play"))} ${n}" onclick="playOrPick(${n})">${ICON_PLAY}</button><button type="button" class="pb" title="${esc(t("pv_reroll"))}" aria-label="${esc(t("pv_reroll"))} (${n})" onclick="rerollPad(${n})">${ICON_ROLL}</button><button type="button" class="pb" aria-pressed="${lk}" title="${esc(lk?t("pv_unlock"):t("pv_lock"))}" aria-label="${esc(lk?t("pv_unlock"):t("pv_lock"))} (${n})" onclick="lockPad(${n})">${ICON_LOCK(lk)}</button></div>`:"";
   h+=`<div class="pad${f?" on":""}${audioPad===n?" playing":""}" data-n="${n}"${f?' draggable="true"':""} title="${esc(titleTxt+(f?" — "+t("drag_hint"):""))}" style="${style}">
    <div class="ph1"><span class="pn">PAD ${String(n).padStart(2,"0")}</span>${dots}<span class="led" style="${f?`background:${css(cols[0])};box-shadow:0 0 8px ${css(cols[0])}`:""}"></span></div>
    <button type="button" class="padmain" aria-label="${esc(t("pad_aria",n,label))}" onclick="padClick(${n},event)"><b>${esc(label)}</b>${sub?`<i>${esc(sub)}</i>`:""}</button>${sels}${chk}${acts}</div>`}
  $("pads").innerHTML=h;
  $("lcd").textContent=[t("lcd_bank",BANKS[bank],inBank),S.previewKey?t("pv_key",S.previewKey):"",nl?t("pv_locked",nl):""].filter(Boolean).join(" · ");
  const ct=[...Array(8).keys()].filter(b=>b!==bank);if(copyTarget!=="all"&&+copyTarget===bank)copyTarget="all";
  $("copyTo").innerHTML=`<option value="all">${t("opt_all")}</option>`+ct.map(b=>`<option value="${b}">${t("bank",BANKS[b])}</option>`).join("");$("copyTo").value=copyTarget;
  $("tpl").textContent=S.template||t("tpl_builtin");$("tpl").title=S.template||"";$("out").textContent=S.output||t("not_chosen");$("out").title=S.output||"";
  for(const k of["kits","name","seed"])if(document.activeElement!==$(k))$(k).value=S[k];
  for(const k of["recursive","clear","hardlink","mix","padNumbering","flatOutput","warpBpm","transposeKey","matchLevel"])$(k).checked=S[k];
  for(const k of["mpcHost","mpcDrive","mpcDest"])if(document.activeElement!==$(k))$(k).value=S[k]||"";
  $("mpcAuto").checked=!!S.mpcAuto;
  $("transposeRow").style.display=S.matchKey?"flex":"none";
  const ks=allKeys(),hasKeys=ks.length>0;
  $("matchKeyOn").checked=!!S.matchKey;$("matchKeyOn").disabled=!hasKeys&&!S.matchKey;
  $("matchKeyRow").style.display=S.matchKey?"flex":"none";
  $("matchKeySel").innerHTML=`<option value="random">${esc(t("key_random"))}</option>`+ks.map(k=>`<option value="${k}" ${S.matchKey===k?"selected":""}>${k}</option>`).join("");
  if(S.matchKey)$("matchKeySel").value=ks.includes(S.matchKey)?S.matchKey:"random";
  $("matchKeyHint").textContent=hasKeys?t("hint_matchkey"):t("hint_matchkey_off");
  updGo();
  $("footFolders").textContent=t("foot_folders",S.folders.length);$("footPads").textContent=t("foot_pads",Object.keys(S.padmap).length)}
for(const k of["kits","name","seed"])$(k).oninput=e=>{S[k]=e.target.value;if(k==="kits")updGo();save()};
function stepKits(d){S.kits=Math.max(1,Math.min(999,(parseInt(S.kits,10)||1)+d));render();save()}
function updGo(){const n=parseInt(S.kits,10)||0;$("goLbl").textContent=busy?t("generating"):(n===1?t("btn_go1"):t("btn_goN",n))}
for(const k of["recursive","clear","hardlink","mix","padNumbering","flatOutput","warpBpm","transposeKey","matchLevel"])$(k).onchange=async e=>{S[k]=e.target.checked;if(k==="recursive"){for(const f of S.folders)await scan(f);render()}save()};
$("padVolume").onchange=e=>{S.padVolume=+e.target.value;render();save()};
$("matchKeyOn").onchange=e=>{S.matchKey=e.target.checked?"random":"";render();save()};
$("matchKeySel").onchange=e=>{S.matchKey=e.target.value;save()};
for(const k of["mpcHost","mpcDrive","mpcDest"])$(k).oninput=e=>{S[k]=e.target.value;save()};
$("mpcAuto").onchange=e=>{S.mpcAuto=e.target.checked;save()};
async function mpcTest(){
  const m=$("msg"),g=$("genStatus");m.className=g.className="";
  if(!S.mpcHost.trim()){m.className=g.className="err";m.textContent=g.textContent=t("need_mpc_host");return}
  $("mpcTest").disabled=true;m.textContent=g.textContent=t("mpc_testing");
  const r=await api("/api/mpc_test",{host:S.mpcHost,lang:LANG});$("mpcTest").disabled=false;
  if(r.error){m.className=g.className="err";m.textContent=g.textContent=r.error;return}
  $("mpcDrives").innerHTML=r.drives.map(d=>`<option value="${esc(d)}">`).join("");
  if(!r.drives.includes(S.mpcDrive)){S.mpcDrive=r.drives[0];$("mpcDrive").value=S.mpcDrive;save()}
  m.textContent=g.textContent=t("mpc_drives",r.drives.join(", "))}
async function mpcSend(){
  const m=$("msg"),g=$("genStatus");m.className=g.className="";
  const fail=s=>{m.className=g.className="err";m.textContent=g.textContent=s};
  if(!S.mpcHost.trim())return fail(t("need_mpc_host"));
  if(!S.mpcDrive.trim())return fail(t("need_mpc_drive"));
  busy=true;$("go").disabled=$("mpcSend").disabled=true;m.textContent=g.textContent=t("mpc_sending_msg");$("bar").style.width="0";$("log").style.display="block";
  const r=await api("/api/mpc_send",{...S,lang:LANG});
  if(r.error){busy=false;$("go").disabled=$("mpcSend").disabled=false;return fail(r.error==="busy"?t("busy"):r.error)}
  const iv=setInterval(async()=>{const j=await api("/api/job");$("log").textContent=j.log.join("\n");$("log").scrollTop=1e9;
    const p=j.progress;if(p)$("bar").style.width=(p[1]?p[0]*100/p[1]:0)+"%";
    if(!j.done){if(p)m.textContent=g.textContent=t("mpc_progress",Math.min(p[1],p[0]+1),p[1]);return}
    clearInterval(iv);busy=false;$("go").disabled=$("mpcSend").disabled=false;
    if(j.error)return fail(j.error);
    $("bar").style.width="100%";m.textContent=g.textContent=t("mpc_done")},400)}
const KITLINE=/^\[.+\] \d+ pads (assigned|asignados)/;
async function generate(){
  const m=$("msg"),g=$("genStatus");m.className=g.className="";
  const fail=s=>{m.className=g.className="err";m.textContent=g.textContent=s};
  if(!S.output)return fail(t("need_out"));
  if(!Object.keys(S.padmap).length)return fail(t("need_pads"));
  busy=true;updGo();$("go").disabled=true;m.textContent=g.textContent=t("generating");$("bar").style.width="0";$("log").style.display="block";rescanAll();
  if(S.mpcAuto&&!S.mpcHost.trim()){busy=false;$("go").disabled=false;updGo();return fail(t("need_mpc_host"))}
  if(S.mpcAuto&&!S.mpcDrive.trim()){busy=false;$("go").disabled=false;updGo();return fail(t("need_mpc_drive"))}
  const r=await api("/api/generate",S);
  if(r.error){busy=false;$("go").disabled=false;updGo();return fail(r.error==="busy"?t("busy"):r.error)}
  const n=Math.max(1,parseInt(S.kits,10)||1),out=S.output;
  const iv=setInterval(async()=>{const j=await api("/api/job");$("log").textContent=j.log.join("\n");$("log").scrollTop=1e9;
    const d=Math.min(n,j.log.filter(l=>KITLINE.test(l)).length);
    $("bar").style.width=(j.done&&!j.error?100:d*100/n)+"%";
    if(!j.done){const p=j.progress;m.textContent=g.textContent=(p&&p[1]?t("mpc_progress",Math.min(p[1],p[0]+1),p[1]):t("generating")+" "+t("gen_progress",d,n));return}
    clearInterval(iv);busy=false;$("go").disabled=false;updGo();
    if(j.error)return fail(j.error);
    m.textContent=g.textContent=t("done_n",n,out)+(S.mpcAuto?" · "+t("mpc_done"):"")},400)}
setInterval(()=>api("/api/ping"),5000);
addEventListener("pagehide",()=>navigator.sendBeacon("/api/bye?t="+TOKEN));
(async()=>{const r=await api("/api/state");PAL=r.palette;PRESETS=r.presets||{};GROUPS=r.keywordGroups||{};GROUPNAMES=Object.keys(GROUPS);GROUPCOLORS=r.groupColors||{};LAYOUTS=r.layouts||LAYOUTS;MAC=r.mac;if(r.state)Object.assign(S,r.state);for(const p in S.padmap)if(!Array.isArray(S.padmap[p]))S.padmap[p]=[S.padmap[p]];
  for(const f of S.folders)if(f.pack===undefined)f.pack=false;
  migrateChoke();
  LANG=S.lang&&I18N[S.lang]?S.lang:((navigator.language||"en").toLowerCase().startsWith("es")?"es":"en");S.lang=LANG;
  active=S.folders.length?S.folders[0].id:null;applyTheme();applyStatic();render();
  for(const f of S.folders)await scan(f);lastScan=Date.now();render()})();
</script></html>'''


def watchdog():
    """With --auto-quit: closes the server when the tab is closed (or after 3 min of inactivity)."""
    while True:
        time.sleep(1)
        if not JOB["done"]:
            continue
        now = time.time()
        closed = SEEN["bye"] and now - SEEN["bye"] > 6 and SEEN["last"] <= SEEN["bye"] + 0.5
        idle = now - SEEN["last"] > 180
        if closed or idle:
            print(srv("closing"))
            os._exit(0)


def start_server():
    """Starts the local HTTP server on the first free port and returns (server, url)."""
    for port in range(8765, 8785):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", port), H)
            return server, f"http://127.0.0.1:{server.server_address[1]}/"
        except OSError:
            continue
    sys.exit(srv("ports"))


def main():
    fresh_session()
    server, url = start_server()
    print(srv("up", url=url))
    threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    if AUTOQUIT:
        threading.Thread(target=watchdog, daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print(srv("bye"))


if __name__ == "__main__":
    main()
