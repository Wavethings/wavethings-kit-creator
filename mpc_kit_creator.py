#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Wavethings
"""
Wavethings Kit Creator - engine and command-line tool (mpc_kit_creator.py).
Generates classic-format MPC .xpm drum kits from folders of samples.

Quick start:
  python3 mpc_kit_creator.py -o out_folder -n 20 \\
      --pad 1=~/Samples/Kicks --pad 2=~/Samples/Snares --pad 3-4=~/Samples/Hats --mute 3-4=1

Or with a configuration file:
  python3 mpc_kit_creator.py -c config.json

Pads: 1-16 = Bank A, 17-32 = Bank B ... up to 128 (same numbering as the MPC).
A pad can take several folders (repeat --pad 1=...) and ranges are allowed (--pad 1-4=...).
The interface language follows your system locale; force it with --lang en|es.
"""
import functools
import argparse, filecmp, gzip, json, os, random, re, shutil, sys
from pathlib import Path
from xml.sax.saxutils import escape

__version__ = "1.19.0"

AUDIO_EXTS = {".wav", ".aif", ".aiff"}

# ---------------------------------------------------------------- musical key detection
# Looks for a root note in the file name: an uppercase letter A-G, with an optional
# accidental (# or b), octave number and minor marker (m / min), e.g. "Bass_C1.wav",
# "Synth_Dm.wav", "Lead - F#3.wav", "Chord_Bb2.wav", "Pad_G#m.wav". The note must stand as
# its own token (surrounded by the start/end of the name or a non letter/digit character)
# and use an UPPERCASE letter, which is how virtually every sample pack tags keys; this
# keeps ordinary words (e.g. "e_piano", "Bass") from being misread as note names. Known
# limitations: "Bmaj7" and combinations like "A#m3" (octave after the minor marker) are not
# recognized; a bare letter with no accidental/octave/minor marker ("Take_A.wav") is treated
# as a note, which is occasionally a false positive.
_KEY_BASE = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
_KEY_SHARPS = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
KEY_RE = re.compile(r"(?<![A-Za-z0-9])([A-G])(#|b)?(-?[0-8])?(m(?:in)?)?(?![A-Za-z0-9])")
KEY_INPUT_RE = re.compile(r"^\s*([A-G])(#|b)?(m(?:in)?)?\s*$", re.IGNORECASE)


def canonical_key(letter, accidental, minor):
    """('A', '#', True) -> 'A#m'. Normalizes flats to their sharp spelling so 'Db' and 'C#'
    group together."""
    semitone = (_KEY_BASE[letter] + (1 if accidental == "#" else -1 if accidental == "b" else 0)) % 12
    return _KEY_SHARPS[semitone] + ("m" if minor else "")


def parse_key(filename):
    """Returns the canonical key detected in a file name (e.g. "F#", "Dm"), or None."""
    m = KEY_RE.search(Path(filename).stem)
    return canonical_key(m.group(1), m.group(2), bool(m.group(4))) if m else None


def normalize_key_input(text):
    """Parses a key typed by hand (e.g. "Dbm", "f#", "Gmin"); returns the canonical form or None."""
    m = KEY_INPUT_RE.match(text or "")
    if not m:
        return None
    letter, accidental, minor = m.groups()
    return canonical_key(letter.upper(), accidental.lower() if accidental else None, bool(minor))


def index_by_key(files):
    """{key: [files with that detected key, ...]} for a list of sample paths."""
    idx = {}
    for f in files:
        k = parse_key(f.name)
        if k:
            idx.setdefault(k, []).append(f)
    return idx


def key_shift(sample_key, target_key):
    """Semitones (-6..+5, the shortest way) that move a sample whose NAME says `sample_key` to
    `target_key`. Only the root note counts, as written in the name: "Bm" -> "E" is +5 (B up to E),
    "D" -> "C" is -2, whatever the mode (major/minor) of either. The sample's own embedded
    key/pitch metadata, if any, is deliberately ignored."""
    d = (_KEY_SHARPS.index(target_key.rstrip("m")) - _KEY_SHARPS.index(sample_key.rstrip("m"))) % 12
    return d - 12 if d > 5 else d


def audio_info(path):
    """(frames, sample rate) of a .wav / .aif(f) file, read from its header (any WAV format,
    including 24-bit, float and WAVE_FORMAT_EXTENSIBLE); (None, None) when unknown."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(12)
            if len(head) < 12:
                return None, None
            kind = head[8:12]
            if head[:4] in (b"RIFF", b"RF64") and kind == b"WAVE":
                channels = bits = rate = 0
                while True:
                    ch = fh.read(8)
                    if len(ch) < 8:
                        return None, None
                    cid, size = ch[:4], int.from_bytes(ch[4:], "little")
                    if cid == b"fmt ":
                        fmt = fh.read(size + (size & 1))
                        channels = int.from_bytes(fmt[2:4], "little")
                        rate = int.from_bytes(fmt[4:8], "little")
                        bits = int.from_bytes(fmt[14:16], "little")
                    elif cid == b"data":
                        if not channels or not bits:
                            return None, None
                        if size in (0, 0xFFFFFFFF):          # streamed/RF64 header: use the file size
                            size = os.path.getsize(path) - fh.tell()
                        return size // (channels * ((bits + 7) // 8)), rate or None
                    else:
                        fh.seek(size + (size & 1), 1)
            if head[:4] == b"FORM" and kind in (b"AIFF", b"AIFC"):
                while True:
                    ch = fh.read(8)
                    if len(ch) < 8:
                        return None, None
                    cid, size = ch[:4], int.from_bytes(ch[4:], "big")
                    if cid == b"COMM":
                        comm = fh.read(size)
                        exp = int.from_bytes(comm[8:10], "big") & 0x7FFF      # 80-bit extended rate
                        mant = int.from_bytes(comm[10:18], "big")
                        rate = int(mant * 2 ** (exp - 16383 - 63)) if mant else None
                        return int.from_bytes(comm[2:6], "big"), rate
                    fh.seek(size + (size & 1), 1)
    except (OSError, OverflowError, ValueError):
        return None, None
    return None, None


def audio_frames(path):
    """Number of sample frames of a .wav / .aif(f) file, or None (see audio_info)."""
    return audio_info(path)[0]


BPM_RE = re.compile(r"(?<![\d.])(\d{2,3})(?:\.\d+)?\s*[-_ ]?bpm(?![a-z])|(?<![a-z])bpm\s*[-_ ]?(\d{2,3})(?![\d])", re.I)
BPM_MIN, BPM_MAX = 50, 220


FOLDER_TEMPO_MIN_FRAMES = 66150     # ~1.5 s: a tempo on a parent folder only counts for long samples


def parse_bpm(path, frames=None, levels=3):
    """Tempo written in a sample's name ("Loop_128bpm", "BPM 140 - Pad", "Drums 174 BPM"), looking
    at the file name first and then at the names of up to `levels` parent folders ("128 BPM/").
    A bare number is never taken for a tempo (names like "122-Kick" are common). A tempo that only
    the parent folder states ("Trance 140 BPM Pack/Kicks/") is used only when `frames` shows a
    long sample (a loop), never for a one-shot. Returns a float, or None."""
    p = Path(path)
    names = [p.stem]
    if frames and frames >= FOLDER_TEMPO_MIN_FRAMES:
        names += [q.name for q in list(p.parents)[:levels]]
    for name in names:
        m = BPM_RE.search(name)
        if m:
            v = float(m.group(1) or m.group(2))
            if BPM_MIN <= v <= BPM_MAX:
                return v
    return None


LOOP_RE = re.compile(r"loop", re.I)
BARE_TEMPO_RE = re.compile(r"(?<![A-Za-z0-9])([1-9]\d{1,2})(?![A-Za-z0-9])")


def looks_like_loop(path, levels=3):
    """True when the file name or one of its parent folders says "loop" ("Bass Loop", "Loops/")."""
    p = Path(path)
    return any(LOOP_RE.search(n) for n in [p.stem] + [q.name for q in list(p.parents)[:levels]])


def estimate_tempo(frames, rate):
    """Tempo (BPM) a loop most likely has, from its length alone: the loop is taken to be a whole
    number of 4/4 bars (1, 2, 4, 8 ...) and the tempo is the one of those that falls in 90-180 BPM.
    None when the length is unknown or isn't a plausible loop (under about 1.3 s)."""
    if not frames or not rate:
        return None
    seconds = frames / rate
    bars = 1
    while bars <= 64:
        bpm = 240.0 * bars / seconds
        if 90 <= bpm < 180:
            return round(bpm, 2)
        bars *= 2
    return None


def loop_tempo(path, frames=None, rate=None):
    """(tempo, source) for a loop: a tempo labelled in the name or folder ("128bpm") first; then a
    bare number in the file name ("DPT_A#_138_Bass_Loop") if it agrees with the loop's length
    (within 8 %, at the same or double/half speed) or the length is unknown; else the tempo estimated
    from the length. source is "name", "number", "length" or None (no tempo could be found)."""
    labelled = parse_bpm(path, frames)
    if labelled:
        return labelled, "name"
    guess = estimate_tempo(frames, rate)
    for tok in BARE_TEMPO_RE.findall(Path(path).stem):
        v = float(tok)
        if not 70 <= v <= 200:
            continue
        if guess is None:
            return v, "number"
        folded = v
        while folded < 90:
            folded *= 2
        while folded >= 180:
            folded /= 2
        if abs(folded - guess) / guess <= 0.08:
            return v, "number"
    return (guess, "length") if guess else (None, None)


# ---------------------------------------------------------------- pack / keyword mode
# Named groups of keywords for Pack mode, so the interface can offer a dropdown per pad
# instead of free text. Each group is matched against a sample's path relative to the pack
# folder (see matches_keywords), so it works whether a pack is organized into subfolders by
# instrument or just has descriptive file names. The actual groups live in a plain-text file
# the person edits themselves (see load_keyword_groups/DEFAULT_KEYWORD_GROUPS_TEXT); nothing
# here is hard-coded other than that starting content.
DEFAULT_KEYWORD_GROUPS_TEXT = """\
# Wavethings Kit Creator - keyword groups for Pack mode.
# One group per line: Group Name: keyword1, keyword2, -excluded, +required
# Edit this file in any plain-text editor and reload the page to see the change.
# Matching is case-insensitive and looks at BOTH the subfolder names and the file name of each
# sample inside the pack, so a group like "Kick" finds "Kicks/Deep 01.wav" and "Kick 01.wav".
#   -word  exclusion: a sample whose path contains it never goes in this group ("-loop" keeps
#          loops out of the one-shot groups).
#   +word  requirement: the path must contain it. "Loop Bass: +loop, bass, sub" = loops that
#          also say bass or sub.
# Short keywords (up to 3-4 letters, like sd, cp, hh) only match as whole words.
# Groups may overlap on purpose: "Melodic" is the broad one; Bass, Lead, Pluck, Chord, Stab,
# Pad, Arp, Keys and Acid are its subgroups. Likewise "Loop" is every loop, and the Loop ...
# groups split loops by type.
Kick: kick, kek, kik, bass drum, bassdrum, bass kick, bd, -loop, -fill
Snare: snare, snr, sd, rimshot, -loop, -fill
Clap: clap, cp, -loop, -fill
Closed Hihat: hat, hihat, closed, hhcl, clhat, clhihat, hh, tops, -open, -ohh, -hhop, -loop, -fill
Open Hihat: open, hhop, ohh, ophihat, ophat, -closed, -loop, -fill
Percusion: perc, tom, cymbal, crash, ride, shake, tamb, wood, bell, conga, congo, bongo, clave, cowbell, -loop, -fill, -fx
Melodic: key, acid, synth, pad, bass, sub, 808, guitar, lead, vibraphone, chord, pluck, arp, piano, organ, stab, reese, growl, donk, rhodes, strings, ep, -loop, -fx
Bass: bass, sub, 808, reese, growl, -loop, -fx, -drum, -kick
Lead: lead, -loop, -fx
Pluck: pluck, donk, -loop, -fx
Chord: chord, -loop, -fx
Stab: stab, -loop, -fx
Pad: pad, strings, -loop, -fx
Arp: arp, -loop, -fx
Keys: key, piano, organ, ep, rhodes, -loop, -fx
Acid: acid, -loop, -fx
FX: fx, riser, sweep, impact, faller, whitenoise, reverse, glitch, -loop
Fill: fill, -loop
Vocal: vocal, vox, voice, -loop
Loop: loop, groove
Loop Drums: +loop, drum, break, beat, hat, kick, snare, clap, ride, top, build, perc, shaker
Loop Bass: +loop, bass, sub, 808, reese
Loop Synth: +loop, synth, acid, arp, chord, lead, pad, pluck, stab, key, piano
Loop Vocal: +loop, vocal, vox, voice, adlib, phrase
Loop FX: +loop, fx, atmosphere, riser, sweep
"""

