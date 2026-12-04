"""File destinations for screenshots and audio or video recordings."""
from pathlib import Path

from PySide6.QtCore import QIODevice, QSaveFile, QStandardPaths
from PySide6.QtWidgets import QFileDialog


def choose_capture_file(parent, title, filename, file_filter):
    folder = QStandardPaths.writableLocation(QStandardPaths.DownloadLocation)
    picker = QFileDialog(parent, title, folder or str(Path.home()), file_filter)
    picker.setAcceptMode(QFileDialog.AcceptSave)
    picker.setDefaultSuffix(Path(filename).suffix.lstrip("."))
    picker.selectFile(filename)
    if picker.exec():
        return Path(picker.selectedFiles()[0])
    return None


def write_image(image, path, image_format):
    output = QSaveFile(str(path))
    if not output.open(QIODevice.WriteOnly):
        raise OSError(output.errorString())
    if not image.save(output, image_format):
        output.cancelWriting()
        raise OSError(f"Could not encode {image_format} image.")
    if not output.commit():
        raise OSError(output.errorString())


def copy_recording(source, destination):
    """Write a recording atomically, keeping the original draft on failure."""
    output = QSaveFile(str(destination))
    with source.open("rb") as stream:
        if not output.open(QIODevice.WriteOnly):
            raise OSError(output.errorString())
        while chunk := stream.read(1024 * 1024):
            if output.write(chunk) != len(chunk):
                raise OSError(output.errorString())
    if not output.commit():
        raise OSError(output.errorString())
    return str(destination)
