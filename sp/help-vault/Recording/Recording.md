# Voice Notes and Screen Recording

Keep a spoken thought or a screen walkthrough beside the page it explains. Open a page in a writable local vault before starting.

The microphone and video-record icons sit beside **Print** in the main toolbar and beside each other in **Attachments**. You can also open the command palette and choose **Record Voice Note** or **Record Screen**. Both commands reveal the Attachments panel.

The recorder shows the destination as a StillPoint page name, such as `Projects:Demo`. That destination stays fixed if you visit another page while recording.

## Record a Voice Note

1. Click the microphone or choose **Record Voice Note**.
2. Choose a microphone. Check its input level while speaking.
3. Press **Record**. Use **Pause/Resume** as needed, then **Stop**.
4. Press **Play** to review the audio.
5. Choose M4A for compact audio when AAC encoding is available, or WAV for uncompressed audio. Press **Attach** to save it to the original page, or **Save As…** to save it to a file.

When you open the recorder from a page, the microphone starts when you press **Record**. Discarding captured audio requires confirmation. If saving fails, the recorder keeps the draft so you can retry.

### Record audio from any app

While StillPoint is running, choose **Record audio** in its system tray menu or press the global hotkey. The default is `Ctrl+Alt+Shift+A` on Windows and Linux and `Control+Option+Shift+A` on macOS. Recording starts after any required microphone permission prompt. Stop and review the audio, then use **Save As…** to save it to a file. Change or clear the hotkey in **Preferences → Audio**.

Double-click an audio attachment to open the player. It includes play/pause, stop, a seek slider, and volume. The controls have tooltips and accessible names.

### Transcribe Audio

Open **Preferences → Audio**, select a transcription server and speech-to-text model, then open an audio attachment and press **Transcribe**. The recording is sent to that configured server. You can copy the resulting text or save it as a transcript. Transcription is optional and requires a configured service; it is not part of Qt's local audio recording.

## Record the Screen

1. Click the video-record icon or choose **Record Screen**.
2. Choose a display and press **Preview screen**. On Wayland, **Choose screen…** opens the desktop's screen-sharing picker.
3. Leave **Microphone** set to **Off** for silent video, or select a microphone for narration. System audio is not captured.
4. Press **Record**. Approve any desktop global-shortcut prompt. A large **3 → 2 → 1** countdown appears before capture is saved to the recording.
5. The window animates into a small bar at the bottom center of the selected display, or the last position where you dragged it. A ticking timer, red dot, and pulsing red border indicate recording. Pausing changes the indicator to steady amber.
6. Press **Stop**, or use **Stop and review** from the tray. Capture ends before the playback/review window opens.
7. Review the video, then press **Save attachment** to attach it to the original page. Stopping does not save the attachment automatically.

StillPoint prefers MP4 and tries another available encoder if an encoder fails before recording any media. The actual container depends on available codecs. Save failures retain the draft and display its location. Retry Save rather than discard if you want to keep it.

Double-click a video attachment to play it inside StillPoint.

### Tray Controls and a Clear Recording

During screen recording, the system tray/menu-bar icon is steady **red** while recording and **amber** while paused. Its recording menu shows elapsed time and offers **Pause/Resume**, **Stop and review**, and **Show recording bar**.

Turn off **Show recording bar** to hide the floating controls. This choice is remembered for future screen recordings. A temporary recording tray icon is provided if StillPoint's usual icon is disabled. On a desktop without a usable system tray, the bar remains visible so you can still stop the recording.

Whole-screen capture includes visible desktop content: the recording bar, tray icon, and any tray menu you open may appear in the video. Hiding the bar and using a global stop shortcut avoids opening the menu in your recording. Moving controls to another monitor also keeps them outside the captured display.

### Global Recording Shortcuts

While StillPoint is running, these desktop shortcuts work even when another app has focus. Start is registered while StillPoint is running. Pause and stop are registered for an active screen recording and released when it ends.

