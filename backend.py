"""Everything that is not a widget: links, database, file index, renaming, locks, local AI."""
import ctypes, difflib, errno, json, math, os, re, shutil, sqlite3, stat, sys, time, urllib.error, urllib.request, uuid, zipfile
from pathlib import Path

CODE = set(".py .js .jsx .ts .tsx .html .css .scss .md .java .kt .cs .c .h .cpp .hpp .go .rs "
           ".php .rb .swift .dart .vue .svelte .sql .sh .ps1 .psm1 .bat .json .yaml .yml .toml .xml".split())
IMAGES = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico", ".bmp"}
CONFIG = {".json", ".yaml", ".yml", ".toml", ".xml", ".ini", ".cfg"}
SKIP = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", "target", ".next", ".nuxt"}
INDEX_SKIP = {".git", "node_modules", "__pycache__", ".venv", "venv", "$recycle.bin", "system volume information",
              # caches and app data: hundreds of thousands of files nobody searches for by name
              "appdata", ".cache", ".gradle", ".npm", ".nuget", ".cargo", ".rustup", "site-packages"}
LIMIT = 1000  # shortcut: the map is built on the UI thread; collapse folders if this gets slow
SHARED = ".athenaeum.json"  # line edits kept in the project, so they can be committed
EDITS = ("links", "removed", "rejected", "labels")
# characters, device names and endings that Windows refuses or silently changes
BAD_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]|[. ]$|^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])( *\..*)?$', re.I)


# ---------------------------------------------------------------- scanning and links

def scan(root, limit=LIMIT):
    found = []
    for folder, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP)
        for n in sorted(names):
            if n == SHARED:  # it names files, so it would link to all of them
                continue
            found.append(Path(folder, n))
            if len(found) >= limit:
                return found
    return found


def collect(paths, limit=LIMIT):
    """Files for a hand-picked project: files as given, folders expanded."""
    found = {}
    for p in map(Path, paths):
        for f in (scan(p, limit) if p.is_dir() else [p] if p.is_file() else []):
            found[f] = None
    return list(found)[:limit]


def _norm(p):
    return os.path.normcase(os.path.normpath(p))


JS = (".ts", ".tsx", ".js", ".jsx", ".vue", ".svelte", ".json")
TYPED = {".cs": {".cs"}, ".swift": {".swift"}, ".java": {".java", ".kt"}, ".kt": {".java", ".kt"}, ".go": {".go"}}
DECLARE = re.compile(r"\b(?:class|interface|struct|enum|record|protocol|object|type)\s+([A-Z]\w{2,})")


def _specs(ext, text):
    """Strings in a file that may name another file. Each is a path without a fixed base."""
    specs = re.findall(r"""["'`]([^"'`\n]{1,200})["'`]""", text)
    specs = [s for s in specs if s.startswith((".", "package:", "@/"))
             or Path(s).suffix.lower() in CODE | IMAGES]
    if ext == ".md":
        specs += re.findall(r"\]\(([^)\s#]+)", text)
    if ext == ".py":
        for base, names in re.findall(r"^\s*from\s+([.\w]+)\s+import\s+\(?([\w ,]+)", text, re.M):
            dots = len(base) - len(base.lstrip("."))
            prefix = ("./" + "../" * (dots - 1)) if dots else ""
            mod = prefix + base.lstrip(".").replace(".", "/")
            specs.append(mod)
            specs += [f"{mod.rstrip('/')}/{n.split()[0]}" if mod else n.split()[0]
                      for n in names.split(",") if n.strip()]
        for group in re.findall(r"^\s*import\s+([\w. ,]+)", text, re.M):
            specs += [n.split()[0].replace(".", "/") for n in group.split(",") if n.strip()]
    elif ext in {".java", ".kt"}:
        specs += [s.replace(".", "/") for s in re.findall(r"^\s*import\s+(?:static\s+)?([\w.]+)", text, re.M)]
    elif ext in {".c", ".h", ".cpp", ".hpp"}:
        specs += re.findall(r"^\s*#\s*include\s*<([^>\n]+)>", text, re.M)
    elif ext == ".rs":
        specs += re.findall(r"^\s*(?:pub\s+)?mod\s+(\w+)\s*;", text, re.M)
        for use in re.findall(r"^\s*(?:pub\s+)?use\s+crate::([\w:]+)", text, re.M):
            parts = use.split("::")
            specs += ["src/" + "/".join(parts[:n]) for n in range(len(parts), 0, -1)]
    elif ext == ".php":
        specs += [s.replace("\\", "/") for s in re.findall(r"^\s*use\s+([\w\\]+)", text, re.M)]
    elif ext == ".rb":
        specs += re.findall(r"""\brequire(?:_relative)?\s*\(?\s*["']([^"'\n]+)""", text)
    elif ext in {".css", ".scss"}:
        specs += re.findall(r"""@(?:import|use|forward)\s+["']([^"'\n]+)""", text)
        specs += re.findall(r"url\(\s*([^\"')\s]+)", text)
    elif ext == ".sql":
        specs += re.findall(r"^\s*(?:\\i|\\ir|source|:r|@@?)\s+([^\s;]+)", text, re.M | re.I)
    elif ext in {".sh", ".ps1", ".psm1", ".bat"}:
        specs += re.findall(r"(?:^|[;&|]\s*)\s*(?:source|\.|&|bash|sh|call|Import-Module)\s+([^\s;|&]+)", text, re.M | re.I)
        specs += re.findall(r"(?:^|\s)(\.{1,2}[\\/][^\s;|&\"']+)", text)
    elif ext in {".yaml", ".yml", ".toml"}:
        specs += [s for s in re.findall(r"[:=-]\s+([\w./\\-]+\.\w+)\s*$", text, re.M)]
    return specs


