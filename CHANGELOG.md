# Changelog

All notable changes to this project are documented here. Format based on
[Keep a Changelog](https://keepachangelog.com/), versions follow [Semantic Versioning](https://semver.org/).

## [1.19.0] - 2026-12-27

### Added
- **Drag a pad onto another to move it.** If the other pad already has something, the two swap places.
  Everything that belongs to a pad goes with it: its folders, keywords, choke, lock and listened sample.
  Dropping a pad on a bank tab sends it to the same position in that bank.

### Fixed
- **A kit name with no number now numbers the kits by itself.** Typing just "Trance" in the Name box used to
  give every kit the same name, so only one was made (and a second run could get stuck). Now you get
  `Trance 001`, `Trance 002`, ... without any symbol. One kit keeps its name exactly as typed, and if it
  already exists the number is added so nothing is overwritten. An empty name or one with stray braces no
  longer fails. The Name box shows an example.
- `Compilar en Mac.command` failed at the signing step when the project was inside Documents (macOS adds
  Finder attributes that `codesign` refuses). It now clears them before signing and checks the signature.

## [1.18.0] - 2026-12-14

### Changed
- **Presets now remember the kit options** along with the folders, pad assignments and chokes: volume (dB),
  level matching, Warp, key matching and transpose, sample numbering and one folder per kit. This makes it
  easy to keep, for example, a preset for Logic's Drum Machine Designer (numbered samples, one folder per
  kit). Not stored, because they depend on the computer or the day: output folder, number of kits, kit
  names and the MPC address. Presets saved before 1.18.0 have no options, so loading one leaves your
  current options as they are.

## [1.17.0] - 2026-11-25

### Added
- **Send kits to the MPC over wifi** (new "Send to the MPC" panel in the Output column), so the MPC no
  longer has to be put in controller mode. The kits are uploaded over SFTP to a drive and folder of your
  choice (for example a `Kits` folder on the internal drive or the SD card) and load from the MPC's
  Browser like any other `.xpm`. Press "Test connection" to list the MPC's drives; the choice is
  remembered. Send after generating, or tick "Send automatically after generating".
  - Needs MPC firmware 3.10.1 or later with **Developer Mode** on (Preferences > Enhancements). It is an
    experimental, official-but-unsupported mode: only use it on a network you trust.
  - Needs the optional `paramiko` package (`pip install paramiko`; the standalone apps include it). The
    rest of the app still needs nothing.
  - Nothing on the MPC is ever overwritten: a kit that is already there is skipped, files are uploaded
    under a temporary name and renamed when complete, and an interrupted kit is finished next time.
  - Not tested on a real MPC yet: if "Test connection" lists the wrong folders, please report the MPC
    model and firmware.
- `generate_kits` now returns the list of kits it created.

## [1.16.0] - 2026-11-08

### Changed
- **New interface design.** Three columns (Folders · Pads · Output), a header with the theme (Dark,
  Light, Classic MPC, with the colors of the new design) and language switches, a status bar at the
  bottom, and Options, keyword groups and the color palette as windows. Presets now sit at the top of
  the Folders column. Everything that worked in 1.15.x is still there.
- **Choke is now set on each pad** (a selector on every assigned pad, 1-32 or none). The choke selector
  on the folder list is gone. States and presets saved with a folder choke are converted when loaded:
  the folder's choke moves onto each of its pads, unless the pad already had its own.
- Play and lock buttons are on every assigned pad: pressing either picks a sample first when the pad
  has no preview yet.
- Options: the long-sample note and the choke/hard-link/key texts were rewritten to say exactly what
  the app does. **Long samples are never cut** (any sample over 300,000 frames gets its real end) is
  always on, with or without Warp, so it is shown as a note, not as a checkbox. The text that said
  Warp was needed for that was wrong.
- Fonts: the design's Inter / Space Grotesk / JetBrains Mono are used when installed; otherwise the
  system fonts. Nothing is loaded from the internet.

