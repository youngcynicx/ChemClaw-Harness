"""Regression tests for independent sampling and reproducible movie indexing."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import mujoco
import numpy as np

from chemclaw_v03.audit import TrajectoryAuditor, join_at_checkpoint
from chemclaw_v03.recording import png_bytes, scene_digest, schedule


class SlideFixture:
    """A thin obstacle between two geometrically clear application samples."""

    layout_id = 'slide-test'
    layout = {'layout_id': layout_id}
    standard = None
    registry = {}
    mesh_assets = {}
    mocaps = {}
    arm_qpos = {'R': [0]}
    xml = '''<mujoco><worldbody>
      <body name="fixture"><geom name="block" type="box" size=".00035 .002 .002"/></body>
      <body name="tool"><joint type="slide" axis="1 0 0" range="-.02 .02"/>
        <geom name="probe" type="box" size=".00035 .001 .001"/>
        <site name="R_tool" size=".001"/>
      </body></worldbody></mujoco>'''

    def __init__(self):
        self.model = mujoco.MjModel.from_xml_string(self.xml)
        self.collision_class = {
            self.model.geom('block').id: {'kind': 'station', 'owner': 'fixture', 'part': 'body'},
            self.model.geom('probe').id: {'kind': 'arm', 'owner': 'R', 'part': 'tool_body'},
        }

    @staticmethod
    def state(x, t):
        return {'t_s': t, 'phase': 'transit', 'qpos': [x], 'mocap_pos': [], 'mocap_quat': [],
                'contacts': {}, 'attachments': {}, 'liquid_volume_uL': {}}


class AuditTests(unittest.TestCase):

    def test_dense_sample_detects_between_application_collision(self):
        scene = SlideFixture()
        a, b = scene.state(-.002, 0.), scene.state(.002, 1.)
        audit = TrajectoryAuditor(scene)
        self.assertEqual(audit.evaluate([a])['status'], 'passed')
        self.assertEqual(audit.evaluate([b])['status'], 'passed')
        combined = audit.evaluate([a, b])
        self.assertEqual(combined['status'], 'failed')
        self.assertGreater(combined['interpolated_samples'], 0)
        self.assertEqual(combined['illegal_pairs'][0]['pair'], ['block', 'probe'])
        self.assertGreater(combined['illegal_pairs'][0]['fraction'], 0.)
        self.assertAlmostEqual(combined['max_illegal_penetration_mm'], .7)

    def test_wrong_fk_and_nonfinite_state_are_rejected(self):
        scene = SlideFixture()
        a = scene.state(.002, 0.)
        a['tcp_targets'] = {'R': [.002030, 0., 0.]}
        a['body_readback_sha256'] = '0' * 64
        auditor = TrajectoryAuditor(scene)
        marks = auditor.evaluate([a])['first_issue_indices']
        self.assertIn('tcp_fk_error', marks)
        self.assertIn('fk_readback_hash_mismatch', marks)
        a['qpos'] = [float('nan')]
        self.assertIn('malformed_trajectory_or_geometry', auditor.evaluate([a])['first_issue_indices'])

    def test_checkpoint_join_retains_contact_and_refuses_fabricated_liquid(self):
        scene = SlideFixture()
        a, b = scene.state(.004, .2), scene.state(.005, .4)
        prefix_end = dict(b, phase='dispense', liquid_volume_uL={'V-S01': 25})
        resume = dict(prefix_end, phase='start', t_s=0.)
        finish = dict(resume, phase='finish', t_s=.1)
        merged = join_at_checkpoint([a, prefix_end], [resume, finish])
        self.assertEqual(merged[1]['phase'], 'dispense')
        self.assertAlmostEqual(merged[2]['t_s'], .5)
        faulty = deepcopy(resume)
        faulty['liquid_volume_uL']['V-S01'] = 0
        with self.assertRaisesRegex(ValueError, 'liquid_volume_uL'):
            join_at_checkpoint([a, prefix_end], [faulty, finish])

    def test_liquid_change_requires_targeted_applied_pump_mark(self):
        scene = SlideFixture()
        a = dict(scene.state(.004, 0.), liquid_volume_uL={'V-S01': 0})
        b = dict(scene.state(.004, 1.), liquid_volume_uL={'V-S01': 25})
        audit = TrajectoryAuditor(scene)
        self.assertIn('liquid_mark_mismatch', audit.evaluate([a, b])['first_issue_indices'])
        b.update(phase='dispense', contacts={'tip_vial': 'V-S01'},
                 mark={'kind': 'dispense', 'vial_id': 'V-S01', 'volume_uL': 25})
        self.assertIn('liquid_mark_mismatch', audit.evaluate([a, b])['first_issue_indices'])


class RecordingTests(unittest.TestCase):

    def test_png_header(self):
        self.assertTrue(png_bytes(np.zeros((2, 3, 3), dtype=np.uint8)).startswith(b'\x89PNG\r\n\x1a\n'))

    def test_index_checks_hash_and_preserves_fast_forward(self):
        scene = SlideFixture()
        a, b = scene.state(.003, 0.), scene.state(.005, 1.)
        raw = {'schema': 'chemclaw.campaign.trajectory.v2', 'step_id': 'move-1',
               'run_id': 'fixture', 'transaction_id': 'test-1', 'layout_id': 'slide-test',
               'source': 'applied_mujoco_readback', 'scene_sha256': scene_digest(scene), 'frames': [a, b]}
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'first.json'
            content = json.dumps(raw).encode()
            path.write_bytes(content)
            events = [{'seq': 1, 'kind': 'run.initial_pose', 'run_id': 'fixture', 'sim_time_s': 0.},
                      {'seq': 2, 'kind': 'move.committed', 'step_id': 'move-1', 'transaction_id': 'test-1',
                       'run_id': 'fixture', 'sim_time_s': 1., 'trajectory': path.name,
                       'trajectory_sha256': sha256(content).hexdigest()},
                      {'seq': 3, 'kind': 'clock.advance', 'run_id': 'fixture', 'sim_time_s': 60.}]
            rows = schedule(scene, path.parent, events, run_id='fixture', fps=24, speed=1., initial_frame=a)
            self.assertEqual(rows[1].tape.count, 2)
            self.assertEqual(rows[2].end - rows[2].start, 36)
            path.write_bytes(content + b' ')
            with self.assertRaisesRegex(ValueError, 'checksum'):
                schedule(scene, path.parent, events, run_id='fixture', fps=24, speed=1., initial_frame=a)


if __name__ == '__main__':
    unittest.main()