Set or clear the three keys under **Preferences → Video / Capture**. The tray menu shows configured keys beside its actions, and **Help → Keyboard Shortcuts** lists all configured global bindings. These are the defaults.

| Action | Windows / Linux default | macOS default |
| --- | --- | --- |
| Start screen recording | Control+Alt+Shift+R | Control+Option+Shift+R |
| Pause or resume | Control+Alt+Shift+P | Control+Option+Shift+P |
| Stop and review | Control+Alt+Shift+S | Control+Option+Shift+S |

With a writable local page focused in StillPoint, **Start** records an attachment for that page. When another app has focus, **Start** records the desktop and lets you save the result to a file. The tray's **Record desktop** action also saves to a file. Both reuse your last display and microphone choices and apply your countdown setting. An active recording or unsaved review is preserved. If a saved device is unavailable, choose a replacement or turn the microphone off. On Wayland, select the display in the desktop screen picker.

The macOS defaults use the physical Control key and the ANSI R, P, and S key positions. On Wayland, the desktop may ask you to approve or choose bindings. The recording tray menu reports the granted pause and stop shortcuts.

If another app has reserved a shortcut, permission is denied, or the desktop lacks a compatible global-shortcut service, you can use the recording bar or tray.

## Capture a Screen Region

Use the global capture shortcut while StillPoint is running, even with another app in front. The default is `Alt+Shift+S` on Windows and Linux and `Option+Shift+S` on macOS. You can also choose **Capture screen region…** in the tray or **Capture Region** in StillPoint's command palette.

Drag out the region and add annotations if needed. **Copy** puts the image on the system clipboard for any app. **Save As** writes a PNG. A capture started from a writable StillPoint page can also be saved as an attachment. Change or clear the global key in **Preferences → Screen Capture**.

## Clipboard Manager

Enable it in **Preferences → General → Clipboard Manager**. While StillPoint is running, press the global shortcut from any app or choose **Clipboard Manager…** in the tray. The default is `Ctrl+Shift+Z` on Windows and Linux and `Cmd+Shift+Z` on macOS. Set or clear the key in the same preferences section.

- Type part of the clip or its row number to filter. Use the arrow keys or `j`/`k` when vi mode is enabled. Click a clip or press `Enter` to put it on the system clipboard, then paste it where you need it. `Esc` closes the picker.
- Images show thumbnails. Hover over a text clip for a longer preview. Long previews end with an ellipsis.
- Use the pin icon to keep clips at the top across restarts. History keeps up to 15 recent copies and older pins, with a total limit of 30 clips across two pages. When all 30 are pinned, unpin a clip to make room for new copies.
- **Clear Clipboard** clears the system clipboard and unpinned history. Pinned clips stay available.

The picker opens near the pointer where the desktop supports positioning. On Wayland, the compositor controls placement and background clipboard access.

## Platform Support and Permissions

- Screen capture uses Qt Multimedia's **FFmpeg backend**. Source installations require PySide6 6.8 or newer and the dependencies in `sp/requirements.txt`.
- Windows and macOS use native global-hotkey registration. Linux X11 uses key grabs; Wayland uses the **Global Shortcuts portal**.
- On Wayland, screen recording requires PipeWire and a screen-sharing portal. Region capture uses the Screenshot portal. Global shortcuts need a portal backend that supports Global Shortcuts.
- On macOS, allow StillPoint screen-recording access in **System Settings → Privacy & Security**. Narration and voice notes also need microphone permission. For source development, use `venv/bin/python tools/run-macos-dev.py` so the app has its microphone declaration.
- Microphone access, capture, and encoders can fail independently. Check the recorder's message for the specific problem. Screen recording currently supports local vaults.

See [:Editor] and [:Shortcuts] for the rest of the editing and keyboard workflows.

On newer Wayland desktops, global-shortcut permission also requires StillPoint's installed desktop identity. The Linux installer supplies a hidden `app.stillpoint.StillPoint.desktop` entry for this purpose; rerun the installer after updating a packaged build.
