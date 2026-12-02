import type { NetworkStatus } from "../types/acp";
import { networkModeLabel } from "../utils/network";

interface NetworkStatusLineProps {
  network: NetworkStatus;
  onTurnOff?: () => void;
}

/**
 * One line above the prompt box while the sandbox network is open: what it
 * reaches, how many requests went through, what was refused, and a way to
 * close it. Hidden when the network is off, which is the default.
 */
export function NetworkStatusLine({ network, onTurnOff }: NetworkStatusLineProps) {
  const hosts = network.hosts.join(", ");
  const blocked = network.blocked.length;
  return (
    <div className={`network-line network-${network.mode}`} role="status" aria-label="Sandbox network">
      <span className="network-dot" aria-hidden="true" />
      <span className="network-mode">Network: {networkModeLabel(network.mode)}</span>
      {hosts ? (
        <span className="network-hosts" title={hosts}>
          {hosts}
        </span>
      ) : null}
      <span className="network-count">
        {network.requests} {network.requests === 1 ? "request" : "requests"}
        {blocked ? (
          <span className="network-blocked" title={network.blocked.join(", ")}>
            {" "}
            · {blocked} blocked
          </span>
        ) : null}
      </span>
      {network.grantedBy ? (
        <span className="network-granted" title={network.grantedBy}>
          Allowed without asking
        </span>
      ) : null}
      {onTurnOff && network.mode !== "legacy-open" ? (
        <button type="button" className="btn-secondary network-off" onClick={onTurnOff}>
          Turn off
        </button>
      ) : null}
    </div>
  );
}
