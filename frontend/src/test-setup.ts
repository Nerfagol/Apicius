import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach, vi } from "vitest";
afterEach(cleanup);

// jsdom has no scrolling implementation; browser checks exercise actual positions.
window.scrollTo = vi.fn();
