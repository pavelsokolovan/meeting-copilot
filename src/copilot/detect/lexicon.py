"""Question-detection word lists, kept separate from matching logic."""

from types import MappingProxyType


INITIAL = MappingProxyType(
    {
        "pl": frozenset(
            "czy jak dlaczego co kto gdzie kiedy ile jaki jaka jakie który która które "
            "czemu skąd dokąd".split()
        ),
        "en": frozenset(
            "what how why when where who which whose".split()
        ),
        "ru": frozenset(
            "что как почему когда где кто какой какая какое какие сколько зачем куда "
            "откуда чей".split()
        ),
        "uk": frozenset(
            "що як чому коли де хто який яка яке які скільки навіщо куди звідки".split()
        ),
    }
)

PHRASES = MappingProxyType(
    {
        "pl": (
            ("po", "co"),
            ("proszę", "powiedzieć"),
            ("może", "pan"),
            ("może", "pani"),
            ("proszę", "opowiedzieć"),
        ),
        "en": (
            ("can", "you"),
            ("could", "you"),
            ("would", "you"),
            ("tell", "me"),
            ("walk", "me", "through"),
        ),
        "ru": (
            ("можете",),
            ("расскажите",),
            ("скажите",),
            ("объясните",),
        ),
        "uk": (
            ("можете",),
            ("розкажіть",),
            ("скажіть",),
            ("поясніть",),
        ),
    }
)

FILLERS = MappingProxyType(
    {
        "pl": frozenset("no to a i dobrze więc proszę dobra".split()),
        "en": frozenset("so and but ok okay well now right alright".split()),
        "ru": frozenset("а и ну так хорошо тогда вот".split()),
        "uk": frozenset("а і ну так добре тоді ось".split()),
    }
)

AUXILIARIES = frozenset({"do", "does", "did", "is", "are"})
AUX_FOLLOWERS = frozenset(
    {
        "you",
        "we",
        "i",
        "they",
        "he",
        "she",
        "it",
        "there",
        "this",
        "that",
        "the",
        "your",
        "our",
        "my",
        "any",
        "anyone",
    }
)
