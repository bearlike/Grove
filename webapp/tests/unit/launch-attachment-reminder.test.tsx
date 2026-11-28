import { renderToStaticMarkup } from "react-dom/server";
import { expect, it } from "vitest";

import { LaunchAttachmentChips } from "@/components/grove/launch/composer-files";

// A restored draft whose file bytes were lost shows nothing: the person knows
// what they attached and re-attaches it themselves.
it("renders nothing when no staged file has bytes", () => {
  const html = renderToStaticMarkup(
    <LaunchAttachmentChips files={[]} onRemove={() => undefined} onReplace={() => undefined} />,
  );
  expect(html).toBe("");
});
