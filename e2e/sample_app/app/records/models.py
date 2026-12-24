"""Where a real app's models would be. This one has no database, so saving only fails."""


def save(error: BaseException) -> None:
    raise error
