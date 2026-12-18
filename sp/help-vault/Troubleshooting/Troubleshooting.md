# Troubleshooting

This page covers common problems and the fastest way to fix them.

## Before You Start
Try these first:
1. Save your current page.
2. Use `Vault -> Reload Vault`.
3. If needed, close and reopen StillPoint.

## macOS Crashes During Accessibility Inspection

- **Symptom**: The app exits with `Segmentation fault` while a screen reader, window utility, or automation tool inspects a list or table. The macOS native crash report includes `libqcocoa.dylib` and `NSAccessibility` calls.
- **Cause**: Qt's Cocoa accessibility bridge in 6.11.2 can delete interfaces still used by a table. See the [upstream QTBUG-149612 fix](https://github.com/qt/qtbase/commit/8148c48d).
- **Fix**: Use a macOS build containing Qt 6.12.1. For source installations, close StillPoint, reinstall `sp/requirements.txt` in the development environment, and relaunch. Python, PySide6, and Qt versions are available in the runtime report (`--runtime-info /path/to/report.json`).
- If upgrading a source environment leaves `PySide6` without `__version__` or cannot import `QtPdfWidgets` / `QtWebEngineWidgets`, restore the split packages with `python -m pip install --force-reinstall --no-deps PySide6_Essentials==6.12.1 PySide6_Pdf==6.12.1.140 PySide6_WebEngine==6.12.1.140` in that environment.
- Python worker threads waiting in `queue.get`, `threading.wait`, or the API server's event loop are normal in this crash dump. The native GUI-thread frames identify this particular failure.

## Pages Missing or Navigation Looks Wrong
- **Symptom**: A page exists on disk but does not show correctly in the tree.
- **Fix**: Use `Tools -> Rebuild Vault Index`.
- **What it does**: Rebuilds the vault index from files.

## Vault Search Missing Results
- **Symptom**: `Search Across Vault...` does not find expected text.
- **Fix**: Use `Tools -> Rebuild Vault Search Index`.
- **What it does**: Rebuilds the full-text search tables.
- **Note**: Large vaults can take time to finish.

## Vault Opened as Read-Only
- **Symptom**: You cannot save, rename, move, or create pages.
- **Most common cause**: Another StillPoint window already holds the vault lock.
- **Fixes**:
1. Close other StillPoint windows using that same vault.
2. Reopen the vault.
3. Check `Edit -> Preferences -> General -> Force read-only mode for this vault` and disable it if you want write access.

## Links Not Navigating As Expected
- **Symptom**: Clicking a link does not open the expected page.
- **Checks**:
1. Confirm the target page actually exists.
2. Confirm path spelling/case in the link.
3. If pages were moved recently, use `Tools -> Rebuild Vault Index`.

## Tasks Panel Looks Empty
- **Symptom**: Task list has fewer items than expected.
- **Checks**:
1. Use markdown task syntax like `- [ ] Task text` or `- [x] Done task`.
2. Make sure Tasks feature is enabled in Preferences.
3. Clear task search filters in the Tasks panel.

## Calendar Looks Empty or Incomplete
- **Symptom**: Calendar or day view is missing expected activity.
- **Checks**:
1. Verify Calendar feature is enabled in Preferences.
2. Ensure journal pages are under the expected `Journal/YYYY/MM/DD/` structure.
3. Reload the vault, then reopen the Calendar tab/window.

## AI Chat Not Working
- **Symptom**: AI tab/actions fail or show no response.
- **Checks**:
1. Enable AI in `Edit -> Preferences -> AI Chats and Agents`.
2. Open **Manage Servers** and verify `Base URL`, auth settings, and model.
3. Use **Verify** (server dialog) and **Refresh Models**.
4. Confirm a default server/model is selected.

## AI Agents Not Running Tools
- **Symptom**: Chat responds but does not perform tool actions (read/write/search).
- **Checks**:
1. Enable **AI Agents in chat** in Preferences.
2. Approve agent tools for the vault when prompted.
3. Ensure a vault is open (agent tools require an active vault context).

## Mermaid / PlantUML Diagrams Not Rendering
- **Mermaid checks**:
1. In Preferences -> Mermaid, ensure **Enable Mermaid rendering** is checked.
2. Open the Mermaid editor and click **Render**.
3. If the preview is blank, try switching Mermaid **Theme** and render again.
- **PlantUML checks**:
1. In Preferences -> PlantUML, set `plantuml.jar` path.
2. Optionally set a Java path.
3. Click **Test PlantUML Setup**.

