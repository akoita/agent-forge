# Super-Agent web access and images

This page is for Studio users who want the Super-Agent to read an image, a file mention or a web page. The Super-Agent itself is covered in [Super-Agent in Studio](studio-super-agent.md).

The Super-Agent runs on your machine, so it knows the folder's full path and tells you when you ask. Its instructions are rebuilt on every turn, so a chat you started earlier also picks up the path, the access level and the web tools you have now.

- **Images.** Paste, drop or attach an image in the Super-Agent prompt, as in the Agent panel. The model must read images. Thread message boxes take text only.
- **Context.** `@` in the prompt adds files and other context, as in the Agent panel.
- **Web.** Set the access chip to **Full access** to let the Super-Agent read the web. At every other level it has no web tools and says so.

| Tool | Available when | Reaches |
| --- | --- | --- |
| `web_fetch` | Full access | Any public host, ports 80 and 443, `GET` only |
| `web_search` | Full access, unless `[web] search_provider = "none"` | DuckDuckGo with no key, or the provider you set |

Requests leave through the host-side egress proxy, which refuses private, loopback and metadata addresses. Fetched text is marked as untrusted data. Threads never get web tools. See [Configuration](../configuration.md#agent-sandbox-and-queue) for `[web]` and [ADR-046](../adr/046-result-files-and-gated-web-tools.md) for the design.

Search works with no setup: an unset `search_provider` uses DuckDuckGo's HTML results page, which needs no key. DuckDuckGo may refuse automated searches when they come too often. For steadier search, use Brave: add this to `agent-forge.toml` and export `BRAVE_SEARCH_API_KEY` before starting Studio.

```toml
[web]
search_provider = "brave"     # or "searxng" with search_url; "none" turns search off
```

## When it fails

| You see | Cause | Fix |
| --- | --- | --- |
| "does not accept images" on the turn | The chosen model cannot read images | Pick a vision model on the model chip |
| The Super-Agent says it has no web access | The access chip is not **Full access** | Switch the chip to **Full access** |
| It can fetch but not search | `[web] search_provider = "none"` | Remove that line and restart Studio |
| "DuckDuckGo refused the search" | DuckDuckGo answered with a bot check | Wait a minute, or set `search_provider = "brave"` or `"searxng"` |
| A fetch answers HTTP 403 from the proxy | The address is private, loopback or metadata | None: these stay blocked |