# The default groups of versions 1.7 - 1.9.1. A keyword_groups.txt that still equals this (the
# person never edited it) is upgraded to the current defaults by the interface.
LEGACY_DEFAULT_GROUPS_192 = {"Kick": ["kick", "kek", "kik", "bass drum", "bassdrum", "bass kick", "bd", "-loop", "-fill"], "Snare": ["snare", "snr", "sd", "rimshot", "-loop", "-fill"], "Clap": ["clap", "cp", "-loop", "-fill"], "Closed Hihat": ["hat", "hihat", "closed", "hhcl", "clhat", "clhihat", "hh", "tops", "-open", "-ohh", "-hhop", "-loop", "-fill"], "Open Hihat": ["open", "hhop", "ohh", "ophihat", "ophat", "-closed", "-loop", "-fill"], "Percusion": ["perc", "tom", "cymbal", "crash", "ride", "shake", "tamb", "wood", "bell", "conga", "congo", "bongo", "clave", "cowbell", "-loop", "-fill", "-fx"], "Melodic": ["key", "acid", "synth", "pad", "bass", "sub", "808", "guitar", "lead", "vibraphone", "chord", "pluck", "arp", "piano", "organ", "-loop", "-fx"], "FX": ["fx", "riser", "sweep", "impact", "faller", "whitenoise", "reverse", "glitch", "-loop"], "Fill": ["fill", "-loop"], "Vocal": ["vocal", "vox", "voice", "-loop"], "Loop": ["loop", "groove"]}   # the first 1.9.2 build (11 groups)

LEGACY_DEFAULT_GROUPS = {
    "Kick": ["kick", "kek", "kik", "bass drum", "bassdrum", "bass kick", "bd"],
    "Snare": ["snare", "snr", "snap", "stick", "sd"],
    "Clap": ["clap", "cp"],
    "Closed Hihat": ["hat", "closed", "ride", "hhcl", "clhat", "clhihat", "tops", "hh"],
    "Open Hihat": ["open", "hhop", "ohh", "ophihat", "ophat"],
    "Percusion": ["perc", "tom", "cymbal", "crash", "shake", "tamb", "wood", "bell"],
    "Melodic": ["key", "acid", "synth", "pad", "bass", "sub", "808", "guitar", "lead", "vibraphone"],
}


def load_keyword_groups(text):
    """Parses 'Group Name: keyword1, keyword2, ...' lines into an ordered {name: [keywords]}
    dict (insertion order = file order, which is how the dropdown lists them). Blank lines,
    lines starting with '#', and lines without a colon are ignored. A later line reusing the
    same name replaces the earlier one."""
    groups = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        name, _, rest = line.partition(":")
        name = name.strip()
        kws = [k.strip() for k in rest.split(",") if k.strip()]
        if name and kws:
            groups[name] = kws
    return groups

INSTR_RE = re.compile(r'(<Instrument number="(\d+)">)(.*?)(</Instrument>)', re.S)
LAYER_RE = re.compile(r'(<Layer number="(\d+)">.*?<SampleName>)(.*?)(</SampleName>)', re.S)
NAME_RE = re.compile(r"<ProgramName>.*?</ProgramName>", re.S)
PADS_BLOCK_RE = re.compile(r'(&quot;pads&quot;:\s*\{)(.*?)(\})', re.S)
PADVAL_RE = re.compile(r'(&quot;value(\d+)&quot;:\s*)(\d+)')

# ---------------------------------------------------------------- messages (en / es)
MSG = {
    "en": {
        "no_folder": "Folder not found: {folder}",
        "scan": "  {folder}: {n} samples",
        "empty": "  ! folder has no compatible samples (.wav/.aif/.aiff)",
        "kit": "[{name}] {n} pads assigned",
        "extras": "  Warp on (loops): {warp} · loops with no tempo found: {notempo} · transposed to the key: {tuned} · long samples with full length: {long}",
        "levels": "  Levels evened out: {n} pad(s) corrected, from {lo:+.1f} to {hi:+.1f} dB",
        "tuned_pads": "  Transposed to {key} (pad, semitones): {pads}",
        "h_nowarp": "do not turn Warp on for loops",
        "h_volume": "lower every assigned pad's volume by this many dB (0 to -24, e.g. -6)",
        "err_volume": "The pad volume must be between 0 and -24 dB",
        "h_transpose": "with --match-key: pitch samples in another key to the kit's key instead of skipping them",
        "link_failed": "  ! Can't link samples ({why}). Hard links only work when the samples and the "
                       "output folder are on the SAME drive/volume and it supports them (not exFAT/FAT or "
                       "network shares). Copying those files instead.",
        "link_summary": "Samples: {linked} linked, {copied} copied.",
        "done": "\nDone: {n} kit(s) in {out}",
        "mpc_sending": "Sending to the MPC: {drive} / {dest}",
        "mpc_kit_sent": "  {name}: {files} files sent ({mb:.1f} MB)",
        "mpc_kit_exists": "  {name}: already on the MPC, skipped",
        "mpc_kit_clash": "  {name}: skipped, {file} is already on the MPC with different content",
        "mpc_summary": "MPC: {sent} kit(s) sent, {skipped} skipped.",
        "mpc_err_nolib": "Sending needs the paramiko package (pip install paramiko).",
        "mpc_err_host": "Enter the MPC's IP address or name (see the MPC's network settings).",
        "mpc_err_unreachable": "Can't reach the MPC ({why}). Check that it is on the same wifi and that Developer Mode is on.",
        "mpc_err_auth": "The MPC refused the login. Check that Developer Mode is on (MPC 3.10.1 or later).",
        "mpc_err_nodrive": "No drive found on the MPC. Check the drive name, or that the card/drive is mounted.",
        "mpc_err_nokits": "There are no generated kits to send yet.",
        "mpc_err_other": "Network error: {why}",
        "no_pads": "No pads assigned",
        "err_no_pads": "Pad assignments are missing (--pad or config file)",
        "err_choke": "Mute groups go from 1 to 32",
        "err_range": "Pads out of range (1-{max}): {bad}",
        "err_tpl": "Template not found: {tpl}\nCurrent folder: {cwd}\n"
                   "Copy the .xpm there or use the full path (drag the file into the Terminal).",
        "desc": "Wavethings Kit Creator - generator of MPC .xpm drum kits",
        "h_config": "JSON configuration file",
        "h_template": ".xpm template (optional: the built-in one is used by default)",
        "h_output": "output folder",
        "h_kits": "number of kits to generate",
        "h_name": 'name pattern, e.g. "Trance {n:03d}"',
        "h_pad": "N=folder or N-M=folder (repeat to add several folders to a pad)",
        "h_mute": "mute group: N=G or N-M=G (G from 1 to 32), e.g. --mute 3-4=1",
        "h_norec": "do not search subfolders",
        "h_keep": "do not empty the unassigned pads of the template",
        "h_link": "hard-link samples instead of copying them",
        "h_seed": "seed for reproducible results",
        "h_lang": "interface language (default: system language)",
        "h_key": "filter by key: KEY for a fixed key (e.g. C#m), or no value for a random key "
                 "per kit; only affects folders where a key was detected in file names",
        "h_padnum": "prefix every output sample name with its pad number, so the kit folder "
                    "also works with samplers that import files in alphabetical order with no "
                    ".xpm support of their own (Maschine, Battery, several hardware samplers)",
        "err_key": "Unrecognized key: {key} (examples: C, F#, Dbm, Gmin)",
        "key_none": "  ! --match-key was used but no key was detected in any file name: ignored",
        "kit_key": "[{name}] {n} pads assigned · key {key}",
        "h_flat": "put all kits and all samples in the same folder instead of one folder per kit "
                  "(easier to browse on the MPC, whose file browser can show only kits)",
        "key_fallback": "  (no {key} sample for pad(s) {pads}: used another key)",
        "kw_unmatched": "  ! no sample matches the keyword group on pad(s) {pads}: left empty",
        "group_missing": "  ! pad {pad}: keyword group \"{group}\" is not in keyword_groups.txt: skipped",
    },
    "es": {
        "no_folder": "No existe la carpeta: {folder}",
        "scan": "  {folder}: {n} samples",
        "empty": "  ! carpeta sin samples compatibles (.wav/.aif/.aiff)",
        "kit": "[{name}] {n} pads asignados",
        "extras": "  Warp activado (loops): {warp} · loops sin tempo encontrado: {notempo} · transpuestos a la tonalidad: {tuned} · samples largos con su duración completa: {long}",
        "levels": "  Volúmenes igualados: {n} pad(s) corregidos, de {lo:+.1f} a {hi:+.1f} dB",
        "tuned_pads": "  Transpuestos a {key} (pad, semitonos): {pads}",
        "h_nowarp": "no activar Warp en los loops",
        "h_volume": "bajar el volumen de cada pad asignado estos dB (de 0 a -24, p. ej. -6)",
        "err_volume": "El volumen de los pads debe estar entre 0 y -24 dB",
        "h_transpose": "con --match-key: subir/bajar de tono los samples de otra tonalidad a la del kit en vez de descartarlos",
        "link_failed": "  ! No se pueden enlazar los samples ({why}). Los enlaces solo funcionan si los samples y "
                       "la carpeta de salida están en el MISMO disco/volumen y este los admite (no exFAT/FAT "
                       "ni carpetas de red). Se copian esos archivos.",
        "link_summary": "Samples: {linked} enlazados, {copied} copiados.",
        "done": "\nListo: {n} kit(s) en {out}",
        "mpc_sending": "Enviando a la MPC: {drive} / {dest}",
        "mpc_kit_sent": "  {name}: {files} archivos enviados ({mb:.1f} MB)",
        "mpc_kit_exists": "  {name}: ya está en la MPC, omitido",
        "mpc_kit_clash": "  {name}: omitido, {file} ya está en la MPC con otro contenido",
        "mpc_summary": "MPC: {sent} kit(s) enviados, {skipped} omitidos.",
        "mpc_err_nolib": "Para enviar hace falta el paquete paramiko (pip install paramiko).",
        "mpc_err_host": "Escribe la IP o el nombre de la MPC (está en los ajustes de red de la MPC).",
        "mpc_err_unreachable": "No se alcanza la MPC ({why}). Comprueba que está en el mismo wifi y con el Modo Desarrollador activado.",
        "mpc_err_auth": "La MPC rechazó el acceso. Comprueba que el Modo Desarrollador está activado (MPC 3.10.1 o superior).",
        "mpc_err_nodrive": "No se encontró el disco en la MPC. Revisa el nombre o que la tarjeta/disco esté montado.",
        "mpc_err_nokits": "Todavía no hay kits generados para enviar.",
        "mpc_err_other": "Error de red: {why}",
        "no_pads": "No hay pads asignados",
        "err_no_pads": "Faltan las asignaciones de pads (--pad o archivo de configuración)",
        "err_choke": "Los grupos de choque van de 1 a 32",
        "err_range": "Pads fuera de rango (1-{max}): {bad}",
        "err_tpl": "No encuentro la plantilla: {tpl}\nCarpeta actual: {cwd}\n"
                   "Copia el .xpm ahí o usa la ruta completa (arrastra el archivo a la Terminal).",
        "desc": "Wavethings Kit Creator - generador de kits .xpm para MPC",
        "h_config": "archivo JSON de configuración",
        "h_template": ".xpm de plantilla (opcional: por defecto se usa la integrada)",
        "h_output": "carpeta de salida",
        "h_kits": "número de kits a generar",
        "h_name": 'patrón del nombre, p. ej. "Trance {n:03d}"',
        "h_pad": "N=carpeta o N-M=carpeta (repite para añadir varias carpetas a un pad)",
        "h_mute": "grupo de choque: N=G o N-M=G (G de 1 a 32), p. ej. --mute 3-4=1",
        "h_norec": "no entrar en subcarpetas",
        "h_keep": "no vaciar los pads sin asignar de la plantilla",
        "h_link": "enlazar en vez de copiar los samples",
        "h_seed": "semilla para resultados reproducibles",
        "h_lang": "idioma de la interfaz (por defecto: el del sistema)",
        "h_key": "filtrar por tonalidad: TONALIDAD para una fija (p. ej. C#m), o sin valor para "
                 "una tonalidad al azar por kit; solo afecta a carpetas con tonalidad detectada "
                 "en los nombres de archivo",
        "h_padnum": "añade el número de pad delante de cada muestra de salida, para que la carpeta "
                    "del kit también funcione con samplers que importan archivos en orden "
                    "alfabético y no leen .xpm (Maschine, Battery, varios samplers hardware)",
        "err_key": "Tonalidad no reconocida: {key} (ejemplos: C, F#, Dbm, Gmin)",
        "key_none": "  ! se usó --match-key pero no se detectó tonalidad en ningún archivo: se ignora",
        "kit_key": "[{name}] {n} pads asignados · tonalidad {key}",
        "h_flat": "pone todos los kits y todos los samples en la misma carpeta en vez de una carpeta "
                  "por kit (más cómodo en la MPC, cuyo navegador puede mostrar solo kits)",
        "key_fallback": "  (sin muestra en {key} para el/los pad(s) {pads}: se usó otra tonalidad)",
        "kw_unmatched": "  ! ninguna muestra coincide con el grupo de palabras clave en el/los pad(s) {pads}: se deja vacío",
        "group_missing": "  ! pad {pad}: el grupo de palabras clave \"{group}\" no está en keyword_groups.txt: se omite",
    },
}


