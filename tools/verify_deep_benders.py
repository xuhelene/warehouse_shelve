"""集合打包的距离阶段对照，仅原三份各一次，禁用外部初解和局部搜索。"""
from unittest.mock import patch

from tools.benchmark_deep_relocation import ROOT
from tools.verify_deep_complete_hint import main


if __name__ == '__main__':
    with patch('solvers.warehouse_relocation_vns.solve', side_effect=AssertionError('禁止 VNS')), \
         patch('solvers.warehouse_deep_relocation_local.repair', side_effect=AssertionError('禁止局部搜索')):
        raise SystemExit(main(
            ROOT/'results/testing/deep-benders-20261225', backend='ortools_packing', mip_gap=0,
            extra_code=('modules/relocation/deep_packing_model.py', 'solvers/warehouse_deep_relocation_packing.py',
                        'solvers/warehouse_deep_relocation_benders.py', 'tools/verify_deep_benders.py'),
            baseline='deep-set-packing-20261225, identical input fingerprints, archived',
            hypotheses=['keep proven first four objectives, replace only distance phase',
                        'Benders master and optimal assignment, compare distance and bounds']))