### Fixed
- CI: the tests job failed on Python 3.9 because `ubuntu-latest` is now Ubuntu 26.04, which has no 3.9. The Linux job is pinned to `ubuntu-24.04`, and `checkout`/`setup-python` were updated to their Node 24 versions.
- Presets did not store which folders were marked "Pack", so a Pack folder came back as a normal one
  after loading a preset. They are stored now.

## [1.15.1] - 2026-10-24

### Fixed
- **The dB values were doubled on the MPC.** A "-6 dB" default pad volume showed -12 dB on a real MPC. The
  MPC's volume scale is not plain amplitude: its Volume value follows `10 ** (dB / 40)` (0.707946 = 0 dB,
  1.0 = +6 dB, 0.354813 = -12 dB). The default pad volume and the level matching now use that scale, so
  -6 dB shows -6 dB (Volume 0.501187) and the +3 dB boost limit really is +3 dB. Kits generated with
  1.14.0 - 1.15.0 and a non-zero volume or level matching are twice as quiet as intended: regenerate them.

## [1.15.0] - 2026-10-24

### Added
- **Preview kit: listen, re-roll, lock.** "🎲 Preview kit" picks a sample for every assigned pad, as a
  generated kit would, and shows its name on the pad. Each pad gets ▶ (listen — a transposed sample
  plays already pitched; AIFF files are converted on the fly), 🎲 (pick another sample for that pad
  only) and 🔒/🔓. A **locked** pad keeps that exact sample in every kit you generate while the others
  stay random, so you can search for combinations around a few sounds; "Lock all" + 1 kit exports
  exactly the kit you heard. Changing a pad's assignment drops its preview and lock.
- **Pad layout templates.** A layout puts a keyword group on each of the 16 pads of a bank, with the
  hi-hat chokes, for the selected Pack folder — switch to another pack and apply it again instead of
  starting over. Built in: Drum kit, Drums + synths, Melodic palette and Loops; "Save bank…" stores your
  own (group names and chokes, independent of any folder).
- **Even out pad volumes** (Options > Samples): measures each sample's loudest 100 ms and corrects
  the pad volumes toward the kit's median, within -9 dB / +3 dB, on top of the default pad volume.
- **Your settings are remembered.** Language, theme and every option (default volume, Warp, key,
  transposition, level matching, one folder, linking, numbering, kits, name pattern, template and
  output folder) now survive a restart. Folders, pad assignments and locks still start from scratch.

### Changed
- Keyword matching is much faster (a 2,700-sample pack: from about 4 s per group to under 1 s for all
  groups together, then instant), which also makes the interface start quicker with big packs.

## [1.14.0] - 2026-10-23

### Added
- **Default pad volume** (Options > Samples): 0 dB (unchanged) down to -6 dB in 1 dB steps, applied to
  every assigned pad on top of the pad's own volume (0 dB on an MPC pad is a Volume of 0.707946, so
  -6 dB gives 0.354813 — **wrong, see 1.15.1**). Samples straight from a pack are usually mastered hot. Command line:
  `--volume -6` (0 to -24), config `"pad_volume_db"`. Empty pads and the layer's own volume are untouched.

### Fixed
- **Transposition now follows the key written in the file name.** A "Bm" sample taken to a kit in
  E rose only 2 semitones (the old rule treated a minor key as its relative major: Bm = D, D to E = +2).
  Now only the root note in the name counts, whatever the mode: B to E = **+5**; "Am" to C = +3; "D" to
  C = -2 (always the shortest way, -6..+5). The sample's own embedded key information is ignored.

## [1.13.0] - 2026-10-22

### Changed
- **Warp now works on loops, not on numbers in the name.** Every loop gets Warp switched on — a sample
  is a loop when its name or a parent folder says "loop", or when its pad uses a keyword group that
  asks for loops (Loop, Loop Drums, Loop Bass ...). The pad's tempo is the one in the name ("128bpm", or
  a bare number like `DPT_A#_138_Bass_Loop` when it agrees with the loop's length); if there is none,
  it is estimated from the loop's length (whole 4/4 bars, 90-180 BPM). One-shots are never warped,
  even with "bpm" in the name. The log counts the loops warped and the ones where no tempo could be found.