def detect_lang():
    v = (os.environ.get("KITCREATOR_LANG") or os.environ.get("LC_ALL")
         or os.environ.get("LC_MESSAGES") or os.environ.get("LANG") or "")
    return "es" if v.lower().startswith("es") else "en"


LANG = detect_lang()


def msg(_key, **kw):
    text = MSG.get(LANG, MSG["en"])[_key]
    return text.format(**kw) if kw else text


def set_pad_colors(text, colors, clear_others=True):
    """MPC pad colors are integers (R<<16)|(G<<8)|B with 7-bit channels (0-127).
    colors = {pad (1-128): int}. Unassigned pads -> 0 if clear_others."""
    def block(m):
        def val(vm):
            pad = int(vm.group(2)) + 1
            if pad in colors:
                return vm.group(1) + str(int(colors[pad]))
            return vm.group(1) + "0" if clear_others else vm.group(0)
        return m.group(1) + PADVAL_RE.sub(val, m.group(2)) + m.group(3)
    return PADS_BLOCK_RE.sub(block, text, count=1)


def read_pad_colors(text):
    """Distinct non-zero pad color values used in an .xpm."""
    m = PADS_BLOCK_RE.search(text)
    if not m:
        return []
    seen = []
    for vm in PADVAL_RE.finditer(m.group(2)):
        v = int(vm.group(3))
        if v and v not in seen:
            seen.append(v)
    return seen


def mpc3_color_to_classic(v):
    """The MPC 3.x software stores a pad color with 8-bit channels, (R<<16)|(G<<8)|B (red is
    0xFF0000); the classic .xpm format this tool writes uses 7-bit channels (red is 0x7F0000).
    Halving each channel converts one to the other."""
    return ((v >> 17 & 0x7F) << 16) | ((v >> 9 & 0x7F) << 8) | (v >> 1 & 0x7F)


_MPC3_PADS_RE = re.compile(r'"pads"\s*:\s*\{(.*?)\}', re.S)
_MPC3_VALUE_RE = re.compile(r'"value\d+"\s*:\s*(\d+)')


def read_color_file(path):
    """Distinct non-zero pad colors (as classic 7-bit values) found in an .xpm of either kind:
    the classic XML format, or the newer one the MPC 3.x software saves (a gzip-compressed JSON
    document whose pad colors have 8-bit channels)."""
    raw = Path(path).read_bytes()
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    text = raw.decode("utf-8", errors="replace")
    m = _MPC3_PADS_RE.search(text) if '"programPads"' in text else None
    if not m:
        return read_pad_colors(text)
    seen = []
    for vm in _MPC3_VALUE_RE.finditer(m.group(1)):
        v = int(vm.group(1))
        if v:
            v = mpc3_color_to_classic(v)
            if v and v not in seen:
                seen.append(v)
    return seen


def parse_pad_spec(spec):
    """'3' -> [3]; '1-4' -> [1,2,3,4]"""
    spec = spec.strip()
    if "-" in spec:
        a, b = spec.split("-", 1)
        return list(range(int(a), int(b) + 1))
    return [int(spec)]


def scan_folder(folder, recursive=True):
    it = folder.rglob("*") if recursive else folder.glob("*")
    return sorted(
        p for p in it
        if p.is_file() and p.suffix.lower() in AUDIO_EXTS and not p.name.startswith(".")
    )


class _Tokens(list):
    """A token list that also keeps its set, so a one-word keyword is looked up in O(1)."""
    def __init__(self, items):
        super().__init__(items)
        self.set = frozenset(items)


@functools.lru_cache(maxsize=4096)
def _keyword_tokens(keyword):
    return tuple(_word_tokens(keyword))


def _word_tokens(text):
    """Lowercase word tokens of a path, splitting on separators, camelCase and letter/digit
    boundaries: "Drums/HiHat_Closed01.wav" -> ["drums", "hi", "hat", "closed", "01", "wav"]."""
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", text)
    return [t.lower() for t in re.findall(r"[A-Za-z]+|\d+", text)]


# A keyword is matched as a substring only if it is at least this long; shorter ones must be a
# whole word (optionally plural). Folder names are a strong signal, so they can be matched more
# loosely ("Kicks/") than file names, where a short keyword hides inside unrelated words
# ("kick" inside "Kickstart", "snr" inside "Snrk"...).
_DIR_MIN, _NAME_MIN = 4, 5
KEYED_SHARE = 0.5      # a pad is "melodic" (key filter applies) if this share of its samples has a key


def _split_keywords(keywords):
    """(positive, negative, required) keyword lists. "-loop" is an exclusion; "+loop" is a
    requirement: the sample's path must contain it (combined with the plain keywords, which then
    pick the type: "+loop, bass, sub" = loops that also say bass or sub). A group made only of
    "+" keywords uses them as its plain keywords too."""
    ks = [k.strip() for k in keywords if k.strip()]
    pos = [k.lower() for k in ks if k[0] not in "+-"]
    neg = [k[1:].strip().lower() for k in ks if k[0] == "-" and k[1:].strip()]
    req = [k[1:].strip().lower() for k in ks if k[0] == "+" and k[1:].strip()]
    return pos, neg, req


def _keyword_hit(keyword, text, tokens, min_substring):
    """One keyword (already lowercase) against a piece of a path. Matches anywhere in the text if
    long enough (min_substring), otherwise only as a whole word with an optional plural "s";
    multi-word keywords ("bass drum") match consecutive words across any separator."""
    if not keyword:
        return False
    if len(keyword.replace(" ", "")) >= min_substring and keyword in text:
        return True
    kt = _keyword_tokens(keyword)
    n = len(kt)
    if not n:
        return False
    if n == 1 and isinstance(tokens, _Tokens):
        return kt[0] in tokens.set or kt[0] + "s" in tokens.set
    for i in range(len(tokens) - n + 1):
        if all(tokens[i + j] == kt[j] or tokens[i + j] == kt[j] + "s" for j in range(n)):
            return True
    return False


def _specs(context):
    return [_split_keywords(g) for g in context]


def _subgroups(specs):
    """subs[g] = indexes of groups related to g by being broader or more specific than it, so
    they never disqualify each other (Melodic and Chord). A group is more specific when all of its
    keywords are also keywords of the other ("Chord" inside "Melodic"), or the one thing it
    requires is a keyword of the other ("Loop Bass" requires "loop", which is what "Loop" is)."""
    subs = []
    for i, (pos, _, req) in enumerate(specs):
        mine = set(pos) | set(req)
        subs.append({j for j, (p2, _, r2) in enumerate(specs)
                     if j != i and (p2 or r2)
                     and (set(p2) | set(r2) <= mine or (r2 and set(r2) <= set(pos)))})
    return [subs[i] | {j for j in range(len(specs)) if i in subs[j]} for i in range(len(specs))]


def _profile(rel_raw, specs):
    """For one sample path (relative to its pack): per keyword group a tuple
    (folder_hit, name_hit, excluded). Folder names and the file name are judged separately
    because a pack's folders usually say what a sample is ("Kicks/Kick 01.wav") while the file
    name alone may say something else ("Snare Roll" inside "Fills/")."""
    p = Path(rel_raw)
    dirs_raw, name_raw = "/".join(p.parts[:-1]), p.stem
    full_raw = (dirs_raw + "/" + name_raw) if dirs_raw else name_raw
    dirs, name, full = dirs_raw.lower(), name_raw.lower(), full_raw.lower()
    d_tok, n_tok, f_tok = (_Tokens(_word_tokens(x)) for x in (dirs_raw, name_raw, full_raw))
    out = []
    for pos, neg, req in specs:
        excluded = (any(_keyword_hit(k, full, f_tok, _DIR_MIN) for k in neg)
                    or not all(_keyword_hit(k, full, f_tok, _DIR_MIN) for k in req))
        hits = pos or req
        dir_hit = any(_keyword_hit(k, dirs, d_tok, _DIR_MIN) for k in hits) if dirs else False
        name_hit = any(_keyword_hit(k, name, n_tok, _NAME_MIN) for k in hits)
        out.append((dir_hit, name_hit, excluded))
    return out


def _decide(profile, g, subs=None):
    """Does the sample belong to group g? A file name that names the group wins, unless the
    folder AND the name of the sample point at another group instead; a folder-only hit counts
    unless another group's name matches the file ("Fills/Snare Roll" is a fill, not a snare...
    but "Kicks/Kick 01" is a kick even if its name says "Low")."""
    dir_ok, name_hit, rejected = profile[g]
    if rejected:
        return False
    skip = subs[g] if subs else ()
    others = [p for i, p in enumerate(profile) if i != g and i not in skip and not p[2]]
    if name_hit:
        return dir_ok or not any(p[0] and p[1] for p in others)
    if dir_ok:
        return not any(p[1] for p in others)
    return False


def _rel(folder, file):
    try:
        return file.relative_to(folder).as_posix()
    except ValueError:
        return file.name


def _context_for(keywords, context):
    kw = tuple(keywords)
    ctx = tuple(tuple(c) for c in context) if context else ()
    if kw not in ctx:
        ctx = ctx + (kw,)
    return kw, ctx


def _matching_files(folder, files, keywords, context=None, match_cache=None):
    """The files of `folder` that belong to the keyword group `keywords`, judged against all
    the groups in `context` (so a sample claimed by a more fitting group is left to it)."""
    kw, ctx = _context_for(keywords, context)
    key = (folder, kw, ctx)
    if match_cache is not None and key in match_cache:
        return match_cache[key]
    specs, g = _specs(ctx), ctx.index(kw)
    subs = _subgroups(specs)
    pkey = ("profiles", folder, ctx, len(files))      # every group of a pack shares one pass over its files
    profiles = match_cache.get(pkey) if match_cache is not None else None
    if profiles is None:
        profiles = [_profile(_rel(folder, f), specs) for f in files]
        if match_cache is not None:
            match_cache[pkey] = profiles
    res = [f for f, prof in zip(files, profiles) if _decide(prof, g, subs)]
    if match_cache is not None:
        match_cache[key] = res
    return res


def matches_keywords(folder, file, keywords, context=None):
    """True if `file` belongs to the keyword group `keywords` of pack `folder` (see _decide)."""
    kw, ctx = _context_for(keywords, context)
    specs = _specs(ctx)
    return _decide(_profile(_rel(folder, file), specs), ctx.index(kw), _subgroups(specs))


def group_match_counts(folder, files, groups):
    """{group name: number of samples of `files` it matches}, for the interface's dropdown."""
    names = list(groups)
    ctx = [tuple(groups[n]) for n in names]
    specs = _specs(ctx)
    subs = _subgroups(specs)
    counts = dict.fromkeys(names, 0)
    for f in files:
        prof = _profile(_rel(folder, f), specs)
        for i, n in enumerate(names):
            if _decide(prof, i, subs):
                counts[n] += 1
    return counts


def _pad_sources(entries):
    """Normalizes one pad's source list: plain Path entries (ordinary folders) and
    (Path, keywords[, context]) tuples (pack folders filtered by keyword group; context = all
    groups, so overlapping groups can be told apart) can be mixed freely.
    Returns (ordered unique folder list, {folder: keywords_or_None}, {folder: context_or_None})."""
    srcs, kw_for, ctx_for = [], {}, {}
    for e in entries:
        if isinstance(e, tuple):
            path, kw = e[0], e[1]
            ctx = e[2] if len(e) > 2 else None
        else:
            path, kw, ctx = e, None, None
        if path not in kw_for:
            srcs.append(path)
            kw_for[path], ctx_for[path] = kw, ctx
        elif kw and not kw_for[path]:
            kw_for[path], ctx_for[path] = kw, ctx
    return srcs, kw_for, ctx_for


def _is_loop_pad(entries):
    """True when a pad is assigned a keyword group that asks for loops (a positive "loop" or
    "+loop" keyword, e.g. the default Loop, Loop Drums, Loop Bass groups)."""
    for e in entries:
        if isinstance(e, tuple) and len(e) > 1 and e[1]:
            if any(k.strip().lstrip("+").lower() in ("loop", "loops") for k in e[1]):
                return True
    return False


