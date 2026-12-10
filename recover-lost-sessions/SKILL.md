---
name: recover-lost-sessions
description: Rebuild a map of past Claude Code sessions from the transcripts kept on disk after the session list is gone (lost account or password, new login, reinstall, new machine). Finds which sessions left uncommitted or unmerged work (in the main checkout or in git worktrees), summarizes what happened last in each, writes an index sorted newest first, and recreates the sessions the user picks as new sessions that continue from the old transcripts. Use when the user says their old sessions disappeared or are not shown, asks to recover or restore sessions, or wants an index of unfinished work across sessions.
---

# Recover lost sessions

The session list in the Claude apps belongs to an account, but every Claude Code session also leaves
a full transcript on the machine:

```
~/.claude/projects/<folder path with every non-alphanumeric char replaced by "-">/<session-id>.jsonl
```

(`$CLAUDE_CONFIG_DIR/projects` if that variable is set). Worktree sessions get their own folder
(`...-<repo>--claude-worktrees-<name>`), and subagents are stored under `<session-id>/subagents/`.
These files survive a lost account, so the history can be rebuilt from them, and nothing is lost but
the list itself.

`scripts/session_index.py` (Python 3.8+, stdlib only, read-only) does the heavy part. Your job is to
run it, write the one-line summaries, show the user the result, and restore the sessions they choose.

## Ground rules

- **Read-only until the user says otherwise.** Do not commit, merge, revert, stash or delete
  anything in the repository or its worktrees. Other sessions' uncommitted work lives there.
- **Transcripts are private.** They can hold tokens, keys and personal data. The index carries
  only paths, ids and short summaries. Never paste raw transcript content into the index or into
  anything that leaves the machine.
- **Transcripts can be huge** (hundreds of MB). Never read one whole: use the script's excerpts, or
  read only the text of the last messages.
- Write the index and the summaries in the user's language (`--lang ru` or `--lang en`; add more in
  `L10N` if needed).

## Workflow

### 1. Set up

1. Find the repository: the current folder or the one the user names. If the user works in several
   repositories, run the workflow once per repository.
2. Find the session you are running in, so the index leaves it out. Pass a distinctive phrase from
   the user's first message in this conversation as `--exclude-containing "<phrase>"`.
3. If sessions were already restored or created after the switch to the new account, leave them out
   too. Use `--exclude <id-prefix> ...`, or `--started-before <ISO time, UTC>` for the moment of the
   switch, if the user knows it. The first transcript the new account wrote gives that time.

### 2. Show how fresh the saved history is (optional but reassuring)

```bash
python scripts/session_index.py scan --repo <repo> --out <tmp>/session-recovery --exclude-containing "<phrase>"
python scripts/session_index.py recent --out <tmp>/session-recovery -n 30
```

Turn the `recent` output into a short table: when it ended, the title, and one line on how the
session ended. Point out sessions whose last reply is an API error or a cut-off: that work was
interrupted mid-task. Put `--out` in a scratch or temp folder, not in the repository.

### 3. Build the index of unfinished work

`scan` (step 2) already wrote `index.json` and `excerpts.md`. It works in three steps:

- **Git state:** it reads the changed and new files in the main checkout, and for every worktree
  its uncommitted files and the commits that are not on the base branch (by patch id, then by
  subject, so cherry-picked work counts as landed).
- **Attribution:** a changed file goes to the session whose edits contain most of the lines the
  diff adds. A new file goes to the last session that wrote it. A worktree goes to the last
  session that ran inside it.
- **Exclusions** are applied first, so a fresh session that happens to work in an old worktree
  does not hide the old one.

Read `excerpts.md` and write `<out>/summaries.json`: `{"<first 8 chars of id>": "summary"}`. Each
summary is one or two sentences: what the session was doing, how it ended (done and committed,
waiting for the user, or interrupted by an error), and what is left in the uncommitted part. Do not
copy secrets.

Then render:

```bash
python scripts/session_index.py render --out <tmp>/session-recovery --md <repo>/<path>/SESSIONS_INDEX.md --lang <ru|en>
```

Ask where to put the file if the repository has a place for docs; otherwise use `SESSIONS_INDEX.md`
in the repository root. Do not commit it unless the user asks.

Tell the user, briefly: how many sessions have work left, split between the main checkout and
worktrees; the most important pieces (interrupted tasks, big unmerged branches); and the caveats
below.

### 4. Restore the sessions the user picks

The user picks rows. Restore each one as a new session that knows its old transcript. By default
the new session is **paused**: it does nothing until the user writes to it, so restoring many
sessions costs almost nothing.

Choose the mechanism the environment offers:

1. **A tool that starts sessions** (for example `start_session` in the Claude desktop app's Code
   tab): start one session per row, so the restored sessions appear as child sessions in the
   sidebar. Use a fresh context. Set the folder to the worktree path when the work lives in a
   worktree (without a new worktree). Otherwise use the main checkout.
2. **Claude Code CLI:** `claude --resume <session-id>`, run from the folder the session ran in,
   continues the original transcript itself. This is the closest thing to the lost session.
   Give the user one command per row.
3. **Neither:** give the user a ready-to-paste prompt per row (the template below).

Paused-session prompt (fill the placeholders, keep it in the user's language):

```
This session restores the old session "<title>". The work is ON PAUSE: do nothing now — do not
read files or run commands. Reply in one line that you are paused and ready, then wait.
When the user writes, first read the old transcript <full path to .jsonl> selectively (message
texts, especially the last ones; it may be large), then continue as the user asks.
```

Put the context in the session's background: the project in one line, what the old session did,
where its work lies (files in the main checkout, or a worktree and branch, and whether it is
committed or merged), and that it was lost together with the old account. If the user wants
something done right away (for example "first tell me what that leftover change is"), replace the
pause line with that single task and say that nothing else should be changed.

Interrupted sessions (the last reply was an error) may be resumed with their task instead of a
pause, if the user asks. Brief them on exactly where the old session stopped, and what to verify
first (for example whether a half-applied edit landed).

### 5. Track status

Write `<out>/status.json` (`{"<id8>": "✅ restored: <new session title>"}`, `"⏸ not restored"` for
the rest), render again, and commit the index only if the user asks. Commit it on its own by path
(`git commit -m "..." -- <index path>`), because other sessions' uncommitted files stay in the
working copy.

## Limits to mention

- Attribution is a heuristic. Files written by shell scripts or by hand, and changes that were
  partly committed, often land in **"not attributed"**. Check the diff before committing anything
  on behalf of a session.
- A branch that was squash-merged under a different commit message still looks unmerged.
- Sessions on other machines and cloud sessions do not leave transcripts here.
- The Claude desktop app's own session recovery skips sessions created under another account.
  That is why this skill recreates sessions from transcripts and does not try to re-import them.
  Do not edit the app's private data to force it.
