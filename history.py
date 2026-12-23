"""Version snapshots: earlier copies of files in project folders that do not use Git."""
import hashlib, os, time
from pathlib import Path

from backend import CODE

TYPES = CODE | {".txt", ".csv", ".ini", ".cfg", ".rtf", ".docx"}
BIGGEST, KEEP = 2_000_000, 20


def has_git(path):
    path = Path(path)
    return any((p / ".git").exists() for p in (path, *path.parents))


def _box(store, path):
    return Path(store) / hashlib.sha1(os.path.normcase(os.path.abspath(path)).encode("utf-8", "replace")).hexdigest()


def versions(store, path):
    """[(when the file was last changed, its saved copy)], newest first."""
    found = [(int(f.stem), f) for f in _box(store, path).glob("*") if f.stem.isdigit()]
    return [(ns / 1e9, f) for ns, f in sorted(found, reverse=True)]


def moved(store, old, new):
    """Carry saved versions along when a file, or a folder of files, is moved or renamed."""
    if not Path(store).is_dir():
        return
    new = Path(new)
    for f in [new, *(Path(d, n) for d, _, names in os.walk(new) for n in names)]:
        was = _box(store, old if f == new else Path(old) / f.relative_to(new))
        box = _box(store, f)
        if was == box or not was.is_dir():
            continue
        try:
            box.mkdir(exist_ok=True)
            for copy in was.iterdir():
                os.replace(copy, box / copy.name)
            was.rmdir()
        except OSError:
            continue  # the copies stay in the store either way


def keep(store, path):
    """Save the file as it is now. True when a copy of its current contents exists."""
    path = Path(path)
    try:
        info = path.stat()
        if path.suffix.lower() not in TYPES or info.st_size > BIGGEST:
            return False
        box = _box(store, path)
        copy = box / f"{info.st_mtime_ns}{path.suffix}"
        if copy.exists() and copy.stat().st_size == info.st_size:
            return True
        data = path.read_bytes()
        saved = versions(store, path)
        if saved and saved[0][1].stat().st_size == len(data) and saved[0][1].read_bytes() == data:
            return True  # saved again without any change
        box.mkdir(parents=True, exist_ok=True)
        part = box / "new.part"
        part.write_bytes(data)
        os.replace(part, copy)
        for _, old in versions(store, path)[KEEP:]:
            old.unlink()
        return True
    except OSError:
        return False


def restore(store, path, copy):
    """Put an earlier copy back. What is there now is saved first, so this can be reversed."""
    data = Path(copy).read_bytes()  # read before keep(), which may drop the oldest copy
    if os.path.exists(path) and not keep(store, path):
        raise OSError("The current file could not be saved first, so nothing was changed.")
    Path(path).write_bytes(data)


def when(stamp):
    return time.strftime("%d %b %Y, %H:%M:%S", time.localtime(stamp))
