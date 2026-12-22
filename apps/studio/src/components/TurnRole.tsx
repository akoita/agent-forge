import { MessageSquare, Network, type LucideIcon } from "lucide-react";
import type { SessionRole } from "../types/acp";

/** What each agent is for, in the words the chat uses everywhere (ADR-058). */
export const AGENT_ROLES: Record<SessionRole, { label: string; icon: LucideIcon; hint: string }> = {
  agent: {
    label: "Agent",
    icon: MessageSquare,
    hint: "With you, in your folder. You see each step and can undo the turn.",
  },
  supervisor: {
    label: "Super-Agent",
    icon: Network,
    hint: "For you, in parallel. Threads work in their own copies of the folder.",
  },
};

const ORDER: SessionRole[] = ["agent", "supervisor"];

interface TurnRoleSwitchProps {
  role: SessionRole;
  disabled?: boolean;
  onChange: (role: SessionRole) => void;
}

/** Who takes the next message. Switching sends nothing and moves nothing else. */
export function TurnRoleSwitch({ role, disabled = false, onChange }: TurnRoleSwitchProps) {
  return (
    <div className="role-switch" role="group" aria-label="Who takes this message">
      {ORDER.map((id) => {
        const { label, icon: Icon, hint } = AGENT_ROLES[id];
        return (
          <button
            key={id}
            type="button"
            className="role-switch-option"
            aria-label={label}
            aria-pressed={id === role}
            title={`${label}: ${hint}`}
            disabled={disabled}
            onClick={() => onChange(id)}
          >
            <Icon size={12} strokeWidth={1.8} aria-hidden="true" />
            <span className="role-switch-label">{label}</span>
          </button>
        );
      })}
    </div>
  );
}

/** Who took a turn, on its prompt. */
export function TurnRoleChip({ role }: { role: SessionRole }) {
  const { label, icon: Icon } = AGENT_ROLES[role];
  return (
    <span className={`turn-role is-${role}`}>
      <Icon size={12} strokeWidth={1.8} aria-hidden="true" />
      {label}
    </span>
  );
}
