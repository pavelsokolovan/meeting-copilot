import pytest

from copilot.detect.question import classify


CASES = [
    ("pl", "Czy mogą Państwo przesłać ofertę", "questions", "keyword"),
    ("pl", "Jak działa ten proces", "questions", "keyword"),
    ("pl", "Dlaczego zmieniliście dostawcę", "questions", "keyword"),
    ("pl", "Co obejmuje cena", "questions", "keyword"),
    ("pl", "Kto podejmuje decyzję", "questions", "keyword"),
    ("pl", "Gdzie znajduje się zespół", "questions", "keyword"),
    ("pl", "Kiedy możemy zacząć", "questions", "keyword"),
    ("pl", "Ile to kosztuje", "questions", "keyword"),
    ("pl", "Jaki jest termin", "questions", "keyword"),
    ("pl", "Jaka jest różnica", "questions", "keyword"),
    ("pl", "Jakie są warunki", "questions", "keyword"),
    ("pl", "Który plan polecacie", "questions", "keyword"),
    ("pl", "Dobrze, a po co wam ta integracja", "questions", "keyword"),
    ("pl", "Proszę powiedzieć, jakie macie referencje.", "questions", "keyword"),
    ("pl", "Może pani opowiedzieć o wdrożeniu", "questions", "keyword"),
    ("pl", "Czy to jest dostępne?", "questions", "punctuation"),
    ("en", "What is your pricing for the enterprise plan", "questions", "keyword"),
    ("en", "How does the process work", "questions", "keyword"),
    ("en", "Why did you change providers", "questions", "keyword"),
    ("en", "When can we get started", "questions", "keyword"),
    ("en", "Where is the team located", "questions", "keyword"),
    ("en", "Who makes the decision", "questions", "keyword"),
    ("en", "Which plan do you recommend", "questions", "keyword"),
    ("en", "Whose approval is needed", "questions", "keyword"),
    ("en", "Can you describe the rollout", "questions", "keyword"),
    ("en", "Could you walk me through this", "questions", "keyword"),
    ("en", "Would you tell me about the launch", "questions", "keyword"),
    ("en", "Tell me about your support model", "questions", "keyword"),
    ("en", "Well, is that included in the price?", "questions", "punctuation"),
    ("en", "Do you have a release date", "questions", "keyword"),
    ("ru", "Что входит в стоимость", "questions", "keyword"),
    ("ru", "Как устроен процесс", "questions", "keyword"),
    ("ru", "Почему вы выбрали этот вариант", "questions", "keyword"),
    ("ru", "Когда можно начать", "questions", "keyword"),
    ("ru", "Где находится команда", "questions", "keyword"),
    ("ru", "Кто принимает решение", "questions", "keyword"),
    ("ru", "Какой срок поставки", "questions", "keyword"),
    ("ru", "Какая версия сейчас используется", "questions", "keyword"),
    ("ru", "Какое решение вы предлагаете", "questions", "keyword"),
    ("ru", "Какие есть ограничения", "questions", "keyword"),
    ("ru", "Сколько стоит подписка", "questions", "keyword"),
    ("ru", "Зачем нужна эта настройка", "questions", "keyword"),
    ("ru", "Расскажите о вашем опыте работы.", "questions", "keyword"),
    ("ru", "Можете объяснить этот этап", "questions", "keyword"),
    ("ru", "Почему это важно?", "questions", "punctuation"),
    ("uk", "Що входить у вартість", "questions", "keyword"),
    ("uk", "Як працює цей процес", "questions", "keyword"),
    ("uk", "Чому ви змінили постачальника", "questions", "keyword"),
    ("uk", "Коли можна почати", "questions", "keyword"),
    ("uk", "Де розташована команда", "questions", "keyword"),
    ("uk", "Хто ухвалює рішення", "questions", "keyword"),
    ("uk", "Який термін постачання", "questions", "keyword"),
    ("uk", "Яка версія зараз використовується", "questions", "keyword"),
    ("uk", "Яке рішення ви пропонуєте", "questions", "keyword"),
    ("uk", "Які є обмеження", "questions", "keyword"),
    ("uk", "Скільки коштує ліцензія", "questions", "keyword"),
    ("uk", "Навіщо потрібне це налаштування", "questions", "keyword"),
    ("uk", "Розкажіть про ваш досвід.", "questions", "keyword"),
    ("uk", "Можете пояснити цей етап", "questions", "keyword"),
    ("uk", "Чому ви обрали цей підхід?", "questions", "punctuation"),
]


