# Athenaeum

**See how your project's files connect.** A file manager for developers on Windows, with a visual project map.

![Athenaeum project map](demo.gif)

## Download (Windows)

**[Download Athenaeum.exe](https://github.com/Arbicpotato/athenaeum/releases/latest/download/Athenaeum.exe)**

No Python needed. Download the file and double-click it.

The app is not code-signed, so Windows may show "Windows protected your PC". If you trust the download, click **More info**, then **Run anyway**.

## Features

- See your projects as a visual map
- See which files changed, and which files use them (**Ctrl+Shift+G**)
- Commit and push with Git, with a warning for possible passwords and keys
- A red **!** on map files that may contain a secret
- Group hand-picked files into collections
- Search, rename and move files
- Keep notes with your projects
- **Calendar** button: a desktop widget with your commits per day, sarcastic remarks, and a koi that leaps when you push. Right-click it to quit
- Optional local AI through Ollama: suggest links, explain a file, draft commit messages

## Optional: local AI

Install [Ollama](https://ollama.com), then run:

```
ollama pull nomic-embed-text   # suggest links
ollama pull llama3.2           # explain a file, commit messages
```

## Run from source

You need Python and Git.

```
git clone https://github.com/Arbicpotato/athenaeum.git
cd athenaeum
pip install PySide6
python filemap.py
```

To run the self-check:

```
python filemap.py --selftest
```

## Build the .exe

```
pip install pyinstaller PySide6
python -m PyInstaller --onefile --windowed --name Athenaeum --icon app.ico filemap.py
```

The result is `dist/Athenaeum.exe`.

## Your data

Athenaeum stores its data in your user folder:

| File | Contents |
| --- | --- |
| `.filemap.db` | Projects, notes and settings |
| `.filemap-index.db` | Search index (safe to delete) |
| `.athenaeum-activity.db` | What you did and when, for the calendar |
