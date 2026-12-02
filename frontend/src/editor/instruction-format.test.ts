import { describe, it, expect } from "vitest";
import {
  cleanInstructionPaste,
  instructionDomToSource,
  instructionSourceToDom,
} from "./instruction-format";
describe("instruction source compatibility", () => {
  it.each(["h2", "h3"])(
    "preserves semantic blocks pasted inside a %s wrapper",
    (tag) => {
      const root = document.createElement("div");
      root.innerHTML = `<${tag}>Prepare</${tag}><${tag}><p>Chop <strong>gently</strong>.</p><ol><li>Heat</li><li>Serve</li></ol></${tag}>`;
      const source = `${tag === "h2" ? "##" : "###"} Prepare\nChop **gently**.\n1. Heat\n2. Serve`;
      expect(instructionDomToSource(root)).toBe(source);
      instructionSourceToDom(source, root);
      expect(instructionDomToSource(root)).toBe(source);
    },
  );
  it("round-trips server-supported emphasis headings and list types", () => {
    const root = document.createElement("div"),
      source =
        "## Prepare\n**Boil** _gently_\n- Rice\n- Water\n\n### Finish\n1. Stir\n2. Serve";
    instructionSourceToDom(source, root);
    expect(root.querySelector("em")).toHaveTextContent("gently");
    expect(root.querySelectorAll("li")).toHaveLength(4);
    expect(instructionDomToSource(root)).toBe(source);
  });
  it("renders HTML-looking source as text", () => {
    const root = document.createElement("div");
    instructionSourceToDom("<img src=x onerror=alert(1)>", root);
    expect(root.querySelector("img")).toBeNull();
    expect(instructionDomToSource(root)).toContain("<img");
  });
});

describe("clean instruction paste", () => {
  it("keeps an inline clipboard fragment on a single line", () => {
    const root = document.createElement("div");
    root.innerHTML = cleanInstructionPaste(
      "Mix <b>rice</b> <i>gently</i>.",
      "",
    );
    expect(instructionDomToSource(root)).toBe("Mix **rice** _gently_.");
  });
  it("ignores clipboard indentation between blocks but keeps inline spacing", () => {
    const root = document.createElement("div");
    root.innerHTML = cleanInstructionPaste(
      "<div>\n  <p>Mix <b>rice</b> <i>gently</i></p>\n  <ul>\n    <li>Serve</li>\n  </ul>\n</div>",
      "",
    );
    expect(instructionDomToSource(root)).toBe("Mix **rice** _gently_\n- Serve");
  });
  it("keeps browser and Word paragraph structure and supported emphasis only", () => {
    const cleaned = cleanInstructionPaste(
      '<div class="WordSection1"><h2 style="color:red">Prepare</h2><p class="MsoNormal"><span style="font-family:Calibri">Wash <b style="color:blue">rice</b> and <i>drain</i>.</span></p><p><br></p><h3>Cook</h3><div>Boil<br>gently</div></div>',
      "",
    );
    const root = document.createElement("div");
    root.innerHTML = cleaned;
    expect(instructionDomToSource(root)).toBe(
      "## Prepare\nWash **rice** and _drain_.\n\n### Cook\nBoil\ngently",
    );
    expect(root.querySelectorAll("[style], [class], span, b, i")).toHaveLength(
      0,
    );
  });

  it("flattens list wrappers without losing paragraph or nested item boundaries", () => {
    const root = document.createElement("div");
    root.innerHTML = cleanInstructionPaste(
      '<section><ol start="4"><li><p>Mix <strong>well</strong></p><p>Rest</p><ul><li>Cover</li></ul></li><li><div>Serve</div></li></ol><ul><li>Enjoy</li></ul></section>',
      "",
    );
    expect(instructionDomToSource(root)).toBe(
      "1. Mix **well**\n2. Rest\n3. Cover\n4. Serve\n- Enjoy",
    );
    expect(root.querySelector("li li")).toBeNull();
    const source = instructionDomToSource(root);
    instructionSourceToDom(source, root);
    expect(instructionDomToSource(root)).toBe(source);
  });

  it("discards executable and resource elements and all attributes, retaining link text", () => {
    const root = document.createElement("div");
    root.innerHTML = cleanInstructionPaste(
      '<p onclick="alert(1)">Safe <a href="javascript:alert(1)">link</a><img src="https://evil.invalid/a" onerror="alert(1)"><script>alert(1)</script><style>body{color:red}</style><iframe src="https://evil.invalid"></iframe><svg><text>unsafe</text></svg><object data="x">unsafe</object><input autofocus><video src="x">unsafe</video><template>unsafe</template></p>',
      "",
    );
    expect(root.innerHTML).toBe("<p>Safe link</p>");
  });

  it("escapes plain text and preserves its newlines without interpreting source syntax", () => {
    const root = document.createElement("div");
    root.innerHTML = cleanInstructionPaste(
      "",
      "<img src=x onerror=alert(1)>\r\n**literal**\n\nLast & first",
    );
    expect(root.querySelector("img, strong")).toBeNull();
    expect(instructionDomToSource(root)).toBe(
      "<img src=x onerror=alert(1)>\n**literal**\n\nLast & first",
    );
  });
});
