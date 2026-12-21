"""CSV exports that are safe to open in Excel.

A cell whose text starts with = + @ (or a tab / carriage return) is run by Excel as a formula, so
something a person typed (a vendor name, a purpose, a remark) could do things when Finance opens
the file. Such text gets a leading apostrophe, which Excel shows as plain text. Numbers, and text
that is just a negative number like "-500.00", are left exactly as they are.
"""

import csv
import re

_FORMULA_START = ("=", "+", "@", "\t", "\r")
_NEGATIVE_NUMBER = re.compile(r"^-\d[\d,]*(\.\d+)?$")


def safe_cell(value):
    if not isinstance(value, str) or not value:
        return value
    if value.startswith(_FORMULA_START) or (value.startswith("-") and not _NEGATIVE_NUMBER.match(value)):
        return "'" + value
    return value


class SafeWriter:
    """csv.writer, with every cell passed through safe_cell."""

    def __init__(self, output, **kwargs):
        self._writer = csv.writer(output, **kwargs)

    def writerow(self, row):
        return self._writer.writerow([safe_cell(cell) for cell in row])

    def writerows(self, rows):
        for row in rows:
            self.writerow(row)


class SafeDictWriter(csv.DictWriter):
    """csv.DictWriter, with every value passed through safe_cell (the header row is ours)."""

    def writerow(self, rowdict):
        return super().writerow({key: safe_cell(value) for key, value in rowdict.items()})

    def writerows(self, rowdicts):
        for rowdict in rowdicts:
            self.writerow(rowdict)
