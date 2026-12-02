# Attachments

Attachments keep files in context with the page you are working on.
- Files are stored in the same folder as the page.
- This keeps notes and supporting artifacts together.
- Instead of asking "Where is that file?", open the page and the files are right there.

## Core Workflow
- Right-click the toolbar paperclip and choose **Open in New Window** for a larger attachment browser. It follows the main window's active page, retains paste/drop and media controls, and reuses the same window when opened again.
- Drag and drop files into the editor to attach them.
- Drag one or more files onto the Attachments pane to save them without inserting links into the note. Drops copy the files and refresh the list; existing filenames get a suffix such as `report (1).pdf`.
- Use the `+` button in the Attachments panel to add files from your system.
- Click the attachment list and press `Ctrl+V` (`Cmd+V` on macOS), or right-click and choose **Paste attachments**, to save copied files or a clipboard image without inserting anything into the note.
- Select items and use `-` to remove attachments.
- Double-click an attachment to open it.
- Use the folder button to open the page folder in your file manager.

## Voice Notes and Screen Recording

The microphone and video-record buttons in this panel create new recordings for the current page. The same controls appear beside Print in the main toolbar and as **Record Voice Note** / **Record Screen** in the command palette. Double-click saved audio or video for playback inside StillPoint. See [:Recording|Voice Notes and Screen Recording] for microphone setup, transcription, countdowns, tray controls, and global pause/stop shortcuts.

## Images
- Pasted images are saved as attachments for the current page.
- Images can be embedded inline directly in your note.
- This is useful for screenshots, whiteboard captures, and visual references.

### Region Capture Text and Focus

While typing an annotation in region capture, `Escape` finishes the text and returns to Select mode without ending the capture. The annotation remains on the canvas. Press `Escape` again outside the text box to cancel the capture.

In image editing and region capture, `U` undoes and `Y` redoes an annotation change. Standard `Ctrl/Cmd+Z`, `Ctrl/Cmd+Shift+Z`, and `Ctrl/Cmd+Y` also work. Making a new annotation change after undo starts a new history branch.

When capture was started from another application, closing it after cancel, copying the image, or saving an attachment attempts to restore that application's focus on macOS, Windows, and X11. If you switched to a different application during capture, that choice is preserved. Wayland leaves focus restoration to the desktop compositor.

Region capture freezes the display under the pointer before opening its annotation window in a separate helper process. The helper can take keyboard focus without bringing the main StillPoint window forward. Clipboard images and saved attachments are handed back to the running StillPoint process, and closing the helper returns focus to the original application when it is still available.

## Paste into the Attachment Pane

Copy one or more files in your file manager, or copy an image or screenshot to the clipboard. Paste with the attachment list focused, or use its **Paste attachments** context-menu action. Files are copied into the current page's folder and the list refreshes immediately; the source files and note text remain unchanged.

- Image buffers are saved as PNGs named `paste_image_001.png`, `paste_image_002.png`, and so on, using the next available number.
- Copied files keep their filenames and formats, including image files. If a filename already exists, a suffix such as `report (1).pdf` is used to keep the existing attachment.
- Pasting into the filename filter continues to paste text into that filter.
- Remote vaults upload pasted attachments to the current page. Choose a writable page first. Directories, plain text, and web URLs without an image buffer are not imported as files.
- Errors appear in the main window's status bar; the attachment list tooltip also shows the result.

## Links and Reuse
- Drag an attachment from the panel into your note to create a link quickly.
- Keep related docs, exports, and media next to the page that explains them.
- For bigger topics, combine page links + attachment links so everything stays navigable.

## Sharing and Local Behavior
- Attachments live next to the page in the local vault folder.
- Cloud Folder and Homebase include those files in sync; Git includes them when you save and publish changes.
- Large or binary attachments can take longer to transfer and usually cannot be merged. If two devices change the same binary file, choose the copy you want to keep.
- This also makes attachments easy to generate or update from local tools, scripts, and coding agents.

## Practical Tips
- Keep one page as the "hub" for a project and attach relevant files there.
- Use inline images for quick context, and keep larger source files as attachments.