def pick_samples(pads, cache, rng, target_key=None, folder_keys=None, tonal_folders=None,
                 fallback=None, unmatched=None, match_cache=None, transpose=False, tonal_pads=None,
                 fixed=None, exclude=None):
    """Pick one sample per pad. With several folders on a pad, a folder is chosen first
    (equal probability for each, regardless of how many samples it has) and then a sample.
    Avoids repeating a sample within the kit while free ones remain.

    Each entry in pads[pad] is either a folder Path (ordinary folder, no filter) or a
    (Path, keywords[, context]) tuple restricting that pad to the samples of that one folder that
    belong to the keyword group (see _matching_files) — this is how pack/keyword mode narrows one
    big folder down to a single pad's role (e.g. "kick").

    A keyword group that matches nothing leaves the pad EMPTY (its number is appended to
    `unmatched` if that's a list) rather than filling it with an unrelated sample: a pad set
    to "Snare" must never end up with a chord.

    target_key/folder_keys/tonal_folders (all optional) add the key filter. For an ordinary
    folder it keeps only samples in target_key, if the folder has any sample with a detected
    key (tonal_folders). For a keyword-filtered pack it applies per pad instead: only if most of
    the samples matching that pad's keywords carry a detected key (a melodic pad, see KEYED_SHARE)
    are they limited to target_key, so the drum pads of a pack are never emptied or narrowed by
    it. If a pad can't be satisfied in target_key, another key is used (and its number is
    appended to `fallback`) rather than leaving it empty.

    transpose=True (the caller will tune each sample to target_key, see key_shift) widens that
    key-filtered pool from "samples in target_key" to "every sample with a detected key" (chosen
    at random from all of them, so the kit isn't limited to one key and gets variety). `tonal_pads`, if a set, receives the pads where
    the key filter applied: only those are meant to be transposed (a drum one-shot called
    "Kick A" must never be pitched).

    fixed: {pad: file} pins a pad to one given sample (a "locked" pad); it is honored only if
    that file still belongs to one of the pad's folders, otherwise the pad is picked normally.
    exclude: files to treat as already used in the kit (so a re-rolled pad doesn't repeat them)."""
    key_filtering = bool(target_key and tonal_folders)
    if match_cache is None:
        match_cache = {}
    fixed = fixed or {}
    used, chosen = set(exclude or ()) | set(fixed.values()), {}
    for pad in sorted(pads):
        srcs, kw_for, ctx_for = _pad_sources(pads[pad])
        srcs = [x for x in srcs if cache[x]]
        if not srcs:
            continue

        pools, relaxed = {}, False
        for x in srcs:
            kw = kw_for.get(x)
            if kw:
                pool = _matching_files(x, cache[x], kw, ctx_for.get(x), match_cache)
                if key_filtering and x in tonal_folders and pool:
                    keyed = [f for f in pool if parse_key(f.name)]
                    if len(keyed) / len(pool) >= KEYED_SHARE:      # a melodic pad: apply the key
                        in_key = [f for f in keyed if parse_key(f.name) == target_key]
                        if tonal_pads is not None:
                            tonal_pads.add(pad)
                        if transpose:
                            pool = keyed
                        elif in_key:
                            pool = in_key
                        else:
                            relaxed = True                          # another key beats an empty pad
            elif key_filtering and x in tonal_folders:
                keyed_all = [f for fs in folder_keys[x].values() for f in fs]
                melodic = len(keyed_all) / len(cache[x]) >= KEYED_SHARE     # not just a stray "Kick A"
                if transpose and melodic:
                    pool = keyed_all
                    if tonal_pads is not None:
                        tonal_pads.add(pad)
                else:
                    pool = folder_keys[x].get(target_key, [])
            else:
                pool = cache[x]
            pools[x] = pool

        if not any(pools.values()):
            if any(kw_for.get(x) for x in srcs):
                if unmatched is not None:
                    unmatched.append(pad)
                continue                                        # explicit keywords found nothing
            if fallback is not None:                            # key filter only: use any key
                fallback.append(pad)
            pools = {x: cache[x] for x in srcs}
        elif relaxed and fallback is not None:
            fallback.append(pad)

        pin = fixed.get(pad)
        if pin is not None and any(pin in cache[x] for x in srcs):
            used.add(pin)
            chosen[pad] = pin
            continue
        free = {x: [f for f in pools[x] if f not in used] for x in srcs}
        avail = [x for x in srcs if free[x]]
        if avail:
            src = rng.choice(avail)
            f = None
            if f is None:
                f = rng.choice(free[src])
        else:                       # everything used: allow repeats
            src = rng.choice(srcs)
            f = rng.choice(pools[src] or cache[src])
        used.add(f)
        chosen[pad] = f
    return chosen


def unique_stems(chosen, pad_prefix=False):
    """Unique sample name (without extension) within the kit. With pad_prefix, every name
    starts with its pad number zero-padded to 3 digits (e.g. "001_Kick"), so that sorting the
    kit folder by file name also sorts it by pad. That's what lets a sampler with no .xpm
    support of its own (Maschine, Battery, many hardware samplers) import the kit anyway: select
    a bank's 16 files in Finder/Explorer (they're already in the right order) and drop them
    together onto the sampler's first pad, which typically auto-assigns one file per pad in the
    order they were selected. chosen is iterated in pad order (guaranteed by pick_samples)."""
    file_to_stem, taken = {}, set()
    for pad, f in chosen.items():
        if f in file_to_stem:
            continue
        base = f"{pad:03d}_{f.stem}" if pad_prefix else f.stem
        cand, i = base, 2
        while cand.lower() in taken:
            cand = f"{base}_{i}"
            i += 1
        taken.add(cand.lower())
        file_to_stem[f] = cand
    return file_to_stem


MUTE_RE = re.compile(r"<MuteGroup>\d*</MuteGroup>")


LAYER1_RE = re.compile(r'(<Layer number="1">)(.*?)(</Layer>)', re.S)
LONG_SAMPLE = 300000        # the templates' default end marker (SliceEnd), in frames


def _set_tag(text, tag, value, count=1):
    return re.sub(rf"(<{tag}>)[^<]*(</{tag}>)", lambda m: f"{m.group(1)}{value}{m.group(2)}", text, count=count)