SCRIPTS = {".ts", ".tsx", ".js", ".jsx", ".vue", ".svelte"}
IMPORTED = re.compile(r"""(?:\bfrom|\bimport|\brequire)\s*\(?\s*["']([^"'\n]+)["']""")
JSON_STRING = r'"(?:\\.|[^"\\])*"'


def _jsonc(path):
    """A tsconfig as a dict. It may hold comments and trailing commas; {} when unreadable."""
    try:
        text = path.read_text(encoding="utf-8-sig", errors="ignore")
        # strings are matched first, so the "/*" inside "@/*" is not taken for a comment
        for junk in (r"//[^\n]*|/\*.*?\*/", r",(?=\s*[}\]])"):
            text = re.sub(f"({JSON_STRING})|{junk}", lambda m: m.group(1) or " ", text, flags=re.S)
        data = json.loads(text)
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _options(config, seen):
    """(baseUrl folder or None, paths, folder that paths are relative to), following 'extends'."""
    if config in seen or len(seen) > 20:
        return None, {}, None
    seen = seen | {config}
    data = _jsonc(config)
    base, paths, home = None, {}, None
    parents = data.get("extends", [])
    for name in [parents] if isinstance(parents, str) else parents if isinstance(parents, list) else []:
        # shortcut: a config that comes from a package is not followed
        if isinstance(name, str) and name.startswith("."):
            parent = config.parent / name
            if not parent.is_file():
                parent = parent.with_name(parent.name + ".json")
            b, p, h = _options(Path(os.path.normpath(parent)), seen)
            base = b or base
            if p:
                paths, home = p, h
    own = data.get("compilerOptions")
    own = own if isinstance(own, dict) else {}
    if isinstance(own.get("baseUrl"), str):
        base = os.path.normpath(os.path.join(config.parent, own["baseUrl"]))
    if isinstance(own.get("paths"), dict):
        paths, home = own["paths"], str(config.parent)
    return base, paths, home


def _project_options(config):
    base, paths, home = _options(config, frozenset())
    references = _jsonc(config).get("references")
    if not paths and isinstance(references, list):  # Vite keeps paths in tsconfig.app.json
        for ref in references:
            if isinstance(ref, dict) and isinstance(ref.get("path"), str):
                other = config.parent / ref["path"]
                other = other / "tsconfig.json" if other.is_dir() else other
                b, p, h = _options(Path(os.path.normpath(other)), frozenset())
                if p:
                    return b or base, p, h
    return base, paths, home


def _ts_options(folder, root, cache):
    """Options of the nearest tsconfig.json or jsconfig.json, no higher than the project."""
    if folder not in cache:
        config = next((folder / n for n in ("tsconfig.json", "jsconfig.json") if (folder / n).is_file()), None)
        if config:
            cache[folder] = _project_options(config)
        elif folder == root or root not in folder.parents:
            cache[folder] = None, {}, None
        else:
            cache[folder] = _ts_options(folder.parent, root, cache)
    return cache[folder]


def _aliased(spec, options):
    """Paths that 'spec' may stand for under 'paths' or 'baseUrl'."""
    base, paths, home = options
    best = None  # (length of the fixed prefix, targets, text matched by *)
    for pattern, targets in paths.items():
        head, star, tail = pattern.partition("*")
        if not star and spec == pattern:
            best = (math.inf, targets, "")
            break
        if star and len(spec) >= len(head) + len(tail) and spec.startswith(head) and spec.endswith(tail) \
                and (best is None or len(head) > best[0]):
            best = (len(head), targets, spec[len(head):len(spec) - len(tail)])
    if best and isinstance(best[1], list):
        return [os.path.normpath(os.path.join(base or home, t.replace("*", best[2])))
                for t in best[1] if isinstance(t, str)]
    return [os.path.normpath(os.path.join(base, spec))] if base and not spec.startswith((".", "/")) else []


def _candidates(path, ext):
    tries = [path, path + ext]
    if ext in {".ts", ".tsx", ".js", ".jsx", ".vue", ".svelte"}:
        tries += [path + e for e in JS] + [os.path.join(path, "index" + e) for e in JS]
    elif ext == ".rs":
        tries.append(os.path.join(path, "mod.rs"))
    elif ext == ".py":
        tries.append(os.path.join(path, "__init__.py"))
    elif ext in {".css", ".scss"}:
        head, tail = os.path.split(path)
        tries += [path + ".scss", path + ".css", os.path.join(head, "_" + tail),
                  os.path.join(head, "_" + tail + ".scss"), os.path.join(path, "_index.scss")]
    elif ext in {".java", ".kt"}:
        tries += [path + ".java", path + ".kt"]
    return tries