- **Key transposition now draws from every key.** Before, samples already in the kit's key were
  preferred, so in a large pack almost nothing ever needed transposing. Now samples are chosen at
  random from all keys and each one is pitched to the kit's key; the log lists every transposed pad
  with its shift (e.g. `Transposed to C (pad, semitones): 3 (-2), 7 (+5)`). The option is now called
  "Give each kit one key" with "Transpose samples in other keys ... instead of skipping them".
- **All options moved to their own window** ("⚙ Options…", under Output), grouped as Samples, Key and
  Output. A one-line summary of the active options stays next to the button.

## [1.12.0] - 2026-10-22

### Fixed
- **Long loops were cut off.** The templates mark every sample's end at 300000 frames (about 6.8 s at
  44.1 kHz), so longer loops stopped early. A sample longer than that now gets its end set to its
  real length (`SliceEnd`/`SampleEnd`), read from the .wav/.aif header (any WAV format). Shorter
  samples keep the template values untouched.

### Added
- **Warp for samples with a tempo in the name** (on by default; checkbox "Warp samples with a tempo
  (BPM) in their name"). "Loop_128bpm", "BPM 140 - Pad" or "Drums 174 BPM" switch Warp on for that pad
  with that tempo, so it follows the project's tempo. A bare number ("122-Kick") is never taken for a
  tempo (valid range 50-220), and a tempo that only the parent folder states counts only for long
  samples, never one-shots. Command line: `--no-warp`, config `"warp_bpm": false`.
- **Transpose to the kit's key** (with "Filter by key"): a sample in another key is no longer
  skipped but pitched to the kit's key through its coarse tune, shortest way (-6..+5 semitones).
  Samples already in the key are preferred, a minor key counts as its relative major (Am = C), and
  only pads where the key filter applies are touched (never drums). Command line: `--transpose`,
  config `"transpose_key": true`.

## [1.11.0] - 2026-10-22

### Added
- **Choke per pad.** Each pad now has a small "C" badge (always on pads linked to a Pack folder) that
  opens a picker: follow the folder's choke (as before), "No choke", or 1–32. Pads with the same
  number cut each other off — e.g. Closed Hihat and Open Hihat pads taken from one sample pack. A
  choke set on a pad wins over its folder's. It is saved in presets, copied with "Copy bank" and
  forgotten when the pad is emptied.

## [1.10.2] - 2026-10-22

### Changed
- Keyword-group editor: groups are now reordered by **dragging** the ⠿ handle (the list scrolls
  by itself near the edges). Keyboard: focus the handle and press Alt+↑ / Alt+↓.

## [1.10.1] - 2026-10-22

### Fixed
- "Link samples instead of copying" silently fell back to copying whenever linking wasn't possible,
  so it looked like it did nothing. Links (hard links) only work when the samples and the output
  folder are on the **same drive/volume** and the format supports them (not exFAT/FAT or network
  shares). The log now says so once, with the system's reason, and ends with
  "Samples: N linked, M copied". The option's label says "same drive only". An existing file in the
  destination is replaced instead of making the link fail.

## [1.10.0] - 2026-10-21

### Added
- **Keyword-group editor inside the app**: "✎ Edit keyword groups" opens a window to add, rename,
  reorder and delete groups and edit their keywords (`-exclude`, `+require`) without leaving the
  program. It can count how many samples each group finds in any of your Pack folders while you
  type, before saving. A renamed group keeps its pad assignments and color; deleting a group that
  pads use asks first. "Restore defaults" keeps your file as `keyword_groups.txt.bak`, and "Open as
  text file" is still there.
- **Three themes** — Dark, Light and **Classic MPC** (cream case, dark faceplate header, red accent,
  LCD-green fields) — chosen from the header and remembered between launches (like the language).
  By default it follows the system's light/dark setting.

### Changed
- **New pad look**: pads have volume — glossy top, shaded bottom, drop shadow — and press down when
  clicked. Text on very light pad colors switches to dark so it stays readable.
- The interface now draws immediately at startup and fills in sample counts as the folders are
  scanned, instead of staying blank until the last folder finished.

## [1.9.5] - 2026-10-11

### Fixed
- The automated tests failed on Windows (three problems in the tests themselves, not in the app):
  paths were compared with Linux-style slashes, a test deleted Windows' real `os.startfile`, and
  command-line output was read as UTF-8 while Windows pipes use another code page. Also, the command
  line no longer crashes if the console can't display a character (it prints a replacement).

## [1.9.4] - 2026-10-11

### Added
- **Standalone desktop app for macOS (Apple Silicon) and Windows** (`desktop/app.py`): its own window
  instead of a browser tab, no Python needed, with the system's native folder/file pickers. Built
  on GitHub's macOS and Windows machines by `.github/workflows/build-apps.yml` and attached to every
  release as `Wavethings-Kit-Creator-macOS.zip` / `Wavethings-Kit-Creator-Windows.zip`. The workflow
  checks each built app before publishing it. `requirements-desktop.txt` lists what it needs.
- **"↻ Rescan" button** next to the folder list.

### Changed
- **Every launch starts from scratch**: no folders or pad assignments from the previous session,
  so you pick a preset or add folders. Only the language is remembered; presets, keyword groups
  and colors are kept. Reloading the page during a session still keeps that session's work.
- The color dot of keyword pads moved to the pad's top-right corner (it no longer squeezes the
  group name) and has a white border with a dark outline, so it stands out on any pad color.
