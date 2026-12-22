"""Exercise the shipped CLI against commit history rather than working-tree mtimes."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'skills/repo-criticality-index/scripts/index.py'


class IndexTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name)
        self.git('init', '-q')
        self.git('config', 'user.name', 'Fixture')
        self.git('config', 'user.email', 'fixture@example.invalid')
        self.git('config', 'commit.gpgsign', 'false')

    def git(self, *args, env=None):
        return subprocess.check_output(['git', '-C', self.repo, *args], env=env, text=True)

    def put(self, path, body):
        file = self.repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(body)

    def commit(self, day):
        stamp = f'2026-01-{day:02}T12:00:00Z'
        env = dict(os.environ, GIT_AUTHOR_DATE=stamp, GIT_COMMITTER_DATE=stamp)
        self.git('add', '-A')
        self.git('commit', '-qm', 'fixture', env=env)

    def cli(self, *args):
        return subprocess.check_output([sys.executable, SCRIPT, '--repo', self.repo, *args], text=True)

    def seed(self):
        for path, value in {
            '.gitignore': '.cache/\n', 'LICENSE': 'terms', 'Cargo.toml': '[workspace]',
            'modules/demo/Cargo.toml': '[package]', 'modules/demo/src/lib.rs': 'mod worker;\n',
            'modules/demo/src/worker.rs': 'const X: &[u8] = include_bytes!("../../../fixtures/item.json");',
            'records/results/report.md': 'Previously embedded `fixtures/item.json`.\n',
            'one.py': 'x=1', 'two.py': 'x=2'
        }.items():
            self.put(path, value)
        self.commit(1)
        (self.repo/'scripts').mkdir()
        for name in ('one.py','two.py'):
            self.git('mv', name, 'scripts/'+name)
        self.put('fixtures/item.json', '{}')
        self.put('three.py', 'x=3')
        self.commit(15)

    def test_moves_age_history_and_evidence(self):
        self.seed()
        self.cli('build')
        cache, = (self.repo/'.cache/repo-criticality-index').glob('*.json')
        original = cache.read_bytes()
        data = json.loads(original)
        nodes = data['nodes']
        self.assertEqual(nodes['fixtures/item.json']['candidate'][0], 'modules/demo/fixtures/item.json')
        self.assertEqual(nodes['three.py']['candidate'][0], 'scripts/three.py')
        self.assertEqual(len(nodes['three.py']['peer_moves']), 2)
        self.assertEqual(nodes['LICENSE']['changed'], nodes['scripts/one.py']['changed'])
        self.assertEqual(datetime.fromtimestamp(nodes['scripts/one.py']['changed'], timezone.utc).day, 1)
        self.assertIn('license', self.cli('explain','LICENSE').lower())
        edges = {(s, kind, t) for s, _, kind, t, _ in data['edges']}
        self.assertIn(('records/results/report.md','cites','fixtures/item.json'), edges)
        self.assertIn(('modules/demo/src/lib.rs','imports','modules/demo/src/worker.rs'), edges)
        self.assertIn(('modules/demo/src/worker.rs','compiles','fixtures/item.json'), edges)
        rows = self.cli('list','--as-of','2026-01-16').splitlines()
        self.assertIn('fixtures/item.json', rows[1])
        self.assertIn('15\t0\t0\tLICENSE', '\n'.join(rows))
        self.put('three.py', 'uncommitted')
        self.cli('build')
        self.assertEqual(cache.read_bytes(), original)
        self.assertEqual(self.git('ls-files','.cache'), '')

    def test_shallow_boundary_is_unknown(self):
        self.seed()
        with tempfile.TemporaryDirectory() as clone:
            self.git('clone','-q','--depth=1',self.repo.as_uri(),clone)
            self.repo = Path(clone)
            self.assertIn('Last content change: unknown', self.cli('explain','LICENSE'))

    def test_explicit_retirement_and_duplicate_contract_readers(self):
        self.put('docs/adr/change.md','## Status\n\nAccepted.\n\n## Decision\nRetire `legacy.js`.\n')
        self.put('legacy.js', 'export default {}')
        self.put('package.json', '{"files":["legacy.js"]}')
        for name in ('a','b'):
            self.put(name+'/package.json','{}')
            self.put(name+'/schema.json','{"type":"object"}')
            self.put(name+'/load.js','const schema=require("./schema.json")')
        self.commit(1)
        self.assertIn('retirement_claims',self.cli('explain','legacy.js'))
        self.assertIn('b/schema.json',self.cli('explain','a/schema.json'))

    def test_implicit_and_literal_package_inputs(self):
        self.put('LICENSE', 'terms')
        self.put('NOTICE', 'attribution')
        self.put('package.json', '{"files":["LICENSE"]}')
        self.put('release/package.py', "for name in ['NOTICE']:\n    shutil.copy2(ROOT/name, dest/name)\n")
        self.put('tools/ci/select.py', "flag = path.startswith('fixtures/')\n")
        self.put('fixtures/probe.dat', 'probe')
        self.put('CMakeLists.txt', 'execute_process(COMMAND python3 release/package.py)')
        self.put('tsconfig.json', '{}')
        self.put('tsconfig/check.json', '{"extends":"../tsconfig.json"}')
        self.put('docs/setup.md', 'Install `.githooks/commit-msg`.\n')
        self.put('.githooks/commit-msg', 'exit 0')
        self.commit(1)
        for path, reader in [('LICENSE', 'package.json:1  ships'),
                             ('NOTICE', 'release/package.py:1  ships'),
                             ('fixtures/probe.dat', 'tools/ci/select.py:1  matches prefix'),
                             ('release/package.py', 'CMakeLists.txt:1  configures'),
                             ('tsconfig.json', 'tsconfig/check.json:1  configures'),
                             ('.githooks/commit-msg', 'docs/setup.md:1  cites')]:
            with self.subTest(path=path):
                self.assertIn(reader, self.cli('explain', path))


if __name__ == '__main__':
    unittest.main()
