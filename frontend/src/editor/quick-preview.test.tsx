import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { QuickFood } from "./quick-food";
vi.mock("../api", () => ({ jsonRequest: vi.fn() }));
afterEach(() => vi.unstubAllGlobals());
const bitmap = () => ({ width: 100, height: 100, close: vi.fn() });
it("previews selected labels through CSP-allowed data URLs", async () => {
  vi.stubGlobal("createImageBitmap", vi.fn().mockResolvedValue(bitmap()));
  render(<QuickFood open onClose={() => {}} onUse={() => {}} available />);
  fireEvent.click(screen.getByRole("tab", { name: "Scan label" }));
  fireEvent.change(screen.getByLabelText("Upload image"), {
    target: {
      files: [new File(["label"], "photo.jpg", { type: "image/jpeg" })],
    },
  });
  await waitFor(() =>
    expect(
      screen
        .getByRole("img", { name: "Selected nutrition label" })
        .getAttribute("src"),
    ).toMatch(/^data:image\/jpeg;base64,/),
  );
});
it("ignores a stale FileReader completion after replacing the selected photo", async () => {
  const readers: any[] = [];
  class Reader {
    onload: any = null;
    onerror: any = null;
    result = "";
    readyState = 0;
    readAsDataURL() {
      readers.push(this);
      this.readyState = 1;
    }
    abort() {
      this.readyState = 2;
    }
  }
  vi.stubGlobal("FileReader", Reader);
  vi.stubGlobal("createImageBitmap", vi.fn().mockResolvedValue(bitmap()));
  render(<QuickFood open onClose={() => {}} onUse={() => {}} available />);
  fireEvent.click(screen.getByRole("tab", { name: "Scan label" }));
  const input = screen.getByLabelText("Upload image");
  fireEvent.change(input, {
    target: { files: [new File(["old"], "old.jpg", { type: "image/jpeg" })] },
  });
  await waitFor(() => expect(readers).toHaveLength(1));
  fireEvent.change(input, {
    target: { files: [new File(["new"], "new.jpg", { type: "image/jpeg" })] },
  });
  await waitFor(() => expect(readers).toHaveLength(2));
  act(() => {
    readers[1].result = "data:image/jpeg;base64,new";
    readers[1].onload();
  });
  expect(
    screen.getByRole("img", { name: "Selected nutrition label" }),
  ).toHaveAttribute("src", "data:image/jpeg;base64,new");
  act(() => {
    readers[0].result = "data:image/jpeg;base64,old";
    readers[0].onload();
  });
  expect(
    screen.getByRole("img", { name: "Selected nutrition label" }),
  ).toHaveAttribute("src", "data:image/jpeg;base64,new");
});
it("ignores a stale image decode after a newer photo was selected", async () => {
  let finishOld: (value: any) => void = () => {};
  vi.stubGlobal(
    "createImageBitmap",
    vi
      .fn()
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            finishOld = resolve;
          }),
      )
      .mockResolvedValue(bitmap()),
  );
  render(<QuickFood open onClose={() => {}} onUse={() => {}} available />);
  fireEvent.click(screen.getByRole("tab", { name: "Scan label" }));
  const input = screen.getByLabelText("Upload image");
  fireEvent.change(input, {
    target: { files: [new File(["old"], "old.jpg", { type: "image/jpeg" })] },
  });
  fireEvent.change(input, {
    target: { files: [new File(["new"], "new.jpg", { type: "image/jpeg" })] },
  });
  await waitFor(() =>
    expect(
      screen.getByRole("img", { name: "Selected nutrition label" }),
    ).toHaveAttribute("src", "data:image/jpeg;base64,bmV3"),
  );
  await act(async () => {
    finishOld(bitmap());
  });
  expect(
    screen.getByRole("img", { name: "Selected nutrition label" }),
  ).toHaveAttribute("src", "data:image/jpeg;base64,bmV3");
});
