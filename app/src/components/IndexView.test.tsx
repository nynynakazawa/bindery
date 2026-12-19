import { renderToStaticMarkup } from "react-dom/server";
import { expect, it } from "vitest";
import { IndexView } from "./IndexView";

it("reserves at least 220px for the title and allows long paths to be ellipsized", () => {
  const path = "long/directory/names/for/indexed/notes/note.md";
  const output = renderToStaticMarkup(<IndexView open={() => {}} source={{
    data: {
      notes: [{ path, title: "A note with a long title", tags: [], updated_at: "2026-12-19T09:30:00Z",
        passages: 3, embedded: 2, lease: null }],
    },
    loading: false, refresh: async () => {},
  }} />);

  const cols = /<colgroup>(.*?)<\/colgroup>/u.exec(output)?.[1] ?? "";
  expect(cols).toMatch(/^<col\/><col style="width:\d+px"\/>/u);
  const fixedWidths = Array.from(cols.matchAll(/width:(\d+)px/gu), ([, width]) => Number(width));
  const minWidth = Number(/min-width:(\d+)px;table-layout:fixed/u.exec(output)?.[1]);
  const titleWidth = minWidth - fixedWidths.reduce((sum, width) => sum + width, 0);
  expect(fixedWidths).toHaveLength(5);
  expect(titleWidth).toBeGreaterThanOrEqual(220);
  expect(titleWidth).toBeGreaterThan(Math.max(...fixedWidths));
  expect(output).toContain("2 / 3");
  expect(output).toContain(`<span class="mono ellipsis" title="${path}">${path}</span>`);
});
