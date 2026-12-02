import { useEffect } from "react";
import { ArrowLeft } from "lucide-react";
import type { PageDocument, RecipeVersion } from "../types";
import { formatNumber } from "../ui";
import "./cooking.css";

/** Focused reading uses the server's sanitized display HTML, never raw comments. */
export default function Cooking({ document }: { document: PageDocument }) {
  const version = document.data.version as RecipeVersion;
  useEffect(() => {
    window.document.body.classList.add("react-cooking-view");
    return () => window.document.body.classList.remove("react-cooking-view");
  }, []);
  return (
    <article className="cooking-view">
      <header className="cooking-header">
        <a className="back-link" href={`/versions/${version.id}`}>
          <ArrowLeft size={18} aria-hidden="true" /> Back to recipe
        </a>
        <p className="muted">Cooking view · Version {version.version_number}</p>
        <h1>{version.title}</h1>
        <nav className="cooking-sections" aria-label="Recipe sections">
          <a href="#cooking-ingredients">Ingredients</a>
          <a href="#cooking-instructions">Instructions</a>
        </nav>
      </header>
      <div className="cooking-layout">
        <section
          id="cooking-ingredients"
          aria-labelledby="cooking-ingredients-title"
        >
          <h2 id="cooking-ingredients-title">Ingredients</h2>
          {version.ingredients?.length ? (
            <ul className="cooking-ingredients">
              {version.ingredients.map((row, index) => (
                <li key={row.id || index}>
                  <span>
                    {row.resolved_name || row.raw_text || row.raw_name}
                  </span>
                  <strong className="numeric">
                    {formatNumber(row.mass_g)} g
                  </strong>
                </li>
              ))}
            </ul>
          ) : (
            <p className="muted">No ingredients saved.</p>
          )}
        </section>
        <section
          id="cooking-instructions"
          aria-labelledby="cooking-instructions-title"
        >
          <h2 id="cooking-instructions-title">Cooking instructions</h2>
          {document.data.instruction_display_html ? (
            <div
              className="rich-instructions cooking-instructions"
              dangerouslySetInnerHTML={{
                __html: document.data.instruction_display_html,
              }}
            />
          ) : (
            <p className="muted">No cooking instructions saved.</p>
          )}
        </section>
      </div>
    </article>
  );
}
