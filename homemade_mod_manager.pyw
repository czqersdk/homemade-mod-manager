"""Cyberpunk 2077 mod manager (CustomTkinter). See README.md."""
import base64
import ctypes
import ctypes.wintypes
import hashlib
import html
import http.server
import io
import json
import lzma
import os
import queue
import re
import secrets
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
import winreg
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

FROZEN = bool(getattr(sys, "frozen", False))  # running as the .exe
if FROZEN:
    # A browser opened from here passes these on when it starts the app for a link. The app would
    # then look for its files in this window's temporary folder, which is gone once it closes.
    for _name in [n for n in os.environ if n.startswith("_PYI_")]:
        del os.environ[_name]
    os.environ["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
PROGRAM = Path(sys.executable if FROZEN else __file__).resolve()


def data_folder():
    """The script keeps its files next to itself. The .exe is often run from Downloads, so it uses
    AppData, unless a mod list is already next to it."""
    if not FROZEN or (PROGRAM.parent / "installed.json").is_file():
        return PROGRAM.parent
    return Path(os.environ.get("LOCALAPPDATA") or Path.home(), "HomemadeModManager")


APP_DIR = data_folder()
SETTINGS_FILE = APP_DIR / "settings.json"
LOG_FILE = APP_DIR / "installed.json"
BACKUP_DIR = APP_DIR / "backups"
DISABLED_DIR = APP_DIR / "turned_off"
CACHE_DIR = APP_DIR / "cache"
LINKS_DIR = APP_DIR / "links"
LOGIN_FILE = APP_DIR / "nexus_login.json"
GAMES_FILE = APP_DIR / "games.json"
VERSION = "3.3"
APP_NAME = "Homemade Mod Manager"

NEW = "New"
INSTALLED = "Installed"
NOT_MOD = "Not a mod for this game"
MANUAL = "Needs manual install"

ARCHIVE_EXTS = {".zip", ".rar", ".7z"}
NO_WINDOW = 0x08000000

# ---------------------------------------------------------------- layout rules

# A path starting with one of these (at any depth) shows where the mod's root is.
MARKERS = [("archive", "pc", "mod"), ("bin", "x64"), ("r6", "scripts"), ("r6", "tweaks"),
           ("r6", "input"), ("r6", "config"), ("r6", "cache"), ("red4ext",),
           ("engine", "config"), ("engine", "tools")]
GAME_TOPS = {"archive", "bin", "r6", "red4ext", "engine", "mods"}
MOD_FILE_EXTS = {".archive", ".reds", ".xl", ".tweak"}
DOC_EXTS = {".txt", ".md", ".pdf", ".rtf", ".doc", ".docx", ".html", ".htm", ".url",
            ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
JUNK_NAMES = {"desktop.ini", "thumbs.db", ".ds_store"}
MAX_FOLDER_FILES = 20000  # bigger folders in the watch folder are not mods
LOOSE_TARGET = "archive/pc/mod"  # .archive files without folders can go here, if the user agrees
DOC_NAMES = {"license", "readme", "changelog", "credits"}

# Standard folders that are kept even when empty: mods and frameworks expect them.
KEEP_DIRS = {"garrysmod", "garrysmod/addons", "garrysmod/lua", "garrysmod/lua/bin",
             "archive", "archive/pc", "archive/pc/content", "archive/pc/ep1", "archive/pc/mod",
             "bin", "bin/x64", "bin/x64/plugins", "bin/x64/plugins/cyber_engine_tweaks",
             "bin/x64/plugins/cyber_engine_tweaks/mods", "engine", "engine/config",
             "engine/tools", "mods", "r6", "r6/cache", "r6/config", "r6/input", "r6/logs",
             "r6/scripts", "r6/tweaks", "red4ext", "red4ext/logs", "red4ext/plugins",
             "tools", "epic", "vc"}
# Places searched for empty folders after an install.
SWEEP_DIRS = ["archive/pc/mod", "mods", "r6/scripts", "r6/tweaks", "red4ext/plugins",
              "bin/x64/plugins/cyber_engine_tweaks/mods"]


class InstallError(Exception):
    """A problem that is explained to the user without a traceback."""


class Layout:
    def __init__(self, status, reason="", files=None, ignored=None, options=None):
        self.status = status
        self.reason = reason
        self.files = files or []      # [(path in archive, path in game folder)]
        self.ignored = ignored or []  # readmes and pictures that are not copied
        self.options = options or []  # versions the user can choose from


def is_doc(parts):
    name = parts[-1].lower()
    return os.path.splitext(name)[1] in DOC_EXTS or name in DOC_NAMES


def marker_at(parts):
    """Index where a Cyberpunk folder starts in this path, plus its name, or None."""
    low = [p.lower() for p in parts]
    for i in range(len(low) - 1):
        for marker in MARKERS:
            end = i + len(marker)
            if tuple(low[i:end]) == marker and len(low) > end:
                return i, marker[0]
        if low[i] == "mods" and len(low) == i + 3 and low[i + 2] == "info.json":
            return i, "mods"
    return None


def analyse(names, pick=None):
    """Decide from a list of file paths whether and where this mod installs.

    pick is one of Layout.options: the version or target folder the user chose.
    """
    paths = []
    for name in names:
        parts = [p for p in name.replace("\\", "/").split("/") if p not in ("", ".")]
        if not parts:
            continue
        if ".." in parts or ":" in parts[0]:
            return Layout(MANUAL, "archive contains unsafe paths")
        if parts[-1].lower() not in JUNK_NAMES and parts[0] != "__MACOSX":
            paths.append(parts)

    if pick and pick != LOOSE_TARGET:
        chosen = pick.lower().split("/")
        paths = [p for p in paths if [x.lower() for x in p[:len(chosen)]] == chosen]
    found = [(parts, marker_at(parts)) for parts in paths]
    found = [(parts, hit) for parts, hit in found if hit]
    if not found:
        if not any(os.path.splitext(p[-1])[1].lower() in MOD_FILE_EXTS for p in paths):
            return Layout(NOT_MOD)
        loose = [p for p in paths if not is_doc(p)]
        simple = (all(os.path.splitext(p[-1])[1].lower() in (".archive", ".xl") for p in loose)
                  and len({p[-1].lower() for p in loose}) == len(loose))
        if simple and pick == LOOSE_TARGET:
            return Layout(NEW, "", [("/".join(p), f"{LOOSE_TARGET}/{p[-1]}") for p in loose],
                          ["/".join(p) for p in paths if is_doc(p)])
        return Layout(MANUAL, "has Cyberpunk mod files, but not inside game folders"
                      + (", install it to confirm where they go" if simple else ""),
                      options=[LOOSE_TARGET] if simple else None)

    if any("fomod" in (x.lower() for x in p[:-1]) for p in paths):
        return Layout(MANUAL, "uses a FOMOD installer with options to choose from")

    depth = min(hit[0] for _, hit in found)
    roots = {tuple(x.lower() for x in parts[:depth]): "/".join(parts[:depth])
             for parts, hit in found if hit[0] == depth}
    if len(roots) > 1:
        return Layout(MANUAL, "contains several versions, install it to pick one",
                      options=sorted(roots.values()))
    root = next(iter(roots))

    files, ignored, unknown = [], [], []
    for parts in paths:
        inside = tuple(x.lower() for x in parts[:depth]) == root and len(parts) > depth + 1
        if inside and parts[depth].lower() in GAME_TOPS:
            files.append(("/".join(parts), "/".join(parts[depth:])))
        elif is_doc(parts):
            ignored.append("/".join(parts))
        else:
            unknown.append("/".join(parts))
    if unknown:
        if {hit[1] for _, hit in found} == {"engine"}:
            return Layout(NOT_MOD)  # Unreal games also ship Engine/Config
        return Layout(MANUAL, f"not sure where this goes: {unknown[0]}")
    for _, rel in files:
        low = rel.lower()
        if low.startswith("bin/x64/") and low.count("/") == 2 and low.endswith(".exe"):
            return Layout(MANUAL, f"contains a program in the game's bin folder: {rel}")
    return Layout(NEW, "", files, ignored)


def parse_name(name):
    """Title and Nexus details from a file name as Nexus Mods writes it."""
    stem = re.sub(r" \(folder\)$", "", name)
    stem = re.sub(r"\.(zip|rar|7z)$", "", stem, flags=re.I)
    stem = re.sub(r" \(\d+\)$", "", stem)  # "(1)" from downloading it twice
    date = r"(\d{4}-\d\d-\d\dT\d\d-\d\dZ)(?: \S+)?"
    m = (re.fullmatch(r"(.+) (\d{1,7}) (\S+) " + date, stem)
         or re.fullmatch(r"(.+?) (\d{1,7}) (.+) " + date, stem))
    if m:
        stamp = datetime.strptime(m[4] + "+0000", "%Y-%m-%dT%H-%MZ%z").timestamp()
        return m[1], {"mod_id": int(m[2]), "version": m[3], "uploaded": int(stamp)}
    if m := re.fullmatch(r"(.+?)-(\d{1,7})-(.+)-(\d{9,11})", stem):
        return m[1], {"mod_id": int(m[2]), "version": m[3].replace("-", "."), "uploaded": int(m[4])}
    return stem, None


# ------------------------------------------------------------ reading archives

def list_7z(path):
    """File names in a .7z. WinRAR has no command that lists them, so read the header."""
    with open(path, "rb") as f:
        head = f.read(32)
        if head[:6] != b"7z\xbc\xaf\x27\x1c":
            raise ValueError("not a 7z file")
        offset, size = struct.unpack("<QQ", head[12:28])
        if size > 64 * 1024 * 1024:
            raise ValueError("7z header too large")
        f.seek(32 + offset)
        data = f.read(size)
        if len(data) != size:
            raise ValueError("7z file is cut short")
        for _ in range(4):
            if not data:
                return []
            reader = SevenZipHeader(data)
            kind = reader.byte()
            if kind == 0x01:
                return reader.names()
            if kind != 0x17:
                raise ValueError("unknown 7z header")
            pack_pos, pack_sizes, folders = reader.streams()
            coders, sizes = folders[0]
            if len(coders) != 1:
                raise ValueError("unsupported 7z header packing")
            f.seek(32 + pack_pos)
            data = decode_7z(coders[0], f.read(pack_sizes[0]), sizes[0])
    raise ValueError("7z header nested too deeply")


def decode_7z(coder, packed, size):
    method, props = coder
    if method == b"\x00":
        return packed[:size]
    if method == b"\x03\x01\x01":
        d = props[0]
        spec = {"id": lzma.FILTER_LZMA1, "lc": d % 9, "lp": d // 9 % 5, "pb": d // 45,
                "dict_size": max(4096, struct.unpack("<I", props[1:5])[0])}
    elif method == b"\x21":
        bits = props[0]
        spec = {"id": lzma.FILTER_LZMA2, "dict_size": (2 | bits & 1) << (bits // 2 + 11)}
    else:
        raise ValueError("unsupported 7z header packing")
    if size > 256 * 1024 * 1024:
        raise ValueError("7z header too large")
    data = lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=[spec]).decompress(packed, size)
    if len(data) != size:
        raise ValueError("damaged 7z header")
    return data


class SevenZipHeader:
    def __init__(self, data):
        self.data, self.pos = data, 0

    def take(self, n):
        if n < 0 or self.pos + n > len(self.data):
            raise ValueError("damaged 7z header")
        self.pos += n
        return self.data[self.pos - n:self.pos]

    def byte(self):
        return self.take(1)[0]

    def number(self):
        first, mask, value = self.byte(), 0x80, 0
        for i in range(8):
            if not first & mask:
                return value | (first & (mask - 1)) << (8 * i)
            value |= self.byte() << (8 * i)
            mask >>= 1
        return value

    def bits(self, n):
        raw = self.take((n + 7) // 8)
        return [bool(raw[i // 8] & (0x80 >> i % 8)) for i in range(n)]

    def digests(self, n):
        defined = [True] * n if self.byte() else self.bits(n)
        self.take(4 * sum(defined))
        return defined

    def folder(self):
        coders, total_in, total_out = [], 0, 0
        for _ in range(self.number()):
            flag = self.byte()
            method = self.take(flag & 0x0F)
            n_in, n_out = (self.number(), self.number()) if flag & 0x10 else (1, 1)
            props = self.take(self.number()) if flag & 0x20 else b""
            coders.append((method, props))
            total_in, total_out = total_in + n_in, total_out + n_out
        for _ in range(total_out - 1):
            self.number(), self.number()
        packed = total_in - (total_out - 1)
        if packed > 1:
            for _ in range(packed):
                self.number()
        return coders, total_out

    def streams(self):
        pack_pos, pack_sizes, folders, has_crc = 0, [], [], []
        while (kind := self.byte()) != 0x00:
            if kind == 0x06:  # packed streams
                pack_pos, count = self.number(), self.number()
                while (sub := self.byte()) != 0x00:
                    if sub == 0x09:
                        pack_sizes = [self.number() for _ in range(count)]
                    elif sub == 0x0A:
                        self.digests(count)
                    else:
                        raise ValueError("damaged 7z header")
            elif kind == 0x07:  # folders
                if self.byte() != 0x0B:
                    raise ValueError("damaged 7z header")
                count = self.number()
                if self.byte():
                    raise ValueError("unsupported 7z header")
                raw = [self.folder() for _ in range(count)]
                if self.byte() != 0x0C:
                    raise ValueError("damaged 7z header")
                folders = [(c, [self.number() for _ in range(n)]) for c, n in raw]
                has_crc = [False] * count
                while (sub := self.byte()) != 0x00:
                    if sub != 0x0A:
                        raise ValueError("damaged 7z header")
                    has_crc = self.digests(count)
            elif kind == 0x08:  # substreams
                per_folder = [1] * len(folders)
                sub = self.byte()
                if sub == 0x0D:
                    per_folder = [self.number() for _ in folders]
                    sub = self.byte()
                if sub == 0x09:
                    for n in per_folder:
                        for _ in range(n - 1):
                            self.number()
                    sub = self.byte()
                if sub == 0x0A:
                    self.digests(sum(n for n, crc in zip(per_folder, has_crc)
                                     if not (n == 1 and crc)))
                    sub = self.byte()
                if sub != 0x00:
                    raise ValueError("damaged 7z header")
            else:
                raise ValueError("damaged 7z header")
        return pack_pos, pack_sizes, folders

    def names(self):
        while (kind := self.byte()) != 0x00:
            if kind == 0x02:  # archive properties
                while self.byte():
                    self.take(self.number())
            elif kind in (0x03, 0x04):
                self.streams()
            elif kind == 0x05:
                count, names, no_stream, empty_file = self.number(), [], [], []
                while (prop := self.byte()) != 0x00:
                    part = SevenZipHeader(self.take(self.number()))
                    if prop == 0x11:
                        if part.byte():
                            raise ValueError("unsupported 7z header")
                        text = part.take(len(part.data) - 1).decode("utf-16-le", "replace")
                        names = text.split("\0")[:count]
                    elif prop == 0x0E:
                        no_stream = part.bits(count)
                    elif prop == 0x0F:
                        empty_file = part.bits(sum(no_stream))
                # An entry without data is a folder unless it is marked as an empty file.
                flags, out = iter(empty_file), []
                for i, name in enumerate(names):
                    if no_stream and no_stream[i] and not next(flags, False):
                        continue
                    out.append(name)
                return out
            else:
                raise ValueError("damaged 7z header")
        return []


def run_tool(args, timeout):
    try:
        return subprocess.run([str(a) for a in args], capture_output=True, stdin=subprocess.DEVNULL,
                              timeout=timeout, creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        raise InstallError(f"{Path(args[0]).name} took too long and was stopped")


def find_winrar():
    folders = []
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\WinRAR.exe"
            folders.append(Path(winreg.QueryValue(hive, key).strip('"')).parent)
        except OSError:
            pass
    for var in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
        if os.environ.get(var):
            folders.append(Path(os.environ[var]) / "WinRAR")
    for exe in ("WinRAR.exe", "UnRAR.exe"):
        for folder in folders:
            if (folder / exe).is_file():
                return str(folder / exe)
    return ""


def winrar_tool(setting, name):
    """WinRAR.exe or UnRAR.exe, from whichever one the setting points at."""
    if not setting:
        return None
    path = Path(setting)
    tool = path if path.name.lower() == name.lower() else path.with_name(name)
    return tool if tool.is_file() else None


def walk_files(folder):
    out = []
    for base, dirs, files in os.walk(folder):
        for name in dirs + files:
            full = os.path.join(base, name)
            if os.lstat(full).st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise InstallError("archive contains links, which are not installed for safety")
        out += [os.path.relpath(os.path.join(base, n), folder).replace("\\", "/") for n in files]
    return out


def folder_files(folder):
    """Files in an already extracted folder, as 'Folder/sub/file', plus a change stamp."""
    parent, names, size, newest, links = os.path.dirname(folder), [], 0, 0, False
    for base, dirs, files in os.walk(folder):
        newest = max(newest, os.stat(base).st_mtime_ns)
        for name in dirs + files:
            info = os.lstat(os.path.join(base, name))
            links |= bool(info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
            size, newest = size + info.st_size, max(newest, info.st_mtime_ns)
        names += [os.path.relpath(os.path.join(base, n), parent).replace("\\", "/") for n in files]
        if len(names) > MAX_FOLDER_FILES:
            return [], (size, newest), False
    return names, (size, newest), links


def content_key(files):
    """Identifies a mod by what it installs: [(path in game, sha256)]. Order doesn't matter."""
    lines = sorted(f"{rel.lower()}|{digest}" for rel, digest in files)
    return "files:" + hashlib.sha256("\n".join(lines).encode()).hexdigest()


def folder_key(folder, layout):
    parent = os.path.dirname(folder)
    return content_key([(rel, sha256(os.path.join(parent, src))) for src, rel in layout.files])


def overlaps(a, b):
    """True when one folder is the other, or is inside it."""
    a, b = (os.path.normcase(os.path.realpath(p)).rstrip("\\") + "\\" for p in (a, b))
    return a.startswith(b) or b.startswith(a)


class ShellFileOp(ctypes.Structure):
    _fields_ = [("hwnd", ctypes.c_void_p), ("func", ctypes.c_uint), ("source", ctypes.c_void_p),
                ("target", ctypes.c_void_p), ("flags", ctypes.c_ushort),
                ("aborted", ctypes.c_int), ("mappings", ctypes.c_void_p),
                ("title", ctypes.c_wchar_p)]


def recycle(path):
    """Send a folder to the Recycle Bin. Windows asks first if it would not fit there."""
    source = ctypes.create_unicode_buffer(os.path.abspath(path) + "\0")
    flags = 0x40 | 0x10 | 0x4 | 0x400 | 0x4000  # undo, no prompts, silent, no errors, warn on nuke
    op = ShellFileOp(None, 3, ctypes.addressof(source), None, flags, 0, None, None)
    code = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    return code == 0 and not op.aborted and not os.path.exists(path)


def extract(archive, dest, winrar):
    ext = Path(archive).suffix.lower()
    unrar, gui = winrar_tool(winrar, "UnRAR.exe"), winrar_tool(winrar, "WinRAR.exe")
    # -cfg- ignores the user's saved WinRAR options. One of them deletes the archive after
    # extraction, which would remove mods from the watch folder, even during a scan.
    if ext == ".rar" and unrar:
        args = [unrar, "x", "-cfg-", "-y", "-o+", "-p-", "-idq", "--", archive, str(dest) + os.sep]
    elif gui:
        args = [gui, "x", "-cfg-", "-ibck", "-inul", "-y", "-o+", "-p-", "--", archive, str(dest) + os.sep]
    else:
        raise InstallError(f"WinRAR.exe is needed to open {ext} files. Set its location in Settings.")
    code = run_tool(args, 3600).returncode
    if code not in (0, 1) or (code == 1 and not walk_files(dest)):
        hint = {3: "the archive is damaged", 5: "could not write to the temp folder (disk full?)",
                10: "no files found in the archive", 11: "the archive needs a password"}
        raise InstallError(f"WinRAR could not extract it: {hint.get(code, f'error code {code}')}")


def list_archive(archive, winrar):
    """File names in an archive, without extracting where the format allows it."""
    ext = Path(archive).suffix.lower()
    if ext == ".zip":
        try:
            with zipfile.ZipFile(archive) as z:
                return [i.filename for i in z.infolist() if not i.is_dir()]
        except (zipfile.BadZipFile, NotImplementedError, UnicodeError):
            pass
    elif ext == ".7z":
        try:
            return list_7z(archive)
        except (ValueError, IndexError, struct.error, lzma.LZMAError, MemoryError):
            pass
    elif unrar := winrar_tool(winrar, "UnRAR.exe"):
        result = run_tool([unrar, "lb", "-cfg-", "-p-", "--", archive], 120)
        if result.returncode == 0:
            names = result.stdout.decode("oem", "replace").replace("\\", "/").splitlines()
            folders = {n.rsplit("/", i)[0] for n in names for i in range(1, n.count("/") + 1)}
            return [n for n in names if n and n not in folders]
    # Fall back to a throwaway extraction and look at the result.
    temp = tempfile.mkdtemp(prefix="cp2077mod_")
    try:
        extract(archive, temp, winrar)
        return walk_files(temp)
    finally:
        shutil.rmtree(temp, ignore_errors=True)


# --------------------------------------------------------------- file handling

def sha256(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def load_json(path, default):
    try:
        return json.loads(path.read_text("utf-8"))
    except FileNotFoundError:
        return default


def save_json(path, data):
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(data, indent=2, ensure_ascii=False), "utf-8")
    os.replace(temp, path)


def unlock(path):
    if os.path.exists(path):
        os.chmod(path, stat.S_IWRITE)


def copy_file(src, dst):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    unlock(dst)
    shutil.copy2(src, dst)


def remove_if_empty(game, rel):
    """Delete one empty folder in the game. Standard folders and the game itself stay."""
    path = os.path.join(game, rel)
    if not rel or rel.lower() in KEEP_DIRS or os.path.islink(path) or os.path.isjunction(path):
        return False
    try:
        os.rmdir(path)  # refuses when the folder is not empty
        return True
    except OSError:
        return False


def sweep_empty(game):
    """Delete empty folders in the mod locations, and stray empty ones in the game root."""
    removed = []

    def clean(rel):
        try:
            entries = list(os.scandir(os.path.join(game, rel)))
        except OSError:
            return
        for e in entries:
            if e.is_dir(follow_symlinks=False) and not e.is_junction():
                child = f"{rel}/{e.name}" if rel else e.name
                clean(child)
                if remove_if_empty(game, child):
                    removed.append(child)

    for rel in SWEEP_DIRS:
        clean(rel)
    for entry in os.scandir(game):
        if (entry.is_dir(follow_symlinks=False) and not entry.is_junction()
                and not entry.name.startswith(".") and entry.name.lower() not in KEEP_DIRS):
            if all(not files for _, _, files in os.walk(entry.path)):
                clean(entry.name)
                if remove_if_empty(game, entry.name):
                    removed.append(entry.name)
    return removed


def can_write(game):
    for rel in ("", "archive/pc/mod", "bin/x64", "r6", "engine", "mods", "red4ext", "BepInEx",
                "BepInEx/plugins"):
        folder = os.path.join(game, rel)
        if not os.path.isdir(folder):
            continue
        probe = os.path.join(folder, f".modinstaller_{uuid.uuid4().hex}.tmp")
        try:
            with open(probe, "x"):
                pass
            os.remove(probe)
        except OSError:
            return False
    return True


def game_exe(folder):
    return os.path.join(folder, "bin", "x64", "Cyberpunk2077.exe")


def is_game(folder):
    return os.path.isfile(game_exe(folder))


def game_running(exes=("Cyberpunk2077.exe",)):
    try:
        result = run_tool(["tasklist", "/NH", "/FO", "CSV"], 20).stdout.decode("oem", "replace")
        return any(f'"{exe.lower()}"' in result.lower() for exe in exes)
    except (InstallError, OSError):
        return False


def product_version(exe):
    """The version Windows shows for a program, such as 2.51."""
    api = ctypes.WinDLL("version")
    size = api.GetFileVersionInfoSizeW(exe, None)
    if not size:
        return ""
    data, value, length = ctypes.create_string_buffer(size), ctypes.c_void_p(), ctypes.c_uint()
    if not api.GetFileVersionInfoW(exe, 0, size, data):
        return ""

    def query(path):
        ok = api.VerQueryValueW(data, path, ctypes.byref(value), ctypes.byref(length))
        return ok and length.value

    if not query(r"\VarFileInfo\Translation"):
        return ""
    lang, page = struct.unpack("<HH", ctypes.string_at(value, 4))
    if not query(rf"\StringFileInfo\{lang:04x}{page:04x}\ProductVersion"):
        return ""
    return ctypes.wstring_at(value).strip()


def old_settings_file(rel, source, target):
    """Explain the problem when a mod brings an outdated copy of the game's settings list."""
    if rel.lower() != "r6/config/settings/platform/pc/options.json":
        return ""
    try:
        new, now = (json.loads(Path(p).read_text("utf-8-sig"))["version"] for p in (source, target))
        outdated = new < now
    except (OSError, ValueError, KeyError, TypeError):
        return ""
    return ("This mod replaces the game's settings list with one made for an older game version.\n"
            "The game will probably not start with it. Look for an updated version of the mod."
            if outdated else "")


# --------------------------------------------------------------------- the core

def mod_source(record):
    """The mod's id on the site it came from, and its version."""
    if thunder := record.get("thunder"):
        return thunder["name"], thunder["version"]
    nexus = record.get("nexus") or {}
    return nexus.get("mod_id"), nexus.get("version", "")


def ingame_mods():
    """How many mods are on in the game's own Mods menu (mod.io)."""
    saves = user_folder("{4C5C32FF-BB9D-43B0-B5B4-2D72E54EAAA4}", "Saved Games")
    try:
        path = Path(saves, "CD Projekt Red", "Cyberpunk 2077", "EnabledMods.json")
        return len(load_json(path, {}).get("enabled_mods") or [])
    except (OSError, ValueError, AttributeError):
        return 0


class Installer:
    """Scanning, installing, switching and uninstalling mods. Runs on the worker thread."""

    def __init__(self, settings, log, ask, choose=None, game=None):
        self.settings = settings
        self.game = game or Cyberpunk(settings)
        self.log = log
        self.ask = ask        # ask(title, text, detail, yes_label, no_label, danger=False) -> bool
        self.choose = choose  # choose(title, text, options) -> one of the options, or None
        self.cache = {}       # path -> (size, mtime, Layout, hash)
        self.skipped = set()  # unreadable addons that were already reported
        self.waiting = {}     # path -> (size, mtime) of files that may still be downloading
        self.records = load_json(LOG_FILE, [])
        self.whole = getattr(self.game, "whole_folders", False)
        self.loose = getattr(self.game, "loose_exts", set())
        for record in self.records:  # lists made by older versions have no title or Nexus data
            if "title" not in record:
                record["title"], record["nexus"] = parse_name(record["archive"])

    def save(self):
        save_json(LOG_FILE, self.records)

    def find(self, record_id):
        return next((r for r in self.records if r["id"] == record_id), None)

    def owned(self):
        """The mods of the selected game. The list on disk holds every game's mods."""
        return [r for r in self.records if r.get("game", CYBERPUNK) == self.game.id]

    def by_hash(self, digest):
        for r in self.owned():
            if digest == r["hash"] or digest in r.get("also", []):
                return r
            if digest.startswith("files:") and digest == self.record_key(r):
                return r
        return None

    @staticmethod
    def record_key(record):
        return content_key([(f["path"], f["sha256"]) for f in record["files"]])

    def recover(self):
        """Finish or undo changes that were cut off by a crash or power loss."""
        for record in list(self.records):
            if record.get("incomplete"):
                self.log(f"Undoing a change that was cut off: {record['title']}")
                self.roll_back(record)
            elif record.get("switching_off"):
                self.log(f"Finishing a change that was cut off: {record['title']}")
                self.finish_turn_off(record)

    def check_ready(self, game):
        if not self.game.valid(game):
            raise InstallError(f"{self.game.exes[0]} was not found in {game}. Check the game folder.")
        if game_running(self.game.exes):
            raise InstallError(f"{self.game.name} is running. Close the game first.")
        if not can_write(game):
            raise InstallError("No permission to write to the game folder. Use 'Restart as admin'.")

    # -- scan

    def scan(self, manual=False):
        if manual:  # give unreadable archives another chance
            self.cache = {p: c for p, c in self.cache.items() if c[3] or c[2].status == NOT_MOD}
        rows, folder = [], self.settings["watch_folder"]
        try:
            entries = sorted((e for e in os.scandir(folder) if self.wanted(e)),
                             key=lambda e: (e.is_dir(), e.name.lower()))
        except OSError as e:
            raise InstallError(f"Can't read the watch folder {folder}: {e.strerror}")
        paths = {e.path for e in entries}
        self.waiting = {p: w for p, w in self.waiting.items() if p in paths}
        for entry in entries:
            is_dir, contents = entry.is_dir(), None
            try:
                if is_dir:
                    contents = folder_files(entry.path)
                    stamp = contents[1]
                else:
                    info = os.stat(entry.path)
                    stamp = (info.st_size, info.st_mtime_ns)
                cached = self.cache.get(entry.path)
                if not cached or cached[:2] != stamp:
                    cached = self.inspect(entry.path, stamp, contents)
                    if not cached:
                        continue
            except OSError:
                continue  # removed or locked while scanning
            if is_dir and cached[2].status == NOT_MOD:
                continue  # don't fill the list with unrelated folders
            layout, digest = cached[2], cached[3]
            status, detail = layout.status, layout.reason
            record = self.by_hash(digest) if digest else None
            if record:
                status = INSTALLED
                detail = record["date"] + (", turned off" if record.get("disabled") else "")
            elif status == NEW:
                detail = f"{len(layout.files)} files"
            rows.append({"key": entry.path, "name": entry.name + (" (folder)" if is_dir else ""),
                         "status": status, "detail": detail, "options": bool(layout.options)})
        return rows

    def wanted(self, entry):
        """Archives, and folders that could be extracted mods."""
        if entry.is_file():
            return Path(entry.name).suffix.lower() in ARCHIVE_EXTS | self.loose
        if not entry.is_dir(follow_symlinks=False) or entry.is_junction():
            return False
        # Never treat the game or this app as a mod: installing a folder moves it.
        game = self.game.folder
        return not any(overlaps(entry.path, p) for p in (game, APP_DIR))

    def inspect(self, path, stamp, contents=None):
        if time.time() - stamp[1] / 1e9 < 5 and self.waiting.get(path) != stamp:
            self.waiting[path] = stamp  # might still be downloading or extracting, look again
            return None
        self.waiting.pop(path, None)
        name = os.path.basename(path)
        digest = None
        try:
            loose = not contents and Path(name).suffix.lower() in self.loose
            names = (contents[0] if contents else [name] if loose
                     else list_archive(path, self.settings["winrar"]))
            if not names and not contents:
                raise InstallError("empty, damaged or has a password")
            if contents:
                name += " (folder)"
            layout = self.game.analyse(names, name=name)
            if contents:
                if layout.status == NEW and contents[2]:
                    layout = Layout(MANUAL, "contains links, which are not installed for safety")
                if layout.status == NEW:
                    digest = folder_key(path, layout)
                elif layout.options and not contents[2] and self.game.id != CYBERPUNK:
                    sure = self.game.analyse(names, layout.options[0], name=name)
                    digest = folder_key(path, sure) if sure.status == NEW else None
            elif layout.status != NOT_MOD:
                digest = sha256(path)
        except (InstallError, OSError) as e:
            layout = Layout(MANUAL, f"can't read it: {e}")
        if layout.status != NOT_MOD:
            self.log(f"Found {name}: {layout.status}"
                     + (f" ({layout.reason})" if layout.reason else ""))
        self.cache[path] = (*stamp, layout, digest)
        return self.cache[path]

    # -- install

    def install(self, path, nexus=None, title=None, thunder=None):
        """Install an archive or an extracted folder. Returns True when it went in."""
        name = os.path.basename(path)
        game = self.game.folder
        self.check_ready(game)
        parsed_title, parsed_nexus = parse_name(name)
        about = {"title": title or parsed_title, "nexus": nexus or parsed_nexus}
        fresh = bool(thunder)  # downloaded here, so it's known what it is
        if self.game.id != CYBERPUNK:
            package, version = package_from_name(name if os.path.isdir(path) else Path(name).stem)
            if not thunder and package and self.game.store == "Thunderstore":
                thunder = {"name": package, "version": version, "needs": []}
                about["title"] = package.split("-")[1].replace("_", " ")
            about.update(nexus=None, thunder=thunder)
            if Path(name).suffix.lower() in self.loose:
                about["title"] = Path(name).stem
        if os.path.isdir(path):
            return self.install_folder(path, name + " (folder)", game, about)
        digest = sha256(path)
        if self.by_hash(digest):
            self.log(f"Skipped {name}: already installed")
            return False

        self.log(f"Installing {about['title']} ...")
        temp = tempfile.mkdtemp(prefix="cp2077mod_")
        try:
            if fresh:
                try:
                    with zipfile.ZipFile(path) as z:
                        z.extractall(temp)
                except (zipfile.BadZipFile, NotImplementedError, RuntimeError):
                    raise InstallError("the download is damaged, try again")
                layout = self.game.analyse(walk_files(temp), package=thunder["name"])
                if layout.status != NEW:
                    raise InstallError(layout.reason or "there is nothing to install in it")
            else:
                if Path(name).suffix.lower() in self.loose:
                    copy_file(path, os.path.join(temp, name))
                else:
                    extract(path, temp, self.settings["winrar"])
                layout = self.resolve(walk_files(temp), about["title"], name)
            if not layout:
                return False
            return self.place(name, digest, temp, layout, game, about)
        finally:
            shutil.rmtree(temp, ignore_errors=True)

    def resolve(self, names, title, name=""):
        """The layout to install. Asks when the mod offers a choice; None means cancelled."""
        layout = self.game.analyse(names, name=name)
        if layout.options and self.choose:
            if self.game.id != CYBERPUNK:
                text = (f"{title} doesn't say which game it's for. Only continue if you got it for "
                        f"{self.game.name}.")
            elif layout.options == [LOOSE_TARGET]:
                text = f"{title} isn't packed in game folders. Its files look like they belong here:"
            else:
                text = f"{title} contains several versions. Which one do you want?"
            pick = self.choose("Choose what to install", text, layout.options)
            if pick is None:
                self.log(f"Cancelled {title}: nothing was changed")
                return None
            layout = self.game.analyse(names, pick, name=name)
        if layout.status != NEW:
            raise InstallError(layout.reason or f"it isn't a mod for {self.game.name}")
        return layout

    def install_folder(self, path, name, game, about):
        """Move an already extracted mod into the game."""
        if any(overlaps(path, p) for p in (game, APP_DIR)):
            raise InstallError("this folder overlaps the game folder")
        names, _, links = folder_files(path)
        if links:
            raise InstallError("the folder contains links, which are not installed for safety")
        layout = self.resolve(names, about["title"], name)
        if not layout:
            return False
        digest = folder_key(path, layout)
        if self.by_hash(digest):
            self.log(f"Skipped {name}: already installed")
            return False
        self.log(f"Installing {about['title']} ...")
        partial = len(self.game.analyse(names, name=name).options) > 1  # only one of several versions was installed
        if not self.place(name, digest, os.path.dirname(path), layout, game, about):
            return False
        # Only now that every file is in the game does the leftover folder go.
        if partial:
            self.log("  Kept the folder, because it holds other versions too")
        elif recycle(path):
            self.log("  Moved the leftover folder to the Recycle Bin")
        else:
            self.log(f"  Could not remove the leftover folder, delete it yourself: {path}")
        return True

    def place(self, name, digest, temp, layout, game, about):
        record = {"id": uuid.uuid4().hex, "archive": name, "hash": digest, **about,
                  "date": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "game_folder": game,
                  "game": self.game.id,
                  "files": [{"path": rel, "sha256": sha256(os.path.join(temp, src)),
                             "backup": False} for src, rel in layout.files]}
        if same := self.by_hash(self.record_key(record)):
            # The same mod was installed from a folder or a differently packed archive.
            same.setdefault("also", []).append(digest)
            self.save()
            self.log(f"Skipped {name}: the same files are already installed from {same['archive']}")
            return False

        mod_id = (about["nexus"] or {}).get("mod_id")
        old = [r for r in self.owned() if mod_id and (r.get("nexus") or {}).get("mod_id") == mod_id]
        package = (about.get("thunder") or {}).get("name", "").lower()
        if package:  # a Thunderstore package is always one mod, so this is an update
            old = [r for r in self.owned()
                   if (r.get("thunder") or {}).get("name", "").lower() == package]
        replaced = []
        if old and (package or self.ask(
                "Replace the version you have?",
                f"{about['title']} comes from a mod page you already installed from.\n"
                "Replace it if this is an update. Keep both if this is an extra file.",
                "\n".join(f"{r['title']} {(r['nexus'] or {}).get('version', '')}" for r in old),
                "Replace", "Keep both")):
            for r in old:
                replaced.append((r, not r.get("disabled")))
                if not r.get("disabled"):
                    self.turn_off(r)
        done = False
        try:
            done = self.put(record, {rel: os.path.join(temp, src) for src, rel in layout.files})
        finally:
            if not done:
                for r, was_on in replaced:
                    if was_on:
                        self.turn_on(r, quiet=True)
        if not done:
            return False
        for r, _ in replaced:
            self.discard(r)
            self.log(f"  Replaced {r['title']} {mod_source(r)[1]}".rstrip())
        self.log(f"Installed {record['title']}: {len(record['files'])} files")
        if layout.ignored:
            self.log(f"  Not copied (readme/pictures): {', '.join(layout.ignored[:5])}"
                     + (" ..." if len(layout.ignored) > 5 else ""))
        try:
            if removed := sweep_empty(game) if self.game.sweeps else []:
                self.log(f"  Deleted empty folder(s): {', '.join(removed)}")
        except OSError as e:
            self.log(f"  Could not clean up empty folders: {e}")
        return True

    def put(self, record, sources, quiet=False):
        """Copy files into the game as the newest mod, with backups. False when cancelled."""
        game, changed = record["game_folder"], []
        for f in record["files"]:
            target, source = os.path.join(game, f["path"]), sources[f["path"]]
            if os.path.isdir(target):
                raise InstallError(f"a folder is in the way of {f['path']}")
            f["backup"] = os.path.exists(target)
            if f["backup"] and sha256(target) != sha256(source):
                changed.append(f["path"])
                problem = old_settings_file(f["path"], source, target)
                if problem and not self.ask("Made for an older game version", problem, f["path"],
                                            "Install anyway", "Don't install", danger=True):
                    self.log(f"Cancelled {record['title']}: made for an older game version")
                    return False
        if changed and not quiet and not self.ask(
                "Overwrite files?",
                f"{record['title']} wants to replace {len(changed)} existing file(s).\n"
                "The old ones are backed up and come back when you remove it or turn it off.",
                "\n".join(changed), "Back up and overwrite", "Cancel this mod"):
            self.log(f"Cancelled {record['title']}: nothing was changed")
            return False

        backup = BACKUP_DIR / record["id"]
        try:
            for f in record["files"]:
                if f["backup"]:
                    copy_file(os.path.join(game, f["path"]), str(backup / f["path"]))
            record["incomplete"] = True
            if record in self.records:
                self.records.remove(record)
            self.records.append(record)  # logged before copying, so a crash can be undone
            self.save()
            for f in record["files"]:
                copy_file(sources[f["path"]], os.path.join(game, f["path"]))
            record.pop("incomplete")
            record.pop("disabled", None)
            self.save()
        except Exception as e:
            if record.get("incomplete"):
                self.roll_back(record)
            else:
                shutil.rmtree(backup, ignore_errors=True)
            if isinstance(e, OSError):
                raise InstallError(f"{e}. Everything was put back. Is the game running?")
            raise
        return True

    def roll_back(self, record):
        self.take_out(record)
        record.pop("incomplete", None)
        for f in record["files"]:
            f["backup"] = False
        if not record.get("disabled"):  # it was being installed, not switched on
            self.records.remove(record)
        self.save()
        shutil.rmtree(BACKUP_DIR / record["id"], ignore_errors=True)

    # -- switching off and on

    def sync(self, record):
        """For games where a mod is a whole folder: notice files that were added or deleted in it."""
        if not self.whole or any(record.get(k) for k in ("disabled", "incomplete", "switching_off")):
            return False
        others = {f["path"].lower() for r in self.owned() if r is not record and not r.get("disabled")
                  for f in r["files"]}
        before = [f["path"] for f in record["files"]]
        for root in {self.game.addon_of(p) for p in before} - {""}:
            folder = os.path.join(record["game_folder"], root)
            if not os.path.isdir(folder):
                continue
            try:
                now = {f"{root}/{p}".lower(): f"{root}/{p}" for p in walk_files(folder)}
            except (InstallError, OSError):
                continue
            if not now:
                continue
            kept = [f for f in record["files"] if f["backup"] or f["path"].lower() in now
                    or not f["path"].lower().startswith(root.lower() + "/")]
            known = {f["path"].lower() for f in kept}
            record["files"] = kept + [{"path": p, "sha256": "", "backup": False}
                                      for low, p in now.items() if low not in known | others]
        return before != [f["path"] for f in record["files"]]

    def turn_off(self, record):
        """Take a mod out of the game but keep its files, so it can come back."""
        self.sync(record)
        store = DISABLED_DIR / record["id"]
        shutil.rmtree(store, ignore_errors=True)
        for f in record["files"]:
            owner = self.later_owner(record, f["path"])
            # When a newer mod replaced this file, our version is that mod's backup.
            source = (BACKUP_DIR / owner[0]["id"] / owner[1]["path"] if owner
                      else Path(record["game_folder"], f["path"]))
            if source.is_file():
                copy_file(str(source), str(store / f["path"]))
        record["switching_off"] = True
        self.save()
        self.finish_turn_off(record)

    def finish_turn_off(self, record):
        self.take_out(record)
        record.pop("switching_off", None)
        record["disabled"] = True
        for f in record["files"]:
            f["backup"] = False
        self.save()
        shutil.rmtree(BACKUP_DIR / record["id"], ignore_errors=True)

    def turn_on(self, record, quiet=False):
        store = DISABLED_DIR / record["id"]
        missing = [f["path"] for f in record["files"] if not (store / f["path"]).is_file()]
        if missing:
            raise InstallError(f"{record['title']} can't be turned on, its stored files are "
                               f"missing ({missing[0]}). Uninstall it and install it again.")
        done = self.put(record, {f["path"]: str(store / f["path"]) for f in record["files"]}, quiet)
        if done:
            shutil.rmtree(store, ignore_errors=True)
        return done

    def switch(self, record_ids, on):
        self.check_ready(self.game.folder)
        picked = [r for r in self.records if r["id"] in record_ids and bool(r.get("disabled")) == on]
        for record in picked if on else reversed(picked):
            try:
                if not on:
                    self.turn_off(record)
                elif not self.turn_on(record):
                    continue
                self.log(f"Turned {'on' if on else 'off'} {record['title']}")
            except (InstallError, OSError) as e:
                self.log(f"ERROR: {record['title']}: {e}")

    def make_winner(self, record_id):
        """Put a mod on top, so its version of shared files is the one the game uses."""
        self.check_ready(self.game.folder)
        record = self.find(record_id)
        self.turn_off(record)
        if self.turn_on(record, quiet=True):
            self.log(f"{record['title']} now wins its file conflicts")

    # -- uninstall

    def uninstall(self, record_id):
        record = self.find(record_id)
        if not record:
            return
        if record.get("disabled"):
            stored = DISABLED_DIR / record["id"]
            if self.whole:
                self.bin_addons(stored, record)
            self.discard(record)
            self.log(f"Removed {record['title']} (it was turned off)")
            return
        self.check_ready(record["game_folder"])
        self.sync(record)
        if self.whole and not any(f["backup"] or not self.game.addon_of(f["path"])
                                  or self.shared_folder(record, f["path"]) for f in record["files"]):
            self.bin_addons(record["game_folder"], record)
            self.discard(record)
            self.log(f"Moved {record['title']} to the Recycle Bin")
            return
        self.remove(record)

    def shared_folder(self, record, rel):
        root = self.game.addon_of(rel).lower()
        return any(self.game.addon_of(f["path"]).lower() == root for r in self.owned()
                   if r is not record and not r.get("disabled") for f in r["files"])

    def bin_addons(self, base, record):
        """Addons can be someone's own work, so they go to the Recycle Bin instead of being deleted."""
        for root in sorted({self.game.addon_of(f["path"]) for f in record["files"]} - {""}):
            path = os.path.normpath(os.path.join(base, root))
            if os.path.exists(path) and not recycle(path):
                raise InstallError(f"could not move {path} to the Recycle Bin. Close anything that uses it "
                                   "and try again.")

    def discard(self, record):
        """Forget a mod that is not in the game folder."""
        self.records.remove(record)
        self.save()
        shutil.rmtree(DISABLED_DIR / record["id"], ignore_errors=True)
        shutil.rmtree(BACKUP_DIR / record["id"], ignore_errors=True)

    def later_owner(self, record, rel):
        """The next mod installed on top of this one that replaced the same file."""
        for other in self.records[self.records.index(record) + 1:]:
            if other.get("disabled") and not other.get("incomplete"):
                continue
            if os.path.normcase(other["game_folder"]) == os.path.normcase(record["game_folder"]):
                for f in other["files"]:
                    if f["path"].lower() == rel.lower():
                        return other, f
        return None

    def take_out(self, record, keep=()):
        """Remove a mod's files from the game and put back what they replaced.

        Safe to run again if it was interrupted. The caller updates the record and saves.
        """
        game, backup = record["game_folder"], BACKUP_DIR / record["id"]
        deleted = restored = shared = 0
        notes, parents = [], set()
        for f in record["files"]:
            rel, target, saved = f["path"], os.path.join(game, f["path"]), backup / f["path"]
            if rel in keep:
                continue
            owner = self.later_owner(record, rel)
            if owner:  # a newer mod has this file now: leave it, but hand over our backup
                other, theirs = owner
                their_backup = BACKUP_DIR / other["id"] / theirs["path"]
                if f["backup"] and saved.is_file():
                    copy_file(str(saved), str(their_backup))
                else:
                    if their_backup.exists():
                        unlock(their_backup)
                        their_backup.unlink()
                    theirs["backup"] = False
                shared += 1
                continue
            try:
                if f["backup"]:
                    if saved.is_file():
                        copy_file(str(saved), target)
                        restored += 1
                    else:
                        notes.append(f"{rel}: the backup is missing, file left as it is")
                elif os.path.exists(target):
                    unlock(target)
                    os.remove(target)
                    deleted += 1
            except OSError as e:
                # The mod stays in the list so this can be retried once the file is free.
                raise InstallError(f"could not remove {f['path']}: {e.strerror}. "
                                   "Close the game and try again.")
            while rel := os.path.dirname(rel):
                parents.add(rel)
        empty = [p for p in sorted(parents, key=lambda p: -p.count("/")) if remove_if_empty(game, p)]
        return {"deleted": deleted, "restored": restored, "shared": shared,
                "empty": len(empty), "notes": notes}

    def remove(self, record):
        game, backup = record["game_folder"], BACKUP_DIR / record["id"]
        edited = []
        for f in record["files"]:
            target = os.path.join(game, f["path"])
            if self.later_owner(record, f["path"]) or not os.path.isfile(target):
                continue
            current = sha256(target)
            if current == f["sha256"]:
                continue
            old = backup / f["path"]
            if f["backup"] and old.is_file() and sha256(old) == current:
                continue  # already restored by an uninstall that was cut short
            edited.append(f["path"])
        keep = set()
        if edited and not self.ask(
                "Files changed since install",
                f"{len(edited)} file(s) from {record['title']} were changed after it was installed\n"
                "(saved mod settings, or an update). Remove them too?",
                "\n".join(edited), "Remove them too", "Keep those files"):
            keep = set(edited)

        result = self.take_out(record, keep)
        self.records.remove(record)
        self.save()
        if keep and any(f["backup"] and f["path"] in keep for f in record["files"]):
            result["notes"].append(f"the old versions of the files you kept are still in {backup}")
        else:
            shutil.rmtree(backup, ignore_errors=True)
        self.log(f"Removed {record['title']}: {result['deleted']} file(s) deleted, "
                 f"{result['restored']} restored, {result['empty']} empty folder(s) deleted")
        if result["shared"]:
            self.log(f"  {result['shared']} file(s) left alone because a newer mod replaced them")
        for note in result["notes"]:
            self.log(f"  Note: {note}")

    # -- overview

    def mods(self):
        """Everything the My Mods page shows."""
        owners, rows, needed, records = {}, [], {}, self.owned()
        if self.whole:
            self.list_addons()
            records = self.owned()
        if any([self.sync(r) for r in records]):
            self.save()
        for r in records:
            for name in (r.get("thunder") or {}).get("needs", []):
                needed.setdefault(name.lower(), []).append(r["title"])
            if not r.get("disabled"):
                for f in r["files"]:
                    owners.setdefault(f["path"].lower(), []).append(r)
        for r in records:
            on, wins, loses = not r.get("disabled"), set(), set()
            for f in r["files"] if on else []:
                stack = owners[f["path"].lower()]
                spot = stack.index(r)
                wins.update(o["title"] for o in stack[:spot])
                loses.update(o["title"] for o in stack[spot + 1:])
            root = Path(r["game_folder"]) if on else DISABLED_DIR / r["id"]
            mod_id, version = mod_source(r)
            rows.append({"id": r["id"], "title": r["title"], "mod_id": mod_id, "version": version,
                         "needed_by": needed.get(str(mod_id).lower(), []), "archive": r["archive"], "on": on,
                         "date": r["date"], "nexus": r.get("nexus"), "wins": sorted(wins),
                         "loses": sorted(loses), "imported": bool(r.get("imported")),
                         "missing": [f["path"] for f in r["files"] if not (root / f["path"]).is_file()],
                         "files": [f["path"] for f in r["files"]]})
        return rows

    def untracked(self):
        """Mods in the game folder that this app didn't install: {name: [paths]}."""
        game = self.game.folder
        tracked = {f["path"].lower() for r in self.owned() for f in r["files"]}
        groups = {}
        for base in self.game.mod_dirs:
            folder = os.path.join(game, base)
            if not os.path.isdir(folder):
                continue
            for entry in sorted(os.scandir(folder), key=lambda e: e.name.lower()):
                rel, name, files = f"{base}/{entry.name}", entry.name, []
                if self.whole and name.startswith("."):
                    continue  # hidden folders of other programs, such as Syncthing's .stfolder
                if entry.is_dir(follow_symlinks=False) and not entry.is_junction():
                    try:
                        files = [f"{rel}/{p}" for p in walk_files(entry.path)]
                    except (InstallError, OSError):
                        if name not in self.skipped:
                            self.skipped.add(name)
                            self.log(f"Skipped {name}: it can't be read, or contains links to other folders")
                        continue
                    # A folder with tracked files belongs to a mod that is already listed;
                    # the extra files in it are ones the mod made while playing.
                    if any(p.lower() in tracked for p in files):
                        continue
                elif self.whole and not name.lower().endswith(".gma"):
                    continue
                elif entry.is_file() and rel.lower() not in tracked:
                    name = re.sub(r"(\.archive)?(\.xl)?$|\.(reds|ya?ml|tweak|dll|gma)$", "", name, count=1)
                    files = [rel]
                files = [p for p in files if not p.rsplit("/", 1)[-1].startswith(".")]
                if files:
                    key = next((k for k in groups if k.lower() == name.lower()), name)
                    groups.setdefault(key, []).extend(files)
        return groups

    def list_addons(self):
        """Keep the list the same as the addons folder. Only changes the list, never an addon."""
        game = self.game.folder
        if not os.path.isdir(os.path.join(game, self.game.mods_dir)):
            return
        gone = [r for r in self.owned() if r.get("imported") and not r.get("disabled")
                and not any(os.path.exists(os.path.join(r["game_folder"], self.game.addon_of(f["path"])))
                            for f in r["files"])]
        for record in gone:  # deleted outside this app
            self.records.remove(record)
        new = self.untracked()
        for name, paths in new.items():
            files = [{"path": p, "sha256": "", "backup": False} for p in paths]
            self.records.append({
                "id": uuid.uuid4().hex, "archive": name, "title": name, "nexus": None, "thunder": None,
                "game": self.game.id, "hash": "addon:" + name.lower(), "imported": True,
                "date": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "game_folder": game, "files": files})
        if new or gone:
            self.save()
        if new:
            self.log(f"Found {len(new)} local addon(s)")

    def import_existing(self):
        game = self.game.folder
        groups = self.untracked()
        if not groups:
            self.log("No other mods found in the game folder")
            return
        if not self.ask("Add mods that are already in the game?",
                        f"Found {len(groups)} mod(s) this app didn't install. Adding them lets you\n"
                        "turn them off and uninstall them here. Their files aren't changed.",
                        "\n".join(f"{n}  ({len(p)} files)" for n, p in groups.items()),
                        f"Add {len(groups)} mod(s)", "Cancel"):
            return
        for name, paths in groups.items():
            files = [{"path": p, "sha256": sha256(os.path.join(game, p)), "backup": False}
                     for p in paths]
            self.records.append({
                "id": uuid.uuid4().hex, "archive": name, "title": name, "nexus": None,
                "thunder": self.read_package(name, paths), "game": self.game.id,
                "hash": content_key([(f["path"], f["sha256"]) for f in files]), "imported": True,
                "date": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "game_folder": game,
                "files": files})
        self.save()
        self.log(f"Added {len(groups)} mod(s) that were already in the game")

    def read_package(self, name, paths):
        """Thunderstore details of a mod that another mod manager put in the game."""
        manifest = next((p for p in paths if p.lower().endswith("/manifest.json")), None)
        if self.game.store != "Thunderstore" or not manifest or not re.fullmatch(r"[\w.]+-\w+", name, re.A):
            return None
        try:
            info = json.loads(Path(self.game.folder, manifest).read_text("utf-8-sig"))
            return {"name": name, "version": str(info["version_number"]),
                    "needs": [str(d).rsplit("-", 1)[0] for d in info.get("dependencies") or []]}
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def health(self):
        """Do the frameworks work with this game version? [(text, "ok" | "bad" | "new")]"""
        game = self.game.folder
        if not self.game.valid(game):
            return []
        if self.whole:
            return self.addon_health()
        if self.game.id != CYBERPUNK:
            return self.game.health()
        out = [(f"Game {product_version(game_exe(game)) or 'version unknown'}", "ok")]
        cet = "bin/x64/plugins/cyber_engine_tweaks.asi"
        if os.path.isfile(os.path.join(game, cet)):
            log_path = os.path.join(game, cet[:-4], "cyber_engine_tweaks.log")
            out.append(self.framework("CET", cet, log_path, "Cyber Engine Tweaks is starting",
                                      r"CET version v([\d.]+)", "Unsupported game version"))
        red = "red4ext/red4ext.dll"
        if os.path.isfile(os.path.join(game, red)):
            logs = sorted(Path(game, "red4ext", "logs").glob("red4ext-*.log"), key=os.path.getmtime)
            out.append(self.framework("RED4ext", red, str(logs[-1]) if logs else "",
                                      "is initializing", r"RED4ext \(v([\d.]+)\)",
                                      "did not initialize properly"))
        if any(text == "CET 1.39.0" for text, _ in out) and (count := ingame_mods()):
            out.append((f"Turn off the {count} mod(s) in the game's own Mods menu, they break CET 1.39.0",
                        "bad"))
        return out

    def addon_health(self):
        return [("Local addons only, Workshop addons stay in Steam", "new")]

    def framework(self, name, rel, log_path, start, version, failure):
        unchecked = f"{name}: start the game once to check it", "new"
        if not os.path.isfile(log_path):
            return unchecked
        for r in self.records:  # a log from before the last update says nothing about it
            if not r.get("disabled") and any(f["path"].lower() == rel for f in r["files"]):
                installed = datetime.strptime(r["date"], "%Y-%m-%d %H:%M:%S").timestamp()
                if installed > os.path.getmtime(log_path):
                    return unchecked
        with open(log_path, encoding="utf-8", errors="replace") as f:
            text = f.read()[-200_000:]
        last = text[max(text.rfind(start), 0):]
        found = re.findall(version, text)
        label = f"{name} {found[-1]}" if found else name
        if failure in last:
            return f"{label} doesn't work with this game version", "bad"
        return label, "ok"


# ---------------------------------------------------------------- windows stuff

def user_folder(guid, default):
    """A folder like Downloads, which people can move to another drive."""
    try:
        key = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
            value = winreg.QueryValueEx(k, guid)[0]
            return os.path.expandvars(value)
    except OSError:
        return str(Path.home() / default)


def load_settings():
    settings = {"game_folder": r"C:\Program Files\Epic Games\Cyberpunk2077",
                "watch_folder": user_folder("{374DE290-123F-4565-9164-39C4925E467B}", "Downloads"), "winrar": "",
                "auto_watch": False, "auto_install": False, "interval": 5,
                "check_updates": True, "adult": False, "show_log": True,
                "nxm_previous": "", "ror2mm_previous": "", "geometry": "", "game": CYBERPUNK, "game_folders": {}}
    try:
        saved = load_json(SETTINGS_FILE, {})
        settings.update({k: v for k, v in saved.items()
                         if k in settings and type(v) is type(settings[k])})
    except (ValueError, AttributeError, OSError):
        pass
    settings["game_folders"] = {k: v for k, v in settings["game_folders"].items()
                                if isinstance(v, str)}
    if not is_game(settings["game_folder"]):
        settings["game_folder"] = find_cyberpunk() or settings["game_folder"]
    if not os.path.isfile(settings["winrar"]):
        settings["winrar"] = find_winrar()
    settings["interval"] = max(2, settings["interval"])
    return settings


def is_admin():
    return bool(ctypes.windll.shell32.IsUserAnAdmin())


def windowless_python():
    if FROZEN:
        return str(PROGRAM)
    exe = Path(sys.executable).with_name("pythonw.exe")
    return str(exe if exe.is_file() else sys.executable)


def relaunch_as_admin(link=""):
    run = ctypes.windll.shell32.ShellExecuteW
    run.restype = ctypes.c_void_p
    args = ([] if FROZEN else [str(PROGRAM)]) + ["--elevated"] + ([link] if link else [])
    return (run(None, "runas", windowless_python(), subprocess.list2cmdline(args),
                str(APP_DIR), 1) or 0) > 32


def launch_game(game):
    """Start through Epic when it installed the game, otherwise start the game directly."""
    folder = Path(os.environ.get("ProgramData", r"C:\ProgramData"),
                  "Epic", "EpicGamesLauncher", "Data", "Manifests")
    for item in folder.glob("*.item"):
        try:
            info = json.loads(item.read_text("utf-8"))
            same = os.path.normcase(os.path.normpath(info["InstallLocation"])) == \
                os.path.normcase(os.path.normpath(game))
            if same and info.get("LaunchExecutable") and re.fullmatch(r"\w+", info["AppName"]):
                os.startfile(f"com.epicgames.launcher://apps/{info['AppName']}"
                             "?action=launch&silent=true")
                return
        except (OSError, ValueError, KeyError):
            continue
    subprocess.Popen([game_exe(game)], cwd=os.path.dirname(game_exe(game)))


def message(text, title=APP_NAME):
    ctypes.windll.user32.MessageBoxW(None, text, title, 0x10)


# ------------------------------------------------------------------ Nexus Mods

GAME_DOMAIN, GAME_ID = "cyberpunk2077", 3333
NEXUS_SITE = "https://www.nexusmods.com"
NEXUS_API = "https://api.nexusmods.com"
# Logging in through the website (OAuth with PKCE). Nexus Mods gives out the client ID when it
# registers the app. Until then the button stays hidden and people paste an API key instead.
OAUTH_CLIENT_ID = ""
OAUTH_SITE = "https://users.nexusmods.com/oauth"
OAUTH_PORT = 47823
OAUTH_REDIRECT = f"http://127.0.0.1:{OAUTH_PORT}/callback"
MOD_FIELDS = ("modId name summary version author downloads endorsements updatedAt "
              "thumbnailUrl pictureUrl adultContent")
SORTS = {"Popular this month": ("endorsements", 30), "Most endorsed": ("endorsements", 0),
         "Most downloaded": ("downloads", 0), "Newest": ("createdAt", 0),
         "Recently updated": ("updatedAt", 0)}
# Frameworks are recognised by their files, since most people install them by hand.
FRAMEWORKS = {107: "bin/x64/plugins/cyber_engine_tweaks.asi", 2380: "red4ext/RED4ext.dll",
              1511: "engine/tools/scc.exe", 4198: "red4ext/plugins/ArchiveXL/ArchiveXL.dll",
              4197: "red4ext/plugins/TweakXL/TweakXL.dll",
              7780: "red4ext/plugins/Codeware/Codeware.dll",
              4885: "red4ext/plugins/mod_settings/mod_settings.dll",
              4575: "red4ext/plugins/input_loader/input_loader.dll"}


class NotLoggedIn(InstallError):
    pass


class DataBlob(ctypes.Structure):
    _fields_ = [("size", ctypes.wintypes.DWORD), ("data", ctypes.c_void_p)]


def windows_crypt(data, protect):
    """Encrypt or decrypt with the Windows account's own key (DPAPI)."""
    buffer = ctypes.create_string_buffer(data, len(data))
    source, result = DataBlob(len(data), ctypes.addressof(buffer)), DataBlob()
    crypt = ctypes.windll.crypt32
    func = crypt.CryptProtectData if protect else crypt.CryptUnprotectData
    if not func(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
        raise OSError("Windows could not encrypt or decrypt the login")
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(result.data))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """The API key must never follow a redirect to another site."""

    def redirect_request(self, *args):
        return None


class Nexus:
    """Talks to Nexus Mods. Browsing is public; downloads need the user's API key."""

    SORTS, size = SORTS, 12

    @staticmethod
    def link(mod_id):
        return f"{NEXUS_SITE}/{GAME_DOMAIN}/mods/{mod_id}"

    def __init__(self):
        self.key, self.tokens, self.user = "", None, None
        self.lock = threading.Lock()
        self.opener = urllib.request.build_opener(NoRedirect)
        try:
            saved = load_json(LOGIN_FILE, None)
            if saved:
                secret = windows_crypt(base64.b64decode(saved.get("oauth") or saved["key"]), False)
                if "oauth" in saved:
                    self.tokens = json.loads(secret)
                else:
                    self.key = secret.decode()
                self.user = saved["user"]
        except (OSError, ValueError, KeyError, TypeError):
            self.key, self.tokens, self.user = "", None, None

    @property
    def logged_in(self):
        return bool(self.key or self.tokens)

    def save_login(self):
        secret = json.dumps(self.tokens).encode() if self.tokens else self.key.encode()
        save_json(LOGIN_FILE, {"oauth" if self.tokens else "key":
                               base64.b64encode(windows_crypt(secret, True)).decode(), "user": self.user})

    def request(self, path, body=None, key=None, token=None):
        headers = {"User-Agent": f"HomemadeModManager/{VERSION}", "Accept": "application/json",
                   "Application-Name": "HomemadeModManager", "Application-Version": VERSION}
        if key:
            headers["apikey"] = key
        if token:
            headers["Authorization"] = f"Bearer {token}"
        data = None
        if body is not None:
            data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
        try:
            with self.opener.open(urllib.request.Request(NEXUS_API + path, data, headers),
                                  timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise NotLoggedIn("Nexus Mods didn't accept the API key. Log in again.")
            reason = {403: "Nexus Mods refused this. Free accounts have to start downloads on the "
                           "website", 404: "that isn't on Nexus Mods any more",
                      410: "that download link has expired, click it again on the website",
                      429: "Nexus Mods' hourly limit is reached, try again later"}
            raise InstallError(reason.get(e.code, f"Nexus Mods answered with error {e.code}"))
        except (OSError, ValueError) as e:
            raise InstallError(f"can't reach Nexus Mods ({getattr(e, 'reason', e)})")

    def query(self, text, **variables):
        answer = self.request("/v2/graphql", {"query": text, "variables": variables})
        if not answer.get("data"):
            errors = answer.get("errors") or [{"message": "no data"}]
            raise InstallError(f"Nexus Mods: {errors[0].get('message')}")
        return answer["data"]

    def api(self, path):
        if self.tokens:
            try:
                return self.request("/v1/" + path, token=self.access_token())
            except NotLoggedIn:
                # Nexus may end a login before its time is up. Try a fresh token once.
                return self.request("/v1/" + path, token=self.access_token(renew=True))
        if not self.key:
            raise NotLoggedIn("Log in to Nexus Mods first.")
        return self.request("/v1/" + path, key=self.key)

    # -- account

    def log_in(self, key):
        key = key.strip()
        if not key or not key.isprintable() or not key.isascii():
            raise InstallError("That doesn't look like an API key.")
        info = self.request("/v1/users/validate.json", key=key)
        self.key, self.tokens = key, None
        self.user = {"name": info["name"], "id": info["user_id"], "avatar": info.get("profile_url"),
                     "premium": bool(info.get("is_premium"))}
        self.save_login()
        return self.user

    def log_out(self):
        self.key, self.tokens, self.user = "", None, None
        LOGIN_FILE.unlink(missing_ok=True)

    # -- logging in on the website

    def token_request(self, fields):
        """Ask Nexus Mods for tokens. Answers {access_token, refresh_token, expires_in}."""
        data = urllib.parse.urlencode({"client_id": OAUTH_CLIENT_ID, **fields}).encode()
        request = urllib.request.Request(OAUTH_SITE + "/token", data, {
            "User-Agent": f"HomemadeModManager/{VERSION}", "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded",
            "Application-Name": "HomemadeModManager", "Application-Version": VERSION})
        try:
            with self.opener.open(request, timeout=30) as r:
                answer = json.load(r)
        except urllib.error.HTTPError as e:
            if 400 <= e.code < 500:
                raise NotLoggedIn("Nexus Mods ended the login. Log in again.")
            raise InstallError(f"Nexus Mods answered with error {e.code}")
        except (OSError, ValueError) as e:
            raise InstallError(f"can't reach Nexus Mods ({getattr(e, 'reason', e)})")
        if not isinstance(answer, dict) or not answer.get("access_token"):
            raise InstallError("Nexus Mods didn't send a login")
        return {"access": answer["access_token"],
                "refresh": answer.get("refresh_token") or (self.tokens or {}).get("refresh", ""),
                "expires": time.time() + int(answer.get("expires_in") or 3600)}

    def access_token(self, renew=False):
        with self.lock:  # several downloads and pages may ask at once
            tokens = self.tokens
            if not tokens:
                raise NotLoggedIn("Log in to Nexus Mods first.")
            if renew or time.time() > tokens["expires"] - 60:
                try:
                    self.tokens = self.token_request({"grant_type": "refresh_token",
                                                      "refresh_token": tokens["refresh"]})
                except NotLoggedIn:
                    self.log_out()  # access was taken back on the website
                    raise
                self.save_login()
            return self.tokens["access"]

    def log_in_website(self, cancelled, open_page=webbrowser.open):
        """Open Nexus Mods in the browser and wait for it to send the login back here."""
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        state, answer = secrets.token_urlsafe(24), {}

        class Callback(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                parts = urllib.parse.urlsplit(self.path)
                query = urllib.parse.parse_qs(parts.query)
                good = parts.path == "/callback" and query.get("state") == [state]
                if good and not answer:
                    answer.update(code=query.get("code", [""])[0], error=query.get("error", [""])[0])
                text = ("You're logged in. You can close this tab and go back to the mod manager."
                        if good and answer.get("code") else "The login didn't work. Go back to the "
                        "mod manager and try again.")
                body = (f"<!doctype html><meta charset=utf-8><title>Homemade Mod Manager</title>"
                        f"<body style='background:#131417;color:#e8e6df;font:16px sans-serif;"
                        f"padding:40px'>{html.escape(text)}").encode()
                self.send_response(200 if good else 400)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        try:
            server = http.server.HTTPServer(("127.0.0.1", OAUTH_PORT), Callback)
        except OSError:
            raise InstallError(f"another program is using port {OAUTH_PORT}, close it and try again")
        server.timeout = 0.5
        try:
            open_page(OAUTH_SITE + "/authorize?" + urllib.parse.urlencode({
                "client_id": OAUTH_CLIENT_ID, "response_type": "code", "scope": "",
                "redirect_uri": OAUTH_REDIRECT, "state": state,
                "code_challenge_method": "S256", "code_challenge": challenge}))
            end = time.time() + 600
            while not answer.get("code") and not answer.get("error"):
                if cancelled.is_set() or time.time() > end:
                    raise InstallError("The login was stopped.")
                server.handle_request()
        finally:
            server.server_close()
        if not answer.get("code"):
            raise InstallError("Nexus Mods didn't allow the login.")
        tokens = self.token_request({"grant_type": "authorization_code", "code": answer["code"],
                                     "redirect_uri": OAUTH_REDIRECT, "code_verifier": verifier})
        info = self.request("/v1/users/validate.json", token=tokens["access"])
        self.key, self.tokens = "", tokens
        self.user = {"name": info["name"], "id": info["user_id"], "avatar": info.get("profile_url"),
                     "premium": bool(info.get("is_premium"))}
        self.save_login()
        return self.user

    # -- browsing

    def search(self, text="", sort="Popular this month", category="", adult=False, page=0, size=12):
        field, days = SORTS[sort]
        rules = {"gameDomainName": [{"value": GAME_DOMAIN, "op": "EQUALS"}],
                 "status": [{"value": "published", "op": "EQUALS"}]}
        order = [{field: {"direction": "DESC"}}]
        if text:
            rules["nameStemmed"] = [{"value": text, "op": "MATCHES"}]
            days = 0
            if sort == "Popular this month":
                order = [{"endorsements": {"direction": "DESC"}}]
        if days:
            rules["createdAt"] = [{"value": str(int(time.time()) - days * 86400), "op": "GT"}]
        if category:
            rules["categoryName"] = [{"value": category, "op": "EQUALS"}]
        if not adult:
            rules["adultContent"] = [{"value": False, "op": "EQUALS"}]
        found = self.query(
            "query($f:ModsFilter,$s:[ModsSort!],$o:Int,$n:Int){mods(filter:$f,sort:$s,offset:$o,"
            f"count:$n){{totalCount nodes{{{MOD_FIELDS}}}}}}}",
            f=rules, s=order, o=page * size, n=size)["mods"]
        return found["nodes"], found["totalCount"]

    def categories(self):
        data = self.query(
            "query($f:ModsFilter,$c:ModsFacet){mods(filter:$f,facets:$c,count:1){facetsData}}",
            f={"gameDomainName": [{"value": GAME_DOMAIN, "op": "EQUALS"}]}, c={"categoryName": []})
        return sorted(data["mods"]["facetsData"]["categoryName"])

    def mod(self, mod_id):
        """A mod's page: details, requirements and the files that can be downloaded."""
        data = self.query(
            f"query($m:ID!,$g:ID!){{mod(modId:$m,gameId:$g){{{MOD_FIELDS} description "
            "modRequirements{nexusRequirements{nodes{modId modName notes gameId}} "
            "dlcRequirements{gameExpansion{name}}}} "
            "modFiles(modId:$m,gameId:$g){fileId name version category date sizeInBytes size "
            "description}}", m=str(mod_id), g=str(GAME_ID))
        order = ["MAIN", "UPDATE", "OPTIONAL", "MISCELLANEOUS"]
        files = [f for f in data["modFiles"] if f["category"] in order]
        files.sort(key=lambda f: (order.index(f["category"]), -f["date"]))
        mod, wanted = data["mod"], data["mod"]["modRequirements"] or {}
        mod["url"], mod["text"] = self.link(mod_id), plain_text(mod["description"])
        mod["needs"] = [{"id": int(r["modId"]), "name": r["modName"], "notes": r["notes"] or ""}
                        for r in (wanted.get("nexusRequirements") or {}).get("nodes") or []
                        if str(r["gameId"]) == str(GAME_ID)]
        mod["dlc"] = [d["gameExpansion"]["name"] for d in wanted.get("dlcRequirements") or []
                      if d.get("gameExpansion")]
        return mod, files

    def updates(self, mods):
        """Which installed files have a newer version: {record id: new version}."""
        found = {}
        for start in range(0, len(mods), 10):
            part = mods[start:start + 10]
            fields = " ".join(
                f'm{i}:modFiles(modId:"{int(m["nexus"]["mod_id"])}",gameId:"{GAME_ID}")'
                "{fileId version category date}" for i, m in enumerate(part))
            data = self.query(f"{{{fields}}}")
            for i, m in enumerate(part):
                files, mine = data[f"m{i}"] or [], m["nexus"]
                newest = max((f for f in files if f["category"] == "MAIN"),
                             key=lambda f: f["date"], default=None)
                # File names carry the upload time to the minute.
                own = next((f for f in files if f["fileId"] == mine.get("file_id")
                            or abs(f["date"] - mine.get("uploaded", 0)) < 90), None)
                if not newest or newest["date"] <= mine.get("uploaded", 0) + 90:
                    continue
                outdated = (own["category"] in ("OLD_VERSION", "ARCHIVED", "REMOVED") if own
                            else newest["version"] != mine.get("version"))
                if outdated:
                    found[m["id"]] = newest["version"]
        return found

    def image(self, url, size):
        """Download a picture, cached on disk, cropped to fill size."""
        from PIL import Image, ImageOps
        parts = urllib.parse.urlsplit(url or "")
        host = parts.hostname or ""
        allowed = any(host == site or host.endswith("." + site)
                      for site in ("nexusmods.com", "thunderstore.io"))
        if parts.scheme != "https" or not allowed:
            raise InstallError("no picture")
        cached = CACHE_DIR / hashlib.sha256(url.encode()).hexdigest()
        try:
            if cached.is_file():
                data = cached.read_bytes()
            else:
                request = urllib.request.Request(url, headers={
                    "User-Agent": f"HomemadeModManager/{VERSION}"})
                with urllib.request.urlopen(request, timeout=30) as r:
                    data = r.read(15_000_001)
                if len(data) > 15_000_000:
                    raise InstallError("picture too large")
                CACHE_DIR.mkdir(exist_ok=True)
                temp = cached.with_suffix("." + uuid.uuid4().hex)
                temp.write_bytes(data)
                os.replace(temp, cached)
            picture = Image.open(io.BytesIO(data))
            if picture.width * picture.height > 60_000_000:
                raise InstallError("picture too large")
            if host.endswith("thunderstore.io"):  # square icons, show them whole
                picture = ImageOps.contain(picture.convert("RGBA"), size)
                back = Image.new("RGB", size, "#26292f")
                back.paste(picture, ((size[0] - picture.width) // 2, (size[1] - picture.height) // 2),
                           picture)
                return back
            return ImageOps.fit(picture.convert("RGB"), size)
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as e:
            raise InstallError(f"picture not available ({e})")

    # -- downloading

    def download(self, mod_id, file_id, folder, progress, cancelled, key="", expires=""):
        """Save a file to the folder. Returns its path, its Nexus details and the mod's name."""
        base = f"games/{GAME_DOMAIN}/mods/{int(mod_id)}/files/{int(file_id)}"
        info = self.api(base + ".json")
        link = base + "/download_link.json"
        if key:
            link += "?" + urllib.parse.urlencode({"key": key, "expires": expires})
        url = self.api(link)[0]["URI"]
        if not url.lower().startswith("https://"):
            raise InstallError("Nexus Mods sent a download link that isn't secure")
        name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", info["file_name"]).strip(" .")
        if Path(name).suffix.lower() not in ARCHIVE_EXTS:
            raise InstallError(f"{name} isn't a .zip, .rar or .7z, get it from the website")
        size = int(info.get("size_in_bytes") or info["size_kb"] * 1024)
        exact = bool(info.get("size_in_bytes"))
        details = {"mod_id": int(mod_id), "file_id": int(file_id),
                   "version": info.get("version") or "", "uploaded": info["uploaded_timestamp"]}
        target = Path(folder) / name
        if not (exact and target.is_file() and target.stat().st_size == size):
            if target.exists():
                target = target.with_name(f"{target.stem} ({int(time.time())}){target.suffix}")
            self.fetch(url, target, size, exact, progress, cancelled)
        return str(target), details, info.get("name") or ""

    @staticmethod
    def fetch(url, target, size, exact, progress, cancelled):
        part = target.with_name(target.name + ".part")
        quoted = urllib.parse.quote(url, safe=":/?&=%+,;@!$'()*~#[]")
        request = urllib.request.Request(quoted, headers={"User-Agent": f"HomemadeModManager/{VERSION}"})
        done = 0
        try:
            with urllib.request.urlopen(request, timeout=60) as r, open(part, "wb") as f:
                if not size:
                    size = int(r.headers.get("Content-Length") or 0)
                    exact = size > 0
                while chunk := r.read(1 << 18):
                    if cancelled.is_set():
                        raise InstallError("the download was cancelled")
                    f.write(chunk)
                    done += len(chunk)
                    progress(done, max(size, done))
            if exact and done != size:
                raise InstallError("the download was cut short, try again")
            os.replace(part, target)
        except OSError as e:
            raise InstallError(f"the download failed ({getattr(e, 'reason', e)})")
        finally:
            part.unlink(missing_ok=True)


def plain_text(text):
    """Nexus descriptions mix BBCode and HTML. Turn them into readable text."""
    text = re.sub(r"\[(img|youtube|video)[^\]]*\].*?\[/\1\]", "", text, flags=re.I | re.S)
    text = re.sub(r"<br\s*/?>\s*\n?", "\n", text, flags=re.I).replace("[*]", "\n• ")
    text = re.sub(r"\[/?[a-z*][^\]\n]*\]|<[^>\n]+>", "", text, flags=re.I)
    text = html.unescape(html.unescape(text)).replace("﻿", "").replace("\r", "")
    text = re.sub(r"[ \t\xa0]+\n", "\n", text)
    text = re.sub(r"(\n• )\s+", r"\1", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def short_number(n):
    for limit, unit in ((1_000_000, "M"), (1_000, "k")):
        if n >= limit:
            return f"{n / limit:.1f}".rstrip("0").rstrip(".") + unit
    return str(n)


# ------------------------------------------------------ links from the websites

CLASSES = r"Software\Classes"
NXM, THUNDER_LINK = "nxm", "ror2mm"  # "Mod manager download" on Nexus, "Install with App" on Thunderstore
SAFE_LINK = re.compile(r"(?:nxm|ror2mm)://[\w.\-/?=&%+~]+", re.I | re.A)  # what may reach another program


def link_command(scheme=NXM):
    """The program Windows starts for nxm:// or ror2mm:// links."""
    try:
        return winreg.QueryValue(winreg.HKEY_CURRENT_USER, rf"{CLASSES}\{scheme}\shell\open\command")
    except OSError:
        return ""


def own_link_command():
    if FROZEN:
        return f'"{PROGRAM}" "%1"'
    return f'"{windowless_python()}" "{PROGRAM}" "%1"'


def handles_links(scheme=NXM):
    return link_command(scheme).lower() == own_link_command().lower()


def set_link_command(command, scheme=NXM):
    base = rf"{CLASSES}\{scheme}"
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, base) as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, "URL:NXM Protocol" if scheme == NXM else f"URL:{scheme}")
        winreg.SetValueEx(key, "URL Protocol", 0, winreg.REG_SZ, "")
    winreg.SetValue(winreg.HKEY_CURRENT_USER, base + r"\shell\open\command", winreg.REG_SZ, command)


def take_links(settings, scheme=NXM):
    """Become the handler for these links, remembering the program that had them before."""
    if not handles_links(scheme):
        settings[scheme + "_previous"] = link_command(scheme)
        set_link_command(own_link_command(), scheme)


def thunder_manager(previous):
    """The manager that gets Thunderstore links back. A portable r2modman registers a temporary
    copy of itself that is gone later, so look for an installed one then."""
    program = re.match(r'"([^"]+)"|(\S+)', previous)
    if program and os.path.isfile(program[1] or program[2]):
        return previous
    local = os.environ.get("LOCALAPPDATA", "")
    for spot in (r"Programs\r2modman\r2modman.exe", r"Gale\gale.exe"):
        if local and os.path.isfile(os.path.join(local, spot)):
            return f'"{os.path.join(local, spot)}" "%1"'
    return ""


def give_links_back(settings, scheme=NXM):
    if not handles_links(scheme):
        return  # another program took over in the meantime, leave it alone
    previous = settings[scheme + "_previous"]
    if scheme == THUNDER_LINK:
        previous = thunder_manager(previous)
    if previous:
        set_link_command(previous, scheme)
        return
    for sub in (r"\shell\open\command", r"\shell\open", r"\shell", r"\DefaultIcon", ""):
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, rf"{CLASSES}\{scheme}{sub}")
        except FileNotFoundError:
            pass


def parse_thunder_link(link):
    """Read ror2mm://v1/install/thunderstore.io/Author/Mod/1.0.0/ as (mod, version), or None."""
    m = re.fullmatch(r"ror2mm://v1/install/(?:[\w-]+\.)?thunderstore\.io/([\w.]+)/(\w+)/(\d+\.\d+\.\d+)/?",
                     link, re.I | re.A)
    return (f"{m[1]}-{m[2]}", m[3]) if m else None


def parse_link(link):
    """Read nxm://game/mods/1/files/2?key=..&expires=.. Returns None if it isn't one."""
    parts = urllib.parse.urlsplit(link)
    m = re.fullmatch(r"/mods/(\d{1,9})/files/(\d{1,9})/?", parts.path)
    if parts.scheme.lower() != "nxm" or not m:
        return None
    query = urllib.parse.parse_qs(parts.query)
    return {"game": parts.netloc.lower(), "mod_id": int(m[1]), "file_id": int(m[2]),
            "key": query.get("key", [""])[0], "expires": query.get("expires", [""])[0]}


def pass_link_on(link, settings):
    """Links for other games go to the program that handled them before, such as MO2."""
    command = settings["nxm_previous"]
    if not command or '"' in link:
        return False
    # The link is already checked to be a plain nxm:// address without quotes.
    try:
        subprocess.Popen(command.replace("%1", link), creationflags=NO_WINDOW)
        return True
    except OSError:
        return False


def deliver_link(link):
    """Leave a link for the window that is already open."""
    LINKS_DIR.mkdir(exist_ok=True)
    temp = LINKS_DIR / f"{uuid.uuid4().hex}.tmp"
    temp.write_text(link, "utf-8")
    temp.rename(temp.with_suffix(".nxm"))


def waiting_links():
    links = []
    for path in sorted(LINKS_DIR.glob("*.nxm")) if LINKS_DIR.is_dir() else []:
        try:
            links.append(path.read_text("utf-8"))
            path.unlink()
        except OSError:
            pass
    return links


# ----------------------------------------------------------------------- games

THUNDERSTORE = "https://thunderstore.io"
CYBERPUNK = "cyberpunk2077"
LOADERS = {"bepinex": "BepInEx", "melonloader": "MelonLoader", "recursive-melonloader": "MelonLoader"}
PACKAGE_FILES = {"manifest.json", "readme.md", "icon.png"}


class Cyberpunk:
    """Cyberpunk 2077: mods come from Nexus Mods and are sorted by their folders."""

    id, name, store, loader = CYBERPUNK, "Cyberpunk 2077", "Nexus Mods", ""
    exes = ["Cyberpunk2077.exe"]
    mods_dir = "archive/pc/mod"
    mod_dirs = SWEEP_DIRS
    sweeps = True

    def __init__(self, settings):
        self.settings = settings

    @property
    def folder(self):
        return self.settings["game_folder"]

    def set_folder(self, path):
        self.settings["game_folder"] = path

    def valid(self, folder):
        return is_game(folder)

    def analyse(self, names, pick=None, package="", name=""):
        return analyse(names, pick)

    def launch(self):
        launch_game(self.folder)


class ThunderGame:
    """A game from Thunderstore's public list, which says where each kind of file belongs."""

    store, sweeps = "Thunderstore", False

    def __init__(self, info, loaders, settings, folder, steam=""):
        self.id, self.name, self.exes = info["id"], info["name"], info["exes"]
        self.kind, self.loader = info["loader"], LOADERS[info["loader"]]
        self.rules, self.skip = info["rules"], {s.lower() for s in info["skip"]}
        self.loaders, self.settings, self.found, self.steam = loaders, settings, folder, steam
        self.mod_dirs = (["BepInEx/plugins", "BepInEx/patchers"] if self.loader == "BepInEx"
                         else ["Mods", "Plugins"])
        self.mods_dir = self.mod_dirs[0]

    @property
    def folder(self):
        return self.settings["game_folders"].get(self.id) or self.found

    def set_folder(self, path):
        self.settings["game_folders"][self.id] = path

    def valid(self, folder):
        return any(os.path.isfile(os.path.join(folder, exe)) for exe in self.exes)

    def loader_ready(self):
        part = "BepInEx/core" if self.loader == "BepInEx" else "MelonLoader"
        return os.path.isdir(os.path.join(self.folder, part))

    def launch(self):
        if self.steam:
            os.startfile(f"steam://rungameid/{int(self.steam)}")
            return
        exe = next((e for e in self.exes if os.path.isfile(os.path.join(self.folder, e))), None)
        if not exe:
            raise OSError(f"{self.exes[0]} was not found")
        subprocess.Popen([os.path.join(self.folder, exe)], cwd=self.folder)

    # -- where files go

    def analyse(self, names, pick=None, package="", name=""):
        """Like analyse() for Cyberpunk. package is set when Thunderstore says what this is."""
        paths = []
        for item in names:
            parts = [p for p in item.replace("\\", "/").split("/") if p not in ("", ".")]
            if not parts:
                continue
            if ".." in parts or any(":" in p for p in parts):
                return Layout(MANUAL, "archive contains unsafe paths")
            if parts[-1].lower() not in JUNK_NAMES and parts[0] != "__MACOSX":
                paths.append(SourcePath(parts, "/".join(parts)))
        if not paths:
            return Layout(NOT_MOD)
        if not package:
            paths = self.unwrap(paths)
            tops = {p[0].lower() for p in paths}
            listed = {"manifest.json", "icon.png"} <= tops
            exts = {os.path.splitext(p[-1])[1].lower() for p in paths}
            framed = tops & {"bepinex", "melonloader", "mods", "plugins", "patchers", "userlibs"}
            if not listed and (".dll" not in exts or ".exe" in exts
                               or name.endswith("(folder)") and not framed):
                return Layout(NOT_MOD)
            if analyse(names).status == NEW:
                return Layout(NOT_MOD)  # a Cyberpunk mod
            choice = f"Install it to {self.name}"
            if pick != choice:
                return Layout(MANUAL, "doesn't say which game it's for, install it to confirm",
                              options=[choice])
        files = self.loader_files(paths, package)
        if files is None:
            files = self.mod_files(paths, package or self.folder_name(name))
        if not files:
            return Layout(MANUAL, "there is nothing to install in it")
        unique = {rel.lower(): (src, rel) for src, rel in files}
        return Layout(NEW, "", list(unique.values()))

    def unwrap(self, paths):
        """Drop folders that only wrap the mod, such as the one made by 'Extract to ...'."""
        known = {"bepinex", "melonloader", "userdata", "mods", "plugins"}
        known |= {r["route"].rsplit("/", 1)[-1].lower() for r in self.rules}
        depth = 0
        while (all(len(p) > depth + 1 for p in paths) and len({p[depth].lower() for p in paths}) == 1
               and paths[0][depth].lower() not in known):
            depth += 1
        return [SourcePath(p[depth:], p.source) for p in paths]

    @staticmethod
    def folder_name(name):
        name = re.sub(r" \(folder\)$", "", name)
        if Path(name).suffix.lower() in ARCHIVE_EXTS:
            name = Path(name).stem
        return package_from_name(name)[0] or re.sub(r"[^\w. -]", "_", name).strip(" .") or "Mod"

    def loader_files(self, paths, package):
        """Files of BepInEx or MelonLoader itself, which go next to the game. None for mods."""
        if package.lower() in self.loaders:
            root = [p for p in self.loaders[package.lower()].lower().split("/") if p]
        else:
            # Recognised by the file that starts it, with its folder next to it.
            spots = [p[:-1] for p in paths if p[-1].lower() in ("winhttp.dll", "version.dll")]
            spots = [s for s in spots if any(
                len(p) > len(s) + 1 and p[:len(s)] == s and p[len(s)].lower() == self.loader.lower()
                for p in paths)]
            if not spots:
                return None
            root = [x.lower() for x in spots[0]]
        files = []
        for p in paths:
            rest = p[len(root):]
            if [x.lower() for x in p[:len(root)]] != root or not rest:
                continue
            if len(rest) == 1 and rest[0].lower() in PACKAGE_FILES:
                continue
            if self.loader == "MelonLoader" and rest[0].lower() not in (
                    "melonloader", "version.dll", "winhttp.dll"):
                continue
            files.append((p.source, "/".join(rest)))
        return files

    def mod_files(self, paths, mod):
        """Sort a mod's files the way Thunderstore's own rules describe."""
        files = []
        for p in paths:
            if len(p) == 1 and p[0].lower() in self.skip:
                continue
            if self.kind == "recursive-melonloader":
                rel = (["UserData", mod, *p[1:]] if p[0].lower() == "userdata" and len(p) > 1
                       else ["Mods", mod, *p])
            else:
                rule, rest = self.rule_for(p)
                if not rule:
                    continue
                rel = rule["route"].split("/")
                if rule["how"] == "subdir":
                    rel += [mod, *rest]
                elif rule["how"] == "subdir-no-flatten":
                    rel += [mod, *p]
                else:
                    rel += rest
            files.append((p.source, "/".join(rel)))
        return files

    def rule_for(self, p):
        """The rule a file falls under, and the part of its path that is kept."""
        for i, folder in enumerate(p[:-1]):
            hits = [r for r in self.rules if r["route"].rsplit("/", 1)[-1].lower() == folder.lower()]
            if hits:
                here = [x.lower() for x in reversed(p[:i + 1])]

                def fit(rule):
                    count = 0
                    for a, b in zip(here, reversed(rule["route"].lower().split("/"))):
                        if a != b:
                            break
                        count += 1
                    return count
                return max(hits, key=fit), p[i + 1:]
        best, size = None, 0
        for rule in self.rules:
            for ext in rule["exts"]:
                if p[-1].lower().endswith(ext.lower()) and len(ext) >= size:
                    best, size = rule, len(ext)
        return best or next((r for r in self.rules if r["default"]), None), p[-1:]

    def health(self):
        if self.loader_ready():
            return [(f"{self.loader} is installed", "ok")]
        return [(f"{self.loader} isn't installed yet, it comes with your first mod", "new")]


class GarrysMod:
    """Garry's Mod with local addons only: folders and .gma files in garrysmod/addons."""

    id, name, store, loader, steam = "garrys-mod", "Garry's Mod", "", "", "4000"
    exes = ["gmod.exe", "hl2.exe"]
    mods_dir = "garrysmod/addons"
    mod_dirs = [mods_dir]
    sweeps = False
    whole_folders = True            # an addon is everything in its folder, also files added later
    loose_exts = {".gma", ".bsp"}   # these are mods without being in an archive
    PROOF = {"lua": {".lua"}, "gamemodes": {".lua", ".txt"}, "materials": {".vmt", ".vtf"},
             "models": {".mdl"}, "sound": {".wav", ".mp3", ".ogg"}, "maps": {".bsp"},
             "particles": {".pcf"}, "resource": {".ttf", ".otf"}}
    LUA_DIRS = {"autorun", "weapons", "entities", "effects", "vgui", "includes", "postprocess", "matproxy"}
    PROGRAMS = {".exe", ".bat", ".cmd", ".ps1", ".vbs", ".scr", ".msi", ".lnk"}

    def __init__(self, settings, folder):
        self.settings, self.found = settings, folder

    @property
    def folder(self):
        return self.settings["game_folders"].get(self.id) or self.found

    def set_folder(self, path):
        self.settings["game_folders"][self.id] = path

    def valid(self, folder):
        return (os.path.isfile(os.path.join(folder, "garrysmod", "gameinfo.txt"))
                and any(os.path.isfile(os.path.join(folder, e)) for e in self.exes))

    def launch(self):
        os.startfile(f"steam://rungameid/{self.steam}")

    def addon_of(self, rel):
        """The addon folder or .gma a file in the game belongs to. Blank outside garrysmod/addons."""
        parts = rel.split("/")
        return "/".join(parts[:3]) if rel.lower().startswith(self.mods_dir + "/") else ""

    @staticmethod
    def addon_name(name):
        name = re.sub(r"[-_ ](master|main)$", "", ThunderGame.folder_name(name), flags=re.I)
        return re.sub(r"\s+", "_", name.lower())  # the game wants lowercase folder names

    def root_of(self, p):
        """How many folders are above this file's addon folder content, or None."""
        ext = os.path.splitext(p[-1])[1].lower()
        i = next((i for i, part in enumerate(p[:-1]) if part.lower() in self.PROOF), None)
        return i if i is not None and ext in self.PROOF[p[i].lower()] else None

    def analyse(self, names, pick=None, package="", name=""):
        paths = []
        for item in names:
            parts = [p for p in item.replace("\\", "/").split("/") if p not in ("", ".")]
            if not parts:
                continue
            if ".." in parts or any(":" in p for p in parts):
                return Layout(MANUAL, "archive contains unsafe paths")
            if (parts[-1].lower() not in JUNK_NAMES and parts[0] != "__MACOSX"
                    and not any(p.lower().startswith(".git") for p in parts)):
                paths.append(parts)
        ext = lambda p: os.path.splitext(p[-1])[1].lower()
        roots = {}
        for p in paths:
            depth = self.root_of(p)
            if depth is not None:
                roots.setdefault(tuple(x.lower() for x in p[:depth]), p[:depth])
        files, sure = [], True
        if roots:
            lower = {"/".join(p).lower() for p in paths}
            for key in roots:
                at = "/".join((*key, ""))
                sure &= (at + "addon.json" in lower or at + "addon.txt" in lower
                         or any(n.startswith(at + "gamemodes/") for n in lower)
                         or any(n.startswith(f"{at}lua/{d}/") for d in self.LUA_DIRS for n in lower))
            targets = {}
            for key, root in roots.items():
                own = root[-1] if root and root[-1].lower() not in ("garrysmod", "addons") else name
                targets[key] = self.addon_name(own)
            if len(set(targets.values())) < len(targets):
                return Layout(MANUAL, "contains several copies of the same addon, extract the one you want")
            for p in paths:
                low = tuple(x.lower() for x in p)
                key = max((k for k in roots if low[:len(k)] == k), key=len, default=None)
                if key is None:
                    continue
                rest = p[len(key):]
                if low[len(key):-1] == ("lua", "bin") and ext(p) == ".dll":
                    rel = ["garrysmod", *rest]  # the game doesn't load modules from addon folders
                else:
                    rel = [*self.mods_dir.split("/"), targets[key], *rest]
                files.append(("/".join(p), "/".join(rel)))
        elif packed := [p for p in paths if ext(p) == ".gma"]:
            files = [("/".join(p), f"{self.mods_dir}/{p[-1]}") for p in packed]
        elif maps := [p for p in paths if ext(p) in (".bsp", ".nav")]:
            if any(ext(p) == ".bsp" for p in maps):
                sure = False  # other Source games use the same kind of map
                addon = self.addon_name(re.sub(r"\.bsp$", "", name, flags=re.I))
                files = [("/".join(p), f"{self.mods_dir}/{addon}/maps/{p[-1]}") for p in maps]
        if not files:
            return Layout(NOT_MOD)
        if programs := [src for src, _ in files if ext([src]) in self.PROGRAMS]:
            return Layout(MANUAL, f"contains a program ({programs[0].rsplit('/', 1)[-1]}), "
                                  "addons don't need one")
        if len({rel.lower() for _, rel in files}) < len(files):
            return Layout(MANUAL, "contains several files with the same name")
        if not sure:
            if analyse(names).status == NEW:
                return Layout(NOT_MOD)  # a Cyberpunk mod
            choice = f"Install it to {self.name}"
            if pick != choice:
                return Layout(MANUAL, "doesn't say which game it's for, install it to confirm",
                              options=[choice])
        return Layout(NEW, "", files)


class SourcePath(list):
    """Path parts inside the mod, remembering the full path in the archive."""

    def __init__(self, parts, source):
        super().__init__(parts)
        self.source = source


def package_from_name(name):
    """Thunderstore names its files Author-Mod-1.2.3. Returns (Author-Mod, 1.2.3) or two blanks."""
    m = re.fullmatch(r"([\w.]+-\w+)-(\d+\.\d+\.\d+)(?: \(\d+\))?", name, re.A)
    return (m[1], m[2]) if m else ("", "")


# -- finding games

def read_game_list(data):
    """Keep what this app needs from Thunderstore's list, and only games it can handle."""
    def flatten(rules, base=""):
        for r in rules:
            route = f"{base}/{r['route']}" if base else r["route"]
            yield {"route": route, "how": r["trackingMethod"], "exts": r["defaultFileExtensions"],
                   "default": bool(r.get("isDefaultLocation"))}
            yield from flatten(r["subRoutes"], route)

    games = []
    for entry in data["games"].values():
        for g in entry.get("r2modman") or []:
            slug = re.match(r"https://thunderstore\.io/c/([\w-]+)/", g["packageIndex"])
            exes = [e for e in g["exeNames"] if re.fullmatch(r"[^\\/:*?\"<>|]+\.exe", e, re.I)]
            rules = list(flatten(g["installRules"]))
            safe = all(re.fullmatch(r"[\w .-]+(/[\w .-]+)*", r["route"])
                       and ".." not in r["route"] for r in rules)
            known = all(r["how"] in ("subdir", "subdir-no-flatten", "state", "none") for r in rules)
            if not (slug and exes and safe and known and g["packageLoader"] in LOADERS
                    and g["gameInstanceType"] == "game"):
                continue
            ids = {p: [str(d["identifier"]) for d in g["distributions"]
                       if d["platform"] == p and d.get("identifier")]
                   for p in ("steam", "epic-games-store")}
            games.append({"id": slug[1], "name": g["meta"]["displayName"], "exes": exes,
                          "folder": g["steamFolderName"], "loader": g["packageLoader"],
                          "steam": ids["steam"], "epic": ids["epic-games-store"], "rules": rules,
                          "skip": g.get("relativeFileExclusions") or []})
    loaders = {p["packageId"].lower(): p["rootFolder"] for p in data["modloaderPackages"]}
    return {"games": games, "loaders": loaders, "checked": time.time()}


def update_game_list():
    request = urllib.request.Request(THUNDERSTORE + "/api/experimental/schema/dev/latest/",
                                     headers={"User-Agent": f"HomemadeModManager/{VERSION}"})
    try:
        with urllib.request.urlopen(request, timeout=60) as r:
            found = read_game_list(json.load(r))
        save_json(GAMES_FILE, found)
        return found
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise InstallError(f"can't get the list of games ({getattr(e, 'reason', e)})")


def saved_game_list():
    try:
        found = load_json(GAMES_FILE, {})
        if found.get("games"):
            return found
    except (OSError, ValueError, AttributeError):
        pass
    return {"games": [], "loaders": {}, "checked": 0}


def steam_games():
    """Installed Steam games: [(app id, folder)]"""
    out = []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
            steam = winreg.QueryValueEx(k, "SteamPath")[0]
        text = Path(steam, "steamapps", "libraryfolders.vdf").read_text("utf-8", "replace")
    except OSError:
        return out
    folders = [steam] + [p.replace("\\\\", "\\") for p in re.findall(r'"path"\s+"([^"]+)"', text)]
    for library in {os.path.normcase(os.path.normpath(p)): p for p in folders}.values():
        for manifest in Path(library, "steamapps").glob("appmanifest_*.acf"):
            try:
                text = manifest.read_text("utf-8", "replace")
            except OSError:
                continue
            app = re.search(r'"appid"\s+"(\d+)"', text)
            folder = re.search(r'"installdir"\s+"([^"]+)"', text)
            if app and folder:
                out.append((app[1], os.path.normpath(
                    os.path.join(library, "steamapps", "common", folder[1]))))
    return out


def epic_games():
    """Installed Epic games: {app name: folder}"""
    out = {}
    folder = Path(os.environ.get("ProgramData", r"C:\ProgramData"),
                  "Epic", "EpicGamesLauncher", "Data", "Manifests")
    for item in folder.glob("*.item"):
        try:
            info = json.loads(item.read_text("utf-8"))
            out[info["AppName"]] = os.path.normpath(info["InstallLocation"])
        except (OSError, ValueError, KeyError):
            continue
    return out


def find_cyberpunk():
    """Cyberpunk's folder from Steam, Epic or GOG, or an empty string."""
    spots = [folder for app, folder in steam_games() if app == "1091500"] + list(epic_games().values())
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SOFTWARE\WOW6432Node\GOG.com\Games\1423049311") as k:
            spots.append(os.path.normpath(winreg.QueryValueEx(k, "path")[0]))
    except OSError:
        pass
    return next((s for s in spots if is_game(s)), "")


def find_games(listed, settings):
    """Cyberpunk, plus every installed game this app knows."""
    steam, epic = steam_games(), epic_games()
    names = [e.lower() for g in listed["games"] for e in set(g["exes"])]
    by_exe = {}  # demos have another Steam id, but the same program
    for app, folder in steam:
        try:
            for e in os.scandir(folder):
                if e.name.lower().endswith(".exe"):
                    by_exe.setdefault(e.name.lower(), (folder, app))
        except OSError:
            pass
    found = {}
    for g in listed["games"]:
        spots = []
        for app, folder in steam:
            if app in g["steam"]:
                nested = os.path.join(os.path.dirname(folder), g["folder"])
                spots += [(os.path.normpath(nested), app), (folder, app)]
        spots += [(epic[i], "") for i in g["epic"] if i in epic]
        spots += [by_exe[e.lower()] for e in g["exes"] if e.lower() in by_exe
                  and names.count(e.lower()) == 1 and e.lower() != "game.exe"]
        if saved := settings["game_folders"].get(g["id"]):
            app = next((a for f, a in spots if os.path.normcase(f) == os.path.normcase(saved)), "")
            spots.insert(0, (saved, app))
        for folder, app in spots:
            if any(os.path.isfile(os.path.join(folder, e)) for e in g["exes"]):
                found.setdefault(g["id"], ThunderGame(g, listed["loaders"], settings, folder, app))
                break
    gmod = GarrysMod(settings, next((f for app, f in steam if app == GarrysMod.steam), ""))
    if gmod.valid(gmod.folder):
        found[gmod.id] = gmod
    return [Cyberpunk(settings)] + sorted(found.values(), key=lambda g: g.name.lower())


def game_in_folder(folder, listed):
    """Which game from the list is in this folder, or None."""
    hits = [g for g in listed["games"]
            if any(os.path.isfile(os.path.join(folder, e)) for e in g["exes"])]
    name = os.path.basename(folder).lower()
    return next((g for g in hits if g["folder"].rsplit("/", 1)[-1].lower() == name),
                hits[0] if hits else None)


# ---------------------------------------------------------------- Thunderstore

class Thunderstore:
    """Thunderstore needs no login. Mods are named Author-Mod."""

    SORTS = {"Most downloaded": "most-downloaded", "Top rated": "top-rated",
             "Recently updated": "last-updated", "Newest": "newest"}
    size = 20

    def __init__(self, game):
        self.game = game
        self.tags = {}

    def get(self, path):
        request = urllib.request.Request(THUNDERSTORE + path, headers={
            "User-Agent": f"HomemadeModManager/{VERSION}", "Accept": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            raise InstallError("that isn't on Thunderstore any more" if e.code == 404
                               else f"Thunderstore answered with error {e.code}")
        except (OSError, ValueError) as e:
            raise InstallError(f"can't reach Thunderstore ({getattr(e, 'reason', e)})")

    @staticmethod
    def path(mod_id):
        if not re.fullmatch(r"[\w.]+-\w+", mod_id, re.A):
            raise InstallError(f"{mod_id} isn't a Thunderstore mod")
        return "/".join(mod_id.split("-"))

    def link(self, mod_id):
        return f"{THUNDERSTORE}/c/{self.game.id}/p/{self.path(mod_id)}/"

    @staticmethod
    def card(m):
        return {"modId": f"{m['namespace']}-{m['name']}", "name": m["name"].replace("_", " "),
                "summary": m["description"] or "", "author": m["namespace"],
                "downloads": m["download_count"], "endorsements": m["rating_count"],
                "thumbnailUrl": m["icon_url"], "pictureUrl": m["icon_url"]}

    def search(self, text="", sort="Most downloaded", category="", adult=False, page=0, size=20):
        query = {"page": page + 1, "ordering": self.SORTS[sort]}
        if text:
            query["q"] = text
        if category in self.tags:
            query["included_categories"] = self.tags[category]
        if adult:
            query["nsfw"] = "True"
        found = self.get(f"/api/cyberstorm/listing/{self.game.id}/?{urllib.parse.urlencode(query)}")
        # Other mod managers are listed on every game's page, but they aren't mods.
        managers = ("ebkr-r2modman", "Kesomannen-GaleModManager")
        cards = [self.card(m) for m in found["results"]]
        return [c for c in cards if c["modId"] not in managers], found["count"]

    def categories(self):
        found = self.get(f"/api/cyberstorm/community/{self.game.id}/filters/")
        self.tags = {c["name"]: c["id"] for c in found["package_categories"]}
        return sorted(self.tags)

    def mod(self, mod_id):
        m = self.get(f"/api/cyberstorm/listing/{self.game.id}/{self.path(mod_id)}/")
        version = m["latest_version_number"]
        try:
            text = self.get(f"/api/experimental/package/{self.path(mod_id)}/{version}/readme/")
            text = plain_markdown(text.get("markdown") or "")
        except InstallError:
            text = ""
        day = datetime.fromisoformat(m["version_created"])
        mod = {**self.card(m), "version": version, "updatedAt": m["version_created"],
               "url": self.link(mod_id), "text": text, "dlc": [],
               "needs": [{"id": f"{d['namespace']}-{d['name']}", "name": d["name"].replace("_", " "),
                          "notes": ""} for d in m["dependencies"]]}
        return mod, [{"fileId": version, "name": mod["name"], "version": version, "category": "MAIN",
                      "sizeInBytes": m["size"], "date": day.timestamp(), "description": ""}]

    def latest(self, mod_id):
        return self.get(f"/api/experimental/package/{self.path(mod_id)}/")["latest"]

    def communities(self, mod_id):
        """The games a mod is listed for. Links from the website don't say which one."""
        found = self.get(f"/api/experimental/package/{self.path(mod_id)}/")
        return [c["community"] for c in found["community_listings"]]

    def updates(self, mods):
        found = {}
        for m in mods:
            newest = self.latest(m["mod_id"])["version_number"]
            if version_key(newest) > version_key(m["version"]):
                found[m["id"]] = newest
        return found

    def collect(self, mod_id, have, folder, progress, cancelled, version=""):
        """Download a mod and everything it needs. Returns them in the order to install."""
        have = {h.lower() for h in have}
        order, seen = [], set()
        ready = self.game.loader_ready()

        def visit(name, wanted=False):
            low = name.lower()
            if low in seen or not wanted and (low in have or ready and low in self.game.loaders):
                return
            seen.add(low)
            if wanted and version:
                info = self.get(f"/api/experimental/package/{self.path(name)}/{version}/")
            else:
                info = self.latest(name)
            needs = [d.rsplit("-", 1)[0] for d in info["dependencies"]]
            for need in needs:
                visit(need)
            order.append({"name": f"{info['namespace']}-{info['name']}", "needs": needs,
                          "version": info["version_number"], "url": info["download_url"]})

        visit(mod_id, True)
        if not ready and not any(n in self.game.loaders for n in seen | have):
            # The mod doesn't mention the loader, but nothing works without it.
            word = "BepInExPack" if self.game.loader == "BepInEx" else "MelonLoader"
            loader = next((m["modId"] for m in self.search(word)[0]
                           if m["modId"].lower() in self.game.loaders), None)
            if not loader:
                raise InstallError(f"{self.game.name} needs {self.game.loader}, but Thunderstore "
                                   "doesn't list one for it")
            mods, order[:] = order[:], []
            visit(loader)
            order += mods
        for item in order:
            url = item.pop("url")
            if not url.startswith(THUNDERSTORE + "/"):
                raise InstallError("Thunderstore sent an unexpected download link")
            item["path"] = str(Path(folder, f"{item['name']}-{item['version']}.zip"))
            Nexus.fetch(url, Path(item["path"]), 0, False, progress, cancelled)
        return order


def version_key(version):
    return [int(n) for n in re.findall(r"\d+", version or "")]


def plain_markdown(text):
    """Thunderstore readmes are Markdown. Turn them into readable text."""
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text.replace("\r", ""))
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"^ {0,3}(#{1,6} +|> ?|```.*$)", "", text, flags=re.M)
    text = re.sub(r"^(\s*)[*+-] +", r"\1• ", text, flags=re.M)
    text = re.sub(r"(\*\*|__|`)(.+?)\1", r"\2", text)
    text = html.unescape(re.sub(r"<[^>\n]+>", "", text))
    return re.sub(r"\n\s*\n\s*\n+", "\n\n", text).strip()
# -------------------------------------------------------------------------- GUI

BG, PANEL, FIELD, LINE = "#131417", "#1c1e22", "#26292f", "#343841"
TEXT, MUTED, ACCENT, ACCENT_HOVER = "#e8e6df", "#9297a1", "#f2e205", "#cfc104"
GOOD, WARN, DANGER = "#5fd38a", "#ff9d5c", "#e5484d"
STATUS_COLORS = {NEW: ACCENT, INSTALLED: GOOD, NOT_MOD: "#777c86", MANUAL: WARN}
PAGES = ("My mods", "Install", "Browse", "Settings", "Credits")
ADD_GAME = "Add a game..."


def build_app(first_link=""):
    import tkinter as tk
    from tkinter import filedialog, ttk
    import customtkinter as ctk
    from PIL import Image, ImageDraw, ImageTk

    ctk.set_appearance_mode("dark")
    if FROZEN:  # otherwise games and WinRAR would look for their files inside this .exe
        ctypes.windll.kernel32.SetDllDirectoryW(None)

    def switch_picture(on, scale):
        """A small on/off switch for the mod list."""
        big = Image.new("RGBA", (136, 72), (0, 0, 0, 0))
        draw = ImageDraw.Draw(big)
        draw.rounded_rectangle((0, 0, 135, 71), 36, fill=ACCENT if on else "#50555f")
        x = 68 if on else 4
        draw.ellipse((x, 4, x + 63, 67), fill="#131417" if on else "#c9ccd3")
        return ImageTk.PhotoImage(big.resize((int(34 * scale), int(18 * scale)), Image.LANCZOS))

    def round_picture(picture, size):
        big = picture.resize((size * 4, size * 4), Image.LANCZOS).convert("RGBA")
        mask = Image.new("L", big.size, 0)
        ImageDraw.Draw(mask).ellipse((0, 0, size * 4 - 1, size * 4 - 1), fill=255)
        big.putalpha(mask)
        return big.resize((size * 2, size * 2), Image.LANCZOS)

    def app_icon():
        big = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
        draw = ImageDraw.Draw(big)
        draw.polygon([(0, 0), (256, 0), (256, 196), (196, 256), (0, 256)], fill=ACCENT)
        draw.polygon([(112, 52), (144, 52), (144, 128), (184, 128), (128, 192), (72, 128), (112, 128)],
                     fill=BG)
        draw.rectangle((64, 206, 178, 222), fill=BG)
        return big.resize((64, 64), Image.LANCZOS)

    class ScrollPage(ctk.CTkScrollableFrame):
        """The toolkit's scrolling page moves very little per wheel notch, so this one moves further."""

        def _mouse_wheel_all(self, event):
            canvas = self._parent_canvas
            if self._check_if_valid_scroll(event.widget) and canvas.yview() != (0.0, 1.0):
                canvas.yview("scroll", -int(event.delta * 0.8), "units")
                canvas.update_idletasks()

    class CardList(tk.Canvas):
        """The mods in Browse, drawn on one surface. Separate widgets smear when they scroll."""
        NOTCH = 170  # how far one wheel notch goes

        def __init__(self, parent, app):
            super().__init__(parent, bg=BG, highlightthickness=0, bd=0, yscrollincrement=1)
            self.app, self.scale = app, ctk.ScalingTracker.get_window_scaling(app)
            self.family = ctk.CTkFont().cget("family")
            self.mods, self.have = [], ()
            self.drawn = 0       # goes up with every redraw, so late pictures of an old list are dropped
            self.drawn_width = 0
            self.pictures, self.panels = {}, {}
            self.height = 0
            self.goal = None     # where the wheel is taking the list
            self.resizing = None
            self.bind("<Configure>", self.resized)
            self.bind("<MouseWheel>", self.wheel)
            self.tag_bind("card", "<Button-1>", self.clicked)
            self.tag_bind("card", "<Enter>", lambda e: self.configure(cursor="hand2"))
            self.tag_bind("card", "<Leave>", lambda e: self.configure(cursor=""))

        def show(self, mods, have):
            self.mods, self.have, self.goal = list(mods), have, None
            self.yview_moveto(0)
            self.draw()

        def resized(self, event):
            if event.width != self.drawn_width:
                if self.resizing:
                    self.after_cancel(self.resizing)
                self.resizing = self.after(80, self.draw)

        def font(self, size, bold=False):
            return (self.family, -round(size * self.scale), "bold" if bold else "normal")

        def panel(self, width, height):
            """A rounded card background."""
            if (width, height) not in self.panels:
                big = Image.new("RGB", (width * 2, height * 2), BG)
                ImageDraw.Draw(big).rounded_rectangle((0, 0, width * 2 - 1, height * 2 - 1),
                                                      int(16 * self.scale), fill=PANEL)
                self.panels[width, height] = ImageTk.PhotoImage(
                    big.resize((width, height), Image.LANCZOS), master=self)
            return self.panels[width, height]

        def draw(self):
            self.resizing = None
            width = self.winfo_width()
            if width < 50:  # not on screen yet, <Configure> draws it later
                return
            place = self.canvasy(0) / self.height if self.height else 0
            self.drawn += 1
            self.drawn_width = width
            self.delete("all")
            self.pictures, self.panels = {}, {}
            self.configure(cursor="")
            px = lambda n: round(n * self.scale)
            gap, pad = px(10), px(12)
            columns = max(1, width // px(290))
            card = (width - gap * columns) // columns
            tall = card * 9 // 16
            y = 0
            for first in range(0, len(self.mods), columns):
                row = self.mods[first:first + columns]
                bottoms, stats = [], []
                for i, mod in enumerate(row, first):
                    x, tags = (i - first) * (card + gap), ("card", f"mod{i}")

                    def write(top, text, color, size, bold=False):
                        item = self.create_text(x + pad, top, text=text, fill=color, anchor="nw", tags=tags,
                                                font=self.font(size, bold), width=card - pad * 2)
                        return item, self.bbox(item)[3]
                    self.create_rectangle(x, y, x + card, y + tall, fill=FIELD, width=0, tags=tags)
                    self.create_text(x + card // 2, y + tall // 2, text="", fill=MUTED,
                                     font=self.font(12), tags=(*tags, f"wait{i}"))
                    name = mod["name"] if len(mod["name"]) < 64 else mod["name"][:61] + "..."
                    summary = plain_text(mod["summary"]).replace("\n", " ")
                    summary = summary if len(summary) < 110 else summary[:107] + "..."
                    _, end = write(y + tall + px(10), name, TEXT, 14, True)
                    _, end = write(end + px(4), f"by {mod['author'] or 'unknown'}", MUTED, 12)
                    _, end = write(end + px(6), summary, "#c4c6cc", 12)
                    numbers = (f"{short_number(mod['endorsements'])} endorsements, "
                               f"{short_number(mod['downloads'])} downloads")
                    here = mod["modId"] in self.have
                    item, low = write(end + px(8), f"Installed. {numbers}" if here else numbers,
                                      GOOD if here else MUTED, 12)
                    stats.append((item, low))
                    bottoms.append(low)
                    self.load(i, mod["thumbnailUrl"] or mod["pictureUrl"], x, y, (card, tall))
                bottom = max(bottoms)
                for i, (item, low) in enumerate(stats, first):  # line the numbers up along the row
                    self.move(item, 0, bottom - low)
                    back = self.create_image((i - first) * (card + gap), y, anchor="nw",
                                             tags=("card", f"mod{i}"),
                                             image=self.panel(card, bottom + pad - y))
                    self.tag_lower(back)
                y = bottom + pad + gap
            self.height = y
            self.configure(scrollregion=(0, 0, width, max(y, self.winfo_height())))
            self.yview_moveto(place)

        def load(self, i, url, x, y, size):
            drawn = self.drawn

            def done(picture):
                if drawn == self.drawn:
                    self.pictures[i] = ImageTk.PhotoImage(picture, master=self)
                    self.create_image(x, y, anchor="nw", image=self.pictures[i], tags=("card", f"mod{i}"))

            def failed(_):
                if drawn == self.drawn:
                    self.itemconfigure(f"wait{i}", text="No picture")
            self.app.fetch(self.app.nexus.image, url, size, done=done, failed=failed)

        def clicked(self, event):
            for tag in self.gettags("current"):
                if tag.startswith("mod"):
                    self.app.open_mod(self.mods[int(tag[3:])]["modId"])

        def drag(self, *where):
            self.goal = None
            self.yview(*where)

        def wheel(self, event):
            end = max(0, self.height - self.winfo_height())
            moving = self.goal is not None
            start = self.goal if moving else self.canvasy(0)
            self.goal = min(end, max(0, start - event.delta / 120 * self.NOTCH * self.scale))
            if not moving:
                self.glide()

        def glide(self):
            if self.goal is None:
                return
            left = round(self.goal - self.canvasy(0))
            if not left:
                self.goal = None
                return
            step = round(left * 0.3) or (1 if left > 0 else -1)
            before = self.canvasy(0)
            self.yview_scroll(step, "units")
            if self.canvasy(0) == before:  # reached an end
                self.goal = None
                return
            self.after(10, self.glide)

    class App(ctk.CTk):
        def __init__(self):
            super().__init__(fg_color=BG)
            self.title(APP_NAME)
            self.settings = load_settings()
            geometry = self.settings["geometry"]
            self.geometry(geometry if re.fullmatch(r"\d+x\d+", geometry) else "1180x780")
            self.minsize(960, 620)
            self.set_icon(self)

            self.jobs, self.events = queue.Queue(), queue.Queue()
            self.net = ThreadPoolExecutor(6, "net")          # pictures and pages
            self.downloader = ThreadPoolExecutor(1, "down")  # one download at a time
            self.stop_download = threading.Event()
            self.downloads = 0
            self.working = False
            self.mods, self.updates, self.rows = {}, {}, {}
            self.auto_tried = set()
            self.details = {}        # mod id -> what its Nexus page says, for the side panel
            self.browse = {"page": 0, "total": 0, "loaded": False, "ticket": 0}
            self.after_login = None
            self.login_window = None

            # The toolkit keeps using a deleted picture when image is None, so show an empty one.
            self.blank = ctk.CTkImage(Image.new("RGBA", (1, 1)), size=(1, 1))
            self.nexus = Nexus()
            self.listed = saved_game_list()
            self.games = find_games(self.listed, self.settings)
            self.pick_game(self.settings["game"])
            self.grid_columnconfigure(0, weight=1)
            self.grid_rowconfigure(2, weight=1)
            self.build_header()
            self.build_banner()
            self.holder = ctk.CTkFrame(self, fg_color="transparent")
            self.holder.grid(row=2, column=0, sticky="nsew", padx=16)
            self.holder.grid_columnconfigure(0, weight=1)
            self.holder.grid_rowconfigure(0, weight=1)
            self.build_styles()
            self.pages = {}
            for name, build in zip(PAGES, (self.build_mods, self.build_install, self.build_browse,
                                           self.build_settings, self.build_credits)):
                page = ctk.CTkFrame(self.holder, fg_color="transparent")
                page.grid(row=0, column=0, sticky="nsew")
                page.grid_remove()
                self.pages[name] = page
                build(page)
            self.build_log()
            self.show_page("My mods")
            self.show_profile()

            self.bind("<F5>", lambda e: self.refresh_page())
            self.bind("<Control-f>", lambda e: self.focus_search())
            self.protocol("WM_DELETE_WINDOW", self.close)
            threading.Thread(target=self.work, daemon=True).start()
            self.save_settings()
            self.check_setup()
            self.submit(self.installer.recover)
            self.scan()
            self.check_at_start = self.settings["check_updates"]
            self.after(100, self.pump)
            self.after(1000, self.watch)
            if time.time() - self.listed["checked"] > 7 * 86400:
                self.fetch(update_game_list, done=self.games_listed, failed=lambda e: self.log(
                    f"Only showing games found earlier: {e}"))
            if first_link:
                self.after(500, lambda: self.open_link(first_link))

        # -- small building blocks

        def set_icon(self, window):
            """Show the app's icon in the title bar and the taskbar."""
            path = CACHE_DIR / "app.ico"
            try:
                if not path.is_file():
                    CACHE_DIR.mkdir(exist_ok=True)
                    app_icon().save(path, sizes=[(16, 16), (32, 32), (48, 48), (64, 64)])
                window.iconbitmap(str(path))
            except (OSError, tk.TclError):
                pass

        def button(self, parent, text, command, kind="plain", **kw):
            colors = {"primary": dict(fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color="#131417",
                                      text_color_disabled="#2b2a12"),
                      "danger": dict(fg_color=DANGER, hover_color="#c93c41", text_color="#ffffff",
                                     text_color_disabled="#d8a5a7"),
                      "plain": dict(fg_color=FIELD, hover_color=LINE, text_color=TEXT,
                                    text_color_disabled="#5c6069")}[kind]
            return ctk.CTkButton(parent, text=text, command=command,
                                 **{"corner_radius": 6, "height": 32, **colors, **kw})

        def enable(self, button, on, primary=False):
            state = "normal" if on else "disabled"
            if button.cget("state") != state:
                button.configure(state=state)
                if primary:
                    button.configure(fg_color=ACCENT if on else "#8f8718")

        def label(self, parent, text="", color=TEXT, size=13, bold=False, **kw):
            return ctk.CTkLabel(parent, text=text, text_color=color, justify="left",
                                font=ctk.CTkFont(size=size, weight="bold" if bold else "normal"),
                                **{"anchor": "w", **kw})

        def entry(self, parent, hint="", **kw):
            return ctk.CTkEntry(parent, fg_color=FIELD, border_color=LINE, text_color=TEXT,
                                placeholder_text=hint, placeholder_text_color=MUTED,
                                **{"height": 32, "corner_radius": 6, **kw})

        def menu(self, parent, values, command, **kw):
            return ctk.CTkOptionMenu(parent, values=values, command=command, fg_color=FIELD,
                                     button_color=FIELD, button_hover_color=LINE, text_color=TEXT,
                                     dropdown_fg_color=PANEL, dropdown_hover_color=LINE,
                                     dropdown_text_color=TEXT,
                                     **{"height": 32, "corner_radius": 6, **kw})

        def switch(self, parent, text, value, command):
            s = ctk.CTkSwitch(parent, text=text, text_color=TEXT, progress_color=ACCENT,
                              fg_color=LINE, button_color="#d7d9de", button_hover_color="#ffffff")
            if value:
                s.select()
            s.configure(command=lambda: command(bool(s.get())))
            return s

        def panel(self, parent, **kw):
            return ctk.CTkFrame(parent, fg_color=PANEL, **{"corner_radius": 8, **kw})

        def clear(self, frame):
            for child in frame.winfo_children():
                child.destroy()

        def set_text(self, box, text):
            box.configure(state="normal")
            box.delete("1.0", "end")
            box.insert("1.0", text)
            box.configure(state="disabled")

        def picture(self, label, url, size):
            """Load a picture in the background and put it on a label."""
            label.wanted = url

            def show(image):
                if label.winfo_exists() and label.wanted == url:
                    label.configure(text="", image=ctk.CTkImage(image, size=size))

            def fail(_):
                if label.winfo_exists() and label.wanted == url:
                    label.configure(text="No picture")
            self.fetch(self.nexus.image, url, (size[0] * 2, size[1] * 2), done=show, failed=fail)

        # -- games

        def pick_game(self, game_id):
            """Point the app at a game: its mod list, its folder and its mod site."""
            self.game = next((g for g in self.games if g.id == game_id), self.games[0])
            self.store = (self.nexus if self.game.id == CYBERPUNK
                          else Thunderstore(self.game) if self.game.store else None)
            self.installer = Installer(self.settings, self.log, self.ask, self.choose, self.game)

        def show_games(self):
            self.game_menu.configure(values=[g.name for g in self.games] + [ADD_GAME])
            self.game_menu.set(self.game.name)

        def games_listed(self, listed):
            self.listed = listed
            known = {g.id for g in self.games}
            current = {self.game.id: self.game}
            self.games = [current.get(g.id, g) for g in find_games(listed, self.settings)]
            self.show_games()
            new = [g.name for g in self.games if g.id not in known]
            if new:
                self.log(f"Found {len(new)} more game(s) you can mod: {', '.join(new)}")

        def game_picked(self, name):
            if name == ADD_GAME:
                self.show_games()
                self.add_game()
            else:
                self.switch_game(next(g.id for g in self.games if g.name == name))

        def add_game(self):
            path = filedialog.askdirectory(parent=self, mustexist=True,
                                           title="Choose the folder with the game's .exe")
            if not path:
                return
            path = os.path.normpath(path)
            found = None
            if GarrysMod(self.settings, path).valid(path):
                found = {"id": GarrysMod.id}
            elif is_game(path):
                self.log("Cyberpunk 2077 is already in the list. Change its folder in Settings.")
                return
            found = found or game_in_folder(path, self.listed)
            if not found:
                self.log("ERROR: there's no game this app knows in that folder. It supports Cyberpunk "
                         f"2077, Garry's Mod and {len(self.listed['games'])} games from Thunderstore.")
                return
            self.settings["game_folders"][found["id"]] = path
            self.save_settings()
            self.games = [self.game if g.id == self.game.id else g
                          for g in find_games(self.listed, self.settings)]
            self.show_games()
            self.switch_game(found["id"])

        def switch_game(self, game_id, then=None):
            if game_id == self.game.id:
                if then:
                    then()
                return
            if self.downloads:
                self.log("Wait for the download to finish before changing games.")
                self.show_games()
                return
            if self.working:  # usually just a scan
                self.after(150, lambda: self.switch_game(game_id, then))
                return
            self.pick_game(game_id)
            self.settings["game"] = self.game.id
            self.save_settings()
            self.show_games()
            self.mods, self.updates, self.rows = {}, {}, {}
            self.tree.delete(*self.tree.get_children())
            self.side_shown = None
            self.clear(self.health_bar)  # it belongs to the previous game
            self.show_mods()
            self.color_tabs()
            self.browse.update(page=0, total=0, loaded=False, reload=False,
                               ticket=self.browse["ticket"] + 1)
            self.cards.show([], ())
            self.close_mod()
            self.show_store()
            self.show_folder("game_folder", self.game.folder)
            self.check_setup()
            self.check_at_start = self.settings["check_updates"]
            self.scan()
            self.show_page(self.page)
            if then:
                then()

        def show_store(self):
            """Fit the Browse page to the site this game's mods come from, or hide it."""
            self.mod_empty.configure(text=("No mods yet. Get some from Browse, or use More > Add mods "
                                           "already in the game." if self.store else
                                           "No local addons in garrysmod/addons. Add some from Install."))
            if not self.store:
                self.tabs["Browse"].grid_remove()
                self.update_button.grid_remove()
                if getattr(self, "page", "") == "Browse":
                    self.page = "My mods"
                return
            self.tabs["Browse"].grid()
            self.update_button.grid()
            self.search_box.delete(0, "end")
            self.search_box.configure(
                placeholder_text=f"Search {self.game.name} mods on {self.game.store}")
            self.sort_menu.configure(values=list(self.store.SORTS))
            self.sort_menu.set(next(iter(self.store.SORTS)))
            self.category_menu.configure(values=["All categories"])
            self.category_menu.set("All categories")

        # -- header

        def build_header(self):
            bar = ctk.CTkFrame(self, fg_color="transparent")
            bar.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 10))
            bar.grid_columnconfigure(len(PAGES) + 1, weight=1)
            self.game_menu = self.menu(bar, [], self.game_picked, width=190, height=36,
                                       font=ctk.CTkFont(size=14, weight="bold"))
            self.game_menu.grid(row=0, column=0, padx=(0, 12))
            self.show_games()
            self.tabs = {}
            for i, name in enumerate(PAGES):
                tab = ctk.CTkButton(bar, text=name, width=20, height=36, corner_radius=6,
                                    fg_color="transparent", hover_color=FIELD, text_color=MUTED,
                                    font=ctk.CTkFont(size=14, weight="bold"),
                                    command=lambda n=name: self.show_page(n))
                tab.grid(row=0, column=i + 1, padx=(0, 4))
                self.tabs[name] = tab
            self.play_button = self.button(bar, "Play", self.play, "primary", width=92, height=36,
                                           font=ctk.CTkFont(size=14, weight="bold"))
            self.play_button.grid(row=0, column=len(PAGES) + 2, padx=(0, 10))
            self.profile = ctk.CTkButton(bar, text="Log in", width=96, height=36, corner_radius=18,
                                         fg_color=PANEL, hover_color=FIELD, text_color=TEXT,
                                         command=self.profile_click)
            self.profile.grid(row=0, column=len(PAGES) + 3)

        def show_page(self, name):
            for other, page in self.pages.items():
                if other == name:
                    page.grid()
                else:
                    page.grid_remove()
            self.page = name
            self.color_tabs()
            if name == "Browse" and not self.browse["loaded"]:
                self.browse["loaded"] = True
                self.after(50, self.search)

        def color_tabs(self):
            new = sum(r["status"] == NEW for r in self.rows.values())
            for name, tab in self.tabs.items():
                text = f"{name} ({new})" if name == "Install" and new else name
                active = name == self.page
                if (tab.cget("text"), tab.cget("text_color")) != (text, ACCENT if active else MUTED):
                    tab.configure(text=text, text_color=ACCENT if active else MUTED,
                                  fg_color=PANEL if active else "transparent")

        def refresh_page(self):
            if self.page == "Browse":
                self.search(self.browse["page"])
            else:
                self.scan(True)

        def focus_search(self):
            {"Browse": self.search_box}.get(self.page, self.filter_box).focus_set()

        def show_profile(self):
            user = self.nexus.user
            if not user:
                self.profile.configure(text="Log in", image=self.blank)
                return
            self.profile.configure(text=user["name"])

            def show(image):
                if self.nexus.user is user:
                    self.profile.configure(image=ctk.CTkImage(round_picture(image, 26), size=(26, 26)))
            if user.get("avatar"):
                self.fetch(self.nexus.image, user["avatar"], (104, 104), done=show,
                           failed=lambda _: None)

        def profile_click(self):
            user = self.nexus.user
            if not user:
                self.show_login()
                return
            kind = "Premium: one-click downloads" if user["premium"] else "Free account"
            self.popup(self.profile, [(kind, None), None,
                                      ("Open my Nexus page", lambda: webbrowser.open(
                                          f"{NEXUS_SITE}/users/{int(user['id'])}")),
                                      ("Log out", self.log_out)])

        def popup(self, widget, items):
            menu = tk.Menu(self, tearoff=0, bg=PANEL, fg=TEXT, activebackground=LINE,
                           activeforeground=TEXT, disabledforeground=MUTED, bd=0, relief="flat",
                           font=("Segoe UI", 10))
            for item in items:
                if item is None:
                    menu.add_separator()
                else:
                    menu.add_command(label=item[0], command=item[1],
                                     state="normal" if item[1] else "disabled")
            menu.tk_popup(widget.winfo_rootx(), widget.winfo_rooty() + widget.winfo_height() + 4)

        def build_banner(self):
            self.banner = ctk.CTkFrame(self, fg_color="#3a2a1a", corner_radius=8)
            self.banner.grid_columnconfigure(0, weight=1)
            self.banner_text = self.label(self.banner, color="#ffc79c", wraplength=780)
            self.banner_text.grid(row=0, column=0, sticky="ew", padx=14, pady=10)
            self.admin_button = self.button(self.banner, "Restart as admin", self.elevate, width=130)

        def build_styles(self):
            self.scale = ctk.ScalingTracker.get_window_scaling(self)
            style = ttk.Style(self)
            style.theme_use("clam")
            style.configure("Dark.Treeview", background=PANEL, fieldbackground=PANEL, foreground=TEXT,
                            borderwidth=0, relief="flat", rowheight=int(32 * self.scale),
                            font=("Segoe UI", 10))
            style.configure("Dark.Treeview.Heading", background=FIELD, foreground=MUTED,
                            borderwidth=0, relief="flat", font=("Segoe UI", 10), padding=6)
            style.map("Dark.Treeview", background=[("selected", "#3b3f49")])
            style.map("Dark.Treeview.Heading", background=[("active", LINE)])
            style.layout("Dark.Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
            style.layout("Dark.Treeview.Item", [("Treeitem.padding", {"sticky": "nswe", "children": [
                ("Treeitem.image", {"side": "left", "sticky": ""}),
                ("Treeitem.text", {"side": "left", "sticky": ""})]})])
            self.switch_on = switch_picture(True, self.scale)
            self.switch_off = switch_picture(False, self.scale)

        def table(self, parent, columns, show):
            """A dark list with a scrollbar, as (frame, tree)."""
            box = self.panel(parent)
            box.grid_columnconfigure(0, weight=1)
            box.grid_rowconfigure(0, weight=1)
            tree = ttk.Treeview(box, columns=[c[0] for c in columns], show=show,
                                style="Dark.Treeview", selectmode="extended", height=6)
            for key, text, width, stretch in columns:
                tree.heading(key, text=text, anchor="w")
                tree.column(key, width=int(width * self.scale), minwidth=60, anchor="w",
                            stretch=stretch)
            tree.grid(row=0, column=0, sticky="nsew", padx=(8, 0), pady=8)
            bar = ctk.CTkScrollbar(box, command=tree.yview, button_color=LINE)
            bar.grid(row=0, column=1, sticky="ns", padx=4, pady=8)
            tree.configure(yscrollcommand=bar.set)
            tree.bind("<Control-a>", lambda e: tree.selection_set(*tree.get_children()))
            return box, tree

        # -- page: my mods

        def build_mods(self, page):
            page.grid_columnconfigure(0, weight=1)
            page.grid_rowconfigure(2, weight=1)
            bar = ctk.CTkFrame(page, fg_color="transparent")
            bar.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8))
            bar.grid_columnconfigure(1, weight=1)
            self.filter_box = self.entry(bar, "Search my mods", width=260)
            self.filter_box.grid(row=0, column=0)
            self.filter_box.bind("<KeyRelease>", lambda e: self.show_mods())
            self.update_button = self.button(bar, "Check for updates",
                                             lambda: self.check_updates(True), width=140)
            self.update_button.grid(row=0, column=2, padx=(8, 0))
            self.more_button = self.button(bar, "More", self.more_menu, width=72)
            self.more_button.grid(row=0, column=3, padx=(8, 0))

            self.health_bar = ctk.CTkFrame(page, fg_color="transparent")
            self.health_bar.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, 8))

            box, self.mod_tree = self.table(
                page, [("title", "Mod", 300, True), ("version", "Version", 90, False),
                       ("note", "Notes", 230, True)], "tree headings")
            box.grid(row=2, column=0, sticky="nsew")
            self.mod_tree.heading("#0", text="On", anchor="w")
            self.mod_tree.column("#0", width=int(58 * self.scale), minwidth=40, stretch=False)
            self.mod_tree.tag_configure("off", foreground="#777c86")
            self.mod_tree.tag_configure("warn", foreground=WARN)
            self.mod_tree.tag_configure("update", foreground=ACCENT)
            self.mod_tree.bind("<<TreeviewSelect>>", lambda e: self.show_details())
            self.mod_tree.bind("<Button-1>", self.mod_click)
            self.mod_tree.bind("<space>", lambda e: self.toggle_selected())
            self.mod_tree.bind("<Delete>", lambda e: self.uninstall_selected())
            self.mod_empty = self.label(box, "No mods yet. Get some from Browse, or use "
                                        "More > Add mods already in the game.", MUTED, fg_color=PANEL)

            side = self.panel(page, width=310)
            side.grid(row=2, column=1, sticky="nsew", padx=(10, 0))
            side.grid_propagate(False)
            side.grid_columnconfigure((0, 1), weight=1, uniform="half")
            side.grid_rowconfigure(5, weight=1)
            self.side_image = ctk.CTkLabel(side, text="", width=282, height=158, fg_color=FIELD,
                                           corner_radius=0, text_color=MUTED)
            self.side_image.grid(row=0, column=0, columnspan=2, padx=14, pady=(14, 8))
            self.side_title = self.label(side, size=16, bold=True, wraplength=280)
            self.side_title.grid(row=1, column=0, columnspan=2, sticky="ew", padx=14)
            self.side_info = self.label(side, color=MUTED, size=12, wraplength=280)
            self.side_info.grid(row=2, column=0, columnspan=2, sticky="ew", padx=14, pady=(2, 8))
            self.toggle_button = self.button(side, "Turn off", self.toggle_selected, width=60)
            self.toggle_button.grid(row=3, column=0, sticky="ew", padx=(14, 4))
            self.remove_button = self.button(side, "Uninstall", self.uninstall_selected, width=60)
            self.remove_button.grid(row=3, column=1, sticky="ew", padx=(4, 14))
            self.page_button = self.button(side, "Mod page", self.open_selected_page, width=60)
            self.page_button.grid(row=4, column=0, sticky="ew", padx=(14, 4), pady=8)
            self.win_button = self.button(side, "Win conflicts", self.win_selected, width=60)
            self.win_button.grid(row=4, column=1, sticky="ew", padx=(4, 14), pady=8)
            self.side_files = ctk.CTkTextbox(side, fg_color=FIELD, text_color=MUTED, wrap="none",
                                             corner_radius=6, font=ctk.CTkFont("Consolas", 11))
            self.side_files.grid(row=5, column=0, columnspan=2, sticky="nsew", padx=14, pady=(0, 14))
            self.side_files.configure(state="disabled")

        def more_menu(self):
            on = [m["id"] for m in self.mods.values() if m["on"]]
            off = [m["id"] for m in self.mods.values() if not m["on"]]
            idle = not self.working
            self.popup(self.more_button, [
                *([("Add mods already in the game", self.import_mods if idle else None), None]
                  if self.store else []),
                ("Turn all mods off", (lambda: self.switch_all(on, False)) if on and idle else None),
                ("Turn all mods on", (lambda: self.switch_all(off, True)) if off and idle else None),
                None,
                ("Copy mod list", self.copy_list if self.mods else None),
                ("Open game folder", lambda: self.open_folder(self.game.folder)),
                ("Open mods folder", lambda: self.open_folder(
                    os.path.normpath(os.path.join(self.game.folder, self.game.mods_dir))))])

        def import_mods(self):
            self.change(self.installer.import_existing)

        def switch_all(self, ids, on):
            word = "on" if on else "off"
            if self.dialog(f"Turn all mods {word}?", f"Turn {len(ids)} mod(s) {word}?",
                           "\n".join(self.mods[i]["title"] for i in ids), f"Turn {word}", "Cancel"):
                self.change(self.installer.switch, ids, on)

        def copy_list(self):
            lines = []
            for m in sorted(self.mods.values(), key=lambda m: m["title"].lower()):
                link = f" - {self.store.link(m['mod_id'])}" if m["mod_id"] else ""
                lines.append(f"{m['title']} {m['version']}".rstrip()
                             + ("" if m["on"] else " (off)") + link)
            self.clipboard_clear()
            self.clipboard_append("\n".join(lines))
            self.log(f"Copied a list of {len(lines)} mods")

        def open_folder(self, path):
            try:
                os.startfile(path)
            except OSError:
                self.log(f"ERROR: can't open {path}")

        def load_mods(self):
            """Runs on the worker: collect what the My mods page shows."""
            return self.installer.mods(), self.installer.health()

        def mods_loaded(self, result):
            mods, health = result
            self.mods = {m["id"]: m for m in mods}
            self.updates = {i: v for i, v in self.updates.items() if i in self.mods}
            self.clear(self.health_bar)
            colors = {"ok": GOOD, "bad": WARN, "new": MUTED}
            for i, (text, level) in enumerate(health):
                chip = self.label(self.health_bar, text, colors[level], 12, fg_color=PANEL,
                                  corner_radius=6, height=26)
                chip.grid(row=0, column=i, padx=(0, 6), ipadx=4)
            self.show_mods()
            if self.check_at_start:
                self.check_at_start = False
                self.check_updates()

        def mod_note(self, m):
            if m["missing"]:
                return f"{len(m['missing'])} file(s) missing, reinstall it", "warn"
            if m["id"] in self.updates:
                return f"Update available: {self.updates[m['id']]}", "update"
            if not m["on"]:
                return "Turned off", "off"
            if m["loses"]:
                return f"Partly overridden by {', '.join(m['loses'])}", "warn"
            if m["wins"]:
                return f"Overrides {', '.join(m['wins'])}", ""
            return "", ""

        def show_mods(self):
            tree, wanted = self.mod_tree, self.filter_box.get().strip().lower()
            selected, top = set(tree.selection()), tree.yview()[0]
            tree.delete(*tree.get_children())
            for m in sorted(self.mods.values(), key=lambda m: m["title"].lower()):
                if wanted and wanted not in (m["title"] + " " + m["archive"]).lower():
                    continue
                note, tag = self.mod_note(m)
                tree.insert("", "end", iid=m["id"], tags=(tag,) if tag else (),
                            image=self.switch_on if m["on"] else self.switch_off,
                            values=(m["title"], m["version"], note))
            tree.selection_set(*[i for i in tree.get_children() if i in selected])
            tree.yview_moveto(top)
            if self.mods:
                self.mod_empty.place_forget()
            else:
                self.mod_empty.place(relx=0.5, rely=0.5, anchor="center")
            self.show_details()

        def picked_mods(self):
            return [self.mods[i] for i in self.mod_tree.selection() if i in self.mods]

        def show_details(self):
            picked = self.picked_mods()
            one = picked[0] if len(picked) == 1 else None
            idle = not self.working
            self.enable(self.toggle_button, picked and idle)
            self.enable(self.remove_button, picked and idle)
            self.enable(self.page_button, one and one["mod_id"])
            self.enable(self.win_button, one and one["loses"] and idle)
            self.enable(self.more_button, True)
            self.toggle_button.configure(
                text="Turn off" if not picked or any(m["on"] for m in picked) else "Turn on")
            shown = (one["id"], one["on"], self.mod_note(one)) if one else len(picked)
            if shown == getattr(self, "side_shown", None):
                return
            self.side_shown = shown
            self.side_image.wanted = None
            self.side_image.configure(image=self.blank, text="")
            if not one:
                self.side_title.configure(text=f"{len(picked)} mods selected" if picked
                                          else "Pick a mod to see its details")
                self.side_info.configure(text="")
                self.set_text(self.side_files, "")
                return
            needed = one["needed_by"]
            lines = [f"Version {one['version']}" if one["version"] else "",
                     f"Needed by {', '.join(needed[:4])}" + (" ..." if len(needed) > 4 else "")
                     if needed else "",
                     f"{'Added' if one['imported'] else 'Installed'} {one['date'][:16]}",
                     self.mod_note(one)[0]]
            self.side_title.configure(text=one["title"])
            self.side_info.configure(text="\n".join(x for x in lines if x))
            self.set_text(self.side_files, f"{len(one['files'])} files\n" + "\n".join(one["files"]))
            mod_id = one["mod_id"]
            if not mod_id:
                self.side_image.configure(text=f"Not linked to {self.game.store}" if self.store
                                          else "Local addon")
            elif mod_id in self.details:
                self.picture(self.side_image, self.details[mod_id], (282, 158))
            else:
                self.side_image.configure(text="Loading")

                def loaded(result):
                    self.details[mod_id] = result[0]["pictureUrl"] or result[0]["thumbnailUrl"]
                    if self.side_shown == shown:
                        self.picture(self.side_image, self.details[mod_id], (282, 158))
                self.fetch(self.store.mod, mod_id, done=loaded, failed=lambda _: self.side_shown == shown
                           and self.side_image.configure(text="No picture"))

        def mod_click(self, event):
            row = self.mod_tree.identify_row(event.y)
            if row and self.mod_tree.identify_column(event.x) == "#0" and not self.working:
                self.change(self.installer.switch, [row], not self.mods[row]["on"])
                return "break"

        def toggle_selected(self):
            picked = self.picked_mods()
            if picked and not self.working:
                self.change(self.installer.switch, [m["id"] for m in picked],
                            not any(m["on"] for m in picked))
            return "break"

        def win_selected(self):
            self.change(self.installer.make_winner, self.picked_mods()[0]["id"])

        def open_selected_page(self):
            if not self.browse["loaded"]:  # load the list only when going back to it
                self.browse.update(loaded=True, reload=True)
            self.show_page("Browse")
            self.open_mod(self.picked_mods()[0]["mod_id"])

        def uninstall_selected(self):
            picked = self.picked_mods()
            going = {m["title"] for m in picked}
            users = sorted({n for m in picked for n in m["needed_by"]} - going)
            warning = f"\nThese mods need them and will stop working: {', '.join(users)}" if users else ""
            if picked and not self.working and self.dialog(
                    "Uninstall mods?", f"Remove {len(picked)} mod(s) from the game?{warning}",
                    "\n".join(m["title"] for m in picked), "Uninstall", "Cancel", danger=True):
                self.auto_tried.update(self.rows)  # don't auto-install it again right away
                self.change(self.uninstall_many, {m["id"] for m in picked})

        def uninstall_many(self, ids):
            # Newest first, so overwritten files unwind in the right order.
            for record in [r for r in reversed(self.installer.records) if r["id"] in ids]:
                try:
                    self.installer.uninstall(record["id"])
                except (InstallError, OSError) as e:
                    self.log(f"ERROR: {record['title']}: {e}")

        def check_updates(self, manual=False):
            mods = [m for m in self.mods.values() if m["mod_id"]
                    and (self.game.id != CYBERPUNK or m["nexus"].get("uploaded"))]
            game = self.game
            if not mods:
                if manual:
                    self.log(f"None of these mods are linked to {game.store}, so there's nothing to check")
                return
            self.enable(self.update_button, False)

            def done(found):
                self.enable(self.update_button, True)
                if game.id != self.game.id:
                    return
                self.updates = found
                self.show_mods()
                if found or manual:
                    names = ", ".join(self.mods[i]["title"] for i in found if i in self.mods)
                    self.log(f"Updates available: {names}" if found
                             else f"All {len(mods)} mods from {game.store} are up to date")

            def failed(error):
                self.enable(self.update_button, True)
                self.log(f"Could not check for updates: {error}")
            self.fetch(self.store.updates, mods, done=done, failed=failed)

        # -- page: install

        def build_install(self, page):
            page.grid_columnconfigure(0, weight=1)
            page.grid_rowconfigure(1, weight=1)
            self.watch_label = self.label(page, color=MUTED)
            self.watch_label.grid(row=0, column=0, sticky="ew", pady=(0, 8))
            box, self.tree = self.table(page, [("name", "Mod", 430, True), ("status", "Status", 170, False),
                                               ("detail", "Details", 380, True)], "headings")
            box.grid(row=1, column=0, sticky="nsew")
            for status, color in STATUS_COLORS.items():
                self.tree.tag_configure(status, foreground=color)
            self.tree.bind("<<TreeviewSelect>>", lambda e: self.refresh_buttons())
            self.tree.bind("<Double-1>", lambda e: self.working or self.install_selected())
            self.empty = self.label(box, "No mods or archives in the watch folder yet.", MUTED,
                                    fg_color=PANEL)
            bar = ctk.CTkFrame(page, fg_color="transparent")
            bar.grid(row=2, column=0, sticky="ew", pady=(10, 0))
            bar.grid_columnconfigure(4, weight=1)
            self.all_button = self.button(bar, "Install all new", self.install_all, "primary", width=130)
            self.install_button = self.button(bar, "Install selected", self.install_selected, width=130)
            self.add_button = self.button(bar, "Add a file", self.add_file, width=96)
            self.scan_button = self.button(bar, "Scan now", lambda: self.scan(True), width=96)
            for i, b in enumerate((self.all_button, self.install_button, self.add_button,
                                   self.scan_button)):
                b.grid(row=0, column=i, padx=(0, 8))
            for i, (key, text) in enumerate((("auto_watch", f"Scan every {self.settings['interval']} s"),
                                             ("auto_install", "Auto-install new"))):
                self.switch(bar, text, self.settings[key],
                            lambda v, k=key: self.toggle(k, v)).grid(row=0, column=5 + i, padx=(14, 0))

        def scan(self, manual=False):
            self.submit(self.load_mods, done=self.mods_loaded)
            self.submit(self.installer.scan, manual, done=self.show_rows)

        def change(self, func, *args):
            """Run something that changes installed mods, then refresh both lists."""
            self.submit(func, *args)
            self.scan()

        def watch(self):
            if self.settings["auto_watch"] and not self.working:
                self.submit(self.installer.scan, False, done=self.show_rows)
            self.after(self.settings["interval"] * 1000, self.watch)

        def show_rows(self, rows):
            order = [NEW, MANUAL, INSTALLED, NOT_MOD]
            rows.sort(key=lambda r: (order.index(r["status"]), r["name"].lower()))
            fresh = {r["key"]: r for r in rows}
            if list(fresh.items()) != list(self.rows.items()):
                selected = set(self.tree.selection())
                self.tree.delete(*self.tree.get_children())
                for key, r in fresh.items():
                    self.tree.insert("", "end", iid=key, tags=(r["status"],),
                                     values=(r["name"], r["status"], r["detail"]))
                self.rows = fresh
                self.tree.selection_set(*[k for k in fresh if k in selected])
            if rows:
                self.empty.place_forget()
            else:
                self.empty.place(relx=0.5, rely=0.5, anchor="center")
            self.color_tabs()
            self.refresh_buttons()
            if self.installer.waiting:  # something just arrived: check again once it settles
                self.after(2500, lambda: self.working or self.scan())
            if self.settings["auto_install"]:
                todo = [k for k in self.new_keys() if k not in self.auto_tried]
                if todo:
                    self.install(todo)

        def new_keys(self):
            return [k for k, r in self.rows.items() if r["status"] == NEW]

        def install(self, keys):
            self.auto_tried.update(keys)  # auto-install tries each archive once
            self.change(self.install_many, keys)

        def install_many(self, keys):
            for key in keys:
                try:
                    self.installer.install(key)
                except (InstallError, OSError) as e:
                    self.log(f"ERROR: {os.path.basename(key)} was not installed: {e}")

        def install_all(self):
            self.install(self.new_keys())

        def installable(self, row):
            return row["status"] == NEW or row["status"] == MANUAL and row["options"]

        def install_selected(self):
            keys = []
            for key in self.tree.selection():
                if self.installable(self.rows[key]):
                    keys.append(key)
                else:
                    self.log(f"Skipped {self.rows[key]['name']}: {self.rows[key]['status']}")
            if keys:
                self.install(keys)

        def add_file(self):
            paths = filedialog.askopenfilenames(parent=self, title="Choose mod archives",
                                                filetypes=[("Mods", " ".join(
                                                    f"*{e}" for e in sorted(ARCHIVE_EXTS | self.installer.loose)))])
            if paths:
                self.install([os.path.normpath(p) for p in paths])

        def refresh_buttons(self):
            picked = [self.rows[k] for k in self.tree.selection() if k in self.rows]
            idle = not self.working
            self.enable(self.all_button, idle and self.new_keys(), primary=True)
            self.enable(self.install_button, idle and any(self.installable(r) for r in picked))
            self.enable(self.add_button, idle)
            self.enable(self.scan_button, idle)

        # -- page: browse

        def build_browse(self, page):
            page.grid_columnconfigure(0, weight=1)
            page.grid_rowconfigure(0, weight=1)
            self.grid_view = ctk.CTkFrame(page, fg_color="transparent")
            self.grid_view.grid(row=0, column=0, sticky="nsew")
            self.grid_view.grid_columnconfigure(0, weight=1)
            self.grid_view.grid_rowconfigure(1, weight=1)
            bar = ctk.CTkFrame(self.grid_view, fg_color="transparent")
            bar.grid(row=0, column=0, sticky="ew", pady=(0, 8))
            bar.grid_columnconfigure(0, weight=1)
            self.search_box = self.entry(bar, "Search")
            self.search_box.grid(row=0, column=0, sticky="ew")
            self.search_box.bind("<Return>", lambda e: self.search())
            self.button(bar, "Search", self.search, "primary", width=84).grid(row=0, column=1, padx=8)
            self.sort_menu = self.menu(bar, [], lambda _: self.search(), width=180)
            self.sort_menu.grid(row=0, column=2)
            self.category_menu = self.menu(bar, ["All categories"], lambda _: self.search(), width=200)
            self.category_menu.grid(row=0, column=3, padx=(8, 0))
            holder = ctk.CTkFrame(self.grid_view, fg_color="transparent")
            holder.grid(row=1, column=0, sticky="nsew")
            holder.grid_columnconfigure(0, weight=1)
            holder.grid_rowconfigure(0, weight=1)
            self.cards = CardList(holder, self)
            self.cards.grid(row=0, column=0, sticky="nsew")
            side = ctk.CTkScrollbar(holder, command=self.cards.drag, button_color=LINE)
            side.grid(row=0, column=1, sticky="ns")
            self.cards.configure(yscrollcommand=side.set)
            foot = ctk.CTkFrame(self.grid_view, fg_color="transparent")
            foot.grid(row=2, column=0, sticky="ew", pady=(8, 0))
            foot.grid_columnconfigure(1, weight=1)
            self.back_button = self.button(foot, "Previous", lambda: self.search(
                self.browse["page"] - 1), width=96, state="disabled")
            self.back_button.grid(row=0, column=0)
            self.page_label = self.label(foot, color=MUTED, anchor="center")
            self.page_label.grid(row=0, column=1, sticky="ew")
            self.next_button = self.button(foot, "Next", lambda: self.search(
                self.browse["page"] + 1), width=96, state="disabled")
            self.next_button.grid(row=0, column=2)
            self.mod_view = ScrollPage(page, fg_color="transparent",
                                                   scrollbar_button_color=LINE)
            self.show_store()

        def search(self, number=0):
            self.close_mod()
            self.browse["ticket"] += 1
            ticket = self.browse["ticket"]
            category = self.category_menu.get()
            self.page_label.configure(text="Loading")
            for b in (self.back_button, self.next_button):
                self.enable(b, False)
            if self.category_menu.cget("values") == ["All categories"]:
                store = self.store
                self.fetch(store.categories, failed=lambda _: None, done=lambda found:
                           store is self.store and self.category_menu.configure(
                               values=["All categories"] + found))

            def done(result):
                if ticket == self.browse["ticket"]:
                    self.browse.update(page=number, total=result[1])
                    self.show_cards(result[0])

            def failed(error):
                if ticket == self.browse["ticket"]:
                    self.cards.show([], ())
                    self.page_label.configure(text=f"Couldn't load mods: {error}. Press F5 to retry.")
            self.fetch(self.store.search, self.search_box.get().strip(), self.sort_menu.get(),
                       "" if category == "All categories" else category, self.settings["adult"],
                       number, self.store.size, done=done, failed=failed)

        def installed_ids(self):
            """Mods from the site that are in the game, whichever way they got there."""
            ids = {m["mod_id"] for m in self.mods.values() if m["mod_id"] and m["on"]}
            game = self.game.folder
            if self.game.id != CYBERPUNK:
                return ids
            return ids | {i for i, p in FRAMEWORKS.items() if os.path.isfile(os.path.join(game, p))}

        def show_cards(self, mods):
            self.cards.show(mods, self.installed_ids())
            pages = max(1, -(-self.browse["total"] // self.store.size))
            number = self.browse["page"]
            hint = "" if self.settings["adult"] else ". Adult mods are hidden, see Settings"
            self.page_label.configure(
                text=f"Page {number + 1} of {pages}, {self.browse['total']:,} mods{hint}" if mods
                else f"No mods found{hint}")
            self.enable(self.back_button, number > 0)
            self.enable(self.next_button, number + 1 < pages)

        def close_mod(self):
            self.browse["ticket"] += 1
            self.mod_view.grid_forget()
            self.grid_view.grid()

        def open_mod(self, mod_id):
            self.browse["ticket"] += 1
            ticket = self.browse["ticket"]
            self.grid_view.grid_remove()
            self.clear(self.mod_view)
            self.mod_view._parent_canvas.yview_moveto(0)
            self.mod_view.grid(row=0, column=0, sticky="nsew")
            self.mod_view.grid_columnconfigure(0, weight=1)
            self.button(self.mod_view, "Back to mods", self.back_to_list, width=110).grid(
                row=0, column=0, sticky="w", pady=(0, 10))
            status = self.label(self.mod_view, "Loading", MUTED)
            status.grid(row=1, column=0, sticky="w")

            def done(result):
                if ticket == self.browse["ticket"]:
                    status.destroy()
                    self.show_mod(*result)

            def failed(error):
                if ticket == self.browse["ticket"]:
                    status.configure(text=f"Couldn't load this mod: {error}")
            self.fetch(self.store.mod, mod_id, done=done, failed=failed)

        def back_to_list(self):
            self.close_mod()
            if self.browse.pop("reload", False):
                self.search()

        def show_mod(self, mod, files):
            view, mod_id = self.mod_view, mod["modId"]
            url = mod["url"]
            wide = int(max(view.winfo_width() / self.scale, 880)) - 30
            top = self.panel(view)
            top.grid(row=1, column=0, sticky="ew", padx=(0, 8), pady=(0, 10))
            top.grid_columnconfigure(1, weight=1)
            image = ctk.CTkLabel(top, text="", width=352, height=198, fg_color=FIELD, corner_radius=0,
                                 text_color=MUTED)
            image.grid(row=0, column=0, rowspan=5, padx=14, pady=14)
            self.picture(image, mod["pictureUrl"] or mod["thumbnailUrl"], (352, 198))
            space = wide - 352 - 60
            self.label(top, mod["name"], size=20, bold=True, wraplength=space).grid(
                row=0, column=1, sticky="ew", pady=(14, 0))
            self.label(top, f"by {mod['author'] or 'unknown'}, version {mod['version']}, updated "
                            f"{mod['updatedAt'][:10]}\n{short_number(mod['endorsements'])} endorsements, "
                            f"{short_number(mod['downloads'])} downloads", MUTED, 12).grid(
                row=1, column=1, sticky="ew", pady=(2, 6))
            self.label(top, plain_text(mod["summary"]), wraplength=space).grid(row=2, column=1, sticky="ew")
            self.button(top, f"Open on {self.game.store}", lambda: webbrowser.open(url), width=170).grid(
                row=4, column=1, sticky="w", pady=(8, 14))

            needs, dlc = mod["needs"], mod["dlc"]
            row = 2
            if needs or dlc:
                box = self.panel(view)
                box.grid(row=row, column=0, sticky="ew", padx=(0, 8), pady=(0, 10))
                box.grid_columnconfigure(0, weight=1)
                row += 1
                self.label(box, "Needs these first" if self.game.id == CYBERPUNK
                           else "Needs these, they install along with it", size=15, bold=True).grid(
                    row=0, column=0, sticky="w", padx=14, pady=(10, 4))
                have = self.installed_ids()
                for i, name in enumerate(dlc, 1):
                    self.label(box, f"DLC: {name}").grid(row=i, column=0, sticky="w", padx=14, pady=2)
                for i, need in enumerate(needs, len(dlc) + 1):
                    here = need["id"] in have
                    notes = plain_text(need["notes"]).replace("\n", " ")[:90]
                    self.label(box, need["name"] + (f" ({notes})" if notes else ""),
                               wraplength=wide - 280).grid(row=i, column=0, sticky="w", padx=14, pady=2)
                    self.label(box, "Installed" if here else "Not installed", GOOD if here else WARN).grid(
                        row=i, column=1, padx=10)
                    self.button(box, "View", lambda m=need["id"]: self.open_mod(m), width=64,
                                height=26).grid(row=i, column=2, padx=(0, 14), pady=2)
                ctk.CTkFrame(box, height=6, fg_color="transparent").grid(row=99, column=0)

            box = self.panel(view)
            box.grid(row=row, column=0, sticky="ew", padx=(0, 8), pady=(0, 10))
            box.grid_columnconfigure(0, weight=1)
            self.label(box, "Files", size=15, bold=True).grid(row=0, column=0, sticky="w", padx=14,
                                                              pady=(10, 4))
            kinds = {"MAIN": "Main file", "UPDATE": "Update", "OPTIONAL": "Optional",
                     "MISCELLANEOUS": "Extra"}
            for i, f in enumerate(files, 1):
                size = int(f["sizeInBytes"] or f["size"] * 1024)
                size = f"{size / 1048576:.1f} MB" if size >= 100_000 else f"{size / 1024:.0f} KB"
                uploaded = datetime.fromtimestamp(f["date"]).strftime("%Y-%m-%d")
                line = ctk.CTkFrame(box, fg_color="transparent")
                line.grid(row=i, column=0, sticky="ew", padx=14, pady=4)
                line.grid_columnconfigure(0, weight=1)
                self.label(line, f"{f['name']} {f['version']}", bold=True, wraplength=wide - 160).grid(
                    row=0, column=0, sticky="w")
                text = plain_text(f["description"] or "").replace("\n", " ")
                text = text if len(text) < 220 else text[:217] + "..."
                self.label(line, f"{kinds[f['category']]}, {size}, {uploaded}"
                           + (f"\n{text}" if text else ""), MUTED, 12, wraplength=wide - 160).grid(
                    row=1, column=0, sticky="w")
                self.button(line, "Install", lambda x=f: self.get_file(mod_id, x["fileId"]),
                            "primary" if f["category"] == "MAIN" else "plain", width=90).grid(
                    row=0, column=1, rowspan=2)
            if not files:
                self.label(box, "This mod has no files to download here.", MUTED).grid(
                    row=1, column=0, sticky="w", padx=14, pady=(0, 10))

            about = self.panel(view)
            about.grid(row=row + 1, column=0, sticky="ew", padx=(0, 8), pady=(0, 10))
            about.grid_columnconfigure(0, weight=1)
            self.label(about, "Description", size=15, bold=True).grid(row=0, column=0, sticky="w",
                                                                      padx=14, pady=(10, 4))
            text = ctk.CTkTextbox(about, fg_color=PANEL, text_color="#c4c6cc", wrap="word", height=340,
                                  font=ctk.CTkFont(size=13))
            text.grid(row=1, column=0, sticky="ew", padx=8, pady=(0, 10))
            self.set_text(text, mod["text"] or "No description.")

        # -- downloading

        def install_package(self, mod_id, version=""):
            """Download a Thunderstore mod with everything it needs, then install it all."""
            if self.downloads:
                self.log("Another download is still running.")
                return
            off = {str(m["mod_id"]).lower(): m["id"] for m in self.mods.values() if not m["on"]}
            have = [m["mod_id"] for m in self.mods.values() if m["mod_id"]]
            self.downloads += 1
            self.stop_download.clear()
            self.log(f"Getting {mod_id} and what it needs ...")
            temp = tempfile.mkdtemp(prefix="modmanager_")

            def done(order):
                self.finish_download()
                self.change(self.install_packages, order, off, temp)

            def failed(error):
                self.finish_download()
                shutil.rmtree(temp, ignore_errors=True)
                self.log(f"ERROR: {error}")
            self.fetch(self.store.collect, mod_id, have, temp, self.progress_callback(),
                       self.stop_download, version, done=done, failed=failed, pool=self.downloader)

        def install_packages(self, order, off, temp):
            """Runs on the worker. What a mod needs comes before the mod itself."""
            try:
                needs = {n.lower() for item in order for n in item["needs"]}
                self.installer.switch([i for name, i in off.items() if name in needs], True)
                for item in order:
                    title = item["name"].split("-")[1].replace("_", " ")
                    about = {k: item[k] for k in ("name", "version", "needs")}
                    try:
                        self.installer.install(item["path"], title=title, thunder=about)
                    except (InstallError, OSError) as e:
                        self.log(f"ERROR: {title} was not installed: {e}")
                        return
            finally:
                shutil.rmtree(temp, ignore_errors=True)

        def progress_callback(self):
            last = [0.0]

            def progress(done, total):
                if time.time() - last[0] > 0.1 or done == total:
                    last[0] = time.time()
                    self.events.put(("call", self.show_progress, (done, total)))
            return progress

        def get_file(self, mod_id, file_id):
            if self.game.id != CYBERPUNK:
                self.install_package(mod_id)
                return
            user = self.nexus.user
            if not user:
                self.show_login(lambda: self.get_file(mod_id, file_id))
                return
            if user["premium"]:
                self.download(mod_id, file_id)
                return
            url = f"{NEXUS_SITE}/{GAME_DOMAIN}/mods/{mod_id}?tab=files&file_id={file_id}"
            if not handles_links():
                other = link_command()
                note = ("Links for other games will still go to the program that handles them now:\n"
                        + other) if other else "You can turn this off in Settings."
                if self.dialog("Set up Nexus downloads?",
                               "Free Nexus accounts start each download on the website. Should this "
                               "app open Cyberpunk's 'Mod manager download' links, so mods install "
                               "by themselves?", note, "Set it up", "Not now"):
                    self.set_links(True)
            if handles_links():
                url += "&nmm=1"
                self.log("Press 'Slow download' in your browser. The mod installs here by itself.")
            else:
                self.log("Download the file in your browser, then press Scan now on the Install page.")
            webbrowser.open(url)

        def open_link(self, link):
            """Handle a 'Mod manager download' or 'Install with App' link from a website."""
            if link.lower().startswith(THUNDER_LINK + ":"):
                self.open_thunder_link(link)
                return
            info = parse_link(link)
            if not info or info["game"] != GAME_DOMAIN:
                self.log("That Nexus link isn't a Cyberpunk 2077 mod file")
                return
            self.deiconify()
            self.lift()
            if self.game.id != CYBERPUNK:
                if self.downloads:
                    self.after(1000, lambda: self.open_link(link))
                else:
                    self.switch_game(CYBERPUNK, lambda: self.open_link(link))
                return
            if not self.nexus.user:
                self.show_login(lambda: self.open_link(link))
                return
            self.download(info["mod_id"], info["file_id"], info["key"], info["expires"])

        def open_thunder_link(self, link):
            """The link only names the mod, so ask Thunderstore which game it's for."""
            parsed = parse_thunder_link(link)
            if not parsed:
                self.log("ERROR: that Thunderstore link isn't a mod this app can install")
                return
            mod_id, version = parsed
            self.deiconify()
            self.lift()
            self.log(f"Looking up {mod_id} on Thunderstore ...")
            self.fetch(Thunderstore(None).communities, mod_id,
                       done=lambda found: self.install_from_link(mod_id, version, found),
                       failed=lambda e: self.log(f"ERROR: {mod_id}: {e}"))

        def install_from_link(self, mod_id, version, communities):
            games = [g for g in self.games if isinstance(g, ThunderGame) and g.id in communities]
            if not games:
                names = [g["name"] for g in self.listed["games"] if g["id"] in communities]
                self.log(f"ERROR: {mod_id} was not installed. " + (
                    f"It's for {' or '.join(names[:3])}, which wasn't found on this PC. If you have "
                    "it, pick 'Add a game...' at the top." if names else
                    "It's for a game this app doesn't support."))
                return
            game = games[0]
            if len(games) > 1:
                games.sort(key=lambda g: g.id != self.game.id)
                name = self.choice("Which game?", f"{mod_id} works with more than one of your games. "
                                   "Where should it go?", [g.name for g in games])
                if not name:
                    return
                game = next(g for g in games if g.name == name)

            def ready():
                # The mod list has to be loaded first, or mods you already have are downloaded again.
                if self.downloads or self.working:
                    self.after(200, ready)
                elif self.game.id != game.id:
                    self.switch_game(game.id, ready)
                else:
                    self.install_package(mod_id, version)
            ready()

        def download(self, mod_id, file_id, key="", expires=""):
            self.downloads += 1
            self.stop_download.clear()
            self.log("Starting the download ...")

            def done(result):
                path, details, name = result
                self.finish_download()
                self.log(f"Downloaded {os.path.basename(path)}")
                self.auto_tried.add(path)
                self.change(self.install_download, path, details, name)

            def failed(error):
                self.finish_download()
                self.log(f"ERROR: {error}")
                if isinstance(error, NotLoggedIn):
                    self.show_login(lambda: self.download(mod_id, file_id, key, expires))
            self.fetch(self.nexus.download, mod_id, file_id, self.settings["watch_folder"],
                       self.progress_callback(),
                       self.stop_download, key, expires, done=done, failed=failed, pool=self.downloader)

        def install_download(self, path, details, name):
            try:
                self.installer.install(path, details, name)
            except (InstallError, OSError) as e:
                self.log(f"ERROR: {name or os.path.basename(path)} was not installed: {e}")

        def show_progress(self, amount):
            if not self.downloads:
                return
            done, total = amount
            self.progress.set(done / total if total else 0)
            self.progress_text.configure(text=f"{done / 1048576:.1f} of {total / 1048576:.1f} MB")
            self.progress_box.grid(row=0, column=1, sticky="e", padx=8)

        def finish_download(self):
            self.downloads -= 1
            if not self.downloads:
                self.progress_box.grid_forget()

        # -- login

        def show_login(self, then=None):
            self.after_login = then
            if self.login_window and self.login_window.winfo_exists():
                self.login_window.focus_force()
                return
            website = bool(OAUTH_CLIENT_ID)
            shift = 1 if website else 0  # the website login goes above the API key
            win = self.login_window = self.window("Log in to Nexus Mods", 520, 430 if website else 330)
            win.grid_columnconfigure(0, weight=1)
            self.label(win, "Log in to Nexus Mods", size=18, bold=True).grid(
                row=0, column=0, sticky="w", padx=20, pady=(18, 6))
            stop = threading.Event()
            win.bind("<Destroy>", lambda e: stop.set() if e.widget is win else None)
            if website:
                web = ctk.CTkFrame(win, fg_color="transparent")
                web.grid(row=1, column=0, sticky="ew", padx=20)
                self.label(web, "Log in on the Nexus Mods website, then allow this app. Your password "
                                "never comes here.", MUTED, wraplength=480).pack(anchor="w")
                web_status = self.label(web, "", MUTED, 12, wraplength=480)

                def web_failed(error):
                    if win.winfo_exists():
                        web_status.configure(text=str(error), text_color=WARN)
                        self.enable(web_go, True, primary=True)

                def web_login():
                    if web_go.cget("state") != "normal":
                        return
                    self.enable(web_go, False, primary=True)
                    web_status.configure(text="Waiting for the website. Allow the app there.",
                                         text_color=MUTED)
                    self.fetch(self.nexus.log_in_website, stop, done=done, failed=web_failed)
                web_go = self.button(web, "Log in with Nexus Mods", web_login, "primary", width=200)
                web_go.pack(anchor="w", pady=(10, 2))
                web_status.pack(anchor="w")
                self.label(web, "Or use a personal API key:", TEXT, bold=True).pack(anchor="w", pady=(12, 0))
            self.label(win, ("" if website else "Nexus Mods logs apps in with a personal API key "
                                                "instead of your password.\n\n") +
                            "1. Open the key page and log in on the website.\n"
                            "2. Copy the Personal API Key at the bottom of the page.\n"
                            "3. Paste it here.", MUTED, wraplength=480).grid(
                row=1 + shift, column=0, sticky="w", padx=20)
            self.button(win, "Open the key page", lambda: webbrowser.open(
                f"{NEXUS_SITE}/users/myaccount?tab=api"), width=150).grid(
                row=2 + shift, column=0, sticky="w", padx=20, pady=12)
            key = self.entry(win, "Personal API key", show="•")
            key.grid(row=3 + shift, column=0, sticky="ew", padx=20)
            status = self.label(win, "It's stored encrypted for your Windows account only.", MUTED, 12,
                                wraplength=480)
            status.grid(row=4 + shift, column=0, sticky="w", padx=20, pady=4)

            def failed(error):
                if win.winfo_exists():
                    status.configure(text=str(error), text_color=WARN)
                    self.enable(go, True, primary=True)

            def done(user):
                self.log(f"Logged in to Nexus Mods as {user['name']}")
                self.show_profile()
                then, self.after_login = self.after_login, None
                if win.winfo_exists():
                    win.destroy()
                    if then:
                        self.after(100, then)

            def submit(event=None):
                if go.cget("state") == "normal":
                    self.enable(go, False, primary=True)
                    status.configure(text="Checking", text_color=MUTED)
                    self.fetch(self.nexus.log_in, key.get(), done=done, failed=failed)
            go = self.button(win, "Log in", submit, "primary", width=100)
            go.grid(row=5 + shift, column=0, sticky="e", padx=20, pady=(4, 16))
            key.bind("<Return>", submit)
            key.after(200, key.focus_set)

        def log_out(self):
            self.nexus.log_out()
            self.show_profile()
            self.log("Logged out of Nexus Mods")

        # -- page: settings

        def build_settings(self, page):
            page.grid_columnconfigure(0, weight=1)
            box = self.panel(page)
            box.grid(row=0, column=0, sticky="ew", pady=(0, 10))
            box.grid_columnconfigure(1, weight=1)
            self.label(box, "Folders", size=15, bold=True).grid(row=0, column=0, columnspan=2,
                                                                sticky="w", padx=14, pady=(12, 4))
            self.entries = {}
            rows = [("game_folder", "Game folder"), ("watch_folder", "Watch folder"), ("winrar", "WinRAR")]
            for i, (key, text) in enumerate(rows, 1):
                pad = (4, 14 if i == 3 else 4)
                self.label(box, text, MUTED, width=96).grid(row=i, column=0, padx=(14, 6), pady=pad)
                entry = self.entry(box)
                entry.insert(0, self.game.folder if key == "game_folder" else self.settings[key])
                entry.configure(state="readonly")
                entry.grid(row=i, column=1, sticky="ew", pady=pad)
                self.entries[key] = entry
                self.button(box, "Browse", lambda k=key: self.browse_for(k), width=84).grid(
                    row=i, column=2, padx=(8, 14), pady=pad)

            box = self.panel(page)
            box.grid(row=1, column=0, sticky="ew", pady=(0, 10))
            self.label(box, "Mod sites", size=15, bold=True).grid(row=0, column=0, sticky="w",
                                                                   padx=14, pady=(12, 4))
            self.link_switch = self.switch(box, "Install from 'Mod manager download' buttons on Nexus Mods",
                                           handles_links(), self.set_links)
            self.link_switch.grid(row=1, column=0, sticky="w", padx=14, pady=5)
            self.thunder_switch = self.switch(box, "Install from 'Install with App' buttons on Thunderstore",
                                              handles_links(THUNDER_LINK), self.set_thunder_links)
            self.thunder_switch.grid(row=2, column=0, sticky="w", padx=14, pady=5)
            self.switch(box, "Check for mod updates when the app starts", self.settings["check_updates"],
                        lambda v: self.toggle("check_updates", v)).grid(row=3, column=0, sticky="w",
                                                                        padx=14, pady=5)
            self.switch(box, "Show adult mods when browsing", self.settings["adult"],
                        self.set_adult).grid(row=4, column=0, sticky="w", padx=14, pady=(5, 14))

            box = self.panel(page)
            box.grid(row=2, column=0, sticky="ew")
            self.label(box, "App data", size=15, bold=True).grid(row=0, column=0, columnspan=3,
                                                                 sticky="w", padx=14, pady=(12, 4))
            self.button(box, "Open app folder", lambda: self.open_folder(APP_DIR), width=130).grid(
                row=1, column=0, padx=(14, 8), pady=(0, 14))
            self.button(box, "Clear picture cache", self.clear_cache, width=150).grid(
                row=1, column=1, pady=(0, 14))

        def set_links(self, on):
            try:
                if on:
                    take_links(self.settings)
                    self.log("'Mod manager download' links for Cyberpunk 2077 now open here")
                else:
                    give_links_back(self.settings)
                    self.log("Nexus links go to the program that had them before")
            except OSError as e:
                self.log(f"ERROR: could not change who opens Nexus links: {e}")
            self.save_settings()
            self.link_switch.select() if handles_links() else self.link_switch.deselect()

        def set_thunder_links(self, on):
            try:
                if on:
                    take_links(self.settings, THUNDER_LINK)
                    self.log("'Install with App' links on Thunderstore now open here")
                else:
                    give_links_back(self.settings, THUNDER_LINK)
                    other = re.search(r"([^\\]+)\.exe", link_command(THUNDER_LINK))
                    self.log("Thunderstore links " + (f"go to {other[1]} now" if other else
                                                      "don't open any program now"))
            except OSError as e:
                self.log(f"ERROR: could not change who opens Thunderstore links: {e}")
            self.save_settings()
            mine = handles_links(THUNDER_LINK)
            self.thunder_switch.select() if mine else self.thunder_switch.deselect()

        def set_adult(self, value):
            self.toggle("adult", value)
            if self.browse["loaded"]:
                self.search()

        def clear_cache(self):
            shutil.rmtree(CACHE_DIR, ignore_errors=True)
            self.log("Cleared the picture cache")

        # -- page: credits

        def build_credits(self, page):
            page.grid_columnconfigure(0, weight=1)
            page.grid_rowconfigure(0, weight=1)
            box = ScrollPage(page, fg_color=PANEL, corner_radius=8,
                                         scrollbar_button_color=LINE)
            box.grid(row=0, column=0, sticky="nsew")
            box.grid_columnconfigure(1, weight=1)
            ctk.CTkLabel(box, text="", image=ctk.CTkImage(app_icon(), size=(56, 56))).grid(
                row=0, column=0, rowspan=2, padx=(14, 16), pady=14)
            self.label(box, APP_NAME, size=22, bold=True).grid(row=0, column=1, sticky="sw", pady=(14, 0))
            self.label(box, f"Version {VERSION}, made by scei", MUTED).grid(row=1, column=1, sticky="nw",
                                                                            pady=(0, 14))
            groups = [
                ("Built with", [("CustomTkinter", "Tom Schimansky", "https://customtkinter.tomschimansky.com"),
                                ("Pillow", "Jeffrey A. Clark and contributors", "https://python-pillow.github.io"),
                                ("Python", "Python Software Foundation", "https://www.python.org"),
                                ("WinRAR", "Alexander Roshal, win.rar GmbH", "https://www.win-rar.com")]),
                ("Mods come from", [("Nexus Mods", "and every mod author who shares their work there",
                                     NEXUS_SITE),
                                    ("Thunderstore", "and every mod author who shares their work there",
                                     THUNDERSTORE)]),
                ("Mod loaders and frameworks", [
                    ("BepInEx", "the BepInEx team", "https://github.com/BepInEx/BepInEx"),
                    ("MelonLoader", "Lava Gang", "https://github.com/LavaGang/MelonLoader"),
                    ("Cyber Engine Tweaks", "yamashi and contributors", f"{NEXUS_SITE}/{GAME_DOMAIN}/mods/107"),
                    ("RED4ext", "WopsS and contributors", f"{NEXUS_SITE}/{GAME_DOMAIN}/mods/2380"),
                    ("redscript", "jac3km4 and contributors", f"{NEXUS_SITE}/{GAME_DOMAIN}/mods/1511"),
                    ("ArchiveXL, TweakXL and Codeware", "psiberx", f"{NEXUS_SITE}/{GAME_DOMAIN}/mods/4198")]),
                ("Game list and install rules", [
                    ("r2modman", "ebkr and contributors", "https://github.com/ebkr/r2modmanPlus"),
                    ("Thunderstore", "keeps the public list of supported games", THUNDERSTORE)]),
                ("The games", [
                    ("Every supported game", "thanks to the developers who made them and let people mod them",
                     f"{THUNDERSTORE}/communities/"),
                    ("Cyberpunk 2077", "CD PROJEKT RED", "https://www.cyberpunk.net"),
                    ("Garry's Mod", "Facepunch Studios", "https://gmod.facepunch.com")])]
            row = 2
            for title, people in groups:
                self.label(box, title, ACCENT, 14, True).grid(row=row, column=0, columnspan=3, sticky="w",
                                                              padx=14, pady=(12, 4))
                row += 1
                for name, who, url in people:
                    line = ctk.CTkFrame(box, fg_color="transparent")
                    line.grid(row=row, column=0, columnspan=3, sticky="ew", padx=14, pady=1)
                    line.grid_columnconfigure(1, weight=1)
                    self.label(line, name, bold=True, width=250).grid(row=0, column=0, sticky="w")
                    self.label(line, who, MUTED).grid(row=0, column=1, sticky="w")
                    self.button(line, "Website", lambda u=url: webbrowser.open(u), width=76, height=26).grid(
                        row=0, column=2)
                    row += 1
            self.label(box, "This is a fan-made tool. It isn't affiliated with or endorsed by any game's developer "
                            "or publisher, Nexus Mods or Thunderstore.", MUTED, 12, wraplength=800).grid(
                row=row, column=0, columnspan=3, sticky="w", padx=14, pady=(18, 14))

        # -- log at the bottom

        def build_log(self):
            box = ctk.CTkFrame(self, fg_color="transparent")
            box.grid(row=3, column=0, sticky="ew", padx=16, pady=(8, 12))
            box.grid_columnconfigure(0, weight=1)
            self.last_line = self.label(box, color=MUTED, size=12)
            self.last_line.grid(row=0, column=0, sticky="ew")
            self.progress_box = ctk.CTkFrame(box, fg_color="transparent")
            self.progress_text = self.label(self.progress_box, color=MUTED, size=12)
            self.progress_text.grid(row=0, column=0, padx=8)
            self.progress = ctk.CTkProgressBar(self.progress_box, width=180, height=8, fg_color=LINE,
                                               progress_color=ACCENT)
            self.progress.grid(row=0, column=1)
            self.button(self.progress_box, "Cancel", self.stop_download.set, width=64, height=26).grid(
                row=0, column=2, padx=(8, 0))
            self.log_button = self.button(box, "Hide log", self.toggle_log, width=76, height=26)
            self.log_button.grid(row=0, column=2)
            self.log_box = ctk.CTkTextbox(box, fg_color=PANEL, text_color=MUTED, corner_radius=8,
                                          font=ctk.CTkFont("Consolas", 12), height=120, wrap="word",
                                          state="disabled")
            self.show_log(self.settings["show_log"])

        def toggle_log(self):
            self.toggle("show_log", not self.settings["show_log"])
            self.show_log(self.settings["show_log"])

        def show_log(self, on):
            self.log_button.configure(text="Hide log" if on else "Show log")
            if on:
                self.log_box.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(6, 0))
                self.log_box.see("end")
            else:
                self.log_box.grid_forget()

        def write_log(self, text):
            self.log_box.configure(state="normal")
            self.log_box.insert("end", text + "\n")
            if int(self.log_box.index("end").split(".")[0]) > 2000:
                self.log_box.delete("1.0", "500.0")
            self.log_box.configure(state="disabled")
            self.log_box.see("end")
            line = text.split("\n")[0].split("] ", 1)[-1].strip()
            self.last_line.configure(text=line if len(line) < 110 else line[:107] + "...",
                                     text_color=WARN if line.startswith("ERROR") else MUTED)

        # -- background work

        def work(self):
            """The worker thread: everything that touches mod files runs here, one at a time."""
            while True:
                func, args, done = self.jobs.get()
                try:
                    result = func(*args)
                    if done:
                        self.events.put(("call", done, result))
                except InstallError as e:
                    self.log(f"ERROR: {e}")
                except Exception as e:
                    self.log(f"ERROR: {type(e).__name__}: {e}\n{traceback.format_exc()}")
                self.events.put(("done",))

        def submit(self, func, *args, done=None):
            self.working = True
            self.jobs.put((func, args, done))
            self.refresh_buttons()

        def fetch(self, func, *args, done, failed, pool=None):
            """Run something slow from the internet without blocking the window."""
            def job():
                try:
                    self.events.put(("call", done, func(*args)))
                except InstallError as e:
                    self.events.put(("call", failed, e))
                except Exception as e:
                    self.events.put(("call", failed, InstallError(f"{type(e).__name__}: {e}")))
            (pool or self.net).submit(job)

        def log(self, text):
            self.events.put(("log", f"[{datetime.now():%H:%M:%S}] {text}"))

        def wait_for(self, func, *args, **kw):
            """Called from the worker: run a dialog in the window and wait for its answer."""
            answer, ready = [None], threading.Event()
            self.events.put(("ask", func, args, kw, answer, ready))
            ready.wait()
            return answer[0]

        def ask(self, *question, danger=False):
            return bool(self.wait_for(self.dialog, *question, danger=danger))

        def choose(self, *question):
            return self.wait_for(self.choice, *question)

        def pump(self):
            try:
                for _ in range(200):
                    event = self.events.get_nowait()
                    if event[0] == "log":
                        self.write_log(event[1])
                    elif event[0] == "call":
                        event[1](event[2])
                    elif event[0] == "ask":
                        try:
                            event[4][0] = event[1](*event[2], **event[3])
                        finally:
                            event[5].set()
                    elif event[0] == "done":
                        self.jobs.task_done()
                        self.working = self.jobs.unfinished_tasks > 0
                        self.refresh_buttons()
                        if not self.working:
                            self.show_details()
            except queue.Empty:
                pass
            finally:
                self.after(60, self.pump)

        # -- dialogs

        def window(self, title, width, height):
            win = ctk.CTkToplevel(self, fg_color=BG)
            win.title(title)
            self.set_icon(win)
            x = self.winfo_rootx() + (self.winfo_width() - int(width * self.scale)) // 2
            y = self.winfo_rooty() + (self.winfo_height() - int(height * self.scale)) // 3
            win.geometry(f"{width}x{height}+{max(x, 0)}+{max(y, 0)}")
            win.transient(self)
            win.bind("<Escape>", lambda e: win.destroy())
            return win

        def modal(self, win):
            win.wait_visibility()
            win.grab_set()
            win.focus_force()
            self.wait_window(win)

        def dialog(self, title, text, detail, yes, no, danger=False):
            win = self.window(title, 600, 380)
            win.grid_columnconfigure(0, weight=1)
            win.grid_rowconfigure(1, weight=1)
            result = [False]

            def accept():
                result[0] = True
                win.destroy()

            self.label(win, text, wraplength=560).grid(row=0, column=0, sticky="ew", padx=18, pady=(18, 10))
            box = ctk.CTkTextbox(win, fg_color=PANEL, text_color=MUTED, wrap="none",
                                 font=ctk.CTkFont("Consolas", 12))
            self.set_text(box, detail)
            box.grid(row=1, column=0, sticky="nsew", padx=18)
            bar = ctk.CTkFrame(win, fg_color="transparent")
            bar.grid(row=2, column=0, sticky="e", padx=18, pady=16)
            self.button(bar, no, win.destroy).pack(side="left", padx=(0, 8))
            self.button(bar, yes, accept, "danger" if danger else "primary").pack(side="left")
            self.modal(win)
            return result[0]

        def choice(self, title, text, options):
            win = self.window(title, 560, 400)
            win.grid_columnconfigure(0, weight=1)
            win.grid_rowconfigure(1, weight=1)
            picked, result = tk.StringVar(win, options[0]), [None]

            def accept():
                result[0] = picked.get()
                win.destroy()

            self.label(win, text, wraplength=520).grid(row=0, column=0, sticky="ew", padx=18, pady=(18, 10))
            box = ScrollPage(win, fg_color=PANEL, corner_radius=8, scrollbar_button_color=LINE)
            box.grid(row=1, column=0, sticky="nsew", padx=18)
            for option in options:
                ctk.CTkRadioButton(box, text=option, value=option, variable=picked, text_color=TEXT,
                                   fg_color=ACCENT, hover_color=ACCENT_HOVER, border_color=LINE).pack(
                    anchor="w", pady=6, padx=6)
            bar = ctk.CTkFrame(win, fg_color="transparent")
            bar.grid(row=2, column=0, sticky="e", padx=18, pady=16)
            self.button(bar, "Cancel", win.destroy).pack(side="left", padx=(0, 8))
            self.button(bar, "Install", accept, "primary").pack(side="left")
            self.modal(win)
            return result[0]

        # -- settings and setup

        def save_settings(self):
            try:
                save_json(SETTINGS_FILE, self.settings)
            except OSError as e:
                self.log(f"ERROR: could not save settings: {e}")

        def toggle(self, key, value):
            self.settings[key] = value
            self.save_settings()
            if value and key in ("auto_watch", "auto_install") and not self.working:
                self.scan()

        def browse_for(self, key):
            if self.working:
                self.log("Wait for the current job to finish before changing this.")
                return
            current = self.game.folder if key == "game_folder" else self.settings[key]
            if key == "winrar":
                start = os.path.dirname(current) or os.environ.get("ProgramFiles", "C:\\")
                path = filedialog.askopenfilename(parent=self, title="Find WinRAR.exe or UnRAR.exe",
                                                  initialdir=start,
                                                  filetypes=[("WinRAR", "WinRAR.exe UnRAR.exe")])
            else:
                path = filedialog.askdirectory(parent=self, initialdir=current, mustexist=True)
            if not path:
                return
            path = os.path.normpath(path)
            if key == "winrar" and os.path.basename(path).lower() not in ("winrar.exe", "unrar.exe"):
                self.log("ERROR: pick WinRAR.exe or UnRAR.exe")
                return
            if key == "game_folder":
                self.game.set_folder(path)
            else:
                self.settings[key] = path
            self.show_folder(key, path)
            self.save_settings()
            self.check_setup()
            self.scan(True)

        def show_folder(self, key, path):
            entry = self.entries[key]
            entry.configure(state="normal")
            entry.delete(0, "end")
            entry.insert(0, path)
            entry.configure(state="readonly")

        def check_setup(self):
            """Show a warning bar when something would stop installs from working."""
            game, text, admin = self.game.folder, "", False
            self.watch_label.configure(text=f"Mods and archives in {self.settings['watch_folder']}")
            if not self.game.valid(game):
                text = f"{self.game.exes[0]} was not found in the game folder. Pick the right one in Settings."
            elif not winrar_tool(self.settings["winrar"], "WinRAR.exe"):
                text = ("WinRAR.exe was not found. Install WinRAR or find it in Settings. "
                        "Without it only .rar files can be opened, if UnRAR.exe is set.")
            elif not can_write(game):
                admin = not is_admin()
                text = "Windows won't let this app write to the game folder. " + (
                    "Run it as admin to install mods." if admin else "Check the folder's permissions.")
            if text:
                self.banner_text.configure(text=text)
                self.banner.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 10))
                self.log(f"WARNING: {text}")
            else:
                self.banner.grid_forget()
            if admin:
                self.admin_button.grid(row=0, column=1, padx=14)
            else:
                self.admin_button.grid_forget()

        def play(self):
            if self.working:
                self.log("Wait for the current job to finish, then press Play again.")
                return
            try:
                self.game.launch()
                self.log(f"Starting {self.game.name} ...")
            except OSError as e:
                self.log(f"ERROR: could not start the game: {e}")

        def elevate(self):
            if self.working or self.downloads:
                return
            release_lock()
            if relaunch_as_admin():
                self.destroy()
            else:
                take_lock()
                self.log("Admin rights were not given, so mods can't be installed yet.")

        def watch_links(self):
            for link in waiting_links():
                self.open_link(link)

        def close(self):
            if self.working:
                self.log("Still working. The window can be closed when the current job is done.")
                return
            if self.downloads and not self.dialog("Stop the download?", "A download is still running.",
                                                  "Closing the app cancels it.", "Close anyway",
                                                  "Keep downloading"):
                return
            self.stop_download.set()
            if self.state() == "normal":
                self.settings["geometry"] = (f"{int(self.winfo_width() / self.scale)}x"
                                             f"{int(self.winfo_height() / self.scale)}")
            self.save_settings()
            self.net.shutdown(wait=False, cancel_futures=True)
            self.downloader.shutdown(wait=False, cancel_futures=True)
            self.destroy()

        def destroy(self):
            self.stop_download.set()
            super().destroy()

    app = App()

    def links():
        app.watch_links()
        app.after(500, links)
    app.after(500, links)
    return app


LOCK = None


def take_lock():
    """Only one copy may run, so two windows never write installed.json at once."""
    global LOCK
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.restype = ctypes.c_void_p
    handle = kernel.CreateMutexW(None, False, "CP2077ModInstaller_single")
    error = ctypes.get_last_error()
    if handle and error != 183:
        LOCK = handle
        return True
    if handle:
        kernel.CloseHandle(ctypes.c_void_p(handle))
    return False


def release_lock():
    global LOCK
    if LOCK:
        ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(LOCK))
        LOCK = None


def main():
    APP_DIR.mkdir(parents=True, exist_ok=True)
    link = next((a for a in sys.argv[1:] if a.lower().startswith((NXM + ":", THUNDER_LINK + ":"))), "")
    if link and not SAFE_LINK.fullmatch(link):
        return
    if link.lower().startswith(NXM + ":") and urllib.parse.urlsplit(link).netloc.lower() != GAME_DOMAIN:
        pass_link_on(link, load_settings())
        return
    missing = []
    for module, package in (("customtkinter", "customtkinter"), ("PIL", "pillow")):
        try:
            __import__(module)
        except ImportError:
            missing.append(package)
    if missing:
        message(f"This Python version is missing: {', '.join(missing)}\n\nInstall with:\n"
                f'"{Path(sys.executable).with_name("python.exe")}" -m pip install {" ".join(missing)}')
        return
    # A second launch right after "Restart as admin" may overlap with the closing window.
    for _ in range(30 if "--elevated" in sys.argv else 1):
        if take_lock():
            break
        time.sleep(0.1)
    else:
        if link:
            deliver_link(link)  # the open window picks it up
        else:
            message("The mod manager is already open.")
        return
    game = load_settings()["game_folder"]
    if "--elevated" not in sys.argv and not is_admin() and is_game(game) and not can_write(game):
        release_lock()
        if relaunch_as_admin(link):
            return
        take_lock()
    # Gives the taskbar button this app's icon instead of Python's.
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("scei.HomemadeModManager")
    build_app(link).mainloop()


if __name__ == "__main__":
    try:
        main()
    except ValueError as e:
        message(f"installed.json could not be read, so nothing was started.\n\n{LOG_FILE}\n\n{e}")
    except Exception:
        message(traceback.format_exc())
