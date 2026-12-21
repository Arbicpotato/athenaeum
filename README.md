# Athenaeum

A file manager with a project map.

## Download (Windows)

**[Download Athenaeum.exe](https://github.com/Arbicpotato/athenaeum/releases/latest/download/Athenaeum.exe)**

No Python needed. Download the file and double-click it.

The app is not code-signed, so Windows may show "Windows protected your PC". If you trust the download, click **More info**, then **Run anyway**.

## Features

- See your projects as a visual map
- Group hand-picked files into collections
- Search, rename and move files
- Keep notes with your projects
- Optional AI suggestions that run locally through Ollama

## Optional: AI suggestions

Install [Ollama](https://ollama.com), then run:

```
ollama pull nomic-embed-text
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
python -m PyInstaller --onefile --windowed --name Athenaeum filemap.py
```

The result is `dist/Athenaeum.exe`.

## Your data

Athenaeum stores its data in your user folder:

| File | Contents |
| --- | --- |
| `.filemap.db` | Projects, notes and settings |
| `.filemap-index.db` | Search index (safe to delete) |
