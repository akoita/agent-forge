/** The project's public pages. */
const PROJECT = "https://github.com/akoita/agent-forge";

export const LINKS = {
  project: PROJECT,
  guide: `${PROJECT}/blob/main/docs/features/studio-agent-workflow.md`,
  releases: `${PROJECT}/releases`,
  report: `${PROJECT}/issues/new?template=bug_report.md`,
  license: `${PROJECT}/blob/main/LICENSE`,
  stitch: "https://stitch.google.com",
};

/** Open a page in a new tab; the desktop app sends it to the system's browser. */
export function openLink(url: string): void {
  window.open(url, "_blank", "noopener,noreferrer");
}
