/** What quitting now would cost, or null when nothing is lost. */
export function quitWarning(running: number, unsaved: boolean): string | null {
  const costs: string[] = [];
  if (running === 1) costs.push("An agent is still working and will stop.");
  if (running > 1) costs.push(`${running} agents are still working and will stop.`);
  if (unsaved) costs.push("This window has unsaved files or an unsent prompt, which will be lost.");
  return costs.length > 0 ? costs.join("\n") : null;
}