def find_links(root, files):
    """Return {(user, used)}. shortcut: pattern matching, not a real parser per language."""
    root = Path(root)
    by_path = {_norm(f): f for f in files}
    texts, links = {}, set()
    for f in files:
        try:
            if f.suffix.lower() in CODE and f.stat().st_size <= 500_000:
                texts[f] = f.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue

    def suffix_match(spec, ext):
        """Java, PHP and C/C++ name files from a source root that we do not know."""
        for want in _candidates(os.path.normcase(os.path.normpath(spec)), ext):
            hits = [f for k, f in by_path.items() if k.endswith(os.sep + want)]
            if len(hits) == 1:
                return hits[0]

    go_module = ""
    for f in files:
        if f.name == "go.mod":
            found = re.search(r"^module\s+(\S+)", read_text(f) or _plain(f), re.M)
            go_module = found.group(1) if found else ""

    configs = {}
    for f, text in texts.items():
        ext = f.suffix.lower()
        options = _ts_options(f.parent, root, configs) if ext in SCRIPTS else (None, {}, None)
        if options[0] or options[1]:
            for spec in IMPORTED.findall(text):
                for path in _aliased(spec, options):
                    tries = map(os.path.normcase, _candidates(path, ext))
                    hit = next((by_path[k] for k in tries if k in by_path), None)
                    if hit:
                        if hit != f:
                            links.add((f, hit))
                        break
        for spec in _specs(ext, text):
            spec = spec.replace("\\", "/")
            if (options[0] or options[1]) and any(
                    os.path.normcase(k) in by_path for p in _aliased(spec, options) for k in _candidates(p, ext)):
                continue  # the tsconfig decides what this one means
            bases = [f.parent, root]
            if spec.startswith("package:"):  # Dart
                spec, bases = spec.split("/", 1)[-1], [root / "lib"]
            elif spec.startswith("@/"):  # common JS alias for src/
                spec, bases = spec[2:], [root / "src", root]
            spec = spec.lstrip("/")
            hit = None
            for base in bases:
                tries = _candidates(os.path.normpath(os.path.join(base, spec)), ext)
                hit = next((by_path[k] for k in map(os.path.normcase, tries) if k in by_path), None)
                if hit:
                    break
            if not hit and "/" in spec and not spec.startswith(".") and ext in {".java", ".kt", ".php", ".c", ".cpp", ".h", ".hpp"}:
                hit = suffix_match(spec, ext)
            if hit and hit != f:
                links.add((f, hit))
        if ext == ".go" and go_module:
            for pkg in re.findall(r'"%s/([^"\n]+)"' % re.escape(go_module), text):
                folder = _norm(root / pkg)
                links |= {(f, g) for g in texts if g.suffix == ".go" and _norm(g.parent) == folder and g != f}

    # C#, Swift, Java, Kotlin and Go use each other's types without naming the file.
    declared = {}
    for f, text in texts.items():
        if f.suffix.lower() in TYPED:
            for name in DECLARE.findall(text):
                declared.setdefault(name, set()).add(f)
    if declared:
        for f, text in texts.items():
            allowed = TYPED.get(f.suffix.lower())
            if not allowed:
                continue
            bare = re.sub(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\\n])*"', " ", text, flags=re.S)
            for word in set(re.findall(r"\b[A-Z]\w{2,}\b", bare)):
                owners = declared.get(word, ())
                if len(owners) == 1:  # the same name declared twice would be a coin toss
                    owner = next(iter(owners))
                    if owner != f and owner.suffix.lower() in allowed:
                        links.add((f, owner))
    return links


def _plain(f):
    try:
        return f.read_text(encoding="utf-8", errors="ignore") if f.stat().st_size <= 2_000_000 else ""
    except OSError:
        return ""


def read_text(f):
    """Plain text of a document, PDF or config file; empty when it cannot be read."""
    ext = f.suffix.lower()
    try:
        if f.stat().st_size > 2_000_000:
            return ""
        if ext == ".pdf":
            from PySide6.QtPdf import QPdfDocument
            doc = QPdfDocument(None)
            doc.load(str(f))
            return "\n".join(doc.getAllText(i).text() for i in range(doc.pageCount()))
        if ext == ".docx":
            with zipfile.ZipFile(f) as z:
                xml = z.read("word/document.xml").decode("utf-8", "ignore")
                return re.sub(r"<[^>]+>", "", xml.replace("</w:p>", "\n"))
        if ext in {".txt", ".md"} | CONFIG:
            return _plain(f)
    except (OSError, KeyError, ImportError, zipfile.BadZipFile):
        pass
    return ""


def find_mentions(files):
    found = set()
    names = [(g, n, re.compile(rf"(?<![\w.-]){re.escape(n)}(?![\w-])")) for g, n in
             ((g, g.name.lower()) for g in files) if len(n) > 4]
    for f in files:
        text = read_text(f).lower()
        for g, name, pattern in names if text else ():
            # the plain "in" test is far cheaper than the pattern and rules out nearly everything
            if g != f and name in text and pattern.search(text):
                found.add((f, g))
    return found


