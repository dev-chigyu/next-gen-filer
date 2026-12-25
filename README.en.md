# NextGenFiler

![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)
![Python](https://img.shields.io/badge/Python-3.12%2B-blue.svg)
![Platform](https://img.shields.io/badge/Platform-Windows-lightgrey.svg)

A fast, feature-rich desktop file manager for Windows, built as an alternative to Windows Explorer.
Written in Python with PySide6, it handles local files as well as SFTP and shared folders (SMB), and includes built-in file encryption tools.


![NextGenFiler main window](docs/screenshot.png)

[日本語 README](README.md)

---

## Features
* **Dual-pane + tree view**: Work with two folders side by side, or switch to a single pane (Ctrl+Shift+P). The tree follows the active pane and navigates on click
* **In-folder search**: A search box next to the path bar recursively searches the current folder and shows results with their locations
* **Smooth file operations**: Copy, move, rename, delete, create folders/text files, back/forward history, and drag & drop (between panes and with Explorer)
* **Name-conflict handling**: When a destination already exists, choose to replace, skip, keep both (auto-rename), or merge folders
* **Large-file friendly copying**: Chunked transfers with progress and cancellation; interrupted copies never leave half-written files behind
* **Tabs and favorites**: Tab switching (Ctrl+Tab), middle-click to close, and a favorites list for folders you open often
* **Session restore**: Window size, tabs, open folders, column widths, sort order, and hidden-file visibility are restored on next launch
* **ZIP compression / extraction**: Compress and extract from the context menu. Double-click a ZIP to browse it like a folder. Abnormally expanding archives (zip bombs) trigger a warning dialog before extraction
* **Hash calculation and verification**: Compute SHA-256 / MD5 / SHA-1 / SHA-512 and verify against an official value on the spot
* **Network connections**: SFTP (with host-key verification and private-key auth) and SMB (Windows shared folders)
* **Security tools**: File encryption/decryption and overwrite-based secure deletion (shredder)
  * Note: overwrite-based deletion cannot erase copies left by SSD wear leveling, hard links, NTFS alternate data streams (ADS), cloud sync, or snapshots. For sensitive data, combine it with full-disk encryption
* **Quick Look previews**: Images, text, PDF, and HTML content
* **Developer shortcuts**: Open a terminal or VS Code in the current folder from the context menu

---

## Getting started (for users)

No Python installation required.

1. **Download the ZIP**: Get `NextGenFiler.zip` from the Assets section of the [latest release](https://github.com/dev-chigyu/next-gen-filer/releases/latest) (do not use the green "Code" button ZIP)
2. **Extract** the ZIP anywhere you like
3. **Launch** by double-clicking `NextGenFiler.bat` (the first run performs a one-time automatic setup that takes a few minutes)
4. **Optional**: Create a shortcut to `NextGenFiler.bat` on your desktop

---

## Developer setup (cloning from GitHub)

The easy way: double-click `NextGenFiler.bat` in the cloned folder. It creates a virtual environment (.venv) with your system Python and launches the app (Python 3.12+ required).

Manual setup:

1. Clone the repository.
   ```bash
   git clone https://github.com/dev-chigyu/next-gen-filer.git
   cd next-gen-filer
   ```
2. Create a virtual environment and install dependencies.
   ```bash
   python -m venv .venv
   .venv\Scripts\activate
   pip install -r requirements.txt
   ```
3. Run the app.
   ```bash
   python main.py
   ```

---

## Built with

* **PySide6** (Qt for Python) - LGPLv3
* **Paramiko** - LGPLv2.1
* **smbprotocol** - MIT License
* **cryptography** - Apache-2.0 / BSD-3-Clause
* **pywin32** - PSF License

---

## License / Disclaimer

* This software is released under the **MIT License**. See the [LICENSE](LICENSE) file for details.
* The developer is not responsible for any data loss or trouble caused by using this software. Backing up important files before operating on them is recommended.
