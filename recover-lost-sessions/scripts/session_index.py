#!/usr/bin/env python3
"""
Index Claude Code sessions whose work is still uncommitted or unmerged.

Claude Code keeps every session transcript on disk
(~/.claude/projects/<encoded-folder>/<session-id>.jsonl) even when the
session list in an app is gone (lost account, reinstall, another machine).
This script reads those transcripts together with the current git state of a
repository and answers: "which sessions left work behind, and where is it?"

Stdlib only, Python 3.8+. Read-only: it never changes the repository.

Subcommands
  scan    read git state + all transcripts of the repo, write <out>/scan.json,
          <out>/index.json and <out>/excerpts.md (what Claude reads to write
          one-line summaries)
  recent  print the N most recent sessions with first/last messages
          (works from <out>/scan.json)
  render  write the Markdown index from <out>/index.json plus optional
          <out>/summaries.json and <out>/status.json ({"<id-prefix>": "text"})

Examples
  python session_index.py scan   --repo . --out .session-recovery --exclude-containing "restore my sessions"
  python session_index.py recent --out .session-recovery -n 30
  python session_index.py render --out .session-recovery --md SESSIONS_INDEX.md --lang en
"""
import argparse
import glob
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')

WRITE_TOOLS = ('Edit', 'Write', 'MultiEdit', 'NotebookEdit')
SHELL_TOOLS = ('Bash', 'PowerShell')
MIN_LINE = 12          # shorter diff lines are too generic to attribute
IS_WIN = os.name == 'nt'


# ---------------------------------------------------------------- helpers

def git(repo, *args):
    r = subprocess.run(['git', '-C', repo, '-c', 'core.quotepath=false', *args],
                       capture_output=True, text=True, encoding='utf-8', errors='replace')
    return r.stdout


def norm_path(p):
    p = os.path.normpath(os.path.abspath(p)).replace('\\', '/')
    return p.lower() if IS_WIN else p


def encode_dir(path):
    """Claude Code names a project folder after its path, non-alphanumerics -> '-'."""
    return re.sub(r'[^A-Za-z0-9]', '-', os.path.abspath(path))


def projects_root():
    base = os.environ.get('CLAUDE_CONFIG_DIR') or os.path.join(os.path.expanduser('~'), '.claude')
    return os.path.join(base, 'projects')


def clean_text(t, n):
    t = re.sub(r'<system-reminder>.*?</system-reminder>', ' ', t, flags=re.S)
    t = re.sub(r'\s+', ' ', t).strip()
    return t[:n]


