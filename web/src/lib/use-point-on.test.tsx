import { expect, it, vi } from "vitest";
import { renderHook } from "@testing-library/react";
import { usePointOn } from "./use-point-on";

const navigate = vi.fn();
const router = { history: { location: { pathname: "/environments/5" } } };
const page = { pathname: "/environments/5", hash: "tab=operations", state: {} };
vi.mock("@tanstack/react-router", () => ({
  useNavigate: () => navigate,
  useRouter: () => router,
}));
vi.mock("./use-page-location", () => ({ usePageLocation: () => page }));

it("points on to the page a record lives in", () => {
  renderHook(() => usePointOn("/projects/1?view=workspace&child=5"));
  expect(navigate).toHaveBeenCalledOnce();
  expect(navigate.mock.calls[0][0]).toMatchObject({
    to: "/projects/1",
    hash: "tab=operations",
    replace: true,
  });
});

it("does not take back a person who has already gone elsewhere", () => {
  navigate.mockClear();
  router.history.location.pathname = "/clients";
  renderHook(() => usePointOn("/projects/1?view=workspace&child=5"));
  expect(navigate).not.toHaveBeenCalled();
});
