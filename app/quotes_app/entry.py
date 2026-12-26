"""Checks what people type or import before it becomes a quote."""

import csv
import io
from dataclasses import dataclass
from typing import NamedTuple

MAX_TEXT = 2000
MAX_FIELD = 200
COLUMNS = ("text", "author", "source", "tags")
TEMPLATE = "text,author,source,tags\nWell begun is half done.,Aristotle,Politics,habits starting\n"


class InvalidEntryError(Exception):
    """Says, in words for the person who typed it, why this can't be a quote."""


@dataclass(frozen=True)
class Entry:
    text: str
    author: str
    source: str
    tags: list[str]

    @property
    def key(self) -> str:
        """The same for two entries whose text differs only in its spacing."""
        return " ".join(self.text.split())


class Problem(NamedTuple):
    row: int  # As the spreadsheet numbers it, with the column names in row 1.
    reason: str


def clean(text: str, author: str, source: str = "", tags: str = "") -> Entry:
    text = "\n".join(text.splitlines()).strip()
    author, source, tags = (" ".join(field.split()) for field in (author, source, tags))
    if not text:
        raise InvalidEntryError("The quote's text is missing.")
    if not author:
        raise InvalidEntryError("The author is missing.")
    if len(text) > MAX_TEXT:
        raise InvalidEntryError(f"The text is longer than {MAX_TEXT} characters.")
    if max(len(author), len(source), len(tags)) > MAX_FIELD:
        raise InvalidEntryError(f"Its author, source or tags are over {MAX_FIELD} characters.")
    names = [tag.strip("#") for tag in tags.replace(",", " ").split()]
    return Entry(text, author, source, [name for name in names if name])


def read_csv(content: str) -> tuple[list[tuple[int, Entry]], list[Problem]]:
    """Read the quotes out of a CSV file, each with its row, and the rows that can't be quotes."""
    first_line = content.partition("\n")[0]
    # Excel separates columns with semicolons where the comma is the decimal mark.
    delimiter = max(",;\t", key=first_line.count)
    try:
        rows = list(csv.reader(io.StringIO(content, newline=""), delimiter=delimiter))
    except csv.Error as error:
        raise InvalidEntryError("That file can't be read as CSV.") from error
    names = [name.strip().lower() for name in rows[0]] if rows else []
    if not {"text", "author"} <= set(names):
        raise InvalidEntryError(
            "The first row has to name the columns: text, author, source and tags."
        )
    entries: list[tuple[int, Entry]] = []
    problems: list[Problem] = []
    for number, row in enumerate(rows[1:], 2):
        if not any(cell.strip() for cell in row):
            continue
        cells = dict(zip(names, row, strict=False))
        try:
            entries.append((number, clean(*(cells.get(column, "") for column in COLUMNS))))
        except InvalidEntryError as error:
            problems.append(Problem(number, str(error)))
    return entries, problems
