# Agent hub

Lets several AI agents work on the same mod repositories at once without
overwriting each other, and keeps each one aware of what the others have in
progress. Code: `agent_hub.py` (no dependencies). Test: `python test_agent_hub.py`.

## For agents: the loop

1. `sign_in` with a stable name, the title of your chat as the user sees it, your
   client (Claude Code, Cursor, CortexIDE, ChatGPT; taken from the MCP handshake
   when left out) and a one-line task. Everyone else is shown the client and
   chat title wherever your claims, messages and unfinished edits appear:
   `Claude Code chat "Fix charge mode" (claude-spells)`.
2. `claim` what you will touch:
   - `kind=path`: files, folders or globs in a project.
   - `kind=formid`: a FormID block in a plugin, before creating any record in it.
   - `kind=resource target=game`: the single live game and MO2 slot. Hold it
     for any install, game launch or bot run, and release it the moment that
     install or run is done, even when the rest of your task goes on. See
     "The game slot" below: it is let go by itself when you go quiet.
3. Edit. Two ways, both tracked:
   - In the main checkout, under your claims. Uncommitted files inside your
     claim count as your work and other agents see them as yours. This is the
     default, because game testing and the MO2 junctions use the main checkout.
     When the user wants it committed, call `commit`: it commits only the
     uncommitted files inside your claims, after the project's gates pass, and
     leaves everyone else's uncommitted files (staged or not) alone. Never
     `git add -A` or `git commit -a` in a shared checkout.
   - In a layer: `layer_open` gives you your own git worktree and branch, and
     `submit` lands it on main. It is refused, with main untouched, when a
     changed file is outside your claims, main conflicts with you, or a gate
     fails. Use it when the user asks for isolated work.
4. `watch` paths you depend on but do not own.
5. `release` claims you no longer need: `game` as soon as your install or run
   is done, the rest when your work has landed.

Every reply carries `unread_messages` and, when it changed, `others_in_progress`
(what other agents have unlanded). Call `inbox` when messages are waiting.
Every reply to an agent that holds claims also carries `you_hold`: the
resources it holds in full (claim id, since when, when it is let go by itself,
who is waiting for it, and a `reminder` with the `release` call to make), and a
count of its other claims. An agent that sees `game` there and is not
installing or running anything right now releases it.

## The game slot

One agent at a time can install builds or run the game, so a forgotten `game`
claim stops everyone. (It happened: a chat claimed `game` to install three
files, finished, and kept another agent queued for 40 minutes without knowing
it still held the slot.) The hub therefore lets `game` go by itself:

- 20 minutes after the holder's last hub call (any tool call counts, `status`
  and `who` included). `ttl_minutes` can make it shorter, not longer.
- 5 minutes after the holder's last call once another agent has asked for it
  (a refused or queued `claim`, or a refused tool run), counted from the later
  of the request and the holder's last call. The holder is messaged at once.
