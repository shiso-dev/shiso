import { QueryClient } from "@tanstack/react-query";
import { expect, it } from "vitest";
import { refetching } from "./background";

async function reads(answer: (n: number) => Promise<unknown>) {
  const client = new QueryClient();
  const asked: boolean[] = [];
  for (let n = 0; n < 4; n++)
    await client
      .fetchQuery({
        queryKey: ["chart"],
        queryFn: (context) => {
          asked.push(refetching(context));
          return answer(n);
        },
        retry: false,
        staleTime: 0,
      })
      .catch(() => undefined);
  return asked;
}

it("counts only the first read as the person's, also when every read fails", async () => {
  const fails = () => Promise.reject(new Error("no answer"));
  expect(await reads(() => Promise.resolve(1))).toEqual([
    false,
    true,
    true,
    true,
  ]);
  expect(await reads(fails)).toEqual([false, true, true, true]);
});
