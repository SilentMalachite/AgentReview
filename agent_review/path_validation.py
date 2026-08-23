"""Shared canonical path validation for reviewer findings."""


def is_canonical_finding_path(value: str) -> bool:
    """Return whether value is a canonical repository-relative POSIX path."""

    if type(value) is not str:
        return False
    if (
        "\\" in value
        or value.startswith("/")
        or (
            len(value) >= 2
            and value[0].isascii()
            and value[0].isalpha()
            and value[1] == ":"
        )
        or any(ord(character) < 32 or ord(character) == 127 for character in value)
    ):
        return False
    return all(component not in {"", ".", ".."} for component in value.split("/"))