## Image OCR Says Tesseract Is Missing
- StillPoint includes the Python OCR integration, but the Tesseract program must be installed separately.
- **macOS (Homebrew):** `brew install tesseract`
- **Windows (WinGet):** `winget install UB-Mannheim.TesseractOCR`
- **Ubuntu/Debian:** `sudo apt install tesseract-ocr`
- **Fedora:** `sudo dnf install tesseract`
- **Arch Linux:** `sudo pacman -S tesseract`
- Restart StillPoint after installation. macOS Homebrew locations and the standard Windows installation folder are detected automatically.
- For a custom installation, set `TESSERACT_CMD` to the full path of the executable before starting StillPoint.

## App Startup Feels Slow
- **Possible cause**: Font scanning overhead on some systems.
- **Fix**: Enable `Use Minimal Font Scan (For Fast Window Startup)` in Preferences and restart.

## Homebase Authentication or Sync Problems
- **Symptom**: Homebase sync is not working or the vault keeps asking you to authenticate.
- **Checks**:
1. Verify the Homebase server URL and credentials.
2. Use `Vault -> Homebase -> Login - Authenticate to Homebase`.
3. Confirm the vault is configured for Homebase sync.
4. If sync reports that Homebase is not configured, check whether the encryption passphrase is missing for this session.
5. If you want the passphrase to survive restarts, use `Reset Encryption Passphrase` and enable `Store passphrase on this device` only on a trusted device.
6. Check network access and server availability.
7. If needed, use `Vault -> Homebase -> Sync Now`.

## Cloud Folder Is Not Updating or Shows Conflicts
- **Symptom**: Changes do not arrive on another computer, files appear as online-only placeholders, or StillPoint asks you to choose between Current, Cloud, and Merge.
- **Checks**:
1. Confirm the vault uses **Cloud Folder** under `Preferences -> Vault -> Versioning & Sync`.
2. Mark the entire vault folder as **Always keep on this device** or **Available offline** on every computer.
3. Close StillPoint on the first computer and let OneDrive or Google Drive finish before opening the vault on the next one.
4. Do not keep the same vault open on two computers at once.
5. For a text conflict, review **Current**, **Cloud**, and **Merge** before saving. Binary files cannot be merged; keep the copy you trust.
6. Check the cloud provider's own status, storage quota, and error messages.

## Git Is Not Publishing or Has Conflicts
- **Symptom**: Publish is rejected, the Git badge is red, or files show a conflict status.
- **Checks**:
1. Open the Git rail and refresh its status.
2. Use **Get updates** when the remote has work you do not have locally. StillPoint never pulls or merges in the background.
3. Open each conflicted file, compare the versions, and resolve the conflict before saving and publishing again.
4. Test the remote under `Preferences -> Vault -> Versioning & Sync`.
5. Confirm your existing Git/SSH credential setup can access the remote; StillPoint does not store Git passwords or access tokens.
6. Remember that a successful local automatic backup can remain unpublished when the remote changed first.

## Files Created in Terminal or by an Agent Do Not Appear
- **Symptom**: Files exist in the vault folder but the tree has not updated yet.
- **Checks**:
1. Wait for the local filesystem quiet period to complete.
2. Confirm the files were created inside the actual vault root.
3. Use `Tools -> Rebuild Vault Index` if the structure was created outside StillPoint.
4. If the vault is shared, let Cloud Folder finish, publish the Git change, or use `Vault -> Homebase -> Sync Now` as appropriate.
5. Make sure the generated files follow StillPoint page structure rules and are not writing into `.stillpoint/`.

## If You Still Need to Reset
Use this carefully after backing up your vault:
1. Close StillPoint.
2. Reopen and choose the vault again from the vault picker.
3. Rebuild index/search from `Tools` menu.

If settings are clearly corrupted, reset only app settings files in `~/.stillpoint` (not your vault content).

## Run from Command line
Launch Stillpoint from a console.

`$ stillpoint`

There will be detailed logging on `stdout` in the terminal.  Often times you can see what the issue is that way.

## Reporting a Problem
Include:
- OS and StillPoint version
- versioning/sync mode: Local only, Cloud Folder, Git, or Homebase
- exact steps to reproduce
- error message text (or screenshot)
- whether `Tools -> Rebuild Vault Index` or `Rebuild Vault Search Index` changed behavior

[https://github.com/grnwood/stillpoint/issues|]

## Recording and Global Shortcuts

Check **Help → Keyboard Shortcuts** for the configured key. Global keys require StillPoint to keep running. When a desktop reserves a key or denies shortcut registration, change the binding in [:Preferences] or use **Capture screen region…**, **Record desktop**, or **Clipboard Manager…** from the tray. During a recording, the tray submenu reports the granted pause and stop bindings or any registration problem. See [:Recording] for platform requirements.

On Wayland, check PipeWire and the screen-sharing portal for recording problems, or the Screenshot portal for region capture. For microphone access on macOS, grant permission to the StillPoint app bundle. If an encoder or attachment save fails, read the recorder message and keep the displayed draft path before closing.
