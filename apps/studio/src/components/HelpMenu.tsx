import { CircleHelp } from "lucide-react";
import type { StudioAction } from "../utils/actions";
import { MenuActions, RailMenu } from "./RailMenu";

const LEARN = [
  { id: "help.guide", label: "Studio guide" },
  { id: "help.shortcuts", label: "Keyboard shortcuts" },
  { id: "help.news", label: "What's new" },
  { id: "help.report", label: "Report a problem" },
];
const ABOUT = [{ id: "help.about", label: "About Agent Forge Studio" }];

/** Where to learn Studio, get help, and see which version runs. */
export function HelpMenu({ actions, expanded }: { actions: Map<string, StudioAction>; expanded: boolean }) {
  return (
    <RailMenu label="Help" icon={CircleHelp} title="Guide, shortcuts, version" expanded={expanded}>
      {(close) => (
        <>
          <MenuActions items={LEARN} actions={actions} onPick={close} />
          <div className="settings-menu-divider" />
          <MenuActions items={ABOUT} actions={actions} onPick={close} />
        </>
      )}
    </RailMenu>
  );
}
