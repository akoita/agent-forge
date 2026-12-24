# User guide

Agent Forge gives you an AI agent that works on the files in a folder you choose. You say what you want in plain words. The agent reads the code, changes it, runs commands to test it, and shows you what it did.

You use it in **Studio**, an app with a chat and an editor, or in a **terminal**. Both share the same agent, chats and settings, so you can switch at any time.

![Studio with a project open: views on the left, the chat in the middle and the prompt box below](images/studio-window.png)

## Start here

1. [Install it](install.md): about 10 minutes, with a key from an AI company.
2. [Do your first task](first-task.md): ask for a change, check it, keep it or undo it.

## Find what you need

| I want to… | Read |
| --- | --- |
| Get better results from what I ask | [Ask and steer](ask-and-steer.md) |
| See what changed, and undo it | [Review and undo](review-and-undo.md) |
| Decide what the agent may do alone | [Stay in control](stay-in-control.md) |
| Work on several projects or keep several chats | [Projects and chats](projects-and-chats.md) |
| Hand over several tasks at once | [The Super-Agent](super-agent.md) |
| Let the agent use GitHub or another service | [Connect services](connect-services.md) |
| Work without leaving my terminal | [Use the terminal](terminal.md) |
| Fix something that does not work | [Troubleshooting](troubleshooting.md) |

In Studio, **Help → User guide** opens this page.

## What it costs

Agent Forge is free. The AI model is not always: each company charges your key for what you use. Studio shows the estimated cost of every answer, and a small fix on a cheap model often costs less than a cent. Google's free key is enough to try it, within a daily limit.

## What leaves your computer

- **Sent to the AI company you chose:** your messages, and the files and command results the agent reads to do the work.
- **Kept on your computer:** your chats, keys and settings. Keys are never shown to the model.

Do not open a folder whose content you may not share with that company.

## Words used in this guide

| Word | Meaning |
| --- | --- |
| Model | The AI that does the thinking, such as Claude, GPT or Gemini. You choose it. |
| API key | A secret code from the model's company that lets Agent Forge use it on your account. |
| Project | A folder you opened. |
| Session | One conversation. A project can have many. |
| Turn | One message from you, and everything the agent does to answer it. |
| Receipt | The summary at the end of a turn: files changed, commands run, cost. |
| Sandbox | The closed space where the agent's commands run, so they cannot touch the rest of your computer. |
| Check | A command that proves the work is right, such as your tests. |

Agent Forge is alpha software: it changes often and can fail. Keep your work in Git or a backup.

Setting up a server, building an app on Agent Forge, or looking for every option? See the [full documentation](../README.md).