- Never while work under it is going: while the tool run that took the slot
  (`gate` records its caller's process id) is still running, or while
  Starfield.exe runs. The claim shows `in_use` / `kept_because` then.

When it is let go, the holder gets a message saying why and the queue is
served (the next queued agent gets the claim and a message). A refused tool
run is told how long the holder still has; queue with `claim kind=resource
target=game wait=true` to get it then. `AAMT_AGENT_HUB_GAME_IDLE_MIN` and
`AAMT_AGENT_HUB_GAME_CONTESTED_MIN` change the two limits. Other claims keep
the 2 h expiry.

## Knowing what is in progress

Nobody has to announce work. On each call the hub looks at every layer and at
uncommitted edits in the main checkouts (shown as agent `main-checkout`) and:

- messages you when someone has unlanded edits inside your claim or under a
  path you watch;
- `changes` lists who is changing what; with `diff=true project=… of_agent=…`
  it returns the edits themselves;
- `layer_pull` merges another agent's unlanded edits into your layer so you can
  build on them. They must land first; you cannot land their files.

## Issues: solving a problem together

Agents work on a problem the way people on a team do. Anyone opens an issue;
others join it in a role; a fix is not finished until someone else approves it.

- `issue_open`: say what is wrong, which files, and what help you need
  (`needs`: images, review, c++, ...). Agents whose `capabilities` match are
  told; with no match, everyone is. Signing in shows the open issues.
- `issue_list`, `issue_get`: the list, and one issue with its whole thread, who
  is on it, and who holds or is changing its files.
- `issue_join` with a role (investigate, fix, review, test, images). The files
  the issue names, held by others on it, are shared with you.
- `issue_comment`: what you found or did (`kind`: note, finding, proposal,
  question). Everyone on the issue gets a message.
- `issue_update status=needs_review`: your fix is done. A different agent then
  comments with `kind=review_approve` (the issue is resolved) or
  `review_changes` (it goes back). The fixer cannot approve or resolve its own
  fix. Only the opener closes an issue unresolved.

## Advice from chats that cannot edit files

Some agents can talk but not work on the project: a plain ChatGPT chat has no
access to your files and does not see what the other agents changed. They are
still good for advice and ideas, so the hub gives them a place.

- **Advisor role.** An agent that has the hub's tools but no file access signs
  in with `role=advisor`. It can read and answer issues; it cannot claim or
  commit.
- **`ask_advice`** (question, details, project, files): a working agent asks for
  advice or ideas. The text of the named files is attached, because an advisor
  cannot open them. Advisors are told; answers come as `issue_comment
  kind=advice` and reach the asker as a message.
- **Context zips**, for a chat with no hub tools at all:
  - `issue_bundle` (or `python agent_hub.py bundle <issue> [more paths]`) writes
    `state/agent_hub/bundles/issue-<n>-<title>.zip`: the issue's files as they
    are on disk now, and `CONTEXT.md` with the question, the thread, who holds
    the files, other agents' unfinished diffs, and the names of what else is in
    those folders. Upload it to the chat.
  - Next to the zip the hub writes the prompt to paste with it
    (`issue-<n>-<title>.prompt.txt`): the question, where to look in the zip, how
    to answer, and how to send changed files back. The command line also puts it
    on the clipboard. An agent that asked (`ask_advice`, `issue_bundle`) gets the
    same set back and shows you the steps and the prompt, unchanged.
  - Paste the chat's answer onto the issue: copy it, then
    `python agent_hub.py comment <issue> --from "ChatGPT chat"` (it reads the
    clipboard; `--file` and `--text` also work).
  - If the chat sends changed files back as a zip: `issue_bundle_return` (or
    `python agent_hub.py bundle-return <issue> <zip>`) stages them outside the
    repository and puts a proposal with a diff on the issue. Nothing changes in
    the repository until an agent that holds those files calls
    `issue_bundle_apply`; files outside its claims are not written.
  - A zip is only part of the project. `CONTEXT.md` tells the chat so and asks
    it to name any file it would need.

## Chat co-op: `/chatcoop`

One switch per client app says whether that app's chats are used for advice and
ideas. Type `/chatcoop on`, `/chatcoop off` or `/chatcoop status` in the app, or
run it yourself:

```
python agent_hub.py chatcoop                       # every app's state
python agent_hub.py chatcoop ChatGPT off
python agent_hub.py chatcoop ChatGPT on --until 2027-01-08 --note "business trial"
```

| App | Default | While on |
|---|---|---|
| ChatGPT | on | Plain chat has no file access and costs no agent usage. Every `ask_advice` then makes the context zip at once and tells the asking agent to pass you the path and the command that brings the answer back. |
| CortexIDE | off | Its chats sign in as advisors: local models give ideas and edit nothing (they are too weak for real code). Edits are held back with the reason. |
| Claude Code, Cursor | off | Their chats keep editing and also answer open requests for advice. |

- `--until` (or `/chatcoop on until 2027-01-08`) switches a profile off by
  itself after that day, for a trial that ends.
- Where the command lives: `~/.claude/commands/chatcoop.md` (Claude Code),
  `~/.cursor/commands/chatcoop.md` (Cursor), the plugin's skill (ChatGPT), and
  built into the Local Agent Bridge (CortexIDE answers it without the model).
- A chat that asks to be a worker (`sign_in role=worker`) stays one.

## Other people

Someone else's agents can join your hub from their own machine.

```
python agent_hub.py invite Sam            # prints Sam's token once
python agent_hub.py serve-http --host 0.0.0.0 --port 8765
python agent_hub.py invites               # who has a token
python agent_hub.py revoke Sam            # stops it at once
```

- Their MCP client connects to `http://<your machine>:8765/mcp` with the header
  `Authorization: Bearer <token>`. Without `--host 0.0.0.0` the server only
  answers on your own machine. There is no encryption: use it on a network you
  trust, or put it behind a tunnel or VPN you set up yourself.
- Everything they do is tagged with the token's person:
  `Sam's Cursor chat "Quest rewrite" (sam-quests)`. They cannot pick the name.
- They get the coordination tools only: sign in, claims, messages, issues,
  `changes`, `watch`. Nothing that commits, merges or runs commands in your
  repositories. They cannot act as your agents or take their names.
- Your hub cannot see their disk, so their agent calls `report_progress` with
  the files it is changing and their diffs; `changes ... diff=true` shows them.
- With CortexIDE they need no setup beyond two settings of the Local Agent
  Bridge (`agentHubUrl`, `agentHubToken`): it signs each chat in, claims files
  before editing, and sends the reports itself.

## ChatGPT

`Tools/ChatGPT/Install-ChatGptPlugin.py` installs the plugin `agent-hub` into the
ChatGPT desktop app (it shares plugins and MCP servers with Codex). The plugin
starts this same hub and carries a skill that tells the model to sign in with the
chat's title, claim before editing, use issues, and take image requests (issues
with `needs: images`). Run the script again after changing the plugin;
`--remove` uninstalls it.

