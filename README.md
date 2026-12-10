# claude-code-session-recovery

A Claude Code skill (`recover-lost-sessions`) that recovers your past sessions from the transcripts on disk.

*Unofficial community project, not affiliated with Anthropic.* · *[Русская версия ниже](#claude-code-session-recovery--скилл-для-claude-code).*

Lost access to the account your Claude Code sessions lived in, logged in with another one, reinstalled
the app or moved to a new machine — and the session list is empty? The sessions themselves are still on
disk: Claude Code writes every transcript to `~/.claude/projects/`. This skill rebuilds your work from them.

What you get from one prompt:

1. **How fresh the saved history is**: the last N sessions and how each one ended, including the ones
   cut off mid-task.
2. **An index of unfinished work**: every session that left uncommitted changes in your main checkout
   or unmerged/uncommitted work in a git worktree, newest first. For each one you get where the work is
   and a one-line summary of what happened last. Changes no session owns are listed separately.
3. **Restored sessions**: for the rows you pick, Claude starts new sessions that know their old
   transcript and wait paused until you write to them. In the Claude desktop app they appear as child
   sessions in the sidebar; in the CLI you get `claude --resume` commands.

## Install

Copy the `recover-lost-sessions` folder into your skills directory:

```bash
git clone https://github.com/KESHAmambo/claude-code-session-recovery.git
mkdir -p ~/.claude/skills
cp -r claude-code-session-recovery/recover-lost-sessions ~/.claude/skills/
```

On Windows (PowerShell): `Copy-Item -Recurse claude-code-session-recovery\recover-lost-sessions $HOME\.claude\skills\`

You end up with:

```
~/.claude/skills/recover-lost-sessions/
├── SKILL.md
└── scripts/session_index.py
```

To use it in one project only, copy it into that project's `.claude/skills/` instead. Needs Python 3.8+ and git; no packages.

## Use

Open Claude Code in the repository you worked on and say, for example:

> My old Claude Code sessions are gone after I switched accounts. Rebuild an index of the sessions
> that left unfinished work and help me restore them.

Then pick which rows to restore. The script only reads; nothing in your repository changes until you
ask. Transcripts can contain secrets, so the index holds only paths, ids and summaries. Still, check the
index before you publish it anywhere.

You can also run the script by hand:

```bash
S=~/.claude/skills/recover-lost-sessions/scripts/session_index.py
python $S scan   --repo . --out /tmp/session-recovery
python $S recent --out /tmp/session-recovery -n 30
python $S render --out /tmp/session-recovery --md SESSIONS_INDEX.md --lang en
```

`scan` writes `scan.json`, `index.json` and `excerpts.md` to `--out`; put summaries in `summaries.json` and
statuses in `status.json` there (`{"<first 8 chars of session id>": "text"}`) before `render`. Run
`python $S scan --help` for exclusion options (skip the current session, already restored ones, or everything
started after you switched accounts).

## How it works

- **Transcripts:** `~/.claude/projects/<folder path with non-alphanumerics replaced by "-">/<session-id>.jsonl`
  (or `$CLAUDE_CONFIG_DIR/projects`), one folder per repository and per worktree, subagents under
  `<session-id>/subagents/`.
- **Git state:** changed and new files in the main checkout; for every worktree, its uncommitted files and the commits
  that are not on the base branch.
- **Attribution (heuristic):** a changed file goes to the session whose edits contain most of the lines its diff adds;
  a new file goes to the last session that wrote it; a worktree goes to the last session that ran inside it. Files
  written by shell scripts or partly committed often stay "not attributed" and are listed separately.

---

# claude-code-session-recovery — скилл для Claude Code

*Неофициальный проект сообщества, не связан с Anthropic.*

Потерял доступ к аккаунту, вошёл под другим, переустановил приложение или перешёл на новый компьютер —
и список сессий пуст? Сами сессии остались на диске: Claude Code сохраняет каждый транскрипт в
`~/.claude/projects/`. Скилл восстанавливает по ним твою работу.

Что даёт один запрос:

1. **Насколько свежая история сохранилась**: последние N сессий и чем каждая закончилась, в том числе
   оборванные на полуслове.
2. **Указатель незаконченной работы**: все сессии, которые оставили незакоммиченные правки в основной
   рабочей копии или невлитую либо незакоммиченную работу в git worktree, от свежих к ранним. По каждой
   видно, где лежит работа, и коротко, что в ней происходило последним. Изменения без хозяина собраны
   отдельно.
3. **Восстановленные сессии**: по выбранным строкам Claude заводит новые сессии. Каждая знает свой
   старый транскрипт и стоит на паузе, пока ты ей не напишешь. В десктопном приложении Claude они
   появляются дочерними в боковой панели, в CLI скилл выдаёт команды `claude --resume`.

## Установка

Склонируй репозиторий и скопируй папку `recover-lost-sessions` в каталог скиллов
`~/.claude/skills/` (команды выше). Для одного проекта — в его `.claude/skills/`. Нужны Python 3.8+ и git,
пакеты не нужны.

## Как пользоваться

Открой Claude Code в репозитории, где работал, и напиши, например:

> Мои старые сессии Claude Code пропали после смены аккаунта. Собери указатель сессий с незаконченной
> работой и помоги их восстановить.

Дальше выбери, какие строки восстановить. Скрипт только читает: в репозитории ничего не меняется, пока
ты сам не попросишь. Транскрипты могут содержать секреты, поэтому в указатель попадают только пути, id и
краткие описания. Но перед публикацией указатель всё равно проверь.
