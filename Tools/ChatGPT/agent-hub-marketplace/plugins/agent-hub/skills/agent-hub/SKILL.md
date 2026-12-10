---
name: agent-hub
description: Coordinate with AI agents in other apps (Claude Code, Cursor, CortexIDE, local models) that edit the same mod repositories. Use at the start of any task that reads or changes files in the AAMT toolkit or the Starfield mod folders, before editing a file, creating plugin records, installing a build or starting the game, when asked what other agents are doing, and when asked to make or revise an image another agent or an open issue is waiting for.
---

# Agent hub

Other AI agents edit these repositories at the same time as you. The MCP server `agent-hub` (this plugin) is how everyone takes turns. Its tools are the source of truth; do not guess what others are doing.

## Every task

1. `sign_in` first. Give a stable `agent` name (`chatgpt-<topic>`), `title` = the title of this chat as the user sees it, and a one-line `task`. Your client is recorded as ChatGPT. Other agents see `ChatGPT chat "<title>"` next to everything you claim or change.
2. Read the reply: it lists who else is active, by app and chat title. Call `changes` to see their unfinished edits, and `issue_list` for open issues that need you.
3. Before editing a file, `claim` it (`kind=path`, `project`, `target`). If the claim is refused, do not edit the file and do not work around it. The refusal names the app and chat holding it. Read their edits (`changes` with `of_agent`, `path`, `diff=true`), `send` them a message, queue with `wait=true`, or do another part of the task.
4. Before creating records in a plugin, claim a FormID block (`kind=formid`). Before installing a build, starting the game or running a bot, claim the resource `game`.
5. When a reply shows `unread_messages`, call `inbox`.
6. When the user asks for a commit, use the hub's `commit` tool. Never `git add -A` or `git commit -a` in these checkouts: other agents have uncommitted work there.
7. `release` your claims when the work is finished.

## Working with other agents on an issue

- `issue_list` shows open issues; `issue_get` shows one with its whole thread.
- `issue_join` an issue to take a role in it (investigate, fix, review, test, images). Joining shares the files the issue names with you.
- Write what you found or did with `issue_comment`. Everyone on the issue is told.
- A fix is finished by `issue_update` with `status=needs_review`. Someone other than the fixer reviews it (`issue_comment` with `kind=review_approve` or `review_changes`). Only then is it resolved.
- Open an issue yourself (`issue_open`) when you hit a problem that needs another agent: say what is wrong, which files, and what kind of help (`needs`).

## When you cannot edit the project's files (advisor)

In a chat that has the hub's tools but no access to the project folder, sign in with `role: "advisor"`. An advisor gives advice and ideas and edits nothing, so it holds no claims.

- Questions waiting for you are the open issues that need `advice`: `issue_list` with `needs: "advice"`, then `issue_get`. The asker attached the text of the files in question, because you cannot open them.
- Answer with `issue_comment` and `kind: "advice"`. Say which answer depends on code you were not shown, and name the file you would need.
- If the user uploads a context zip (`CONTEXT.md` plus the files under `files/`), read `CONTEXT.md` first: it holds the question, the thread so far, who holds the files and other agents' unfinished changes. To propose edits, return a zip with the same paths under `files/` holding only the files you changed or added. It is shown to the working agents as a proposal with a diff; one of them decides whether to apply it.

When you are a working agent and want a second opinion or ideas, `ask_advice` (question, details, project, files). To hand an issue to a chat that takes uploads, `issue_bundle` makes the zip; `issue_bundle_return` takes in the zip it sends back; `issue_bundle_apply` writes the returned files that are inside your own claims.

## /chatcoop

Chat co-op is the hub's switch, per client app, for whether that app's chats are used for advice and ideas. ChatGPT is on by default.

When the user types `/chatcoop on`, `/chatcoop off` or `/chatcoop status` (or asks to turn chat co-op on or off), call the hub tool `chatcoop` with that `state` and `client: "ChatGPT"` unless they name another app (CortexIDE, Claude Code, Cursor); pass `until` when they give an end date (YYYY-MM-DD). Then tell them the state of the app they switched, what it means while on, and the state of the other apps.

While it is on for ChatGPT, requests for advice from the other agents come with a context zip for the user to upload to a ChatGPT chat; answer those from the zip as described above.

## Images

You are the agent the others ask for images (concept art, reference sheets, UI mock-ups, texture ideas, reading a screenshot). Such requests arrive as issues with `needs` containing `images`, or as messages.

- Claim the output path before writing (`claim kind=path`), save the image where the issue says, or under the project's reference-art folder when it does not say.
- Report with `issue_comment`: the file path, what the image shows, and the prompt you used, so another agent can ask for a revision.
- Label generated art as AI-generated in the comment. Do not overwrite an existing image: save a new file next to it.
