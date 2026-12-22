"""Local AI through Ollama: explain a file, draft a commit message. Nothing leaves this computer."""
import json, urllib.error, urllib.request

from backend import OLLAMA, read_text, _plain
from panels import in_background

MODEL = "llama3.2"


def ask(prompt):
    body = json.dumps({"model": MODEL, "prompt": prompt, "stream": False}).encode()
    request = urllib.request.Request(OLLAMA + "/api/generate", body, {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=180) as reply:
            return json.load(reply)["response"].strip()
    except OSError as e:
        raise OSError(f"No answer from the local model. Install Ollama, then run: ollama pull {MODEL}") from e


def explain(win, path):
    from PySide6.QtWidgets import QMessageBox
    text = read_text(path) or _plain(path)
    if not text.strip():
        return win.statusBar().showMessage("There is no readable text in this file.")
    win.statusBar().showMessage("Asking the local model...")

    def done(result):
        win.statusBar().clearMessage()
        QMessageBox.information(win, path.name, str(result))

    in_background(win, lambda: ask(f"In under 100 words, explain what the file {path.name} does:\n\n{text[:6000]}"), done)