- Questions and messages (preset name, confirmations) are now shown in the app's own dialogs
  instead of the browser's, which don't work in every window.

### Fixed
- **Folders that stayed unread until the app was restarted**: folders are now scanned again
  automatically when you come back to the window (and before generating), and the Rescan button
  does it on demand. A scan that fails or finds an unmounted/slow drive empty is retried and no
  longer breaks the page's start-up.

## [1.9.3] - 2026-10-10

### Changed
- **The color palette is now the MPC's own**: the 25 pad colors taken from a real kit saved by the
  MPC 3.x software (red, orange, amber, gold, lime, greens, cyan, blues, violet, magenta, pink…),
  in the MPC's order, replacing the estimated colors. The MPC 3.x software stores 8-bit
  channels and the classic `.xpm` format uses 7-bit ones, so each channel is halved (red
  `0xFF0000` becomes `0x7F0000`, which matches the classic value). The petrol blue of the
  classic MPC 2.x kits stays. No swatch is marked as estimated any more.
- **"Import colors from an .xpm"** also reads `.xpm` files saved by the MPC 3.x software (a
  compressed JSON document), not just the classic XML ones.

## [1.9.2] - 2026-10-10

### Added
- **All kits and samples in one folder** (checkbox "All kits and samples in one folder", `--flat`
  on the command line, `"flat_output": true` in the config). Instead of a subfolder per kit,
  every `.xpm` and all samples go straight into the output folder, which is easier to browse
  on the MPC (its file browser can filter to show only kits). A sample already there with
  identical content is shared by the kits; a different file with the same name is stored as
  `name_2`, `name_3`…; nothing existing is ever overwritten, so later batches simply add kits.
- **Exclusion keywords**: a keyword starting with `-` (e.g. `-loop`, `-open`) keeps matching
  samples out of a group.
- **Required keywords**: a keyword starting with `+` must be present in the path (`Loop Bass:
  +loop, bass, sub` = loops that also say bass or sub).
- **Subgroups** in the default groups. Melodic is split into Bass, Lead, Pluck, Chord, Stab, Pad,
  Arp, Keys and Acid, and loops into Loop Drums, Loop Bass, Loop Synth, Loop Vocal and Loop FX,
  based on how the two example packs organize their folders. The broad groups (Melodic, Loop)
  still contain their subgroups. Other new groups: FX, Fill, Vocal and Loop.

### Changed
- **Keyword matching is tuned for real sample packs**, which are sorted into folders by role
  (and usually keep loops apart from one-shots). Folder names and file names are now judged
  separately: a folder named after a group is a strong signal ("Drum - Kick - One Shots/…"), a
  file name that names a group wins unless folder and name point elsewhere, and a sample that
  clearly belongs to another group is not shared with this one ("Hats/Open Hat 1" is not a
  closed hihat; a Kick named "Snaplow" is not a snare). Short keywords still match only as
  whole words. Tested on two real packs.
