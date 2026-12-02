from pathlib import Path


def test_bot_and_site_share_persistent_recipe_cover_storage():
    source = Path("docker-compose.yml").read_text()
    app = source.split("  app:\n", 1)[1].split("\n  bot:", 1)[0]
    bot = source.split("  bot:\n", 1)[1].split("\n  maintenance:", 1)[0]

    assert "uploads:/app/data/uploads" in app
    assert "uploads:/app/data/uploads" in bot