@pytest.mark.parametrize(("lang", "text", "mode", "expected"), CASES)
def test_sentence_table(lang, text, mode, expected):
    result = classify(text, lang, mode)
    assert (result.reason if result is not None else None) == expected


@pytest.mark.parametrize(
    ("lang", "text"),
    [
        ("pl", "Jestem bardzo zadowolony z tego spotkania."),
        ("pl", "Dziękuję za przesłaną prezentację."),
        ("pl", "To rozwiązanie działa od kilku miesięcy."),
        ("pl", "Wczoraj zakończyliśmy wdrożenie."),
        ("pl", "Zespół pracuje w Warszawie."),
        ("pl", "Cena obejmuje wszystkie moduły."),
        ("pl", "Spotkanie potrwa około godziny."),
        ("pl", "Dziękuję bardzo za spotkanie."),
        ("en", "I know how it works."),
        ("en", "That's what I wanted to say."),
        ("en", "Do not forget to send the file."),
        ("en", "The deployment is scheduled for Friday."),
        ("en", "Our team is based in London."),
        ("en", "This includes the support package."),
        ("en", "The meeting should take one hour."),
        ("en", "We completed the integration last month."),
        ("ru", "Я знаю, как это работает."),
        ("ru", "Спасибо за встречу."),
        ("ru", "Мы завершили проект в прошлом месяце."),
        ("ru", "Команда находится в Москве."),
        ("ru", "Это решение уже используется."),
        ("ru", "Встреча продлится около часа."),
        ("ru", "Цена включает поддержку."),
        ("ru", "Документы отправили вчера."),
        ("uk", "Я знаю, що це працює."),
        ("uk", "Дякую, що приєдналися."),
        ("uk", "Ми завершили проєкт минулого місяця."),
        ("uk", "Команда працює у Львові."),
        ("uk", "Це рішення вже використовується."),
        ("uk", "Зустріч триватиме близько години."),
        ("uk", "Ціна включає підтримку."),
        ("uk", "Документи надіслали вчора."),
    ],
)
def test_clear_statements_are_not_questions(lang, text):
    assert classify(text, lang, "questions") is None


@pytest.mark.parametrize(
    ("lang", "text"),
    [
        ("pl", "Co do ceny, to możemy porozmawiać później."),
        ("en", "Who knows, maybe next week."),
    ],
)
@pytest.mark.xfail(
    strict=True,
    reason="Known recall-biased initial-word false positive from the M5 spec.",
)
def test_documented_initial_word_false_positives(lang, text):
    assert classify(text, lang, "questions") is None


@pytest.mark.parametrize(
    ("text", "mode", "expected"),
    [
        ("", "questions", None),
        ("   ", "questions", None),
        ("?!…", "questions", None),
        ("Is that included in the price？", "questions", "punctuation"),
        ('What is the budget?"', "questions", "punctuation"),
        ("What is the budget?)", "questions", "punctuation"),
        ("Can you clarify?!", "questions", "punctuation"),
        ("I know how it works. Why did it change", "questions", "keyword"),
        ("That's what I wanted to say.", "questions", None),
        ("One two three", "questions", None),
        ("One two three four", "answer_all", "all"),
        ("What is the price", "answer_all", "keyword"),
        ("What is your price?", "answer_all", "punctuation"),
        ("So how long have you been working with Kubernetes", "questions", "keyword"),
        ("  wHaT   is the timeline  ", "questions", "keyword"),
        ("Иї̈?", "questions", "punctuation"),
    ],
)
def test_edge_cases(text, mode, expected):
    result = classify(text, "en", mode)
    assert (result.reason if result is not None else None) == expected


def test_fixed_language_does_not_match_an_english_question_in_polish_mode():
    assert classify("What is the price", "pl", "questions") is None


def test_unicode_letters_do_not_become_question_words():
    assert classify("Це ґрунтовний звіт.", "uk", "questions") is None
    assert classify("Żółć działa poprawnie.", "pl", "questions") is None


@pytest.mark.parametrize("lang", ["pl", "en", "ru", "uk"])
def test_each_initial_word_and_phrase_is_supported(lang):
    from copilot.detect.lexicon import INITIAL, PHRASES

    for word in INITIAL[lang]:
        assert classify(f"{word} is the detail", lang, "questions") is not None
    for phrase in PHRASES[lang]:
        assert classify(f"I can { ' '.join(phrase) } this", lang, "questions") is not None


def test_unknown_language_and_mode_raise():
    with pytest.raises(ValueError, match="Unsupported language"):
        classify("What is this", "fr", "questions")
    with pytest.raises(ValueError, match="Unsupported detection mode"):
        classify("What is this", "en", "automatic")