- The key filter only narrows a pad whose samples are mostly tonal (at least half carry a key).
- The default `keyword_groups.txt` has the new groups and exclusions. A file you never edited
  is upgraded automatically (the old one is saved as `keyword_groups.txt.bak`); an edited file
  is left as it is.

## [1.9.1] - 2026-09-28

### Fixed
- **A pad set to a keyword group could end up with an unrelated sample** (a chord on a Snare
  pad). Causes, all fixed:
  - When a group matched nothing in the pack, the pad was filled with *any* sample of the pack.
    It is now left **empty** and reported in the log.
  - A group name that isn't in `keyword_groups.txt` (renamed or deleted) silently used the whole
    pack. It is now skipped, with a warning.
  - The key filter treated a whole pack as "tonal" and could empty its drum pads (which carry no
    key), triggering the fallback above. It now applies per pad: only pads whose matching
    samples carry a key are limited to it. If a melodic pad has nothing in the chosen key it uses
    another key instead of staying empty.
  - Keywords of one or two letters (`sd`, `cp`, `bd`, `hh`) matched inside unrelated words
    ("Subdued" contains "bd"); they now only match as whole words. Longer keywords still match
    anywhere, and now also across separators and camelCase ("Bass_Drum", "HiHat").

### Added
- Each option in a pad's group dropdown shows how many samples of that pack it matches, e.g.
  "Snare (12)", with a ⚠ when it's 0, so a group that finds nothing is visible before generating.

## [1.9.0] - 2026-09-28

### Fixed
- **Pack/keyword filtering could silently ignore subfolders and pick random samples instead.**
  A folder used with a keyword group (or the key filter) is now always scanned recursively,
  regardless of the "include subfolders" setting — matching by subfolder name (how most packs
  are organized) only works if those subfolders actually get scanned. Previously, with that
  setting off, a pack with any loose files at its top level would find no keyword matches there,
  trigger the no-match fallback, and quietly pick from those loose files instead — looking like
  the filter wasn't working at all.

### Added
- **Number samples by pad**, a new option (checkbox in the interface, `--pad-numbering` on the
  command line) that prefixes every output sample with its pad number (e.g. "001_Kick.wav").
  Sorting the kit folder by name then also sorts it by pad, which is what lets samplers with no
  `.xpm` support of their own — Maschine, Battery, several hardware samplers — import a kit too:
  select a bank's 16 files together and drop them onto the sampler's first pad, and it typically
  auto-assigns one file per pad from there, in that order.

## [1.8.0] - 2026-09-28

### Added
- **Colors by keyword group**: click the small dot next to a pad's group dropdown to give that
  group (e.g. "Kick") its own color, used on every pad set to it, wherever it's assigned —
  instead of always matching the folder's color. Stored in `group_colors.json`, next to
  `keyword_groups.txt`. A pad with no color override keeps using its folder's color, as before.
- **"✎ Edit keyword groups" button**, under the folder list, opens `keyword_groups.txt` directly
  in a text editor (TextEdit on macOS) without having to find it in Finder — the file is
  created first if it doesn't exist yet. Also shows how many groups are currently loaded.

## [1.7.0] - 2026-09-28

### Changed
- **Pack / keyword mode now uses named groups picked from a dropdown**, instead of typing
  keywords by hand on each pad. A pad linked to a Pack folder shows a small dropdown listing
  the groups, each a named set of synonyms (e.g. "Kick: kick, kek, kik, bd"). The groups
  themselves live in a plain-text file, `keyword_groups.txt`, in the app's settings folder —
  edit it in any text editor and reload the page; existing pad assignments pick up the edit
  automatically, since each pad stores the group's name rather than a copy of its keywords.
  Ships with a starting set of 7 groups (Kick, Snare, Clap, Closed Hihat, Open Hihat,
  Percusion, Melodic), created the first time the file is needed.
