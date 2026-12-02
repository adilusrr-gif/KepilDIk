"""Verify installed skills against the pinned local ECC checkout and write a lock file."""
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ['product-lens', 'search-first', 'api-connector-builder',
          'cost-aware-llm-pipeline', 'regex-vs-llm-structured-text',
          'eval-harness', 'verification-loop', 'security-review']
sha = subprocess.check_output(['git', '-C', str(ROOT / 'ECC'), 'rev-parse', 'HEAD'], text=True).strip()
installed_root = Path.home() / '.codex' / 'skills'
records = []
for name in SKILLS:
    source = ROOT / 'ECC' / 'skills' / name
    destination = installed_root / name
    hashes = {}
    for file in source.rglob('*'):
        if not file.is_file():
            continue
        relative = file.relative_to(source)
        installed_file = destination / relative
        assert installed_file.is_file(), f'Missing installed file: {installed_file}'
        digest = hashlib.sha256(file.read_bytes()).hexdigest()
        assert hashlib.sha256(installed_file.read_bytes()).hexdigest() == digest, str(installed_file)
        hashes[relative.as_posix()] = digest
    assert 'SKILL.md' in hashes, name
    records.append(dict(name=name, installed_path=str(destination), files_sha256=hashes))
lock = dict(repository='https://github.com/affaan-m/ECC.git', ref=sha, skills=records)
(ROOT / 'preparation' / 'skills-lock.json').write_text(json.dumps(lock, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
branches = json.loads((ROOT / 'preparation' / 'ecc-branches.json').read_text(encoding='utf-8'))
assert branches['main_sha'] == sha
assert len({row['branch'] for row in branches['branches']}) == len(branches['branches'])
print(json.dumps(dict(verified_skills=len(records), verified_files=sum(len(r['files_sha256']) for r in records),
                     remote_branches=len(branches['branches']), pinned_commit=sha,
                     tools={name: shutil.which(name) for name in ['git', 'python', 'node', 'claude']}), ensure_ascii=False, indent=2))
