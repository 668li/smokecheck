import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / 'tools'
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import innovation_bridge as bridge

CONTEST = '选题-T-20260101'


class InnovationBridgeTests(unittest.TestCase):
    def _fixture(self, base: Path, now_head: str, state: dict, registry: str | None) -> tuple[Path, Path]:
        innovation = base / '创新'
        contest = innovation.joinpath('训练场', '08-深度选题管道', CONTEST)
        contest.mkdir(parents=True)
        (contest / 'state.json').write_text(json.dumps(state, ensure_ascii=False), encoding='utf-8')
        if registry is not None:
            (contest / '04-交付推进清单.md').write_text(registry, encoding='utf-8')
        repo = base / 'repo'
        repo.mkdir()
        (repo / 'NOW.md').write_text(f'> 当前 HEAD：`{now_head}`\n', encoding='utf-8')
        return innovation, repo

    def _report(self, innovation: Path, repo: Path, git: dict) -> dict:
        return bridge.build_report(innovation, CONTEST, repo, git=git)

    def test_consistent_exit_0(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            state = {'stage': 'S4', 'deadline': '2099-01-01', 'approved_topic': 'SmokeCheck'}
            registry = '| 1 | repo | [x] 已推 |\n| 2 | video | [ ] 未开始 |\n'
            innovation, repo = self._fixture(Path(td), 'abc1234', state, registry)
            rep = self._report(innovation, repo, {'head': 'abc1234', 'branch': 'b', 'dirty': False})
            self.assertEqual(rep['exit_code'], 0, rep)
            self.assertEqual(rep['summary']['registry_done'], 1)
            self.assertEqual(rep['summary']['registry_unfinished'], 1)
            self.assertEqual(rep['summary']['stage'], 'S4')

    def test_stale_now_head_drift_exit_1(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            state = {'stage': 'S4', 'deadline': '2099-01-01', 'approved_topic': 'SmokeCheck'}
            innovation, repo = self._fixture(Path(td), 'deadbee', state, '| 1 | repo | [x] 已推 |\n')
            rep = self._report(innovation, repo, {'head': 'abc1234', 'branch': 'b', 'dirty': False})
            self.assertEqual(rep['exit_code'], 1, rep)
            names = {c['name']: c['level'] for c in rep['checks']}
            self.assertEqual(names['NOW.md HEAD'], 'fail')

    def test_s4_without_approval_is_fail(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            state = {'stage': 'S4', 'deadline': '2099-01-01', 'approved_topic': ''}
            innovation, repo = self._fixture(Path(td), 'abc1234', state, '| 1 | repo | [x] 已推 |\n')
            rep = self._report(innovation, repo, {'head': 'abc1234', 'branch': 'b', 'dirty': False})
            self.assertEqual(rep['exit_code'], 1, rep)
            names = {c['name']: c['level'] for c in rep['checks']}
            self.assertEqual(names['S4 拍板'], 'fail')

    def test_missing_contest_dir_exit_2(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rep = bridge.build_report(Path(td) / 'nope', CONTEST, Path(td),
                                      git={'head': 'abc1234', 'branch': 'b', 'dirty': False})
            self.assertEqual(rep['exit_code'], 2, rep)

    def test_parse_registry_counts_and_ignores_prose(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / '04-交付推进清单.md'
            path.write_text(
                '# 清单\n\n普通段落里出现 [x] 不算表行\n\n'
                '| 1 | a | [x] 完成 |\n| 2 | b | [~] 进行中 |\n| 3 | c | [ ] 未开始 |\n',
                encoding='utf-8')
            reg = bridge.parse_registry(path)
            marks = [row['mark'] for row in reg['rows']]
            self.assertEqual(marks, ['x', '~', ' '])

    def test_hex_tokens_excludes_dates_keeps_shas(self) -> None:
        tokens = bridge._hex_tokens('提交 c4dc22b 于 20261203 完成')
        self.assertIn('c4dc22b', tokens)
        self.assertNotIn('20261203', tokens)


if __name__ == '__main__':
    unittest.main()
