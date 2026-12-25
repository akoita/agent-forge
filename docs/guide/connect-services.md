# Connect services

Let the agent read and write in GitHub or another service. It asks before every change.

## Connect GitHub

1. Open **Extensions** on the left, then **Connections**.
2. Choose **Connect** on the GitHub card. If it asks for a token, the card says which permissions to give it.
3. In your next message, ask for what you want: "Open an issue about this crash" or "Why did the last build fail?"

The agent works only in the GitHub repository of the open project.

One sign-in does both jobs: the agent's work on GitHub, and **Open PR** on a finished thread. If you signed in from **Open PR** first, **Connect** does not ask for a token again.

## Approve what it sends

Before each change, Studio shows everything that would be sent. Read it, then choose **Send** or **Don't send**. No access level skips this.

If the text contains private details of your computer, such as your home folder or a secret, the agent must rewrite it first. Anything left is marked for you to decide.

## Connect something else

Choose **Connect something else** in the same list. You can add:

- a service with an **MCP server**, a standard way for agents to use a service. Its documentation gives the address or the command.
- a **command-line tool** already signed in on your computer.

You choose which actions only read and may run at once. All others ask. Connect only services and programs you trust: a program runs on your computer, outside the sandbox.

## Disconnect

On the service's card, choose **Remove**. Its sign-in is deleted from your computer. For GitHub, **Open PR** then asks you to sign in again. Also delete the token on the service's own website.

[Connections in detail](../features/connections.md) covers the terminal commands, limits and error messages.
