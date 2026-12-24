"""What was done and when, in ~/.athenaeum-activity.db. Athenaeum writes it; Pond Calendar only reads it."""
import os, sqlite3, subprocess, time
from contextlib import closing
from pathlib import Path

PATH = Path.home() / ".athenaeum-activity.db"


def _open():
    db = sqlite3.connect(str(PATH), timeout=5)
    db.execute("CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT, time REAL, kind TEXT, "
               "project TEXT, ref TEXT, UNIQUE(kind, project, ref))")
    db.execute("CREATE TABLE IF NOT EXISTS seen (source TEXT PRIMARY KEY, tip TEXT)")
    return db


def _git(folder, *args):
    done = subprocess.run(["git", "-C", str(folder), *args], capture_output=True, timeout=60,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return "" if done.returncode else done.stdout.decode("utf-8", "replace").strip()


def record(kind, project, ref=None):
    """Note one event. Never raises: the calendar must not break a commit or a push."""
    # "open" keeps one row per project per day and moves it to the latest time
    ref = ref or time.strftime("%Y-%m-%d")
    verb = "REPLACE" if kind == "open" else "IGNORE"
    try:
        with closing(_open()) as db, db:
            db.execute(f"INSERT OR {verb} INTO events (time, kind, project, ref) VALUES (?,?,?,?)",
                       (time.time(), kind, os.path.normpath(project), ref))
    except sqlite3.Error:
        pass


def note(kind, top):
    """Record a commit or push of the repository's newest commit."""
    try:
        head = _git(top, "rev-parse", "HEAD")
    except (OSError, subprocess.SubprocessError):
        return
    if head:
        record(kind, top, head)


def _collect(db, folder, project, where, commits):
    """Add new commits and saved versions from one repository. Unchanged repositories are skipped."""
    tip = _git(folder, *where, "for-each-ref", "--format=%(objectname)", "refs/heads", "refs/athenaeum")
    source = "|".join([project, *where])
    if not tip or db.execute("SELECT tip FROM seen WHERE source = ?", (source,)).fetchone() == (tip,):
        return
    rows = []
    if commits:
        email = _git(folder, "config", "user.email")  # a cloned project must not count other people's work
        mine = ["--fixed-strings", "-i", f"--author=<{email}>"] if email else []
        for line in _git(folder, "log", "--branches", "--format=%H %at", *mine).splitlines():
            ref, when = line.split()
            rows.append((int(when), "commit", project, ref))
    for line in _git(folder, *where, "for-each-ref", "refs/athenaeum",
                     "--format=%(objectname)%00%(creatordate:unix)%00%(subject)").splitlines():
        ref, when, name = line.split("\0", 2)
        if not name.startswith("Before switching to "):  # automatic backup, not your work
            rows.append((int(when), "save", project, ref))
    db.executemany("INSERT OR IGNORE INTO events (time, kind, project, ref) VALUES (?,?,?,?)", rows)
    db.execute("INSERT OR REPLACE INTO seen VALUES (?, ?)", (source, tip))


def sync(folders, data):
    """Pick up commits made outside Athenaeum, and saved versions. Run on a background thread."""
    import versions
    home = os.path.normpath(Path.home())
    with closing(_open()) as db:
        for folder in folders:
            if not os.path.isdir(folder):
                continue
            try:
                with db:
                    top = _git(folder, "rev-parse", "--show-toplevel")
                    if top and os.path.normpath(top) != home:
                        _collect(db, top, os.path.normpath(top), [], True)
                    store = versions.Project(folder, data).store
                    if (store / "HEAD").exists():
                        _collect(db, folder, os.path.normpath(folder), ["--git-dir", str(store)], False)
            except (OSError, ValueError, subprocess.SubprocessError):
                continue  # one broken project must not hide the others
