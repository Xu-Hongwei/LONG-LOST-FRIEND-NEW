"""Reproduce Windows CI from a committed revision with fresh dependencies.

Artifacts stay under runtime/clean-checks for inspection. This never copies local
config, databases, node_modules or a virtualenv from the working tree, and never
pushes or starts a remote workflow.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--revision', default='HEAD', help='Committed revision to check; uncommitted changes are excluded')
    args = parser.parse_args()
    if os.name != 'nt' or sys.version_info[:2] != (3, 12):
        parser.error('Use Windows and Python 3.12 for this locked target')
    revision = subprocess.check_output(['git', 'rev-parse', '--verify', args.revision + '^{commit}'],
                                       cwd=ROOT, text=True).strip()
    run = ROOT / 'runtime/clean-checks' / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S') + '-' + revision[:8])
    run.mkdir(parents=True, exist_ok=False)
    checkout = run / 'checkout'
    # Ignore machine-level Python/npm/pip and model configuration. Package indexes
    # are public and explicit; no credentials are required for this check.
    blocked = ('CAMPUS_', 'LLM_ROUTER_', 'DASHSCOPE_', 'DEEPSEEK_', 'ARK_',
               'OPENAI_', 'ANTHROPIC_', 'PIP_', 'PYTHON', 'NPM_CONFIG_', 'NODE_OPTIONS')
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(blocked)}
    empty_config = run / 'empty.npmrc'
    empty_config.write_text('', encoding='utf-8')
    env.update(NPM_CONFIG_USERCONFIG=str(empty_config), NPM_CONFIG_GLOBALCONFIG=str(run / 'global.npmrc'),
               NPM_CONFIG_CACHE=str(run / 'npm-cache'), NPM_CONFIG_REGISTRY='https://registry.npmjs.org/',
               PYTHONNOUSERSITE='1', PYTHONDONTWRITEBYTECODE='1')
    (run / 'global.npmrc').write_text('', encoding='utf-8')
    report = {'revision': revision, 'python': sys.version.split()[0], 'steps': [], 'status': 'running'}

    def save():
        (run / 'report.json').write_text(json.dumps(report, indent=2), encoding='utf-8')

    def step(name, command, cwd=checkout, timeout=600):
        entry = {'name': name, 'status': 'running'}
        report['steps'].append(entry)
        save()
        print(f'START {name}', flush=True)
        started = time.monotonic()
        try:
            with (run / (name + '.log')).open('w', encoding='utf-8') as log:
                result = subprocess.run(command, cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT,
                                        timeout=timeout, creationflags=subprocess.CREATE_NO_WINDOW)
            entry['exit_code'] = result.returncode
            if result.returncode:
                raise RuntimeError(f'{name} failed; inspect {run / (name + ".log")}')
            entry['status'] = 'passed'
        except Exception:
            entry['status'] = 'failed'
            raise
        finally:
            entry['seconds'] = round(time.monotonic() - started, 2)
            save()
        print(f'PASS {name} ({entry["seconds"]}s)', flush=True)

    try:
        node = shutil.which('node', path=env.get('PATH'))
        npm = shutil.which('npm.cmd', path=env.get('PATH'))
        if not node or not npm:
            raise RuntimeError('Node.js 24 and npm 11 are required')
        for name, exe, major in [('node', node, '24'), ('npm', npm, '11')]:
            version = subprocess.check_output([exe, '--version'], env=env, text=True).strip()
            report[name] = version
            if version.lstrip('v').split('.')[0] != major:
                raise RuntimeError(f'{name} must be version {major}.x')
        step('clone', ['git', 'clone', '--no-local', '--no-checkout', '--', str(ROOT), str(checkout)], cwd=ROOT)
        step('checkout', ['git', 'checkout', '--detach', revision])
        step('repository', [sys.executable, '-I', 'scripts/check-repository.py'])
        step('venv', [sys.executable, '-I', '-m', 'venv', '.venv'])
        python = str(checkout / '.venv/Scripts/python.exe')
        step('pip-install', [python, '-I', '-m', 'pip', '--isolated', '--disable-pip-version-check',
             'install', '--no-cache-dir', '--no-deps', '--index-url', 'https://pypi.org/simple',
             '-r', 'backend/requirements-lock.txt'])
        step('pip-check', [python, '-I', '-m', 'pip', '--isolated', 'check'])
        step('pip-freeze', [python, '-I', '-m', 'pip', '--isolated', 'freeze', '--all'])
        step('npm-ci', [npm, 'ci', '--no-audit', '--no-fund'], cwd=checkout / 'frontend')
        step('checks', ['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
             'scripts/check.ps1', '-NoLocalConfig', '-Python', python])
        step('lifecycle', [python, '-B', 'scripts/test_dev_lifecycle.py'])
        step('tracked-diff', ['git', 'diff', '--exit-code', 'HEAD'])
        status = subprocess.check_output(['git', 'status', '--porcelain', '--untracked-files=all'],
                                         cwd=checkout, env=env, text=True).strip()
        if status:
            raise RuntimeError('Clean checkout produced unexpected untracked files; inspect git status')
        report['status'] = 'passed'
        print(f'Clean checkout checks passed: {revision}', flush=True)
    except Exception as exc:
        report['status'] = 'failed'
        print(str(exc), file=sys.stderr, flush=True)
    finally:
        save()
        print(f'Report: {run / "report.json"}', flush=True)
    return 0 if report['status'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
