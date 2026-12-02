(() => {
  const root = document.querySelector("[data-fatsecret-resolver]");
  if (!root) return;

  const query = root.querySelector("[data-fatsecret-query]");
  const status = root.querySelector("[data-fatsecret-status]");
  const results = root.querySelector("[data-fatsecret-results]");
  const csrfToken = document.querySelector('meta[name="csrf-token"]')?.content ?? "";

  function hiddenField(name, value) {
    const input = document.createElement("input");
    input.type = "hidden";
    input.name = name;
    input.value = value;
    return input;
  }

  root.querySelector("[data-fatsecret-search]").addEventListener("click", async () => {
    const value = query.value.trim();
    if (value.length < 3) {
      status.textContent = "Enter at least 3 characters.";
      return;
    }
    status.textContent = "Searching…";
    results.replaceChildren();

    try {
      const search = new URLSearchParams({ expression: value });
      const response = await fetch(`/api/foods/fatsecret/search?${search}`);
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || "FatSecret search failed");

      status.textContent = payload.candidates.length
        ? "Review a result before using it."
        : "No usable gram-based results.";
      for (const candidate of payload.candidates) {
        const form = document.createElement("form");
        form.method = "post";
        form.className = "panel";

        const title = document.createElement("strong");
        title.textContent = candidate.name;
        const nutrition = document.createElement("p");
        nutrition.textContent = [
          `${candidate.kcal_per_100g} kcal`,
          `P ${candidate.protein_per_100g}`,
          `F ${candidate.fat_per_100g}`,
          `C ${candidate.carbs_per_100g} per 100 g`,
        ].join(" · ");

        const button = document.createElement("button");
        button.type = "submit";
        button.textContent = "Create local food and use";
        form.append(
          title,
          nutrition,
          hiddenField("choice", "fatsecret"),
          hiddenField("csrf_token", csrfToken),
          hiddenField("fatsecret_candidate_token", candidate.candidate_token),
          button,
        );
        results.append(form);
      }
    } catch (error) {
      status.textContent = error.message;
    }
  });
})();
