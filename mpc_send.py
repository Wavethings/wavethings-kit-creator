# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Wavethings
"""
Send generated kits to an MPC over the network (SFTP), so there is no need to put the MPC in
controller mode.

The MPC (firmware 3.10.1 or later) runs an SSH server while its Developer Mode is on
(Preferences > Enhancements, then Shift+Menu). Root logs in with no password. Its drives are
mounted under /media (internal storage and any SD card / USB drive), and everything written there
is visible in the MPC's Browser.

Needs the `paramiko` package (the only optional dependency; the rest of the app uses the standard
library). Nothing already on the MPC is ever overwritten or deleted.
"""
import posixpath, re, socket, stat
from pathlib import Path

import mpc_kit_creator as kc

MEDIA = "/media"
HOST_RE = re.compile(r"^(?!-)[A-Za-z0-9.\-]{1,253}$")


class SendError(Exception):
    """A failure with a code that has a translated message (kc.MSG "mpc_err_<code>")."""
    def __init__(self, code, detail=""):
        super().__init__(code)
        self.code, self.detail = code, detail

    def text(self):
        return kc.msg("mpc_err_" + self.code, why=self.detail)


def valid_host(host):
    return bool(HOST_RE.match((host or "").strip()))


def clean_drive(name):
    """A drive name as listed under /media: one path component, nothing else."""
    name = str(name or "").strip()
    return name if name and name not in (".", "..") and "/" not in name and "\\" not in name and len(name) < 100 else ""


def clean_dest(path):
    """The folder on the drive, as a list of safe path components ('Kits', 'My/Kits' -> ['My', 'Kits']).
    Empty parts, '.' and '..' are dropped so nothing can point outside the drive."""
    parts = []
    for p in re.split(r"[\\/]+", str(path or "")):
        p = re.sub(r"[\x00-\x1f:*?\"<>|]", "", p).strip()
        if p and p not in (".", ".."):
            parts.append(p[:100])
    return parts[:8]


def connect(host, port=22, user="root", timeout=10):
    """Returns (transport, sftp). The MPC accepts root with an empty password (or none at all)."""
    host = (host or "").strip()
    if not valid_host(host):
        raise SendError("host")
    try:
        import paramiko
    except ImportError:
        raise SendError("nolib")
    try:
        sock = socket.create_connection((host, port), timeout=timeout)
    except socket.gaierror:
        raise SendError("host")
    except OSError as e:                       # timeout, refused, no route
        raise SendError("unreachable", e.strerror or str(e))
    transport = paramiko.Transport(sock)
    try:
        transport.start_client(timeout=timeout)
        try:
            transport.auth_none(user)
        except paramiko.BadAuthenticationType as e:
            if "password" not in (e.allowed_types or []):
                raise
            transport.auth_password(user, "")
        if not transport.is_authenticated():
            raise paramiko.AuthenticationException()
        return transport, paramiko.SFTPClient.from_transport(transport)
    except (paramiko.AuthenticationException, paramiko.BadAuthenticationType):
        transport.close()
        raise SendError("auth")
    except (paramiko.SSHException, EOFError, OSError) as e:
        transport.close()
        raise SendError("other", str(e))


def list_drives(sftp):
    try:
        entries = sftp.listdir_attr(MEDIA)
    except IOError:
        raise SendError("nodrive")
    names = sorted(e.filename for e in entries
                   if not e.filename.startswith(".") and (stat.S_ISDIR(e.st_mode or 0) or stat.S_ISLNK(e.st_mode or 0)))
    if not names:
        raise SendError("nodrive")
    return names


def _stat(sftp, path):
    try:
        return sftp.stat(path)
    except IOError:
        return None


def _makedirs(sftp, path):
    cur = ""
    for part in [p for p in path.split("/") if p]:
        cur += "/" + part
        if _stat(sftp, cur) is None:
            sftp.mkdir(cur)


def _put(sftp, local, remote):
    """Upload to a temporary name, then rename, so an interrupted transfer never leaves a
    half-written file under the real name."""
    tmp = remote + ".part"
    sftp.put(str(local), tmp)
    try:
        sftp.posix_rename(tmp, remote)
    except (IOError, AttributeError):
        sftp.rename(tmp, remote)


def send_kits(sftp, kits, drive, dest, flat=False, log=print, progress=None):
    """Uploads the kits returned by kc.generate_kits to /media/<drive>/<dest>/. Without `flat`,
    each kit goes in its own folder; with it, the .xpm and the samples go straight into <dest>.
    A kit is only skipped, never overwritten: it counts as already there when its .xpm exists
    (the .xpm is uploaded last, so an interrupted kit is completed next time), and in flat mode
    also when a sample with the same name but another size is there. Returns (sent, skipped)."""
    drive = clean_drive(drive)
    if not drive:
        raise SendError("nodrive")
    if drive not in list_drives(sftp):
        raise SendError("nodrive")
    root = posixpath.join(MEDIA, drive, *clean_dest(dest))
    _makedirs(sftp, root)
    log(kc.msg("mpc_sending", drive=drive, dest=root[len(MEDIA) + 1 + len(drive):].strip("/") or "/"))
    sent = skipped = 0
    for i, kit in enumerate(kits):
        name = kit["name"]
        base = root if flat else posixpath.join(root, name)
        files = [(p, posixpath.join(base, p.name)) for p in kit["files"]]
        xpm = (kit["xpm"], posixpath.join(base, kit["xpm"].name))
        if _stat(sftp, xpm[1]) is not None:
            log(kc.msg("mpc_kit_exists", name=name))
            skipped += 1
        else:
            clash = next((r for p, r in files if (s := _stat(sftp, r)) is not None and s.st_size != p.stat().st_size), None)
            if flat and clash:
                log(kc.msg("mpc_kit_clash", name=name, file=posixpath.basename(clash)))
                skipped += 1
            else:
                if not flat:
                    _makedirs(sftp, base)
                size = 0
                for p, r in files + [xpm]:
                    s = _stat(sftp, r)
                    if s is None or s.st_size != p.stat().st_size:     # shared samples in flat mode are sent once
                        _put(sftp, p, r)
                    size += p.stat().st_size
                log(kc.msg("mpc_kit_sent", name=name, files=len(files) + 1, mb=size / 1048576))
                sent += 1
        if progress:
            progress(i + 1, len(kits))
    log(kc.msg("mpc_summary", sent=sent, skipped=skipped))
    return sent, skipped
