# Projects and chats

Keep several projects open, find an old chat, and run chats side by side.

## Several projects

Each open folder is a tab at the top left. Choose **+** to open another. Agents in the other projects keep working while you look at one.

| Sign on a tab | Meaning |
| --- | --- |
| Orange dot | An agent waits for your answer |
| Blue dot | An agent is working |
| Green check | The last command or check in the open chat passed |
| Red mark | It failed, or you refused it |

The button with four squares shows all projects at once. Close one there with **×**: its files and chats stay.

After a restart, Studio opens the same projects and chats again.

## Find and organize chats

Open **Sessions** on the left. A chat is named from what you asked.

| To… | Do this |
| --- | --- |
| Start a chat | **New** in the top bar |
| Find one | Type part of its name in **Search sessions** |
| Rename it | Double-click its name |
| Put it away | **More** (`…`) → **Archive**. It moves to the end of the list |
| Remove it | **More** (`…`) → **Delete**. Your project's files stay |

The bell turns on notifications, so you hear when an agent finishes or needs you.

## Chat without a project

With no folder open, just type. With one open, choose **+**, then **Start without a project**.

These chats are under the **Conversations** tab. Files the agent makes go to a private folder, one for each chat. To keep working on them as a project, open **Sessions** and choose **More** (`…`) → **Move to a project**.

Deleting one of these chats also deletes its files.

## Two chats at once on the same files

Two agents that edit the same files get in each other's way. If the project uses Git, choose **New session in its own worktree**, the branch button at the top of **Sessions**. That chat works on its own copy. When you like the result, choose **Merge into your branch**.

For several tasks at once, [the Super-Agent](super-agent.md) does this for you.

## One chat in two windows

Open the same chat in a second window, or on a second screen, and both show the same thing as it happens. A message sent from one window appears in the other, with the agent's steps and the receipt.

- Only one turn runs at a time. While the agent works, both windows show it working, and either one can stop it.
- The agent keeps working when you close the window you wrote from, as long as another window has the chat open. It stops when the last one closes.
- One window drives: the first that opened the chat. Its messages are the ones the agent takes. The top of the chat says **1 other here · you drive** or **someone else drives**.
- To write from another window, select **Take over** there. A turn that is running goes on.
- A question from the agent, such as an approval, appears in the window that drives. After a take-over it moves to the new one.
- When the window that drives closes, nobody drives. The next window that sends a message, or selects **Take over**, does.
