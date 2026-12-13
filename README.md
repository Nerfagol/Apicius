# Apicius

Apicius is a self-hosted recipe manager for households that want to save recipes as
actually cooked, revisit earlier versions, and calculate calories, protein, fat, and
carbohydrates per 100 g of the finished dish. The interface uses the original Family KBJU name.

- Create and edit recipes in the web catalogue or submit weighed ingredients through Telegram.
- Save versions and compare their ingredient weights, instructions, and nutrition.
- Reuse a household ingredient catalogue with synonyms, manual nutrition, and a starter
  set of common foods. Review matches and imported values before saving them.
- Organize recipes with categories and tags. Give household members editing or read-only access.
- Use optional providers for food lookup, recipe parsing, and nutrition-label extraction.

![Recipe version history for a synthetic apple porridge recipe](docs/images/apple-porridge.png)

## Quick start

Use Bash on Linux or in WSL 2. Install Git, Docker Engine 28.0 or newer
with the `docker compose` plugin, and Python 3.12 or 3.13 available as `python3`.
The setup uses Python to generate secrets and look up your Telegram account ID.
You also need a Telegram account. If you use Docker Desktop, use Linux
containers, check its Engine version, and enable integration with your WSL
distribution on Windows. Building the frontend outside Docker requires Node.js
22.12 or newer.

1. Clone the repository, then copy the example and generate local secrets.

   ```sh
   git clone https://github.com/Nerfagol/Apicius.git
   cd Apicius
   (umask 077 && cp -n .env.example .env)
   python3 scripts/generate_secrets.py
   ```

   If you manage the configuration file from PowerShell, see
   [configuration file permissions](docs/DEPLOYMENT.md#configuration).
   Copy the generated `SECRET_KEY`, `POSTGRES_PASSWORD`, and
   `POSTGRES_ADMIN_PASSWORD` into `.env`. Keep this file private.

2. Open [BotFather](https://t.me/BotFather) in Telegram and use `/newbot`. Set
   `TELEGRAM_BOT_TOKEN` and `TELEGRAM_BOT_USERNAME` in `.env`. Add your
   numeric Telegram account ID to `ADMIN_TELEGRAM_USER_IDS`. The
   [Telegram setup guide](docs/DEPLOYMENT.md#telegram-setup) shows how to get
   the ID from your own bot.
3. Start the services. Compose initializes PostgreSQL and runs the migrations
   and starter catalogue before the web service becomes ready.

   ```sh
   docker compose config --quiet
   docker compose --profile telegram up -d --build --wait
   docker compose ps
   ```

4. Open [the local web app](http://127.0.0.1:8088), message your bot
   `/login`, and follow the single-use link or enter the code in your browser.
   Start with **Recipes → New Recipe**.

The default web port is bound to loopback. For HTTPS, backups and restore, updates,
headless setup checks, or troubleshooting, see the [deployment guide](docs/DEPLOYMENT.md).
[.env.example](.env.example) lists the configuration keys. The [integration guide](docs/INTEGRATIONS.md)
covers provider credentials, billing, attribution and data handling.

## Try a recipe

1. Create **Apple porridge**. Add 60 g of rolled oats, 200 g of whole milk, and
   100 g of apple from the catalogue.
2. Weigh the finished dish. Enter its cooked weight in grams, for example 320 g.
   Review the per-100 g estimate and save the first version.
3. Open the saved recipe and choose **Create New Version** to try another
   ratio while keeping the first version available for comparison.

With the shipped starter foods and a 320 g cooked weight, the version history
shows **129.2 kcal**, **5.3 g protein**, **3.6 g fat**, and **19.8 g carbs** per 100 g.

To try the same recipe in Telegram, paste this as one message and confirm the
ingredients and weights in the preview before saving.

```text
Title: Apple porridge
rolled oats 60 g
whole milk 200 g
apple 100 g
Final weight: 320 g
```

## Architecture

```mermaid
flowchart LR
    Browser["Browser · React UI"] --> Web["FastAPI · HTML and page API"]
    Telegram["Telegram"] <--> Bot["aiogram · polling worker"]
    Telegram -. optional webhook .-> Web
    Web --> Services["Matching, versioning and nutrition services"]
    Bot --> Services
    Maintenance["Maintenance worker"] --> DB[("PostgreSQL")]
    Services --> DB
    Web --> Uploads[("Shared upload volume")]
    Bot --> Uploads
    Services -. optional API requests .-> Providers["Gemini · Open Food Facts · USDA · FatSecret"]
```

[Architecture details](ARCHITECTURE.md) cover shared services, persistence and the
retained server-rendered UI.

## Limits and roadmap

Ingredients and final cooked weight use grams. Nutrition values are estimates from
the selected foods and the entered yield. Web sign-in requires Telegram. One
installation serves one shared household catalogue. Meal logging, targets and
trends are outside the project scope.

Proposed next work includes making independent restore checks easier and
improving first-run guidance. See [product scope](PRODUCT.md) for longer-term direction.

## Contributing and licensing

See [CONTRIBUTING.md](CONTRIBUTING.md) for local checks and [SECURITY.md](SECURITY.md)
for private vulnerability reports. The release repository's licence governs
project code. Bundled third-party assets retain their own notices.
