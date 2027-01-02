# Install Agent Forge

At the end of this page, Studio is open and its model is ready. You need a Windows, Mac or Linux computer and an internet connection.

1. [Install the Studio app](#1-install-the-studio-app)
2. [Prepare the sandbox](#2-prepare-the-sandbox)
3. [Add a key](#3-add-a-key)

Prefer a terminal, or have a computer the app does not support? Go to [Install without the app](#install-without-the-app).

## 1. Install the Studio app

Download the file for your computer from the [latest release](https://github.com/akoita/agent-forge/releases/latest), under **Assets**.

| Computer | File ending in | What to do |
| --- | --- | --- |
| Windows 10 or 11 (Intel or AMD) | `.exe` | First [set up WSL](#windows-set-up-wsl-first), then open the file. |
| Mac with Apple silicon (M1 or newer) | `.dmg` | Open it and drag the app to **Applications**. |
| Ubuntu or Debian (Intel or AMD) | `.deb` | In a terminal, in the download folder: `sudo apt update && sudo apt install ./agent-forge-studio-*.deb` |

Your computer warns you the first time, because the app is not signed with a paid certificate:

- **Windows:** choose **More info**, then **Run anyway**.
- **Mac:** open the app and close the warning. Then choose **Open Anyway** in **System Settings → Privacy & Security**.

Open **Agent Forge Studio**. After a moment you see a prompt box. The first start on Windows takes longer.

### Windows: set up WSL first

WSL is the part of Windows that runs Linux programs. The agent works inside it.

1. Open **PowerShell** as administrator and run `wsl --install`.
2. Restart the computer.
3. Open **Ubuntu** from the Start menu and choose a user name and password. Remember the password: you need it in the next step.

## 2. Prepare the sandbox

The agent runs commands in a sandbox, so they cannot touch the rest of your computer. Without one, it does not run.

| Computer | What to do |
| --- | --- |
| Mac | Nothing. macOS has one built in. |
| Windows | Open **Ubuntu** from the Start menu and run `sudo apt update && sudo apt install bubblewrap` |
| Ubuntu or Debian | In a terminal: `sudo apt update && sudo apt install bubblewrap` |

On Ubuntu 23.10 or newer, not in WSL, Ubuntu blocks this sandbox until you allow it once. [Follow these steps](../getting-started.md#bubblewrap-fails-on-ubuntu), or install Docker instead.

The sandbox uses the tools on your computer. If your project needs Node.js or Java, install it there. On Windows, install it in Ubuntu.

## 3. Add a key

A key connects Agent Forge to an AI company. You need one.

| Company | Get a key | Good to know |
| --- | --- | --- |
| Google | [aistudio.google.com/apikey](https://aistudio.google.com/apikey) | Has a free key with a daily limit. The easiest start. |
| Anthropic (Claude) | [platform.claude.com](https://platform.claude.com) | Paid |
| OpenAI (GPT) | [platform.openai.com/api-keys](https://platform.openai.com/api-keys) | Paid |

Mistral, DeepSeek, Moonshot (Kimi) and OpenRouter keys work too. A ChatGPT or Claude subscription is not a key.

1. Choose **Add key** above the prompt box, or **Settings → API keys…** at the bottom left. **Get a key** beside each company opens the page that gives you one.
2. Paste the key and choose **Save**. Studio tests it first, and does not save one the company rejects.
3. Choose **Done**.

![The API keys window, with a field to paste a Google Gemini key](images/api-keys.png)

If your key is not for the model shown under the prompt box, choose the model's name and pick one from your company. The dot beside it turns green when the model answers.

**You are ready.** Go to [your first task](first-task.md).

## Update

When a new version is out, **Update to** and its number show at the top right. Choose it and keep working: the app waits until the agent is done and your files are saved. Your projects and chats come back afterwards. On a Mac, you then drag the new app to **Applications** yourself.

If the button never shows, download the new file and install it over the old one.

## Remove

Uninstall the app like any other. Your chats, keys and settings stay in the `.agent-forge` folder of your home folder, on Windows in Ubuntu's home. Delete that folder too if you want nothing left.

## Install without the app

This gives you the `agent-forge` command and Studio in your browser. You need Linux, a Mac, or Ubuntu in WSL, with Python 3.11 or newer and Git. On Ubuntu and Debian: `sudo apt install python3-venv git`. Prepare the sandbox as [above](#2-prepare-the-sandbox) first.

1. Find the newest version number on the [releases page](https://github.com/akoita/agent-forge/releases/latest), such as `0.24.0`.
2. Run these lines with that number:

   ```bash
   python3 -m venv ~/agent-forge-env
   source ~/agent-forge-env/bin/activate
   VERSION=0.24.0
   pip install "agent-forge[service] @ https://github.com/akoita/agent-forge/releases/download/v$VERSION/agent_forge-$VERSION-py3-none-any.whl"
   ```

3. Check your computer:

   ```bash
   agent-forge doctor
   ```

   Every line should start with `✓`. A line with `✗` says how to fix it. A missing model key is fine if you add it in Studio.

4. Open Studio in your browser with `agent-forge studio`, or [use the terminal](terminal.md).

In each new terminal, run `source ~/agent-forge-env/bin/activate` before `agent-forge`. To update, run step 2 again with the new number.
