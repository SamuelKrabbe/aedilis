"""Translations that can change while the app runs."""
import gettext
import os
from pathlib import Path

LOCALE_DIR = Path(__file__).resolve().parent.parent / "locale"
LANGUAGES = {"en": "English", "pt_BR": "Português (Brasil)"}

_active = gettext.NullTranslations()


def _wanted(language):
    if language:
        return [language]
    # Same order gettext itself uses.
    for name in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG"):
        value = os.environ.get(name)
        if value:
            return [part.split(".")[0] for part in value.split(":") if part]
    return []


def setup(language=""):
    """Use the given language, or the system's when it is empty."""
    global _active
    names = []
    for name in _wanted(language):
        if name in ("C", "POSIX") or name.split("_")[0] == "en":
            break
        base = name.split("_")[0]
        names += [name, base]
        # Portuguese has one translation, so Portugal gets it instead of English.
        if base == "pt":
            names.append("pt_BR")
    _active = gettext.translation("aedilis", LOCALE_DIR, names, fallback=True) if names else gettext.NullTranslations()


def current():
    """The language in use, such as pt_BR, or en."""
    return _active.info().get("language", "en")


class Text(str):
    """A text that knows how it was made, so that it can be made again in another language."""
    def __new__(cls, text, how):
        made = super().__new__(cls, text)
        made.how = how
        return made

    def __deepcopy__(self, _memo):
        return self

    def __str__(self):
        return self  # Or the message of an error would forget it.

    def format(self, **values):
        return Text(super().format(**values), ["format", self.how, {name: getattr(v, "how", v if isinstance(v, (int, float)) else str(v)) for name, v in values.items()}])


def _(text):
    return Text(_active.gettext(text), ["one", text]) if text else ""


def ngettext(one, many, count):
    return Text(_active.ngettext(one, many, count), ["many", one, many, count])


def joined(between, parts):
    """Like str.join, for texts that were translated."""
    parts = list(parts)
    return Text(between.join(parts), ["joined", between, [getattr(part, "how", part) for part in parts]])


def again(how):
    """The text in the language of now. how is a list, and anything else is a value that stays as it is."""
    if not isinstance(how, list):
        return how
    kind, *rest = how
    if kind == "one":
        return _(*rest)
    if kind == "many":
        return ngettext(*rest)
    if kind == "format":
        return again(rest[0]).format(**{name: again(value) for name, value in rest[1].items()})
    if kind == "joined":
        return joined(rest[0], map(again, rest[1]))
    raise ValueError(kind)
