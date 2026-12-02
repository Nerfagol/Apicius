from app.services.instructions_formatting import (
    instruction_source_to_safe_html,
    instruction_source_to_telegram_text,
)


def test_instruction_source_to_telegram_text_preserves_lists_and_emoji() -> None:
    source = "## Prep\n**Mix** _gently_\n- Salt\n- Pepper\n1. Bake\n2. Rest\nDone \U0001f525"

    assert instruction_source_to_telegram_text(source) == (
        "Prep\n"
        "Mix gently\n"
        "\u2022 Salt\n"
        "\u2022 Pepper\n"
        "1. Bake\n"
        "2. Rest\n"
        "Done \U0001f525"
    )


def test_plain_text_instructions_remain_plain_text() -> None:
    source = "Brown chicken, then rest before slicing.\nServe warm."

    assert instruction_source_to_telegram_text(source) == source


def test_instruction_source_to_safe_html_escapes_user_text() -> None:
    html = instruction_source_to_safe_html("## <script>alert(1)</script>\n**Safe**")

    assert "<script>" not in str(html)
    assert "&lt;script&gt;" in str(html)
    assert "<strong>Safe</strong>" in str(html)


def test_instruction_source_to_safe_html_renders_lists_and_line_breaks() -> None:
    html = instruction_source_to_safe_html("### Steps\n- Mix\n- Bake\n\n1. Rest\n2. Serve")

    assert "<h3>Steps</h3>" in str(html)
    assert "<ul>" in str(html)
    assert "<li>Mix</li>" in str(html)
    assert "<ol>" in str(html)
    assert "<li>Rest</li>" in str(html)
