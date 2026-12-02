# Optional providers

The starter configuration leaves external lookups disabled and all provider
credentials blank. Configure only the services you want. Nutrition calculation
and manual ingredient entry use local data. Provider results must be reviewed
before becoming local ingredients.

| Provider | Configuration and limits |
| --- | --- |
| Gemini | Set `GEMINI_API_KEY`. Optional model and timeout settings are listed in [.env.example](../.env.example). Recipe parsing falls back locally. Label recognition and generated covers require a compatible model. Enable monthly ingredient review explicitly with `FOOD_REVIEW_ENABLED`. [Pricing](https://ai.google.dev/gemini-api/docs/pricing) depends on model and usage. Review [data handling terms](https://ai.google.dev/gemini-api/terms) before sending private text or images, especially on unpaid tiers. |
| Open Food Facts | Set `ENABLE_OPEN_FOOD_FACTS_SEARCH=true` and identify your installation with `OPEN_FOOD_FACTS_USER_AGENT`. Searches are subject to endpoint rate limits. The database has attribution and share-alike requirements. Review those before sharing any combined catalogue. [API use conditions](https://support.openfoodfacts.org/help/en-gb/12-api-data-reuse/94-are-there-conditions-to-use-the-api) |
| USDA FoodData Central | Set `ENABLE_USDA_SEARCH=true` and supply your own `USDA_API_KEY`. USDA publishes the data under CC0 and documents quotas in its [API guide](https://fdc.nal.usda.gov/api-guide/). |
| FatSecret | The integration is optional. Before supplying credentials, confirm your agreement covers private self-hosting, display and attribution, and persistent storage of accepted records. The standard terms restrict these uses. Your edition and market determine access and pricing. [Terms](https://platform.fatsecret.com/terms), [attribution](https://platform.fatsecret.com/attribution), [storage rules](https://platform.fatsecret.com/docs/guides/storable-data), [editions and pricing](https://platform.fatsecret.com/api-editions) |

For authorized FatSecret deployments, OAuth 2 client credentials
(`FATSECRET_CLIENT_ID` and `FATSECRET_CLIENT_SECRET`) enable eligible lookup
features. OAuth 1 consumer credentials support custom-food export. A clicking
Telegram user's diary actions require that user's authorized OAuth 1 token
pair in `FATSECRET_USER_AUTHS_JSON`. The target account is the operator's or
the user's own provider account. Keep all token pairs in private configuration
and preserve required attribution when displaying provider content.

Project-code licensing does not grant rights to third-party data in imported
catalogues, recipe images, backups, or exports. Retain the bundled Tabler and
Tabler Icons licence notices under `app/web/static/vendor/`.
