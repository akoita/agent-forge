"""What ``/help`` prints in the terminal chat."""

HELP_TEXT = """Available slash commands:
  /compact [keep_recent]  Compact older conversation turns while keeping working set
  /cost                   Show what this session spent, per turn and in total
  /receipt [<turn>]       Show what a turn changed, ran, verified and cost, as Markdown
  /check <spec> [<digest>]
                          Check the folder's work so far against an approved change spec
  /context                Show token usage, mode flags, active files, and warm sandbox status
  /diff [--stat]          Show uncommitted workspace changes in the active repository
  /undo [--force]         Revert the last turn's workspace edits (checks for external edits)
  /rewind [<turn> [--code | --conversation] | undo]
                          List the turns, go back to before one (files, conversation or
                          both), or take the last rewind or undo of the files back
  /plan [<request> | go | comment <step> <text> | clear]
                          Show the plan, have the agent write one without changing
                          anything, carry it out, or comment on a step
  /super <request>        Hand this message to the Super-Agent, which works through threads
                          in separate copies of the folder
  /threads [<id> [diff | apply | merge | pr | say <text> | unsay | run | check | stop
                  | earlier | allow | decline]]
                          List its threads, show one, or act on it
  /threads update         Update your branch from its remote; threads that wait for it start
  /access [<level>]       Show or pick what the agent may do without asking
  /subagents              List committed subagent worker branches ready for integration
  /apply <branch> [--strategy merge|rebase]
                          Integrate a committed subagent worker branch into HEAD
  /sessions [--all] [N]   List saved sessions for this repo (or all repos)
  /resume <id|latest>     Switch to another saved session in-place
  /memory [add|remove|clear]
                          Inspect or update persistent repo memory (.agent-forge/memory.md)
  /memory keep|dismiss <id|all>
                          Save or drop a note the agent suggested
  /model [spec]           Show or switch active model (model, provider/model, or profile)
  /skills                 List the Agent Skills found for this repository
  /<skill> [request]      Load a skill's instructions and run [request] with them
  /skill <name> [request] Same, for a skill named like a command above
  /clear [--sandbox]      Reset conversation history and optionally restart the warm sandbox
  /help                   Show this help message
  /exit, /quit            Save session state, stop the warm sandbox, and exit"""
