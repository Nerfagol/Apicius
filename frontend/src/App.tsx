import { lazy, Suspense, useEffect, useState } from "react";
import {
  BookOpen,
  Carrot,
  Home,
  LogOut,
  Menu,
  Settings,
  X,
} from "lucide-react";
import { requestPage, setDocument } from "./api";
import type { PageDocument } from "./types";
import { Button, Field, Form, Input, Notice } from "./ui";
const Recipes = lazy(() => import("./pages/recipes"));
const Editor = lazy(() => import("./pages/editor"));
const Foods = lazy(() => import("./pages/foods"));
const Admin = lazy(() => import("./pages/admin"));
const Resolver = lazy(() => import("./pages/resolver"));
export function Login({ document }: { document: PageDocument }) {
  return (
    <main className="login-layout">
      <div className="login-brand">
        <BookOpen size={26} />
        <span>Family KBJU</span>
      </div>
      <section className="login-panel">
        <h1>Open your recipe collection</h1>
        <p className="muted">
          Send /login to your Telegram bot, then enter the one-time code below.
        </p>
        {new URLSearchParams(window.location.search).get("magic") ===
          "expired" && (
          <Notice tone="error">
            That Telegram login link expired or was already used. Request a new
            link or enter a code.
          </Notice>
        )}
        {document.data.error && (
          <Notice tone="error">{document.data.error}</Notice>
        )}
        <Form action="/login">
          <input
            type="hidden"
            name="next"
            value={document.data.next_path || "/"}
          />
          <Field label="Login code">
            <Input
              name="code"
              inputMode="numeric"
              autoComplete="one-time-code"
              pattern="[0-9]{6}"
              maxLength={6}
              placeholder="Six-digit code"
              required
              autoFocus
            />
          </Field>
          <Button type="submit">Continue</Button>
        </Form>
      </section>
    </main>
  );
}
function Page({ document }: { document: PageDocument }) {
  const page = document.page;
  if (
    page === "recipe_new" ||
    (page === "version_detail" && document.data.edit_mode)
  )
    return <Editor document={document} />;
  if (page === "foods" || page === "food_detail")
    return <Foods document={document} />;
  if (page.startsWith("admin_")) return <Admin document={document} />;
  if (page === "telegram_food_resolver")
    return <Resolver document={document} />;
  if (
    ["dashboard", "recipes", "recipe_detail", "version_detail"].includes(page)
  )
    return <Recipes document={document} />;
  return (
    <Notice tone="error">
      This page is unavailable. <a href="/">Return home</a>.
    </Notice>
  );
}
function Shell({ document }: { document: PageDocument }) {
  const [menu, setMenu] = useState(false);
  const path = window.location.pathname;
  const editor =
    document.page === "recipe_new" ||
    (document.page === "version_detail" && document.data.edit_mode);
  useEffect(() => {
    window.document.body.classList.toggle("react-recipe-editor", editor);
    return () => window.document.body.classList.remove("react-recipe-editor");
  }, [editor]);
  const isActive = (href: string) =>
    href === "/"
      ? path === "/"
      : href === "/recipes"
        ? path.startsWith("/recipes") || path.startsWith("/versions/")
        : path.startsWith(href);
  const links = [
    { href: "/", label: "Home", icon: Home },
    { href: "/recipes", label: "Recipes", icon: BookOpen },
    { href: "/foods", label: "Foods", icon: Carrot },
  ];
  return (
    <>
      <a className="skip-link" href="#main-content">
        Skip to content
      </a>
      <header className="app-header">
        <a className="brand" href="/">
          <BookOpen size={25} />
          <span>Family KBJU</span>
        </a>
        <nav className="desktop-nav" aria-label="Main navigation">
          {links.map(({ href, label, icon: Icon }) => (
            <a
              key={href}
              href={href}
              aria-current={isActive(href) ? "page" : undefined}
            >
              <Icon size={18} />
              {label}
            </a>
          ))}
        </nav>
        <div className="header-account">
          <span className="muted">
            {document.user?.display_name} <small>· {document.user?.role}</small>
          </span>
          <Button
            size="icon"
            variant="ghost"
            aria-label="Open account menu"
            onClick={() => setMenu(!menu)}
          >
            {menu ? <X size={20} /> : <Menu size={20} />}
          </Button>
        </div>
        {menu && (
          <div className="account-menu">
            <strong>{document.user?.display_name}</strong>
            <p className="muted">{document.user?.role}</p>
            {document.user?.role === "admin" && (
              <nav aria-label="Administration">
                <a href="/admin/users">Users</a>
                <a href="/admin/integrations">
                  <Settings size={16} />
                  Integrations
                </a>
                <a href="/admin/food-reviews">Food integrity reviews</a>
              </nav>
            )}
            <Form action="/logout">
              <Button type="submit" variant="ghost">
                <LogOut size={16} />
                Sign out
              </Button>
            </Form>
          </div>
        )}
      </header>
      <main
        className={`app-main ${editor ? "editor-main" : ""}`}
        id="main-content"
        tabIndex={-1}
      >
        <QueryNotices />
        <Suspense
          fallback={
            <div role="status" className="loading">
              Opening page…
            </div>
          }
        >
          <Page document={document} />
        </Suspense>
      </main>
      <nav className="mobile-nav" aria-label="Main navigation">
        {links.map(({ href, label, icon: Icon }) => (
          <a
            key={href}
            href={href}
            aria-current={isActive(href) ? "page" : undefined}
          >
            <Icon size={20} />
            {label}
          </a>
        ))}
      </nav>
    </>
  );
}
function QueryNotices() {
  const p = new URLSearchParams(window.location.search);
  const messages: Array<[string, string]> = [];
  for (const [key, label] of [
    ["telegram_sync_error", "Telegram"],
    ["fatsecret_sync_error", "FatSecret"],
    ["fatsecret_diary_error", "FatSecret diary"],
  ] as const)
    if (p.get(key)) messages.push(["error", `${label}: ${p.get(key)}`]);
  if (p.get("telegram_sync"))
    messages.push([
      "success",
      `Telegram publication ${p.get("telegram_sync")}.`,
    ]);
  if (p.get("fatsecret_sync"))
    messages.push(["success", "FatSecret export is current."]);
  if (p.get("fatsecret_diary"))
    messages.push(["success", "Added 100 g to your FatSecret diary."]);
  if (p.get("recipe_saved")) messages.push(["success", "Recipe saved."]);
  return (
    <>
      {messages.map(([tone, text], i) => (
        <Notice key={i} tone={tone}>
          {text}
        </Notice>
      ))}
    </>
  );
}
export default function App() {
  const [document, update] = useState<PageDocument | null>(null),
    [error, setError] = useState("");
  useEffect(() => {
    let mounted = true;
    requestPage()
      .then((value) => mounted && update(value))
      .catch((e) => mounted && setError(e.message));
    const handler = (event: Event) => {
      const value = (event as CustomEvent<PageDocument>).detail;
      setDocument(value);
      update(value);
      window.scrollTo({ top: 0 });
    };
    window.addEventListener("kbju:page", handler);
    return () => {
      mounted = false;
      window.removeEventListener("kbju:page", handler);
    };
  }, []);
  if (error)
    return (
      <main className="app-main">
        <h1>Could not open this page</h1>
        <Notice tone="error">{error}</Notice>
        <Button onClick={() => window.location.reload()}>Try again</Button>
        <a className="button button-outline" href="/">
          Home
        </a>
      </main>
    );
  if (!document)
    return (
      <main className="app-main">
        <p role="status">Opening your recipe collection…</p>
      </main>
    );
  return document.page === "login" ? (
    <Login document={document} />
  ) : (
    <Shell document={document} />
  );
}
