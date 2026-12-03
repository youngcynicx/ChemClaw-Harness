"""Scene geometry and committed location regression for the v0.3 layouts."""

from copy import deepcopy
import unittest

import mujoco
import numpy as np

from chemclaw_v03.configs import LAYOUTS
from chemclaw_v03.scene import Workcell


class SceneTests(unittest.TestCase):
    def test_square_top_and_unchanged_arm_geometry(self):
        for layout in LAYOUTS:
            with self.subTest(layout=layout):
                scene = Workcell(layout)
                data = scene.new_data({})
                table = scene.model.geom('table_v03__surface')
                np.testing.assert_allclose(table.size[:2], [.6, .6])
                np.testing.assert_allclose(scene.to_table(scene.table_origin), np.zeros(3), atol=1e-12)
                np.testing.assert_allclose(scene.world_from_table_v03.point((0., 0., 0.)), scene.table_origin)
                for side in ('L', 'R'):
                    np.testing.assert_allclose(data.body(f'{side}_base').xpos, scene.cell.bases[side])
                    np.testing.assert_allclose(scene.tcp(data, side), scene.homes[side], atol=2e-6)
                self.assertEqual(scene.tool_lengths, {'L': .25, 'R': .20})
                self.assertEqual(data.ncon, 0)
                self.assertEqual(scene.model.nmocap, 5 + 24 + 24 + 96)

    def test_vial_and_cap_follow_registered_moving_rack(self):
        scene = Workcell('grid')
        last = {'modules': {'M03': {'location': {'kind': 'dock', 'dock_id': 'D4'}}}}
        current = deepcopy(last)
        current['modules']['M03']['location']['dock_id'] = 'D2'
        desired = scene.dock_pose('D2')[0] - scene.dock_pose('D4')[0]
        for entity in ('M03', 'V-W32', 'CAP-W32'):
            np.testing.assert_allclose(scene.position(current, entity) - scene.position(last, entity), desired, atol=1e-12)
        current['caps'] = {'CAP-W32': {'location': {'kind': 'station', 'station_id': 'cap_parking', 'slot_id': '1'}}}
        expected = scene.station_pose('cap_parking', '1')[0] + (0, 0, .0075)
        data = scene.new_data(current)
        np.testing.assert_allclose(data.body('CAP-W32').xpos, expected, atol=1e-12)
        self.assertGreater(np.linalg.norm(data.body('V-W32').xpos - data.body('CAP-W32').xpos), .10)

    def test_parked_tip_identity_and_checkpoint_shape(self):
        scene = Workcell('grid')
        world = {'tips': {'TIP-001': {'location': {'kind': 'station', 'station_id': 'tip_waste', 'slot_id': '1'}}}}
        data = scene.new_data(world)
        np.testing.assert_allclose(data.body('TIP-001').xpos, scene.station_pose('tip_waste', '1')[0])
        motion = {'qpos': data.qpos.tolist(), 'mocap_pos': data.mocap_pos.tolist(), 'mocap_quat': data.mocap_quat.tolist()}
        motion['mocap_pos'][scene.mocaps['TIP-001']] = scene.tcp(data, 'L').tolist()
        world['motion_checkpoint'] = motion
        world['tips']['TIP-001']['location'] = {'kind': 'attached', 'arm': 'L'}
        recovered = scene.new_data(world)
        np.testing.assert_allclose(recovered.body('TIP-001').xpos, scene.tcp(data, 'L'))
        self.assertEqual(int(scene.model.geom_type[scene.nozzle_geom]), int(mujoco.mjtGeom.mjGEOM_CYLINDER))


if __name__ == '__main__':
    unittest.main()