- Removed the free-text keyword prompt and the "auto-map with default keywords" button from
  1.5.0; assigning a pad to a Pack folder now works exactly like an ordinary folder (click to
  link/unlink), with the dropdown appearing once it's linked.

## [1.6.0] - 2026-09-28

### Removed
- The standalone desktop app (`desktop/app.py`, PyInstaller, pywebview, `build-apps.yml`) added
  in 1.4.0. Back to a single, simpler way to run it outside the command line: the browser-based
  interface (`kit_creator_gui.py`), plus the lightweight macOS `.app` wrapper (`build_app.py`)
  that already opens it in the browser with zero extra dependencies.

## [1.5.0] - 2026-09-28

### Added
- **Pack / keyword mode**: mark a folder as a "Pack" and, instead of dragging the whole folder
  onto one pad, assign pads by keyword — each pad only picks samples whose path (file or
  subfolder name) contains one of its keywords. Comes with a default keyword set for a classic
  16-pad drum layout ("🔑 Auto-map with default keywords"), fully editable per pad. Works
  alongside ordinary folders and the key filter on the very same pad.

## [1.4.0] - 2026-09-28

### Added
- **Standalone desktop app** (`desktop/app.py`, built with PyInstaller + pywebview): a real
  "Wavethings Kit Creator.app" for macOS and "Wavethings Kit Creator.exe" for Windows, each a
  single native window with no visible browser. Built automatically on GitHub's own macOS and
  Windows machines by `.github/workflows/build-apps.yml` whenever a release is published, and
  attached to that release — no Python installation needed to run it.
- `requirements-desktop.txt`, `desktop/wavethings.spec` and `scripts/make_desktop_icons.py` to
  build it (either locally or, normally, via that workflow).

### Changed
- `kit_creator_gui.py` now exposes `start_server()` so the desktop app can reuse the exact same
  server the browser-based interface uses, instead of duplicating it.

## [1.3.0] - 2026-09-28

### Added
- **Filter by key**: detects the root note in sample file names (e.g. "Bass_C1", "Synth_Dm",
  "Lead - F#3") and, when enabled, keeps every kit's tonal samples in the same key — fixed or
  random per kit. Folders without a detected key (drums, for example) are never filtered.
  Folder cards show a 🎵 badge with the keys found. The kit name pattern can include "{key}".
  Also available from the command line with `--match-key`.

## [1.2.1] - 2026-09-28

### Fixed
- A long folder name (e.g. "Drum - Hat Closed - One Shot") could stretch its whole pad column
  and push the grid past its panel, because CSS Grid never shrinks a column below its content's
  natural width by default. Pad names are now always truncated to a fixed-size grid.

## [1.2.0] - 2026-09-28

### Added
- **Presets**: save and load named setups (folders, pad assignments, choke groups and colors).

### Changed
- Settings and presets are now always stored in the per-user folder (macOS `~/Library/Application Support/Wavethings Kit Creator/`,
  Windows `%APPDATA%\Wavethings Kit Creator\`, Linux `~/.config/Wavethings Kit Creator/`), also when running from the Terminal, so
  personal folder paths never end up inside the project folder. Existing settings are copied automatically.

## [1.1.0] - 2026-09-28

### Added
- "Clear all" button to remove every folder (and its pad assignments) at once, with a confirmation.

## [1.0.0] - 2026-09-28

First public release as **Wavethings Kit Creator**.

### Added
- Generate classic-format MPC `.xpm` drum kits from folders of samples (one or several folders per pad).
- Browser-based interface with 8 banks (128 pads), bank copy, mix mode and diagonal color stripes for mixed pads.
- Mute groups (choke) and pad colors per folder, with a calibratable color palette.
- Built-in empty template, or bring your own `.xpm`.
- Add many folders at once (multi-select or all subfolders of a parent folder).
- macOS app builder (`build_app.py`) with icon; the app quits when the browser tab is closed.
- English / Español interface and command-line messages.
- Command-line tool and JSON configuration file.
- Automated tests (`python3 -m unittest discover -s tests`).
