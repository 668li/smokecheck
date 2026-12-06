import tempfile
import unittest

import support
from smokecheck.ldo_spec import verify_ldo_spec
from smokecheck.physics import audit_design, load_and_audit
from smokecheck.report_html import render_report, write_report

BAD = support.EXAMPLES / 'smoke-board-bad.json'
GOOD = support.EXAMPLES / 'clean-board-good.json'
SPEC = support.EXAMPLES / 'ldo_spec_target.json'


class ReportTests(unittest.TestCase):
    def test_report_contains_summary_and_findings(self):
        result = load_and_audit(BAD)
        design = {
            'name': 'Test Board',
            'description': 'A deliberately bad board',
            'rails': {'VIN_12V': 12.0, '5V': 5.0, '3V3': 3.3},
            'ldos': [{'id': 'U1', 'part': 'AMS1117-3.3', 'vin_v': 12.0, 'vout_v': 3.3,
                      'iout_a': 0.5, 'v_do_v': 1.1, 'theta_ja_c_per_w': 60.0}],
        }
        html = render_report(design, result)
        self.assertIn('<!doctype html>', html)
        self.assertIn('Test Board', html)
        self.assertIn('FAIL', html)
        self.assertIn('MAGIC_SMOKE_THERMAL', html)
        self.assertIn('AMS1117-3.3', html)
        self.assertIn('Power tree', html)
        self.assertNotIn('<script src=', html)
        self.assertNotIn('<link rel="stylesheet"', html)

    def test_report_escapes_untrusted_text(self):
        design = {
            'name': '<script>alert("x")</script>',
            'rails': {},
            'capacitors': [{'id': '<img src=x onerror=alert(1)>', 'v_op_v': 10, 'v_rated_v': 12}],
        }
        result = audit_design(design)
        html = render_report(design, result)
        self.assertNotIn('<script>alert("x")</script>', html)
        self.assertNotIn('<img src=x onerror=alert(1)>', html)
        self.assertIn('&lt;script&gt;', html)
        self.assertIn('&lt;img src=x', html)

    def test_report_power_tree_shows_rails_and_edges(self):
        design = {
            'name': 'Tree',
            'rails': {'VIN_12V': 12.0, '3V3': 3.3},
            'ldos': [{'id': 'U9', 'part': 'LM1117-3.3', 'vin_v': 12.0, 'vout_v': 3.3,
                      'iout_a': 0.1, 'v_do_v': 1.2, 'theta_ja_c_per_w': 60.0}],
        }
        result = audit_design(design)
        html = render_report(design, result)
        self.assertIn('12 V', html)
        self.assertIn('3.3 V', html)
        self.assertIn('U9', html)
        self.assertIn('power-tree', html)

    def test_report_includes_ldo_table(self):
        result = load_and_audit(GOOD)
        ldo = verify_ldo_spec(SPEC, support.EXAMPLES / 'ldo_dc_pass.csv',
                              support.EXAMPLES / 'ldo_ac_pass.csv')
        design = {'name': 'GOOD', 'rails': {}, 'ldos': []}
        html = render_report(design, result, [ldo])
        self.assertIn('LDO spec verification', html)
        self.assertIn('dropout_mv', html)
        self.assertIn('phase_margin_deg', html)
        self.assertIn('PASS', html)

    def test_report_overall_status_includes_ldo_failure(self):
        result = load_and_audit(GOOD)
        ldo = verify_ldo_spec(SPEC, support.EXAMPLES / 'ldo_dc_fail.csv',
                              support.EXAMPLES / 'ldo_ac_fail.csv')
        design = {'name': 'GOOD', 'rails': {}, 'ldos': []}
        html = render_report(design, result, [ldo])
        self.assertIn('status-card fail', html)
        self.assertNotIn('status-card pass', html)
        self.assertIn('Overall result', html)
        self.assertIn('FAIL', html)

    def test_notes_render(self):
        design = {'name': 'N', 'rails': {}, 'notes': ['U1 skipped because iout_a is missing']}
        result = audit_design({'capacitors': []})
        html = render_report(design, result)
        self.assertIn('Extraction notes', html)
        self.assertIn('U1 skipped', html)

    def test_write_report(self):
        with tempfile.TemporaryDirectory() as td:
            design = {'name': 'W', 'rails': {}}
            html = render_report(design, audit_design({'capacitors': []}))
            out = support.Path(td) / 'report.html'
            write_report(out, html)
            self.assertTrue(out.is_file())
            self.assertIn('<!doctype html>', out.read_text(encoding='utf-8'))

    def test_power_tree_highlights_rail_with_smoke_capacitor(self):
        design = {
            'name': 'CapSmokeTree',
            'rails': {'+12V': 12.0, '+3V3': 3.3},
            'ldos': [{'id': 'U1', 'part': 'AP2112K-3.3', 'vin_v': 12.0, 'vout_v': 3.3,
                      'iout_a': 0.05, 'v_do_v': 0.25, 'theta_ja_c_per_w': 60.0}],
            'capacitors': [{'id': 'C_BULK', 'rail': '+12V', 'v_rated_v': 6.3}],
        }
        result = audit_design(design)
        html = render_report(design, result)
        self.assertIn('class="node node-smoke"', html)


if __name__ == '__main__':
    unittest.main()
