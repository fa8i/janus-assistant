def load_bot_module():
    # The bot module no longer requires credentials at import time.
    from janus.telegram import bot

    return bot


def test_append_visible_stream_text_repairs_concatenated_sentences():
    bot = load_bot_module()

    text = "Evito volcar variables de entorno completas porque podrían contener secretos."
    text = bot.append_visible_stream_text(text, "El sandbox de lectura falló antes de ejecutar rg.")

    assert text == (
        "Evito volcar variables de entorno completas porque podrían contener secretos."
        "\n\n"
        "El sandbox de lectura falló antes de ejecutar rg."
    )


def test_append_visible_stream_text_preserves_existing_spacing():
    bot = load_bot_module()

    assert bot.append_visible_stream_text("Hola.", " Mundo") == "Hola. Mundo"
    assert bot.append_visible_stream_text("Hola.\n", "Mundo") == "Hola.\nMundo"


def test_append_visible_stream_text_does_not_split_words():
    bot = load_bot_module()

    assert bot.append_visible_stream_text("config", "uracion") == "configuracion"