def text_blocks(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return '\n'.join(b.get('text', '') for b in content
                         if isinstance(b, dict) and b.get('type') == 'text')
    return ''


def to_local(ts):
    if not ts:
        return ''
    try:
        d = datetime.fromisoformat(ts.replace('Z', '+00:00'))
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d.astimezone().strftime('%Y-%m-%d %H:%M')
    except ValueError:
        return ts[:16]


# ---------------------------------------------------------------- git state

def parse_status_z(out):
    """porcelain v1 -z -> list of (code, path)."""
    items, parts, i = [], out.split('\0'), 0
    while i < len(parts):
        e = parts[i]
        if len(e) < 4:
            i += 1
            continue
        code, path = e[:2], e[3:]
        items.append((code, path))
        i += 2 if code[0] in 'RC' else 1
    return items


def added_lines_by_file(repo):
    out = git(repo, 'diff', 'HEAD', '--no-color', '--no-ext-diff', '-U0')
    res, cur = {}, None
    for line in out.splitlines():
        if line.startswith('+++ '):
            p = line[4:]
            cur = p[2:] if p.startswith('b/') else None
            if cur:
                res.setdefault(cur, set())
        elif cur and line.startswith('+'):
            s = line[1:].strip()
            if len(s) >= MIN_LINE:
                res[cur].add(s)
    return res


def detect_base(repo, base):
    if base:
        return base
    b = git(repo, 'rev-parse', '--abbrev-ref', 'HEAD').strip()
    return b if b and b != 'HEAD' else 'main'


def worktree_state(repo, base):
    wts, cur = [], {}
    for line in git(repo, 'worktree', 'list', '--porcelain').splitlines():
        if line.startswith('worktree '):
            if cur:
                wts.append(cur)
            cur = {'path': line[9:].strip()}
        elif line.startswith('branch '):
            cur['branch'] = line[7:].strip().replace('refs/heads/', '')
        elif line.strip() == 'detached':
            cur['branch'] = '(detached)'
    if cur:
        wts.append(cur)
    main_root = norm_path(repo)
    base_subjects = set(git(repo, 'log', base, '--format=%s').splitlines())
    result = []
    for w in wts:
        if norm_path(w['path']) == main_root:
            continue
        p = w['path']
        st = parse_status_z(git(p, 'status', '--porcelain=v1', '-z', '-uall'))
        modified = [f for c, f in st if c != '??']
        untracked = [f for c, f in st if c == '??'
                     and not os.path.exists(os.path.join(repo, f))]   # skip copies of main's own files
        head = git(p, 'rev-parse', 'HEAD').strip()
        plus = [l.split()[1] for l in git(repo, 'cherry', base, head).splitlines() if l.startswith('+')]
        subjects = [git(repo, 'log', '-1', '--format=%s', c).strip() for c in plus]
        unmerged = [s for s in subjects if s not in base_subjects]
        last = git(p, 'log', '-1', '--format=%cI').strip()
        w.update(modified=len(modified), untracked=len(untracked), unmerged=len(unmerged),
                 unmerged_subjects=unmerged[:5], last_commit=last,
                 pending=bool(modified or untracked or unmerged))
        result.append(w)
    return result


# ---------------------------------------------------------------- transcripts

_LINES = None   # diff line -> [files], set per worker


def _init(line_index):
    global _LINES
    _LINES = line_index


def scan_transcript(path):
    sid = os.path.basename(path)[:-6]
    rec = dict(sid=sid, folder=os.path.basename(os.path.dirname(path)), size=os.path.getsize(path),
               title=None, first='', last='', branch=None, cwds={}, first_user=None,
               users=[], assts=[], writes={}, hits={})
    files = [path] + glob.glob(os.path.join(os.path.dirname(path), sid, 'subagents', '*.jsonl'))
    for fi, fp in enumerate(files):
        sub = fi > 0
        try:
            fh = open(fp, encoding='utf-8', errors='replace')
        except OSError:
            continue
        with fh:
            for line in fh:
                if '"tool_result"' in line and '"tool_use"' not in line:
                    continue                       # bulky tool output, nothing we need
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                typ = o.get('type')
                if not sub and typ in ('summary', 'custom-title', 'ai-title'):
                    rec['title'] = o.get('customTitle') or o.get('aiTitle') or o.get('summary') or rec['title']
                if typ not in ('user', 'assistant'):
                    continue
                ts = o.get('timestamp') or ''
                cwd = o.get('cwd')
                if cwd:
                    k = norm_path(cwd)
                    rec['cwds'][k] = max(rec['cwds'].get(k, ''), ts)
                msg = o.get('message') or {}
                content = msg.get('content')
                if not sub and not o.get('isSidechain'):
                    if ts:
                        rec['first'] = rec['first'] or ts
                        rec['last'] = max(rec['last'], ts)
                    if o.get('gitBranch'):
                        rec['branch'] = o['gitBranch']
                    t = text_blocks(content)
                    if typ == 'user' and not o.get('isMeta'):
                        t = clean_text(t, 400)
                        if t and not t.startswith('[Request interrupted'):
                            rec['first_user'] = rec['first_user'] or t
                            rec['users'] = (rec['users'] + [t])[-3:]
                    elif typ == 'assistant':
                        t = clean_text(t, 600)
                        if t:
                            rec['assts'] = (rec['assts'] + [t])[-2:]
                if typ != 'assistant' or not isinstance(content, list):
                    continue
                for b in content:
                    if not isinstance(b, dict) or b.get('type') != 'tool_use':
                        continue
                    name, inp = b.get('name', ''), b.get('input') or {}
                    fpath = inp.get('file_path') or inp.get('notebook_path')
                    if fpath and name in WRITE_TOOLS:
                        k = norm_path(os.path.join(cwd or '', fpath))
                        rec['writes'][k] = max(rec['writes'].get(k, ''), ts)
                    texts = [inp.get(x) for x in ('new_string', 'content') if isinstance(inp.get(x), str)]
                    texts += [e['new_string'] for e in inp.get('edits') or []
                              if isinstance(e, dict) and isinstance(e.get('new_string'), str)]
                    if name in SHELL_TOOLS and isinstance(inp.get('command'), str):
                        texts.append(inp['command'].replace('\\n', '\n'))
                    for t in texts:
                        for l in t.splitlines():
                            for f in _LINES.get(l.strip(), ()):
                                rec['hits'].setdefault(f, set()).add(l.strip())
    rec['hits'] = {f: len(v) for f, v in rec['hits'].items()}
    return rec


def transcript_files(repo, worktrees):
    root = projects_root()
    prefixes = {encode_dir(repo)} | {encode_dir(w['path']) for w in worktrees}
    dirs = set()
    for d in glob.glob(os.path.join(root, '*')):
        name = os.path.basename(d)
        if any(name == p or name.startswith(p + '-') for p in prefixes):
            dirs.add(d)
    files = [f for d in dirs for f in glob.glob(os.path.join(d, '*.jsonl'))]
    return sorted(files, key=os.path.getsize, reverse=True)


# ---------------------------------------------------------------- scan

def cmd_scan(a):
    repo = os.path.abspath(a.repo)
    top = git(repo, 'rev-parse', '--show-toplevel').strip()
    if not top:
        sys.exit('not a git repository: ' + repo)
    repo = os.path.abspath(top)
    # git worktree list: the first entry is the main checkout
    first = git(repo, 'worktree', 'list', '--porcelain').splitlines()[0][9:].strip()
    repo = os.path.abspath(first)
    base = detect_base(repo, a.base)
    os.makedirs(a.out, exist_ok=True)

    print(f'repo {repo}, base branch {base}', file=sys.stderr)
    status = parse_status_z(git(repo, 'status', '--porcelain=v1', '-z', '-uall'))
    untracked = [f for c, f in status if c == '??']
    deleted = [f for c, f in status if 'D' in c]
    added = added_lines_by_file(repo)
    modified = [f for c, f in status if c != '??' and 'D' not in c]
    worktrees = worktree_state(repo, base)
    print(f'{len(modified)} modified, {len(untracked)} untracked, {len(deleted)} deleted in {base}; '
          f'{sum(w["pending"] for w in worktrees)} of {len(worktrees)} worktrees hold work', file=sys.stderr)

    index = {}
    for f, ls in added.items():
        for l in ls:
            index.setdefault(l, []).append(f)
    files = transcript_files(repo, worktrees)
    print(f'scanning {len(files)} transcripts...', file=sys.stderr)
    with ProcessPoolExecutor(max_workers=a.jobs, initializer=_init, initargs=(index,)) as ex:
        recs = list(ex.map(scan_transcript, files, chunksize=1))

    # exclusions (this very session, sessions already restored, anything started after a cut-off)
    # are applied before ownership, so a fresh session working in an old worktree
    # does not take the old session's place
    excl = {x.lower() for x in a.exclude}
    if a.exclude_containing:
        needle = a.exclude_containing.lower()
        for f in files:
            with open(f, encoding='utf-8', errors='replace') as fh:
                if any(needle in line.lower() for line in fh if '"type":"user"' in line):
                    excl.add(os.path.basename(f)[:8].lower())
    def excluded(r):
        return (any(r['sid'].lower().startswith(x) for x in excl)
                or (a.started_before and r['first'] and r['first'] >= a.started_before))
    kept = [r for r in recs if not excluded(r)]
    print(f'excluded {len(recs) - len(kept)} session(s)', file=sys.stderr)

    # owners of modified files: the session with most matching added lines
    owner_mod = {}
    for f in modified:
        tot = len(added.get(f, ()))
        best = max(((r['hits'].get(f, 0), r['sid']) for r in kept), default=(0, None))
        if best[0] >= 2 or (best[0] >= 1 and tot <= 2):
            owner_mod.setdefault(best[1], []).append(f)
    # owners of untracked files: the last session that wrote the path
    owner_new = {}
    for f in untracked:
        k = norm_path(os.path.join(repo, f))
        cands = [(r['writes'][k], r['sid']) for r in kept if k in r['writes']]
        if cands:
            owner_new.setdefault(max(cands)[1], []).append(f)
    # owners of worktrees: last session that ran inside it, else that wrote into it
    owner_wt = {}
    for w in worktrees:
        if not w['pending']:
            continue
        wp = norm_path(w['path'])
        inside = lambda k: k == wp or k.startswith(wp + '/')
        cands = [(ts, r['sid']) for r in kept for k, ts in r['cwds'].items() if inside(k)]
        if not cands:
            cands = [(ts, r['sid']) for r in kept for k, ts in r['writes'].items() if inside(k)]
        if cands:
            owner_wt.setdefault(max(cands)[1], []).append(w['path'])
            w['owner'] = max(cands)[1]

    by_id = {r['sid']: r for r in recs}
    rows = []
    for sid in set(owner_mod) | set(owner_new) | set(owner_wt):
        r = by_id[sid]
        rows.append(dict(sid=sid, title=r['title'], first=r['first'], last=r['last'], branch=r['branch'],
                         folder=r['folder'], first_user=r['first_user'], users=r['users'], assts=r['assts'],
                         modified=sorted(owner_mod.get(sid, [])), new=sorted(owner_new.get(sid, [])),
                         worktrees=[w for w in worktrees if w['path'] in owner_wt.get(sid, [])]))
    rows.sort(key=lambda x: x['last'], reverse=True)
    attributed = {f for v in owner_mod.values() for f in v} | {f for v in owner_new.values() for f in v}
    unattr = dict(modified=[f for f in modified if f not in attributed],
                  new=[f for f in untracked if f not in attributed], deleted=deleted,
                  worktrees=[w for w in worktrees if w['pending'] and 'owner' not in w])

    slim = [{k: v for k, v in r.items() if k not in ('hits', 'writes', 'cwds')} for r in recs]
    meta = dict(repo=repo, base=base, projects=projects_root(), scanned=len(recs),
                generated=datetime.now().astimezone().isoformat(timespec='minutes'))
    json.dump(dict(meta=meta, sessions=slim), open(os.path.join(a.out, 'scan.json'), 'w', encoding='utf-8'),
              ensure_ascii=False)
    json.dump(dict(meta=meta, rows=rows, unattributed=unattr),
              open(os.path.join(a.out, 'index.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)

    with open(os.path.join(a.out, 'excerpts.md'), 'w', encoding='utf-8') as fh:
        for r in rows:
            fh.write(f"## {r['sid'][:8]} | {to_local(r['last'])} | {r['title'] or ''}\n")
            fh.write(f"where: {len(r['modified'])} modified + {len(r['new'])} new files in {base}; "
                     f"worktrees: {', '.join(os.path.basename(w['path']) for w in r['worktrees']) or '-'}\n")
            fh.write(f"first ask: {(r['first_user'] or '')[:200]}\n")
            for u in r['users'][-2:]:
                fh.write(f"user: {u[:250]}\n")
            fh.write(f"claude: {(r['assts'][-1] if r['assts'] else '')[:450]}\n\n")
    print(f'{len(rows)} sessions hold uncommitted/unmerged work -> {a.out}/index.json, excerpts.md',
          file=sys.stderr)


# ---------------------------------------------------------------- recent

def cmd_recent(a):
    data = json.load(open(os.path.join(a.out, 'scan.json'), encoding='utf-8'))
    ss = [s for s in data['sessions'] if s['first_user']]
    ss.sort(key=lambda s: s['last'], reverse=True)
    for s in ss[:a.n]:
        print(f"### {to_local(s['last'])} | {s['sid']} | {s['branch']} | {s['title'] or ''}")
        print('first :', (s['first_user'] or '')[:200])
        print('user  :', (s['users'][-1] if s['users'] else '')[:250])
        print('claude:', (s['assts'][-1] if s['assts'] else '')[:400])
        print()


# ---------------------------------------------------------------- render

L10N = {
    'en': dict(
        title='Sessions with uncommitted or unmerged work',
        intro='Built {gen} from Claude Code transcripts in `{proj}` and the git state of `{repo}` '
              '(base branch `{base}`). Newest first; times are local.',
        how='**How work is attributed (heuristic — check the diff before committing):** modified files go to the '
            'session whose edits contain most of the added diff lines; new files to the last session that wrote '
            'them; worktrees to the last session that worked inside them.',
        legend='🟡 — in the main checkout, not committed; 🔵 — in a separate worktree (uncommitted, or in commits '
               'not on the base branch).',
        cols='| Last message | Session (id) | Status | Where the work is | What happened last |',
        main='🟡 **{base}, uncommitted** — {n} file(s)',
        wt='🔵 **worktree `{name}`** (`{branch}`) — {desc}',
        wt_desc=dict(mod='{n} modified', new='{n} new', com='{n} commit(s) not on {base}'),
        files='Files per session', mod='mod.', new='new',
        orphan='Not attributed to any session',
        orphan_intro='Changes no session clearly owns (made by scripts, by hand, or partly committed earlier).',
        orphan_wt='Worktrees with work but no session'),
    'ru': dict(
        title='Указатель сессий с незакоммиченной или невлитой работой',
        intro='Собран {gen} по транскриптам Claude Code в `{proj}` и состоянию git в `{repo}` '
              '(основная ветка `{base}`). От свежих к ранним, время местное.',
        how='**Как привязано (эвристика — перед коммитом сверяй diff):** изменённый файл отдан сессии, чьи правки '
            'содержат больше всего его добавленных строк; новый файл — последней сессии, которая его писала; '
            'worktree — последней сессии, работавшей в его папке.',
        legend='🟡 — в основной рабочей копии без коммита; 🔵 — в отдельном worktree (без коммита или в коммитах, '
               'которых нет в основной ветке).',
        cols='| Последнее сообщение | Сессия (id) | Статус | Где лежит работа | Смысл последних сообщений |',
        main='🟡 **{base}, без коммита** — файлов: {n}',
        wt='🔵 **worktree `{name}`** (`{branch}`) — {desc}',
        wt_desc=dict(mod='изменено {n}', new='новых {n}', com='коммитов не в {base}: {n}'),
        files='Файлы по сессиям', mod='изм.', new='нов.',
        orphan='Без хозяина',
        orphan_intro='Изменения, которые ни одной сессии уверенно не приписались (скрипты, ручные правки, '
                     'частичные коммиты).',
        orphan_wt='Worktree с работой, но без сессии'),
}


def wt_desc(w, T, base):
    parts = []
    if w['modified']:
        parts.append(T['wt_desc']['mod'].format(n=w['modified']))
    if w['untracked']:
        parts.append(T['wt_desc']['new'].format(n=w['untracked']))
    if w['unmerged']:
        parts.append(T['wt_desc']['com'].format(n=w['unmerged'], base=base))
    return ', '.join(parts)


def cmd_render(a):
    T = L10N[a.lang]
    data = json.load(open(os.path.join(a.out, 'index.json'), encoding='utf-8'))
    meta, rows, un = data['meta'], data['rows'], data['unattributed']
    def load(name):
        p = os.path.join(a.out, name)
        return json.load(open(p, encoding='utf-8')) if os.path.exists(p) else {}
    summ, status = load('summaries.json'), load('status.json')
    def pick(d, sid):
        for k, v in d.items():
            if sid.lower().startswith(k.lower()):
                return v
        return ''
    base = meta['base']
    L = [f"# {T['title']}", '',
         T['intro'].format(gen=meta['generated'][:16].replace('T', ' '), proj=meta['projects'], repo=meta['repo'], base=base), '',
         T['legend'], '', T['how'], '', T['cols'], '|---|---|---|---|---|']
    esc = lambda s: (s or '').replace('|', '/').replace('\n', ' ')
    for r in rows:
        where = []
        n = len(r['modified']) + len(r['new'])
        if n:
            where.append(T['main'].format(base=base, n=n))
        for w in r['worktrees']:
            where.append(T['wt'].format(name=os.path.basename(w['path']), branch=w.get('branch', '?'),
                                        desc=wt_desc(w, T, base)))
        what = pick(summ, r['sid']) or esc((r['assts'][-1] if r['assts'] else '')[:200]) + ' …'
        name = r['title'] or (r['first_user'] or '')[:60]
        L.append(f"| {to_local(r['last'])} | **{esc(name)}**"
                 f"<br>`{r['sid']}` | {esc(pick(status, r['sid']))} | {'<br>'.join(where)} | {esc(what)} |")
    L += ['', f"## {T['files']}", '']
    for r in rows:
        if not (r['modified'] or r['new']):
            continue
        L.append(f"<details><summary>{esc(r['title']) or r['sid'][:8]} — {len(r['modified']) + len(r['new'])}</summary>\n")
        L += [f"- {T['mod']} `{f}`" for f in r['modified']] + [f"- {T['new']} `{f}`" for f in r['new']]
        L.append('\n</details>\n')
    L += [f"## {T['orphan']}", '', T['orphan_intro'], '']
    for key in ('modified', 'deleted', 'new'):
        if un[key]:
            L.append(f"<details><summary>{key}: {len(un[key])}</summary>\n")
            L += [f"- `{f}`" for f in un[key][:500]]
            L.append('\n</details>\n')
    if un['worktrees']:
        L.append(f"**{T['orphan_wt']}:** " + ', '.join(
            f"`{os.path.basename(w['path'])}` ({wt_desc(w, T, base)})" for w in un['worktrees']))
    with open(a.md, 'w', encoding='utf-8') as fh:
        fh.write('\n'.join(L) + '\n')
    print(f'{len(rows)} rows -> {a.md}', file=sys.stderr)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest='cmd', required=True)
    s = sp.add_parser('scan')
    s.add_argument('--repo', default='.')
    s.add_argument('--out', default='.session-recovery')
    s.add_argument('--base', help='branch work counts as "landed" on (default: branch of the main checkout)')
    s.add_argument('--exclude', nargs='*', default=[], help='session id prefixes to leave out')
    s.add_argument('--exclude-containing', metavar='PHRASE',
                   help='leave out sessions where a user message contains PHRASE '
                        '(pass a phrase from the current conversation to skip the session running this)')
    s.add_argument('--started-before', help='keep only sessions started before this ISO time (UTC), '
                                            'e.g. the moment you switched accounts')
    s.add_argument('--jobs', type=int, default=max(1, (os.cpu_count() or 2) - 1))
    s.set_defaults(func=cmd_scan)
    r = sp.add_parser('recent')
    r.add_argument('--out', default='.session-recovery')
    r.add_argument('-n', type=int, default=30)
    r.set_defaults(func=cmd_recent)
    d = sp.add_parser('render')
    d.add_argument('--out', default='.session-recovery')
    d.add_argument('--md', default='SESSIONS_INDEX.md')
    d.add_argument('--lang', choices=sorted(L10N), default='en')
    d.set_defaults(func=cmd_render)
    a = ap.parse_args()
    a.func(a)


if __name__ == '__main__':
    main()
