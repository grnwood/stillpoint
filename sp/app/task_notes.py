"""Shared plain-text presentation of a task's implicitly indented comments."""


def flat_note_text(text):
    """Each comment gets its single storage indent from the task editor."""
    return "\n".join(line.lstrip(" \t").replace("\t", " ")
                     for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"))
