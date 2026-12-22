# ADR-056 — Studio remembers signed-in browsers

- **Status:** Accepted (2026-12-22)
- **Date:** 2026-12-22
- **Deciders:** `@akoita`
- **Tracking issue:** [#764](https://github.com/akoita/agent-forge/issues/764)

## Context

Studio's session lived in the bridge's memory for one hour. Each restart, and each hour in an open tab, sent the user back to the terminal for a new link. The link's token works once, so an open tab could not sign in again by itself.

A signed-in browser can run commands and change files, so a longer sign-in must not weaken [RFC-004](../rfcs/004-studio-web-and-electron-editor.md): `HttpOnly` and `SameSite=Strict` cookies, a CSRF token in page memory, and no secret in browser storage.

## Decision

A second, longer-lived cookie renews the one-hour session. It can do nothing else.

```mermaid
sequenceDiagram
    participant B as Browser
    participant S as Studio bridge
    participant F as studio-browsers.json (0600)
    B->>S: POST /auth/session (link token)
    S->>F: save keyed hash of a browser token
    S-->>B: session cookie (1 h) + browser cookie
    Note over S: restart, or the hour ends
    B->>S: POST /auth/session/resume (browser cookie)
    S->>F: check the hash, replace the token
    S-->>B: new session cookie + new browser cookie
```

| Rule | Reason |
| --- | --- |
| The browser cookie has `Path=/auth/session`. | Only the sign-in routes accept it. Workspace, terminal and agent routes still need a live session, and writes still need the CSRF token. |
| The file holds an HMAC-SHA-256 of the token, never the token. | A copy of the file signs nobody in. OWASP recommends a one-way verifier for this case. |
| `AGENT_FORGE_ACP_TOKEN`, when set, is the HMAC key. | Changing the token signs every browser out. |
| Each use replaces the token. The old one works until the browser presents the new one. | A copied cookie stops working once the browser moves on. A reload that drops an answer does not sign the browser out. |
| Within a minute of a replacement, the old token renews the session but gets no new cookie. | Several tabs can reconnect together. |
| A sign-in has no time limit. It ends on **Disconnect**, `--no-remember-browser` or a changed token. | The owner asked for it: a local tool should not ask again. See the trade-off below. |
| **Disconnect** ends the sign-in and every session made from it. | OWASP: no identifier of an ended session may be accepted again. |
| Only a loopback `--host` remembers browsers. | Studio speaks plain HTTP, and a lasting cookie must not cross a network. |
| Cookie names carry the port. | Cookies ignore ports, so two Studios on one computer replaced each other's cookies. |
| The preview relay drops Studio's cookies from every request. | Cookies ignore ports, so a previewed app received Studio's session. |

### Trade-off: no time limit

OWASP asks for an idle and an absolute limit, and NIST SP 800-63B-4 for a new sign-in every 30 days at AAL1. Studio departs from both on a loopback address only.

- **What a limit would buy:** it ends a copied cookie nobody noticed. Here that cookie is useful only to a program on this computer, and one that can read the browser's cookies already runs as the user and needs no cookie.
- **What limits a copy instead:** replacement on each use. If a copy is used first, the real browser is signed out, which makes the copy visible.
- **What the user must do:** lock the computer, and use **Disconnect** on a shared account.

The bridge still ends each session after one hour. The page renews it without asking.

## Consequences

- One sign-in covers restarts and updates until the user signs out. Browsers cap a cookie at 400 days, and each use starts that again.
- A page whose renewal is refused says so and stops polling.
- A program running as the user can read the browser's cookies or edit the file. The operating system account stays the boundary, as it is for saved API keys.
- Another server on `127.0.0.1` that the user opens outside the preview receives the one-hour session cookie, as before. The browser cookie reaches it only if a page requests `/auth/session` there. Turning a cookie into commands also needs access to the bridge.
- The preview relay frames HTTP/1 requests, and closes a connection it cannot frame.
- Hosted Studio needs real accounts and is not covered here.

## Alternatives considered

- **A fixed token saved on disk:** simple, but a readable credential that works from any browser and is never replaced.
- **A one-month session cookie:** every route and every port would receive the long-lived credential.
- **Previews on `localhost` instead of `127.0.0.1`:** it separates cookies, but the preview becomes a third-party frame and the previewed app's own sign-in breaks.

## Sources

- [OWASP Session Management Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html)
- [NIST SP 800-63B-4](https://pages.nist.gov/800-63-4/sp800-63b.html), AAL1 reauthentication
- [RFC 6265, section 8.5](https://www.rfc-editor.org/rfc/rfc6265#section-8.5): cookies do not provide isolation by port