def _core(stem):
    """'test_report-final (2)' and 'report' should compare equal."""
    s = stem.lower()
    s = re.sub(r"^test[_\- ]|[_\-. ](test|spec|final|draft|copy|old|new|v\d+)$| \(\d+\)$| - copy$", "", s)
    s = re.sub(r"[_\-. ](test|spec|final|draft|copy|old|new|v\d+)$", "", s)
    return re.sub(r"[_\-. ]", "", s)


def find_guesses(files, known, per_file=2):
    """{(a, b): reason} from similar names, folders and edit times. Guesses until the user accepts."""
    taken = {frozenset(p) for p in known}
    found, count = {}, {}

    def offer(a, b, reason):
        if a == b or frozenset((a, b)) in taken or count.get(a, 0) >= per_file or count.get(b, 0) >= per_file:
            return
        taken.add(frozenset((a, b)))
        found[(a, b)] = reason
        count[a], count[b] = count.get(a, 0) + 1, count.get(b, 0) + 1

    cores = [(f, _core(f.stem)) for f in files]
    cores = [(f, c) for f, c in cores if len(c) > 2 and c not in {"index", "init", "main", "readme", "__init__"}]
    cores = [(f, c, str(f.parent)) for f, c in cores]  # f.parent is slow to repeat a million times
    for same_folder in (True, False):  # nearest first
        for i, (a, x, pa) in enumerate(cores):
            for b, y, pb in cores[i + 1:]:
                if x == y and (pa == pb) == same_folder:
                    offer(a, b, "same name")
    for i, (a, x, pa) in enumerate(cores):
        for b, y, pb in cores[i + 1:]:
            if pa == pb and min(len(x), len(y)) > 4 and x.rstrip("0123456789") != y.rstrip("0123456789") \
                    and (m := difflib.SequenceMatcher(None, x, y)).real_quick_ratio() >= 0.8 \
                    and m.quick_ratio() >= 0.8 and m.ratio() >= 0.8:
                offer(a, b, "similar name")
    folders = {}
    for f in files:
        try:
            folders.setdefault(f.parent, []).append((f.stat().st_mtime, f))
        except OSError:
            continue
    for group in folders.values():
        group.sort()
        runs = [[group[0]]]
        for item in group[1:]:
            if item[0] - runs[-1][-1][0] <= 120:
                runs[-1].append(item)
            else:
                runs.append([item])
        for run in runs:  # exactly two: a whole folder copied at once tells us nothing
            if len(run) == 2 and run[0][1].suffix != run[1][1].suffix:
                offer(run[0][1], run[1][1], "edited together")
    return found


# ---------------------------------------------------------------- local AI

OLLAMA = "http://127.0.0.1:11434"  # this computer only; file contents never leave it


