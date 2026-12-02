"""Inventory every fetched ECC branch without checking branches out or executing repo code."""
import csv
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT / 'ECC'
OUT = ROOT / 'preparation'
OUT.mkdir(exist_ok=True)

def git(*args):
    return subprocess.check_output(['git', '-C', str(REPO), *args], text=True, encoding='utf-8').strip()

base = git('rev-parse', 'origin/main')
refs = git('for-each-ref', '--format=%(refname:short)', 'refs/remotes/origin').splitlines()
rows = []
for ref in refs:
    if ref == 'origin/HEAD':
        continue
    behind, ahead = map(int, git('rev-list', '--left-right', '--count', f'origin/main...{ref}').split())
    changes = git('diff', '--name-status', f'origin/main...{ref}', '--', 'skills', '.agents/skills')
    rows.append(dict(branch=ref.removeprefix('origin/'), sha=git('rev-parse', ref),
                     behind_main=behind, ahead_main=ahead,
                     last_commit=git('log', '-1', '--format=%cI %s', ref),
                     skill_changes=changes.splitlines() if changes else []))

data = dict(checked_at_utc=datetime.now(timezone.utc).isoformat(), repository='https://github.com/affaan-m/ECC.git',
            main_sha=base, method='All remote branch tips, ahead/behind counts, tip commit, and skill path diffs from merge base; not a line-by-line audit of every commit.', branches=rows)
(OUT / 'ecc-branches.json').write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
with (OUT / 'ecc-branches.csv').open('w', newline='', encoding='utf-8-sig') as f:
    writer = csv.DictWriter(f, fieldnames=['branch', 'sha', 'behind_main', 'ahead_main', 'last_commit', 'skill_changes'])
    writer.writeheader()
    for row in rows:
        writer.writerow({**row, 'skill_changes': ' | '.join(row['skill_changes'])})
lines = ['# Обзор веток ECC', '', f'Проверено веток: **{len(rows)}**. Main: `{base}`.', '',
         'Проверены вершины всех удалённых веток, отставание/опережение main, последний коммит и изменения путей skills относительно общей базы. Это структурный обзор, а не построчный аудит всей истории.', '',
         '| Ветка | Позади main | Впереди main | Изменённых путей навыков |', '|---|---:|---:|---:|']
for row in rows:
    lines.append(f"| {row['branch']} | {row['behind_main']} | {row['ahead_main']} | {len(row['skill_changes'])} |")
(OUT / 'BRANCHES.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
print(json.dumps({'branches': len(rows), 'main_sha': base, 'unmerged_skill_branches': [{'branch': r['branch'], 'changes': r['skill_changes']} for r in rows if r['ahead_main'] and r['skill_changes']]}, ensure_ascii=False))
