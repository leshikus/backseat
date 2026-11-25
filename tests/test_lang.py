from backseat.lang import add_translations, plain, segments


def test_tagged_german_is_split_out_with_its_punctuation():
    assert segments("<de>Na ja</de>, maybe not.") == [("de", "Na ja,"), ("en", "maybe not.")]


def test_untagged_common_phrases_are_recognised():
    assert segments("Wunderbar! That was close. Genau.") == [
        ("de", "Wunderbar!"), ("en", "That was close."), ("de", "Genau.")]


def test_english_look_alikes_stay_english():
    assert segments("Super move, so good, total mist.") == [("en", "Super move, so good, total mist.")]


def test_words_containing_a_phrase_are_not_split():
    assert segments("Pay the toll, prima donna, it's Genauer-Street.") == [
        ("en", "Pay the toll, prima donna, it's Genauer-Street.")]


def test_subtitles_never_show_tags():
    assert plain("<de>Na ja</de>, maybe   not.") == "Na ja, maybe not."


def test_pure_english_is_one_request():
    assert segments("Nice jump!") == [("en", "Nice jump!")]


def test_translation_follows_the_german_phrase():
    assert plain(add_translations("Genau. That was close.")) == "Genau. Exactly. That was close."
    assert plain(add_translations("<de>Genau</de>, that was close.")) == "Genau, exactly, that was close."


def test_phrase_without_punctuation_gets_commas():
    assert plain(add_translations("Alles klar chat, gut gemacht on that jump.")) == \
        "Alles klar, all right, chat, gut gemacht, well done, on that jump."


def test_exclamations_get_no_translation():
    assert plain(add_translations("Na ja, maybe not.")) == "Na ja, maybe not."


def test_existing_translation_is_not_doubled():
    assert plain(add_translations("<de>Genau.</de> Exactly. Nice.")) == "Genau. Exactly. Nice."


def test_translations_are_spoken_in_english():
    tagged = add_translations("Wunderbar! Na ja, maybe not.")
    assert segments(tagged) == [("de", "Wunderbar!"), ("en", "Wonderful!"), ("de", "Na ja,"), ("en", "maybe not.")]