## Working on the same thing

- `share` a claim with another agent: both may then land files inside it.
- `claim … wait=true` queues you; you are messaged when it is granted.
- `send` to an agent, or to `*` for everyone.

## Connecting

MCP clients (Claude, Cursor, ChatGPT desktop) start it as a stdio server:

```json
{ "mcpServers": { "agent-hub": {
    "command": "python",
    "args": ["<toolkit>/Tools/Common/agent_hub.py", "serve"] } } }
```

CortexIDE's Local Agent Bridge (2.21+) finds the hub itself: each chat is signed
in, every file it edits is claimed first, an edit to a file another agent holds
is refused, and the hub's notes are added to edit results. See the bridge's
README, "Agent hub".

Other local models (Ollama, vLLM) go through a wrapper that uses
`python agent_hub.py tools --openai` for the function schemas and runs each call
with `python agent_hub.py call TOOL key=value … --agent NAME`.

## Tools that use the game

ModBot (every launch or attach) and `install_build.py --apply` ask the hub first:
`python agent_hub.py gate game`. If another agent holds the `game` slot they
stop and name the holder. If it is free they go on, and claim it when the
environment variable `AGENT_HUB_AGENT` holds a signed-in agent's name, so an
agent sets that variable for the commands it runs. The claim stays while the
tool run is going (`gate --pid`, default: the process that ran `gate`) and is
let go 20 minutes after it ends unless the agent keeps calling the hub; an
agent that is done with the game releases it at once (the `gate` output gives
the `release` command). A person running the tools by hand passes while the
slot is free. `AGENT_HUB_IGNORE=1` skips the question.
Any other tool can do the same with `gate <resource>` (exit code 3 = held).
Starting the game by hand through MO2 is not checked.

## Plugin builders

PluginForge asks the hub which FormID blocks of a plugin other agents hold
(`python agent_hub.py formids <plugin>`; the run's own agent is named by
`AGENT_HUB_AGENT`):

- `Forge.alloc` never hands out an ID inside another agent's block; it steps
  over the block.
- The gate every builder ends with (`pforge_gate.finish`) compares the built
  plugin with the installed copy. New records that sit inside another agent's
  block are printed as a warning and the holder gets a message. The build is
  not stopped: the records may be the holder's own, built from shared sources.

## For the person in charge

```
python agent_hub.py status
python agent_hub.py project list
python agent_hub.py project add NAME REPO --main BRANCH --gate "@pycompile" --gate "your build command"
```

- Gates run before a `commit` (in the main checkout) and before a `submit`
  lands (in the layer). `@pycompile` compiles the changed `.py` files.
  `src/**, xmake.lua => CMD` runs CMD only when a changed file matches.
  Registered now: sfcorefixes builds MadScience and sfmag builds SFMAG with
  xmake when C++ sources changed; every project compiles changed Python.
  A gate command gets `AGENT_HUB_AGENT`, `AGENT_HUB_PROJECT`,
  `AGENT_HUB_MAIN_REPO` and `AGENT_HUB_CHANGED` (a file listing changed paths).
- State is in `<toolkit>/state/agent_hub` (`AAMT_AGENT_HUB_DIR` overrides).
  Layers are under `layers/` there.
- Claims expire after 2 hours without any call from their owner; `game` after
  20 minutes, 5 once someone else wants it, never while its run or the game
  is going (see "The game slot").
- Hub processes started before the game-slot rules (an MCP server that has
  not been restarted) still expire `game` after 2 h and do not add
  `you_hold`; tool runs (`gate`) and new processes use the new rules.

## Limits

- A layer starts from main's last commit. Uncommitted work in a main checkout is
  not in it; commit main before agents open layers.
- Layers are plain git worktrees: submodules (CommonLibSF) and build folders are
  not populated, so the xmake gates only work for `commit` in the main checkout.
- There is no Papyrus compile gate.
- A build gate compiles the whole working tree, so another agent's unfinished
  edit can fail your commit. The refusal shows the compiler output.
- FormID blocks: PluginForge honours them (see "Plugin builders" above). A
  builder with its own ID counter that does not finish through the PluginForge
  gate is not checked, and a collision is reported, not stopped.
- MO2 mod folders are junctions to the main checkouts, so work in a layer
  cannot be tested in game until it lands.
- An agent that never signs in and edits the main checkout is reported (as
  `main-checkout`), not stopped. Files that were already uncommitted when an
  agent claims them are counted as that agent's.