def read_mono_floats(path, seconds=4.0, max_samples=60000):
    """First `seconds` of a .wav / .aif(f) as a list of floats (-1..1, first channel only) at a
    reduced rate, plus that rate: (samples, rate) or (None, None) when the format isn't PCM/float
    or can't be read. Pure Python on purpose (no numpy): good enough to compare loudness."""
    import struct
    try:
        with open(path, "rb") as fh:
            head = fh.read(12)
            kind = head[8:12]
            chans = bits = rate = fmt_tag = 0
            big = False
            audio = None
            if head[:4] in (b"RIFF", b"RF64") and kind == b"WAVE":
                while True:
                    ch = fh.read(8)
                    if len(ch) < 8:
                        return None, None
                    cid, size = ch[:4], int.from_bytes(ch[4:], "little")
                    if cid == b"fmt ":
                        f = fh.read(size + (size & 1))
                        fmt_tag = int.from_bytes(f[0:2], "little")
                        chans = int.from_bytes(f[2:4], "little")
                        rate = int.from_bytes(f[4:8], "little")
                        bits = int.from_bytes(f[14:16], "little")
                        if fmt_tag == 0xFFFE and len(f) >= 26:       # extensible: real tag in the GUID
                            fmt_tag = int.from_bytes(f[24:26], "little")
                    elif cid == b"data":
                        if not (chans and bits and rate):
                            return None, None
                        if size in (0, 0xFFFFFFFF):
                            size = os.path.getsize(path) - fh.tell()
                        want = int(seconds * rate) * chans * (bits // 8)
                        audio = fh.read(min(size, want))
                        break
                    else:
                        fh.seek(size + (size & 1), 1)
            elif head[:4] == b"FORM" and kind in (b"AIFF", b"AIFC"):
                big, fmt_tag = True, 1
                while True:
                    ch = fh.read(8)
                    if len(ch) < 8:
                        return None, None
                    cid, size = ch[:4], int.from_bytes(ch[4:], "big")
                    if cid == b"COMM":
                        c = fh.read(size + (size & 1))
                        chans = int.from_bytes(c[0:2], "big")
                        bits = int.from_bytes(c[6:8], "big")
                        exp = int.from_bytes(c[8:10], "big") & 0x7FFF
                        rate = int(int.from_bytes(c[10:18], "big") * 2 ** (exp - 16383 - 63))
                        if kind == b"AIFC" and c[18:22] not in (b"NONE", b"twos"):
                            return None, None                  # compressed AIFF-C
                    elif cid == b"SSND":
                        if not (chans and bits and rate):
                            return None, None
                        fh.read(8)
                        want = int(seconds * rate) * chans * ((bits + 7) // 8)
                        audio = fh.read(min(size - 8, want))
                        break
                    else:
                        fh.seek(size + (size & 1), 1)
            else:
                return None, None
        width = (bits + 7) // 8
        frame = chans * width
        n = len(audio) // frame
        if not n:
            return None, None
        stride = max(1, n // max_samples)
        out = []
        if fmt_tag == 3 and bits in (32, 64):
            code = ("<" if not big else ">") + ("f" if bits == 32 else "d")
            sz = bits // 8
            for i in range(0, n, stride):
                out.append(struct.unpack_from(code, audio, i * frame)[0])
        elif fmt_tag == 1 and bits in (8, 16, 24, 32):
            order = "big" if big else "little"
            scale = float(1 << (bits - 1))
            for i in range(0, n, stride):
                chunk = audio[i * frame:i * frame + width]
                if bits == 8:
                    out.append((chunk[0] - 128) / 128.0 if not big else int.from_bytes(chunk, "big", signed=True) / 128.0)
                else:
                    out.append(int.from_bytes(chunk, order, signed=True) / scale)
        else:
            return None, None
        return out, rate / stride
    except (OSError, ValueError, struct.error, OverflowError):
        return None, None


LEVEL_WINDOW = 0.1         # seconds: loudness is that of the loudest 100 ms
_level_cache = {}


def loudness_db(path):
    """Loudness of a sample in dB (RMS of its loudest 100 ms, 0 dB = full scale), or None when
    the file can't be read. A hit is judged by how it sounds at its loudest, not by its tail."""
    key = str(path)
    if key in _level_cache:
        return _level_cache[key]
    xs, rate = read_mono_floats(path)
    db = None
    if xs:
        win = max(1, int(LEVEL_WINDOW * rate))
        best = 0.0
        for i in range(0, max(1, len(xs) - win + 1), max(1, win // 2)):
            block = xs[i:i + win]
            e = sum(v * v for v in block) / len(block)
            if e > best:
                best = e
        if best > 0:
            import math
            db = 10 * math.log10(best)
    _level_cache[key] = db
    return db


LEVEL_MAX_CUT, LEVEL_MAX_BOOST = -9.0, 3.0      # per-pad correction limits, in dB


def level_gains(levels):
    """{pad: dB correction} bringing each pad's loudness to the kit's median, limited to
    -9..+3 dB (a pad's volume can only go so far above its default). `levels` is {pad: dB}."""
    vals = sorted(v for v in levels.values() if v is not None)
    if len(vals) < 2:
        return {}
    mid = vals[len(vals) // 2] if len(vals) % 2 else (vals[len(vals) // 2 - 1] + vals[len(vals) // 2]) / 2
    return {pad: max(LEVEL_MAX_CUT, min(LEVEL_MAX_BOOST, mid - v)) for pad, v in levels.items() if v is not None}


PAD_UNITY = 0.707946        # an MPC pad's Volume at 0 dB (1.0 is +6 dB)


def volume_with_db(volume, db):
    """A pad's Volume value after changing it by `db` as the MPC displays dB. The MPC's scale is not
    plain amplitude: Volume 0.707946 reads 0 dB, 1.0 reads +6 dB and 0.354813 reads -12 dB, i.e.
    the Volume goes with 10 ** (dB / 40) (confirmed on a real MPC). Capped at 1.0 (+6 dB)."""
    return min(1.0, volume * 10 ** (db / 40))


def build_xpm(template, name, assignment, clear_others, mutegroups=None, extras=None, volume_db=0.0):
    """Replaces sample names, program name and (optionally) mute groups; the rest is untouched.
    extras: {pad: {"frames": n, "bpm": x, "tune": semitones}} per assigned pad —
      frames: real length of the sample; when longer than the template's default end marker
        (300000 frames) the sample's end is moved to its real end, so long loops aren't cut;
      bpm: tempo found in the name: turns Warp on for the pad, with that tempo;
      tune: semitones added to the sample's coarse tune (to bring it to the kit's key);
      gain: extra dB on the pad's volume (level matching), added to volume_db.
    volume_db: gain in dB (0 or negative) applied to every assigned pad, on top of whatever
      volume the template's pad already has, in the dB the MPC displays (see volume_with_db)."""
    def fill_instrument(m):
        head, num, body, tail = m.groups()
        pad = int(num)

        def fill_layer(lm):
            if int(lm.group(2)) == 1 and pad in assignment:
                return lm.group(1) + escape(assignment[pad]) + lm.group(4)
            if clear_others:
                return lm.group(1) + lm.group(4)
            return lm.group(0)

        body = LAYER_RE.sub(fill_layer, body)
        ex = (extras or {}).get(pad)
        total_db = (volume_db or 0.0) + ((ex or {}).get("gain") or 0.0)
        if total_db and pad in assignment:
            cur = re.search(r"<Volume>([\d.]+)</Volume>", body)         # the pad's own, before its layers
            if cur:
                body = _set_tag(body, "Volume", f"{volume_with_db(float(cur.group(1)), total_db):.6f}")
        if ex and pad in assignment:
            frames = ex.get("frames")
            if frames and frames > LONG_SAMPLE:
                def fix_end(lm):
                    inner = _set_tag(_set_tag(lm.group(2), "SliceEnd", int(frames)), "SampleEnd", int(frames))
                    return lm.group(1) + inner + lm.group(3)
                body = LAYER1_RE.sub(fix_end, body, count=1)
            if ex.get("tune"):
                body = LAYER1_RE.sub(lambda lm: lm.group(1) + _set_tag(lm.group(2), "TuneCoarse", int(ex["tune"])) + lm.group(3),
                                     body, count=1)
            if ex.get("bpm"):
                bpm = float(ex["bpm"])
                body = _set_tag(body, "WarpTempo", f"{bpm:.6f}")
                body = _set_tag(body, "WarpEnable", "True")
        if mutegroups is not None:   # mute group (1-32, 0 = none)
            g = mutegroups.get(pad, 0) if (pad in assignment or clear_others) else None
            if g is not None:
                body = MUTE_RE.sub(f"<MuteGroup>{int(g)}</MuteGroup>", body, count=1)
        return head + body + tail

    out = INSTR_RE.sub(fill_instrument, template)
    return NAME_RE.sub(lambda _: f"<ProgramName>{escape(name)}</ProgramName>", out, count=1)


def default_template():
    """Built-in template: 128 empty pads with default parameters (one-shot, mono...).
    It contains no audio, sample names or colors: only the format's default parameters."""
    import base64, zlib
    return zlib.decompress(base64.b64decode("".join(_TEMPLATE_B64.split()))).decode("utf-8")


_TEMPLATE_B64 = """
eNrt3F1zW9dh7+F7fQqNLnqVmNgv2Bu7pZVx7KjxxI7VSHE7vcnAFCQxIQGVBN1oOvnuBUCCeNmb4lryWjOdznMuzhHBLQjaXPoR
/D/OOf3N3y8vnv48u7o+X8y/fFZ8MXr2dDY/W7w5n7/78tmfX7/49eTZb54/eXL6/cuvf/zhp7/OzpbPnzx9evrj7e9Y/3r10Yvz
i9lftg+VXxSnJweP3F701YcPF+dn0+X6kdWz/frH05P9h3oX7T1h88Xoi6I5uP7oyV9eTJdvF1eXz3949R+nJ/cfrV/qyd6Vpy+v
Fu+uppdPlx8/zL589s3VzeWz7TPcfuaP08vZ8z+cL1dPsvfAwSUvp2+un//P5qF/+q+bxfJf9h6/feCfn95+enfJn+fn65s8vehf
sLvo5+nFzWy0veLt9OJ6dn/VP3519IyvV3+D8CcbP/xEN9uXtnr928urclyUxxd+GPz7PfQnjn710CXF45eUj19SPX5J/fgl48cv
aR6/pH38ksnjl3QBty7k9gbc3yLgBhcBd7gIuMVFwD0uAm5yEXCXi4DbXATc5zLgPpch5zjgPpcB97kMuM9lwH0uA+5zGXCfy4D7
XAbc5yrgPlcB97kKCUbAfa4C7nMVcJ+rgPtcBdznKuA+VwH3uQ64z3XAfa4D7nMdUuaA+1wH3Oc64D7XAfe5DrjPdcB9Hgfc53HA
fR4H3OdxwH0eh3wLDLjP44D7PA64z+OA+zwOuM9NwH1uAu5zE3Cfm4D73ATc5ybkvUbAfW4C7nMTcJ+bgPvcBtznNuA+twH3uQ24
z23AfW4D7nMb8qYu4D63Afe5DbjPk4D7PAm4z5OA+zwJuM+TgPs8CbjPk4D7PAl59xxwnycB97kLuM9dwH3uAu5zF3Cfu4D73AXc
5y7gPncB97kL+TEl6OeUkB9URiE/qYxCflQZhfysMgr5YWUU8tPKKOTHlVHIzyujkB9YRiF3POxHw5A7HvTDYdBPh0E/Hgb9fBj0
A2LQT4hBPyKG/IxYhPyQWJRBP42H3PGQnxOLkB8Ui5CfFIuQHxWLvZ8VHx6Y/jy/uZ69eRm1HhW7p3ty+3//436R2+xvd3PhzZvz
xZ8WN8u7ie7wofL05JMXvLr56dv5m9nfn4/2L7x/tP8bvn4/nc9nF789X15OPzyv9n/X4ae2v/Xb+fXsann9u/n0p4vZm+evr25m
pydHD97+TXqv9PTVbP6meD76YrT5P6cntx/vPlcefa7c+1x19Llq73P10efqu8/9uLi4uZytPtmO2q5uTk/uHrj97PfrF/ZiPUme
nny/9yIXF4vtw5tf3y2l0/nqicZ3f8r6o+3Xa7m43Oy3L84vlrOr58X6L3702N1TnC/P3u+91NuPbz/3+mY++3oxvbqerb90ex/t
Pv3ifH7/yc2v7/4ai/n96938+mDZ/cvLxcXHD+8X84/r39p/8Mn2i7q8Wt2Z+fJ6/wt999jT+c3lT7OrL58Vz57fH+KBg3r88Gjo
sH7Wgf2Fhzbu4A4f3scO8GOH+LGD/NhhfvxAf+JQf+Jgf+pwRx7wgIP8yGHeHejbL8/uPN++zPtju3oNR2d4qzarV/OH2cfl1fTs
b3s38ugTu9/x3eK//7i4PavbX+4++fvzd+83D62+K5ye3H+0u+Dbd/PF1ey30+vZ5hN3N/fo0d3l/7mYz15eTDcv//7Xh1+7f71a
3HxYv5rdB4cXvJ5evZsti+0l2w+HLioPLyoHL6oOL6oGL6oPL9o/kq/OL28ulnuv6vCB4QvL4wvLBy6sji+sHriwPr5w/zV+93Zx
3N77hw6u+np1rt++Pbzs7rGD6+7/He5d1/unuP4jNv+u9v/Mg39aP8xnr94vlneHffvR8XFes9j6G//eR7tL7l5dcf+H9F7un2bX
i/l0frb/cnePHf9hv5v//NXlsvcv5+7hvSq8Xb+Wxc3Z+9eLuwbsfs/AJ/caNrtYnJ0vP75evFpOr/b/qOPPDP2e26f7ark8/Pf9
wAUPP8Mnfu8nftfqNqwe+TD7xO++v+T4zvZe8wOv9Pbhb2ZnqzasLq7bsq63F98+enztq5vr5fR8vncIDh8/vv5Ps4vZ9HrWeynb
x4+v//3i4k3v4s2Dg696c0Jvj/Txo7178s397dr/DXsPH3/vO3otew8eX3n8Wo4fPb6+91p6D/d+R+8U7j88+Hr2vqL7jx5f2/+K
Hj5+fH3/K3r4+NCJPi7i8WeGfs9Df+/hC/rPsHo/c32+PP959cv9v9vAZwdf8UFNDx/fy+6LHw7e922+2K9WbzFWbzYOvu7rNk7X
3/rv3/hsPtz//KuP87PNN5b1/3vwG2fXs+X2+/3tB3vvHQ9ewum/T68+vJ5dflis3kbsXv7u0d2Vv/1w+d1ideNuz9/2o8Nnun2r
uv2j9x7Z+764vJqtvoIvZ1dnq3fv03er9y+bN5O9h/du2vTj7Or64K+4eWjwrf/tN4Cz1Vdq+0/l7oPDK+6+IR6f4aOrPvHW87Ef
miLecwa879wetrvvSpsDdvR9aHvJ7+Zvbt8S3v368IJX08sPF7P7p9n/cOjC9RPcX9Z/tu8Wiw/br/bm1/1P3/9Ruw/6F939Mdtf
9i/4+mpxff12+mb23Wz+bvl+e/Hxw/3fuL6V26s3vz685OGfSG7/JS0Wy+078PtfH16yetv+evO2/e5Z7j8eup2b/7hpezt3/6XT
0VXr/5jr/qrNB0dXXZyfzW5/BC3KbnXh7uPDC785v5qdbf5rr9Xr331weNEPb9+uC7G64u5XA3/Y7rzsPhq4bP21q7Y/HW4fGLju
4FwcPfLA5QdXPnTR5ji8ODglD35uvyYnm5x8IjClwAiMwPyfCMz/t7ZU2qIt2qItGdpSa4u2aIu2/PK23D2wI9iTncF+imVLLItl
sSyWxbJYFstiWSyLZbEslrU+WB+sD1gWywqMwJg3say2aIu2YFlt0RZt0ZacLFthWSyLZbEslsWyWBbLYlksi2WxrPXB+mB9wLJY
VmAExryJZbVFW7QFy2qLtmiLtuRk2RrLYlksi2WxLJbFslgWy2JZLItlrQ/WB+sDlsWyAiMw5k0sqy3aoi1YVlu0RVu0JSfLjrEs
lsWyWBbLYlksi2WxLJbFsljW+mB9sD5gWSwrMAJj3sSy2qIt2oJltUVbtEVbcrJsg2WxLJbFslgWy2JZLItlsSyWxbLWB+uD9QHL
YlmBERjzJpbVFm3RFiyrLdqiLdqSk2VbLItlsSyWxbJYFstiWSyLZbEslrU+WB+sD1gWywqMwJg3say2aIu2YFlt0RZt0ZacLDvB
slgWy2JZLItlsSyWxbJYFstiWeuD9cH6gGWxrMAIjHkTy2qLtmgLltUWbdEWbcnJsh2WxbJYFstiWSyLZbEslsWyWBbLWh+sD9YH
LItlBUZgzJtYVlu0RVuwrLZoi7ZoS06WLUZclstyWS7LZbksl+WyXJbLclkua34wP5gfuCyXFRiBsW9yWW3RFm3hstqiLdqiLVld
tuCyXJbLclkuy2W5LJflslyWy3JZ84P5wfzAZbmswAiMfZPLaou2aAuX1RZt0RZtyeqyJZflslyWy3JZLstluSyX5bJclsuaH8wP
5gcuy2UFRmDsm1xWW7RFW7istmiLtmhLVpetuCyX5bJclstyWS7LZbksl+WyXNb8YH4wP3BZLiswAmPf5LLaoi3awmW1RVu0RVuy
umzNZbksl+WyXJbLclkuy2W5LJflsuYH84P5gctyWYERGPsml9UWbdEWLqst2qIt2pLVZcdclstyWS7LZbksl+WyXJbLclkua34w
P5gfuCyXFRiBsW9yWW3RFm3hstqiLdqiLVldtuGyXJbLclkuy2W5LJflslyWy3JZ84P5wfzAZbmswAiMfZPLaou2aAuX1RZt0RZt
yeqyLZflslyWy3JZLstluSyX5bJclsuaH8wP5gcuy2UFRmDsm1xWW7RFW7istmiLtmhLVpedcFkuy2W5LJflslyWy3JZLstluaz5
wfxgfuCyXFZgBMa+yWW1RVu0hctqi7Zoi7ZkddmOy3JZLstluSyX5bJclstyWS7LZc0P5gfzA5flsgIjMPZNLqst2qItXFZbtEVb
tCWny5YjLstluSyX5bJclstyWS7LZbkslzU/mB/MD1yWywqMwNg3uay2aIu2cFlt0RZt0ZasLltwWS7LZbksl+WyXJbLclkuy2W5
rPnB/GB+4LJcVmAExr7JZbVFW7SFy2qLtmiLtmR12ZLLclkuy2W5LJflslyWy3JZLstlzQ/mB/MDl+WyAiMw9k0uqy3aoi1cVlu0
RVu0JavLVlyWy3JZLstluSyX5bJclstyWS5rfjA/mB+4LJcVGIGxb3JZbdEWbeGy2qIt2qItWV225rJclstyWS7LZbksl+WyXJbL
clnzg/nB/MBluazACIx9k8tqi7ZoC5fVFm3RFm3J6rJjLstluSyX5bJclstyWS7LZbkslzU/mB/MD1yWywqMwNg3uay2aIu2cFlt
0RZt0ZasLttwWS7LZbksl+WyXJbLclkuy2W5rPnB/GB+4LJcVmAExr7JZbVFW7SFy2qLtmiLtmR12ZbLclkuy2W5LJflslyWy3JZ
LstlzQ/mB/MDl+WyAiMw9k0uqy3aoi1cVlu0RVu0JavLTrgsl+WyXJbLclkuy2W5LJflslzW/GB+MD9wWS4rMAJj3+Sy2qIt2sJl
tUVbtEVbsrpsx2W5LJflslyWy3JZLstluSyX5bLmB/OD+YHLclmBERj7JpfVFm3RFi6rLdqiLdqS02WrEZflslyWy3JZLstluSyX
5bJclsuaH8wP5gcuy2UFRmDsm1xWW7RFW7istmiLtmhLVpctuCyX5bJclstyWS7LZbksl+WyXNb8YH4wP3BZLiswAmPf5LLaoi3a
wmW1RVu0RVuyumzJZbksl+WyXJbLclkuy2W5LJflsuYH84P5gctyWYERGPsml9UWbdEWLqst2qIt2pLVZSsuy2W5LJflslyWy3JZ
LstluSyXNT+YH8wPXJbLCozA2De5rLZoi7ZwWW3RFm3RlqwuW3NZLstluSyX5bJclstyWS7LZbms+cH8YH7gslxWYATGvslltUVb
tIXLaou2aIu2ZHXZMZflslyWy3JZLstluSyX5bJclsuaH8wP5gcuy2UFRmDsm1xWW7RFW7istmiLtmhLVpdtuCyX5bJclstyWS7L
Zbksl+WyXNb8YH4wP3BZLiswAmPf5LLaoi3awmW1RVu0RVuyumzLZbksl+WyXJbLclkuy2W5LJflsuYH84P5gctyWYERGPsml9UW
bdEWLqst2qIt2pLVZSdclstyWS7LZbksl+WyXJbLclkua34wP5gfuCyXFRiBsW9yWW3RFm3hstqiLdqiLVldtuOyXJbLclkuy2W5
LJflslyWy3JZ84P5wfzAZbmswAiMfZPLaou2aAuX1RZt0RZtyemy9YjLclkuy2W5LJflslyWy3JZLstlzQ/mB/MDl+WyAiMw9k0u
qy3aoi1cVlu0RVu0JavLFlyWy3JZLstluSyX5bJclstyWS5rfjA/mB+4LJcVGIGxb3JZbdEWbeGy2qIt2qItWV225LJclstyWS7L
Zbksl+WyXJbLclnzg/nB/MBluazACIx9k8tqi7ZoC5fVFm3RFm3J6rIVl+WyXJbLclkuy2W5LJflslyWy5ofzA/mBy7LZQVGYOyb
XFZbtEVbuKy2aIu2aEtWl625LJflslyWy3JZLstluSyX5bJc1vxgfjA/cFkuKzACY9/kstqiLdrCZbVFW7RFW7K67JjLclkuy2W5
LJflslyWy3JZLstlzQ/mB/MDl+WyAiMw9k0uqy3aoi1cVlu0RVu0JavLNlyWy3JZLstluSyX5bJclstyWS5rfjA/mB+4LJcVGIGx
b3JZbdEWbeGy2qIt2qItWV225bJclstyWS7LZbksl+WyXJbLclnzg/nB/MBluazACIx9k8tqi7ZoC5fVFm3RFm3J6rITLstluSyX
5bJclstyWS7LZbkslzU/mB/MD1yWywqMwNg3uay2aIu2cFlt0RZt0ZasLttxWS7LZbksl+WyXJbLclkuy2W5rPnB/GB+4LJcVmAE
xr7JZbVFW7SFy2qLtmiLtuR02fGIy3JZLstluSyX5bJclstyWS7LZc0P5gfzA5flsgIjMPZNLqst2qItXFZbtEVbtCWryxZclsty
WS7LZbksl+WyXJbLclkua34wP5gfuCyXFRiBsW9yWW3RFm3hstqiLdqiLVldtuSyXJbLclkuy2W5LJflslyWy3JZ84P5wfzAZbms
wAiMfZPLaou2aAuX1RZt0RZtyeqyFZflslyWy3JZLstluSyX5bJclsuaH8wP5gcuy2UFRmDsm1xWW7RFW7istmiLtmhLVpetuSyX
5bJclstyWS7LZbksl+WyXNb8YH4wP3BZLiswAmPf5LLaoi3awmW1RVu0RVuyuuyYy3JZLstluSyX5bJclstyWS7LZc0P5gfzA5fl
sgIjMPZNLqst2qItXFZbtEVbtCWryzZclstyWS7LZbksl+WyXJbLclkua34wP5gfuCyXFRiBsW9yWW3RFm3hstqiLdqiLVldtuWy
XJbLclkuy2W5LJflslyWy3JZ84P5wfzAZbmswAiMfZPLaou2aAuX1RZt0RZtyeqyEy7LZbksl+WyXJbLclkuy2W5LJc1P5gfzA9c
lssKjMDYN7mstmiLtnBZbdEWbdGWrC7bcVkuy2W5LJflslyWy3JZLstluaz5wfxgfuCyXFZgBMa+yWW1RVu0hctqi7Zoi7bkdNlm
xGW5LJflslyWy3JZLstluSyX5bLmB/OD+YHLclmBERj7JpfVFm3RFi6rLdqiLdqS1WULLstluSyX5bJclstyWS7LZbkslzU/mB/M
D1yWywqMwNg3uay2aIu2cFlt0RZt0ZasLltyWS7LZbksl+WyXJbLclkuy2W5rPnB/GB+4LJcVmAExr7JZbVFW7SFy2qLtmiLtmR1
2YrLclkuy2W5LJflslyWy3JZLstlzQ/mB/MDl+WyAiMw9k0uqy3aoi1cVlu0RVu0JavL1lyWy3JZLstluSyX5bJclstyWS5rfjA/
mB+4LJcVGIGxb3JZbdEWbeGy2qIt2qItWV12zGW5LJflslyWy3JZLstluSyX5bLmB/OD+YHLclmBERj7JpfVFm3RFi6rLdqiLdqS
1WUbLstluSyX5bJclstyWS7LZbkslzU/mB/MD1yWywqMwNg3uay2aIu2cFlt0RZt0ZasLttyWS7LZbksl+WyXJbLclkuy2W5rPnB
/GB+4LJcVmAExr7JZbVFW7SFy2qLtmiLtmR12QmX5bJclstyWS7LZbksl+WyXJbLmh/MD+YHLstlBUZg7JtcVlu0RVu4rLZoi7Zo
S1aX7bgsl+WyXJbLclkuy2W5LJflslzW/GB+MD9wWS4rMAJj3+Sy2qIt2sJltUVbtEVbcrpsO+KyXJbLclkuy2W5LJflslyWy3JZ
84P5wfzAZbmswAiMfZPLaou2aAuX1RZt0RZtyeqyBZflslyWy3JZLstluSyX5bJclsuaH8wP5gcuy2UFRmDsm1xWW7RFW7istmiL
tmhLVpctuSyX5bJclstyWS7LZbksl+WyXNb8YH4wP3BZLiswAmPf5LLaoi3awmW1RVu0RVuyumzFZbksl+WyXJbLclkuy2W5LJfl
suYH84P5gctyWYERGPsml9UWbdEWLqst2qIt2pLVZWsuy2W5LJflslyWy3JZLstluSyXNT+YH8wPXJbLCozA2De5rLZoi7ZwWW3R
Fm3RlqwuO+ayXJbLclkuy2W5LJflslyWy3JZ84P5wfzAZbmswAiMfZPLaou2aAuX1RZt0RZtyeqyDZflslyWy3JZLstluSyX5bJc
lsuaH8wP5gcuy2UFRmDsm1xWW7RFW7istmiLtmhLVpdtuSyX5bJclstyWS7LZbksl+WyXNb8YH4wP3BZLiswAmPf5LLaoi3awmW1
RVu0RVuyuuyEy3JZLstluSyX5bJclstyWS7LZc0P5gfzA5flsgIjMPZNLqst2qItXFZbtEVbtCWry3ZclstyWS7LZbksl+WyXJbL
clkua34wP5gfuCyXFRiBsW9yWW3RFm3hstqiLdqiLTlddjLislyWy3JZLstluSyX5bJclstyWfOD+cH8wGW5rMAIjH2Ty2qLtmgL
l9UWbdEWbcnqsgWX5bJclstyWS7LZbksl+WyXJbLmh/MD+YHLstlBUZg7JtcVlu0RVu4rLZoi7ZoS1aXLbksl+WyXJbLclkuy2W5
LJflslzW/GB+MD9wWS4rMAJj3+Sy2qIt2sJltUVbtEVbsrpsxWW5LJflslyWy3JZLstluSyX5bLmB/OD+YHLclmBERj7JpfVFm3R
Fi6rLdqiLdqS1WVrLstluSyX5bJclstyWS7LZbkslzU/mB/MD1yWywqMwNg3uay2aIu2cFlt0RZt0ZasLjvmslyWy3JZLstluSyX
5bJclstyWfOD+cH8wGW5rMAIjH2Ty2qLtmgLl9UWbdEWbcnqsg2X5bJclstyWS7LZbksl+WyXJbLmh/MD+YHLstlBUZg7JtcVlu0
RVu4rLZoi7ZoS1aXbbksl+WyXJbLclkuy2W5LJflslzW/GB+MD9wWS4rMAJj3+Sy2qIt2sJltUVbtEVbsrrshMtyWS7LZbksl+Wy
XJbLclkuy2XND+YH8wOX5bICIzD2TS6rLdqiLVxWW7RFW7Qlq8t2XJbLclkuy2W5LJflslyWy3JZLmt+MD+YH7gslxUYgbFvcllt
0RZt4bLaoi3aoi05XbYbcVkuy2W5LJflslyWy3JZLstluaz5wfxgfuCyXFZgBMa+yWW1RVu0hctqi7Zoi7ZkddmCy3JZLstluSyX
5bJclstyWS7LZc0P5gfzA5flsgIjMPZNLqst2qItXFZbtEVbtCWry5ZclstyWS7LZbksl+WyXJbLclkua34wP5gfuCyXFRiBsW9y
WW3RFm3hstqiLdqiLVldtuKyXJbLclkuy2W5LJflslyWy3JZ84P5wfzAZbmswAiMfZPLaou2aAuX1RZt0RZtyeqyNZflslyWy3JZ
LstluSyX5bJclsuaH8wP5gcuy2UFRmDsm1xWW7RFW7istmiLtmhLVpcdc1kuy2W5LJflslyWy3JZLstluaz5wfxgfuCyXFZgBMa+
yWW1RVu0hctqi7Zoi7ZkddmGy3JZLstluSyX5bJclstyWS7LZc0P5gfzA5flsgIjMPZNLqst2qItXFZbtEVbtCWry7ZclstyWS7L
Zbksl+WyXJbLclkua34wP5gfuCyXFRiBsW9yWW3RFm3hstqiLdqiLVlddsJluSyX5bJclstyWS7LZbksl+Wy5gfzg/mBy3JZgREY
+yaX1RZt0RYuqy3aoi3aktVlOy7LZbksl+WyXJbLclkuy2W5LJc1P5gfzA9clssKjMDYN7mstmiLtnBZbdEWbdGWnC5bjEZgFsyC
WTALZsEsmAWzYBbMglkwa3+wP9gfwCyYFRiBMXCCWW3RFm0Bs9qiLdqiLXlhtgCzYBbMglkwC2bBLJgFs2AWzIJZ+4P9wf4AZsGs
wAiMgRPMaou2aAuY1RZt0RZtyQuzJZgFs2AWzIJZMAtmwSyYBbNgFszaH+wP9gcwC2YFRmAMnGBWW7RFW8CstmiLtmhLXpitwCyY
BbNgFsyCWTALZsEsmAWzYNb+YH+wP4BZMCswAmPgBLPaoi3aAma1RVu0RVvywmwNZsEsmAWzYBbMglkwC2bBLJgFs/YH+4P9AcyC
WYERGAMnmNUWbdEWMKst2qIt2pIXZsdgFsyCWTALZsEsmAWzYBbMglkwa3+wP9gfwCyYFRiBMXCCWW3RFm0Bs9qiLdqiLXlhtgGz
YBbMglkwC2bBLJgFs2AWzIJZ+4P9wf4AZsGswAiMgRPMaou2aAuY1RZt0RZtyQuzLZgFs2AWzIJZMAtmwSyYBbNgFszaH+wP9gcw
C2YFRmAMnGBWW7RFW8CstmiLtmhLXpidgFkwC2bBLJgFs2AWzIJZMAtmwaz9wf5gfwCzYFZgBMbACWa1RVu0Bcxqi7Zoi7bkhdkO
zIJZMAtmwSyYBbNgFsyCWTALZu0P9gf7A5gFswIjMAZOMKst2qItYFZbtEVbtCUrzBYjMAtmwSyYBbNgFsyCWTALZsEsmLU/2B/s
D2AWzAqMwBg4way2aIu2gFlt0RZt0Za8MFuAWTALZsEsmAWzYBbMglkwC2bBrP3B/mB/ALNgVmAExsAJZrVFW7QFzGqLtmiLtuSF
2RLMglkwC2bBLJgFs2AWzIJZMAtm7Q/2B/sDmAWzAiMwBk4wqy3aoi1gVlu0RVu0JS/MVmAWzIJZMAtmwSyYBbNgFsyCWTBrf7A/
2B/ALJgVGIExcIJZbdEWbQGz2qIt2qIteWG2BrNgFsyCWTALZsEsmAWzYBbMgln7g/3B/gBmwazACIyBE8xqi7ZoC5jVFm3RFm3J
C7NjMAtmwSyYBbNgFsyCWTALZsEsmLU/2B/sD2AWzAqMwBg4way2aIu2gFlt0RZt0Za8MNuAWTALZsEsmAWzYBbMglkwC2bBrP3B
/mB/ALNgVmAExsAJZrVFW7QFzGqLtmiLtuSF2RbMglkwC2bBLJgFs2AWzIJZMAtm7Q/2B/sDmAWzAiMwBk4wqy3aoi1gVlu0RVu0
JS/MTsAsmAWzYBbMglkwC2bBLJgFs2DW/mB/sD+AWTArMAJj4ASz2qIt2gJmtUVbtEVb8sJsB2bBLJgFs2AWzIJZMAtmwSyYBbP2
B/uD/QHMglmBERgDJ5jVFm3RFjCrLdqiLdqSFWbLEZgFs2AWzIJZMAtmwSyYBbNgFszaH+wP9gcwC2YFRmAMnGBWW7RFW8CstmiL
tmhLXpgtwCyYBbNgFsyCWTALZsEsmAWzYNb+YH+wP4BZMCswAmPgBLPaoi3aAma1RVu0RVvywmwJZsEsmAWzYBbMglkwC2bBLJgF
s/YH+4P9AcyCWYERGAMnmNUWbdEWMKst2qIt2pIXZiswC2bBLJgFs2AWzIJZMAtmwSyYtT/YH+wPYBbMCozAGDjBrLZoi7aAWW3R
Fm3RlrwwW4NZMAtmwSyYBbNgFsyCWTALZsGs/cH+YH8As2BWYATGwAlmtUVbtAXMaou2aIu25IXZMZgFs2AWzIJZMAtmwSyYBbNg
FszaH+wP9gcwC2YFRmAMnGBWW7RFW8CstmiLtmhLXphtwCyYBbNgFsyCWTALZsEsmAWzYNb+YH+wP4BZMCswAmPgBLPaoi3aAma1
RVu0RVvywmwLZsEsmAWzYBbMglkwC2bBLJgFs/YH+4P9AcyCWYERGAMnmNUWbdEWMKst2qIt2pIXZidgFsyCWTALZsEsmAWzYBbM
glkwa3+wP9gfwCyYFRiBMXCCWW3RFm0Bs9qiLdqiLb8cZp8cP3R33SoUb9Zn4/udd24fGlxvTjcHqVr9I90/UevCvDl44Pg5yv5z
NLHPUfWeoy5jn6PuPcck+jnG/dcxin2Opn8/JrHP0fZfR/Q9nfSfo459jq7/HNF/l2LUf5LoQ1b0T2o9jn6S/lGtq+gnGTirXfST
9A/rOP6v0z+t4yL6SfrHdRx/T/rndRx91or+gW3ib2z/xE6i70nZP7GT6AyU/RPbRH+Jy/6JbaJDUPZPbBv/JP0T28Z/qxg4sfGv
pH9im+jQl/0T20Qf+3LgxEYf+7J/YtvoV1L1T2wb/Uqq/olto//tVANvB6L/FVf9EzuO/hJXA42NPrHVwImN/g5YDTQ2/p4MnNjo
KFUDJzb+S9w/sU30ja37J7aJvrH1wImNvid1/8S28W8+BxobXft6oLHx96R/Ytvow1YPvImN/+sMvIuNPmx1/8SO47/EA+8Kohs7
HnhXEN3Ycf/ETqJv7Lh/YifR30bH/RM7if5XPB74oSv6xI77J3YSfWLH/RPbRZ+Tcf/EdtEndtw/sV38D6L9E9tFn9imf2K76BPb
9E9sF31im/6J7aJPbNM/sV30iW36J7aLPrFN/8QW0Se26Z/YMn5s6J/YMvrENv0TW0af2KZ/YsvoE9v2T2wZfWLb/okto09s2z+x
ZfSJbfsntow+sW3/xJbxg1L/xJbRJ7YdeFcQfWLb/omtok9s2z+xVfSJbfsntoo+sZP+ia2iT+xkoLHRX51J/8Ru/vO+yGepBp4l
+uszqQeeJfoLNBnI7Cj+K9QMPEv8l6gdeJboqkwmA88Sv+x2A88S3ZVuNPAs0WHpioFniT673cDZLaLPbjdwdovos9sNnN0i+ux2
A2e3iD673cDZLeJX/IGzW0Sf3W7g7BbRZ7cbOLtFPAeMBg5v8Rk0MXB649/JrdLWf5r493Krtg08TfyiPxo4wPHv51Z1G3iaeBoY
DRzh+Pd0q74NPE08mYwGDnH8+7pV4Qae5jNQq3+K40/NAI3Fn5kBGos/MQM0Fn9eBmgs/rQM0Vj8kwxAQ/yT9M/tZ5yT/qmNb90A
jcWXrhx60xD/LEPZjX+WoerGP8tAdONP7QCPxX+fLgZ8rPgM5R4obvzBHRCyz/g+PUBkj3ybvv/w/r9bWT/r5n/xfPRfsmweG/5P
We7/19IH/0vpzVMfPtJ7mjLN01RpnqZO8zTjNE/TpHmaNs3TTNI8TZfmaQ6/lf+C50l0jotEB7lIdJKLREe5SHSWi0SHuUh0motE
x7lIdJ7LROe5TNXlROe5THSey0TnuUx0nstE57lMdJ7LROe5THSeq0TnuUp0nqtUbzQSnecq0XmuEp3nKtF5rhKd5yrRea4Snec6
0XmuE53nOtF5rlO9c050nutE57lOdJ7rROe5TnSe60TneZzoPI8TnedxovM8TnSex6l+FEx0nseJzvM40XkeJzrP40TnuUl0nptE
57lJdJ6bROe5SXSem1TbRqLz3CQ6z02i89wkOs9tovPcJjrPbaLz3CY6z22i89wmOs9tqrEu0XluE53nNtF5niQ6z5NE53mS6DxP
Ep3nSaLzPEl0nieJzvMk1fqc6DxPEp3nLtF57hKd5y7Ree4Snecu0XnuEp3nLtF57hKd5y4VpyTzlFSgMkolKqNUpDJKZSqjVKgy
SqUqo1SsMkrlKqNUsDJKdbLTUWGqk50MC5NpYTIuTOaFycAwmRgmI8NUZlikQsOiTKbgqU52KjcsUsFhkUoOi1R0WKSyw+Jz8HD3
8e4/HPq3787nf/vq+vr83Xzz/zHOyfrx1YVXi3dX08vnT05Pvn/59Y8//PTX2dny+f8ClxsDmg==
"""


def prepare_sources(pads, recursive, match_key, log=lambda m: None):
    """Scans every folder the pads use and, with a key filter, indexes the detected keys.
    Returns {"cache": {folder: [files]}, "any_keywords", "folder_keys", "tonal_folders",
    "available_keys", "match_key"} (match_key becomes None when no sample has a detectable key).
    Shared by generate_kits and the GUI's pad preview."""
    all_folders, any_keywords, keyword_folders = set(), False, set()
    for entries in pads.values():
        srcs, kw_for, _ = _pad_sources(entries)
        all_folders.update(srcs)
        any_keywords = any_keywords or any(kw_for.values())
        keyword_folders.update(x for x, kw in kw_for.items() if kw)

    cache = {}
    for folder in all_folders:
        if not folder.is_dir():
            raise FileNotFoundError(msg("no_folder", folder=folder))
        # A folder used with a keyword filter on any pad is always scanned recursively,
        # regardless of the "include subfolders" setting: keyword matching is specifically
        # meant to find samples by their subfolder name (see matches_keywords), and a pack
        # scanned non-recursively would see none of its organized content, find no matches,
        # and silently fall back to picking from whatever loose files sit at its top level.
        cache[folder] = scan_folder(folder, True if folder in keyword_folders else recursive)
        log(msg("scan", folder=folder, n=len(cache[folder])))
        if not cache[folder]:
            log(msg("empty"))

    folder_keys, tonal_folders, available_keys = {}, set(), []
    if match_key:
        for folder, files in cache.items():
            idx = index_by_key(files)
            if idx:
                folder_keys[folder] = idx
                tonal_folders.add(folder)
        available_keys = sorted({k for idx in folder_keys.values() for k in idx})
        if not available_keys:
            log(msg("key_none"))
            match_key = None
    return {"cache": cache, "any_keywords": any_keywords, "folder_keys": folder_keys,
            "tonal_folders": tonal_folders, "available_keys": available_keys, "match_key": match_key}


DEFAULT_KIT_NAME = "Kit {n:03d}"


def kit_name(pattern, n, key="", single=False):
    """The name of kit number n. The pattern may use {n} (with any format, e.g. {n:03d}) and {key};
    a pattern with no {n} still gives every kit its own name, because the number is added at the
    end ("Trance" -> "Trance 001", "Trance 002", ...). Text the formatter can't read (a stray
    brace, an unknown {word}) is taken literally rather than failing. With single=True (one kit
    was asked for) kit 1 is used as written when the pattern has no {n}; later ones are numbered."""
    pattern = (pattern or "").strip() or DEFAULT_KIT_NAME
    try:
        pattern.format(n=1, key="")
    except (KeyError, IndexError, ValueError):
        pattern = pattern.replace("{", "{{").replace("}", "}}")
    if not (single and n == 1) and pattern.format(n=1, key=key or "") == pattern.format(n=2, key=key or ""):
        pattern += " {n:03d}"
    return pattern.format(n=n, key=key or "").strip()


def generate_kits(template, out_root, n_kits, name_pat, pads, colors=None, clear_others=True,
                  recursive=True, hardlink=False, seed=None, log=print, mutegroups=None,
                  match_key=None, pad_numbering=False, flat_output=False,
                  warp_bpm=True, transpose_key=False, pad_volume_db=0.0,
                  match_level=False, locked=None):
    """pads: {pad: [folder Path, ...]}; colors: {pad: int} or None (leave colors untouched).

    match_key: None/False disables key filtering. True or "random" picks a different key for
    each kit, at random among the keys detected in the assigned folders. A specific key (e.g.
    "C#m", typically from normalize_key_input) fixes that key for every kit. Only folders with
    at least one sample whose file name carries a detected key are restricted by the filter;
    others (e.g. drums) are unaffected. name_pat may use "{key}" to include the kit's key.
    pad_numbering: prefixes every output sample name with its pad number (see unique_stems) so
    the kit folder also works with samplers that have no .xpm support of their own and just
    import a selection of files in alphabetical order (Maschine, Battery, several hardware
    samplers) — drag a bank's 16 files together onto the sampler's first pad.
    An entry of pads[pad] may be a (Path, keywords[, context]) tuple instead of a plain Path to
    restrict that one pad to the samples of that folder belonging to a keyword group; see
    pick_samples and _matching_files.
    warp_bpm (default on): every LOOP gets Warp enabled on its pad, so it follows the project's
    tempo. A sample is a loop when its name or a parent folder says "loop", or when the pad is
    assigned a keyword group that asks for loops (see _is_loop_pad). Its tempo is the one in the
    name ("128bpm"), a bare number in the name ("DPT_A#_138_Bass_Loop") that agrees with the loop's
    length, or else estimated from its length (see loop_tempo).
    Samples longer than the templates' default end marker also get their end set to their real
    length (otherwise long loops are cut off); that happens regardless of warp_bpm.
    transpose_key: with match_key, a sample whose detected key differs from the kit's is not
    skipped but pitched to the kit's key (coarse tune, root note read from the file name, see
    key_shift) — only on pads where the
    key filter applies. Samples are chosen at random among all keys (no preference for the one
    already in the key); the log lists each transposed pad.
    pad_volume_db: 0 or negative (e.g. -6): lowers the volume of every assigned pad by that many dB,
    since samples straight from a pack are usually mastered hot. 0 leaves the template's volume.
    match_level: evens out the kit's loudness: each pad's volume is corrected (-9..+3 dB) toward the
    median loudness of the kit's samples (see loudness_db / level_gains), on top of pad_volume_db.
    locked: {pad: Path} pins pads to one sample in every kit (a "locked" pad); the rest are random.
    flat_output: put every kit's .xpm and ALL samples directly in out_root instead of one
    subfolder per kit. The MPC's file browser can filter to show only kits, so a single folder
    is easier to browse. A sample already in the folder with the same name and identical content
    is shared between kits; a different file with the same name gets a numeric suffix
    ("Kick_2"), so nothing existing is ever overwritten."""
    src = prepare_sources(pads, recursive, match_key, log)
    cache, any_keywords = src["cache"], src["any_keywords"]
    folder_keys, tonal_folders = src["folder_keys"], src["tonal_folders"]
    available_keys, match_key = src["available_keys"], src["match_key"]

    rng = random.Random(seed)
    out_root = Path(out_root).expanduser()
    out_root.mkdir(parents=True, exist_ok=True)

    match_cache, flat_map = {}, {}

    link_stats = {"linked": 0, "copied": 0, "why": None}

    def place(f, dest):
        if hardlink:
            try:
                if os.path.lexists(dest):
                    os.remove(dest)           # os.link refuses to replace an existing file
                os.link(f, dest)
                link_stats["linked"] += 1
                return
            except OSError as e:              # other drive, exFAT/FAT/network share, no permission...
                if link_stats["why"] is None:
                    link_stats["why"] = e.strerror or str(e)
                    log(msg("link_failed", why=link_stats["why"]))
        shutil.copy2(f, dest)
        link_stats["copied"] += 1

    def flat_stem(f, stem):
        """Name to store `f` under in the shared folder: `stem` if free or already holding an
        identical copy of f, else stem_2, stem_3 ..."""
        known = flat_map.get(f)
        if known and (out_root / (known + f.suffix.lower())).exists():
            return known
        cand, i = stem, 2
        while True:
            taken = [out_root / (cand + e) for e in AUDIO_EXTS if (out_root / (cand + e)).exists()]
            if not taken:
                break
            same = out_root / (cand + f.suffix.lower())
            if same in taken and filecmp.cmp(f, same, shallow=False):
                break
            cand = f"{stem}_{i}"
            i += 1
        flat_map[f] = cand
        return cand

    n = 0
    created = []
    for _ in range(n_kits):
        n += 1
        target_key = None
        if match_key:
            target_key = (rng.choice(available_keys) if match_key is True or match_key == "random"
                         else match_key)
        name = kit_name(name_pat, n, target_key or "", single=(n_kits == 1 and n == 1))
        while ((out_root / f"{name}.xpm") if flat_output else (out_root / name)).exists():
            # never overwrite existing kits
            n += 1
            name = kit_name(name_pat, n, target_key or "")
        fallback_pads = [] if (target_key or any_keywords) else None
        unmatched_pads = [] if any_keywords else None
        tonal_pads = set()
        chosen = pick_samples(pads, cache, rng, target_key, folder_keys, tonal_folders,
                              fallback_pads, unmatched_pads, match_cache,
                              transpose=bool(transpose_key and target_key), tonal_pads=tonal_pads,
                              fixed=locked)
        stems = unique_stems(chosen, pad_numbering)
        if flat_output:
            kit_dir = out_root
            for f in list(stems):
                stem = flat_stem(f, stems[f])
                stems[f] = stem
                dest = kit_dir / (stem + f.suffix.lower())
                if not dest.exists():
                    place(f, dest)
        else:
            kit_dir = out_root / name
            kit_dir.mkdir()
            for f, stem in stems.items():
                place(f, kit_dir / (stem + f.suffix.lower()))

        assignment = {pad: stems[f] for pad, f in chosen.items()}
        extras, tuned, warped, long_n, no_tempo = {}, [], 0, 0, 0
        for pad, f in chosen.items():
            ex = {}
            frames, rate = audio_info(f)
            if frames and frames > LONG_SAMPLE:
                ex["frames"] = frames
                long_n += 1
            if warp_bpm and (looks_like_loop(f) or _is_loop_pad(pads.get(pad, []))):
                bpm, _src = loop_tempo(f, frames, rate)
                if bpm:
                    ex["bpm"] = bpm
                    warped += 1
                else:
                    no_tempo += 1
            k = parse_key(f.name)
            if transpose_key and target_key and pad in tonal_pads and k:
                shift = key_shift(k, target_key)
                if shift:
                    ex["tune"] = shift
                    tuned.append(f"{pad} ({shift:+d})")
            if ex:
                extras[pad] = ex
        if match_level:
            gains = level_gains({pad: loudness_db(f) for pad, f in chosen.items()})
            for pad, g in gains.items():
                if abs(g) >= 0.05:
                    extras.setdefault(pad, {})["gain"] = round(g, 2)
            if gains:
                log(msg("levels", n=sum(1 for g in gains.values() if abs(g) >= 0.05),
                        lo=min(gains.values()), hi=max(gains.values())))
        xpm = build_xpm(template, name, assignment, clear_others, mutegroups, extras, pad_volume_db)
        if colors is not None:
            xpm = set_pad_colors(xpm, colors, clear_others)
        (kit_dir / f"{name}.xpm").write_text(xpm, encoding="utf-8")
        created.append({"name": name, "dir": kit_dir, "xpm": kit_dir / f"{name}.xpm",
                        "files": [kit_dir / (stem + f.suffix.lower()) for f, stem in stems.items()]})
        if target_key:
            log(msg("kit_key", name=name, n=len(assignment), key=target_key))
        else:
            log(msg("kit", name=name, n=len(assignment)))
        if warped or tuned or long_n or no_tempo:
            log(msg("extras", warp=warped, tuned=len(tuned), long=long_n, notempo=no_tempo))
        if tuned:
            log(msg("tuned_pads", pads=", ".join(tuned), key=target_key))
        if fallback_pads and target_key and not transpose_key:
            log(msg("key_fallback", key=target_key,
                    pads=", ".join(str(p) for p in sorted(set(fallback_pads)))))
        if unmatched_pads:
            log(msg("kw_unmatched", pads=", ".join(str(p) for p in sorted(set(unmatched_pads)))))
    if hardlink:
        log(msg("link_summary", linked=link_stats["linked"], copied=link_stats["copied"]))
    log(msg("done", n=n_kits, out=out_root))
    return created


def main():
    global LANG
    for stream in (sys.stdout, sys.stderr):  # never crash on a character the console can't show
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    for i, x in enumerate(sys.argv):        # pick the language before building --help
        if x == "--lang" and i + 1 < len(sys.argv):
            LANG = sys.argv[i + 1]
        elif x.startswith("--lang="):
            LANG = x.split("=", 1)[1]
    ap = argparse.ArgumentParser(description=msg("desc"))
    ap.add_argument("-V", "--version", action="version", version=f"Wavethings Kit Creator {__version__}")
    ap.add_argument("-c", "--config", help=msg("h_config"))
    ap.add_argument("-t", "--template", help=msg("h_template"))
    ap.add_argument("-o", "--output", help=msg("h_output"))
    ap.add_argument("-n", "--kits", type=int, help=msg("h_kits"))
    ap.add_argument("--name", help=msg("h_name"))
    ap.add_argument("--pad", action="append", default=[], help=msg("h_pad"))
    ap.add_argument("--mute", action="append", default=[], help=msg("h_mute"))
    ap.add_argument("--no-recursive", action="store_true", help=msg("h_norec"))
    ap.add_argument("--keep-others", action="store_true", help=msg("h_keep"))
    ap.add_argument("--hardlink", action="store_true", help=msg("h_link"))
    ap.add_argument("--seed", type=int, help=msg("h_seed"))
    ap.add_argument("--match-key", nargs="?", const="random", default=None, metavar="KEY", help=msg("h_key"))
    ap.add_argument("--pad-numbering", action="store_true", help=msg("h_padnum"))
    ap.add_argument("--flat", action="store_true", help=msg("h_flat"))
    ap.add_argument("--no-warp", action="store_true", help=msg("h_nowarp"))
    ap.add_argument("--transpose", action="store_true", help=msg("h_transpose"))
    ap.add_argument("--volume", type=float, metavar="DB", help=msg("h_volume"))
    ap.add_argument("--lang", choices=["en", "es"], help=msg("h_lang"))
    a = ap.parse_args()

    cfg = {}
    if a.config:
        cfg = json.loads(Path(a.config).expanduser().read_text(encoding="utf-8"))

    template_path = a.template or cfg.get("template")
    output = a.output or cfg.get("output", "kits")
    n_kits = a.kits or cfg.get("kits", 1)
    name_pat = a.name or cfg.get("name", DEFAULT_KIT_NAME)
    recursive = not a.no_recursive and cfg.get("recursive", True)
    clear_others = not a.keep_others and cfg.get("clear_unassigned", True)
    hardlink = a.hardlink or cfg.get("hardlink", False)
    seed = a.seed if a.seed is not None else cfg.get("seed")
    match_key = a.match_key if a.match_key is not None else cfg.get("match_key")
    if match_key not in (None, False, True, "random"):
        normalized = normalize_key_input(match_key)
        if not normalized:
            ap.error(msg("err_key", key=match_key))
        match_key = normalized
    pad_numbering = a.pad_numbering or cfg.get("pad_numbering", False)
    flat_output = a.flat or cfg.get("flat_output", False)
    warp_bpm = not a.no_warp and cfg.get("warp_bpm", True)
    transpose_key = a.transpose or cfg.get("transpose_key", False)
    pad_volume_db = a.volume if a.volume is not None else cfg.get("pad_volume_db", 0)
    try:
        pad_volume_db = float(pad_volume_db)
    except (TypeError, ValueError):
        pad_volume_db = 1.0
    if not -24 <= pad_volume_db <= 0:
        ap.error(msg("err_volume"))

    pads = {}
    for spec, folders in cfg.get("pads", {}).items():
        for p in parse_pad_spec(spec):
            pads.setdefault(p, []).extend(
                Path(f).expanduser() for f in ([folders] if isinstance(folders, str) else folders))
    for item in a.pad:
        spec, _, folder = item.partition("=")
        for p in parse_pad_spec(spec):
            pads.setdefault(p, []).append(Path(folder).expanduser())

    mutegroups = {}
    for spec, g in cfg.get("mute_groups", {}).items():
        for p in parse_pad_spec(spec):
            mutegroups[p] = int(g)
    for item in a.mute:
        spec, _, g = item.partition("=")
        for p in parse_pad_spec(spec):
            mutegroups[p] = int(g)
    if any(not 0 <= g <= 32 for g in mutegroups.values()):
        ap.error(msg("err_choke"))

    if not pads:
        ap.error(msg("err_no_pads"))
    tp = Path(template_path).expanduser() if template_path else None
    if tp is None:
        template = default_template()
    elif not tp.is_file():
        bases = [Path(__file__).resolve().parent]
        if a.config:
            bases.insert(0, Path(a.config).expanduser().resolve().parent)
        for b in bases:
            if (b / tp).is_file():
                tp = b / tp
                break
        else:
            sys.exit(msg("err_tpl", tpl=template_path, cwd=Path.cwd()))
    if tp is not None:
        template = tp.read_text(encoding="utf-8")
    max_pad = len(INSTR_RE.findall(template))
    bad = [p for p in pads if not 1 <= p <= max_pad]
    if bad:
        ap.error(msg("err_range", max=max_pad, bad=bad))

    try:
        generate_kits(template, output, n_kits, name_pat, pads, clear_others=clear_others,
                      recursive=recursive, hardlink=hardlink, seed=seed,
                      mutegroups=mutegroups or None, match_key=match_key,
                      pad_numbering=pad_numbering, flat_output=flat_output,
                      warp_bpm=warp_bpm, transpose_key=transpose_key, pad_volume_db=pad_volume_db)
    except FileNotFoundError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
