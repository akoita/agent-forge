# Your first task

In 10 minutes, you ask the agent for a change, see what it did, and keep it or undo it. You need Studio open with a model that is ready ([install](install.md)).

## 1. Open a folder

Choose **Open folder**, or **+** in the top bar when a project is already open. Pick a folder and choose **Open**. The agent works only inside that folder.

Start with a small project you know, or a copy. For an empty start, type a name under **New folder** and choose **Create and open**.

On Windows, the folders shown are the ones in Ubuntu. Your Windows drive is under `/mnt/c`, but the agent's sandbox does not start there: keep projects in your Ubuntu home.

No folder to open? You can also just chat. See [chats without a project](projects-and-chats.md#chat-without-a-project).

## 2. Know the window

![Studio with a project open](images/studio-window.png)

| Where | What |
| --- | --- |
| Middle | The chat, with the prompt box below. |
| Left | **Chat**, then **Sessions**, **Files**, **Memory** and **Extensions**. **Expand** shows their names. **Help** and **Settings** are at the bottom. |
| Top left | Your projects, and the branch if the folder uses Git. |
| Top right | Search for any action, then **Changes**, **Terminal** and the wider editor. |

## 3. Ask

Type what you want and press **Enter**. For example:

> Explain what this project does and how to run it.

Then ask for a change, and say how to check it:

> The health check should return 200 with status "ok". Fix it, then run the tests.

The agent's steps appear as it works: files it reads, edits it makes, commands it runs. Click a line to see its details. **Stop** or `Esc` ends the turn at once, with the command it is running. Files already changed stay changed, and you can [take them back](review-and-undo.md#go-back).

If it asks for permission, read the command and choose **Allow once** or **Reject**. [Stay in control](stay-in-control.md) explains each choice.

No key yet? **Try a dry run**, under the example cards, shows a turn with a pretend model. It costs nothing and changes nothing, but needs the sandbox.

## 4. Check the result

![The finished turn with its receipt on the left, and the change to review on the right](images/review-changes.png)

1. Read the **Turn receipt**. It lists the files changed, the commands run and the cost. It is recorded from what happened, not written by the model.
2. Choose **Changes** at the top right. Removed lines are red, added lines are green.
3. Choose **Accept** for what you like and **Reject** for what you do not. **Reject** puts the old lines back.

After a turn that changed files, the mark at the top right says **Unchecked**. That is normal for a chat with the Agent: it means nobody but the agent itself checked the work. Look at **Commands run** in the receipt: here the tests ran and say `ok`.

## 5. Change your mind

Move the mouse over your message and choose **Rewind → Rewind files and conversation**. Your files go back to how they were, and your message returns to the prompt box so you can change it.

## Next

- [Ask and steer](ask-and-steer.md): get better results.
- [The Super-Agent](super-agent.md): hand over several tasks at once.
- [Review and undo](review-and-undo.md): every way to check and go back.
