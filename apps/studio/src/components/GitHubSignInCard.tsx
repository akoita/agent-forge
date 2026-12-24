import { GitPullRequest } from "lucide-react";
import { useState, type FormEvent } from "react";
import type { GitHubSignInChoice, GitHubSignInOffer } from "../types/workspace";

interface GitHubSignInCardProps {
  /** Why a sign-in is needed. */
  detail: string;
  offer: GitHubSignInOffer;
  /** Signs in, then opens the pull request. Rejects with the reason when it cannot. */
  onSignIn: (choice: GitHubSignInChoice) => Promise<void>;
}

/** Sign in to GitHub where Open PR needed it, then carry on opening the pull request. */
export function GitHubSignInCard({ detail, offer, onSignIn }: GitHubSignInCardProps) {
  const [token, setToken] = useState("");
  const [working, setWorking] = useState(false);
  const [error, setError] = useState("");

  const signIn = async (choice: GitHubSignInChoice): Promise<void> => {
    setWorking(true);
    setError("");
    try {
      await onSignIn(choice);
    } catch (err) {
      setError(err instanceof Error ? err.message : "The sign-in did not work.");
    } finally {
      setWorking(false);
    }
  };
  const submit = (event: FormEvent): void => {
    event.preventDefault();
    const pasted = token;
    setToken("");
    void signIn({ source: "token", token: pasted });
  };

  return (
    <div className="thread-integration github-sign-in" role="group" aria-label="Sign in to GitHub">
      <GitPullRequest size={14} aria-hidden="true" />
      <div className="thread-integration-body">
        <p>
          <strong>{detail}</strong>
        </p>
        {offer.gh ? (
          <div className="github-sign-in-way">
            <p>
              The GitHub CLI is signed in on this computer. Agent Forge would keep a copy of that sign-in, with all the
              access it has, and use it to push branches and open pull requests.
            </p>
            <button
              type="button"
              className="super-btn super-btn-primary"
              disabled={working}
              onClick={() => void signIn({ source: "gh" })}
            >
              Use the GitHub CLI sign-in
            </button>
          </div>
        ) : null}
        <form className="connection-form github-sign-in-way" onSubmit={submit}>
          <p>
            {offer.gh ? "Or " : ""}
            <a href={offer.token_url} target="_blank" rel="noopener noreferrer">
              {offer.gh ? "create a token on GitHub" : "Create a token on GitHub"}
            </a>{" "}
            and paste it here. {offer.token_help}
          </p>
          <input
            type="password"
            className="token-input"
            aria-label="GitHub token"
            placeholder="Paste the token"
            value={token}
            onChange={(event) => setToken(event.target.value)}
            autoComplete="off"
            spellCheck={false}
            data-1p-ignore
            data-lpignore="true"
          />
          <div className="thread-integration-actions">
            <button
              type="submit"
              className={offer.gh ? "super-btn" : "super-btn super-btn-primary"}
              disabled={working || !token.trim()}
            >
              {working ? "Signing in…" : "Sign in and open the pull request"}
            </button>
          </div>
        </form>
        {error ? (
          <p className="connection-note is-error" role="alert">
            {error}
          </p>
        ) : null}
        <p className="github-sign-in-note">The sign-in stays on this computer. Agents can use it, but never see it, and must ask you before each change.</p>
      </div>
    </div>
  );
}
