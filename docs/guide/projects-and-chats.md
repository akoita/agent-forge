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
- A question from the agent, such as an approval, appears in every window that may answer it. The first answer settles it, and the card leaves the other windows.
- When the window that drives closes, nobody drives. The next window that sends a message, or selects **Take over**, does.

## Invite someone to a chat

You can let another person watch your chats, or work in them with you, from their own browser. Sharing is off until you turn it on.

**Before you start:** the other person must be able to reach your Studio. On the same computer the address is the one in your browser. From another computer, put an HTTPS proxy or tunnel in front of Studio; an invite does not work over plain HTTP.

1. Add this to `~/.agent-forge/config.toml`, then restart Studio. Set `behind_tls_proxy = true` too when an HTTPS proxy sits in front.

   ```toml
   [multiplayer]
   enabled = true
   ```

2. Make an invite in a terminal. Use `--url` when the person reaches Studio at another address, and start Studio with `--allowed-origin` set to that address.

   ```bash
   agent-forge share --name Ben --role collaborator
   ```

3. Send the link it prints over a private channel. It works once, for seven days. Whoever opens it first becomes that person.

The person lands in your newest chat. The top of the chat shows how many others are here; hover it to see their names and roles.

| Role | Can | Cannot |
| --- | --- | --- |
| Viewer (the default) | Read the chat, the files and the changes. Stop a running turn | Send a message, take over, answer the agent, change a file |
| Collaborator | All of that, plus take over, send messages, answer an approval once, accept or reject changes, edit files, [answer and assign items in **Needs you**](super-agent.md#share-the-queue-with-a-team) | Open the terminal, start a chat, start Super-Agent turns or threads, change the access level, keys, connections or settings, choose **Always allow** |

- **They can read every file of your open projects**, also files such as `.env`, and the chats of those projects. Chats of other folders stay closed to them. Share only what you would show them.
- **A collaborator's limit is about approvals.** They can still edit a file of an open project directly, with no approval.
- A collaborator who drives answers the agent's approvals, so they can let a command run on your computer. Invite as a viewer when in doubt.
- **Each person has a limit.** `--ceiling review` lets a collaborator approve only steps that stay inside the project folder; `boundary` (the default), `auto` and `full` let them answer every other approval. Only you decide about editor settings and Git hooks, because your computer may run them; while you are away, new ones are held for you. A turn they drive runs at the chat's access level or their limit, whichever is more careful.
- **An approval goes to everyone whose limit covers it**, you included. The first answer settles it, and the turn receipt names who gave it.
- **Some approvals can need two people.** List their kinds under `two_person` in `[multiplayer]`, for example `two_person = ["git_push"]`. Then two different people must approve, neither of them the one who sent the message, and one refusal stops it. With too few people in the chat, the action is refused. Such an action is asked every time: no access level and no earlier **Always allow** lets it through.
- To see who you let in: `agent-forge share list`. To end someone's access at once: `agent-forge share remove Ben`. Their open windows are cut off and a turn they started stops.
- To stop a viewer from stopping turns, set `viewer_can_stop = false` under `[multiplayer]`.

If the link shows **This invite is not valid**, it was used, removed or expired: make a new one. If it shows **Sharing is turned off**, do step 1. To turn sharing off again, set `enabled = false`: it applies within seconds, with no restart.
