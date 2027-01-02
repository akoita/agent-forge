# Ask and steer

Get closer to what you want on the first try, and correct the agent while it works.

## Write a good request

Say what you want, where, and how to know it is done.

| Instead of | Write |
| --- | --- |
| Fix the login | After a wrong password, the login page stays blank. Show "Wrong password" instead. Add a test and run it. |
| Improve the tests | Add tests for empty and negative amounts in `cart.py`. Run them. |
| Make it faster | The product list takes 4 seconds. Find out why and tell me before you change anything. |

- Ask for one thing at a time. For several, use [the Super-Agent](super-agent.md).
- Name the command that checks the work, such as `npm test`.
- Follow up in the same chat. The agent remembers what you said. For an unrelated task, choose **New**.

## Show, don't describe

Type `@` in the prompt box, then pick what the agent should look at: a file, a folder, a function, the text you selected in the editor, or the terminal's output.

For a picture, paste it, drop it on the prompt box, or use the paper clip. The model must be able to read images. Most can.

In the editor, select lines and press `Ctrl+I` (`Cmd+I` on a Mac) to have just those lines changed. Right-click for **Explain this**, **Fix this** and **Write a test for this**.

## Plan first

For a bigger change, agree on the steps before anything is touched.

![A plan with two steps, each with the command that checks it](images/plan.png)

1. Under the prompt box, open the last button (**2 more**) and set **Mode** to **Plan**.
2. Ask for the change. The agent reads your files but cannot edit them or run commands.
3. Comment on a step with its speech bubble, or change the steps with the pencil.
4. Choose **Carry out the plan**. Each step shows whether its check passed.

**Ask / Read-Only** in the same list lets the agent answer questions and change nothing.

## Start from an idea

You have an idea and no plan yet? An optional skill turns it into one. Install it once, in the terminal of your project's folder (it needs [Node.js](https://nodejs.org)):

```bash
npx skills add akoita/agent-toolkit --skill product-file -a universal
```

Then start a new chat and describe your idea in your own words:

> /product-file I run a small bakery and want customers to order bread for Saturday

The agent first looks for products that do it already and asks whether to build it at all. If you say yes, it asks a few questions at most, then writes a plan in `docs/product/`: what it assumed, who decides what, and small pieces of work in order. Read what it assumed and correct it. [See an example](https://github.com/akoita/agent-toolkit/blob/main/docs/examples/rehearsal/README.md).

When the plan looks right, hand the work to agents from the terminal:

```bash
agent-forge plan next docs/product    # what waits for your answer, what can start
agent-forge plan start docs/product   # build what can start
```

Each piece is built apart and has to pass its own check before it joins your project. [What the commands do, and when they wait for you](../features/build-from-a-plan.md).

This is experimental. It prepares legal and security questions for the right person, and does not answer them for you.

## While it works

- **Add something:** type it and press **Enter**. It is sent when the turn ends.
- **Stop:** press `Esc`. What it already changed stays; [undo it](review-and-undo.md) if you want.
- **If Agent Forge closes or crashes:** open the conversation again. The steps that were finished are there. Send a message, such as "go on", to continue.

## Pick the model and effort

Choose the model's name under the prompt box. The list shows prices, cheapest first for each company. Cheap models handle small, clear tasks. Try a stronger one when the agent misunderstands or goes in circles.

**Effort**, beside **Mode**, sets how long the model thinks. Raise it for hard problems. It costs more and takes longer.

## Things it should always know

Tell the agent in the chat, for example "remember that the tests need the database". It writes a short note and shows it under its answer:

![A suggested note under the agent's answer, with the buttons Keep and Dismiss](images/suggested-note.png)

- **Keep** saves the note for this project. **Dismiss** drops it, and the agent does not suggest it again.
- The agent can also suggest a note by itself when it learns something lasting, such as a correction from you. It goes on working while you decide.
- Read the note before you keep it, above all when it says that the agent had read text from outside the project.

**Memory** on the left lists the notes. A number on it says how many suggestions wait. You can also add a note there yourself, or remove one.

The Agent, the Super-Agent and its threads all follow the notes, in new chats and in open ones. They are saved in the project, in `.agent-forge/memory.md`. When there are too many, the oldest are left out, so remove those you no longer need.

If the project has an `AGENTS.md` file with instructions, the agent follows it too. The file must be in the project: a link to a file outside it is not read.

## See your app running

Ask "start the app". When it runs, Studio opens it beside the chat, and it stays open between messages. **Processes** at the bottom lists what is still running, with a **Stop** button for each.

## Use the terminal yourself

Choose **Terminal** at the top right to type commands in your project.

To paste a command, press `Ctrl+V` on Windows, `Ctrl+Shift+V` on Linux or `Cmd+V` on a Mac, or right-click and choose **Paste**. To copy, select the text and press the same keys with `C` in place of `V`. With nothing selected, `Ctrl+C` stops the running command.

## Useful keys

On a Mac, use `Cmd` instead of `Ctrl`.

| Key | What it does |
| --- | --- |
| `Enter`, `Shift+Enter` | Send, new line |
| `↑` | Bring back an earlier message |
| `Ctrl+L` | Go to the prompt box |
| `Ctrl+P` | Open a file |
| `Ctrl+Shift+P` | Find any action by name |

**Help → Keyboard shortcuts** lists them all.