def ai_suggest(files, known, url=OLLAMA, model="nomic-embed-text", threshold=0.75, limit=20):
    """{(a, b): 'AI 82%'} for files with similar contents. Raises OSError if no local model answers."""
    texts = {f: (read_text(f) or (_plain(f) if f.suffix.lower() in CODE else ""))[:4000] for f in files}
    texts = {f: t for f, t in texts.items() if len(t.strip()) > 40}
    if len(texts) < 2:
        return {}
    body = json.dumps({"model": model, "input": [f"{f.name}\n{t}" for f, t in texts.items()], "truncate": True})
    request = urllib.request.Request(url + "/api/embed", body.encode(), {"Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never send files to a proxy
    try:
        with opener.open(request, timeout=300) as reply:
            vectors = json.load(reply)["embeddings"]
    except urllib.error.HTTPError as e:
        raise OSError(f"The local model refused the request ({e.code}). Run: ollama pull {model}") from e
    except (KeyError, ValueError) as e:
        raise OSError("The local model sent an unexpected answer.") from e
    unit = []
    for v in vectors:
        size = math.sqrt(sum(x * x for x in v)) or 1
        unit.append([x / size for x in v])
    taken = {frozenset(p) for p in known}
    names = list(texts)
    scored = [(sum(p * q for p, q in zip(unit[i], unit[j])), names[i], names[j])
              for i in range(len(unit)) for j in range(i + 1, len(unit))]
    scored.sort(key=lambda s: -s[0])
    good = [(s, a, b) for s, a, b in scored if s >= threshold and frozenset((a, b)) not in taken]
    return {(a, b): f"AI {score:.0%}" for score, a, b in good[:limit]}


# ---------------------------------------------------------------- line edits kept in the project

def _relative(root, path):
    """path as saved in the shared file, or None when it is outside the project."""
    rest = _inside(path, root)
    return rest.lstrip("/\\").replace(os.sep, "/") or None if rest is not None else None


def _safe(name):
    """The shared file may come from anyone's repository: only paths that stay inside the project."""
    return isinstance(name, str) and bool(name) and not name.startswith(("/", "\\")) \
        and ":" not in name and ".." not in name.replace("\\", "/").split("/")


def _read_shared(file):
    """{kind: rows}; empty lists when there is no file, None when it cannot be understood."""
    try:
        data = json.loads(file.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError, RecursionError):
        return None  # for example merge conflict markers: leave it for the person to fix
    if not isinstance(data, dict):
        return None
    found = {}
    for kind in EDITS:
        rows = data.get(kind, [])
        width = 3 if kind == "labels" else 2
        found[kind] = [row for row in rows if isinstance(row, list) and len(row) == width
                       and all(isinstance(x, str) for x in row) and _safe(row[0]) and _safe(row[1])] \
            if isinstance(rows, list) else []
    return found


def sync_shared(root, data):
    """Merge a project's line edits with its .athenaeum.json. False when that file is unreadable.

    data["shared"] is what both sides last agreed on, which tells a local change from one
    that arrived in the file (a git pull, another branch)."""
    root, file = str(root), Path(root, SHARED)
    if not os.path.isdir(root) or file.is_symlink():
        return True
    disk = _read_shared(file)
    if disk is None:
        return False
    agreed, merged = data.get("shared", {}), {}
    for kind in EDITS:
        local, outside = [], []
        for row in data.get(kind, []):
            a, b = _relative(root, row[0]), _relative(root, row[1])
            if a and b:
                local.append([a, b, *row[2:]])
            else:
                outside.append(row)  # names a file elsewhere on this computer: stays here
        base = agreed.get(kind, [])
        rows = disk[kind] + [r for r in local if r not in base]
        rows = [r for r in rows if not (r in base and r not in local)]
        # one entry per pair; for labels the newest text wins
        merged[kind] = sorted({(r[0], r[1]): r for r in rows}.values())
        data[kind] = [[str(Path(root, r[0])), str(Path(root, r[1])), *r[2:]] for r in merged[kind]] + outside
    data["shared"] = merged
    changed = any(merged[kind] != disk[kind] for kind in EDITS)
    if changed and (file.exists() or any(merged.values())):
        temp = file.with_name(file.name + ".tmp")
        text = json.dumps({"version": 1, **merged}, indent=2, ensure_ascii=False)
        temp.write_text(text + "\n", encoding="utf-8", newline="\n")
        os.replace(temp, file)
    return True


# ---------------------------------------------------------------- database

def _inside(path, folder):
    """path with folder's prefix, or None when it is not that folder or inside it."""
    a, b = os.path.normcase(path), os.path.normcase(folder)
    if a == b:
        return ""
    return path[len(folder):] if a.startswith(b.rstrip("/\\") + os.sep) else None


def remap(saved, old, new):
    """Carry notes, statuses, positions, lines and memberships from old to new, in every project."""
    old, new = str(old), str(new)

    def move(p):
        rest = _inside(p, old)
        return p if rest is None else new + rest

    for key in list(saved):
        d = saved[key]
        for name in ("status", "notes", "pos"):
            if name in d:
                moved = {}
                for k, v in d[name].items():
                    target = move(k)
                    if name == "notes" and target in moved and v.strip():  # a replaced file's note is kept too
                        v = f"{moved[target]}\n{v}" if target != k else f"{v}\n{moved[target]}"
                    moved[target] = v
                d[name] = moved
        for name in ("links", "removed", "rejected"):
            if name in d:
                d[name] = [[move(x) for x in pair] for pair in d[name]]
        if "labels" in d:
            d["labels"] = [[move(a), move(b), text] for a, b, text in d["labels"]]
        if "extra" in d:
            d["extra"] = [move(x) for x in d["extra"]]
        if not d.get("virtual") and move(key) != key and move(key) not in saved:
            saved[move(key)] = saved.pop(key)


class Store:
    """Projects and settings in SQLite. Takes over ~/.filemap.json from the earlier version once."""

    def __init__(self, path, old_json=None):
        self.db = sqlite3.connect(str(path), timeout=10)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("CREATE TABLE IF NOT EXISTS projects (key TEXT PRIMARY KEY, data TEXT NOT NULL)")
        self.db.execute("CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value TEXT NOT NULL)")
        self.projects = {k: json.loads(v) for k, v in self.db.execute("SELECT key, data FROM projects ORDER BY rowid")}
        self.settings = {k: json.loads(v) for k, v in self.db.execute("SELECT name, value FROM settings")}
        if old_json and not self.projects and not self.settings:
            try:
                old = json.loads(Path(old_json).read_text(encoding="utf-8"))
                self.settings = old.pop("_settings", {})
                self.projects = old
                self.save()
            except (OSError, ValueError):
                pass

    def save(self):
        with self.db:  # one transaction: a crash keeps the previous state
            self.db.execute("DELETE FROM projects")
            self.db.executemany("INSERT INTO projects VALUES (?, ?)",
                                [(k, json.dumps(v)) for k, v in self.projects.items()])
            self.db.executemany("INSERT OR REPLACE INTO settings VALUES (?, ?)",
                                [(k, json.dumps(v)) for k, v in self.settings.items()])


# ---------------------------------------------------------------- file name index

KINDS = {"Documents": ".pdf .doc .docx .txt .md .rtf .odt .xls .xlsx .csv .ppt .pptx".split(),
         "Images": sorted(IMAGES), "Audio": ".mp3 .wav .flac .m4a .ogg .aac".split(),
         "Video": ".mp4 .mkv .avi .mov .webm .wmv".split(), "Code": sorted(CODE - CONFIG - {".md"}),
         "Archives": ".zip .rar .7z .tar .gz".split(), "Programs": ".exe .msi .bat .cmd .apk".split()}


class Index:
    """Our own file name index. Each thread makes its own Index on the same database file."""

    def __init__(self, path):
        self.db = sqlite3.connect(str(path), timeout=30)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("CREATE TABLE IF NOT EXISTS files (path TEXT PRIMARY KEY, name TEXT, ext TEXT, "
                        "size INTEGER, mtime REAL, folder INTEGER, seen INTEGER)")
        self.db.execute("CREATE INDEX IF NOT EXISTS by_time ON files (mtime)")

    def build(self, roots, stop=lambda: False):
        run, rows, total = time.time_ns(), [], 0

        def flush():
            with self.db:
                self.db.executemany("INSERT OR REPLACE INTO files VALUES (?,?,?,?,?,?,?)", rows)
            rows.clear()

        under = [_like(str(r).rstrip("/\\") + os.sep) + "%" for r in roots]
        old = {}  # what is already saved, so only new and changed entries are written
        for pattern in under:
            for path, size, mtime in self.db.execute(
                    "SELECT path, size, mtime FROM files WHERE path LIKE ? ESCAPE '!'", (pattern,)):
                old[path] = (size, mtime)
        stack = [str(r) for r in roots]
        while stack:
            if stop():
                return total
            try:
                with os.scandir(stack.pop()) as entries:
                    for e in entries:
                        try:
                            folder = e.is_dir(follow_symlinks=False)
                            info = e.stat(follow_symlinks=False)
                            e.path.encode("utf-8")
                        except (OSError, UnicodeError):
                            continue
                        if folder:
                            if e.name.lower() in INDEX_SKIP:
                                continue
                            stack.append(e.path)
                        size = 0 if folder else info.st_size
                        if old.pop(e.path, None) != (size, info.st_mtime):
                            rows.append((e.path, e.name.casefold(), os.path.splitext(e.name)[1].lower(),
                                         size, info.st_mtime, int(folder), run))
                        total += 1
            except OSError:
                continue
            if len(rows) >= 2000:
                flush()
        flush()
        with self.db:  # whatever was saved but not found again has been moved or deleted
            self.db.executemany("DELETE FROM files WHERE path = ?", [(p,) for p in old])
        return total

    def search(self, text="", kind="", min_size=0, days=0, limit=500):
        where, args = [], []
        for word in text.casefold().split():
            where.append("name LIKE ? ESCAPE '!'")
            args.append(f"%{_like(word)}%")
        if kind == "Folders":
            where.append("folder = 1")
        elif kind in KINDS:
            where.append(f"ext IN ({','.join('?' * len(KINDS[kind]))}) AND folder = 0")
            args += KINDS[kind]
        if min_size:
            where.append("size >= ? AND folder = 0")
            args.append(min_size)
        if days:
            where.append("mtime >= ?")
            args.append(time.time() - days * 86400)
        sql = "SELECT path, size, mtime, folder FROM files"
        if where:
            sql += " WHERE " + " AND ".join(where)
        return self.db.execute(sql + " ORDER BY mtime DESC LIMIT ?", args + [limit]).fetchall()

    def forget(self, path):
        with self.db:
            self.db.execute("DELETE FROM files WHERE path = ? OR path LIKE ? ESCAPE '!'",
                            (str(path), _like(str(path) + os.sep) + "%"))

    def add(self, path):
        """Put one new item, and what is inside it, into the index."""
        path, rows = str(path), []
        found = [path]
        for d, dirs, names in os.walk(path):
            dirs[:] = [n for n in dirs if n.lower() not in INDEX_SKIP]
            found += [os.path.join(d, n) for n in dirs + names]
        for p in found:
            try:
                info = os.lstat(p)
                p.encode("utf-8")
            except (OSError, UnicodeError):
                continue
            folder, name = stat.S_ISDIR(info.st_mode), os.path.basename(p)
            rows.append((p, name.casefold(), os.path.splitext(name)[1].lower(),
                         0 if folder else info.st_size, info.st_mtime, int(folder), time.time_ns()))
        with self.db:
            self.db.executemany("INSERT OR REPLACE INTO files VALUES (?,?,?,?,?,?,?)", rows)

    def moved(self, old, new):
        old, new = str(old), str(new)
        with self.db:
            rows = self.db.execute("SELECT * FROM files WHERE path = ? OR path LIKE ? ESCAPE '!'",
                                   (old, _like(old + os.sep) + "%")).fetchall()
            for path, name, ext, size, mtime, folder, seen in rows:
                self.db.execute("DELETE FROM files WHERE path = ?", (path,))
                target = new + path[len(old):]
                if path == old:
                    name, ext = os.path.basename(new).casefold(), os.path.splitext(new)[1].lower()
                self.db.execute("INSERT OR REPLACE INTO files VALUES (?,?,?,?,?,?,?)",
                                (target, name, ext, size, mtime, folder, seen))
        return len(rows)


def _like(s):
    return s.replace("!", "!!").replace("%", "!%").replace("_", "!_")


def folder_size(path, stop=lambda: False):
    total, stack = 0, [str(path)]
    while stack and not stop():
        try:
            with os.scandir(stack.pop()) as entries:
                for e in entries:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        else:
                            total += e.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def human(size):
    for unit in ("bytes", "KB", "MB", "GB"):
        if size < 1024:
            return f"{size:.0f} {unit}" if unit == "bytes" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


# ---------------------------------------------------------------- renaming and moving

def _natural(p):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", str(p))]


def plan_rename(files, find="", replace="", number=False, start=1, digits=2, before=False):
    """[(old, new)] that are safe to apply. With numbering, {n} in 'replace' places the number."""
    if not find and not number:
        return []
    wanted, n = [], start
    for f in sorted({Path(f) for f in files if Path(f).exists()}, key=_natural):
        if find and find not in f.name:
            continue
        num = str(n).zfill(digits)
        name = f.name.replace(find, replace.replace("{n}", num) if number else replace) if find else f.name
        if number and not (find and "{n}" in replace):
            stem, suffix = os.path.splitext(name) if f.is_file() else (name, "")
            name = f"{num}_{stem}{suffix}" if before else f"{stem}_{num}{suffix}"
        n += 1
        if name != f.name and name.strip(". ") and not BAD_NAME.search(name):
            wanted.append((f, f.with_name(name)))
    sources = [a for a, _ in wanted]  # never a folder together with something inside it
    wanted = [(a, b) for a, b in wanted if not any(p in sources for p in a.parents)]
    while True:  # a file that cannot move still occupies its name, so repeat until stable
        sources = {_norm(a) for a, _ in wanted}
        targets = [_norm(b) for _, b in wanted]
        safe = [(a, b) for a, b in wanted
                if targets.count(_norm(b)) == 1 and (not b.exists() or _norm(b) in sources)]
        if len(safe) == len(wanted):
            return safe
        wanted = safe


def apply_rename(pairs):
    """Rename through temporary names so 1->2, 2->3 works. Returns (done, errors)."""
    staged, done, errors = [], [], []
    for a, b in pairs:
        if protected(a):
            errors.append((a, OSError("Your home folder, the folders above it and whole drives are protected.")))
            continue
        temp = a.with_name(f".renaming-{uuid.uuid4().hex[:8]}-{len(staged)}")
        try:
            a.rename(temp)
            staged.append((a, b, temp))
        except OSError as e:
            errors.append((a, e))
    for a, b, temp in staged:
        try:
            if b.exists():
                raise FileExistsError(f"{b.name} already exists")
            temp.rename(b)
            done.append((a, b))
        except OSError as e:
            try:
                if a.exists():  # another file of this batch already took the old name
                    raise OSError
                temp.rename(a)
            except OSError:
                e = OSError(f"{e}. The file is now at {temp.name} in the same folder.")
            errors.append((a, e))
    return done, errors


class Cancelled(Exception):
    """The person stopped a transfer."""


def protected(path):
    """Home, every folder above it, and drive roots."""
    path, home = Path(path), Path.home()
    return path.parent == path or path == home or path in home.parents


def free_name(folder, source, name=None):
    """'a.txt', then 'a - Copy.txt', 'a - Copy (2).txt': never overwrite."""
    name = name or source.name
    stem, ext = (name, "") if source.is_dir() else os.path.splitext(name)
    target, n = folder / name, 1
    while os.path.lexists(target):
        target = folder / f"{stem} - Copy{f' ({n})' if n > 1 else ''}{ext}"
        n += 1
    return target


def remove(path):
    """Delete for good. Only for our own temporary copies and for sources already copied elsewhere."""
    def writable(function, failed, _):  # Windows will not delete read-only files
        if os.path.islink(failed):
            raise
        os.chmod(failed, stat.S_IWRITE | stat.S_IREAD)
        function(failed)

    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path, onerror=writable)
    elif os.path.lexists(path):
        try:
            os.remove(path)
        except PermissionError:
            writable(os.remove, path, None)


def _temp(folder):
    return folder / f".athenaeum-part-{uuid.uuid4().hex[:8]}"


def _duplicate(source, target, keep_link, step):
    """Copy a file or folder, calling step(bytes) as it goes."""
    def one(a, b):
        if os.path.islink(a):
            os.symlink(os.readlink(a), b)
            return
        if not stat.S_ISREG(os.stat(a).st_mode):
            raise OSError(f"{os.path.basename(a)} is not an ordinary file.")
        with open(a, "rb") as src, open(b, "xb") as dst:
            while chunk := src.read(1 << 20):
                step(len(chunk))
                dst.write(chunk)
        shutil.copystat(a, b)

    if os.path.isdir(source) and not (keep_link and os.path.islink(source)):
        shutil.copytree(source, target, symlinks=True, copy_function=one)
    else:
        one(source, target)


def place(source, target, move, replace=None, progress=None, cancel=None):
    """Move or copy source to exactly target.

    The item is first built under a temporary name, so a failure leaves no half file and
    leaves whatever is at target alone. replace(target) must put the old item somewhere
    recoverable and return where ('' if unknown); without it an existing target is refused.
    Returns (where the old item went or None, warning or None)."""
    source, target = Path(source), Path(target)
    folder = target.parent
    if not folder.is_dir():
        raise OSError("That destination folder does not exist.")
    if not os.path.lexists(source):
        raise OSError("That file is no longer there.")
    if move and protected(source):
        raise OSError("Your home folder, the folders above it and whole drives are protected.")
    real, into = source.resolve(), folder.resolve()
    if source.is_dir() and not source.is_symlink() and (into == real or real in into.parents):
        raise OSError(f"A folder cannot be {'moved' if move else 'copied'} into itself.")
    if os.path.lexists(target):
        if replace is None:
            raise OSError(f"{target.name} already exists there.")
        if protected(target) or target.resolve() == real or target.resolve() in real.parents:
            raise OSError("That would replace a protected folder, or the folder the item is in.")

    stage, aside, binned, renamed = _temp(folder), None, None, False

    def step(amount):
        if cancel is not None and cancel.is_set():
            raise Cancelled
        if progress is not None:
            progress["done"] += amount

    try:
        step(0)
        if move:
            try:
                os.rename(source, stage)  # same drive: instant, and all or nothing
                renamed = True
            except OSError as e:
                if e.errno != errno.EXDEV:  # in use or no permission: change nothing
                    raise
        if not renamed:
            size = folder_size(source) if source.is_dir() else os.lstat(source).st_size
            if progress is not None:
                progress.update(done=0, total=size, name=source.name)
            if size > shutil.disk_usage(folder).free:
                raise OSError(f"Not enough free space: {human(size)} is needed.")
            _duplicate(source, stage, move, step)
            if move:  # prove the original can be taken away before anything else changes
                aside = _temp(source.parent)
                try:
                    os.rename(source, aside)
                except OSError as e:
                    aside = None
                    raise OSError(f"The original is in use or protected, so nothing was moved. {e}") from e
        if os.path.lexists(target):
            if replace is None:
                raise OSError(f"{target.name} already exists there.")
            binned = replace(target)
        os.rename(stage, target)
    except BaseException as e:
        lost = []
        try:
            if binned and not os.path.lexists(target):
                shutil.move(binned, str(target))
        except OSError:
            lost.append(f"The replaced item is in the Recycle Bin.")
        try:
            if renamed:
                os.rename(stage, source)
            else:
                remove(stage)
            if aside:
                os.rename(aside, source)
        except OSError:
            lost.append(f"Check {stage if renamed else aside or stage}.")
        if lost:
            raise OSError(f"{e} {' '.join(lost)}") from e
        raise
    if aside:
        try:
            remove(aside)
        except OSError as e:
            return binned, f"Moved, but part of the original could not be deleted and is in {aside}: {e}"
    return binned, None


def move(source, folder):
    """Move into folder without overwriting. Returns the new path or raises OSError."""
    target = Path(folder) / Path(source).name
    _, warning = place(source, target, True)
    if warning:
        raise OSError(warning)
    return target


# ---------------------------------------------------------------- who is locking a file (Windows)

WCHAR = ctypes.c_uint16  # Windows wide characters are 2 bytes everywhere


class _Process(ctypes.Structure):
    _fields_ = [("pid", ctypes.c_uint32), ("start_low", ctypes.c_uint32), ("start_high", ctypes.c_uint32),
                ("app", WCHAR * 256), ("service", WCHAR * 64), ("type", ctypes.c_uint32),
                ("status", ctypes.c_uint32), ("session", ctypes.c_uint32), ("restartable", ctypes.c_int32)]


def lockers(path):
    """[(app name, pid)] holding a file open, via the Windows Restart Manager. None if unavailable."""
    if sys.platform != "win32":
        return None
    rm = ctypes.WinDLL("rstrtmgr")
    session, key = ctypes.c_uint32(), ctypes.create_unicode_buffer(33)
    if rm.RmStartSession(ctypes.byref(session), 0, key):
        return None
    try:
        names = (ctypes.c_wchar_p * 1)(str(path))
        if rm.RmRegisterResources(session, 1, names, 0, None, 0, None):
            return None
        needed, count, reason = ctypes.c_uint32(), ctypes.c_uint32(0), ctypes.c_uint32()
        code = rm.RmGetList(session, ctypes.byref(needed), ctypes.byref(count), None, ctypes.byref(reason))
        for _ in range(3):
            if code != 234:  # ERROR_MORE_DATA
                break
            count = ctypes.c_uint32(needed.value)
            found = (_Process * count.value)()
            code = rm.RmGetList(session, ctypes.byref(needed), ctypes.byref(count), found, ctypes.byref(reason))
            if code == 0:
                return [(bytes(p.app).decode("utf-16-le").split("\0")[0], p.pid) for p in found[:count.value]]
        return [] if code == 0 else None
    finally:
        rm.RmEndSession(session)
